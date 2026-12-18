"""Tests for scripts/deploy.sh, against a fake `docker` on PATH.   python3 -m unittest discover -s scripts

The fake records every call and answers from files in its state directory, so these run anywhere
bash and git do, without a Docker engine. They use heimdall-ui from the repository's own
catalog.yaml: in local (ports mode, always on) and in development (proxy mode, on demand).
"""

import base64
import gzip
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "scripts" / "deploy.sh"
RECORD = ROOT / "scripts" / "compose_record.py"
STACK = "heimdall-ui"
ENVIRONMENT = "local"
ON_DEMAND = "development"

FAKE_DOCKER = textwrap.dedent(r"""
    #!/usr/bin/env bash
    # A stand-in for the docker CLI: logs each call, answers from $FAKE_DOCKER_DIR.
    set -euo pipefail
    state=$FAKE_DOCKER_DIR
    printf '%s IMAGE_TAG=%s\n' "$*" "${IMAGE_TAG:-}" >>"$state/calls"

    if [[ "$1" == compose ]]; then
      shift
      files=() project_dir=""
      while (($#)); do
        case $1 in
          --project-name | --env-file) shift 2 ;;
          --project-directory) project_dir=$2; shift 2 ;;
          -f) files+=("$2"); shift 2 ;;
          *) break ;;
        esac
      done
      case "$1 ${2:-}" in
        "config --services")
          # A Compose file a test wrote may name its services in a comment; else the test's list.
          listed=$(sed -n 's/^# fake-services: //p' "${files[0]}")
          if [[ -n "$listed" ]]; then tr ' ' '\n' <<<"$listed"; else cat "$state/services"; fi
          ;;
        build*)
          # The build context is $APP_DIR in every stack file: record what is in it at build time.
          (cd "$APP_DIR" && find . -type f -not -path './.git/*' | sort) >"$state/build.files"
          # What Compose would substitute into a stack's build.args.
          printf '%s
%s
' "${GIT_COMMIT-unset}" "${YGG_ENVIRONMENT-unset}" >"$state/build.env"
          ;;
        "config --images")
          while read -r repository; do echo "$repository:$IMAGE_TAG"; done <"$state/repositories"
          cat "$state/other_images" 2>/dev/null || true
          ;;
        up*)
          count=$(($(cat "$state/ups" 2>/dev/null || echo 0) + 1))
          echo "$count" >"$state/ups"
          # The labels file deploy.sh generates is always the last -f.
          cp "${files[-1]}" "$state/up$count.labels"
          # Every other -f, as it was at the time, and the project directory.
          rm -rf "$state/up$count.files" && mkdir "$state/up$count.files"
          for ((i = 0; i < ${#files[@]} - 1; i++)); do cp "${files[i]}" "$state/up$count.files/$i"; done
          echo "$project_dir" >"$state/up$count.project_dir"
          echo "$IMAGE_TAG" >"$state/up$count.tag"
          # What Compose would substitute into the stack files.
          printf '%s\n%s\n%s\n' "${YGG_PUBLIC_HOST-unset}" "${YGG_PUBLIC_PATH-unset}" "${YGG_APEX_HOST-unset}" >"$state/up$count.public"
          if command -v flock >/dev/null; then
            status=0
            flock --nonblock --conflict-exit-code 75 "$YGG_SECRETS_DIR/locks/$PROJECT_UNDER_TEST.lock" true || status=$?
            echo "$status" >"$state/up$count.lock"
          fi
          exit "$(sed -n "${count}p" "$state/up_results" 2>/dev/null | grep . || echo 0)"
          ;;
      esac
      exit 0
    fi

    case "$1" in
      ps)
        # $state/ps: "<id> <image> [<state>]", newest first; the state defaults to running. Without
        # --all, only running containers, as docker ps does.
        format=${*: -1}
        all=""
        [[ " $* " == *" --all "* || " $* " == *" -a "* ]] && all=1
        while read -r id image container_state; do
          [[ -n "$all" || "${container_state:-running}" == running ]] || continue
          case $format in
            *.ID*.Image*) echo "$id $image" ;;
            *.Image*) echo "$image" ;;
            *.ID*) echo "$id" ;;
          esac
        done <"$state/ps"
        ;;
      inspect)
        label=$(sed -n 's/.*"yggdrasil\.\([a-z_]*\)".*/\1/p' <<<"$3")
        sed -n "s/^$label=//p" "$state/labels.$4" 2>/dev/null || true
        ;;
      image)
        # $state/images: "<created><TAB><repository>:<tag>". image ls <repository> answers with
        # "<created><TAB><tag>", the format deploy.sh asks for.
        if [[ "$2" == ls ]]; then
          while IFS=$'\t' read -r created image; do
            [[ "${image%%:*}" == "$3" ]] && printf '%s\t%s\n' "$created" "${image#*:}"
          done < <(cat "$state/images" 2>/dev/null)
        fi
        ;;
      network) ;;
      *) echo "fake docker: unexpected call: $*" >&2; exit 64 ;;
    esac
""").lstrip()


