"""API keys. A key is shown once when created; only its SHA-256 is stored.

Keys start with "nqk_" because the generator worker refuses any key that does not, so the v1
worker connects to this dashboard without a single change.
"""

from __future__ import annotations

import hashlib
import secrets

KEY_PREFIX = "nqk_"


def generate_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    # A plain hash is enough: the key carries 256 random bits, so it cannot be guessed or brute-forced
    # the way a password can.
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def display_prefix(key: str) -> str:
    """Enough of the key to recognise it in a list, not enough to use it."""
    return key[:12]
