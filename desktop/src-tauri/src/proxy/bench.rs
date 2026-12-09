//! End-to-end checks of the `/api` forwarding path against a real upstream socket.
//! The `#[ignore]` cases are measurements, run with
//! `cargo test --lib proxy::bench -- --ignored --nocapture`.
use super::transport::proxy_handler;
use super::ProxyState;
use axum::{
    body::Body,
    http::{header, HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{any, get},
    Router,
};
use std::{sync::Arc, time::Duration, time::Instant};

const ORIGIN: &str = "origin";

fn state(server_base: String) -> (ProxyState, Arc<tempfile::TempDir>) {
    let dir = Arc::new(tempfile::tempdir().unwrap());
    let base = dir.path();
    let local_server = crate::local_server::LocalServerManager::new(
        base.join("installed"),
        base.join("data"),
        base.join("server-ce.zip"),
        base.join("server-ce-manifest.json"),
        base.join("runtime-core.tar.gz"),
        base.join("runtime-manifest.json"),
        reqwest::Client::new(),
    );
    let (zoom_tx, _) = tokio::sync::mpsc::unbounded_channel();
    let state = ProxyState {
        session: Arc::new(crate::session_state::SessionState::new(Some("tok".into()))),
        device_login: Arc::new(crate::device_login::Login::default()),
        http: reqwest::Client::builder().no_proxy().build().unwrap(),
        insecure_tls: false,
        server_base,
        cookie_name: "jx_session".into(),
        local_server,
        active_local: false,
        provision_mode: crate::config::ProvisionMode::CloudOnly,
        init_mode_prefill: crate::config::ProvisionMode::CloudOnly,
        cloud_server_base: String::new(),
        local_base: String::new(),
        hybrid_local: false,
        zoom_tx,
        bridge_secret: "secret".into(),
        bound_port: Arc::new(std::sync::atomic::AtomicU16::new(0)),
    };
    (state, dir)
}

async fn serve(app: Router) -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    base
}

/// The desktop proxy in front of `upstream`; returns its base URL and origin header.
async fn proxy(upstream: String) -> (String, String, Arc<tempfile::TempDir>) {
    let (state, dir) = state(upstream);
    let port = state.bound_port.clone();
    let app = Router::new()
        .route("/api/*rest", any(proxy_handler))
        .with_state(state);
    let base = serve(app).await;
    let bound: u16 = base.rsplit(':').next().unwrap().parse().unwrap();
    port.store(bound, std::sync::atomic::Ordering::Relaxed);
    (base, format!("http://127.0.0.1:{bound}"), dir)
}

fn json_payload() -> String {
    // Shaped like a chat-history page: repetitive keys, mixed text.
    let items: Vec<_> = (0..2000)
        .map(|i| {
            serde_json::json!({
                "id": format!("msg-{i:06}"),
                "role": if i % 2 == 0 { "user" } else { "assistant" },
                "created_at": "2026-12-08T10:00:00Z",
                "content": format!("第 {i} 条消息：the quick brown fox jumps over the lazy dog"),
                "tool_calls": [],
            })
        })
        .collect();
    serde_json::json!({"code": 0, "data": items}).to_string()
}

fn gzip(raw: &[u8]) -> Vec<u8> {
    use std::io::Write;
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::new(6));
    encoder.write_all(raw).unwrap();
    encoder.finish().unwrap()
}

