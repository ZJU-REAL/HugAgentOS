//! A3 · 一键自动更新。
//!
//! 解决「前端/壳一改就得重编译分发新客户端」的痛点：客户在「帮助 → 检查更新」或托盘触发，
//! 壳去发布源拉更新清单（`<update_base>/api/v1/desktop/latest.json`）→ 本地用内置 pubkey 验签
//! → 下载安装包 → 安装 → 重启。**整包替换**，因此前端 dist（打进包里的）也一并更新。
//!
//! 关键设计：updater 的 endpoint **运行时**拼装，而非写死在 `tauri.conf.json`。远程模式
//! 默认跟随当前 `server_base`，本机服务模式则使用编译期发布源，避免向 127.0.0.1 查询安装包。
//!
//! 预下载：收到发版通知后，[`prefetch`] 在 30 分钟内的随机时刻开始限速下载，写进应用缓存目录、
//! 支持断点续传并验签；用户点「更新」时若包已就绪，直接安装重启，不再等待下载。发布源繁忙
//! （429/503）时后台下载退避重试；用户点击会抢占后台下载，并从已下载的位置继续。
//!
//! 交互：**确认/结果**走原生对话框（`tauri-plugin-dialog`）——因为检查更新是从原生菜单/托盘
//! （Rust 侧）触发的，不经主 WebView，天然不受「远程源下 Tauri IPC 不可靠」影响。
//! **下载进度**走一个独立的原生进度窗（本机回环服务提供的内嵌 HTML），进度由 Rust 侧
//! `eval` 直接推 DOM——不依赖主窗的远程 IPC，也无需给进度窗配任何 capability。

mod cleanup;
mod download;
mod progress;
mod staging;
mod state;
#[cfg(test)]
mod tests;
use crate::brand;
use cleanup::sweep_stale_installers;
use progress::build_progress_window;
pub(crate) use progress::progress_page;
use staging::{FetchError, Mode};
use state::{begin, set_available};
pub use state::{status, subscribe, UpdateStatus};
use std::path::PathBuf;
use std::time::Duration;
use tauri::{AppHandle, Manager};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_updater::{Update, UpdaterExt};

/// Background downloads start at a random moment in this window after a release notice,
/// so the online fleet does not fetch the package from the release source at once.
const PREFETCH_SPREAD: Duration = Duration::from_secs(30 * 60);
/// A busy release source (429/503) is retried after 5–15 minutes, a bounded number of times.
const BUSY_RETRY_MIN: Duration = Duration::from_secs(5 * 60);
const BUSY_RETRY_JITTER: Duration = Duration::from_secs(10 * 60);
const BUSY_RETRIES: usize = 6;

pub fn version_message(current: &str, available: Option<&str>) -> String {
    match available {
        Some(next) => format!("当前版本：{current}\n发现新版本：{next}"),
        None => format!("当前版本：{current}\n当前平台暂无可用更新。"),
    }
}

/// A uniformly random delay below `max`, used to spread a fleet's requests over time.
pub(crate) fn jitter(max: Duration) -> Duration {
    let mut bytes = [0u8; 8];
    let _ = getrandom::getrandom(&mut bytes);
    let range = max.as_millis().max(1) as u64;
    Duration::from_millis(u64::from_le_bytes(bytes) % range)
}

async fn find_update(app: &AppHandle, update_base: &str) -> Result<Option<Update>, String> {
    let endpoint = format!(
        "{}/api/v1/desktop/latest.json?target={{{{target}}}}&arch={{{{arch}}}}",
        update_base.trim_end_matches('/')
    );
    let url = url::Url::parse(&endpoint).map_err(|e| format!("更新地址非法：{e}"))?;
    let updater = app
        .updater_builder()
        .timeout(Duration::from_secs(30))
        .configure_client(|client| {
            client
                .connect_timeout(Duration::from_secs(10))
                .read_timeout(Duration::from_secs(45))
        })
        .endpoints(vec![url])
        .and_then(|builder| builder.build())
        .map_err(|e| format!("初始化更新器失败：{e}"))?;
    let mut update = updater
        .check()
        .await
        .map_err(|e| format!("检查更新失败：{e}"))?;
    if let Some(update) = update.as_mut() {
        // The builder timeout also applies to the entire package download.
        // Full offline installers cannot be constrained to the 30s manifest budget.
        update.timeout = Some(Duration::from_secs(30 * 60));
    }
    Ok(update)
}

