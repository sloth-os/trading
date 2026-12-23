"""Security primitives: password hashing, opaque tokens, encryption of stored secrets."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import ConfigurationError, Settings

log = logging.getLogger(__name__)

# Argon2id. The library defaults follow RFC 9106 (low-memory profile): t=3, m=64 MiB, p=4.
_HASHER = PasswordHasher()
# Cheap parameters for the test-suite only (selected by ``SQ_ENV=test``).
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

#: Upper bound on password length (bytes) so a huge input cannot be used to burn CPU.
PASSWORD_MAX_BYTES = 256


def _hasher(settings: Settings | None) -> PasswordHasher:
    return _TEST_HASHER if settings is not None and settings.env == "test" else _HASHER


def hash_password(password: str, settings: Settings | None = None) -> str:
    return _hasher(settings).hash(password)


def verify_password(password_hash: str, password: str, settings: Settings | None = None) -> tuple[bool, bool]:
    """Return ``(matches, needs_rehash)``. Never raises for a wrong or malformed hash."""
    if len(password.encode("utf-8", "ignore")) > PASSWORD_MAX_BYTES:
        return False, False
    hasher = _hasher(settings)
    try:
        hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    return True, hasher.check_needs_rehash(password_hash)


#: A valid hash of a random password; verifying against it keeps the timing of
#: "unknown user" and "wrong password" alike.
DUMMY_PASSWORD_HASH = _HASHER.hash(secrets.token_urlsafe(16))


def new_token(prefix: str = "", nbytes: int = 32) -> str:
    """A fresh opaque token (256 bits of entropy by default)."""
    return prefix + secrets.token_urlsafe(nbytes)


#: Lower-case letters and digits without the ones that are mistaken for each other (0/o, 1/i/l).
_READABLE_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def new_temporary_password() -> str:
    """A random password that can be read out: four groups of five characters, 99 bits of entropy."""
    return "-".join("".join(secrets.choice(_READABLE_ALPHABET) for _ in range(5)) for _ in range(4))


def new_join_code() -> str:
    """A code to pass on to a group: four groups of four characters, 79 bits of entropy."""
    return "-".join("".join(secrets.choice(_READABLE_ALPHABET) for _ in range(4)) for _ in range(4))


def hash_join_code(code: str) -> str:
    """The storage hash of a join code. Case, spaces and dashes do not matter when it is typed in."""
    return hash_token("".join(char for char in code.lower() if char.isascii() and char.isalnum()))


def hash_token(token: str) -> str:
    """Tokens are high-entropy, so a plain SHA-256 is the right storage hash."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


class SecretBox:
    """Symmetric encryption for secrets stored in the database (LLM API keys).

    Keys are Fernet keys. Several keys may be configured for rotation: the first encrypts, all decrypt.
    """

    def __init__(self, keys: list[str]) -> None:
        if not keys:
            raise ValueError("at least one encryption key is required")
        fernets = [Fernet(key.encode("ascii")) for key in keys]
        self._newest = fernets[0]
        self._fernet = MultiFernet(fernets)

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("stored secret cannot be decrypted with the configured key") from exc

    def reencrypt(self, ciphertext: str) -> str | None:
        """``ciphertext`` under the first key, or ``None`` when it is already. Raises like :meth:`decrypt`."""
        try:
            self._newest.decrypt(ciphertext.encode("ascii"))
        except InvalidToken:
            return self.encrypt(self.decrypt(ciphertext))
        return None


def load_secret_keys(settings: Settings, *, create: bool = True) -> list[str]:
    """Return the configured Fernet keys, creating ``<data_dir>/secret.key`` on first start (unless not ``create``:
    then a missing key is a ``ValueError``)."""
    if settings.secret_key is not None and settings.secret_key.get_secret_value().strip():
        return [k.strip() for k in settings.secret_key.get_secret_value().split(",") if k.strip()]
    path = Path(settings.data_dir) / "secret.key"
    if path.exists():
        return [path.read_text(encoding="ascii").strip()]
    if not create:
        raise ValueError("no encryption key is configured")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key().decode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(key + "\n")
    log.warning(
        "Generated a new encryption key at %s. It protects stored LLM API keys: back it up together "
        "with the database, or set SQ_SECRET_KEY explicitly.",
        path,
    )
    return [key]


def make_secret_box(settings: Settings) -> SecretBox:
    try:
        return SecretBox(load_secret_keys(settings))
    except ValueError:
        if settings.secret_key is not None and settings.secret_key.get_secret_value().strip():
            advice = (
                "SQ_SECRET_KEY holds something that is not a key. Put back the one this installation has used so far: "
                "the stored model keys cannot be read without it. For a new installation `make secret-key` prints one"
            )
        else:
            advice = f"{Path(settings.data_dir) / 'secret.key'} does not hold a key: restore the file from your backup"
        raise ConfigurationError(advice) from None


def key_hint(api_key: str) -> str:
    """What the UI may show of a stored key: the last four characters."""
    tail = api_key[-4:] if len(api_key) >= 12 else ""
    return f"…{tail}" if tail else "…"
