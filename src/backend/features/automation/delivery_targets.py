"""Scheduled-task delivery target model."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

_VALID_TYPES = ("inapp", "channel", "email")


def resolve_delivery_targets(extra_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    targets = extra_data.get("delivery_targets") if isinstance(extra_data, dict) else None
    if isinstance(targets, list) and targets:
        out = [dict(t) for t in targets if isinstance(t, dict) and t.get("type") in _VALID_TYPES]
        if out:
            return out
    return [{"type": "inapp"}]


def build_delivery_targets(channel_origin: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    origin = channel_origin or {}
    cid, conv = origin.get("channel_id"), origin.get("conversation_id")
    if cid and conv:
        return [{"type": "inapp"}, {"type": "channel", "channel_id": cid, "conversation_id": conv}]
    return [{"type": "inapp"}]


def describe_targets(targets: List[Dict[str, Any]]) -> str:
    labels = [
        "站内" if t.get("type") == "inapp"
        else "渠道会话" if t.get("type") == "channel"
        else f"邮件({t.get('to', '')})"
        for t in targets if t.get("type") in _VALID_TYPES
    ]
    return "、".join(labels) or "站内"