fn dialog(
    app: &AppHandle,
    message: String,
) -> tauri_plugin_dialog::MessageDialogBuilder<tauri::Wry> {
    app.dialog()
        .message(message)
        .title(format!("{} 更新", brand::NAME))
}

fn staging_dir(app: &AppHandle) -> Result<PathBuf, String> {
    app.path()
        .app_cache_dir()
        .map(|dir| dir.join("updates"))
        .map_err(|e| e.to_string())
}

/// Removes every staged package: no update is offered.
fn discard_staged(app: &AppHandle) {
    match staging_dir(app) {
        Ok(dir) => staging::prune(&dir, None),
        Err(error) => eprintln!("[update] {error}"),
    }
}

/// Where the offered update is staged (other offers' files are pruned), and its key there.
struct Staging {
    dir: PathBuf,
    key: String,
    config: tauri_plugin_updater::Config,
}

impl Staging {
    fn open(app: &AppHandle, update: &Update) -> Result<Self, String> {
        let dir = staging_dir(app)?;
        let key = staging::key(
            &update.version,
            update.download_url.as_str(),
            &update.signature,
        );
        staging::prune(&dir, Some(&key));
        Ok(Self {
            dir,
            key,
            config: download::config(app)?,
        })
    }

    fn ready(&self) -> Option<PathBuf> {
        staging::staged(&self.dir, &self.key)
    }

    async fn fetch(
        &self,
        update: &Update,
        mode: Mode,
        progress: impl FnMut(u64, Option<u64>),
    ) -> Result<PathBuf, FetchError> {
        let source = staging::Source {
            client: download::client(update, &self.config, matches!(mode, Mode::Background(_)))
                .map_err(FetchError::Failed)?,
            url: update.download_url.clone(),
            headers: update.headers.clone(),
            signature: &update.signature,
            public_key: &self.config.pubkey,
        };
        staging::fetch(&source, &self.dir, &self.key, mode, progress).await
    }
}

/// Checks for a release and stages its package in the background. Never asks or installs.
pub async fn prefetch(app: AppHandle, update_base: String) {
    let _stage = state::stage().lock().await;
    let mut preempted = state::preemption();
    sweep_stale_installers(&app.package_info().name);
    let update = match find_update(&app, &update_base).await {
        Ok(update) => update,
        Err(error) => return eprintln!("[update] {error}"),
    };
    set_available(update.as_ref().map(|u| u.version.clone()));
    let Some(update) = update else {
        return discard_staged(&app);
    };
    let staging = match Staging::open(&app, &update) {
        Ok(staging) => staging,
        Err(error) => return eprintln!("[update] {error}"),
    };
    if staging.ready().is_some() {
        return;
    }
    let mut delay = jitter(PREFETCH_SPREAD);
    for _ in 0..=BUSY_RETRIES {
        tokio::select! {
            _ = tokio::time::sleep(delay) => {}
            _ = preempted.changed() => return,
        }
        match staging
            .fetch(&update, Mode::Background(preempted.clone()), |_, _| {})
            .await
        {
            Ok(_) | Err(FetchError::Cancelled) => return,
            Err(FetchError::Busy) => delay = BUSY_RETRY_MIN + jitter(BUSY_RETRY_JITTER),
            Err(error) => return eprintln!("[update] 后台预下载失败：{error}"),
        }
    }
}

/// The user's update request: stops the background prefetch, asks, then installs
/// (downloading first, from where the prefetch stopped, unless the package is staged).
pub fn check_and_install(app: AppHandle, update_base: String) {
    let Some(guard) = begin() else {
        dialog(
            &app,
            format!(
                "当前版本：{}\n正在检查或安装更新，请稍候。",
                status().current_version
            ),
        )
        .show(|_| {});
        return;
    };
    state::preempt_background();
    tauri::async_runtime::spawn(async move {
        let _guard = guard;
        let _stage = state::stage().lock().await;
        sweep_stale_installers(&app.package_info().name);
        match find_update(&app, &update_base).await {
            Ok(Some(update)) => offer(&app, update).await,
            Ok(None) => {
                set_available(None);
                discard_staged(&app);
                dialog(&app, version_message(&status().current_version, None))
                    .kind(MessageDialogKind::Info)
                    .blocking_show();
            }
            Err(error) => report_err(&app, &error),
        }
    });
}

