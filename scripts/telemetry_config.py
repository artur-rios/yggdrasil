#!/usr/bin/env python3
"""Renders Grafana's provisioning (data sources, dashboards, alert rules, Telegram) and the two small inputs
of Prometheus and node-exporter, from the platform's settings and the catalog.

    python3 scripts/telemetry_config.py --out DIR [--catalog FILE] [--passwd FILE] [--dashboards DIR]

The settings are read from the environment (scripts/platform.sh sources the env file and exports them).
DIR must be new or empty; it gets:

    grafana/provisioning/datasources/datasources.yml   Prometheus and Loki of each server
    grafana/provisioning/dashboards/yggdrasil.yml      the provider of grafana/dashboards, folder yggdrasil
    grafana/provisioning/alerting/rules.yml            the alert rules this host evaluates
    grafana/provisioning/alerting/{contact-points,policies,templates}.yml   only with Telegram
    grafana/provisioning/plugins/                      empty: Grafana reads it at every start
    grafana/dashboards/*.json                          --dashboards' files, the server variable filled
    prometheus/watchdog.json                           the watchdog job's targets (file_sd)
    textfile/users.prom                                yggdrasil_user_info: which uid is which user

Directories 755, files 644: Grafana, Prometheus and node-exporter read them as "other". Exit 2, with
`telemetry: <reason>` on stderr and nothing written, on a settings error.

    TELEMETRY_LOCAL_NAME       default: local. This server's name in Grafana (data sources, the server
                               variable, alert labels): a lowercase letter, then up to 19 lowercase
                               letters, digits and dashes (e.g. devops)
    TELEMETRY_REMOTE_NAME      default: remote. The other server's name, same rule, not the local one's
    TELEMETRY_REMOTE_URL       https://. The other server's telemetry route (one host name: Prometheus
                               and Loki are told apart by path)
    TELEMETRY_REMOTE_USER      its basic-auth user
    TELEMETRY_REMOTE_PASSWORD  secret, letters and digits. Its password. Never written: Grafana reads it
                               from its own environment
    TELEMETRY_USERS            htpasswd form (user:hash, comma-separated). Only read here to tell the role
                               apart: the route itself is platform/compose.yml's
    TELEMETRY_WATCHDOG_URL     https://, on the watched host only. The viewer's Grafana health URL
                               (https://grafana-dev.<DOMAIN>/api/health), probed by the watchdog job
    TELEGRAM_BOT_TOKEN         secret. The bot's token. Never written: Grafana reads it from its environment
    TELEGRAM_CHAT_ID           the chat the bot writes to (a number, or @channel). Set both or neither
    DOMAIN, PLATFORM_HOST_SUFFIX  the platform's own; the messages link to
                               https://grafana<PLATFORM_HOST_SUFFIX>.<DOMAIN>/d/yggdrasil-overview

The role follows from them (docs/superpowers/specs/2026-12-08-monitoring-dashboards-design.md, "Which host
does what"):

    viewer   TELEMETRY_REMOTE_* set: both servers' data sources and every rule for both
    watched  TELEMETRY_USERS set: its own data sources, and only the watchdog rule (the viewer evaluates
             the rest, so nothing reaches Telegram twice)
    single   neither: its own data sources and every rule for its own data

Grafana expands $NAME and ${NAME} in provisioning files and reads $$ as a literal $, but not in every
field: measured on Grafana 12.1.0, data sources, contact points and a rule's title and labels are expanded,
while a rule's query models and annotations and a notification template are passed on as written. So a $
is written $$ in the expanded fields, where the two secrets are the only single $ ($TELEGRAM_BOT_TOKEN and
$TELEMETRY_REMOTE_PASSWORD), and kept single in the others (PromQL's "$1", a math expression's $A), which
Grafana would otherwise hand to Prometheus doubled. Dashboard JSON is not expanded and keeps ${server}.

Needs PyYAML (pip install pyyaml; Ubuntu: apt install python3-yaml).
"""

import argparse
import json
import os
import pathlib
import re
import sys
from collections.abc import Mapping

import yaml

import catalog as catalog_module
from traefik_config import DOMAIN

