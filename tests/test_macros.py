import asyncio
import json

import pytest

from subwire.client import HttpClient, RequestError
from subwire.config import Config, ConfigError
from subwire.macros import MacroError, fill, run

PURGE = {
    "description": "Clear the cache of a site",
    "inputs": {"zone": "domain"},
    "steps": [
        {"name": "zone", "target": "cf", "url": "/zones", "params": {"name": "${zone}"}, "select": "result[0].id"},
        {"target": "cf", "method": "POST", "url": "/zones/${steps.zone}/purge", "json_body": {"all": True}, "select": "success"},
    ],
}


@pytest.fixture
def go(api, monkeypatch):
    monkeypatch.setenv("LIMITED", "limited-client-token")

    def start(name, inputs=None, *, macros=None, client=None, target=None):
        cfg = Config.from_dict({
            "targets": {"cf": {"base_url": api.url, **(target or {})}, "x": {"base_url": api.url}},
            "macros": {"purge": PURGE, **(macros or {})},
            "clients": {"limited": {"token_env": "LIMITED", **client}} if client is not None else {},
        })
        http = HttpClient(cfg)
        return asyncio.run(run(http, cfg.macros[name], inputs or {}, cfg.clients.get("limited")))

    return start


def test_steps_use_earlier_results(api, go):
    api.routes["/zones"] = (200, {}, {"result": [{"id": "abc123"}]})
    api.routes["/zones/abc123/purge"] = (200, {}, {"success": True})
    assert go("purge", {"zone": "example.com"}) == {"done": ["zone", "2"], "body": True}
    assert api.seen[0][1] == "/zones?name=example.com"
    assert api.seen[1][0] == "POST" and json.loads(api.seen[1][3]) == {"all": True}


def test_missing_data_stops_before_the_next_step(api, go):
    api.routes["/zones"] = (200, {}, {"result": []})
    result = go("purge", {"zone": "unknown.com"})
    assert "matched nothing" in result["error"] and len(api.seen) == 1


def test_error_answer_stops_the_macro(api, go):
    api.routes["/zones"] = (403, {}, {"message": "bad token"})
    result = go("purge", {"zone": "example.com"})
    assert result["error"] == "step zone answered 403" and result["body"] == {"message": "bad token"}
    assert len(api.seen) == 1


@pytest.mark.parametrize("inputs,text", [({}, "missing input: zone"), ({"zone": "a", "b": 1}, "unknown input b")])
def test_wrong_inputs(api, go, inputs, text):
    assert text in go("purge", inputs)["error"] and not api.seen


def test_an_input_cannot_change_the_path(api, go):
    macros = {"get": {"inputs": {"id": ""}, "steps": [{"target": "cf", "url": "/items/${id}/info"}]}}
    go("get", {"id": "../../admin?x=1#"}, macros=macros)
    assert api.seen[0][1] == "/items/..%2F..%2Fadmin%3Fx%3D1%23/info"
    assert "cannot be" in go("get", {"id": ".."}, macros=macros)["error"]


def test_return_all_and_defaults(api, go):
    macros = {"both": {"inputs": {"a": ""}, "defaults": {"a": 5}, "returns": "all", "steps": [
        {"name": "one", "target": "cf", "url": "/one", "select": "path"},
        {"name": "two", "target": "x", "url": "/two", "params": {"a": "${a}"}, "select": "path"},
    ]}}
    assert go("both", macros=macros)["body"] == {"one": "/one", "two": "/two?a=5"}


def test_fill_keeps_types():
    assert fill({"files": "${list}", "text": "n=${n}"}, {"list": ["a"], "n": 3}) == {"files": ["a"], "text": "n=3"}
    with pytest.raises(MacroError):
        fill("${nope}", {})


def test_a_target_limit_also_applies_inside_a_macro(api, go):
    api.routes["/zones"] = (200, {}, {"result": [{"id": "abc"}]})
    assert "POST not permitted" in go("purge", {"zone": "a"}, target={"allowed_methods": ["GET"]})["error"]


def test_listed_macro_is_a_permission_of_its_own(api, go):
    api.routes["/zones"] = (200, {}, {"result": [{"id": "abc"}]})
    api.routes["/zones/abc/purge"] = (200, {}, {"success": True})
    result = go("purge", {"zone": "a"}, client={"targets": ["x"], "read_only": True, "macros": ["purge"]})
    assert result["done"] == ["zone", "2"]


def test_unlisted_macro_is_refused(api, go):
    with pytest.raises(RequestError, match="may not run"):
        go("purge", {"zone": "a"}, client={"macros": []})
    assert not api.seen


def test_without_a_list_the_client_limits_apply(api, go):
    assert "may only use" in go("purge", {"zone": "a"}, client={"targets": ["x"]})["error"]
    assert not api.seen


@pytest.mark.parametrize("macro,text", [
    ({}, "needs a list of steps"),
    ({"steps": [{"target": "cf"}]}, "needs a url"),
    ({"steps": [{"url": "/", "target": "nope"}]}, "unknown target"),
    ({"steps": [{"url": "/", "metod": "GET"}]}, "unknown step setting"),
])
def test_mistakes_in_the_config_are_found_at_start(macro, text):
    with pytest.raises(ConfigError, match=text):
        Config.from_dict({"targets": {"cf": {}}, "macros": {"m": macro}})


def test_an_optional_step_may_fail(api, go):
    api.routes["/down"] = (503, {}, "no")
    api.routes["/up"] = (200, {}, {"n": 1})
    steps = [
        {"name": "down", "target": "cf", "url": "/down", "optional": True},
        {"name": "empty", "target": "cf", "url": "/up", "select": "nope", "optional": True},
        {"name": "up", "target": "cf", "url": "/up", "select": "n"},
    ]
    result = go("m", macros={"m": {"steps": steps, "returns": "all"}})
    assert result["body"] == {"up": 1} and result["failed"]["down"] == "answered 503" and "empty" in result["failed"]
    # a later step that needs the missing value still ends the macro
    steps.append({"target": "cf", "url": "/x/${steps.down}"})
    assert "no value" in go("m", macros={"m": {"steps": steps}})["error"]
