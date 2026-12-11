#!/usr/bin/env python3
"""Reads and validates a repository's yggdrasil.yml, the data that describes its pipeline.

    python3 scripts/pipeline_config.py describe <job-id> <repo-dir>
    python3 scripts/pipeline_config.py plan <job-id> <repo-dir> --statuses <file> --changed <file|-> --branch <name>
                                            [--library <version>] [--tested <file>]
                                            [--deploying] [--release] [--syncing] [--push]

describe prints one JSON document on stdout, {"entry", "config", "errors", "warnings", "repositoryChecks",
"syncs"}, and exits 1 when there are errors (or the job is unknown):

    entry    the catalog's view of the job (an application's id or a repositories entry's id): kind,
             id, repository, credentials, checks, actionsChecks, release (deploy, owner-tag or none)
             and tags -- see entry_for()
    config   the validated yggdrasil.yml, or null when the repository has none (or it is invalid)
    errors   every problem found: a field of the file outside the schema, or something the catalog
             does not allow this repository (a credential, a missing check, a release...)
    warnings what is allowed but likely a mistake, never a reason to fail: a check of the file that no
             catalog entry of the repository runs (see unclaimed_checks)
    repositoryChecks  the checks main requires of the repository, every catalog entry's
             (catalog.repository_checks): what a release pull request's releasing job runs
    syncs    whether this job copies files into another repository on a push to main: the file has a
             `sync` section and the job is the repository's deciding entry (see syncs())

One yggdrasil.yml serves every catalog entry of its repository (a library's `repositories` entry and its
docs application, say: two Jenkins jobs). Each job runs only its own entry's `checks`, plus the checks
deploy.inputs names when it deploys and the sync.inputs when it syncs; the file's other checks are
another entry's, and that job leaves them alone (no run, no status). Only the repository's deciding entry
syncs (catalog.repository_entries: the first), so the `sync` section is judged for that job alone.

plan prints a JSON list, one entry per check the job needs (needed_checks): name, action (run, reuse, skip
or defer), reason, image, run, docker, credentials, junit, archive and fingerprint. --statuses is `forge.sh
get-statuses` output, --changed lists the changed files one per line ("-": unknown, every check runs),
--library the version of the yggdrasil library the build runs (part of each fingerprint), --tested the
statuses of the commits with the same tree as this one (each `forge.sh get-statuses` line after the commit
and a tab; a push to develop or release/* and a release pull request give it: see plan_checks()), --deploying says the build deploys
afterwards (deploy.inputs are needed too), --release that it is a release pull request of the job that
releases (every entry's checks are needed: it deploys production before it merges), --syncing that the
build syncs afterwards (sync.inputs are needed too; only the job that syncs), --push that the build is a push of
--branch, not a pull request (a check another application of the repository runs as a deploy input on a push of
that branch is left to it: deferred_checks()). --library and --tested may be left out; the flags come last, in any
order. See plan_checks(); exit 1 when the file is invalid.

A repository without a yggdrasil.yml is not an error: it behaves as it did before the file existed
(deploys only; the pipeline asks nothing else of it).

The file is data, never code run by the controller: images, commands (run on the isolated CI or
release agent), globs and Jenkins credential *names*. It is read from the repository's checkout
by the Jenkins library (yggdrasilPipeline), which calls this script and acts on its answer. The
fields, all optional, and unknown keys are errors at every level:

    checks:            name -> {image, run, docker, credentials, paths, junit, archive}
    branchPolicy:      {image, run}
    deploy:            {inputs}       check names whose archives go into the image build
    release:           {build: {image, run, files, credentials},
                        windows: {workflow, files},
                        validate: {image, run},
                        finalize: {image, run, files, credentials}}
    publish:           {nuget: {image, run, packages}}
    sync:              {repository, inputs, paths: [{from, to}]}
                       on a push to main, copy the `from` paths (of the checkout, or of the archive of an
                       input: a check with an archive) to the `to` paths of another catalog repository

Reference: docs/catalog.md ("Repository pipeline file"). Needs PyYAML.
"""

import hashlib
import json
import pathlib
import re
import sys

import yaml

import catalog as cat

CONFIG_FILE = "yggdrasil.yml"

# The name of the check that the branch policy reports as: a check of that name would be reused
# like any other, which the branch policy never is.
RESERVED_CHECKS = ("branch-policy",)
# The patterns below are used with fullmatch(): `$` would also accept a trailing newline, which would
# reach a shell command line or a docker argument.
# An environment variable name, the left side of a `credentials` binding.
ENV_VAR = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A check's name: the status context, a file name for its results. Lowercase, so "Unit" and "unit"
# cannot be two checks the server treats as one.
CHECK_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
# A path of a sync: relative, `/`-separated, plain names only (no empty part, no backslash, no whitespace).
SYNC_PATH = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")
# A Docker image reference: [registry[:port]/]path[:tag][@digest]. No whitespace, and it cannot start
# with '-' (it would be read as an option of `docker run`). The registry decides whether it exists.
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*")
# A commit, as the git server and git name it.
COMMIT = re.compile(r"[0-9a-f]{40}")
# The branches whose builds count the passes of a commit with the same tree (plan_checks(), `tested`): develop,
# whose push merged a pull request that was just checked, and a release branch, cut from develop's head (its push
# and its release pull request). Never main: the push after a release's merge checks everything again.
TESTED_BRANCH = re.compile(r"develop|release/\d+\.\d+\.\d+")
# The descriptions of a status that says a check ran and passed under the plan with that fingerprint, as the
# Jenkins library posts them: run here; reused from a commit with the same tree; reused on this commit, from
# one of the three. Whole descriptions only: a skip's reason ("skipped: no changes under <paths>") names the
# file's globs, which could end in anything.
PASSED = re.compile(r"(?:Passed in Jenkins(?: on [0-9a-f]{7}, the same tree)?|reused: passed in Jenkins on this commit)"
                    r" \(plan (?P<fingerprint>[0-9a-f]{12})\)")