# The rules' thresholds (spec §4). Percentages are 0-100.
CPU_PERCENT = 90
CPU_FOR = "15m"
MEMORY_AVAILABLE_PERCENT = 10
MEMORY_FOR = "10m"
DISK_PERCENT = 85
DISK_FOR = "15m"
DOWN_FOR = "5m"
DEGRADED_FOR = "15m"
ERRORS_PERCENT = 5
ERRORS_WINDOW = "10m"
ERRORS_MIN_REQUESTS = 20
ERROR_LINES = 50
ERROR_LINES_WINDOW = "10m"
# The window is the duration: the ratio and the count already span ERRORS_WINDOW and ERROR_LINES_WINDOW.
ERRORS_FOR = "0s"
STATUS_STALE_SECONDS = 120
STATUS_STALE_FOR = "0s"
STATUS_DOWN_FOR = "5m"
TELEMETRY_FOR = "5m"
WATCHDOG_FOR = "5m"
# Telegram
REPEAT_INTERVAL = "4h"
GROUP_BY = ["alertname", "server"]

FOLDER = "yggdrasil"
# Every rule resource_and_application_rules makes, per server: with telemetry (remote only) and watchdog (local
# only), every uid this renderer can produce. What a render leaves out of them it deletes.
RULE_SLUGS = ("cpu", "memory", "disk", "down", "degraded", "errors", "error-logs", "status-stale", "status-down")
ALL_RULE_UIDS = ({f"{key}-{slug}" for key in ("local", "remote") for slug in RULE_SLUGS}
                 | {"remote-telemetry", "local-watchdog"})
INTERVAL = "1m"
OVERVIEW = "yggdrasil-overview"
# The accounts users.prom names: people and the platform's service users, not the system's.
FIRST_UID, LAST_UID = 1000, 59999

SERVER_NAME = re.compile(r"^[a-z][a-z0-9-]{0,19}\Z")
HTTPS_URL = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[^\s$]*)?\Z")
PASSWORD = re.compile(r"^[A-Za-z0-9]+\Z")
USER = re.compile(r"^[A-Za-z0-9._-]+\Z")
BOT_TOKEN = re.compile(r"^[0-9]+:[A-Za-z0-9_-]+\Z")
CHAT_ID = re.compile(r"^(-?[0-9]+|@[A-Za-z0-9_]{5,32})\Z")
HOST_SUFFIX = catalog_module.HOST_SUFFIX
REMOTE_SETTINGS = ("TELEMETRY_REMOTE_URL", "TELEMETRY_REMOTE_USER", "TELEMETRY_REMOTE_PASSWORD")

# A real filesystem, and not one the engine mounts into a container (its data root, a container's
# /etc/hosts) or the kernel's. Character classes, never \. : a PromQL string rejects that escape.
FILESYSTEMS = 'fstype=~"ext[234]|xfs|btrfs|zfs|vfat",mountpoint!~"' + "|".join([
    "/(dev|proc|sys|run|snap|var/lib/docker|var/lib/containers)(/.*)?",
    "/home/[^/]+/[.]local/share/docker(/.*)?",
    "/etc/(hostname|hosts|resolv[.]conf)",
    "/textfile",
]) + '"'
EXPRESSION = {"type": "__expr__", "uid": "__expr__"}


class SettingsError(ValueError):
    """A setting is missing or wrong; the message says which and what to do."""


class Reference:
    """An environment variable Grafana expands when it reads the file: the only single $ written."""

    def __init__(self, name):
        self.name = name


def setting(settings: Mapping[str, str], name: str) -> str:
    return settings.get(name, "").strip()


# --- settings and role --------------------------------------------------------------------------------

def role(settings: Mapping[str, str]) -> str:
    """viewer (TELEMETRY_REMOTE_* set), watched (TELEMETRY_USERS set) or single (neither)."""
    remote = [name for name in (*REMOTE_SETTINGS, "TELEMETRY_REMOTE_NAME") if setting(settings, name)]
    users = bool(setting(settings, "TELEMETRY_USERS"))
    if remote and users:
        raise SettingsError("TELEMETRY_USERS and the TELEMETRY_REMOTE_* settings are both set: a host either "
                            "is watched (TELEMETRY_USERS) or reads the other server (TELEMETRY_REMOTE_*), not both")
    if remote:
        return "viewer"
    return "watched" if users else "single"


def server_name(settings: Mapping[str, str], name: str, default: str) -> str:
    value = setting(settings, name) or default
    if not SERVER_NAME.match(value):
        raise SettingsError(f"{name} is '{value}': a lowercase letter, then up to 19 lowercase letters, digits "
                            "and dashes (e.g. devops)")
    return value


def servers(settings: Mapping[str, str]) -> list[tuple[str, str]]:
    """(key, name) of each server this host's Grafana reads: local, and remote for a viewer."""
    local = server_name(settings, "TELEMETRY_LOCAL_NAME", "local")
    if role(settings) != "viewer":
        return [("local", local)]
    remote = server_name(settings, "TELEMETRY_REMOTE_NAME", "remote")
    if remote == local:
        raise SettingsError(f"TELEMETRY_REMOTE_NAME and TELEMETRY_LOCAL_NAME are both '{local}': the two servers' "
                            "names must differ")
    return [("local", local), ("remote", remote)]


