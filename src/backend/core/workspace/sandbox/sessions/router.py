"""Route reserved sandbox sessions without altering normal provider lifecycle."""

from core.foundation.config import local_mode
from core.foundation.harness import registry
from core.foundation.harness.registry.evaluation import is_evaluation_session
from core.workspace.sandbox.errors import SandboxError


class SessionSandboxRouter:
    def __init__(self, ordinary):
        self._ordinary = ordinary

    def __getattr__(self, name):
        return getattr(self._ordinary, name)

    # Contract data members are named here rather than left to __getattr__,
    # so the router visibly carries them and a provider that lacks one fails
    # with that provider's name.
    @property
    def name(self):
        return self._ordinary.name

    @property
    def runs_on_host(self):
        return self._ordinary.runs_on_host

    @property
    def mounts_file_spaces(self):
        return self._ordinary.mounts_file_spaces

    @property
    def prewarms_resources(self):
        return self._ordinary.prewarms_resources

    def _for(self, session_id):
        module_provider = registry.sandbox_route(str(session_id or ""))
        if module_provider is not None:
            return module_provider()
        if is_evaluation_session(session_id):
            raise SandboxError("Evaluation extension is not registered; fallback is forbidden")
        return self._ordinary

    async def _authorized_for(self, session_id, user_id):
        provider = self._for(session_id)
        if provider is not self._ordinary:
            return provider
        if not provider.mounts_file_spaces and user_id and not local_mode.local_mode_enabled():
            raise SandboxError("云端文件挂载需要 OpenSandbox")
        return provider

    async def _use(self, session_id, user_id, operation):
        """Run ``operation(provider)`` where the session lives, then warm its plugin workers."""
        provider = await self._authorized_for(session_id, user_id)
        result = await operation(provider)
        if (
            not (is_evaluation_session(session_id) or provider.prewarms_resources)
            and user_id
            and session_id
        ):
            from core.capabilities.plugin_resources.workers.prewarm import schedule

            sandbox_id = await provider.current_sandbox_id(session_id)
            schedule(provider, session_id, user_id, sandbox_id)
        return result

    async def ensure_user_workspace(self, session_id, user_id):
        await self._use(session_id, user_id, lambda p: p.ensure_user_workspace(session_id, user_id))

    async def run_to_completion(self, req):
        return await self._use(req.session_id, req.user_id, lambda p: p.run_to_completion(req))

    async def start_process(self, req, yield_time_ms=60000):
        return await self._use(
            req.session_id,
            req.user_id,
            lambda p: p.start_process(req, yield_time_ms=yield_time_ms),
        )

    async def write_stdin(self, session_id, *, sandbox_session_id, user_id=None, **options):
        provider = await self._authorized_for(sandbox_session_id, user_id)
        return await provider.write_stdin(
            session_id, sandbox_session_id=sandbox_session_id, user_id=user_id, **options
        )

    async def execution_reference(self, process_id, req):
        provider = await self._authorized_for(req.session_id, req.user_id)
        return await provider.execution_reference(process_id, req)

    async def recover_execution(self, reference, req):
        provider = await self._authorized_for(req.session_id, req.user_id)
        return await provider.recover_execution(reference, req)

    async def release_execution(self, process_id, req):
        provider = await self._authorized_for(req.session_id, req.user_id)
        await provider.release_execution(process_id, req)

    async def put_file(self, session_id, path, content, user_id=None):
        return await self._use(
            session_id,
            user_id,
            lambda p: p.put_file(session_id, path, content, user_id=user_id),
        )

    async def put_files(self, session_id, files, user_id=None):
        return await self._use(
            session_id, user_id, lambda p: p.put_files(session_id, files, user_id=user_id)
        )

    async def get_file(self, session_id, path, user_id=None):
        return await self._use(
            session_id, user_id, lambda p: p.get_file(session_id, path, user_id=user_id)
        )

    async def get_file_to_path(self, session_id, path, destination, *, max_bytes, user_id=None):
        return await self._use(
            session_id,
            user_id,
            lambda p: p.get_file_to_path(
                session_id, path, destination, max_bytes=max_bytes, user_id=user_id
            ),
        )

    async def current_sandbox_id(self, session_id):
        return await self._for(session_id).current_sandbox_id(session_id)

    async def close_session(self, session_id):
        provider = self._for(session_id)
        if not session_id or is_evaluation_session(session_id) or provider.prewarms_resources:
            return await provider.close_session(session_id)
        from core.capabilities.plugin_resources.workers.prewarm import closing, stop

        async with closing(session_id):
            await stop(session_id)
            return await provider.close_session(session_id)

    async def touch_session(self, session_id):
        return await self._for(session_id).touch_session(session_id)
