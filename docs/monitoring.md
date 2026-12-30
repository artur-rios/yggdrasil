# Monitoring: dashboards and alerts

Each server runs its own Prometheus, Loki, Alloy and Grafana ([hosts.md](hosts.md)). On top of them the platform
provisions, from git, eight Grafana dashboards, the alert rules and an optional Telegram contact point. One Grafana
(the DevOps Server's, `grafana-dev.<DOMAIN>`) can read both servers, so one browser tab answers: is a server running
hot, are the applications failing, what do the logs say, and is anything firing.

Design and decisions: [the design](superpowers/specs/2026-12-08-monitoring-dashboards-design.md).

## What is collected

| What | By | Where it shows |
|---|---|---|
| The host's CPU, memory, filesystems, disk I/O, network, load and pressure | node-exporter | Overview, Servers |
| CPU and memory of every user and every container, in every user's rootless engine | cAdvisor, read from the cgroups | Servers |
| Which uid is which user | `yggdrasil_user_info`, written from the host's `/etc/passwd` | Servers |
| Platform container names (stack, service, environment) | the `containers` job, through its own read-only socket proxy | Servers |
| Each application's status (up, degraded, down, unknown, stopped, not deployed), whatever its kind | the status API's `GET /internal/metrics` ([status-api.md](status-api.md#get-internalmetrics-port-8081)) | Overview, Application errors, rules |
| Requests and 5xx answers per application and environment | Traefik's router metrics | Overview, Application errors, rules |
| Logs | Alloy, as before | Logs, Application errors, rules |
| Reachability of the viewer's Grafana | the blackbox exporter, the `watchdog` job | the watchdog rule |

## Dashboards

They are in the Grafana folder `yggdrasil`, provisioned and read-only: change a file under
[platform/grafana/dashboards/](../platform/grafana/dashboards) and `platform.sh up`, not the UI. Each refreshes every
minute. The four original dashboards (Overview, Servers, Application errors, Logs) link to each other, carrying the
server, environment and application along; the four added later link back to some of them (see the table), and none
of the original four links to them. The Overview is Grafana's home page.

| Dashboard | Shows |
|---|---|
| **Overview** | The page to leave open. The alert list (firing and pending, both servers), then one row per selected server: CPU, memory used, fullest filesystem and load per CPU as tiles with thresholds, the production applications and their status, the 5xx rate and the error log lines of the last hour |
| **Servers** | One row per selected server: CPU by mode, memory, disk space per filesystem, disk I/O, network, load and pressure; CPU and memory by user and by container (top 10, as graphs and as tables) |
| **Application errors** | One server at a time, with filters for environment and application: request rate, 5xx rate and ratio, status, error log lines per stack, the applications' own API metrics (request rate by status class, p95 latency, the routes with most 5xx) and the error lines |
| **Logs** | One server, with filters for environment, application, level and a free-text search: the matching lines and their volume by level |
| **ASP.NET Core** | One server, with filters for environment and application: the .NET request metrics every API exports: request duration (percentiles), error rate (4xx and 5xx), current connections and requests, total requests, total unhandled exceptions, the share of requests secured (HTTPS) and the HTTP protocol, and the top 10 requested and top 10 exception endpoints. Links to Overview and Servers. Vendored, see below |
| **ASP.NET Core endpoint** | The same metrics for one route and method (duration, error rate, unhandled exceptions, status codes, secured share, protocol), across the selected environments and applications (both multi-select). Links to Overview, Servers and ASP.NET Core. Vendored, see below |
| **Traefik** | One server: the proxy's requests, status codes, latency, entry points, services and open connections. Links to Overview and Servers. Vendored, see below |
| **Jenkins** | One server, in rows: Now (up, uptime, version, nodes, plugins, executors, queue), Builds (failing and unstable job counts, every job's last result with failing jobs first and multibranch names decoded, builds and success ratio over time), Queue and timings, Nodes, JVM. Links to Overview, Application errors and Logs. Original to yggdrasil |

The **server** selector lists the servers by name (`TELEMETRY_LOCAL_NAME`, `TELEMETRY_REMOTE_NAME`). Overview and
Servers take several at once and repeat their rows, so both servers sit side by side; Application errors and Logs
show one at a time (a link from the Overview carrying both opens the first). With no remote settings the selector has
only this server and everything works.

### Vendored dashboards

The two ASP.NET Core dashboards come from [microsoft/aspire-samples](https://github.com/microsoft/aspire-samples) and
the Traefik dashboard from [traefik/traefik](https://github.com/traefik/traefik), all under the MIT licence. They keep
their upstream panels and `schemaVersion` (Grafana migrates them on load). What changed: their data sources follow the
`server` selector (one server at a time), they have new `yggdrasil-` uids, ASP.NET Core's job and instance pickers
became environment and application (every API is scraped under the one job `catalog`), and a dead self-link was
dropped. The commits, links, licences and the full list of changes are in
[THIRD-PARTY-NOTICES.md](../platform/grafana/dashboards/THIRD-PARTY-NOTICES.md). The Jenkins dashboard is not
vendored; each point of its success ratio is the share of builds that succeeded in that graph interval (`$__rate_interval`), not over the whole time range.

### Error levels

The stacks log with Serilog's JSON formatter, whose `Level` Alloy turns into the Loki label `level`. A line is an
error when its level matches `(?i)(error|fatal|critical)`: `Error`, `Fatal`, `error` and so on. The Errors and Logs
panels and the error-log rule use that match. An application that logs plain text, or another word for its levels,
shows no error lines and never alerts on them; its 5xx answers and its status still count.

### Known limits

- **Top containers of other engines.** Only the platform's own containers (the engine of the user running
  `platform.sh`) have their names. Containers of other users' engines (builds in `ci`, AI sessions in `dev`) show as
  `<user>/<first 12 characters of the id>`; for `ci` the useful answer is "builds".
- **A host without the status API** (the DevOps Server runs no `apps` profile) reads
  [prometheus-static.yml](../platform/prometheus/prometheus-static.yml) instead, so "Application down" covers the
  platform components listed there whether or not the host's profiles run them. On today's DevOps Server, which runs
  them all, that is exact. Keep the file in step with the catalog.
- **A server restart** can show a short `uid <n>` series beside a user's name for the minute before the user map is
  first read.

## Alerts

Grafana-managed rules, provisioned from git and evaluated every minute. The viewer evaluates them for both servers;
each rule's title carries the server's name (`CPU (devops)`). The thresholds are constants at the top of
[scripts/telemetry_config.py](../scripts/telemetry_config.py): change one, and `platform.sh up` re-renders the rules.

| Rule | Fires when | Constants |
|---|---|---|
| **CPU** | the whole machine is above 90% for 15 minutes (a user at its cap is not an alert) | `CPU_PERCENT`, `CPU_FOR` |
| **Memory** | available memory is below 10% for 10 minutes | `MEMORY_AVAILABLE_PERCENT`, `MEMORY_FOR` |
| **Disk** | a real filesystem (one on a disk, not one the engines mount) is above 85% for 15 minutes | `DISK_PERCENT`, `DISK_FOR` |
| **Application down** | a production application of any kind is down in the status API's metrics for 5 minutes; or a platform component is, from the status API or, on a host without one, from its scrape target | `DOWN_FOR` |
| **Application degraded** | a production application **or a platform component** is degraded for 15 minutes | `DEGRADED_FOR` |
| **Application errors** | more than 5% of a production application's requests were answered 5xx over 10 minutes, with at least 20 requests | `ERRORS_PERCENT`, `ERRORS_WINDOW`, `ERRORS_MIN_REQUESTS` |
| **Application error logs** | a production application logged more than 50 error lines in 10 minutes | `ERROR_LINES`, `ERROR_LINES_WINDOW` |
| **Status API stale** | the status API's last completed refresh is older than 120 seconds | `STATUS_STALE_SECONDS` |
| **Status API down** | for 5 minutes, any of: Prometheus cannot reach the status API; the API answers but is not ready (`yggdrasil_status_ready 0`, before its first refresh); or the catalog job has no targets at all (Prometheus started while the API was unreachable, so its service discovery gave nothing). Without it, no application alert could fire. A host without a status API (the DevOps Server, whose catalog job is the static file) never matches | `STATUS_DOWN_FOR` |
| **Telemetry unreachable** | the other server's Prometheus or Loki has not answered for 5 minutes (viewer only) | `TELEMETRY_FOR` |
| **Watchdog** | the viewer's Grafana has not answered for 5 minutes (watched only) | `WATCHDOG_FOR` |

"Production" means the environments that are neither `onDemand` nor in `ports` mode in the catalog. Alert messages
name the server, application, environment, condition and a link to the Overview, and never a log line.

While the other server is unreachable its rules keep their last state (a firing alert stays firing), and only
**Telemetry unreachable** fires, after 5 minutes.

On an installation with no second server (a single machine) the watchdog and Telemetry unreachable do not exist.

## The three roles

The settings decide what a host does, so `platform.sh` has no role setting of its own.

| Role | Settings | Its Grafana gets |
|---|---|---|
| **Viewer** (the DevOps Server) | `TELEMETRY_REMOTE_*` | The dashboards, both servers' data sources, the full rule set for both servers |
| **Watched** (the Application Server) | `TELEMETRY_USERS` | The dashboards (this server's data only), and only the watchdog rule when `TELEMETRY_WATCHDOG_URL` is set. The viewer evaluates the rest, so nothing reaches Telegram twice |
| **Single machine** | neither | The dashboards and the full rule set for its own data; no watchdog |

Both `TELEMETRY_USERS` and the `TELEMETRY_REMOTE_*` settings on one host is refused, and so is a name used for both
servers. The renderer stops `platform.sh` with `telemetry: <reason>` and starts nothing.

Data sources are named by key, `Prometheus (local)`, `Loki (local)`, `Prometheus (remote)` and `Loki (remote)`
(Grafana deletes a provisioned data source by name only: its `deleteDatasources` list takes a name and an
organisation, in 13.4 as in 12.1). The server names appear in the server selector, the rule titles and the `server`
label.

What a render leaves out is deleted at the next `platform.sh up`: change a host's role, or unset Telegram, and Grafana
drops the rules, the remote data sources, the Telegram contact point, the template and the policy that no longer
apply.

**Known:** after renaming a server (`TELEMETRY_LOCAL_NAME`), the old rule instances can fire once more with their
annotations unexpanded before they are gone. With Telegram set that is one odd message and its resolution.

## Settings

All in the `platform` scope of the variables store ([variables.md](variables.md)), or in `platform.env`. The template
is [env/platform.env.example](../env/platform.env.example).

| Setting | Role | Meaning |
|---|---|---|
| `TELEMETRY_LOCAL_NAME` | any | This server's name in Grafana: a lowercase letter, then up to 19 lowercase letters, digits and dashes. Default `local`. Example `devops` |
| `TELEMETRY_REMOTE_NAME` | viewer | The other server's name, by the same rule and not the local one's. Default `remote`. Example `apps` |
| `TELEMETRY_REMOTE_URL` | viewer | `https://telemetry.<DOMAIN>` of the Application Server |
| `TELEMETRY_REMOTE_USER` | viewer | The basic-auth user, `grafana` below |
| `TELEMETRY_REMOTE_PASSWORD` | viewer | Its password, **secret**, letters and digits only (bash reads it). Grafana gets it from its environment; it is never written to a file |
| `TELEMETRY_USERS` | watched | The htpasswd line(s) that open the route `telemetry.<DOMAIN>`. The route exists only when this is set |
| `TELEMETRY_WATCHDOG_URL` | watched | The viewer's Grafana health URL, `https://grafana-dev.<DOMAIN>/api/health`; the watched host cannot know the viewer's `PLATFORM_HOST_SUFFIX` |
| `TELEGRAM_BOT_TOKEN` | any | The bot's token, **secret**. Set both Telegram settings or neither |
| `TELEGRAM_CHAT_ID` | any | The chat the bot writes to: a number (`-100...` for a group) or `@channel` |
| `PIPELINE_TELEGRAM_CHAT_ID` | Jenkins host | Optional. Where Jenkins' build notices go ([setup.md](setup.md#build-notices)): this chat, else `TELEGRAM_CHAT_ID`'s; `off` for none |

Empty Telegram settings provision no contact point: alerts then show only in Grafana. Without Telegram, the
notification policy is Grafana's default, and changes made to it in the UI do not survive a restart.

### The telemetry route

On a host with `TELEMETRY_USERS`, Traefik answers `https://telemetry.<DOMAIN>` behind basic auth and
`secure-headers`, and routes only the read endpoints Grafana needs: Prometheus' query, query_range, series, labels,
label values, metadata and build info, and Loki's query, query_range, labels, label values, series, index stats and
volume. Everything else, Loki's push and delete, Prometheus' admin and write APIs and every UI, is `404`; no password
is `401`. `*.<DOMAIN>` already points at the Application Server through Cloudflare, so the name needs no DNS record.

### Making the password

On the Application Server:

```bash
htpasswd -nB grafana
```

It asks for the password twice (use letters and digits only: the DevOps Server's `TELEMETRY_REMOTE_PASSWORD` is read
by bash) and prints `grafana:<hash>`. That line is `TELEMETRY_USERS`; the user and the password are the viewer's
`TELEMETRY_REMOTE_USER` and `TELEMETRY_REMOTE_PASSWORD`. To store it, let the shell put the line in the assignment:

```bash
ygg vars set platform "TELEMETRY_USERS=$(htpasswd -nB grafana)"
```

The store keeps a `$` as written ([variables.md](variables.md#values-the-store-refuses)), and the double quotes only
keep the shell from splitting the line. In `platform.env`, by contrast, the line is single-quoted
(`TELEMETRY_USERS='grafana:$2y$05$...'`), as `TRAEFIK_DASHBOARD_USERS` is.

## Telegram

1. In Telegram, talk to **@BotFather**: `/newbot`, a name, a user name. It gives the bot's token.
2. Send the new bot a message (or add it to a group and write there).
3. Read the chat id, without leaving the token in the shell's history:

   ```bash
   read -rs TOKEN
   curl -s "https://api.telegram.org/bot$TOKEN/getUpdates" | jq '.result[].message.chat.id'
   unset TOKEN
   ```

   Paste the token at the silent prompt. This uses `jq`; without it, drop the `| jq ...` and read `"chat":{"id":...}`
   in the raw output. A group's id is negative. For a channel, the bot must be an administrator, the id is under
   `.channel_post.chat.id` instead (or use `@channel`).
4. On **both servers**, store the two settings; `-` reads the token from a hidden prompt:

   ```bash
   ygg vars set platform TELEGRAM_BOT_TOKEN=-
   ygg vars set platform TELEGRAM_CHAT_ID=<id>
   ```

The default policy sends every alert to Telegram, firing and resolved, grouped by rule and server, and repeats every
4 hours while firing (`REPEAT_INTERVAL`). On the DevOps Server the same bot also carries Jenkins' build notices
([setup.md](setup.md#build-notices)); `PIPELINE_TELEGRAM_CHAT_ID` sends them to a chat of their own. Telegram's web or desktop app shows the pop-ups; Grafana has no browser
notifications of its own.

## Rollout

The Application Server goes first, so the viewer's remote data sources have something to reach. Example: the DevOps
Server is the viewer (`devops`) and the Application Server is watched (`apps`).

1. **Application Server**: the `TELEMETRY_USERS`, `TELEMETRY_WATCHDOG_URL` (`https://grafana-dev.example.com/api/health`),
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` settings, then `scripts/platform.sh up`.
2. **DevOps Server**: `TELEMETRY_LOCAL_NAME=devops`, `TELEMETRY_REMOTE_NAME=apps`,
   `TELEMETRY_REMOTE_URL=https://telemetry.example.com`, `TELEMETRY_REMOTE_USER=grafana`,
   `TELEMETRY_REMOTE_PASSWORD`, and the same two Telegram settings, then `scripts/platform.sh up`.
3. **Check that Grafana passes Cloudflare.** In `https://grafana-dev.<DOMAIN>`, Connections, Data sources:
   `Prometheus (remote)` and `Loki (remote)`, **Save & test**. Both must say the data source is working. If Cloudflare
   challenges Grafana (a challenge page, a 403), stop and ask the owner: letting the DevOps Server past the origin lock
   ([hosts.md](hosts.md#the-origin-lock)) is the owner's decision.
4. **Send a test notification**: Alerting, Contact points, `telegram`, Test. A message must arrive in the chat.

`platform.sh up` renders the provisioning into parts, each a directory named by its content:
`<secrets>/telemetry/grafana-<hash>`, `prometheus-<hash>` and `textfile-<hash>`. A service is recreated only when its
own part changes, so a Grafana-only change (a dashboard, a threshold, a server name, Telegram) recreates only
Grafana. Older parts are removed after a successful `up`. `up --last-good` reads `<secrets>/last-good/telemetry`
([variables.md](variables.md)). Grafana keeps a dashboard that a later render no longer has (the provider has
`disableDeletion`): a dashboard removed from the repository stays in Grafana, so delete it by hand. After
`up --last-good` from an older copy, the next normal `up` provisions the current dashboards again.

## Upgrading

- **From 0.15.0: delete the dashboards you imported by hand** (ASP.NET Core 19924, Traefik 17346, Jenkins 9964) once
  the shipped ones appear in the folder `yggdrasil`. They are not provisioned, so Grafana keeps them otherwise. The
  first `platform.sh up` also recreates Grafana, Prometheus and node-exporter once, because their mounts move to the
  parts' paths; later `up`s recreate only what changed.
- **Data sources were renamed.** The provisioned data sources are now `Prometheus (local)` and `Loki (local)` (uids
  `prometheus-local` and `loki-local`; `... (remote)` on a viewer). The old `Prometheus` and `Loki` (uids `prometheus`
  and `loki`) are deleted by the first `platform.sh up`, so a dashboard imported earlier from grafana.com shows
  "data source not found". The shipped dashboards replace those imports (see above).
- **`platform.sh <command> --last-good` needs a saved tree.** Run one `platform.sh up` from the store after upgrading,
  so a telemetry tree is saved with the last good settings; until then `--last-good` stops with an error.

## Tuning and troubleshooting

- A rule too noisy: raise its constant in `telemetry_config.py` (the table above), run the tests of
  `scripts/test_telemetry_config.py`, and `platform.sh up`.
- A dashboard: edit its JSON under `platform/grafana/dashboards/`. The server variable is filled in by the renderer;
  `scripts/test_dashboards.py` checks that every query uses a data source and variable that exist.
- `platform.sh up` stops with `telemetry: ...`: the message names the setting. Nothing was started.
- "Telemetry unreachable" firing: the Application Server's Prometheus or Loki is down, its route is not up, or the
  password differs from `TELEMETRY_USERS`. Try `curl -u grafana https://telemetry.<DOMAIN>/api/v1/status/buildinfo`.
- No Telegram message: the bot has not been sent a message, the chat id is wrong, or Grafana cannot reach
  `api.telegram.org`; the contact point's Test says which.
