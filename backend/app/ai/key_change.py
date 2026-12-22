"""Encrypting the stored secrets again after the operator put a new master key in front of the old one."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select

from app.core.security import SecretBox
from app.db.models import LLMProvider
from app.db.session import Database

__all__ = ["KeyChange", "reencrypt_secrets"]


@dataclass(frozen=True, slots=True)
class KeyChange:
    changed: int
    unchanged: int
    #: Secrets none of the configured keys opens. They stay as they are.
    unreadable: int


async def reencrypt_secrets(db: Database, box: SecretBox) -> KeyChange:
    """Bring every stored secret under the newest key.

    Each one is a transaction of its own on the locked row, so the server may run, a stop in between leaves every
    secret readable, and another run does the rest. The binding of a key to its provider is part of what is
    encrypted and stays.
    """
    changed = unchanged = unreadable = 0
    async with db.read_session() as session:
        ids = (
            await session.scalars(select(LLMProvider.id).where(LLMProvider.api_key_enc != "").order_by(LLMProvider.id))
        ).all()
    for provider_id in ids:
        async with db.write_session() as session:
            row = await session.get(LLMProvider, provider_id, with_for_update=True)
            if row is None or not row.api_key_enc:  # deleted meanwhile
                continue
            try:
                renewed = box.reencrypt(row.api_key_enc)
            except ValueError:
                unreadable += 1
                continue
            if renewed is None:
                unchanged += 1
            else:
                row.api_key_enc = renewed
                changed += 1
    return KeyChange(changed, unchanged, unreadable)
