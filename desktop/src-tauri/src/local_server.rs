//! 桌面端托管的无 Docker 本机服务。
//!
//! Windows、macOS 与 Linux 安装包携带同版本 CE 派生树和私有 Python 运行时。
//! 这里负责离线安装、启动服务、轮询健康状态，并在桌面进程退出时回收整个进程组。
//! 运行环境位于应用本地数据目录；macOS/Linux 业务数据统一放在 ``~/.hugagent``。

use crate::local_payload::{self, PayloadPaths};
use serde::Serialize;
use std::collections::VecDeque;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::{watch, RwLock};

mod backup;
mod data;
mod installer;
mod logging;
mod managed_process;
mod process;
mod runtime_download;
use managed_process::ManagedProcess;
mod supervisor;
#[cfg(test)]
use data::migrate_legacy_data_dir;
pub use data::resolve_local_server_data_dir;
use logging::*;
#[cfg(test)]
mod tests;
pub const LOCAL_SERVER_PORT: u16 = crate::brand::LOCAL_SERVER_PORT;

/// 本机后端基址。端口是白标可配的（见 `brand.rs`），所以只能在运行时拼，不能再当常量用。
pub fn local_server_base() -> String {
    format!("http://127.0.0.1:{LOCAL_SERVER_PORT}")
}
const MAX_LOG_LINES: usize = 80;
/// A busy backend (capability sync, a long tool call) can answer `/health` late;
/// that is not an outage.
const HEALTH_PROBE_TIMEOUT_SECS: u64 = 5;
/// Consecutive failed probes before a still-running backend is reported offline.
/// One miss used to disable local chat and re-push the bridge identity.
const HEALTH_FAILURES_BEFORE_OFFLINE: u32 = 3;
/// The monitor wakes this often to notice a process exit (a cheap `try_wait`).
const HEALTH_TICK_SECS: u64 = 5;
/// While healthy, `/health` is probed this often (hung-but-alive backends);
/// after a miss it drops back to every tick until it recovers or goes offline.
const HEALTH_IDLE_PROBE_SECS: u64 = 30;
#[derive(Clone, Debug, Serialize)]
pub struct LocalServerStatus {
    pub phase: String,
    pub progress: u8,
    pub message: String,
    pub logs: Vec<String>,
    pub installed: bool,
    pub ready: bool,
    pub supported: bool,
    pub server_base: String,
}

impl Default for LocalServerStatus {
    fn default() -> Self {
        Self {
            phase: "idle".to_string(),
            progress: 0,
            message: "尚未安装本机服务".to_string(),
            logs: Vec::new(),
            installed: false,
            ready: false,
            supported: local_payload::current_target() != "unsupported",
            server_base: local_server_base(),
        }
    }
}

pub struct LocalServerManager {
    root: PathBuf,
    data_root: PathBuf,
    bundle_archive: PathBuf,
    bundle_manifest: PathBuf,
    runtime_archive: PathBuf,
    runtime_manifest: PathBuf,
    http: reqwest::Client,
    status: RwLock<LocalServerStatus>,
    /// Bumped on every status/log change; the shell pages and the SPA subscribe
    /// instead of polling.
    status_version: watch::Sender<u64>,
    /// Bumped each time this process's own status goes not-ready → ready, i.e.
    /// once per successful (re)start of the local backend. Unlike
    /// `status_version` it does not move on log lines or bridge-state changes,
    /// so consumers can tell an actual restart from unrelated UI updates.
    ready_generation: AtomicU64,
    /// PID of the child that the current `ready_generation` belongs to. A health
    /// check that fails and then recovers on the same child is not a restart: the
    /// backend kept its memory-only bridge state, so nothing needs re-pushing.
    ready_child_pid: Mutex<Option<u32>>,
    child: Mutex<Option<ManagedProcess>>,
    install_running: AtomicBool,
    shutting_down: Arc<AtomicBool>,
    start_lock: tokio::sync::Mutex<()>,
    health_monitor: AtomicBool,
    ready_cache: tokio::sync::Mutex<Option<(std::time::Instant, bool)>>,
    /// 混合架构（P2 身份桥）：桌面壳生成的桥接秘密。设置后孵化本机后端时注入
    /// `HUGAGENT_DESKTOP_BRIDGE_SECRET`（身份桥）与 `CONFIG_TOKEN`（壳持有本机
    /// 实例的控制台令牌，用于安全模型清单 / capability gateway 下发）。
    bridge_secret: std::sync::OnceLock<String>,
    /// 发布源基址：小更新包不带运行时，依赖变化时从这里下载。
    runtime_sources: std::sync::OnceLock<Vec<String>>,
}

