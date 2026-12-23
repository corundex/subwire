import asyncio
import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from subwire import auth
from subwire.client import HttpClient, RequestError
from subwire.config import Config, ConfigError

TOKEN = {"access_token": "access-1", "expires_in": 3600}


@pytest.fixture
def client(api, other, monkeypatch):
    """`api` is the service, `other` gives out the tokens."""
    for name, value in {"CID": "my-id", "CSECRET": "my-secret", "REFRESH": "my-refresh"}.items():
        monkeypatch.setenv(name, value)
    login = {"type": "oauth2", "token_url": other.url + "/token", "client_id_env": "CID", "client_secret_env": "CSECRET"}
    other.routes["/token"] = (200, {}, TOKEN)
    c = HttpClient(Config.from_dict({"targets": {
        "one": {"base_url": api.url, "auth": {**login, "refresh_token_env": "REFRESH"}, "allowed_methods": ["GET"]},
        "two": {"base_url": api.url + "/two", "auth": {**login, "refresh_token_env": "REFRESH"}},
        "machine": {"base_url": api.url, "auth": {**login, "scope": "read"}},
    }}))
    c.ask = lambda url="/a", target="one", **kw: asyncio.run(c.request(url=url, target=target, **kw))
    return c


def test_token_is_fetched_once_and_shared(api, other, client):
    client.ask(), client.ask(), client.ask(target="two")
    assert [s[2]["Authorization"] for s in api.seen] == ["Bearer access-1"] * 3
    assert len(other.seen) == 1
    assert parse_qs(other.seen[0][3]) == {
        "grant_type": ["refresh_token"], "client_id": ["my-id"],
        "client_secret": ["my-secret"], "refresh_token": ["my-refresh"],
    }


def test_parallel_requests_share_one_renewal(other, client):
    async def many():
        await asyncio.gather(*(client.request(url="/a", target="one") for _ in range(5)))

    asyncio.run(many())
    assert len(other.seen) == 1


def test_token_is_renewed_before_it_expires(api, other, client, monkeypatch):
    client.ask()
    now = auth.time.monotonic()
    monkeypatch.setattr(auth.time, "monotonic", lambda: now + 3550)
    other.routes["/token"] = (200, {}, {"access_token": "access-2", "expires_in": "3600"})
    client.ask()
    assert api.seen[-1][2]["Authorization"] == "Bearer access-2"


def test_refused_token_is_not_used_again(api, other, client):
    api.routes["/a"] = (401, {}, {"error": "bad token"})
    assert client.ask()["status"] == 401
    client.ask("/b")
    assert len(other.seen) == 2


def test_client_credentials_without_a_refresh_token(other, client):
    client.ask(target="machine")
    sent = parse_qs(other.seen[0][3])
    assert sent["grant_type"] == ["client_credentials"] and sent["scope"] == ["read"] and "refresh_token" not in sent


def test_nothing_secret_reaches_the_model(api, client):
    api.routes["/a"] = (200, {}, {"echo": "access-1 my-secret my-refresh"})
    shown = json.dumps([client.ask(verbose=True), client.ask("/other", verbose=True)])
    assert not any(s in shown for s in ("access-1", "my-secret", "my-refresh"))


@pytest.mark.parametrize("answer, text", [
    ((400, {}, {"error": "invalid_grant", "error_description": "my-refresh"}), "sign in again"),
    ((500, {}, "my-refresh"), "answered 500"),
    ((200, {}, {"no": "token"}), "answered 200"),
    ((302, {"location": "/elsewhere"}, {}), "answered 302"),
])
def test_failed_renewal_is_explained_without_secrets(api, other, client, answer, text):
    other.routes["/token"] = answer
    with pytest.raises(RequestError, match=text) as exc:
        client.ask()
    assert "my-refresh" not in str(exc.value) and not api.seen and len(other.seen) == 1


def test_no_login_when_the_call_is_not_allowed(other, client):
    with pytest.raises(RequestError, match="blocked"):
        client.ask(method="POST")
    assert not other.seen


def test_token_is_not_sent_to_another_site(api, other, client):
    api.routes["/a"] = (302, {"location": other.url + "/x"}, {})
    client.ask()
    assert other.seen[-1][1] == "/x" and "Authorization" not in other.seen[-1][2]


def test_missing_variable_is_named(client, monkeypatch):
    monkeypatch.delenv("REFRESH")
    with pytest.raises(RequestError, match="REFRESH"):
        client.ask()


def test_token_url_is_required():
    with pytest.raises(ConfigError, match="token_url"):
        Config.from_dict({"targets": {"x": {"base_url": "https://x.example", "auth": {"type": "oauth2"}}}})


def test_login_script_keeps_the_other_lines_of_env(tmp_path):
    path = Path(__file__).parent.parent / "deploy" / "google-login.py"
    spec = importlib.util.spec_from_file_location("google_login", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    script.ENV = tmp_path / ".env"
    script.ENV.write_text("# note\nCLOUDFLARE_TOKEN=abc=\nGOOGLE_CLIENT_ID=old\n")
    script.save({"GOOGLE_CLIENT_ID": "new"})
    assert script.ENV.read_text() == "# note\nCLOUDFLARE_TOKEN=abc=\nGOOGLE_CLIENT_ID=new\n"
    assert script.ENV.stat().st_mode & 0o777 == 0o600
