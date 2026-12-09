"""Tests for the telemetry route and Grafana's wiring in platform/compose.yml.

    python3 -m unittest discover -s scripts

Prometheus' and Loki's read APIs are published for the other server's Grafana, behind basic auth, at
telemetry.DOMAIN: Prometheus and Loki are told apart by path. Traefik evaluates each router's rule, so
these tests evaluate the PathRegexp and Method of the rules the same way, against the requests the
remote Grafana makes and against the ones that must never pass (a push, a delete, a reload, a write).
"""

import pathlib
import re
import unittest

try:
    import yaml
except ImportError:  # CI installs it.
    yaml = None

COMPOSE = pathlib.Path(__file__).resolve().parent.parent / "platform" / "compose.yml"
CI = pathlib.Path(__file__).resolve().parent.parent / "ci" / "platform.sh"

PROMETHEUS_ALLOWED = ["/api/v1/query", "/api/v1/query_range", "/api/v1/series", "/api/v1/labels",
                      "/api/v1/label/job/values", "/api/v1/metadata", "/api/v1/status/buildinfo"]
LOKI_ALLOWED = ["/loki/api/v1/query", "/loki/api/v1/query_range", "/loki/api/v1/labels",
                "/loki/api/v1/label/app/values", "/loki/api/v1/series", "/loki/api/v1/index/stats",
                "/loki/api/v1/index/volume", "/loki/api/v1/index/volume_range", "/loki/api/v1/status/buildinfo"]
REFUSED = ["/loki/api/v1/push", "/api/v1/admin/tsdb/delete_series", "/api/v1/write", "/-/reload", "/graph", "/",
           "/loki/api/v1/delete"]


