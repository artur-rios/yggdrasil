"""Tests for scripts/catalog.py.   python3 -m unittest discover -s scripts"""

import contextlib
import copy
import fnmatch
import io
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import catalog as c

BASE = {
    "owner": "someone",
    "environments": [
        {"id": "dev", "name": "Dev", "mode": "ports", "trigger": "manual"},
        {"id": "staging", "name": "Staging", "trigger": "branch", "branches": "release/*"},
        {"id": "prod", "name": "Prod", "trigger": "release", "agent": "vps"},
    ],
    "systems": [
        {"id": "shop", "name": "Shop", "applications": [
            {"id": "shop-api", "name": "API", "kind": "api", "health": "http://shop-api:8080/healthz"},
            {"id": "shop-web", "name": "Web", "kind": "web", "health": "http://shop-web:8080/healthz",
             "environments": {"staging": {}, "prod": {"approval": True, "waitTimeout": 900}}},
        ]},
        {"id": "platform", "name": "Platform", "applications": [
            {"id": "traefik", "name": "Traefik", "kind": "platform", "health": "http://traefik:8082/ping"},
        ]},
    ],
}


def catalog(**changes):
    value = copy.deepcopy(BASE)
    value.update(changes)
    return value


def run_cli(value, *argv):
    """main(argv) against `value` instead of the repository's catalog: (exit status, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    out.reconfigure = lambda **_: None  # main() asks stdout for plain LF line endings
    with mock.patch.object(c, "load", return_value=value), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = c.main(list(argv))
    return status, out.getvalue(), err.getvalue()


class ValidateTests(unittest.TestCase):
    def test_given_a_valid_catalog_when_validated_then_there_are_no_errors(self):
        self.assertEqual(c.validate(catalog()), [])

    def test_given_the_repository_catalog_when_loaded_then_it_is_valid(self):
        c.load()

    def test_given_no_environments_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("environments" in e for e in c.validate(catalog(environments=[]))))

    def test_given_duplicate_environment_ids_when_validated_then_it_is_an_error(self):
        envs = copy.deepcopy(BASE["environments"]) + [{"id": "dev", "name": "Again"}]
        self.assertTrue(any("duplicate 'dev'" in e for e in c.validate(catalog(environments=envs))))

    def test_given_two_applications_with_the_same_project_name_when_validated_then_it_is_an_error(self):
        envs = copy.deepcopy(BASE["environments"]) + [{"id": "api-dev", "name": "API dev"}]
        value = catalog(environments=envs)
        # shop-api in dev and shop in api-dev would both be the Compose project shop-api-dev.
        value["systems"][0]["applications"].append(
            {"id": "shop", "name": "Shop", "kind": "worker", "health": "http://shop:8080/healthz"})
        self.assertTrue(any("Compose project 'shop-api-dev'" in e for e in c.validate(value)))

    def test_given_bad_mode_and_trigger_when_validated_then_both_are_reported(self):
        envs = [{"id": "x", "name": "X", "mode": "nope", "trigger": "never"}]
        errors = c.validate(catalog(environments=envs, systems=[]))
        self.assertTrue(any(".mode" in e for e in errors))
        self.assertTrue(any(".trigger" in e for e in errors))

    def test_given_branch_trigger_without_branches_when_validated_then_it_is_an_error(self):
        envs = [{"id": "x", "name": "X", "trigger": "branch"}]
        self.assertTrue(any("branches: required" in e for e in c.validate(catalog(environments=envs, systems=[]))))

    def test_given_an_override_for_an_unknown_environment_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["systems"][0]["applications"][0]["environments"] = {"qa": {}}
        self.assertTrue(any("environments.qa" in e for e in c.validate(value)))

    def test_given_an_override_renaming_the_environment_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["systems"][0]["applications"][0]["environments"] = {"dev": {"name": "Mine"}}
        self.assertTrue(any("cannot rename" in e for e in c.validate(value)))

    def test_given_an_unknown_option_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["environments"][0]["replicas"] = 2
        self.assertTrue(any("unknown option" in e for e in c.validate(value)))

    def test_given_a_non_positive_timeout_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["environments"][0]["waitTimeout"] = 0
        self.assertTrue(any("waitTimeout" in e for e in c.validate(value)))

    def test_given_a_boolean_for_a_number_when_validated_then_it_is_an_error(self):
        # YAML's `true` is a Python bool, which is an int: it must not pass as a timeout of 1.
        value = catalog()
        value["environments"][2]["checksTimeout"] = True
        value["systems"][0]["applications"][1]["environments"]["prod"]["keepImages"] = True
        errors = c.validate(value)
        self.assertTrue(any("prod'.checksTimeout" in e for e in errors), errors)
        self.assertTrue(any("environments.prod.keepImages" in e for e in errors), errors)

    def test_given_valid_host_suffix_and_on_demand_when_validated_then_there_are_no_errors(self):
        value = catalog()
        value["environments"][1].update(hostSuffix="-hml", onDemand=True)
        value["systems"][0]["applications"][0].update(host="shop-api", environments={"prod": {"hostSuffix": "", "onDemand": False}})
        self.assertEqual(c.validate(value), [])

    def test_given_malformed_host_suffix_and_on_demand_when_validated_then_each_is_reported(self):
        for suffix in ("-dev-", "-Dev", ".dev", 3, None):
            with self.subTest(suffix=suffix):
                value = catalog()
                value["environments"][0]["hostSuffix"] = suffix
                self.assertTrue(any("'dev'.hostSuffix" in e for e in c.validate(value)), suffix)
        value = catalog()
        value["environments"][0]["onDemand"] = "yes"
        value["systems"][0]["applications"][1]["environments"]["prod"]["onDemand"] = 1
        errors = c.validate(value)
        self.assertTrue(any("'dev'.onDemand" in e for e in errors), errors)
        self.assertTrue(any("environments.prod.onDemand" in e for e in errors), errors)

    def test_given_a_host_that_would_not_stay_one_label_with_the_suffix_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["environments"][1]["hostSuffix"] = "-hml"
        value["systems"][0]["applications"][0]["host"] = "a" * 60
        errors = c.validate(value)
        self.assertTrue(any("'shop-api'.host" in e and "'staging'" in e for e in errors), errors)
        value["systems"][0]["applications"][0]["host"] = "api.shop"
        self.assertTrue(any("'shop-api'.host" in e for e in c.validate(value)))
        # Without a suffix in its environments, a host keeps its own rules.
        value["systems"][0]["applications"][0]["environments"] = {"prod": {}}
        self.assertEqual(c.validate(value), [])

    def test_given_a_branch_override_with_no_branches_anywhere_when_validated_then_it_is_an_error(self):
        # Neither the override nor the environment names a branch: that environment would never deploy.
        value = catalog()
        value["systems"][0]["applications"][0]["environments"] = {"dev": {"trigger": "branch"}, "staging": {}}
        errors = c.validate(value)
        self.assertTrue(any("environments.dev.branches" in e for e in errors), errors)

    def test_given_a_branch_override_relying_on_the_environment_branches_when_validated_then_it_is_valid(self):
        value = catalog()
        value["systems"][0]["applications"][0]["environments"] = {"staging": {"trigger": "branch"}}
        self.assertEqual(c.validate(value), [])

    # The status API refuses a catalog that breaks any of these at start-up (CatalogLoader.cs), on every
    # host: validate, which CI runs on every pull request, has to refuse it first.

    def test_given_an_application_without_a_name_when_validated_then_it_is_an_error(self):
        value = catalog()
        del value["systems"][0]["applications"][0]["name"]
        self.assertTrue(any("'shop-api'.name" in e for e in c.validate(value)))

    def test_given_a_system_without_a_name_or_applications_when_validated_then_both_are_errors(self):
        value = catalog()
        del value["systems"][0]["name"]
        value["systems"][1]["applications"] = []
        errors = c.validate(value)
        self.assertTrue(any("system 'shop'.name" in e for e in errors), errors)
        self.assertTrue(any("system 'platform'.applications" in e for e in errors), errors)

    def test_given_no_systems_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(e.startswith("systems:") for e in c.validate(catalog(systems=[]))))

    def test_given_duplicate_system_ids_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["systems"][1]["id"] = "shop"
        self.assertTrue(any("duplicate" in e and "shop" in e for e in c.validate(value)))

    def test_given_malformed_application_fields_when_validated_then_each_is_reported(self):
        value = catalog()
        app = value["systems"][0]["applications"][0]
        app.update(metrics="shop-api", metricsPath="metrics", host="Shop.API", repository="shop api", checks=["test", " "],
                   releaseArtifacts="yes")
        errors = c.validate(value)
        for field in ("metrics", "metricsPath", "host", "repository", "checks", "releaseArtifacts"):
            self.assertTrue(any(f"'shop-api'.{field}" in e for e in errors), (field, errors))

    def test_given_a_metrics_path_without_metrics_when_validated_then_it_is_an_error(self):
        value = catalog()
        value["systems"][0]["applications"][0]["metricsPath"] = "/prometheus/"
        self.assertTrue(any("'shop-api'.metricsPath" in e for e in c.validate(value)))

    def test_given_valid_optional_application_fields_when_validated_then_there_are_no_errors(self):
        value = catalog()
        value["systems"][0]["applications"][0].update(
            metrics="shop-api:9464", metricsPath="/prometheus/", host="shop-api", repository="Shop.API_v2",
            checks=["test", "API client matches api/shop.json"], container={"project": "shop", "service": "api"})
        self.assertEqual(c.validate(value), [])

    def test_given_entries_of_the_wrong_type_when_validated_then_errors_not_exceptions(self):
        self.assertTrue(c.validate(catalog(systems=["shop"])))
        self.assertTrue(c.validate(catalog(systems=[{"id": "shop", "name": "Shop", "applications": ["shop-api"]}])))
        self.assertTrue(c.validate(catalog(systems={"shop": {}})))


class IconAndIntegrationTests(unittest.TestCase):
    """icon, detailedHealth and integrations: the same rules as the status API's CatalogLoader."""

    def value(self, icon=None, detailed=None, integrations=None):
        value = catalog()
        value["systems"].append({"id": "mail", "name": "Mail", "applications": [
            {"id": "mail-api", "name": "API", "kind": "api", "health": "http://mail-api:8080/healthz"}]})
        if icon is not None:
            value["systems"][0]["icon"] = icon
        if detailed is not None:
            value["systems"][0]["applications"][0]["detailedHealth"] = detailed
        if integrations is not None:
            value["systems"][0]["applications"][0]["integrations"] = integrations
        return value

    def test_given_every_icon_when_validated_then_there_are_no_errors(self):
        for icon in c.ICONS:
            self.assertEqual(c.validate(self.value(icon=icon)), [], icon)

    def test_given_an_unknown_icon_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("icon 'rocket'" in e for e in c.validate(self.value(icon="rocket"))))

    def test_given_valid_integrations_when_validated_then_there_are_no_errors(self):
        integrations = [{"system": "mail", "check": "Mail"}, {"external": "Mailgun", "check": "Mailgun"}]
        self.assertEqual(c.validate(self.value(integrations=integrations)), [])

    def test_given_an_invalid_integration_when_validated_then_it_is_an_error(self):
        for integration, expected in (
            ({"system": "mail", "external": "Mailgun", "check": "Mail"}, "exactly one of system and external"),
            ({"check": "Mail"}, "exactly one of system and external"),
            ({"external": " ", "check": "Mail"}, "exactly one of system and external"),
            ({"system": "shop", "check": "Shop"}, "its own system"),
            ({"system": "nowhere", "check": "Mail"}, "system 'nowhere' is not a system in the catalog"),
            ({"system": "mail"}, "check is required"),
        ):
            errors = c.validate(self.value(integrations=[integration]))
            self.assertTrue(any("integrations[0]" in e and expected in e for e in errors), (integration, errors))

    def test_given_integrations_that_is_not_a_list_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("integrations" in e for e in c.validate(self.value(integrations={"system": "mail"}))))

    def test_given_a_relative_detailed_health_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("detailedHealth" in e for e in c.validate(self.value(detailed="/internal/health"))))

    def test_given_an_absolute_detailed_health_when_validated_then_there_are_no_errors(self):
        self.assertEqual(c.validate(self.value(detailed="http://shop-api:9464/internal/health")), [])


