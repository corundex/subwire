"""The whole server, as a client sees it: over HTTP with tokens, and over stdio."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
import yaml
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

ADMIN, VIEWER = "admin-token-0123456789", "viewer-token-0123456789"


@pytest.fixture
def start(tmp_path):
    procs = []

    def run(config):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        path = tmp_path / "config.yaml"
        path.write_text(yaml.safe_dump(config))
        log = open(tmp_path / "log", "w")
        env = {**os.environ, "ADMIN": ADMIN, "VIEWER": VIEWER}
        procs.append(subprocess.Popen([sys.executable, "-m", "subwire", "--http", "--port", str(port), "-c", str(path)], env=env, stderr=log, stdout=log))
        url = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                assert urllib.request.urlopen(url + "/healthz").read() == b"ok\n"
                return url
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.05)
        raise AssertionError((tmp_path / "log").read_text())

    yield run
    for p in procs:
        p.terminate()
        p.wait(5)


def ask(url, token, *calls):
    """Open a session, run the calls, return [tools, answers...]."""

    async def go():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with streamablehttp_client(url + "/mcp", headers=headers) as (r, w, _), ClientSession(r, w) as s:
            await s.initialize()
            out = [{t.name for t in (await s.list_tools()).tools}]
            for name, args in calls:
                out.append(json.loads((await s.call_tool(name, args)).content[0].text))
            return out

    return asyncio.run(go())


def config(api, **extra):
    return {"targets": {"a": {"base_url": api.url, "description": "service A"}, "b": {"base_url": api.url + "/b", "allowed_methods": ["GET"]}}, **extra}


CLIENTS = {"admin": {"token_env": "ADMIN"}, "viewer": {"token_env": "VIEWER", "targets": ["b"], "read_only": True}}


def test_open_server(api, start, tmp_path):
    audit = tmp_path / "audit.log"
    url = start(config(api, defaults={"audit_log": str(audit)}))
    tools, targets, got = ask(url, None, ("list_targets", {}), ("http_request", {"url": "/x?token=1", "target": "a"}))
    assert tools == {"http_request", "list_targets"}  # no macros, so no run_macro
    assert targets["targets"]["a"] == "service A" and targets["targets"]["b"].endswith("[GET only]")
    assert got["status"] == 200
    assert 'result="200",target="a"' in urllib.request.urlopen(url + "/metrics").read().decode()
    entry = json.loads(audit.read_text())
    assert entry["url"] == "/x" and entry["target"] == "a" and entry["result"] == "200"


def test_clients(api, start):
    url = start(config(api, clients=CLIENTS, macros={"m": {"steps": [{"url": "/", "target": "a"}]}}))
    for bad in (None, "wrong-token", ADMIN[:-1]):
        request = urllib.request.Request(url + "/mcp", data=b"{}", headers={"Authorization": f"Bearer {bad}"} if bad else {})
        with pytest.raises(urllib.error.HTTPError, match="401"):
            urllib.request.urlopen(request)

    tools, targets, a, b, post, free = ask(
        url, VIEWER,
        ("list_targets", {}),
        ("http_request", {"url": "/", "target": "a"}),
        ("http_request", {"url": "/", "target": "b"}),
        ("http_request", {"url": "/", "target": "b", "method": "POST"}),
        ("http_request", {"url": api.url}),
    )
    assert set(targets["targets"]) == {"b"} and targets["other_urls"] == "not allowed"
    assert "may only use" in a["error"] and b["status"] == 200
    assert "read-only" in post["error"] and "may only use" in free["error"]

    tools, a, free, macro = ask(
        url, ADMIN, ("http_request", {"url": "/", "target": "a", "method": "POST"}), ("http_request", {"url": api.url}), ("run_macro", {"name": "m"}),
    )
    assert a["status"] == free["status"] == 200 and macro["done"] == ["1"] and "run_macro" in tools


def test_unknown_host_names_are_refused(api, start):
    url = start(config(api))
    request = urllib.request.Request(url + "/mcp", data=b"{}", headers={"Host": "evil.example", "Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError, match="421"):
        urllib.request.urlopen(request)


def test_a_client_without_a_token_stops_the_start(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({"clients": {"x": {"token_env": "NOT_SET_ANYWHERE"}}}))
    done = subprocess.run([sys.executable, "-m", "subwire", "-c", str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert done.returncode == 1 and "at least 16 characters" in done.stderr


def test_stdio(api, tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(config(api)))

    async def go():
        params = StdioServerParameters(command=sys.executable, args=["-m", "subwire", "-c", str(path)], env=dict(os.environ))
        async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            return json.loads((await s.call_tool("http_request", {"url": "/", "target": "a", "select": "method"})).content[0].text)

    assert asyncio.run(go())["body"] == "GET"