def https_url(settings: Mapping[str, str], name: str) -> str:
    value = setting(settings, name)
    if not HTTPS_URL.match(value):
        raise SettingsError(f"{name} is '{value}': an https:// URL (e.g. https://telemetry.example.com)")
    return value


def remote_settings(settings: Mapping[str, str]) -> dict:
    """The viewer's way to the other server: url, user (the password stays in the environment)."""
    missing = [name for name in REMOTE_SETTINGS if not setting(settings, name)]
    if missing:
        raise SettingsError(f"a viewer needs all of {', '.join(REMOTE_SETTINGS)}; missing {', '.join(missing)}")
    user = setting(settings, "TELEMETRY_REMOTE_USER")
    if not USER.match(user):
        raise SettingsError(f"TELEMETRY_REMOTE_USER is '{user}': letters, digits, dots, dashes and underscores")
    if not PASSWORD.match(setting(settings, "TELEMETRY_REMOTE_PASSWORD")):
        # Never echoed: it is a secret.
        raise SettingsError("TELEMETRY_REMOTE_PASSWORD must be letters and digits only (platform.sh reads "
                            "the env file with bash, which would mangle a $)")
    return {"url": https_url(settings, "TELEMETRY_REMOTE_URL").rstrip("/") + "/", "user": user}


def check_users(settings: Mapping[str, str]) -> None:
    value = setting(settings, "TELEMETRY_USERS")
    for entry in (item.strip() for item in value.split(",")):
        name, _, digest = entry.partition(":")
        if not name or not digest:
            raise SettingsError("TELEMETRY_USERS must be htpasswd entries, user:hash, comma-separated "
                                "(htpasswd -nB <user>)")


def watchdog_url(settings: Mapping[str, str], host_role: str) -> str | None:
    if not setting(settings, "TELEMETRY_WATCHDOG_URL"):
        return None
    if host_role != "watched":
        raise SettingsError("TELEMETRY_WATCHDOG_URL is set on a host without TELEMETRY_USERS: only the watched "
                            "host watches the viewer's Grafana; remove it here")
    return https_url(settings, "TELEMETRY_WATCHDOG_URL")


def telegram(settings: Mapping[str, str]) -> dict | None:
    """chat and link when Telegram is set, None when it is not."""
    token, chat = setting(settings, "TELEGRAM_BOT_TOKEN"), setting(settings, "TELEGRAM_CHAT_ID")
    if not token and not chat:
        return None
    if not token or not chat:
        missing = "TELEGRAM_CHAT_ID" if token else "TELEGRAM_BOT_TOKEN"
        raise SettingsError(f"{missing} missing: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID together, or neither")
    if not BOT_TOKEN.match(token):
        raise SettingsError("TELEGRAM_BOT_TOKEN is not a bot token (<digits>:<letters, digits, - and _>, "
                            "from @BotFather)")
    if not CHAT_ID.match(chat):
        raise SettingsError(f"TELEGRAM_CHAT_ID is '{chat}': a number (-100... for a group) or @channel")
    domain = setting(settings, "DOMAIN")
    if not DOMAIN.match(domain):
        raise SettingsError(f"DOMAIN is '{domain}': the messages link to grafana.<DOMAIN>, so it must be a "
                            "domain name")
    suffix = setting(settings, "PLATFORM_HOST_SUFFIX")
    if not HOST_SUFFIX.match(suffix):
        raise SettingsError(f"PLATFORM_HOST_SUFFIX is '{suffix}': lowercase letters, digits and dashes (e.g. -dev)")
    return {"chat": chat, "link": f"https://grafana{suffix}.{domain}/d/{OVERVIEW}"}


# --- catalog ------------------------------------------------------------------------------------------

def environment_regex(ids: list[str]) -> str:
    """The ids as one regex alternation. A catalog id is [a-z0-9-] (catalog.ID): no character in it is a
    regex metacharacter, so escaping is the identity -- and re.escape's \\- would be an invalid escape in
    a PromQL or LogQL string."""
    for env_id in ids:
        if not catalog_module.ID.match(env_id):
            raise SettingsError(f"environment id '{env_id}' is not lowercase letters, digits and dashes")
    return "|".join(ids)


