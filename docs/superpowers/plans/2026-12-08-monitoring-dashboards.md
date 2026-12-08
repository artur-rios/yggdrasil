# Monitoring dashboards and alerts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Host and container resource metrics, every application's health as metrics, one Grafana reading both
servers, four provisioned dashboards, and alerts to Telegram.

**Architecture:** Three new collectors (node-exporter, cAdvisor, blackbox exporter) and a container-name discovery
job feed each host's Prometheus; the status API publishes its probe results on its internal port. A new renderer,
`scripts/telemetry_config.py`, turns the platform's settings and the catalog into Grafana's whole provisioning tree
(data sources, dashboards, alert rules, Telegram) plus two small Prometheus inputs, the way `traefik_config.py`
renders Traefik's file; `platform.sh` publishes it to `<secrets>/telemetry/`. The Application Server exposes its
Prometheus and Loki read APIs at `telemetry.<DOMAIN>` behind basic auth.

**Tech Stack:** Docker Compose, Prometheus 3.5, Grafana 12.1 provisioning (YAML and dashboard JSON), Loki 3.5,
Traefik 3.6 labels, Python 3 + PyYAML + unittest (`scripts/`), C# / ASP.NET Core / xUnit (`status/`), bash.

**Spec:** `docs/superpowers/specs/2026-12-08-monitoring-dashboards-design.md`

## Global Constraints

- Images, pinned by version as the platform's monitoring images are: `prom/node-exporter:v1.9.1`,
  `gcr.io/cadvisor/cadvisor:v0.52.1`, `prom/blackbox-exporter:v0.27.0`. Each verified on this machine's rootless
  engine on 2026-12-08 (node-exporter and cAdvisor) with the mounts and flags given in Task 2.
- New settings, exactly these names: `TELEMETRY_LOCAL_NAME`, `TELEMETRY_REMOTE_NAME`, `TELEMETRY_REMOTE_URL`,
  `TELEMETRY_REMOTE_USER`, `TELEMETRY_REMOTE_PASSWORD` (secret), `TELEMETRY_USERS` (htpasswd form),
  `TELEMETRY_WATCHDOG_URL`, `TELEGRAM_BOT_TOKEN` (secret), `TELEGRAM_CHAT_ID`. All optional.
- Server names (`TELEMETRY_LOCAL_NAME`, `TELEMETRY_REMOTE_NAME`) match `^[a-z][a-z0-9-]{0,19}$`; the local one
  defaults to `local`. `TELEMETRY_REMOTE_PASSWORD` letters and digits only (the setup docs' rule for passwords
  `platform.sh` reads). `TELEMETRY_REMOTE_URL` and `TELEMETRY_WATCHDOG_URL` start with `https://`.
- Data source uids: `prometheus-local`, `loki-local`, `prometheus-remote`, `loki-remote`. Dashboards reference
  `prometheus-${server}` and `loki-${server}`, `server` being a custom variable whose values are `local` and
  `remote` and whose texts are the two names.
- Thresholds (spec §4), constants at the top of `telemetry_config.py`: CPU > 90% for 15m; memory available < 10%
  for 10m; filesystem > 85% for 15m; application down for 5m; degraded for 15m; 5xx ratio > 5% over 10m with at
  least 20 requests; more than 50 error log lines in 10m; status API refresh older than 120 s, or its target down
  for 5m; telemetry unreachable for 5m; watchdog failing for 5m. Telegram repeat interval 4h, grouped by
  `alertname` and `server`.
- "Production" in rules means an environment of the catalog that is not `onDemand` and not `mode: ports` (today
  `production`), read from `catalog.yaml`, never a hard-coded id.
- No secret is ever written into a rendered file: Grafana reads `$TELEGRAM_BOT_TOKEN` and
  `$TELEMETRY_REMOTE_PASSWORD` from its environment (Grafana expands `$NAME` and `${NAME}` in provisioning YAML, and
  turns `$$` into a literal `$`). Grafana 12.1 expands only some fields (verified live on 2026-12-08 in Task 3):
  data sources, contact points, rule titles and rule labels. There the renderer writes each literal `$` as `$$`; rule
  queries, annotations and notification templates are not expanded and keep a single `$` (PromQL's
  `label_replace(..., "$1", ...)` included). The two secret references are the only expanded `$`. Alert templates use
  `.Labels`, never `$labels`. Dashboard JSON is not expanded and keeps `${server}` as it is.
