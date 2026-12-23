<!-- mcp-name: io.github.corundex/subwire -->
# subwire

A small, configurable **HTTP/REST MCP server** for talking to everything in your
homelab — and beyond. Check a Prometheus metric, poke a container's API, chat
with a local LLM, or call an authenticated external service and pipe the result
somewhere else. One universal `http_request` tool, named per-host profiles,
per-host TLS control, and a security policy built for a network where reaching
internal hosts is the *point*.

**The same answers for a fraction of the tokens:** 91% fewer on average when the
model picks the fields it needs, 38% fewer with no change to your prompts
([how this is measured](#benchmark)).

> MIT licensed. Issues and PRs welcome.

## What each version brings

| Version | What you get | Measured result |
| --- | --- | --- |
| **1.4.0** | **OAuth 2.0:** use APIs whose tokens expire, such as Google; subwire renews them itself. **[Examples](https://github.com/Corundex/subwire/blob/main/docs/examples.md)** for Docker, Home Assistant, Google and more. | A Google login lasts: **1 hour → until you revoke it** |
| **1.3.0** | **Docker logs** are readable ([how to set it up](https://github.com/Corundex/subwire/blob/main/docs/examples.md#docker-containers-and-logs)). **Optional macro steps:** one overview of many machines, also when some are off. | Containers of 10 machines: **10 tool calls → 1** |
| **1.2.0** | **Macros:** several requests in one tool call. **Access rules per client:** a token for each, limited to chosen targets. **Audit log** and rate limits. | Three lookups: **3 tool calls → 1** |
| **1.1.0** | **Smaller answers:** `select` picks fields, lists become compact tables, large answers are shortened with a note instead of cut in the middle. **Cache** and **Prometheus metrics**. | **38% fewer tokens** on average by default, **91% fewer** with `select` |
| **1.0.1** | **Security:** credentials stay with their target, every redirect is checked, method limits cannot be bypassed. New installs work again (`mcp` 2.x broke them). | Security tests failed: **19 of 24 → 0** |
| 1.0.0 | First public release: named targets, TLS per host, SSRF protection. | Baseline |

If you run 1.0.0 with credentials in any target, please update.

### Benchmark

Real answers of public APIs, tokens the model has to read:

| Task | v1.0.0 | now | now, with `select` |
|---|---:|---:|---:|
| Prometheus: which targets are up? | 850 | 304 (-64%) | 157 (-81%) |
| Prometheus: free disk space | 577 | 178 (-69%) | 80 (-86%) |
| GitHub: latest 10 issues | 30,401 | 27,472 (-9%) | 294 (-99%) |
| GitHub: repositories of a user | 26,521 | 13,823 (-47%) | 359 (-98%) |
| GitHub: latest 10 releases | 8,712 | 5,708 (-34%) | 231 (-97%) |
| PyPI: newest version of a package | 18,469 | 15,735 (-14%) | 17 (-99%) |
| Weather: forecast for tomorrow | 2,550 | 1,774 (-30%) | 475 (-81%) |

Nothing is left out in the "now" column, the same data is only written more
compactly. Answers full of long texts (GitHub issues) gain little that way, lists
of numbers gain a lot. Measured in December 2026 with the `o200k_base` tokenizer;
run it yourself with `python benchmarks/run.py`.

## Why another HTTP MCP server?

The existing ones are close but trip on three things for homelab use:

- **TLS is all-or-nothing.** Internal boxes use self-signed certs or an internal
  CA; most servers either verify strictly (and fail) or expose a single global
  "disable SSL" switch that also weakens your *public* calls. subwire resolves
  `verify` **per scope** — point the global default at your internal CA so the
  whole `*.home.lan` fleet validates with verification **on**, skip it for one
  un-reissuable appliance, keep strict verification for public hosts — all
  independently. See [Internal CA / wildcard certs](#internal-ca--wildcard-certs).
- **Single base-URL lock-in.** A homelab hits many hosts. subwire lets you define
  as many named targets as you like, or just pass an absolute URL with no target.
- **URL-as-blind-string → SSRF.** Security reviews of the MCP ecosystem flag that
  an LLM-supplied URL can be steered (via prompt injection) at internal-only
  services or the cloud-metadata endpoint. subwire keeps the deliberate internal
  access but **blocks link-local/metadata by default** and gives you allow/deny
  lists, a read-only mode, and per-target method allowlists.

No shell-out to `curl`; the request engine is `httpx`.

## Install

```bash
pip install subwire
```

Or from source:

```bash
git clone https://github.com/Corundex/subwire && cd subwire
make install          # = pip install .
```

Requires Python 3.11+ (for local install) or just Docker (for the server setup —
nothing to install on the host but Docker itself). Dependencies: `httpx`, `mcp`,
`pyyaml`, `jmespath`, `certifi`. Run `make help` to see all the shortcuts.

## Quickstart

First, make your config (this copies the example; edit it to list your hosts):

```bash
make config        # creates config.yaml from config.example.yaml
# or: cp config.example.yaml config.yaml
```

Then pick how you want to run it:

### A. On the machine you use Claude Desktop from (simplest)

```bash
make install       # installs the `subwire` command
make run           # runs on stdio, using config.yaml
```

Then add it to your client — Claude Code or Claude Desktop (see [below](#connecting-it)).

### B. As a server on your homelab / a remote host (Docker)

Config is **baked into the image**, so there's nothing to mount and it behaves
the same locally or remotely:

```bash
make up            # builds the image (with your config.yaml inside) and starts it
# equivalently: docker compose up -d --build
```

The MCP endpoint is then `http://<host>:8080/mcp`. Point your client at it
(see [below](#connecting-it)) — `claude mcp add` for Claude Code, or
`mcp-remote` for Claude Desktop.

> No config at all? `subwire` still runs — it just has no named targets, and you
> pass full URLs directly. Default policy: reach LAN + public, block cloud
> metadata.

## Examples

Ready-made config to copy, each with the setup steps:

| You want to | Example |
| --- | --- |
| See containers and read their logs | [Docker](https://github.com/Corundex/subwire/blob/main/docs/examples.md#docker-containers-and-logs), [several hosts](https://github.com/Corundex/subwire/blob/main/docs/examples.md#several-docker-hosts-in-one-call), [Portainer](https://github.com/Corundex/subwire/blob/main/docs/examples.md#portainer) |
| Check your servers | [Prometheus](https://github.com/Corundex/subwire/blob/main/docs/examples.md#prometheus), [Proxmox](https://github.com/Corundex/subwire/blob/main/docs/examples.md#proxmox) |
| Read sensors, switch lights | [Home Assistant](https://github.com/Corundex/subwire/blob/main/docs/examples.md#home-assistant) |
| Use your own model | [Ollama or llama.cpp](https://github.com/Corundex/subwire/blob/main/docs/examples.md#local-llm-ollama-or-llamacpp) |
| Get a message on your phone | [ntfy](https://github.com/Corundex/subwire/blob/main/docs/examples.md#notifications-with-ntfy) |
| Look after repositories and sites | [GitHub](https://github.com/Corundex/subwire/blob/main/docs/examples.md#github), [Cloudflare](https://github.com/Corundex/subwire/blob/main/docs/examples.md#cloudflare) |
| Know your visitors, searches and earnings | [Google Search Console, Analytics, AdSense](https://github.com/Corundex/subwire/blob/main/docs/examples.md#google-search-console-analytics-and-adsense) |
| Something else with an HTTP API | [How to add a service](https://github.com/Corundex/subwire/blob/main/docs/examples.md#how-to-add-a-service) |

## Connecting it

### Claude Code (CLI / VS Code extension)

One command — `claude mcp add` writes the entry for you:

```bash
# Local stdio (subwire installed on the same machine)
claude mcp add --scope user subwire subwire

# Remote streamable-HTTP (subwire running in Docker on your homelab)
claude mcp add --transport http --scope user subwire http://subwire.home.lan/mcp
```

`--scope user` makes the server available across all your projects. Verify with
`claude mcp list` or the `/mcp` slash command. Restart Claude Code (new chat
or reopen the extension) after the first add — MCP servers are loaded at session
startup.

### Claude Desktop

**Local (stdio):**

```json
{
  "mcpServers": {
    "subwire": {
      "command": "subwire",
      "args": ["--config", "/path/to/config.yaml"]
    }
  }
}
```

**Remote (HTTP server on your LAN, via `mcp-remote`):**

```json
{
  "mcpServers": {
    "subwire": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://subwire.home.lan/mcp",
               "--transport", "http-only", "--allow-http"]
    }
  }
}
```

## Tools

### `http_request`
Make a request. Either pass an absolute `url`, or a `target` + relative `url`.

| arg         | type           | notes                                              |
| ----------- | -------------- | -------------------------------------------------- |
| `url`       | string         | relative to the target's `base_url`, or absolute   |
| `method`    | string         | default `GET`                                      |
| `target`    | string         | named profile to use                               |
| `params`    | object         | query string                                       |
| `select`    | string         | [JMESPath](https://jmespath.org): return only this part of a JSON answer |
| `json_body` | any            | JSON body (sets Content-Type)                      |
| `body`      | string         | raw body (non-JSON)                                |
| `headers`   | object         | merged over target defaults                        |
| `fresh`     | bool           | skip the cache                                     |
| `verbose`   | bool           | also return request and response headers           |
| `max_bytes` | int            | response body cap                                  |
| `timeout`   | number         | seconds                                            |
| `verify`    | bool \| string | TLS override: `true`, `false`, or a CA-bundle path |

Returns JSON: `{status, ms, body}`, plus `url` after a redirect, `cached`,
`truncated` with a note on what was left out, and headers that need attention
(such as `retry-after`).

**Compact tables.** A list of objects with the same fields is written as columns
and rows, and fields that are equal everywhere are written once:

```
[{"metric":{"job":"node","instance":"n1"},"value":1},      {"same":{"metric.job":"node"},
 {"metric":{"job":"node","instance":"n2"},"value":1},  →    "columns":["metric.instance","value"],
 {"metric":{"job":"node","instance":"n3"},"value":0}]       "rows":[["n1",1],["n2",1],["n3",0]]}
```

Nothing is lost. Turn it off with `defaults.tables: false`.

### `list_targets`
Lists the targets and macros, one line each. With a `name`: all settings of that
target (no secrets). Good first call so the model knows what it may reach.

### `run_macro`
Runs a [macro](#macros) from your config. The tool only exists when you have
macros, so it costs nothing otherwise.

## Configuration

YAML. Every setting resolves by precedence **explicit arg > target > default**.
See [`config.example.yaml`](https://github.com/Corundex/subwire/blob/main/config.example.yaml) for an annotated copy.

```yaml
defaults:
  timeout: 30
  verify: /etc/subwire/home-ca.pem  # internal CA root: whole-LAN trust anchor
                                    # (use `true` for public-only, `false` to disable)
  allow_http: true             # permit plain http://
  read_only: false             # true => only GET/HEAD/OPTIONS
  max_response_bytes: 40000    # about 10,000 tokens
  follow_redirects: true

security:
  allow_private: true          # RFC1918 + *.home.lan etc.
  allow_loopback: true
  allow_metadata: false        # block 169.254.169.254 (keep false)
  allow_hosts: []              # extra explicit allow globs
  deny_hosts: []               # explicit deny globs (win over all)

targets:
  prometheus:
    base_url: http://prometheus.home.lan:9090
    allowed_methods: [GET]     # monitoring: read-only
  llama:
    base_url: http://llama.home.lan
  dozzle:
    base_url: https://dozzle.home.lan   # CA-signed => inherits default, verifies
  legacy-appliance:
    base_url: https://nas.home.lan
    verify: false              # the exception: a cert you can't re-issue
  smartoffs:
    base_url: https://www.smartoffs.com
    auth: { type: bearer, token_env: SMARTOFFS_TOKEN }
```

### Auth

Credentials are **never** in the file — auth blocks reference environment variable
*names*, resolved at request time:

```yaml
auth: { type: basic,  username_env: SVC_USER, password_env: SVC_PASS }
auth: { type: bearer, token_env: SVC_TOKEN }
auth: { type: apikey, header: X-API-Key, value_env: SVC_KEY }
```

[Where to put the values](https://github.com/Corundex/subwire/blob/main/docs/examples.md#where-to-put-tokens-and-passwords), with and without Docker.

**OAuth 2.0**, for services whose access tokens expire, such as Google. subwire
gets the tokens and renews them itself; the model never sees any of them:

```yaml
targets:
  search-console:
    base_url: https://searchconsole.googleapis.com
    allowed_methods: [GET, POST]
    auth:
      type: oauth2
      token_url: https://oauth2.googleapis.com/token
      client_id_env: GOOGLE_CLIENT_ID
      client_secret_env: GOOGLE_CLIENT_SECRET
      refresh_token_env: GOOGLE_REFRESH_TOKEN   # leave out for client credentials
```

For Google, a small script signs in once and saves the three values:
[step by step](https://github.com/Corundex/subwire/blob/main/docs/examples.md#google-search-console-analytics-and-adsense). Services that replace the refresh token on every use are not supported.

Need a scheme that isn't built in? `auth.py` is a small, self-contained module
with a clear shape — add a case and you're done.

### Internal CA / wildcard certs

The cleanest way to get verified TLS across a whole homelab is **one internal CA**
at `defaults.verify` — not a pile of per-host `verify: false`. Sign each service's
cert with your CA, point the global default at the CA root, and every
`*.home.lan` host validates with verification **on**. Override per-target only for
the odd box you can't re-issue a cert for.

```yaml
defaults:
  verify: /etc/subwire/home-ca.pem   # whole-LAN trust anchor
```

When `verify` points at a CA bundle, subwire **merges** it with the standard
public trust store (`certifi`) at request time — so the same setting trusts
both your internal CA *and* every public root, and `https://api.github.com`
keeps working alongside `https://dozzle.home.lan`. You don't need to override
`verify` per call for external hosts.

Prefer a single self-signed **wildcard** cert over a CA? That works too — a
self-signed cert is its own trust anchor, so point `verify` at the cert file.
Two caveats:

- **It must carry the name in `subjectAltName`, not just CN.** Modern OpenSSL
  (and thus httpx) ignores CN for hostname matching — a CN-only or no-SAN cert
  fails validation no matter what you trust. This is the usual reason a
  hand-rolled self-signed cert "doesn't work."
- **A wildcard matches exactly one label.** `*.home.lan` covers
  `dozzle.home.lan` but **not** the apex `home.lan` nor `a.b.home.lan`. Add extra
  SAN entries (or use the CA approach) for those.

Generating a wildcard self-signed cert with the right SANs:

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -keyout home-lan.key -out home-lan.pem \
  -subj "/CN=*.home.lan" \
  -addext "subjectAltName=DNS:*.home.lan,DNS:home.lan"
```

If `verify` points at a CA/cert path that doesn't exist, subwire fails the
request with a clear message naming the path (rather than an opaque SSL error) —
handy when a Docker volume mount is wrong.

> Note: subwire keeps `verify` at just two scopes — global default and
> per-target — on purpose. The global default *is* the wildcard; per-target
> handles exceptions. There's deliberately no "trust CA X for hosts matching
> pattern Y" map, since it adds config surface for no capability the two scopes
> don't already cover.

### Macros

Several requests in one tool call. The model sees one line of description and the
final answer, not the steps in between:

```yaml
targets:
  cloudflare:
    base_url: https://api.cloudflare.com/client/v4
    auth: { type: bearer, token_env: CLOUDFLARE_TOKEN }

macros:
  purge_site:
    description: Clear the Cloudflare cache of a site
    inputs: { zone: "domain, e.g. example.com" }
    steps:
      - { name: zone, target: cloudflare, url: /zones, params: { name: "${zone}" }, select: "result[0].id" }
      - { target: cloudflare, method: POST, url: "/zones/${steps.zone}/purge_cache",
          json_body: { purge_everything: true }, select: success }
```

`${input}` and `${steps.<name>}` fill in values. A step that fails or finds
nothing ends the macro, unless it has `optional: true`: then it is listed under
`failed` and the macro goes on. `returns: all` returns the result of every step, which
makes a health overview of several services a single call. `defaults: { zone: ... }`
makes an input optional.

### Docker containers and logs

subwire can list containers and read their logs through the Docker API. Docker keeps
that API in a file on the host, so you need a small read-only proxy next to it:
[setup in three steps](https://github.com/Corundex/subwire/blob/main/docs/examples.md#docker-containers-and-logs). The target is then:

```yaml
targets:
  docker:
    base_url: http://docker-proxy:2375
    allowed_methods: [GET]
```

Know what you allow: the details of a container include its environment variables,
often with passwords in them. Do not open Docker's own port 2375 to your network: it
gives full control of the host to everyone who can reach it.

### Cache and rate limits

```yaml
targets:
  github:
    base_url: https://api.github.com
    cache_ttl: 60       # keep GET answers for 60 seconds (default: off)
    rate_limit: 30      # at most 30 requests per minute (default: no limit)
```

The full answer is cached, so asking for other fields does not call the service
again. A write to a target clears its cache.

### Several clients

By default, everyone who can reach the HTTP server can use it. With `clients`,
each one needs its own token and gets only what you allow:

```yaml
clients:
  laptop:
    token_env: LAPTOP_TOKEN          # openssl rand -hex 32
  local-llm:
    token_env: LOCAL_LLM_TOKEN
    targets: [prometheus]            # only these, and no other URLs
    read_only: true
    macros: [purge_site]             # may run this, although it cannot use cloudflare directly
```

```bash
claude mcp add --transport http --scope user subwire http://subwire.home.lan/mcp \
  --header "Authorization: Bearer <token>"
```

Use HTTPS (your reverse proxy) when the network is not trusted. Over stdio there
are no clients: the program runs as you.

### Metrics and audit log

In HTTP mode, `GET /metrics` serves Prometheus counters: requests by target,
client and result, time, cache hits, bytes and estimated tokens saved. It has no
secrets, but it is open to everyone who can reach the port: `defaults.metrics: false`
turns it off. `GET /healthz` answers `ok`.

`defaults.audit_log: stderr` (or a file path) writes one JSON line per request:
time, client, target, method, address without the query, result. Bodies are never
logged.

### Environment overrides

`SUBWIRE_CONFIG`, `SUBWIRE_HOST`, `SUBWIRE_PORT`, `SUBWIRE_READ_ONLY`,
`SUBWIRE_ALLOW_HTTP`, `SUBWIRE_VERIFY` (`true`/`false`/CA path),
`SUBWIRE_MAX_RESPONSE_BYTES`, `SUBWIRE_ALLOWED_HOSTS` (comma-separated, for
the `--http` transport allowlist), `SUBWIRE_DISABLE_DNS_REBINDING_PROTECTION`.

## Docker

There are two ways to run subwire in Docker, depending on who you are:

### Run a pinned release with your own data (recommended for users)

Use the [`deploy/`](https://github.com/Corundex/subwire/tree/main/deploy) template. It keeps **your** config and certs in a
folder *you* own, pulls a pinned subwire version from GitHub at build time, and
bakes them together — so updating subwire never touches your data, and there are
no volume mounts.

```bash
cp -r deploy ~/subwire-deploy     # copy the template out of the code repo
cp config.example.yaml ~/subwire-deploy/config.yaml
cd ~/subwire-deploy
nano config.yaml                  # add your targets
docker compose up -d --build      # pulls subwire + bakes your data
```

Updating later is a one-line version bump in `deploy/docker-compose.yaml`, then
rebuild — see [`deploy/README.md`](https://github.com/Corundex/subwire/blob/main/deploy/README.md). This is the cleanest path
for a homelab, especially for shipping to a remote host (clone your deploy repo
on the server and `up`).

### Build from a local clone (contributors / hacking on the code)

If you've cloned this repo to work on subwire itself, the root `Dockerfile` builds
straight from the local source, baking in `config.yaml` and `certs/` from here:

```bash
make config                    # create config.yaml (once), then edit it
make up                        # build from local source, start detached
```

In both cases, secrets referenced by your targets (e.g. `token_env: SMARTOFFS_TOKEN`)
are passed as environment variables — never baked into the image. Using an
internal CA? Drop the `.pem` in the relevant `certs/` folder before building and
reference it as `/etc/subwire/certs/home-ca.pem`.

## Security model (read this)

subwire is designed to reach internal hosts on purpose, so it can't just block
private IPs. Instead, evaluated in order:

1. `deny_hosts` glob match → refused.
2. `http://` with `allow_http: false` → refused.
3. method not permitted (read-only mode and/or target allowlist) → refused. This
   also holds for a call that uses the target's address without naming it.
4. address class: **link-local/cloud-metadata blocked by default**
   (`allow_metadata: false`); loopback/private allowed if enabled; public allowed.
   Names are resolved first, so a name that points to a blocked address is refused.

Every redirect goes through the same checks.

**Credentials** stay in env vars and go only to the origin of their target: a full
URL to another site is refused, and a redirect to another site drops them. They
are removed from everything the model sees, even when a service echoes them.
TLS verification for a target with credentials can only be relaxed in the config.

**Known limitations:** a name is resolved once for the check and again for the
request, so a hostile DNS server could answer differently the second time. The
same machine under another name or IP is not recognised as the same target: use
`clients` with a `targets` list if a limit has to be strict. Allow/deny are globs,
not regex.

## Troubleshooting

**subwire doesn't show up in the client.** MCP servers are loaded at startup.
For **Claude Code**: open a new chat or restart the VS Code extension after
`claude mcp add`; `claude mcp list` or `/mcp` should show it Connected. For
**Claude Desktop**: fully quit and reopen (don't just close the window), then
Settings → Connectors. For remote/HTTP setups, make sure the container is up
(`make logs`) and the URL ends in `/mcp`.

**"config file not found".** The path you passed with `--config` doesn't exist.
Run `make config` to create `config.yaml`, or just run `subwire` with no flags —
it auto-creates `./config.yaml` from the bundled example on first run, so the
server starts with a few demo targets you can immediately try.

**A request fails with "TLS verify is set to CA bundle ... but that file does not
exist".** Your `verify:` path is wrong, or (in Docker) the cert wasn't baked in.
Put the file in [`certs/`](https://github.com/Corundex/subwire/tree/main/certs), reference it as
`/etc/subwire/certs/<file>`, and rebuild with `make up`.

**A request fails with a certificate error against an internal host.** The host's
cert almost certainly lacks a `subjectAltName` (CN alone is ignored). Re-issue the
cert with proper SANs — see [Internal CA / wildcard certs](#internal-ca--wildcard-certs).

**Clients get "421 Misdirected Request" / server logs "Invalid Host header".**
The MCP streamable-HTTP transport rejects any `Host` header that isn't in its
allowlist (default: localhost only) — DNS-rebinding protection. List the
hostnames clients use under `defaults.allowed_hosts` (e.g. `subwire.home.lan`,
`master.home.lan:8081`; `host:*` port-wildcard supported), or set
`defaults.disable_dns_rebinding_protection: true` for a trusted LAN. The same
knobs are available as `--allowed-host` / `--disable-dns-rebinding-protection`
on the CLI and `SUBWIRE_ALLOWED_HOSTS` / `SUBWIRE_DISABLE_DNS_REBINDING_PROTECTION`
in the environment.

**"blocked by security policy".** Working as intended — the request hit a gate.
The message says which one (deny-list, read-only mode, a target's method
allowlist, or the metadata block). Adjust the relevant setting in `config.yaml`
if it's a host you do want to reach.

**Plain `http://` is refused.** You (or an env override) set `allow_http: false`.
Set it back to `true` for homelab use.

## License

MIT — see [LICENSE](https://github.com/Corundex/subwire/blob/main/LICENSE).
