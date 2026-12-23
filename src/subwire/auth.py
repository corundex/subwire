"""Resolve a target's auth config into concrete request material.

Secrets are read from environment variables (by name) at request time, so the
config file on disk never contains credentials. Returns the headers to send and
the secret strings, so the client can remove them from anything the model sees.
"""

from __future__ import annotations

import base64
import os

from .config import AuthConfig


class AuthError(ValueError):
    """Raised when an auth config references a missing or empty env var."""


def _require_env(name: str | None, what: str) -> str:
    if not name:
        raise AuthError(f"auth is missing the env-var name for {what}")
    val = os.getenv(name)
    if not val:
        raise AuthError(f"environment variable {name!r} (for {what}) is unset/empty")
    return val


def resolve_auth(auth: AuthConfig) -> tuple[dict[str, str], set[str]]:
    """Return (headers to send, secret strings to hide from the model)."""
    if auth.type == "none":
        return {}, set()

    if auth.type == "basic":
        user = _require_env(auth.username_env, "basic username")
        pwd = _require_env(auth.password_env, "basic password")
        pair = base64.b64encode(f"{user}:{pwd}".encode()).decode()
        return {"Authorization": f"Basic {pair}"}, {pwd, pair}

    if auth.type == "bearer":
        token = _require_env(auth.token_env, "bearer token")
        return {"Authorization": f"Bearer {token}"}, {token}

    if auth.type == "apikey":
        if not auth.header:
            raise AuthError("apikey auth requires a 'header' name")
        value = _require_env(auth.value_env, "apikey value")
        return {auth.header: value}, {value}

    raise AuthError(f"unknown auth type: {auth.type!r}")
