"""Tests for the dashboards under platform/grafana/dashboards.   python3 -m unittest discover -s scripts

They are provisioned as written (scripts/telemetry_config.py fills the server variable and the
environments), so these read the files the way Grafana will: a data source of the server variable, a link
that keeps it, and queries over the metrics the collectors and the status API expose.
"""

import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import yaml

import telemetry_config

REPOSITORY = pathlib.Path(__file__).resolve().parent.parent
DIRECTORY = REPOSITORY / "platform" / "grafana" / "dashboards"
UIDS = {"overview": "yggdrasil-overview", "servers": "yggdrasil-servers", "errors": "yggdrasil-errors",
        "logs": "yggdrasil-logs", "aspnetcore": "yggdrasil-aspnetcore",
        "aspnetcore-endpoint": "yggdrasil-aspnetcore-endpoint", "traefik": "yggdrasil-traefik",
        "jenkins": "yggdrasil-jenkins"}
VENDORED = ("aspnetcore", "aspnetcore-endpoint", "traefik")
PROMETHEUS = {"type": "prometheus", "uid": "prometheus-${server}"}
LOKI = {"type": "loki", "uid": "loki-${server}"}
GRAFANA = {"type": "datasource", "uid": "grafana"}

# What a query may name: the contract of the collectors, the status API, Traefik, the .NET APIs and Jenkins.
METRICS = re.compile(r"^(node_[A-Za-z0-9_]+|container_cpu_usage_seconds_total|container_memory_working_set_bytes"
                     r"|yggdrasil_[a-z_]+|http_server_request_duration_seconds_(bucket|count)|http_server_active_requests|kestrel_active_connections"
                     r"|traefik_router_requests_total|traefik_config_reloads_total|traefik_open_connections"
                     r"|traefik_entrypoint_requests_total|traefik_entrypoint_request_duration_seconds_(bucket|count)"
                     r"|traefik_service_requests_total|traefik_service_request(s|_duration)_(seconds_)?(bucket|count|sum|bytes_total)"
                     r"|traefik_service_responses_bytes_total|up|probe_success"
                     r"|default_jenkins_(up|uptime|version_info|nodes_online"
                     r"|builds_(last_build_(result_ordinal|duration_milliseconds|start_time_milliseconds)"
                     r"|success_build_count_total|total_build_count_total))"
                     r"|jenkins_(executor_(in_use|free|count)_value|plugins_(failed|withUpdate)|queue_(size|blocked|buildable|pending|stuck)_value"
                     r"|job_(waiting|blocked|buildable|building)_duration|node_(online|offline)_value|node_builds_count)"
                     r"|jvm_(memory_bytes_(used|max)|gc_collection_seconds_sum|threads_(current|peak|daemon)))\Z")
WORDS = {
    "rate", "increase", "sum", "avg", "max", "min", "count", "topk", "by", "on", "ignoring", "without",
    "group_left", "group_right", "or", "and", "unless", "bool", "label_replace", "label_join", "time",
    "clamp_min", "ceil", "histogram_quantile", "count_over_time", "sum_over_time", "bytes_over_time", "round", "abs", "vector", "sort_desc",
}
JENKINS_ROWS = ["Now", "Builds", "Queue and timings", "Nodes", "JVM"]


def load(name):
    return json.loads((DIRECTORY / f"{name}.json").read_text(encoding="utf-8"))


def every_panel(dashboard):
    for panel in dashboard["panels"]:
        yield panel
        yield from panel.get("panels", [])


def every_dashboard():
    for name in UIDS:
        yield name, load(name)


def queries(dashboard):
    """(datasource type, expression) of every target and of every query variable."""
    for panel in every_panel(dashboard):
        for target in panel.get("targets", []):
            yield (panel["datasource"]["type"] if "datasource" in panel else None), target["expr"]


def metrics_of(expr):
    """The words of an expression that are neither a function, a keyword, a label nor a string."""
    expr = re.sub(r'"(?:[^"\\]|\\.)*"', '""', expr)
    expr = re.sub(r"\$\{?[A-Za-z_]+(?::[a-z]+)?\}?", "", expr)
    expr = re.sub(r"\b(by|on|ignoring|without|group_left|group_right)\s*\([^)]*\)", r"\1", expr)
    expr = re.sub(r"\{[^}]*\}", "", expr)
    expr = re.sub(r"\[[^\]]*\]", "", expr)
    return {word for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr)} - WORDS


