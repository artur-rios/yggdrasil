"""Tests for `ygg setup` (scripts/yggcli/setup.py): the variable list an application's Compose files
read, its description file, the values it proposes, the walk and --check.
python3 -m unittest test_ygg_setup"""

import pathlib
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from yggcli import context, setup  # noqa: E402


class Scratch(unittest.TestCase):
    """A scratch directory with a variables store (DOMAIN test.example.com, every environment on this host)
    and an empty apps directory."""

    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="ygg-setup-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.apps = self.dir / "apps"
        self.apps.mkdir()
        self.v = context.vars_module()
        self.v.init(self.dir, confirm=lambda prompt: "saved")
        with self.v.Store.open(self.dir) as store:
            store.set("platform", "ENVIRONMENTS", "development,homologation,production", None, "set")
            store.set("platform", "DOMAIN", "test.example.com", None, "set")
        self.ctx = context.Context(environ={"YGG_SECRETS_DIR": str(self.dir), "YGG_APPS_DIR": str(self.apps)})

    def compose(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return path


class VariableListTests(Scratch):
    def test_given_required_and_optional_reads_when_read_then_required_wins_and_defaults_are_kept(self):
        first = self.compose("a.yml", "x: ${A:?set A}\ny: ${B:-7}\n")
        second = self.compose("b.yml", "x: ${A:-1}\nz: ${C}\n")
        found = {var.name: var for var in setup.read_variables([first, second])}
        self.assertEqual(list(found), ["A", "B", "C"])
        self.assertEqual((found["A"].required, found["A"].default), (True, "1"))
        self.assertEqual((found["B"].required, found["B"].default), (False, "7"))
        self.assertEqual((found["C"].required, found["C"].default), (False, ""))

    def test_given_an_escaped_dollar_when_read_then_it_is_no_variable(self):
        path = self.compose("a.yml", "cmd: mkdir -p \"$${PGDATA%/*}\"\nx: ${REAL:?r}\n")
        self.assertEqual([var.name for var in setup.read_variables([path])], ["REAL"])

    def test_given_an_escaped_dollar_before_a_variable_when_read_then_the_variable_is_read(self):
        path = self.compose("a.yml", "price: $$${PRICE:-1}\n")
        found = setup.read_variables([path])
        self.assertEqual([(var.name, var.default) for var in found], [("PRICE", "1")])

    def test_given_comments_reading_variables_when_read_then_they_are_no_variables(self):
        path = self.compose("a.yml", "# ${OLD:?old}\nx: ${REAL:?r}  # was ${GONE}\ny: 'a # ${QUOTED}'\n")
        self.assertEqual([var.name for var in setup.read_variables([path])], ["REAL", "QUOTED"])

    def test_given_deploy_variables_when_listed_then_they_are_left_out(self):
        names = [var.name for var in setup.stack_variables(self.ctx, "moneta-api", "homologation").variables]
        self.assertFalse(set(names) & setup.DEPLOY_VARIABLES)
        self.assertNotIn("PGDATA", names)

    def test_given_moneta_api_in_homologation_when_listed_then_its_required_set_matches_the_stacks(self):
        listed = setup.stack_variables(self.ctx, "moneta-api", "homologation")
        required = {var.name for var in listed.variables if var.required}
        self.assertTrue({"MONETA_SECRETS_KEY", "PUBLIC_HOST", "DB_SUPERUSER_PASSWORD"} <= required)
        self.assertTrue(listed.complete)
        self.assertIsNone(listed.missing_checkout)

    def test_given_no_service_stack_and_a_checkout_when_listed_then_the_checkout_file_is_read(self):
        checkout = self.apps / "heimdall-api"
        checkout.mkdir()
        (checkout / "docker-compose.yml").write_text("services:\n  api:\n    environment:\n      HX: ${HX:?h}\n")
        listed = setup.stack_variables(self.ctx, "heimdall-api", "homologation")
        self.assertIn("HX", [var.name for var in listed.variables])
        self.assertTrue(listed.complete)

    def test_given_no_service_stack_and_no_checkout_when_listed_then_it_is_incomplete(self):
        listed = setup.stack_variables(self.ctx, "heimdall-api", "homologation")
        self.assertFalse(listed.complete)
        self.assertEqual(listed.missing_checkout, self.apps / "heimdall-api")
        self.assertIn("PUBLIC_HOST", [var.name for var in listed.variables])

    def test_given_a_static_site_when_listed_then_the_variables_deploy_sh_sets_are_left_out(self):
        names = {var.name for var in setup.stack_variables(self.ctx, "heimdall-docs", "production").variables}
        self.assertFalse(names & {"YGG_PUBLIC_HOST", "YGG_PUBLIC_PATH", "YGG_APEX_HOST", "GIT_COMMIT"}, names)

    def test_given_moneta_api_when_its_public_host_is_asked_then_it_has_the_suffix_and_domain(self):
        self.assertEqual(setup.public_host(self.ctx, "moneta-api", "homologation"), "moneta-api-hml.test.example.com")
        self.assertEqual(setup.public_host(self.ctx, "moneta-api", "production"), "moneta-api.test.example.com")


class DescriptionTests(Scratch):
    def load(self, text, app="moneta-api", complete=True):
        path = self.compose("described.vars.yml", text)
        listed = setup.stack_variables(self.ctx, app, "homologation")
        listed.complete = complete
        return setup.load_description(self.ctx, app, listed, path=path)

    def assertRefused(self, text, entry, **kwargs):
        with self.assertRaises(setup.SetupError) as raised:
            self.load(text, **kwargs)
        self.assertIn("described.vars.yml", str(raised.exception))
        self.assertIn(entry, str(raised.exception))

    def test_given_a_valid_entry_when_loaded_then_its_fields_are_read(self):
        found = self.load("variables:\n  MONETA_SECRETS_KEY:\n    generate: base64:32\n    hint: Keep it.\n"
                          "  MONETA_CORS_ORIGINS:\n    value: https://{host:moneta-ui}\n    ask: optional\n")
        self.assertEqual(found["MONETA_SECRETS_KEY"].generate, "base64:32")
        self.assertEqual(found["MONETA_SECRETS_KEY"].hint, "Keep it.")
        self.assertTrue(found["MONETA_CORS_ORIGINS"].ask_optional)

    def test_given_an_unknown_field_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_SECRETS_KEY:\n    size: 32\n", "MONETA_SECRETS_KEY")

    def test_given_a_variable_the_stacks_do_not_read_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  NOT_READ:\n    value: x\n", "NOT_READ")

    def test_given_an_incomplete_list_when_an_unlisted_variable_is_described_then_it_is_accepted(self):
        found = self.load("variables:\n  NOT_READ:\n    value: x\n", app="heimdall-api", complete=False)
        self.assertIn("NOT_READ", found)

    def test_given_generate_and_value_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_SECRETS_KEY:\n    generate: hex:16\n    value: x\n", "MONETA_SECRETS_KEY")

    def test_given_an_unknown_placeholder_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_API_PUBLIC_URL:\n    value: https://{port}\n", "MONETA_API_PUBLIC_URL")

    def test_given_generate_bytes_out_of_range_when_loaded_then_it_is_refused(self):
        for size in (8, 129):
            with self.subTest(size=size):
                self.assertRefused(f"variables:\n  MONETA_SECRETS_KEY:\n    generate: hex:{size}\n", "MONETA_SECRETS_KEY")

    def test_given_a_host_placeholder_for_an_application_without_host_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_HERMES_BASE_URL:\n    value: https://{host:hermes-api}\n",
                           "MONETA_HERMES_BASE_URL")

    def test_given_a_value_map_with_an_unknown_environment_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  ASPNETCORE_ENVIRONMENT:\n    value: { staging: Staging }\n",
                           "ASPNETCORE_ENVIRONMENT")

    def test_given_an_unknown_print_or_ask_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_HERMES_API_KEY:\n    print: md5\n", "MONETA_HERMES_API_KEY")
        self.assertRefused("variables:\n  MONETA_HERMES_API_KEY:\n    ask: always\n", "MONETA_HERMES_API_KEY")

    def test_given_generate_with_secret_false_when_loaded_then_it_is_refused(self):
        self.assertRefused("variables:\n  MONETA_SECRETS_KEY:\n    generate: hex:16\n    secret: false\n",
                           "MONETA_SECRETS_KEY")

    def test_given_no_file_when_loaded_then_it_is_empty(self):
        listed = setup.stack_variables(self.ctx, "moneta-docs", "homologation")
        self.assertEqual(setup.load_description(self.ctx, "moneta-docs", listed, path=self.dir / "none.yml"), {})


