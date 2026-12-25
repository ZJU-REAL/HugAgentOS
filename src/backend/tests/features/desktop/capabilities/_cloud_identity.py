"""桌面混合模式测试共用的云端身份、打包与云端桩。

放在独立模块而不是 conftest：conftest 由 pytest 自己加载，被别的测试直接 import 时
容易变成两份实例。
"""

from __future__ import annotations

import base64
import io
import json
import zipfile

from core.capabilities.manifest_protocol import (
    build_entity_manifest,
    build_manifest,
    build_skill_manifest,
    entity_content_hash,
    skill_content_hash,
)

CLOUD_BASE = "https://cloud.example"
CLOUD_USER = "u1"


def signed_token(**claims) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"dcap2.{body}.sig"


def cloud_token(
    uid: str = CLOUD_USER,
    *,
    center: str = "center",
    session: str = "session",
    epoch: int = 1,
) -> str:
    return signed_token(u=uid, c=center, a=epoch, h=session, d="device")


def cloud_state(uid: str = CLOUD_USER) -> dict:
    return {"cloud_base": CLOUD_BASE, "token": cloud_token(uid, center="center-" + uid, session="session-" + uid)}


def skill_md(skill_id: str, body: str = "Instructions", description: str | None = None) -> str:
    desc = f"{skill_id} desc" if description is None else description
    return f"---\nname: {skill_id}\ndescription: {desc}\n---\n{body}"


def zip_files(files: dict[str, str | bytes], *, prefix: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, body in files.items():
            zf.writestr(f"{prefix}/{rel}" if prefix else rel, body)
    return buf.getvalue()


def publish_local_skill(
    skill_id: str,
    *,
    body: str | None = None,
    description: str = "Test skill",
    owner: str | None = "owner",
    version: str | None = None,
    extra_files: dict[str, str] | None = None,
):
    from features.desktop.capabilities import skill_publication

    md = body if body is not None else skill_md(skill_id, "Instructions", description=description)
    extra = dict(extra_files or {})
    kwargs = {}
    if version is not None:
        kwargs["version"] = version
    return skill_publication.publish_local_skill(
        skill_id,
        files={"SKILL.md": md, **extra},
        content_hash=skill_content_hash(md, extra),
        owner_user_id=owner,
        **kwargs,
    )


def install_cloud_component(kind, key, files, content_hash, *, profile, payload=None):
    """Record a cloud capability of ``profile`` and publish its files as the ready revision."""
    from core.capabilities.reference import cloud_ref
    from features.desktop.capabilities import registry, store
    from features.desktop.capabilities.paths import revision_for_hash

    inst = registry.upsert(
        profile_id=profile,
        ref=cloud_ref(CLOUD_BASE, kind, key, scope="private"),
        content_hash=content_hash,
        payload=payload,
    )
    comp = store.write_from_files(kind, profile, key, revision_for_hash(content_hash), files)
    registry.set_state(inst.install_id, "ready", resolved_revision=comp.revision)
    return inst, comp


class FakeResp:
    def __init__(self, code: int, *, content: bytes = b"", body=None):
        self.status_code, self.content, self._body, self.headers = code, content, body, {}

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeCloud:
    """In-memory fake cloud capability server supporting skills, agents, plugins, and connectors."""

    def __init__(
        self,
        skills_by_id: dict | None = None,
        *,
        disabled=(),
        agents: dict | None = None,
        plugins: dict | None = None,
    ):
        self.bundles: dict = {}
        self.connectors = build_manifest([])
        self.requests: list[str] = []
        self.headers: list[dict] = []
        self.honor_etag = False

        skill_entries = []
        for sid, files in (skills_by_id or {}).items():
            md = files.get("SKILL.md") or (skill_md(sid, "x") + "\n")
            extra = {k: v for k, v in files.items() if k != "SKILL.md"}
            skill_entries.append(
                {
                    "skill_id": sid,
                    "display_name": sid,
                    "description": "",
                    "version": "1",
                    "scope": "shared",
                    "content_hash": skill_content_hash(md, extra),
                    "mcp_server_ids": [],
                    "enabled": sid not in set(disabled),
                    "source_plugin": "",
                }
            )
            self.bundles[sid] = zip_files({"SKILL.md": md, **extra}, prefix=sid)
        self.manifest = build_skill_manifest(skill_entries)

        a_entries, p_entries = [], []
        for aid, (definition, prompt) in (agents or {}).items():
            files = {"agent.json": json.dumps(definition, sort_keys=True), "instructions.md": prompt}
            a_entries.append(
                {
                    "agent_id": aid,
                    "name": definition["name"],
                    "description": "",
                    "version": "V1.0",
                    "content_hash": entity_content_hash(files),
                    "is_enabled": True,
                }
            )
            self.bundles[("agents", aid)] = zip_files(files, prefix=aid)
        for iid, definition in (plugins or {}).items():
            files = {"plugin.json": json.dumps(definition, sort_keys=True)}
            p_entries.append(
                {
                    "install_id": iid,
                    "slug": definition["slug"],
                    "name": definition["name"],
                    "version": "1",
                    "description": "",
                    "category": "",
                    "content_hash": entity_content_hash(files),
                    "enabled": True,
                    "skills": definition["components"]["skills"],
                    "mcp": definition["components"]["mcp"],
                }
            )
            self.bundles[("plugins", iid)] = zip_files(files, prefix=definition["slug"])
        self.entities = {
            "agent": build_entity_manifest("agent", a_entries),
            "plugin": build_entity_manifest("plugin", p_entries),
        }

    def _manifest_reply(self, manifest, headers):
        if self.honor_etag and (headers or {}).get("If-None-Match") == f'"{manifest["revision"]}"':
            return FakeResp(304)
        return FakeResp(200, body={"data": manifest})

    def get(self, url, headers=None, timeout=None):
        self.requests.append(url)
        self.headers.append(dict(headers or {}))
        if url.endswith("/skills/manifest"):
            return self._manifest_reply(self.manifest, headers)
        for kind, endpoint in (("agent", "agents"), ("plugin", "plugins")):
            if url.endswith(f"/{endpoint}/manifest"):
                return self._manifest_reply(self.entities[kind], headers)
            marker = f"/{endpoint}/"
            if marker in url and url.endswith("/bundle"):
                ident = url.split(marker, 1)[1][: -len("/bundle")]
                key = (endpoint, ident)
                return FakeResp(200, content=self.bundles[key]) if key in self.bundles else FakeResp(404)
        if "/skills/" in url:
            sid = url.rsplit("/skills/", 1)[1].split("/")[0]
            return FakeResp(200, content=self.bundles[sid]) if sid in self.bundles else FakeResp(404)
        if url.endswith("/capability/manifest"):
            return self._manifest_reply(self.connectors, headers)
        return FakeResp(404)
