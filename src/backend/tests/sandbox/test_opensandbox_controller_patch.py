"""Contract tests against the pinned controller source; no live service mutation."""

import ast
import asyncio
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import tempfile
from threading import Lock
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from fastapi import HTTPException
import httpx
from starlette.concurrency import run_in_threadpool
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

PATCH_PATH = (
    Path(os.environ["OPENSANDBOX_PATCH_SCRIPT"])
    if "OPENSANDBOX_PATCH_SCRIPT" in os.environ
    else Path(__file__).resolve().parents[4] / "docker/opensandbox-server/patch_opensandbox_server.py"
)
ROOT = PATCH_PATH.parent.parent
spec = importlib.util.spec_from_file_location("controller_patch", PATCH_PATH)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)
SOURCE = Path(
    os.environ.get("OPENSANDBOX_TEST_SOURCE", ROOT / ".git/sandbox-controller-perf-source")
)


def extract(source, name, namespace):
    tree = ast.parse(source)
    node = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name
    )
    node.decorator_list = []
    node.returns = None
    for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
        argument.annotation = None
    module = ast.Module(body=[node], type_ignores=[])
    exec(compile(module, "<controller>", "exec"), namespace)
    return namespace[name]


def docker_service_function(name, namespace):
    source = patch.patched_sources(SOURCE)["services/docker/docker_service.py"]
    return extract(source, name, namespace)


async def health_latency(handler):
    """Seconds until /health answers while a request to ``handler`` is in progress."""

    async def health(request):
        return PlainTextResponse("ok")

    app = Starlette(routes=[Route("/slow", handler), Route("/health", health)])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        start = time.perf_counter()
        pending = asyncio.create_task(client.get("/slow"))
        await asyncio.sleep(0.02)
        await client.get("/health")
        return time.perf_counter() - start, await pending


