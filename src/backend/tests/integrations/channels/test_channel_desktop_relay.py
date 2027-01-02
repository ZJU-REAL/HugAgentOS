"""Desktop channel delivery contract with real SQLite transactions."""

import pytest
from integrations.channels.protocol import InboundMsg
from core.foundation.db.engine import Base
from integrations.channels.models import ChannelConnection
from core.foundation.db.models import UserShadow
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def db():

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as session:
        session.add(UserShadow(user_id="owner", username="owner", extra_data={}))
        session.commit()
        yield session


def test_only_bound_device_can_claim_and_delivery_is_not_replayed(db):
    from integrations.channels.relay import ChannelRelayService

    svc = ChannelRelayService(db)
    grant = svc.register("owner", "device-a", "Laptop")
    binding = svc.bind("owner", grant["binding_id"])
    db.add(
        ChannelConnection(
            channel_id="bot",
            owner_user_id="owner",
            channel_type="lark",
            app_id="app",
            config={"desktop_execution": binding},
            enabled=True,
        )
    )
    db.commit()
    msg = InboundMsg(
        channel_id="bot",
        channel_type="lark",
        text="read local file",
        chat_type="p2p",
        external_conversation_id="peer",
        message_id="m1",
    )
    delivery = svc.enqueue(db.get(ChannelConnection, "bot"), msg)
    assert svc.claim("owner", "device-b", [grant["binding_id"]]) is None
    first = svc.claim("owner", "device-a", [grant["binding_id"]])
    assert first["delivery_id"] == delivery
    assert first["message"]["text"] == "read local file"
    assert svc.claim("owner", "device-a", [grant["binding_id"]]) is None
    assert svc.enqueue(db.get(ChannelConnection, "bot"), msg) == delivery
    assert svc.claim("owner", "device-a", [grant["binding_id"]]) is None


def test_binding_is_owner_scoped_and_single_use(db):
    from core.foundation.infra.exceptions import BadRequestError
    from integrations.channels.relay import ChannelRelayService

    svc = ChannelRelayService(db)
    grant = svc.register("owner", "d", "PC")
    with pytest.raises(BadRequestError):
        svc.bind("other", grant["binding_id"])
    svc.bind("owner", grant["binding_id"])
    with pytest.raises(BadRequestError):
        svc.bind("owner", grant["binding_id"])