class ConfigError(Exception):
    """yggdrasil.yml (or the job asked about) is not valid. `errors` has one sentence per problem,
    each starting with the field's path (checks.unit.dockr); str() joins them."""

    def __init__(self, errors):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("\n".join(self.errors))


# ---- The schema ----


def _text(where, value, errors):
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}: a non-empty string")


def _image(where, value, errors):
    if not isinstance(value, str) or not IMAGE.fullmatch(value):
        errors.append(f"{where}: a Docker image (registry/name:tag; no spaces, not starting with '-')")


def _flag(where, value, errors):
    # A YAML `yes` is already a bool; anything else (a string "true") is a mistake worth naming.
    if not isinstance(value, bool):
        errors.append(f"{where}: true or false")


# A check's time limits, in minutes: at least one, at most the build's own four hours.
CHECK_MINUTES_MAX = 240


def _minutes(where, value, errors):
    # bool is an int in Python: `timeout: yes` is a mistake, not one minute.
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= CHECK_MINUTES_MAX:
        errors.append(f"{where}: a whole number of minutes, from 1 to {CHECK_MINUTES_MAX}")


def _texts(where, value, errors):
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        errors.append(f"{where}: a list of non-empty strings")


def _globs(where, value, errors):
    # [] would read as "never run" to one reader and "always run" to another: say which in the file.
    if isinstance(value, list) and not value:
        errors.append(f"{where}: must list at least one glob (leave paths out to always run)")
    else:
        _texts(where, value, errors)


def _credentials(where, value, errors):
    """ENV_VAR -> Jenkins credential id: what a withCredentials binding needs, nothing more."""
    if not isinstance(value, dict):
        errors.append(f"{where}: a mapping of environment variable name to Jenkins credential id")
        return
    for name, credential in value.items():
        if not isinstance(name, str) or not ENV_VAR.fullmatch(name):
            errors.append(f"{where}: '{name}' is not an environment variable name (letters, digits and '_')")
        elif not isinstance(credential, str) or not cat.CREDENTIAL_ID.fullmatch(credential):
            errors.append(f"{where}.{name}: a Jenkins credential id (letters, digits, '.', '_' and '-')")


def _sync_path(where, value, errors):
    """A `from` or a `to`: relative to the repository's root and unable to leave it (no `.` or `..` part), and
    never inside .git, in any case (a case-insensitive checkout would take .GIT for it)."""
    if (not isinstance(value, str) or not SYNC_PATH.fullmatch(value)
            or any(part in (".", "..") or part.lower() == ".git" for part in value.split("/"))):
        errors.append(f"{where}: a relative path of plain names joined by '/' (letters, digits, '.', '_' and '-'; "
                      "no '.', '..' or '.git' part)")


def _sync_paths(where, value, errors):
    """A list of {from, to}, at least one, where no `to` is another or inside another: each `to` is replaced
    wholesale, so one inside another would be overwritten by (or overwrite) it."""
    if not isinstance(value, list):
        errors.append(f"{where}: a list of {{from, to}} mappings")
        return
    if not value:
        errors.append(f"{where}: must list at least one {{from, to}} (leave sync out to copy nothing)")
        return
    targets = []
    for index, item in enumerate(value):
        before = len(errors)
        _section(f"{where}[{index}]", item, {"from": (_sync_path, True), "to": (_sync_path, True)}, errors)
        if len(errors) == before:
            for earlier, other in targets:
                if item["to"] == other or item["to"].startswith(other + "/") or other.startswith(item["to"] + "/"):
                    errors.append(f"{where}[{index}].to: '{item['to']}' overlaps {where}[{earlier}].to ('{other}'): "
                                  "a path is replaced as a whole")
            targets.append((index, item["to"]))


# Each section: field -> (validator, required). A section is a mapping of exactly these fields.
CHECK = {"image": (_image, True), "run": (_text, True), "docker": (_flag, False),
         "credentials": (_credentials, False), "paths": (_globs, False), "junit": (_text, False),
         "archive": (_text, False), "timeout": (_minutes, False), "quietTimeout": (_minutes, False)}