impl LocalServerManager {
    pub fn new(
        root: PathBuf,
        data_root: PathBuf,
        bundle_archive: PathBuf,
        bundle_manifest: PathBuf,
        runtime_archive: PathBuf,
        runtime_manifest: PathBuf,
        http: reqwest::Client,
    ) -> Arc<Self> {
        let initial_status = LocalServerStatus {
            installed: local_payload::resolved_active(&root)
                .ok()
                .flatten()
                .is_some(),
            logs: tail_file(&root.join("logs").join("installer.log"), MAX_LOG_LINES),
            ..LocalServerStatus::default()
        };
        Arc::new(Self {
            root,
            data_root,
            bundle_archive,
            bundle_manifest,
            runtime_archive,
            runtime_manifest,
            http,
            status: RwLock::new(initial_status),
            status_version: watch::channel(0).0,
            ready_generation: AtomicU64::new(0),
            ready_child_pid: Mutex::new(None),
            child: Mutex::new(None),
            install_running: AtomicBool::new(false),
            shutting_down: Arc::new(AtomicBool::new(false)),
            start_lock: tokio::sync::Mutex::new(()),
            health_monitor: AtomicBool::new(false),
            ready_cache: tokio::sync::Mutex::new(None),
            bridge_secret: std::sync::OnceLock::new(),
            runtime_sources: std::sync::OnceLock::new(),
        })
    }

    /// Receiver that wakes whenever the status, logs or bridge readiness change.
    pub fn subscribe(&self) -> watch::Receiver<u64> {
        self.status_version.subscribe()
    }

    /// Something observable changed (status, logs, bridge state): wake subscribers.
    pub fn notify_changed(&self) {
        self.status_version.send_modify(|version| *version += 1);
    }

    /// How many times this process has seen the local backend become ready. A
    /// change means the backend (re)started and lost its memory-only state.
    pub fn ready_generation(&self) -> u64 {
        self.ready_generation.load(Ordering::SeqCst)
    }

    /// 设置桥接秘密（进程内只设一次；重复设置忽略）。须在首次 start 之前调用。
    pub fn set_bridge_secret(&self, secret: String) {
        let _ = self.bridge_secret.set(secret);
    }

