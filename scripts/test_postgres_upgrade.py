"""Tests for scripts/postgres-upgrade.sh (moving one environment's database to a new PostgreSQL major version) and
the guard the stacks' `db` services carry against starting an empty new-version database next to an old one.

    python3 -m unittest discover -s scripts -p "test_postgres_upgrade.py"

`docker` is a fake on PATH that logs every call to $FAKE_LOG (and the standard input of the restores to
$FAKE_STDIN) and answers as an environment whose volume holds PostgreSQL 18's data ($FAKE_VOLUME_STATE) and whose
containers $FAKE_RUNNING are running. The variables store is a fake vars.py ($YGG_VARS_PY). The guard is run for
real, by sh, on a temporary directory standing for the volume.
"""

import os
import pathlib
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest

import yaml

from test_edge import ComposeLoader

SCRIPTS = pathlib.Path(__file__).resolve().parent
SCRIPT = SCRIPTS / "postgres-upgrade.sh"
STACKS = SCRIPTS.parent / "stacks"
DATABASE_STACKS = ("heimdall-api.proxy.yml", "fortuna-api.proxy.yml", "moneta-api.proxy.yml",
                   "mosaic-api.proxy.yml")
PASSWORD = "s3cret-superuser-password"

FAKE_DOCKER = r"""
    echo "docker $*" >>"$FAKE_LOG"
    if [[ -n "${FAKE_FAIL:-}" && "$*" == *"$FAKE_FAIL"* ]]; then
      echo "fake docker: failing on purpose" >&2
      exit 1
    fi
    case "$1" in
      info) echo '["name=seccomp,profile=builtin","name=rootless"]' ;;
      volume) [[ -z "${FAKE_NO_VOLUME:-}" ]] || exit 1 ;;
      ps)
        if [[ "$*" == *"{{.Image}}"* ]]; then
          [[ -z "${FAKE_IMAGES:-}" ]] || tr ' ' '\n' <<<"$FAKE_IMAGES"
        else
          [[ -z "${FAKE_RUNNING:-}" ]] || tr ' ' '\n' <<<"$FAKE_RUNNING"
        fi
        ;;
      inspect) echo "${FAKE_CONTAINER_RUNNING:-true}" ;;
      logs) echo "fake log of ${*: -1}" ;;
      stop | rm | start) shift; for id in "$@"; do [[ "$id" == -* ]] || echo "$id"; done ;;
      run)
        case "$*" in
          *--detach*) echo "temporary-container-id" ;;
          *PG_VERSION*) echo "${FAKE_VOLUME_STATE:-ready}" ;;
          *--roles-only*)
            printf 'CREATE ROLE postgres;\nALTER ROLE postgres WITH SUPERUSER LOGIN PASSWORD %s;\n' "'old-hash'"
            printf 'CREATE ROLE app_owner;\nALTER ROLE app_owner WITH LOGIN PASSWORD %s;\n' "'owner-hash'"
            ;;
          *datname*) tr ' ' '\n' <<<"${FAKE_DATABASES-app_db}" ;;
          *pg_stat_user_tables*) echo "${FAKE_POSTGRES_TABLES:-0}" ;;
          *--format=custom*) echo "custom dump of ${*: -1}" ;;
          *pg_dump*) printf -- '-- dumped by pg_dump\n\\restrict abc\nCREATE TABLE t (id int);\n' ;;
        esac
        ;;
      exec)
        case "$*" in
          *pg_isready*) [[ -z "${FAKE_NOT_READY:-}" ]] || exit 1 ;;
          *--roles-only*)
            printf 'CREATE ROLE postgres;\nALTER ROLE postgres WITH SUPERUSER LOGIN PASSWORD %s;\n' "'new-hash'"
            printf 'CREATE ROLE app_owner;\nALTER ROLE app_owner WITH LOGIN PASSWORD %s;\n' "'owner-hash'"
            ;;
          *pg_dump*)
            database=${*: -1}
            table=t
            [[ "$database" != "${FAKE_DIFFERENT:-}" ]] || table=missing
            printf -- '-- dumped again\n\\restrict xyz\nCREATE TABLE %s (id int);\n' "$table"
            ;;
          *psql* | *pg_restore*) { echo "== docker $*"; cat; } >>"$FAKE_STDIN" ;;
        esac
        ;;
    esac
    exit 0
"""

FAKE_VARS = r"""
    echo "vars $*" >>"$FAKE_LOG"
    [[ -z "${FAKE_NO_PASSWORD:-}" ]] || exit 1
    echo "$FAKE_PASSWORD"
"""


