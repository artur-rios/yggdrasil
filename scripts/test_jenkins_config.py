"""Static tests of the Jenkins controller's configuration (platform/jenkins/controller, jenkins/).

    python3 -m unittest discover -s scripts -p test_jenkins_config.py

They read the files and never start Jenkins: that is the live suite's job (Task 10 of plan 3, gated by
YGG_JENKINS_TESTS=1). What matters here is the one security decision of the pipeline: Jenkins never
reads a repository's own Jenkinsfile (a branch pushed by someone who is not the owner would run
arbitrary pipeline code with every credential in reach), so every job runs the one script kept in
Jenkins, which calls the pinned library; and that both git servers get the credentials, library
retriever and job sources they need.
"""

import pathlib
import re
import unittest

try:
    import yaml
except ImportError:  # CI installs it; these tests need it.
    yaml = None

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTROLLER = ROOT / "platform" / "jenkins" / "controller"


def read(path):
    return pathlib.Path(path).read_text(encoding="utf-8")


def casc(name="casc.yaml"):
    return yaml.safe_load(read(CONTROLLER / name))


def job_dsl():
    return casc()["jobs"][0]["script"]


def credentials(name):
    """The credentials a casc file defines, as {id: (type, fields)}."""
    found = {}
    for domain in casc(name).get("credentials", {}).get("system", {}).get("domainCredentials", []):
        for entry in domain["credentials"]:
            (kind, fields), = entry.items()
            found[fields["id"]] = (kind, fields)
    return found


def libraries(name):
    return casc(name).get("unclassified", {}).get("globalLibraries", {}).get("libraries", [])


