"""Deliver sandbox files to the user: every tool and the end-of-run fallback go through here.

A delivered file lives in the user's space (``core.workspace.files.artifacts.space_files``). Its path in the
sandbox becomes a link to it, so later edits of either path are edits of that one file and the
card needs no second delivery. Commands that replace a file instead of writing into it
(``sed -i``, ``mv``) turn the link back into a plain file; ``settle`` puts such a file through and
links it again.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import posixpath
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from core.agent.loop import pinned_files
from core.agent.tools.sandbox.session import sandbox_exec_bash
from core.foundation.config import local_mode
from core.foundation.config.settings import settings
from core.foundation.db.threads import run_in_session
from core.foundation.infra.logging import chat_id_var, user_id_var
from core.workspace import sandbox
from core.workspace.files.artifacts import space_files
from core.workspace.files.artifacts.generated import store_generated_file_path
from core.workspace.files.artifacts.local_reference import (
    is_registered_reference,
    reference_local_file,
)
from core.workspace.files.artifacts.lookup import find_artifact_item
from core.workspace.files.artifacts.service import persist_artifacts
from core.workspace.files.edition import can_access_artifact_metadata
from core.workspace.projects.edition import ProjectScope
from core.workspace.sandbox import SandboxError
from fastapi import HTTPException

logger = logging.getLogger(__name__)

# $1 the sandbox path, $2 the space file. A mount shows a file written through the API within moments.
_LINK_SCRIPT = r"""
link() {
  [ -e "$1" ] || [ -L "$1" ] || return 0
  for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do [ -f "$2" ] && break; sleep 0.1; done
  [ -f "$2" ] || return 1
  if [ ! -L "$1" ] && ! cmp -s -- "$1" "$2"; then cat -- "$1" > "$2" || return 1; fi
  ln -sfn -- "$2" "$1" && echo linked
}
settle() {
  if [ -L "$1" ]; then [ "$(readlink -- "$1")" = "$2" ] || ln -sfn -- "$2" "$1"; return; fi
  [ -f "$1" ] && [ -f "$2" ] || return 0
  if [ "$1" -nt "$2" ]; then cat -- "$1" > "$2" || return 1; fi
  ln -sfn -- "$2" "$1"
}
"""


def _renamed(asked: str, actual: str) -> dict:
    """Why the name differs. Without the reason, agents overwrite the user's file to get the name back."""
    if asked == actual:
        return {}
    return {
        "note": (
            f"用户的空间里已有另一个「{asked}」，所以本文件存为「{actual}」，已正常交付，无需处理。"
            f"「{asked}」是用户自己的文件：不要覆盖、删除、移动或改名。回复用户时使用「{actual}」这个名字。"
        )
    }


def _script(function: str, pairs: list[tuple[str, str]]) -> str:
    return _LINK_SCRIPT + "\n".join(shlex.join([function, *pair]) for pair in pairs)


def _reason(exc: Exception) -> str:
    return str(exc.detail) if isinstance(exc, HTTPException) else "文件保存失败，请稍后重试"


async def reference_local(
    physical: str,
    *,
    scope: Optional[ProjectScope],
    user_id: Optional[str],
    session_id: Optional[str],
    name: str = "",
) -> dict:
    """A file on the user's own machine as an artifact reference; nothing is copied."""
    item = await asyncio.to_thread(
        reference_local_file,
        physical,
        scope=scope,
        user_id=user_id or "",
        session_id=session_id,
        name=name,
    )
    return {
        **{key: item[key] for key in ("file_id", "name", "mime_type", "size")},
        "url": f"/files/{item['file_id']}",
    }


