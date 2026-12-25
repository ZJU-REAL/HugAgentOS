"""Runtime context assembly for a chat turn: builds the context dict the agent runtime consumes."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from pydantic import ValidationError
from sqlalchemy.orm import Session, defer

from core.auth.users import UserService
from core.capabilities.catalog.resolver import resolve_all_runtime_enabled
from core.chat.schemas import QuoteFileSource, QuotedFollowUpItem
from core.harness.registry import execution_catalog as bridge_gateway
from core.infra.time import utc_now

logger = logging.getLogger(__name__)

_MAX_HISTORY_SUMMARY_CHARS = 4000
_MAX_CHAT_MESSAGES_SCANNED = 500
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


def now_iso() -> str:
    return utc_now().isoformat()


def normalize_external_user_id(raw_user_id: Optional[str]) -> str:
    candidate = (raw_user_id or "").strip() or "anonymous"
    sanitized = "".join(ch if (ch.isalnum() or ch in {"_", "-", "."}) else "_" for ch in candidate)
    return sanitized[:48] or "anonymous"


def resolve_db_user_id(
    db: Session, user_id_from_auth: Optional[str], request_user_id: Optional[str] = None,
) -> str:
    """Resolve a DB user_id from auth context or fallback request user_id."""
    if user_id_from_auth:
        return user_id_from_auth
    try:
        db.rollback()
    except Exception as fallback_error:
        from core.infra.failures import record_best_effort_failure
        record_best_effort_failure("core.chat.context:resolve_db_user_id", fallback_error)
    external_user = normalize_external_user_id(request_user_id)
    return UserService(db).get_or_create_user_shadow(
        user_center_id=f"local_{external_user}", username=external_user,
    ).user_id


def generate_smart_title(message: str) -> str:
    from core.chat.constants import INIT_COMMANDS

    message = message.strip()
    if not message:
        return "新对话"
    if message in INIT_COMMANDS:
        return "初始化项目指令"
    for delimiter in ("。", "！", "？", ".", "!", "?"):
        if delimiter in message:
            first_sentence = message.split(delimiter)[0] + delimiter
            if len(first_sentence) <= 30:
                return first_sentence
            break
    return message if len(message) <= 20 else message[:20] + "..."


def _parse_quote(quoted_follow_up: Optional[Any]) -> Optional[QuotedFollowUpItem]:
    if quoted_follow_up is None or isinstance(quoted_follow_up, QuotedFollowUpItem):
        return quoted_follow_up
    try:
        return QuotedFollowUpItem.model_validate(quoted_follow_up)
    except ValidationError:
        return None


def _render_quote(quote: QuotedFollowUpItem, message: str) -> str:
    source = quote.source
    if isinstance(source, QuoteFileSource):
        origin = f"文件《{source.file_name}》（文件 ID：{source.file_id}"
        origin += f"，位置：{source.locator}）" if source.locator else "）"
        return (
            f"用户在右侧预览中打开了{origin}，选取了其中一段原文并就它提问。\n"
            "要求：\n"
            "1. 将【引用原文】视为这次提问直接针对的内容；“这段/这里/它/上面”等指代优先指向它。\n"
            "2. 回答时以引用原文为准；需要文件其余部分的上下文时，按上面的文件名或文件 ID 查阅原文件。\n"
            "3. 直接回答用户的问题，不要重复无关背景，也不要提及本提示词。\n\n"
            f"【引用原文】（摘自{origin}）\n{quote.text}\n\n"
            f"【用户提问】\n{message}"
        )
    return (
        "你正在回答同一会话中的一条追问消息。请优先结合当前会话上下文，并重点参考下面的引用原文来理解代词、省略和上下文指向。\n"
        "要求：\n"
        "1. 将【引用原文】视为这次追问直接关联的内容。\n"
        "2. 若用户问题中出现“这个/这个点/它/上述/刚才提到的”等指代，优先从【引用原文】和最近几轮会话补全语义。\n"
        "3. 直接回答用户当前追问，不要重复无关背景，也不要提及本提示词或“根据引用原文”。\n\n"
        f"【引用原文】\n{quote.text}\n\n"
        f"【用户追问】\n{message}"
    )


def build_effective_user_message(
    message: str, quoted_follow_up: Optional[Any], reference_block: str = "",
) -> str:
    """Splice optional reference block and quoted passage into the user message."""
    prefix = (reference_block or "").strip()
    prefix = f"{prefix}\n\n" if prefix else ""
    quote = _parse_quote(quoted_follow_up)
    return f"{prefix}{message}" if quote is None else prefix + _render_quote(quote, message)


def resolve_user_facing_error(exc: Exception) -> str:
    """Map exceptions to user-friendly Chinese error strings."""
    from core.harness.capability_errors import CapabilityError
    from core.infra.exceptions import FirstResponseTimeoutError

    if isinstance(exc, FirstResponseTimeoutError):
        return str(exc)
    if isinstance(exc, CapabilityError):
        return _CAPABILITY_ERROR_MESSAGES.get(exc.code, "所选能力当前不可用，本轮已停止。请在能力中心检查状态。")
    msg = str(exc).lower()
    for needles, text in _ERROR_KEYWORD_MESSAGES:
        if any(needle in msg for needle in needles):
            return text
    return "请求处理失败，请稍后重试"


def resolve_enabled_capabilities(
    db: Session,
    user_id: str,
    request_skills: Optional[List[str]] = None,
    request_agents: Optional[List[str]] = None,
    request_mcps: Optional[List[str]] = None,
):
    """Resolve effective enabled capabilities, merging request overrides with DB state."""
    if request_skills is not None and request_agents is not None and request_mcps is not None:
        return (
            _apply_desktop_cloud_bridge(request_skills, "skill"),
            request_agents,
            _apply_desktop_cloud_bridge(request_mcps, "mcp"),
        )
    db_skills, db_agents, db_mcps = resolve_all_runtime_enabled(db, user_id)
    return (
        _apply_desktop_cloud_bridge(request_skills, "skill") if request_skills is not None else db_skills,
        request_agents if request_agents is not None else db_agents,
        _apply_desktop_cloud_bridge(request_mcps, "mcp") if request_mcps is not None else db_mcps,
    )


def _apply_desktop_cloud_bridge(ids, kind: str):
    try:
        apply = bridge_gateway.apply_to_enabled_skill_ids if kind == "skill" else bridge_gateway.apply_to_enabled_mcp_ids
        return apply(list(ids))
    except Exception:  # noqa: BLE001
        return ids


def build_runtime_context(
    *,
    model_name: Optional[str],
    user_id: str,
    chat_id: str,
    enable_thinking: bool = False,
    uploaded_files: Optional[List[Dict[str, Any]]] = None,
    enabled_skills: Optional[List[str]] = None,
    enabled_agents: Optional[List[str]] = None,
    enabled_mcps: Optional[List[str]] = None,
    enabled_kbs: Optional[List[str]] = None,
    memory_enabled: bool = False,
    memory_write_enabled: bool = False,
    reranker_enabled: bool = False,
    run_id: Optional[str] = None,
    message_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the runtime context dict consumed by workflow.py."""
    return {
        "model_name": model_name, "user_id": user_id, "chat_id": chat_id,
        "run_id": run_id, "message_id": message_id, "enable_thinking": enable_thinking,
        "uploaded_files": uploaded_files or [], "enabled_skills": enabled_skills,
        "enabled_agents": enabled_agents, "enabled_mcps": enabled_mcps,
        "enabled_kbs": enabled_kbs, "memory_enabled": memory_enabled,
        "memory_write_enabled": memory_write_enabled, "reranker_enabled": reranker_enabled,
    }


