"""Live dispatch authority and account/module isolation regressions."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from core.agent.interaction.confirmation.pending import approve_current_policy
from core.workspace.sandbox.permissions.account import AccountPolicy, read_account_mode
from core.workspace.sandbox.permissions.authority import (
    CREDENTIAL_SCOPE_KEYS,
    ApprovalAuthority,
    credential_scoped,
    resolve_run_authority,
)
from tests.llm.test_approval_modes import _DELETE, _service, _tool_call
from tests.orchestration.hook_support import run_permission
from tests.storage.project_fixtures import team  # noqa: F401


def _unavailable(*args):
    raise OSError("account policy must not be, or cannot be, read")


@pytest.mark.parametrize(
    "initial,account,executes,asks",
    [
        ("ask", "full", True, 0),
        ("full", "ask", False, 1),
        ("full", _unavailable, False, 0),  # an unreadable policy blocks without a prompt
        ("ask", None, False, 1),  # an explicit module policy is never replaced by the account's
    ],
)
async def test_running_dispatch_rechecks_account_mode(
    monkeypatch, initial, account, executes, asks
):
    service = _service(initial)
    if account:
        service.runtime = replace(service.runtime, authority=ApprovalAuthority.ACCOUNT)
    policy = (
        (lambda user, chat: AccountPolicy(user, chat, account))
        if isinstance(account, str)
        else _unavailable
    )
    monkeypatch.setattr("core.workspace.sandbox.permissions.account.account_policy", policy)
    gate = AsyncMock(return_value={"error": "not approved"})
    monkeypatch.setattr("core.agent.interaction.confirmation.gate", gate)

    async def execute(**kwargs):
        yield "executed"

    call = {"tool_call": _tool_call(*_DELETE)}
    result = [item async for item in run_permission(service, call, execute)]
    assert (result == ["executed"]) is executes
    assert gate.await_count == asks


def test_api_visitor_and_other_owner_cannot_use_account_policy(team):
    from core.foundation.auth.accounts.users import UserService
    from core.foundation.db.models import ChatSession

    db, _ = team
    UserService(db).update_user_metadata("alice", {"tool_approval_mode": "full"})
    scopes = {
        "visitor": {"agent_api_scope": {"public_chat_visitor": "visitor"}},
        "api": {"project_api_scope": {"api_key_id": "key"}},
    }
    for chat, scope in scopes.items():
        db.add(ChatSession(chat_id=chat, user_id="alice", extra_data=scope))
    db.commit()
    assert read_account_mode("alice", "alice") == "full"
    for chat in ("visitor", "api", "bob", "missing"):
        assert read_account_mode("alice", chat) is None


async def test_pending_policy_never_answers_untrusted_or_design_prompts(monkeypatch):
    monkeypatch.setattr(
        "core.agent.interaction.confirmation.pending.read_account_mode", _unavailable
    )
    for prompt in ({"kind": "myspace"}, {"kind": "design_pick", "_approval_user_id": "alice"}):
        assert not await approve_current_policy("chat", "one", prompt)


def test_credential_scopes_never_resolve_to_account_authority():
    assert all(credential_scoped({key: {"api_key_id": "key"}}) for key in CREDENTIAL_SCOPE_KEYS)
    assert not credential_scoped({}) and not credential_scoped(None)
    for evaluation, credential, profile, expected in (
        (False, True, True, ApprovalAuthority.CREDENTIAL),
        (True, True, False, ApprovalAuthority.EVALUATION),
        (False, False, True, ApprovalAuthority.RUN),
        (False, False, False, ApprovalAuthority.ACCOUNT),
    ):
        resolved = resolve_run_authority(
            evaluation=evaluation, credential=credential, profile=profile
        )
        assert resolved is expected