@dataclass(frozen=True)
class Deliveries:
    """The conversation a file is delivered in."""

    user_id: Optional[str]
    chat_id: Optional[str]
    session_id: Optional[str]
    scope: Optional[ProjectScope] = None

    @classmethod
    def of_run(cls, *, user_id=None, chat_id=None, session_id=None, scope=None) -> "Deliveries":
        """Identity of the running turn; the run's own context wins over what the tool was built with."""
        chat_id = chat_id_var.get() or chat_id or None
        return cls(user_id_var.get() or user_id or None, chat_id, session_id or chat_id, scope)

    async def register(self, sandbox_path: str, name: str = "") -> dict:
        """A file id for a sandbox file. Nothing is shown to the user until it is delivered.

        A file that is in a space, or was delivered before, is that same file and keeps its id.
        """
        path = posixpath.normpath(sandbox_path)
        name = (name or posixpath.basename(path)).strip() or "output"
        in_space, known = False, None
        if self.user_id:
            in_space, known = await self._mounted(path)
            if known:
                return known
            if not in_space:
                known = await run_in_session(
                    space_files.generated_file,
                    self.user_id,
                    self.chat_id,
                    self.session_id,
                    path,
                    name,
                )
        with tempfile.TemporaryDirectory(prefix="sandbox-artifact-") as directory:
            target = Path(directory) / ("file" + Path(path).suffix)
            size = await sandbox.get_sandbox_provider().get_file_to_path(
                self.session_id,
                path,
                target,
                max_bytes=settings.sandbox.artifact_max_bytes,
                user_id=self.user_id,
            )
            if size <= 0:
                raise SandboxError(f"文件 {sandbox_path} 为空")
            if in_space:
                return (await self._mounted(path, await asyncio.to_thread(target.read_bytes)))[1]
            if known:
                data = await asyncio.to_thread(target.read_bytes)
                await run_in_session(space_files.write_file, self.user_id, known["file_id"], data)
                await self._link(known["file_id"], path, known["sandbox_path"])
                return {**known, "size": size, **_renamed(name, known["name"])}
            ref = await asyncio.to_thread(
                store_generated_file_path,
                target,
                name=name,
                mime_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                user_id=self.user_id,
                source="sandbox_get_artifact",
                extra_metadata={"src_path": path},
            )
        if not ref:
            raise SandboxError("artifact 登记失败（存储后端不可用？）")
        return ref

    async def _mounted(
        self, path: str, data: Optional[bytes] = None
    ) -> tuple[bool, Optional[dict]]:
        """Whether ``path`` lies in a mounted space, and the file there (created from ``data``)."""
        return await run_in_session(
            space_files.mounted_file, self.user_id, self.chat_id, path, scope=self.scope, data=data
        )

    async def deliver(
        self, file_ids: list[str], *, by_agent: bool = False
    ) -> tuple[list[dict], list[dict]]:
        """Show files to the user; returns ``(delivered, failed)``."""
        delivered, failed = [], []
        for file_id in dict.fromkeys(file_ids):
            try:
                item = await self._place(file_id)
            except (
                Exception
            ) as exc:  # noqa: BLE001 - one file must not keep the others from the user
                logger.warning(
                    "delivery of %s failed (%s)", file_id, type(exc).__name__, exc_info=True
                )
                failed.append({"file_id": file_id, "error": _reason(exc)})
                continue
            if item is None:
                failed.append({"file_id": file_id, "error": f"artifact {file_id} 不存在或无权访问"})
                continue
            item["already_pinned"] = file_id in pinned_files.get_pinned_file_ids()
            pinned_files.pin(
                file_id=file_id,
                name=item.get("name"),
                mime_type=item.get("mime_type"),
                size=item.get("size"),
                url=f"/files/{file_id}",
                by_agent=by_agent,
            )
            delivered.append(item)
        if delivered:
            pinned_files.mark_active()
        return delivered, failed

    async def _place(self, file_id: str) -> Optional[dict]:
        item = await run_in_session(_readable_item, file_id, self.user_id)
        if item is None:
            return None
        item["file_id"] = file_id
        metadata = item.get("metadata") or {}
        if metadata.get("from_database") or is_registered_reference(item) or not self.user_id:
            return item
        if not local_mode.local_mode_enabled():
            placed = await run_in_session(
                space_files.publish,
                self.user_id,
                self.chat_id,
                item,
                scope=self.scope,
                session_id=self.session_id,
            )
            if placed is not None:
                if placed.get("source_path"):
                    await self._link(file_id, placed["source_path"], placed["sandbox_path"])
                return {**placed, **_renamed(posixpath.basename(item["name"]), placed["name"])}
        await run_in_session(_keep_registered, self.user_id, self.chat_id, item, self.scope)
        return item

    async def _run(self, script: str) -> str:
        code, out, err = await sandbox_exec_bash(
            script, chat_id=self.session_id, user_id=self.user_id
        )
        if code:
            logger.warning("delivery link script exited %s: %s", code, err[:300])
        return out

    async def _link(self, file_id: str, sandbox_path: str, space_file: str) -> None:
        """Best effort: without the link the file is delivered all the same, from its space."""
        if not sandbox.get_sandbox_provider().mounts_file_spaces:
            return
        if "linked" in await self._run(_script("link", [(sandbox_path, space_file)])):
            await run_in_session(space_files.mark_linked, file_id)

    async def settle(self) -> None:
        """After commands ran: put files that replaced their link through to the delivered file."""
        if not self.user_id or not self.chat_id:
            return
        pairs = await run_in_session(space_files.links, self.user_id, self.chat_id, self.session_id)
        if pairs:
            await self._run(_script("settle", pairs))


def _readable_item(db: Any, file_id: str, user_id: Optional[str]) -> Optional[dict]:
    item = find_artifact_item(file_id, db)
    metadata = (item or {}).get("metadata") or {}
    if item is None or metadata.get("deleted"):
        return None
    owned = metadata.get("owner_id") or metadata.get("user_id")
    if is_registered_reference(item):
        return dict(item) if owned == user_id else None
    if owned and not can_access_artifact_metadata(db, str(user_id or ""), metadata):
        return None
    return dict(item)


def _keep_registered(db: Any, user_id: str, chat_id: Optional[str], item: dict, scope: Any) -> None:
    persist_artifacts(
        db,
        user_id,
        chat_id,
        [{**item, "url": f"/files/{item['file_id']}", "tool_name": "pin_to_workspace"}],
        scope=scope,
        strict=True,
    )