class ResolveTests(unittest.TestCase):
    def test_given_no_overrides_when_resolved_then_every_environment_with_defaults(self):
        plan = c.resolve(catalog(), "shop-api")
        self.assertEqual([e["id"] for e in plan], ["dev", "staging", "prod"])
        self.assertEqual(plan[1]["mode"], "proxy")
        self.assertEqual(plan[1]["branches"], ["release/*"])
        self.assertEqual(plan[0]["agent"], "dev")
        self.assertEqual(plan[2]["agent"], "vps")
        self.assertEqual(plan[2]["waitTimeout"], 300)

    def test_given_overrides_when_resolved_then_only_those_environments_with_overrides_applied(self):
        plan = c.resolve(catalog(), "shop-web")
        self.assertEqual([e["id"] for e in plan], ["staging", "prod"])
        self.assertFalse(plan[0]["approval"])
        self.assertTrue(plan[1]["approval"])
        self.assertEqual(plan[1]["waitTimeout"], 900)
        self.assertEqual(plan[1]["trigger"], "release")

    def test_given_host_suffix_and_on_demand_when_resolved_then_default_environment_then_override(self):
        value = catalog()
        value["environments"][1].update(hostSuffix="-hml", onDemand=True)
        value["systems"][0]["applications"][1]["environments"]["staging"] = {"onDemand": False}
        api = c.resolve(value, "shop-api")
        self.assertEqual([(e["hostSuffix"], e["onDemand"]) for e in api], [("", False), ("-hml", True), ("", False)])
        web = c.resolve(value, "shop-web")
        self.assertEqual([(e["hostSuffix"], e["onDemand"]) for e in web], [("-hml", False), ("", False)])

    def test_given_an_environment_when_its_options_are_asked_then_defaults_apply_without_overrides(self):
        value = catalog()
        value["environments"][1]["onDemand"] = True
        staging = c.environment_options(value, "staging")
        self.assertEqual((staging["onDemand"], staging["hostSuffix"], staging["agent"]), (True, "", "staging"))
        self.assertEqual(staging["branches"], ["release/*"])
        with self.assertRaises(c.CatalogError):
            c.environment_options(value, "qa")

    def test_given_an_unknown_application_when_resolved_then_it_raises(self):
        with self.assertRaises(c.CatalogError):
            c.resolve(catalog(), "nope")

    def test_given_branch_globs_when_matched_then_fnmatch_semantics(self):
        staging = c.resolve(catalog(), "shop-api")[1]
        self.assertTrue(c.matches_branch(staging, "release/1.2.3"))
        self.assertFalse(c.matches_branch(staging, "develop"))


class ChimeraCatalogTests(unittest.TestCase):
    def test_given_repository_catalog_when_chimera_is_resolved_then_its_contract_is_complete(self):
        value = c.load()
        application = c.application(value, "chimera")
        system = c.system_of(value, "chimera")

        self.assertEqual(system["id"], "chimera")
        self.assertEqual(application["kind"], "web")
        self.assertEqual(application["health"], "http://chimera:8080/healthz")
        self.assertEqual(application["host"], "chimera")
        self.assertEqual(application["container"], {"service": "web"})
        self.assertTrue(application["releaseArtifacts"])
        # The checks Jenkins runs, named as in chimera's yggdrasil.yml; Cross-platform, which only gathered the
        # browser, Safari and native results on GitHub, is gone: each is required by itself. The contract checks
        # (cleanup, version, build, evaluate-projects, minimal and generated library) only ran test files
        # analyze-and-test runs too, which now also does their two extras (ReportGenerator, the generated library).
        self.assertEqual(application["checks"], [
            "analyze-and-test",
            "browser-tests",
            "native-linux",
            "container",
            "accessibility-performance",
        ])
        self.assertIn("Safari", application["actionsChecks"])
        self.assertIn("Native (windows)", application["actionsChecks"])

        plan = c.resolve(value, "chimera")
        self.assertEqual(
            [environment["id"] for environment in plan],
            ["local", "development", "homologation", "production"],
        )
        self.assertTrue(plan[-1]["approval"])

    def test_given_release_pipeline_when_loaded_then_the_whole_application_release_is_serialized(self):
        root = c.CATALOG.parent
        pipeline = (root / "jenkins/library/vars/yggdrasilPipeline.groovy").read_text(encoding="utf-8")
        plugins = (root / "platform/jenkins/controller/plugins.txt").read_text(encoding="utf-8")

        lock = pipeline.index('lock(resource: "release-${app}")')
        # Both release paths (GitHub without yggdrasil.yml, and the rest) run under the lock.
        self.assertLess(lock, pipeline.index("release(app, environments, releaseArtifacts, ctx.repo)"))
        self.assertLess(lock, pipeline.index("releasePullRequest(ctx, state, environments)"))
        self.assertIn("lockable-resources", plugins.splitlines())

    def test_given_chimera_stacks_when_loaded_then_runtime_is_hardened_and_routable(self):
        stacks = c.CATALOG.parent / "stacks"
        base = c.yaml.safe_load((stacks / "chimera.yml").read_text(encoding="utf-8"))
        proxy = c.yaml.safe_load((stacks / "chimera.proxy.yml").read_text(encoding="utf-8"))
        ports = c.yaml.safe_load((stacks / "chimera.ports.yml").read_text(encoding="utf-8"))

        web = base["services"]["web"]
        self.assertEqual(web["build"]["dockerfile"], "deploy/web/Dockerfile")
        self.assertTrue(web["read_only"])
        self.assertEqual(web["cap_drop"], ["ALL"])
        self.assertIn("no-new-privileges:true", web["security_opt"])
        self.assertEqual(web["tmpfs"], ["/tmp"])
        self.assertEqual(
            proxy["services"]["web"]["networks"]["edge"]["aliases"],
            ["chimera.${YGG_ENVIRONMENT:?YGG_ENVIRONMENT is set by scripts/deploy.sh}"],
        )
        self.assertIn(
            "traefik.http.services.chimera-${YGG_ENVIRONMENT}.loadbalancer.server.port=8080",
            proxy["services"]["web"]["labels"],
        )
        self.assertEqual(
            ports["services"]["web"]["ports"],
            ["${CHIMERA_PORT:-127.0.0.1:8083}:8080"],
        )


