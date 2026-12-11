"""Tests for `ygg` (scripts/ygg.py): dispatch to the host scripts, help, version, completion,
self-install and the numbered menu, against fake docker and scratch stores.

    python3 -m unittest discover -s scripts
"""

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

import test_ygg

SCRIPTS = pathlib.Path(__file__).resolve().parent
YGG = SCRIPTS / "ygg.py"


def ygg(*arguments, env=None, input=None):
    return subprocess.run([sys.executable, str(YGG), *arguments], capture_output=True, text=True,
                          env=env, input=input, stdin=None if input is not None else subprocess.DEVNULL)


class DispatchTests(unittest.TestCase):
    """The harness of test_ygg (fake docker, a scratch secrets directory), through ygg.py. Its setUp
    and helpers are borrowed, not inherited, so test_ygg's own tests don't run twice."""

    setUp = test_ygg.EnvironmentCommandTests.setUp
    platform_env = test_ygg.EnvironmentCommandTests.platform_env
    containers = test_ygg.EnvironmentCommandTests.containers

    def run_ygg(self, *arguments, input=None):
        return ygg(*arguments, env=self.env, input=input)

    def test_given_env_status_when_run_through_ygg_then_host_sh_answers(self):
        result = self.run_ygg("env", "status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("development", result.stdout)

    def test_given_a_bad_env_usage_when_run_through_ygg_then_host_sh_says_how_and_exits_1(self):
        result = self.run_ygg("env", "start", "development", "production")
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage:", result.stderr)

    def test_given_env_help_when_run_then_the_env_parser_explains_it(self):
        result = self.run_ygg("env", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: ygg env", result.stdout)

    def test_given_env_help_after_an_environment_when_run_then_it_is_that_action_s_help(self):
        result = self.run_ygg("env", "stop", "production", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: ygg env stop", result.stdout)

    def test_given_catalog_environments_when_run_through_ygg_then_it_is_catalog_py_output(self):
        expected = subprocess.run([sys.executable, str(SCRIPTS / "catalog.py"), "environments"],
                                  capture_output=True, text=True).stdout
        self.assertEqual(self.run_ygg("catalog", "environments").stdout, expected)

    def test_given_catalog_get_when_run_through_ygg_then_the_words_reach_catalog_py_in_order(self):
        result = self.run_ygg("catalog", "get", "heimdall-api", "development", "onDemand")
        self.assertEqual((result.returncode, result.stdout), (0, "true\n"), result.stderr)

    def test_given_catalog_public_host_when_run_through_ygg_then_the_three_words_reach_catalog_py_in_order(self):
        expected = subprocess.run([sys.executable, str(SCRIPTS / "catalog.py"), "public-host", "heimdall-api",
                                   "development", "example.com"], capture_output=True, text=True)
        result = self.run_ygg("catalog", "public-host", "heimdall-api", "development", "example.com")
        self.assertEqual((result.returncode, result.stdout), (expected.returncode, expected.stdout), result.stderr)

    def test_given_catalog_repository_names_when_run_through_ygg_then_it_is_catalog_py_output(self):
        expected = subprocess.run([sys.executable, str(SCRIPTS / "catalog.py"), "repository-names"],
                                  capture_output=True, text=True)
        result = self.run_ygg("catalog", "repository-names")
        self.assertEqual(expected.returncode, 0, expected.stderr)
        self.assertEqual((result.returncode, result.stdout), (expected.returncode, expected.stdout), result.stderr)

    def test_given_catalog_public_path_when_run_through_ygg_then_it_is_catalog_py_output(self):
        expected = subprocess.run([sys.executable, str(SCRIPTS / "catalog.py"), "public-path", "heimdall-api"],
                                  capture_output=True, text=True)
        result = self.run_ygg("catalog", "public-path", "heimdall-api")
        self.assertEqual((result.returncode, result.stdout), (expected.returncode, expected.stdout), result.stderr)

    def test_given_an_unknown_command_when_run_then_it_is_a_usage_error(self):
        result = self.run_ygg("nonsense")
        self.assertEqual(result.returncode, 2)
        self.assertIn("ygg", result.stderr)

    def test_given_deploy_without_arguments_when_run_then_it_is_a_usage_error(self):
        self.assertEqual(self.run_ygg("deploy").returncode, 2)

    def test_given_deploy_from_a_missing_checkout_when_run_then_host_sh_refuses_it(self):
        result = self.run_ygg("deploy", "development", "heimdall-api", str(self.temp / "nowhere"), "1.0.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no such directory", result.stderr)

    def test_given_vars_alone_when_run_then_its_help_names_ygg_vars(self):
        result = self.run_ygg("vars")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: ygg vars", result.stdout)

    def test_given_ygg_sh_when_run_with_the_same_arguments_then_it_is_the_same_program(self):
        result = subprocess.run(["bash", str(SCRIPTS / "ygg.sh"), "catalog", "owner"], capture_output=True,
                                text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, ygg("catalog", "owner", env=self.env).stdout)

    def test_given_the_launcher_through_a_symlink_when_run_then_it_runs_its_checkout(self):
        link = self.temp / "ygg"
        link.symlink_to(SCRIPTS / "ygg")
        result = subprocess.run([str(link), "catalog", "owner"], capture_output=True, text=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)


class HostShTests(unittest.TestCase):
    def test_given_an_unknown_operation_when_passed_to_host_sh_then_host_sh_points_to_ygg(self):
        result = subprocess.run(["bash", str(SCRIPTS / "host.sh"), "menu"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("ygg help", result.stderr)

    def git_server_step(self, forge_type):
        """What `ygg add` says to do on the git server for a new repository, for a catalog whose
        forge.type is `forge_type`: host.sh's git_server_step, with catalog.py answering for it."""
        text = (SCRIPTS / "host.sh").read_text(encoding="utf-8")
        function = re.search(r"^git_server_step\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL).group(0)
        script = textwrap.dedent(f"""
            say() {{ printf '%s\\n' "$*"; }}
            catalog() {{
              case "$*" in
                "forge type") echo {forge_type} ;;
                "forge jenkins-user") echo jenkins-bot ;;
                *) return 1 ;;
              esac
            }}
            {{function}}
            git_server_step shop-api
        """).replace("{function}", function)
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "needs bash on a POSIX system")
    def test_given_a_github_catalog_when_a_repository_is_added_then_the_github_app_is_the_step(self):
        out = self.git_server_step("github")
        self.assertIn("Install the GitHub App on shop-api", out)
        self.assertIn("python3 scripts/rules.py shop-api", out)

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "needs bash on a POSIX system")
    def test_given_a_forgejo_catalog_when_a_repository_is_added_then_the_collaborators_are_the_step(self):
        out = self.git_server_step("forgejo")
        self.assertNotIn("GitHub App", out)
        self.assertIn("jenkins-bot", out)
        self.assertIn("forge.developers", out)
        self.assertIn("write access to shop-api", out)
        self.assertIn("python3 scripts/rules.py shop-api", out)


class Exec(Exception):
    """Stands for the process image replaced by os.execvpe: carries the argv that would have run."""


class MachineCommandTests(unittest.TestCase):
    """`ygg check|install --role`, `ygg agent` and `ygg backup`: what each hands to host.sh."""

    def handed_over(self, *arguments):
        from unittest import mock
        from yggcli import main
        with mock.patch.object(main, "_exec", side_effect=lambda argv, env=None: (_ for _ in ()).throw(Exec(argv))):
            with self.assertRaises(Exec) as caught:
                main.run(list(arguments))
        return caught.exception.args[0]

    def host_sh(self, *arguments):
        return ["bash", str(SCRIPTS / "host.sh"), *arguments]

    def test_given_install_with_a_role_when_parsed_then_host_sh_gets_install_and_the_role(self):
        self.assertEqual(self.handed_over("install", "--role", "dev"), self.host_sh("install", "--role", "dev"))
        self.assertEqual(self.handed_over("check", "--role", "apps"), self.host_sh("check", "--role", "apps"))

    def test_given_check_without_a_role_when_parsed_then_host_sh_gets_check_alone(self):
        self.assertEqual(self.handed_over("check"), self.host_sh("check"))
        self.assertEqual(self.handed_over("install"), self.host_sh("install"))

    def test_given_an_unknown_role_when_parsed_then_it_is_refused(self):
        result = ygg("install", "--role", "laptop")
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid choice", result.stderr)

    def test_given_agent_up_for_ci_when_parsed_then_host_sh_gets_agent_up_ci(self):
        self.assertEqual(self.handed_over("agent", "up", "--user", "ci"), self.host_sh("agent", "up", "ci"))
        self.assertEqual(self.handed_over("agent", "logs", "--user", "release"),
                         self.host_sh("agent", "logs", "release"))

    def test_given_an_agent_for_another_user_or_none_when_parsed_then_it_is_a_usage_error(self):
        for arguments in (("agent", "up", "--user", "ygg"), ("agent", "up"), ("agent", "--user", "ci")):
            self.assertEqual(ygg(*arguments).returncode, 2, arguments)

    def test_given_cache_commands_when_parsed_then_host_sh_gets_them(self):
        self.assertEqual(self.handed_over("cache", "ls"), self.host_sh("cache", "ls"))
        self.assertEqual(self.handed_over("cache", "clear", "mosaic-ui"), self.host_sh("cache", "clear", "mosaic-ui"))
        self.assertEqual(self.handed_over("cache", "clear", "--all", "--docker"),
                         self.host_sh("cache", "clear", "--all", "--docker"))
        self.assertEqual(self.handed_over("cache", "clear", "--docker"), self.host_sh("cache", "clear", "--docker"))

    def test_given_cache_clear_of_nothing_or_of_a_repository_and_all_when_parsed_then_it_is_a_usage_error(self):
        for arguments in (("cache", "clear"), ("cache", "clear", "mosaic-ui", "--all"), ("cache",),
                          ("cache", "prune")):
            self.assertEqual(ygg(*arguments).returncode, 2, arguments)

    def test_given_backup_run_when_parsed_then_host_sh_gets_backup_run(self):
        self.assertEqual(self.handed_over("backup", "run"), self.host_sh("backup", "run"))
        self.assertEqual(self.handed_over("backup", "list"), self.host_sh("backup", "list"))

    def test_given_backup_with_another_action_when_parsed_then_it_is_a_usage_error(self):
        self.assertEqual(ygg("backup", "restore").returncode, 2)

    def test_given_platform_update_plugins_when_parsed_then_platform_sh_gets_it_with_its_options(self):
        platform_sh = ["bash", str(SCRIPTS / "platform.sh")]
        self.assertEqual(self.handed_over("platform", "update-plugins"), platform_sh + ["update-plugins"])
        self.assertEqual(self.handed_over("platform", "update-plugins", "--now", "--last-good"),
                         platform_sh + ["update-plugins", "--last-good", "--now"])

    def test_given_now_on_another_platform_action_when_parsed_then_it_is_a_usage_error(self):
        self.assertEqual(ygg("platform", "up", "--now").returncode, 2)

    def test_given_the_ygg_sh_fallback_without_python_when_it_hands_the_arguments_to_host_sh_then_check_and_install_keep_their_role(self):
        text = (SCRIPTS / "ygg.sh").read_text()
        self.assertIn('exec bash "$here/host.sh" "$@"', text)


@unittest.skipUnless(shutil.which("bash") and os.name == "posix", "needs bash on a POSIX system")
class MachineOperationTests(unittest.TestCase):
    """host.sh's agent and backup operations, with a fake sudo and getent."""

    def setUp(self):
        self.temp = pathlib.Path(tempfile.mkdtemp(prefix="ygg-machine-"))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        self.calls = self.temp / "calls"
        for name, body in (("sudo", f'printf "%s\\n" "$*" >>"{self.calls}"'),
                           ("getent", 'echo "$2:x:1001:1001::/home/$2:/usr/sbin/nologin"')):
            (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
            (bin_dir / name).chmod(0o755)
        self.home = self.temp / "home"
        self.home.mkdir()
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", HOME=str(self.home),
                        YGG_SECRETS_DIR=str(self.temp / "secrets"))

    def host_sh(self, *arguments):
        return subprocess.run(["bash", str(SCRIPTS / "host.sh"), *arguments], capture_output=True, text=True,
                              env=self.env, stdin=subprocess.DEVNULL)

    def test_given_agent_up_for_ci_when_host_sh_runs_it_then_the_checkouts_agent_sh_runs_as_ci(self):
        result = self.host_sh("agent", "up", "ci")
        self.assertEqual(result.returncode, 0, result.stderr)
        line = self.calls.read_text().strip()
        self.assertTrue(line.startswith("-u ci env XDG_RUNTIME_DIR=/run/user/1001 "), line)
        self.assertTrue(line.endswith(f" {SCRIPTS.parent}/scripts/agent.sh up"), line)

    def test_given_an_agent_command_or_user_it_does_not_know_when_passed_to_host_sh_then_host_sh_refuses_it(self):
        for arguments in (("agent", "restart", "ci"), ("agent", "up", "ygg"), ("agent", "up")):
            result = self.host_sh(*arguments)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertIn("usage:", result.stderr, arguments)
        self.assertFalse(self.calls.exists())

    def test_given_cache_clear_when_host_sh_runs_it_then_the_checkouts_cache_sh_runs_as_ci(self):
        result = self.host_sh("cache", "clear", "mosaic-ui", "--docker")
        self.assertEqual(result.returncode, 0, result.stderr)
        line = self.calls.read_text().strip()
        self.assertTrue(line.startswith("-u ci env XDG_RUNTIME_DIR=/run/user/1001 "), line)
        self.assertTrue(line.endswith(f" {SCRIPTS.parent}/scripts/cache.sh clear mosaic-ui --docker"), line)

    def test_given_a_cache_action_it_does_not_know_when_passed_to_host_sh_then_host_sh_refuses_it(self):
        for arguments in (("cache", "prune"), ("cache",)):
            result = self.host_sh(*arguments)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertIn("usage:", result.stderr, arguments)
        self.assertFalse(self.calls.exists())

    def test_given_backup_list_when_host_sh_runs_it_then_backup_sh_answers_as_the_caller(self):
        result = self.host_sh("backup", "list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.calls.exists())

    def test_given_an_unknown_backup_command_when_host_sh_runs_it_then_backup_sh_refuses_it(self):
        result = self.host_sh("backup", "restore")
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage: backup.sh", result.stderr)


class VersionTests(unittest.TestCase):
    def test_given_version_when_run_then_it_names_version_commit_and_checkout(self):
        for arguments in (("--version",), ("version",)):
            result = ygg(*arguments)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stdout, r"^yggdrasil \S+ \(\S+\) at /\S+\n$")

    def test_given_no_git_checkout_when_the_version_is_read_then_it_comes_from_the_changelog(self):
        from yggcli import context
        directory = pathlib.Path(tempfile.mkdtemp(prefix="ygg-version-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n## [9.8.7] - 2030-01-01\n")
        self.assertEqual(context.read_version(directory), ("9.8.7", "unknown"))


class HelpCommandTests(unittest.TestCase):
    def test_given_help_when_run_then_the_overview_groups_the_commands(self):
        for arguments in (("help",), ("--help",), ("-h",)):
            result = ygg(*arguments)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Variables and secrets", result.stdout)
            self.assertIn("vars get", result.stdout)

    def test_given_help_of_a_command_when_run_then_it_is_that_command_s_help(self):
        result = ygg("help", "vars", "get")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: ygg vars get", result.stdout)
        self.assertIn("--reveal", result.stdout)


class NumberedMenuTests(unittest.TestCase):
    """`ygg` without a terminal: the menu as numbered lines, answers read line by line."""

    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        from yggcli import context
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="ygg-menu-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        v = context.vars_module()
        v.init(self.dir, confirm=lambda prompt: "saved")
        with v.Store.open(self.dir) as store:
            store.set("platform", "ENVIRONMENTS", "development,homologation,production", None, "set")
            store.set("platform", "DOMAIN", "example.com", None, "set")
            store.set("app:heimdall-api@production", "HEIMDALL_MASTER_USER_PASSWORD", "s3cr3t-value", None, "set")
        self.env = dict(os.environ, YGG_SECRETS_DIR=str(self.dir), USER="tester")
        self.env.pop("YGG_ENVIRONMENT", None)

    def menu(self, *lines):
        return ygg(env=self.env, input="".join(line + "\n" for line in lines))

    def test_given_a_secret_in_the_numbered_menu_when_show_value_is_asked_then_it_is_shown_once_and_only_then(self):
        result = self.menu("Applications", "heimdall-api", "production", "HEIMDALL_MASTER_USER_PASSWORD",
                           "Show value", "", "q")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("s3cr3t-value"), 1)
        self.assertIn("yggdrasil › Applications › heimdall-api › production", result.stdout)

    def test_given_a_secret_in_the_numbered_menu_when_it_is_changed_then_the_new_value_is_stored_and_never_reaches_the_output(self):
        result = self.menu("Applications", "heimdall-api", "production", "HEIMDALL_MASTER_USER_PASSWORD",
                           "Change value", "n3w-value", "1", "q")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("$ ygg vars set heimdall-api@production HEIMDALL_MASTER_USER_PASSWORD=-", result.stdout)
        self.assertNotIn("n3w-value", result.stdout)
        got = ygg("vars", "get", "heimdall-api@production", "HEIMDALL_MASTER_USER_PASSWORD", "--reveal", env=self.env)
        self.assertEqual(got.stdout, "n3w-value\n")

    def test_given_a_command_form_in_the_numbered_menu_when_run_then_it_runs_its_command_line(self):
        result = self.menu("Variables and secrets", "vars get", "scope", "platform", "key", "DOMAIN", "▶ Run", "", "q")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("$ ygg vars get platform DOMAIN", result.stdout)
        self.assertIn("example.com", result.stdout)

    def test_given_the_numbered_menu_when_input_ends_then_it_leaves_the_menu(self):
        self.assertEqual(self.menu("Catalog").returncode, 0)


class PromptFallbackTests(unittest.TestCase):
    def test_given_no_terminal_when_prompt_runs_then_it_refuses_with_2(self):
        result = ygg("prompt", "choose", "Which?", "a", "b")
        self.assertEqual(result.returncode, 2)
        self.assertIn("terminal", result.stderr)

    def test_given_any_failure_when_the_inline_prompt_starts_then_prompt_exits_2_for_the_numbered_prompt(self):
        import contextlib
        import io
        from unittest import mock
        from yggcli import prompt, ui
        err = io.StringIO()
        with mock.patch.object(prompt, "in_a_terminal", return_value=True), \
                mock.patch.object(ui.InlineUI, "__enter__", side_effect=OSError(6, "No such device or address")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(prompt.main(["choose", "Which?", "a", "b"]), 2)
        self.assertEqual(len(err.getvalue().splitlines()), 1)


class InterruptTests(unittest.TestCase):
    def test_given_no_running_command_when_ctrl_c_is_pressed_then_ygg_exits_130_without_a_traceback(self):
        import contextlib
        import io
        from unittest import mock
        from yggcli import main
        with mock.patch.object(main, "run", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main.main([]), 130)


class MissingPackagesTests(unittest.TestCase):
    """Without PyYAML, what needs the catalog says what to install instead of a traceback."""

    def test_given_no_pyyaml_when_the_menu_or_the_help_runs_then_they_say_how_to_install_it(self):
        hidden = pathlib.Path(tempfile.mkdtemp(prefix="ygg-hidden-"))
        self.addCleanup(shutil.rmtree, hidden, ignore_errors=True)
        (hidden / "yaml").mkdir()
        (hidden / "yaml" / "__init__.py").write_text("raise ImportError('hidden by the test')\n")
        env = dict(os.environ, PYTHONPATH=str(hidden))
        for arguments in ((), ("help",), ("--help",), ("help", "vars", "get")):
            result = ygg(*arguments, env=env)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertNotIn("Traceback", result.stderr, arguments)
            self.assertIn("PyYAML is missing", result.stderr, arguments)
            self.assertIn("ygg.sh install", result.stderr, arguments)


class CompletionTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SCRIPTS))
        from yggcli import complete, context
        self.complete = complete
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="ygg-complete-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        v = context.vars_module()
        v.init(self.dir, confirm=lambda prompt: "saved")
        with v.Store.open(self.dir) as store:
            store.set("platform", "DOMAIN", "example.com", None, "set")
            store.set("app:heimdall-api@production", "HEIMDALL_X", "1", None, "set")
        self.ctx = context.Context(environ={"YGG_SECRETS_DIR": str(self.dir)})

    def words(self, line):
        return self.complete.complete(line, self.ctx)

    def test_given_a_partial_command_line_when_completed_then_the_commands_and_subcommands_are_offered(self):
        self.assertIn("vars", self.words("ygg "))
        self.assertEqual(self.words("ygg va"), ["vars"])
        self.assertEqual(self.words("ygg vars g"), ["get"])
        self.assertEqual(self.words("ygg completion "), ["bash"])

    def test_given_a_partial_scope_when_completed_then_it_is_completed_after_the_last_word_break(self):
        self.assertEqual(self.words("ygg vars get heimdall-api@pr"), ["production"])
        self.assertIn("production", self.words("ygg vars get heimdall-api@"))

    def test_given_a_scope_typed_before_when_a_key_is_completed_then_the_keys_of_that_scope_are_offered(self):
        self.assertEqual(self.words("ygg vars get heimdall-api@production "), ["HEIMDALL_X"])
        self.assertEqual(self.words("ygg vars set platform DOM"), ["DOMAIN="])

    def test_given_a_partial_option_or_value_when_completed_then_the_options_and_typed_values_are_offered(self):
        self.assertEqual(self.words("ygg vars get platform DOMAIN --re"), ["--reveal"])
        self.assertEqual(self.words("ygg vars history --limit "), [])
        self.assertIn("traefik", self.words("ygg platform logs "))

    def test_given_completion_bash_when_run_then_the_script_is_valid_bash_and_registers_ygg(self):
        result = ygg("completion", "bash")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("complete -o default -F _ygg ygg", result.stdout)
        self.assertEqual(subprocess.run(["bash", "-n"], input=result.stdout, text=True).returncode, 0)

    def test_given_the_complete_entry_point_when_called_then_it_prints_one_word_per_line(self):
        self.assertEqual(ygg("__complete", "ygg vars g").stdout, "get\n")


class SelfInstallTests(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="ygg-install-"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        (self.dir / "bin").mkdir()
        self.env = dict(os.environ, YGG_BIN_DIR=str(self.dir / "bin"), YGG_COMPLETION_DIR=str(self.dir / "completion"))

    def test_given_self_install_when_run_twice_then_it_links_and_writes_then_says_it_is_done(self):
        first = ygg("self-install", env=self.env)
        self.assertEqual(first.returncode, 0, first.stderr)
        link = self.dir / "bin" / "ygg"
        self.assertEqual(link.resolve(), (SCRIPTS / "ygg").resolve())
        self.assertIn("complete -o default -F _ygg ygg", (self.dir / "completion" / "ygg").read_text())
        second = ygg("self-install", env=self.env)
        self.assertIn("already runs", second.stdout)
        self.assertIn("up to date", second.stdout)

    def test_given_a_file_in_the_way_when_self_install_runs_then_it_is_not_replaced_and_the_install_fails(self):
        (self.dir / "bin" / "ygg").write_text("#!/bin/sh\n")
        result = ygg("self-install", env=self.env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a link", result.stderr)

    def test_given_no_sudo_when_self_install_runs_then_it_says_so_and_fails(self):
        import contextlib
        import io
        from unittest import mock
        from yggcli import context, install
        missing = FileNotFoundError(2, "No such file or directory", "sudo")
        err = io.StringIO()
        with mock.patch.object(install.subprocess, "run", side_effect=missing), contextlib.redirect_stderr(err):
            status = install.self_install(context.Context(), environ=self.env)
        self.assertEqual(status, 1)
        self.assertIn("sudo", err.getvalue())


if __name__ == "__main__":
    unittest.main()