def environments(catalog: dict) -> tuple[str, str]:
    """(production, served): regexes of the environments that are neither onDemand nor mode ports, and of
    every environment that is not mode ports (what a server runs)."""
    options = [catalog_module.environment_options(catalog, env["id"]) for env in catalog["environments"]]
    served = [env["id"] for env in options if env["mode"] != "ports"]
    production = [env["id"] for env in options if env["mode"] != "ports" and not env["onDemand"]]
    if not production:
        raise SettingsError("catalog.yaml has no environment that is neither onDemand nor mode ports: the rules "
                            "watch those as production")
    return environment_regex(production), environment_regex(served)


# --- data sources and dashboards provider ----------------------------------------------------------------

def datasource_name(title: str, key: str) -> str:
    """Named by the key, not the server's name: Grafana 12.1 deletes a provisioned data source by name only
    (no prune, no delete by uid; measured on 2026-12-08), and a host that stops being a viewer no longer
    knows what the remote server was called. The server variable and the rules carry the names."""
    return f"{title} ({key})"


def datasources(server_list: list[tuple[str, str]], remote: dict | None) -> dict:
    sources = []
    for key, _ in server_list:
        for kind, title, local_url in (("prometheus", "Prometheus", "http://prometheus:9090"),
                                       ("loki", "Loki", "http://loki:3100")):
            source = {"name": datasource_name(title, key), "uid": f"{kind}-{key}", "type": kind, "access": "proxy",
                      "orgId": 1, "editable": False,
                      # None of them holds rules, and the remote route answers 404 to the rules API.
                      "jsonData": {"manageAlerts": False}}
            if key == "local":
                source["url"] = local_url
                if kind == "prometheus":
                    source["isDefault"] = True
            else:
                source.update({"url": remote["url"], "basicAuth": True, "basicAuthUser": remote["user"],
                               "secureJsonData": {"basicAuthPassword": Reference("TELEMETRY_REMOTE_PASSWORD")}})
            sources.append(source)
    # The two this file replaced (uids prometheus and loki, the first the default), and the remote pair
    # when this host is no longer a viewer: Grafana keeps what drops out of the file. Deleting a name that
    # does not exist is no error.
    deleted = ["Prometheus", "Loki"]
    if remote is None:
        deleted += [datasource_name("Prometheus", "remote"), datasource_name("Loki", "remote")]
    return {
        "apiVersion": 1,
        "deleteDatasources": [{"name": name, "orgId": 1} for name in deleted],
        "datasources": sources,
    }


def dashboard_provider() -> dict:
    return {"apiVersion": 1, "providers": [{
        "name": "yggdrasil", "orgId": 1, "folder": FOLDER, "type": "file", "disableDeletion": True,
        # An edit belongs in git: the files are the dashboards.
        "allowUiUpdates": False, "updateIntervalSeconds": 60,
        "options": {"path": "/etc/grafana/dashboards", "foldersFromFilesStructure": False},
    }]}


# --- alert rules --------------------------------------------------------------------------------------

def prometheus_query(datasource: str, expr: str, seconds: int = 600) -> dict:
    return {"refId": "A", "relativeTimeRange": {"from": seconds, "to": 0}, "datasourceUid": datasource,
            "model": {"refId": "A", "expr": expr, "instant": True, "range": False}}


def loki_query(datasource: str, expr: str, ref: str = "A", seconds: int = 600) -> dict:
    return {"refId": ref, "relativeTimeRange": {"from": seconds, "to": 0}, "datasourceUid": datasource,
            "model": {"refId": ref, "expr": expr, "queryType": "instant"}}


def expression_step(ref: str, model: dict) -> dict:
    return {"refId": ref, "datasourceUid": "__expr__", "model": {"refId": ref, "datasource": EXPRESSION, **model}}


def threshold_step(ref: str, source: str, kind: str, value: float) -> dict:
    return expression_step(ref, {"type": "threshold", "expression": source,
                                 "conditions": [{"evaluator": {"type": kind, "params": [value]}}]})


def rule(key: str, name: str, slug: str, title: str, query: dict, kind: str, value: float, duration: str,
         summary: str) -> dict:
    """A rule: the query (A), its last value (B), the threshold on that (C, the condition)."""
    return {
        "uid": f"{key}-{slug}",
        # Titles are unique in a folder, and the alert's name: the server tells the two apart.
        "title": f"{title} ({name})",
        "condition": "C",
        "data": [query,
                 expression_step("B", {"type": "reduce", "expression": "A", "reducer": "last"}),
                 threshold_step("C", "B", kind, value)],
        "for": duration,
        "labels": {"server": name},
        "annotations": {"summary": summary},
        # No series is no problem: a host without a status API has none of its series, a quiet
        # application no error lines. A data source that does not answer is an error, not no data.
        "noDataState": "OK",
        # An unreachable remote is telemetry-unreachable's one alert (spec anti-goal: alert noise): the
        # other remote rules keep their last state instead of each firing DatasourceError. A failing local
        # Prometheus or Loki still errors, which the status API stale and down rules back up.
        "execErrState": "KeepLast" if key == "remote" else "Error",
        "isPaused": False,
    }


