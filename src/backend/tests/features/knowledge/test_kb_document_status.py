from features.knowledge.models import KBSpace
from core.foundation.db.models import UserShadow
from features.knowledge.repository import KBRepository
from features.knowledge.document_status import summarize_document_statuses
from tests.features.knowledge.kb_vector_support import kb_document


def test_summarize_document_statuses_counts_the_full_input():
    items = [
        {"indexing_status": status}
        for status in (
            "completed",
            "completed_indexing",
            "",
            "indexing",
            "waiting",
            "error",
            "failed",
        )
    ]

    assert summarize_document_statuses(items) == {
        "indexed": 3,
        "processing": 2,
        "failed": 2,
    }


def test_repository_counts_all_documents_not_only_the_current_page(db_session):
    db_session.add(UserShadow(user_id="user-kb-stats", username="KB Stats"))
    db_session.add(KBSpace(kb_id="kb-stats", user_id="user-kb-stats", name="统计测试库"))
    statuses = ["completed"] * 23 + ["processing"] * 3 + ["failed"] * 2
    db_session.add_all(
        kb_document(f"doc-stats-{index}", kb_id="kb-stats", status=status)
        for index, status in enumerate(statuses)
    )
    db_session.commit()

    repository = KBRepository(db_session)
    page_items, total = repository.list_documents("kb-stats", page=1, page_size=20)

    assert len(page_items) == 20
    assert total == 28
    indexing, indexing_total = repository.list_documents(
        "kb-stats", page_size=100, statuses=["processing", "indexing"]
    )
    assert indexing_total == 3 and {d.indexing_status for d in indexing} == {"processing"}
    _rest, rest_total = repository.list_documents("kb-stats", exclude_statuses=["failed"])
    assert rest_total == 26
    assert repository.count_document_statuses("kb-stats") == {
        "indexed": 23,
        "processing": 3,
        "failed": 2,
    }
