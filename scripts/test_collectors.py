"""Tests for the collectors of each host's Prometheus: node-exporter, cAdvisor and the blackbox exporter,
and the scrape jobs that turn their output into the series the dashboards read.

    python3 -m unittest discover -s scripts

Static, like test_platform_names.py: they read compose.yml, catalog.yaml and both Prometheus files, they do
not start a container. The cAdvisor relabeling is applied here in Python, rule by rule, the way Prometheus
applies metric_relabel_configs (every regex anchored, joined source labels), to sample labels cAdvisor
produced on a real host.
"""

import pathlib
import re
import unittest

try:
    import yaml
except ImportError:  # CI installs it; these tests need it.
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "platform" / "compose.yml"
CATALOG = ROOT / "catalog.yaml"
PROMETHEUS = ROOT / "platform" / "prometheus" / "prometheus.yml"
PROMETHEUS_STATIC = ROOT / "platform" / "prometheus" / "prometheus-static.yml"
BLACKBOX = ROOT / "platform" / "prometheus" / "blackbox.yml"

COLLECTORS = ["node-exporter", "cadvisor", "blackbox"]
CONTAINER_ID = "4f0d1c2b3a4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8"
WANTED = ["container_cpu_usage_seconds_total", "container_memory_working_set_bytes"]


def load(path):
    return yaml.safe_load(path.read_text())


def jobs(path):
    return {job["job_name"]: job for job in load(path)["scrape_configs"]}


def relabel(rules, labels):
    """What Prometheus does with metric_relabel_configs on one sample: its labels afterwards, or None
    when a rule dropped it. Only the actions these files use."""
    labels = dict(labels)
    for rule in rules:
        action = rule.get("action", "replace")
        value = rule.get("separator", ";").join(labels.get(name, "") for name in rule.get("source_labels", []))
        pattern = re.compile(rule.get("regex", "(.*)"))
        match = pattern.fullmatch(value)
        if action == "keep" and not match:
            return None
        if action == "drop" and match:
            return None
        if action == "replace" and match:
            labels[rule["target_label"]] = match.expand(re.sub(r"\$\{?(\d+)\}?", r"\\g<\1>", rule.get("replacement", "$1")))
        if action == "labeldrop":
            labels = {name: value for name, value in labels.items() if not pattern.fullmatch(name)}
    return labels


