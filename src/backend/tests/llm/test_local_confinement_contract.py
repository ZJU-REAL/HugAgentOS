"""The confinement decision belongs to the user's permission preset.

There are exactly two outcomes and no third: the preset the user picked either
waives confinement, or the command runs under the OS sandbox. "The host has no
backend, so run it anyway" is not one of them — that is the failure mode this
module exists to keep out.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from core.sandbox.constants import (
    APPROVAL_ASK,
    APPROVAL_AUTO,
    APPROVAL_FULL,
    FAIL_CLOSED_MODE,
    UNCONFINED_APPROVAL_MODES,
)
from core.sandbox.permissions.dispatch_models import LocalCommandAuthorization, LocalConfinementUnavailableError
from core.sandbox.permissions.os_gate import LocalAccessDecision
from core.sandbox.oslayer import AccessMode, SandboxUnavailableError, SandboxUnenforceableError

_CONFINE = "core.sandbox.permissions.os_gate.confine"


def _authorization(mode: str, workspace: str) -> LocalCommandAuthorization:
    return LocalCommandAuthorization(
        command="ls -la",
        approval_mode=mode,
        workspace_root=workspace,
        access=LocalAccessDecision(
            approval_mode=mode,
            unconfined=mode in UNCONFINED_APPROVAL_MODES,
            writable_roots=(workspace,),
        ),
    )


@pytest.mark.parametrize(
    "mode,confined",
    [
        (APPROVAL_ASK, True),
        (APPROVAL_AUTO, True),
        (APPROVAL_FULL, False),
        (FAIL_CLOSED_MODE, True),
        ("something-new", True),
    ],
)
def test_only_the_unrestricted_preset_waives_confinement(mode, confined, tmp_path):
    """An unrecognised preset is confined, never treated as the loosest one."""
    assert _authorization(mode, str(tmp_path)).confined is confined


def test_the_unrestricted_preset_runs_without_a_launch(tmp_path):
    """`full` means "run it as me"; honouring that is the setting, not a fallback."""
    with patch(_CONFINE) as confine:
        assert _authorization(APPROVAL_FULL, str(tmp_path)).confine() is None
    confine.assert_not_called()


@pytest.mark.parametrize("mode", [APPROVAL_ASK, APPROVAL_AUTO, FAIL_CLOSED_MODE])
def test_a_missing_backend_refuses_the_command(mode, tmp_path):
    reason = "本机缺少 Linux 沙箱运行器 bwrap（bubblewrap）"
    with patch(_CONFINE, side_effect=SandboxUnavailableError(reason)):
        with pytest.raises(LocalConfinementUnavailableError) as excinfo:
            _authorization(mode, str(tmp_path)).confine()

    message = str(excinfo.value)
    assert reason in message
    # The refusal has to tell the user which choice would let this run.
    assert "权限档" in message


def test_a_policy_the_platform_cannot_enforce_refuses_too(tmp_path):
    reason = "Windows 低完整性沙箱无法限制读取范围，已拒绝执行"
    with patch(_CONFINE, side_effect=SandboxUnenforceableError(reason)):
        with pytest.raises(LocalConfinementUnavailableError) as excinfo:
            _authorization(APPROVAL_ASK, str(tmp_path)).confine()
    assert reason in str(excinfo.value)


def test_an_available_backend_produces_a_real_launch(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    launch = _authorization(APPROVAL_ASK, str(workspace)).confine()

    assert launch is not None
    assert launch.backend
    assert launch.argv_prefix


@pytest.mark.parametrize("may_write", [True, False])
def test_a_command_can_write_its_own_session_directory_when_the_preset_lets_it(
    may_write, tmp_path
):
    """The session directory lies inside the writable workspace, and narrower wins.

    Naming it as readable on its own took writing away from every command.
    """
    session = tmp_path / "workspace" / ".sessions" / "one"
    session.mkdir(parents=True)
    authorization = LocalCommandAuthorization(
        command="touch x",
        approval_mode=APPROVAL_ASK,
        workspace_root=str(session),
        access=LocalAccessDecision(
            approval_mode=APPROVAL_ASK,
            writable_roots=(str(tmp_path / "workspace"),) if may_write else (),
            denied_paths=(str(tmp_path),),
        ),
    )
    with patch(_CONFINE) as confine:
        authorization.confine()

    [policy, context] = confine.call_args.args
    around = [
        entry
        for entry in policy.filesystem.resolve(context).entries
        if session.is_relative_to(entry.path)
    ]
    assert around[-1].access is (AccessMode.WRITE if may_write else AccessMode.READ)
