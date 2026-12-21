"""The Communal ID list for visitors who are not signed in.

Sign-up asks for it as before and gets only communities with a zone under them.
The website's community page asks with include_empty=true and gets every
community, as a signed-in account does.
"""
from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import CommunalIdRegistry, Owner
from app.models.owner import OwnerRole
from app.models.zone import Zone, ZoneType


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


@pytest.fixture
def communities(db):
    """COMM-ZONED has one zone; COMM-EMPTY has none yet."""
    tag = uuid.uuid4().hex[:8]
    creator = Owner(
        email=f"creator-{tag}@example.com",
        username=f"creator{tag}",
        zone_id="NET-ONE",
        first_name="Creator",
        last_name="Test",
        hashed_password="unused",
        api_key=f"key-{tag}",
        address="Somewhere",
        role=OwnerRole.ADMINISTRATOR,
    )
    db.add(creator)
    db.commit()
    db.refresh(creator)
    db.add_all(
        [
            CommunalIdRegistry(reference_id="COMM-EMPTY", creator_id=creator.id, network_id="NET-ONE"),
            CommunalIdRegistry(reference_id="COMM-ZONED", creator_id=creator.id, network_id="NET-ONE"),
        ]
    )
    # A plain insert leaves out the zone's map shape: SQLite has no PostGIS functions.
    db.execute(
        Zone.__table__.insert().values(
            zone_id="ZONE-ONE",
            owner_id=creator.id,
            creator_id=creator.id,
            zone_type=ZoneType.GEOFENCE,
            name="Maple Street",
            h3_cells=[],
            parameters={"config": {"communal_ids": ["COMM-ZONED"]}},
            active=True,
            is_primary=True,
        )
    )
    db.commit()


async def _public_list(params=None):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        res = await client.get("/zones/communal-ids/public", params=params)
    assert res.status_code == 200, res.text
    return {row["reference_id"]: row["zone_count"] for row in res.json()}


@pytest.mark.asyncio
async def test_signup_list_keeps_only_communities_with_zones(communities):
    assert await _public_list() == {"COMM-ZONED": 1}


@pytest.mark.asyncio
async def test_community_page_list_shows_every_community_without_sign_in(communities):
    assert await _public_list({"include_empty": "true"}) == {"COMM-EMPTY": 0, "COMM-ZONED": 1}