class ForgeTests(unittest.TestCase):
    """The git server: forge (forgejo or github, github when absent) and mirror (forgejo -> GitHub)."""

    FORGEJO = {"type": "forgejo", "url": "https://git.techcraftsmen.net"}

    def errors(self, **changes):
        return c.validate(catalog(**changes))

    def run_cli(self, value, *argv):
        return run_cli(value, *argv)

    def test_given_no_forge_block_when_read_then_it_is_github_as_before(self):
        self.assertEqual(c.forge(catalog())["type"], "github")
        self.assertEqual(c.forge(catalog())["api"], "https://api.github.com")
        self.assertEqual(c.forge(catalog()), {"type": "github", "url": "https://github.com",
                                             "api": "https://api.github.com", "jenkinsUser": "jenkins",
                                             "developers": [], "releasers": [], "publishAgent": "vps"})

    def test_given_the_repository_catalog_when_read_then_it_is_forgejo_mirrored_to_the_owner(self):
        # This installation after its cutover (docs/cutover.md 5.9): Forgejo, each repository pushed to the
        # owner's GitHub copy. Tests of a GitHub installation build their own catalog without the blocks.
        catalog = c.load()
        self.assertEqual(c.forge(catalog)["type"], "forgejo")
        self.assertEqual(c.mirror(catalog)["github"], catalog["owner"])

    def test_given_the_repository_catalog_when_read_then_no_top_level_key_is_there_twice(self):
        # YAML takes the last of two equal keys without a word, so a block pasted twice (the forge and mirror
        # blocks once were) or two diverging copies would go unnoticed.
        keys = re.findall(r"^([A-Za-z_][\w-]*):", c.CATALOG.read_text(encoding="utf-8"), re.M)
        self.assertEqual(sorted(key for key in set(keys) if keys.count(key) > 1), [])

    def test_given_forgejo_when_read_then_the_api_is_under_its_url(self):
        v = catalog(forge={"type": "forgejo", "url": "https://git.techcraftsmen.net/"})
        self.assertEqual(c.forge(v)["url"], "https://git.techcraftsmen.net")
        self.assertEqual(c.forge(v)["api"], "https://git.techcraftsmen.net/api/v1")

    def test_given_github_with_a_forge_block_when_read_then_the_urls_are_githubs(self):
        v = catalog(forge={"type": "github", "jenkinsUser": "ci", "developers": ["ann"]})
        self.assertEqual(c.validate(v), [])
        self.assertEqual(c.forge(v), {"type": "github", "url": "https://github.com",
                                      "api": "https://api.github.com", "jenkinsUser": "ci", "developers": ["ann"],
                                      "releasers": [], "publishAgent": "vps"})

    def test_given_forgejo_without_a_url_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("forge.url: required" in e for e in self.errors(forge={"type": "forgejo"})))

    def test_given_a_url_for_github_when_validated_then_it_is_an_error(self):
        errors = self.errors(forge={"type": "github", "url": "https://github.example.com"})
        self.assertTrue(any("forge.url" in e and "Enterprise" in e for e in errors))

    def test_given_a_plain_http_forgejo_url_when_validated_then_it_is_an_error(self):
        errors = self.errors(forge={"type": "forgejo", "url": "http://git.techcraftsmen.net"})
        self.assertTrue(any("forge.url" in e and "https" in e for e in errors))

    def test_given_a_forgejo_url_with_a_path_or_no_host_when_validated_then_it_is_an_error(self):
        for url in ("https://example.com/forgejo", "https://example.com/?a=1", "https://", "example.com", 3):
            with self.subTest(url=url):
                self.assertTrue(any("forge.url" in e for e in self.errors(forge={"type": "forgejo", "url": url})))

    def test_given_a_forgejo_url_with_a_port_or_a_lone_slash_when_validated_then_it_is_valid(self):
        for url in ("https://git.example.com:3000", "https://git.example.com/"):
            with self.subTest(url=url):
                self.assertEqual(self.errors(forge={"type": "forgejo", "url": url}), [])

    def test_given_an_unknown_or_missing_forge_type_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("forge.type" in e for e in self.errors(forge={"type": "gitlab"})))
        self.assertTrue(any("forge.type" in e for e in self.errors(forge={})))

    def test_given_a_forge_that_is_not_a_mapping_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(e.startswith("forge:") for e in self.errors(forge="forgejo")))

    def test_given_an_unknown_forge_key_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("forge" in e and "token" in e for e in self.errors(forge=dict(self.FORGEJO, token="x"))))

    def test_given_a_number_as_a_key_when_validated_then_it_is_reported_not_raised(self):
        # YAML reads `1: x` as the int 1: next to the str keys, sorting them must not raise TypeError.
        errors = self.errors(forge={**self.FORGEJO, 1: "x", "token": "y"},
                             mirror={"github": "acme", 2: True})
        self.assertIn("forge: unknown key(s) [1, 'token']", errors)
        self.assertIn("mirror: unknown key(s) [2]", errors)

    def test_given_bad_user_names_when_validated_then_the_fields_are_named(self):
        errors = self.errors(forge=dict(self.FORGEJO, jenkinsUser="-bad user", developers=["ok", "no way"]))
        self.assertTrue(any("forge.jenkinsUser" in e for e in errors))
        self.assertTrue(any("forge.developers" in e for e in errors))
        self.assertTrue(any("forge.developers" in e for e in self.errors(forge=dict(self.FORGEJO, developers="claude"))))

    def test_given_github_when_the_jenkins_user_is_an_apps_bot_login_then_it_is_valid(self):
        for user in ("my-app[bot]", "My.App_1[bot]", "jenkins", "ci"):
            with self.subTest(user=user):
                v = catalog(forge={"type": "github", "jenkinsUser": user})
                self.assertEqual(c.validate(v), [])
                self.assertEqual(c.forge(v)["jenkinsUser"], user)

    def test_given_github_when_the_jenkins_user_is_a_malformed_bot_login_then_it_is_an_error(self):
        for user in ("[bot]", "app[bot]x", "app[bot][bot]", "app[Bot]", "app[bot]\n", "app[bots]", "-app[bot]",
                     "app [bot]", "app[bot"):
            with self.subTest(user=user):
                errors = self.errors(forge={"type": "github", "jenkinsUser": user})
                self.assertTrue(any("forge.jenkinsUser" in e for e in errors), errors)

    def test_given_forgejo_when_the_jenkins_user_has_a_bot_suffix_then_it_is_an_error(self):
        errors = self.errors(forge=dict(self.FORGEJO, jenkinsUser="my-app[bot]"))
        self.assertTrue(any("forge.jenkinsUser" in e for e in errors), errors)

    def test_given_github_when_a_developer_has_a_bot_suffix_then_it_is_still_an_error(self):
        errors = self.errors(forge={"type": "github", "developers": ["my-app[bot]"]})
        self.assertTrue(any("forge.developers" in e for e in errors), errors)

    def test_given_a_mirror_on_github_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("mirror" in e and "forgejo" in e for e in self.errors(mirror={"github": "acme"})))
        errors = self.errors(forge={"type": "github"}, mirror={"github": "acme"})
        self.assertTrue(any("mirror" in e and "forgejo" in e for e in errors))

    def test_given_a_mirror_without_a_valid_github_owner_when_validated_then_it_is_an_error(self):
        errors = self.errors(forge=self.FORGEJO, mirror={"releases": True})
        self.assertTrue(any("mirror.github: required" in e for e in errors))
        self.assertTrue(any("mirror.github" in e for e in self.errors(forge=self.FORGEJO, mirror={"github": "a b"})))

    def test_given_a_mirror_with_a_bad_releases_when_validated_then_it_is_an_error(self):
        errors = self.errors(forge=self.FORGEJO, mirror={"github": "acme", "releases": "yes"})
        self.assertTrue(any("mirror.releases" in e for e in errors))

    def test_given_an_unknown_mirror_key_when_validated_then_it_is_an_error(self):
        errors = self.errors(forge=self.FORGEJO, mirror={"github": "acme", "tags": True})
        self.assertTrue(any("mirror" in e and "tags" in e for e in errors))

    def test_given_a_mirror_when_read_then_releases_default_to_true(self):
        v = catalog(forge=self.FORGEJO, mirror={"github": "acme"})
        self.assertEqual(c.validate(v), [])
        self.assertEqual(c.mirror(v), {"github": "acme", "releases": True})
        v["mirror"]["releases"] = False
        self.assertEqual(c.mirror(v), {"github": "acme", "releases": False})

    def test_given_no_mirror_when_read_then_it_is_none(self):
        self.assertIsNone(c.mirror(catalog(forge=self.FORGEJO)))

    def test_given_releasers_when_read_then_they_are_listed(self):
        v = catalog(forge=dict(self.FORGEJO, releasers=["claude"]))
        self.assertEqual(c.validate(v), [])
        self.assertEqual(c.forge(v)["releasers"], ["claude"])
        self.assertEqual(c.forge(catalog(forge=self.FORGEJO))["releasers"], [])

    def test_given_bad_releasers_when_validated_then_they_are_an_error(self):
        for bad in ("claude", ["ok", "no way"], ["my-app[bot]"]):
            with self.subTest(releasers=bad):
                errors = self.errors(forge=dict(self.FORGEJO, releasers=bad))
                self.assertTrue(any("forge.releasers" in e for e in errors), errors)

    def test_given_the_repository_catalog_when_read_then_every_release_to_production_waits_for_the_owner(self):
        # forge.releasers may push release/* branches, so a release pull request is not the owner's alone:
        # every application that releases waits for a Deploy click before its release environments.
        catalog = c.load()
        waiting = {}
        for entries in c.repository_entries(catalog).values():
            for e in entries:
                if e["kind"] == "application":
                    for env in c.resolve(catalog, e["id"]):
                        if env["trigger"] == "release":
                            waiting[(e["id"], env["id"])] = env["approval"]
        self.assertTrue(waiting)
        self.assertEqual([key for key, approval in waiting.items() if not approval], [])

    def test_given_developers_when_read_then_they_are_listed(self):
        v = catalog(forge=dict(self.FORGEJO, developers=["claude"]))
        self.assertEqual(c.forge(v)["developers"], ["claude"])
        self.assertEqual(c.forge(v)["jenkinsUser"], "jenkins")

    def test_given_the_cli_when_asked_for_the_forge_type_then_it_prints_it(self):
        v = catalog(forge=dict(self.FORGEJO, jenkinsUser="ci"))
        self.assertEqual(self.run_cli(v, "forge", "type"), (0, "forgejo\n", ""))
        self.assertEqual(self.run_cli(v, "forge", "url")[1], "https://git.techcraftsmen.net\n")
        self.assertEqual(self.run_cli(v, "forge", "api")[1], "https://git.techcraftsmen.net/api/v1\n")
        self.assertEqual(self.run_cli(v, "forge", "jenkins-user")[1], "ci\n")

    def test_given_the_cli_when_asked_for_the_forge_then_it_prints_json(self):
        status, out, _ = self.run_cli(catalog(), "forge")
        self.assertEqual(status, 0)
        self.assertEqual(c.json.loads(out), c.forge(catalog()))

    def test_given_the_cli_when_asked_for_an_unknown_forge_field_then_it_fails(self):
        self.assertEqual(self.run_cli(catalog(), "forge", "token")[0], 2)

    def test_given_a_publish_agent_when_read_then_it_wins_over_the_release_environment(self):
        # staging (trigger branch) has an agent of its own, named by its id.
        v = catalog(forge=dict(self.FORGEJO, publishAgent="staging"))
        self.assertEqual(c.validate(v), [])
        self.assertEqual(c.forge(v)["publishAgent"], "staging")

    def test_given_a_publish_agent_on_the_ci_or_release_agent_when_validated_then_it_is_an_error(self):
        # ci runs the repositories' checks and release builds their files: neither may hold the write
        # token, and agents.groovy makes both whatever the catalog says.
        for name in ("ci", "release"):
            with self.subTest(name=name):
                errors = self.errors(forge=dict(self.FORGEJO, publishAgent=name))
                self.assertTrue(any("forge.publishAgent" in e and "ci and release" in e for e in errors), errors)

    def test_given_a_publish_agent_no_environment_has_when_validated_then_it_is_an_error(self):
        # agents.groovy makes an agent only for an environment's `agent` (or the id of one that deploys
        # by branch or release): a name it never makes would leave every release waiting for a node.
        # dev deploys by hand with no agent set, so it has none either.
        for name in ("publisher", "dev"):
            with self.subTest(name=name):
                errors = self.errors(forge=dict(self.FORGEJO, publishAgent=name))
                self.assertTrue(any("forge.publishAgent" in e and "not an environment's agent" in e
                                    for e in errors), errors)

    def test_given_an_application_override_naming_an_agent_when_validated_then_it_may_publish(self):
        v = catalog(forge=dict(self.FORGEJO, publishAgent="late"))
        v["systems"][0]["applications"][1]["environments"]["prod"]["agent"] = "late"
        self.assertEqual(c.validate(v), [])

    def test_given_a_malformed_catalog_and_a_publish_agent_when_validated_then_it_only_reports_errors(self):
        for broken in ({"environments": "x"}, {"environments": [3, {"id": 4}]}, {"systems": [{"applications": [3]}, 5]},
                       {"systems": [{"applications": [{"id": "a", "environments": "x"}]}]}):
            with self.subTest(broken=broken):
                self.assertTrue(self.errors(forge=dict(self.FORGEJO, publishAgent="vps"), **broken))

    def test_given_no_publish_agent_when_read_then_it_is_the_last_release_environments_agent(self):
        # prod (trigger release) is the only release environment; its agent is vps.
        self.assertEqual(c.forge(catalog())["publishAgent"], "vps")

    def test_given_several_applications_when_read_then_the_last_release_environment_in_catalog_order_wins(self):
        v = catalog()
        # shop-web is the last deployable application with a release environment: its override counts.
        v["systems"][0]["applications"][1]["environments"]["prod"]["agent"] = "late"
        self.assertEqual(c.forge(v)["publishAgent"], "late")

    def test_given_no_release_environment_when_read_then_there_is_no_publish_agent(self):
        v = catalog()
        v["environments"][2]["trigger"] = "manual"
        self.assertIsNone(c.forge(v)["publishAgent"])

    def test_given_a_release_environment_without_an_agent_when_read_then_its_id_is_the_agent(self):
        v = catalog()
        del v["environments"][2]["agent"]
        self.assertEqual(c.forge(v)["publishAgent"], "prod")

    def test_given_a_bad_publish_agent_when_validated_then_it_is_an_error(self):
        for bad in ("", "Bad Agent", 3, ["vps"]):
            with self.subTest(bad=bad):
                errors = self.errors(forge=dict(self.FORGEJO, publishAgent=bad))
                self.assertTrue(any("forge.publishAgent" in e for e in errors), errors)

    def test_given_the_cli_when_asked_for_the_publish_agent_then_it_prints_it(self):
        self.assertEqual(self.run_cli(catalog(), "forge", "publish-agent"), (0, "vps\n", ""))

    def test_given_the_cli_and_no_publish_agent_when_asked_then_it_exits_with_one(self):
        v = catalog()
        v["environments"][2]["trigger"] = "manual"
        status, out, err = self.run_cli(v, "forge", "publish-agent")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("no publish agent", err)

    def test_given_the_cli_when_asked_for_the_mirror_then_it_prints_it(self):
        v = catalog(forge=self.FORGEJO, mirror={"github": "acme", "releases": False})
        self.assertEqual(self.run_cli(v, "mirror", "github"), (0, "acme\n", ""))
        self.assertEqual(self.run_cli(v, "mirror", "releases")[1], "false\n")
        self.assertEqual(c.json.loads(self.run_cli(v, "mirror")[1]), {"github": "acme", "releases": False})

    def test_given_the_cli_and_no_mirror_when_asked_then_it_exits_with_one(self):
        status, out, err = self.run_cli(catalog(), "mirror")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("catalog.yaml has no mirror", err)


