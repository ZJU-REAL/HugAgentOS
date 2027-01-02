"""Transfer the OpenYida OAuth store for Cube sandboxes without shared mounts."""
from __future__ import annotations

import asyncio
import base64
import io
import os
import shlex
import tarfile
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from uuid import uuid4

from core.foundation.infra.host_os.file_lock import LockTimeout, locked
from core.workspace.sandbox.errors import SandboxError
from core.workspace.sandbox.path_rules.paths import safe_user_id
from integrations.cli_connection.cube_credentials import BaseCubeCredentials, pack_tar_b64
from integrations.yida.constants import YIDA_AUTH_SUBDIR, YIDA_WORKSPACE_MOUNT
from integrations.yida.storage import yida_workspace_dir

_STATE_ROOTS = (YIDA_AUTH_SUBDIR, ".cache/openyida")
_MAX_ARCHIVE = 1024 * 1024
_LOCK_TIMEOUT = 30


@asynccontextmanager
async def command_lock(user_id: str | None, script: str):
    """Hold the user's file lock across injection, execution and write-back."""
    if "openyida" not in script or not user_id:
        yield
        return
    if not safe_user_id(user_id) or user_id in {".", ".."}:
        raise SandboxError("宜搭用户标识无效。")
    path = yida_workspace_dir(user_id).parent / "oauth.lock"
    lock = locked(path, timeout=0)
    try:
        async with asyncio.timeout(_LOCK_TIMEOUT):
            while True:
                try:
                    lock.__enter__()
                    break
                except LockTimeout:
                    await asyncio.sleep(0.1)
                    lock = locked(path, timeout=0)
    except TimeoutError as exc:
        raise SandboxError("宜搭授权正在其他会话中使用，请稍后重试。") from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _state_files(workspace: Path) -> dict[str, Path]:
    resolved = workspace.resolve()
    files = {}
    for root in _STATE_ROOTS:
        for path in (workspace / root).rglob("*.json"):
            if not path.is_symlink() and path.is_file() and path.resolve().is_relative_to(resolved):
                files[path.relative_to(workspace).as_posix()] = path
    return files


def _allowed(path: PurePosixPath) -> bool:
    return (
        ".." not in path.parts and path.suffix == ".json"
        and any(PurePosixPath(root) in path.parents for root in _STATE_ROOTS)
    )


class CubeCredentials(BaseCubeCredentials):
    async def ensure(self, sandbox, user_id: str) -> None:
        workspace = yida_workspace_dir(user_id)
        files = _state_files(workspace)
        bundle = pack_tar_b64([(path, name) for name, path in files.items()]) if files else None
        if bundle and len(bundle) > _MAX_ARCHIVE:
            raise SandboxError("宜搭授权存储超出沙盒同步限额。")
        # Clear stale credentials on a reused sandbox, including after logout.
        roots = shlex.join(_STATE_ROOTS)
        command = (
            f"mkdir -p {YIDA_WORKSPACE_MOUNT} && cd {YIDA_WORKSPACE_MOUNT} "
            f"&& rm -rf -- {roots}"
        )
        if bundle:
            upload = f"/tmp/openyida-{uuid4().hex}.b64"
            await sandbox.files.write(upload, bundle)
            command = (
                f"trap 'rm -f -- {upload}' EXIT; set -o pipefail; umask 077; "
                f"{command} && base64 -d {upload} | tar -xf -"
            )
        await self._run_root(sandbox, f"bash -c {shlex.quote(command)}")

    @staticmethod
    def extract_state(raw: str, workspace: Path) -> int:
        payload = base64.b64decode(raw, validate=True)
        received: dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            for member in archive:
                relative = PurePosixPath(member.name)
                if not member.isreg() or not _allowed(relative):
                    continue
                file = archive.extractfile(member)
                if file:
                    received[relative.as_posix()] = file.read()
        previous = _state_files(workspace)
        for name, data in received.items():
            target = workspace / name
            if not target.resolve().is_relative_to(workspace.resolve()):
                raise SandboxError("宜搭授权存储路径无效。")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
                temporary.write(data)
            try:
                os.replace(temporary.name, target)
            finally:
                Path(temporary.name).unlink(missing_ok=True)
        for name in previous.keys() - received.keys():
            previous[name].unlink(missing_ok=True)
        return len(received)

    async def persist(self, sandbox, user_id: str) -> None:
        roots = shlex.join(_STATE_ROOTS)
        # NUL-delimited regular files only. An empty archive represents logout.
        command = (
            f"set -o pipefail; cd {YIDA_WORKSPACE_MOUNT} && "
            f"{{ for root in {roots}; do "
            '[ ! -d "$root" ] || find "$root" -type f -name "*.json" -print0 || exit; '
            "done; } | tar --null -T - -cf - | base64 -w0"
        )
        result = await self._run_root(sandbox, f"bash -c {shlex.quote(command)}", timeout=30)
        raw = (result.stdout or "").strip()
        if not raw or len(raw) > _MAX_ARCHIVE:
            raise SandboxError("无法同步宜搭 OAuth 授权存储。")
        self.extract_state(raw, yida_workspace_dir(user_id))
