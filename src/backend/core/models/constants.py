"""Shared model constants: provider protocols, roles, effort levels, context limits.

Owner module for ``core/models``. Imports only the standard library, so the
LLM context layer can use these values without depending on the execution layer.
"""
from __future__ import annotations

# ── 取值词表 ────────────────────────────────────────────────────────

# Metadata key carrying a harness context item through provider conversion (core/llm/context/provider_conversion).
PROVIDER_CONTEXT_META_KEY = "_harness_context_item"

# The two values ``extra_config.api_protocol`` may hold.
PROTOCOL_RESPONSES = "responses"

PROTOCOL_CHAT = "chat_completions"

# Bumped whenever the probe starts checking something it did not check before, so the
# startup backfill knows which recorded answers predate the stricter test and re-runs
# them. Version 1 only proved the route existed.
PROBE_VERSION = 2

EFFORT_KEYS = ("low", "medium", "high", "xhigh", "max")

ROLE_DEFINITIONS: dict[str, dict] = {
    "main_agent": {"label": "主智能体推理", "type": "chat"},
    "subagent": {"label": "子智能体", "type": "chat"},
    "summarizer": {"label": "标题摘要 + 分类", "type": "chat"},
    "followup": {"label": "追问生成", "type": "chat"},
    # 智能路由每轮的意图识别。未指派时跟随本段对话实际使用的主模型（含用户切换过的），
    # 不回落 summarizer：识别请求要复用主请求的前缀缓存，换模型就复用不上了。
    "intent_router": {"label": "用户意图识别", "type": "chat"},
    # 每轮回答后判断要不要请用户评价。未指派时同样跟随本段对话的主模型（关闭思考）。
    "evaluation_gate": {"label": "评价判定", "type": "chat"},
    "memory": {"label": "记忆提取 (mem0)", "type": "chat"},
    "audio_transcription": {"label": "语音转文字", "type": "audio"},
    "embedding": {"label": "文本向量化", "type": "embedding"},
    "reranker": {"label": "搜索结果重排序", "type": "reranker"},
    "plan_agent": {"label": "计划模式推理", "type": "chat"},
    # 自主循环的评审员/规划器共用此角色（后台模型管理页可独立指定；未配置时回落 main_agent）。
    "loop_reviewer": {"label": "自主循环评审与规划", "type": "chat"},
    # 知识库 Wiki 生成（实体/概念抽取、引文标注、页面撰写）。这是纯离线批处理，
    # 调用量随文档量线性增长，通常应当单配一个便宜模型；未配置时回落 main_agent。
    "kb_wiki": {"label": "知识库 Wiki 实体抽取", "type": "chat"},
    # 纠错闭环（企业版）：「纠错」做归因判定、修订方案和案例整理；「纠错审查」做独立审查、
    # 复跑评判和一次归因复核，宜配成与「纠错」不同的模型，审查意见才独立。未配置时都回落 main_agent。
    "correction": {"label": "纠错", "type": "chat"},
    "correction_review": {"label": "纠错审查", "type": "chat"},
    # 夜间巡检（企业版）：「巡检」做初判、核查和报告摘要；「巡检复核」设法推翻核查结论。
    # 未配置时都回落 main_agent。
    "inspection": {"label": "巡检", "type": "chat"},
    "inspection_review": {"label": "巡检复核", "type": "chat"},
    # 视觉桥：主模型是纯文本时，由这个多模态模型把图片转成结构化文字证据再注入。
    # ``requires`` 把「必须是多模态模型」从口头约定变成硬约束：只有 extra_config 里
    # 勾了该能力位的供应商才能被指派（指派接口校验 + 前端下拉过滤）。指到纯文本模型
    # 的话，每张图都会白打一次注定失败的请求，而且失败得很晚、很难查。
    # 未配置时，若主模型自身勾了「支持读图」就用主模型兜底，否则降级为「看不见图」。
    "vision": {
        "label": "图像理解（视觉桥）",
        "type": "chat",
        "requires": "supports_vision",
    },
}


# ── 限制与超时 ───────────────────────────────────────────────────────

# Token reserve per image when estimating context use (core/llm/context/content, providers/_image_tokens).
IMAGE_TOKEN_RESERVE = 1_844

# Ceiling for the auto-compaction trigger. Whatever ratio or explicit token
# limit is configured, compaction never waits past this share of the window.
AUTO_COMPACT_MAX_RATIO = 0.90

# Window assumed for a model that declares none. Deliberately small: assembling
# against a window wider than the model's would overflow the request outright.
FALLBACK_CONTEXT_WINDOW = 32_768

# Seconds a failed dimension probe is remembered before the endpoint is tried again.
DIM_PROBE_RETRY_SECONDS = 30.0
