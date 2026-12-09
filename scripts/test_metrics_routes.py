"""Tests that Traefik routes neither Jenkins' nor Grafana's own metrics, in platform/compose.yml.

    python3 -m unittest discover -s scripts

Prometheus scrapes Jenkins (the Prometheus plugin, at /prometheus/) and Grafana (/metrics) over the
Docker network, never through Traefik. From the internet those pages gave away every job, branch, pull
request, build result and agent, and Grafana's internals: the jenkins and grafana routers leave those
paths out (`&& !PathRegexp(...)`), so Traefik answers 404 for them, and route everything else as before.

Traefik does not match a rule against the path as sent. It decodes the unreserved characters (%70 is
p), uppercases the other escapes, resolves dot segments and duplicate slashes (sanitizePath, on by
default), then decodes every escape but the reserved characters' (%2F and %3B stay encoded, %5C becomes
a backslash): routing_path() does the same, so these tests can be written with the requests an attacker
would send. Behind Traefik, Jetty strips path parameters (;x), decodes the rest and may resolve the
segments again, and Jenkins matches its URL names exactly: the rule leaves out every form that could
end up as /prometheus there, case included. The live check behind these rules is in the pull request.
"""

import pathlib
import re
import unittest

try:
    import yaml
except ImportError:  # CI installs it.
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "platform" / "compose.yml"
CATALOG = ROOT / "catalog.yaml"
PROMETHEUS_STATIC = ROOT / "platform" / "prometheus" / "prometheus-static.yml"

# RFC 3986 2.3: these are the same character encoded or not (Traefik's normalizePath).
UNRESERVED = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
# RFC 3986 2.2, and %: Traefik keeps these encoded when it matches a rule (withRoutingPath).
RESERVED = set(":/?#[]@!$&'()*+,;=%")


def routing_path(raw):
    """The path a Traefik v3.6 rule is matched against, for a request sent with this raw path."""
    def unreserved(match):
        character = chr(int(match[1], 16))
        return character if character in UNRESERVED else f"%{match[1].upper()}"

    normalized = re.sub(r"%([0-9A-Fa-f]{2})", unreserved, raw)
    # sanitizePath: url.JoinPath() cleans the escaped path, keeping one trailing slash.
    segments = []
    for segment in normalized.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    cleaned = "/" + "/".join(segments)
    if normalized.endswith("/") and not cleaned.endswith("/"):
        cleaned += "/"

    def decoded(match):
        character = chr(int(match[1], 16))
        return f"%{match[1]}" if character in RESERVED else character

    return re.sub(r"%([0-9A-F]{2})", decoded, cleaned)


# Every form of the metrics paths that reaches, or could reach, the backend's handler.
JENKINS_METRICS = [
    "/prometheus/", "/prometheus", "/Prometheus/", "/PROMETHEUS/", "/pRoMeThEuS",
    "//prometheus/", "/./prometheus/", "/x/../prometheus/", "/%2E/prometheus/", "/x/%2E%2E/prometheus/",
    "/%70rometheus/", "/%50rometheus/", "/prometheu%73", "/prometheus%2F", "/prometheus%2f", "/prometheus%2Fx",
    "/prometheus%5C", "/prometheus\\", "/prometheus/anything", "/prometheus/anything/else",
    "/prometheus;x/", "/prometheus;x", "/prometheus;", "/prometheus%3Bx/", "/prometheus%3bx",
    "/.;x/prometheus/", "/;x/prometheus/", "/;/prometheus/", "/%2Fprometheus/", "/%2F/prometheus/",
    "/\\prometheus/", "/%5Cprometheus/", "/x/..;/prometheus/", "/x/..%3B/prometheus/", "/x/y/..;x/..;/prometheus/",
    "/.%3B/prometheus/",
]
# Jenkins' own pages, the webhooks, the agents' WebSocket, a job that happened to be named prometheus,
# and names that only start with it: Stapler compares a URL name whole, so none of these is the plugin.
JENKINS_KEPT = [
    "/", "/login", "/manage/", "/api/json", "/job/heimdall-api/", "/job/heimdall-api/job/develop/lastBuild/",
    "/computer/", "/github-webhook/", "/gitea-webhook/post", "/wsagents/", "/static/abc/jsbundles/app.js",
    "/prometheus-something", "/prometheusx/", "/prometheus.txt", "/x/prometheus/", "/job/prometheus/",
    "/job/x/ws/prometheus/metrics", "/my-prometheus/",
]
GRAFANA_METRICS = [
    "/metrics", "/metrics/", "/Metrics", "/METRICS", "//metrics", "/./metrics", "/x/../metrics",
    "/%6Detrics", "/%4Detrics", "/metric%73", "/metrics%2F", "/metrics%2f", "/metrics%5C", "/metrics\\",
    "/metrics/plugins/grafana-testdata-datasource", "/metrics;x", "/metrics%3Bx", "/;x/metrics",
    "/%2Fmetrics", "/x/..;/metrics",
]
GRAFANA_KEPT = [
    "/", "/login", "/logout", "/api/health", "/api/search", "/api/dashboards/uid/overview", "/api/frontend-metrics",
    "/public/build/app.js", "/public/img/grafana_icon.svg", "/d/overview/overview", "/explore", "/alerting/list",
    "/api/live/ws", "/metricsx", "/metrics-something", "/x/metrics", "/d/metrics/metrics",
]


