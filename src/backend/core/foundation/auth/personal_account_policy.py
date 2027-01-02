"""Single-tenant account policy for the community edition: no seats, organizations, roles or teams."""

from core.foundation.infra.exceptions import AppException


class AccountCapacityExceeded(AppException):
    """Neutral account-admission exception; CE never raises it."""


def account_capacity_block_reason(db) -> None:
    return None


def validate_registration_credential(db, credential: str):
    return True, None, None


def claim_registration_credential(db, credential: str, user_id: str):
    return True, None


def registration_credential_id(validated) -> None:
    return None


def add_invited_account_to_scope(db, validated, user_id: str) -> None:
    return None


def validate_account_scope(db, scope_id) -> bool:
    return scope_id is None


def add_account_to_scope(db, scope_id, user_id: str, role: str) -> None:
    return None


def list_account_scopes(db, user_id: str) -> list:
    return []


def extend_current_account(db, user_id: str, data: dict) -> dict:
    """CE has no organization fields to add to the current account."""
    return data


def default_capability_layers_for_user(db, user_id: str) -> tuple[()]:
    """CE has no organization-scoped role or team default layers."""
    return ()


def extend_agent_visibility_filters(db, user_id: str, agent_model, filters: list):
    """CE exposes only the caller's personal agents and enabled built-ins."""
    return filters


__all__ = [
    "AccountCapacityExceeded",
    "account_capacity_block_reason",
    "add_account_to_scope",
    "add_invited_account_to_scope",
    "claim_registration_credential",
    "default_capability_layers_for_user",
    "extend_agent_visibility_filters",
    "extend_current_account",
    "list_account_scopes",
    "registration_credential_id",
    "validate_account_scope",
    "validate_registration_credential",
]
