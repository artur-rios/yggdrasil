"""Tests for scripts/telemetry_config.py.   python3 -m unittest discover -s scripts"""

import contextlib
import io
import json
import os
import pathlib
import re
import stat
import tempfile
import unittest
from unittest import mock

import yaml

import telemetry_config
from telemetry_config import SettingsError, role, servers

REPOSITORY = pathlib.Path(__file__).resolve().parent.parent
CATALOG = REPOSITORY / "catalog.yaml"

DOMAIN = {"DOMAIN": "techcraftsmen.net"}
REMOTE = {
    "TELEMETRY_LOCAL_NAME": "devops",
    "TELEMETRY_REMOTE_NAME": "apps",
    "TELEMETRY_REMOTE_URL": "https://telemetry.techcraftsmen.net",
    "TELEMETRY_REMOTE_USER": "grafana",
    "TELEMETRY_REMOTE_PASSWORD": "s3cretPassw0rd",
}
WATCHED = {"TELEMETRY_LOCAL_NAME": "apps", "TELEMETRY_USERS": "grafana:$apr1$abc$def"}
TELEGRAM = {"TELEGRAM_BOT_TOKEN": "123456:ABC-def_ghi", "TELEGRAM_CHAT_ID": "-1001234567890"}

PASSWD = """root:x:0:0:root:/root:/bin/bash
daemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin
systemd-network:x:998:998:systemd Network Management:/:/usr/sbin/nologin
artur:x:1000:1000:Artur:/home/artur:/bin/bash
ygg:x:1001:1001::/home/ygg:/bin/bash
ci:x:1002:1002::/home/ci:/bin/bash
renovate:x:59999:59999::/home/renovate:/bin/bash
toolong:x:60000:60000::/home/toolong:/bin/bash
nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin
"""

# Grafana reads $NAME as an environment variable and $$ as a literal $ -- but not in every field. Measured on
# grafana/grafana:12.1.0: data sources, contact points and a rule's title and labels are expanded; a rule's
# query models and annotations and a notification template are passed on as written. 13.4.1 does the same: from
# one rendered tree, the two versions held the same rules, templates, contact points, data sources and dashboards
# (compared through the API on 2026-12-30), and 13.4.1 deleted what a second, smaller tree no longer named.
REFERENCES = ("$TELEGRAM_BOT_TOKEN", "$TELEMETRY_REMOTE_PASSWORD")
NOT_EXPANDED = {"rules.yml": {"model", "annotations"}, "templates.yml": {"template"}}


def strings(value, raw_keys, raw=False):
    """(expanded by Grafana?, string) of every key and string value in value."""
    if isinstance(value, str):
        yield (not raw, value)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item, raw_keys, raw)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield (not raw, key)
            yield from strings(item, raw_keys, raw or key in raw_keys)


def as_grafana_reads(value, raw_keys, raw=False):
    """The parsed provisioning file as Grafana uses it: $$ a literal $ where it expands (the two references
    stay as written)."""
    if isinstance(value, str):
        return value if raw else value.replace("$$", "$")
    if isinstance(value, list):
        return [as_grafana_reads(item, raw_keys, raw) for item in value]
    if isinstance(value, dict):
        return {k: as_grafana_reads(v, raw_keys, raw or k in raw_keys) for k, v in value.items()}
    return value


class Rendered:
    """A rendered tree: the files, read back as Grafana and Prometheus would."""

    def __init__(self, directory):
        self.root = pathlib.Path(directory)

    def text(self, path):
        return (self.root / path).read_text(encoding="utf-8")

    def yaml(self, path):
        return as_grafana_reads(yaml.safe_load(self.text(path)), NOT_EXPANDED.get(pathlib.PurePath(path).name, set()))

    def exists(self, path):
        return (self.root / path).exists()

    def datasources(self):
        return {source["uid"]: source for source in self.yaml("grafana/provisioning/datasources/datasources.yml")["datasources"]}

    def groups(self):
        return self.yaml("grafana/provisioning/alerting/rules.yml")["groups"]

    def rules(self):
        return {rule["uid"]: rule for group in self.groups() for rule in group["rules"]}


def query(rule, ref="A"):
    return next(step for step in rule["data"] if step["refId"] == ref)


def expression(rule, ref="A"):
    model = query(rule, ref)["model"]
    return model["expr"]


def threshold(rule):
    """(type, value) of the rule's threshold step, the one its condition names."""
    step = query(rule, rule["condition"])["model"]
    evaluator = step["conditions"][0]["evaluator"]
    return evaluator["type"], evaluator["params"][0]


class TelemetryTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.empty_dashboards = pathlib.Path(self.temp.name, "no-dashboards")

    def run_renderer(self, settings, *args, dashboards=None, passwd=None, catalog=None):
        """Runs main() with exactly these settings in the environment: (exit code, stderr, Rendered)."""
        out = pathlib.Path(self.temp.name, f"out-{len(list(pathlib.Path(self.temp.name).glob('out-*')))}")
        argv = ["--out", str(out), "--dashboards", str(dashboards or self.empty_dashboards)]
        if passwd is not None:
            passwd_file = pathlib.Path(self.temp.name, "passwd")
            passwd_file.write_text(passwd, encoding="utf-8")
            argv += ["--passwd", str(passwd_file)]
        if catalog is not None:
            argv += ["--catalog", str(catalog)]
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, settings, clear=True), contextlib.redirect_stderr(stderr):
            code = telemetry_config.main(argv + list(args))
        return code, stderr.getvalue(), Rendered(out)

    def render(self, settings, **kwargs):
        code, stderr, rendered = self.run_renderer(settings, **kwargs)
        self.assertEqual(code, 0, stderr)
        return rendered

    def assert_refused(self, settings, *patterns):
        code, stderr, rendered = self.run_renderer(settings)
        self.assertEqual(code, 2, f"expected a refusal, got {code}: {stderr}")
        self.assertTrue(stderr.startswith("telemetry: "), stderr)
        for pattern in patterns:
            self.assertRegex(stderr, pattern)
        self.assertFalse(rendered.exists("grafana"), "nothing is written when the settings are refused")
        return stderr