def scrape(target, sample):
    """A sample's labels as Prometheus stores them before metric relabeling, without honor_labels: a
    label the target already has is renamed on the sample to exported_<name>, and the target's wins."""
    labels = dict(target)
    for name, value in sample.items():
        labels[f"exported_{name}" if name in target and name != "__name__" else name] = value
    return labels


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class CollectorServiceTests(unittest.TestCase):
    def setUp(self):
        self.compose = load(COMPOSE)
        self.services = self.compose["services"]

    def test_given_node_exporter_when_read_then_it_reads_the_hosts_proc_and_the_network_of_pid_1(self):
        service = self.services["node-exporter"]
        for volume in ("/proc:/host/proc:ro", "/proc/1/net:/host/proc/net:ro", "/sys:/host/sys:ro",
                       "/:/host/root:ro,rslave",
                       "${YGG_TELEMETRY_DIR:?run through scripts/platform.sh}/textfile:/textfile:ro"):
            self.assertIn(volume, service["volumes"])
        for flag in ("--path.procfs=/host/proc", "--path.sysfs=/host/sys", "--path.rootfs=/host/root",
                     "--no-collector.netdev.netlink", "--collector.textfile.directory=/textfile"):
            self.assertIn(flag, service["command"])

    def test_given_cadvisor_when_read_then_it_reads_every_cgroup_without_a_socket(self):
        service = self.services["cadvisor"]
        self.assertEqual(service["cgroup"], "host")
        self.assertIn("/sys:/sys:ro", service["volumes"])
        self.assertIn("/:/rootfs:ro", service["volumes"])
        self.assertFalse([volume for volume in service["volumes"] if "docker.sock" in volume or "DOCKER_SOCKET" in volume])
        self.assertIn("--docker_only=false", service["command"])
        self.assertIn("--housekeeping_interval=15s", service["command"])
        disabled = ["advtcp", "cpu_topology", "cpuset", "hugetlb", "memory_numa", "percpu", "process",
                    "referenced_memory", "resctrl", "sched", "tcp", "udp", "disk", "diskIO"]
        self.assertIn("--disable_metrics=" + ",".join(disabled), service["command"])

    def test_given_each_collector_when_read_then_it_is_only_on_the_telemetry_network_and_read_only(self):
        for name in COLLECTORS:
            with self.subTest(service=name):
                service = self.services[name]
                self.assertEqual(service["networks"], ["telemetry"])
                self.assertTrue(service["read_only"])
                self.assertEqual(service["restart"], "unless-stopped")
                self.assertEqual(service["logging"], self.services["prometheus"]["logging"])
                self.assertNotIn("ports", service)

    def test_given_the_blackbox_exporter_when_read_then_it_reads_the_config_file_of_the_checkout(self):
        service = self.services["blackbox"]
        self.assertIn("./prometheus/blackbox.yml:/etc/blackbox/blackbox.yml:ro", service["volumes"])
        self.assertIn("--config.file=/etc/blackbox/blackbox.yml", service["command"])
        self.assertIn("http_2xx", load(BLACKBOX)["modules"])

    def test_given_prometheus_when_read_then_it_mounts_the_telemetry_files_and_reaches_docker_through_its_proxy(self):
        service = self.services["prometheus"]
        self.assertIn("${YGG_TELEMETRY_DIR:?run through scripts/platform.sh}/prometheus:/etc/prometheus/telemetry:ro",
                      service["volumes"])
        self.assertIn("prometheus-docker", service["networks"])
        self.assertTrue(self.compose["networks"]["prometheus-docker"]["internal"])
        for path in (PROMETHEUS, PROMETHEUS_STATIC):
            hosts = [config["host"] for config in jobs(path)["containers"]["docker_sd_configs"]]
            self.assertEqual(hosts, ["tcp://prometheus-docker-proxy:2375"])


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class ScrapeJobTests(unittest.TestCase):
    def test_given_both_prometheus_files_when_read_then_they_have_the_same_jobs_but_discovery(self):
        discovery, static = jobs(PROMETHEUS), jobs(PROMETHEUS_STATIC)
        self.assertEqual(sorted(discovery), ["catalog", "containers", "watchdog"])
        self.assertEqual(sorted(static), ["catalog", "containers", "watchdog"])
        self.assertEqual(discovery["catalog"]["metric_relabel_configs"], static["catalog"]["metric_relabel_configs"])
        for name in ("containers", "watchdog"):
            self.assertEqual(discovery[name], static[name])

    def test_given_the_watchdog_job_when_read_then_it_probes_the_listed_urls_through_blackbox(self):
        job = jobs(PROMETHEUS)["watchdog"]
        self.assertEqual(job["metrics_path"], "/probe")
        self.assertEqual(job["params"], {"module": ["http_2xx"]})
        self.assertEqual(job["file_sd_configs"][0]["files"], ["/etc/prometheus/telemetry/watchdog.json"])
        rules = job["relabel_configs"]
        self.assertIn({"source_labels": ["__address__"], "target_label": "__param_target"}, rules)
        self.assertIn({"source_labels": ["__param_target"], "target_label": "instance"}, rules)
        self.assertIn({"target_label": "__address__", "replacement": "blackbox:9115"}, rules)

    def test_given_the_containers_job_when_a_container_is_discovered_then_it_becomes_one_info_series(self):
        job = jobs(PROMETHEUS)["containers"]
        self.assertEqual(job["scrape_interval"], "60s")
        discovered = {
            "__address__": "10.89.0.7:8080",
            "__meta_docker_container_id": CONTAINER_ID,
            "__meta_docker_container_name": "/heimdall-api-production-api-1",
            "__meta_docker_container_label_com_docker_compose_project": "heimdall-api-production",
            "__meta_docker_container_label_com_docker_compose_service": "api",
            "__meta_docker_container_label_yggdrasil_environment": "production",
        }
        target = relabel(job["relabel_configs"], discovered)
        self.assertEqual(target["__address__"], "blackbox:9115")
        self.assertEqual(target["__metrics_path__"], "/metrics")
        self.assertEqual({name: target[name] for name in ("container_id", "container", "stack", "service", "environment")},
                         {"container_id": CONTAINER_ID, "container": "heimdall-api-production-api-1",
                          "stack": "heimdall-api-production", "service": "api", "environment": "production"})
        info = {"__name__": "blackbox_exporter_build_info", "version": "0.27.0", "revision": "x", "branch": "HEAD",
                "goversion": "go1.24", "tags": "unknown", **{k: v for k, v in target.items() if not k.startswith("__")}}
        kept = relabel(job["metric_relabel_configs"], info)
        self.assertEqual(kept["__name__"], "yggdrasil_container_info")
        self.assertEqual(sorted(name for name in kept if name != "__name__"),
                         ["container", "container_id", "environment", "service", "stack"])
        self.assertIsNone(relabel(job["metric_relabel_configs"], {**info, "__name__": "go_goroutines"}))

    def test_given_a_platform_container_when_discovered_then_its_environment_is_empty(self):
        job = jobs(PROMETHEUS)["containers"]
        target = relabel(job["relabel_configs"], {"__address__": "10.0.0.2:80", "__meta_docker_container_id": CONTAINER_ID,
                                                  "__meta_docker_container_name": "/yggdrasil-traefik-1"})
        self.assertEqual(target["environment"], "")

    def test_given_the_cadvisor_relabeling_when_applied_to_sample_ids_then_uid_and_container_id_are_set_and_the_rest_dropped(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        container = f"/user.slice/user-1001.slice/user@1001.service/user.slice/docker-{CONTAINER_ID}.scope"
        expected = {
            "/user.slice/user-1001.slice": {"uid": "1001"},
            container: {"uid": "1001", "container_id": CONTAINER_ID},
            "/": {},
            "/system.slice": {},
            "/system.slice/ssh.service": None,
            "/user.slice/user-1001.slice/session-3.scope": None,
            "/user.slice/user-1001.slice/user@1001.service": None,
            "/docker/abc": None,
        }
        for name in WANTED:
            for cgroup, labels in expected.items():
                with self.subTest(metric=name, id=cgroup):
                    sample = {"__name__": name, "app": "cadvisor", "id": cgroup, "job": "catalog"}
                    result = relabel(rules, sample)
                    if labels is None:
                        self.assertIsNone(result)
                    else:
                        self.assertEqual(result, {**sample, **labels})

    def test_given_the_cadvisor_relabeling_when_applied_to_other_metrics_then_only_the_two_are_kept(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        for name in ("container_cpu_user_seconds_total", "container_memory_usage_bytes", "container_last_seen",
                     "machine_cpu_cores", "cadvisor_version_info", "container_cpu_usage_seconds_total_x"):
            with self.subTest(metric=name):
                self.assertIsNone(relabel(rules, {"__name__": name, "app": "cadvisor", "id": "/"}))

    def test_given_the_cadvisor_relabeling_when_applied_to_other_applications_then_nothing_is_touched(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        for app in ("node-exporter", "traefik", "cadvisor2", "cadviso", "cadvisors", "c", "ad", ""):
            for name in ("node_cpu_seconds_total", "container_last_seen", "http_requests_total"):
                with self.subTest(app=app, metric=name):
                    sample = {"__name__": name, "app": app, "job": "catalog", "id": "/something"}
                    self.assertEqual(relabel(rules, sample), sample)

    def test_given_a_status_series_with_its_own_app_labels_when_scraped_then_they_win_over_the_targets(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        target = {"job": "catalog", "system": "yggdrasil", "app": "status", "kind": "platform"}
        series = {"__name__": "yggdrasil_application_status", "system": "heimdall", "app": "heimdall-api",
                  "kind": "api", "environment": "production", "on_demand": "false", "status": "down"}
        self.assertEqual(relabel(rules, scrape(target, series)),
                         {"job": "catalog", **series})

    def test_given_a_platform_status_series_without_environment_when_scraped_then_it_has_none(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        target = {"job": "catalog", "system": "yggdrasil", "app": "status", "kind": "platform"}
        series = {"__name__": "yggdrasil_application_status", "system": "yggdrasil", "app": "traefik",
                  "kind": "platform", "status": "up"}
        result = relabel(rules, scrape(target, series))
        self.assertEqual(result, {"job": "catalog", **series})
        self.assertNotIn("environment", result)

    def test_given_an_ordinary_application_series_when_scraped_then_its_target_labels_are_unchanged(self):
        rules = jobs(PROMETHEUS)["catalog"]["metric_relabel_configs"]
        target = {"job": "catalog", "system": "heimdall", "app": "heimdall-api", "kind": "api",
                  "environment": "production"}
        series = {"__name__": "http_server_request_duration_seconds_count", "route": "/users", "status": "200"}
        self.assertEqual(relabel(rules, scrape(target, series)), {**target, **series})

    def test_given_the_static_file_when_compared_with_the_catalog_then_every_platform_component_with_metrics_is_listed(self):
        # The static file is for a host without the apps profile: a component that only runs under that
        # profile (the status API, the console) is not there to scrape.
        services = load(COMPOSE)["services"]
        expected = {}
        for system in load(CATALOG)["systems"]:
            if system["id"] != "yggdrasil":
                continue
            for application in system["applications"]:
                container = application.get("container") or {}
                if application["kind"] != "platform" or "metrics" not in application:
                    continue
                if "apps" in (services[container["service"]].get("profiles") or []):
                    continue
                labels = {"system": "yggdrasil", "app": application["id"], "kind": "platform"}
                if "metricsPath" in application:
                    labels["__metrics_path__"] = application["metricsPath"]
                expected[application["metrics"]] = labels
        listed = {}
        for entry in jobs(PROMETHEUS_STATIC)["catalog"]["static_configs"]:
            [target] = entry["targets"]
            listed[target] = entry["labels"]
        self.assertEqual(listed, expected)
        for added in ("node-exporter:9100", "cadvisor:8080", "blackbox:9115"):
            self.assertIn(added, listed)

    def test_given_the_catalog_when_read_then_each_collector_is_a_platform_component_with_health_and_metrics(self):
        applications = {a["id"]: a for s in load(CATALOG)["systems"] if s["id"] == "yggdrasil" for a in s["applications"]}
        expected = {
            "node-exporter": ("http://node-exporter:9100/", "node-exporter:9100"),
            "cadvisor": ("http://cadvisor:8080/healthz", "cadvisor:8080"),
            "blackbox": ("http://blackbox:9115/-/healthy", "blackbox:9115"),
        }
        for name, (health, metrics) in expected.items():
            with self.subTest(component=name):
                application = applications[name]
                self.assertEqual(application["kind"], "platform")
                self.assertEqual(application["health"], health)
                self.assertEqual(application["metrics"], metrics)
                self.assertEqual(application["container"], {"project": "yggdrasil", "service": name})


if __name__ == "__main__":
    unittest.main()