IMAGE_RUN = {"image": (_image, True), "run": (_text, True)}
# The release steps that may bind credentials, each from the entry's releaseCredentials alone.
RELEASE_STEPS_WITH_CREDENTIALS = ("build", "finalize")
SECTIONS = {
    "branchPolicy": IMAGE_RUN,
    "deploy": {"inputs": (_texts, False)},
    "release": {
        "build": {"image": (_image, True), "run": (_text, True), "files": (_texts, False),
                  "credentials": (_credentials, False)},
        "windows": {"workflow": (_text, True), "files": (_texts, False)},
        "validate": IMAGE_RUN,
        # After validate, over the whole set: what it adds (files) joins the upload set; it may not change
        # the set itself (the Jenkins library checksums it before and after).
        "finalize": {"image": (_image, True), "run": (_text, True), "files": (_texts, False),
                     "credentials": (_credentials, False)},
    },
    "publish": {"nuget": {"image": (_image, True), "run": (_text, True), "packages": (_text, False)}},
    # The target is judged against the catalog (validate_against), the inputs against the file's checks.
    "sync": {"repository": (_text, True), "inputs": (_texts, False), "paths": (_sync_paths, True)},
}


# The file's top-level settings, besides `checks` and the sections: name -> validator.
#   failFast  false: every check of a build runs to its end even when one fails (the Jenkins library stops the
#             others at the first failure otherwise, and a failed branch policy runs no check)
SETTINGS = {"failFast": _flag}


def _section(where, value, fields, errors):
    """`value` must be a mapping of the fields in `fields` (a validator and whether it is required,
    or, for a nested section, another such mapping)."""
    if not isinstance(value, dict):
        errors.append(f"{where}: a mapping with {', '.join(fields)}")
        return
    for key in cat._keys(set(value) - set(fields)):
        errors.append(f"{where}.{key}: unknown field (one of {', '.join(fields)})")
    for key, spec in fields.items():
        if key not in value:
            if isinstance(spec, tuple) and spec[1]:
                errors.append(f"{where}.{key}: required")
        elif isinstance(spec, dict):
            _section(f"{where}.{key}", value[key], spec, errors)
        else:
            spec[0](f"{where}.{key}", value[key], errors)


def _errors_in(config):
    errors = []
    if not isinstance(config, dict):
        return [f"{CONFIG_FILE}: a mapping with {', '.join(['checks', *SECTIONS, *SETTINGS])}"]
    for key in cat._keys(set(config) - {"checks", *SECTIONS, *SETTINGS}):
        errors.append(f"{key}: unknown field (one of {', '.join(['checks', *SECTIONS, *SETTINGS])})")
    for name, validator in SETTINGS.items():
        if name in config:
            validator(name, config[name], errors)
    if "checks" in config:
        checks = config["checks"]
        if not isinstance(checks, dict):
            errors.append("checks: a mapping of check name to {image, run, ...}")
        else:
            for name, check in checks.items():
                if not isinstance(name, str) or not CHECK_NAME.fullmatch(name):
                    errors.append(f"checks.{name}: a check's name is lowercase letters, digits, '.', '_' and '-', "
                                  "starting with a letter or digit")
                elif name in RESERVED_CHECKS:
                    errors.append(f"checks.{name}: reserved (the branch policy reports it; set branchPolicy)")
                else:
                    _section(f"checks.{name}", check, CHECK, errors)
    for name, fields in SECTIONS.items():
        if name in config:
            _section(name, config[name], fields, errors)
    return errors


def load_config(repo_dir):
    """The repository's yggdrasil.yml as validated data, or None when it has none. Raises ConfigError
    naming every field outside the schema (this checks the file alone; validate_against() checks it
    against the catalog). An empty file is {}."""
    path = pathlib.Path(repo_dir) / CONFIG_FILE
    if not path.is_file():
        return None
    try:
        # safe_load: the file is untrusted (a branch of the repository), it must stay plain data.
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as error:
        raise ConfigError(f"{CONFIG_FILE}: not valid YAML ({' '.join(str(error).split())})") from None
    if config is None:
        return {}
    errors = _errors_in(config)
    if errors:
        raise ConfigError(errors)
    return config


# ---- The catalog's side ----


def entry_for(catalog, job_id):
    """What the catalog says about a job: an application's id, else a `repositories` entry's id.

        kind            "application" | "repository"
        id, repository  the job id, and the git repository it builds (an application's `repository`, else its id)
        credentials     the Jenkins credential ids its checks may bind
        releaseCredentials  the ones its release build and finalize step (release.build, release.finalize)
                        may bind, and nothing else
        checks          the checks Jenkins must report on pull requests
        actionsChecks   the GitHub Actions jobs required besides them
        release         "deploy" (an application with a release environment: Jenkins tags it),
                        "owner-tag" (the owner tags it), "none"
        tags            the version tag pattern (v* for applications)
        rules           the repository's branching model, "release" or "basic" (catalog.repository_model):
                        the branch policy checks a pull request only under "release"
    """
    for _, app in cat.applications(catalog):
        if app["id"] == job_id:
            releases = any(env["trigger"] == "release" for env in cat.resolve(catalog, job_id))
            return {"kind": "application", "id": job_id, "repository": app.get("repository") or job_id,
                    "credentials": list(app.get("credentials") or []),
                    "releaseCredentials": list(app.get("releaseCredentials") or []),
                    "checks": list(app.get("checks") or []),
                    "actionsChecks": list(app.get("actionsChecks") or []),
                    "release": "deploy" if releases else "none", "tags": "v*",
                    "rules": cat.repository_model(catalog, app.get("repository") or job_id)}
    for entry in cat.repositories(catalog):
        if entry["id"] == job_id:
            return {"kind": "repository", "id": job_id, "repository": job_id,
                    "credentials": entry["credentials"], "releaseCredentials": entry["releaseCredentials"],
                    "checks": entry["checks"],
                    "actionsChecks": entry["actionsChecks"], "release": entry["release"], "tags": entry["tags"],
                    "rules": cat.repository_model(catalog, job_id)}
    raise ConfigError(f"'{job_id}' is not an application or a repository in catalog.yaml")


