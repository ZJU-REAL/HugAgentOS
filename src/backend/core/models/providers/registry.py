"""Provider registry — single source of truth for vendors and protocols."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.models.constants import PROTOCOL_CHAT
from core.models.thinking.reasoning_effort import validate_reasoning_config


@dataclass(frozen=True)
class ProviderField:
    """One vendor-specific extra field stored in extra_config."""

    key: str
    label: str
    required: bool = False
    secret: bool = False
    placeholder: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    engine: str  # "openai" | "native" | "litellm"
    native_class: str = ""
    litellm_prefix: str = ""
    supports_types: tuple[str, ...] = ("chat",)
    base_url_template: str = ""
    autofill_base_url: bool = False
    api_key_required: bool = True
    reasoning_effort_top_level: bool = False
    responses_capable: bool = True
    fields: tuple[ProviderField, ...] = ()

    @property
    def extra_field_keys(self) -> tuple[str, ...]:
        return tuple(f.key for f in self.fields)

    @property
    def speaks_responses(self) -> bool:
        return self.engine == "openai" and self.responses_capable


_AZURE_FIELDS = (
    ProviderField("api_version", "API 版本", required=True, placeholder="2024-06-01"),
    ProviderField("deployment", "部署名 Deployment", required=True, placeholder="gpt-4o"),
)
_BEDROCK_FIELDS = (
    ProviderField("aws_region", "AWS 区域", required=True, placeholder="us-east-1"),
    ProviderField("aws_access_key_id", "Access Key ID", required=True, secret=True),
    ProviderField("aws_secret_access_key", "Secret Access Key", required=True, secret=True),
)

PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "openai_compatible": ProviderSpec(
        id="openai_compatible", label="OpenAI 兼容", engine="openai",
        supports_types=("chat", "embedding", "reranker", "audio"),
        base_url_template="https://api.openai.com/v1",
    ),
    "audio_compatible": ProviderSpec(
        id="audio_compatible", label="音频转写（OpenAI 兼容）", engine="openai",
        supports_types=("audio",), api_key_required=False,
        base_url_template="http://<asr-host>:8000/v1", responses_capable=False,
    ),
    "openai": ProviderSpec(
        id="openai", label="OpenAI / Codex", engine="openai",
        supports_types=("chat", "embedding", "audio"),
        base_url_template="https://api.openai.com/v1", reasoning_effort_top_level=True,
    ),
    "deepseek": ProviderSpec(
        id="deepseek", label="DeepSeek", engine="openai",
        base_url_template="https://api.deepseek.com/v1", autofill_base_url=True,
    ),
    "zhipu": ProviderSpec(
        id="zhipu", label="智谱 GLM", engine="openai",
        base_url_template="https://open.bigmodel.cn/api/paas/v4", autofill_base_url=True,
    ),
    "minimax": ProviderSpec(
        id="minimax", label="MiniMax", engine="openai",
        base_url_template="https://api.minimaxi.com/v1", autofill_base_url=True,
    ),
    "siliconflow": ProviderSpec(
        id="siliconflow", label="硅基流动", engine="openai",
        supports_types=("chat", "embedding", "reranker"),
        base_url_template="https://api.siliconflow.cn/v1", autofill_base_url=True,
    ),
    "moonshot": ProviderSpec(
        id="moonshot", label="Kimi / Moonshot", engine="openai",
        base_url_template="https://api.moonshot.cn/v1", autofill_base_url=True,
    ),
    "qwen_compat": ProviderSpec(
        id="qwen_compat", label="通义千问（兼容模式）", engine="openai",
        supports_types=("chat", "embedding"),
        base_url_template="https://dashscope.aliyuncs.com/compatible-mode/v1", autofill_base_url=True,
    ),
    "azure_openai": ProviderSpec(
        id="azure_openai", label="Azure OpenAI", engine="openai",
        base_url_template="https://<resource>.openai.azure.com",
        responses_capable=False, fields=_AZURE_FIELDS,
    ),
    "anthropic": ProviderSpec(
        id="anthropic", label="Anthropic 原生", engine="native", native_class="AnthropicChatModel",
        base_url_template="https://api.anthropic.com", autofill_base_url=True,
    ),
    "gemini": ProviderSpec(
        id="gemini", label="Google Gemini", engine="native", native_class="GeminiChatModel",
    ),
    "dashscope": ProviderSpec(
        id="dashscope", label="阿里 DashScope 原生", engine="native", native_class="DashScopeChatModel",
    ),
    "ollama": ProviderSpec(
        id="ollama", label="本地 Ollama", engine="native", native_class="OllamaChatModel",
        base_url_template="http://localhost:11434", autofill_base_url=True, api_key_required=False,
    ),
    "bedrock": ProviderSpec(
        id="bedrock", label="AWS Bedrock", engine="litellm", litellm_prefix="bedrock/",
        api_key_required=False, fields=_BEDROCK_FIELDS,
    ),
}

_DEFAULT_ID = "openai_compatible"


def get_spec(provider_id: Optional[str]) -> ProviderSpec:
    """Return the provider spec; unknown/empty falls back to openai_compatible."""
    return PROVIDER_SPECS.get(provider_id or _DEFAULT_ID, PROVIDER_SPECS[_DEFAULT_ID])


def is_known(provider_id: Optional[str]) -> bool:
    return bool(provider_id) and provider_id in PROVIDER_SPECS


def serves(provider_id: Optional[str], provider_type: str) -> bool:
    """Whether a configured provider can serve ``provider_type`` (chat / embedding / audio ...).

    Read from the provider's spec, so a request is admitted by what the configured
    provider declares it supports, never by a list of vendor names kept elsewhere.
    Unknown ids serve nothing (``get_spec`` would otherwise fall back to the default).
    """
    return is_known(provider_id) and provider_type in get_spec(provider_id).supports_types


def wants_responses(spec: ProviderSpec, api_protocol: Optional[str]) -> bool:
    """Whether this endpoint should be driven over ``/responses``.

    The desktop model gateway routes by this too: when the two disagreed, every
    Responses-protocol model was proxied to ``/chat/completions`` and came back 404.

    Responses is the default: it carries reasoning as a first-class item, so a thinking
    model's own reasoning can be handed back verbatim. Chat Completions is used only where
    ``protocol_probe`` found at configuration time that the endpoint does not route
    ``/responses`` (``extra_config.api_protocol``), never guessed from the vendor name.
    """
    return spec.speaks_responses and (api_protocol or "").strip().lower() != PROTOCOL_CHAT


def split_provider_extra(spec: ProviderSpec, extra_config: dict) -> dict:
    """Extract this provider's vendor credential fields from extra_config."""
    keys = set(spec.extra_field_keys)
    return {k: v for k, v in (extra_config or {}).items() if k in keys}