def router_labels(expr: str, router: str) -> str:
    """Traefik's router <app>-<environment>[-<suffix>]@docker as app and environment labels."""
    return (f'label_replace(label_replace({expr}, "app", "$1", "router", "{router}"), '
            f'"environment", "$2", "router", "{router}")')


# The node-exporter target's labels: kept, the message would say "Application: node-exporter" of a memory alert.
TARGET_LABELS = "app, system, kind, instance, job"

# The status API unavailable, in three ways, as one series below 1: its target down (0), not ready (0: its
# metrics answer yggdrasil_status_ready 0 before the first refresh), or no catalog target at all (absent gives 1,
# less 1: Prometheus started while the API was unreachable, so http_sd gave nothing). A host whose catalog job
# is the static file always has targets and no status API: none of the three, so no series (NoData is OK).
STATUS_UNAVAILABLE = ('(up{job="catalog",app="status"} == 0) or yggdrasil_status_ready '
                      'or (absent(up{job="catalog"}) - 1)')


def status_expr(status: str, production: str) -> str:
    """A production application's (any kind) or a platform component's status series: 1 when it is that."""
    return (f'yggdrasil_application_status{{status="{status}",on_demand="false",environment=~"{production}"}} '
            f'or yggdrasil_application_status{{status="{status}",kind="platform"}}')


def resource_and_application_rules(key: str, name: str, production: str) -> list[dict]:
    prometheus, loki = f"prometheus-{key}", f"loki-{key}"
    router = f"(.+)-({production})(-[a-z0-9-]+)?@docker"
    requests = f'traefik_router_requests_total{{router=~"{router}"}}'
    total = f"sum by (app, environment) ({router_labels(f'increase({requests}[{ERRORS_WINDOW}])', router)})"
    errors = total.replace('{router=~', '{code=~"5..",router=~')
    application = "{{ .Labels.app }}{{ if .Labels.environment }} in {{ .Labels.environment }}{{ end }}"
    return [
        rule(key, name, "cpu", "CPU", prometheus_query(
            prometheus, '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'),
            "gt", CPU_PERCENT, CPU_FOR,
            f'CPU at {{{{ printf "%.0f" .Values.B.Value }}}}% (alerts above {CPU_PERCENT}% for {CPU_FOR})'),
        rule(key, name, "memory", "Memory", prometheus_query(
            prometheus, f"max without ({TARGET_LABELS}) "
                        "(100 * node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)"),
            "lt", MEMORY_AVAILABLE_PERCENT, MEMORY_FOR,
            f'Available memory at {{{{ printf "%.1f" .Values.B.Value }}}}% (alerts below '
            f'{MEMORY_AVAILABLE_PERCENT}% for {MEMORY_FOR})'),
        rule(key, name, "disk", "Disk", prometheus_query(
            prometheus, f"max without ({TARGET_LABELS}) (100 * (1 - node_filesystem_avail_bytes{{{FILESYSTEMS}}} "
                        f"/ node_filesystem_size_bytes{{{FILESYSTEMS}}}))"),
            "gt", DISK_PERCENT, DISK_FOR,
            f'{{{{ .Labels.mountpoint }}}} at {{{{ printf "%.0f" .Values.B.Value }}}}% full (alerts above '
            f'{DISK_PERCENT}% for {DISK_FOR})'),
        # A platform component's target, on a host without a status API (the DevOps Server) only: where the
        # status API runs, it says not_deployed for a component the host does not run (Jenkins on the
        # Application Server), whose target is always down -- even while the status API itself is down.
        rule(key, name, "down", "Application down", prometheus_query(
            prometheus, f'{status_expr("down", production)} or ((1 - up{{job="catalog",kind="platform"}}) '
                        'unless on (app) yggdrasil_application_status unless on () up{job="catalog",app="status"})'),
            "gt", 0, DOWN_FOR, f"{application} down for {DOWN_FOR}"),
        rule(key, name, "degraded", "Application degraded", prometheus_query(
            prometheus, status_expr("degraded", production)),
            "gt", 0, DEGRADED_FOR, f"{application} degraded for {DEGRADED_FOR}"),
        rule(key, name, "errors", "Application errors", prometheus_query(
            prometheus, f"(100 * {errors} / {total}) and on (app, environment) ({total} >= {ERRORS_MIN_REQUESTS})"),
            "gt", ERRORS_PERCENT, ERRORS_FOR,
            f'{application}: {{{{ printf "%.1f" .Values.B.Value }}}}% of its requests answered 5xx in '
            f'{ERRORS_WINDOW} (alerts above {ERRORS_PERCENT}%, from {ERRORS_MIN_REQUESTS} requests)'),
        rule(key, name, "error-logs", "Application error logs", loki_query(
            loki, f'sum by (app, environment) (label_replace(count_over_time({{environment=~"{production}",'
                  f'level=~"(?i)(error|fatal|critical)"}}[{ERROR_LINES_WINDOW}]), '
                  f'"app", "$1", "stack", "(.+)-({production})"))'),
            "gt", ERROR_LINES, ERRORS_FOR,
            f'{application}: {{{{ printf "%.0f" .Values.B.Value }}}} errors logged in {ERROR_LINES_WINDOW} '
            f'(alerts above {ERROR_LINES})'),
        rule(key, name, "status-stale", "Status API stale", prometheus_query(
            prometheus, "time() - yggdrasil_status_last_refresh_timestamp_seconds"),
            "gt", STATUS_STALE_SECONDS, STATUS_STALE_FOR,
            f'The status API last refreshed {{{{ printf "%.0f" .Values.B.Value }}}} s ago (alerts above '
            f'{STATUS_STALE_SECONDS} s)'),
        rule(key, name, "status-down", "Status API down", prometheus_query(
            prometheus, STATUS_UNAVAILABLE),
            "lt", 1, STATUS_DOWN_FOR,
            f"Prometheus has not reached the status API, or it is not ready, or Prometheus has no targets "
            f"from it, for {STATUS_DOWN_FOR}"),
    ]