def validate_against(config, entry, runs=None, releasing=None, syncing=None):
    """What the catalog does not allow this job to do, as sentences (empty when fine): a credential of a
    check it runs outside the entry's `credentials`, a release build's or finalize step's outside its
    `releaseCredentials` (each list only for its own context), a catalog check the file does not define,
    deploy inputs naming a check that is not defined, `publish` on anything but an owner-tagged repository,
    `release` on something that does not release. `config` is load_config()'s result.

    One yggdrasil.yml serves every entry of its repository (a library and its docs site), so each job is
    judged on its own part of it. `runs`: the checks this job can run (job_checks(); default every check of
    the file), whose credentials must be in its entry's list -- a check another entry runs is that entry's
    to allow. `releasing`: the id of the repository's entry that releases, when one does; the `release` and
    `publish` sections, and the credentials of release.build and release.finalize, are that entry's alone,
    and every other job skips them (None: no entry releases, so the sections are judged against this one,
    and refused). `syncing`: when this job is the one that syncs (syncs()), the repositories of the catalog
    (the names `sync.repository` may take), each -> its model (catalog.repository_model()); the `sync`
    section is judged only then, for the target (another repository of the catalog, never the source, under
    basic rules: a release-model main takes no direct push) and the inputs (checks of the file with an
    `archive`). None: this job does not sync, and the section is another entry's to judge."""
    if config is None:
        return []
    errors = []
    checks = config.get("checks") or {}
    judges_release = releasing is None or releasing == entry["id"]

    # A check runs any branch's code: it may bind only `credentials`. The release build and the release's
    # finalize step run the merged release's code on the release agent: only `releaseCredentials`. Neither
    # list covers both.
    bindings = [(f"checks.{name}.credentials", check.get("credentials"), "credentials")
                for name, check in checks.items() if runs is None or name in runs]
    if judges_release:
        release = config.get("release") or {}
        for step in RELEASE_STEPS_WITH_CREDENTIALS:
            bindings.append((f"release.{step}.credentials", (release.get(step) or {}).get("credentials"),
                             "releaseCredentials"))
    for where, credentials, allowed in bindings:
        for variable, credential in (credentials or {}).items():
            if credential not in entry[allowed]:
                errors.append(f"{where}.{variable}: credential '{credential}' is not allowed for {entry['id']} "
                              f"(its catalog {allowed}: {entry[allowed]})")

    for name in entry["checks"]:
        if name not in checks:
            errors.append(f"checks: '{name}' is a check {entry['id']} requires in catalog.yaml but "
                          f"{CONFIG_FILE} does not define it")
    for name in (config.get("deploy") or {}).get("inputs") or []:
        if name not in checks:
            errors.append(f"deploy.inputs: '{name}' is not a check in {CONFIG_FILE}")
    if syncing is not None:
        sync = config.get("sync") or {}
        if sync.get("repository") == entry["repository"]:
            errors.append(f"sync.repository: '{entry['repository']}' is its own repository: a sync copies into "
                          "another one")
        elif sync.get("repository") not in syncing:
            errors.append(f"sync.repository: '{sync.get('repository')}' is not a repository in catalog.yaml")
        elif syncing[sync["repository"]] != "basic":
            errors.append(f"sync.repository: '{sync['repository']}' is not a basic repository (rules: "
                          f"{syncing[sync['repository']]}): its main accepts no direct push")
        for name in sync.get("inputs") or []:
            if name not in checks:
                errors.append(f"sync.inputs: '{name}' is not a check in {CONFIG_FILE}")
            elif not checks[name].get("archive"):
                errors.append(f"sync.inputs: '{name}' has no archive (the files a sync copies come from the "
                              "archives of its inputs)")

    if not judges_release:
        return errors
    if "publish" in config and not (entry["kind"] == "repository" and entry["release"] == "owner-tag"):
        errors.append(f"publish: only for a library (a catalog repositories entry with release: owner-tag); "
                      f"{entry['id']} is {_described(entry)}")
    if "release" in config and entry["release"] not in ("deploy", "owner-tag"):
        errors.append(f"release: {entry['id']} does not release (catalog.yaml: release {entry['release']}); "
                      "it needs a release environment, or release: owner-tag")
    return errors


def job_checks(config, entry, repository_checks, syncing=False):
    """Every check this job can run, the ones whose credentials its entry must allow: its catalog `checks`;
    for an application, the deploy.inputs too (a deploy runs them); for the application that releases
    (release deploy), `repository_checks`, every entry's, which its release pull request runs (needed_checks()
    with release_checks); and, when it is `syncing` (syncs()), the sync inputs. A repositories entry never
    deploys: no deploy inputs."""
    names = list(entry["checks"])
    if entry["kind"] == "application":
        names += ((config or {}).get("deploy") or {}).get("inputs") or []
    if entry["release"] == "deploy":
        names += list(repository_checks)
    if syncing:
        names += sync_inputs(config)
    return set(names)


