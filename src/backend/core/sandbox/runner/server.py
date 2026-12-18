"""
Skill script execution sidecar service.

Receives HTTP requests from the backend and executes predefined scripts in a
restricted subprocess. This service runs in a separate container with no
database/Redis/API-key access.
"""

import asyncio
import base64
import hmac
import logging
import mimetypes
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("script-runner")

from core.sandbox.workspace import paths
from core.sandbox.workspace.paths import session_root

from .process_runtime import spawn_subprocess
from .process_runtime import subprocess_nproc_limit as _subprocess_nproc_limit
from .runtime_tools import resolve_bash_executable as _resolve_bash_executable
from .runtime_tools import windows_tool_path_entries

# 与后端共享的密钥。这个服务以当前用户身份执行任意命令，本机形态下又监听在回环口上
# ——同机任何进程（包括刚被 OS 沙箱关起来的那条命令）都够得着。没有它，调用方只要不带
# sandbox_launch 再调一次 /processes/start，就能拿到一个完全不受约束的子进程。
_AUTH_TOKEN = (os.getenv("SANDBOX_RUNNER_TOKEN") or "").strip()


def _require_token(request: Request) -> None:
    if not _AUTH_TOKEN:
        return
    header = request.headers.get("authorization") or ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(value.strip(), _AUTH_TOKEN):
        raise HTTPException(status_code=401, detail="unauthorized")


app = FastAPI(
    title="HugAgentOS Script Runner",
    docs_url=None,
    redoc_url=None,
    # 没有对外契约要发布；发布了反而等于给同机的探测者一份端点清单。
    openapi_url=None,
    dependencies=[Depends(_require_token)],
)

# ── Configuration ──
# Workspace root. In the Docker sidecar this stays the container-absolute
# ``/workspace`` (a mounted tmpfs). In the no-Docker local profile the runner is
# a plain host subprocess, so the CLI points it at a real host dir such as
# ``~/.hugagent/workspace`` via ``SCRIPT_RUNNER_WORKSPACE``. Everything under here
# is created on first use; ``.sessions/<hash>`` is the per-conversation boundary
# and ``_validate_workspace_path`` confines file API access to that directory.
# Skills reach this container as two read-only mounts (see docker-compose.yml):
# the shared tree, and the root holding every user's per-user view. A session
# gets its own user's view linked in as ``<workspace>/skills``.
MAX_SCRIPT_SIZE = 512 * 1024  # 512KB
# Same env var and default as settings.sandbox.artifact_max_bytes
# (core/config/sandbox_settings.py); the runner process does not load settings.
MAX_ARTIFACT_EXPORT_BYTES = max(
    1, int(os.getenv("SANDBOX_ARTIFACT_MAX_BYTES", str(100 * 1024 * 1024)))
)


def _is_local() -> bool:
    return os.getenv("DEPLOY_PROFILE", "").strip().lower() == "local"


def _workspace_rules():
    from . import desktop_workspace, sandbox_workspace

    return desktop_workspace if _is_local() else sandbox_workspace


def _validate_session_id(session_id: str) -> str:
    """Validate a logical conversation id before deriving its opaque path key."""
    value = (session_id or "").strip()
    if not value:
        raise HTTPException(400, "session_id 不能为空")
    if len(value) > 512:
        raise HTTPException(400, "session_id 过长")
    return value


def _session_workspace(
    session_id: str,
    *,
    create: bool = False,
    user_id: Optional[str] = None,
    capability_view_key: Optional[str] = None,
) -> Path:
    """Return the durable filesystem root owned by one conversation session."""
    value = _validate_session_id(session_id)
    workspace = Path(session_root(paths.WORKSPACE, value))
    if create:
        workspace.mkdir(parents=True, exist_ok=True)
        if user_id:
            _validate_user_id(user_id)
        _workspace_rules().prepare_workspace(
            workspace,
            paths.WORKSPACE,
            user_id,
            capability_view_key,
        )
    return workspace


_BASH_EXECUTABLE = _resolve_bash_executable()

INTERPRETERS = {
    # Use the running venv on local Windows/macOS/Linux installations.  A bare
    # ``python3`` is not installed on a standard Windows machine.
    "python": [sys.executable, "-u"],
    "bash": [_BASH_EXECUTABLE or "hugagent-git-bash-not-installed"],
    "javascript": [shutil.which("node") or "node"],
}