class ProposalTests(Scratch):
    def var(self, name, default=""):
        return setup.Var(name, True, default, ("stacks/x.yml",))

    def layered(self, app, env):
        with self.v.Store.open(self.dir, readonly=True) as store:
            return store.layered(app, env)

    def propose(self, name, env="homologation", app="moneta-api", default="", **fields):
        desc = setup.Description(name, **fields) if fields else None
        return setup.propose(self.ctx, app, env, self.var(name, default), desc, self.layered)

    def test_given_host_placeholders_when_proposed_then_hosts_carry_the_suffix_and_domain(self):
        self.assertEqual(self.propose("U", value="https://{host}").value, "https://moneta-api-hml.test.example.com")
        self.assertEqual(self.propose("U", value="https://{host:moneta-ui}").value, "https://moneta-hml.test.example.com")
        self.assertEqual(self.propose("U", env="production", value="https://{host}").value,
                         "https://moneta-api.test.example.com")
        self.assertEqual(self.propose("U", value="http://heimdall-api.{environment}:8080/").value,
                         "http://heimdall-api.homologation:8080/")

    def test_given_an_environment_map_when_proposed_then_the_environment_value_is_used_and_others_get_none(self):
        value = {"homologation": "Staging", "production": "Production"}
        self.assertEqual(self.propose("ASPNETCORE_ENVIRONMENT", value=value).value, "Staging")
        self.assertIsNone(self.propose("ASPNETCORE_ENVIRONMENT", env="development", value=value).value)

    def test_given_generate_when_proposed_twice_then_values_differ_decode_to_the_size_and_are_secret(self):
        import base64
        first, second = (self.propose("S", generate="base64:32") for _ in range(2))
        self.assertNotEqual(first.value, second.value)
        self.assertEqual(len(base64.b64decode(first.value)), 32)
        self.assertTrue(first.secret)
        self.assertEqual(first.shown, "(generated)")
        hexed = self.propose("S", generate="hex:24")
        self.assertRegex(hexed.value, r"^[0-9a-f]{48}$")

    def test_given_a_generate_placeholder_inside_a_value_when_proposed_then_only_that_part_is_random(self):
        found = self.propose("MONETA_DATA_CONNECTIONSTRING",
                             value="Host=db;Username=moneta;Password={generate:hex:24}")
        self.assertRegex(found.value, r"^Host=db;Username=moneta;Password=[0-9a-f]{48}$")
        self.assertTrue(found.secret)
        self.assertEqual(found.shown, "(generated)")

    def test_given_a_reference_whose_target_exists_when_proposed_then_it_is_proposed_as_written(self):
        with self.v.Store.open(self.dir) as store:
            store.set("app:heimdall-api@homologation", "HEIMDALL_AUTH_TOKEN_ISSUER", "heimdall", None, "set")
        reference = "${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}"
        found = self.propose("MONETA_HEIMDALL_TOKEN_ISSUER", value=reference)
        self.assertEqual(found.value, reference)
        self.assertIn("heimdall", found.shown)

    def test_given_a_reference_whose_target_is_missing_when_proposed_then_nothing_is_proposed_and_the_note_names_it(self):
        found = self.propose("MONETA_HEIMDALL_TOKEN_ISSUER", value="${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}")
        self.assertIsNone(found.value)
        self.assertIn("heimdall-api has no HEIMDALL_AUTH_TOKEN_ISSUER in homologation", found.note)

    def test_given_a_reference_whose_target_is_empty_when_proposed_then_nothing_is_proposed(self):
        with self.v.Store.open(self.dir) as store:
            store.set("app:heimdall-api@homologation", "HEIMDALL_AUTH_TOKEN_ISSUER", "", None, "set")
        found = self.propose("MONETA_HEIMDALL_TOKEN_ISSUER", value="${ref:heimdall-api:HEIMDALL_AUTH_TOKEN_ISSUER}")
        self.assertIsNone(found.value)
        self.assertIn("HEIMDALL_AUTH_TOKEN_ISSUER", found.note)

    def test_given_an_optional_variable_with_only_a_compose_default_when_proposed_then_nothing_is_proposed(self):
        var = setup.Var("MONETA_RUN_MIGRATIONS", False, "true", ("stacks/moneta-api.yml",))
        found = setup.propose(self.ctx, "moneta-api", "homologation", var, None, self.layered)
        self.assertIsNone(found.value)
        self.assertIn("true", found.note)

    def test_given_no_domain_when_a_host_is_proposed_then_nothing_is_proposed_and_the_note_says_why(self):
        with self.v.Store.open(self.dir) as store:
            store.unset("platform", "DOMAIN", "unset")
        found = self.propose("U", value="https://{host}")
        self.assertIsNone(found.value)
        self.assertIn("DOMAIN", found.note)
        self.assertIsNone(self.propose("PUBLIC_HOST").value)

    def test_given_an_application_with_its_own_domain_and_no_platform_domain_when_proposed_then_its_domain_is_used(self):
        with self.v.Store.open(self.dir) as store:
            store.unset("platform", "DOMAIN", "unset")
        found = self.propose("U", app="heimdall-docs", env="production", value="https://{host} {domain}")
        self.assertEqual(found.value, "https://docs.artur-rios.tech artur-rios.tech")

    def test_given_no_description_when_proposed_then_the_compose_default_is_the_proposal(self):
        found = self.propose("MONETA_SCHEDULER_ENABLED", default="true")
        self.assertEqual((found.value, found.shown, found.secret), ("true", "true", False))
        self.assertIsNone(self.propose("MONETA_HEIMDALL_SCOPE_ID").value)

    def test_given_public_host_without_description_when_proposed_then_it_is_the_catalog_host(self):
        self.assertEqual(self.propose("PUBLIC_HOST").value, "moneta-api-hml.test.example.com")

    def test_given_a_secret_name_with_a_typed_default_when_proposed_then_it_is_secret_and_masked(self):
        found = self.propose("SOME_PASSWORD", default="a-long-default-value")
        self.assertTrue(found.secret)
        self.assertNotIn("a-long-default-value", found.shown)