class RepositoryTests(unittest.TestCase):
    """`repositories`: git repositories that are not applications (libraries, CI-only ones, yggdrasil
    itself), and the application fields the site and the git server's rules read."""

    def errors(self, **changes):
        return c.validate(catalog(**changes))

    def app_errors(self, **fields):
        value = catalog()
        value["systems"][0]["applications"][1].update(fields)
        return c.validate(value)

    def test_given_a_repository_entry_when_read_then_its_defaults_are_filled(self):
        v = catalog(repositories=[{"id": "dotnet-util"}])
        self.assertEqual(c.repositories(v), [{"id": "dotnet-util", "checks": [], "actionsChecks": [],
                                              "credentials": [], "releaseCredentials": [], "release": "none", "tags": "v*",
                                              "rules": "release"}])

    def test_given_a_library_entry_when_read_then_its_tag_pattern_is_kept(self):
        v = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag", "tags": "[0-9]*"}])
        self.assertEqual(c.repositories(v)[0]["tags"], "[0-9]*")
        self.assertEqual(c.validate(v), [])

    def test_given_an_entry_with_every_field_when_read_then_they_are_kept(self):
        entry = {"id": "ci-only", "checks": ["build"], "actionsChecks": ["test"], "credentials": ["nuget-key"],
                 "releaseCredentials": ["sign-key"], "release": "owner-tag", "tags": "v*", "rules": "basic"}
        v = catalog(repositories=[entry])
        self.assertEqual(c.validate(v), [])
        self.assertEqual(c.repositories(v), [entry])

    def test_given_no_repositories_when_read_then_there_are_none(self):
        self.assertEqual(c.repositories(catalog()), [])

    def test_given_the_repository_catalog_when_read_then_the_libraries_are_released_by_their_owners_bare_tags(self):
        entries = {entry["id"]: entry for entry in c.repositories(c.load())}
        self.assertEqual(entries["dotnet-util"], {
            "id": "dotnet-util", "checks": ["coverage"], "actionsChecks": [],
            "credentials": ["reportgenerator-license"], "releaseCredentials": [], "release": "owner-tag",
            "tags": "[0-9]*", "rules": "release"})
        self.assertEqual(entries["yggdrasil"]["release"], "owner-tag")
        self.assertEqual(entries["yggdrasil"]["tags"], "v*")

    def test_given_applications_and_repositories_when_names_are_asked_then_every_git_repository_is_listed_once(self):
        # What a tool that visits every repository (Renovate) needs: an application's `repository`, else its
        # id, once even when two applications share one; no platform component (it lives in this
        # repository's own entry); then the `repositories` entries.
        value = catalog(repositories=[{"id": "dotnet-util"}])
        value["systems"][0]["applications"][0]["repository"] = "shop"
        value["systems"][0]["applications"][1]["repository"] = "shop"
        self.assertEqual(c.repository_names(value), ["shop", "dotnet-util"])
        status, out, _ = run_cli(catalog(repositories=[{"id": "dotnet-util"}]), "repository-names")
        self.assertEqual((status, out), (0, "shop-api\nshop-web\ndotnet-util\n"))

    def test_given_no_repositories_when_names_are_asked_then_only_the_applications_are_listed(self):
        self.assertEqual(c.repository_names(catalog()), ["shop-api", "shop-web"])

    def test_given_repositories_that_is_not_a_list_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(e.startswith("repositories:") for e in self.errors(repositories={"id": "x"})))

    def test_given_an_entry_that_is_not_a_mapping_when_validated_then_it_is_an_error(self):
        self.assertTrue(any("repositories[0]" in e for e in self.errors(repositories=["x"])))

    def test_given_a_repository_with_a_bad_id_when_validated_then_it_is_an_error(self):
        for bad in (None, "", "a b", "a/b", 3):
            with self.subTest(bad=bad):
                self.assertTrue(any("repositories[0].id" in e for e in self.errors(repositories=[{"id": bad}])))

    def test_given_a_repository_named_like_an_application_when_validated_then_it_is_an_error(self):
        # Each names a Jenkins job (the Job DSL): two jobs of one name cannot both exist.
        value = catalog(repositories=[{"id": "shop-frontend"}, {"id": "shop-web"}])
        value["systems"][0]["applications"][1]["repository"] = "shop-frontend"
        errors = c.validate(value)
        # shop-frontend is shop-web's repository, which a repositories entry may share; shop-web is the
        # application's id, which no repositories entry may take.
        self.assertEqual([e for e in errors if "repositories[" in e],
                         ["repositories[1].id: shop-web is already an application's id (each names a Jenkins "
                          "job): rename one of them"])

    def test_given_a_library_and_its_docs_application_on_one_repository_when_validated_then_it_is_valid(self):
        value = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag", "tags": "[0-9]*",
                                       "checks": ["unit", "coverage"]}])
        value["systems"][0]["applications"].append(
            {"id": "dotnet-util-docs", "name": "Docs", "kind": "web", "health": "http://dotnet-util-docs:8080/",
             "repository": "dotnet-util", "checks": [], "environments": {"staging": {}}})
        self.assertEqual(c.validate(value), [])
        self.assertEqual(c.repository_names(value), ["shop-api", "shop-web", "dotnet-util"])

    def test_given_an_application_and_its_docs_application_on_one_repository_when_validated_then_it_is_valid(self):
        # heimdall-api releases (prod: trigger release); its docs site deploys on a branch only.
        value = catalog()
        value["systems"][0]["applications"].append(
            {"id": "shop-api-docs", "name": "Docs", "kind": "web", "health": "http://shop-api-docs:8080/",
             "repository": "shop-api", "environments": {"staging": {}}})
        self.assertEqual(c.validate(value), [])
        self.assertEqual(c.repository_names(value), ["shop-api", "shop-web"])

    def test_given_two_releasing_entries_on_one_repository_when_validated_then_it_is_an_error_naming_both(self):
        # Who merges main and who creates the version tags would be two answers for one repository.
        both_apps = catalog()
        both_apps["systems"][0]["applications"][1]["repository"] = "shop-api"  # shop-web releases on prod
        app_and_library = catalog(repositories=[{"id": "shop-web", "release": "owner-tag"}])
        app_and_library["systems"][0]["applications"][1]["id"] = "shop-site"
        app_and_library["systems"][0]["applications"][1]["repository"] = "shop-web"
        for value, wanted in (
                (both_apps, "repository shop-api: application shop-api and application shop-web both release"),
                (app_and_library, "repository shop-web: application shop-site and repositories entry shop-web "
                                  "both release")):
            with self.subTest(wanted=wanted):
                errors = [e for e in c.validate(value) if "both release" in e]
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith(wanted), errors)

    def test_given_shared_repositories_when_grouped_then_the_deciding_entry_comes_first(self):
        value = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag", "checks": ["unit", "coverage"]},
                                      {"id": "notes", "checks": ["lint"]}])
        apps = value["systems"][0]["applications"]
        apps.insert(0, {"id": "dotnet-util-docs", "name": "Docs", "kind": "web", "health": "http://d:8080/",
                        "repository": "dotnet-util", "checks": ["links", "unit"], "environments": {"staging": {}}})
        apps.append({"id": "shop-api-docs", "name": "Docs", "kind": "web", "health": "http://s:8080/",
                     "repository": "shop-api", "checks": ["links"], "environments": {"staging": {}}})
        apps[1]["checks"] = ["test"]  # shop-api, which releases (prod: trigger release)
        groups = c.repository_entries(value)
        # repository_names() order; each repository's deciding entry first: the releasing one, else the
        # repositories entry, else the first application.
        self.assertEqual(list(groups), c.repository_names(value))
        self.assertEqual({repo: [(e["kind"], e["id"]) for e in entries] for repo, entries in groups.items()}, {
            "dotnet-util": [("repository", "dotnet-util"), ("application", "dotnet-util-docs")],
            "shop-api": [("application", "shop-api"), ("application", "shop-api-docs")],
            "shop-web": [("application", "shop-web")],
            "notes": [("repository", "notes")]})
        self.assertEqual([e["releases"] for e in groups["dotnet-util"]], [True, False])

    def test_given_a_repository_when_its_model_is_asked_then_it_is_the_deciding_entrys(self):
        # A repositories entry says it (`rules`, release by default); an application is release only when it
        # releases (shop-web has the trigger: release environment prod), else basic, and a docs site that
        # shares a repository does not change what the deciding entry decided.
        value = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag"},
                                      {"id": "fork", "rules": "basic"}, {"id": "notes"}])
        apps = value["systems"][0]["applications"]
        apps.append({"id": "dotnet-util-docs", "name": "Docs", "kind": "web", "health": "http://d:8080/",
                     "repository": "dotnet-util", "environments": {"staging": {}}})
        apps.append({"id": "plain", "name": "Plain", "kind": "web", "health": "http://p:8080/",
                     "environments": {"staging": {}}})
        self.assertEqual({repo: c.repository_model(value, repo)
                          for repo in ("shop-web", "plain", "dotnet-util", "fork", "notes", "nowhere")},
                         {"shop-web": "release", "plain": "basic", "dotnet-util": "release", "fork": "basic",
                          "notes": "release", "nowhere": "release"})

    def test_given_shared_repositories_when_their_checks_are_asked_then_every_entrys_count_once_deciding_first(self):
        value = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag", "checks": ["unit", "coverage"]}])
        value["systems"][0]["applications"].insert(0, {
            "id": "dotnet-util-docs", "name": "Docs", "kind": "web", "health": "http://d:8080/",
            "repository": "dotnet-util", "checks": ["links", "unit"], "environments": {"staging": {}}})
        self.assertEqual(c.repository_checks(value, "dotnet-util"), ["unit", "coverage", "links"])
        self.assertEqual(c.repository_checks(value, "shop-api"), [])
        self.assertEqual(c.repository_checks(value, "nowhere"), [])

    def test_given_one_releasing_entry_and_a_repositories_entry_without_releases_when_validated_then_it_is_valid(self):
        # release: none releases nothing: shop-web (prod, trigger release) is the one releasing entry.
        value = catalog(repositories=[{"id": "shop-frontend", "checks": ["lint"]}])
        value["systems"][0]["applications"][1]["repository"] = "shop-frontend"
        self.assertEqual(c.validate(value), [])
        value["repositories"][0]["release"] = "owner-tag"
        self.assertTrue(any("repository shop-frontend: application shop-web and repositories entry shop-frontend "
                            "both release" in e for e in c.validate(value)))

    def test_given_two_repositories_with_the_same_id_when_validated_then_it_is_an_error(self):
        errors = self.errors(repositories=[{"id": "dotnet-util"}, {"id": "dotnet-util"}])
        self.assertTrue(any("repositories[1].id" in e and "duplicate" in e for e in errors), errors)

    def test_given_a_repository_with_a_dot_when_validated_then_it_is_valid(self):
        self.assertEqual(self.errors(repositories=[{"id": "reveal.js"}]), [])

    def test_given_an_unknown_release_kind_when_validated_then_it_is_an_error(self):
        errors = self.errors(repositories=[{"id": "lib", "release": "tag"}])
        self.assertTrue(any("repositories[0].release" in e and "owner-tag" in e for e in errors), errors)

    def test_given_an_unknown_rules_kind_when_validated_then_it_is_an_error(self):
        errors = self.errors(repositories=[{"id": "lib", "rules": "strict"}])
        self.assertTrue(any("repositories[0].rules" in e for e in errors), errors)

    def test_given_a_package_at_version_pattern_when_validated_then_it_is_valid(self):
        # A library that versions each package apart tags <package>@<version> (ArturRios.Data.Sqlite@3.1.0).
        for good in ("*@*", "ArturRios.Data.*@[0-9]*"):
            with self.subTest(good=good):
                self.assertEqual(self.errors(repositories=[{"id": "lib", "release": "owner-tag", "tags": good}]), [])

    def test_given_a_bad_tag_pattern_when_validated_then_it_is_an_error(self):
        # '@' first would be a ref git refuses (`@` alone, `@{...}` reads as a reflog).
        for bad in ("", "v* ", "v/*", 3, None, "@*", "@"):
            with self.subTest(bad=bad):
                errors = self.errors(repositories=[{"id": "lib", "release": "owner-tag", "tags": bad}])
                self.assertTrue(any("repositories[0].tags" in e for e in errors), errors)

    def test_given_bad_check_lists_when_validated_then_each_is_an_error(self):
        errors = self.errors(repositories=[{"id": "lib", "checks": ["ok", " "], "actionsChecks": "test",
                                            "credentials": ["a b"], "releaseCredentials": "sign-key"}])
        for field in ("checks", "actionsChecks", "credentials", "releaseCredentials"):
            self.assertTrue(any(f"repositories[0].{field}" in e for e in errors), (field, errors))

    def test_given_an_unknown_repository_key_when_validated_then_it_is_an_error(self):
        errors = self.errors(repositories=[{"id": "lib", "branch": "main"}])
        self.assertTrue(any("repositories[0]" in e and "branch" in e for e in errors), errors)

    def test_given_a_number_as_a_repository_or_option_key_when_validated_then_it_is_reported_not_raised(self):
        value = catalog(repositories=[{"id": "lib", 3: "x", "branch": "main"}])
        value["environments"][0][4] = "y"
        value["environments"][0]["replicas"] = 2
        errors = c.validate(value)
        self.assertIn("repositories[0]: unknown key(s) [3, 'branch']", errors)
        self.assertIn("environment 'dev': unknown option(s) [4, 'replicas']", errors)

    def test_given_the_application_site_fields_when_validated_then_they_are_valid(self):
        self.assertEqual(self.app_errors(domain="shop.example.com", path="/shop/app", apex=True,
                                         actionsChecks=["test"], credentials=["nuget-key", "a.b_c-1"]), [])

    def test_given_an_application_path_without_a_leading_slash_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(".path" in e for e in self.app_errors(path="shop")))

    def test_given_an_application_path_with_a_trailing_slash_when_validated_then_it_is_an_error(self):
        for bad in ("/shop/", "/"):
            with self.subTest(bad=bad):
                self.assertTrue(any(".path" in e for e in self.app_errors(path=bad)))

    def test_given_an_application_path_with_dot_dot_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(".path" in e for e in self.app_errors(path="/a/../b")))

    def test_given_an_application_domain_without_a_dot_when_validated_then_it_is_an_error(self):
        for bad in ("localhost", "Shop.example.com", "a b.com", 3):
            with self.subTest(bad=bad):
                self.assertTrue(any(".domain" in e for e in self.app_errors(domain=bad)))

    def test_given_an_apex_that_is_not_a_boolean_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(".apex" in e for e in self.app_errors(apex="yes")))

    def test_given_a_credential_id_with_a_space_when_validated_then_it_is_an_error(self):
        for bad in ("nuget key", "-key", "", 3):
            with self.subTest(bad=bad):
                self.assertTrue(any(".credentials" in e for e in self.app_errors(credentials=[bad])))
        self.assertTrue(any(".credentials" in e for e in self.app_errors(credentials="nuget-key")))

    def test_given_release_credentials_when_validated_then_they_are_credential_ids(self):
        self.assertEqual(self.app_errors(releaseCredentials=["sign-key"]), [])
        for bad in (["sign key"], "sign-key", [3]):
            with self.subTest(bad=bad):
                self.assertTrue(any(".releaseCredentials" in e for e in self.app_errors(releaseCredentials=bad)))

    def test_given_an_id_in_both_credential_lists_when_validated_then_it_is_an_error(self):
        # One id in both would let any branch's check bind what only the release build may.
        errors = self.app_errors(credentials=["nuget-key", "sign-key"], releaseCredentials=["sign-key"])
        self.assertTrue(any(".releaseCredentials" in e and "'sign-key'" in e and "also in credentials" in e
                            for e in errors), errors)
        errors = self.errors(repositories=[{"id": "lib", "credentials": ["k"], "releaseCredentials": ["k"]}])
        self.assertTrue(any("repositories[0].releaseCredentials" in e and "also in credentials" in e
                            for e in errors), errors)

    def test_given_bad_actions_checks_when_validated_then_it_is_an_error(self):
        self.assertTrue(any(".actionsChecks" in e for e in self.app_errors(actionsChecks=["test", ""])))
        self.assertTrue(any(".actionsChecks" in e for e in self.app_errors(actionsChecks="test")))

    def test_given_actions_checks_the_pipeline_cannot_report_when_validated_then_each_is_an_error(self):
        # The pipeline library reports each name as a status context (its STATUS_CONTEXT): printable ASCII,
        # at most 100 characters, no space at either end.
        for name in (" Safari", "Safari ", "tab	here", "x" * 101, "Testes – Windows"):
            self.assertTrue(any(".actionsChecks" in e for e in self.app_errors(actionsChecks=[name])), repr(name))

    def test_given_actions_checks_with_dots_and_commas_when_validated_then_they_are_accepted(self):
        names = [".NET build, coverage and process lifecycle (windows-latest)", "Native (windows)", "x" * 100]
        self.assertEqual([e for e in self.app_errors(actionsChecks=names) if ".actionsChecks" in e], [])

    def test_given_the_cli_when_asked_for_the_repositories_then_it_prints_their_ids(self):
        v = catalog(repositories=[{"id": "dotnet-util"}, {"id": "reveal.js"}])
        self.assertEqual(run_cli(v, "repositories"), (0, "dotnet-util\nreveal.js\n", ""))

    def test_given_the_cli_and_no_repositories_when_asked_then_it_prints_nothing(self):
        self.assertEqual(run_cli(catalog(), "repositories"), (0, "", ""))

    def test_given_the_cli_when_asked_for_a_repository_entry_then_it_prints_it_as_json(self):
        v = catalog(repositories=[{"id": "dotnet-util", "release": "owner-tag", "tags": "[0-9]*"}])
        status, out, _ = run_cli(v, "repository-entry", "dotnet-util")
        self.assertEqual(status, 0)
        self.assertEqual(c.json.loads(out), c.repositories(v)[0])
        self.assertEqual(c.json.loads(out)["tags"], "[0-9]*")

    def test_given_the_cli_when_asked_for_an_unknown_repository_entry_then_it_exits_with_one(self):
        status, out, err = run_cli(catalog(repositories=[{"id": "a"}]), "repository-entry", "b")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("'b' is not a repository in catalog.yaml", err)

    def test_given_the_cli_when_asked_for_a_repository_entry_without_an_id_then_it_is_a_usage_error(self):
        self.assertEqual(run_cli(catalog(), "repository-entry")[0], 2)