def validate_payload(provider_id: str, provider_type: str, extra_config: dict) -> Optional[str]:
    """Validate a single provider config; returns an error message or None."""
    if not is_known(provider_id):
        return f"未知的 provider：{provider_id}"
    spec = get_spec(provider_id)
    if provider_type not in spec.supports_types:
        return f"{spec.label} 不支持用途 '{provider_type}'（支持：{', '.join(spec.supports_types)}）"
    extra = extra_config or {}
    if error := validate_reasoning_config(extra):
        return error
    if extra.get("reasoning_effort_levels") and spec.engine != "openai":
        return "当前厂商引擎不支持自定义思考参数映射，请使用 OpenAI 兼容接口。"
    for f in spec.fields:
        if f.required and not str(extra.get(f.key, "")).strip():
            return f"{spec.label} 需要填写「{f.label}」"
    return None


def to_frontend_schema() -> list[dict]:
    """Build schema payload for GET /v1/models/provider-schemas."""
    return [
        {
            "id": s.id, "label": s.label, "engine": s.engine,
            "supports_types": list(s.supports_types),
            "base_url_template": s.base_url_template,
            "autofill_base_url": s.autofill_base_url,
            "api_key_required": s.api_key_required,
            "fields": [
                {"key": f.key, "label": f.label, "required": f.required, "secret": f.secret, "placeholder": f.placeholder}
                for f in s.fields
            ],
        }
        for s in PROVIDER_SPECS.values()
    ]
