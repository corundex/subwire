import json

import pytest

from subwire.shape import ShapeError, dumps, fit, select, table


def expand(value):
    """Undo table(): proves that nothing was lost."""
    if isinstance(value, dict) and "columns" in value and "rows" in value:
        rows = []
        for cells in value["rows"]:
            row = {}
            for name, cell in [*value.get("same", {}).items(), *zip(value["columns"], cells)]:
                *parents, last = name.split(".")
                at = row
                for p in parents:
                    at = at.setdefault(p, {})
                at[last] = expand(cell)
            rows.append(row)
        return rows
    if isinstance(value, dict):
        return {k: expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand(v) for v in value]
    return value


PROMETHEUS = {"status": "success", "data": {"result": [
    {"metric": {"__name__": "up", "job": "node", "instance": f"n{i}:9100"}, "value": [1.5, str(i % 2)]} for i in range(30)
]}}


@pytest.mark.parametrize("data", [
    PROMETHEUS,
    [{"a": 1, "b": {"c": None, "d": [1, 2]}}, {"a": 1, "b": {"c": 2, "d": []}}, {"a": 1, "b": {"c": 3, "d": [{"x": 1}] * 4}}],
    [{"a": i, "owner": None if i else {"id": 1}} for i in range(5)],
    [{"a": True}, {"a": 1}, {"a": 1.0}],
    {"plain": [1, 2, 3], "mixed": [1, {"a": 2}, None], "empty": [{}, {}, {}], "none": []},
    [{"a": {"x.y": 1}}, {"a": {"x.y": 2}}, {"a": {"x.y": 3}}],
])
def test_table_loses_nothing(data):
    packed = table(data)
    if "x.y" not in dumps(data):  # expand() cannot tell such keys apart, table() leaves them alone
        assert dumps(expand(packed)) == dumps(data) or expand(packed) == data
    else:
        assert packed["rows"][0] == [{"x.y": 1}]


def test_table_keeps_types_apart():
    assert "same" not in table([{"a": True}, {"a": 1}, {"a": 1.0}])


def test_repeated_values_are_written_once():
    packed = table(PROMETHEUS)["data"]["result"]
    assert packed["same"] == {"metric.__name__": "up", "metric.job": "node"}
    assert packed["columns"] == ["metric.instance", "value"]


def test_select():
    assert select(PROMETHEUS, "data.result[?value[1]=='0'].metric.instance | length(@)") == 15


def test_select_that_matches_nothing_explains_the_data():
    with pytest.raises(ShapeError, match="keys status, data"):
        select(PROMETHEUS, "items")
    with pytest.raises(ShapeError, match="not valid"):
        select(PROMETHEUS, "a[")


def test_false_and_empty_are_real_results():
    assert select({"a": False, "b": []}, "a") is False
    assert select({"a": False, "b": []}, "b") == []


def test_small_data_is_untouched():
    assert fit({"a": [1, 2]}, 1000) == ({"a": [1, 2]}, None)


@pytest.mark.parametrize("data", [
    {"items": [{"id": i, "text": "word " * 30, "n": {"k": i}} for i in range(2000)]},
    {f"key{i}": "x" * 100 for i in range(3000)},
    {"log": "line\n" * 50_000},
    ["ü" * 500] * 500,
])
def test_large_data_fits_and_says_what_is_missing(data):
    body, note = fit(data, 5000)
    assert len(dumps(body).encode()) <= 5000
    assert "too large" in note and " of " in note or "cut to" in note
    json.loads(dumps(body))