/// Upstream that behaves like the production nginx: JSON is gzip-compressed when
/// the client offers gzip, event streams never are.
fn upstream_app() -> Router {
    let payload = Arc::new(json_payload());
    let compressed = Arc::new(gzip(payload.as_bytes()));
    Router::new()
        .route(
            "/api/small",
            get(|| async { r#"{"code":0,"data":{"ok":true}}"# }),
        )
        .route(
            "/api/history",
            get(move |headers: HeaderMap| {
                let payload = payload.clone();
                let compressed = compressed.clone();
                async move {
                    let gzip_ok = headers
                        .get(header::ACCEPT_ENCODING)
                        .and_then(|v| v.to_str().ok())
                        .is_some_and(|v| v.contains("gzip"));
                    if gzip_ok {
                        (
                            [
                                (header::CONTENT_TYPE, "application/json"),
                                (header::CONTENT_ENCODING, "gzip"),
                                (header::VARY, "Accept-Encoding"),
                            ],
                            compressed.to_vec(),
                        )
                            .into_response()
                    } else {
                        (
                            [(header::CONTENT_TYPE, "application/json")],
                            payload.to_string(),
                        )
                            .into_response()
                    }
                }
            }),
        )
        .route(
            "/api/stream",
            get(|| async {
                let events = futures_util::stream::unfold(0u32, |i| async move {
                    if i >= 3 {
                        return None;
                    }
                    if i > 0 {
                        tokio::time::sleep(Duration::from_millis(300)).await;
                    }
                    Some((
                        Ok::<_, std::convert::Infallible>(format!("data: {i}\n\n")),
                        i + 1,
                    ))
                });
                Response::builder()
                    .status(StatusCode::OK)
                    .header(header::CONTENT_TYPE, "text/event-stream")
                    .body(Body::from_stream(events))
                    .unwrap()
            }),
        )
}

/// A client that never decodes, so it sees exactly the bytes on the wire.
fn raw_client() -> reqwest::Client {
    reqwest::Client::builder().no_proxy().build().unwrap()
}

#[tokio::test]
async fn compressed_api_responses_pass_through_untouched() {
    let upstream = serve(upstream_app()).await;
    let (proxy, origin, _dir) = proxy(upstream).await;
    let client = raw_client();
    let response = client
        .get(format!("{proxy}/api/history"))
        .header(ORIGIN, &origin)
        .header(header::ACCEPT_ENCODING, "gzip, deflate, br")
        .send()
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    assert_eq!(response.headers()[header::CONTENT_ENCODING], "gzip");
    let body = response.bytes().await.unwrap();
    let mut decoded = String::new();
    std::io::Read::read_to_string(&mut flate2::read::GzDecoder::new(&body[..]), &mut decoded)
        .unwrap();
    assert_eq!(decoded, json_payload());

    // A client that offers nothing still gets identity bytes.
    let response = client
        .get(format!("{proxy}/api/history"))
        .header(ORIGIN, &origin)
        .send()
        .await
        .unwrap();
    assert!(response.headers().get(header::CONTENT_ENCODING).is_none());
    assert_eq!(response.text().await.unwrap(), json_payload());
}

#[tokio::test]
async fn event_streams_still_arrive_frame_by_frame() {
    let upstream = serve(upstream_app()).await;
    let (proxy, origin, _dir) = proxy(upstream).await;
    let started = Instant::now();
    let mut response = raw_client()
        .get(format!("{proxy}/api/stream"))
        .header(ORIGIN, &origin)
        .header(header::ACCEPT_ENCODING, "gzip, deflate, br")
        .send()
        .await
        .unwrap();
    let first = response.chunk().await.unwrap().unwrap();
    assert_eq!(&first[..], b"data: 0\n\n");
    // The upstream needs 600 ms for the whole stream; the first frame must not wait for it.
    assert!(
        started.elapsed() < Duration::from_millis(250),
        "{:?}",
        started.elapsed()
    );
}

fn percentile(samples: &mut [Duration], p: f64) -> Duration {
    samples.sort();
    samples[((samples.len() as f64 - 1.0) * p).round() as usize]
}

async fn time_requests(
    client: &reqwest::Client,
    url: &str,
    origin: &str,
    n: usize,
) -> Vec<Duration> {
    let mut samples = Vec::with_capacity(n);
    for _ in 0..n {
        let started = Instant::now();
        let response = client.get(url).header(ORIGIN, origin).send().await.unwrap();
        assert!(response.status().is_success());
        response.bytes().await.unwrap();
        samples.push(started.elapsed());
    }
    samples
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
#[ignore = "measurement"]
async fn measure_proxy_overhead() {
    let upstream = serve(upstream_app()).await;
    let (proxy, origin, _dir) = proxy(upstream.clone()).await;
    let client = raw_client();
    for path in ["/api/small", "/api/history"] {
        // Warm both connection pools.
        time_requests(&client, &format!("{upstream}{path}"), &origin, 50).await;
        time_requests(&client, &format!("{proxy}{path}"), &origin, 50).await;
        let mut direct = time_requests(&client, &format!("{upstream}{path}"), &origin, 2000).await;
        let mut proxied = time_requests(&client, &format!("{proxy}{path}"), &origin, 2000).await;
        println!(
            "{path}: direct p50 {:?} p99 {:?} | proxied p50 {:?} p99 {:?}",
            percentile(&mut direct, 0.5),
            percentile(&mut direct, 0.99),
            percentile(&mut proxied, 0.5),
            percentile(&mut proxied, 0.99),
        );
    }
    // Bytes the upstream link carries for one history page, as WebKit asks for it.
    let wire = client
        .get(format!("{proxy}/api/history"))
        .header(ORIGIN, &origin)
        .header(header::ACCEPT_ENCODING, "gzip, deflate, br")
        .send()
        .await
        .unwrap()
        .bytes()
        .await
        .unwrap()
        .len();
    println!(
        "/api/history bytes to webview: {wire} (identity {})",
        json_payload().len()
    );
}

/// Against a real deployment: `HG_BENCH_BASE=http://localhost:3002 HG_BENCH_PATH=/api/openapi.json`.
#[tokio::test]
#[ignore = "measurement against a running server"]
async fn measure_real_server_transfer() {
    let Ok(base) = std::env::var("HG_BENCH_BASE") else {
        return;
    };
    let path = std::env::var("HG_BENCH_PATH").unwrap_or_else(|_| "/api/openapi.json".into());
    let (proxy, origin, _dir) = proxy(base).await;
    let client = raw_client();
    for _ in 0..3 {
        let started = Instant::now();
        let response = client
            .get(format!("{proxy}{path}"))
            .header(ORIGIN, &origin)
            .header(header::ACCEPT_ENCODING, "gzip, deflate, br")
            .send()
            .await
            .unwrap();
        let encoding = response
            .headers()
            .get(header::CONTENT_ENCODING)
            .map(|v| v.to_str().unwrap().to_string());
        let size = response.bytes().await.unwrap().len();
        println!(
            "{path}: {size} bytes, encoding {encoding:?}, {:?}",
            started.elapsed()
        );
    }
}