def syncs(catalog, entry):
    """Whether `entry` (entry_for()) is the one that runs its repository's sync: the deciding entry, the
    first of catalog.repository_entries, so a repository's other jobs never copy anything (and a platform
    component, in no deployable entry, has no job to). Whether the file has a `sync` section is another
    matter."""
    entries = cat.repository_entries(catalog).get(entry["repository"]) or []
    return bool(entries) and entries[0]["id"] == entry["id"]


def sync_inputs(config):
    """The `sync.inputs` that are checks of the file with an `archive`, in the file's order: the ones whose
    archives a sync can copy from (validate_against() names the others)."""
    checks = (config or {}).get("checks") or {}
    return [name for name in ((config or {}).get("sync") or {}).get("inputs") or []
            if (checks.get(name) or {}).get("archive")]


def deploy_inputs(config):
    """The file's deploy.inputs, in its order: the checks an application's deploy runs for their archives."""
    return list(((config or {}).get("deploy") or {}).get("inputs") or [])


def deferred_checks(catalog, entry, config, branch):
    """{check: the application that runs it} on a push of `branch`: the file's deploy.inputs, when another
    application of the repository (entries_of: a library's docs site, an application's docs) deploys on a push of
    that branch (an environment with trigger: branch whose `branches` match it). That job runs them on the same
    commit, as its deploy's inputs, and posts their statuses, so this one leaves them to it (plan_checks()'s
    `defer`). The first such application in catalog order names each; {} when there is none."""
    deferred = {}
    for other in cat.repository_entries(catalog).get(entry["repository"], []):
        if other["id"] == entry["id"] or other["kind"] != "application":
            continue
        if any(env["trigger"] == "branch" and cat.matches_branch(env, branch)
               for env in cat.resolve(catalog, other["id"])):
            for name in deploy_inputs(config):
                deferred.setdefault(name, other["id"])
    return deferred


def _described(entry):
    return f"an {entry['kind']} with release: {entry['release']}"


def entries_of(catalog, repository):
    """entry_for() of every catalog entry built from the git repository `repository`
    (catalog.repository_entries: the deciding entry first). Each is a Jenkins job reading the same
    yggdrasil.yml."""
    return [entry_for(catalog, e["id"]) for e in cat.repository_entries(catalog).get(repository, [])]


def unclaimed_checks(config, entries):
    """The warnings for the checks of the file that no job of the repository ever runs: one sentence per
    check that none of `entries` (entries_of()) names in its catalog `checks`. A check deploy.inputs names
    is claimed too when an application is among them, since that job runs it whenever it deploys; a
    `repositories` entry never deploys, so its file's inputs alone claim nothing. The sync inputs are claimed
    too: the repository's deciding entry runs them on main."""
    if not config:
        return []
    claimed = {name for entry in entries for name in entry["checks"]}
    if any(entry["kind"] == "application" for entry in entries):
        claimed.update((config.get("deploy") or {}).get("inputs") or [])
    if entries:
        claimed.update(sync_inputs(config))
    repository = entries[0]["repository"] if entries else "this repository"
    return [f"checks.{name} is not in any catalog entry of {repository}: it never runs"
            for name in (config.get("checks") or {}) if name not in claimed]


# ---- Planning the checks ----


def _glob_regex(glob):
    """A path glob as a regular expression: `*` and `?` stay within one directory, `**` crosses them
    (and `**/` also matches no directory at all, so `**/*.md` matches README.md), `[abc]` and `[!abc]`
    are character classes. fnmatch cannot do this: its `*` matches `/`, so `docs/*.md` would take
    docs/a/b.md and `**` would mean nothing."""
    out, i = [], 0
    while i < len(glob):
        char = glob[i]
        if char == "*":
            j = i
            while j < len(glob) and glob[j] == "*":
                j += 1
            if j - i == 1:
                out.append("[^/]*")
            elif glob.startswith("/", j):
                out.append("(?:.*/)?")
                j += 1
            else:
                out.append(".*")
            i = j
        elif char == "?":
            out.append("[^/]")
            i += 1
        elif char == "[":
            j = i + 1
            if j < len(glob) and glob[j] in "!^":
                j += 1
            if j < len(glob) and glob[j] == "]":  # a leading ] is part of the class
                j += 1
            while j < len(glob) and glob[j] != "]":
                j += 1
            if j >= len(glob):  # never closed: a literal [
                out.append(re.escape(char))
                i += 1
                continue
            body = glob[i + 1:j]
            negated = body[:1] in ("!", "^")
            body = body[1:] if negated else body
            body = body.replace("\\", "\\\\").replace("[", "\\[")
            out.append("[^/" + body + "]" if negated else "[" + body + "]")
            i = j + 1
        else:
            out.append(re.escape(char))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def glob_match(glob, path):
    """Whether the repository-relative `path` matches `glob` as a whole (see _glob_regex)."""
    if path.startswith("./"):
        path = path[2:]
    return _glob_regex(glob).fullmatch(path) is not None


