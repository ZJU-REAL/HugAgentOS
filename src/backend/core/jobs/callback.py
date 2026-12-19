"""Probe callback reachability per sandbox; remember the answer for that sandbox instance."""

import base64
import hashlib
import json
import logging
import shlex
from collections import OrderedDict
from typing import List, Optional, Tuple

from core.config.settings import settings

from .constants import CALLBACK_BASE_CACHE_MAX
from .files import _sbx_bash

logger = logging.getLogger(__name__)

# (session_id, user_id, confinement) -> (sandbox instance id, probed base).
# Reachability depends on the sandbox's own network, so the answer belongs to one
# sandbox instance: a recreated sandbox reports a new instance id and probes again,
# and a launch whose runner never called back drops the entry (forget_callback_base).
_probed: "OrderedDict[Tuple[str, str, str], Tuple[str, str]]" = OrderedDict()


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def callback_base_candidates() -> List[str]:
    """沙箱回调后端的候选基址，按可靠性排序。

    ⚠️ 这里**不能**只有一个写死的默认值。沙箱与后端的网络关系随部署形态而变：
    本机开发时沙箱不在 compose 网络里（只有宿主映射端口可达），而 HugAgentOS /
    主测试机上沙箱容器与 backend 同在一张 docker 网络（服务名可达，
    ``host.docker.internal`` 反而**解析不了**）。写死宿主的后果实测过：runner 起来后
    第一发回调就 ``Name or service not known`` 当场死掉，作业永远停在 pending、
    台账一条没有——用户只看见状态条上一个转圈的菊花，什么都不知道。

    所以改成候选表 + 启动前从沙箱里真探一次（见 ``resolve_callback_base``）。
    候选全部来自配置（``settings.server``）：后端服务地址 ``BACKEND_INTERNAL_URL``、
    前端反代 ``FRONTEND_INTERNAL_API_URL``、宿主网关 ``HOST_GATEWAY_API_URL``。
    ``JOB_CALLBACK_URL`` 仍然是最高优先级的手动覆盖。
    """
    server = settings.server
    if server.job_callback_url:
        return [server.job_callback_url]
    # The desktop runner is a host subprocess. Docker DNS names do not exist
    # there, and falling back to a different Docker instance would report job
    # progress to the wrong backend. Remote/container providers keep their list.
    if settings.deploy.is_local and settings.sandbox.provider == "script_runner":
        return [f"http://127.0.0.1:{server.port}"]
    ordered = (
        server.internal_url,  # 同网 docker：服务名直连后端（后端自身不带 /api 前缀）
        server.frontend_internal_api_url,  # 同网 docker：经前端 nginx 反代（/api 由它剥掉）
        server.host_gateway_api_url,  # 沙箱不在同网：回宿主映射端口
    )
    return list(dict.fromkeys(base for base in ordered if base))


def _confinement_key(sandbox_launch) -> str:
    """The job's OS confinement can cut the network, so it is part of the cache key."""
    if sandbox_launch is None:
        return ""
    to_json = getattr(sandbox_launch, "to_json", None)
    raw = json.dumps(to_json(), sort_keys=True, default=str) if to_json else repr(sandbox_launch)
    return hashlib.sha256(raw.encode()).hexdigest()


async def _sandbox_instance(session_id: str) -> Optional[str]:
    """Identity of the sandbox currently bound to the session; None when unknown.

    Unknown never caches: the job probes exactly as it did before the cache existed.
    """
    try:
        from core.sandbox import get_sandbox_provider

        return await get_sandbox_provider().current_sandbox_id(session_id)
    except Exception:  # noqa: BLE001
        logger.debug("[job] sandbox identity unavailable for callback cache", exc_info=True)
        return None


def forget_callback_base(*, session_id: str, user_id: str, sandbox_launch=None, base: str) -> None:
    """Drop a cached base after a launch through it never confirmed a callback."""
    key = (session_id, user_id, _confinement_key(sandbox_launch))
    cached = _probed.get(key)
    if cached is not None and cached[1] == base:
        del _probed[key]
        logger.info(
            "[job] callback base %s dropped for sandbox %s; next job probes again",
            base,
            cached[0],
        )