def jenkins_service():
    return yaml.safe_load(read(ROOT / "platform" / "compose.yml"))["services"]["jenkins"]


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsPluginsTests(unittest.TestCase):
    def test_given_the_plugins_when_read_then_gitea_and_the_defaults_factory_are_there(self):
        plugins = read(CONTROLLER / "plugins.txt").split()
        for plugin in ("gitea", "pipeline-multibranch-defaults", "config-file-provider", "http_request", "junit",
                       "github-branch-source", "basic-branch-build-strategies"):
            self.assertIn(plugin, plugins)

    def test_given_the_plugins_when_read_then_the_dark_theme_is_there(self):
        # Installed in the Jenkins UI it lived in the volume only, where no image could update it or its dependency
        # (theme-manager). Listed here, the image carries both and update-plugins keeps them current.
        self.assertIn("dark-theme", read(CONTROLLER / "plugins.txt").split())

    def test_given_the_compose_service_when_read_then_an_image_upgrades_plugins_updated_in_the_ui(self):
        # The image's entrypoint copies its plugins into Jenkins' volume at every start, but skips for good a plugin
        # updated in the Jenkins UI since ("has been manually upgraded"), so update-plugins could never reach it
        # again. With this it upgrades them too once it has a newer version.
        self.assertEqual(jenkins_service()["environment"].get("PLUGINS_FORCE_UPGRADE"), "true")

    def test_given_the_compose_service_when_read_then_an_image_upgrades_plugins_installed_in_the_ui(self):
        # A plugin installed in the UI has no .version_from_image marker, and the entrypoint leaves such a plugin alone,
        # silently, even once the image carries a newer version of it (dark-theme and theme-manager did).
        self.assertEqual(jenkins_service()["environment"].get("TRY_UPGRADE_IF_NO_MARKER"), "true")


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsJobTests(unittest.TestCase):
    def test_given_the_job_dsl_when_read_then_every_job_uses_the_jenkinsfile_kept_in_jenkins(self):
        script = job_dsl()
        self.assertIn("pipelineBranchDefaultsProjectFactory", script)
        self.assertIn("scriptId('yggdrasil-default')", script)
        # The script runs in the sandbox: it only loads the library (trusted, a global library), and
        # unsandboxed it would wait for a script approval (scripts/test_jenkins_live.py found every build
        # failing with "script not yet approved for use").
        self.assertIn("useSandbox(true)", script)
        self.assertNotIn("useSandbox(false)", script)
        # The factory that reads the repository's Jenkinsfile must be nowhere, not even in a branch.
        self.assertNotIn("workflowBranchProjectFactory", script)
        self.assertNotIn("scriptPath", script)

    def test_given_the_job_dsl_when_read_then_a_gone_branch_or_pull_request_is_removed_a_week_after_its_last_build(self):
        # By age, not by count: keeping the 20 newest gone heads kept 20 closed pull requests per job for ever.
        script = job_dsl()
        self.assertRegex(script, r"orphanedItemStrategy \{\s*discardOldItems \{ daysToKeep\(7\) \}\s*\}")
        self.assertNotIn("numToKeep(", script)

    def test_given_the_job_dsl_when_read_then_forks_are_not_discovered(self):
        script = job_dsl()
        self.assertNotRegex(script, r"(?i)fork\w*(discovery|trust)")
        # Pull requests are the origin ones only (a branch of the repository itself), on both servers.
        self.assertIn("giteaPullRequestDiscovery", script)
        self.assertIn("gitHubPullRequestDiscovery", script)

    def test_given_the_job_dsl_when_read_then_there_is_a_job_for_applications_and_for_repositories(self):
        script = job_dsl()
        self.assertIn("catalog.repositories", script)
        self.assertIn("catalog.systems", script)
        self.assertIn("multibranchPipelineJob", script)
        # A name two entries share would make the second silently replace the first.
        self.assertIn("more than one job named", script)

    def test_given_the_job_dsl_when_read_then_a_job_is_shown_under_its_own_name(self):
        # Entries can share a repository (orpheus and orpheus-docs): the job's own name tells them apart.
        # With no display name, a multibranch job shows the one its source reports, the repository's.
        self.assertRegex(job_dsl(), r"multibranchPipelineJob\(entry\.name\) \{\s*(//[^\n]*\s*)*displayName\(entry\.name\)")

    def test_given_the_job_dsl_when_read_then_the_source_follows_the_forge_type_with_github_as_the_default(self):
        script = job_dsl()
        self.assertIn("catalog.forge", script)
        self.assertRegex(script, r"forgeType\s*=\s*.*\?:\s*'github'")
        self.assertIn("giteaSCMSource", script)
        self.assertIn("giteaBranchDiscovery", script)
        self.assertIn("gitHubBranchDiscovery", script)
        self.assertIn("credentialsId('forge-read')", script)
        self.assertIn("credentialsId('github-app')", script)

    def test_given_the_job_dsl_when_read_then_tags_are_discovered_and_built_for_owner_tag_entries_only(self):
        script = job_dsl()
        self.assertIn("giteaTagDiscovery", script)
        self.assertIn("gitHubTagDiscovery", script)
        self.assertIn("buildTags", script)
        self.assertIn("owner-tag", script)
        # Both the discovery and the build strategy are inside a condition on the entry's release.
        self.assertGreater(script.count("ownerTag"), 3)

    def test_given_the_job_dsl_when_read_then_old_tags_are_not_rebuilt_by_the_first_scan(self):
        # Without an age limit a new job (cutover, rebuilt controller) would rebuild and re-release
        # every tag the repository ever had.
        script = job_dsl()
        self.assertRegex(script, r"buildTags\s*\{\s*atLeastDays\('0'\)\s*atMostDays\('1'\)\s*\}")
        self.assertNotIn("atMostDays('-1')", script)

    def test_given_the_job_dsl_when_read_then_the_heads_include_the_branching_model(self):
        script = job_dsl()
        self.assertRegex(script, r"\['develop', 'main', 'PR-\*', 'release/\*'\]")
        self.assertIn("headRegexFilter", script)

    def test_given_a_basic_repository_when_the_job_dsl_is_read_then_master_is_among_its_heads(self):
        # A fork's default branch, which the pipeline checks like main under the basic rules: its job must
        # discover it (reveal.js, a repositories entry, has no branch environment that would name it).
        script = job_dsl()
        self.assertIn("(entry.basic ? ['master'] : [])", script)
        self.assertEqual(script.count("basic: basicRepository("), 2)
        model = script[script.index("def basicRepository"):script.index("def entries = []")]
        self.assertIn("it.trigger == 'release'", model)
        self.assertIn("(repo.rules ?: 'release') == 'basic'", model)
        self.assertIn("!applications.isEmpty()", model)

    def test_given_the_job_dsl_when_read_then_it_has_no_interpolation_casc_would_resolve(self):
        # Configuration as Code replaces a dollar-brace in any string of the file, scripts included.
        self.assertNotIn("${", job_dsl())

    def test_given_the_job_dsl_when_read_then_the_default_forge_equals_the_catalogs(self):
        # catalog.py's forge(): no block means GitHub on https://github.com, jenkinsUser unused there.
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import catalog as c
        self.assertEqual(c.forge({"owner": "x"})["type"], "github")
        self.assertIn("'https://github.com'", job_dsl())


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class ActionsReleaseJobTests(unittest.TestCase):
    def script(self):
        scripts = [entry["script"] for entry in casc()["jobs"] if "pipelineJob('actions-release')" in entry["script"]]
        self.assertEqual(len(scripts), 1)
        return scripts[0]

    def test_given_the_job_dsl_when_read_then_actions_release_runs_the_script_kept_in_jenkins(self):
        script = self.script()
        self.assertIn("script(new File('/etc/jenkins/actions-release.groovy').getText('UTF-8'))", script)
        self.assertIn("sandbox(true)", script)
        self.assertNotIn("scm", script)
        for parameter in ("REPOSITORY", "TAG"):
            self.assertRegex(script, rf"stringParam\('{parameter}', ''")
        self.assertNotIn("${", script)
        # Who runs it: the authorization strategy has no per-job permission, and its only user is the owner.
        self.assertIn("loggedInUsersCanDoAnything", read(CONTROLLER / "casc.yaml"))
        self.assertIn("only user is the owner", script)

    def test_given_the_actions_release_script_when_read_then_it_only_calls_the_library(self):
        lines = [line for line in read(ROOT / "jenkins" / "actions-release.groovy").splitlines()
                 if line.strip() and not line.lstrip().startswith("//")]
        self.assertEqual(lines, ["@Library('yggdrasil') _", "yggdrasilActionsRelease()"])
        entry = read(ROOT / "jenkins" / "library" / "vars" / "yggdrasilActionsRelease.groovy")
        self.assertRegex(entry, r"def call\(\) \{\s*yggdrasilPipeline\.actionsRelease\(\)\s*\}")

    def test_given_the_compose_service_when_read_then_the_actions_release_script_is_mounted(self):
        volumes = " ".join(jenkins_service()["volumes"])
        self.assertIn("../jenkins/actions-release.groovy:/etc/jenkins/actions-release.groovy:ro", volumes)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class ReleaseResumeJobTests(unittest.TestCase):
    def script(self):
        scripts = [entry["script"] for entry in casc()["jobs"] if "pipelineJob('release-resume')" in entry["script"]]
        self.assertEqual(len(scripts), 1)
        return scripts[0]

    def test_given_the_job_dsl_when_read_then_release_resume_runs_the_script_kept_in_jenkins(self):
        script = self.script()
        self.assertIn("script(new File('/etc/jenkins/release-resume.groovy').getText('UTF-8'))", script)
        self.assertIn("sandbox(true)", script)
        self.assertNotIn("scm", script)
        # COMMIT: an application's release merged but never tagged, which the job tags first.
        for parameter in ("REPOSITORY", "TAG", "COMMIT"):
            self.assertRegex(script, rf"stringParam\('{parameter}', ''")
        self.assertNotIn("${", script)
        self.assertIn("only user is the owner", script)

    def test_given_the_release_resume_script_when_read_then_it_only_calls_the_library(self):
        lines = [line for line in read(ROOT / "jenkins" / "release-resume.groovy").splitlines()
                 if line.strip() and not line.lstrip().startswith("//")]
        self.assertEqual(lines, ["@Library('yggdrasil') _", "yggdrasilReleaseResume()"])

    def test_given_the_compose_service_when_read_then_the_release_resume_script_is_mounted(self):
        volumes = " ".join(jenkins_service()["volumes"])
        self.assertIn("../jenkins/release-resume.groovy:/etc/jenkins/release-resume.groovy:ro", volumes)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class TagCheckJobTests(unittest.TestCase):
    def script(self):
        scripts = [entry["script"] for entry in casc()["jobs"] if "pipelineJob('tag-check')" in entry["script"]]
        self.assertEqual(len(scripts), 1)
        return scripts[0]

    def test_given_the_job_dsl_when_read_then_tag_check_runs_the_script_kept_in_jenkins_daily(self):
        script = self.script()
        self.assertIn("script(new File('/etc/jenkins/tag-check.groovy').getText('UTF-8'))", script)
        self.assertIn("sandbox(true)", script)
        self.assertNotIn("scm", script)
        # Every day, at a time Jenkins spreads within the hour, and by hand; one run at a time.
        self.assertRegex(script, r"pipelineTriggers \{\s*triggers \{\s*cron \{\s*spec\('H 4 \* \* \*'\)")
        self.assertIn("disableConcurrentBuilds()", script)
        # One optional parameter, FORGET (releases deleted on purpose, dropped from the record); a timer
        # build runs with it empty.
        self.assertRegex(script, r"parameters \{\s*textParam\('FORGET', '', ")
        self.assertNotIn("stringParam", script)
        self.assertNotIn("${", script)

    def test_given_the_tag_check_script_when_read_then_it_only_calls_the_library(self):
        lines = [line for line in read(ROOT / "jenkins" / "tag-check.groovy").splitlines()
                 if line.strip() and not line.lstrip().startswith("//")]
        self.assertEqual(lines, ["@Library('yggdrasil') _", "yggdrasilTagCheck()"])

    def test_given_the_compose_service_when_read_then_the_tag_check_script_is_mounted(self):
        volumes = " ".join(jenkins_service()["volumes"])
        self.assertIn("../jenkins/tag-check.groovy:/etc/jenkins/tag-check.groovy:ro", volumes)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class TelegramNoticeCredentialTests(unittest.TestCase):
    def test_given_the_telegram_configuration_when_read_then_it_has_the_notices_credential_only(self):
        # Optional, so a file of its own: platform.sh adds it only when the bot's token and a chat are there.
        found = credentials("casc.telegram.yaml")
        self.assertEqual(set(found), {"pipeline-telegram"})
        kind, fields = found["pipeline-telegram"]
        self.assertEqual(kind, "usernamePassword")
        self.assertEqual(fields["username"], "${YGG_PIPELINE_TELEGRAM_CHAT}")
        self.assertEqual(fields["password"], "${YGG_PIPELINE_TELEGRAM_TOKEN}")
        for name in ("casc.yaml", "casc.forgejo.yaml", "casc.github.yaml", "casc.github-app.yaml", "casc.nuget.yaml"):
            self.assertNotIn("pipeline-telegram", yaml.dump(casc(name)), name)

    def test_given_the_compose_service_when_read_then_the_chat_and_token_come_from_platform_sh(self):
        service = jenkins_service()
        self.assertEqual(service["environment"]["YGG_PIPELINE_TELEGRAM_CHAT"], "${YGG_PIPELINE_TELEGRAM_CHAT:-}")
        self.assertEqual(service["environment"]["YGG_PIPELINE_TELEGRAM_TOKEN"], "${YGG_PIPELINE_TELEGRAM_TOKEN:-}")
        self.assertNotIn("TELEGRAM_BOT_TOKEN", service["environment"])
        self.assertIn("./jenkins/controller/casc.telegram.yaml:/etc/jenkins/casc.telegram.yaml:ro", service["volumes"])

    def test_given_the_environment_example_when_read_then_it_documents_the_notices_chat(self):
        text = read(ROOT / "env" / "platform.env.example")
        self.assertRegex(text, r"(?m)^PIPELINE_TELEGRAM_CHAT_ID=$")


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class NugetCredentialTests(unittest.TestCase):
    def test_given_the_nuget_configuration_when_read_then_it_has_the_nuget_key_only(self):
        # Optional, so a file of its own: platform.sh adds it only when NUGET_API_KEY_FILE is set.
        found = credentials("casc.nuget.yaml")
        self.assertEqual(set(found), {"nuget-api-key"})
        kind, fields = found["nuget-api-key"]
        self.assertEqual(kind, "string")
        self.assertEqual(fields["secret"], "${readFile:/run/secrets/nuget-api-key}")
        for name in ("casc.yaml", "casc.forgejo.yaml", "casc.github.yaml", "casc.github-app.yaml"):
            self.assertNotIn("nuget-api-key", yaml.dump(casc(name)), name)

    def test_given_the_compose_service_when_read_then_the_nuget_key_is_a_file_mounted_read_only(self):
        volumes = jenkins_service()["volumes"]
        self.assertIn("${NUGET_API_KEY_FILE:-/dev/null}:/run/secrets/nuget-api-key:ro", volumes)
        self.assertIn("./jenkins/controller/casc.nuget.yaml:/etc/jenkins/casc.nuget.yaml:ro", volumes)

    def test_given_the_environment_example_when_read_then_it_documents_the_nuget_key(self):
        text = read(ROOT / "env" / "platform.env.example")
        self.assertRegex(text, r"(?m)^NUGET_API_KEY_FILE=$")
        self.assertIn("nuget-api-key", text)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsCredentialsTests(unittest.TestCase):
    def test_given_the_forgejo_configuration_when_read_then_it_has_the_forge_credentials_and_no_github_app(self):
        found = credentials("casc.forgejo.yaml")
        self.assertEqual(set(found), {"forge-write", "forge-read", "forge-webhook"})
        kind, write = found["forge-write"]
        self.assertEqual(kind, "usernamePassword")
        self.assertEqual(write["username"], "${FORGE_JENKINS_USER}")
        self.assertEqual(write["password"], "${readFile:/run/secrets/forge-write-token}")
        kind, read_only = found["forge-read"]
        self.assertEqual(kind, "usernamePassword")
        self.assertEqual(read_only["username"], "jenkins-ci")
        self.assertEqual(read_only["password"], "${readFile:/run/secrets/forge-read-token}")
        kind, webhook = found["forge-webhook"]
        self.assertEqual(kind, "string")
        self.assertEqual(webhook["secret"], "${readFile:/run/secrets/forge-webhook-secret}")

    def test_given_the_github_app_configuration_when_read_then_it_has_the_app_credential_only(self):
        found = credentials("casc.github-app.yaml")
        self.assertEqual(set(found), {"github-app"})
        self.assertEqual(found["github-app"][0], "gitHubApp")
        self.assertEqual(found["github-app"][1]["privateKey"], "${readFile:/run/secrets/github-app.pem}")

    def test_given_the_github_apps_when_read_then_their_tokens_are_limited_to_the_owner_without_the_deprecated_field(self):
        # The plugin's deprecated `owner` field is migrated at every start to the access strategy below and flags
        # the credential on the Jenkins UI ("Consider reconfiguring your existing GitHub App credentials"). The
        # strategy itself, with no repository list: tokens reach every repository the App's installation on the
        # owner reaches, as before (the pipeline merges, tags and sets statuses on the mirrors with github-app).
        for name, credential in (("casc.github-app.yaml", "github-app"), ("casc.github-read.yaml", "github-read")):
            fields = credentials(name)[credential][1]
            self.assertNotIn("owner", fields, name)
            self.assertEqual(fields["repositoryAccessStrategy"],
                             {"specificRepositories": {"owner": "${GITHUB_OWNER}"}}, name)

    def test_given_the_github_read_configuration_when_read_then_it_has_the_read_only_app_only(self):
        # The ci agent's identity on GitHub, in a file of its own: platform.sh adds it only when both of
        # its settings are there (Configuration as Code has no conditionals).
        found = credentials("casc.github-read.yaml")
        self.assertEqual(set(found), {"github-read"})
        kind, fields = found["github-read"]
        self.assertEqual(kind, "gitHubApp")
        self.assertEqual(fields["appID"], "${GITHUB_READ_APP_ID}")
        self.assertEqual(fields["privateKey"], "${readFile:/run/secrets/github-read.pem}")
        self.assertNotIn("github-read", yaml.dump(casc("casc.github.yaml")))

    def test_given_the_github_configuration_when_read_then_it_has_no_forge_credentials(self):
        # On GitHub the library's forgeCredential() answers github-app for 'write', and for 'read' too
        # unless the optional read-only App (casc.github-read.yaml) is configured.
        self.assertEqual(credentials("casc.github.yaml"), {})
        for name in ("casc.github.yaml", "casc.github-app.yaml", "casc.github-read.yaml"):
            self.assertNotIn("forge-", yaml.dump(casc(name)), name)
        # The common file defines none either: credentials belong to the forge's own file.
        self.assertNotIn("credentials", casc("casc.yaml"))

    def test_given_the_forgejo_configuration_when_read_then_the_gitea_server_is_configured_without_hooks(self):
        server, = casc("casc.forgejo.yaml")["unclassified"]["giteaServers"]["servers"]
        self.assertEqual(server["serverUrl"], "${FORGE_URL}")
        # rules.py creates the webhooks; Jenkins must not manage (and so must not need to write) any.
        self.assertIs(server["manageHooks"], False)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsLibraryTests(unittest.TestCase):
    def test_given_each_forge_when_read_then_the_library_is_pinned_to_the_configured_version(self):
        for name in ("casc.forgejo.yaml", "casc.github.yaml"):
            library, = libraries(name)
            self.assertEqual(library["name"], "yggdrasil", name)
            self.assertEqual(library["defaultVersion"], "${YGGDRASIL_LIBRARY_VERSION}", name)
            self.assertIs(library["allowVersionOverride"], False, name)
            self.assertEqual(library["retriever"]["modernSCM"]["libraryPath"], "jenkins/library/", name)

    def test_given_the_forgejo_configuration_when_read_then_the_library_comes_from_the_forge_with_the_read_credential(self):
        # The git plugin's source: the Gitea plugin's fetches a tag version as a branch
        # (scripts/test_jenkins_live.py), so no version loads through it.
        scm = libraries("casc.forgejo.yaml")[0]["retriever"]["modernSCM"]["scm"]
        self.assertEqual(list(scm), ["gitSource"])
        source = scm["gitSource"]
        self.assertEqual(source["remote"], "${FORGE_URL}/${GITHUB_OWNER}/${YGGDRASIL_REPOSITORY}.git")
        self.assertEqual(source["credentialsId"], "forge-read")
        # A version is a tag: without tag discovery the library could not be found at v1.0.0.
        self.assertIn("gitTagDiscovery", [next(iter(t)) for t in source["traits"]])

    def test_given_the_github_configuration_when_read_then_the_library_comes_from_github_with_the_app(self):
        source = libraries("casc.github.yaml")[0]["retriever"]["modernSCM"]["scm"]["github"]
        self.assertEqual(source["credentialsId"], "github-app")
        self.assertIn("gitHubTagDiscovery", [next(iter(t)) for t in source["traits"]])

    def test_given_each_forge_when_read_then_the_library_is_cloned_per_build_not_kept_in_the_controllers_workspace(self):
        # Without clone, every job keeps a checkout of the whole repository in the controller's
        # workspace/<job>@libs, and nothing removes it while the job exists.
        for name in ("casc.forgejo.yaml", "casc.github.yaml"):
            library, = libraries(name)
            self.assertIs(library["retriever"]["modernSCM"]["clone"], True, name)
            self.assertIs(library["includeInChangesets"], False, name)

    def test_given_the_common_configuration_when_read_then_it_defines_no_library(self):
        # The libraries are per forge; two definitions of one name would collide.
        self.assertEqual(libraries("casc.yaml"), [])


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsfileTests(unittest.TestCase):
    def test_given_the_jenkinsfile_when_read_then_it_only_calls_the_pinned_library(self):
        lines = [line for line in read(ROOT / "jenkins" / "Jenkinsfile.default").splitlines()
                 if line.strip() and not line.lstrip().startswith("//")]
        self.assertEqual(lines, ["@Library('yggdrasil') _", "yggdrasilPipeline()"])

    def test_given_casc_when_read_then_the_jenkinsfile_is_kept_in_config_file_provider(self):
        configs = casc()["unclassified"]["globalConfigFiles"]["configs"]
        config, = [next(iter(entry.values())) for entry in configs]
        self.assertEqual(config["id"], "yggdrasil-default")
        self.assertEqual(config["content"], "${readFile:/etc/jenkins/Jenkinsfile.default}")

    def test_given_the_compose_service_when_read_then_the_jenkinsfile_and_every_casc_file_are_mounted(self):
        volumes = " ".join(jenkins_service()["volumes"])
        self.assertIn("../jenkins/Jenkinsfile.default:/etc/jenkins/Jenkinsfile.default:ro", volumes)
        for name in ("casc.yaml", "casc.forgejo.yaml", "casc.github.yaml", "casc.github-app.yaml",
                     "casc.github-read.yaml", "casc.nuget.yaml", "casc.telegram.yaml"):
            self.assertIn(f"./jenkins/controller/{name}:/etc/jenkins/{name}:ro", volumes)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsServiceTests(unittest.TestCase):
    def test_given_the_compose_service_when_read_then_casc_files_come_from_platform_sh(self):
        environment = jenkins_service()["environment"]
        self.assertTrue(environment["CASC_JENKINS_CONFIG"].startswith("${YGG_CASC_CONFIG:-"))
        self.assertEqual(environment["YGGDRASIL_LIBRARY_VERSION"], "${YGGDRASIL_LIBRARY_VERSION:-}")
        self.assertIn("FORGE_URL", environment)
        self.assertIn("FORGE_JENKINS_USER", environment)

    def test_given_the_compose_service_when_read_then_the_forge_secrets_are_files_mounted_read_only(self):
        volumes = jenkins_service()["volumes"]
        for name, variable in (("forge-write-token", "FORGE_WRITE_TOKEN_FILE"),
                               ("forge-read-token", "FORGE_READ_TOKEN_FILE"),
                               ("forge-webhook-secret", "FORGE_WEBHOOK_SECRET_FILE")):
            # /dev/null by default: a GitHub installation has no such file, and Docker would create a
            # directory in its place on the host.
            self.assertIn("${%s:-/dev/null}:/run/secrets/%s:ro" % (variable, name), volumes)

    def test_given_the_compose_service_when_read_then_the_read_only_app_key_is_a_file_mounted_read_only(self):
        service = jenkins_service()
        self.assertIn("${GITHUB_READ_APP_KEY_FILE:-/dev/null}:/run/secrets/github-read.pem:ro", service["volumes"])
        self.assertEqual(service["environment"]["GITHUB_READ_APP_ID"], "${GITHUB_READ_APP_ID:-}")

    def test_given_the_compose_service_when_read_then_the_build_agents_work_directories_reach_the_controller(self):
        environment = jenkins_service()["environment"]
        self.assertEqual(environment["CI_AGENT_WORKDIR"], "${CI_AGENT_WORKDIR:-}")
        self.assertEqual(environment["RELEASE_AGENT_WORKDIR"], "${RELEASE_AGENT_WORKDIR:-}")

    def test_given_the_compose_service_when_read_then_every_file_it_mounts_from_the_checkout_is_in_the_config_hash(self):
        # The controller reads these only when it starts, and a git pull changes them under the same paths, so
        # Compose would leave it running on the old ones: platform.sh hashes them into a label, and a new hash is
        # what makes `up` recreate it. A file mounted here but not hashed would be the CSP setting of 0.13.0 again.
        mounted = set()
        for volume in jenkins_service()["volumes"]:
            source = volume.split(":")[0]
            if source.startswith(("./", "../")):
                mounted.add((ROOT / "platform" / source).resolve().relative_to(ROOT).as_posix())
        script = read(ROOT / "scripts" / "platform.sh")
        listed = re.search(r"(?ms)^jenkins_config_files=\((.*?)^\)", script)
        self.assertIsNotNone(listed, "platform.sh has no jenkins_config_files list")
        hashed = set(re.findall(r"(?m)^\s+(\S+)$", listed.group(1)))
        self.assertEqual(hashed, mounted)
        for path in hashed:
            self.assertTrue((ROOT / path).is_file(), path)
        self.assertEqual(jenkins_service()["labels"]["yggdrasil.jenkins-config-hash"], "${YGG_JENKINS_CONFIG_HASH:-}")

    def test_given_the_environment_example_when_read_then_it_documents_the_new_settings(self):
        text = read(ROOT / "env" / "platform.env.example")
        for name in ("YGGDRASIL_LIBRARY_VERSION", "FORGE_WRITE_TOKEN_FILE", "FORGE_READ_TOKEN_FILE",
                     "FORGE_WEBHOOK_SECRET_FILE", "GITHUB_READ_APP_ID", "GITHUB_READ_APP_KEY_FILE",
                     "CI_AGENT_WORKDIR", "RELEASE_AGENT_WORKDIR"):
            self.assertRegex(text, rf"(?m)^{name}=")
        # The work directories must match the agents' own settings: the example says which.
        self.assertIn("YGG_AGENT_WORKDIR", text)
        self.assertIn("CI_AGENT_WORKDIR", read(ROOT / "env" / "agent.env.example"))