def write_executable(path, body):
    path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class PostgresUpgradeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        write_executable(bin_dir / "docker", FAKE_DOCKER)
        write_executable(bin_dir / "sleep", "exit 0\n")
        write_executable(self.tmp / "vars.py", FAKE_VARS)
        self.log = self.tmp / "log"
        self.stdin = self.tmp / "stdin"
        self.work = self.tmp / "work"
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(self.tmp),
            "DOCKER_HOST": "unix:///run/fake.sock",
            "YGG_VARS_PY": str(self.tmp / "vars.py"),
            "POSTGRES_UPGRADE_DIR": str(self.work),
            "POSTGRES_START_WAIT": "3",
            "FAKE_LOG": str(self.log),
            "FAKE_STDIN": str(self.stdin),
            "FAKE_PASSWORD": PASSWORD,
            "FAKE_RUNNING": "api0001 db0001",
        }

    def run_script(self, *args, **env):
        return subprocess.run(
            ["bash", str(SCRIPT), *args], env={**self.env, **env}, capture_output=True, text=True, timeout=60
        )

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def restored(self):
        return self.stdin.read_text() if self.stdin.exists() else ""

    def assert_in_order(self, calls, *patterns):
        position = 0
        for pattern in patterns:
            for index in range(position, len(calls)):
                if re.search(pattern, calls[index]):
                    position = index + 1
                    break
            else:
                self.fail(f"no call matching {pattern!r} after call {position}:\n" + "\n".join(calls))


