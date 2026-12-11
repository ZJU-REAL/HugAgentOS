"""Behavioral checks for the refactoring gates."""
from pathlib import Path

from scripts.refactor.check_ce_paths import path_errors


def test_ce_missing_business_path_is_not_silently_ignored(tmp_path):
    manifest = {"overlay": "overlay", "exclude": ["src/missing.py"]}
    assert path_errors(tmp_path, manifest, []) == [
        "exclude: no source file matches src/missing.py"
    ]


def test_ce_safety_exception_retains_exclusion(tmp_path):
    manifest = {
        "overlay": "overlay", "exclude": ["private.key"],
        "optional_safety_excludes": ["private.key"],
    }
    assert path_errors(tmp_path, manifest, []) == []
    manifest["exclude"] = []
    assert path_errors(tmp_path, manifest, []) == [
        "Safety exception has no exclusion: private.key"
    ]


def test_ce_required_overlay_and_prune_input_are_different_phases(tmp_path):
    overlay = tmp_path / "overlay/src"
    overlay.mkdir(parents=True)
    (overlay / "only.py").write_text("")
    manifest = {
        "overlay": "overlay", "required_files": ["src/only.py"],
        "split": ["src/only.py"], "prunes": {"example": {"path": "src/only.py"}},
    }
    assert path_errors(tmp_path, manifest, []) == [
        "prunes.example: missing source src/only.py"
    ]





def test_deleted_tracked_file_cannot_satisfy_ce_path_gate(tmp_path):
    manifest = {"overlay": "overlay", "exclude": ["src/business.py"]}
    assert path_errors(tmp_path, manifest, ["src/business.py"]) == [
        "exclude: no source file matches src/business.py"
    ]


def test_ce_overlay_cannot_restore_moved_repository_exports(tmp_path):
    from scripts.refactor.check_ce_paths import path_errors
    path = tmp_path / "overlay/src/backend/core/db/repository/__init__.py"
    path.parent.mkdir(parents=True)
    path.write_text("from integrations.email.repository import EmailConnectionRepository\n")
    errors = path_errors(tmp_path, {"overlay": "overlay"}, [])
    assert len(errors) == 1 and "forwards moved ownership" in errors[0]
    path.write_text("from core.db.repository.user import UserRepository\n")
    assert path_errors(tmp_path, {"overlay": "overlay"}, []) == []