class RoleTests(TelemetryTestCase):
    def test_given_no_telemetry_settings_when_rendered_then_single_with_local_sources_rules_and_no_telegram(self):
        self.assertEqual(role(DOMAIN), "single")
        self.assertEqual(servers(DOMAIN), [("local", "local")])
        rendered = self.render(DOMAIN)

        sources = rendered.datasources()
        self.assertEqual(set(sources), {"prometheus-local", "loki-local"})
        self.assertEqual(sources["prometheus-local"]["url"], "http://prometheus:9090")
        self.assertEqual(sources["prometheus-local"]["type"], "prometheus")
        self.assertIs(sources["prometheus-local"]["isDefault"], True)
        self.assertEqual(sources["loki-local"]["url"], "http://loki:3100")
        self.assertEqual(sources["loki-local"]["type"], "loki")
        self.assertEqual(sources["prometheus-local"]["name"], "Prometheus (local)")
        for source in sources.values():
            self.assertIs(source["editable"], False)
            self.assertNotIn("basicAuth", source)

        [group] = rendered.groups()
        self.assertEqual((group["name"], group["folder"], group["interval"], group["orgId"]), ("local", "yggdrasil", "1m", 1))
        self.assertEqual(set(rendered.rules()), {
            "local-cpu", "local-memory", "local-disk", "local-down", "local-degraded", "local-errors",
            "local-error-logs", "local-status-stale", "local-status-down"})
        for rule in rendered.rules().values():
            self.assertEqual(rule["labels"]["server"], "local")
            self.assertEqual(rule["execErrState"], "Error")
            self.assertEqual(rule["noDataState"], "OK")
            self.assertTrue(all(step["datasourceUid"] in ("prometheus-local", "loki-local", "__expr__")
                                for step in rule["data"]), rule["uid"])

        alerting = "grafana/provisioning/alerting"
        self.assertNotIn("contactPoints", rendered.yaml(f"{alerting}/contact-points.yml"))
        self.assertNotIn("policies", rendered.yaml(f"{alerting}/policies.yml"))
        self.assertNotIn("templates", rendered.yaml(f"{alerting}/templates.yml"))
        self.assertEqual(json.loads(rendered.text("prometheus/watchdog.json")), [])
        self.assertEqual(rendered.text("textfile/users.prom"), "")
        self.assertEqual(sorted(p.name for p in (rendered.root / "grafana/dashboards").iterdir()), [])

        provider = rendered.yaml("grafana/provisioning/dashboards/yggdrasil.yml")
        self.assertEqual(provider["apiVersion"], 1)
        [entry] = provider["providers"]
        self.assertEqual(entry["folder"], "yggdrasil")
        self.assertIs(entry["allowUiUpdates"], False)
        self.assertEqual(entry["type"], "file")
        self.assertEqual(entry["options"]["path"], "/etc/grafana/dashboards")

    def test_given_no_telemetry_settings_when_rendered_then_the_old_data_sources_are_deleted(self):
        # The data sources provisioned before this renderer were named Prometheus and Loki (uids prometheus,
        # loki), the Prometheus one the default: left in Grafana's database they would be a second default.
        deleted = self.render(DOMAIN).yaml("grafana/provisioning/datasources/datasources.yml")["deleteDatasources"]
        self.assertEqual(deleted[:2], [{"name": "Prometheus", "orgId": 1}, {"name": "Loki", "orgId": 1}])


    def test_given_remote_settings_when_rendered_then_viewer_with_four_sources_and_rules_for_both_servers(self):
        settings = {**DOMAIN, **REMOTE}
        self.assertEqual(role(settings), "viewer")
        self.assertEqual(servers(settings), [("local", "devops"), ("remote", "apps")])
        rendered = self.render(settings)

        sources = rendered.datasources()
        self.assertEqual(set(sources), {"prometheus-local", "loki-local", "prometheus-remote", "loki-remote"})
        # Named by key, not by server name: Grafana 12.1 deletes a data source only by its name, and a host
        # that stops being a viewer no longer knows the remote server's name.
        self.assertEqual(sources["prometheus-local"]["name"], "Prometheus (local)")
        self.assertEqual(sources["loki-remote"]["name"], "Loki (remote)")
        for uid in ("prometheus-remote", "loki-remote"):
            source = sources[uid]
            self.assertEqual(source["url"], "https://telemetry.techcraftsmen.net/")
            self.assertIs(source["basicAuth"], True)
            self.assertEqual(source["basicAuthUser"], "grafana")
            self.assertEqual(source["secureJsonData"], {"basicAuthPassword": "$TELEMETRY_REMOTE_PASSWORD"})
            self.assertNotIn("isDefault", source)
        self.assertNotIn("s3cretPassw0rd", rendered.text("grafana/provisioning/datasources/datasources.yml"))

        groups = {group["name"]: group for group in rendered.groups()}
        self.assertEqual(set(groups), {"devops", "apps"})
        local = {rule["uid"] for rule in groups["devops"]["rules"]}
        remote = {rule["uid"] for rule in groups["apps"]["rules"]}
        self.assertEqual({uid.removeprefix("local-") for uid in local},
                         {uid.removeprefix("remote-") for uid in remote} - {"telemetry"})
        self.assertIn("remote-telemetry", remote)
        for rule in groups["apps"]["rules"]:
            self.assertEqual(rule["labels"]["server"], "apps")
            self.assertTrue(all(step["datasourceUid"] in ("prometheus-remote", "loki-remote", "__expr__")
                                for step in rule["data"]), rule["uid"])
        for rule in groups["devops"]["rules"]:
            self.assertEqual(rule["labels"]["server"], "devops")
            self.assertEqual(rule["execErrState"], "Error")

    def test_given_a_viewer_when_rendered_then_remote_rules_keep_their_last_state_on_errors_but_telemetry_alerts(self):
        # An unreachable remote is telemetry-unreachable's alert alone: the other remote rules neither fire
        # DatasourceError nor resolve, and an empty answer is no alert either (noDataState OK).
        rules = self.render({**DOMAIN, **REMOTE}).rules()
        for uid, rule in rules.items():
            with self.subTest(uid=uid):
                expected = {"remote-telemetry": "Alerting"}.get(uid, "KeepLast" if uid.startswith("remote-") else "Error")
                self.assertEqual(rule["execErrState"], expected)
                self.assertEqual(rule["noDataState"], "OK")

    def test_given_a_remote_url_with_a_trailing_slash_when_rendered_then_one_slash_ends_it(self):
        rendered = self.render({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_URL": "https://telemetry.techcraftsmen.net/"})
        self.assertEqual(rendered.datasources()["loki-remote"]["url"], "https://telemetry.techcraftsmen.net/")

    def test_given_telemetry_users_when_rendered_then_watched_with_no_resource_or_application_rules(self):
        self.assertEqual(role({**DOMAIN, **WATCHED}), "watched")
        self.assertEqual(servers({**DOMAIN, **WATCHED}), [("local", "apps")])
        rendered = self.render({**DOMAIN, **WATCHED})
        self.assertEqual(set(rendered.datasources()), {"prometheus-local", "loki-local"})
        self.assertEqual(rendered.rules(), {})
        self.assertEqual(json.loads(rendered.text("prometheus/watchdog.json")), [])

    def test_given_telemetry_users_and_a_watchdog_url_when_rendered_then_one_watchdog_rule_and_the_target_file(self):
        url = "https://grafana-dev.techcraftsmen.net/api/health"
        rendered = self.render({**DOMAIN, **WATCHED, "TELEMETRY_WATCHDOG_URL": url})
        self.assertEqual(json.loads(rendered.text("prometheus/watchdog.json")), [{"targets": [url]}])
        self.assertEqual(set(rendered.rules()), {"local-watchdog"})

    def test_given_remote_settings_and_telemetry_users_when_rendered_then_it_is_refused(self):
        self.assert_refused({**DOMAIN, **REMOTE, "TELEMETRY_USERS": WATCHED["TELEMETRY_USERS"]},
                            "TELEMETRY_USERS", "TELEMETRY_REMOTE")
        with self.assertRaises(SettingsError):
            role({**REMOTE, "TELEMETRY_USERS": "grafana:x"})

    def test_given_part_of_the_remote_settings_when_rendered_then_it_is_refused_naming_the_missing_ones(self):
        self.assert_refused({**DOMAIN, "TELEMETRY_REMOTE_URL": REMOTE["TELEMETRY_REMOTE_URL"]},
                            "missing TELEMETRY_REMOTE_USER, TELEMETRY_REMOTE_PASSWORD$")
        self.assert_refused({**DOMAIN, "TELEMETRY_REMOTE_NAME": "apps"},
                            "missing TELEMETRY_REMOTE_URL, TELEMETRY_REMOTE_USER, TELEMETRY_REMOTE_PASSWORD$")

    def test_given_a_watchdog_url_without_telemetry_users_when_rendered_then_it_is_refused(self):
        # Only the watched host watches the viewer: anywhere else the setting would be ignored in silence.
        url = "https://grafana-dev.techcraftsmen.net/api/health"
        self.assert_refused({**DOMAIN, "TELEMETRY_WATCHDOG_URL": url}, "TELEMETRY_WATCHDOG_URL", "TELEMETRY_USERS")
        self.assert_refused({**DOMAIN, **REMOTE, "TELEMETRY_WATCHDOG_URL": url}, "TELEMETRY_WATCHDOG_URL")


class DeletionTests(TelemetryTestCase):
    """Grafana keeps a provisioned object that drops out of the files: each one the renderer can produce and
    does not this time is deleted, by the key Grafana 12.1 accepts (data sources by name, rules by uid)."""

    ALERTING = "grafana/provisioning/alerting"

    def deletions(self, rendered):
        rules = rendered.yaml(f"{self.ALERTING}/rules.yml").get("deleteRules", [])
        sources = rendered.yaml("grafana/provisioning/datasources/datasources.yml")["deleteDatasources"]
        return ({entry["uid"] for entry in rules if entry["orgId"] == 1},
                [entry["name"] for entry in sources if entry["orgId"] == 1],
                rendered.yaml(f"{self.ALERTING}/contact-points.yml").get("deleteContactPoints", []),
                rendered.yaml(f"{self.ALERTING}/templates.yml").get("deleteTemplates", []),
                rendered.yaml(f"{self.ALERTING}/policies.yml").get("resetPolicies", []))

    def test_given_a_single_machine_when_rendered_then_every_remote_object_and_telegram_are_deleted(self):
        rendered = self.render(DOMAIN)
        rules, sources, points, templates, policies = self.deletions(rendered)
        self.assertEqual(rules, {f"remote-{slug}" for slug in telemetry_config.RULE_SLUGS}
                         | {"remote-telemetry", "local-watchdog"})
        self.assertEqual(sources, ["Prometheus", "Loki", "Prometheus (remote)", "Loki (remote)"])
        self.assertEqual(points, [{"orgId": 1, "uid": "telegram"}])
        self.assertEqual(templates, [{"orgId": 1, "name": "yggdrasil.message"}])
        self.assertEqual(policies, [1])
        self.assertFalse(rules & set(rendered.rules()))

    def test_given_a_viewer_with_telegram_when_rendered_then_nothing_of_its_own_is_deleted_but_the_watchdog(self):
        rendered = self.render({**DOMAIN, **REMOTE, **TELEGRAM})
        rules, sources, points, templates, policies = self.deletions(rendered)
        self.assertEqual(rules, {"local-watchdog"})
        self.assertEqual(sources, ["Prometheus", "Loki"])
        self.assertEqual((points, templates, policies), ([], [], []))
        self.assertEqual(len(rendered.rules()), 2 * len(telemetry_config.RULE_SLUGS) + 1)

    def test_given_a_watched_host_when_rendered_then_every_resource_and_application_rule_of_both_servers_is_deleted(self):
        rendered = self.render({**DOMAIN, **WATCHED, "TELEMETRY_WATCHDOG_URL": "https://grafana-dev.techcraftsmen.net/api/health"})
        rules, sources, *_ = self.deletions(rendered)
        self.assertEqual(rules, {f"{key}-{slug}" for key in ("local", "remote") for slug in telemetry_config.RULE_SLUGS}
                         | {"remote-telemetry"})
        self.assertEqual(sources, ["Prometheus", "Loki", "Prometheus (remote)", "Loki (remote)"])
        self.assertEqual(set(rendered.rules()), {"local-watchdog"})

    def test_given_any_role_when_rendered_then_every_rule_is_one_the_others_would_delete(self):
        # The deletable set is complete: whatever one role renders, another role's render deletes.
        roles = [{**DOMAIN}, {**DOMAIN, **REMOTE}, {**DOMAIN, **WATCHED, "TELEMETRY_WATCHDOG_URL": "https://x.example.com/"}]
        rendered = [set(self.render(settings).rules()) for settings in roles]
        deleted = [self.deletions(self.render(settings))[0] for settings in roles]
        everything = set().union(*rendered)
        for own, gone in zip(rendered, deleted):
            self.assertEqual(own | gone, everything)
            self.assertFalse(own & gone)


class SettingsTests(TelemetryTestCase):
    def test_given_a_telegram_token_without_a_chat_id_when_rendered_then_it_is_refused(self):
        self.assert_refused({**DOMAIN, "TELEGRAM_BOT_TOKEN": TELEGRAM["TELEGRAM_BOT_TOKEN"]}, "TELEGRAM_CHAT_ID")
        self.assert_refused({**DOMAIN, "TELEGRAM_CHAT_ID": TELEGRAM["TELEGRAM_CHAT_ID"]}, "TELEGRAM_BOT_TOKEN")

    def test_given_an_invalid_server_name_or_http_url_or_a_password_with_a_dollar_when_rendered_then_it_is_refused(self):
        cases = [
            ({**DOMAIN, "TELEMETRY_LOCAL_NAME": "DevOps"}, "TELEMETRY_LOCAL_NAME"),
            ({**DOMAIN, "TELEMETRY_LOCAL_NAME": "1devops"}, "TELEMETRY_LOCAL_NAME"),
            ({**DOMAIN, "TELEMETRY_LOCAL_NAME": "a" * 21}, "TELEMETRY_LOCAL_NAME"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_NAME": "apps server"}, "TELEMETRY_REMOTE_NAME"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_NAME": "devops"}, "TELEMETRY_REMOTE_NAME.*TELEMETRY_LOCAL_NAME|differ"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_URL": "http://telemetry.techcraftsmen.net"}, "TELEMETRY_REMOTE_URL.*https://"),
            ({**DOMAIN, **WATCHED, "TELEMETRY_WATCHDOG_URL": "http://grafana-dev.techcraftsmen.net/api/health"},
             "TELEMETRY_WATCHDOG_URL.*https://"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_PASSWORD": "pa$$word"}, "TELEMETRY_REMOTE_PASSWORD.*letters and digits"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_PASSWORD": "pass-word"}, "TELEMETRY_REMOTE_PASSWORD"),
            ({**DOMAIN, **REMOTE, "TELEMETRY_REMOTE_USER": "graf:ana"}, "TELEMETRY_REMOTE_USER"),
            ({**DOMAIN, "TELEMETRY_USERS": "grafana"}, "TELEMETRY_USERS"),
            ({**DOMAIN, **TELEGRAM, "TELEGRAM_BOT_TOKEN": "12$3:abc"}, "TELEGRAM_BOT_TOKEN"),
            ({**DOMAIN, **TELEGRAM, "TELEGRAM_CHAT_ID": "my chat"}, "TELEGRAM_CHAT_ID"),
            ({**TELEGRAM}, "DOMAIN"),
        ]
        for settings, pattern in cases:
            with self.subTest(settings=settings):
                stderr = self.assert_refused(settings, pattern)
                self.assertNotIn("s3cretPassw0rd", stderr)
                self.assertNotIn("pa$$word", stderr, "a secret is never echoed")

    def test_given_any_settings_when_rendered_then_every_dollar_in_provisioning_is_doubled_but_the_two_references(self):
        # Every $ in a field Grafana expands; the fields it passes on as written keep their single $.
        for settings in ({**DOMAIN}, {**DOMAIN, **REMOTE, **TELEGRAM}, {**DOMAIN, **WATCHED, **TELEGRAM,
                         "TELEMETRY_WATCHDOG_URL": "https://grafana-dev.techcraftsmen.net/api/health"}):
            with self.subTest(settings=sorted(settings)):
                rendered = self.render(settings)
                files = sorted((rendered.root / "grafana/provisioning").rglob("*.yml"))
                self.assertTrue(files)
                for path in files:
                    for expanded, text in strings(yaml.safe_load(path.read_text(encoding="utf-8")),
                                                  NOT_EXPANDED.get(path.name, set())):
                        if expanded:
                            for reference in REFERENCES:
                                text = text.replace(reference, "")
                            for run in re.findall(r"\$+", text):
                                self.assertEqual(len(run) % 2, 0, f"a single $ in {path.name}: {text}")
                        else:
                            self.assertNotIn("$$", text, f"Grafana does not expand this field of {path.name}")

    def test_given_the_fields_grafana_expands_when_escaped_then_only_those_double_their_dollars(self):
        # Measured on grafana/grafana:12.1.0 (Task 3, 2026-12-08): see NOT_EXPANDED in telemetry_config.py.
        self.assertEqual(telemetry_config.NOT_EXPANDED,
                         {"rules": {"model", "annotations"}, "templates": {"template"}})
        rule = {"title": "t$", "labels": {"l": "l$"}, "condition": "C$",
                "data": [{"datasourceUid": "d$", "model": {"expr": "e$", "expression": "$A"}}],
                "annotations": {"summary": "s$"}}
        self.assertEqual(telemetry_config.escape(rule, telemetry_config.NOT_EXPANDED["rules"]),
                         {"title": "t$$", "labels": {"l": "l$$"}, "condition": "C$$",
                          "data": [{"datasourceUid": "d$$", "model": {"expr": "e$", "expression": "$A"}}],
                          "annotations": {"summary": "s$"}})
        self.assertEqual(telemetry_config.escape({"name": "n$", "template": "t$"}, telemetry_config.NOT_EXPANDED["templates"]),
                         {"name": "n$$", "template": "t$"})
        for kind in ("datasources", "contact-points", "policies", "dashboards"):
            self.assertEqual(telemetry_config.escape({"a": ["$x"]}, telemetry_config.NOT_EXPANDED.get(kind, set())),
                             {"a": ["$$x"]}, kind)

    def test_given_rules_when_rendered_then_queries_reach_their_data_source_with_single_dollars(self):
        rules = self.render({**DOMAIN, **REMOTE}).rules()
        self.assertIn('"app", "$1", "router"', expression(rules["local-errors"]))
        self.assertIn('"app", "$1", "stack"', expression(rules["remote-error-logs"]))
        self.assertEqual(query(rules["remote-telemetry"], "C")["model"]["expression"], "$A + $B * 0")
        raw = yaml.safe_load(self.render({**DOMAIN, **REMOTE}).text("grafana/provisioning/alerting/rules.yml"))
        self.assertNotIn("$$", json.dumps(raw), "nothing in the rules is expanded: no $ is doubled")

        rendered = self.render({**DOMAIN, **REMOTE, **TELEGRAM})
        everything = "".join(path.read_text(encoding="utf-8") for path in rendered.root.rglob("*") if path.is_file())
        self.assertNotIn(REMOTE["TELEMETRY_REMOTE_PASSWORD"], everything)
        self.assertNotIn(TELEGRAM["TELEGRAM_BOT_TOKEN"], everything)
        self.assertIn("$TELEGRAM_BOT_TOKEN", rendered.text("grafana/provisioning/alerting/contact-points.yml"))

    def test_given_an_out_directory_that_is_not_empty_when_rendered_then_it_is_refused(self):
        out = pathlib.Path(self.temp.name, "used")
        out.mkdir()
        (out / "stale.yml").write_text("x", encoding="utf-8")
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, DOMAIN, clear=True), contextlib.redirect_stderr(stderr):
            code = telemetry_config.main(["--out", str(out), "--dashboards", str(self.empty_dashboards)])
        self.assertEqual(code, 2)
        self.assertRegex(stderr.getvalue(), "^telemetry: .*not empty")

    def test_given_a_render_when_written_then_directories_are_755_and_files_644(self):
        # platform.sh renders under a umask of 077 (the store's files are private); Grafana reads these as "other".
        old = os.umask(0o077)
        try:
            rendered = self.render({**DOMAIN, **TELEGRAM}, passwd=PASSWD)
        finally:
            os.umask(old)
        paths = [rendered.root, *rendered.root.rglob("*")]
        for path in paths:
            mode = stat.S_IMODE(path.stat().st_mode)
            self.assertEqual(mode, 0o755 if path.is_dir() else 0o644, path)

    def test_given_a_render_when_written_then_grafana_finds_every_provisioning_directory_it_reads(self):
        # The tree replaces the image's /etc/grafana/provisioning, and Grafana 12.1 logs an error at every start
        # for a missing plugins directory (seen live), though nothing is provisioned there.
        rendered = self.render(DOMAIN)
        for name in ("datasources", "dashboards", "alerting", "plugins"):
            self.assertTrue((rendered.root / "grafana/provisioning" / name).is_dir(), name)


