//! Resumable, signature-checked staging of update packages in the application cache.
//!
//! `<key>.part` grows across attempts with HTTP Range requests; once complete and verified it
//! becomes `<key>.pkg`, which a later update click installs without downloading again.
use super::download::{verify, MAX_BYTES};
use futures_util::StreamExt;
use reqwest::header::{HeaderMap, HeaderValue, ACCEPT, CONTENT_RANGE, RANGE};
use sha2::{Digest, Sha256};
use std::future::Future;
use std::io::{Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use tokio::io::AsyncWriteExt;
use tokio::sync::watch;

/// Background transfers leave most of the user's and the release source's bandwidth free.
const BACKGROUND_BYTES_PER_SECOND: u64 = 4 * 1024 * 1024;
/// The release source admits a bounded number of requests carrying this header.
const MODE_HEADER: &str = "x-desktop-update-mode";

pub(super) struct Source<'a> {
    pub client: reqwest::Client,
    pub url: url::Url,
    pub headers: HeaderMap,
    pub signature: &'a str,
    pub public_key: &'a str,
}

pub(super) enum Mode {
    /// Throttled, marked for admission control, verified before it is kept, and stopped
    /// when the receiver changes.
    Background(watch::Receiver<()>),
    /// Verified once, by the install that follows, on its private copy.
    Foreground,
}

#[derive(Debug)]
pub(super) enum FetchError {
    /// The release source refused the transfer for now (429/503).
    Busy,
    Cancelled,
    Failed(String),
}

impl std::fmt::Display for FetchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Busy => f.write_str("更新服务器繁忙，请稍后重试。"),
            Self::Cancelled => f.write_str("下载已取消。"),
            Self::Failed(error) => f.write_str(error),
        }
    }
}

fn failed(error: impl std::fmt::Display) -> FetchError {
    FetchError::Failed(error.to_string())
}

/// A new version, package or signature never resumes or reuses another one's bytes.
pub(super) fn key(version: &str, url: &str, signature: &str) -> String {
    let mut hash = Sha256::new();
    for part in [version, url, signature] {
        hash.update(part.as_bytes());
        hash.update([0]);
    }
    format!("{:x}", hash.finalize())[..32].to_owned()
}

pub(super) fn staged(dir: &Path, key: &str) -> Option<PathBuf> {
    let path = dir.join(format!("{key}.pkg"));
    path.is_file().then_some(path)
}

/// Removes every staged file except those of `keep`.
pub(super) fn prune(dir: &Path, keep: Option<&str>) {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in entries.flatten() {
        let name = entry.file_name();
        let stem = name.to_string_lossy();
        let stem = stem.split('.').next().unwrap_or_default();
        if keep == Some(stem) || !entry.path().is_file() {
            continue;
        }
        let _ = std::fs::remove_file(entry.path());
    }
}

async fn cancellable<F: Future>(mode: &mut Mode, future: F) -> Result<F::Output, FetchError> {
    match mode {
        Mode::Foreground => Ok(future.await),
        Mode::Background(preempted) => tokio::select! {
            output = future => Ok(output),
            _ = preempted.changed() => Err(FetchError::Cancelled),
        },
    }
}

/// `bytes <start>-<end>/<total|*>` → (start, total).
fn content_range(headers: &HeaderMap) -> Option<(u64, Option<u64>)> {
    let value = headers.get(CONTENT_RANGE)?.to_str().ok()?;
    let (range, total) = value.strip_prefix("bytes ")?.split_once('/')?;
    let start = range.split_once('-')?.0.parse().ok()?;
    Some((start, total.parse().ok()))
}