@unittest.skipIf(yaml is None, "needs PyYAML")
class MetricsRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = yaml.safe_load(COMPOSE.read_text())["services"]

    def rule(self, service, router):
        # Compose reads $$ as a literal $.
        return self.services[service]["labels"][f"traefik.http.routers.{router}.rule"].replace("$$", "$")

    def routed(self, service, router, raw):
        """Whether the router's path condition lets the request through: every PathRegexp written as
        !PathRegexp(...) must not match the routing path (Go's MatchString searches, as re.search)."""
        rule = self.rule(service, router)
        excluded = re.findall(r"!PathRegexp\(`([^`]+)`\)", rule)
        self.assertTrue(excluded, f"{router}: no !PathRegexp in {rule}")
        path = routing_path(raw)
        return not any(re.search(regex, path) for regex in excluded)

    def routers(self):
        return (("jenkins", "jenkins", JENKINS_METRICS, JENKINS_KEPT),
                ("grafana", "grafana", GRAFANA_METRICS, GRAFANA_KEPT))

    def test_given_traefiks_normalization_when_applied_then_it_resolves_what_traefik_resolves(self):
        # The helper the other tests stand on, against what Traefik v3.6 itself did in the live check.
        self.assertEqual(routing_path("/x/../prometheus/"), "/prometheus/")
        self.assertEqual(routing_path("//prometheus"), "/prometheus")
        self.assertEqual(routing_path("/%70rometheus/"), "/prometheus/")
        self.assertEqual(routing_path("/x/%2e%2e/prometheus/"), "/prometheus/")
        self.assertEqual(routing_path("/prometheus%2f"), "/prometheus%2F")
        self.assertEqual(routing_path("/prometheus%3bx"), "/prometheus%3Bx")
        self.assertEqual(routing_path("/prometheus%5c"), "/prometheus\\")
        self.assertEqual(routing_path("/.;x/prometheus/"), "/.;x/prometheus/")

    def test_given_the_metrics_paths_when_requested_then_no_router_routes_them(self):
        for service, router, metrics, _ in self.routers():
            for path in metrics:
                self.assertFalse(self.routed(service, router, path), f"{router} routes {path!r}")

    def test_given_every_other_path_when_requested_then_the_router_still_routes_it(self):
        for service, router, _, kept in self.routers():
            for path in kept:
                self.assertTrue(self.routed(service, router, path), f"{router} no longer routes {path!r}")

    def test_given_the_rules_when_read_then_they_keep_their_hosts(self):
        self.assertTrue(self.rule("jenkins", "jenkins").startswith("Host(`jenkins.${DOMAIN}`) && "))
        self.assertTrue(self.rule("grafana", "grafana").startswith(
            "Host(`grafana${PLATFORM_HOST_SUFFIX:-}.${DOMAIN}`) && "))

    def test_given_what_prometheus_scrapes_when_requested_through_traefik_then_it_is_not_routed(self):
        # The exclusions follow the scrape paths: a plugin moved to another path would be public again.
        apps = {app["id"]: app for group in yaml.safe_load(CATALOG.read_text())["systems"]
                for app in group.get("applications", [])}
        self.assertFalse(self.routed("jenkins", "jenkins", apps["jenkins"]["metricsPath"]))
        self.assertNotIn("metricsPath", apps["grafana"])  # Prometheus' default, /metrics.
        self.assertFalse(self.routed("grafana", "grafana", "/metrics"))
        static = yaml.safe_load(PROMETHEUS_STATIC.read_text())
        targets = {target: config.get("labels", {}) for job in static["scrape_configs"]
                   for config in job.get("static_configs", []) for target in config["targets"]}
        self.assertFalse(self.routed("jenkins", "jenkins", targets["jenkins:8080"]["__metrics_path__"]))
        self.assertNotIn("__metrics_path__", targets["grafana:3000"])


if __name__ == "__main__":
    unittest.main()