# Clean environment variables — leak no sensitive information
_TEMP_ROOT = tempfile.gettempdir()
SAFE_ENV = {
    "PATH": "" if os.name == "nt" else "/usr/local/bin:/usr/bin:/bin",
    "HOME": os.getenv("USERPROFILE", _TEMP_ROOT) if os.name == "nt" else "/tmp",
    "TMPDIR": _TEMP_ROOT,
    "TEMP": _TEMP_ROOT,
    "TMP": _TEMP_ROOT,
    "XDG_CACHE_HOME": str(Path(_TEMP_ROOT) / ".cache"),
    "LANG": "en_US.UTF-8",
    "PYTHONIOENCODING": "utf-8",
    "PYTHONDONTWRITEBYTECODE": "1",  # package revisions stay immutable during Python imports
    "MPLBACKEND": "Agg",  # matplotlib non-interactive backend
    "OPENBLAS_NUM_THREADS": "1",  # prevent OpenBLAS from allocating lots of thread memory
    "OMP_NUM_THREADS": "1",
    "DOTNET_CLI_TELEMETRY_OPTOUT": "1",  # disable dotnet telemetry
    "DOTNET_NOLOGO": "1",  # suppress dotnet startup banner
    "DOTNET_EnableDiagnostics": "0",  # stop dotnet from creating diagnostic pipes/core dump files
    "OFFICECLI_RESIDENT_FLUSH": "each",  # the resident dies with the command's process group; flush every edit
}
if os.name != "nt":
    SAFE_ENV.update(
        {
            "FONTCONFIG_PATH": "/etc/fonts",
            "FONTCONFIG_FILE": "/etc/fonts/fonts.conf",
        }
    )
else:
    # These variables are required by CreateProcess and common Windows CLIs.
    for _key in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT"):
        _val = os.getenv(_key)
        if _val:
            SAFE_ENV[_key] = _val
for _key in ("NODE_PATH", "PLAYWRIGHT_BROWSERS_PATH", "JX_FONT_DIR", "PDF_SKILL_DIR", "HUGAGENT_RENDER_SOCKET"):
    _val = os.getenv(_key)
    if _val:
        SAFE_ENV[_key] = _val

_LOCAL_SKILL_CLI_IDS = ("pdf-editing",)


def _local_safe_path_entries() -> list[str]:
    """Return trusted executable directories for the no-Docker runner.

    The quick installer runs the backend from ``~/.hugagent/venv`` while the
    subprocess sandbox intentionally starts from a clean PATH. Include that
    venv explicitly so skill shims use the same Python dependencies as the
    server, then expose each materialized built-in Office CLI without copying
    executables into a system directory.
    """
    entries = [os.path.dirname(sys.executable)]
    skills_root = os.getenv("SANDBOX_SKILLS_DIR", "").strip()
    if skills_root:
        entries.extend(
            str(Path(skills_root) / skill_id / "scripts") for skill_id in _LOCAL_SKILL_CLI_IDS
        )

    if os.name == "nt":
        entries.extend(windows_tool_path_entries(_BASH_EXECUTABLE))

    binaries = ("node", "npm", "npx")
    if os.name != "nt":
        binaries += ("bash",)
    for binary in binaries:
        path = shutil.which(binary)
        if path:
            entries.append(os.path.dirname(path))

    return list(dict.fromkeys(entry for entry in entries if entry))


# No-Docker local profile: the Docker sandbox image bakes the Office CLI shims,
# Python dependencies, and Node modules into the image; the host runner needs
# explicit equivalents. Pass the site-building/Node env through and prepend
# only trusted executable directories to the clean PATH. No-op elsewhere.
if _is_local():
    # Keep the bundled native tool at the version verified by the desktop release.
    SAFE_ENV["OFFICECLI_SKIP_UPDATE"] = "1"
    SAFE_ENV["PY_BIN"] = sys.executable
    for _k in (
        "SCRIPT_RUNNER_WORKSPACE",
        "SITE_TEMPLATE_HOME",
        "SITE_TEMPLATE_DIR",
        "SITE_NODE_BASE",
        "SITE_CACHE",
        "SITE_DIST",
    ):
        _v = os.getenv(_k)
        if _v:
            SAFE_ENV[_k] = _v
    _extra_path = _local_safe_path_entries()
    if _extra_path:
        SAFE_ENV["PATH"] = os.pathsep.join(
            _extra_path + ([SAFE_ENV["PATH"]] if SAFE_ENV["PATH"] else [])
        )
    # npm/vite need a writable HOME for cache/config; keep the real one locally.
    SAFE_ENV["HOME"] = os.getenv("HOME") or os.getenv("USERPROFILE") or _TEMP_ROOT
    _workspace_rules().prepare_runtime(paths.WORKSPACE)

