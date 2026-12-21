"""Welcome message when an account joins one Communal ID after another."""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.security import create_access_token
from app.database import Base, get_db
from app.main import app
from app.models import CommunalIdRegistry, Owner
from app.models.owner import OwnerRole
from app.services.member_join_welcome_service import render_visitor_welcome


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=engine)()

    def _get_db():
        yield session

    app.dependency_overrides[get_db] = _get_db
    yield session
    app.dependency_overrides.clear()
    session.close()
    Base.metadata.drop_all(bind=engine)


def _owner(db, *, first, zone_id, role=OwnerRole.ADMINISTRATOR, account_owner_id=None, welcome=""):
    tag = uuid.uuid4().hex[:8]
    owner = Owner(
        email=f"{first.lower()}-{tag}@example.com",
        username=f"{first.lower()}{tag}",
        zone_id=zone_id,
        first_name=first,
        last_name="Test",
        hashed_password="unused",
        api_key=f"key-{tag}",
        address="Somewhere",
        role=role,
        account_owner_id=account_owner_id,
        member_join_welcome=welcome,
    )
    db.add(owner)
    db.commit()
    db.refresh(owner)
    return owner


async def _join(client, owner, reference_id):
    res = await client.post(
        f"/zones/communal-ids/{reference_id}/join",
        headers={"Authorization": f"Bearer {create_access_token({'sub': str(owner.id)})}"},
    )
    assert res.status_code == 200, res.text
    return res.json()


def _communities(db):
    one = _owner(db, first="CreatorOne", zone_id="NET-ONE", welcome="Hello {member_name}, welcome to {network_name}!")
    two = _owner(db, first="CreatorTwo", zone_id="NET-TWO")
    db.add_all(
        [
            CommunalIdRegistry(reference_id="COMM-ONE", creator_id=one.id, network_id="NET-ONE"),
            CommunalIdRegistry(reference_id="COMM-TWO", creator_id=two.id, network_id="NET-TWO"),
        ]
    )
    db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("network_member", [False, True])
async def test_each_new_community_returns_its_own_welcome(db, network_member):
    _communities(db)
    if network_member:
        home = _owner(db, first="HomeAdmin", zone_id="NET-HOME", welcome="Home greets {member_name}")
        joiner = _owner(
            db, first="Joiner", zone_id="NET-HOME", role=OwnerRole.USER, account_owner_id=home.id
        )
    else:
        joiner = _owner(db, first="Joiner", zone_id="NET-SOLO")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await _join(client, joiner, "COMM-ONE")
        second = await _join(client, joiner, "COMM-TWO")
        repeat = await _join(client, joiner, "COMM-TWO")

    assert first == {
        "communal_id": "COMM-ONE",
        "already_joined": False,
        "welcome_message": "Hello Joiner Test, welcome to NET-ONE!",
    }
    assert second == {
        "communal_id": "COMM-TWO",
        "already_joined": False,
        "welcome_message": "Welcome! Joiner Test has joined the NET-TWO.",
    }
    assert repeat == {"communal_id": "COMM-TWO", "already_joined": True, "welcome_message": None}


@pytest.mark.asyncio
async def test_welcome_uses_broadcast_name(db):
    _communities(db)
    joiner = _owner(db, first="Joiner", zone_id="NET-SOLO")
    joiner.broadcast_name = "Night Owl"
    db.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await _join(client, joiner, "COMM-ONE")
        second = await _join(client, joiner, "COMM-TWO")

    assert second["welcome_message"] == "Welcome! Night Owl has joined the NET-TWO."


@pytest.mark.asyncio
async def test_welcome_can_be_read_before_joining_and_after(db):
    _communities(db)
    joiner = _owner(db, first="Joiner", zone_id="NET-SOLO")
    headers = {"Authorization": f"Bearer {create_access_token({'sub': str(joiner.id)})}"}
    welcome = "Welcome! Joiner Test has joined the NET-TWO."

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        before = await client.get("/zones/communal-ids/COMM-TWO/welcome", headers=headers)
        await _join(client, joiner, "COMM-TWO")
        after = await client.get("/zones/communal-ids/comm-two/welcome", headers=headers)
        await client.post("/zones/communal-ids/COMM-TWO/leave", headers=headers)
        left = await client.get("/zones/communal-ids/COMM-TWO/welcome", headers=headers)
        unknown = await client.get("/zones/communal-ids/NO-SUCH-ID/welcome", headers=headers)

    # The website shows the welcome to someone who has picked the community but not joined it.
    assert before.status_code == 200, before.text
    assert before.json() == {"communal_id": "COMM-TWO", "joined": False, "welcome_message": welcome}
    assert after.json() == {"communal_id": "COMM-TWO", "joined": True, "welcome_message": welcome}
    assert left.json() == {"communal_id": "COMM-TWO", "joined": False, "welcome_message": welcome}
    assert unknown.json() == {"communal_id": "NO-SUCH-ID", "joined": False, "welcome_message": None}


@pytest.mark.asyncio
async def test_visitor_who_is_not_signed_in_gets_the_welcome_without_a_name(db):
    _communities(db)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        custom = await client.get("/zones/communal-ids/COMM-ONE/welcome")
        default = await client.get("/zones/communal-ids/comm-two/welcome")
        unknown = await client.get("/zones/communal-ids/NO-SUCH-ID/welcome")
        bad_token = await client.get(
            "/zones/communal-ids/COMM-TWO/welcome",
            headers={"Authorization": "Bearer not-a-real-token"},
        )

    assert custom.status_code == 200, custom.text
    assert custom.json() == {
        "communal_id": "COMM-ONE",
        "joined": False,
        "welcome_message": "Hello neighbour, welcome to NET-ONE!",
    }
    assert default.json() == {
        "communal_id": "COMM-TWO",
        "joined": False,
        "welcome_message": "Welcome! You can join the NET-TWO.",
    }
    assert unknown.json() == {"communal_id": "NO-SUCH-ID", "joined": False, "welcome_message": None}
    # A token that is sent is still checked.
    assert bad_token.status_code == 401


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        (None, "Welcome! You can join the Maple Watch."),
        ("  ", "Welcome! You can join the Maple Watch."),
        (
            "Hi {first_name} {last_name}, glad you found {network_name}.",
            "Hi neighbour, glad you found Maple Watch.",
        ),
        ("{first_name}, read the rules first.", "Neighbour, read the rules first."),
        (
            "Welcome! {member name} has just joined the Maple St. patrol. Say hi.",
            "Welcome! You can join the Maple St. patrol. Say hi.",
        ),
        (
            "{first_name} {last_name} joined us.\n{member_name}: keep an eye out.",
            "You can join us.\nNeighbour: keep an eye out.",
        ),
        ("Welcome to {network name}, {last_name}!", "Welcome to Maple Watch, neighbour!"),
    ],
)
def test_visitor_welcome_leaves_out_the_name(template, expected):
    assert render_visitor_welcome(network_name="Maple Watch", template=template) == expected