class Scripted:
    """Prompts driven by a list of answers, in order: strings for ask and ask_hidden, booleans for confirm.
    It records everything said and asked, in order, as (kind, text)."""

    def __init__(self, *answers, interrupt_at=None):
        self.answers, self.log, self.interrupt_at, self.asked = list(answers), [], interrupt_at, 0

    def _next(self, kind, text):
        self.log.append((kind, text))
        self.asked += 1
        if self.interrupt_at == self.asked:
            raise KeyboardInterrupt
        if not self.answers:
            raise AssertionError(f"no answer left for {kind}: {text}")
        return self.answers.pop(0)

    def say(self, text):
        self.log.append(("say", text))

    def ask(self, question, default=""):
        answer = self._next("ask", question)
        return answer if answer else default

    def ask_hidden(self, question):
        return self._next("ask_hidden", question)

    def confirm(self, question, default=False):
        return self._next("confirm", question)

    def text(self):
        return "\n".join(text for _, text in self.log)


class Recorder:
    """A writer that records each call and then writes through the real setup.write."""

    def __init__(self):
        self.calls = []

    def __call__(self, ctx, app, env, key, value, secret):
        self.calls.append((key, value, secret))
        return setup.write(ctx, app, env, key, value, secret)


class WalkFixture(Scratch):
    """moneta-ui in homologation: two required variables, UI_HOST and MONETA_API_URL, and a description
    written per test (the stacks' own description, when one exists, is replaced by a scratch one)."""

    def setUp(self):
        super().setUp()
        self.description = self.dir / "moneta-ui.vars.yml"
        self.describe("variables:\n  UI_HOST:\n    value: '{host}'\n"
                      "  MONETA_API_URL:\n    value: https://{host:moneta-api}\n")
        patcher = unittest.mock.patch.object(setup, "description_path", lambda ctx, app: self.description)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.writer = Recorder()

    def describe(self, text):
        self.description.write_text(text)

    def set(self, scope, key, value, secret=None):
        with self.v.Store.open(self.dir) as store:
            store.set(scope, key, value, secret, "set")

    def get(self, key, scope="app:moneta-ui@homologation"):
        with self.v.Store.open(self.dir, readonly=True) as store:
            return store.get(scope, key)

    def walk(self, prompts, app="moneta-ui", **kwargs):
        return setup.walk(self.ctx, app, "homologation", prompts, writer=self.writer, **kwargs)


