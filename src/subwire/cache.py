"""A small in-memory cache for GET responses, off unless a target sets `cache_ttl`.

It keeps the full response, so asking the same endpoint for different fields
(another `select`) does not call the service again.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from typing import Any, Hashable

_MAX_ENTRIES = 200
_MAX_TEXT = 2_000_000  # larger responses are not cached


class Cache:
    def __init__(self) -> None:
        self._items: OrderedDict[Hashable, tuple[float, str | None, Any]] = OrderedDict()

    def get(self, key: Hashable) -> Any | None:
        entry = self._items.get(key)
        if entry is None:
            return None
        if entry[0] < time.monotonic():
            del self._items[key]
            return None
        self._items.move_to_end(key)
        return entry[2]

    def put(self, key: Hashable, target: str | None, value: Any, ttl: float) -> None:
        if len(value.text) > _MAX_TEXT:
            return
        self._items[key] = (time.monotonic() + ttl, target, value)
        self._items.move_to_end(key)
        while len(self._items) > _MAX_ENTRIES:
            self._items.popitem(last=False)

    def forget(self, target: str | None) -> None:
        """Drop everything from a target, because something was changed there."""
        for key in [k for k, v in self._items.items() if v[1] == target]:
            del self._items[key]
