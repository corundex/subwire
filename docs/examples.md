# Examples

Ready-made parts for your `config.yaml`. Copy the ones you need and change the
addresses. If you use several, put all targets under one `targets:` and all macros
under one `macros:`.

- [How to add a service](#how-to-add-a-service)
- [Where to put tokens and passwords](#where-to-put-tokens-and-passwords)
- [Docker: containers and logs](#docker-containers-and-logs)
- [Several Docker hosts in one call](#several-docker-hosts-in-one-call)
- [Portainer](#portainer)
- [Prometheus](#prometheus)
- [Home Assistant](#home-assistant)
- [Proxmox](#proxmox)
- [Local LLM: Ollama or llama.cpp](#local-llm-ollama-or-llamacpp)
- [Notifications with ntfy](#notifications-with-ntfy)
- [GitHub](#github)
- [Cloudflare](#cloudflare)
- [Google Search Console, Analytics and AdSense](#google-search-console-analytics-and-adsense)

## How to add a service

Anything with an HTTP API works. You need its address and, if it has a login, a token:

```yaml
targets:
  my-service:                                # the name the model uses
    base_url: http://my-service.lan:8080     # requests go below this address
    description: What it is good for         # shown to the model, one short line
    allowed_methods: [GET]                   # reading only; leave out to allow everything
    auth: { type: bearer, token_env: MY_SERVICE_TOKEN }   # leave out if there is no login
```

1. Add the target to `config.yaml`, and the token to the environment
   ([how](#where-to-put-tokens-and-passwords)).
2. Restart: `docker compose up -d --build` with Docker, or a new session of your
   MCP client without it.
3. Ask your assistant: *"List the subwire targets, then try my-service."*

You don't have to describe the API. Models know the popular ones, and a path in
`description` helps with the others, e.g. `Heating (/api/rooms lists all rooms)`.

When you notice that the same requests come again and again, make them a
[macro](../README.md#macros): one call instead of several.

## Where to put tokens and passwords

The config contains only the *names* of environment variables. Where the values go
depends on how you run subwire:

**Docker:** in a file `.env` next to your `docker-compose.yaml` in the
[`deploy/`](../deploy) template. Then `docker compose up -d --force-recreate`.

```
MY_SERVICE_TOKEN=the-token
```

**Claude Code, without Docker:**

```bash
claude mcp add --env MY_SERVICE_TOKEN=the-token --scope user subwire -- subwire --config /path/to/config.yaml
```

**Claude Desktop, without Docker:**

```json
{
  "mcpServers": {
    "subwire": {
      "command": "subwire",
      "args": ["--config", "/path/to/config.yaml"],
      "env": { "MY_SERVICE_TOKEN": "the-token" }
    }
  }
}
```

If a variable is missing, the request fails with a message that names it.

## Docker: containers and logs

Docker's API is normally only a file on the host (`/var/run/docker.sock`). A small
proxy container makes the reading part of it available to subwire. Do not open
Docker's own port 2375 instead: it gives everyone who can reach it full control of
the host.

**1. Add the proxy.** If subwire runs in Docker on the same host, add this to its
`docker-compose.yaml`:

```yaml
services:
  docker-proxy:
    image: tecnativa/docker-socket-proxy
    restart: unless-stopped
    environment:
      CONTAINERS: 1        # containers and logs; starting, stopping and deleting stay off
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
```

It needs no `ports:`, because only subwire talks to it. If subwire runs directly on
the machine, add `ports: ["127.0.0.1:2375:2375"]` and use `http://127.0.0.1:2375` below.

**2. Add the target and two macros** to `config.yaml`:

```yaml
targets:
  docker:
    base_url: http://docker-proxy:2375
    description: Docker of this host (/containers/json)
    allowed_methods: [GET]

macros:
  containers:
    description: All containers with their state, also stopped ones
    steps:
      - target: docker
        url: /containers/json
        params: { all: 1 }
        select: "[].{name: Names[0], image: Image, status: Status}"

  container_logs:
    description: Last log lines of a container
    inputs: { container: name, lines: "default 50" }
    defaults: { lines: 50 }
    steps:
      - target: docker
        url: /containers/${container}/logs
        params: { stdout: 1, stderr: 1, tail: "${lines}" }
```

**3. Restart** with `docker compose up -d --build` and ask: *"Which containers are
not running?"* or *"Why does my nginx container keep restarting? Look at its logs."*

Without macros, the same two requests are:

```
http_request(target="docker", url="/containers/json", params={"all": 1}, select="[].{name: Names[0], status: Status}")
http_request(target="docker", url="/containers/nginx/logs", params={"stdout": 1, "stderr": 1, "tail": 50})
```

**Good to know:** the details of a container (`/containers/<name>/json`) include its
environment variables, often with passwords in them, and logs can contain private
data too. The model can read both. To rule that out, give the client only the
macros: [Several clients](../README.md#several-clients).

## Several Docker hosts in one call

Run the proxy on every other machine, with a port on its LAN address:

```yaml
services:
  docker-proxy:
    image: tecnativa/docker-socket-proxy
    restart: unless-stopped
    environment: { CONTAINERS: 1 }
    volumes: ["/var/run/docker.sock:/var/run/docker.sock:ro"]
    ports: ["192.168.1.20:2375:2375"]     # the LAN address of this machine
```

Everyone on your network can now read the containers of that machine, so limit the
port in its firewall if you share the network.

One target per machine, and one macro for all of them. With `optional: true`, a
machine that is off is listed under `failed` and the others still answer:

```yaml
targets:
  docker-nas:
    base_url: http://192.168.1.20:2375
    allowed_methods: [GET]
  docker-mini:
    base_url: http://192.168.1.21:2375
    allowed_methods: [GET]

macros:
  all_containers:
    description: Containers of all machines with their state
    inputs: { name: "part of the container name, default all" }
    defaults: { name: "" }
    returns: all
    steps:
      - name: nas
        target: docker-nas
        url: /containers/json
        optional: true
        params: { all: 1, filters: '{"name":["${name}"]}' }
        select: "[].join(' ', [Names[0], Status])"
      - name: mini
        target: docker-mini
        url: /containers/json
        optional: true
        params: { all: 1, filters: '{"name":["${name}"]}' }
        select: "[].join(' ', [Names[0], Status])"
```

## Portainer

If you already have Portainer, you need no proxy: it passes the Docker API on. Create
the key under *My account > Access tokens*. `1` is the environment ID, visible in
Portainer's address bar.

```yaml
targets:
  portainer:
    base_url: https://portainer.lan:9443
    description: Portainer (Docker API at /api/endpoints/1/docker/containers/json)
    auth: { type: apikey, header: X-API-Key, value_env: PORTAINER_KEY }
    allowed_methods: [GET]
    verify: false          # only if it uses its own self-signed certificate
```

## Prometheus

```yaml
targets:
  prometheus:
    base_url: http://prometheus.lan:9090
    description: Monitoring (PromQL at /api/v1/query)
    allowed_methods: [GET]

macros:
  health:
    description: Services that are down and disks with less than 15% free
    returns: all
    steps:
      - name: down
        target: prometheus
        url: /api/v1/query
        params: { query: "up == 0" }
        select: "data.result[].metric"
      - name: disks
        target: prometheus
        url: /api/v1/query
        params: { query: 'node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"} / node_filesystem_size_bytes < 0.15' }
        select: "data.result[].{host: metric.instance, disk: metric.mountpoint, free: value[1]}"
```

Ask: *"Is everything healthy?"* The disk query needs node_exporter.

## Home Assistant

Create the token in your Home Assistant profile, under *Security > Long-lived access tokens*.

```yaml
targets:
  home:
    base_url: http://homeassistant.lan:8123
    description: Home Assistant (/api/states, POST /api/services/<domain>/<service>)
    auth: { type: bearer, token_env: HOME_ASSISTANT_TOKEN }

macros:
  temperatures:
    description: All temperature sensors
    steps:
      - target: home
        url: /api/states
        select: "[?attributes.device_class=='temperature'].{name: attributes.friendly_name, value: state}"

  light:
    description: Turn a light on or off
    inputs: { entity: "e.g. light.kitchen", action: "turn_on or turn_off" }
    steps:
      - target: home
        method: POST
        url: /api/services/light/${action}
        json_body: { entity_id: "${entity}" }
```

Add `allowed_methods: [GET]` if the model should only look. The second macro then
stops working.

## Proxmox

Create an API token under *Datacenter > Permissions > API Tokens* and give it the role
`PVEAuditor`, which can only read. The variable holds the whole header value:
`PVEAPIToken=user@pam!subwire=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`.

```yaml
targets:
  proxmox:
    base_url: https://proxmox.lan:8006/api2/json
    description: Proxmox (/cluster/resources lists nodes, VMs and storage)
    auth: { type: apikey, header: Authorization, value_env: PROXMOX_TOKEN }
    allowed_methods: [GET]
    verify: false          # Proxmox comes with a self-signed certificate
```

## Local LLM: Ollama or llama.cpp

Lets your assistant hand work to a model on your own hardware. Both programs offer
the same OpenAI-compatible API; Ollama's port is 11434, llama.cpp's is 8080.

```yaml
targets:
  llm:
    base_url: http://gpu-box.lan:11434/v1
    timeout: 300           # long answers take time

macros:
  ask_local:
    description: Ask the local model
    inputs: { prompt: "the question", model: "default llama3.2" }
    defaults: { model: llama3.2 }
    steps:
      - target: llm
        method: POST
        url: /chat/completions
        json_body: { model: "${model}", messages: [{ role: user, content: "${prompt}" }] }
        select: "choices[0].message.content"
```

## Notifications with ntfy

Your assistant can tell you on the phone when a long task is finished. Choose a topic
name nobody can guess: on ntfy.sh, everyone who knows it can read along.

```yaml
targets:
  ntfy:
    base_url: https://ntfy.sh
    allowed_methods: [POST]
    rate_limit: 10

macros:
  notify:
    description: Send a message to the user's phone
    inputs: { text: "the message" }
    steps:
      - { target: ntfy, method: POST, url: /, json_body: { topic: my-secret-topic-8f3k2, message: "${text}" }, select: id }
```

## GitHub

Public data also works without a token, 60 requests per hour: leave out the `auth`
line then. With a
[fine-grained token](https://github.com/settings/personal-access-tokens) you get
private repositories and 5,000 requests per hour.

```yaml
targets:
  github:
    base_url: https://api.github.com
    auth: { type: bearer, token_env: GITHUB_TOKEN }
    headers: { Accept: application/vnd.github+json }
    allowed_methods: [GET]
    cache_ttl: 60

macros:
  repo_status:
    description: Open issues, pull requests and latest builds of a repository
    inputs: { owner: "user or organization", repo: "name" }
    returns: all
    steps:
      - { name: issues, target: github, url: "/repos/${owner}/${repo}/issues", optional: true, params: { per_page: 100 }, select: "[?!pull_request].{number: number, title: title}" }
      - { name: pulls, target: github, url: "/repos/${owner}/${repo}/pulls", optional: true, select: "[].{number: number, title: title, by: user.login}" }
      - { name: builds, target: github, url: "/repos/${owner}/${repo}/actions/runs", optional: true, params: { per_page: 5 }, select: "workflow_runs[].{name: name, branch: head_branch, result: conclusion}" }
```

## Cloudflare

Create the token under *My Profile > API Tokens* with only the permissions
*Zone > Zone > Read* and *Zone > Cache Purge > Purge*.

```yaml
targets:
  cloudflare:
    base_url: https://api.cloudflare.com/client/v4
    auth: { type: bearer, token_env: CLOUDFLARE_TOKEN }
    allowed_methods: [GET, POST]

macros:
  purge_urls:
    description: Clear some addresses from the Cloudflare cache (up to 30)
    inputs: { zone: "domain, e.g. example.com", urls: "list of full URLs" }
    steps:
      - { name: zone, target: cloudflare, url: /zones, params: { name: "${zone}" }, select: "result[0].id" }
      - { target: cloudflare, method: POST, url: "/zones/${steps.zone}/purge_cache", json_body: { files: "${urls}" }, select: success }
```

## Google Search Console, Analytics and AdSense

What people search for, where they come from and what the site earns, in one place.
Google's access tokens expire after an hour; subwire renews them itself. The login
is read-only.

**1. Create your own Google app.** In the [Google Cloud Console](https://console.cloud.google.com):

- Create a project. Under *APIs & Services > Library*, enable *Google Search Console
  API*, *Google Analytics Data API*, *Google Analytics Admin API* and, if you use
  AdSense, *AdSense Management API*.
- Under *Google Auth Platform > Audience*, choose *External* and click *Publish app*.
  In testing mode the login stops working after 7 days. You don't need Google's
  verification for your own use.
- Under *Clients*, create a client of type *Desktop app* and download its JSON file.

**2. Sign in once.** [`google-login.py`](../deploy/google-login.py) needs only Python:

```bash
python3 deploy/google-login.py ~/Downloads/client_secret_XXXX.json
```

Your browser opens. Google warns that the app is not verified, because it is your
own: choose *Advanced*, continue and tick all three boxes. The script saves
`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_REFRESH_TOKEN` in `.env` next to
itself. Without Docker, move them to [your client's settings](#where-to-put-tokens-and-passwords).

**3. Add the targets and macros:**

```yaml
targets:
  search-console:
    base_url: https://searchconsole.googleapis.com
    description: Google Search Console (/webmasters/v3/sites)
    allowed_methods: [GET, POST]     # Google uses POST for queries
    auth: &google                    # written once, used by all four
      type: oauth2
      token_url: https://oauth2.googleapis.com/token
      client_id_env: GOOGLE_CLIENT_ID
      client_secret_env: GOOGLE_CLIENT_SECRET
      refresh_token_env: GOOGLE_REFRESH_TOKEN
  analytics:
    base_url: https://analyticsdata.googleapis.com/v1beta
    description: Google Analytics 4 reports (POST properties/ID:runReport)
    allowed_methods: [GET, POST]
    auth: *google
  analytics-admin:
    base_url: https://analyticsadmin.googleapis.com/v1beta
    description: Google Analytics 4 properties (/accountSummaries)
    allowed_methods: [GET]
    auth: *google
  adsense:
    base_url: https://adsense.googleapis.com/v2
    description: AdSense (/accounts, /accounts/pub-ID/reports:generate)
    allowed_methods: [GET]
    auth: *google

macros:
  google_sites:
    description: Sites in Search Console, Analytics property IDs and AdSense accounts
    returns: all
    steps:
      - { name: search_console, target: search-console, url: /webmasters/v3/sites, optional: true, select: "siteEntry[].siteUrl" }
      - { name: analytics, target: analytics-admin, url: /accountSummaries, optional: true, params: { pageSize: 200 }, select: "accountSummaries[].propertySummaries[].{id: property, name: displayName}" }
      - { name: adsense, target: adsense, url: /accounts, optional: true, select: "accounts[].name" }

  google_searches:
    description: Google Search clicks, impressions, CTR and position of a site
    inputs: { site: "as in google_sites, e.g. sc-domain:example.com", from: "YYYY-MM-DD", to: "YYYY-MM-DD", by: "list of query, page, country, device, date; default query", limit: "default 50" }
    defaults: { by: [query], limit: 50 }
    steps:
      - target: search-console
        method: POST
        url: /webmasters/v3/sites/${site}/searchAnalytics/query
        json_body: { startDate: "${from}", endDate: "${to}", dimensions: "${by}", rowLimit: "${limit}" }
        select: "rows[].{key: join(' | ', keys), clicks: clicks, impressions: impressions, ctr: ctr, position: position}"

  site_traffic:
    description: Google Analytics users, sessions and page views of a site
    inputs: { property: "number from google_sites", by: "e.g. country, pagePath, sessionSource, deviceCategory, date; default country", from: "YYYY-MM-DD or 28daysAgo (default)", to: "default yesterday", limit: "default 50" }
    defaults: { by: country, from: 28daysAgo, to: yesterday, limit: 50 }
    steps:
      - target: analytics
        method: POST
        url: properties/${property}:runReport
        json_body:
          dateRanges: [{ startDate: "${from}", endDate: "${to}" }]
          dimensions: [{ name: "${by}" }]
          metrics: [{ name: activeUsers }, { name: sessions }, { name: screenPageViews }]
          orderBys: [{ metric: { metricName: screenPageViews }, desc: true }]
          limit: "${limit}"
        select: "rows[].{key: dimensionValues[0].value, users: metricValues[0].value, sessions: metricValues[1].value, views: metricValues[2].value}"

  adsense_report:
    description: AdSense earnings, impressions, RPM and coverage
    inputs: { account: "pub-... from google_sites", by: "list of DOMAIN_NAME, COUNTRY_NAME, AD_UNIT_NAME, DATE; default DOMAIN_NAME", range: "YESTERDAY, LAST_7_DAYS, LAST_30_DAYS (default), MONTH_TO_DATE" }
    defaults: { by: [DOMAIN_NAME], range: LAST_30_DAYS }
    steps:
      - target: adsense
        url: /accounts/${account}/reports:generate
        params:
          dateRange: "${range}"
          dimensions: "${by}"
          metrics: [ESTIMATED_EARNINGS, PAGE_VIEWS, IMPRESSIONS, CLICKS, IMPRESSIONS_RPM, AD_REQUESTS_COVERAGE]
          orderBy: "-ESTIMATED_EARNINGS"
          limit: 50
        select: "{columns: headers[].name, rows: rows[*].cells[*].value}"
```

Ask: *"Which of my pages lost visitors from Google this month, and for which searches?"*

To end the access, remove the app from [your Google account](https://myaccount.google.com/connections).

---

Is a service missing that others would use too? Issues and pull requests are welcome.
