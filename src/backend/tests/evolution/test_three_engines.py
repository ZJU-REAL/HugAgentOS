"""Intent clustering, skill usage evidence and memory findings: when a finding is raised."""

import random
from datetime import datetime, timedelta, timezone

import pytest
from core.evolution.assessment import similarity as S
from core.evolution.constants import FINDING_CONTRADICTION, FINDING_DUPLICATE, METHOD_LEXICAL
from core.evolution.cycle import findings as F
from core.evolution.cycle import memory_scan as MS
from core.evolution.cycle import usage_evidence
from core.evolution.release.stages import in_canary_bucket

_STARTED = datetime(2026, 7, 1, tzinfo=timezone.utc)


# Intent clustering


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("帮我看下宁德时代这家公司的财务风险", "帮我看一下宁德时代公司的财务风险情况", True),
        # The ceiling of every lexical method: a real paraphrase is missed.
        ("分析宁德时代的偿债能力", "看一下宁德时代这家公司的财务风险", False),
        ("帮我看下宁德时代的财务风险", "把这份 PPT 的第三页配色改成深色", False),
    ],
)
def test_lexical_similarity_threshold(a, b, same):
    assert (S._jaccard(S.ngrams(a), S.ngrams(b)) >= S.LEXICAL_THRESHOLD) is same


def test_entity_aliases_are_normalised_before_clustering(monkeypatch):
    pack = {"concepts": [{"name": "宁德时代", "aliases": ["CATL"]}]}
    monkeypatch.setattr(S, "active_ontology_contents", lambda: [pack])
    monkeypatch.setattr(S, "embed_texts", lambda texts: None)
    episode = {"episode_id": "e", "objective": "帮我评估下 CATL 的财务健康状况"}
    clusters, _method = S.cluster_intents([episode, {**episode, "episode_id": "f"}])
    assert clusters[0].representative == "帮我评估下 宁德时代 的财务健康状况"


def test_one_cycle_embeds_each_text_once(monkeypatch):
    batches = []

    def embed_batch(texts):
        batches.append(list(texts))
        return [[float(len(text))] for text in texts]

    monkeypatch.setattr(S.embedding, "embed_batch", embed_batch)
    with S.shared_embeddings():
        assert S.embed_texts(["a", "bb", "a"]) == [[1.0], [2.0], [1.0]]
        assert S.embed_texts(["bb", "ccc"]) == [[2.0], [3.0]]
    assert batches == [["a", "bb"], ["ccc"]]
    S.embed_texts(["a"])  # a later cycle asks again: the model may have changed
    assert batches[-1] == ["a"]


def test_aliases_are_read_once_per_cycle_and_again_by_the_next(monkeypatch):
    packs = [{"concepts": [{"name": "宁德时代", "aliases": ["CATL"]}]}]
    reads = []
    monkeypatch.setattr(S, "active_ontology_contents", lambda: reads.append(1) or packs)
    with S.shared_embeddings():
        assert S.load_entity_aliases() == S.load_entity_aliases() == {"catl": "宁德时代"}
    assert len(reads) == 1
    packs.clear()  # the administrator switched the pack off
    with S.shared_embeddings():
        assert S.load_entity_aliases() == {}


def _intent_episodes(n, *, tools_vary=True, verdict="success", chat=None):
    return [
        {
            "episode_id": f"e{i}",
            "chat_id": chat or f"c{i}",
            "objective": "帮我看下宁德时代这家公司的财务风险",
            "tool_sequence": [f"tool{i}"] if tools_vary else ["tool0"],
            "verdict": verdict,
            "task_type": "finance",
        }
        for i in range(n)
    ]


def test_recurrence_is_counted_in_conversations_not_turns(monkeypatch):
    """One chat asking five times is one occasion — usually a bad first answer."""
    monkeypatch.setattr(S, "embed_texts", lambda texts: None)
    clusters, method = S.cluster_intents(_intent_episodes(5, chat="same-chat"), min_support=2)
    assert method == METHOD_LEXICAL
    assert (clusters[0].support, clusters[0].occasions) == (5, 1)


@pytest.mark.parametrize(
    ("episodes", "expected_kind"),
    [
        pytest.param(_intent_episodes(4, tools_vary=False), None, id="plan_already_stable"),
        pytest.param(
            _intent_episodes(4, verdict="failed"), "recurring_failure_intent", id="keeps_failing"
        ),
    ],
)
def test_recurring_intents_that_must_not_be_distilled(monkeypatch, episodes, expected_kind):
    monkeypatch.setattr(S, "embed_texts", lambda texts: None)
    findings = F.intent_findings(episodes)["findings"]
    assert "skill_candidate" not in {f["action"] for f in findings}
    if expected_kind:
        assert expected_kind in {f["kind"] for f in findings}


# Usage, not exposure


def _opened(episode_id, tools_after_open, **extra):
    return {
        "episode_id": episode_id,
        "verdict": "success",
        "skill_sequence": ["offered-only", "evo-fin"],
        "skills_opened": [{"skill_id": "evo-fin", "tools_after_open": tools_after_open}],
        **extra,
    }


def test_usage_separates_offers_opens_and_measurable_follow_through(monkeypatch):
    monkeypatch.setattr(
        usage_evidence, "declared_tools_for", lambda ids: {"evo-fin": ["dbhub_query", "chart"]}
    )
    stats = usage_evidence.skill_usage_from_views(
        [
            _opened("followed", ["dbhub_query"]),
            _opened("ignored", ["web_fetch"]),
            # Nothing called after the open: must not count either way.
            _opened("unmeasurable", []),
        ]
    )
    assert (stats["offered-only"]["offers"], stats["offered-only"]["opens"]) == (3, 0)
    used = stats["evo-fin"]
    assert (used["opens"], used["opens_measurable"], used["follow_through"]) == (3, 2, 0.5)


