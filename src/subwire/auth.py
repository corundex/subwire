"""Resolve a target's auth config into concrete request material.

Secrets are read from environment variables (by name) at request time, so the
config file on disk never contains credentials. Returns the headers to send and
the secret strings, so the client can remove them from anything the model sees.
"""

from __future__ import annotations

import asyncio
import base64
import os
import ssl
import time

import httpx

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


class OAuth2:
    """Gets short-lived access tokens and keeps them in memory until they expire."""

    def __init__(self) -> None:
        self._tokens: dict[tuple[str | None, ...], tuple[str, float]] = {}
        self._lock = asyncio.Lock()  # parallel requests share one renewal

    def forget(self, token: str) -> None:
        """The service refused this token: get a new one next time."""
        self._tokens = {k: v for k, v in self._tokens.items() if v[0] != token}

    async def resolve(
        self, auth: AuthConfig, verify: bool | str | ssl.SSLContext, timeout: float
    ) -> tuple[dict[str, str], set[str]]:
        client_id = _require_env(auth.client_id_env, "oauth2 client id")
        secret = _require_env(auth.client_secret_env, "oauth2 client secret")
        form = {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
        secrets = {secret}
        if auth.refresh_token_env:
            refresh = _require_env(auth.refresh_token_env, "oauth2 refresh token")
            form |= {"grant_type": "refresh_token", "refresh_token": refresh}
            secrets.add(refresh)
        if auth.scope:
            form["scope"] = auth.scope

        key = (auth.token_url, *form.values())
        async with self._lock:
            token, expires = self._tokens.get(key, ("", 0.0))
            if time.monotonic() >= expires:
                token, lifetime = await self._renew(auth.token_url or "", form, verify, timeout)
                # Renewed a minute early, so it cannot expire on the way
                self._tokens[key] = (token, time.monotonic() + lifetime - 60)
        return {"Authorization": f"Bearer {token}"}, secrets | {token}

    @staticmethod
    async def _renew(
        url: str, form: dict[str, str], verify: bool | str | ssl.SSLContext, timeout: float
    ) -> tuple[str, float]:
        try:
            async with httpx.AsyncClient(verify=verify, timeout=timeout) as client:
                resp = await client.post(url, data=form, headers={"Accept": "application/json"})
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise AuthError(f"no answer from the token service: {type(exc).__name__}") from exc
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        token = data.get("access_token")
        if resp.status_code == 200 and isinstance(token, str) and token:
            try:
                return token, float(data.get("expires_in") or 3600)
            except (TypeError, ValueError):
                return token, 3600.0
        # Only the standard error code: a description could repeat what was sent
        code = data.get("error")
        code = code if isinstance(code, str) and code.replace("_", "").isalnum() and len(code) < 40 else ""
        hint = "; the login has expired or was revoked, sign in again" if code == "invalid_grant" else ""
        raise AuthError(f"the token service answered {resp.status_code} {code}".rstrip() + hint)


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
