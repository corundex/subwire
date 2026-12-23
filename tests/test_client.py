import asyncio
import json

import pytest

from subwire.client import HttpClient, RequestError
from subwire.config import Config
from subwire.metrics import Metrics


@pytest.fixture
def client(api):
    cfg = {"targets": {"api": {"base_url": api.url, "cache_ttl": 60}, "live": {"base_url": api.url}}}
    c = HttpClient(Config.from_dict(cfg))
    c.ask = lambda url, **kw: asyncio.run(c.request(url=url, **kw))
    return c


def test_default_answer_is_minimal(api, client):
    api.routes["/a"] = (200, {}, {"x": 1})
    assert set(client.ask("/a", target="live")) == {"status", "ms", "body"}


def test_verbose_answer_has_headers(client):
    result = client.ask("/a", target="live", verbose=True)
    assert result["request"]["method"] == "GET" and "content-type" in result["headers"]


def test_select(api, client):
    api.routes["/a"] = (200, {}, {"items": [{"n": 1, "junk": "x"}, {"n": 2, "junk": "y"}]})
    assert client.ask("/a", target="live", select="items[].n")["body"] == [1, 2]


def test_failed_select_after_a_post_still_reports_the_status(api, client):
    result = client.ask("/a", target="live", method="POST", select="nothing.here")
    assert result["status"] == 200 and "matched nothing" in result["select_error"]


def test_select_on_text(api, client):
    api.routes["/t"] = (200, {"content-type": "text/plain"}, "hello")
    result = client.ask("/t", target="live", select="a")
    assert "needs a JSON" in result["select_error"] and result["body"] == "hello"


def test_error_answer_is_shown_whole(api, client):
    api.routes["/e"] = (404, {}, {"message": "no such thing"})
    assert client.ask("/e", target="live", select="items")["body"] == {"message": "no such thing"}


def test_json_without_a_json_content_type(api, client):
    api.routes["/j"] = (200, {"content-type": "text/plain"}, '{"a": 1}')
    assert client.ask("/j", target="live")["body"] == {"a": 1}


def test_binary_is_described(api, client):
    api.routes["/b"] = (200, {"content-type": "image/png"}, b"\x89PNG\0\0" + b"\xff" * 1000)
    assert client.ask("/b", target="live")["body"] == "<binary, 1006 bytes, image/png>"


def test_long_text_is_cut(api, client):
    api.routes["/t"] = (200, {"content-type": "text/plain"}, "a" * 5000)
    result = client.ask("/t", target="live", max_bytes=100)
    assert len(result["body"]) == 100 and result["truncated"] == "first 100 of 5000 bytes"


# -- cache --------------------------------------------------------------------


def test_cache_answers_other_selects_without_a_new_call(api, client):
    api.routes["/a"] = (200, {}, {"x": 1, "y": 2})
    client.ask("/a", target="api", select="x")
    result = client.ask("/a", target="api", select="y")
    assert result["cached"] and result["body"] == 2 and len(api.seen) == 1


def test_cache_can_be_skipped_and_expires(api, client, monkeypatch):
    client.ask("/a", target="api")
    client.ask("/a", target="api", fresh=True)
    assert len(api.seen) == 2
    monkeypatch.setattr("subwire.cache.time.monotonic", lambda: 1e12)
    client.ask("/a", target="api")
    assert len(api.seen) == 3


@pytest.mark.parametrize("change", [{"params": {"q": "2"}}, {"headers": {"X-A": "2"}}, {"target": "live"}])
def test_different_requests_are_not_mixed_up(api, client, change):
    client.ask("/a", target="api")
    assert "cached" not in client.ask("/a", **{"target": "api", **change})


def test_a_write_clears_the_cache_of_that_target(api, client):
    client.ask("/a", target="api")
    client.ask("/a", target="api", method="POST")
    assert "cached" not in client.ask("/a", target="api")


def test_errors_are_not_cached(api, client):
    api.routes["/a"] = (500, {}, "")
    client.ask("/a", target="api")
    assert "cached" not in client.ask("/a", target="api")


def test_no_cache_by_default(api, client):
    client.ask("/a", target="live")
    client.ask("/a", target="live")
    assert len(api.seen) == 2


# -- metrics ------------------------------------------------------------------


def test_metrics(api, client):
    api.routes["/a"] = (200, {}, {"items": [{"name": "n", "v": i} for i in range(500)]})
    client.ask("/a", target="api", select="length(items)")
    client.ask("/a", target="api")
    with pytest.raises(RequestError):
        client.ask("http://169.254.169.254/")
    text = client.metrics.render()
    assert 'subwire_requests_total{client="none",result="200",target="api"} 1' in text
    assert 'subwire_requests_total{client="none",result="blocked",target="none"} 1' in text
    assert 'subwire_cache_hits_total{target="api"} 1' in text
    assert client.metrics.summary()["tokens_saved"] > 2000


def test_metric_labels_are_escaped():
    m = Metrics()
    m.add("subwire_cache_hits_total", target='a"b\\')
    assert 'target="a\\"b\\\\"' in m.render()


def test_rate_limit(api, monkeypatch):
    client = HttpClient(Config.from_dict({"targets": {"api": {"base_url": api.url, "rate_limit": 2}}}))
    go = lambda: asyncio.run(client.request(url="/", target="api"))
    go(), go()
    with pytest.raises(RequestError, match="2 requests per minute; try again in"):
        go()
    assert len(api.seen) == 2


def test_docker_logs_are_readable(api, client):
    frame = lambda stream, text: bytes([stream, 0, 0, 0]) + len(text).to_bytes(4, "big") + text
    logs = frame(1, b"started\n") + frame(2, b"\x1b[31mbad\x1b[0m thing\n") + frame(1, "gr\u00fcn\n".encode())
    api.routes["/logs"] = (200, {"content-type": "application/vnd.docker.multiplexed-stream"}, logs + frame(1, b"cut off")[:-4])
    assert client.ask("/logs", target="live")["body"] == "started\nbad thing\ngr\u00fcn\ncut"