class PublicHostTests(unittest.TestCase):
    """public-host and public-path: the full host name and URL path a site's stack file needs."""

    def site(self, **fields):
        """BASE with one more application, `site`, and a -dev suffix on the dev environment."""
        value = catalog()
        value["environments"][0]["hostSuffix"] = "-dev"
        value["systems"][0]["applications"].append(
            {"id": "site", "name": "Site", "kind": "web", "health": "http://site:8080/healthz", **fields})
        return value

    def ask(self, value, *argv):
        return run_cli(value, *argv)

    def test_given_a_host_and_a_suffix_when_asked_then_the_host_is_under_the_default_domain(self):
        value = self.site(host="docs")
        self.assertEqual(self.ask(value, "public-host", "site", "dev", "example.com"), (0, "docs-dev.example.com\n", ""))
        self.assertEqual(self.ask(value, "public-host", "site", "prod", "example.com"), (0, "docs.example.com\n", ""))

    def test_given_a_domain_when_asked_then_the_host_is_under_it(self):
        value = self.site(host="docs", domain="sites.example.org")
        self.assertEqual(self.ask(value, "public-host", "site", "dev", "example.com"),
                         (0, "docs-dev.sites.example.org\n", ""))

    def test_given_an_environment_override_of_the_suffix_when_asked_then_the_override_wins(self):
        value = self.site(host="docs", environments={"dev": {"hostSuffix": "-x"}})
        self.assertEqual(self.ask(value, "public-host", "site", "dev", "example.com")[1], "docs-x.example.com\n")

    def test_given_apex_without_host_when_asked_then_it_is_the_bare_domain(self):
        value = self.site(apex=True)
        self.assertEqual(self.ask(value, "public-host", "site", "dev", "example.com"), (0, "example.com\n", ""))
        value = self.site(apex=True, domain="docs.example.org")
        self.assertEqual(self.ask(value, "public-host", "site", "dev", "example.com"), (0, "docs.example.org\n", ""))

    def test_given_apex_with_a_host_when_asked_then_the_host_wins(self):
        value = self.site(apex=True, host="docs")
        self.assertEqual(self.ask(value, "public-host", "site", "prod", "example.com")[1], "docs.example.com\n")

    def test_given_neither_host_nor_apex_when_asked_then_nothing_is_printed(self):
        self.assertEqual(self.ask(self.site(), "public-host", "site", "dev", "example.com"), (0, "", ""))

    def test_given_no_domain_at_all_when_asked_then_nothing_is_printed(self):
        value = self.site(host="docs")
        self.assertEqual(self.ask(value, "public-host", "site", "dev", ""), (0, "", ""))

    def test_given_an_unknown_application_or_environment_when_asked_then_it_is_an_error(self):
        value = self.site(host="docs")
        self.assertEqual(self.ask(value, "public-host", "nope", "dev", "example.com")[0], 1)
        status, out, err = self.ask(value, "public-host", "site", "nope", "example.com")
        self.assertEqual((status, out), (1, ""))
        self.assertIn("does not deploy to 'nope'", err)

    def test_given_an_apex_site_with_a_host_when_its_apex_host_is_asked_then_production_gets_the_bare_domain(self):
        # Production has no hostSuffix in BASE: the bare domain. dev (-dev) shares it, so it gets a name of its
        # own under the domain, which its redirect router answers on instead.
        value = self.site(apex=True, host="www")
        self.assertEqual(self.ask(value, "apex-host", "site", "prod", "example.com"), (0, "example.com\n", ""))
        self.assertEqual(self.ask(value, "apex-host", "site", "dev", "example.com"), (0, "apex-dev.example.com\n", ""))
        value = self.site(apex=True, host="www", domain="artur-rios.tech")
        self.assertEqual(self.ask(value, "apex-host", "site", "dev", "example.com")[1], "apex-dev.artur-rios.tech\n")

    def test_given_a_site_that_is_not_an_apex_one_with_a_host_when_its_apex_host_is_asked_then_it_is_empty(self):
        # Nothing at all, like public-host: deploy.sh's $(...) is then empty. An apex site without a host is the
        # bare domain itself (public-host): it has nothing to redirect from.
        for fields in ({"host": "docs"}, {"apex": True}, {}):
            with self.subTest(fields=fields):
                self.assertEqual(self.ask(self.site(**fields), "apex-host", "site", "prod", "example.com"), (0, "", ""))
        self.assertEqual(self.ask(self.site(apex=True, host="www"), "apex-host", "site", "prod", ""), (0, "", ""))
        self.assertEqual(self.ask(self.site(apex=True, host="www"), "apex-host", "site", "nope", "x")[0], 1)

    def test_given_the_wrong_number_of_arguments_when_asked_then_it_is_a_usage_error(self):
        self.assertEqual(self.ask(self.site(), "public-host", "site", "dev")[0], 2)
        self.assertEqual(self.ask(self.site(), "public-path")[0], 2)

    def test_given_a_path_when_asked_then_it_is_printed(self):
        self.assertEqual(self.ask(self.site(path="/docs"), "public-path", "site"), (0, "/docs\n", ""))

    def test_given_no_path_when_asked_then_nothing_is_printed(self):
        self.assertEqual(self.ask(self.site(), "public-path", "site"), (0, "", ""))