# Pre-create fontconfig cache dir once (avoids per-request mkdir)
Path(SAFE_ENV["XDG_CACHE_HOME"], "fontconfig").mkdir(parents=True, exist_ok=True)


class SandboxLaunch(BaseModel):
    """Wire form of ``core.sandbox.oslayer.SandboxLaunch``.

    Declared here rather than imported so the sidecar stays a standalone service
    without backend business dependencies — the Docker image ships only the
    runner package and shared process-lifecycle modules. The two definitions are joined by the JSON on the wire, and the
    backend's own test suite asserts they agree.

    ``spawn_plan`` is the form Windows uses: its confinement lives in an access
    token that has to be attached while the process is created, so there is no
    command that could wrap another command into it.
    """

    backend: str = ""
    argv_prefix: List[str] = []
    env: Dict[str, str] = {}
    spawn_plan: Optional[Dict[str, Any]] = None


class ProcessRequest(BaseModel):
    script_content: str
    script_name: str
    language: str = "python"
    params: Dict[str, Any] = {}
    timeout: int | None = None
    resource_files: Optional[Dict[str, str]] = None
    input_files: Optional[Dict[str, str]] = None
    input_files_b64: Optional[Dict[str, str]] = None
    session_id: str
    user_id: Optional[str] = None
    capability_view_key: Optional[str] = None
    # OS-level confinement for this execution, decided by the backend's
    # permission layer: an argv prefix to put in front of the interpreter and an
    # environment overlay. The sidecar applies both verbatim and never decides
    # whether an execution should be confined — that call belongs to whoever
    # knows the user's permission preset.
    sandbox_launch: Optional[SandboxLaunch] = None


def _validate_filename(name: str) -> None:
    """Reject filenames with path traversal components."""
    p = Path(name)
    if p.is_absolute() or ".." in p.parts:
        raise HTTPException(400, f"不安全的文件名: {name}")


def _validate_user_id(user_id: str) -> None:
    """Reject user_id values that could cause path traversal."""
    if not user_id or "/" in user_id or "\\" in user_id or ".." in user_id:
        raise HTTPException(400, f"不安全的 user_id: {user_id!r}")


@app.get("/health")
async def health():
    return {"status": "ok"}


class PutFileRequest(BaseModel):
    session_id: str
    user_id: Optional[str] = None
    path: str
    content_b64: str


class GetFileRequest(BaseModel):
    session_id: str
    user_id: Optional[str] = None
    path: str


class GetFileResponse(BaseModel):
    content_b64: str
    size: int


def _validate_workspace_path(
    path: str,
    session_id: str,
    user_id: Optional[str] = None,
    *,
    read_only: bool = False,
) -> Path:
    """Confine file APIs to this session plus its explicitly bound MySpace.

    相对路径按这个会话的工作目录解析——那本来就是执行时的 cwd。绝对路径原样用，
    不做任何改写。
    """
    workspace = _session_workspace(session_id, create=True, user_id=user_id).resolve()
    rules = _workspace_rules()
    p = rules.file_path(path, workspace, paths.WORKSPACE).resolve()
    allowed_roots = [
        workspace,
        *(p.resolve() for p in rules.extra_roots(paths.WORKSPACE, user_id, read_only=read_only)),
    ]
    for allowed in allowed_roots:
        try:
            p.relative_to(allowed)
            break
        except ValueError:
            continue
    else:
        raise HTTPException(400, f"路径必须在当前会话工作目录 {workspace} 下: {path}")
    return p


def _write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