/// Downloads (or resumes) the package and returns the verified staged file.
pub(super) async fn fetch(
    source: &Source<'_>,
    dir: &Path,
    key: &str,
    mut mode: Mode,
    mut progress: impl FnMut(u64, Option<u64>),
) -> Result<PathBuf, FetchError> {
    std::fs::create_dir_all(dir).map_err(failed)?;
    let part = dir.join(format!("{key}.part"));
    let background = matches!(mode, Mode::Background(_));
    let mut headers = source.headers.clone();
    headers
        .entry(ACCEPT)
        .or_insert(HeaderValue::from_static("application/octet-stream"));
    if background {
        headers.insert(MODE_HEADER, HeaderValue::from_static("background"));
    }
    // A second pass covers a partial file the source cannot continue (changed or no Range).
    for _ in 0..2 {
        let offset = std::fs::metadata(&part).map(|m| m.len()).unwrap_or(0);
        let mut request = source
            .client
            .get(source.url.clone())
            .headers(headers.clone());
        if offset > 0 {
            request = request.header(RANGE, format!("bytes={offset}-"));
        }
        let response = cancellable(&mut mode, request.send())
            .await?
            .map_err(failed)?;
        let status = response.status().as_u16();
        if status == 429 || status == 503 {
            return Err(FetchError::Busy);
        }
        if status == 416 && offset > 0 {
            let _ = std::fs::remove_file(&part);
            continue;
        }
        if !response.status().is_success() {
            return Err(failed(format!("HTTP {status}")));
        }
        let (start, total) = if status == 206 {
            match content_range(response.headers()) {
                Some((start, total)) if start == offset => (start, total),
                _ => {
                    let _ = std::fs::remove_file(&part);
                    continue;
                }
            }
        } else {
            (0, response.content_length())
        };
        if total.is_some_and(|n| n > MAX_BYTES) {
            return Err(failed("更新包超过 8 GiB 上限"));
        }
        let mut file = std::fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(&part)
            .map_err(failed)?;
        file.set_len(start).map_err(failed)?;
        file.seek(SeekFrom::Start(start)).map_err(failed)?;
        let mut writer = tokio::fs::File::from_std(file);
        let mut received = start;
        progress(received, total);
        let mut stream = response.bytes_stream();
        let session = Instant::now();
        while let Some(chunk) = cancellable(&mut mode, stream.next()).await? {
            let chunk = chunk.map_err(failed)?;
            received += chunk.len() as u64;
            if received > MAX_BYTES {
                return Err(failed("更新包超过 8 GiB 上限"));
            }
            writer.write_all(&chunk).await.map_err(failed)?;
            progress(received, total);
            if background {
                let due = Duration::from_secs_f64(
                    (received - start) as f64 / BACKGROUND_BYTES_PER_SECOND as f64,
                );
                // Coarse pacing: sleep only once the transfer is well ahead of its budget.
                match due.checked_sub(session.elapsed()) {
                    Some(wait) if wait >= Duration::from_millis(50) => {
                        cancellable(&mut mode, tokio::time::sleep(wait)).await?;
                    }
                    _ => {}
                }
            }
        }
        writer.flush().await.map_err(failed)?;
        if total.is_some_and(|n| n != received) {
            return Err(failed("更新包下载不完整"));
        }
        let ready = dir.join(format!("{key}.pkg"));
        if !background {
            drop(writer);
            std::fs::rename(&part, &ready).map_err(failed)?;
            return Ok(ready);
        }
        // A kept package is offered as ready later, so it must survive a crash and be genuine.
        writer.sync_all().await.map_err(failed)?;
        drop(writer);
        let checked = part.clone();
        let signature = source.signature.to_owned();
        let public_key = source.public_key.to_owned();
        let verified = tauri::async_runtime::spawn_blocking(move || {
            let file = std::fs::File::open(&checked).map_err(|e| e.to_string())?;
            // SAFETY: only this staging lock holder writes the file, and the mapping is short-lived.
            let mapped = unsafe { memmap2::Mmap::map(&file) }.map_err(|e| e.to_string())?;
            verify(&mapped, &signature, &public_key)
        })
        .await
        .map_err(failed)?;
        if let Err(error) = verified {
            let _ = std::fs::remove_file(&part);
            return Err(failed(format!("更新包签名校验失败：{error}")));
        }
        std::fs::rename(&part, &ready).map_err(failed)?;
        return Ok(ready);
    }
    Err(failed("发布源无法续传更新包"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::{HeaderMap as Headers, StatusCode};
    use base64::Engine;
    use std::sync::{Arc, Mutex};

    // Public fixture from the minisign-verify test suite (no signing secret): signs b"test".
    const KEY: &str =
        "untrusted comment: public key\nRWQf6LRCGA9i53mlYecO4IzT51TGPpvWucNSCh1CBM0QTaLn73Y7GFO3";
    const SIGNATURE: &str = "untrusted comment: signature from minisign secret key\nRWQf6LRCGA9i59SLOFxz6NxvASXDJeRtuZykwQepbDEGt87ig1BNpWaVWuNrm73YiIiJbq71Wi+dP9eKL8OC351vwIasSSbXxwA=\ntrusted comment: timestamp:1555779966\tfile:test\nQtKMXWyYcwdpZAlPF7tE2ENJkRd1ujvKjlj1m9RtHTBnZPa5WKU5uWRs5GoP5M/VqE81QFuMKI5k/SfNQUaOAA==";

    #[derive(Clone, Copy)]
    enum Serve {
        Ranged(&'static [u8]),
        IgnoreRange(&'static [u8]),
        Busy,
    }

    /// (Range, update mode) headers of every request the server received.
    type Seen = Arc<Mutex<Vec<(Option<String>, Option<String>)>>>;

    struct Server {
        url: url::Url,
        seen: Seen,
    }

    async fn serve(behaviour: Serve) -> Server {
        let seen: Seen = Arc::new(Mutex::new(Vec::new()));
        let log = seen.clone();
        let handler = move |headers: Headers| {
            let log = log.clone();
            async move {
                let header = |name: &str| {
                    headers
                        .get(name)
                        .and_then(|v| v.to_str().ok())
                        .map(str::to_owned)
                };
                log.lock()
                    .unwrap()
                    .push((header("range"), header(MODE_HEADER)));
                let start = header("range")
                    .and_then(|r| r.strip_prefix("bytes=")?.strip_suffix('-')?.parse().ok());
                match (behaviour, start) {
                    (Serve::Busy, _) => (StatusCode::SERVICE_UNAVAILABLE, Headers::new(), vec![]),
                    (Serve::Ranged(body), Some(start)) if start < body.len() => {
                        let mut out = Headers::new();
                        out.insert(
                            "content-range",
                            format!("bytes {start}-{}/{}", body.len() - 1, body.len())
                                .parse()
                                .unwrap(),
                        );
                        (StatusCode::PARTIAL_CONTENT, out, body[start..].to_vec())
                    }
                    (Serve::Ranged(_), Some(_)) => {
                        (StatusCode::RANGE_NOT_SATISFIABLE, Headers::new(), vec![])
                    }
                    (Serve::Ranged(body) | Serve::IgnoreRange(body), _) => {
                        (StatusCode::OK, Headers::new(), body.to_vec())
                    }
                }
            }
        };
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            axum::serve(
                listener,
                axum::Router::new().route("/pkg", axum::routing::get(handler)),
            )
            .await
            .unwrap();
        });
        Server {
            url: format!("http://127.0.0.1:{port}/pkg").parse().unwrap(),
            seen,
        }
    }

    async fn run(server: &Server, dir: &Path, mode: Mode) -> Result<PathBuf, FetchError> {
        let key = base64::engine::general_purpose::STANDARD.encode(KEY);
        let signature = base64::engine::general_purpose::STANDARD.encode(SIGNATURE);
        let source = Source {
            client: reqwest::Client::new(),
            url: server.url.clone(),
            headers: HeaderMap::new(),
            signature: &signature,
            public_key: &key,
        };
        fetch(&source, dir, "k", mode, |_, _| {}).await
    }

    #[tokio::test]
    async fn resumes_a_partial_package_and_promotes_it_after_verification() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("k.part"), b"te").unwrap();
        let server = serve(Serve::Ranged(b"test")).await;
        let staged = run(&server, dir.path(), Mode::Foreground).await.unwrap();
        assert_eq!(std::fs::read(&staged).unwrap(), b"test");
        assert_eq!(staged, dir.path().join("k.pkg"));
        assert!(!dir.path().join("k.part").exists());
        let seen = server.seen.lock().unwrap();
        assert_eq!(seen.as_slice(), &[(Some("bytes=2-".into()), None)]);
    }

    #[tokio::test]
    async fn restarts_when_the_source_ignores_range_or_cannot_continue() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("k.part"), b"xxxx-stale").unwrap();
        let server = serve(Serve::IgnoreRange(b"test")).await;
        let staged = run(&server, dir.path(), Mode::Foreground).await.unwrap();
        assert_eq!(std::fs::read(staged).unwrap(), b"test");

        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("k.part"), b"xxxx-stale").unwrap();
        let server = serve(Serve::Ranged(b"test")).await;
        let staged = run(&server, dir.path(), Mode::Foreground).await.unwrap();
        assert_eq!(std::fs::read(staged).unwrap(), b"test");
        assert_eq!(
            server.seen.lock().unwrap().len(),
            2,
            "416 then a full download"
        );
    }

    #[tokio::test]
    async fn rejects_a_tampered_package_without_keeping_it() {
        let dir = tempfile::tempdir().unwrap();
        let server = serve(Serve::Ranged(b"tampered")).await;
        let (_sender, preempted) = watch::channel(());
        let error = run(&server, dir.path(), Mode::Background(preempted))
            .await
            .unwrap_err();
        assert!(matches!(error, FetchError::Failed(message) if message.contains("签名")));
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 0);
    }

    #[tokio::test]
    async fn background_requests_are_marked_and_back_off_when_the_source_is_busy() {
        let dir = tempfile::tempdir().unwrap();
        let server = serve(Serve::Busy).await;
        let (_sender, preempted) = watch::channel(());
        let error = run(&server, dir.path(), Mode::Background(preempted))
            .await
            .unwrap_err();
        assert!(matches!(error, FetchError::Busy));
        let seen = server.seen.lock().unwrap();
        assert_eq!(seen.as_slice(), &[(None, Some("background".into()))]);
    }

    #[tokio::test]
    async fn a_user_click_preempts_the_background_download() {
        let dir = tempfile::tempdir().unwrap();
        let server = serve(Serve::Ranged(b"test")).await;
        let (sender, preempted) = watch::channel(());
        sender.send_replace(());
        let error = run(&server, dir.path(), Mode::Background(preempted))
            .await
            .unwrap_err();
        assert!(matches!(error, FetchError::Cancelled));
        assert!(server.seen.lock().unwrap().is_empty());
    }

    #[test]
    fn staged_files_are_keyed_by_offer_and_pruned_to_it() {
        let a = key("2.0.0", "https://x/a.zip", "sig");
        assert_eq!(a.len(), 32);
        assert_ne!(a, key("2.0.0", "https://x/a.zip", "sig2"));
        assert_ne!(a, key("2.0.1", "https://x/a.zip", "sig"));
        let dir = tempfile::tempdir().unwrap();
        for name in [format!("{a}.pkg"), "old.pkg".into(), "old.part".into()] {
            std::fs::write(dir.path().join(name), b"x").unwrap();
        }
        prune(dir.path(), Some(&a));
        assert_eq!(
            staged(dir.path(), &a),
            Some(dir.path().join(format!("{a}.pkg")))
        );
        assert_eq!(std::fs::read_dir(dir.path()).unwrap().count(), 1);
        prune(dir.path(), None);
        assert_eq!(staged(dir.path(), &a), None);
    }

    #[test]
    fn content_range_parsing() {
        let mut headers = HeaderMap::new();
        headers.insert(CONTENT_RANGE, HeaderValue::from_static("bytes 2-3/4"));
        assert_eq!(content_range(&headers), Some((2, Some(4))));
        headers.insert(CONTENT_RANGE, HeaderValue::from_static("bytes 2-3/*"));
        assert_eq!(content_range(&headers), Some((2, None)));
        headers.insert(CONTENT_RANGE, HeaderValue::from_static("items 2-3/4"));
        assert_eq!(content_range(&headers), None);
    }
}