def needed_checks(config, entry, deploying=False, release_checks=None, syncing=False):
    """The checks this job runs, each once: its catalog entry's `checks` in their order (on a release pull
    request of the releasing job, `release_checks` instead: every entry's of the repository), then, when
    the build deploys, the deploy.inputs not among them, in theirs, then, when it syncs, the sync.inputs
    not among those. Raises ConfigError for a name the file does not define: a required status that never
    comes blocks the merge, and on a push the deploy would go out without it (validate_against() says the
    same with the rest of the file's problems)."""
    names = list(entry["checks"] if release_checks is None else release_checks)
    if deploying:
        names += ((config or {}).get("deploy") or {}).get("inputs") or []
    if syncing:
        names += ((config or {}).get("sync") or {}).get("inputs") or []
    names = list(dict.fromkeys(names))
    defined = (config or {}).get("checks") or {}
    missing = [name for name in names if name not in defined]
    if missing:
        raise ConfigError([f"checks: '{name}' is a check {entry.get('id', 'this job')} needs but {CONFIG_FILE} "
                           "does not define it" for name in missing])
    return names


def plan_checks(config, entry, statuses, changed, branch, jenkins_user, deploying=False, release_checks=None,
                syncing=False, tested=None, library="", deferred=None):
    """What to do with each check this job needs (needed_checks(): `entry`'s catalog checks, or
    `release_checks` on a release pull request, then the deploy inputs when `deploying`, then the sync inputs
    when `syncing`), in that order.
    The file's other checks are not planned: another catalog entry of the repository runs them, or nobody
    does (describe warns). A list of

        name, action, reason   action is run, reuse, skip or defer; reason says why, for the build log
        image, run, docker, credentials, junit, archive   what to run it with (docker false, credentials {},
                                                         junit and archive None when the file has none)

    reuse   the commit already has a `success` for the check created by `jenkins_user` (the Jenkins
            user on the git server; on GitHub the App's bot login). Anyone with write access can post
            a status, so a success by somebody else proves nothing and the check runs; a failure, an
            error or a pending of Jenkins' own runs again (that is what a rebuild is for). When that
            success says the check passed under this very plan (PASSED, the same fingerprint), the reason
            says so too, "reused: passed in Jenkins on this commit (plan <fingerprint>)", so a later push
            of the same tree can count it.
    defer   `deferred` ({check: the application that runs it}: deferred_checks(), on a push) names the check,
            this build neither deploys with it nor syncs it, and it has no success of Jenkins' own on the commit:
            another job of the repository runs it on this commit as a deploy input and posts its status. Running
            it here too would only run it twice (a library's coverage, which its docs site deploys from main). Before
            skip and the reuse of a tested tree, which post a success: posted after the other job's result (the
            builds of a commit take turns), that success would hide its failure.
    skip    the check has `paths`, the changed files are known and none matches one of them. An empty
            `paths` is no restriction, and changed None (unknown: no base to compare with) runs it. A
            change to yggdrasil.yml itself matches every check's `paths`: it may move the image or the
            command a check runs with (a Renovate image bump changes nothing else), so the check is run.
    reuse   (of a tested tree) a push to develop or release/*, or a release pull request (`branch` matches
            TESTED_BRANCH, and `tested` given: only the Jenkins library knows a push from a pull request, and
            gives it to those builds alone; a pull request's --branch is its head branch), the
            commit has no result of Jenkins' own for the check, and one of the `tested` commits -- the
            commits with the same tree as this one, in order, each with its statuses -- has a `success` by
            `jenkins_user` whose description says the check passed under the same fingerprint (PASSED):
            "Passed in Jenkins on <its short hash>, the same tree (plan <fingerprint>)". A success that is a
            skip, a reuse that does not name the plan, a pass of another plan (another image or command,
            a renovate/* build without the credentials, another library) proves nothing here: the check runs.
    run     the rest.

    Each entry's `fingerprint` (plan_fingerprint()) is what it runs with and `library`, the version of the
    yggdrasil library that runs it: what a pass is a pass of. `statuses` are (context, state, creator[,
    description]) as `forge.sh get-statuses` prints them (the last of a context counts); `changed` the
    repository-relative paths changed by the build, or None when unknown. A renovate/* branch gets no
    credentials at all: dependency updates come from outside and their checks must never see a secret.
    Neither `config` nor `entry` is changed; config None (no yggdrasil.yml: the repository behaves as before
    the file existed) gives []."""
    if config is None:
        return []
    latest = _latest(statuses)
    # The commits of the same tree count on a push to develop only.
    trees = None
    if tested is not None and TESTED_BRANCH.fullmatch(branch):
        trees = [(commit, _latest(found)) for commit, found in tested]
    no_secrets = branch.startswith("renovate/")
    planned = []
    for name in needed_checks(config, entry, deploying, release_checks, syncing):
        check = config["checks"][name]
        state, creator, description = latest.get(name, (None, None, ""))
        paths = check.get("paths") or []
        what = {"name": name, "image": check["image"], "run": check["run"], "docker": check.get("docker", False),
                "credentials": {} if no_secrets else dict(check.get("credentials") or {}),
                "junit": check.get("junit"), "archive": check.get("archive"),
                "timeout": check.get("timeout"), "quietTimeout": check.get("quietTimeout")}
        fingerprint = plan_fingerprint(what, library)
        own = state is not None and creator == jenkins_user
        same_tree = None if own or trees is None else _passed_on(trees, name, jenkins_user, fingerprint)
        if state == "success" and creator == jenkins_user:
            action = "reuse"
            reason = (f"reused: passed in Jenkins on this commit (plan {fingerprint})"
                      if _passed(state, creator, description, jenkins_user) == fingerprint
                      else f"reused: success by {jenkins_user} on this commit")
        elif name in (deferred or {}) and not (deploying and name in deploy_inputs(config)) \
                and not (syncing and name in sync_inputs(config)):
            action, reason = "defer", (f"left to {deferred[name]}: it runs it on this commit as a deploy input "
                                       f"of a push to {branch}, and posts its status")
        elif (paths and changed is not None and CONFIG_FILE not in changed
              and not any(glob_match(glob, path) for glob in paths for path in changed)):
            action, reason = "skip", f"skipped: no changes under {', '.join(paths)}"
        elif same_tree is not None:
            action, reason = "reuse", f"Passed in Jenkins on {same_tree[:7]}, the same tree (plan {fingerprint})"
        else:
            action = "run"
            if state is None:
                reason = "no earlier result"
            elif state == "success":
                reason = f"success by {creator or 'an unknown user'}, not {jenkins_user}"
            else:
                reason = f"last result: {state}"
            if paths:
                reason += ("; changed files unknown" if changed is None
                           else f"; {CONFIG_FILE} changed" if CONFIG_FILE in changed else "; changed files match")
            if trees and not own:
                reason += "; not passed on the same tree"
        planned.append({"name": name, "action": action, "reason": reason, **what, "fingerprint": fingerprint})
    return planned