- Telegram messages carry rule, server, application, environment, value and a dashboard link; never a log line.
- Tests: Python, `scripts/test_<topic>.py`, names `test_given_..._when_..._then_...`; C#, Given_When_Then
  (`GivenX_WhenY_ThenZ`). Run Python ones from `scripts/` with
  `PATH=~/.venvs/yggdrasil/bin:$PATH python3 -m unittest test_<file> -v`; the status API with
  `dotnet test status/` (or `ci-check` for the status check if the local SDK differs).
- Commits: lowercase Conventional Commits, subject ≤ 50 characters, body at 72 saying why, ending with the
  `Claude-Session` line of this session. One pull request into `develop` for the whole plan.

## Review Focus

1. **A host with none of the new settings** (both servers until the owner sets them) comes up as before plus the
   collectors: no telemetry route, no remote data sources, no Telegram, the full rule set on its own data, Grafana
   starting cleanly. Pinned in Task 3 (`test_given_no_telemetry_settings_...`) and Task 6.
2. **`--last-good`** must start with the telemetry tree the last good `up` published, without rendering. Pinned in
   Task 4 (`test_given_last_good_when_up_then_the_saved_telemetry_tree_is_used`).
3. **A stopped on-demand environment** never fires "down" or "degraded", and a platform component a host does not
   run (Jenkins on the Application Server) never fires "down". Pinned in Task 1 (the `on_demand` label) and Task 6
   (the rule expressions).
4. **The status API before its first refresh** answers `/internal/metrics` with `yggdrasil_status_ready 0` and no
   application series, not `503` (which would read as the status API being down). Pinned in Task 1.