class WalkTests(WalkFixture):

    def test_given_set_and_missing_variables_when_walked_then_the_summary_lists_both_before_any_question(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "moneta-hml.test.example.com")
        prompts = Scripted(False, "")
        self.walk(prompts)
        kinds = [kind for kind, _ in prompts.log]
        first_question = min(kinds.index(kind) for kind in ("ask", "confirm") if kind in kinds)
        summary = "\n".join(text for kind, text in prompts.log[:first_question] if kind == "say")
        self.assertIn("1 of 2 required variables set", summary)
        self.assertIn("UI_HOST", summary)
        self.assertIn("MONETA_API_URL", summary)

    def test_given_a_proposal_when_enter_is_pressed_then_it_is_stored(self):
        missing = self.walk(Scripted("", ""))
        self.assertEqual(missing, 0)
        self.assertEqual(self.get("UI_HOST")[0], "moneta-hml.test.example.com")
        self.assertEqual(self.get("MONETA_API_URL")[0], "https://moneta-api-hml.test.example.com")

    def test_given_a_generated_proposal_when_enter_is_pressed_then_it_is_stored_as_secret_and_never_shown(self):
        self.describe("variables:\n  UI_HOST:\n    generate: hex:16\n  MONETA_API_URL:\n    value: https://x.test\n")
        prompts = Scripted("", "")
        self.walk(prompts)
        value, secret = self.get("UI_HOST")
        self.assertRegex(value, r"^[0-9a-f]{32}$")
        self.assertTrue(secret)
        self.assertNotIn(value, prompts.text())

    def test_given_a_missing_variable_without_proposal_when_left_empty_then_it_is_skipped_and_reported_missing(self):
        self.describe("variables:\n  UI_HOST:\n    hint: Ask the owner.\n")
        prompts = Scripted("", "")
        missing = self.walk(prompts)
        self.assertGreaterEqual(missing, 1)
        self.assertIsNone(self.get("UI_HOST"))
        self.assertIn("Ask the owner.", prompts.text())
        self.assertIn("UI_HOST", prompts.log[-1][1] + prompts.text().split("Still missing")[-1])

    def test_given_a_set_variable_and_review_declined_when_walked_then_it_is_not_touched(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "kept.test")
        self.walk(Scripted(False, ""))
        self.assertEqual(self.get("UI_HOST")[0], "kept.test")
        self.assertNotIn("UI_HOST", [call[0] for call in self.writer.calls])

    def test_given_a_set_variable_when_replacement_is_confirmed_then_old_and_new_were_shown_masked_and_it_is_stored(self):
        self.describe("variables:\n  UI_HOST:\n    secret: true\n  MONETA_API_URL:\n    value: https://x.test\n")
        self.set("app:moneta-ui@homologation", "UI_HOST", "old-secret-value-07", True)
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        # Review: yes; replace UI_HOST: yes; its new value (hidden); confirm: yes; MONETA_API_URL: keep.
        prompts = Scripted(True, True, "new-secret-value-3a", True, False)
        self.walk(prompts)
        self.assertEqual(self.get("UI_HOST")[0], "new-secret-value-3a")
        confirmation = [text for kind, text in prompts.log if kind == "confirm"][2]
        self.assertIn(self.v.mask("old-secret-value-07"), confirmation)
        self.assertIn(self.v.mask("new-secret-value-3a"), confirmation)
        self.assertNotIn("old-secret-value-07", prompts.text())
        self.assertNotIn("new-secret-value-3a", prompts.text())

    def test_given_a_set_variable_when_replacement_is_refused_then_the_old_value_stays(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "kept.test")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        self.walk(Scripted(True, True, "other.test", False, False))
        self.assertEqual(self.get("UI_HOST")[0], "kept.test")

    def test_given_a_value_from_a_shared_layer_when_replaced_then_the_confirmation_says_it_overrides_only_this_environment(self):
        self.set("app:moneta-ui", "UI_HOST", "shared.test")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        prompts = Scripted(True, True, "mine.test", True, False)
        self.walk(prompts)
        confirmation = [text for kind, text in prompts.log if kind == "confirm"][2]
        self.assertIn("every environment", confirmation)
        self.assertEqual(self.get("UI_HOST")[0], "mine.test")
        self.assertEqual(self.get("UI_HOST", scope="app:moneta-ui")[0], "shared.test")

    def test_given_any_write_when_walked_then_no_value_is_in_the_subprocess_arguments(self):
        self.describe("variables:\n  UI_HOST:\n    generate: hex:16\n")
        import subprocess as sp
        real = sp.run
        seen = []

        def spy(args, *rest, **kwargs):
            seen.append((list(args), kwargs.get("input")))
            return real(args, *rest, **kwargs)

        with unittest.mock.patch.object(setup.subprocess, "run", spy):
            self.walk(Scripted("", "typed-value.test"))
        self.assertEqual(len(seen), 2)
        for (args, stdin), (key, value, _) in zip(seen, self.writer.calls):
            self.assertNotIn(value, " ".join(map(str, args)))
            self.assertEqual(stdin, value + "\n")
            self.assertIn(f"{key}=-", args)

    def test_given_a_value_the_store_refuses_when_walked_then_the_reason_is_shown_and_it_is_asked_again(self):
        self.describe("variables:\n  UI_HOST:\n    hint: type it\n")
        prompts = Scripted("bad\nvalue", "good.test", "")
        self.walk(prompts)
        self.assertEqual(self.get("UI_HOST")[0], "good.test")
        self.assertIn("line break", prompts.text())

    def test_given_a_broken_reference_when_a_value_is_typed_then_the_replacement_is_confirmed_first(self):
        self.set("app:moneta-ui", "UI_HOST", "${ref:moneta-api:NOPE}")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        # Review the set one: no; UI_HOST: accept the proposal; confirm the replacement: yes.
        prompts = Scripted(False, "", True)
        self.walk(prompts)
        confirmation = [text for kind, text in prompts.log if kind == "confirm"][1]
        self.assertIn("${ref:moneta-api:NOPE}", confirmation)
        self.assertIn("moneta-hml.test.example.com", confirmation)
        self.assertIn("every environment", confirmation)
        self.assertEqual(self.get("UI_HOST")[0], "moneta-hml.test.example.com")

    def test_given_a_broken_reference_when_its_replacement_is_refused_then_nothing_is_stored(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "${ref:moneta-api:NOPE}")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        self.walk(Scripted(False, "", False))
        self.assertEqual(self.get("UI_HOST")[0], "${ref:moneta-api:NOPE}")
        self.assertEqual(self.writer.calls, [])

    def test_given_print_sha256_when_stored_then_the_digest_is_printed(self):
        import hashlib
        self.describe("variables:\n  UI_HOST:\n    generate: hex:32\n    print: sha256\n")
        prompts = Scripted("", "")
        self.walk(prompts)
        digest = hashlib.sha256(self.get("UI_HOST")[0].encode()).hexdigest()
        self.assertIn(digest, prompts.text())

    def test_given_ctrl_c_mid_walk_when_interrupted_then_earlier_writes_stay(self):
        prompts = Scripted("", interrupt_at=2)
        with self.assertRaises(KeyboardInterrupt):
            self.walk(prompts)
        self.assertEqual(self.get("UI_HOST")[0], "moneta-hml.test.example.com")

    def test_given_a_set_variable_described_by_a_reference_when_replaced_then_the_reference_is_stored(self):
        reference = "${ref:moneta-api:PUBLIC_HOST}"
        self.describe(f"variables:\n  UI_HOST:\n    value: '{reference}'\n")
        self.set("app:moneta-api@homologation", "PUBLIC_HOST", "moneta-api-hml.test.example.com")
        self.set("app:moneta-ui@homologation", "UI_HOST", "old.test")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        self.walk(Scripted(True, True, "", True, False))
        self.assertEqual(self.get("UI_HOST")[0], reference)

    def test_given_a_set_variable_described_as_generated_when_replaced_then_nothing_is_generated_for_it(self):
        self.describe("variables:\n  UI_HOST:\n    generate: hex:16\n")
        self.set("app:moneta-ui@homologation", "UI_HOST", "old-generated-value", True)
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        # Review: yes; replace UI_HOST: yes; Enter (no proposal: skip); MONETA_API_URL: keep.
        prompts = Scripted(True, True, "", False)
        self.walk(prompts)
        self.assertEqual(self.get("UI_HOST")[0], "old-generated-value")
        self.assertNotIn("(generated)", "\n".join(text for kind, text in prompts.log if kind == "ask_hidden"))

    def test_given_a_value_stored_as_secret_when_replaced_then_the_new_one_is_typed_hidden(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "old-hidden-value", True)
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://x.test")
        prompts = Scripted(True, True, "new-hidden-value-1", True, False)
        self.walk(prompts)
        self.assertEqual(self.get("UI_HOST")[0], "new-hidden-value-1")
        self.assertIn("ask_hidden", [kind for kind, _ in prompts.log])
        self.assertNotIn("new-hidden-value-1", prompts.text())

    def test_given_only_missing_when_walked_then_set_variables_are_not_offered(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "kept.test")
        prompts = Scripted("")
        self.walk(prompts, only_missing=True)
        self.assertFalse([text for kind, text in prompts.log if kind == "confirm"])
        self.assertEqual(self.get("UI_HOST")[0], "kept.test")

    def test_given_a_set_and_complete_pair_when_walked_then_it_ends_with_the_deploy_command(self):
        prompts = Scripted("", "")
        self.walk(prompts)
        self.assertIn("ygg deploy homologation moneta-ui", prompts.text())