def telemetry_rule(key: str, name: str) -> dict:
    """The other server's Prometheus and Loki not answering: the rule's own error is the alert. Its
    condition reads both queries, so each runs (and fails) on every evaluation."""
    return {
        "uid": f"{key}-telemetry", "title": f"Telemetry unreachable ({name})", "condition": "D",
        "data": [prometheus_query(f"prometheus-{key}", "vector(1)"),
                 loki_query(f"loki-{key}", 'sum(count_over_time({stack=~".+"}[1m])) or vector(0)', ref="B", seconds=60),
                 expression_step("C", {"type": "math", "expression": "$A + $B * 0"}),
                 threshold_step("D", "C", "lt", 0)],
        "for": TELEMETRY_FOR,
        "labels": {"server": name},
        "annotations": {"summary": f"{name}'s Prometheus or Loki has not answered for {TELEMETRY_FOR}"},
        "noDataState": "OK",
        "execErrState": "Alerting",
        "isPaused": False,
    }


def watchdog_rule(key: str, name: str) -> dict:
    return rule(key, name, "watchdog", "Watchdog", prometheus_query(f"prometheus-{key}", 'probe_success{job="watchdog"}'),
                "lt", 1, WATCHDOG_FOR, f"{{{{ .Labels.instance }}}} has not answered for {WATCHDOG_FOR}")


def alert_rules(host_role: str, server_list: list[tuple[str, str]], production: str, watchdog: str | None) -> dict:
    groups = []
    for key, name in server_list:
        rules = []
        if host_role != "watched":
            rules += resource_and_application_rules(key, name, production)
        if key == "remote":
            rules.append(telemetry_rule(key, name))
        if key == "local" and watchdog:
            rules.append(watchdog_rule(key, name))
        if rules:
            groups.append({"orgId": 1, "name": name, "folder": FOLDER, "interval": INTERVAL, "rules": rules})
    # Grafana keeps a provisioned rule that drops out of the files (a viewer turned single would go on
    # evaluating remote-telemetry, and alerting, for ever): delete every one this render does not make.
    rendered = {rule["uid"] for group in groups for rule in group["rules"]}
    return {"apiVersion": 1, "groups": groups,
            "deleteRules": [{"orgId": 1, "uid": uid} for uid in sorted(ALL_RULE_UIDS - rendered)]}


# --- Telegram -----------------------------------------------------------------------------------------

def no_telegram_files() -> dict[str, dict]:
    """Without Telegram: what an earlier render provisioned is deleted (Grafana keeps it otherwise, token and
    all, and the policy would go on routing to it), and the default policy is back."""
    return {
        "contact-points.yml": {"apiVersion": 1, "deleteContactPoints": [{"orgId": 1, "uid": "telegram"}]},
        "policies.yml": {"apiVersion": 1, "resetPolicies": [1]},
        "templates.yml": {"apiVersion": 1, "deleteTemplates": [{"orgId": 1, "name": "yggdrasil.message"}]},
    }


