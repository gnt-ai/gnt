"""Mints an admin CLI key for a self-hosted stack, the same kind of key
gnt login's browser step mints. That step needs a /cli-login page, and the
web app that served it isn't part of this repo, so on your own stack you
mint the key here and hand it to `gnt login --key`.

Talks to the database directly, like revoke_org_keys.py: whoever holds
DATABASE_URL already owns every org on this stack, so this adds no access
they didn't have.

Usage (from the repo root, with the stack running):
  docker compose exec api uv run python scripts/create_cli_key.py
  gnt login --key <the printed key>

Prints only the key on stdout, so it can be captured with $(...).
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from gnt.auth.mcp_keys import generate_key
from gnt.config import get_settings
from gnt.db.models import McpApiKey
from gnt.db.org import ensure_org
from gnt.db.session import get_sessionmaker

DEFAULT_ORG_ID = "local"


async def mint_cli_key(session: AsyncSession, org_id: str, name: str = "cli") -> str:
    """Creates the org if it's new and adds one admin cli key. Same fields
    create_cli_key in routers/settings.py sets, including the default
    expiry. The caller commits."""
    await ensure_org(session, org_id)
    plaintext, key_hash = generate_key()
    session.add(
        McpApiKey(
            org_id=org_id,
            key_hash=key_hash,
            name=name,
            is_admin=True,
            key_type="cli",
            expires_at=datetime.now(timezone.utc)
            + timedelta(days=get_settings().cli_key_default_ttl_days),
        )
    )
    await session.flush()
    return plaintext


async def _run(org_id: str, name: str) -> str:
    async with get_sessionmaker()() as session:
        key = await mint_cli_key(session, org_id, name)
        await session.commit()
    return key


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--org",
        default=DEFAULT_ORG_ID,
        help=f"org id to mint the key for (default: {DEFAULT_ORG_ID})",
    )
    parser.add_argument(
        "--name", default="cli", help="label shown in `gnt keys list` (default: cli)"
    )
    args = parser.parse_args()
    print(asyncio.run(_run(args.org, args.name)))


if __name__ == "__main__":
    main()
