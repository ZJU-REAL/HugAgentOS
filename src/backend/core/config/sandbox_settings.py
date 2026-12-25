"""Environment-backed configuration values."""
from __future__ import annotations
from dataclasses import dataclass, field
from .environment import _env, bool_setting, int_setting, str_setting

@dataclass(frozen=True)
class SandboxSettings:
    """Sandbox provider configuration.

    ``SANDBOX_PROVIDER`` switches the underlying execution environment:
    - ``script_runner`` (default): built-in Docker container + setrlimit subprocess
    - ``opensandbox``: Alibaba OpenSandbox (Docker container + persistent Jupyter context)
    - ``cube``: Tencent CubeSandbox (external E2B-compatible MicroVM node)
    """

    provider: str = field(
        default_factory=lambda: _env("SANDBOX_PROVIDER", "script_runner").strip().lower()
    )

    # script_runner sidecar; the default is the compose service name, not the container name.
    runner_url: str = str_setting("SANDBOX_RUNNER_URL", "http://script-runner:8900")
    enabled: bool = bool_setting("SANDBOX_TOOLS_ENABLED", False)
    file_transfer_timeout_s: int = int_setting("SANDBOX_FILE_TRANSFER_TIMEOUT_S", 120)
    # The one lifetime parameter for sandboxes (seconds), shared by every provider:
    # server-side TTL, the idle snapshot-then-release threshold and the keepalive
    # interval all derive from it, so none can reclaim a chat sandbox before the
    # others have snapshotted it.
    idle_ttl_s: int = int_setting("SANDBOX_IDLE_TTL_S", 3600, minimum=60)
    # Per-sandbox resource limits for Kubernetes workers (e.g. "1", "500m" / "1Gi").
    cpu: str = str_setting("SANDBOX_CPU", strip=True)
    memory: str = str_setting("SANDBOX_MEMORY", strip=True)
    artifact_max_bytes: int = int_setting(
        "SANDBOX_ARTIFACT_MAX_BYTES", 100 * 1024 * 1024, minimum=1
    )

    # opensandbox
    opensandbox_domain: str = str_setting("OPENSANDBOX_DOMAIN", "http://opensandbox:8080")
    opensandbox_api_key: str = str_setting("OPENSANDBOX_API_KEY")
    opensandbox_image: str = str_setting("OPENSANDBOX_IMAGE", "opensandbox/code-interpreter:v1.0.2")
    opensandbox_ready_timeout_s: int = int_setting("OPENSANDBOX_READY_TIMEOUT_S", 90)
    opensandbox_request_timeout_s: int = int_setting("OPENSANDBOX_REQUEST_TIMEOUT_S", 120)
    # Connect straight to sandbox-<id>:44772 instead of through the OpenSandbox
    # server's proxy (which adds ~3s of buffering per request). Needs backend and
    # sandbox containers on one docker network; a one-time probe at creation falls
    # back to the proxy when unreachable.
    opensandbox_direct_execd_enabled: bool = bool_setting("OPENSANDBOX_DIRECT_EXECD", True)
    # Build the proxy endpoint locally instead of asking GET /endpoints/{port}
    # (~3.3s server-side, called twice per creation). Only in insecure mode (empty
    # api_key): with a key the server may add auth/routing headers to the endpoint
    # that cannot be replicated locally.
    opensandbox_endpoint_fastpath_enabled: bool = bool_setting(
        "OPENSANDBOX_ENDPOINT_FASTPATH", True
    )
    # Warm pool: each bucket is filled to min_idle right after process startup.
    opensandbox_pool_jupyter_min_idle: int = int_setting("OPENSANDBOX_POOL_JUPYTER_MIN_IDLE", 2)
    opensandbox_pool_jupyter_max_idle: int = int_setting("OPENSANDBOX_POOL_JUPYTER_MAX_IDLE", 3)
    # Deployment-wide sandbox capacity, enforced by the backend admission ledger
    # (core/sandbox/providers/opensandbox/admission.py) across all workers.
    opensandbox_pool_max_total: int = int_setting("OPENSANDBOX_POOL_MAX_TOTAL", 20)
    # Concurrent controller creations, protecting the Docker daemon.
    opensandbox_create_concurrency: int = int_setting("OPENSANDBOX_CREATE_CONCURRENCY", 4)
    # How long an interactive creation waits for a free slot before reporting
    # that capacity is exhausted. Pre-warm never waits.
    opensandbox_admission_wait_s: int = int_setting("OPENSANDBOX_ADMISSION_WAIT_S", 30)
    # Slots pre-warm may never take, so a warm pool cannot crowd out users.
    opensandbox_user_headroom: int = int_setting("OPENSANDBOX_USER_HEADROOM", 2)
    # Timeout (seconds) of the liveness probe before an idle sandbox leaves the pool.
    # Unreachable does not delete it: acquire or the next round handles that
    # (_OpenSandboxSessionMixin._probe_pooled_sandbox_alive).
    opensandbox_pool_liveness_probe_timeout_s: int = int_setting(
        "OPENSANDBOX_POOL_LIVENESS_PROBE_TIMEOUT_S", 5
    )
    # ─── Snapshot persistence (see internal design docs) ─────────────
    # Snapshot park/restore + background worker; when off, a reaped idle sandbox is lost
    # and bash returns 404 on reconnect.
    opensandbox_snapshot_enabled: bool = bool_setting("OPENSANDBOX_SNAPSHOT_ENABLED", True)
    # Days a snapshot is kept; the GC worker deletes expired ones (DB row + opensandbox side).
    opensandbox_snapshot_retention_days: int = int_setting("OPENSANDBOX_SNAPSHOT_RETENTION_DAYS", 7)
    # Hard safety against the agent accidentally modifying the user's private drive:
    # Write/Edit/Delete/Move on /myspace need out-of-band user confirmation, and
    # non-interactive mode (sub-agent) rejects writes outright. false leaves only the
    # trusted-path soft constraint.
    myspace_write_confirm: bool = bool_setting("MYSPACE_WRITE_CONFIRM", True)

    # The same confirmation gate for cron-task changes made through the automation
    # plugin (automation_task MCP) in web interactive chats; channel (IM bot) runs and
    # non-interactive modes (sub-agent/plan execution/scheduler-triggered) skip it.
    automation_write_confirm: bool = bool_setting("AUTOMATION_WRITE_CONFIRM", True)

    # Host-visible storage root used for local file volumes.
    opensandbox_host_storage_path: str = str_setting("HOST_STORAGE_PATH", strip=True)

    # ─── Per-user credential volumes of the CLI plugins ───────────────────
    # Each CLI runs inside the sandbox under the current user's own identity; its login
    # state lives on a per-user bind-mount volume that survives across sessions. These
    # are architecture switches; app ids/secrets are operational config in the Config
    # admin panel (system-config keys), not in .env/compose.

    # dws (DingTalk): OAuth in ~/.dws + ~/.local/share/dws-cli, app config in dingtalk.*
    # keys. See internal design docs.
    dws_creds_bind_mount_enabled: bool = bool_setting("DWS_CREDS_BIND_MOUNT_ENABLED", True)

    # lark-cli (Feishu): encrypted OAuth files in ~/.lark-cli + ~/.local/share/lark-cli
    # (including master.key), app config in lark.* keys. See
    # internal design docs.
    lark_creds_bind_mount_enabled: bool = bool_setting("LARK_CREDS_BIND_MOUNT_ENABLED", True)

    # himalaya (email): IMAP/SMTP app passwords in ~/.config/himalaya/config.toml. The
    # mailbox is user-provided and written there by the backend, never in system config
    # or .env. See internal design docs.
    email_creds_bind_mount_enabled: bool = bool_setting("EMAIL_CREDS_BIND_MOUNT_ENABLED", True)

    # openyida (Yida): plain cookie files under ~/yida-workspace/.cache. Login completes
    # inside the chat (openyida login --agent-qr, scanned with DingTalk), so there is no
    # backend login, DB connection table or system-config key.
    yida_creds_bind_mount_enabled: bool = bool_setting("YIDA_CREDS_BIND_MOUNT_ENABLED", True)

    # cube (Tencent CubeSandbox, E2B-compatible MicroVM on an external node)
    cube_api_url: str = str_setting("CUBE_API_URL", "http://cube-node:38473")
    cube_api_key: str = str_setting("CUBE_API_KEY")
    # Data-plane domain, with a port when cube-proxy is not on 443; the SDK builds
    # https://{port}-{id}.{domain} from it.
    cube_api_sandbox_domain: str = str_setting("CUBE_API_SANDBOX_DOMAIN", "cube.app:38573")
    # Required by CubeSandbox to create a sandbox.
    cube_template: str = str_setting("CUBE_TEMPLATE", strip=True)
    cube_request_timeout_s: int = int_setting("CUBE_REQUEST_TIMEOUT_S", 120)
    # mkcert rootCA bundle (in-container path), injected as SSL_CERT_FILE so the SDK trusts it.
    cube_ca_bundle: str = str_setting("CUBE_CA_BUNDLE", strip=True)
    # Warm-pool target, refilled in the background on startup and after each take so a
    # session's first run skips the MicroVM cold start (~10s). <=0 disables the pool.
    cube_pool_min_idle: int = int_setting("CUBE_POOL_MIN_IDLE", 2)
    # Owner tag written into metadata["hugagent-owner"]. CubeMaster (MVP) ignores the
    # sandbox TTL, so sandboxes orphaned by a backend restart linger; the startup sweep
    # finds this environment's own by this tag. Environments sharing a cube node must
    # **each set a unique value** or the sweep kills the others' sandboxes. Empty:
    # metadata says "backend" and the sweep is **disabled** (safe on shared nodes).
    cube_owner_tag: str = str_setting("CUBE_OWNER_TAG", strip=True)

    # ─── Skill push ───────────────────────────────────────────────────────
    # Skills are pushed on demand as one tar, extracted inside the sandbox. Pre-push
    # sends enabled skills in the background when a session first binds a warm sandbox,
    # hidden behind the first LLM turn; skills above max_mb stay on demand so text-only
    # sessions do not pay for them.
    cube_skill_prepush: bool = bool_setting("CUBE_SKILL_PREPUSH", True)
    cube_skill_prepush_max_mb: int = int_setting("CUBE_SKILL_PREPUSH_MAX_MB", 20)
    cube_skill_prepush_concurrency: int = int_setting("CUBE_SKILL_PREPUSH_CONCURRENCY", 3)

    # ─── Cube remote template rebuild ("Sandbox deps → App deps" when provider=cube) ──
    # Builds on the cube node over ssh, then swaps in the new template id and writes it
    # back to .env (features/sandbox_ops/cube_template.py). An empty host means not
    # configured: the rebuild endpoint errors out and points to the manual path.
    cube_node_ssh_host: str = field(
        default_factory=lambda: _env("CUBE_NODE_SSH_HOST", _env("CUBE_NODE_IP", "")).strip()
    )
    cube_node_ssh_port: int = int_setting("CUBE_NODE_SSH_PORT", 22)
    cube_node_ssh_user: str = str_setting("CUBE_NODE_SSH_USER", "root", strip=True)
    # In-container private key path (host key mounted read-only); empty = default ssh key chain.
    cube_node_ssh_key: str = str_setting("CUBE_NODE_SSH_KEY", strip=True)
    # Build context on the node: the Dockerfile and dependency manifests are scp'd flat
    # into it; the src tree is rsync'd on first deployment.
    cube_build_ctx_dir: str = str_setting("CUBE_BUILD_CTX_DIR", "/opt/cube-build", strip=True)
    cube_build_image_tag: str = str_setting(
        "CUBE_BUILD_IMAGE_TAG", "hugagent-cube-sandbox:latest", strip=True
    )
    cube_build_registry: str = str_setting("CUBE_BUILD_REGISTRY", "127.0.0.1:5000", strip=True)
    # create-from-image parameters, aligned with the existing READY template.
    cube_build_writable_layer: str = str_setting("CUBE_BUILD_WRITABLE_LAYER", "8Gi", strip=True)
    cube_build_cpu: int = int_setting("CUBE_BUILD_CPU", 2000)
    cube_build_memory: int = int_setting("CUBE_BUILD_MEMORY", 4000)
    # Comma-separated.
    cube_build_expose_ports: str = str_setting("CUBE_BUILD_EXPOSE_PORTS", "49983,49999", strip=True)
    cube_build_probe_port: int = int_setting("CUBE_BUILD_PROBE_PORT", 49999)
    cube_build_probe_path: str = str_setting("CUBE_BUILD_PROBE_PATH", "/health", strip=True)
    # Separate ceilings for build and registration (seconds).
    cube_build_timeout_s: int = int_setting("CUBE_BUILD_TIMEOUT_S", 1800)
    cube_build_register_timeout_s: int = int_setting("CUBE_BUILD_REGISTER_TIMEOUT_S", 900)
