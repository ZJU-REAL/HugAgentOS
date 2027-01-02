"""Two admins editing prompts at once: saves made in between are merged, never lost."""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from api.deps import require_system_settings
from api.middleware.error_handler import setup_error_handlers
from api.routes.v1 import prompt_management
from core.foundation.db.engine import get_db
from core.agent.prompt_pool import storage as prompt_storage
from core.agent.prompt_pool import versions as prompt_versions
from tests.prompts.test_prompt_version_freshness import prompt_db  # noqa: F401

BASE = "/v1/admin/prompts"


def _editor_from_header(request: Request) -> str:
    return request.headers.get("x-test-editor", "alice")


@pytest.fixture
def console(prompt_db):  # noqa: F811
    _url, sessions = prompt_db

    def db():
        with sessions() as session:
            yield session

    app = FastAPI()
    setup_error_handlers(app)
    app.include_router(prompt_management.router)
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[require_system_settings] = lambda: None
    # Each request says which administrator it is, as a signed-in session would.
    app.dependency_overrides[prompt_management.prompt_editor] = (
        _editor_from_header
    )
    return TestClient(app)


def _part(part_id: str, content: str) -> dict:
    return {"part_id": part_id, "display_name": part_id, "content": content}


def _create(console, vid: str, *parts) -> dict:
    res = console.post(
        f"{BASE}/versions", json={"id": vid, "kind": "code_exec", "parts": list(parts)}
    )
    assert res.status_code == 200, res.text
    return res.json()["data"]


def test_versions_carry_revision_and_author(console):
    created = _create(console, "v2", _part("a", "A0"))
    assert created["revision"] == 1 and created["updated_by"] == "alice"

    got = console.get(f"{BASE}/versions/code_exec/v2").json()["data"]
    assert got["revision"] == 1 and got["updated_by"] == "alice"
    listed = console.get(f"{BASE}/versions", params={"kind": "code_exec"}).json()["data"]
    item = next(v for v in listed["versions"] if v["id"] == "v2")
    assert item["revision"] == 1 and item["updated_by"] == "alice"


def _put(console, vid, loaded, parts, editor="alice", **extra):
    return console.put(
        f"{BASE}/versions/code_exec/{vid}",
        headers={"x-test-editor": editor},
        json={
            "kind": "code_exec",
            "parts": parts,
            "revision": loaded["revision"],
            "base": {
                "name": loaded["name"],
                "description": loaded["description"],
                "parts": loaded["parts"],
            },
            **extra,
        },
    )


def test_two_stale_saves_of_different_parts_both_survive(console):
    _create(console, "v2", _part("a", "A0"), _part("b", "B0"))
    loaded = console.get(f"{BASE}/versions/code_exec/v2").json()["data"]

    first = _put(console, "v2", loaded, [_part("a", "A by first"), _part("b", "B0")])
    assert first.status_code == 200, first.text
    assert first.json()["data"]["merge"]["merged"] is False
    second = _put(
        console, "v2", loaded, [_part("a", "A0"), _part("b", "B by second")], editor="bob"
    )
    assert second.status_code == 200, second.text

    data = second.json()["data"]
    assert data["merge"] == {
        "merged": True,
        "merged_with": "alice",
        "conflicts": [],
        "conflict_copy": None,
        "recreated": False,
    }
    assert data["revision"] == loaded["revision"] + 2
    assert {p["part_id"]: p["content"] for p in data["parts"]} == {
        "a": "A by first",
        "b": "B by second",
    }
    stored = prompt_versions.get_version("code_exec", "v2")
    assert {p["part_id"]: p["content"] for p in stored["parts"]} == {
        "a": "A by first",
        "b": "B by second",
    }


def test_same_line_clash_keeps_the_later_save_and_a_conflict_copy(console):
    _create(console, "v2", _part("a", "intro\nrule\noutro\n"))
    loaded = console.get(f"{BASE}/versions/code_exec/v2").json()["data"]
    assert _put(console, "v2", loaded, [_part("a", "intro\nFIRST\noutro\n")]).status_code == 200

    res = _put(console, "v2", loaded, [_part("a", "intro\nSECOND\noutro\n")])
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["parts"][0]["content"] == "intro\nSECOND\noutro\n"
    merge = data["merge"]
    assert merge["merged"] is True
    assert merge["conflicts"] == [{"part_id": "a", "field": "content"}]
    copy_id = merge["conflict_copy"]
    assert copy_id and copy_id.startswith("v2-conflict-")

    listed = console.get(f"{BASE}/versions", params={"kind": "code_exec"}).json()["data"]
    assert copy_id in {v["id"] for v in listed["versions"]}
    copy = console.get(f"{BASE}/versions/code_exec/{copy_id}").json()["data"]
    assert copy["parts"][0]["content"] == "intro\nFIRST\noutro\n"


def test_saving_a_version_deleted_meanwhile_recreates_it(console):
    _create(console, "v2", _part("a", "A0"))
    loaded = console.get(f"{BASE}/versions/code_exec/v2").json()["data"]
    assert console.delete(f"{BASE}/versions/code_exec/v2").status_code == 200

    res = _put(console, "v2", loaded, [_part("a", "late")])
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["merge"]["recreated"] is True
    assert data["parts"][0]["content"] == "late"
    assert prompt_versions.get_version("code_exec", "v2")["parts"][0]["content"] == "late"

    # Without a revision the old behaviour stands: missing is 404, not a re-create.
    assert console.delete(f"{BASE}/versions/code_exec/v2").status_code == 200
    res = console.put(f"{BASE}/versions/code_exec/v2", json={"kind": "code_exec"})
    assert res.status_code == 404
    assert prompt_versions.get_version("code_exec", "v2") is None


