"""Which owner handles a run of each kind. A change here changes who settles orphaned runs."""

from core.runs import constants


def test_every_owner_handles_the_kinds_it_is_responsible_for():
    assert set(constants.COOPERATIVE_KINDS) == {"plan_execute", "autonomous_loop"}
    assert set(constants.WORKFLOW_KINDS) == {"plan_execute", "plan_generate", "autonomous_loop"}
    assert set(constants.WATCHDOG_KINDS) == {
        "plan_execute",
        "autonomous_loop",
        "personal_agent_turn",
    }
    assert set(constants.SAFE_STOP_ORPHAN_KINDS) == {
        "personal_agent_task",
        "automation_plan",
        "automation_prompt",
        "batch_item",
        "internal_job_agent",
        "legacy_chat_stream",
        "plan_generate",
    }
    assert set(constants.BACKGROUND_RUN_KINDS) == {
        "automation_plan",
        "automation_prompt",
        "internal_job_agent",
        "legacy_chat_stream",
    }


def test_every_named_kind_has_an_owner():
    named = {
        value for name, value in vars(constants).items() if name.lstrip("_").startswith("KIND_")
    }
    assert named == {*constants.SAFE_STOP_ORPHAN_KINDS, *constants.WATCHDOG_KINDS}