5. **Dollar signs.** A literal `$` in a field Grafana expands (a data source, a contact point, a rule's title or
   labels) that is not written `$$` becomes an empty environment variable; a `$$` in a field it does not expand (a
   rule's query) reaches Prometheus as `$$`, and the rule silently matches nothing; a password containing `$` would
   be mangled by bash. Pinned in Task 3
   (`test_given_any_settings_when_rendered_then_every_dollar_in_provisioning_is_doubled_but_the_two_references`)
   and the password rule.

---

### Task 1: The status API publishes application health as metrics

**Files:**
- Create: `status/src/Yggdrasil.Status/Api/HealthMetrics.cs`
- Modify: `status/src/Yggdrasil.Status/Api/Endpoints.cs` (map `/metrics` in `internalApi`)
- Test: `status/tests/Yggdrasil.Status.Tests/HealthMetricsTests.cs`, `status/tests/Yggdrasil.Status.Tests/ApiTests.cs`
- Modify: `catalog.yaml` (the `status` application: `metrics: status:8081`, `metricsPath: /internal/metrics`),
  `docs/status-api.md` (a `GET /internal/metrics` section beside `/internal/prometheus/targets`)

**Interfaces:**
- Produces: `public static class HealthMetrics { public const string ContentType = "text/plain; version=0.0.4; charset=utf-8"; public static string Render(HostStatus? snapshot); }`
- Produces (metric contract, used by Tasks 5 and 6):
  - `yggdrasil_status_ready` gauge, `0` before the first refresh, `1` after.
  - `yggdrasil_status_last_refresh_timestamp_seconds` gauge: `GeneratedAt` as Unix seconds (absent before the first refresh).
  - `yggdrasil_application_status{system,app,kind,environment,on_demand,status}` gauge: for each application, one
    series per status value `up|degraded|down|not_deployed|unknown|stopped`, `1` for its current status and `0`
    for the others. `kind` lower-case (`api|web|worker|platform`), `on_demand` `"true"|"false"` from the
    environment's `EnvironmentSummary.OnDemand`.
  - A platform component is emitted **once**, without the `environment` and `on_demand` labels, with its status in
    the first environment that is not on demand (else the first environment), because it serves the whole host.

- [ ] **Step 1: Write the failing tests in `HealthMetricsTests.cs`**
  - `GivenNoSnapshot_WhenRendered_ThenOnlyNotReady`: output is exactly `yggdrasil_status_ready 0` plus its `# HELP`/`# TYPE` lines; no `yggdrasil_application_status`.
  - `GivenAnApplicationDown_WhenRendered_ThenItsDownSeriesIsOneAndTheOthersZero`: for heimdall-api in production,
    `yggdrasil_application_status{system="heimdall",app="heimdall-api",kind="api",environment="production",on_demand="false",status="down"} 1`
    and the five other statuses `0`.
  - `GivenAnOnDemandEnvironment_WhenRendered_ThenItsSeriesSayOnDemandTrue`.
  - `GivenAPlatformComponentInThreeEnvironments_WhenRendered_ThenOneSetWithoutEnvironment` and its status comes from
    the non-on-demand environment even when an on-demand one says `stopped`.
  - `GivenASnapshot_WhenRendered_ThenReadyAndTheRefreshTimeAreGiven` (`yggdrasil_status_last_refresh_timestamp_seconds 1765200000` for a `GeneratedAt` of 2025-12-08T13:20:00Z).
  - `GivenALabelValueWithAQuoteOrBackslash_WhenRendered_ThenItIsEscaped` (exposition-format escaping of `\`, `"`, newline).
  Build snapshots with the existing builders in `Fakes.cs` / `SnapshotBuilderTests.cs`.
- [ ] **Step 2: Run them to see them fail**
  Run: `dotnet test status/ --filter FullyQualifiedName~HealthMetricsTests`. Expected: build error, `HealthMetrics` not defined.
- [ ] **Step 3: Implement `HealthMetrics.Render(HostStatus? snapshot)`** in `HealthMetrics.cs`: a `StringBuilder`,
  `# HELP`/`# TYPE gauge` once per metric, series sorted by system, app, environment as the snapshot orders them;
  status names via a switch on `StatusLevel` (`NotDeployed` → `not_deployed`).
- [ ] **Step 4: Run them to see them pass.** Same command. Expected: PASS.
- [ ] **Step 5: Write the failing API tests in `ApiTests.cs`**
  - `GivenThePublicPort_WhenGettingMetrics_Then404` (`/internal/metrics` on 8080).
  - `GivenTheInternalPort_WhenGettingMetrics_ThenTheExpositionFormatWithoutAToken`: 200, `Content-Type` equal to `HealthMetrics.ContentType`, body contains `yggdrasil_status_ready 1`.
  - `GivenTheInternalPortBeforeTheFirstRefresh_WhenGettingMetrics_Then200NotReady` (not 503).
- [ ] **Step 6: Map `internalApi.MapGet("/metrics", (StatusSnapshotStore store) => Results.Text(HealthMetrics.Render(store.Current), HealthMetrics.ContentType))`.**
- [ ] **Step 7: Run the whole status test suite.** `dotnet test status/`. Expected: all pass (the targets test keeps its count: it reads the test fixture catalog, not `catalog.yaml`).
- [ ] **Step 8: Catalog and docs.** Add `metrics`/`metricsPath` to the `status` entry of `catalog.yaml`; document the endpoint and the metric contract above in `docs/status-api.md`. Run `python3 -m unittest test_catalog -v` in `scripts/`. Expected: PASS.
- [ ] **Step 9: Commit** `feat: publish application health as metrics`.

### Task 2: Collectors and container names in each host's Prometheus

**Files:**
- Modify: `platform/compose.yml` (services `node-exporter`, `cadvisor`, `blackbox`, `prometheus-docker-proxy`; network `prometheus-docker`; Prometheus mounts)
- Modify: `platform/prometheus/prometheus.yml`, `platform/prometheus/prometheus-static.yml`
- Create: `platform/prometheus/blackbox.yml`
- Modify: `catalog.yaml` (platform components `node-exporter`, `cadvisor`, `blackbox` in the `yggdrasil` system)
- Test: `scripts/test_collectors.py` (new), `scripts/test_socket_proxies.py` (the new proxy)

**Interfaces:**
- Consumes: nothing.
- Produces (used by Tasks 5 and 6):
  - node-exporter's `node_*` metrics, `job="catalog"`, `app="node-exporter"`.
  - cAdvisor's `container_cpu_usage_seconds_total` and `container_memory_working_set_bytes` only, each with
    `uid` (from `/user.slice/user-<uid>.slice`) and, for a container, `container_id` (the 64-hex id of
    `docker-<id>.scope`); series for `id="/"` and `id="/system.slice"` kept with neither label; every other cgroup
    dropped.
  - `yggdrasil_user_info{uid,user} 1` from node-exporter's textfile collector (file written by Task 4).
  - `yggdrasil_container_info{container_id,container,stack,service,environment} 1`, one per container of the
    platform's own engine, from job `containers`.
  - Job `watchdog`: blackbox `http_2xx` probes of the targets in `/etc/prometheus/telemetry/watchdog.json` (written
    by Task 3, empty list when unset), producing `probe_success{instance=<url>}`.

- [ ] **Step 1: Write the failing tests in `scripts/test_collectors.py`** (static, reading `compose.yml` and both Prometheus files with PyYAML, like `test_platform_names.py`):
  - `test_given_node_exporter_when_read_then_it_reads_the_hosts_proc_and_the_network_of_pid_1`: mounts `/proc:/host/proc:ro`, `/proc/1/net:/host/proc/net:ro`, `/sys:/host/sys:ro`, `/:/host/root:ro,rslave`, the telemetry textfile directory; flags `--path.procfs=/host/proc`, `--path.sysfs=/host/sys`, `--path.rootfs=/host/root`, `--no-collector.netdev.netlink`, `--collector.textfile.directory=...`.
  - `test_given_cadvisor_when_read_then_it_reads_every_cgroup_without_a_socket`: `cgroup: host`, `/sys:/sys:ro`, `/:/rootfs:ro`, no Docker socket, `--docker_only=false`, `--housekeeping_interval=15s`, the `--disable_metrics` list of the spike (advtcp,cpu_topology,cpuset,hugetlb,memory_numa,percpu,process,referenced_memory,resctrl,sched,tcp,udp,disk,diskIO).
  - `test_given_each_collector_when_read_then_it_is_only_on_the_telemetry_network_and_read_only`.
  - `test_given_both_prometheus_files_when_read_then_they_have_the_same_jobs_but_discovery`: jobs `catalog`, `containers`, `watchdog` in both; identical `metric_relabel_configs` on `catalog`.
  - `test_given_the_cadvisor_relabeling_when_applied_to_sample_ids_then_uid_and_container_id_are_set_and_the_rest_dropped`: apply the rules' regexes in Python to `/user.slice/user-1001.slice`, `/user.slice/user-1001.slice/user@1001.service/user.slice/docker-<64 hex>.scope`, `/`, `/system.slice`, `/system.slice/ssh.service`, `/user.slice/user-1001.slice/session-3.scope`; expect the labels or a drop as listed in Interfaces.
  - `test_given_the_static_file_when_compared_with_the_catalog_then_every_platform_component_with_metrics_is_listed` (the existing "keep the two in step" rule, now enforced).
  - In `test_socket_proxies.py`: the new `prometheus-docker-proxy` allows `GET` on `_ping`, `containers/json` and `networks` only, from `prometheus` only; add its client's requests (Prometheus' docker_sd: `/_ping`, `/containers/json`, `/networks`) to the "every request passes" table.
- [ ] **Step 2: Run them to see them fail.** `python3 -m unittest test_collectors test_socket_proxies -v`. Expected: FAIL (services missing).
- [ ] **Step 3: Add the services and jobs.**
  - The three collectors on `telemetry`, `restart: unless-stopped`, `logging: *logging`, `read_only: true`.
  - `prometheus-docker-proxy` from the `*socket-proxy` anchor on its own internal network `prometheus-docker`, Prometheus joining it.
  - Job `containers`: `docker_sd_configs` at `tcp://prometheus-docker-proxy:2375`, `scrape_interval: 60s`; relabel `__meta_docker_container_id` → `container_id`, name (without `/`) → `container`, `com.docker.compose.project` → `stack`, `.service` → `service`, `yggdrasil.environment` → `environment`; `__address__` set to `blackbox:9115`, `__metrics_path__` `/metrics`; `metric_relabel_configs` keep only `blackbox_exporter_build_info` and rename it to `yggdrasil_container_info` (one series per container: an info metric).
  - Job `watchdog`: `file_sd_configs` on `/etc/prometheus/telemetry/watchdog.json`, `metrics_path: /probe`, `params: {module: [http_2xx]}`, the usual blackbox relabeling to `blackbox:9115`.
  - Prometheus mounts `${YGG_TELEMETRY_DIR:?run through scripts/platform.sh}/prometheus:/etc/prometheus/telemetry:ro` (Task 4 sets the variable).
  - Catalog entries: `node-exporter` (health `http://node-exporter:9100/`, metrics `node-exporter:9100`), `cadvisor` (health `http://cadvisor:8080/healthz`, metrics `cadvisor:8080`), `blackbox` (health `http://blackbox:9115/-/healthy`, metrics `blackbox:9115`), each `kind: platform` with its `container`.
- [ ] **Step 4: Run them to see them pass**, plus `test_catalog`, `test_platform_names`, `test_edge`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: collect host and container usage`.

### Task 3: The telemetry renderer

**Files:**
- Create: `scripts/telemetry_config.py`
- Delete: `platform/grafana/provisioning/datasources/datasources.yml` (replaced by the rendered one)
- Test: `scripts/test_telemetry_config.py`

**Interfaces:**
- Consumes: `catalog.yaml` (environments, through `scripts/catalog.py`'s loader), `platform/grafana/dashboards/*.json` (Task 5; the renderer copies whatever is there, so this task works with none).
- Produces: CLI `python3 scripts/telemetry_config.py --out DIR [--catalog FILE] [--passwd FILE] [--dashboards DIR]`, settings from the environment; exit 2 with `telemetry: <reason>` on stderr for a settings error. Writes:
  - `DIR/grafana/provisioning/datasources/datasources.yml`
  - `DIR/grafana/provisioning/dashboards/yggdrasil.yml` (provider, folder `yggdrasil`, `allowUiUpdates: false`, path `/etc/grafana/dashboards`)
  - `DIR/grafana/provisioning/alerting/rules.yml`, and when Telegram is set `contact-points.yml`, `policies.yml`, `templates.yml`
  - `DIR/grafana/dashboards/*.json` (Task 5's files with the `server` variable filled)
  - `DIR/prometheus/watchdog.json` (`[]`, or one target group with `TELEMETRY_WATCHDOG_URL`)
  - `DIR/textfile/users.prom` (`yggdrasil_user_info{uid="1001",user="ygg"} 1` per account with uid 1000–59999 in `--passwd`)
  - Directories 755, files 644 (Grafana reads them as "other", like `jenkins-credentials.yaml`).
- Produces: `def role(settings: Mapping[str, str]) -> str` returning `"viewer"`, `"watched"` or `"single"`; `def servers(settings) -> list[tuple[str, str]]` returning `[("local", <local name>)]` plus `("remote", <remote name>)` for a viewer.

- [ ] **Step 1: Write the failing tests** (render into a temp directory, parse the YAML):
  - `test_given_no_telemetry_settings_when_rendered_then_single_with_local_sources_rules_and_no_telegram`.
  - `test_given_remote_settings_when_rendered_then_viewer_with_four_sources_and_rules_for_both_servers` (remote sources: `basicAuth: true`, `basicAuthUser`, `secureJsonData.basicAuthPassword: $TELEMETRY_REMOTE_PASSWORD`, URLs `<url>/` for Prometheus and Loki alike: one host routes both by path).
  - `test_given_telemetry_users_when_rendered_then_watched_with_no_resource_or_application_rules`.
  - `test_given_telemetry_users_and_a_watchdog_url_when_rendered_then_one_watchdog_rule_and_the_target_file`.
  - `test_given_remote_settings_and_telemetry_users_when_rendered_then_it_is_refused`.
  - `test_given_part_of_the_remote_settings_when_rendered_then_it_is_refused_naming_the_missing_ones`.
  - `test_given_a_telegram_token_without_a_chat_id_when_rendered_then_it_is_refused` (and the reverse).
  - `test_given_telegram_when_rendered_then_the_contact_point_reads_the_token_from_the_environment_and_policies_group_and_repeat`.
  - `test_given_an_invalid_server_name_or_http_url_or_a_password_with_a_dollar_when_rendered_then_it_is_refused`.
  - `test_given_any_settings_when_rendered_then_every_dollar_in_provisioning_is_doubled_but_the_two_references`.
  - `test_given_a_passwd_file_when_rendered_then_users_prom_lists_the_human_and_service_accounts_only`.
  - `test_given_the_catalog_when_rendered_then_production_rules_name_the_environments_that_are_not_on_demand`.
  - `test_given_a_dashboard_when_rendered_then_its_server_variable_lists_the_servers` (with a minimal fixture JSON).
  - Rules (one test each, on the rendered expressions and settings): CPU, memory, disk, application down (status metric `on_demand="false"`, any kind; platform components from the status metric or, where no status series exists for that app, `up{kind="platform"} == 0`), degraded, errors (5xx ratio from `traefik_router_requests_total` with routers mapped `<app>-<environment>(-…)?@docker`, and Loki error lines), status stale, telemetry unreachable (viewer only, `execErrState: Alerting`), watchdog (watched only). Each rule's `for`, threshold and `labels.server`.
- [ ] **Step 2: Run them to see them fail.** `python3 -m unittest test_telemetry_config -v`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `scripts/telemetry_config.py`.** Module docstring in `traefik_config.py`'s style listing every setting. Rule uids `<server>-<rule>`; folder `yggdrasil`; group `<server>` with `interval: 1m`; remote rules `execErrState: Error`, local `Error` too (an unreachable local Prometheus is the status API stale/target-down rules' job). The message template `yggdrasil.message`: `.Labels.alertname`, `.Labels.server`, `.Labels.app`, `.Labels.environment`, `.Annotations.summary`, `.GeneratorURL`/a dashboard link built from `https://grafana<PLATFORM_HOST_SUFFIX>.<DOMAIN>/`.
- [ ] **Step 4: Run them to see them pass.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: render grafana and alert provisioning`.

### Task 4: platform.sh publishes the telemetry tree; Grafana and the route use it

**Files:**
- Modify: `scripts/platform.sh` (render, publish, last-good, exports)
- Modify: `platform/compose.yml` (Grafana mounts and environment; Prometheus and Loki route labels; node-exporter textfile mount)
- Modify: `scripts/test_platform.py`
- Create: `scripts/test_telemetry_route.py`

**Interfaces:**
- Consumes: Task 3's CLI; Task 2's mounts of `${YGG_TELEMETRY_DIR}`.
- Produces: exported `YGG_TELEMETRY_DIR` (the live `<secrets>/telemetry` on `up`, a run-directory copy otherwise, `<secrets>/last-good/telemetry` with `--last-good`), `YGG_TELEMETRY_HASH` (sha256 over the tree's paths and contents), `YGG_TELEMETRY_ROUTE` (`true` when `TELEMETRY_USERS` is set, else `false`).

- [ ] **Step 1: Write the failing tests in `test_platform.py`**, following `render_traefik_config`'s tests:
  - `test_given_up_when_rendered_then_the_telemetry_tree_is_published_under_secrets_world_readable`.
  - `test_given_config_when_run_then_the_live_telemetry_tree_is_not_touched`.
  - `test_given_a_settings_error_when_up_then_it_stops_before_compose_and_keeps_the_live_tree`.
  - `test_given_a_store_when_up_then_last_good_holds_the_telemetry_tree`.
  - `test_given_last_good_when_up_then_the_saved_telemetry_tree_is_used` (no render: the renderer is not called).
  - `test_given_telemetry_users_when_up_then_the_route_is_enabled` / `..._not_set_..._disabled` (the fake docker logs `YGG_TELEMETRY_ROUTE` and `YGG_TELEMETRY_HASH`; add both lines to its script).
- [ ] **Step 2: Write the failing tests in `test_telemetry_route.py`** (static, reading `compose.yml`):
  - the Prometheus and Loki services carry `traefik.enable: ${YGG_TELEMETRY_ROUTE:-false}`, `traefik.docker.network: telemetry`, the `telemetry-auth` basic-auth middleware from `${TELEMETRY_USERS:-}` and `secure-headers@file`, host `telemetry.${DOMAIN}`, entry point `websecure`;
  - evaluating each router's `PathRegexp` in Python: allowed `/api/v1/query`, `/api/v1/query_range`, `/api/v1/series`, `/api/v1/labels`, `/api/v1/label/job/values`, `/api/v1/metadata`, `/api/v1/status/buildinfo`, `/loki/api/v1/query`, `/loki/api/v1/query_range`, `/loki/api/v1/labels`, `/loki/api/v1/label/app/values`, `/loki/api/v1/series`, `/loki/api/v1/index/stats`, `/loki/api/v1/index/volume`, `/loki/api/v1/index/volume_range`, `/loki/api/v1/status/buildinfo`; refused `/loki/api/v1/push`, `/api/v1/admin/tsdb/delete_series`, `/api/v1/write`, `/-/reload`, `/graph`, `/`, `/loki/api/v1/delete`; the Prometheus router allows `GET` and `POST`, Loki's `GET` only.
  - Grafana gets `TELEGRAM_BOT_TOKEN: ${TELEGRAM_BOT_TOKEN:-}`, `TELEGRAM_CHAT_ID: ${TELEGRAM_CHAT_ID:-}`, `TELEMETRY_REMOTE_PASSWORD: ${TELEMETRY_REMOTE_PASSWORD:-}`, mounts `${YGG_TELEMETRY_DIR}/grafana/provisioning:/etc/grafana/provisioning:ro` and `${YGG_TELEMETRY_DIR}/grafana/dashboards:/etc/grafana/dashboards:ro`, and the label `yggdrasil.telemetry-hash: ${YGG_TELEMETRY_HASH}`; Prometheus and node-exporter carry the same label.
- [ ] **Step 3: Run them to see them fail.** `python3 -m unittest test_platform test_telemetry_route -v`. Expected: FAIL.
- [ ] **Step 4: Implement.** In `platform.sh`, a `render_telemetry_config <directory>` beside `render_traefik_config`: settings from `$env_file` in the renderer's environment, `--passwd /etc/passwd` (`getent passwd` output into a temp file when `/etc/passwd` is not the source of accounts is the builder's call), render into a new directory, `chmod -R a+rX`. `up` swaps it into `<secrets>/telemetry` (render to `<secrets>/.telemetry.XXXXXX`, then rename the old one aside, rename the new one in, remove the old: never a half tree) after its checks, like `publish_traefik_config`; `bring_up` copies it into `last-good`. Other commands render into the run directory.
- [ ] **Step 5: Run them to see them pass**, then the whole `test_platform` file and `shellcheck scripts/platform.sh`. Expected: PASS, no findings.
- [ ] **Step 6: Commit** `feat: publish telemetry config and route`.

### Task 5: The four dashboards

**Files:**
- Create: `platform/grafana/dashboards/overview.json`, `servers.json`, `errors.json`, `logs.json`
- Test: `scripts/test_dashboards.py`

**Interfaces:**
- Consumes: the metric contracts of Tasks 1 and 2; Task 3 fills the `server` variable and copies the files.
- Produces: dashboard uids `yggdrasil-overview`, `yggdrasil-servers`, `yggdrasil-errors`, `yggdrasil-logs`; the overview is Grafana's home (`GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/etc/grafana/dashboards/overview.json` in Grafana's environment, added in this task with its test in `test_telemetry_route.py`'s Grafana test).

Panels are as spec §3 lists them. Decided here: the Servers "top consumers" panels use
`topk(10, sum by (uid, container_id) (rate(container_cpu_usage_seconds_total[5m])))` joined `* on(uid) group_left(user) yggdrasil_user_info` and `* on(container_id) group_left(container, stack, service) yggdrasil_container_info` (a left join that keeps unnamed containers: use `or` with the unjoined series); a container without a name shows `user/` plus the first 12 characters of its id. Errors map Traefik routers with `label_replace(..., "app", "$1", "router", "^(.+)-(<environments>)(-[a-z0-9-]+)?@docker$")`, `<environments>` written out from the catalog by Task 3's renderer when it copies the file (placeholder `__ENVIRONMENTS__` in the JSON). Logs: variables `environment`, `service` (Loki label values), `level` (multi, default all), `search` (textbox, `|= "$search"` only when non-empty: use a `|~ "(?i)$search"` filter, which matches everything when empty).

- [ ] **Step 1: Write the failing tests in `test_dashboards.py`**:
  - `test_given_each_dashboard_when_parsed_then_it_has_its_uid_title_and_a_server_variable`.
  - `test_given_each_panel_when_read_then_its_datasource_is_prometheus_or_loki_of_the_server_variable_or_grafanas_own`.
  - `test_given_each_link_when_read_then_it_targets_an_existing_dashboard_and_keeps_the_server_variable`.
  - `test_given_the_overview_when_read_then_it_has_an_alert_list_panel_showing_firing_and_pending_and_refreshes_every_minute`.
  - `test_given_each_query_when_read_then_it_uses_only_metrics_of_the_contract` (a list in the test: `node_*`, `container_cpu_usage_seconds_total`, `container_memory_working_set_bytes`, `yggdrasil_*`, `traefik_router_requests_total`, `up`, `probe_success`).
  - `test_given_the_dashboards_when_rendered_then_the_environments_placeholder_is_replaced` (through `telemetry_config.py`).
- [ ] **Step 2: Run them to see them fail.** Expected: FAIL (no files).
- [ ] **Step 3: Write the four JSON files** (schemaVersion of Grafana 12.1; build them in Grafana and export, then strip ids and set the uids above, or write them directly: builder's choice).
- [ ] **Step 4: Run them to see them pass**, and `test_telemetry_config`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: add the monitoring dashboards`.

### Task 6: Live check on this machine

No product files; proves Tasks 1–5 together on a rootless engine. Use a temporary directory under the scratchpad,
a Compose project name `ygg-telemetry-check`, ports above 1024, and remove everything afterwards.

- [ ] **Step 1:** Render a tree with `telemetry_config.py` for `single` (no settings) and bring up Prometheus, Grafana, Loki, node-exporter, cAdvisor and blackbox from `platform/compose.yml` (`docker compose -p ygg-telemetry-check ... up -d <services>` with the variables a real `platform.sh` run exports; the status API is not needed).
  Expected: `curl localhost:<grafana>/api/health` ok; Grafana's log has no `provisioning` error.
- [ ] **Step 2:** `curl -u admin:<test password> localhost:<grafana>/api/search?folderUIDs=...` lists the four dashboards; `/api/v1/provisioning/alert-rules` lists the single-host rules; Prometheus' `/api/v1/targets` shows node-exporter, cAdvisor, blackbox and the `containers` job up; `/api/v1/query?query=yggdrasil_user_info` has one series per account; a top-consumers query returns `dev`'s containers.
- [ ] **Step 3:** Render a `viewer` tree pointing at a second Prometheus/Loki pair on this engine behind a throwaway Traefik with basic auth (or skip the route and point the remote URLs straight at the second pair, and test the route rules with `test_telemetry_route.py` only: builder's call). Expected: the dashboards' server variable switches between both.
- [ ] **Step 4:** `docker compose -p ygg-telemetry-check down -v`; remove the temporary directory and the images pulled for the check. Record what was run and seen in the pull request.

### Task 7: Documentation, settings template, CHANGELOG, pull request

**Files:**
- Create: `docs/monitoring.md`
- Modify: `env/platform.env.example`, `docs/hosts.md` (link from the monitoring mentions and §1's diagram text), `docs/setup.md` (link where Grafana is set up), `README.md` (link), `CHANGELOG.md` (`[Unreleased]` → `### Added`), `docs/variables.md` if it lists the platform scope's keys
- Test: `scripts/test_templates.py` or the test that checks `env/platform.env.example` against `compose.yml`, if one exists (find it with `grep -ln platform.env.example scripts/test_*.py`)

- [ ] **Step 1:** `docs/monitoring.md`: the dashboards and what each shows; the alerts with their thresholds and where to tune them (`telemetry_config.py`'s constants); the three host roles table from the spec; every new setting; setting up Telegram (BotFather, sending the bot a message, reading the chat id from `https://api.telegram.org/bot<token>/getUpdates` without pasting the token into a shell history: `read -rs`), `ygg vars set platform TELEGRAM_BOT_TOKEN=-`; making `TELEMETRY_USERS` (`htpasswd -nB grafana`) and the matching `TELEMETRY_REMOTE_*`; the rollout order (Application Server first); checking that Grafana passes Cloudflare (Grafana's data source "Save & test" on the remote sources: if Cloudflare challenges it, stop and ask the owner, as the spec says); sending a test notification.
- [ ] **Step 2:** `env/platform.env.example`: each new setting, empty, with a one-line comment naming its role (viewer, watched, any).
- [ ] **Step 3:** CHANGELOG entry in the file's style (bold lead sentence, then what and where, links).
- [ ] **Step 4:** Run every test file this plan touched, then the whole `scripts/` suite in the background (about 30 minutes) and `shellcheck scripts/*.sh`. Expected: PASS except the known `test_ygg.VariablesStoreTests.test_given_no_cryptography_package_when_checked_then_it_is_listed_to_install`.
- [ ] **Step 5: Commit** `docs: document the monitoring dashboards`.
- [ ] **Step 6:** Push `feature/monitoring-dashboards` and open the pull request into `develop` with `tea pr create`: what changes and why, how it was tested (Task 6's record), and the owner's steps after merging (the spec's list). Wait for Jenkins' checks (`tea api repos/artur-rios/yggdrasil/commits/<sha>/status`); merging is the owner's decision.