class DeployableTests(unittest.TestCase):
    def test_given_platform_components_when_listing_deployable_then_they_are_excluded(self):
        ids = [a["id"] for _, a in c.applications(catalog(), deployable=True)]
        self.assertEqual(ids, ["shop-api", "shop-web"])


TEXT = """\
# A comment that must survive.
owner: someone

environments:
  - id: dev
    name: Dev

systems:
  - id: shop
    name: Shop
    applications:
      - id: shop-api
        name: API
        kind: api
        health: http://shop-api:8080/healthz

  # The platform, kept last.
  - id: yggdrasil
    name: Yggdrasil
    applications:
      - id: traefik
        name: Traefik
        kind: platform
        health: http://traefik:8082/ping
"""

NEW = {"id": "shop-web", "name": "Web", "kind": "web", "health": "http://shop-web:8080/healthz",
       "host": "shop", "checks": ["Analyze and test", "lint"]}


class AddApplicationTests(unittest.TestCase):
    def test_given_an_existing_system_when_adding_then_the_application_ends_that_system(self):
        text = c.add_application(TEXT, {"id": "shop"}, NEW)
        parsed = c.yaml.safe_load(text)
        self.assertEqual([a["id"] for a in parsed["systems"][0]["applications"]], ["shop-api", "shop-web"])
        self.assertEqual(c.application(parsed, "shop-web"), NEW)

    def test_given_an_existing_system_when_adding_then_every_comment_stays(self):
        text = c.add_application(TEXT, {"id": "shop"}, NEW)
        self.assertIn("# A comment that must survive.", text)
        self.assertLess(text.index("id: shop-web"), text.index("# The platform, kept last."))

    def test_given_a_new_system_when_adding_then_it_goes_before_the_platform_and_its_comment(self):
        text = c.add_application(TEXT, {"id": "blog", "name": "Blog", "description": "Writing"}, dict(NEW, id="blog-web"))
        parsed = c.yaml.safe_load(text)
        self.assertEqual([s["id"] for s in parsed["systems"]], ["shop", "blog", "yggdrasil"])
        self.assertEqual(parsed["systems"][1]["description"], "Writing")
        self.assertLess(text.index("id: blog-web"), text.index("# The platform, kept last."))

    def test_given_no_platform_system_when_adding_a_system_then_it_is_appended(self):
        base = TEXT[:TEXT.index("  # The platform")]
        text = c.add_application(base, {"id": "blog"}, dict(NEW, id="blog-web"))
        self.assertEqual([s["id"] for s in c.yaml.safe_load(text)["systems"]], ["shop", "blog"])

    def test_given_an_invalid_application_when_adding_then_it_raises_and_names_the_problem(self):
        with self.assertRaisesRegex(c.CatalogError, "kind"):
            c.add_application(TEXT, {"id": "shop"}, dict(NEW, kind="database"))

    def test_given_values_needing_quotes_when_adding_then_they_round_trip(self):
        app = dict(NEW, name="Web: the UI", checks=["a, b", "#c"])
        text = c.add_application(TEXT, {"id": "shop"}, app)
        self.assertEqual(c.application(c.yaml.safe_load(text), "shop-web"), app)

    def test_given_the_repository_catalog_when_adding_then_it_still_loads(self):
        text = c.add_application(c.CATALOG.read_text(encoding="utf-8"), {"id": "new-system"}, dict(NEW, id="new-app"))
        self.assertEqual(c.system_of(c.yaml.safe_load(text), "new-app")["id"], "new-system")


