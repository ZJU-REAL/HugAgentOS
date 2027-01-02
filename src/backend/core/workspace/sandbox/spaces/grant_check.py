"""Check account file grants before using a sandbox."""

import asyncio

from core.foundation.config.settings import settings
from core.foundation.infra.logging import user_id_var
from core.workspace.files import edition
from core.workspace.files.constants import MOUNT_REVISION_TAG, SYNC_STATE_DIR, SYNC_STATE_DIR_NAME
from core.workspace.sandbox.processes.dispatch import on_service_loop
from core.workspace.sandbox.spaces import transport
from core.workspace.sandbox.spaces.mounts import authorized_grants
from fastapi import HTTPException


class SpaceSandboxMixin:
    # A synchronized space copy keeps its baseline across a reset for reuse.
    workspace_mount_names = (*edition.workspace_mount_names, SYNC_STATE_DIR_NAME)

    def _workspace_layout(self, user_id):
        # The sync baseline is root-only state the space copies own.
        layout = super()._workspace_layout(user_id).extend(fenced=(SYNC_STATE_DIR,))
        return edition.workspace_layout(layout, user_id)

    async def _grants_match(self, session, *, newly_bound):
        """Check the sandbox against current grants before every use.

        A newly bound sandbox may have been created during a permission change, so
        its check waits for that change to commit (``authorized_grants``)."""
        grants, revision = await asyncio.to_thread(
            authorized_grants, session.user_id, ordered=newly_bound
        )
        info = await session.sandbox.get_info()
        if (info.metadata or {}).get(MOUNT_REVISION_TAG) != revision:
            return False
        await transport.get_space_transport().ensure(
            session.sandbox,
            session.user_id,
            info,
            grants,
            domain=settings.sandbox.opensandbox_domain,
            api_key=settings.sandbox.opensandbox_api_key,
        )
        return True

    async def _resolve_bound_session(self, session_id, user_id=None):
        if not user_id:
            user_id = user_id_var.get() or None
        previous = self._sessions.get(session_id)
        session = await super()._resolve_bound_session(session_id, user_id)
        if user_id and not await self._grants_match(session, newly_bound=session is not previous):
            await self._destroy_session(session_id, session, reuse_sandbox=False)
            raise HTTPException(409, "文件权限已变更，请重新打开沙盒")
        return session

    @on_service_loop
    async def ensure_user_workspace(self, session_id, user_id):
        await self._get_or_create_session(session_id, user_id)

    async def _renew_in_background(self, session_id, session):
        if session.user_id and (
            await asyncio.to_thread(authorized_grants, session.user_id, ordered=False)
        )[1] != ((await session.sandbox.get_info()).metadata or {}).get(MOUNT_REVISION_TAG):
            await self._destroy_session(session_id, session, reuse_sandbox=False)
            return
        # Files written after a command returned (background processes).
        await transport.get_space_transport().flush(session.sandbox, session.user_id)
        await super()._renew_in_background(session_id, session)
