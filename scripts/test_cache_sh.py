"""scripts/cache.sh: `ygg cache` as the ci user, with a fake docker and the agent's agent.env."""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import package_cache as pc  # noqa: E402

SCRIPT = pathlib.Path(__file__).resolve().parent / "cache.sh"


@unittest.skipUnless(shutil.which("bash") and os.name == "posix", "needs bash on a POSIX system")
class CacheScriptTests(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="cache-sh-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.cache = self.root / "work" / "toolchains"
        self.cache.mkdir(parents=True)
        self.secrets = self.root / "secrets"
        self.secrets.mkdir()
        self.agent_env(f"YGG_TOOLCHAIN_CACHE={self.cache}\n")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self.calls = self.root / "docker-calls"
        (bin_dir / "docker").write_text(f'#!/bin/sh\nprintf "%s|%s\\n" "$DOCKER_HOST" "$*" >>"{self.calls}"\n')
        (bin_dir / "docker").chmod(0o755)
        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        YGG_SECRETS_DIR=str(self.secrets), XDG_RUNTIME_DIR="/run/user/1001")
        self.env.pop("DOCKER_HOST", None)

    def agent_env(self, text):
        (self.secrets / "agent.env").write_text(text)

    def cache_sh(self, *arguments):
        return subprocess.run(["bash", str(SCRIPT), *arguments], capture_output=True, text=True, env=self.env,
                              timeout=60)

    def docker_calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def test_given_caches_when_listed_then_each_repository_and_the_engine_s_disk_use_are_shown(self):
        pc.snapshot(str(self.cache), "mosaic-ui")
        result = self.cache_sh("ls")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"\n  mosaic-ui +0 MB +0\.0 days old +used 0\.0 days ago\n")
        self.assertEqual(self.docker_calls(), ["unix:///run/user/1001/docker.sock|system df"])

    def test_given_a_repository_when_cleared_then_only_its_package_cache_is_and_the_engine_is_left_alone(self):
        pc.snapshot(str(self.cache), "mosaic-ui")
        pc.snapshot(str(self.cache), "orpheus")
        result = self.cache_sh("clear", "mosaic-ui")
        self.assertEqual((result.returncode, result.stdout), (0, "mosaic-ui: cleared\n"), result.stderr)
        self.assertIsNone(pc.current(pc.scope_dir(str(self.cache), "mosaic-ui")))
        self.assertIsNotNone(pc.current(pc.scope_dir(str(self.cache), "orpheus")))
        self.assertEqual(self.docker_calls(), [])

    def test_given_all_and_docker_when_cleared_then_every_cache_and_the_build_cache_are(self):
        pc.snapshot(str(self.cache), "mosaic-ui")
        pc.snapshot(str(self.cache), "orpheus")
        result = self.cache_sh("clear", "--all", "--docker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mosaic-ui: cleared\norpheus: cleared\n", result.stdout)
        self.assertEqual(self.docker_calls(), ["unix:///run/user/1001/docker.sock|builder prune --all --force"])

    def test_given_no_toolchain_cache_when_cleared_then_only_the_engine_has_anything_to_do(self):
        self.agent_env("OTHER=1\n")
        result = self.cache_sh("clear", "mosaic-ui", "--docker")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No toolchain cache", result.stdout)
        self.assertEqual(len(self.docker_calls()), 1)

    def test_given_a_bad_request_when_run_then_nothing_is_cleared(self):
        pc.snapshot(str(self.cache), "mosaic-ui")
        for arguments in (("clear",), ("clear", "a", "b"), ("clear", "a", "--all"), ("clear", "--force"),
                          ("ls", "x"), ("prune",), ()):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.cache_sh(*arguments).returncode, 2)
        result = self.cache_sh("clear", "../etc")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a repository name", result.stderr)
        self.assertIsNotNone(pc.current(pc.scope_dir(str(self.cache), "mosaic-ui")))
        self.assertEqual(self.docker_calls(), [])

    def test_given_no_agent_env_when_run_then_it_says_to_run_it_as_ci(self):
        (self.secrets / "agent.env").unlink()
        result = self.cache_sh("ls")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run this as the ci user", result.stderr)


if __name__ == "__main__":
    unittest.main()
