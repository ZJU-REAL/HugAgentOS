"""沙箱 provider 的服务循环亲和性回归 —— 对应"一次会话重建 44 个空沙箱"的事故。

事故链条（生产日志实测）：

- provider 是**进程级单例**，平台内置子智能体（explorer/worker/reviewer）**复用主对话
  的 session_id**，为的是看同一份 workspace；当时它们跑在独立线程的独立事件循环上。
  如今子智能体跑在父对话的循环上，但工作线程里 ``asyncio.run`` 起的临时循环、脚本和
  测试仍会从别的循环碰到同一个 provider。
- opensandbox SDK 的 Sandbox / CodeInterpreter、``SandboxPool`` 的锁、共享 httpx client
  都在首次使用时绑定当时的运行循环，被另一个循环碰就抛
  ``is bound to a different event loop``；那个循环 ``loop.close()`` 之后，主循环
  再用同一批对象就变成 ``Event loop is closed``。
- 这些异常被判成"沙箱坏了"→ 标记 stale → 下次 acquire 重建一个**全新空沙箱**，
  主智能体先前写在 ``/workspace`` 下的文件随之消失。

所以这里锁的是：provider 上钉了服务循环之后，**跨循环调用必须转发回服务循环执行**，
让 SDK 对象始终只被创建它的那个循环碰。
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from core.workspace.sandbox.processes.dispatch import on_service_loop


class _FakeProvider:
    """只保留亲和层需要的两样东西：服务循环，和一个绑循环的"SDK 对象"。"""

    def __init__(self):
        self._service_loop = None
        # 必须保持 unset：已 set 的 Event 上 wait() 不碰循环，跨循环也不会抛。
        self._bound_primitive = asyncio.Event()

    @on_service_loop
    async def touch_sdk(self):
        # 挂一个真实等待者，让 Event 绑定当前运行循环；换个循环再来就抛
        # "is bound to a different event loop"，与生产日志逐字一致。
        waiter = asyncio.ensure_future(self._bound_primitive.wait())
        await asyncio.sleep(0)
        self._bound_primitive.set()
        await waiter
        self._bound_primitive.clear()
        return id(asyncio.get_running_loop())


async def _run_in_own_loop(coro_factory):
    """在独立线程的独立事件循环里跑一次，模拟工作线程里的临时循环。

    必须走 ``run_in_executor`` 等它，**不能**同步 ``join()``：转发的前提就是服务
    循环在等待期间照常运转（见 ``dispatch.on_service_loop`` 的无死锁说明），
    同步阻塞服务循环会直接死锁。
    """
    box = {}

    def _thread():
        loop = asyncio.new_event_loop()
        try:
            box["result"] = loop.run_until_complete(coro_factory())
        except BaseException as exc:  # noqa: BLE001 — 要把异常带回主线程断言
            box["error"] = exc
        finally:
            loop.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(pool, _thread), timeout=10
        )
    return box


async def test_cross_loop_call_is_forwarded_to_service_loop():
    """别的循环调用必须落在服务循环上；那个循环关闭后，主循环继续用不受影响。"""
    provider = _FakeProvider()
    provider._service_loop = asyncio.get_running_loop()
    service_loop_id = id(provider._service_loop)

    assert await provider.touch_sdk() == service_loop_id
    box = await _run_in_own_loop(provider.touch_sdk)
    assert "error" not in box, f"跨循环调用不该抛：{box.get('error')!r}"
    assert box["result"] == service_loop_id, "跨循环调用没有被转发到服务循环"
    assert await provider.touch_sdk() == service_loop_id


async def test_exception_propagates_back_across_loops():
    """服务循环里抛的异常要原样传回调用方循环，不能被转发层吞掉或改写。"""

    class _FailingProvider:
        _service_loop = asyncio.get_running_loop()

        @on_service_loop
        async def blow_up(self):
            raise LookupError("sandbox gone")

    box = await _run_in_own_loop(_FailingProvider().blow_up)
    assert isinstance(box.get("error"), LookupError)
    assert str(box["error"]) == "sandbox gone"


def test_closed_service_loop_rejects_execution():
    provider = _FakeProvider()
    provider._service_loop = asyncio.new_event_loop()
    provider._service_loop.close()
    with pytest.raises(RuntimeError, match="service event loop is closed"):
        asyncio.run(provider.touch_sdk())