def test_reading_the_pool_does_not_touch_any_version(console):
    prompt_versions.seed_from_filesystem()
    before = {(v["kind"], v["id"]): v["revision"] for v in prompt_versions.list_versions()}
    for path in ("/versions", "/kinds", "/active", "/parts", "/export"):
        assert console.get(f"{BASE}{path}").status_code == 200, path
    after = {(v["kind"], v["id"]): v["revision"] for v in prompt_versions.list_versions()}
    assert after == before


def test_part_writes_work_on_a_fresh_database(console):
    assert prompt_versions.get_active_version("system") is None
    assert console.get(f"{BASE}/parts").json()["data"] == []
    res = console.put(f"{BASE}/parts/a", json={"content": "A", "display_name": "a"})
    assert res.status_code == 200, res.text
    assert "a" in _active_system_parts()


def test_creating_an_existing_id_is_a_conflict(console, monkeypatch):
    _create(console, "v2", _part("a", "A0"))
    res = console.post(f"{BASE}/versions", json={"id": "v2", "kind": "code_exec"})
    assert res.status_code == 409

    # Two creators racing past the existence check: the insert itself refuses the second.
    with monkeypatch.context() as patch:
        patch.setattr(prompt_versions, "get_version", lambda *a, **k: None)
        patch.setattr(prompt_storage, "get_version", lambda *a, **k: None)
        res = console.post(
            f"{BASE}/versions", json={"id": "v2", "kind": "code_exec", "parts": [_part("a", "X")]}
        )
    assert res.status_code == 409, res.text
    assert prompt_versions.get_version("code_exec", "v2")["parts"][0]["content"] == "A0"


def test_delete_and_activate_errors(console):
    prompt_versions.seed_from_filesystem()
    assert console.delete(f"{BASE}/versions/code_exec/default").status_code == 400
    assert console.delete(f"{BASE}/versions/code_exec/nope").status_code == 404
    assert console.post(f"{BASE}/versions/code_exec/nope/activate").status_code == 404


def _active_system_parts() -> dict:
    active = prompt_versions.get_active_version("system")
    return {p["part_id"]: p for p in active["parts"]}


def test_part_edits_by_two_admins_on_different_parts_both_survive(console, monkeypatch):
    prompt_versions.seed_from_filesystem()
    active_id = prompt_versions.get_active_version("system")["id"]

    # Admin B saves part "b" right after admin A's request has read the parts.
    real_mutate = prompt_versions.mutate_version_parts
    fired = []

    def racing_mutate(kind, version_id, mutate, **kwargs):
        def wrapped(parts):
            result = mutate(parts)
            if not fired:
                fired.append(True)
                real_mutate(
                    kind,
                    version_id,
                    lambda ps: ps + [{**_part("b", "from B"), "sort_order": 9999}],
                )
            return result

        return real_mutate(kind, version_id, wrapped, **kwargs)

    monkeypatch.setattr(prompt_versions, "mutate_version_parts", racing_mutate)
    res = console.put(
        f"{BASE}/parts/a", json={"content": "from A", "display_name": "a", "sort_order": 5}
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"] == {"part_id": "a", "message": "Part saved"}
    assert fired

    parts = _active_system_parts()
    assert parts["a"]["content"] == "from A"
    assert parts["b"]["content"] == "from B"
    assert prompt_versions.get_active_version("system")["id"] == active_id


def test_part_routes_keep_their_shapes(console):
    prompt_versions.seed_from_filesystem()
    assert console.put(
        f"{BASE}/parts/a", json={"content": "A", "display_name": "a", "sort_order": 1}
    ).status_code == 200
    assert console.put(
        f"{BASE}/parts/b", json={"content": "B", "display_name": "b", "sort_order": 2}
    ).status_code == 200

    res = console.put(
        f"{BASE}/order",
        json={"order": [{"part_id": "a", "sort_order": 20}, {"part_id": "b", "sort_order": 10}]},
    )
    assert res.json()["data"] == {"message": "Order updated"}
    parts = _active_system_parts()
    assert parts["a"]["sort_order"] == 20 and parts["b"]["sort_order"] == 10

    res = console.post(
        f"{BASE}/import",
        json={"parts": [_part("a", "A2"), _part("c", "C")], "overwrite": False},
    )
    assert res.json()["data"] == {"created": 1, "updated": 0, "message": "Import complete"}
    res = console.post(f"{BASE}/import", json={"parts": [_part("a", "A3")]})
    assert res.json()["data"] == {"created": 0, "updated": 1, "message": "Import complete"}
    parts = _active_system_parts()
    assert parts["a"]["content"] == "A3" and parts["c"]["content"] == "C"

    res = console.delete(f"{BASE}/parts/b")
    assert res.json()["data"] == {"part_id": "b", "message": "Part removed from active version"}
    assert "b" not in _active_system_parts()
    assert console.delete(f"{BASE}/parts/b").status_code == 404


def test_saves_are_recorded_under_the_signed_in_administrator():
    from core.foundation.auth.backend import UserContext

    user = UserContext(user_id="u-42", user_center_id="c-42", username="zhangsan")
    named = asyncio.run(prompt_management.prompt_editor(granted="u-42", user=user))
    assert named == "zhangsan"
    token = asyncio.run(prompt_management.prompt_editor(granted="config_token", user=None))
    assert token == prompt_management.CONSOLE_TOKEN_EDITOR