# --- The real catalog against the migration checklist -------------------------------------------------

ROOT = c.CATALOG.parent
HOSTS = ROOT / "docs" / "hosts.md"
CHECKLIST = ROOT / "docs" / "migration-checklist.md"
TEMPLATES = ROOT / "templates" / "stacks"
# The kinds of the checklist (the spec's "Every repository" table) that get a Jenkins job; code only,
# archived and plain forks are imported and mirrored, nothing more.
JENKINS_KINDS = {"application", "library", "ci", "site"}
CHECK_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")  # pipeline_config.py's: a check of yggdrasil.yml
JOB = re.compile(r"(?P<job>\S+/\S+ on \S+) (?P<verdict>.+)")
BECOMES = re.compile(r"(?P<what>check|actionsCheck|releaseCredential|credential) `(?P<name>[^`]+)`")


def _cells(line):
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


def checklist_rows():
    """The table's rows: {repository: {"kinds", "jobs" [(job on runner, verdict)], "secrets"}}."""
    rows = {}
    for line in CHECKLIST.read_text(encoding="utf-8").split("\n## ", 1)[0].splitlines():
        if not line.startswith("| ") or line.startswith("| Repository |"):
            continue
        cells = _cells(line)
        kinds = {kind.strip().split(" ")[0] for kind in cells[1].split(",")}
        jobs = [(m["job"], m["verdict"]) for m in (JOB.fullmatch(j) for j in cells[3].split("<br>") if j) if m]
        rows[cells[0]] = {"kinds": kinds, "jobs": jobs, "secrets": re.findall(r"`([A-Z0-9_]+)`", cells[4]),
                          "github": cells[2], "model": cells[7]}
    return rows


def checklist_section(title):
    """A hand-written section's table: [(repository, the job or secret, what it became)]."""
    text = CHECKLIST.read_text(encoding="utf-8")
    body = text[text.index(f"\n## {title}\n"):]
    body = body[:body.find("\n## ", 1)] if "\n## " in body[1:] else body
    return [(cells[0], cells[1].strip("`"), cells[2]) for cells in map(_cells, body.splitlines())
            if len(cells) == 3 and cells[0] not in ("Repository", "---")]