class DashboardTests(unittest.TestCase):
    def test_given_each_dashboard_when_parsed_then_it_has_its_uid_title_and_a_server_variable(self):
        for name, dashboard in every_dashboard():
            self.assertEqual(dashboard["uid"], UIDS[name])
            self.assertTrue(dashboard["title"], name)
            self.assertIsNone(dashboard["id"], name)
            self.assertFalse(dashboard["editable"], name)
            if name in VENDORED:  # Grafana migrates these on load: they keep upstream's, recorded in the notices
                notices = (DIRECTORY / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
                recorded = re.search(rf"`{name}\.json` \(schemaVersion (\d+)\)", notices)
                self.assertTrue(recorded, name)
                self.assertEqual(dashboard["schemaVersion"], int(recorded.group(1)), name)
                self.assertLess(dashboard["schemaVersion"], 41, name)
            else:
                self.assertEqual(dashboard["schemaVersion"], 41, name)
            variables = {v["name"]: v for v in dashboard["templating"]["list"]}
            self.assertEqual(variables["server"]["type"], "custom", name)
            self.assertEqual(dashboard["refresh"], "1m", name)

    def test_given_each_panel_when_read_then_its_datasource_is_prometheus_or_loki_of_the_server_variable_or_grafanas_own(self):
        allowed = (PROMETHEUS, LOKI, GRAFANA)
        for name, dashboard in every_dashboard():
            for panel in every_panel(dashboard):
                if panel["type"] in ("row", "alertlist", "text", "dashlist"):
                    continue
                self.assertIn(panel.get("datasource"), allowed, (name, panel["title"]))
                for target in panel.get("targets", []):
                    self.assertEqual(target.get("datasource"), panel["datasource"], (name, panel["title"]))
            for variable in dashboard["templating"]["list"]:
                if variable["type"] == "query":
                    self.assertIn(variable["datasource"], (PROMETHEUS, LOKI), (name, variable["name"]))
            used = json.dumps(dashboard)
            self.assertNotIn("prometheus-local", used)
            self.assertNotIn("loki-remote", used)

    def test_given_each_link_when_read_then_it_targets_an_existing_dashboard_and_keeps_the_server_variable(self):
        for name, dashboard in every_dashboard():
            urls = [link["url"] for link in dashboard["links"]]
            for panel in every_panel(dashboard):
                urls += [link["url"] for link in panel.get("links", [])]
                for override in panel.get("fieldConfig", {}).get("overrides", []):
                    for prop in override["properties"]:
                        if prop["id"] == "links":
                            urls += [link["url"] for link in prop["value"]]
            linked = {re.search(r"/d/([a-z-]+)", url).group(1) for url in urls}
            self.assertTrue(linked <= set(UIDS.values()), (name, linked))
            for url in urls:
                self.assertRegex(url, r"\$\{server:queryparam\}", (name, url))
            if name != "overview":
                self.assertIn(UIDS["overview"], linked, name)
            self.assertNotIn(dashboard["uid"], linked, name)
        errors = [link["url"] for link in load("errors")["panels"][-1].get("links", [])]
        self.assertTrue(errors and all("${environment:queryparam}" in u and "${application:queryparam}" in u
                                       for u in errors), errors)

    def test_given_the_overview_when_read_then_it_has_an_alert_list_panel_showing_firing_and_pending_and_refreshes_every_minute(self):
        overview = load("overview")
        alerts = [p for p in overview["panels"] if p["type"] == "alertlist"]
        self.assertEqual(len(alerts), 1)
        states = alerts[0]["options"]["stateFilter"]
        self.assertTrue(states["firing"] and states["pending"])
        self.assertFalse(states["normal"])
        self.assertEqual(overview["refresh"], "1m")
        self.assertEqual(alerts[0]["gridPos"]["y"], 0, "the first thing in the tab")

    def test_given_a_loki_table_when_organized_then_it_renames_the_value_field_loki_gives_it(self):
        # Grafana 12.1 names a Loki instant query's value field "Value #<refId>" (seen live), not "Value" as a
        # single Prometheus table query has it: an organize keyed on "Value" leaves the column as it came.
        tables = [p for _, d in every_dashboard() for p in every_panel(d)
                  if p["type"] == "table" and p.get("datasource", {}).get("type") == "loki"]
        self.assertTrue(tables)
        for panel in tables:
            organize = next(t["options"] for t in panel["transformations"] if t["id"] == "organize")
            for ref in (t["refId"] for t in panel["targets"]):
                self.assertIn(f"Value #{ref}", organize["renameByName"], panel["title"])
            self.assertNotIn("Value", organize["renameByName"], panel["title"])

    def test_given_each_query_when_read_then_it_uses_only_metrics_of_the_contract(self):
        count = 0
        for name, dashboard in every_dashboard():
            for kind, expr in queries(dashboard):
                if kind == "loki":
                    self.assertFalse(metrics_of(expr) - {"container", "stack"}, (name, expr))
                    continue
                count += 1
                found = metrics_of(expr)
                self.assertTrue(found, (name, expr))
                for word in found:
                    self.assertRegex(word, METRICS, (name, expr))
        self.assertGreater(count, 30)

    def test_given_the_disk_panels_when_read_then_they_select_the_real_filesystems_of_the_alert_rule(self):
        for name in ("overview", "servers"):
            disks = [t["expr"] for p in every_panel(load(name)) for t in p.get("targets", [])
                     if "node_filesystem" in t["expr"]]
            self.assertTrue(disks, name)
            for expr in disks:
                self.assertIn(telemetry_config.FILESYSTEMS, expr)

    def test_given_the_error_queries_when_read_then_they_match_the_alert_rules_shape(self):
        exprs = [e for _, e in queries(load("errors"))] + [e for _, e in queries(load("overview"))]
        self.assertTrue([e for e in exprs if '"app", "$1", "router"' in e and '"environment", "$2", "router"' in e])
        self.assertTrue([e for e in exprs if 'code=~"5.."' in e])
        logs = [e for _, e in queries(load("errors"))] + [e for _, e in queries(load("overview"))]
        self.assertTrue([e for e in logs if 'level=~"(?i)(error|fatal|critical)"' in e])

    def test_given_the_errors_dashboard_when_read_then_it_has_the_apis_own_metrics_panels(self):
        panels = {p["title"]: [t["expr"] for t in p["targets"]] for p in every_panel(load("errors"))}
        rate = panels["API request rate by status class"][0]
        self.assertIn("http_server_request_duration_seconds_count", rate)
        self.assertIn('"class", "${1}xx", "http_response_status_code", "([1-5])..', rate)
        latency = panels["API p95 latency by route"][0]
        self.assertIn("histogram_quantile(0.95, sum by (le, http_route)", latency)
        self.assertIn("http_server_request_duration_seconds_bucket", latency)
        routes = panels["API routes with the most 5xx answers"][0]
        self.assertIn("topk(10", routes)
        self.assertIn('http_response_status_code=~"5.."', routes)
        for expr in (rate, latency, routes):
            self.assertIn("$application", expr)
            self.assertIn("$environment", expr)

    def test_given_the_top_consumers_when_read_then_unnamed_containers_are_kept_as_user_and_short_id(self):
        exprs = [t["expr"] for p in every_panel(load("servers")) for t in p.get("targets", [])
                 if "yggdrasil_container_info" in t["expr"]]
        self.assertEqual(len(exprs), 4, "cpu and memory, as a graph and as a table")
        for expr in exprs:
            self.assertIn("group_left(container, stack, service) max by (container_id, container, stack, service) "
                          "(yggdrasil_container_info)", expr)
            self.assertIn("unless on(container_id) yggdrasil_container_info", expr)
            self.assertIn('"(.{12}).*"', expr)
            self.assertIn("group_left(user) max by (uid, user) (yggdrasil_user_info)", expr)

    def test_given_the_logs_dashboard_when_read_then_it_has_its_variables_and_panels(self):
        logs = load("logs")
        variables = {v["name"]: v for v in logs["templating"]["list"]}
        self.assertEqual(variables["search"]["type"], "textbox")
        self.assertTrue(variables["level"]["multi"] and variables["level"]["includeAll"])
        for name in ("environment", "service", "application"):
            self.assertEqual(variables[name]["datasource"], LOKI)
        self.assertEqual({p["type"] for p in logs["panels"]}, {"logs", "timeseries"})
        for _, expr in queries(logs):
            self.assertIn('|~ "(?i)$search"', expr)

    def test_given_the_vendored_dashboards_when_read_then_no_import_inputs_remain(self):
        for name in VENDORED:
            text = (DIRECTORY / f"{name}.json").read_text(encoding="utf-8")
            for leftover in ("__inputs", "__requires", "__elements", "${DS_", "gnetId"):
                self.assertNotIn(leftover, text, (name, leftover))

    def test_given_the_vendored_dashboards_when_read_then_each_is_named_in_the_notices_with_its_licence(self):
        notices = (DIRECTORY / "THIRD-PARTY-NOTICES.md").read_text(encoding="utf-8")
        for name in VENDORED:
            self.assertIn(f"{name}.json", notices, name)
            description = load(name)["description"]
            self.assertIn("MIT", description, name)
            self.assertRegex(description, r"https://github\.com/(microsoft/aspire-samples|traefik/traefik)/", name)
            self.assertRegex(notices, rf"/[0-9a-f]{{40}}/\S*/{name}\.json", name)
        self.assertIn("Copyright (c) .NET Foundation. All rights reserved.", notices)
        self.assertIn("Copyright (c) 2016-2020 Containous SAS; 2020-2025 Traefik Labs", notices)
        self.assertEqual(notices.count("Permission is hereby granted, free of charge"), 2)

    def test_given_the_aspnetcore_dashboards_when_read_then_they_select_by_environment_and_app_not_job_and_instance(self):
        for name in ("aspnetcore", "aspnetcore-endpoint"):
            dashboard = load(name)
            variables = [v["name"] for v in dashboard["templating"]["list"]]
            self.assertEqual(variables[:3], ["server", "environment", "app"], name)
            self.assertNotIn("job", variables)
            self.assertNotIn("instance", variables)
            for kind, expr in queries(dashboard):
                self.assertIn('environment=~"$environment"', expr, (name, expr))
                self.assertIn('app=~"$app"', expr, (name, expr))
                self.assertNotRegex(expr, r"\b(job|instance)\b", (name, expr))
            for variable in dashboard["templating"]["list"][1:]:
                self.assertNotRegex(json.dumps(variable), r"\b(job|instance)\b", (name, variable["name"]))
                self.assertEqual(variable["datasource"], PROMETHEUS)

    def test_given_the_aspnetcore_overview_when_read_then_its_endpoint_link_keeps_server_environment_and_app(self):
        urls = [prop["value"][0]["url"] for p in every_panel(load("aspnetcore")) for o in
                p.get("fieldConfig", {}).get("overrides", []) for prop in o["properties"] if prop["id"] == "links"]
        self.assertEqual(len(urls), 2)
        for url in urls:
            self.assertTrue(url.startswith("/d/yggdrasil-aspnetcore-endpoint/"), url)
            for kept in ("${server:queryparam}", "${environment:queryparam}", "${app:queryparam}",
                         "var-route=${__data.fields.http_route}", "var-method=${__data.fields.http_request_method}"):
                self.assertIn(kept, url)
        back = [link["url"] for link in load("aspnetcore-endpoint")["links"]]
        self.assertTrue([u for u in back if u.startswith("/d/yggdrasil-aspnetcore/")
                         and "${environment:queryparam}" in u and "${app:queryparam}" in u], back)

    def test_given_the_jenkins_dashboard_when_read_then_it_has_the_spec_rows(self):
        dashboard = load("jenkins")
        self.assertEqual(dashboard["title"], "Jenkins")
        rows = [p["title"] for p in dashboard["panels"] if p["type"] == "row"]
        self.assertEqual(rows, JENKINS_ROWS)
        variable = next(v for v in dashboard["templating"]["list"] if v["name"] == "server")
        self.assertFalse(variable["multi"], "single-select: the dashboard reads one Jenkins")
        titles = {p["title"] for p in every_panel(dashboard)}
        for title in ("Jenkins up", "Uptime", "Version", "Executors busy", "Executors idle", "Executors online",
                      "Queue length", "Nodes online", "Plugins failed", "Plugins with updates",
                      "Jobs by last result, failing first", "Builds and successes", "Success ratio",
                      "Queue over time", "Time waiting, blocked and buildable (95th percentile)",
                      "Job execution time", "Nodes online and offline", "Builds per node", "Heap used against max",
                      "Garbage collection time", "Threads"):
            self.assertIn(title, titles)
        links = {link["title"]: link["url"] for link in dashboard["links"]}
        self.assertEqual(set(links), {"Overview", "Application errors", "Logs"})
        self.assertIn("var-service=jenkins", links["Logs"])
        self.assertNotIn("var-service", links["Application errors"], "the errors dashboard has no service variable")

    def test_given_the_jenkins_dashboard_when_read_then_every_query_selects_app_jenkins(self):
        count = 0
        for kind, expr in queries(load("jenkins")):
            self.assertEqual(kind, "prometheus", expr)
            stripped = re.sub(r"\b(by|on|ignoring|without|group_left|group_right)\s*\([^)]*\)", r"\1", expr)
            for match in re.finditer(r"(?<![\"\w])((?:default_jenkins|jenkins|jvm)_\w+)(\{[^}]*\})?", stripped):
                count += 1
                self.assertIn('app="jenkins"', match.group(2) or "", (match.group(1), expr))
        self.assertGreater(count, 30)

    def test_given_the_dashboards_when_rendered_then_the_environments_placeholder_is_replaced(self):
        catalog = telemetry_config.catalog_module.load(REPOSITORY / "catalog.yaml")
        production, served = telemetry_config.environments(catalog)
        servers = [("local", "devops"), ("remote", "apps")]
        raw = "".join(p.read_text(encoding="utf-8") for p in DIRECTORY.glob("*.json"))
        self.assertIn("__ENVIRONMENTS__", raw)
        self.assertIn("__PRODUCTION__", raw)
        rendered = telemetry_config.dashboards(DIRECTORY, servers, served, production)
        self.assertEqual(sorted(rendered), sorted(f"{n}.json" for n in UIDS))
        text = json.dumps(rendered)
        self.assertNotIn("__ENVIRONMENTS__", text)
        self.assertNotIn("__PRODUCTION__", text)
        self.assertIn(served, text)
        for name in ("overview", "servers"):
            server = rendered[f"{name}.json"]["templating"]["list"][0]
            self.assertEqual(server["current"]["value"], ["local", "remote"], "every server, side by side")
        server = rendered["errors.json"]["templating"]["list"][0]
        self.assertEqual(server["current"], {"text": "devops", "value": "local"})



PROMETHEUS_IMAGE = "prom/prometheus:v3.17.0"  # the one platform/compose.yml pins
A, B, C = "a" * 64, "b" * 64, "c" * 64


def panel_expr(dashboard, title, index=0):
    panel = next(p for p in every_panel(load(dashboard)) if p["title"] == title)
    expr = panel["targets"][index]["expr"]
    for old, new in (("$__rate_interval", "5m"), ("$application", ".+"), ("$environment", "production"),
                     ("__ENVIRONMENTS__", "production")):
        expr = expr.replace(old, new)
    return expr


@unittest.skipUnless(os.environ.get("YGG_DOCKER_TESTS") == "1" and shutil.which("docker"),
                     "set YGG_DOCKER_TESTS=1 to run promtool in Prometheus' image (needs Docker)")
class PromtoolCase(unittest.TestCase):
    def evaluate(self, series, expr, expected, at="20m"):
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o755)
            path = pathlib.Path(directory, "test.yml")
            path.write_text(yaml.safe_dump({"evaluation_interval": "1m", "tests": [{
                "interval": "1m",
                "input_series": [{"series": name, "values": values} for name, values in series],
                "promql_expr_test": [{"expr": expr, "eval_time": at, "exp_samples": expected}],
            }]}, width=100000), encoding="utf-8")
            path.chmod(0o644)
            result = subprocess.run(
                ["docker", "run", "--rm", "--entrypoint", "promtool", "-v", f"{directory}:/t:ro", PROMETHEUS_IMAGE,
                 "test", "rules", "/t/test.yml"], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


@unittest.skipUnless(os.environ.get("YGG_DOCKER_TESTS") == "1" and shutil.which("docker"),
                     "set YGG_DOCKER_TESTS=1 to run promtool in Prometheus' image (needs Docker)")
class QueryBehaviourTests(PromtoolCase):
    """The dashboards' own queries, evaluated by promtool on synthetic series."""

    def consumers(self, metric, value):
        info = [(f'yggdrasil_user_info{{uid="1001",user="alice",job="textfile"}}', "1+0x30"),
                ('yggdrasil_container_info{container_id="%s",container="web",stack="shop",service="api",'
                 'environment="production"}' % A, "1+0x30")]
        usage = [(f'{metric}{{uid="1001"}}', value), (f'{metric}{{uid="1002"}}', value)]
        for uid, ident in (("1001", A), ("1001", B), ("1002", C)):
            usage.append((f'{metric}{{uid="{uid}",container_id="{ident}"}}', value))
        return info + usage

    def test_given_containers_of_a_user_when_the_memory_graph_runs_then_each_container_is_one_series_named_or_short(self):
        expr = panel_expr("servers", "Memory by container (top 10)")
        self.evaluate(self.consumers("container_memory_working_set_bytes", "5+0x30"), expr, [
            {"labels": '{uid="1001",container_id="%s",user="alice",container="web",stack="shop",service="api"}' % A,
             "value": 5},
            {"labels": '{uid="1001",container_id="%s",user="alice",short="%s",container="alice/%s"}'
                       % (B, "b" * 12, "b" * 12), "value": 5},
            {"labels": '{uid="1002",container_id="%s",user="uid 1002",short="%s",container="uid 1002/%s"}'
                       % (C, "c" * 12, "c" * 12), "value": 5},
        ])

    def test_given_containers_of_a_user_when_the_cpu_table_runs_then_each_container_is_one_series(self):
        expr = panel_expr("servers", "Top containers")
        self.evaluate(self.consumers("container_cpu_usage_seconds_total", "0+60x30"), expr, [
            {"labels": '{uid="1001",container_id="%s",user="alice",container="web",stack="shop",service="api"}' % A,
             "value": 1},
            {"labels": '{uid="1001",container_id="%s",user="alice",short="%s",container="alice/%s"}'
                       % (B, "b" * 12, "b" * 12), "value": 1},
            {"labels": '{uid="1002",container_id="%s",user="uid 1002",short="%s",container="uid 1002/%s"}'
                       % (C, "c" * 12, "c" * 12), "value": 1},
        ])

    def test_given_two_users_one_unknown_when_the_memory_by_user_graph_runs_then_both_appear_once(self):
        expr = panel_expr("servers", "Memory by user (top 10)")
        self.evaluate(self.consumers("container_memory_working_set_bytes", "5+0x30"), expr, [
            {"labels": '{uid="1001",user="alice"}', "value": 5},
            {"labels": '{uid="1002",user="uid 1002"}', "value": 5},
        ])

    def test_given_traffic_when_the_ratio_runs_then_it_follows_the_rule_with_its_minimum_and_zero_for_no_5xx(self):
        def router(app, code):
            return (f'traefik_router_requests_total{{router="{app}-production@docker",code="{code}",method="GET"}}')
        series = [(router("a", "200"), "0+9x30"), (router("a", "500"), "0+1x30"),
                  (router("b", "500"), "0+0.5x30"), (router("c", "200"), "0+10x30")]
        expr = panel_expr("errors", "5xx ratio")
        self.evaluate(series, expr, [{"labels": '{app="a",environment="production"}', "value": 10},
                                     {"labels": '{app="c",environment="production"}', "value": 0}])

    def node(self, metric, value, **labels):
        """A node-exporter series as Prometheus stores it: with the catalog target's labels."""
        labels = {"job": "catalog", "app": "node-exporter", "instance": "node-exporter:9100", **labels}
        return metric + "{" + ",".join(f'{k}="{v}"' for k, v in labels.items()) + "}", value

    def test_given_a_node_exporter_target_when_the_load_per_cpu_tile_runs_then_it_divides_by_the_cpu_count(self):
        series = [self.node("node_load1", "3+0x30"),
                  self.node("node_cpu_seconds_total", "0+60x30", cpu="0", mode="idle"),
                  self.node("node_cpu_seconds_total", "0+60x30", cpu="1", mode="idle")]
        self.evaluate(series, panel_expr("overview", "Load per CPU (1 minute)"), [
            {"labels": '{job="catalog",app="node-exporter",instance="node-exporter:9100"}', "value": 1.5}])

    def test_given_a_node_exporter_target_when_cpu_by_mode_runs_then_each_busy_mode_is_a_share_of_every_cpu(self):
        series = [self.node("node_cpu_seconds_total", "0+60x30", cpu="0", mode="idle"),
                  self.node("node_cpu_seconds_total", "0+60x30", cpu="1", mode="idle"),
                  self.node("node_cpu_seconds_total", "0+30x30", cpu="0", mode="user"),
                  self.node("node_cpu_seconds_total", "0+30x30", cpu="1", mode="user")]
        self.evaluate(series, panel_expr("servers", "CPU by mode"), [{"labels": '{mode="user"}', "value": 50}])


def jenkins_expr(title, index=0):
    return panel_expr("jenkins", title, index).replace("$__interval", "5m")


@unittest.skipUnless(os.environ.get("YGG_DOCKER_TESTS") == "1" and shutil.which("docker"),
                     "set YGG_DOCKER_TESTS=1 to run promtool in Prometheus' image (needs Docker)")
class JenkinsQueryTests(PromtoolCase):
    """The Jenkins dashboard's queries on synthetic series (invented job names)."""

    def build(self, metric, job, values, instance="jenkins:8080"):
        return (f'{metric}{{app="jenkins",job="catalog",instance="{instance}",jenkins_job="{job}",repo="NA",'
                f'buildable="true"}}', values if "x" in str(values) else f"{values}+0x30")

    def test_given_failed_unstable_aborted_and_good_jobs_when_the_table_ranks_then_failures_come_first_one_row_per_job(self):
        result = "default_jenkins_builds_last_build_result_ordinal"
        start = "default_jenkins_builds_last_build_start_time_milliseconds"
        series = []
        # name: (ordinal, start); "shop/main" is also scraped by a second Jenkins instance: still one row.
        jobs = {"shop/main": (2, 500), "shop/PR-1": (1, 900), "site/main": (0, 800), "site/PR-2": (4, 700),
                "site/old": (2, 100)}
        for job, (ordinal, began) in jobs.items():
            series += [self.build(result, job, ordinal), self.build(start, job, began)]
        series += [self.build(result, "shop/main", 2, "other:8080"), self.build(start, "shop/main", 500, "other:8080")]
        expr = jenkins_expr("Jobs by last result, failing first", 3)
        self.evaluate(series, expr, [
            {"labels": '{jenkins_job="shop/main"}', "value": 30000000000500},
            {"labels": '{jenkins_job="site/old"}', "value": 30000000000100},
            {"labels": '{jenkins_job="shop/PR-1"}', "value": 20000000000900},
            {"labels": '{jenkins_job="site/PR-2"}', "value": 10000000000700},
            {"labels": '{jenkins_job="site/main"}', "value": 800},
        ])
        self.assertTrue(expr.startswith("sort_desc("), "ranked, so the order is the query's")

    def test_given_the_table_when_read_then_it_joins_the_four_queries_by_job_and_sorts_by_rank_descending(self):
        panel = next(p for p in every_panel(load("jenkins")) if p["title"] == "Jobs by last result, failing first")
        self.assertEqual(panel["type"], "table")
        self.assertEqual(len(panel["targets"]), 4)
        for target in panel["targets"]:
            self.assertTrue(target["instant"] and target["format"] == "table", target["refId"])
            self.assertIn("by (jenkins_job)", target["expr"].replace("sort_desc(", "") if target["refId"] != "D"
                          else target["expr"])
        ids = [t["id"] for t in panel["transformations"]]
        self.assertEqual(ids[:2], ["joinByField", "sortBy"])
        self.assertEqual(panel["transformations"][0]["options"]["byField"], "jenkins_job")
        self.assertEqual(panel["transformations"][1]["options"]["sort"], [{"field": "Value #D", "desc": True}])

    def test_given_builds_when_the_success_ratio_runs_then_it_is_the_share_of_successful_builds(self):
        total = "default_jenkins_builds_total_build_count_total"
        good = "default_jenkins_builds_success_build_count_total"
        series = [self.build(total, "shop/main", "0+4x30"), self.build(good, "shop/main", "0+3x30"),
                  self.build(total, "site/main", "0+4x30"), self.build(good, "site/main", "0+1x30")]
        expr = jenkins_expr("Success ratio")
        self.evaluate(series, expr, [{"labels": "{}", "value": 0.5}])

    def test_given_executors_and_a_node_with_two_labels_when_busy_and_idle_run_then_they_sum_to_online_once(self):
        # The plugin's totals count each executor once; per-label series would count a two-label node twice.
        def executors(metric, value):
            return f'jenkins_executor_{metric}_value{{app="jenkins",job="catalog"}}', f"{value}+0x30"
        series = [executors("in_use", 4), executors("free", 9), executors("count", 13),
                  ('default_jenkins_executors_online{app="jenkins",label="ci"}', "10+0x30"),
                  ('default_jenkins_executors_online{app="jenkins",label="shared"}', "10+0x30")]
        busy, idle, online = (jenkins_expr("Executors busy"), jenkins_expr("Executors idle"),
                              jenkins_expr("Executors online"))
        self.evaluate(series, busy, [{"labels": '{__name__="jenkins_executor_in_use_value",app="jenkins",job="catalog"}', "value": 4}])
        self.evaluate(series, idle, [{"labels": '{__name__="jenkins_executor_free_value",app="jenkins",job="catalog"}', "value": 9}])
        self.evaluate(series, f"({busy}) + ({idle}) == ({online})", [{"labels": '{app="jenkins",job="catalog"}', "value": 13}])

    def test_given_encoded_and_at_job_names_when_the_table_queries_run_then_names_are_readable_and_ranked_alike(self):
        result = "default_jenkins_builds_last_build_result_ordinal"
        start = "default_jenkins_builds_last_build_start_time_milliseconds"
        names = {"shop/release%2F1.2": 2, "shop/feature%2Fa%2Fb": 0, "site/tool@3.0.1": 1, "site/main": 0}
        series = []
        for job, ordinal in names.items():
            series += [self.build(result, job, ordinal), self.build(start, job, 100)]
        self.evaluate(series, jenkins_expr("Jobs by last result, failing first", 0), [
            {"labels": '{jenkins_job="shop/release/1.2"}', "value": 2},
            {"labels": '{jenkins_job="shop/feature/a/b"}', "value": 0},
            {"labels": '{jenkins_job="site/tool @ 3.0.1"}', "value": 1},
            {"labels": '{jenkins_job="site/main"}', "value": 0}])
        self.evaluate(series, jenkins_expr("Jobs by last result, failing first", 3), [
            {"labels": '{jenkins_job="shop/release/1.2"}', "value": 30000000000100},
            {"labels": '{jenkins_job="shop/feature/a/b"}', "value": 100},
            {"labels": '{jenkins_job="site/tool @ 3.0.1"}', "value": 20000000000100},
            {"labels": '{jenkins_job="site/main"}', "value": 100}])

    def test_given_jobs_failing_when_counted_then_a_job_scraped_twice_counts_once(self):
        result = "default_jenkins_builds_last_build_result_ordinal"
        series = [self.build(result, "shop/main", 2), self.build(result, "shop/main", 2, "other:8080"),
                  self.build(result, "site/main", 2), self.build(result, "site/PR-1", 1)]
        self.evaluate(series, jenkins_expr("Jobs failing"), [{"labels": "{}", "value": 2}])
        self.evaluate(series, jenkins_expr("Jobs unstable"), [{"labels": "{}", "value": 1}])

    def test_given_no_job_failing_or_unstable_when_counted_then_both_tiles_read_zero(self):
        result = "default_jenkins_builds_last_build_result_ordinal"
        series = [self.build(result, "shop/main", 0), self.build(result, "site/main", 3)]
        self.evaluate(series, jenkins_expr("Jobs failing"), [{"labels": "{}", "value": 0}])
        self.evaluate(series, jenkins_expr("Jobs unstable"), [{"labels": "{}", "value": 0}])

    def test_given_the_success_ratio_when_read_then_its_description_says_it_is_per_window(self):
        panel = next(p for p in every_panel(load("jenkins")) if p["title"] == "Success ratio")
        self.assertIn("per window", panel["description"])
        self.assertIn("reset when Jenkins restarts", panel["description"])

    def test_given_no_jenkins_series_when_the_stat_and_table_queries_run_then_they_return_nothing(self):
        other = [('up{app="traefik",job="catalog"}', "1+0x30")]
        for title, index in (("Jenkins up", 0), ("Executors busy", 0), ("Jobs failing", 0), ("Queue length", 0), ("Nodes online", 0),
                             ("Jobs by last result, failing first", 3), ("Success ratio", 0)):
            self.evaluate(other, jenkins_expr(title, index), [])


def rule_expr(slug):
    """The first query of a rule the renderer makes for a server whose only production environment is production."""
    rules = telemetry_config.resource_and_application_rules("local", "devops", "production")
    return next(r for r in rules if r["uid"] == f"local-{slug}")["data"][0]["model"]["expr"]


@unittest.skipUnless(os.environ.get("YGG_DOCKER_TESTS") == "1" and shutil.which("docker"),
                     "set YGG_DOCKER_TESTS=1 to run promtool in Prometheus' image (needs Docker)")
class StatusDownRuleTests(PromtoolCase):
    """The status-down rule's query, with its condition (lt 1) as a comparison: what it returns is what fires."""

    def firing(self, series, expected):
        expr = f"({rule_expr('status-down')}) < 1"
        self.evaluate(series, expr, expected)

    def status(self, up="1", ready="1"):
        labels = 'job="catalog",app="status",kind="platform",instance="status:8081"'
        return [(f"up{{{labels}}}", f"{up}+0x30"), (f"yggdrasil_status_ready{{{labels}}}", f"{ready}+0x30")]

    def test_given_a_healthy_status_api_when_the_rule_runs_then_nothing_fires(self):
        self.firing(self.status(), [])

    def test_given_a_status_api_down_when_the_rule_runs_then_it_fires(self):
        # A down target has no ready series: Prometheus marks it stale.
        self.firing(self.status(up="0")[:1], [
            {"labels": '{__name__="up",app="status",instance="status:8081",job="catalog",kind="platform"}', "value": 0}])

    def test_given_a_status_api_not_ready_when_the_rule_runs_then_it_fires(self):
        self.firing(self.status(ready="0"), [
            {"labels": '{__name__="yggdrasil_status_ready",app="status",instance="status:8081",job="catalog",'
                       'kind="platform"}', "value": 0}])

    def test_given_no_catalog_targets_at_all_when_the_rule_runs_then_it_fires(self):
        # Prometheus started while the status API was unreachable: http_sd produced nothing.
        self.firing([("up{job=\"prometheus\"}", "1+0x30")], [{"labels": '{job="catalog"}', "value": 0}])

    def test_given_a_static_host_without_a_status_api_when_the_rule_runs_then_it_stays_quiet(self):
        series = [('up{job="catalog",app="jenkins",kind="platform",system="yggdrasil"}', "1+0x30"),
                  ('up{job="catalog",app="traefik",kind="platform",system="yggdrasil"}', "0+0x30")]
        self.firing(series, [])


if __name__ == "__main__":
    unittest.main()
