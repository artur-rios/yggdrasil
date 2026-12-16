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


if __name__ == "__main__":
    unittest.main()