def plan_fingerprint(what, library=""):
    """12 hex digits of the SHA-256 of what a planned check runs with -- its name, image, run, docker,
    credentials (variable -> id), junit and archive -- and the version of the yggdrasil library that runs it
    (run-check.sh, the caches). Two plans with the same fingerprint run the same check the same way; paths
    are left out (they decide whether a check runs, not what it runs), and so are timeout and quietTimeout (they
    decide when it is stopped: a pass is a pass under any limit)."""
    fields = {key: what[key] for key in ("name", "image", "run", "docker", "credentials", "junit", "archive")}
    fields["library"] = library
    text = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _latest(statuses):
    """{context: (state, creator, description)}: the last status of each context."""
    latest = {}
    for status in statuses:
        context, state, creator = status[:3]
        latest[context] = (state, creator, status[3] if len(status) > 3 else "")
    return latest


def _passed(state, creator, description, jenkins_user):
    """The fingerprint a status says its check passed under (PASSED), or None: only a success by
    `jenkins_user` says anything."""
    if state != "success" or creator != jenkins_user:
        return None
    match = PASSED.fullmatch(description or "")
    return match.group("fingerprint") if match else None


def _passed_on(trees, name, jenkins_user, fingerprint):
    """The first commit of `trees` ([(commit, _latest())]) on which `name` passed under `fingerprint`, or None."""
    for commit, latest in trees:
        state, creator, description = latest.get(name, (None, None, ""))
        if _passed(state, creator, description, jenkins_user) == fingerprint:
            return commit
    return None


def read_statuses(text):
    """`forge.sh get-statuses` output -> [(context, state, creator, description)]. A line with two columns
    (an older forge.sh) has no creator, so nothing it says is ever reused, and one with three no description;
    blank lines are ignored. The description is the rest of the line (jq's @tsv escapes a tab in it)."""
    statuses = []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        columns = line.split("\t", 3)
        if len(columns) < 2 or not columns[0] or not columns[1]:
            raise ConfigError(f"statuses: not '<context><tab><state><tab><creator><tab><description>': {line!r}")
        statuses.append((columns[0], columns[1], columns[2] if len(columns) > 2 else "",
                         columns[3] if len(columns) > 3 else ""))
    return statuses


def read_tested(text):
    """--tested: one `forge.sh get-statuses` line per status, each after its commit and a tab -> [(commit,
    statuses)], the commits in their first line's order (read_statuses() reads each one's lines)."""
    lines = {}
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if not line:
            continue
        commit, _, status = line.partition("\t")
        if not COMMIT.fullmatch(commit) or status.count("\t") < 2:
            raise ConfigError(f"tested: not '<commit><tab><context><tab><state><tab><creator>...': {line!r}")
        lines.setdefault(commit, []).append(status)
    return [(commit, read_statuses("\n".join(found))) for commit, found in lines.items()]


def _read(path, what):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: cannot read the {what} ({getattr(error, 'strerror', None) or error})") from None


# ---- Command line ----