@unittest.skipUnless(shutil.which("bash") and shutil.which("git") and os.name == "posix",
                     "needs bash and git on a POSIX system")
class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = pathlib.Path(tempfile.mkdtemp(prefix="deploy-test-"))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)

        self.state = self.temp / "state"
        self.state.mkdir()
        bin_dir = self.temp / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)

        secrets = self.temp / "secrets"
        for environment in (ENVIRONMENT, ON_DEMAND):
            (secrets / environment).mkdir(parents=True)
            (secrets / environment / f"{STACK}.env").write_text("HEIMDALL_API_BASE_URL=http://localhost:8080\n")
        self.env_file = secrets / ENVIRONMENT / f"{STACK}.env"

        self.app = self.temp / "app"
        self.app.mkdir()
        git = ["git", "-C", str(self.app), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git[:3] + ["init", "--quiet"], check=True)
        subprocess.run(git + ["commit", "--quiet", "--allow-empty", "-m", "app"], check=True)
        self.full_commit = subprocess.run(git[:3] + ["rev-parse", "HEAD"], check=True,
                                          capture_output=True, text=True).stdout.strip()
        self.commit = self.full_commit[:7]

        self.env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                        FAKE_DOCKER_DIR=str(self.state), YGG_SECRETS_DIR=str(secrets))
        self.env.pop("YGG_DOMAIN", None)
        self.given("services", "ui")
        self.given("repositories", STACK)
        self.given("ps", "")

    def given(self, name, text):
        (self.state / name).write_text(text + ("\n" if text else ""))

    def read(self, name):
        path = self.state / name
        return path.read_text() if path.exists() else ""

    def deploy(self, version=None, environment=ENVIRONMENT, stack=STACK, **env):
        version = version or f"2.0.0-{self.commit}"
        return subprocess.run(["bash", str(DEPLOY), environment, stack, str(self.app), version],
                              env=dict(self.env, PROJECT_UNDER_TEST=f"{stack}-{environment}", **env), capture_output=True, text=True)

    def compose_calls(self, command):
        return [line for line in self.read("calls").splitlines()
                if line.startswith("compose ") and f" {command}" in line.split(" IMAGE_TAG=")[0]]

    def test_given_a_healthy_release_when_deployed_then_labelled_and_not_rolled_back(self):
        self.given("ps", "c1 heimdall-ui:local-1.0.0-aaaaaaa")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("ups").strip(), "1")
        self.assertEqual(self.read("up1.tag").strip(), f"local-2.0.0-{self.commit}")
        labels = self.read("up1.labels")
        self.assertIn('yggdrasil.environment: "local"', labels)
        self.assertIn('yggdrasil.version: "2.0.0"', labels)
        self.assertIn(f'yggdrasil.commit: "{self.commit}"', labels)

    def test_given_an_environment_when_deployed_then_the_project_is_named_after_the_stack_and_the_environment(self):
        result = self.deploy(environment=ON_DEMAND, DEPLOY_START="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        compose = [line for line in self.read("calls").splitlines() if line.startswith("compose ")]
        self.assertTrue(compose)
        for line in compose:
            self.assertIn(f"--project-name {STACK}-{ON_DEMAND} ", line)
        self.assertIn(f"-f {ROOT}/stacks/{STACK}.proxy.yml", compose[0])
        self.assertEqual(self.read("up1.tag").strip(), f"development-2.0.0-{self.commit}")
        ps = [line for line in self.read("calls").splitlines() if line.startswith("ps ")]
        self.assertTrue(all(f"label=com.docker.compose.project={STACK}-{ON_DEMAND}" in line for line in ps), ps)

    def test_given_an_unhealthy_release_when_deployed_then_it_rolls_back_to_the_previous_image_and_labels(self):
        self.given("ps", "c1 heimdall-ui:local-1.0.0-aaaaaaa")
        self.given("labels.c1", "version=1.0.0\ncommit=aaaaaaa\ndeployed_at=2026-01-01T00:00:00Z")
        self.given("up_results", "1\n0")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertIn("rolling back to local-1.0.0-aaaaaaa", result.stderr)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa")
        labels = self.read("up2.labels")
        self.assertIn('yggdrasil.version: "1.0.0"', labels)
        self.assertIn('yggdrasil.commit: "aaaaaaa"', labels)
        self.assertIn('yggdrasil.deployed_at: "2026-01-01T00:00:00Z"', labels)

    # The Compose files a deployment was made with (scripts/compose_record.py), recorded on its containers so a
    # rollback runs the previous image with them, not with the failed version's.

    def record(self, base, files):
        """A yggdrasil.compose label of `files` ({name: text}, in -f order) resolved against `base`."""
        directory = self.temp / f"record-{len(list(self.temp.glob('record-*')))}"
        directory.mkdir()
        paths = []
        for name, text in files.items():
            (directory / name).write_text(text)
            paths.append(str(directory / name))
        result = subprocess.run([sys.executable, str(RECORD), "pack", base, *paths], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def recorded_label(self, number):
        return re.findall(r'^      yggdrasil\.compose: "([^"]*)"$', self.read(f"up{number}.labels"), re.M)

    def unpacked(self, value):
        document = json.loads(gzip.decompress(base64.b64decode(value)))
        return document["base"], [entry["text"] for entry in document["files"]]

    def up_files(self, number):
        directory = self.state / f"up{number}.files"
        return [(directory / name).read_text() for name in sorted(os.listdir(directory), key=int)]

    def test_given_a_deploy_when_labelled_then_its_compose_files_are_recorded_as_written(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        values = self.recorded_label(1)
        self.assertEqual(len(values), 1, self.read("up1.labels"))
        base, texts = self.unpacked(values[0])
        # heimdall-ui's service definition is yggdrasil's stacks/heimdall-ui.yml, then local's ports overlay:
        # the files themselves, placeholders and all, never the values they resolve to.
        self.assertEqual(base, "stacks")
        self.assertEqual(texts, [(ROOT / "stacks" / f"{STACK}.yml").read_text(),
                                 (ROOT / "stacks" / f"{STACK}.ports.yml").read_text()])
        self.assertEqual(texts, self.up_files(1))
        self.assertIn("${HEIMDALL_API_BASE_URL:?", texts[0])
        self.assertNotIn("http://localhost:8080", values[0] + "".join(texts))

    def given_a_failed_release_after(self, record):
        self.given("ps", "c1 heimdall-ui:local-1.0.0-aaaaaaa")
        labels = "version=1.0.0\ncommit=aaaaaaa\ndeployed_at=2026-01-01T00:00:00Z"
        self.given("labels.c1", labels + (f"\ncompose={record}" if record is not None else ""))
        self.given("up_results", "1\n0")

    def test_given_a_recorded_deployment_when_the_release_fails_then_it_rolls_back_with_its_own_compose_files(self):
        old = {"heimdall-ui.yml": "# fake-services: ui\nservices:\n  ui:\n    image: heimdall-ui:${IMAGE_TAG}\n"
                                  "    environment:\n      PADDLE: ${HEIMDALL_PADDLE_ENVIRONMENT}\n",
               "heimdall-ui.ports.yml": "services:\n  ui:\n    ports: [\"127.0.0.1:8081:8080\"]\n"}
        record = self.record("stacks", old)
        self.given_a_failed_release_after(record)
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa", result.stderr)
        self.assertEqual(self.up_files(2), list(old.values()))
        # stacks: the files' relative paths resolve under this run's yggdrasil stacks/, as at the first deploy.
        self.assertEqual(self.read("up2.project_dir").strip(), str(ROOT / "stacks"))
        self.assertIn("rolling back with the Compose files local-1.0.0-aaaaaaa was deployed with", result.stderr)
        # The rollback's labels keep the record, so the next failed release comes back to these files too.
        self.assertEqual(self.recorded_label(2), [record])
        self.assertIn('yggdrasil.version: "1.0.0"', self.read("up2.labels"))
        # The new release itself ran with this checkout's files, without a project directory of its own.
        self.assertEqual(self.read("up1.project_dir").strip(), "")

    def test_given_a_record_of_an_application_compose_file_when_rolling_back_then_it_resolves_under_the_checkout(self):
        text = "# fake-services: ui\nservices:\n  ui:\n    build: .\n"
        self.given_a_failed_release_after(self.record("app", {"docker-compose.yml": text}))
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.project_dir").strip(), str(self.app), result.stderr)
        self.assertEqual(self.up_files(2), [text])

    def test_given_a_service_only_the_failed_release_had_when_rolling_back_then_it_is_removed(self):
        # The failed release added a worker; the deployment it replaced had none. The rollback's labels name only
        # the old services, and --remove-orphans takes the worker away rather than leaving it crash-looping.
        self.given("services", "ui\nworker")
        self.given_a_failed_release_after(self.record("stacks", {"heimdall-ui.yml": "# fake-services: ui\nservices:\n  ui: {}\n"}))
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertIn("  worker:", self.read("up1.labels"))
        self.assertIn("  ui:", self.read("up2.labels"), result.stderr)
        self.assertNotIn("worker", self.read("up2.labels"))
        ups = self.compose_calls("up")
        self.assertEqual(len(ups), 2)
        self.assertIn("--remove-orphans", ups[1])

    def test_given_a_deployment_from_before_records_when_the_release_fails_then_it_rolls_back_as_before(self):
        self.given_a_failed_release_after(None)
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa", result.stderr)
        self.assertIn("local-1.0.0-aaaaaaa recorded no Compose files (deployed before deploy.sh kept them); "
                      "rolling back with this deploy's files", result.stderr)
        self.assertEqual(self.up_files(2), self.up_files(1))
        self.assertEqual(self.read("up2.project_dir").strip(), "")
        self.assertNotIn("--remove-orphans", self.compose_calls("up")[1])
        self.assertEqual(self.recorded_label(2), [])

    def test_given_a_record_that_does_not_decode_when_the_release_fails_then_it_rolls_back_as_before(self):
        self.given_a_failed_release_after("bm90IGd6aXA=")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa", result.stderr)
        self.assertIn("could not read the Compose files local-1.0.0-aaaaaaa was deployed with", result.stderr)
        self.assertIn("rolling back with this deploy's files", result.stderr)
        self.assertEqual(self.up_files(2), self.up_files(1))
        self.assertNotIn("--remove-orphans", self.compose_calls("up")[1])

    def test_given_compose_files_too_big_for_a_label_when_deployed_then_it_deploys_without_a_record(self):
        copy = self.temp / "copy"
        (copy / "scripts").mkdir(parents=True)
        (copy / "stacks").mkdir()
        for name in ("deploy.sh", "catalog.py", "compose_record.py"):
            shutil.copy(ROOT / "scripts" / name, copy / "scripts" / name)
        shutil.copy(ROOT / "catalog.yaml", copy / "catalog.yaml")
        for stack_file in (ROOT / "stacks").glob(f"{STACK}*.yml"):
            shutil.copy(stack_file, copy / "stacks" / stack_file.name)
        # Comments that do not compress: the record would be over 64 KiB.
        with open(copy / "stacks" / f"{STACK}.yml", "a") as handle:
            handle.write("".join(f"# {os.urandom(48).hex()}\n" for _ in range(2000)))
        result = subprocess.run(["bash", str(copy / "scripts" / "deploy.sh"), ENVIRONMENT, STACK, str(self.app),
                                 f"2.0.0-{self.commit}"],
                                env=dict(self.env, PROJECT_UNDER_TEST=f"{STACK}-{ENVIRONMENT}"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("not recording the Compose files", result.stderr)
        self.assertEqual(self.recorded_label(1), [])
        self.assertEqual(self.read("ups").strip(), "1")

    def test_given_a_previous_deployment_when_deployed_then_the_log_says_running_or_stopped(self):
        for state, word in (("running", "running"), ("exited", "stopped")):
            self.given("ps", f"c1 heimdall-ui:local-1.0.0-aaaaaaa {state}")
            result = self.deploy()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"(previous: heimdall-ui:local-1.0.0-aaaaaaa, {word})", result.stdout + result.stderr)

    def test_given_a_stack_that_also_runs_a_database_when_rolling_back_then_the_application_image_is_the_target(self):
        # docker ps lists the newest container first, and here that is the database's: its tag ("16")
        # is not a version of the application.
        self.given("services", "db\nui")
        self.given("other_images", "postgres:16")
        self.given("ps", "d1 postgres:16\nc1 heimdall-ui:local-1.0.0-aaaaaaa")
        self.given("labels.c1", "version=1.0.0\ncommit=aaaaaaa\ndeployed_at=2026-01-01T00:00:00Z")
        self.given("up_results", "1\n0")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa", result.stderr)
        self.assertIn('yggdrasil.version: "1.0.0"', self.read("up2.labels"))

    def test_given_only_other_images_running_when_the_release_fails_then_there_is_nothing_to_roll_back_to(self):
        self.given("other_images", "postgres:16")
        self.given("ps", "d1 postgres:16")
        self.given("up_results", "1")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("ups").strip(), "1", result.stderr)

    def test_given_a_stopped_previous_deployment_when_the_release_fails_then_it_still_rolls_back_to_it(self):
        self.given("ps", "c1 heimdall-ui:local-1.0.0-aaaaaaa exited")
        self.given("labels.c1", "version=1.0.0\ncommit=aaaaaaa\ndeployed_at=2026-01-01T00:00:00Z")
        self.given("up_results", "1\n0")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "local-1.0.0-aaaaaaa", result.stderr)

    def test_given_an_image_without_this_environments_tag_when_the_release_fails_then_it_is_not_a_rollback_target(self):
        # A container left from before tags carried the environment (or by a deploy by hand to
        # another tag scheme): not this environment's image, so nothing to come back to.
        self.given("ps", "c1 heimdall-ui:1.0.0-aaaaaaa")
        self.given("up_results", "1")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("ups").strip(), "1", result.stderr)

    def test_given_a_first_deploy_that_fails_when_deployed_then_there_is_no_rollback(self):
        self.given("up_results", "1")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("ups").strip(), "1")
        self.assertNotIn("rolling back", result.stderr)

    # On demand: development has onDemand: true in the catalog, local has not.

    def test_given_an_on_demand_environment_that_was_stopped_when_deployed_then_it_is_stopped_again(self):
        self.given("ps", "c1 heimdall-ui:development-1.0.0-aaaaaaa exited")
        result = self.deploy(environment=ON_DEMAND)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("ups").strip(), "1")
        self.assertEqual(len(self.compose_calls("stop")), 1, self.read("calls"))
        self.assertIn("deploy: development is on demand and heimdall-ui was not running: stopped it again "
                      "(scripts/ygg.sh env start development to use it)", result.stdout)

    def test_given_an_on_demand_environment_first_deploy_when_deployed_then_it_is_stopped_after_becoming_healthy(self):
        result = self.deploy(environment=ON_DEMAND)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.read("calls")
        self.assertLess(calls.index(" up --detach"), calls.index(" stop "), calls)

    def test_given_an_on_demand_environment_that_was_running_when_deployed_then_it_keeps_running(self):
        self.given("ps", "c1 heimdall-ui:development-1.0.0-aaaaaaa")
        result = self.deploy(environment=ON_DEMAND)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.compose_calls("stop"), [])

    def test_given_deploy_start_when_an_on_demand_environment_was_stopped_then_it_is_left_running(self):
        self.given("ps", "c1 heimdall-ui:development-1.0.0-aaaaaaa exited")
        result = self.deploy(environment=ON_DEMAND, DEPLOY_START="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.compose_calls("stop"), [])

    def test_given_an_environment_that_is_not_on_demand_when_it_was_stopped_then_it_is_left_running(self):
        self.given("ps", "c1 heimdall-ui:local-1.0.0-aaaaaaa exited")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.compose_calls("stop"), [])

    def test_given_an_on_demand_environment_that_was_stopped_when_the_release_fails_then_it_rolls_back_and_stops(self):
        self.given("ps", "c1 heimdall-ui:development-1.0.0-aaaaaaa exited")
        self.given("labels.c1", "version=1.0.0\ncommit=aaaaaaa\ndeployed_at=2026-01-01T00:00:00Z")
        self.given("up_results", "1\n0")
        result = self.deploy(environment=ON_DEMAND)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.read("up2.tag").strip(), "development-1.0.0-aaaaaaa", result.stderr)
        self.assertEqual(len(self.compose_calls("stop")), 1, self.read("calls"))

    def test_given_an_on_demand_environment_first_deploy_that_fails_when_deployed_then_it_is_stopped(self):
        self.given("up_results", "1")
        result = self.deploy(environment=ON_DEMAND)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("rolling back", result.stderr)
        self.assertEqual(len(self.compose_calls("stop")), 1, self.read("calls"))

    def test_given_images_of_several_environments_when_pruning_then_only_this_environments_old_ones_go(self):
        self.given("images", "\n".join([
            "2026-01-05\theimdall-ui:local-5.0.0-eeeeeee",
            "2026-01-04\theimdall-ui:development-4.0.0-ddddddd",
            "2026-01-03\theimdall-ui:local-3.0.0-ccccccc",
            "2026-01-02\theimdall-ui:local-2.0.0-bbbbbbb",
            "2026-01-01\theimdall-ui:development-1.0.0-aaaaaaa",
            "2026-01-01\theimdall-ui:local-1.0.0-aaaaaaa",
        ]))
        result = self.deploy(DEPLOY_KEEP_IMAGES="2")
        self.assertEqual(result.returncode, 0, result.stderr)
        removed = [line.split(" IMAGE_TAG=")[0] for line in self.read("calls").splitlines() if line.startswith("image rm ")]
        self.assertEqual(removed, ["image rm heimdall-ui:local-2.0.0-bbbbbbb heimdall-ui:local-1.0.0-aaaaaaa"])

    @unittest.skipUnless(shutil.which("flock"), "needs flock (util-linux)")
    def test_given_a_deploy_when_it_runs_then_it_holds_the_project_lock(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        # 75: another process could not take the lock while compose up ran.
        self.assertEqual(self.read("up1.lock").strip(), "75")

    @unittest.skipUnless(shutil.which("flock"), "needs flock (util-linux)")
    def test_given_an_existing_lock_file_when_deployed_then_it_is_locked_without_being_written(self):
        lock = pathlib.Path(self.env["YGG_SECRETS_DIR"]) / "locks" / f"{STACK}-{ENVIRONMENT}.lock"
        lock.parent.mkdir()
        lock.touch(mode=0o444)
        os.utime(lock, (1_000_000_000, 1_000_000_000))
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("cannot", result.stderr)
        self.assertEqual(lock.stat().st_mtime, 1_000_000_000)
        self.assertEqual(self.read("up1.lock").strip(), "75")

    def use_store(self, values, stack=STACK):
        """Moves this test's env files into a variables store holding `values` for `stack` in every environment."""
        sys.path.insert(0, str(ROOT / "scripts"))
        import vars as v
        secrets = pathlib.Path(self.env["YGG_SECRETS_DIR"])
        v.init(secrets, confirm=lambda prompt: "saved")
        with v.Store.open(secrets) as store:
            for environment in (ENVIRONMENT, ON_DEMAND):
                for key, value in values.items():
                    store.set(f"app:{stack}@{environment}", key, value, None, "set")
                (secrets / environment / f"{STACK}.env").unlink()

    def test_given_a_store_when_deployed_then_compose_reads_the_rendered_file_and_it_is_removed(self):
        self.use_store({"HEIMDALL_API_BASE_URL": "https://heimdall.example.com"})
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        env_files = [line.split("--env-file ")[1].split(" ")[0] for line in self.read("calls").splitlines()
                     if "--env-file" in line]
        self.assertTrue(env_files)
        self.assertTrue(all(not pathlib.Path(p).exists() for p in env_files), env_files)
        self.assertNotIn("move to the variables store", result.stderr)

    def test_given_a_store_when_the_deploy_fails_then_the_rendered_file_is_removed_too(self):
        self.use_store({"HEIMDALL_API_BASE_URL": "https://heimdall.example.com"})
        self.given("up_results", "1")
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        env_files = {line.split("--env-file ")[1].split(" ")[0] for line in self.read("calls").splitlines()
                     if "--env-file" in line}
        self.assertTrue(env_files)
        self.assertTrue(all(not pathlib.Path(p).exists() for p in env_files), env_files)

    def test_given_a_store_without_variables_for_the_application_when_deployed_then_it_stops_before_docker(self):
        self.use_store({})
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{STACK} has no variables in {ENVIRONMENT}", result.stderr)
        self.assertIn(f"scripts/ygg.sh config {STACK} {ENVIRONMENT}", result.stderr)
        self.assertNotIn("compose", self.read("calls"))

    def given_a_site(self, stack="heimdall-docs"):
        # A static site: its stack reads only what deploy.sh sets (the image tag, the host and path, the commit).
        self.given("services", "web")
        self.given("repositories", stack)
        return stack

    def env_files_used(self):
        return {line.split("--env-file ")[1].split(" ")[0] for line in self.read("calls").splitlines()
                if "--env-file" in line}

    def test_given_a_store_without_variables_for_a_site_that_reads_none_when_deployed_then_it_deploys(self):
        # deploy.sh stops an application with no variables as never configured on this machine; a site whose stack
        # reads none of its own has nothing to configure, so it deploys with an empty set.
        site = self.given_a_site()
        self.use_store({})
        result = self.deploy(environment="production", stack=site)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("ups").strip(), "1")
        self.assertIn(f"{site} reads no variables of its own", result.stderr)
        self.assertTrue(self.env_files_used())
        self.assertTrue(all(not pathlib.Path(p).exists() for p in self.env_files_used()))

    def test_given_no_store_and_no_env_file_for_a_site_that_reads_none_when_deployed_then_it_deploys(self):
        site = self.given_a_site()
        result = self.deploy(environment="production", stack=site)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("ups").strip(), "1")
        self.assertIn(f"{site} reads no variables of its own", result.stderr)
        self.assertNotIn("move to the variables store", result.stderr)
        self.assertTrue(all(not pathlib.Path(p).exists() for p in self.env_files_used()))

    def test_given_a_store_without_variables_for_a_site_that_hands_them_to_its_container_when_deployed_then_it_stops(self):
        # github-readme-stats' stack hands the whole set to the container (env_file: ${APP_ENV_FILE}): its token
        # and whitelist. With none set it was never configured here, as before.
        site = self.given_a_site("github-readme-stats")
        self.use_store({})
        result = self.deploy(environment="production", stack=site)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"{site} has no variables in production", result.stderr)
        self.assertNotIn("compose", self.read("calls"))

    @unittest.skipIf(os.geteuid() == 0 or os.access("/run/yggdrasil", os.W_OK), "this user writes /run/yggdrasil")
    def test_given_a_runtime_directory_when_a_user_deploys_then_the_rendered_file_is_under_it(self):
        self.use_store({"HEIMDALL_API_BASE_URL": "https://heimdall.example.com"})
        runtime = self.temp / "runtime"
        runtime.mkdir(mode=0o700)
        result = self.deploy(XDG_RUNTIME_DIR=str(runtime))
        self.assertEqual(result.returncode, 0, result.stderr)
        env_files = {line.split("--env-file ")[1].split(" ")[0] for line in self.read("calls").splitlines()
                     if "--env-file" in line}
        self.assertTrue(env_files)
        self.assertTrue(all(p.startswith(f"{runtime}/yggdrasil/deploy.") for p in env_files), env_files)

    def test_given_a_store_with_a_broken_reference_when_deployed_then_it_stops_before_docker(self):
        self.use_store({"X": "${ref:heimdall-api:NOPE}"})
        result = self.deploy()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("heimdall-api:NOPE", result.stderr + result.stdout)
        self.assertNotIn("compose", self.read("calls"))

    def test_given_no_store_when_deployed_then_the_env_file_is_used_with_a_notice(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("move to the variables store", result.stderr)
        self.assertIn(f"--env-file {self.env_file}", self.read("calls"))

    def test_given_an_unreadable_env_file_when_deployed_then_it_stops_before_docker(self):
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        self.env_file.chmod(0)
        result = self.deploy()
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing or unreadable env file", result.stderr)
        self.assertEqual(self.read("calls"), "")

    def public_values(self, number=1):
        host, path, _ = self.read(f"up{number}.public").split(chr(10))[:3]
        return host, path

    def apex_value(self, number=1):
        return self.read(f"up{number}.public").split(chr(10))[2]

    def test_given_a_deploy_when_run_then_compose_gets_the_public_host_and_path(self):
        # heimdall-ui has the host "heimdall" and development the suffix "-dev"; the domain is the
        # platform's (the agent gets it as YGG_DOMAIN). The path is the application's `path`, which
        # the repository's catalog does not set for it: a copy of the repository with one does.
        result = self.deploy(environment=ON_DEMAND, DEPLOY_START="1", YGG_DOMAIN="example.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.public_values(), ("heimdall-dev.example.com", ""))

        copy = self.temp / "copy"
        (copy / "scripts").mkdir(parents=True)
        (copy / "stacks").mkdir()
        for name in ("deploy.sh", "catalog.py", "compose_record.py"):
            shutil.copy(ROOT / "scripts" / name, copy / "scripts" / name)
        for stack_file in (ROOT / "stacks").glob(f"{STACK}*.yml"):
            shutil.copy(stack_file, copy / "stacks" / stack_file.name)
        text = (ROOT / "catalog.yaml").read_text()
        anchor = "        host: heimdall" + chr(10)
        self.assertIn(anchor, text)
        (copy / "catalog.yaml").write_text(text.replace(
            anchor, anchor + "        domain: docs.example.org" + chr(10) + "        path: /docs" + chr(10), 1))
        self.state_reset()
        result = subprocess.run(["bash", str(copy / "scripts" / "deploy.sh"), ON_DEMAND, STACK, str(self.app),
                                 f"2.0.0-{self.commit}"],
                                env=dict(self.env, PROJECT_UNDER_TEST=f"{STACK}-{ON_DEMAND}", DEPLOY_START="1",
                                         YGG_DOMAIN="example.com"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.public_values(), ("heimdall-dev.docs.example.org", "/docs"))

    def test_given_an_apex_site_when_deployed_then_compose_gets_the_name_its_bare_domain_redirect_answers_on(self):
        # The environments of one host share its bare domain: one without a hostSuffix claims it, the others a
        # name of their own (apex-dev.<domain>), so the apex stack renders in each. heimdall-ui is no apex site,
        # so it gets none; a copy of the catalog that makes it one does.
        result = self.deploy(environment=ON_DEMAND, DEPLOY_START="1", YGG_DOMAIN="example.com")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.apex_value(), "")

        copy = self.temp / "copy"
        (copy / "scripts").mkdir(parents=True)
        (copy / "stacks").mkdir()
        for name in ("deploy.sh", "catalog.py", "compose_record.py"):
            shutil.copy(ROOT / "scripts" / name, copy / "scripts" / name)
        for stack_file in (ROOT / "stacks").glob(f"{STACK}*.yml"):
            shutil.copy(stack_file, copy / "stacks" / stack_file.name)
        text = (ROOT / "catalog.yaml").read_text()
        anchor = "        host: heimdall" + chr(10)
        (copy / "catalog.yaml").write_text(text.replace(anchor, anchor + "        apex: true" + chr(10), 1))
        self.state_reset()
        result = subprocess.run(["bash", str(copy / "scripts" / "deploy.sh"), ON_DEMAND, STACK, str(self.app),
                                 f"2.0.0-{self.commit}"],
                                env=dict(self.env, PROJECT_UNDER_TEST=f"{STACK}-{ON_DEMAND}", DEPLOY_START="1",
                                         YGG_DOMAIN="example.com"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.apex_value(), "apex-dev.example.com")

    def state_reset(self):
        for name in ("calls", "ups", "up1.public", "up1.tag", "up1.labels", "up1.lock", "build.env"):
            (self.state / name).unlink(missing_ok=True)

    def test_given_no_default_domain_and_no_application_domain_when_deployed_then_the_public_host_is_empty(self):
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.public_values(), ("", ""))

    def test_given_a_deploy_when_built_then_git_commit_and_environment_are_build_args(self):
        # Vercel gave a site its commit and environment (VERCEL_GIT_COMMIT_SHA, VERCEL_ENV); the stacks now
        # pass GIT_COMMIT and YGG_ENVIRONMENT in build.args, so both must be in the environment Compose
        # reads when it builds. The commit is the whole SHA of the checkout being deployed (the short one is
        # only the version's suffix and the label), the environment the one being deployed to.
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("build.env").splitlines(), [self.full_commit, ENVIRONMENT])
        self.assertEqual(len(self.full_commit), 40)

        self.state_reset()
        result = self.deploy(environment=ON_DEMAND, DEPLOY_START="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("build.env").splitlines(), [self.full_commit, ON_DEMAND])

    def test_given_a_checkout_that_is_not_a_git_repository_when_deployed_then_git_commit_is_empty_and_it_still_builds(self):
        # A hand deploy of a plain directory has no commit to give: the build arg is empty, not an error.
        plain = self.temp / "plain"
        plain.mkdir()
        result = subprocess.run(["bash", str(DEPLOY), ENVIRONMENT, STACK, str(plain), "2.0.0"],
                                env=dict(self.env, PROJECT_UNDER_TEST=f"{STACK}-{ENVIRONMENT}",
                                         GIT_COMMIT="inherited-from-the-caller"),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        # An empty value, and not whatever the caller's environment had: the deploy states the commit itself.
        self.assertEqual(self.read("build.env").splitlines(), ["", ENVIRONMENT])

    def test_given_deploy_inputs_when_deploying_then_they_are_in_the_build_context(self):
        inputs = self.temp / "inputs"
        (inputs / "dist" / "site").mkdir(parents=True)
        (inputs / "dist" / "site" / "index.html").write_text("<html>")
        (inputs / "coverage.zip").write_text("zip")
        (self.app / "dist").mkdir()
        (self.app / "dist" / "keep.txt").write_text("repo file")
        result = self.deploy(DEPLOY_INPUTS_DIR=str(inputs))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("build.files").split(),
                         ["./coverage.zip", "./dist/keep.txt", "./dist/site/index.html"])
        self.assertEqual((self.app / "dist" / "site" / "index.html").read_text(), "<html>")
        self.assertEqual(self.read("ups").strip(), "1")

    def test_given_no_deploy_inputs_when_deploying_then_the_build_context_is_the_checkout_alone(self):
        (self.app / "Dockerfile").write_text("FROM scratch")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.read("build.files").split(), ["./Dockerfile"])

    def test_given_an_input_that_would_overwrite_a_repository_file_when_deploying_then_it_stops_before_building(self):
        inputs = self.temp / "inputs"
        (inputs / "docs").mkdir(parents=True)
        (inputs / "docs" / "new.txt").write_text("new")
        (inputs / "Dockerfile").write_text("FROM evil")
        (self.app / "Dockerfile").write_text("FROM scratch")
        result = self.deploy(DEPLOY_INPUTS_DIR=str(inputs))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Dockerfile", result.stderr)
        self.assertIn("would overwrite", result.stderr)
        self.assertEqual((self.app / "Dockerfile").read_text(), "FROM scratch")
        # Nothing was copied, and nothing was built or started.
        self.assertFalse((self.app / "docs").exists())
        self.assertEqual(self.compose_calls("build"), [])
        self.assertEqual(self.compose_calls("up"), [])

    def test_given_an_input_directory_that_is_a_repository_file_when_deploying_then_it_stops(self):
        inputs = self.temp / "inputs"
        (inputs / "dist").mkdir(parents=True)
        (inputs / "dist" / "a.txt").write_text("a")
        (self.app / "dist").write_text("a file")
        result = self.deploy(DEPLOY_INPUTS_DIR=str(inputs))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dist", result.stderr)
        self.assertEqual(self.compose_calls("build"), [])

    def test_given_deploy_inputs_that_are_not_a_directory_when_deploying_then_it_stops(self):
        result = self.deploy(DEPLOY_INPUTS_DIR=str(self.temp / "missing"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DEPLOY_INPUTS_DIR", result.stderr)
        self.assertEqual(self.compose_calls("build"), [])


if __name__ == "__main__":
    unittest.main()