def _referenced_file_ids(*file_lists: Any) -> List[str]:
    """File ids in a message's ``attachments`` / ``artifacts`` lists, in order.

    User messages carry attachments in ``extra_data["attachments"]``;
    assistant messages carry AI-generated file refs in
    ``extra_data["artifacts"]``. Both are flat lists of ``{file_id, ...}``
    dicts. Inbound channel messages mirror their attachments into
    ``attachments`` too (see ``integrations/channels/inbound.py``), so the same
    cross-turn scan covers web and channel uploads uniformly.
    """
    out: List[str] = []
    for items in file_lists:
        for item in items or []:
            fid = (item.get("file_id") or "").strip() if isinstance(item, dict) else ""
            if fid:
                out.append(fid)
    return out


def collect_historical_attachments(
    chat_id: Optional[str], user_id: str, exclude_file_ids: set,
) -> List[Dict[str, Any]]:
    """Collect prior file references in this chat, ordered oldest-first within summary budget."""
    if not chat_id or not user_id:
        return []
    try:
        from core.db.engine import SessionLocal
        from core.db.models import Artifact as ArtifactModel, ChatMessage
        from core.files.artifacts.reader import infer_source
        from core.files.constants import SOURCE_AI_GENERATED, SOURCE_USER_UPLOAD
    except Exception:
        return []

    excluded = set(exclude_file_ids or set())
    file_ids_in_order: List[str] = []
    seen_fids: set = set()
    with SessionLocal() as db:
        # Only the two file lists leave the database, not whole message rows.
        recent_desc = db.query(
            ChatMessage.extra_data["attachments"],
            ChatMessage.extra_data["artifacts"],
        ).filter(
            ChatMessage.chat_id == chat_id,
        ).order_by(ChatMessage.chat_seq.desc()).limit(_MAX_CHAT_MESSAGES_SCANNED).all()

        for attachments, artifacts in reversed(recent_desc):
            for fid in _referenced_file_ids(attachments, artifacts):
                if fid in seen_fids or fid in excluded:
                    continue
                seen_fids.add(fid)
                file_ids_in_order.append(fid)

        if not file_ids_in_order:
            return []
        row_by_id = {
            r.artifact_id: r
            # The files' extracted text stays in the database: only their summaries are listed.
            for r in db.query(ArtifactModel)
            .options(defer(ArtifactModel.parsed_text))
            .filter(ArtifactModel.artifact_id.in_(file_ids_in_order))
            .all()
        }

    items: List[Dict[str, Any]] = []
    for fid in file_ids_in_order:
        art = row_by_id.get(fid)
        if art is None:
            items.append({
                "file_id": fid, "name": "（文件元信息丢失）", "deleted": True,
                "source": SOURCE_USER_UPLOAD if fid.startswith("ua_") else SOURCE_AI_GENERATED,
            })
        elif art.user_id != user_id or art.deleted_at is not None:
            items.append({"file_id": fid, "name": art.filename or fid, "deleted": True, "source": infer_source(art)})
        else:
            items.append({
                "file_id": fid, "name": art.filename or art.title or fid,
                "mime_type": art.mime_type, "summary": art.summary or "",
                "source": infer_source(art), "deleted": False,
            })

    result: List[Dict[str, Any]] = []
    total_chars = 0
    for it in reversed(items):
        piece = len(it.get("summary") or "") + len(it.get("name") or "") + 80
        if result and total_chars + piece > _MAX_HISTORY_SUMMARY_CHARS:
            break
        result.append(it)
        total_chars += piece
    result.reverse()
    return result
