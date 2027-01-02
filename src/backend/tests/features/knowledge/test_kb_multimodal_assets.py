"""知识库多模态（图生文入索引）里「错了不会报错、只会悄悄变差或变脏」的规则。"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
import types
from types import SimpleNamespace

import pytest

from core.workspace.files.content.parsers import file_parser
from core.workspace.files.content.parsers import parser_config
from core.workspace.files.content.parsers import pdf_parser
from core.models.retrieval import embedding as vector_embedding
from features.knowledge import (
    asset_captions,
    asset_indexing,
    index_queue,
    kb_assets,
    parser_extract,
    parser_types,
    vector_indexing,
)
from features.knowledge.models import KBAsset, KBDocument
from tests.features.knowledge.kb_vector_support import kb_document

_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:  # pragma: no cover - always OK in these tests
        return None

    def json(self) -> dict:
        return self._payload


def _install_fake_parser(monkeypatch, payload: dict) -> dict:
    """Stub the parse service; returns a dict that captures the posted form data."""
    captured: dict = {}

    def _fake_post(url, files=None, data=None, timeout=None):
        captured["data"] = data
        return _FakeResponse(payload)

    monkeypatch.setattr(parser_config, 'cfg_api_url', lambda: "http://parser.test/file_parse")
    monkeypatch.setattr(pdf_parser.requests, "post", _fake_post)
    return captured


_IMG_NAME = "abc123.jpg"


_RICH_PAYLOAD = {
    "results": {
        "doc": {
            "md_content": f"# 标题\n\n![](images/{_IMG_NAME})\n\n图 1 季度营收趋势\n\n结论段落。",
            "images": {
                _IMG_NAME: "data:image/jpeg;base64," + base64.b64encode(b"JPEGBYTES").decode()
            },
            "content_list": json.dumps(
                [
                    {
                        "type": "image",
                        "img_path": f"images/{_IMG_NAME}",
                        "image_caption": ["图 1 季度营收趋势"],
                        "image_footnote": [],
                        "bbox": [139, 178, 647, 431],
                        "page_idx": 3,
                    }
                ]
            ),
        }
    }
}


class _FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload_bytes(self, content: bytes, storage_key: str) -> str:
        self.objects[storage_key] = content
        return f"memory://{storage_key}"

    def download_bytes(self, storage_key: str) -> bytes:
        return self.objects[storage_key]

    def delete(self, storage_key: str) -> None:
        del self.objects[storage_key]


class _FakeSession:
    """Just enough Session surface for persist_assets/generate_captions."""

    def add(self, _obj) -> None:
        pass

    def commit(self) -> None:
        pass

    def refresh(self, _obj) -> None:
        pass


@pytest.fixture()
def fake_storage(monkeypatch):
    storage = _FakeStorage()
    monkeypatch.setattr('core.workspace.files.storage.get_storage', lambda: storage)
    return storage


def _parent(parent_id: str, content: str):
    child = parser_types.ChildChunk(child_id=f"{parent_id}_0", content=content, index=0)
    return parser_types.ParentChunk(parent_id=parent_id, content=content, children=[child])


def _persist(sessions, parents) -> list:
    """Run persist_assets for one image extracted from the document."""
    with sessions() as db:
        document = db.get(KBDocument, "doc1")
        if document is None:
            document = kb_document("doc1", kb_id="kb1")
            db.add(document)
        index_queue.enqueue(db, document, user_id="u1", chunk_method="semantic")
        claim = index_queue.claim_next(db, "w")["claim"]
        return kb_assets.persist_assets(
            db, kb_id="kb1", document_id="doc1", claim=claim, user_id="u1", parents=parents,
            assets=[parser_types.RawAsset(data=b"x" * 100, placeholder="images/x.jpg", mime_type="image/jpeg")],
        )


def _asset_row(**kwargs):
    base = dict(
        asset_id="a1",
        kind="image",
        mime_type="image/jpeg",
        storage_key="k1",
        caption=None,
        text_content="图 1 季度营收趋势",
        caption_status="pending",
        chunk_id="p1",
        asset_index=0,
        extra_data={},
        vector_state={},
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


def _vision_result():
    """一份视觉桥证据（只含 kb 侧真正读的字段）。"""
    evidence = SimpleNamespace(
        summary="柱状图：四个季度营收，Q4 最高",
        ocr=SimpleNamespace(full_text="Q1 Q2 Q3 Q4 营收(亿元)"),
        semantics=SimpleNamespace(
            scene="财务图表",
            intent="展示季度营收趋势",
            entities=[SimpleNamespace(model_dump=lambda **_k: {"name": "Q4", "type": "季度"})],
            relations=[],
        ),
        uncertainty=["坐标轴单位模糊"],
    )
    return SimpleNamespace(evidence=evidence, to_meta=lambda: {"model": "qwen-vl", "cached": False})


def _install_bridge(monkeypatch, results, *, calls=None):
    """替换视觉桥：results 为按批返回的结果列表（长度与该批输入一致）。"""
    monkeypatch.setattr(asset_captions, 'vision_available', lambda: True)

    def _fake_describe(images, loop=None):
        if calls is not None:
            calls.append(len(images))
        return [results.pop(0) if results else None for _ in images]

    monkeypatch.setattr(asset_captions, 'describe_batch', _fake_describe)


def _stub_bridge(monkeypatch, seen: dict):
    """替换 core.models.vision.get_vision_bridge，记录实际调用参数。"""
    async def _describe_many(images, *, focus=None):
        seen["describe_many"] = {"n": len(images), "focus": focus}
        return [f"ok-{i}" for i in range(len(images))]

    async def _describe(data, mime, *, focus=None, use_cache=True):
        seen.setdefault("describe", []).append({"use_cache": use_cache, "focus": focus})
        return f"ok-{mime}"

    bridge = SimpleNamespace(describe_many=_describe_many, describe=_describe)
    module = types.ModuleType("core.models.vision")
    module.get_vision_bridge = lambda: bridge
    module.is_available = lambda: True
    monkeypatch.setitem(sys.modules, "core.models.vision", module)








def test_uploaded_image_no_longer_indexed_as_binary_garbage():
    """回归：图片曾落到 latin-1 兜底，被解成乱码段落并向量化。"""
    paragraphs, assets = parser_extract.extract_text_with_assets(_PNG_1PX, "image/png")

    joined = "".join(p["text"] for p in paragraphs)
    assert "\x89" not in joined and "PNG" not in joined
    assert len(assets) == 1
    assert assets[0].kind == "image"
    assert assets[0].data == _PNG_1PX
    # 占位符必须真的出现在段落里，否则后面定位不到父块
    assert assets[0].placeholder in joined


def test_pdf_assets_carry_bytes_caption_and_locator(monkeypatch):
    captured = _install_fake_parser(monkeypatch, _RICH_PAYLOAD)

    paragraphs, assets = parser_extract.extract_text_with_assets(b"%PDF-1.4", "application/pdf")

    assert [p["text"] for p in paragraphs][0].startswith("# 标题")
    # 开关必须显式传给解析服务：漏传就永远拿不到图，且没有任何报错
    assert captured["data"]["return_images"] == captured["data"]["return_content_list"] == "true"
    assert len(assets) == 1
    asset = assets[0]
    assert asset.data == b"JPEGBYTES"  # 数据 URI 前缀必须剥掉，否则存下来的是坏文件
    assert asset.text_content == "图 1 季度营收趋势"
    assert asset.locator == {"page_idx": 3, "bbox": [139, 178, 647, 431]}
    assert asset.mime_type == "image/jpeg"


def test_rich_parse_failure_degrades_to_text(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise RuntimeError("parser exploded")

    monkeypatch.setattr(pdf_parser, "parse_pdf_rich", _boom)
    monkeypatch.setattr(file_parser, "parse_file", lambda *_a, **_k: "# 纯文本兜底")

    paragraphs, assets = parser_extract.extract_text_with_assets(b"%PDF-1.4", "application/pdf")

    assert assets == []
    assert "纯文本兜底" in "".join(p["text"] for p in paragraphs)






def test_asset_lands_on_its_chunk_and_is_rewritten_in_parent_and_child(fake_storage, monkeypatch, memory_sessions):
    """挂错父块会回溯到别处的正文；只改父块会让入库正文与被向量化的文本分叉。"""
    monkeypatch.setattr(kb_assets, 'MIN_ASSET_BYTES', 0)
    parents = [_parent("p_first", "第一段没有图。"), _parent("p_second", "见 ![](images/x.jpg) 图。")]

    (created,) = _persist(memory_sessions, parents)

    assert created.chunk_id == "p_second"
    assert fake_storage.objects  # 字节确实落盘了
    url = kb_assets.asset_public_url(created.asset_id)
    assert url in parents[1].content
    assert url in parents[1].children[0].content
    assert "images/x.jpg" not in parents[1].content




def test_storage_failure_skips_one_asset_not_the_document(monkeypatch, memory_sessions):
    monkeypatch.setattr(kb_assets, 'MIN_ASSET_BYTES', 0)

    class _BrokenStorage(_FakeStorage):
        def upload_bytes(self, content, storage_key):
            raise RuntimeError("bucket on fire")

    monkeypatch.setattr('core.workspace.files.storage.get_storage', lambda: _BrokenStorage())
    parents = [_parent("p1", "![](images/x.jpg)")]

    created = _persist(memory_sessions, parents)

    assert created == []
    assert "images/x.jpg" in parents[0].content  # 没落盘就不该改写成死链


def test_indexing_again_replaces_the_images_too(fake_storage, monkeypatch, memory_sessions):
    monkeypatch.setattr(kb_assets, 'MIN_ASSET_BYTES', 0)
    for _ in range(2):
        (kept,) = _persist(memory_sessions, [_parent("p1", "![](images/x.jpg)")])
    with memory_sessions() as db:
        assert [row.asset_id for row in db.query(KBAsset)] == [kept.asset_id]
    assert list(fake_storage.objects) == [kept.storage_key]


def test_no_vision_model_is_a_degradation_not_a_failure(monkeypatch):
    """未配置视觉模型是正常状态：图注照常入索引，之后回填不用重新解析文档。"""
    monkeypatch.setattr(asset_captions, 'vision_available', lambda: False)
    rows = [_asset_row()]
    db = _FakeSession()

    done = asset_captions.generate_captions(db, rows)

    assert done == 0
    assert rows[0].caption_status == "skipped"
    assert "季度营收趋势" in asset_indexing.asset_index_text(rows[0], title="年报")


def test_evidence_lands_in_caption_and_ocr_merges_into_text(fake_storage, monkeypatch):
    fake_storage.objects["k1"] = b"x" * 100
    _install_bridge(monkeypatch, [_vision_result()])
    rows = [_asset_row()]

    done = asset_captions.generate_captions(_FakeSession(), rows)

    assert done == 1
    assert rows[0].caption_status == "completed"
    assert rows[0].caption == "柱状图：四个季度营收，Q4 最高"
    assert "图 1 季度营收趋势" in rows[0].text_content  # 原图注保留
    assert "Q1 Q2 Q3 Q4" in rows[0].text_content       # OCR 并入
    # 实体/不确定项留档，给后续本体层与人工复核用
    assert rows[0].extra_data["vision"]["entities"][0]["name"] == "Q4"
    assert rows[0].extra_data["vision"]["uncertainty"] == ["坐标轴单位模糊"]
    assert rows[0].extra_data["vision"]["meta"]["model"] == "qwen-vl"










def test_kb_never_saturates_the_shared_vision_lane(fake_storage, monkeypatch):
    """视觉桥的并发信号量是进程级的：KB 必须按小批提交，否则对话里的看图会被排到后面。"""
    for i in range(7):
        fake_storage.objects[f"k{i}"] = b"x" * 100
    calls: list = []
    _install_bridge(monkeypatch, [], calls=calls)
    monkeypatch.setattr(asset_captions, 'CAPTION_BATCH', 2)
    rows = [_asset_row(asset_id=f"a{i}", storage_key=f"k{i}") for i in range(7)]

    asset_captions.generate_captions(_FakeSession(), rows)

    assert calls == [2, 2, 2, 1], f"批次切分不对: {calls}"
    assert max(calls) <= 2








def test_asset_rows_point_at_their_parent_chunk(monkeypatch):
    """图片行必须挂在父块上：这样去重、回 PG 取父块正文、重排全都不用改。"""
    monkeypatch.setattr(asset_indexing, 'asset_index_text', lambda a, title="": "柱状图描述")

    written: list[dict] = []
    monkeypatch.setattr(vector_embedding, 'embed_batch', lambda texts: [[0.1] * 8 for _ in texts])
    monkeypatch.setattr(vector_indexing, 'upsert_rows', written.extend)

    assert asset_indexing.index_assets(
        [_asset_row()], user_id="u1", kb_id="kb1", document_id="d1", title="年报"
    ) == 1
    (row,) = written
    assert row["row_type"] == "image"
    assert row["parent_chunk_id"] == "p1"
    assert row["chunk_id"] != "p1"  # 主键不能和分块行撞




def test_multimodal_toggle_precedence(monkeypatch):
    monkeypatch.delenv("KB_MULTIMODAL_INDEXING", raising=False)
    assert kb_assets.multimodal_indexing_enabled(None) is True
    assert kb_assets.multimodal_indexing_enabled({"multimodal_indexing": False}) is False
    monkeypatch.setenv("KB_MULTIMODAL_INDEXING", "false")
    assert kb_assets.multimodal_indexing_enabled(None) is False
    # 单库显式打开要能盖过全局关闭
    assert kb_assets.multimodal_indexing_enabled({"multimodal_indexing": True}) is True




def test_describe_batch_without_host_loop_disables_the_evidence_cache(monkeypatch):
    """临时循环必须关掉缓存，否则会把进程级 Redis 连接池绑死在已销毁的循环上。"""
    seen: dict = {}
    _stub_bridge(monkeypatch, seen)

    results = asset_captions.describe_batch([(b"a", "image/png")])

    assert results == ["ok-image/png"]
    assert seen["describe"][0]["use_cache"] is False
    assert "describe_many" not in seen


def test_explicit_loop_wins_over_anyio(monkeypatch):
    """索引跑在常驻 worker 自己的线程池里，只有显式传下来的循环能让证据缓存生效。"""
    seen: dict = {}
    _stub_bridge(monkeypatch, seen)

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        # 在一个普通线程里调用（模拟 worker 的线程池），只有显式 loop 能救它
        box: dict = {}
        worker = threading.Thread(
            target=lambda: box.update(
                r=asset_captions.describe_batch([(b"a", "image/png")], loop)
            )
        )
        worker.start()
        worker.join(timeout=10)
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()

    assert box["r"] == ["ok-0"]
    assert seen["describe_many"]["n"] == 1
    assert "describe" not in seen  # 没退化到不带缓存的临时循环


def test_media_only_parent_falls_back_to_the_asset_row_content():
    """单独上传的图片，父块正文只是一条图片链接；描述与转写在命中的图片行里。"""
    from extensions.mcp_servers.retrieve_dataset_content_mcp.local_impl import _pick_content

    link = "![](/api/v1/catalog/kb/assets/abc)"
    rich = "柱状图：Q4 达到峰值 42\nQuarterly Revenue 2026"

    assert _pick_content(link, rich) == rich
    assert _pick_content(f"  {link}  \n", rich) == rich
    # 正常文档：父块里除了图还有正文，必须原样保留父块
    normal = f"第四条 专项资金用于……\n{link}\n见上图。"
    assert _pick_content(normal, rich) == normal
    # 两边都空时不要凭空造内容
    assert _pick_content("", "") == ""
    assert _pick_content(link, "") == link