@app.post("/put_file")
async def put_file(req: PutFileRequest):
    """Write base64 bytes directly to the given sandbox path for later execute calls to reference.

    Difference from /processes/start's input_files_b64: files written via this endpoint are
    **not** cleaned up when execute finishes, which suits multi-step flows like
    sandbox_put_artifact ("stage first, then call bash").
    """
    p = _validate_workspace_path(req.path, req.session_id, req.user_id)
    try:
        content = base64.b64decode(req.content_b64)
    except Exception:
        raise HTTPException(400, "base64 内容无效")
    await asyncio.to_thread(_write_bytes, p, content)
    return {"ok": True, "size": len(content)}


# /get_file returns Base64 for the file tools and the internal site-publish flow,
# whose tar pack is allowed up to 40MB (internal_sites
# MAX_PACK_BYTES) — a fetch cap below that makes larger site publishes fail
# after a successful in-sandbox tar. Keep a generous ceiling here; callers
# enforce their own tighter budgets.
MAX_FETCH_FILE_SIZE = 64 * 1024 * 1024


@app.post("/get_file", response_model=GetFileResponse)
async def get_file(req: GetFileRequest):
    """Read a file from the sandbox and return it base64-encoded."""
    p = _validate_workspace_path(req.path, req.session_id, req.user_id, read_only=True)
    if not p.is_file():
        raise HTTPException(404, f"文件不存在: {req.path}")
    size = p.stat().st_size
    if size > MAX_FETCH_FILE_SIZE:
        raise HTTPException(413, f"文件过大: {size} > {MAX_FETCH_FILE_SIZE}")
    data = await asyncio.to_thread(p.read_bytes)
    return GetFileResponse(
        content_b64=base64.b64encode(data).decode("ascii"),
        size=len(data),
    )


@app.post("/get_file_raw", response_class=FileResponse)
async def get_file_raw(req: GetFileRequest) -> FileResponse:
    """Stream a sandbox file without Base64 expansion."""
    p = _validate_workspace_path(req.path, req.session_id, req.user_id, read_only=True)
    if not p.is_file():
        raise HTTPException(404, f"文件不存在: {req.path}")
    size = p.stat().st_size
    if size > MAX_ARTIFACT_EXPORT_BYTES:
        raise HTTPException(
            413,
            f"文件过大: {size} > {MAX_ARTIFACT_EXPORT_BYTES}",
        )
    media_type = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
    return FileResponse(
        path=p,
        media_type=media_type,
        filename=p.name,
        headers={"X-Artifact-Size": str(size)},
    )


def _seed_files(req: ProcessRequest) -> None:
    """Write the files a command was sent with into its workspace.

    Through the file API's path check: an earlier command may have left a symlink
    under one of these names, and this process is not confined.
    """
    files = {
        name: text.encode("utf-8")
        for texts in (req.resource_files, req.input_files)
        for name, text in (texts or {}).items()
    }
    files.update(
        (name, base64.b64decode(encoded)) for name, encoded in (req.input_files_b64 or {}).items()
    )
    for name, content in files.items():
        _write_bytes(_validate_workspace_path(name, req.session_id, req.user_id), content)


class SessionRequest(BaseModel):
    session_id: str


@app.post("/sessions/close")
async def close_session(req: SessionRequest):
    """Delete exactly one conversation workspace."""
    await process_sessions.close_owner(req.session_id)
    workspace = _session_workspace(req.session_id)
    existed = workspace.exists()
    if existed:
        await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)
    return {"closed": existed}


@app.post("/sessions/touch")
async def touch_session(req: SessionRequest):
    """Refresh one existing conversation workspace's activity timestamp."""
    workspace = _session_workspace(req.session_id)
    if not workspace.is_dir():
        return {"touched": False}
    os.utime(workspace, None)
    return {"touched": True}


async def _spawn_subprocess(cmd, cwd, sandbox_launch, files, *, native_group=False):
    """Start ``cmd`` with the runner's clean environment under the requested confinement."""
    # Off the event loop: the first command in a user's folder reads their
    # login-shell environment, which can take seconds.
    extra = await asyncio.to_thread(_workspace_rules().subprocess_environment, cwd)
    return await spawn_subprocess(
        cmd,
        cwd=cwd,
        env={**SAFE_ENV, **extra},
        sandbox_launch=sandbox_launch,
        files=files,
        nproc_limit=_subprocess_nproc_limit(cmd),
        native_group=native_group,
    )


from .process_api import install as _install_process_api

process_sessions = _install_process_api(sys.modules[__name__])
