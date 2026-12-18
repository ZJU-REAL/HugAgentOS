"""Agent-assembly benchmark and output snapshot, on a disposable database.

Runs the production factory (``create_agent_executor`` → ``assemble_agent``)
against a mock model endpoint, with MCP discovery stubbed out, and measures
what one assembly costs the event loop:

* wall time per assembly (sequential runs, cold first run reported apart);
* SQL statements executed on the event-loop thread, and the time they took;
* the longest stretch the loop could not run a 1 ms ticker (loop lag).

It also records what each scenario produced — tool names, registered skills
and the exact system prompt — so two trees can be compared byte for byte.

Run it in its own process (it creates tables and registers features), with the
variables of :func:`isolated_environment`. They also switch off the checkout's
``.env``: a developer's ``SANDBOX_PROVIDER=opensandbox`` there adds the team
space line to the prompt, so results would depend on where they ran::

    PYTHON_DOTENV_DISABLED=1 DATABASE_URL=sqlite:////tmp/bench.db REDIS_URL= \
      JX_CAPABILITIES_ENABLED=false LOCAL_MODE=false SANDBOX_TOOLS_ENABLED=false \
      SANDBOX_PROVIDER=script_runner \
      python -m tests.llm.assembly_bench --runs 30 --out result.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import statistics
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

OWNER = "owner"
OTHER = "someone-else"

_SKILL = """---
name: {name}
description: Benchmark skill {name} used to measure agent assembly.
---

# {name}

Steps for {name}.
"""


def isolated_environment(database_url: str) -> dict[str, str]:
    """Settings every run uses, whatever the checkout's ``.env`` or the shell holds."""
    return {
        "PYTHON_DOTENV_DISABLED": "1",
        "DATABASE_URL": database_url,
        "REDIS_URL": "",
        "JX_CAPABILITIES_ENABLED": "false",
        "LOCAL_MODE": "false",
        "SANDBOX_TOOLS_ENABLED": "false",
        "SANDBOX_PROVIDER": "script_runner",
    }


def setup_database(skill_count: int = 12) -> dict[str, Any]:
    """Create tables and the fixture rows every scenario reads."""
    from core.db.engine import Base, SessionLocal, engine
    from core.db.models import (
        AdminMcpServer,
        AdminSkill,
        ChatSession,
        Project,
        UserShadow,
    )
    from core.harness.registry import load_models
    from core.models.repository import assign_role, create_provider
    from features import register_model_credentials, register_product_tools, register_run_capabilities
    from features.installed import INSTALLED_FEATURES

    register_product_tools()
    register_run_capabilities()
    register_model_credentials()
    load_models(INSTALLED_FEATURES)
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        main = create_provider(
            db, display_name="mock", provider_type="chat", base_url="http://127.0.0.1:1/v1",
            api_key="test-only", model_name="mock-main",
            extra_config={"context_length": 32768, "api_protocol": "chat_completions"},
        )
        other = create_provider(
            db, display_name="mock-vision", provider_type="chat", base_url="http://127.0.0.1:1/v1",
            api_key="test-only", model_name="mock-vision",
            extra_config={"context_length": 65536, "supports_vision": True},
        )
        assign_role(db, "main_agent", main.provider_id)
        assign_role(db, "plan_agent", other.provider_id)
        db.add_all([UserShadow(user_id=OWNER, username="Owner"),
                    UserShadow(user_id=OTHER, username="Other")])
        for index in range(skill_count):
            owner = None if index % 3 else (OWNER if index % 2 == 0 else OTHER)
            name = f"bench-skill-{index:02d}"
            db.add(AdminSkill(
                skill_id=name, skill_content=_SKILL.format(name=name), display_name=name,
                description=f"Benchmark skill {name} used to measure agent assembly.",
                owner_user_id=owner, is_enabled=True,
            ))
        db.add_all([
            AdminMcpServer(server_id=f"owned-{index}", display_name=f"Owned {index}",
                           owner_user_id=OWNER, is_enabled=bool(index % 2),
                           transport="streamable_http", url="http://127.0.0.1:1/mcp")
            for index in range(4)
        ])
        db.add(Project(project_id="bench-project", name="Bench", kind="personal",
                       owner_user_id=OWNER,
                       extra_data={"environment": {"mode": "custom",
                                                   "skill_ids": ["bench-skill-01", "bench-skill-02"],
                                                   "mcp_ids": ["owned-1"]}}))
        db.add_all([
            ChatSession(chat_id="bench-chat", user_id=OWNER, title="Bench"),
            ChatSession(chat_id="bench-project-chat", user_id=OWNER,
                        project_id="bench-project", title="Bench project"),
        ])
        db.commit()
        return {"main": main.provider_id, "vision": other.provider_id}


