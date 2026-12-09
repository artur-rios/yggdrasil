# Shipped third-party dashboards and a split telemetry tree: design

Date: 2026-12-09. Status: approved by the owner, 2026-12-09.

Note, 2026-12-09 (final review): where this document says "seven dashboards" (the Docs bullet and the live check),
the platform has eight: the four originals plus ASP.NET Core, its endpoint dashboard, Traefik and Jenkins. The docs
and the live check say eight; no decision changed.

"(designer's call)" marks a decision made while writing this document that the owner has not specifically weighed
in on. Everything else was the owner's decision. The monitoring this builds on is
[2026-12-08-monitoring-dashboards-design.md](2026-12-08-monitoring-dashboards-design.md) and
[docs/monitoring.md](../../monitoring.md).

## Why

Two follow-ups from the monitoring release (0.15.0):

1. **The grafana.com dashboards are imported by hand.** setup.md suggested ASP.NET Core (19924), Traefik (17346) and
   Jenkins (9964). 0.15.0 renamed the data sources, which broke the imported copies, and the owner had to import them
   again. They should come with the platform, like the four yggdrasil dashboards, and never need importing.
2. **Any change to the rendered telemetry tree recreates Prometheus and node-exporter.** The tree has one content
   address, so a Grafana-only change (a dashboard, a threshold, a server name, the chat id) moves Prometheus' and
   node-exporter's mounts too. That costs a scrape gap and a WAL replay on every such `up`.

## Goals

- **ASP.NET Core** (grafana.com 19924) and its endpoint drill-down (19925), and **Traefik** (17346), ship with the
  platform as provisioned dashboards, from their MIT-licensed upstream sources.
- An original **Jenkins** dashboard replaces 9964, which carries no licence and cannot be redistributed.
- Grafana-only changes recreate only Grafana. A change to the watchdog's targets recreates only Prometheus, and a
  change to the users file only node-exporter.

## Anti-goals

- Shipping anything whose licence does not allow it, or dropping a licence notice.
- Weakening R9's guarantee: no directory a running container mounts is ever replaced or deleted, and a failed `up`
  leaves the running containers their files.
- Breaking `--last-good` or `up` on a host that upgrades from 0.15.0.

## Constraints