def describe(catalog, job_id, repo_dir):
    """The document `describe` prints, and whether the job exists is for entry_for() to raise."""
    entry = entry_for(catalog, job_id)
    # A platform component's (never a job) is in no deployable entry: its own entry stands alone.
    entries = entries_of(catalog, entry["repository"]) or [entry]
    repository_checks = cat.repository_checks(catalog, entry["repository"]) or list(entry["checks"])
    try:
        config = load_config(repo_dir)
    except ConfigError as error:
        return {"entry": entry, "config": None, "errors": error.errors, "warnings": [],
                "repositoryChecks": repository_checks, "syncs": False}
    releasing = next((e["id"] for e in cat.repository_entries(catalog).get(entry["repository"], []) if e["releases"]),
                     None)
    # Only the deciding entry copies files, so only it is judged on the section: another job of the
    # repository reads the same file and leaves the section alone.
    syncing = config is not None and "sync" in config and syncs(catalog, entry)
    errors = validate_against(config, entry, job_checks(config, entry, repository_checks, syncing), releasing,
                              {name: cat.repository_model(catalog, name) for name in cat.repository_entries(catalog)}
                              if syncing else None)
    return {"entry": entry, "config": config, "errors": errors, "warnings": unclaimed_checks(config, entries),
            "repositoryChecks": repository_checks, "syncs": syncing}


PLAN_OPTIONS = ("--statuses", "--changed", "--branch")
# plan's options that may be left out: --library, the yggdrasil library's version (part of every fingerprint);
# --tested, the statuses of the commits with the same tree (a push to develop).
PLAN_OPTIONAL = ("--library", "--tested")
# plan's flags, after the options: --deploying, the build deploys afterwards, so the checks deploy.inputs
# names are needed too; --release, a release pull request of the job that releases, so every check main
# requires of the repository is (it deploys production before it merges); --syncing, the build syncs afterwards,
# so the checks sync.inputs names are needed too.
# --push, the build is a push of --branch (not a pull request): the deploy inputs of another application of the
# repository that deploys on a push of that branch are left to it (deferred_checks()).
PLAN_FLAGS = ("--deploying", "--release", "--syncing", "--push")


def plan(catalog, job_id, repo_dir, statuses_file, changed_file, branch, deploying=False, release=False,
         syncing=False, library="", tested_file=None, push=False):
    """The list `plan` prints: plan_checks() for the job's file, with the catalog's Jenkins user. A file
    that is invalid, or breaks the catalog's rules, is a ConfigError naming every problem, and so is
    `release` for a job that does not release. `syncing` is the build's wish (a push to main): it adds the sync
    inputs only for the job that syncs (describe's `syncs`), and nothing for any other, or for a file without
    a sync section. `changed_file` lists one path per line, or is "-" when the changes are unknown;
    `tested_file`, when given, holds the statuses of the commits with the same tree (read_tested()); `push`, that
    the build is a push of `branch`, so deferred_checks() are left to the job that deploys with them."""
    document = describe(catalog, job_id, repo_dir)
    if document["errors"]:
        raise ConfigError(document["errors"])
    if release and document["entry"]["release"] != "deploy":
        # Only the releasing application deploys before the merge; any other job keeps its own checks.
        raise ConfigError(f"--release: {job_id} does not release (no trigger: release environment): "
                          "it runs its own catalog checks")
    statuses = read_statuses(_read(statuses_file, "statuses"))
    changed = None
    if changed_file != "-":
        lines = (line.rstrip("\r") for line in _read(changed_file, "changed files").split("\n"))
        changed = [line for line in lines if line]
    tested = None if tested_file is None else read_tested(_read(tested_file, "tested statuses"))
    deferred = deferred_checks(catalog, document["entry"], document["config"], branch) if push else None
    return plan_checks(document["config"], document["entry"], statuses, changed, branch,
                       cat.forge(catalog)["jenkinsUser"], deploying,
                       document["repositoryChecks"] if release else None, syncing and document["syncs"],
                       tested, library, deferred)


def _command(argv):
    """The function (catalog -> JSON-able) the arguments ask for, or None when they are not a command."""
    if len(argv) == 3 and argv[0] == "describe":
        return lambda catalog: describe(catalog, argv[1], argv[2])
    # The flags come last, each at most once: the options before them stay pairs, so a flag can never be
    # read as the value of one of them.
    words, flags = list(argv), []
    while words and words[-1] in PLAN_FLAGS:
        flags.append(words.pop())
    if len(flags) != len(set(flags)):
        return None
    names = words[3::2]
    if len(words) >= 3 and len(words) % 2 == 1 and words[0] == "plan" and len(names) == len(set(names)) \
            and set(PLAN_OPTIONS) <= set(names) <= set(PLAN_OPTIONS + PLAN_OPTIONAL):
        options = dict(zip(names, words[4::2]))
        return lambda catalog: plan(catalog, words[1], words[2], options["--statuses"], options["--changed"],
                                    options["--branch"], "--deploying" in flags, "--release" in flags,
                                    "--syncing" in flags, options.get("--library", ""), options.get("--tested"),
                                    "--push" in flags)
    return None


def main(argv):
    # Plain LF even on Windows, as catalog.py: shell callers would otherwise read a trailing CR.
    sys.stdout.reconfigure(newline=chr(10))
    command = _command(argv)
    if command is None:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if not pathlib.Path(argv[2]).is_dir():
            raise ConfigError(f"{argv[2]}: not a directory")
        result = command(cat.load())
    except (ConfigError, cat.CatalogError) as error:
        print(f"pipeline_config: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    # describe reports the file's problems in its document and by its status; plan raised them above.
    return 1 if argv[0] == "describe" and result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