@unittest.skipUnless(SOURCE.is_dir(), "Set OPENSANDBOX_TEST_SOURCE to the pinned server source")
class ControllerTests(unittest.IsolatedAsyncioTestCase):
    async def test_creation_does_not_block_controller_queries(self):
        def slow_create(request):
            time.sleep(0.25)
            return "created"

        fn = docker_service_function("create_sandbox", {"run_in_threadpool": run_in_threadpool})
        service = SimpleNamespace(_create_sandbox_sync=slow_create)

        async def create(request):
            return PlainTextResponse(await fn(service, object()))

        elapsed, response = await health_latency(create)
        self.assertLess(elapsed, 0.15)
        self.assertEqual(response.text, "created")

    async def test_proxy_lookup_does_not_block_health(self):
        def slow_endpoint(*args, **kwargs):
            time.sleep(0.25)
            raise HTTPException(404, "test sandbox absent")

        service = SimpleNamespace(get_endpoint=slow_endpoint)
        fn = extract(
            patch.patched_sources(SOURCE)["api/proxy.py"],
            "_proxy_http_request",
            {
                "lifecycle": SimpleNamespace(sandbox_service=service),
                "run_in_threadpool": run_in_threadpool,
                "_schedule_proxy_renew": lambda *args: None,
            },
        )

        async def proxy(request):
            await fn(request, "test", 44772, "command")

        elapsed, response = await health_latency(proxy)
        self.assertEqual(response.status_code, 404)
        self.assertLess(elapsed, 0.15)

    def test_lookup_uses_inspect_and_checks_label_and_network(self):
        class DockerError(Exception):
            pass

        class NotFound(DockerError):
            pass

        lookup = docker_service_function(
            "_get_container_by_sandbox_id",
            {
                "NotFound": NotFound,
                "DockerException": DockerError,
                "HTTPException": HTTPException,
                "status": SimpleNamespace(
                    HTTP_500_INTERNAL_SERVER_ERROR=500, HTTP_404_NOT_FOUND=404
                ),
                "SandboxErrorCodes": SimpleNamespace(
                    CONTAINER_QUERY_FAILED="query", SANDBOX_NOT_FOUND="missing"
                ),
                "SANDBOX_ID_LABEL": "opensandbox.io/id",
            },
        )

        def container(label, network):
            return SimpleNamespace(
                attrs={
                    "Config": {"Labels": {"opensandbox.io/id": label}},
                    "NetworkSettings": {"Networks": {network: {}}},
                }
            )

        get = Mock(return_value=container("test", "test-shared"))
        service = SimpleNamespace(
            docker_client=SimpleNamespace(containers=SimpleNamespace(get=get)),
            _owns_sandbox=lambda box: "test-shared" in box.attrs["NetworkSettings"]["Networks"],
        )
        self.assertIs(lookup(service, "test"), get.return_value)
        get.assert_called_once_with("sandbox-test")
        for outcome, expected in (
            (container("another", "test-shared"), 404),
            (container("test", "another-project"), 404),
            (NotFound(), 404),
            (DockerError("unavailable"), 500),
        ):
            get.side_effect = [outcome]
            with self.assertRaises(HTTPException) as failure:
                lookup(service, "test")
            self.assertEqual(failure.exception.status_code, expected)

    def test_sidecar_network_namespace_keeps_existing_policy_sandboxes_owned(self):
        sidecar = SimpleNamespace(attrs={"Config": {"Labels": {"policy-owner": "sandbox"}},
            "NetworkSettings": {"Networks": {"bridge": {}}}})
        box = SimpleNamespace(attrs={"Config": {"Labels": {"sandbox-id": "sandbox"}},
            "HostConfig": {"NetworkMode": "container:sidecar"},
            "NetworkSettings": {"Networks": {}}})
        service = SimpleNamespace(network_mode="bridge", docker_client=SimpleNamespace(
            containers=SimpleNamespace(get=lambda name: sidecar)))
        fn = docker_service_function("_owns_sandbox", {"NotFound": KeyError,
            "SANDBOX_ID_LABEL": "sandbox-id", "EGRESS_SIDECAR_LABEL": "policy-owner"})
        self.assertTrue(fn(service, box))
        sidecar.attrs["Config"]["Labels"]["policy-owner"] = "another-sandbox"
        self.assertFalse(fn(service, box))

    def test_startup_discovers_only_configured_network_policy_sidecars(self):
        orphan = object()
        service = SimpleNamespace(network_mode="bridge", _owned_sandboxes=lambda: [],
            docker_client=SimpleNamespace(containers=SimpleNamespace(list=Mock(return_value=[orphan]))))
        fn = docker_service_function("_owned_runtime_containers", {"EGRESS_SIDECAR_LABEL": "policy-owner"})
        self.assertEqual(fn(service), [orphan])
        service.docker_client.containers.list.assert_called_once_with(
            all=True, filters={"label": ["policy-owner"], "network": "bridge"})

    def test_startup_cleans_orphan_policy_sidecars(self):
        orphan = SimpleNamespace(attrs={"Config": {"Labels": {"policy-owner": "orphan"}}})
        service = SimpleNamespace(_owned_runtime_containers=lambda: [orphan],
            _ossfs_mount_lock=Lock(),
            _get_container_by_sandbox_id=Mock(side_effect=HTTPException(404, "missing")),
            _cleanup_egress_sidecar=Mock())
        fn = docker_service_function("_restore_existing_sandboxes", {
            "DockerException": RuntimeError, "logger": Mock(),
            "datetime": datetime, "timezone": timezone,
            "SANDBOX_ID_LABEL": "sandbox-id", "EGRESS_SIDECAR_LABEL": "policy-owner",
            "HTTPException": HTTPException, "status": SimpleNamespace(HTTP_404_NOT_FOUND=404)})
        fn(service)
        service._cleanup_egress_sidecar.assert_called_once_with("orphan")

    def test_sandbox_ports_are_published_on_loopback_only(self):
        sources = patch.patched_sources(SOURCE)
        namespace = {}
        exec(compile(sources["services/docker/port_allocator.py"], "<controller>", "exec"), namespace)
        bindings = namespace["allocate_port_bindings"](["44772", "8080"])
        self.assertEqual({host for host, _ in bindings.values()}, {"127.0.0.1"})
        self.assertNotIn('("0.0.0.0", host_', sources["services/docker/networking.py"])

    def test_patch_rejects_upstream_drift_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in patch.EXPECTED:
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((SOURCE / name).read_bytes())
            target.write_text("changed upstream")
            before = (root / "api/lifecycle.py").read_bytes()
            with self.assertRaises(ValueError):
                patch.apply(root)
            self.assertEqual((root / "api/lifecycle.py").read_bytes(), before)


def _inventory_module():
    candidates = (PATCH_PATH.parent / "opensandbox_inventory.py",
                  SOURCE / "services/docker/inventory.py")
    path = next(candidate for candidate in candidates if candidate.is_file())
    spec = importlib.util.spec_from_file_location("controller_inventory", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipUnless(importlib.util.find_spec("docker"), "docker SDK is a controller dependency")
class InventoryTests(unittest.TestCase):
    def setUp(self):
        from docker.models.containers import ContainerCollection
        self.original = ContainerCollection.list
        self.addCleanup(setattr, ContainerCollection, "list", self.original)

    def _collection(self, removed):
        from docker.errors import NotFound
        from docker.models.containers import ContainerCollection

        class Api:
            def containers(self, **kwargs):
                return [{"Id": "gone"}, {"Id": "live"}]

            def inspect_container(self, container_id):
                if container_id in removed:
                    raise NotFound("No such container: " + container_id)
                return {"Id": container_id}

        return ContainerCollection(client=SimpleNamespace(api=Api()))

    def test_listing_skips_containers_removed_while_enumerating(self):
        from docker.errors import NotFound
        collection = self._collection({"gone"})
        with self.assertRaises(NotFound):
            collection.list(all=True)  # docker-py default: one deletion fails the listing
        _inventory_module().install()
        self.assertEqual([c.id for c in collection.list(all=True, filters={"label": ["x"]})],
                         ["live"])


if __name__ == "__main__":
    unittest.main()
