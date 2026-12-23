"""Counters for Prometheus (`GET /metrics` in HTTP mode), without a client library."""

from __future__ import annotations

from collections import defaultdict

from . import __version__

_HELP = {
    "subwire_requests_total": "Requests by result: HTTP status, 'blocked' or 'error'.",
    "subwire_request_seconds_total": "Time spent waiting for services.",
    "subwire_cache_hits_total": "Requests answered from the cache.",
    "subwire_received_bytes_total": "Response bytes received from services.",
    "subwire_sent_bytes_total": "Bytes sent to the model.",
    "subwire_tokens_saved_total": "Estimated tokens saved compared with the raw response (4 bytes = 1 token).",
}


class Metrics:
    def __init__(self) -> None:
        self._values: dict[str, dict[tuple[tuple[str, str], ...], float]] = {n: defaultdict(float) for n in _HELP}

    def add(self, name: str, value: float = 1, **labels: str) -> None:
        self._values[name][tuple(sorted(labels.items()))] += value

    def total(self, name: str) -> float:
        return sum(self._values[name].values())

    def sizes(self, target: str, received: int, sent: int) -> None:
        self.add("subwire_received_bytes_total", received, target=target)
        self.add("subwire_sent_bytes_total", sent, target=target)
        self.add("subwire_tokens_saved_total", max(0, received - sent) // 4, target=target)

    def summary(self) -> dict[str, int]:
        return {
            "requests": int(self.total("subwire_requests_total")),
            "tokens_saved": int(self.total("subwire_tokens_saved_total")),
        }

    def render(self) -> str:
        def quote(value: str) -> str:
            return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

        lines = ["# TYPE subwire_info gauge", f'subwire_info{{version="{__version__}"}} 1']
        for name, series in self._values.items():
            lines += [f"# HELP {name} {_HELP[name]}", f"# TYPE {name} counter"]
            for labels, value in sorted(series.items()):
                text = ",".join(f'{k}="{quote(v)}"' for k, v in labels)
                lines.append(f"{name}{{{text}}} {value:.10g}")
        return "\n".join(lines) + "\n"