- Upstream sources (both MIT, checked 2026-12-09):
  - ASP.NET Core: `samples/Metrics/grafana/dashboards/aspnetcore.json` and `aspnetcore-endpoint.json` of
    [microsoft/aspire-samples](https://github.com/microsoft/aspire-samples) (MIT, "Copyright (c) .NET Foundation").
  - Traefik: `contrib/grafana/traefik.json` of [traefik/traefik](https://github.com/traefik/traefik) (MIT,
    "Copyright (c) 2016-2020 Containous SAS; 2020-2025 Traefik Labs"), updated for Traefik v3
    ([traefik#10691](https://github.com/traefik/traefik/issues/10691)).
- 9964 is "Jenkins: Performance and Health Overview" by an individual. grafana.com states no licence, and
  [grafana.com's terms](https://grafana.com/legal/terms/) grant other users no right to redistribute it.
- Jenkins' Prometheus plugin, scraped as `app="jenkins"` on `/prometheus/`, exposes
  `default_jenkins_executors_*`, `default_jenkins_builds_*` (per job: last result, durations, counts),
  `default_jenkins_nodes_online`, `default_jenkins_up`, `jenkins_queue_*`, `jenkins_job_*` (queue and execution
  timings), `jenkins_node_*`, `jenkins_plugins_*`, `jenkins_health_check_*`, `http_*` and `vm_*` (JVM). These are
  the names seen on the DevOps Server's Jenkins on 2026-12-09.
- The renderer copies every `platform/grafana/dashboards/*.json`, fills the `server` variable and substitutes
  `__ENVIRONMENTS__`/`__PRODUCTION__` (scripts/telemetry_config.py). `scripts/test_dashboards.py` checks every
  dashboard's data sources and variables.

## Approaches

**Jenkins (the owner chose A):**
- **A. An original Jenkins dashboard** built from the plugin's metrics. **Chosen.**
- B. Download 9964 from grafana.com at `up`: `up` would depend on grafana.com, and on a dashboard that can change or
  disappear.
- C. Leave Jenkins as a manual import.

**The split (designer's call):**
- **Three content-addressed parts**, `<secrets>/telemetry/grafana-<hash>`, `prometheus-<hash>` and
  `textfile-<hash>`, each with its own hash and its own label on the container that mounts it. **Chosen:** it keeps
  R9's model per part, and the renderer's output does not change.
- One tree with hard links per part: harder to reason about and to prune, for no gain.
- Watching files inside the containers (file_sd reload, Grafana's provisioning poll): changes how three images read
  their inputs, and still needs recreates for Grafana's environment.

## Design

### 1. Shipped dashboards

- **Files:** vendored into `platform/grafana/dashboards/` as `aspnetcore.json`, `aspnetcore-endpoint.json`,
  `traefik.json` and `jenkins.json`. They are provisioned in folder `yggdrasil` with the four existing ones.
- **Notices:** each upstream file's source URL, commit and licence notice go in
  `platform/grafana/dashboards/THIRD-PARTY-NOTICES.md`. Each vendored dashboard's `description` names its source
  and licence.
- **Adaptations:** the smallest needed to work here.
  - Every data source reference becomes `prometheus-${server}`, with the same single-select `server` variable as
    Errors and Logs. The APIs mostly run on the Application Server, Jenkins on the DevOps Server, so one server at a
    time.
  - Import-time inputs (`__inputs`, `${DS_PROMETHEUS}`, `__requires`) are removed.
  - New uids prefixed `yggdrasil-` (designer's call), so they never collide with copies the owner imported. The
    owner deletes those copies once.
  - ASP.NET Core (both dashboards): the `job` and `instance` variables become `environment` and `app`, from the
    labels yggdrasil puts on every target (designer's call). Every API is scraped by the one `catalog` job, so `job`
    would offer one useless value and `instance` an address. The link from the overview to the endpoint dashboard
    keeps these variables.
  - Traefik: no other change, unless a check against real metrics finds a panel broken by yggdrasil's labels.
  - Panels, queries and layout otherwise stay as upstream, so a later upstream update can be re-applied.
- **Jenkins dashboard** (original). Single-select `server`; the dashboard is meant for the DevOps Server, whose
  Jenkins it reads.
  - **Now:** Jenkins up, uptime, version; executors busy/idle/online and queue length; nodes online; plugins
    failed or with updates.
  - **Builds:** per job, the last result (success, unstable, failure, aborted) as a table with duration and when it
    ran, failing jobs first; build counts and success ratio over time.
  - **Queue and timings:** queue length over time; time waiting, blocked and buildable; job execution time.
  - **Nodes:** online/offline over time; builds per node.
  - **JVM:** heap used against max, GC time, threads.
  - Links to Overview, Errors and Logs filtered to `service="jenkins"` where that applies.
- **Docs:** monitoring.md lists the seven dashboards. setup.md and monitoring.md's "Upgrading" drop the manual import
  and say to delete the imported copies.

### 2. Split telemetry tree

- **Rendering:** unchanged. One tree, `grafana/`, `prometheus/`, `textfile/`, rendered into `.render.XXXXXX`.
- **Publishing:** `up` hashes each part as R9 hashes the whole tree today. It publishes each as
  `<secrets>/telemetry/<part>-<hash>` (rename, or discard when it exists) and exports
  - `YGG_TELEMETRY_GRAFANA_DIR` / `YGG_TELEMETRY_GRAFANA_HASH`
  - `YGG_TELEMETRY_PROMETHEUS_DIR` / `YGG_TELEMETRY_PROMETHEUS_HASH`
  - `YGG_TELEMETRY_TEXTFILE_DIR` / `YGG_TELEMETRY_TEXTFILE_HASH`
- **Compose:** Grafana mounts `${YGG_TELEMETRY_GRAFANA_DIR}/provisioning` and `/dashboards` and is labelled
  `yggdrasil.telemetry-hash: ${YGG_TELEMETRY_GRAFANA_HASH}`. Prometheus and node-exporter do the same with their
  own part. `YGG_TELEMETRY_DIR` and `YGG_TELEMETRY_HASH` go away.
- **Pruning** (after a successful Compose `up`): every entry of `<secrets>/telemetry` that is not one of the three
  live parts. This includes 0.15.0's `<hash>` trees and leftover `.render.*`.
- **`--last-good`:** the saved copy stays one tree, `<secrets>/last-good/telemetry`. Its parts are used in place, as
  today, and hashed for the labels. A 0.15.0 last-good copy has the same layout, so it keeps working.
- **`ci/platform.sh`:** exports the six variables from its scratch render.
- **Upgrade:** the first `up` after upgrading moves every mount to the new paths, so it recreates all three
  containers once. It's an expected one-time effect, noted in the CHANGELOG.

### 3. Tests

- `test_dashboards.py`:
  - The shipped dashboards pass the existing checks: data sources, variables, no `__inputs` left, uids prefixed.
  - `THIRD-PARTY-NOTICES.md` names every vendored file.
  - promtool behaviour tests for the Jenkins dashboard's main queries, on synthetic series in the existing harness.
- `test_platform.py` (fake docker):
  - A Grafana-only change changes only the Grafana hash and directory, and the same for each of the other parts.
  - A no-change `up` keeps all three directories.
  - A failed `up` prunes nothing.
  - Pruning removes 0.15.0-style trees.
  - `--last-good` exports all six variables.
- A **live check** on this machine's engine, as in 0.15.0's Task 6:
  - Grafana 12.1 loads the seven dashboards, and every panel's queries return without error against real Traefik,
    Jenkins-shaped and ASP.NET Core-shaped metrics.
  - Two consecutive `up`-equivalent renders with only a dashboard changed recreate only Grafana.

## Left to the builder

- Exact panel layout and colours of the Jenkins dashboard.
- Which upstream commit to vendor (the latest on each default branch, recorded in the notices).
- How the live check produces ASP.NET Core and Jenkins metrics: a sample app, the real images, or recorded `/metrics`
  pages served statically.
