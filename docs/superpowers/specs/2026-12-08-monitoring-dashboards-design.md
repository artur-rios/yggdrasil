# Monitoring dashboards and alerts: design

Date: 2026-12-08. Status: approved by the owner, 2026-12-08.

Throughout, "(builder's call)" marks what is left to whoever implements this, and "(designer's call)" marks a
decision made while writing this document that the owner has not specifically weighed in on. Everything else was
the owner's decision or was shown to the owner and accepted.

## Why

The owner runs two servers (the DevOps Server and the Application Server, [hosts.md](../../hosts.md)) and today can
see only whether each application is up, in the console. They want one browser tab, left open, that answers:

1. **Is a server running hot?** CPU, memory or disk high on either server, and **what is using it**.
2. **Are my applications failing?** Errors and 5xx answers, not just up or down.
3. **What do the logs say?** An application's logs with ready-made filters, instead of writing a LogQL query in
   Grafana's Explore every time.
4. **Tell me when something is wrong**, in that tab and on the phone.

## Goals

- Host and per-consumer resource metrics on both servers: CPU, memory, disk space, disk I/O, network, load and
  pressure, broken down **per user** (`ygg`, `ci`, `release`, `renovate`, `dev`) and **per container**, across every
  user's rootless engine.
- Every production application's health (up, degraded, down) as metrics, whatever its kind, from the status API's
  existing probes.
- Grafana dashboards, provisioned from git, in the DevOps Server's Grafana (`grafana-dev.<DOMAIN>`), each showing
  **either server** through a server selector:
  - **Overview**: the page to leave open. Firing alerts (an alert list panel), each server's CPU, memory and disk at
    a glance, each production application's error rate, links to the other three.
  - **Servers**: one server's resources over time, and its top consumers by user and by container.
  - **Application errors**: per application and environment, request and 5xx rates and error log lines.
  - **Logs**: filters for server, environment, application, level and free text; the matching lines and their volume.
- Alert rules, provisioned from git, evaluated by the DevOps Server's Grafana for both servers, shown in the
  Overview's alert list and sent to **Telegram** (which the owner reads on the phone and in the browser, at
  web.telegram.org or the desktop app).
- The Application Server's Grafana alerts, also on Telegram, when the DevOps Server (or its Grafana) stops
  answering, since nothing on the DevOps Server can report its own death.

## Non-goals

- Changing the console. It keeps answering "is it up?"; Grafana answers the rest.
- Browser notifications from Grafana itself: Grafana has no such contact point. Telegram Web or the Telegram desktop
  app shows the pop-ups; the alert list shows the state on the dashboard.
- Per-process breakdown. The finest grain is a container, or a user for what runs outside containers (an AI session
  shows as `dev`, a build as `ci` and its check containers).
- Capacity planning beyond what the existing retention keeps (Prometheus 30 days, Loki 31 days).
- On-call features: escalation, acknowledgement, silences scheduled from Telegram.
- Moving the logs or metrics of one server onto the other (the rejected approach 3, below).

## Anti-goals

Failures even if the feature works:

- **Alert noise.** The DevOps Server running the `ci` user at its six-CPU cap during builds is normal; an alert for
  it would teach the owner to ignore Telegram. Alerts fire on sustained conditions that need a person.
- **Silence when a server dies.** The server that hosts the alerting must itself be watched from the other one.
- **The Application Server's Prometheus or Loki reachable without a password**, or writable at all (Loki's push
  API, Prometheus' admin API) from outside.
