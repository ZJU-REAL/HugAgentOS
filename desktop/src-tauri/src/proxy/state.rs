use super::transport::is_same_origin;
use super::ProxyState;
use crate::config::ProvisionMode;
use crate::local_server::LocalServerStatus;
use axum::extract::ws::{Message, WebSocketUpgrade};
use axum::extract::Query;
use axum::extract::State;
use axum::http::HeaderMap;
use axum::http::StatusCode;
use axum::response::sse::Event;
use axum::response::sse::KeepAlive;
use axum::response::sse::Sse;
use axum::response::IntoResponse;
use axum::response::Response;
use axum::Json;
use futures_util::{SinkExt, Stream, StreamExt};
use std::convert::Infallible;
#[derive(serde::Serialize)]
pub(super) struct SetupStatus {
    #[serde(flatten)]
    service: LocalServerStatus,
    active_local: bool,
    current_server_base: String,
    /// 本机后端基址（端口由构建期品牌配置决定）。前端为「本机站点」生成对外链接时用，
    /// 避免把随启动变化的反代随机端口写进可分享的 URL。
    local_server_base: String,
    provision_mode: ProvisionMode,
    /// 本机模式：壳持有已保存的会话，就绪后直接进入应用，不跳登录卡片。
    has_session: bool,
    /// 启动时壳还在向本机服务校验这份会话；结论由壳导航，进度页只等待。
    session_restoring: bool,
    /// 双模式：云端身份 / 模型拓扑是否已推到本机执行面。
    bridge: crate::hybrid::BridgeSync,
    update: crate::update::UpdateStatus,
}

pub(super) async fn setup_status_value(state: &ProxyState) -> SetupStatus {
    SetupStatus {
        service: state.local_server.snapshot().await,
        active_local: state.active_local,
        current_server_base: state.server_base.clone(),
        local_server_base: state.local_base.clone(),
        provision_mode: state.provision_mode.clone(),
        has_session: state.session.token().await.is_some(),
        session_restoring: state
            .session
            .restoring
            .load(std::sync::atomic::Ordering::SeqCst),
        bridge: state.session.snapshot().await.bridge,
        update: crate::update::status(),
    }
}

pub(super) async fn setup_status(State(state): State<ProxyState>) -> Json<SetupStatus> {
    Json(setup_status_value(&state).await)
}

#[derive(serde::Deserialize, Default)]
pub(super) struct EventsQuery {
    /// `1`: include the installer log tail (setup page only). The SPA never shows
    /// it, so its frames leave the 80 lines out and log-only changes send nothing.
    #[serde(default)]
    logs: Option<String>,
}

/// 状态推送：本机服务安装/启动进度与桥接就绪一有变化就推一帧完整状态。
/// 进度页与 SPA 订阅它，不再定时轮询。内容与上一帧相同就不发。
pub(super) async fn desktop_events(
    State(state): State<ProxyState>,
    Query(query): Query<EventsQuery>,
) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    let with_logs = query.logs.as_deref() == Some("1");
    let stream = status_frames(state, with_logs)
        .map(|data| Ok::<_, Infallible>(Event::default().data(data)));
    Sse::new(stream).keep_alive(KeepAlive::default())
}

/// The same frames over a WebSocket, for the SPA: the window's HTTP/1.1 origin allows
/// six connections, and a WebSocket does not take one of them the way SSE does.
pub(super) async fn desktop_events_socket(
    State(state): State<ProxyState>,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    // Pages of any site may open a WebSocket here: only this window's own page may listen.
    if !is_same_origin(
        &headers,
        state.bound_port.load(std::sync::atomic::Ordering::Relaxed),
    ) {
        return (StatusCode::FORBIDDEN, "Cross-origin request rejected").into_response();
    }
    ws.on_upgrade(move |socket| async move {
        let (mut send, mut receive) = socket.split();
        let mut frames = std::pin::pin!(status_frames(state, false));
        let every = std::time::Duration::from_secs(15);
        let mut ping = tokio::time::interval_at(tokio::time::Instant::now() + every, every);
        loop {
            tokio::select! {
                frame = frames.next() => match frame {
                    Some(data) => if send.send(Message::Text(data)).await.is_err() { break },
                    None => break,
                },
                message = receive.next() => match message {
                    Some(Ok(Message::Close(_))) | Some(Err(_)) | None => break,
                    _ => {}
                },
                // Finds a page that went away without closing, like the SSE keep-alive.
                _ = ping.tick() => if send.send(Message::Ping(Vec::new())).await.is_err() { break },
            }
        }
    })
}

/// Serialized full status, one per change; a frame equal to the previous one is skipped.
fn status_frames(state: ProxyState, with_logs: bool) -> impl Stream<Item = String> {
    let receiver = state.local_server.subscribe();
    let updates = crate::update::subscribe();
    futures_util::stream::unfold(
        (
            state,
            receiver,
            updates,
            None::<SetupStatus>,
            None::<String>,
        ),
        move |(state, mut receiver, mut updates, mut cached, last)| async move {
            loop {
                let service_changed = if cached.is_some() {
                    tokio::select! {
                        result = receiver.changed() => { result.ok()?; true },
                        result = updates.changed() => { result.ok()?; false },
                    }
                } else {
                    true
                };
                // 更新版本/busy 变化只替换内存中的更新字段，不重读服务状态。
                let mut status = if service_changed {
                    setup_status_value(&state).await
                } else {
                    cached.take()?
                };
                if !with_logs {
                    status.service.logs.clear();
                }
                status.update = updates.borrow_and_update().clone();
                let data = serde_json::to_string(&status).ok()?;
                cached = Some(status);
                if last.as_deref() == Some(data.as_str()) {
                    continue;
                }
                return Some((data.clone(), (state, receiver, updates, cached, Some(data))));
            }
        },
    )
}

pub(super) async fn start_local_install(
    State(state): State<ProxyState>,
    headers: HeaderMap,
) -> Response {
    if !is_same_origin(
        &headers,
        state.bound_port.load(std::sync::atomic::Ordering::Relaxed),
    ) {
        return (StatusCode::FORBIDDEN, "Cross-origin request rejected").into_response();
    }
    state.local_server.prepare_in_background();
    setup_status(State(state)).await.into_response()
}