class TelegramTests(TelemetryTestCase):
    def test_given_telegram_when_rendered_then_the_contact_point_reads_the_token_from_the_environment_and_policies_group_and_repeat(self):
        rendered = self.render({**DOMAIN, **TELEGRAM, "PLATFORM_HOST_SUFFIX": "-dev"})
        points = rendered.yaml("grafana/provisioning/alerting/contact-points.yml")
        self.assertEqual(points["apiVersion"], 1)
        [point] = points["contactPoints"]
        [receiver] = point["receivers"]
        self.assertEqual(receiver["type"], "telegram")
        self.assertEqual(receiver["settings"]["bottoken"], "$TELEGRAM_BOT_TOKEN")
        self.assertEqual(receiver["settings"]["chatid"], "-1001234567890")
        self.assertEqual(receiver["settings"]["message"], '{{ template "yggdrasil.message" . }}')
        self.assertIs(receiver["disableResolveMessage"], False)

        [policy] = rendered.yaml("grafana/provisioning/alerting/policies.yml")["policies"]
        self.assertEqual(policy["receiver"], point["name"])
        self.assertEqual(policy["group_by"], ["alertname", "server"])
        self.assertEqual(policy["repeat_interval"], "4h")

        [template] = rendered.yaml("grafana/provisioning/alerting/templates.yml")["templates"]
        self.assertEqual(template["name"], "yggdrasil.message")
        body = template["template"]
        self.assertIn('{{ define "yggdrasil.message" }}', body)
        for field in (".Labels.alertname", ".Labels.server", ".Labels.app", ".Labels.environment", ".Annotations.summary"):
            self.assertIn(field, body)
        self.assertIn("https://grafana-dev.techcraftsmen.net/d/yggdrasil-overview", body)
        self.assertNotIn("$labels", body)
        self.assertNotRegex(body, r"\.Message|Log|line", "never a log line")

    def test_given_telegram_without_a_host_suffix_when_rendered_then_the_link_is_the_plain_grafana_host(self):
        rendered = self.render({**DOMAIN, **TELEGRAM})
        [template] = rendered.yaml("grafana/provisioning/alerting/templates.yml")["templates"]
        self.assertIn("https://grafana.techcraftsmen.net/d/yggdrasil-overview", template["template"])


