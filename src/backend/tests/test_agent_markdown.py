"""子智能体 markdown 导入导出格式测试（agent_markdown 服务）。"""

import io
import json
import zipfile
from decimal import Decimal

import pytest
from core.capabilities.agents.markdown import (
    agent_to_markdown,
    agents_to_zip,
    parse_agent_markdown,
    parse_agents_upload,
)

SAMPLE = {
    "name": "数据分析师",
    "description": "擅长统计与可视化",
    "system_prompt": "你是一名数据分析师。\n\n## 职责\n- 清洗数据",
    "mcp_server_ids": ["db_ds1", "web_fetch"],
    "skill_ids": ["data-analyst-cn"],
    "plugin_ids": ["chart-plugin"],
    "kb_ids": [],
    "model_provider_id": "provider-xxx",
    "temperature": Decimal("0.7"),
    "is_enabled": False,
    "extra_config": {"ontology_tags": ["ontology:finance"]},
    "avatar": "📈",
}


def test_markdown_round_trip():
    text = agent_to_markdown(SAMPLE)
    front = text.split("---")[1]
    for alias, field in (("tools", "mcp_server_ids"), ("skills", "skill_ids"), ("model", "model_provider_id")):
        assert f"{alias}:" in front and field not in front
    item = parse_agent_markdown(text)
    assert "kb_ids" not in item  # 空列表导出时省略
    assert item["temperature"] == pytest.approx(0.7)
    assert item["is_enabled"] is False
    for field in SAMPLE.keys() - {"kb_ids", "temperature", "is_enabled"}:
        assert item[field] == SAMPLE[field]


def test_parse_accepts_raw_field_names_and_comma_lists():
    item = parse_agent_markdown("---\nname: 甲\nmcp_server_ids: [a, b]\nskills: x, y\n---\n提示词")
    assert item["mcp_server_ids"] == ["a", "b"]
    assert item["skill_ids"] == ["x", "y"]
    assert item["system_prompt"] == "提示词"


def test_zip_round_trip_and_name_dedup():
    data = agents_to_zip([SAMPLE, {**SAMPLE, "name": "数据分析师/2"}])
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert len(set(zf.namelist())) == 2
    assert {i["name"] for i in parse_agents_upload("agents.zip", data)} == {"数据分析师", "数据分析师/2"}


def test_upload_single_md_and_legacy_json():
    assert parse_agents_upload("agent.md", agent_to_markdown(SAMPLE).encode())[0]["name"] == SAMPLE["name"]
    legacy = json.dumps([{"name": "旧格式", "system_prompt": "p"}]).encode("utf-8")
    assert parse_agents_upload("agents.json", legacy)[0]["name"] == "旧格式"


@pytest.mark.parametrize(
    "filename, data",
    [
        ("agent.md", "没有 frontmatter 的正文"),
        ("agent.md", "---\ndescription: 无名\n---\n正文"),
        ("agents.json", '{"name": "非数组"}'),
        ("agents.txt", "whatever"),
    ],
)
def test_invalid_uploads_are_rejected(filename, data):
    with pytest.raises(ValueError):
        parse_agents_upload(filename, data.encode("utf-8"))
