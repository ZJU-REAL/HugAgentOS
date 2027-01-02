"""Parsing an extractor reply that carries narration around the answer.

A model may narrate before it answers (the ``reasoning_content`` fallback hands
over the whole reasoning), and the narration quotes the prompt's own worked
examples — JSON included. Each failure below is silent by construction: the
extractor returns None, nothing is written, and the product reports that the
turn had nothing worth remembering.
"""

import pytest
from core.memory.llm import parse_json
from core.memory.writing.extractors import procedural
from core.memory.writing.trajectory import RecentTrajectory


@pytest.mark.parametrize(
    "raw, expected",
    [
        ('{"facts": [1]}', {"facts": [1]}),
        ('```json\n{"facts": []}\n```', {"facts": []}),
        # The last object wins over examples quoted in the narration.
        ('示例是 {"facts": []}，另一个 {"facts": [1]}，最终答案：{"facts": [2]}', {"facts": [2]}),
        # Parses cleanly, but is not the answer.
        ('如果我输出 {"field": "style", "value": "结论先行"} 就违反了示例值…', None),
        ('我先分析一下，用户说以后要简洁，那么 {"field": "verbosity"', None),
        ("[1, 2, 3]", None),
        ("", None),
        ("完全没有 JSON 的一段话", None),
    ],
)
def test_parse_json_returns_the_final_answer_or_nothing(raw, expected):
    assert parse_json(raw, require_key="facts") == expected


@pytest.mark.asyncio
async def test_verified_correction_retries_with_focused_procedure_prompt(monkeypatch):
    replies = iter(
        [
            '{"procedures": [{"rule": "a"}, {"rule": "b"}, {"rule": "c"}]}',
            '{"procedures": [{"rule": "下载 PDF 时用 curl 保存到沙盒后验证完整性", '
            '"why": "网页正文抓取不能替代二进制文件下载", '
            '"applies_to": "外部 PDF 下载与交付", "strength": "strong"}]}',
        ]
    )
    prompts = []

    async def fake_llm(prompt, *, timeout_s, max_tokens=800):
        prompts.append(prompt)
        return next(replies)

    monkeypatch.setattr("core.memory.llm.run_llm_with_prompt", fake_llm)
    result = await procedural.extract(
        "那为什么之前一直失败？",
        "之前误把网页抓取失败当成无法下载，改用 curl 后成功。",
        5,
        RecentTrajectory(
            "[ASSISTANT] 沙盒无网络，无法下载\n"
            "[USER] 你把 OSS 链接下载到沙盒再交付\n"
            "[ASSISTANT] curl 下载成功并验证完整",
            verified_correction=True,
        ),
    )

    assert result["procedures"][0]["strength"] == "strong"
    assert len(result["procedures"]) == 1
    assert len(prompts) == 2
    assert "已经由程序确认" in prompts[1]
