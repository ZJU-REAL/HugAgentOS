"""Public retrieval selects one backend and preserves local access boundaries."""
import asyncio
from types import SimpleNamespace

import pytest

from sqlalchemy.orm import sessionmaker

from core.foundation.config.store.system_config import SystemConfigService
from core.foundation.db.models import UserShadow
from core.foundation.infra.time import utc_now
from core.agent.mcp.lifetime import discover
from core.models.retrieval import embedding as vector_embedding
from features.knowledge import kb_vector
from features.knowledge.models import KBSpace
from extensions.mcp_servers.retrieve_dataset_content_mcp import impl, server
from extensions.mcp_servers.retrieve_dataset_content_mcp.local_impl import retrieve_local_kb
from tests.db_support import share_factory


def configure(monkeypatch, provider):
    monkeypatch.setattr(
        SystemConfigService,
        "get_instance",
        lambda: SimpleNamespace(
            get=lambda key: provider if key == "knowledge_base.provider" else None
        ),
    )


@pytest.fixture
def test_database_url(tmp_path):
    return f"sqlite:///{tmp_path / 'routing.db'}"


@pytest.fixture
def local_data(db_session, monkeypatch):
    db_session.add_all(
        [
            UserShadow(user_id="reader", username="reader"),
            UserShadow(user_id="other", username="other"),
            KBSpace(kb_id="kb_public", user_id="reader", name="Math", visibility="public"),
            KBSpace(kb_id="kb_private", user_id="reader", name="Private", visibility="private"),
            KBSpace(kb_id="kb_hidden", user_id="other", name="Hidden", visibility="public"),
            KBSpace(kb_id="kb_scoped", user_id="reader", name="Scoped", visibility="scoped"),
        ]
    )
    db_session.commit()
    share_factory(monkeypatch, sessionmaker(bind=db_session.get_bind()))
    monkeypatch.setattr(vector_embedding, 'embed_text', lambda *args, **kwargs: [0.1])
    calls = []

    def search(**kwargs):
        calls.append(kwargs)
        return [
            {
                "chunk_id": "multiplication",
                "kb_id": "kb_public",
                "content": "3 × 4 = 12",
                "title": "example.txt",
                "score": 0.9,
            }
        ]

    monkeypatch.setattr(kb_vector, 'hybrid_search', search)
    return calls


def context(allowed=""):
    return SimpleNamespace(
        request_context=SimpleNamespace(
            request=SimpleNamespace(
                headers={
                    "x-current-user-id": "reader",
                    "x-allowed-kb-ids": allowed,
                }
            )
        )
    )


def test_local_public_call_only_searches_accessible_shared_spaces(monkeypatch, local_data):
    configure(monkeypatch, "custom")

    async def forbidden(**kwargs):
        pytest.fail("local mode must not call the external provider")

    monkeypatch.setattr(impl, "retrieve_dataset_content_async", forbidden)
    result = asyncio.run(server.retrieve_dataset_content(query="乘法定义", ctx=context()))

    assert result["items"][0]["content"] == "3 × 4 = 12"
    assert local_data[0]["public_kb_ids"] == ["kb_public", "kb_scoped"]
    assert local_data[0]["kb_ids"] == []


@pytest.mark.parametrize(
    "dataset_id, allowed",
    [
        ("kb_private", "kb_public,kb_private,kb_hidden"),
        ("kb_hidden", "kb_public,kb_private,kb_hidden"),
        ("external-id", "kb_public,kb_private,kb_hidden"),
        ("", "kb_private"),  # an empty shared selection must not widen to every local space
    ],
)
def test_public_local_call_cannot_search_private_or_inaccessible_ids(
    monkeypatch, local_data, dataset_id, allowed
):
    configure(monkeypatch, "custom")
    result = asyncio.run(
        server.retrieve_dataset_content(
            query="乘法定义",
            dataset_id=dataset_id,
            ctx=context(allowed),
        )
    )
    assert result["items"] == []
    if dataset_id:
        assert result["error"]["code"] == "access_denied"
    assert local_data == []




@pytest.mark.parametrize("provider", ["dify", "fastgpt", "weknora"])
def test_external_selection_never_falls_back_to_local(monkeypatch, local_data, provider):
    configure(monkeypatch, provider)
    calls = []

    async def external(**kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(impl, "retrieve_dataset_content_async", external)
    result = asyncio.run(server.retrieve_dataset_content(query="policy", dataset_id="external-1"))
    assert result == {"items": []}
    assert calls[0]["dataset_id"] == "external-1"

    async def fail(**kwargs):
        raise impl.DatasetRetrievalUnavailableError("unavailable")

    monkeypatch.setattr(impl, "retrieve_dataset_content_async", fail)
    result = asyncio.run(server.retrieve_dataset_content(query="policy"))
    assert result["error"]["code"] == "upstream_unavailable"
    assert local_data == []




@pytest.mark.asyncio
async def test_local_public_result_survives_mcp_protocol(monkeypatch, local_data):
    from tests.llm.test_mcp_parallel_execution import probe_server

    configure(monkeypatch, "custom")
    async with probe_server(server.mcp) as (url, _):
        resource = await discover("retrieval", {"transport": "streamable_http", "url": url,
                                                "headers": {"X-Current-User-Id": "reader"}})
        try:
            tool = next(t for t in resource.tools if t.name == "retrieve_dataset_content")
            result = await tool(query="乘法定义")
            assert "3 × 4 = 12" in result.content[0].text
        finally:
            await resource.close()


@pytest.mark.parametrize("provider", ["custom", "fastgpt"])
def test_public_catalog_does_not_mix_storage_backends(monkeypatch, provider):
    configure(monkeypatch, provider)
    monkeypatch.setattr(
        impl,
        "_list_local_datasets",
        lambda **kwargs: (
            [{"kb_id": "kb_public"}],
            [{"kb_id": "kb_private"}],
        ),
    )

    def external(**kwargs):
        assert provider == "fastgpt", "local catalog must not contact external backend"
        return [{"dataset_id": "external-1"}]

    monkeypatch.setattr(impl, "list_external_datasets", external)
    result = impl.list_all_datasets(current_user_id="reader")
    assert result["public_datasets"] == (
        [{"kb_id": "kb_public"}] if provider == "custom" else [{"dataset_id": "external-1"}]
    )
    assert result["private_datasets"] == [{"kb_id": "kb_private"}]




def test_explicit_kb_ids_skip_soft_deleted_spaces(db_session, local_data):
    """A soft-deleted space keeps its vectors; an explicit allowed id must not reach them."""
    db_session.add(
        KBSpace(kb_id="kb_deleted", user_id="reader", name="Gone", visibility="private", deleted_at=utc_now())
    )
    db_session.commit()

    result = retrieve_local_kb(
        "", "anything", allowed_kb_ids="kb_deleted,kb_private", current_user_id="reader"
    )
    assert isinstance(result, dict)
    assert [call["kb_ids"] for call in local_data] == [["kb_private"]]

    local_data.clear()
    assert retrieve_local_kb(
        "", "anything", allowed_kb_ids="kb_deleted", current_user_id="reader"
    ) == [{"error": "未找到可访问的私有知识库"}]
    assert local_data == []
