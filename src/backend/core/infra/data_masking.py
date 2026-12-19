"""Data masking utilities for sensitive information."""

import re
from typing import Any, Dict, List, Optional, Union


def mask_phone(phone: str) -> str:
    """Mask phone digits: 10+ keeps first 3 + last 4; 7-9 keeps first 2 + last 3; <7 unchanged."""
    if not phone:
        return phone
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 7:
        return phone
    return f"{digits[:3]}****{digits[-4:]}" if len(digits) >= 10 else f"{digits[:2]}***{digits[-3:]}"


def mask_email(email: str) -> str:
    """Mask email local part, keeping prefix and full domain."""
    if not email or "@" not in email:
        return email
    try:
        local, domain = email.split("@", 1)
        prefix = local if len(local) <= 1 else (local[0] if len(local) == 2 else local[:2])
        return f"{prefix}***@{domain}"
    except Exception:
        return email


def mask_id_card(id_card: str) -> str:
    """Mask ID card number."""
    if not id_card:
        return id_card
    clean = re.sub(r"[\s\-]", "", id_card)
    if len(clean) == 18:
        return f"{clean[:6]}********{clean[-4:]}"
    if len(clean) >= 10:
        return f"{clean[:4]}****{clean[-4:]}"
    return f"{clean[:2]}***{clean[-2:]}" if len(clean) >= 4 else id_card


def mask_bank_card(card_number: str) -> str:
    """Mask bank card number, showing only last 4 digits."""
    if not card_number:
        return card_number
    clean = re.sub(r"[\s\-]", "", card_number)
    return f"**** **** **** {clean[-4:]}" if len(clean) >= 8 else card_number


def mask_api_key(api_key: str, show_prefix: int = 4, show_suffix: int = 4) -> str:
    if not api_key:
        return api_key
    return "***" if len(api_key) <= show_prefix + show_suffix else f"{api_key[:show_prefix]}...{api_key[-show_suffix:]}"


def mask_password(password: str) -> str:
    return "***" if password else ""


def mask_token(token: str) -> str:
    if not token:
        return token
    return "***" if len(token) <= 8 else f"{token[:8]}..."


MASKING_RULES = {
    "phone": mask_phone, "email": mask_email, "id_card": mask_id_card, "bank_card": mask_bank_card,
    "api_key": mask_api_key, "password": mask_password, "token": mask_token,
    "secret": mask_password, "access_key": mask_api_key, "secret_key": mask_password,
}

_DEFAULT_FIELD_RULES = {
    "phone": "phone", "mobile": "phone", "telephone": "phone",
    "email": "email", "mail": "email", "id_card": "id_card", "id_number": "id_card",
    "bank_card": "bank_card", "card_number": "bank_card",
    "api_key": "api_key", "password": "password", "token": "token",
    "secret": "secret", "access_key": "access_key", "secret_key": "secret_key",
}
_DEFAULT_FIELD_PATTERNS = ["password", "token", "secret", "api_key", "access_key", "secret_key"]
_USER_RESPONSE_RULES = {"phone": "phone", "mobile": "phone", "email": "email", "id_card": "id_card", "id_number": "id_card"}
_LOG_MASK_PATTERNS = (
    (re.compile(r'"(password|token|secret|api_key)"\s*:\s*"[^"]*"', re.IGNORECASE), r'"\1": "***"'),
    (re.compile(r"Bearer\s+[\w\-\.]+", re.IGNORECASE), "Bearer ***"),
    (re.compile(r"(password|token|secret|api_key)\s*=\s*([^\s,;]+)", re.IGNORECASE), lambda m: f"{m.group(1)}=***"),
    (re.compile(r"\b\d{11}\b"), lambda m: mask_phone(m.group(0))),
    (re.compile(r"\b[\w\.-]+@[\w\.-]+\.\w+\b"), lambda m: mask_email(m.group(0))),
)


def mask_sensitive_data(
    data: Union[Dict, List, Any],
    rules: Optional[Dict[str, str]] = None,
    field_patterns: Optional[List[str]] = None,
) -> Union[Dict, List, Any]:
    """Recursively mask sensitive fields in dicts and lists."""
    all_rules = {**_DEFAULT_FIELD_RULES, **(rules or {})}
    patterns = _DEFAULT_FIELD_PATTERNS if field_patterns is None else field_patterns

    def _mask_value(key: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        key_lower = key.lower()
        if (mtype := all_rules.get(key_lower)) and mtype in MASKING_RULES:
            return MASKING_RULES[mtype](value)
        if any(p.lower() in key_lower for p in patterns):
            return mask_password(value)
        return value

    def _walk(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {k: _walk(_mask_value(k, v) if isinstance(v, str) else v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_walk(item) for item in obj]
        return obj

    return _walk(data)


def mask_user_response(user_data: Dict[str, Any]) -> Dict[str, Any]:
    return mask_sensitive_data(user_data, rules=_USER_RESPONSE_RULES)


def mask_log_data(log_data: Union[Dict, str]) -> Union[Dict, str]:
    if isinstance(log_data, dict):
        return mask_sensitive_data(log_data)
    if not isinstance(log_data, str):
        return log_data
    result = log_data
    for pattern, replacement in _LOG_MASK_PATTERNS:
        try:
            result = pattern.sub(replacement, result)
        except re.error:
            continue
    return result


__all__ = [
    "mask_phone", "mask_email", "mask_id_card", "mask_bank_card", "mask_api_key",
    "mask_password", "mask_token", "mask_sensitive_data", "mask_user_response", "mask_log_data",
]
