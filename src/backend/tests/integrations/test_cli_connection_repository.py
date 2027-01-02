"""The per-user connection row of a CLI integration."""

from core.foundation.db.models import UserShadow
from integrations.dingtalk.repository import DingTalkConnectionRepository
from tests.db_support import file_engine, session_factory


def test_two_first_requests_share_the_connection_row(tmp_path, monkeypatch):
    factory = session_factory(file_engine(tmp_path / "db.sqlite"))
    with factory() as db:
        db.add(UserShadow(user_id="u", user_center_id="u", username="u"))
        db.commit()
    with factory() as first, factory() as second:
        repo, look = DingTalkConnectionRepository(first), DingTalkConnectionRepository.get
        looks = []

        def get(self, user_id):
            found = look(self, user_id)
            if self is repo and not looks:
                # The other request creates the row right after this one saw none.
                looks.append(found)
                DingTalkConnectionRepository(second).ensure(user_id)
            return found

        monkeypatch.setattr(DingTalkConnectionRepository, "get", get)
        assert repo.ensure("u").status == "disconnected" and looks == [None]