def telegram_files(chat: str, link: str) -> dict[str, dict]:
    message = (
        '{{ define "yggdrasil.message" }}'
        '{{ range .Alerts }}{{ if eq .Status "firing" }}FIRING{{ else }}RESOLVED{{ end }}: {{ .Labels.alertname }}\n'
        "Server: {{ .Labels.server }}\n"
        "{{ if .Labels.app }}Application: {{ .Labels.app }}\n{{ end }}"
        "{{ if .Labels.environment }}Environment: {{ .Labels.environment }}\n{{ end }}"
        "{{ .Annotations.summary }}\n\n"
        "{{ end }}"
        f"Dashboard: {link}"
        "{{ end }}"
    )
    return {
        "contact-points.yml": {"apiVersion": 1, "contactPoints": [{"orgId": 1, "name": "telegram", "receivers": [{
            "uid": "telegram", "type": "telegram", "disableResolveMessage": False,
            "settings": {"bottoken": Reference("TELEGRAM_BOT_TOKEN"), "chatid": chat,
                         "message": '{{ template "yggdrasil.message" . }}'},
        }]}]},
        "policies.yml": {"apiVersion": 1, "policies": [{
            "orgId": 1, "receiver": "telegram", "group_by": GROUP_BY,
            "group_wait": "30s", "group_interval": "5m", "repeat_interval": REPEAT_INTERVAL,
        }]},
        "templates.yml": {"apiVersion": 1, "templates": [{"orgId": 1, "name": "yggdrasil.message",
                                                          "template": message}]},
    }


# --- dashboards, watchdog targets, users ------------------------------------------------------------------

def substitute(value, old: str, new: str):
    """value with every occurrence of old in its strings replaced (keys included)."""
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [substitute(item, old, new) for item in value]
    if isinstance(value, dict):
        return {substitute(k, old, new): substitute(v, old, new) for k, v in value.items()}
    return value


def fill_server_variable(dashboard: dict, server_list: list[tuple[str, str]]) -> None:
    for variable in dashboard.get("templating", {}).get("list", []):
        if variable.get("name") == "server":
            (first_key, first_name) = server_list[0]
            variable["query"] = ",".join(f"{name} : {key}" for key, name in server_list)
            variable["options"] = [{"text": name, "value": key, "selected": key == first_key}
                                   for key, name in server_list]
            variable["current"] = {"text": first_name, "value": first_key}
            if variable.get("multi"):  # side by side by default: the tab left open shows every server
                variable["options"] = [{**option, "selected": True} for option in variable["options"]]
                variable["current"] = {"text": [name for _, name in server_list],
                                       "value": [key for key, _ in server_list]}


def dashboards(directory: pathlib.Path, server_list: list[tuple[str, str]], served: str,
               production: str | None = None) -> dict[str, dict]:
    """Every *.json of directory (none when it does not exist), the server variable filled,
    __ENVIRONMENTS__ replaced by the served environments' regex and __PRODUCTION__ (when given) by the
    production ones, the rules' meaning of it."""
    rendered = {}
    for path in sorted(directory.glob("*.json")) if directory.is_dir() else []:
        try:
            dashboard = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as error:
            raise SettingsError(f"{path} is not JSON: {error}") from error
        dashboard = substitute(dashboard, "__ENVIRONMENTS__", served)
        if production is not None:
            dashboard = substitute(dashboard, "__PRODUCTION__", production)
        fill_server_variable(dashboard, server_list)
        rendered[path.name] = dashboard
    return rendered


def users_prom(passwd: str | None) -> str:
    lines = []
    for entry in (passwd or "").splitlines():
        fields = entry.split(":")
        if len(fields) < 3 or not fields[2].isdigit() or not FIRST_UID <= int(fields[2]) <= LAST_UID:
            continue
        user = fields[0].replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'yggdrasil_user_info{{uid="{fields[2]}",user="{user}"}} 1')
    if not lines:
        return ""
    return ("# HELP yggdrasil_user_info The user name of a uid (accounts 1000-59999 of /etc/passwd).\n"
            "# TYPE yggdrasil_user_info gauge\n" + "\n".join(lines) + "\n")


# --- the tree -----------------------------------------------------------------------------------------

# The keys whose values Grafana 12.1 does not expand, per file (see the module docstring). Measured live on
# grafana/grafana:12.1.0 on 2026-12-08 (Task 3): a probe provisioning set with "$$X" and "$PROBE_VAR" in every
# field, read back through Grafana's HTTP API. Data sources, contact points and a rule's title and labels
# came back expanded; rule models and annotations and templates came back as written. (A rule's other
# scalars, uid, condition, datasourceUid, never hold a $.)
NOT_EXPANDED = {"rules": frozenset({"model", "annotations"}), "templates": frozenset({"template"})}