async fn offer(app: &AppHandle, update: Update) {
    let ver = update.version.clone();
    set_available(Some(ver.clone()));
    let staging = match Staging::open(app, &update) {
        Ok(staging) => staging,
        Err(error) => return report_err(app, &format!("无法准备更新目录：{error}")),
    };
    let ready = staging.ready();
    let version_info = version_message(&status().current_version, Some(&ver));
    let notes = update.body.clone().unwrap_or_default();
    let question = if ready.is_some() {
        "新版本已下载完成，是否现在安装？安装完成后应用会自动重启。"
    } else {
        "是否现在下载并更新？更新完成后应用会自动重启。"
    };
    let msg = if notes.trim().is_empty() {
        format!("{version_info}\n\n{question}")
    } else {
        format!("{version_info}\n\n{notes}\n\n{question}")
    };
    let confirmed = dialog(app, msg)
        .kind(MessageDialogKind::Info)
        .buttons(MessageDialogButtons::OkCancelCustom(
            "立即更新".into(),
            "稍后".into(),
        ))
        .blocking_show();
    if !confirmed {
        return;
    }

    // 确认后弹出独立进度窗（本地内容，eval 驱动，无需 capability）。
    let window = match build_progress_window(app, app.state::<crate::Shared>().port) {
        Ok(window) => window,
        Err(error) => return report_err(app, &format!("无法打开更新进度卡片：{error}")),
    };
    let staged = match ready {
        Some(staged) => staged,
        None => {
            // 下载进度：百分比变化或满 100ms 才刷新进度窗；续传时从已下载的量开始。
            // 服务器没给 Content-Length 时百分比为 -1（不确定态），只报已下载量。
            let progress_window = window.clone();
            let mut shown: Option<(i64, std::time::Instant)> = None;
            let fetched = staging
                .fetch(&update, Mode::Foreground, move |downloaded, total| {
                    let total = total.filter(|t| *t > 0);
                    let pct = total.map_or(-1, |t| {
                        ((downloaded as f64 / t as f64 * 100.0).floor() as i64).clamp(0, 100)
                    });
                    if shown.is_some_and(|(last, at)| {
                        last == pct && at.elapsed() < Duration::from_millis(100)
                    }) {
                        return;
                    }
                    shown = Some((pct, std::time::Instant::now()));
                    let d_mb = downloaded as f64 / 1_048_576.0;
                    let t_mb = total.unwrap_or(0) as f64 / 1_048_576.0;
                    let _ = progress_window.eval(format!(
                        "window.__set&&window.__set({pct},{d_mb:.1},{t_mb:.1})"
                    ));
                })
                .await;
            match fetched {
                Ok(staged) => staged,
                Err(error) => {
                    let _ = window.close();
                    return report_err(app, &format!("下载更新失败：{error}"));
                }
            }
        }
    };

    let finish_window = window.clone();
    let result = download::install(update, staged, staging.config.pubkey.clone(), move || {
        let _ = finish_window.eval("window.__done&&window.__done()");
    })
    .await;
    match result {
        Ok(_) => {
            // Windows 到不了这里：安装时插件拉起 NSIS 安装器后立即 `exit(0)`，
            // 进度窗随进程消失，重启由安装器的 `/R` 完成。
            #[cfg(not(windows))]
            {
                let _ = window.close();
                app.restart();
            }
        }
        Err(error) => {
            let _ = window.close();
            report_err(app, &format!("安装更新失败：{error}"));
        }
    }
}

fn report_err(app: &AppHandle, msg: &str) {
    eprintln!("[update] {msg}");
    dialog(
        app,
        format!("当前版本：{}\n\n{msg}", status().current_version),
    )
    .kind(MessageDialogKind::Error)
    .blocking_show();
}