class AgentsScriptTests(unittest.TestCase):
    def test_given_the_agents_script_when_read_then_ci_and_release_agents_are_created(self):
        script = read(CONTROLLER / "init.groovy.d" / "agents.groovy")
        self.assertRegex(script, r"ci:\s*\[\s*executors:\s*10,\s*label:\s*'ci'")
        self.assertRegex(script, r"release:\s*\[\s*executors:\s*1,\s*label:\s*'release'")

    def test_given_the_agents_script_when_read_then_an_environment_agent_named_ci_or_release_is_an_error(self):
        script = read(CONTROLLER / "init.groovy.d" / "agents.groovy")
        self.assertRegex(script, r"throw new IllegalStateException\(")
        self.assertIn("reserved", script)

    def test_given_the_agents_script_when_read_then_the_environment_agents_keep_two_executors(self):
        self.assertIn("create(name, 2, name)", read(CONTROLLER / "init.groovy.d" / "agents.groovy"))

    def test_given_the_agents_script_when_read_then_ci_and_release_work_in_their_configured_directories(self):
        # run-check.sh hands a workspace to the host's engine by its path: the nodes' remote roots must be
        # the directories build-agent.yml mounts at the same path (each user's YGG_AGENT_WORKDIR).
        script = read(CONTROLLER / "init.groovy.d" / "agents.groovy")
        self.assertRegex(script, r"ci:\s*\[[^]]*workdir:\s*'CI_AGENT_WORKDIR'")
        self.assertRegex(script, r"release:\s*\[[^]]*workdir:\s*'RELEASE_AGENT_WORKDIR'")
        self.assertIn("System.getenv(options.workdir)", script)
        # Not absolute (or unset): refused with the setting's name, never a guess.
        self.assertIn("startsWith('/')", script)
        self.assertIn("must be the absolute work directory", script)
        # A node created before the setting is moved; the environment agents keep today's root.
        self.assertIn("create(name, options.executors, options.label, options.remoteFS, true)", script)
        self.assertIn("String remoteFS = '/home/jenkins/agent'", script)

    def test_given_a_build_agent_with_other_executors_or_label_when_the_controller_starts_then_it_is_replaced(self):
        # A ci node made by an older script keeps its 4 executors otherwise: the check slots would then leave
        # nothing to the short steps. The remote root, the executors and the label all count.
        script = read(CONTROLLER / "init.groovy.d" / "agents.groovy")
        self.assertRegex(script, r"def inStep = existing != null && existing\.remoteFS == remoteFS && "
                                 r"existing\.numExecutors == executors &&\s*existing\.labelString == label")
        self.assertIn("if (existing != null && (!keepInStep || inStep)) return", script)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class CiCheckSlotsTests(unittest.TestCase):
    """The ci-check lockable resources: how many checks the ci agent runs at once, whatever its executors."""

    def slots(self):
        resources = casc()["unclassified"]["lockableResourcesManager"]["declaredResources"]
        return [resource for resource in resources if "ci-check" in str(resource.get("labels", "")).split()]

    def ci_executors(self):
        script = read(CONTROLLER / "init.groovy.d" / "agents.groovy")
        return int(re.search(r"ci:\s*\[\s*executors:\s*(\d+)", script).group(1))

    def test_given_the_common_configuration_when_read_then_four_check_slots_are_declared(self):
        # Four checks at a time, as the ci agent's four executors allowed before: the ci user's slice has six
        # CPUs and 20 GB (docs/hosts.md), and a .NET test with coverage or a Flutter build takes one to two
        # CPUs and several GB.
        slots = self.slots()
        self.assertEqual(len(slots), 4)
        names = [slot["name"] for slot in slots]
        self.assertEqual(len(set(names)), len(names), "slot names are unique")
        self.assertIn("lockable-resources", read(CONTROLLER / "plugins.txt").split())

    def test_given_the_check_slots_when_read_then_the_ci_agent_has_executors_left_for_the_short_steps(self):
        # Every slot in use still leaves executors for Read yggdrasil.yml and Branch policy: they never wait
        # behind a check.
        self.assertGreaterEqual(self.ci_executors() - len(self.slots()), 4)

    def test_given_the_check_slots_when_read_then_their_label_is_the_one_the_library_locks(self):
        library = read(ROOT / "jenkins" / "library" / "vars" / "yggdrasilPipeline.groovy")
        self.assertIn("@Field static final String CI_CHECK_SLOTS = 'ci-check'", library)
        self.assertIn("lock(label: CI_CHECK_SLOTS, quantity: 1)", library)

    def test_given_the_check_slots_when_read_then_only_the_common_configuration_declares_them(self):
        # Configuration as Code merges the files; a second lockableResourcesManager would be a scalar defined twice.
        for path in CONTROLLER.glob("casc.*.yaml"):
            self.assertNotIn("lockableResourcesManager", read(path), path.name)


@unittest.skipIf(yaml is None, "needs PyYAML (pip install pyyaml)")
class JenkinsSecurityTests(unittest.TestCase):
    def test_given_the_common_configuration_when_read_then_the_content_security_policy_is_enforced(self):
        self.assertIs(casc()["security"]["contentSecurityPolicy"]["enforce"], True)

    def test_given_the_plugins_when_read_then_none_is_known_to_break_under_the_content_security_policy(self):
        # Jenkins' list of plugins that enforcing CSP breaks (https://www.jenkins.io/doc/book/security/csp/).
        plugins = read(CONTROLLER / "plugins.txt").split()
        for plugin in ("artifactory", "build-pipeline-plugin"):
            self.assertNotIn(plugin, plugins)

if __name__ == "__main__":
    unittest.main()
