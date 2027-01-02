"""Tests for core.capabilities.skills.deps.aggregator."""
from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.foundation.db.engine import Base
from core.foundation.db.models import AdminSkill
from core.capabilities.skills.deps.aggregator import aggregate_all, write_manifests


@pytest.fixture
def db():
    engine = create_engine("sqlite://", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _mk(skill_id: str, deps: dict, *, enabled: bool = True) -> AdminSkill:
    return AdminSkill(
        skill_id=skill_id,
        skill_content="---\nname: x\n---\nbody",
        display_name=skill_id,
        description="d",
        version="1.0.0",
        tags=[],
        allowed_tools=[],
        extra_files={},
        dependencies=deps,
        is_enabled=enabled,
    )


def test_no_skills(db):
    out = aggregate_all(db)
    assert "pandas" not in out["pip"]
    # Headers still rendered
    assert "DO NOT EDIT" in out["pip"]
    assert json.loads(out["npm"])["dependencies"] == {}
    assert "DO NOT EDIT" in out["apt"]


def _pip(name, version=None, source="manual"):
    return {"name": name, "source": source, **({"version": version} if version else {})}


@pytest.mark.parametrize(
    "requests, line",
    [
        # The more specific constraint wins.
        ([_pip("pandas", ">=1.0", "requirements.txt"), _pip("pandas", ">=1.5,<2.0", "static_scan")],
         "pandas>=1.5,<2.0"),
        ([_pip("pandas", ">=1.0", "requirements.txt"), _pip("pandas", "==2.1.0")], "pandas==2.1.0"),
        ([_pip("numpy", source="static_scan")], "numpy"),
        ([_pip("pandas", "^1.0", "pyproject.toml")], "pandas"),  # Poetry's ^ is not pip syntax
        ([_pip("pandas", "1.5.0")], "pandas>=1.5.0"),
    ],
)
def test_pip_requests_merge_into_one_line(db, requests, line):
    db.add_all([_mk(f"skill-{i}", {"pip": [request]}) for i, request in enumerate(requests)])
    db.add(_mk("off", {"pip": [_pip("disabled-only")]}, enabled=False))
    db.commit()
    pip = aggregate_all(db)["pip"]
    assert [l for l in pip.splitlines() if l.startswith(("pandas", "numpy"))] == [line]
    assert "disabled-only" not in pip


def test_npm_package_json(db):
    db.add(_mk("a", {"npm": [{"name": "pptxgenjs", "version": "^3.0", "source": "package.json"}]}))
    db.add(_mk("b", {"npm": [{"name": "lodash", "source": "static_scan"}]}))
    db.commit()
    doc = json.loads(aggregate_all(db)["npm"])
    assert doc["dependencies"]["pptxgenjs"] == "^3.0"
    assert doc["dependencies"]["lodash"] == "*"  # bare → "*"
    assert doc["private"] is True


def test_apt_packages(db):
    db.add(_mk("a", {"apt": [{"name": "pandoc", "source": "apt-requirements.txt"}]}))
    db.add(_mk("b", {"apt": [{"name": "libreoffice", "source": "manual"}]}))
    db.commit()
    apt = aggregate_all(db)["apt"]
    assert "pandoc" in apt and "libreoffice" in apt
    # Sorted
    lines = [l for l in apt.splitlines() if l and not l.startswith("#")]
    assert lines == sorted(lines)


def test_write_manifests_creates_and_tracks_changes(db, tmp_path):
    db.add(_mk("a", {"pip": [{"name": "pandas", "source": "manual"}]}))
    db.commit()
    info = write_manifests(db, repo_root=str(tmp_path))
    # Manifests belong to the Docker build context (``docker/sandbox/``), which the
    # writer creates when a fresh checkout does not have it yet.
    assert (tmp_path / "docker" / "sandbox" / "requirements-skills.txt").exists()
    assert (tmp_path / "docker" / "sandbox" / "package-skills.json").exists()
    assert (tmp_path / "docker" / "sandbox" / "apt-skills.txt").exists()
    assert "docker/sandbox/requirements-skills.txt" in info["changed"]

    # Second write with no DB change → no files changed
    info2 = write_manifests(db, repo_root=str(tmp_path))
    assert info2["changed"] == []
    assert info2["hash"] == info["hash"]


def test_write_manifests_repo_root_missing(db, tmp_path):
    with pytest.raises(FileNotFoundError):
        write_manifests(db, repo_root=str(tmp_path / "does_not_exist"))
