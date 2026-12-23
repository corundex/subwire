"""Compare what a model receives from subwire v1.0.0 and from this checkout.

    pip install -e ".[bench]" && python benchmarks/run.py

Real answers of public APIs are downloaded once (benchmarks/data, not in git) and
served from this machine, so both versions get exactly the same bytes. Tokens are
counted with tiktoken (o200k_base). Other models count a little differently, the
ratio stays about the same.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).resolve().parent / "data"
BASELINE = "v1.0.0"

# question, address, select for the new version, texts that answer the question
TASKS = [
    ("Prometheus: which targets are up?", "https://prometheus.demo.prometheus.io/api/v1/query?query=up",
     "data.result[].[metric.job, metric.instance, value[1]]"),
    ("Prometheus: free disk space", "https://prometheus.demo.prometheus.io/api/v1/query?query=node_filesystem_avail_bytes",
     "data.result[].[metric.instance, metric.mountpoint, value[1]]"),
    ("GitHub: latest 10 issues", "https://api.github.com/repos/modelcontextprotocol/python-sdk/issues?per_page=10",
     "[].{n:number,title:title,by:user.login,state:state}"),
    ("GitHub: repositories of a user", "https://api.github.com/users/encode/repos?per_page=30",
     "[].{name:name,stars:stargazers_count,pushed:pushed_at}"),
    ("GitHub: latest 10 releases", "https://api.github.com/repos/encode/httpx/releases?per_page=10",
     "[].{tag:tag_name,date:published_at}"),
    ("PyPI: newest version of a package", "https://pypi.org/pypi/jmespath/json", "info.version"),
    ("Weather: forecast for tomorrow", "https://api.open-meteo.com/v1/forecast?latitude=52.5&longitude=13.4&hourly=temperature_2m,precipitation,wind_speed_10m&forecast_days=3",
     "hourly.{time:time[24:48],temp:temperature_2m[24:48],rain:precipitation[24:48]}"),
]


MACRO = (2, 4, 5)  # tasks that the macro does in one call


def download() -> list[str]:
    DATA.mkdir(exist_ok=True)
    names = []
    for number, (_, url, _) in enumerate(TASKS):
        file = DATA / f"{number}.json"
        if not file.exists():
            reply = httpx.get(url, headers={"User-Agent": "subwire-benchmark"}, timeout=30, follow_redirects=True)
            file.write_bytes(reply.raise_for_status().content)
        names.append(f"/{number}.json")
    return names


def serve() -> str:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            data = (DATA / self.path.strip("/")).read_bytes()
            self.send_response(200)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


async def worker() -> None:
    """Runs in a process of its own, with one version of subwire on the path."""
    from subwire.config import Config
    from subwire.server import build_app

    job = json.load(sys.stdin)
    app, _ = build_app(Config.from_dict(job["config"]))
    answers = []
    for name, args in job["calls"]:
        reply = await app.call_tool(name, args)
        content = reply[0] if isinstance(reply, tuple) else reply
        answers.append(content[0].text)
    tools = [{"name": t.name, "description": t.description, "input_schema": t.inputSchema} for t in await app.list_tools()]
    json.dump({"answers": answers, "overhead": json.dumps(tools) + (app.instructions or "")}, sys.stdout)


def ask(source: Path, config: dict, calls: list) -> dict:
    done = subprocess.run(
        [sys.executable, __file__, "--worker"], input=json.dumps({"config": config, "calls": calls}),
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(source)},
    )
    if done.returncode:
        raise SystemExit(done.stderr)
    return json.loads(done.stdout)


def main() -> None:
    import tiktoken

    count = lambda text: len(tiktoken.get_encoding("o200k_base").encode(text, disallowed_special=()))
    names, base = download(), serve()
    # The limit of v1.0.0 for both. All answers fit, so nothing is won by leaving data out.
    config = {"targets": {"api": {"base_url": base}}, "defaults": {"max_response_bytes": 100_000}}
    macro = {"description": "Issues, releases and version of a package", "returns": "all", "steps": [
        {"name": TASKS[i][0].split(":")[0] + str(i), "target": "api", "url": names[i], "select": TASKS[i][2]} for i in MACRO
    ]}
    plain = [("http_request", {"target": "api", "url": n}) for n in names]
    picked = [("http_request", {"target": "api", "url": n, "select": t[2]}) for n, t in zip(names, TASKS)]

    with tempfile.TemporaryDirectory() as old:
        archive = subprocess.run(["git", "archive", BASELINE, "src"], cwd=ROOT, capture_output=True, check=True).stdout
        tarfile.open(fileobj=io.BytesIO(archive)).extractall(old)
        before = ask(Path(old) / "src", config, plain)
    after = ask(ROOT / "src", config, plain + picked)
    one_call = ("run_macro", {"name": "report"})
    with_macro = ask(ROOT / "src", {**config, "macros": {"report": macro}}, [one_call])
    for text in before["answers"] + after["answers"] + with_macro["answers"]:
        if '"truncated": true' in text or '"truncated":' in text and '"truncated": false' not in text or '"error"' in text[:20] or "select_error" in text[:200]:
            raise SystemExit(f"not a fair comparison, an answer is incomplete: {text[:300]}")

    rows = []
    for i, (question, _, _) in enumerate(TASKS):
        rows.append((question, count(before["answers"][i]), count(after["answers"][i]), count(after["answers"][i + len(TASKS)])))
    saved = lambda old, new: f"{new:,} (-{100 * (old - new) // old}%)"  # rounded down
    print(f"| Task | {BASELINE} | now | now, with `select` |\n|---|---:|---:|---:|")
    for q, a, b, c in rows:
        print(f"| {q} | {a:,} | {saved(a, b)} | {saved(a, c)} |")
    a, b, c = (sum(r[k] for r in rows) for k in (1, 2, 3))
    print(f"| **All tasks** | **{a:,}** | **{saved(a, b)}** | **{saved(a, c)}** |")
    average = lambda k: sum(100 * (r[1] - r[k]) / r[1] for r in rows) / len(rows)
    print(f"\nAverage per task: -{int(average(2))}%, with select -{int(average(3))}%")
    a, b = count(before["overhead"]), count(after["overhead"])
    print(f"Tool descriptions, loaded in every session: {a} -> {saved(a, b)}")
    a = sum(count(before["answers"][i]) + count(json.dumps(plain[i])) for i in MACRO)
    b = count(with_macro["answers"][0]) + count(json.dumps(one_call))
    print(f"Macro, {len(MACRO)} requests in 1 call: {a:,} -> {saved(a, b)}")


if __name__ == "__main__":
    asyncio.run(worker()) if "--worker" in sys.argv else main()
