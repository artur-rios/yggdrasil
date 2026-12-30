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
would send. Behind Traefik, Jenkins answers 400 to a raw ;, Jetty decodes the rest and may resolve the
segments again, and Stapler matches URL names exactly: the rule leaves out every form that could end up
as /prometheus there, case included, and holds even with sanitizePath off. The rule is evaluated with
RE2's meaning (Traefik's regexp is Go's), not Python's. The live check is in the pull request.

The normalization modelled here is v3.6's. Since v3.7.18 and v3.8.0, sanitizePath also drops a dot segment
that carries path parameters (/foo/.;bar/baz is forwarded as /foo/baz, per Traefik's migration guide), which
routing_path() does not do: the rules leave the metrics paths out in either form (the dot segments and
their parameters are part of the pattern), so the model errs on the side of the longer path. Checked live
when the platform moved to v3.8 (2026-12-30): every path of the four lists below, sent raw to Traefik 3.6.25
and to 3.8.3 with these two rules, got Traefik's 404 for the metrics paths and a route for the others.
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


def routing_path(raw, sanitize=True):
    """The path a Traefik v3.6 rule is matched against, for a request sent with this raw path; with
    sanitize=False, as an entry point with sanitizePath: false would match it."""
    def decoded(match):
        character = chr(int(match[1], 16))
        return f"%{match[1]}" if character in RESERVED else character

    def unreserved(match):
        character = chr(int(match[1], 16))
        return character if character in UNRESERVED else f"%{match[1].upper()}"

    normalized = re.sub(r"%([0-9A-Fa-f]{2})", unreserved, raw)
    if not sanitize:
        return re.sub(r"%([0-9A-F]{2})", decoded, normalized)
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
    "/.%3B/prometheus/", "/x/..%2Fprometheus/", "/x/%2E%2E%2Fprometheus/", "/x/..%5Cprometheus/",
    "/x/..\\prometheus/", "/x/..%2F..%2Fprometheus",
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
    "/%2Fmetrics", "/x/..;/metrics", "/x/..%2Fmetrics", "/x/%2E%2E%2Fmetrics", "/x/..%5Cmetrics",
    "/x/..\\metrics", "/x/..%2F..%2Fmetrics",
]
GRAFANA_KEPT = [
    "/", "/login", "/logout", "/api/health", "/api/search", "/api/dashboards/uid/overview", "/api/frontend-metrics",
    "/public/build/app.js", "/public/img/grafana_icon.svg", "/d/overview/overview", "/explore", "/alerting/list",
    "/api/live/ws", "/metricsx", "/metrics-something", "/x/metrics", "/d/metrics/metrics",
]
# What sanitizePath resolves: blocked by the rule even if it were turned off.
UNSANITIZED = {"jenkins": ["/x/../prometheus/", "/a/b/../../prometheus", "/./prometheus/", "//prometheus/"],
               "grafana": ["/x/../metrics", "/a/b/../../metrics", "/./metrics", "//metrics"]}
# Go's regexp (RE2) has no backreference and no lookaround: Traefik refuses a rule using one, and with it
# the whole router.
NOT_RE2 = re.compile(r"\\[1-9]|\\[gk]<|[(][?](?:[=!]|<[=!]|P=)")


def re2(pattern):
    """The pattern as Python's re must read it to mean what Go's regexp does: Go's $ (without (?m))
    matches only at the very end, Python's also before a final newline."""
    return re.sub(r"(?<!\\)[$]", r"\\Z", pattern)


@unittest.skipIf(yaml is None, "needs PyYAML")
class MetricsRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = yaml.safe_load(COMPOSE.read_text())["services"]

    def rule(self, service, router):
        # Compose reads $$ as a literal $.
        return self.services[service]["labels"][f"traefik.http.routers.{router}.rule"].replace("$$", "$")

    def routed(self, service, router, raw, sanitize=True):
        """Whether the router's path condition lets the request through: every PathRegexp written as
        !PathRegexp(...) must not match the routing path (Go's MatchString searches, as re.search)."""
        rule = self.rule(service, router)
        excluded = re.findall(r"!PathRegexp\(`([^`]+)`\)", rule)
        self.assertTrue(excluded, f"{router}: no !PathRegexp in {rule}")
        return not any(re.search(re2(regex), routing_path(raw, sanitize)) for regex in excluded)

    def routers(self):
        return (("jenkins", "jenkins", JENKINS_METRICS, JENKINS_KEPT),
                ("grafana", "grafana", GRAFANA_METRICS, GRAFANA_KEPT))

    def test_given_traefiks_normalization_when_applied_then_it_resolves_what_traefik_resolves(self):
        # The helper the other tests stand on, against what Traefik v3.6 itself did in the live check (see the
        # module docstring for what v3.8 resolves beyond it).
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

    def test_given_sanitize_path_off_when_dot_segments_are_requested_then_they_are_still_not_routed(self):
        for service, router, _, kept in self.routers():
            for path in UNSANITIZED[service]:
                self.assertFalse(self.routed(service, router, path, sanitize=False), f"{router} routes {path!r}")
            for path in kept:
                self.assertTrue(self.routed(service, router, path, sanitize=False), f"{router} drops {path!r}")

    def test_given_the_rules_when_read_then_their_regexes_are_re2_and_read_as_go_reads_them(self):
        for service, router, _, _ in self.routers():
            for regex in re.findall(r"PathRegexp\(`([^`]+)`\)", self.rule(service, router)):
                self.assertIsNone(NOT_RE2.search(regex), f"{router}: not RE2: {regex}")
        # The $ that ends a path matches before a newline in Python only: Traefik would route this.
        self.assertTrue(self.routed("jenkins", "jenkins", "/prometheus%0A"))
        self.assertEqual(re2("a(?:b|$)"), "a(?:b|\\Z)")

    def test_given_traefiks_static_configuration_when_rendered_then_no_entry_point_turns_sanitize_path_off(self):
        # The rules lean on Traefik resolving dot segments before it matches, and forwarding the result.
        from traefik_config import render
        config = render({"DOMAIN": "example.com", "ACME_EMAIL": "ops@example.com", "ACME_DNS_PROVIDER": "cloudflare"},
                        None)
        for name, entry_point in config["entryPoints"].items():
            self.assertIsNot(entry_point.get("http", {}).get("sanitizePath", True), False, name)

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
