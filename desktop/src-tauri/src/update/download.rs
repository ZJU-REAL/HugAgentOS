//! Disk-backed update transport; the plugin remains responsible for native installation.
use base64::Engine;
use std::path::PathBuf;
use std::time::Duration;

pub(super) const MAX_BYTES: u64 = 8 * 1024 * 1024 * 1024;

pub(super) fn config(app: &tauri::AppHandle) -> Result<tauri_plugin_updater::Config, String> {
    serde_json::from_value(
        app.config()
            .plugins
            .0
            .get("updater")
            .cloned()
            .ok_or("缺少更新器配置")?,
    )
    .map_err(|e| e.to_string())
}

/// Background transfers are resumable, so only a foreground download keeps an overall deadline.
pub(super) fn client(
    update: &tauri_plugin_updater::Update,
    config: &tauri_plugin_updater::Config,
    background: bool,
) -> Result<reqwest::Client, String> {
    let mut builder = reqwest::Client::builder()
        .user_agent("tauri-plugin-updater")
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(45))
        .danger_accept_invalid_certs(config.dangerous_accept_invalid_certs)
        .danger_accept_invalid_hostnames(config.dangerous_accept_invalid_hostnames);
    if !background {
        builder = builder.timeout(update.timeout.unwrap_or(Duration::from_secs(1800)));
    }
    if update.no_proxy {
        builder = builder.no_proxy();
    } else if let Some(proxy) = &update.proxy {
        builder = builder.proxy(reqwest::Proxy::all(proxy.as_str()).map_err(|e| e.to_string())?);
    }
    builder.build().map_err(|e| e.to_string())
}

/// Installs a staged package from a private copy, so the verified bytes cannot change
/// between the signature check and installation.
pub(super) async fn install(
    update: tauri_plugin_updater::Update,
    staged: PathBuf,
    public_key: String,
    finished: impl FnOnce() + Send + 'static,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        use std::io::Read;
        let source = std::fs::File::open(&staged).map_err(|e| e.to_string())?;
        // Anonymous, private temporary file: no path can replace the verified data.
        let mut private = tempfile::tempfile().map_err(|e| e.to_string())?;
        let copied = std::io::copy(&mut source.take(MAX_BYTES + 1), &mut private)
            .map_err(|e| e.to_string())?;
        if copied > MAX_BYTES {
            let _ = std::fs::remove_file(&staged);
            return Err("更新包超过 8 GiB 上限".into());
        }
        // SAFETY: this private file has no concurrent writers and outlives the mapping.
        // A mapping preserves the plugin's slice API without an installer-sized heap Vec.
        let mapped = unsafe { memmap2::Mmap::map(&private) }.map_err(|e| e.to_string())?;
        if let Err(error) = verify(&mapped, &update.signature, &public_key) {
            let _ = std::fs::remove_file(&staged);
            return Err(format!("更新包签名校验失败：{error}"));
        }
        finished();
        update.install(&mapped[..]).map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| e.to_string())?
}

pub(super) fn verify(bytes: &[u8], signature: &str, key: &str) -> Result<(), String> {
    fn decode(value: &str) -> Result<String, String> {
        String::from_utf8(
            base64::engine::general_purpose::STANDARD
                .decode(value)
                .map_err(|e| e.to_string())?,
        )
        .map_err(|e| e.to_string())
    }
    let key = minisign_verify::PublicKey::decode(&decode(key)?).map_err(|e| e.to_string())?;
    let signature =
        minisign_verify::Signature::decode(&decode(signature)?).map_err(|e| e.to_string())?;
    key.verify(bytes, &signature, true)
        .map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn signature_rejects_tampered_package() {
        // Public fixture from the minisign-verify test suite (no signing secret).
        let key = "untrusted comment: public key\nRWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3";
        let signature = "untrusted comment: signature from minisign secret key\nRWQf6LRCGA9i59SLOFxz6NxvASXDJeRtuZykwQepbDEGt87ig1BNpWaVWuNrm73YiIiJbq71Wi+dP9eKL8OC351vwIasSSbXxwA=\ntrusted comment: timestamp:1555779966\tfile:test\nQtKMXWyYcwdpZAlPF7tE2ENJkRd1ujvKjlj1m9RtHTBnZPa5WKU5uWRs5GoP5M/VqE81QFuMKI5k/SfNQUaOAA==";
        let key = base64::engine::general_purpose::STANDARD.encode(key);
        let signature = base64::engine::general_purpose::STANDARD.encode(signature);
        assert!(verify(b"test", &signature, &key).is_ok());
        assert!(verify(b"tampered", &signature, &key).is_err());
        assert!(verify(b"test", "invalid", &key).is_err());
    }
}
