"""Macros: several requests that run as one tool call, written in the config.

    macros:
      purge_site:
        description: Clear the Cloudflare cache of a site
        inputs: { zone: "domain, e.g. example.com" }
        steps:
          - { name: zone, target: cloudflare, url: /zones, params: { name: "${zone}" }, select: "result[0].id" }
          - { target: cloudflare, method: POST, url: "/zones/${steps.zone}/purge_cache", json_body: { purge_everything: true } }

Values are filled in with ${input} or ${steps.<name>.<JMESPath>}. The model sees
only the final answer, not what the steps in between returned. The first step
that fails ends the macro, so later steps never run on missing data. A step with
`optional: true` is reported under "failed" instead, and the macro goes on.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import jmespath

from .config import ClientConfig, Macro
from .shape import ShapeError, dumps, fit, select as pick

if TYPE_CHECKING:
    from .client import HttpClient

_FIELD = re.compile(r"\$\{([^}]+)\}")


class MacroError(ValueError):
    """Wrong inputs, or a value that a step needs is missing."""


def _value(expression: str, data: dict[str, Any]) -> Any:
    found = jmespath.search(expression.strip(), data)
    if found is None:
        raise MacroError(f"${{{expression}}} has no value")
    return found


def fill(template: Any, data: dict[str, Any], in_url: bool = False) -> Any:
    """Fill ${...} in a template. A lone "${x}" keeps its type (list, number, ...)."""
    if isinstance(template, dict):
        return {k: fill(v, data) for k, v in template.items()}
    if isinstance(template, list):
        return [fill(v, data) for v in template]
    if not isinstance(template, str):
        return template
    if not in_url and (whole := _FIELD.fullmatch(template)):
        return _value(whole[1], data)

    def text(match: re.Match[str]) -> str:
        value = _value(match[1], data)
        value = value if isinstance(value, str) else dumps(value)
        if not in_url:
            return value
        if value in {".", ".."}:  # not changed by quote(), but would change the path
            raise MacroError(f"${{{match[1]}}} cannot be {value!r}")
        return quote(value, safe="")  # an input must not be able to change the path

    return _FIELD.sub(text, template)


def _inputs(macro: Macro, given: dict[str, Any]) -> dict[str, Any]:
    if unknown := given.keys() - macro.inputs.keys():
        raise MacroError(f"unknown input {', '.join(sorted(unknown))}; expected: {', '.join(macro.inputs) or 'none'}")
    if missing := [n for n in macro.inputs if n not in given and n not in macro.defaults]:
        raise MacroError(f"missing input: {', '.join(f'{n} ({macro.inputs[n]})' for n in missing)}")
    return {**macro.defaults, **given}


async def run(client: "HttpClient", macro: Macro, given: dict[str, Any], caller: ClientConfig | None) -> dict[str, Any]:
    from .client import RequestError

    # A macro listed for a client is a permission of its own: it may use targets
    # that the client cannot call directly. Otherwise the client's limits apply.
    if caller and caller.macros is not None:
        if macro.name not in caller.macros:
            raise RequestError(f"blocked by security policy: client {caller.name!r} may not run {macro.name!r}")
        limits = None
    else:
        limits = caller

    received = 0
    done: dict[str, Any] = {}
    failed: dict[str, str] = {}  # optional steps only; later steps find no value for them
    name = ""
    try:
        data = {**_inputs(macro, given), "steps": done}
        for number, step in enumerate(macro.steps, 1):
            name = step.name or str(number)
            try:
                got, cached = await client.call(
                    target=step.target,
                    url=fill(step.url, data, in_url=True),
                    method=step.method,
                    headers=fill(step.headers, data) or None,
                    params=fill(step.params, data) or None,
                    json_body=fill(step.json_body, data),
                    caller=limits,
                    as_client=caller.name if caller else None,
                    macro=macro.name,
                )
                received += 0 if cached else got.size
                body, is_json = client.parse(got)
                if not 200 <= got.status < 300:
                    if step.optional:
                        failed[name] = f"answered {got.status}"
                        continue
                    return {"error": f"step {name} answered {got.status}", "done": list(done), "body": fit(body, 2000)[0] if is_json else got.text[:2000]}
                done[name] = pick(body, step.select) if step.select else body
            except (MacroError, ShapeError, RequestError) as exc:
                if not step.optional:
                    raise
                failed[name] = str(exc)
    except (MacroError, ShapeError, RequestError) as exc:
        return {"error": f"step {name}: {exc}" if name else str(exc), "done": list(done)}

    body = done if macro.returns == "all" else done.get(name)
    body, note = fit(body, client.cfg.defaults.max_response_bytes, client.cfg.defaults.tables)
    result = {"done": list(done), **({"failed": failed} if failed else {}), **({"truncated": note} if note else {}), "body": body}
    client.metrics.sizes(f"macro:{macro.name}", received, len(dumps(result).encode()))
    return result
