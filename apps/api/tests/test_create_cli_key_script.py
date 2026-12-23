"""scripts/create_cli_key.py: the self-host stand-in for gnt login's
browser step. The key it prints has to resolve the same way a
browser-minted cli key does, admin and all, or `gnt login --key` saves
something the API then rejects."""

import uuid
from datetime import datetime, timezone

from gnt.auth.api_key import resolve_api_key_row
from gnt.db.models import Org
from scripts.create_cli_key import mint_cli_key


async def test_minted_key_resolves_as_an_admin_cli_key_with_an_expiry(db_session):
    org_id = f"__create_cli_key_test_{uuid.uuid4().hex[:8]}__"

    plaintext = await mint_cli_key(db_session, org_id)
    await db_session.commit()

    assert plaintext.startswith("gnt_live_")
    assert await db_session.get(Org, org_id) is not None
    row = await resolve_api_key_row(plaintext, db_session)
    assert row is not None
    assert row.org_id == org_id
    assert row.is_admin is True
    assert row.key_type == "cli"
    assert row.expires_at is not None and row.expires_at > datetime.now(timezone.utc)


async def test_minting_twice_for_one_org_gives_two_working_keys(db_session):
    org_id = f"__create_cli_key_test_{uuid.uuid4().hex[:8]}__"

    first = await mint_cli_key(db_session, org_id)
    second = await mint_cli_key(db_session, org_id, name="laptop")
    await db_session.commit()

    assert first != second
    assert (await resolve_api_key_row(first, db_session)) is not None
    assert (await resolve_api_key_row(second, db_session)).name == "laptop"