class RealCatalogTests(unittest.TestCase):
    """catalog.yaml is the installation's: every repository and site moving onto Forgejo and Jenkins, from
    docs/migration-checklist.md (Task 1's inventory of their GitHub workflows and its hand-written sections)."""

    @classmethod
    def setUpClass(cls):
        cls.catalog = c.load()  # validates: a broken catalog fails here
        cls.rows = checklist_rows()
        cls.entries = c.repository_entries(cls.catalog)

    def entry_field(self, repository, field):
        """`field` of every catalog entry of `repository`, together."""
        return set(c.entries_union(self.entries.get(repository, []), field))

    def test_given_the_real_catalog_when_validated_then_every_checklist_repository_with_ci_has_an_entry(self):
        expected = {name for name, row in self.rows.items() if row["kinds"] & JENKINS_KINDS}
        self.assertEqual(set(c.repository_names(self.catalog)), expected)
        self.assertEqual(len(c.repository_names(self.catalog)), len(expected))  # each once
        applications = {app["id"]: app for _, app in c.applications(self.catalog, deployable=True)}
        repositories = {entry["id"]: entry for entry in c.repositories(self.catalog)}
        for name in sorted(expected):
            kinds = self.rows[name]["kinds"]
            with self.subTest(repository=name, kinds=sorted(kinds)):
                if "application" in kinds:
                    self.assertIn(name, applications)
                if "library" in kinds:
                    # The owner's bare version tags (1.2.3), but dotnet-data's, which version each package
                    # apart: <package>@<version>, as its publish workflow on GitHub took them, a digit after
                    # the @ (ArturRios.Data.Sqlite@ names no version).
                    tags = "*@[0-9]*" if name == "dotnet-data" else "[0-9]*"
                    self.assertEqual((repositories[name]["release"], repositories[name]["tags"]), ("owner-tag", tags))
                    self.assertEqual(applications[f"{name}-docs"].get("repository"), name)
                if "ci" in kinds:
                    self.assertIn(name, repositories)
                if "site" in kinds:
                    sites = [app for app in applications.values()
                             if (app.get("repository") or app["id"]) == name and app.get("domain")]
                    # heimdall-api's own docs site is retired (heimdall-docs has its docs); the checklist keeps the row.
                    self.assertEqual(len(sites), 0 if name == "heimdall-api" else 1, sites)
                # The branch model the repository had on GitHub (a branch-policy workflow or not), where a
                # repositories entry decides it.
                deciding = self.entries[name][0]
                if deciding["kind"] == "repository":
                    had = any(job.startswith("branch-policy.yml/") for job, _ in self.rows[name]["jobs"])
                    # A repository created on Forgejo after the move had no GitHub workflow to go by: its row's
                    # Branch model, written by hand, is the decision (the dotnet-billing libraries: release).
                    created_here = self.rows[name]["github"] == "not on GitHub Actions"
                    expected = self.rows[name]["model"] if created_here else ("release" if had else "basic")
                    self.assertEqual(deciding["entry"]["rules"], expected)

    def test_given_dotnet_datas_tag_pattern_when_matched_then_a_package_tag_needs_a_version(self):
        # The Job DSL discovers, and the pipeline builds, only the tags the pattern matches: a bare
        # ArturRios.Data.Sqlite@ names no version (an empty RELEASE_VERSION), and the pipeline refuses it too.
        tags = next(e for e in c.repositories(self.catalog) if e["id"] == "dotnet-data")["tags"]
        for tag in ("ArturRios.Data.Sqlite@3.1.0", "ArturRios.Data@1.0.0"):
            self.assertTrue(fnmatch.fnmatchcase(tag, tags), tag)
        for tag in ("ArturRios.Data.Sqlite@", "ArturRios.Data.Sqlite@v3.1.0", "3.1.0"):
            self.assertFalse(fnmatch.fnmatchcase(tag, tags), tag)

    def test_given_the_checklist_when_every_ci_job_is_followed_then_it_is_a_catalog_check_or_says_why_not(self):
        # Each job runs only its catalog entry's checks, and those are what Forgejo requires: a `→ check` job
        # missing from the catalog would silently stop running. So every one, and every Windows or macOS job
        # left on GitHub Actions, is in the "Check names" section, becoming a check or an actionsCheck of one
        # of the repository's entries, or saying why not (release files, not required, dropped).
        mapped = {(repo, job): becomes for repo, job, becomes in checklist_section("Check names")}
        for repo, row in self.rows.items():
            for job, verdict in row["jobs"]:
                if not (verdict.startswith("→ check") or verdict.startswith("stays (Actions)")):
                    continue
                with self.subTest(repository=repo, job=job):
                    self.assertIn((repo, job), mapped, "missing from the Check names section")
                    self.assertIn(repo, self.entries, "a job with CI, and no catalog entry")
        named = {"check": {}, "actionsCheck": {}}
        for (repo, job), becomes in mapped.items():
            with self.subTest(repository=repo, job=job, becomes=becomes):
                self.assertIn(job, [j for j, _ in self.rows[repo]["jobs"]], "not a job of the table")
                if BECOMES.match(becomes) is None:
                    self.assertRegex(becomes, r"^(release\.build|release\.windows|not required: |dropped)")
                    continue
                # A job may become more than one: alexandria-ui's Linux integration job is the check
                # `integration` and, for its sandboxed test, an actionsCheck too.
                for match in BECOMES.finditer(becomes):
                    field = "checks" if match["what"] == "check" else "actionsChecks"
                    self.assertIn(match["name"], self.entry_field(repo, field))
                    named[match["what"]].setdefault(repo, set()).add(match["name"])
        # ... and nothing in the catalog that no job of the table became.
        for repo in self.entries:
            with self.subTest(repository=repo):
                self.assertEqual(self.entry_field(repo, "checks"), named["check"].get(repo, set()))
                self.assertEqual(self.entry_field(repo, "actionsChecks"), named["actionsCheck"].get(repo, set()))
                for check in self.entry_field(repo, "checks"):
                    self.assertRegex(check, CHECK_NAME)

    def test_given_the_checklist_when_every_secret_is_followed_then_it_is_a_credential_of_the_right_kind(self):
        mapped = {(repo, secret): becomes for repo, secret, becomes in checklist_section("Credentials")}
        used = {"credential": {}, "releaseCredential": {}}
        for repo, row in self.rows.items():
            for secret in row["secrets"]:
                with self.subTest(repository=repo, secret=secret):
                    becomes = mapped.get((repo, secret))
                    self.assertIsNotNone(becomes, "missing from the Credentials section")
                    match = BECOMES.match(becomes)
                    if match is None:
                        self.assertTrue(becomes.startswith(("not needed: ", "dropped: ")), becomes)
                        continue
                    field = "credentials" if match["what"] == "credential" else "releaseCredentials"
                    self.assertIn(match["name"], self.entry_field(repo, field))
                    used[match["what"]].setdefault(repo, set()).add(match["name"])
        self.assertEqual(len(mapped), sum(len(row["secrets"]) for row in self.rows.values()))
        for repo in self.entries:
            with self.subTest(repository=repo):
                self.assertEqual(self.entry_field(repo, "credentials"), used["credential"].get(repo, set()))
                self.assertEqual(self.entry_field(repo, "releaseCredentials"),
                                 used["releaseCredential"].get(repo, set()))
        # The NuGet key is the release agent's alone, around its push step: never a catalog credential.
        everywhere = set().union(*(self.entry_field(repo, f) for repo in self.entries
                                   for f in ("credentials", "releaseCredentials")))
        self.assertNotIn("nuget-api-key", everywhere)

    def test_given_every_catalog_credential_when_hosts_md_is_read_then_its_table_has_a_row_for_it(self):
        # docs/hosts.md "Credentials" is what the owner creates in Jenkins: a credential the catalog lets a check or
        # a release build bind, but that the table forgets, is one the first build fails on.
        text = HOSTS.read_text(encoding="utf-8")
        body = text[text.index("\n## 6. Credentials\n"):]
        body = body[:body.index("\n## 7. ")]
        # The first cell of a row starts with the credential's id in backticks.
        listed = {match[1] for match in (re.match(r"`([^`]+)`", cells[0]) for cells in map(_cells, body.splitlines())
                                         if cells) if match}
        ids = set().union(*(self.entry_field(repo, field)
                            for repo in self.entries for field in ("credentials", "releaseCredentials")))
        self.assertTrue(ids)
        self.assertEqual(sorted(ids - listed), [], "missing from docs/hosts.md, Credentials")

    def test_given_every_site_when_its_stack_files_are_read_then_they_are_the_templates_with_its_id(self):
        sites = [app for _, app in c.applications(self.catalog, deployable=True) if app.get("domain")]
        self.assertEqual(len(sites), 27)
        for app in sites:
            proxy = ("site-path.proxy.yml" if app.get("path") else
                     "site-apex-redirect.proxy.yml" if app.get("apex") else "site.proxy.yml")
            for template, name in (("site.yml", f"{app['id']}.yml"), (proxy, f"{app['id']}.proxy.yml")):
                with self.subTest(application=app["id"], stack=name):
                    expected = c.yaml.safe_load(
                        (TEMPLATES / template).read_text(encoding="utf-8").replace("APPLICATION_ID", app["id"]))
                    actual = c.yaml.safe_load((ROOT / "stacks" / name).read_text(encoding="utf-8"))
                    web = actual["services"]["web"]
                    # The one addition a site's stack may make: its variables handed to the container. No site
                    # names its own Dockerfile now: each builds the repository's.
                    self.assertNotIn("dockerfile", web.get("build", {}))
                    if web.pop("env_file", None) is not None:
                        self.assertIn(app["id"], ("github-readme-stats", "personal-page", "tech-craftsmen-company-page"))
                    # The docs index's proxy stack adds the router that redirects the docs host's root to it (decision 5
                    # of plan 5), as labels of its own: exactly these keys, and no other change to the template.
                    if app["id"] == "dotnet-libraries-docs" and name.endswith(".proxy.yml"):
                        root = f"{app['id']}-${{YGG_ENVIRONMENT}}-root"
                        added = {label.split("=", 1)[0] for label in web["labels"]
                                 if f".{root}." in label.split("=", 1)[0]}
                        self.assertEqual(added, {f"traefik.http.routers.{root}.{key}" for key in
                                                 ("rule", "entrypoints", "middlewares", "service")} |
                                         {f"traefik.http.middlewares.{root}.redirectregex.{key}" for key in
                                          ("regex", "replacement", "permanent")})
                        web["labels"] = [label for label in web["labels"] if label.split("=", 1)[0] not in added]
                    # A site with a contact form adds the form's limited route to its proxy stack, as labels of its own.
                    if app["id"] in ("personal-page", "tech-craftsmen-company-page") and name.endswith(".proxy.yml"):
                        contact = f"{app['id']}-${{YGG_ENVIRONMENT}}-contact"
                        added = {label.split("=", 1)[0] for label in web["labels"] if f".{contact}" in label.split("=", 1)[0]}
                        self.assertEqual(added, {f"traefik.http.routers.{contact}.{key}" for key in
                                                 ("rule", "entrypoints", "middlewares", "service")} |
                                         {f"traefik.http.middlewares.{contact}-limit.ratelimit.{key}" for key in
                                          ("average", "period", "burst", "sourcecriterion.ipstrategy.depth",
                                           "sourcecriterion.ipstrategy.ipv6subnet")})
                        web["labels"] = [label for label in web["labels"] if label.split("=", 1)[0] not in added]
                    self.assertEqual(actual, expected)

    @unittest.skipUnless(shutil.which("docker"), "needs docker")
    def test_given_every_site_when_its_stack_is_rendered_then_compose_accepts_it_in_each_environment(self):
        # As deploy.sh runs it: the values it exports, the host, path and apex host the catalog gives.
        for _, app in c.applications(self.catalog, deployable=True):
            if not app.get("domain"):
                continue
            for env in c.resolve(self.catalog, app["id"]):
                with self.subTest(application=app["id"], environment=env["id"]), \
                        tempfile.TemporaryDirectory() as app_dir:
                    env_file = pathlib.Path(app_dir) / "app.env"
                    env_file.write_text("GITHUB_TOKEN=sample\n", encoding="utf-8")
                    host = c.public_host(self.catalog, app["id"], env["id"], "techcraftsmen.net")
                    values = dict(os.environ, APP_DIR=app_dir, APP_ENV_FILE=str(env_file), YGG_ENVIRONMENT=env["id"],
                                  YGG_PUBLIC_HOST=host, YGG_PUBLIC_PATH=app.get("path", ""),
                                  GIT_COMMIT="0" * 40, IMAGE_TAG=f"{env['id']}-1.0.0-0000000",
                                  YGG_APEX_HOST=c.apex_host(self.catalog, app["id"], env["id"], "techcraftsmen.net"))
                    result = subprocess.run(
                        ["docker", "compose", "--project-name", f"{app['id']}-{env['id']}", "--env-file", os.devnull,
                         "-f", str(ROOT / "stacks" / f"{app['id']}.yml"),
                         "-f", str(ROOT / "stacks" / f"{app['id']}.{env['mode']}.yml"),
                         "config", "--format", "json"], env=values, capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    labels = c.json.loads(result.stdout)["services"]["web"]["labels"]
                    rule = labels[f"traefik.http.routers.{app['id']}-{env['id']}.rule"]
                    self.assertIn(f"Host(`{host}`)", rule)
                    if app.get("path"):
                        self.assertIn(f"PathPrefix(`{app['path']}/`)", rule)
                    if app.get("apex"):
                        apex = labels[f"traefik.http.routers.{app['id']}-{env['id']}-apex.rule"]
                        self.assertEqual(apex, f"Host(`{values['YGG_APEX_HOST']}`)")
                        self.assertNotEqual(values["YGG_APEX_HOST"], host)

    @unittest.skipUnless(shutil.which("docker"), "needs docker")
    def test_given_the_docs_index_when_its_stack_is_rendered_then_the_docs_root_redirects_to_it(self):
        # Decision 5: docs.<domain>/ is nobody's site, so the index's stack answers it with a 301 to the index's
        # own path. Rendered as deploy.sh would, so the rule and the target are what Traefik reads.
        app = next(app for _, app in c.applications(self.catalog, deployable=True)
                   if app["id"] == "dotnet-libraries-docs")
        for env in c.resolve(self.catalog, app["id"]):
            with self.subTest(environment=env["id"]), tempfile.TemporaryDirectory() as app_dir:
                host = c.public_host(self.catalog, app["id"], env["id"], "techcraftsmen.net")
                values = dict(os.environ, APP_DIR=app_dir, YGG_ENVIRONMENT=env["id"], YGG_PUBLIC_HOST=host,
                              YGG_PUBLIC_PATH=app["path"], GIT_COMMIT="0" * 40, IMAGE_TAG=f"{env['id']}-1.0.0-0000000")
                result = subprocess.run(
                    ["docker", "compose", "--project-name", f"{app['id']}-{env['id']}", "--env-file", os.devnull,
                     "-f", str(ROOT / "stacks" / f"{app['id']}.yml"),
                     "-f", str(ROOT / "stacks" / f"{app['id']}.{env['mode']}.yml"),
                     "config", "--format", "json"], env=values, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                labels = c.json.loads(result.stdout)["services"]["web"]["labels"]
                root = f"{app['id']}-{env['id']}-root"
                self.assertEqual(labels[f"traefik.http.routers.{root}.rule"], f"Host(`{host}`) && Path(`/`)")
                self.assertEqual(labels[f"traefik.http.routers.{root}.entrypoints"], "websecure")
                # secure-headers first, like every router of a stack (test_edge), then the redirect.
                self.assertEqual(labels[f"traefik.http.routers.{root}.middlewares"], f"secure-headers@file,{root}")
                self.assertEqual(labels[f"traefik.http.routers.{root}.service"], f"{app['id']}-{env['id']}")
                self.assertEqual(labels[f"traefik.http.middlewares.{root}.redirectregex.permanent"], "true")
                # What Traefik will do with the root request: the regex matches it and the replacement is the
                # index, on the same host. The path the site's own router takes is untouched.
                regex = labels[f"traefik.http.middlewares.{root}.redirectregex.regex"]
                self.assertRegex(f"https://{host}/", regex)
                self.assertEqual(labels[f"traefik.http.middlewares.{root}.redirectregex.replacement"],
                                 f"https://{host}/dotnet-libraries/")
                self.assertIn("PathPrefix(`/dotnet-libraries/`)",
                              labels[f"traefik.http.routers.{app['id']}-{env['id']}.rule"])

    def test_given_the_apex_sites_when_their_apex_host_is_asked_then_only_production_has_the_bare_domain(self):
        # Every environment of the host shares one bare domain: production (no hostSuffix) claims it, the others
        # get apex<hostSuffix>.<domain>, so their redirect routers never collide.
        self.assertEqual(c.apex_host(self.catalog, "personal-page", "production", "x"), "artur-rios.tech")
        self.assertEqual(c.apex_host(self.catalog, "personal-page", "development", "x"), "apex-dev.artur-rios.tech")
        self.assertEqual(c.apex_host(self.catalog, "tech-craftsmen-company-page", "homologation", "x"),
                         "apex-hml.techcraftsmen.net")


if __name__ == "__main__":
    unittest.main()
