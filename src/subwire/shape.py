"""Make a response small before it reaches the model.

Everything the model reads costs tokens, and API responses are mostly repetition:
the same key names in every row, the same label in every series. Three steps:

  select  keep only what a JMESPath expression picks (asked for by the model)
  table   write a list of similar objects as columns + rows (loses nothing)
  cut     when it is still too large, shorten long lists and say what was left out
"""

from __future__ import annotations

import json
from typing import Any

import jmespath
from jmespath.exceptions import JMESPathError

_MIN_ROWS = 3
# (list items, text characters) to keep, tried in order until the result fits.
_LIMITS = [(500, 4000), (200, 2000), (100, 1000), (50, 500), (20, 300), (10, 200), (5, 100), (2, 50)]


class ShapeError(ValueError):
    """The select expression cannot be used on this response."""


def dumps(value: Any) -> str:
    """Compact JSON. Non-English text stays readable, escapes cost extra tokens."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def outline(value: Any) -> str:
    """A short description of the data, to help write a select expression."""
    if isinstance(value, dict):
        keys = list(value)
        more = f" and {len(keys) - 20} more" if len(keys) > 20 else ""
        return f"object with keys {', '.join(map(str, keys[:20]))}{more}"
    if isinstance(value, list):
        return f"list of {len(value)}" + (f", each: {outline(value[0])}" if value else "")
    return type(value).__name__


def select(data: Any, expression: str) -> Any:
    try:
        found = jmespath.search(expression, data)
    except (JMESPathError, ValueError) as exc:
        raise ShapeError(f"select {expression!r} is not valid JMESPath: {exc}") from exc
    if found is None:
        raise ShapeError(f"select {expression!r} matched nothing. The response is: {outline(data)}")
    return found


def table(value: Any) -> Any:
    """Write lists of objects with the same keys as {"same", "columns", "rows"}.

    "same" holds the fields that are equal in all rows. Nested objects become
    dotted columns ("metric.job"). Anything irregular is left as it is.
    """
    if isinstance(value, dict):
        return {k: table(v) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    if len(value) >= _MIN_ROWS and _uniform(value):
        columns = _columns(value)
        same = {name: table(cells[0]) for name, cells in columns.items() if all(c == cells[0] and type(c) is type(cells[0]) for c in cells)}
        names = [name for name in columns if name not in same]
        result: dict[str, Any] = {"same": same} if same else {}
        result["columns"] = names
        result["rows"] = [[table(columns[n][i]) for n in names] for i in range(len(value))]
        return result
    return [table(v) for v in value]


def _uniform(rows: list[Any]) -> bool:
    first = rows[0]
    return isinstance(first, dict) and bool(first) and all(isinstance(r, dict) and r.keys() == first.keys() for r in rows)


def _columns(rows: list[dict]) -> dict[str, list[Any]]:
    columns: dict[str, list[Any]] = {}
    for key in rows[0]:
        cells = [row[key] for row in rows]
        if _uniform(cells) and "." not in key and not any("." in k for k in cells[0]):
            for name, nested in _columns(cells).items():
                columns[f"{key}.{name}"] = nested
        else:
            columns[key] = cells
    return columns


def _shorten(value: Any, items: int, chars: int, path: str, cuts: list[str]) -> Any:
    if isinstance(value, dict):
        if len(value) > items:
            cuts.append(f"{path or 'body'}: {items} of {len(value)} keys")
        return {k: _shorten(v, items, chars, f"{path}.{k}" if path else str(k), cuts) for k, v in list(value.items())[:items]}
    if isinstance(value, list):
        if len(value) > items:
            cuts.append(f"{path or 'body'}: {items} of {len(value)} items")
        return [_shorten(v, items, chars, path + "[]", cuts) for v in value[:items]]
    if isinstance(value, str) and len(value) > chars:
        cuts.append(f"{path or 'body'}: long text cut to {chars} characters")
        return value[:chars] + "…"
    return value


def fit(data: Any, max_bytes: int, tables: bool = True) -> tuple[Any, str | None]:
    """Return (body, note). The note says what was left out, or is None."""

    def size(value: Any) -> int:
        return len(dumps(value).encode())

    def pack(value: Any) -> Any:
        if not tables:
            return value
        packed = table(value)
        return packed if size(packed) < size(value) else value

    full_size = size(data)
    # Packing rarely wins more than a factor of 8: skip the work when hopeless.
    if full_size <= max_bytes * 8:
        packed = pack(data)
        if size(packed) <= max_bytes:
            return packed, None

    for items, chars in _LIMITS:
        cuts: list[str] = []
        packed = pack(_shorten(data, items, chars, "", cuts))
        if size(packed) <= max_bytes:
            unique = list(dict.fromkeys(cuts))
            shown = "; ".join(unique[:5]) + (f"; and {len(unique) - 5} more cuts" if len(unique) > 5 else "")
            return packed, f"{full_size} bytes was too large. Shown: {shown}. Use select to get exactly what you need."
    return outline(data), f"{full_size} bytes was too large to show. Use select to get exactly what you need."
