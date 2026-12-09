# Shipped dashboards and split telemetry tree: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the ASP.NET Core and Traefik dashboards and an original Jenkins dashboard with the platform, and give each consumer of the telemetry tree its own content address, so a Grafana-only change recreates only Grafana.

**Architecture:**
- The dashboards are files in `platform/grafana/dashboards/`, which the renderer already provisions. Vendored ones keep their upstream panels, adapted to yggdrasil's data sources and labels, with their licence notices.
- `scripts/platform.sh` publishes the rendered tree's three parts as `<secrets>/telemetry/<part>-<hash>`. Compose mounts each part into its container and labels the container with that part's hash.

**Tech Stack:** Bash (platform.sh, ci/platform.sh), Docker Compose, Python 3 unittest (scripts/), Grafana 12.1 dashboard JSON (schemaVersion 41), PromQL, promtool (prom/prometheus:v3.5.0).

**Spec:** `docs/superpowers/specs/2026-12-09-shipped-dashboards-and-split-telemetry-design.md`. It builds on `docs/superpowers/specs/2026-12-08-monitoring-dashboards-design.md`.

## Global Constraints

- **Part names and variables:** `grafana`, `prometheus` and `textfile` are the part names (the rendered tree's subdirectories). The variables are:
  - `YGG_TELEMETRY_GRAFANA_DIR` / `YGG_TELEMETRY_GRAFANA_HASH`
  - `YGG_TELEMETRY_PROMETHEUS_DIR` / `YGG_TELEMETRY_PROMETHEUS_HASH`
  - `YGG_TELEMETRY_TEXTFILE_DIR` / `YGG_TELEMETRY_TEXTFILE_HASH`
  - `YGG_TELEMETRY_DIR` and `YGG_TELEMETRY_HASH` are removed everywhere.
- **Live part paths** are `<secrets>/telemetry/<part>-<hash>`. A part's hash is sha256 over the paths and contents of its files, computed as `use_telemetry_config` does today, but within the part.
- **No mounted directory is replaced or deleted.** Old parts are pruned only after Compose `up` succeeds. A failed `up` prunes nothing. A no-change `up` keeps every directory.
- **`--last-good`** reads `<secrets>/last-good/telemetry/<part>`. The saved copy stays one tree, and a 0.15.0 copy keeps working.
- **Dashboard rules:**
  - Every dashboard has a `server` variable. Every Prometheus panel uses `{"type": "prometheus", "uid": "prometheus-${server}"}`, and every Loki panel uses `loki-${server}`.
  - There is no `__inputs`, `__requires`, `${DS_*}` or `gnetId` left in any dashboard.
  - The uids of the shipped dashboards are `yggdrasil-aspnetcore`, `yggdrasil-aspnetcore-endpoint`, `yggdrasil-traefik` and `yggdrasil-jenkins`.
  - `server` is single-select on all four.
- **Vendored sources (MIT).** Copy the files at the latest commit of each default branch, and record each commit in the notices:
  - `microsoft/aspire-samples`: `samples/Metrics/grafana/dashboards/aspnetcore.json` and `aspnetcore-endpoint.json`.
  - `traefik/traefik`: `contrib/grafana/traefik.json`.
  - Each licence's copyright line and permission notice go verbatim in `platform/grafana/dashboards/THIRD-PARTY-NOTICES.md`.
- **Metrics yggdrasil gives these dashboards.** Every catalog target is scraped by job `catalog` and labelled `system`, `app`, `kind`, `environment`. The .NET APIs export OpenTelemetry ASP.NET Core metrics: `http_server_request_duration_seconds*`, `http_server_active_requests`, `kestrel_*`, `aspnetcore_*`. Traefik is `app="traefik"`. Jenkins is `app="jenkins"`, on the Prometheus plugin, with the names listed in the spec's Constraints.
- **Tests:** Python unittest named `test_given_..._when_..._then_...`. Run from `scripts/` with `PATH=~/.venvs/yggdrasil/bin:$PATH python3 -m unittest <modules> -v`. Run one suite at a time; the machine is shared and capped. Promtool tests run with `YGG_DOCKER_TESTS=1`.
- **Commits:** lowercase Conventional Commits, subject ≤ 50 characters, imperative mood, blank line, body wrapped at 72 that says why. The last line is `Claude-Session: https://claude.ai/code/session_01BAem1BKX8SE5eSrs6nfbXQ`. No Co-Authored-By.

## Review Focus

1. **Upgrading from 0.15.0:** the first `up` finds `<secrets>/telemetry/<hash>` trees and a `last-good/telemetry` without part hashes. Expected: it publishes the parts, recreates the three containers once, prunes the old trees, and `--last-good` still works.
2. **A part identical to the live one:** for example, only a dashboard changed, so the prometheus and textfile parts are byte-identical. Expected: their directories and hashes are unchanged, and only Grafana is recreated.
3. **An `up` that fails after publishing:** the new Grafana part is published, but the old one must survive, since a still-running Grafana mounts it.
4. **A vendored dashboard opened for one server where its metrics don't exist** (Jenkins on the Application Server). Expected: panels show "No data", not errors.
5. **ASP.NET Core's endpoint drill-down link:** from the overview dashboard, it must keep `server`, `environment` and `app` and open `yggdrasil-aspnetcore-endpoint`.

---

### Task 1: Split the telemetry tree into three content-addressed parts

**Files:**
- Modify: `scripts/platform.sh` (render/use/publish/prune telemetry, last-good handling, the explanatory comment)
- Modify: `platform/compose.yml` (prometheus, node-exporter, grafana: volumes and `yggdrasil.telemetry-hash` labels; the variables comment near line 39)
- Modify: `ci/platform.sh` (the scratch render's exports, ~line 122)
- Test: `scripts/test_platform.py` (fake docker logs the six variables; telemetry tests), `scripts/test_telemetry_route.py` (Grafana volumes and label assertions), `scripts/test_collectors.py` (prometheus and node-exporter mounts)

**Interfaces:**
- Consumes: `scripts/telemetry_config.py --out DIR` writes `DIR/grafana/{provisioning,dashboards}`, `DIR/prometheus/watchdog.json` and `DIR/textfile/users.prom`. Unchanged.
- Produces: the six exported variables. Compose mounts:
  - `${YGG_TELEMETRY_GRAFANA_DIR}/provisioning:/etc/grafana/provisioning:ro`
  - `${YGG_TELEMETRY_GRAFANA_DIR}/dashboards:/etc/grafana/dashboards:ro`
  - `${YGG_TELEMETRY_PROMETHEUS_DIR}:/etc/prometheus/telemetry:ro`
  - `${YGG_TELEMETRY_TEXTFILE_DIR}:/textfile:ro`
  
  Labels: `yggdrasil.telemetry-hash: ${YGG_TELEMETRY_<PART>_HASH:?run through scripts/platform.sh}`.

- [ ] **Step 1: Write the failing tests** in `test_platform.py`, using the existing fake-docker harness:
  - `test_given_up_when_rendered_then_each_part_is_published_as_its_own_content_addressed_directory`: the three `*_DIR` paths are `<secrets>/telemetry/<part>-<hash>`, each hash matches its directory, and the contents are world-readable.
  - `test_given_only_a_dashboard_changed_when_up_again_then_only_the_grafana_part_moves`: the prometheus and textfile dirs and hashes are equal between the two runs; grafana's differ.
  - `test_given_nothing_changed_when_up_again_then_every_part_keeps_its_directory`.
  - `test_given_compose_up_fails_when_up_then_the_previous_parts_are_kept` (replaces the single-tree version).
  - `test_given_a_tree_from_0_15_when_up_then_it_is_pruned_after_compose_succeeds`: plant `<secrets>/telemetry/<64 hex>/grafana/...` before the run.
  - `test_given_last_good_when_run_then_the_six_variables_point_into_the_saved_tree`: the `*_DIR` paths are `last-good/telemetry/<part>`, with hashes.
  
  Update the tests in `test_telemetry_route.py` and `test_collectors.py` that assert mounts and labels to the new variables.
- [ ] **Step 2: Run them to see them fail:** `PATH=~/.venvs/yggdrasil/bin:$PATH python3 -m unittest test_platform test_telemetry_route test_collectors -v`.
- [ ] **Step 3: Implement** in `platform.sh`:
  - A function that hashes one part. `use_telemetry_config` exports the six variables, from the render directory or from `last-good/telemetry`.
  - `publish_telemetry_config` publishes each part: rename `<render>/<part>` to `<secrets>/telemetry/<part>-<hash>`, or discard it when that exists.
  - `prune_telemetry_trees` keeps exactly the three live parts.
  - The last-good copy saves the three live parts as one tree, `last-good/telemetry/<part>`.
  - Rewrite the explanatory comment for parts.
  
  Then compose.yml, and ci/platform.sh, which exports the six variables from its scratch tree.
- [ ] **Step 4: Run the tests to see them pass**, same command, then `shellcheck scripts/*.sh ci/*.sh`.
- [ ] **Step 5: Commit**, for example `feat: give each telemetry part its own address`.

### Task 2: Vendor the ASP.NET Core and Traefik dashboards

**Files:**
- Create: `platform/grafana/dashboards/aspnetcore.json`, `aspnetcore-endpoint.json`, `traefik.json`, `THIRD-PARTY-NOTICES.md`
- Modify: `scripts/test_dashboards.py` (contract metric list, new tests)

**Interfaces:**
- Consumes: the renderer fills `server` (single-select) and substitutes `__ENVIRONMENTS__`/`__PRODUCTION__`. `test_dashboards.py`'s `DashboardTests` checks every `*.json`.
- Produces: the three dashboards with uids `yggdrasil-aspnetcore`, `yggdrasil-aspnetcore-endpoint` and `yggdrasil-traefik`.

- [ ] **Step 1: Write the failing tests:**
  - `test_given_the_vendored_dashboards_when_read_then_no_import_inputs_remain` (no `__inputs`, `__requires`, `${DS_`, `gnetId`).
  - `test_given_the_vendored_dashboards_when_read_then_each_is_named_in_the_notices_with_its_licence`.
  - `test_given_the_aspnetcore_dashboards_when_read_then_they_select_by_environment_and_app_not_job_and_instance`.
  - `test_given_the_aspnetcore_overview_when_read_then_its_endpoint_link_keeps_server_environment_and_app`.
  - Extend the contract-metrics test's allowed names with the metric families these dashboards use, derived from their queries and limited to them.
  - The existing per-dashboard tests (uid, title, server variable, data sources, links) then cover the new files.
- [ ] **Step 2: Run them to see them fail:** `... python3 -m unittest test_dashboards -v`.
- [ ] **Step 3: Add the files.**
  - Fetch the three upstream files at their default branch's latest commit (`curl` on raw.githubusercontent.com, pinned by commit SHA).
  - Apply the spec's adaptations: data sources, `server` variable, uids, removed import inputs, and ASP.NET Core's `job`/`instance` → `environment`/`app` (variables, queries, links).
  - Write `THIRD-PARTY-NOTICES.md`: per file, the source URL at its commit, a summary of the changes made, and the licence's copyright line and permission notice verbatim.
  - Put the source and licence in each dashboard's `description`.
  - Validate every PromQL expression with promtool, as Task 5 of the previous plan did: a throwaway rules file with variables substituted. Remove the throwaway files.
- [ ] **Step 4: Run the tests to see them pass.** Also run `test_telemetry_config`, since it renders every dashboard.
- [ ] **Step 5: Commit**, for example `feat: ship the asp.net core and traefik dashboards`.

### Task 3: An original Jenkins dashboard

**Files:**
- Create: `platform/grafana/dashboards/jenkins.json`
- Modify: `scripts/test_dashboards.py`

**Interfaces:**
- Consumes: Jenkins' Prometheus plugin metrics, `app="jenkins"`, names in the spec's Constraints. It follows the existing dashboards' conventions: `server` single-select, links bar to Overview/Errors/Logs, schemaVersion 41, `editable: false`.
- Produces: uid `yggdrasil-jenkins`, title `Jenkins`.

- [ ] **Step 1: Write the failing tests:**
  - `test_given_the_jenkins_dashboard_when_read_then_it_has_the_spec_rows` (Now, Builds, Queue and timings, Nodes, JVM).
  - `test_given_the_jenkins_dashboard_when_read_then_every_query_selects_app_jenkins`.
  - promtool behaviour tests in the existing `PromtoolCase` harness:
    - the failing-jobs table lists failed and unstable jobs first, one row per job;
    - the success-ratio query is the share of successful builds;
    - executors busy and idle sum to online.
- [ ] **Step 2: Run them to see them fail.**
- [ ] **Step 3: Write `jenkins.json`** per the spec's Jenkins section. Use `default_jenkins_builds_last_build_result_ordinal` (0 success, 1 unstable, 2 failure, 3 not built, 4 aborted) for results. Validate the PromQL with promtool.
- [ ] **Step 4: Run the tests to see them pass** (with `YGG_DOCKER_TESTS=1` for the promtool cases).
- [ ] **Step 5: Commit**, for example `feat: add a jenkins dashboard`.

### Task 4: Live check

**Files:** none planned. Defects found are fixed with a test and their own commit, in the file that has the defect.

- [ ] **Step 1:** On this machine's rootless engine, under the Compose project `ygg-dashboards-check` with ports above 1024, run Grafana 12.1, Prometheus v3.5 and Traefik v3.6 (exposing metrics). Feed them:
  - an ASP.NET Core app that exports OpenTelemetry metrics, or a static server replaying a recorded `/metrics` page of one;
  - a static server replaying a Jenkins `/prometheus/` page, fetched from `https://jenkins.techcraftsmen.net/prometheus/` into the scratch directory only and never committed. Delete it afterwards: it carries the owner's job names.
  
  Each target is labelled as yggdrasil labels it (job `catalog`, `app`, `environment`, `kind`, `system`).
- [ ] **Step 2:** Render with `scripts/telemetry_config.py` and load into Grafana. Every one of the seven dashboards loads. Every panel's queries return without error through `/api/ds/query`, with variables substituted. The ASP.NET Core endpoint link opens with its variables. The Jenkins panels show data.
- [ ] **Step 3: The split.** With the fake-docker harness or a real Compose project, run two `platform.sh`-equivalent publishes with only a dashboard changed. Only Grafana's label and mount change. Record how.
- [ ] **Step 4: Clean up.** Run `docker compose -p ygg-dashboards-check down -v`, remove pulled images and scratch files, and confirm with `docker ps -a` and `docker images`.
- [ ] **Step 5:** Write the report, with evidence per item, for the pull request.

### Task 5: Documentation and CHANGELOG

**Files:**
- Modify: `docs/monitoring.md`:
  - the dashboards list (seven, with what each is for, the vendored ones' sources);
  - "Upgrading": delete the imported copies, and the one-time recreate;
  - the telemetry tree paragraph in Rollout.
- Modify: `docs/setup.md` (the Observability bullet: no import), `CHANGELOG.md` (`[Unreleased]`: Added for the dashboards, Changed for the split with its one-time recreate), `docs/variables.md` if it names `YGG_TELEMETRY_DIR`.
- Modify: `docs/superpowers/specs/2026-12-09-shipped-dashboards-and-split-telemetry-design.md` only if implementation changed a decision; add a dated note.

- [ ] **Step 1:** Find every mention to update: `grep -rn "YGG_TELEMETRY_DIR\|YGG_TELEMETRY_HASH\|19924\|17346\|9964\|telemetry/<hash>" docs/ README.md CHANGELOG.md scripts/ platform/ ci/`.
- [ ] **Step 2:** Write the changes in the docs' voice.
- [ ] **Step 3:** Run the tests that read the docs or the env example: `... python3 -m unittest test_jenkins_config test_machine.InstalledDevTests test_telemetry_config -v`.
- [ ] **Step 4: Commit**, for example `docs: document the shipped dashboards`.
