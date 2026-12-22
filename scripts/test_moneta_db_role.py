"""Tests for moneta-api's database init script (stacks/moneta-api.proxy.yml, the `moneta-db-init` config): on a new
volume, PostgreSQL's image runs it once, and it creates the role and the database MONETA_DATA_CONNECTIONSTRING names.

The container tests run the shipped config through Docker Compose, in a project of their own with only the database:
    YGG_DOCKER_TESTS=1 python3 -m unittest test_moneta_db_role
"""

import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid

import yaml

REPOSITORY = pathlib.Path(__file__).resolve().parent.parent


class _StackLoader(yaml.SafeLoader):
    """Reads a Compose overlay: its !reset and !override tags become their plain value."""


_StackLoader.add_constructor("!reset", lambda loader, node: None)
_StackLoader.add_constructor("!override", lambda loader, node: loader.construct_object(node.value[0])
                             if isinstance(node.value, list) and node.value else None)


class Shipped:
    """The stack whose init script is tested, and the names it uses. test_mosaic_db_role runs the same tests on
    mosaic-api's, whose script is this one with mosaic's names."""

    NAME = "moneta"
    STACK = REPOSITORY / "stacks" / "moneta-api.proxy.yml"
    VARIABLE = "MONETA_DATA_CONNECTIONSTRING"
    CONFIG = "moneta-db-init"
    TARGET = "/docker-entrypoint-initdb.d/10-moneta-role.sh"

    def stack(self):
        return yaml.load(self.STACK.read_text(), Loader=_StackLoader)


class StackTests(Shipped, unittest.TestCase):
    def test_given_the_stack_when_read_then_the_db_service_mounts_the_init_script_and_gets_the_connection_string(self):
        data = self.stack()
        db = data["services"]["db"]
        self.assertIn(self.VARIABLE, db["environment"])
        self.assertTrue(db["environment"][self.VARIABLE].startswith("${%s:?" % self.VARIABLE))
        mounts = [config for config in db["configs"] if config["source"] == self.CONFIG]
        self.assertEqual([config["target"] for config in mounts], [self.TARGET])
        self.assertIn("content", data["configs"][self.CONFIG])


@unittest.skipUnless(os.environ.get("YGG_DOCKER_TESTS") == "1" and shutil.which("docker"),
                     "set YGG_DOCKER_TESTS=1 to run the init script in PostgreSQL's image (needs Docker)")
class InitScriptTests(Shipped, unittest.TestCase):
    """The shipped config in a Compose project of only the database, on a new volume each time."""

    SUPERUSER_PASSWORD = "superuser-secret-0000"
    PASSWORD = "f00dfacecafe1234beef5678"

    def start(self, connection_string):
        data = self.stack()
        db = data["services"]["db"]
        project = {
            "services": {"db": {
                "image": db["image"],
                "environment": {"POSTGRES_PASSWORD": self.SUPERUSER_PASSWORD,
                                self.VARIABLE: connection_string.replace("$", "$$")},
                "configs": db["configs"],
            }},
            "configs": data["configs"],
        }
        directory = pathlib.Path(tempfile.mkdtemp(prefix=f"{self.CONFIG}-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "compose.yml").write_text(yaml.safe_dump(project, width=100000))
        name = f"{self.CONFIG}-{uuid.uuid4().hex[:8]}"
        self.compose = ["docker", "compose", "--project-name", name, "--file", str(directory / "compose.yml")]
        self.addCleanup(subprocess.run, self.compose + ["down", "--volumes", "--timeout", "5"],
                        capture_output=True, timeout=120)
        result = subprocess.run(self.compose + ["up", "--detach"], capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            # TCP, not the socket: the image listens on TCP only once its init process is over.
            ready = subprocess.run(self.compose + ["exec", "-T", "db", "pg_isready", "--host", "127.0.0.1",
                                                   "--username", "postgres"], capture_output=True, timeout=30)
            if ready.returncode == 0 and "PostgreSQL init process complete" in self.logs():
                return
            time.sleep(1)
        self.fail(f"the database did not start:\n{self.logs()}")

    def logs(self):
        return subprocess.run(self.compose + ["logs", "--no-color", "db"], capture_output=True, text=True,
                              timeout=60).stdout

    def query(self, sql, user="postgres", password=SUPERUSER_PASSWORD, database="postgres"):
        return subprocess.run(
            self.compose + ["exec", "-T", "-e", f"PGPASSWORD={password}", "db", "psql", "--host", "127.0.0.1",
                            "--username", user, "--dbname", database, "--tuples-only", "--no-align",
                            "--command", sql],
            capture_output=True, text=True, timeout=60)

    def assert_nothing_created(self):
        found = self.query(f"select count(*) from pg_roles where rolname = '{self.NAME}'")
        self.assertEqual(found.stdout.strip(), "0", found.stderr)

    def test_given_a_db_connection_string_when_initialised_then_the_role_logs_in_to_its_database(self):
        self.start(f"Host=db;Port=5432;Database={self.NAME};Username={self.NAME};Password={self.PASSWORD}")
        found = self.query("select current_user || '|' || current_database()", user=self.NAME,
                           password=self.PASSWORD, database=self.NAME)
        self.assertEqual(found.stdout.strip(), f"{self.NAME}|{self.NAME}", found.stderr)
        owner = self.query(f"select pg_get_userbyid(datdba) from pg_database where datname = '{self.NAME}'")
        self.assertEqual(owner.stdout.strip(), self.NAME, owner.stderr)

    def test_given_keys_in_another_case_and_order_when_initialised_then_the_role_is_created(self):
        self.start(f"password = {self.PASSWORD}; USERNAME={self.NAME};host=db ;database={self.NAME}")
        found = self.query("select current_user", user=self.NAME, password=self.PASSWORD, database=self.NAME)
        self.assertEqual(found.stdout.strip(), self.NAME, found.stderr)

    def test_given_another_host_when_initialised_then_nothing_is_created_and_postgres_starts(self):
        self.start(f"Host=elsewhere.example;Database={self.NAME};Username={self.NAME};Password={self.PASSWORD}")
        self.assert_nothing_created()
        self.assertIn(f"{self.CONFIG}: skipped", self.logs())

    def test_given_no_password_when_initialised_then_nothing_is_created_and_the_log_says_why(self):
        self.start(f"Host=db;Database={self.NAME};Username={self.NAME}")
        self.assert_nothing_created()
        self.assertRegex(self.logs(), rf"{self.CONFIG}: skipped: .*[Pp]assword")

    def test_given_the_superuser_as_username_when_initialised_then_the_password_is_in_no_log_line(self):
        # CREATE ROLE fails (postgres exists): the server's own log would quote the failing statement.
        self.start(f"Host=db;Database={self.NAME};Username=postgres;Password={self.PASSWORD}")
        logs = self.logs()
        self.assertIn(f"{self.CONFIG}: could not create", logs)
        self.assertNotIn(self.PASSWORD, logs)

    def test_given_any_connection_string_when_initialised_then_the_password_is_in_no_log_line(self):
        self.start(f"Host=db;Database={self.NAME};Username={self.NAME};Password={self.PASSWORD}")
        logs = self.logs()
        self.assertIn(f"{self.CONFIG}: created", logs)
        self.assertNotIn(self.PASSWORD, logs)


if __name__ == "__main__":
    unittest.main()
