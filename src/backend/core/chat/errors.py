"""What a chat client is told when a turn cannot start or fails."""

from __future__ import annotations

from core.chat.admission.sequencer import ChatBusyError
from core.foundation.harness.capability_errors import CapabilityError
from core.foundation.infra.exceptions import FirstResponseTimeoutError
from fastapi import HTTPException

_CAPABILITY_ERROR_MESSAGES = {
    "dependency_missing": "所选能力的必要依赖尚不可用，本轮已停止。请在能力中心查看依赖状态，准备或启用所需组件。",
    "package_missing": "所选能力尚未准备完成，本轮已停止。请在能力中心准备后重试。",
    "name_conflict": "所选能力存在同名冲突，本轮已停止。请在能力中心选择要使用的来源。",
    "view_unavailable": "本机能力目录暂时无法更新，本轮已停止。请关闭占用该目录的程序后重试。",
    "integrity_failed": "能力文件或返回内容未通过完整性检查，本轮已停止。请在能力中心检查并重新准备。",
    "install_conflict": "能力安装目录存在冲突，本轮已停止。请在能力中心检查目录状态。",
    "cloud_unavailable": "云端能力暂时无法连接，本轮已停止。恢复连接后请重试。",
    "permission_denied": "所选云端能力的当前授权不可用，本轮已停止。请重新登录或联系管理员。",
}
_ERROR_KEYWORD_MESSAGES = (
    (("rate limit", "429"), "请求过于频繁，请稍后重试"),
    (("timeout",), "请求超时，请稍后重试"),
    (("connection",), "服务连接失败，请稍后重试"),
    (("api key", "authentication", "401"), "模型服务认证失败，请联系管理员"),
    (("502", "503", "bad gateway"), "模型服务暂时不可用，请稍后重试"),
)


def resolve_user_facing_error(exc: Exception) -> str:
    """Map exceptions to user-friendly Chinese error strings."""
    if isinstance(exc, FirstResponseTimeoutError):
        return str(exc)
    if isinstance(exc, CapabilityError):
        return _CAPABILITY_ERROR_MESSAGES.get(
            exc.code, "所选能力当前不可用，本轮已停止。请在能力中心检查状态。"
        )
    msg = str(exc).lower()
    for needles, text in _ERROR_KEYWORD_MESSAGES:
        if any(needle in msg for needle in needles):
            return text
    return "请求处理失败，请稍后重试"


def chat_busy_http_exception(exc: ChatBusyError) -> HTTPException:
    """Expose the active durable run without leaking database internals."""

    return HTTPException(
        status_code=409,
        detail={
            "code": "chat_busy",
            "message": "该会话已有任务正在运行，请续播当前任务或稍后再试",
            "active_run": {
                "run_id": exc.active_run.run_id,
                "message_id": exc.active_run.message_id,
                "status": exc.active_run.status,
            },
        },
    )
