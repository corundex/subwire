"""Each test is an attack or mistake that 1.0.0 allowed, or a rule that must keep working."""

import asyncio
import json

import pytest

from subwire.client import HttpClient, RequestError
from subwire.config import Config

SECRET = "s3cret-token-value"


@pytest.fixture
def call(api, monkeypatch):
    monkeypatch.setenv("API_TOKEN", SECRET)

    def run(url, *, config=None, **kw):
        cfg = {
            "targets": {
                "api": {"base_url": api.url + "/v1", "auth": {"type": "bearer", "token_env": "API_TOKEN"}},
                "ro": {"base_url": api.url + "/metrics", "allowed_methods": ["GET"]},
            },
            **(config or {}),
        }
        return asyncio.run(HttpClient(Config.from_dict(cfg)).request(url=url, **kw))

    return run


# -- credentials stay with their target ---------------------------------------


def test_target_sends_its_token(api, call):
    assert call("users", target="api")["status"] == 200
    assert api.seen[0][1] == "/v1/users"
    assert api.seen[0][2]["Authorization"] == f"Bearer {SECRET}"


@pytest.mark.parametrize("trick", ["{other}/x", "  {other}/x", "HTTP://{host}/x"])
def test_token_is_not_sent_to_another_site(other, call, trick):
    url = trick.format(other=other.url, host=other.url.removeprefix("http://"))
    try:
        call(url, target="api")
    except RequestError:
        pass
    assert not any("Authorization" in seen[2] for seen in other.seen)


def test_absolute_url_on_the_same_origin_is_fine(api, call):
    assert call(f"{api.url}/v1/users", target="api")["status"] == 200


def test_target_with_auth_needs_a_base_url(other, call):
    cfg = {"targets": {"any": {"auth": {"type": "bearer", "token_env": "API_TOKEN"}}}}
    with pytest.raises(RequestError, match="no base_url"):
        call(other.url, target="any", config=cfg)


@pytest.mark.parametrize("auth", [
    {"type": "bearer", "token_env": "API_TOKEN"},
    {"type": "apikey", "header": "X-API-Key", "value_env": "API_TOKEN"},
    {"type": "basic", "username_env": "API_TOKEN", "password_env": "API_TOKEN"},
])
def test_redirect_to_another_site_drops_credentials(api, other, call, auth):
    api.routes["/go"] = (302, {"location": other.url + "/landing"}, "")
    cfg = {"targets": {"t": {"base_url": api.url, "auth": auth, "headers": {"X-Tenant": "home"}}}}
    result = call("go", target="t", config=cfg)
    assert result["url"] == other.url + "/landing"
    sent = {k.lower() for k in other.seen[0][2]}
    assert not sent & {"authorization", "x-api-key", "x-tenant"}


def test_redirect_on_the_same_site_keeps_credentials(api, call):
    api.routes["/v1/old"] = (302, {"location": "/v1/new"}, "")
    assert call("old", target="api")["status"] == 200
    assert api.seen[1][2]["Authorization"] == f"Bearer {SECRET}"


def test_model_cannot_turn_off_tls_for_a_target_with_credentials(call):
    with pytest.raises(RequestError, match="only be relaxed in its config"):
        call("users", target="api", verify=False)


def test_secret_never_reaches_the_model(call):
    # The test server echoes all request headers, like httpbin does.
    result = call("echo", target="api", headers={"X-My-Token": "abc"}, verbose=True)
    assert SECRET not in json.dumps(result)
    assert result["request"]["headers"]["x-my-token"] == "<redacted>"


# -- method limits ------------------------------------------------------------


def test_method_limit_applies_with_a_target(call):
    with pytest.raises(RequestError, match="POST not permitted"):
        call("reload", target="ro", method="POST")


@pytest.mark.parametrize("path", ["/metrics/reload", "/metrics", "/x/../metrics/reload", "/%6detrics/reload"])
def test_method_limit_applies_without_naming_the_target(api, call, path):
    with pytest.raises(RequestError, match="POST not permitted"):
        call(api.url + path, method="POST")
    assert not api.seen


def test_other_paths_on_the_same_host_are_not_limited(api, call):
    assert call(api.url + "/metrics-other", method="POST")["status"] == 200


def test_read_only_blocks_writes_everywhere(api, call):
    with pytest.raises(RequestError, match="not permitted"):
        call(api.url, method="DELETE", config={"defaults": {"read_only": True}})


# -- addresses ----------------------------------------------------------------


@pytest.mark.parametrize("host", [
    "169.254.169.254", "169.254.169.254.", "[::ffff:169.254.169.254]", "2852039166", "0xa9fea9fe",
])
def test_metadata_address_is_blocked_in_every_spelling(call, host):
    with pytest.raises(RequestError, match="metadata"):
        call(f"http://{host}/latest/meta-data/", timeout=1)


def test_redirect_to_metadata_is_blocked(api, call):
    api.routes["/go"] = (302, {"location": "http://169.254.169.254/latest/"}, "")
    with pytest.raises(RequestError, match="metadata"):
        call(api.url + "/go", timeout=1)


def test_redirect_to_a_denied_host_is_blocked(api, other, call):
    api.routes["/go"] = (302, {"location": other.url.replace("127.0.0.1", "LOCALHOST")}, "")
    with pytest.raises(RequestError, match="deny_hosts"):
        call(api.url + "/go", config={"security": {"deny_hosts": ["localhost"]}})
    assert not other.seen


def test_name_that_resolves_to_a_blocked_address(call):
    with pytest.raises(RequestError, match="loopback"):
        call("http://localhost:1/", config={"security": {"allow_loopback": False}})


# -- plain behaviour ----------------------------------------------------------


def test_params_are_added_to_the_url(api, call):
    call(api.url + "/q?a=1", params={"b": "2"})
    assert api.seen[0][1] == "/q?a=1&b=2"


def test_post_then_303_becomes_get(api, call):
    api.routes["/form"] = (303, {"location": "/done"}, "")
    call(api.url + "/form", method="POST", json_body={"a": 1})
    assert [s[0] for s in api.seen] == ["POST", "GET"]
    assert api.seen[0][3] == '{"a": 1}' and api.seen[1][3] == ""


def test_307_repeats_the_body(api, call):
    api.routes["/a"] = (307, {"location": "/b"}, "")
    call(api.url + "/a", method="POST", body="hello")
    assert api.seen[1][0] == "POST" and api.seen[1][3] == "hello"


def test_redirect_loop_ends(api, call):
    api.routes["/loop"] = (302, {"location": "/loop"}, "")
    with pytest.raises(RequestError, match="too many redirects"):
        call(api.url + "/loop")


def test_follow_redirects_can_be_off(api, call):
    api.routes["/go"] = (302, {"location": "/next"}, "")
    result = call(api.url + "/go", config={"defaults": {"follow_redirects": False}})
    assert result["status"] == 302 and result["headers"]["location"] == "/next"


def test_large_download_is_stopped(api, call, monkeypatch):
    monkeypatch.setattr("subwire.client._MAX_DOWNLOAD_BYTES", 1000, raising=False)
    api.routes["/big"] = (200, {}, "x" * 50_000)
    result = call(api.url + "/big")
    assert result["truncated"] and len(result["body"]) == 1000