@pytest.mark.parametrize(
    ("declared", "shared"),
    [
        (["search", "verify", "export"], [2]),
        # Enabled together in every episode, but with nothing in common.
        (["read", "write"], []),
    ],
)
def test_overlap_uses_declared_tools_not_co_occurrence(declared, shared):
    views = [
        {
            "episode_id": f"e{i}",
            "verdict": "success",
            "skill_sequence": ["skill-a", "skill-b"],
            "tool_sequence": ["shared1", "shared2", "shared3"],
            "skills_opened": [],
        }
        for i in range(6)
    ]
    result = F.decremental_findings(
        views, declared_tools={"skill-a": ["search", "verify", "chart"], "skill-b": declared}
    )
    assert [o["shared_tools"] for o in result["overlaps"]] == shared


def _kb_views(verdicts, *, after):
    return [
        {"episode_id": f"{after}{i}", "task_type": "kb_qa", "verdict": verdict, "after": after}
        for i, verdict in enumerate(verdicts)
    ]


def test_negative_transfer_needs_evidence_on_both_sides():
    after = _kb_views(["failed", "failed", "success"], after=True)
    before = _kb_views(["success"] * 9 + ["failed"], after=False)
    assert F.negative_transfer_findings(before + after, asset_id="evo-x")
    # A drop measured against an empty baseline is not a measurement.
    assert F.negative_transfer_findings(after, asset_id="evo-x") == []


@pytest.mark.parametrize(("users", "measurable"), [(40, True), (4, False)])
def test_canary_uplift_uses_the_runtime_buckets_and_refuses_thin_evidence(users, measurable):
    """The exposed arm fails and the withheld arm succeeds."""
    views = []
    for i in range(users):
        exposed = in_canary_bucket(release_id="rel-1", subject_id=f"u{i}", traffic_percent=50)
        views.append(
            {
                "episode_id": f"e{i}",
                "user_id": f"u{i}",
                "verdict": "failed" if exposed else "success",
                "created_at": _STARTED + timedelta(days=1),
            }
        )
    ramping = [("evo-x", "rel-1", 50, _STARTED)]
    uplift = usage_evidence.uplift_from_canary(views, ramping=ramping)["evo-x"]
    assert uplift < -0.5 if measurable else uplift is None


# Memory: inventory, not frequency


def _memory_views(verdict):
    return [
        {"episode_id": f"e{i}", "verdict": verdict, "memory_refs": ["mref-1"]} for i in range(8)
    ]


def test_only_memories_retrieved_into_failures_are_down_weighted():
    useful = F.memory_findings(_memory_views("success"))
    assert (useful["merge_proposals"], useful["reweight_proposals"]) == (0, 0)
    noisy = F.memory_findings(_memory_views("failed"))
    operations = {op["operation"] for op in noisy["auto_applicable"] + noisy["needs_review"]}
    assert "reweight" in operations and "delete" not in operations


def _scan_finding(kind):
    return MS.ScanFinding(
        kind=kind, refs=["mref-keep", "mref-dup"], memory_ids=["m1", "m2"], reason="语义重复"
    )


def test_a_duplicate_becomes_a_merge_that_waits_for_review():
    result = F.memory_findings([], scan_findings=[_scan_finding(FINDING_DUPLICATE)])
    assert result["merge_proposals"] == 1
    assert all(op["operation"] != "merge" for op in result["auto_applicable"])
    # The survivor is untouched; the loser stops being injected.
    op = result["needs_review"][0]
    assert (op["memory_ref"], op["after"]["superseded_by"]) == ("mref-dup", "mref-keep")


def test_contradictions_are_reported_for_a_human_not_resolved_by_recency():
    finding = _scan_finding(FINDING_CONTRADICTION)
    result = F.memory_findings([], scan_findings=[finding])
    assert result["contradictions"] and result["merge_proposals"] == 0


@pytest.mark.parametrize(
    ("restatement", "kind"),
    [
        ("周报的口径按自然周算", FINDING_DUPLICATE),
        ("周报口径不要用自然周", FINDING_CONTRADICTION),
    ],
)
def test_store_scan_tells_duplicates_from_negations(restatement, kind):
    texts = [f"无关记忆 {i}" for i in range(8)] + ["周报口径是自然周", restatement]
    records = MS.to_records(
        [
            {"id": f"m{i}", "memory": text, "metadata": {"memory_type": "fact"}}
            for i, text in enumerate(texts)
        ]
    )
    # Filler vectors are mutually orthogonal, so only the last two can match.
    vectors = [[1.0 if j == i else 0.0 for j in range(10)] for i in range(9)]
    vectors.append([0.0] * 8 + [1.0, 0.02])
    findings = MS.scan_records(records, user_id="u1", vectors=vectors)
    assert {f.kind for f in findings} == {kind}


def test_the_vector_index_agrees_with_comparing_every_pair():
    rng = random.Random(3)
    centres = [[rng.gauss(0, 1) for _ in range(32)] for _ in range(4)]
    vectors = [[c + rng.gauss(0, 0.6) for c in rng.choice(centres)] for _ in range(60)] + [
        [0.0] * 32
    ]
    index, everyone = S.VectorIndex(vectors), list(range(len(vectors)))
    for i in everyone:
        expected = [(j, S.cosine(vectors[j], vectors[i])) for j in everyone]
        assert list(index.close(i, everyone, 0.7)) == [
            (j, sim) for j, sim in expected if sim >= 0.7
        ]
    # Vectors of different lengths are never alike, as before.
    assert list(S.VectorIndex([[1.0, 0.0], [1.0]]).close(0, [0, 1], 0.7)) == [(0, 1.0)]