def scenarios(providers: dict[str, Any]) -> dict[str, Callable[[], dict[str, Any]]]:
    """Each scenario is a fresh set of factory keyword arguments."""
    from core.capabilities.agents.builtin import build_builtin_runtime_profile, get_builtin_subagent

    def main_chat():
        return dict(current_user_id=OWNER, chat_id="bench-chat", user_query="hello",
                    top_level_chat=True, max_iters=2)

    def selected_model():
        return dict(current_user_id=OWNER, chat_id="bench-chat", user_query="hello",
                    model_provider_id=providers["vision"], chat_mode="medium", max_iters=2)

    def plan_mode():
        return dict(current_user_id=OWNER, chat_id="bench-chat", user_query="plan",
                    plan_mode=True, max_iters=2)

    def project_chat():
        return dict(current_user_id=OWNER, chat_id="bench-project-chat",
                    project_ctx={"project_id": "bench-project"}, user_query="hello",
                    top_level_chat=True, max_iters=2)

    def subagent():
        profile = build_builtin_runtime_profile(get_builtin_subagent("builtin.worker"))
        profile.skill_ids = ["bench-skill-01", "bench-skill-02", "bench-skill-00"]
        profile.temperature = 0.3
        return dict(current_user_id=OWNER, chat_id="bench-chat", user_agent=profile,
                    isolated=True, user_query="work", max_iters=2)

    return {
        "main_chat": main_chat,
        "selected_model": selected_model,
        "plan_mode": plan_mode,
        "project_chat": project_chat,
        "subagent": subagent,
    }


class LoopProbe:
    """SQL executed on the loop thread, and the loop's longest stall."""

    def __init__(self) -> None:
        self.loop_thread: int | None = None
        self.loop_statements = 0
        self.loop_sql_seconds = 0.0
        self.all_statements = 0
        self.max_lag = 0.0
        self.total_lag = 0.0
        self._starts: dict[int, float] = {}
        self.trace = False
        self.active = False
        self.sites: dict[str, int] = {}

    def install(self) -> None:
        from sqlalchemy import event

        from core.db.engine import engine

        @event.listens_for(engine, "before_cursor_execute")
        def _before(conn, cursor, statement, parameters, context, executemany):
            self._starts[id(cursor)] = time.perf_counter()

        @event.listens_for(engine, "after_cursor_execute")
        def _after(conn, cursor, statement, parameters, context, executemany):
            started = self._starts.pop(id(cursor), None)
            self.all_statements += 1
            if self.active and threading.get_ident() == self.loop_thread and started is not None:
                self.loop_statements += 1
                self.loop_sql_seconds += time.perf_counter() - started
                if self.trace:
                    key = _call_site()
                    self.sites[key] = self.sites.get(key, 0) + 1

    def reset(self) -> None:
        self.loop_statements = 0
        self.loop_sql_seconds = 0.0
        self.all_statements = 0
        self.max_lag = 0.0
        self.total_lag = 0.0

    @contextmanager
    def window(self):
        self.reset()
        self.loop_thread = threading.get_ident()
        stop = asyncio.Event()

        async def ticker():
            interval = 0.001
            while not stop.is_set():
                started = time.perf_counter()
                await asyncio.sleep(interval)
                lag = time.perf_counter() - started - interval
                if lag > 0:
                    self.max_lag = max(self.max_lag, lag)
                    self.total_lag += lag

        task = asyncio.get_running_loop().create_task(ticker())
        try:
            yield self
        finally:
            stop.set()
            self._ticker = task


COUNTED = (
    "core.llm.factory.selection.capabilities:effective_main_available_skills",
    "core.llm.factory.selection.capabilities:filter_skill_ids_for_user",
    "core.capabilities.catalog.api:get_enabled_ids",
    "core.capabilities.catalog.loader:load_catalog",
    "core.llm.runtime.project_environment:ProjectEnvironmentPolicy.restrict",
    "core.projects.environment_resources:environment_resources",
    "core.projects.environment.service:ProjectEnvironmentService.read",
    "core.capabilities.mcp.service:McpServerConfigService.get_owned_servers",
)


