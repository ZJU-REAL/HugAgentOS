"""Managed package workers: plugin code served from inside a conversation's sandbox."""

import asyncio
import base64
import io
import json
import logging
import secrets
import zipfile
from dataclasses import dataclass
from typing import Any

import httpx
from core.workspace.sandbox.processes.completion import interrupt_process
from core.workspace.sandbox.protocol import ProcessRequest

logger = logging.getLogger(__name__)

# What a worker prints when it cannot run, passed on as the reason.
_FAILURE_CODES = (
    "chromium_sandbox_unavailable",
    "chromium_runtime_missing",
    "chromium_launch_failed",
    "browser_host_unavailable",
)

BOOTSTRAP = """
import json, sys, zipfile, tempfile, importlib, os
from pathlib import Path
config = json.load(sys.stdin)
input_path = None
if os.name == "nt":
    import ctypes, msvcrt
    buffer = ctypes.create_unicode_buffer(32768)
    resolve_input = ctypes.windll.kernel32.GetFinalPathNameByHandleW
    resolve_input.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
    if resolve_input(msvcrt.get_osfhandle(0), buffer, len(buffer), 0):
        input_path = Path(buffer.value)
elif Path("/proc/self/fd/0").exists():
    input_path = Path(os.readlink("/proc/self/fd/0"))
sys.stdin.close()
if input_path and input_path.name == "stdin.json":
    try:
        input_path.unlink()
    except PermissionError:
        input_path.write_text("")
root = Path(tempfile.mkdtemp(prefix=".__interactive_"))
archive_path = Path(config.pop("archive"))
with zipfile.ZipFile(archive_path) as archive:
    archive.extractall(root)
archive_path.unlink()
sys.path.insert(0, str(root))
module, name = config.pop("callable").split(":")
try:
    getattr(importlib.import_module(module), name)(config)
finally:
    import shutil
    shutil.rmtree(root)
"""


def _package_archive(installation, runtime) -> str:
    """The worker's Python files as a base64 zip."""
    source = (installation.package / runtime["entry"]).resolve()
    if not source.is_relative_to(installation.package.resolve()) or not source.is_dir():
        raise ValueError("runtime_package_missing")
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError("runtime_symlink_not_allowed")
            if path.is_file() and path.suffix == ".py":
                archive.write(path, path.relative_to(source).as_posix())
    if data.tell() > 1024 * 1024:
        raise ValueError("runtime_package_too_large")
    return base64.b64encode(data.getvalue()).decode()


@dataclass
class _Worker:
    """A package worker's managed process from its launch until it answers."""

    provider: Any
    chat_id: str
    user_id: str
    process: dict
    process_id: str | None = None
    stdout: str = ""
    stderr: str = ""

    def __post_init__(self):
        self.process_id = self.process.get("session_id")
        self._collect()

    @classmethod
    async def start(cls, provider, request: ProcessRequest) -> "_Worker":
        launching = asyncio.create_task(provider.start_process(request, yield_time_ms=1000))
        try:
            process = await asyncio.shield(launching)
        except asyncio.CancelledError:
            # Managed commands survive caller cancellation. Keep ownership of the
            # initial response so no child can lose its handle during launch.
            worker = cls(provider, request.session_id, request.user_id, await launching)
            await worker.interrupt()
            raise
        return cls(provider, request.session_id, request.user_id, process)

    def _collect(self):
        self.stdout += self.process.get("stdout", "")
        self.stderr += self.process.get("stderr", "")

    async def poll(self):
        self.process = await self.provider.write_stdin(
            self.process_id,
            sandbox_session_id=self.chat_id,
            user_id=self.user_id,
            yield_time_ms=1000,
        )
        self._collect()

    async def interrupt(self):
        if self.process_id:
            await interrupt_process(
                self.provider, self.process_id, session_id=self.chat_id, user_id=self.user_id
            )

    @property
    def ended(self) -> bool:
        return not self.process_id or self.process.get("exit_code") is not None

    @property
    def announced_port(self) -> int | None:
        for line in self.stdout.splitlines():
            try:
                ready = json.loads(line)
            except ValueError:
                continue
            if isinstance(ready, dict) and ready.get("runtime_ready"):
                return int(ready["port"])
        return None

    async def wait_for_port(self) -> int:
        for _ in range(30):
            port = self.announced_port
            if port is not None:
                return port
            if self.ended:
                output = self.stdout + self.stderr
                raise ValueError(
                    next(
                        (code for code in _FAILURE_CODES if code in output),
                        "runtime_process_failed",
                    )
                )
            await self.poll()
        raise ValueError("runtime_start_timeout")


async def _wait_until_serving(url: str, headers: dict) -> None:
    async with httpx.AsyncClient(timeout=5, headers=headers, trust_env=False) as client:
        for attempt in range(30):
            try:
                (await client.get(url + "/state")).raise_for_status()
                return
            except httpx.HTTPError:
                if attempt == 29:
                    raise ValueError("runtime_start_failed")
                await asyncio.sleep(0.5)


async def launch(provider, installation, module, user_id, chat_id, config):
    """Start a package's worker in the conversation's sandbox and wait until it serves."""
    runtime = module["resource"]
    package = await asyncio.to_thread(_package_archive, installation, runtime)
    archive_name = ".__interactive_" + secrets.token_hex(12) + ".zip"
    from core.workspace.sandbox.processes.interactive_confinement import launch_policy

    worker = await _Worker.start(
        provider,
        ProcessRequest(
            sandbox_launch=launch_policy(provider, user_id, chat_id),
            script_content=BOOTSTRAP,
            script_name="interactive.py",
            timeout=None,
            yield_on_output=True,
            user_id=user_id,
            session_id=chat_id,
            params={
                **config,
                "_container_isolated": not provider.runs_on_host,
                "archive": archive_name,
                "callable": runtime["callable"],
            },
            input_files_b64={archive_name: package},
        ),
    )
    try:
        port = await worker.wait_for_port()
        url, headers = await provider.service_endpoint(chat_id, user_id, port)
        headers["X-Hugagent-Resource-Token"] = config["token"]
        await _wait_until_serving(url, headers)
        return {
            "url": url,
            "headers": headers,
            "process_id": worker.process_id,
            "sandbox_id": await provider.current_sandbox_id(chat_id),
            "provider": provider.name,
        }
    except BaseException:
        logger.warning(
            "Package worker startup failed: %s",
            (worker.stdout + worker.stderr)[-3000:].replace(config["token"], "[redacted]"),
        )
        await worker.interrupt()
        raise