- **Log contents or user identifiers in Telegram.** Alert messages name the server, application, environment, the
  condition and a link; never log lines (Heimdall's logs hold user identifiers: see the security signals in
  [hosts.md](../../hosts.md#heimdalls-security-signals)).
- **Dashboards that exist only in Grafana's database.** Edited in the UI and lost on a volume reset, or drifting
  between servers. Everything is in git and provisioned.
- **A secret in git or in a compiled bundle.** The bot token and the telemetry password live in the variables store.

## Constraints

Found while designing (verified on the DevOps Server on 2026-12-08 unless marked):

- **Every engine is rootless, one per user.** On the DevOps Server, builds run in `ci`'s engine and AI sessions in
  `dev`'s, not in the platform's (`ygg`'s), so the platform's Docker socket cannot see them.
- **cgroup v2 is readable from a rootless container.** With `/sys/fs/cgroup` mounted read-only, a container in
  `dev`'s engine read every user slice's `memory.current` and `cpu.stat`, and found 25 `docker-<id>.scope`
  directories under `user-<uid>.slice/user@<uid>.service/user.slice/`, every engine's containers included. The
  owning user is in the path; the container's name is not (only its id).
- **`/proc` is readable from a rootless container** with `/proc` mounted read-only: `stat`, `loadavg`, `meminfo`.
  **Network counters** are the container's own in `<proc>/net/dev` (rootless networking), but the host's real ones
  are in `<proc>/1/net/dev` (PID 1's namespace).
- **The Application Server is behind Cloudflare's proxy with an origin lock** (only Cloudflare reaches 80/443,
  [hosts.md](../../hosts.md#the-origin-lock)), and `*.<DOMAIN>` already points there, proxied. A new name on the
  Application Server needs no new DNS record. The DevOps Server's names are DNS only, each with its own record.
  Server-to-server requests from the DevOps Server through Cloudflare pass today: `curl` to
  `https://yggdrasil.<DOMAIN>/healthz` got `200` and `/api/status` the API's own `401`, with no challenge. The live
  check repeats this with Grafana's own client before relying on it; if Cloudflare challenges Grafana, stop and ask
  the owner (the fallback, letting the DevOps Server past the origin lock, is theirs to decide).
- **Platform settings come from the variables store**, `platform` scope ([variables.md](../../variables.md)), rendered
  by `scripts/platform.sh`, or from `platform.env` on a host without a store. Every new setting goes in
  `env/platform.env.example` too.
- **Hosts differ.** The Application Server runs the `apps` profile (status API, so Prometheus discovers its targets
  from the catalog through `prometheus.yml`). The DevOps Server runs `forge,jenkins` with no status API, so
  Prometheus reads `prometheus-static.yml`, which must be kept in step with the catalog's platform components. A
  single-machine installation runs everything on one host; it must work with no second server.
- **Versions in use:** Grafana 12.1.0, Prometheus 3.5.0, Loki 3.5.0, Alloy 1.10.0.
- **Labels already available:** Loki streams carry `container`, `stack`, `environment`, `service` and `level` (Alloy);
  Prometheus targets carry `system`, `app`, `kind` and `environment` (catalog discovery); Traefik's metrics carry
  router labels (`addRoutersLabels`) with status codes; heimdall-api, hermes-api and fortuna-api expose their own
  metrics on 9464.
- **The DevOps Server is shared with builds and AI sessions under caps** (`ci` six CPUs and 20 GB, `dev` six CPUs and
  8 GB, [hosts.md](../../hosts.md#etcsystemdsystemuser-uidslicedlimitsconf-devops-server)). New collectors must be
  light.

## Approaches

How one tab shows both servers:

| | Approach | Trade-offs |
|---|---|---|
| **1** | **One Grafana reads both servers** (picked). The DevOps Server's Grafana gets the Application Server's Prometheus and Loki as extra data sources, reached through Traefik with a password. | One tab, one alerting. Data stays where it is. Opens one password-protected name on the Application Server. If the DevOps Server dies, alerting stops: covered by one alert on the Application Server. |
| 2 | Each server keeps its own dashboards, the same ones provisioned on both, and each watches the other. | Simplest, no new exposure, but two tabs: against "leave one page open". |
| 3 | The DevOps Server pushes its metrics and logs to the Application Server, which stores and shows both. | Most moving parts (an ingestion endpoint, double disk growth), and the watcher is the production machine. Nothing over 1. |

The owner picked approach 1, with the DevOps Server as the viewer so that the machine warning about production is
not production.

Notifications: an alert list panel on the dashboard plus Telegram (picked). Rejected: a self-hosted ntfy (real
browser pop-ups and a phone app, but a new service to run and secure) and custom notification code in the console
(the most work, only while its tab is open).

## Design

### 1. Collecting resource metrics (both servers)

A collector in the platform's Compose file, on every host, scraped by that host's Prometheus. It reports:

- **Host**: CPU by mode, memory (total, available, swap), each real filesystem's size and free space, disk I/O,
  load, pressure (PSI for CPU, memory and I/O), and the host's network counters (from `<proc>/1/net/dev`, see
  Constraints).
- **Per consumer**: CPU and memory of each `user-<uid>.slice`, labelled with the user's name, and of each container
  scope under it, labelled with the owning user and the container id. The platform's own containers (`ygg`'s engine)
  also get their Compose project and service names; other engines' containers show user and short id (designer's
  call: for `ci` the useful answer is "builds", and naming them would need each user's socket).

Which collector (Alloy's built-in `prometheus.exporter.unix` and `prometheus.exporter.cadvisor`, or separate
node-exporter and cAdvisor containers) is the builder's call, judged on memory use and on whether it reads the
mounted cgroup tree and the `1/net/dev` path correctly. It gets read-only mounts and no Docker socket beyond a
read-only socket proxy for the platform's own container names (the pattern of `alloy-docker-proxy`). The uid →
user name mapping comes from the host's `/etc/passwd`, mounted read-only, or is resolved some other way (builder's
call).

It is a platform component in `catalog.yaml` (system `yggdrasil`, with `metrics` and `health`), so the Application
Server's Prometheus discovers it, and it is added to `prometheus-static.yml` for the DevOps Server.

### 1b. Every application's health as metrics (the status API)

The owner decided that **every production application alerts when it goes down**, not only those with a metrics
endpoint (web UIs, docs sites, static sites included). A scrape target cannot cover them, and Traefik answers `404`,
not `5xx`, once a container is gone. The status API already probes every application of the catalog in every
environment of the host every 15 s ([status-api.md](../../status-api.md)); it now also publishes those results for
Prometheus:

- A metrics endpoint on the internal port 8081 (e.g. `/internal/metrics`; builder's call for the path and the metric
  names), never on 8080 and never routed, like `/internal/prometheus/targets`.
- Per application and environment, its status as the console sees it (up, degraded, down, unknown, stopped,
  not deployed), with the labels `system`, `app`, `kind` and `environment` that the catalog's discovery gives the
  scrape targets, so the dashboards and rules join the two. One series per status with value 1 for the current one,
  or a numeric code: builder's call.
- The time of the last completed refresh, so a status API whose refreshes stop is itself an alert.
- The status API is added to the catalog's scrape targets (its `metrics` entry), so Prometheus picks it up through
  the existing discovery. It runs only with the `apps` profile; a host without it (the DevOps Server) has no
  applications of the catalog to report.

This is a code change in `status/` (C#), with tests in its existing test projects, in the Given-When-Then style.

### 2. Reaching the Application Server's data from the DevOps Server

- **The Application Server** routes `telemetry.<DOMAIN>` (designer's call for the name) through Traefik to its
  Prometheus and Loki, **read endpoints only**: Prometheus' query, query_range, series, labels, label values and
  metadata; Loki's query, query_range, labels, label values, series and the index/volume endpoints Grafana's log
  panels use. Everything else (Loki's push, Prometheus' admin, the UIs) is `404` (builder's call how: path rules on
  the routers). It sits behind basic auth from a new setting `TELEMETRY_USERS` (htpasswd form, like
  `TRAEFIK_DASHBOARD_USERS`) and `secure-headers@file`. The route exists only when `TELEMETRY_USERS` is set.
- **The DevOps Server's Grafana** gets the remote data sources when `TELEMETRY_REMOTE_URL`, `TELEMETRY_REMOTE_USER`
  and `TELEMETRY_REMOTE_PASSWORD` are set (the password a secret in the store): `Prometheus (<name>)` and
  `Loki (<name>)` (changed in implementation: see the note below) beside the local ones, `<name>` from a setting `TELEMETRY_REMOTE_NAME` (e.g. `apps`) with the local
  ones named by `TELEMETRY_LOCAL_NAME` (e.g. `devops`) (designer's call for the setting names; the builder may
  reshape them). With the remote settings empty (a single machine), only the local data sources exist and every
  dashboard still works.
- **Changed in implementation:** the data sources are named by key, `Prometheus (local)`, `Loki (local)`,
  `Prometheus (remote)` and `Loki (remote)`, not by server name, because Grafana 12.1 deletes a provisioned data
  source by name only: a renamed server would leave the old data source behind. The server names
  (`TELEMETRY_LOCAL_NAME`, `TELEMETRY_REMOTE_NAME`) appear in the dashboards' server selector, the rule titles and
  the `server` label.
- Restricting the route to the DevOps Server's address as well (Traefik's IP allow list on the client address
  Cloudflare forwards) is the builder's call: worth it if it is simple and testable.

### Which host does what

Decided by each host's settings, so `platform.sh` needs no role of its own (designer's call):

| Host | Settings | Its Grafana gets |
|---|---|---|
| **Viewer** (the DevOps Server) | `TELEMETRY_REMOTE_*` set | Dashboards; the full rule set for its own data **and** the remote data |
| **Watched** (the Application Server) | `TELEMETRY_USERS` set | Dashboards (its own data only); **no** resource or application rules (the viewer evaluates them, so nothing reaches Telegram twice); the watchdog when `TELEMETRY_WATCHDOG_URL` is set |
| **Single machine** | neither | Dashboards; the full rule set for its own data; no watchdog |

`TELEMETRY_WATCHDOG_URL` (e.g. `https://grafana-dev.<DOMAIN>/api/health`) is a new setting on the watched host,
because it cannot know the viewer's `PLATFORM_HOST_SUFFIX`. Both remote settings and `TELEMETRY_USERS` on one host is
refused by `platform.sh`. The dashboards are provisioned on every Grafana, from the same files, so they never drift.

**Which platform components a host is expected to run** follows its `COMPOSE_PROFILES`, as the containers do: Jenkins
only with `jenkins`, Forgejo only with `forge`, the status API and console only with `apps`. A component the host
does not run never fires "down" (today Jenkins' target is always down on the Application Server).

### 3. Dashboards (provisioned)

JSON files in git under `platform/grafana/` with a dashboards provider in `platform/grafana/provisioning/`, in a
folder `yggdrasil`, not editable in the UI (designer's call: an edit belongs in git). The Overview is Grafana's home
dashboard (designer's call). Every dashboard has a **server** variable that picks the data source pair, refreshes
every minute by default (designer's call), and links to the others carrying the server, environment and application
along.

- **Overview** (the tab left open): the alert list (firing and pending, both servers); per server, CPU, memory,
  fullest filesystem and load as stat tiles with thresholds; production applications with their status (1b), 5xx
  rate and error log lines in the last hour.
- **Servers**: per server, CPU, memory, disk space per filesystem, disk I/O, network, load and pressure over time;
  **top consumers**: a table and a stacked graph by user and by container, for CPU and memory.
- **Application errors**: variables environment and application; request rate, 5xx rate and ratio (Traefik router
  metrics), the APIs' own metrics where they exist, error log lines (`level` Error or Fatal, or the levels the
  services log; builder to check what the stacks emit), each linking into the Logs dashboard with the same filters.
  How a Traefik router maps to a catalog application is the builder's call (the router naming of `stacks/` and
  `deploy.sh`).
- **Logs**: variables server, environment, application (Compose service and stack), level (multi-select) and a
  free-text filter; a log panel and a volume-by-level graph.

### 4. Alerts (provisioned)

Grafana-managed rules in git under `platform/grafana/provisioning/alerting/`, evaluated on the DevOps Server for
both servers. Starting thresholds (designer's call, each a variable in the files so they are easy to tune):

| Rule | Fires when |
|---|---|
| CPU | the whole machine above 90% for 15 minutes (not a user at its cap) |
| Memory | available memory below 10% for 10 minutes |
| Disk | a real filesystem above 85% for 15 minutes |
| Application down | a production application **down** in the status API's metrics for 5 minutes, any kind of application (1b); or a platform component the host runs (by its profiles) down for 5 minutes, whether from the status API or, on a host without one, from its scrape target |
| Application degraded | a production application **degraded** for 15 minutes (designer's call: degraded is often brief) |
| Status API stale | the status API's last completed refresh older than 2 minutes, or its target down for 5 minutes |
| Application errors | a production application's 5xx ratio above 5% over 10 minutes with at least 20 requests, or its error log lines above a threshold (builder's call) |
| Telemetry unreachable | the Application Server's data sources failing for 5 minutes (the rules' error state routed as an alert) |

On the **Application Server**, one rule: the DevOps Server's Grafana (`https://grafana-dev.<DOMAIN>/api/health`)
not answering for 5 minutes. How it is probed is the builder's call; a Prometheus blackbox exporter there, probing
that URL, is the suggestion because it exposes nothing new. On a single machine this rule is off.

### 5. Telegram

- Settings `TELEGRAM_BOT_TOKEN` (secret) and `TELEGRAM_CHAT_ID`, in the `platform` scope **on both servers**. Empty →
  no Telegram contact point is provisioned and alerts show only in Grafana (`platform.sh` decides which provisioning
  file Grafana gets, as it does for Prometheus' configuration). A token set without a chat id, or the reverse, stops
  `platform.sh` with a message.
- The default notification policy sends every alert to Telegram; firing and resolved; grouped by rule and server;
  repeated every 4 hours while firing (designer's call).
- A message template: rule, server, application and environment when there is one, the value, and a link to the
  dashboard. No log lines (anti-goal).
- Grafana reaches `api.telegram.org` over the `edge` network (to verify on both servers before relying on it).
- Whether Cloudflare's existing "APIs never cached" rule should list `telemetry.` too is the builder's call (answers
  to requests with an `Authorization` header are not cached by default).

### 6. Documentation and settings

- A new `docs/monitoring.md`: what each dashboard shows, the alerts and how to tune them, the settings, and setting
  up Telegram (BotFather, finding the chat id, `ygg vars set`). `docs/hosts.md`, `docs/setup.md` and the README link
  to it where they mention monitoring.
- `env/platform.env.example` gets every new setting with a comment. CHANGELOG under `[Unreleased]`.

### 7. Testing

- Unit tests in `scripts/` in the repository's style: the Compose file, the provisioning files and the Traefik
  routes for both hosts and for a single machine (with and without the remote and Telegram settings); the
  dashboards and rules parse and use only data sources and variables that exist; `prometheus-static.yml` stays in
  step with the catalog (an existing rule).
- The status API's metrics endpoint: tests in `status/tests/` (each status, the labels, port 8081 only, the refresh
  time), and `docs/status-api.md` documents it.
- A live check before release (builder's call how): the collector's metrics on a rootless engine, the telemetry
  route answering reads with the password and refusing writes and missing passwords, a test alert reaching Telegram.

## The owner's steps after merging

1. Create the bot with @BotFather, send it a message, read the chat id.
2. On the Application Server: `TELEMETRY_USERS`, `TELEMETRY_WATCHDOG_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   in the store; `platform.sh up`.
3. On the DevOps Server: the `TELEMETRY_REMOTE_*`, `TELEMETRY_LOCAL_NAME`, `TELEGRAM_*` settings; `platform.sh up`.
4. Send a test notification from Grafana's contact point page.

The Application Server goes first, so the DevOps Server's remote data sources have something to reach.

## Left to the builder

Everything marked (builder's call) above, and: the order of the pull requests (the collector alone is useful and
could come first), the panel layouts, query details, the exact message template, and whether a change touches
`yggdrasil.yml` (if it does, the owner merges that pull request).