class UpgradeTests(PostgresUpgradeTestCase):
    def test_given_an_environment_on_18_when_upgraded_then_its_data_moves_to_19_and_it_stays_stopped(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls()
        self.assert_in_order(
            calls,
            r"^vars get heimdall-api@production DB_SUPERUSER_PASSWORD --reveal$",
            r"^docker ps .*label=com\.docker\.compose\.project=heimdall-api-production",
            r"^docker stop api0001 db0001$",
            r"^docker run --detach --name ygg-postgres-upgrade-heimdall-api-production-18 .*"
            r"heimdall-api-production_db:/var/lib/postgresql postgres:18\.6@sha256:",
            r"^docker run --rm --network container:ygg-postgres-upgrade-heimdall-api-production-18 --env PGPASSWORD "
            r"postgres:19\.0@sha256:\S+ pg_dumpall --roles-only",
            r"--format=custom .*app_db$",
            r"^docker rm --force --volumes ygg-postgres-upgrade-heimdall-api-production-18$",
            r"^docker run --detach --name ygg-postgres-upgrade-heimdall-api-production-19 --env POSTGRES_PASSWORD "
            r"--env PGDATA=/upgrade/19/docker --volume heimdall-api-production_db:/upgrade postgres:19\.0@sha256:",
            r"^docker exec --interactive ygg-postgres-upgrade-heimdall-api-production-19 psql",
            r"^docker exec --interactive ygg-postgres-upgrade-heimdall-api-production-19 pg_restore .*--create",
            r"^docker exec ygg-postgres-upgrade-heimdall-api-production-19 pg_dump .*app_db$",
            r"^docker exec ygg-postgres-upgrade-heimdall-api-production-19 sh -c .*/upgrade/19/upgraded-from-18$",
            r"^docker rm --force --volumes ygg-postgres-upgrade-heimdall-api-production-19$",
        )
        self.assertFalse([call for call in calls if call.startswith("docker start")], "the old stack was restarted")
        self.assertIn("ygg deploy production heimdall-api", result.stdout)

    def test_given_a_deployed_version_when_upgraded_then_it_says_to_deploy_that_version_from_its_commit(self):
        # Arrange: ygg deploy builds whatever the checkout holds, which nothing keeps at the deployed version
        images = "postgres:18.6@sha256:abc heimdall-api:production-8.2.0-c206b18"

        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_IMAGES=images)

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        checkout = f"{self.tmp}/yggdrasil-apps/heimdall-api"
        self.assertIn(f"git -C {checkout} fetch origin && git -C {checkout} checkout c206b18", result.stdout)
        self.assertIn(f"ygg deploy production heimdall-api {checkout} 8.2.0-c206b18", result.stdout)

    def test_given_an_apps_directory_when_upgraded_then_the_commands_name_its_checkout(self):
        # Act
        result = self.run_script(
            "upgrade", "fortuna-api", "homologation",
            FAKE_IMAGES="fortuna-api:homologation-4.3.0-88cfb3c", YGG_APPS_DIR="/srv/apps",
        )

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("git -C /srv/apps/fortuna-api fetch origin && git -C /srv/apps/fortuna-api checkout 88cfb3c",
                      result.stdout)
        self.assertIn("ygg deploy homologation fortuna-api /srv/apps/fortuna-api 4.3.0-88cfb3c", result.stdout)

    def test_given_no_deployed_version_when_upgraded_then_it_warns_that_the_checkout_decides(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_IMAGES="postgres:18.6@sha256:abc")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ygg deploy production heimdall-api", result.stdout)
        self.assertIn("builds what", result.stdout)
        self.assertNotIn("checkout ", result.stdout.replace("the checkout", ""))

    def test_given_an_upgrade_when_run_then_the_password_is_never_an_argument_nor_printed_nor_left_behind(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(PASSWORD, "\n".join(call for call in self.calls() if call.startswith("docker")))
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        leftovers = [path for path in self.work.rglob("*") if path.is_file() and PASSWORD in path.read_text()]
        self.assertEqual(leftovers, [])

    def test_given_an_upgrade_when_the_roles_are_restored_then_the_superuser_is_left_to_the_new_image(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        restored = self.restored()
        self.assertIn("CREATE ROLE app_owner;", restored)
        self.assertNotIn("ROLE postgres", restored)

    def test_given_an_upgrade_when_run_then_its_dumps_are_the_users_alone(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        (directory,) = self.work.iterdir()
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertTrue((directory / "app_db.dump").read_text().startswith("custom dump of"))

    def test_given_a_database_that_differs_after_the_restore_when_upgraded_then_it_fails_and_the_stack_comes_back(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_DIFFERENT="app_db")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("app_db", result.stderr)
        calls = self.calls()
        self.assertFalse([call for call in calls if "upgraded-from-18" in call], "marked as upgraded")
        self.assert_in_order(calls, r"^docker rm --force --volumes ygg-postgres-upgrade-heimdall-api-production-19$",
                             r"^docker start api0001 db0001$")
        self.assertIn("--retry", result.stderr)

    def test_given_a_temporary_server_that_exits_when_upgraded_then_its_log_is_shown_and_the_stack_comes_back(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_CONTAINER_RUNNING="false",
                                 FAKE_NOT_READY="1")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fake log of ygg-postgres-upgrade-heimdall-api-production-18", result.stderr)
        calls = self.calls()
        self.assertEqual(len([call for call in calls if "pg_isready" in call]), 1)
        self.assert_in_order(calls, r"^docker start api0001 db0001$")

    def test_given_a_dump_that_fails_when_upgraded_then_nothing_is_restored_and_the_stack_comes_back(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_FAIL="--format=custom")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        calls = self.calls()
        self.assertFalse([call for call in calls if "production-19" in call], "19 was started")
        self.assert_in_order(calls, r"^docker rm --force --volumes ygg-postgres-upgrade-heimdall-api-production-18$",
                             r"^docker start api0001 db0001$")

    def test_given_an_environment_already_on_19_when_upgraded_again_then_nothing_is_touched(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_VOLUME_STATE="upgraded")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("already", result.stdout)
        self.assertFalse([call for call in self.calls() if re.match(r"^docker (stop|run --detach)", call)])

    def test_given_an_earlier_attempt_left_19_data_when_upgraded_then_it_refuses_without_retry(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_VOLUME_STATE="partial")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--retry", result.stderr)
        self.assertFalse([call for call in self.calls() if call.startswith("docker stop")])

    def test_given_an_earlier_attempt_left_19_data_when_retried_then_it_is_removed_before_starting_over(self):
        # Act
        result = self.run_script("upgrade", "--retry", "heimdall-api", "production", FAKE_VOLUME_STATE="partial")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_in_order(self.calls(), r"^docker run --rm .*rm -rf /var/lib/postgresql/19$",
                             r"^docker stop api0001 db0001$", r"production-19 sh -c .*upgraded-from-18")

    def test_given_a_postgres_database_with_tables_of_its_own_when_upgraded_then_it_refuses_before_19(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_POSTGRES_TABLES="2")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("postgres", result.stderr)
        self.assertFalse([call for call in self.calls() if "production-19" in call])

    def test_given_no_password_in_the_store_when_upgraded_then_nothing_is_stopped(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_NO_PASSWORD="1")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DB_SUPERUSER_PASSWORD", result.stderr)
        self.assertFalse([call for call in self.calls() if call.startswith("docker stop")])

    def test_given_no_volume_when_upgraded_then_it_says_so(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_NO_VOLUME="1")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("heimdall-api-production_db", result.stderr)

    def test_given_an_empty_volume_when_upgraded_then_there_is_nothing_to_move(self):
        # Act
        result = self.run_script("upgrade", "heimdall-api", "production", FAKE_VOLUME_STATE="none")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no PostgreSQL 18 data", result.stderr)

    def test_given_bad_arguments_when_run_then_it_prints_the_usage(self):
        for args in ((), ("upgrade",), ("upgrade", "heimdall-api"), ("upgrade", "../x", "production"), ("other", "a", "b")):
            with self.subTest(args=args):
                # Act
                result = self.run_script(*args)

                # Assert
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("usage", result.stderr)
                self.assertEqual(self.calls(), [])


class RemoveOldTests(PostgresUpgradeTestCase):
    def test_given_an_upgraded_environment_when_the_old_data_is_removed_then_only_18_goes(self):
        # Act
        result = self.run_script("remove-old", "heimdall-api", "production", FAKE_VOLUME_STATE="upgraded")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        removals = [call for call in self.calls() if "rm -rf" in call]
        self.assertEqual(len(removals), 1)
        self.assertRegex(removals[0], r"heimdall-api-production_db:/var/lib/postgresql .*rm -rf /var/lib/postgresql/18$")

    def test_given_an_environment_not_upgraded_when_the_old_data_is_removed_then_it_refuses(self):
        for state in ("ready", "partial", "none"):
            with self.subTest(state=state):
                # Act
                result = self.run_script("remove-old", "heimdall-api", "production", FAKE_VOLUME_STATE=state)

                # Assert
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse([call for call in self.calls() if "rm -rf" in call])


class StackTests(unittest.TestCase):
    """The stacks that run a database: the image the script upgrades to, and the guard that keeps a new major
    version from initialising an empty database next to an old one's data."""

    def db_service(self, stack):
        return yaml.load((STACKS / stack).read_text(), Loader=ComposeLoader)["services"]["db"]

    def script_constant(self, name):
        return re.search(rf"^{name}=(\S+)$", SCRIPT.read_text(), re.MULTILINE).group(1)

    def test_given_the_database_stacks_when_read_then_they_run_the_image_the_script_upgrades_to(self):
        for stack in DATABASE_STACKS:
            with self.subTest(stack=stack):
                # Act
                image = self.db_service(stack)["image"]

                # Assert
                self.assertEqual(image, self.script_constant("TO_IMAGE"))

    def test_given_the_database_stacks_when_read_then_they_all_carry_the_same_guard(self):
        # Act
        guards = {stack: (self.db_service(stack)["entrypoint"], self.db_service(stack)["command"]) for stack in DATABASE_STACKS}

        # Assert
        self.assertEqual(len(set(map(repr, guards.values()))), 1, guards)

    def run_guard(self, *majors, current="19", upgraded=False):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        for major in majors:
            (root / major / "docker").mkdir(parents=True)
            (root / major / "docker" / "PG_VERSION").write_text(major + "\n")
        if upgraded:
            (root / current / "upgraded-from-18").write_text("")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        write_executable(bin_dir / "docker-entrypoint.sh", 'echo "started: $*"\n')
        entrypoint = self.db_service(DATABASE_STACKS[0])["entrypoint"]
        command = self.db_service(DATABASE_STACKS[0])["command"]
        # Compose turns $$ into $; the volume's mount point is the temporary directory here.
        script = entrypoint[2].replace("$$", "$").replace("/var/lib/postgresql", str(root))
        return subprocess.run(
            [entrypoint[0], entrypoint[1], script, *entrypoint[3:], *command],
            env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "PGDATA": f"{root}/{current}/docker"},
            capture_output=True, text=True, timeout=30,
        )

    def test_given_an_empty_volume_when_the_database_starts_then_it_initialises(self):
        # Act
        result = self.run_guard()

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("started: postgres", result.stdout)

    def test_given_the_current_versions_data_alone_when_the_database_starts_then_it_starts(self):
        # Act
        result = self.run_guard("19")

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("started: postgres", result.stdout)

    def test_given_an_upgrade_that_finished_when_the_database_starts_then_it_starts_next_to_the_old_data(self):
        # Act
        result = self.run_guard("18", "19", upgraded=True)

        # Assert
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("started: postgres", result.stdout)

    def test_given_only_an_older_versions_data_when_the_database_starts_then_it_refuses_and_names_the_script(self):
        # Act
        result = self.run_guard("18")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("started", result.stdout)
        self.assertIn("postgres-upgrade.sh", result.stderr)

    def test_given_an_upgrade_that_did_not_finish_when_the_database_starts_then_it_refuses(self):
        # Act
        result = self.run_guard("18", "19")

        # Assert
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("started", result.stdout)
        self.assertIn("--retry", result.stderr)


if __name__ == "__main__":
    unittest.main()
