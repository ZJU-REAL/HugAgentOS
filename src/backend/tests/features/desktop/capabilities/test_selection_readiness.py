"""Unavailable installed skills cannot win implicit runtime selection."""
from features.desktop.capabilities import skill_paths
from features.desktop.capabilities import skills

from features.desktop.capabilities import registry
from tests.features.desktop.capabilities.test_desktop_capabilities_api import client, cloud, USER  # noqa: F401
from tests.features.desktop.capabilities.test_management_readiness import _cloud_skill, _item


def test_incompatible_cloud_candidate_does_not_override_compatible_builtin(
    client, monkeypatch, tmp_path
):
    iid, _ = _cloud_skill(
        client, monkeypatch, "platforms: [not-a-real-platform]", key="platform-choice"
    )
    assert not _item(client, "skill", iid)["usable"]
    root = tmp_path / "builtins"
    path = root / "platform-choice"
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text(
        "---\nname: platform-choice\ndescription: compatible\n---\nBuiltin\n"
    )
    monkeypatch.setattr(skill_paths, 'builtin_dir', lambda: root)
    resolution = skills.resolve_for_user(USER)
    assert resolution.chosen["platform-choice"].profile == "builtin"
    # An explicit request never silently falls back to the builtin copy.
    requested = skills.resolve_for_user(USER, requested={iid})
    assert "platform-choice" not in requested.chosen
    assert requested.reasons["platform-choice"] == "requested_not_ready"
    registry.set_preference("skill", "platform-choice", iid, chosen_by=USER)
    selected = skills.resolve_for_user(USER)
    assert "platform-choice" not in selected.chosen
    assert selected.reasons["platform-choice"] == "preferred_not_ready"