class CallCounter:
    """Counts calls of selected functions while a window is open."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.active = False

    def install(self, targets=COUNTED) -> None:
        import functools
        import importlib

        for target in targets:
            module_name, _, attr_path = target.partition(":")
            owner = importlib.import_module(module_name)
            *parents, attr = attr_path.split(".")
            for parent in parents:
                owner = getattr(owner, parent)
            original = getattr(owner, attr)

            def wrap(original=original, key=attr_path):
                @functools.wraps(original)
                def counted(*args, **kwargs):
                    if self.active:
                        self.counts[key] = self.counts.get(key, 0) + 1
                    return original(*args, **kwargs)

                return counted

            setattr(owner, attr, wrap())


def _call_site() -> str:
    """The innermost application frames that issued a statement."""
    import traceback

    frames = [
        f"{f.filename.split('/src/backend/')[-1]}:{f.lineno}"
        for f in traceback.extract_stack()
        if "/src/backend/" in f.filename and "/tests/" not in f.filename
    ]
    return " <- ".join(reversed(frames[-int(__import__("os").environ.get("BENCH_TRACE_DEPTH", "3")):]))


async def _stub_discover(name, config, **kwargs):
    raise ConnectionError(f"benchmark: MCP {name} is not connected")


async def _skill_text(agent) -> str:
    """The skill listing the toolkit adds to the prompt at reply time."""
    instructions = agent.toolkit.get_skill_instructions()
    if asyncio.iscoroutine(instructions):
        instructions = await instructions
    return str(instructions or "")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dateless(prompt: str) -> str:
    """The prompt with its current-date line fixed, so snapshots survive midnight."""
    return re.sub(r"(## 当前时间\n)\d{4}-\d{2}-\d{2}", r"\1<today>", prompt)


async def _surface(agent) -> dict[str, Any]:
    tools = sorted(s["function"]["name"] for s in agent._jx_compaction_tool_schemas)
    prompt = str(agent._system_prompt)
    skill_text = await _skill_text(agent)
    return {
        "tools": tools,
        "skills": re.findall(r"^- `([^`]+)`", skill_text, flags=re.M),
        "skill_instructions_sha256": _digest(skill_text),
        "prompt_sha256": _digest(_dateless(prompt)),
        "skill_instructions": skill_text,
        "prompt": prompt,
    }


SNAPSHOT_KEYS = ("tools", "skills", "skill_instructions_sha256", "prompt_sha256")


def snapshot(result: dict[str, Any]) -> dict[str, Any]:
    """What a scenario exposes to the model, without the full texts."""
    return {
        name: {key: item["surface"][key] for key in SNAPSHOT_KEYS}
        for name, item in result.items()
    }


async def assemble_once(
    kwargs: dict[str, Any], probe: LoopProbe, counter: CallCounter | None = None
) -> tuple[dict[str, Any], dict]:
    from core.llm.factory import create_agent_executor
    from core.llm.mcp import discovery
    from core.llm.mcp.manager import close_clients

    # Every run is a first assembly: without this, the failure cooldown that the
    # stubbed MCP trips in run 1 turns later runs' notice into "skipped, retry".
    discovery.reset()
    if counter is not None:
        counter.counts = {}
        counter.active = True
    probe.active = True
    with probe.window():
        started = time.perf_counter()
        agent, clients = await create_agent_executor(**kwargs)
        wall = time.perf_counter() - started
    await asyncio.sleep(0.002)  # let the ticker observe the end of the window
    probe.active = False
    if counter is not None:
        counter.active = False
    await close_clients(clients)
    metrics = {
        "wall_ms": wall * 1000,
        "loop_sql": probe.loop_statements,
        "loop_sql_ms": probe.loop_sql_seconds * 1000,
        "all_sql": probe.all_statements,
        "max_lag_ms": probe.max_lag * 1000,
        "calls": dict(sorted((counter.counts if counter is not None else {}).items())),
    }
    return await _surface(agent), metrics


def _summary(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]
    return {"median": statistics.median(ordered), "p95": p95, "max": ordered[-1],
            "mean": statistics.fmean(ordered)}


async def run_benchmark(
    runs: int, names: list[str] | None = None, trace: bool = False
) -> dict[str, Any]:
    from unittest.mock import patch

    providers = setup_database()
    probe = LoopProbe()
    probe.install()
    probe.trace = trace
    counter = CallCounter()
    counter.install()
    result: dict[str, Any] = {}
    with patch("core.llm.mcp.lifetime.discover", side_effect=_stub_discover):
        for name, make in scenarios(providers).items():
            if names and name not in names:
                continue
            surfaces, samples = [], []
            probe.sites = {}
            for _ in range(runs):
                surface, metrics = await assemble_once(make(), probe, counter)
                surfaces.append(surface)
                samples.append(metrics)
            stable = all(s == surfaces[0] for s in surfaces)
            warm = samples[1:] or samples
            result[name] = {
                "surface": surfaces[0],
                "surface_stable_across_runs": stable,
                "cold": samples[0],
                "warm": {key: _summary([m[key] for m in warm])
                         for key in samples[0] if key != "calls"},
                "calls": samples[-1]["calls"],
            }
            if trace:
                result[name]["loop_sql_sites"] = dict(
                    sorted(probe.sites.items(), key=lambda item: -item[1])
                )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--scenario", action="append")
    parser.add_argument("--out")
    parser.add_argument("--trace", action="store_true", help="record loop-thread SQL call sites")
    parser.add_argument("--snapshot", help="also write the surface snapshot to this path")
    args = parser.parse_args()
    result = asyncio.run(run_benchmark(args.runs, args.scenario, args.trace))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
    if args.snapshot:
        with open(args.snapshot, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(snapshot(result), ensure_ascii=False, indent=2) + "\n")
    for name, item in result.items():
        warm = item["warm"]
        print(
            f"{name:15s} cold={item['cold']['wall_ms']:.1f}ms "
            f"warm_med={warm['wall_ms']['median']:.1f}ms p95={warm['wall_ms']['p95']:.1f}ms "
            f"loop_sql={warm['loop_sql']['median']:.0f} ({warm['loop_sql_ms']['median']:.2f}ms) "
            f"all_sql={warm['all_sql']['median']:.0f} max_lag={warm['max_lag_ms']['median']:.1f}ms "
            f"stable={item['surface_stable_across_runs']}"
        )
        print(f"{'':15s} calls={item['calls']}")


if __name__ == "__main__":
    main()