# 探测脚本：在沙箱里逐个候选打 /health，第一个应答的即选中。只用标准库，
# 因为沙箱镜像不保证有 curl。
_PROBE_SOURCE = r"""import json, sys, urllib.parse, urllib.request

for base in json.loads(sys.argv[1]):
    try:
        # The runner intentionally drops inherited env, so NO_PROXY from the
        # backend cannot prevent Windows registry proxies intercepting loopback.
        open_url = urllib.request.urlopen
        if urllib.parse.urlsplit(base).hostname in ("127.0.0.1", "localhost", "::1"):
            open_url = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        with open_url(base + "/health", timeout=4) as resp:
            if resp.status < 500:
                print("PICK " + base)
                sys.exit(0)
    except Exception:
        continue
print("NONE")
"""


async def resolve_callback_base(*, session_id: str, user_id: str, sandbox_launch=None) -> str:
    """从沙箱里探出一个真正可达的回调基址；一个都不通就抛错（**不许静默启动**）。

    宁可在提交作业这一步就失败——错误会原样回到模型和用户手上，而"启动成功但永远
    没有进度"是最贵的失败形态：驱动干等、状态条转圈、用户等一小时才发现什么都没发生。

    探出的基址按沙箱实例记住：同一个沙箱的后续作业不再探测；沙箱被重建（实例 id 变了）
    就重新探；经它启动的作业没收到运行回执时，调用方用 ``forget_callback_base`` 作废。
    """

    candidates = callback_base_candidates()
    if settings.server.job_callback_url:
        return candidates[0]  # 手动指定即信任，不浪费一次探测

    key = (session_id, user_id, _confinement_key(sandbox_launch))
    instance = await _sandbox_instance(session_id)
    cached = _probed.get(key)
    if instance is not None and cached is not None and cached[0] == instance:
        _probed.move_to_end(key)
        return cached[1]

    base = await _probe(
        candidates, session_id=session_id, user_id=user_id, sandbox_launch=sandbox_launch
    )
    # The probe may have created or replaced the sandbox; name the one it ran in.
    instance = await _sandbox_instance(session_id)
    if instance is not None:
        _probed[key] = (instance, base)
        _probed.move_to_end(key)
        while len(_probed) > CALLBACK_BASE_CACHE_MAX:
            _probed.popitem(last=False)
    else:
        _probed.pop(key, None)
    return base


async def _probe(candidates: List[str], *, session_id: str, user_id: str, sandbox_launch) -> str:
    payload = json.dumps(candidates, ensure_ascii=False)
    # Native Python cannot read Git Bash's /tmp namespace on Windows.
    # Execute the encoded source directly and quote the private interpreter.
    probe = f'import base64; exec(base64.b64decode("{_b64(_PROBE_SOURCE)}"))'
    cmd = f'"${{PY_BIN:-python3}}" -c {shlex.quote(probe)} {shlex.quote(payload)}'
    try:
        code, out, _err = await _sbx_bash(
            cmd,
            session_id=session_id,
            user_id=user_id,
            timeout=60,
            sandbox_launch=sandbox_launch,
        )
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"回调地址探测失败（沙箱不可用）: {exc}") from exc

    if code != 0:
        # Do not expose arbitrary child stderr; it may contain user credentials.
        raise RuntimeError(
            f"回调地址探测脚本执行失败（退出码 {code}），"
            "请检查沙箱的 Bash 和 Python 运行环境；这不是回调地址不可达的判定。"
        )

    for line in (out or "").splitlines():
        if line.startswith("PICK "):
            base = line[5:].strip().rstrip("/")
            logger.info("[job] callback base resolved: %s", base)
            return base

    raise RuntimeError(
        "沙箱连不上后端回调地址，作业无法上报进度，已拒绝启动。已尝试："
        + "、".join(candidates)
        + "。请在后端环境变量里设置 JOB_CALLBACK_URL 指向沙箱可达的后端地址"
        "（本机模式用 http://127.0.0.1:<端口>，同一 docker 网络用 http://backend:<端口>，"
        "跨网络用宿主映射地址）。"
    )