class CommandTests(WalkFixture):
    def args(self, application=None, environment=None, check=False, all=False):
        import argparse
        return argparse.Namespace(application=application, environment=environment, check=check, all=all)

    def run_setup(self, *answers, interactive=False, ctx=None, **kwargs):
        import contextlib
        import io
        prompts = Scripted(*answers)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = setup.run(ctx or self.ctx, self.args(**kwargs), prompts=prompts, interactive=interactive)
        return code, prompts.text() + out.getvalue(), err.getvalue()

    def set_moneta_ui(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "moneta-hml.test.example.com")
        self.set("app:moneta-ui@homologation", "MONETA_API_URL", "https://moneta-api-hml.test.example.com")

    def test_given_no_terminal_when_setup_then_it_exits_2_and_points_to_check(self):
        code, _, err = self.run_setup(application="moneta-ui", environment="homologation")
        self.assertEqual(code, 2)
        self.assertIn("ygg setup --check", err)

    def test_given_no_store_when_setup_or_check_then_it_exits_2_and_says_vars_init(self):
        bare = context.Context(environ={"YGG_SECRETS_DIR": str(self.dir / "none"), "YGG_APPS_DIR": str(self.apps)})
        for check in (False, True):
            code, _, err = self.run_setup(ctx=bare, interactive=True, check=check, application="moneta-ui",
                                          environment="homologation")
            self.assertEqual(code, 2)
            self.assertIn("ygg vars init", err)

    def test_given_an_application_not_on_this_host_when_setup_then_it_exits_2_and_lists_the_pairs(self):
        with self.v.Store.open(self.dir) as store:
            store.set("platform", "ENVIRONMENTS", "production", None, "set")
        code, _, err = self.run_setup(interactive=True, application="moneta-ui", environment="homologation")
        self.assertEqual(code, 2)
        self.assertIn("moneta-ui in production", err)
        code, _, err = self.run_setup(interactive=True, application="nope", environment="production")
        self.assertEqual(code, 2)

    def test_given_missing_variables_when_check_without_terminal_then_it_reports_them_and_exits_1(self):
        code, out, _ = self.run_setup(check=True, application="moneta-ui")
        self.assertEqual(code, 1)
        self.assertIn("moneta-ui in homologation", out)
        self.assertIn("UI_HOST", out)

    def test_given_everything_set_when_check_then_it_exits_0(self):
        self.set_moneta_ui()
        code, out, _ = self.run_setup(check=True, application="moneta-ui", environment="homologation")
        self.assertEqual(code, 0, out)

    def test_given_an_incomplete_list_when_check_then_the_pair_is_reported_unknown_not_set(self):
        code, out, _ = self.run_setup(check=True, application="heimdall-api", environment="homologation")
        self.assertEqual(code, 1)
        self.assertIn("unknown", out)
        self.assertIn(str(self.apps / "heimdall-api"), out)

    def test_given_gaps_and_a_yes_when_check_in_a_terminal_then_each_pair_is_walked_with_only_missing(self):
        self.set("app:moneta-ui@homologation", "UI_HOST", "kept.test")
        # Configure now: yes; MONETA_API_URL: accept the proposal.
        code, out, _ = self.run_setup(True, "", interactive=True, check=True, application="moneta-ui",
                                      environment="homologation")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.get("UI_HOST")[0], "kept.test")
        self.assertEqual(self.get("MONETA_API_URL")[0], "https://moneta-api-hml.test.example.com")

    def test_given_setup_in_a_terminal_when_run_then_the_pair_is_walked_and_its_gaps_decide_the_status(self):
        code, _, _ = self.run_setup("", "", interactive=True, application="moneta-ui", environment="homologation")
        self.assertEqual(code, 0)

    def test_given_no_arguments_in_a_terminal_when_setup_then_the_application_and_environment_are_asked(self):
        code, out, _ = self.run_setup("moneta-ui", "homologation", "", "", interactive=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.get("UI_HOST")[0], "moneta-hml.test.example.com")

    def test_given_a_store_this_user_cannot_open_when_setup_then_it_exits_2_with_the_reason(self):
        import cryptography.fernet as fernet
        (self.dir / "vars.key").write_bytes(fernet.Fernet.generate_key())
        code, _, err = self.run_setup(check=True, application="moneta-ui")
        self.assertEqual(code, 2)
        self.assertIn("ygg setup:", err)

    def test_given_end_of_input_at_a_question_when_setup_then_it_stops_like_ctrl_c(self):
        import contextlib
        import io

        class Closed(Scripted):
            def ask(self, question, default=""):
                raise EOFError

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = setup.run(self.ctx, self.args(application="moneta-ui", environment="homologation"),
                             prompts=Closed(), interactive=True)
        self.assertEqual(code, 130)

    def test_given_interrupt_when_setup_then_it_exits_130_without_traceback(self):
        import contextlib
        import io
        from yggcli import main
        err = io.StringIO()
        with unittest.mock.patch.object(setup, "run", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(err):
            code = main.main(["setup", "moneta-ui", "homologation"])
        self.assertEqual(code, 130)
        self.assertNotIn("Traceback", err.getvalue())

    def test_given_the_setup_command_when_the_tree_is_built_then_it_sits_under_applications(self):
        from yggcli import tree
        self.assertEqual(tree.find(("setup",)).menu, "Applications")


class ShippedDescriptionTests(Scratch):
    def test_given_the_shipped_descriptions_when_loaded_for_every_environment_then_they_are_valid_and_cover_every_required_variable(self):
        for app in ("moneta-api", "moneta-ui", "mosaic-api", "mosaic-ui"):
            self.assertTrue(setup.description_path(self.ctx, app).is_file(), app)
            for env in ("development", "homologation", "production"):
                with self.subTest(app=app, env=env):
                    listed = setup.stack_variables(self.ctx, app, env)
                    described = setup.load_description(self.ctx, app, listed)
                    uncovered = [var.name for var in listed.variables
                                 if var.required and var.name != "PUBLIC_HOST" and var.name not in described
                                 and not var.default]
                    self.assertEqual(uncovered, [])

    def test_given_moneta_api_in_production_when_proposed_then_hosts_and_generated_secrets_are_ready(self):
        listed = setup.stack_variables(self.ctx, "moneta-api", "production")
        described = setup.load_description(self.ctx, "moneta-api", listed)
        by_name = {var.name: var for var in listed.variables}

        def proposal(name):
            return setup.propose(self.ctx, "moneta-api", "production", by_name[name], described.get(name),
                                 lambda app, env: {})

        self.assertEqual(proposal("MONETA_API_PUBLIC_URL").value, "https://moneta-api.test.example.com")
        self.assertEqual(proposal("MONETA_CORS_ORIGINS").value, "https://moneta.test.example.com")
        self.assertEqual(proposal("MONETA_HEIMDALL_BASE_URL").value, "http://heimdall-api.production:8080/")
        self.assertEqual(proposal("MONETA_SECRETS_KEY").shown, "(generated)")
        self.assertEqual(proposal("ASPNETCORE_ENVIRONMENT").value, "Production")
        self.assertRegex(proposal("MONETA_DATA_CONNECTIONSTRING").value,
                         r"^Host=db;Port=5432;Database=moneta;Username=moneta;Password=[0-9a-f]{48}$")


    def test_given_mosaic_api_in_homologation_when_proposed_then_its_hosts_and_generated_secrets_are_ready(self):
        # mosaic-api's own docker-compose.yml reads most of its variables, and it is no checkout here: the
        # proposals are asked for by name, as `ygg setup` does once the checkout is there.
        described = setup.load_description(self.ctx, "mosaic-api", setup.stack_variables(self.ctx, "mosaic-api",
                                                                                           "homologation"))

        def proposal(name):
            var = setup.Var(name, True, "", ("docker-compose.yml",))
            return setup.propose(self.ctx, "mosaic-api", "homologation", var, described.get(name),
                                 lambda app, env: {})

        self.assertEqual(proposal("PUBLIC_HOST").value, "mosaic-api-hml.test.example.com")
        self.assertEqual(proposal("MOSAIC_CORS_ORIGINS").value, "https://mosaic-hml.test.example.com")
        self.assertEqual(proposal("MOSAIC_MONETA_BASE_URL").value, "https://moneta-api-hml.test.example.com")
        self.assertEqual(proposal("MOSAIC_MONETA_SUCCESS_URL").value, "https://mosaic-hml.test.example.com/subscribed")
        self.assertEqual(proposal("MOSAIC_HEIMDALL_BASE_URL").value, "http://heimdall-api.homologation:8080/")
        self.assertEqual(proposal("MOSAIC_AUTH_SIGNING_KEY").shown, "(generated)")
        self.assertRegex(proposal("MOSAIC_DATA_CONNECTIONSTRING").value,
                         r"^Host=db;Port=5432;Database=mosaic;Username=mosaic;Password=[0-9a-f]{48}$")

    def test_given_mosaic_ui_in_production_when_proposed_then_it_reaches_mosaic_api(self):
        listed = setup.stack_variables(self.ctx, "mosaic-ui", "production")
        described = setup.load_description(self.ctx, "mosaic-ui", listed)
        by_name = {var.name: var for var in listed.variables}
        proposed = {name: setup.propose(self.ctx, "mosaic-ui", "production", by_name[name], described.get(name),
                                        lambda app, env: {}).value
                    for name in ("UI_HOST", "VITE_MOSAIC_API_URL")}
        self.assertEqual(proposed, {"UI_HOST": "mosaic.test.example.com",
                                    "VITE_MOSAIC_API_URL": "https://mosaic-api.test.example.com"})


if __name__ == "__main__":
    unittest.main()
