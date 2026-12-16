"""Tests for `ygg setup` (scripts/yggcli/setup.py): the variable list an application's Compose files
read, its description file, the values it proposes, the walk and --check.
python3 -m unittest test_ygg_setup"""

import pathlib
import shutil
import sys
import tempfile
import unittest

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

    def test_given_no_file_when_loaded_then_it_is_empty(self):
        listed = setup.stack_variables(self.ctx, "moneta-docs", "homologation")
        self.assertEqual(setup.load_description(self.ctx, "moneta-docs", listed, path=self.dir / "none.yml"), {})


if __name__ == "__main__":
    unittest.main()