@unittest.skipIf(yaml is None, "needs PyYAML")
class TelemetryRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.services = yaml.safe_load(COMPOSE.read_text())["services"]

    def labels(self, service):
        return self.services[service]["labels"]

    def rule(self, service, router):
        # Compose reads $$ as a literal $.
        return self.labels(service)[f"traefik.http.routers.{router}.rule"].replace("$$", "$")

    def allows(self, service, router, path, method="GET"):
        rule = self.rule(service, router)
        regex = re.search(r"PathRegexp\(`([^`]+)`\)", rule).group(1)
        methods = re.findall(r"Method\(`([A-Z]+)`\)", rule)
        return bool(re.fullmatch(regex, path)) and method in methods

    def routes(self):
        return (("prometheus", "telemetry-prometheus", PROMETHEUS_ALLOWED, ["GET", "POST"], "9090"),
                ("loki", "telemetry-loki", LOKI_ALLOWED, ["GET"], "3100"))

    def test_given_the_services_when_read_then_the_route_is_on_only_with_users_behind_basic_auth(self):
        for service, router, _, _, port in self.routes():
            labels = self.labels(service)
            self.assertEqual(labels["traefik.enable"], "${YGG_TELEMETRY_ROUTE:-false}", service)
            self.assertEqual(labels["traefik.docker.network"], "telemetry", service)
            self.assertEqual(labels["traefik.http.middlewares.telemetry-auth.basicauth.users"],
                             "${TELEMETRY_USERS:-}", service)
            self.assertEqual(labels[f"traefik.http.routers.{router}.middlewares"],
                             "telemetry-auth,secure-headers@file", service)
            self.assertEqual(labels[f"traefik.http.routers.{router}.entrypoints"], "websecure", service)
            self.assertIn("Host(`telemetry.${DOMAIN}`)", self.rule(service, router), service)
            self.assertEqual(labels[f"traefik.http.services.{router}.loadbalancer.server.port"], port, service)
            self.assertEqual(labels[f"traefik.http.routers.{router}.service"], router, service)

    def test_given_the_read_apis_when_requested_then_each_router_lets_them_through(self):
        for service, router, allowed, _, _ in self.routes():
            for path in allowed:
                self.assertTrue(self.allows(service, router, path), f"{service} {path}")

    def test_given_writes_and_the_ui_when_requested_then_no_router_lets_them_through(self):
        for service, router, _, _, _ in self.routes():
            for path in REFUSED:
                self.assertFalse(self.allows(service, router, path), f"{service} {path}")
            # A suffix or a prefix of an allowed path is another endpoint.
            self.assertFalse(self.allows(service, router, "/api/v1/query/extra"), service)
            self.assertFalse(self.allows(service, router, "/x/loki/api/v1/query"), service)

    def test_given_each_router_when_requested_then_prometheus_takes_get_and_post_and_loki_only_get(self):
        for service, router, allowed, methods, _ in self.routes():
            for method in ("GET", "POST", "PUT", "DELETE", "PATCH"):
                self.assertEqual(self.allows(service, router, allowed[0], method), method in methods,
                                 f"{service} {method}")

    def test_given_each_rule_when_read_then_every_method_matcher_names_one_method_as_traefik_v3_requires(self):
        # Traefik v3 refuses Method(`GET`, `POST`) ("unexpected number of parameters; got 2"), and with it the
        # whole router: several methods are Method matchers joined by ||.
        for service, router, _, _, _ in self.routes():
            for arguments in re.findall(r"Method\(([^)]*)\)", self.rule(service, router)):
                self.assertRegex(arguments, r"^`[A-Z]+`\Z", f"{service}: Method({arguments})")

    def test_given_the_routers_when_read_then_neither_takes_the_others_paths(self):
        for path in LOKI_ALLOWED:
            self.assertFalse(self.allows("prometheus", "telemetry-prometheus", path), path)
        for path in PROMETHEUS_ALLOWED:
            self.assertFalse(self.allows("loki", "telemetry-loki", path), path)

    def test_given_grafana_when_read_then_it_gets_the_tree_and_only_the_variables_the_tree_names(self):
        grafana = self.services["grafana"]
        environment = grafana["environment"]
        # The rendered provisioning names these two; the chat id is written into it, not referenced.
        self.assertEqual(environment["TELEGRAM_BOT_TOKEN"], "${TELEGRAM_BOT_TOKEN:-}")
        self.assertEqual(environment["TELEMETRY_REMOTE_PASSWORD"], "${TELEMETRY_REMOTE_PASSWORD:-}")
        self.assertNotIn("TELEGRAM_CHAT_ID", environment)
        # The overview is the tab left open: Grafana's home.
        self.assertEqual(environment["GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH"],
                         "/etc/grafana/dashboards/overview.json")
        volumes = grafana["volumes"]
        self.assertIn("${YGG_TELEMETRY_GRAFANA_DIR}/provisioning:/etc/grafana/provisioning:ro", [
            v.replace(":?run through scripts/platform.sh", "") for v in volumes])
        self.assertIn("${YGG_TELEMETRY_GRAFANA_DIR}/dashboards:/etc/grafana/dashboards:ro", [
            v.replace(":?run through scripts/platform.sh", "") for v in volumes])
        self.assertFalse([v for v in volumes if v.startswith("./grafana")], volumes)

    def test_given_the_services_that_mount_a_part_when_read_then_each_is_recreated_by_its_own_hash(self):
        for service, part in (("grafana", "GRAFANA"), ("prometheus", "PROMETHEUS"), ("node-exporter", "TEXTFILE")):
            labels = self.labels(service)
            self.assertEqual(labels["yggdrasil.telemetry-hash"],
                             f"${{YGG_TELEMETRY_{part}_HASH:?run through scripts/platform.sh}}", service)
            self.assertTrue([v for v in self.services[service]["volumes"] if f"YGG_TELEMETRY_{part}_DIR" in v],
                            service)

    def test_given_ci_when_it_validates_the_compose_file_then_it_exports_every_variable_platform_sh_provides(self):
        # ci/platform.sh runs `docker compose config` on this file; a variable only platform.sh sets stops it
        # with "required variable ... is missing a value" (seen live for the telemetry tree's two).
        required = set(re.findall(r"\$\{([A-Z_]+):\?run through scripts/platform\.sh\}", COMPOSE.read_text()))
        for part in ("GRAFANA", "PROMETHEUS", "TEXTFILE"):
            self.assertIn(f"YGG_TELEMETRY_{part}_DIR", required)
            self.assertIn(f"YGG_TELEMETRY_{part}_HASH", required)
        self.assertNotIn("YGG_TELEMETRY_DIR", required)
        self.assertNotIn("YGG_TELEMETRY_HASH", required)
        ci = CI.read_text()
        for name in sorted(required):
            self.assertTrue(re.search(rf"(?m)^\s*export\b[^\n]*\b{name}\b", ci), f"ci/platform.sh does not export {name}")


if __name__ == "__main__":
    unittest.main()