def escape(value, raw_keys=frozenset(), raw=False):
    """value as Grafana must read it: each $ doubled where Grafana expands (raw is False), a Reference
    written $NAME."""
    if isinstance(value, Reference):
        if raw:
            raise ValueError(f"${value.name} in a field Grafana does not expand")
        return f"${value.name}"
    if isinstance(value, str):
        return value if raw else value.replace("$", "$$")
    if isinstance(value, list):
        return [escape(item, raw_keys, raw) for item in value]
    if isinstance(value, dict):
        return {escape(k, raw_keys, raw): escape(v, raw_keys, raw or k in raw_keys) for k, v in value.items()}
    return value


def provisioning_yaml(data: dict, kind: str = "") -> str:
    return yaml.safe_dump(escape(data, NOT_EXPANDED.get(kind, frozenset())), sort_keys=False, width=1000,
                          allow_unicode=True)


def render(settings: Mapping[str, str], catalog: dict, passwd: str | None,
           dashboards_dir: pathlib.Path) -> dict[str, str]:
    """Every file of the tree: its path under --out, its content."""
    host_role = role(settings)
    server_list = servers(settings)
    remote = remote_settings(settings) if host_role == "viewer" else None
    if host_role == "watched":
        check_users(settings)
    watchdog = watchdog_url(settings, host_role)
    chat = telegram(settings)
    production, served = environments(catalog)

    provisioning = "grafana/provisioning"
    files = {
        f"{provisioning}/datasources/datasources.yml": provisioning_yaml(datasources(server_list, remote)),
        f"{provisioning}/dashboards/yggdrasil.yml": provisioning_yaml(dashboard_provider()),
        f"{provisioning}/alerting/rules.yml": provisioning_yaml(alert_rules(host_role, server_list, production, watchdog),
                                                                "rules"),
        "prometheus/watchdog.json": json.dumps([{"targets": [watchdog]}] if watchdog else []) + "\n",
        "textfile/users.prom": users_prom(passwd),
    }
    for name, data in (telegram_files(chat["chat"], chat["link"]) if chat else no_telegram_files()).items():
        files[f"{provisioning}/alerting/{name}"] = provisioning_yaml(data, name.removesuffix(".yml"))
    for name, dashboard in dashboards(dashboards_dir, server_list, served, production).items():
        files[f"grafana/dashboards/{name}"] = json.dumps(dashboard, indent=2) + "\n"
    return files


def write(out: pathlib.Path, files: dict[str, str]) -> None:
    """The tree under out (new or empty): directories 755, files 644, whatever the umask."""
    if out.exists() and any(out.iterdir()):
        raise SettingsError(f"{out} is not empty: render into a new directory")
    # The tree replaces the image's provisioning directory: Grafana logs an error at every start for a
    # missing plugins directory, though nothing is provisioned there.
    directories = {out, out / "grafana/dashboards", out / "grafana/provisioning/plugins"}
    for path in files:
        parent = (out / path).parent
        while parent != out:
            directories.add(parent)
            parent = parent.parent
    for directory in sorted(directories):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(0o755)
    for path, content in files.items():
        target = out / path
        target.write_text(content, encoding="utf-8")
        target.chmod(0o644)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Render Grafana's provisioning and the telemetry inputs.")
    parser.add_argument("--out", metavar="DIR", required=True, help="where to write the tree (new or empty)")
    parser.add_argument("--catalog", metavar="FILE", default=str(catalog_module.CATALOG),
                        help="catalog.yaml (default: the repository's)")
    parser.add_argument("--passwd", metavar="FILE", help="/etc/passwd, for users.prom (empty without it)")
    parser.add_argument("--dashboards", metavar="DIR",
                        default=str(pathlib.Path(__file__).resolve().parent.parent / "platform/grafana/dashboards"),
                        help="the dashboards' JSON files (default: platform/grafana/dashboards)")
    args = parser.parse_args(argv)
    try:
        catalog = catalog_module.load(args.catalog)
        passwd = pathlib.Path(args.passwd).read_text(encoding="utf-8") if args.passwd else None
        files = render(os.environ, catalog, passwd, pathlib.Path(args.dashboards))
        write(pathlib.Path(args.out), files)
    # SettingsError is a ValueError, and so is a passwd file that is not UTF-8.
    except (ValueError, catalog_module.CatalogError, yaml.YAMLError, OSError) as error:
        print(f"telemetry: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