    /// 运行时下载源（按顺序尝试）：更新源、云端地址、编译期发布源。
    pub fn set_runtime_sources<I, S>(&self, candidates: I)
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let _ = self
            .runtime_sources
            .set(runtime_download::runtime_sources(candidates));
    }

    fn data_dir(&self) -> PathBuf {
        self.data_root.clone()
    }

    /// 能力文件存储根：`local-server` 的父目录，即 Tauri 应用本地数据目录。
    fn capability_root(&self) -> PathBuf {
        self.root
            .parent()
            .map(Path::to_path_buf)
            .unwrap_or_else(|| self.root.clone())
    }

    fn node_runtime_dir(&self) -> PathBuf {
        self.root.join("tools").join("node")
    }

    fn log_path(&self) -> PathBuf {
        self.root.join("logs").join("server.log")
    }

    fn installer_log_path(&self) -> PathBuf {
        self.root.join("logs").join("installer.log")
    }

    fn pid_path(&self) -> PathBuf {
        self.root.join("server.pid")
    }

    fn executable(&self) -> PathBuf {
        local_payload::resolved_active(&self.root)
            .ok()
            .flatten()
            .map(|release| release.executable)
            .unwrap_or_else(|| self.root.join("missing-python"))
    }

    pub fn is_installed(&self) -> bool {
        local_payload::resolved_active(&self.root)
            .ok()
            .flatten()
            .is_some()
    }

    pub fn needs_install(&self) -> bool {
        local_payload::needs_install(&self.payload_paths())
    }

    fn payload_paths(&self) -> PayloadPaths<'_> {
        PayloadPaths {
            root: &self.root,
            source_archive: &self.bundle_archive,
            source_manifest: &self.bundle_manifest,
            runtime_archive: &self.runtime_archive,
            runtime_manifest: &self.runtime_manifest,
        }
    }

    /// Ready as reported by this process's own start routine. Unlike a bare
    /// `/health` probe it is never true for a leftover server that
    /// `start_server` is about to reclaim.
    pub async fn reported_ready(&self) -> bool {
        self.status.read().await.ready
    }

    /// The status as the supervisor maintains it. No probe here: the health
    /// monitor owns readiness, so a single missed `/health` (which it tolerates)
    /// is never pushed to the webview as a disconnect, and status frames do not
    /// each cost an extra local round trip.
    pub async fn snapshot(&self) -> LocalServerStatus {
        self.status.read().await.clone()
    }

    async fn update(&self, phase: &str, progress: u8, message: impl Into<String>) {
        let mut status = self.status.write().await;
        status.phase = phase.to_string();
        status.progress = progress.min(100);
        status.message = message.into();
        if phase == "ready" {
            status.installed = true;
        }
        let was_ready = status.ready;
        status.ready = phase == "ready";
        // A not-ready → ready transition on a new child: the backend just
        // (re)started. The same child coming back after missed health checks kept
        // its state. Without a known child (tests, adopted listener) every edge counts.
        if !was_ready && status.ready && self.record_ready_child() {
            self.ready_generation.fetch_add(1, Ordering::SeqCst);
        }
        drop(status);
        self.notify_changed();
    }

    /// Remember which child just became ready; true when it is not the one the
    /// current generation already belongs to.
    fn record_ready_child(&self) -> bool {
        let pid = self
            .child
            .lock()
            .ok()
            .and_then(|child| child.as_ref().map(ManagedProcess::id));
        let Ok(mut recorded) = self.ready_child_pid.lock() else {
            return true;
        };
        let restarted = pid.is_none() || *recorded != pid;
        *recorded = pid;
        restarted
    }

    async fn append_log(&self, line: impl Into<String>) {
        let line = line.into();
        if line.trim().is_empty() {
            return;
        }
        let installer_log_path = self.installer_log_path();
        if let Some(parent) = installer_log_path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Ok(mut file) = OpenOptions::new()
            .create(true)
            .append(true)
            .open(installer_log_path)
        {
            let _ = writeln!(file, "{line}");
        }
        let mut status = self.status.write().await;
        let mut logs: VecDeque<String> = status.logs.drain(..).collect();
        logs.push_back(line);
        while logs.len() > MAX_LOG_LINES {
            logs.pop_front();
        }
        status.logs = logs.into_iter().collect();
        drop(status);
        self.notify_changed();
    }

    pub async fn is_ready(&self) -> bool {
        let mut cache = self.ready_cache.lock().await;
        if let Some((at, ready)) = *cache {
            if at.elapsed() < Duration::from_secs(1) {
                return ready;
            }
        }
        let ready = self.probe_ready().await;
        *cache = Some((std::time::Instant::now(), ready));
        ready
    }

    async fn probe_ready(&self) -> bool {
        self.probe_health().await.is_ok()
    }

    /// One `/health` round trip; the error says why it failed so the health
    /// monitor can log it.
    async fn probe_health(&self) -> Result<(), String> {
        let target = format!("{}/health", local_server_base());
        let response = self
            .http
            .get(target)
            .timeout(Duration::from_secs(HEALTH_PROBE_TIMEOUT_SECS))
            .send()
            .await
            .map_err(|error| {
                if error.is_timeout() {
                    format!("超过 {HEALTH_PROBE_TIMEOUT_SECS} 秒未响应")
                } else if error.is_connect() {
                    "无法连接".to_string()
                } else {
                    format!("请求失败：{error}")
                }
            })?;
        let status = response.status();
        if !status.is_success() {
            return Err(format!("HTTP {status}"));
        }
        let service = response
            .json::<serde_json::Value>()
            .await
            .ok()
            .and_then(|body| {
                body.get("service")
                    .and_then(|value| value.as_str())
                    .map(str::to_owned)
            });
        if service.as_deref() == Some(crate::brand::LOCAL_SERVICE_NAME) {
            Ok(())
        } else {
            Err("响应不是本机服务".to_string())
        }
    }
}