class UsersTests(TelemetryTestCase):
    def test_given_a_passwd_file_when_rendered_then_users_prom_lists_the_human_and_service_accounts_only(self):
        text = self.render(DOMAIN, passwd=PASSWD).text("textfile/users.prom")
        series = [line for line in text.splitlines() if not line.startswith("#")]
        self.assertEqual(series, [
            'yggdrasil_user_info{uid="1000",user="artur"} 1',
            'yggdrasil_user_info{uid="1001",user="ygg"} 1',
            'yggdrasil_user_info{uid="1002",user="ci"} 1',
            'yggdrasil_user_info{uid="59999",user="renovate"} 1',
        ])
        self.assertIn("# TYPE yggdrasil_user_info gauge", text)


class DashboardTests(TelemetryTestCase):
    FIXTURE = {
        "uid": "fixture",
        "title": "Fixture",
        "templating": {"list": [
            {"name": "server", "type": "custom", "query": "", "options": [], "current": {}},
            {"name": "other", "type": "custom", "query": "a,b"},
        ]},
        "panels": [{
            "datasource": {"type": "prometheus", "uid": "prometheus-${server}"},
            "targets": [{"expr": 'label_replace(up, "app", "$1", "router", "^(.+)-(__ENVIRONMENTS__)(-[a-z0-9-]+)?@docker$")'}],
        }],
    }

    def write_fixture(self):
        directory = pathlib.Path(self.temp.name, "dashboards")
        directory.mkdir()
        (directory / "fixture.json").write_text(json.dumps(self.FIXTURE), encoding="utf-8")
        (directory / "README.md").write_text("not a dashboard", encoding="utf-8")
        return directory

    def test_given_a_dashboard_when_rendered_then_its_server_variable_lists_the_servers(self):
        rendered = self.render({**DOMAIN, **REMOTE}, dashboards=self.write_fixture())
        self.assertEqual(sorted(p.name for p in (rendered.root / "grafana/dashboards").iterdir()), ["fixture.json"])
        dashboard = json.loads(rendered.text("grafana/dashboards/fixture.json"))
        server = dashboard["templating"]["list"][0]
        self.assertEqual(server["options"], [
            {"text": "devops", "value": "local", "selected": True},
            {"text": "apps", "value": "remote", "selected": False},
        ])
        self.assertEqual(server["current"], {"text": "devops", "value": "local"})
        self.assertEqual(server["query"], "devops : local,apps : remote")
        self.assertEqual(dashboard["templating"]["list"][1], self.FIXTURE["templating"]["list"][1])
        self.assertEqual(dashboard["panels"][0]["datasource"]["uid"], "prometheus-${server}", "not expanded")

    def test_given_a_single_machine_when_rendered_then_the_server_variable_has_the_local_server_only(self):
        dashboard = json.loads(self.render(DOMAIN, dashboards=self.write_fixture()).text("grafana/dashboards/fixture.json"))
        self.assertEqual(dashboard["templating"]["list"][0]["options"], [{"text": "local", "value": "local", "selected": True}])

    def test_given_a_dashboard_with_the_environments_placeholder_when_rendered_then_it_lists_every_environment_but_ports(self):
        dashboard = json.loads(self.render(DOMAIN, dashboards=self.write_fixture()).text("grafana/dashboards/fixture.json"))
        self.assertEqual(dashboard["panels"][0]["targets"][0]["expr"],
                         'label_replace(up, "app", "$1", "router", "^(.+)-(development|homologation|production)(-[a-z0-9-]+)?@docker$")')

    def test_given_a_dashboard_with_the_production_placeholder_when_rendered_then_it_has_the_rules_production_environments(self):
        directory = self.write_fixture()
        fixture = {**self.FIXTURE, "panels": [{"expr": 'up{environment=~"__PRODUCTION__"}'}]}
        (directory / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
        rendered = self.render(DOMAIN, dashboards=directory)
        dashboard = json.loads(rendered.text("grafana/dashboards/fixture.json"))
        self.assertEqual(dashboard["panels"][0]["expr"], 'up{environment=~"production"}')
        self.assertIn('environment=~"production"', expression(rendered.rules()["local-down"]))

    def test_given_a_multi_server_variable_when_rendered_then_every_server_is_selected(self):
        directory = self.write_fixture()
        fixture = json.loads(json.dumps(self.FIXTURE))
        fixture["templating"]["list"][0]["multi"] = True
        (directory / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
        dashboard = json.loads(self.render({**DOMAIN, **REMOTE}, dashboards=directory).text("grafana/dashboards/fixture.json"))
        server = dashboard["templating"]["list"][0]
        self.assertEqual(server["current"], {"text": ["devops", "apps"], "value": ["local", "remote"]})
        self.assertEqual([o["selected"] for o in server["options"]], [True, True])

    def test_given_a_dashboard_that_is_not_json_when_rendered_then_it_is_refused(self):
        directory = self.write_fixture()
        (directory / "broken.json").write_text("{", encoding="utf-8")
        code, stderr, _ = self.run_renderer(DOMAIN, dashboards=directory)
        self.assertEqual(code, 2)
        self.assertIn("broken.json", stderr)


class CatalogTests(TelemetryTestCase):
    def test_given_the_catalog_when_rendered_then_production_rules_name_the_environments_that_are_not_on_demand(self):
        catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
        catalog["environments"].append({"id": "staging", "name": "Staging"})
        path = pathlib.Path(self.temp.name, "catalog.yaml")
        path.write_text(yaml.safe_dump(catalog), encoding="utf-8")
        rules = self.render(DOMAIN, catalog=path).rules()
        for uid in ("local-down", "local-degraded", "local-errors", "local-error-logs"):
            with self.subTest(uid=uid):
                self.assertIn("production|staging", expression(rules[uid]))
                self.assertNotRegex(expression(rules[uid]), "development|homologation|local")

    def test_given_the_repository_catalog_when_rendered_then_production_is_the_only_production_environment(self):
        rules = self.render(DOMAIN).rules()
        self.assertIn('environment=~"production"', expression(rules["local-down"]))


# What the status-down rule reads (see test_dashboards.QueryBehaviourTests for what it does on each series).
STATUS_UNAVAILABLE = ('(up{job="catalog",app="status"} == 0) or yggdrasil_status_ready '
                      'or (absent(up{job="catalog"}) - 1)')


class RuleTests(TelemetryTestCase):
    def setUp(self):
        super().setUp()
        self.viewer = self.render({**DOMAIN, **REMOTE}).rules()

    def both(self, name):
        """The rule for the local and the remote server of a viewer."""
        return [(self.viewer[f"local-{name}"], "devops", "prometheus-local", "loki-local"),
                (self.viewer[f"remote-{name}"], "apps", "prometheus-remote", "loki-remote")]

    def assert_rule(self, rule, server, kind, value, duration):
        self.assertEqual(rule["labels"]["server"], server)
        self.assertEqual(threshold(rule), (kind, value))
        self.assertEqual(rule["for"], duration)
        self.assertEqual(rule["noDataState"], "OK")
        self.assertIn("summary", rule["annotations"])
        self.assertNotIn("$labels", rule["annotations"]["summary"])
        self.assertNotIn("$values", rule["annotations"]["summary"])

    def assert_pipeline(self, rule, datasource):
        """A query, a reduce to its last value, a threshold on that: the condition."""
        a = query(rule, "A")
        self.assertEqual(a["datasourceUid"], datasource)
        self.assertGreater(a["relativeTimeRange"]["from"], 0)
        reduce = query(rule, "B")
        self.assertEqual(reduce["datasourceUid"], "__expr__")
        self.assertEqual((reduce["model"]["type"], reduce["model"]["expression"], reduce["model"]["reducer"]),
                         ("reduce", "A", "last"))
        self.assertEqual(rule["condition"], "C")
        condition = query(rule, "C")["model"]
        self.assertEqual((condition["type"], condition["expression"]), ("threshold", "B"))

    def test_given_the_cpu_rule_when_rendered_then_the_whole_machine_above_90_percent_for_15m(self):
        for rule, server, prometheus, _ in self.both("cpu"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 90, "15m")
            self.assertEqual(expression(rule), '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))')

    def test_given_the_memory_rule_when_rendered_then_available_below_10_percent_for_10m(self):
        for rule, server, prometheus, _ in self.both("memory"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "lt", 10, "10m")
            self.assertEqual(expression(rule), "max without (app, system, kind, instance, job) "
                                               "(100 * node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)")

    def test_given_the_disk_rule_when_rendered_then_real_filesystems_above_85_percent_for_15m(self):
        for rule, server, prometheus, _ in self.both("disk"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 85, "15m")
            expr = expression(rule)
            self.assertTrue(expr.startswith("max without (app, system, kind, instance, job) ("), expr)
            self.assertIn("node_filesystem_avail_bytes{", expr)
            self.assertIn("node_filesystem_size_bytes{", expr)
            fstype = re.search(r'fstype=~"([^"]+)"', expr).group(1)
            for real in ("ext4", "ext3", "xfs", "btrfs", "zfs", "vfat"):
                self.assertRegex(real, f"^(?:{fstype})$")
            for virtual in ("tmpfs", "overlay", "squashfs", "nsfs", "proc", "fuse.lxcfs"):
                self.assertNotRegex(virtual, f"^(?:{fstype})$")
            mounts = re.search(r'mountpoint!~"([^"]+)"', expr).group(1)
            for internal in ("/var/lib/docker/volumes/x", "/home/ci/.local/share/docker/overlay2/x", "/run/user/1001",
                             "/etc/hosts", "/etc/resolv.conf", "/textfile", "/snap/core/1"):
                self.assertRegex(internal, f"^(?:{mounts})$")
            for real in ("/", "/home", "/boot/efi", "/srv/data"):
                self.assertNotRegex(real, f"^(?:{mounts})$")
            self.assertNotIn("\\", expr, "PromQL strings reject \\. : character classes instead")

    def test_given_the_down_rule_when_rendered_then_production_applications_and_platform_components_for_5m(self):
        for rule, server, prometheus, _ in self.both("down"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 0, "5m")
            expr = expression(rule)
            # Every kind of application in production, never an on-demand environment.
            self.assertIn('yggdrasil_application_status{status="down",on_demand="false",environment=~"production"}', expr)
            self.assertNotIn("kind=~", expr)
            # Platform components from the status API (one series, no environment).
            self.assertIn('yggdrasil_application_status{status="down",kind="platform"}', expr)
            # ...or, where no status series exists for that app and the host has no status API, its target.
            self.assertIn('(1 - up{job="catalog",kind="platform"}) unless on (app) yggdrasil_application_status'
                          ' unless on () up{job="catalog",app="status"}', expr)

    def test_given_the_degraded_rule_when_rendered_then_production_applications_degraded_for_15m(self):
        for rule, server, prometheus, _ in self.both("degraded"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 0, "15m")
            expr = expression(rule)
            self.assertIn('yggdrasil_application_status{status="degraded",on_demand="false",environment=~"production"}', expr)
            self.assertIn('yggdrasil_application_status{status="degraded",kind="platform"}', expr)
            self.assertNotIn("up{", expr)

    def test_given_the_errors_rules_when_rendered_then_5xx_ratio_over_10m_with_20_requests_and_error_lines(self):
        router = "(.+)-(production)(-[a-z0-9-]+)?@docker"
        for rule, server, prometheus, loki in self.both("errors"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 5, "0s")
            expr = expression(rule)
            total = ('sum by (app, environment) (label_replace(label_replace('
                     f'increase(traefik_router_requests_total{{router=~"{router}"}}[10m]), '
                     f'"app", "$1", "router", "{router}"), "environment", "$2", "router", "{router}"))')
            errors = total.replace('{router=~', '{code=~"5..",router=~')
            self.assertEqual(expr, f"(100 * {errors} / {total}) and on (app, environment) ({total} >= 20)")
            for name, app in (("heimdall-api-production@docker", "heimdall-api"),
                              ("dotnet-libraries-docs-production-root@docker", "dotnet-libraries-docs")):
                self.assertEqual(re.fullmatch(router, name).group(1), app)
            self.assertIsNone(re.fullmatch(router, "heimdall-api-development@docker"))
        for rule, server, _, loki in self.both("error-logs"):
            self.assert_pipeline(rule, loki)
            self.assert_rule(rule, server, "gt", 50, "0s")
            self.assertEqual(query(rule)["model"]["queryType"], "instant")
            self.assertEqual(expression(rule), (
                'sum by (app, environment) (label_replace(count_over_time('
                '{environment=~"production",level=~"(?i)(error|fatal|critical)"}[10m]), '
                '"app", "$1", "stack", "(.+)-(production)"))'))

    def test_given_the_status_rules_when_rendered_then_a_refresh_older_than_120s_or_its_target_down_for_5m(self):
        for rule, server, prometheus, _ in self.both("status-stale"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "gt", 120, "0s")
            self.assertEqual(expression(rule), "time() - yggdrasil_status_last_refresh_timestamp_seconds")
        for rule, server, prometheus, _ in self.both("status-down"):
            self.assert_pipeline(rule, prometheus)
            self.assert_rule(rule, server, "lt", 1, "5m")
            self.assertEqual(expression(rule), STATUS_UNAVAILABLE)
            summary = rule["annotations"]["summary"]
            for case in ("not reach", "not ready", "no targets"):
                self.assertIn(case, summary)
            self.assertNotIn("$", rule["title"] + "".join(rule["labels"].values()))

    def test_given_the_provisioned_sources_when_rendered_then_grafana_is_told_not_to_ask_them_for_rules(self):
        # Neither Prometheus nor Loki of this setup holds rules, and the remote route answers 404 to the
        # rules API: without this, the alert rules page shows an error for them.
        for sources in (self.render(DOMAIN).datasources(), self.render({**DOMAIN, **REMOTE}).datasources()):
            for uid, source in sources.items():
                self.assertIs(source["jsonData"]["manageAlerts"], False, uid)

    def test_given_a_viewer_when_rendered_then_telemetry_unreachable_alerts_on_errors_of_both_remote_sources(self):
        rule = self.viewer["remote-telemetry"]
        self.assertNotIn("local-telemetry", self.viewer)
        self.assertEqual(rule["execErrState"], "Alerting")
        self.assertEqual(rule["noDataState"], "OK")
        self.assertEqual(rule["for"], "5m")
        self.assertEqual(rule["labels"]["server"], "apps")
        self.assertEqual(query(rule, "A")["datasourceUid"], "prometheus-remote")
        self.assertEqual(query(rule, "B")["datasourceUid"], "loki-remote")
        # The condition reads both queries, so Grafana runs (and fails on) each.
        math = query(rule, "C")["model"]
        self.assertEqual((math["type"], math["expression"]), ("math", "$A + $B * 0"))
        self.assertEqual(rule["condition"], "D")
        self.assertEqual(query(rule, "D")["model"]["expression"], "C")
        self.assertEqual(threshold(rule), ("lt", 0))
        for rule in self.render({**DOMAIN}).rules().values():
            self.assertNotEqual(rule["execErrState"], "Alerting")

    def test_given_a_watched_host_with_a_watchdog_when_rendered_then_the_probe_failing_for_5m(self):
        rules = self.render({**DOMAIN, **WATCHED, "TELEMETRY_WATCHDOG_URL": "https://grafana-dev.techcraftsmen.net/api/health"}).rules()
        rule = rules["local-watchdog"]
        self.assert_pipeline(rule, "prometheus-local")
        self.assert_rule(rule, "apps", "lt", 1, "5m")
        self.assertEqual(expression(rule), 'probe_success{job="watchdog"}')
        self.assertNotIn("local-watchdog", self.viewer)
        self.assertNotIn("local-watchdog", self.render(DOMAIN).rules())

    def test_given_any_rule_when_rendered_then_its_title_names_the_server_and_its_uid_fits_grafana(self):
        for uid, rule in self.viewer.items():
            self.assertRegex(uid, r"^(local|remote)-[a-z-]+$")
            self.assertLessEqual(len(uid), 40)
            self.assertIn(f"({rule['labels']['server']})", rule["title"])
        self.assertEqual(len({rule["title"] for rule in self.viewer.values()}), len(self.viewer))


if __name__ == "__main__":
    unittest.main()
