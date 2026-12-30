#!/usr/bin/env python3
"""Applies the branching model's rules to every repository in catalog.yaml, on GitHub or Forgejo.

    python3 scripts/rules.py [--dry-run] [<repo>...]

This file holds the model: what the rules are, worked out from the catalog (desired_rules), and
the git servers' sides that apply it: GitHub rulesets (github_rulesets, apply_github) and Forgejo
settings, branch and tag protections and the Jenkins webhook (apply_forgejo). Importing it needs no
network or token; the token is read when the command runs (GitHub: GH_TOKEN, else `gh auth token`;
Forgejo: FORGE_TOKEN) and goes only in the Authorization header, never in a process argument, a log
or the --dry-run output. --dry-run still reads (GET) from the server, so it needs the token, but
sends no write.

On Forgejo, FORGE_JENKINS_URL and FORGE_WEBHOOK_SECRET (both or neither) add the webhook that tells
Jenkins about pushes, tags and pull requests: <FORGE_JENKINS_URL>/gitea-webhook/post, one per
repository, updated in place (not JENKINS_URL: Jenkins sets that in every build). Forgejo never
returns a webhook's secret, so it cannot be compared: an existing hook is updated only when its url,
events, content type, branch filter or active flag differ, and a changed secret needs the hook
deleted (the next run creates it again). The secret is never printed.

Per repository the model is:

  develop        no direct or force push, no deletion; changes through a pull request whose checks
                 pass (branch-policy, the catalog's checks, and its actionsChecks); merged by the
                 owner and forge.developers
  main           the same, with branch-policy, checks and deploy/<environment> for each release
                 environment instead of actionsChecks; merged only by the Jenkins user for an
                 application, by the owner (and forge.releasers, for release: owner-tag) for a
                 repository that tags its own releases
  release/*      only the owner and forge.releasers push
  version tags   created by the Jenkins user (applications) or the owner and forge.releasers (owner-tag
                 repositories); on
                 GitHub, and on a Forgejo mirror's GitHub copies, moved or deleted by nobody
  yggdrasil.yml  protected on develop (Forgejo): only the owner merges a change to it (what Jenkins
                 runs: images, commands, the credentials a check binds); the Jenkinsfile too, which
                 Jenkins no longer reads but a repository may still carry

A repository with `rules: basic` gets develop, main and master without force push or deletion, and no
other rule (master: a fork's default branch, which the basic model treats like main). So does a
repository whose deciding entry is an application with no `trigger: release` environment (a site
deployed on pushes to main): under the release model only the Jenkins user merges
main, and Jenkins merges main only for a release, which such an application never has, so its main
could never change. A basic repository still gets the repository settings (head branches deleted after
merge; on Forgejo the merge styles too) but keeps its default branch as it is: it may have no develop
at all (a site that only ever had main). On Forgejo when configured it gets the Jenkins webhook too:
Jenkins builds it as well.

Version tags on GitHub: the ruleset `release tags` (update and deletion) has no bypass at all, so not
even the owner, an administrator, moves or deletes one; an owner-tagged repository also gets `release
tag creation` (creation, which administrators bypass: the owner creates those tags). On Forgejo the tag
protection is one list of who may change a matching tag in any way, so whoever creates the tags can also
move and delete them: the accepted gap docs/setup.md (step 12) states. The tag-check Jenkins job finds a
release tag that moved or was deleted, and with a `mirror` every repository's GitHub copy
(<mirror.github>/<repo>) gets the ruleset `mirror tags` (update and deletion, no bypass): the copies keep
the tags as released, the record to repair Forgejo's from. That needs a GitHub token (GH_TOKEN, else `gh
auth token`); without one the Forgejo rules are applied, the copies' are not, and the run exits 1. A copy
GitHub refuses (404: the push mirror has not made it yet; 403: a private copy on a plan without rulesets,
or a token that may not administer it) is reported with its likely cause and skipped, the run goes on with
every later repository, and exits 1 at the end naming the copies. The copies get nothing else: no settings, no branch ruleset (the mirror force-pushes their
branches); a basic repository's copy is not asked at all.

Nothing is deleted on Forgejo. On GitHub one ruleset is: one named `default`, the ad-hoc protection
of the default branch from before github/rulesets.py, as that script always did. A protection the
model no longer has -- a release/* rule or a tag protection (GitHub: a `release tags` or `release tag
creation` ruleset) of a repository turned `rules: basic`, a tag protection
whose pattern the catalog changed -- is left as it is, and the run notes it: deleting it is the owner's
call.

On Forgejo a user is kept on a whitelist (merging, pushing, creating tags) only while they have write
access to the repository: Forgejo leaves anyone else out without an error. The run says so, by name,
when the server's answer is missing someone it was sent -- give that user write access (a
collaborator) and run again.

GitHub cannot restrict who may merge a given file, so `protected_files` (yggdrasil.yml, the
Jenkinsfile) is not applied there. Nor does GitHub get a release/* rule: there
is none today. On GitHub only the actionsChecks are bound to GitHub Actions; Jenkins' contexts
(branch-policy, checks, deploy/<environment>) are bound to nobody.

On Forgejo the owner's emergency override is a forced merge (the web interface's "Merge anyway",
`force_merge` in the API): the protections do not apply to administrators, but a plain merge is
refused while a required check fails. Reference: docs/setup.md, step 12.
"""

import dataclasses
import json
import os
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import catalog as catalog_module  # noqa: E402  (scripts/catalog.py)

# The check that limits a pull request's source branch; every protected branch requires it first.
BRANCH_POLICY = "branch-policy"
# The branches the basic model protects: develop and main, and master, a fork's default branch, treated
# like main (the pipeline checks pull requests into it and pushes to it the same way).
BASIC_BRANCHES = ("develop", "main", "master")


@dataclasses.dataclass(frozen=True)
class RepoRules:
    repo: str                    # repository name under the owner
    model: str                   # "release" | "basic"
    develop_checks: tuple        # required on develop (release model): branch-policy, checks, actionsChecks
    main_checks: tuple           # required on main: branch-policy, checks, deploy/<env>...
    actions_checks: frozenset    # the subset GitHub binds to GitHub Actions
    develop_mergers: tuple       # owner + forge.developers
    main_mergers: tuple          # (forge.jenkinsUser,) for applications, owner + forge.releasers for release:
                                 # owner-tag repositories, (owner,) otherwise
    release_pushers: tuple       # owner + forge.releasers
    tag_pattern: str             # "v*" or the repository's `tags`
    tag_creators: tuple          # as main_mergers: (forge.jenkinsUser,), owner + forge.releasers, or (owner,)
    owner_tags: bool             # the owner creates the version tags (a `repositories` entry), not Jenkins
    protected_files: tuple       # ("Jenkinsfile", "yggdrasil.yml"): on develop only, see forgejo_branch_protections
    # With model "basic" the checks, mergers and protected_files are empty, and the release rules
    # (release_pushers, tag_pattern, tag_creators, owner_tags) keep their defaults but are not applied.


def _unique(*groups):
    """The names of every group, in order, each once."""
    seen = {}
    for group in groups:
        for name in group:
            seen.setdefault(name, None)
    return tuple(seen)


def _rules(repo, model, owner, checks, actions_checks, deploys, main_merger, tag_pattern, tag_creator, developers,
           owner_tags, releasers=(), releases_by_tag=False):
    # releasers push release/* everywhere. Where the owner releases by tag (release: owner-tag) they may also
    # do what the owner does: merge main and create the tags. An application's main and tags stay Jenkins'
    # alone, merged and tagged only after its release environments deployed (and their approvals).
    main_mergers = _unique([main_merger], releasers) if releases_by_tag else (main_merger,)
    tag_creators = _unique([tag_creator], releasers) if releases_by_tag else (tag_creator,)
    if model == "basic":
        return RepoRules(repo=repo, model=model, develop_checks=(), main_checks=(), actions_checks=frozenset(),
                         develop_mergers=(), main_mergers=(), release_pushers=(owner,), tag_pattern=tag_pattern,
                         tag_creators=(tag_creator,), owner_tags=owner_tags, protected_files=())
    return RepoRules(
        repo=repo,
        model=model,
        # branch-policy first, then the catalog's order; a name listed twice (or listed as
        # branch-policy itself) is required once.
        develop_checks=_unique([BRANCH_POLICY], checks, actions_checks),
        main_checks=_unique([BRANCH_POLICY], checks, [f"deploy/{environment}" for environment in deploys]),
        actions_checks=frozenset(actions_checks),
        develop_mergers=_unique([owner], developers),
        main_mergers=main_mergers,
        release_pushers=_unique([owner], releasers),
        tag_pattern=tag_pattern,
        tag_creators=tag_creators,
        owner_tags=owner_tags,
        # yggdrasil.yml is what Jenkins runs for the repository; the Jenkinsfile is no longer read (every job
        # runs jenkins/Jenkinsfile.default) and stays listed, harmlessly, for repositories that carry one.
        protected_files=("Jenkinsfile", "yggdrasil.yml"),
    )


def desired_rules(catalog):
    """The rules of every repository of the catalog, one set each, in catalog.repository_names() order:
    the applications' repositories first (catalog order), then the `repositories` entries'. Applications
    are deployable ones only (platform components live in this repository and have none).

    A repository may back several catalog entries (an application's `repository`, else its id; a
    `repositories` entry's id): an application and its docs site, a library and its docs application.
    One entry decides the model, who merges main, who pushes release branches and the tags: the one that
    releases (an application with a trigger: release environment, or a `repositories` entry whose release
    is not none; catalog.py allows at most one), else the `repositories` entry, else the first
    application. A deciding application that does not release gets the basic model (the module's
    docstring says why). The required checks and actionsChecks are those of every entry, the deciding one's
    first, so each job's statuses are required."""
    owner = catalog["owner"]
    forge = catalog_module.forge(catalog)
    jenkins, developers, releasers = forge["jenkinsUser"], forge["developers"], forge["releasers"]

    modelled = []
    # catalog.repository_entries: the grouping and the deciding entry (first), shared with
    # pipeline_config.py, whose release pull requests run the same checks main requires here.
    for repo, entries in catalog_module.repository_entries(catalog).items():
        deciding = entries[0]
        if deciding["kind"] == "application":
            # Jenkins merges an application's main and creates its v* tags -- on a release, so only an
            # application that has one gets the release model. One that deploys on branches alone (a site
            # on main) would otherwise have a main nobody may change: basic, like a repository with no
            # branch policy. The deciding application releases whenever any entry of the repository does.
            model = catalog_module.repository_model(catalog, repo)
            merger, tags, owner_tags, by_tag = jenkins, "v*", False, False
        else:
            # The owner releases these by hand: they merge main and create the tags themselves (and so may
            # forge.releasers, for a release: owner-tag entry).
            entry = deciding["entry"]
            model, merger, owner_tags = catalog_module.repository_model(catalog, repo), owner, True
            by_tag = entry["release"] == "owner-tag"
            tags = entry["tags"] if by_tag else "v*"
        deploys = [env["id"] for e in entries if e["kind"] == "application"
                   for env in catalog_module.resolve(catalog, e["id"]) if env["trigger"] == "release"]
        modelled.append(_rules(repo, model, owner, catalog_module.entries_union(entries, "checks"),
                               catalog_module.entries_union(entries, "actionsChecks"), _unique(deploys),
                               merger, tags, merger, developers, owner_tags=owner_tags, releasers=releasers,
                               releases_by_tag=by_tag))
    return modelled


# --- Talking to the git servers ---------------------------------------------------------------------

class ApiError(Exception):
    """A request the server answered with a non-2xx status (status 0: no answer at all)."""

    def __init__(self, method, path, status, message):
        super().__init__(f"{method} {path}: {status} {message}")
        self.method, self.path, self.status, self.message = method, path, status, message


class Api:
    """A small JSON client for one git server's REST API. The token only ever goes in the
    Authorization header (`<scheme> <token>`: Bearer for GitHub, token for Forgejo), never in the URL,
    a process argument or an error message."""

    def __init__(self, base, token, scheme, headers=None):
        self.base = base.rstrip("/")
        self._token = token
        self._headers = {"Accept": "application/json", **(headers or {}), "Authorization": f"{scheme} {token}"}

    def request(self, method, path, body=None, timeout=60):
        """The parsed JSON answer, or None when the answer is empty. `path` starts with a slash. `timeout`
        (seconds) is how long the server may stay silent; a request that does long work (a repository
        migration) asks for more."""
        headers = dict(self._headers)
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            raise ApiError(method, path, error.code, self._message(error.read())) from None
        except (urllib.error.URLError, OSError) as error:
            raise ApiError(method, path, 0, self._scrub(str(getattr(error, "reason", error)))) from None
        return json.loads(text) if text.strip() else None

    def _scrub(self, text):
        return text.replace(self._token, "***") if self._token else text

    def _message(self, raw):
        """The server's explanation: the `message` of a JSON answer, else the (short) text."""
        text = raw.decode("utf-8", errors="replace").strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and parsed.get("message"):
                text = str(parsed["message"])
        except ValueError:
            pass
        return self._scrub(text[:500])


def find_github_token():
    """GH_TOKEN, else what `gh auth token` prints (read from its output; the token is never passed
    to a process), else ""."""
    token = os.environ.get("GH_TOKEN", "").strip()
    if token:
        return token
    try:
        done = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, encoding="utf-8")
        return done.stdout.strip() if done.returncode == 0 else ""
    except OSError:
        return ""


def github_token():
    """find_github_token(), refusing to go on without one."""
    token = find_github_token()
    if not token:
        sys.exit("no GitHub token: set GH_TOKEN, or log in with `gh auth login`")
    return token


# --- GitHub: rulesets ---------------------------------------------------------------------------------

# GitHub Actions' app id. Only the actionsChecks are bound to it, so a status someone posts under
# the same name from elsewhere cannot satisfy them. Jenkins' statuses (branch-policy, checks,
# deploy/<environment>) are left unbound: Jenkins posts them under whatever identity the installation
# uses, and that identity can be replaced without editing this.
GITHUB_ACTIONS = 15368

GITHUB_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}

# GitHub's REST API: a GitHub installation's server (catalog.py forge()), and where a Forgejo
# installation's mirror keeps its copies.
GITHUB_API = "https://api.github.com"

# Repository administrators (the owner) bypass the branch rulesets and the creation of an owner-tagged
# repository's tags -- for emergencies, and because the owner is who creates those tags. Not the rule that
# keeps version tags from moving or being deleted: nobody bypasses that one (NO_BYPASS).
GITHUB_ADMIN_BYPASS = [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
NO_BYPASS = []

# The rulesets of version tags this script makes, on a GitHub repository or a Forgejo repository's GitHub
# copy: a repository that no longer has one in its model keeps it, with a note (see _stale).
TAG_RULESETS = ("release tags", "release tag creation")
MIRROR_TAGS = "mirror tags"


def _status_checks(names, bound=frozenset()):
    return {
        "type": "required_status_checks",
        "parameters": {
            "strict_required_status_checks_policy": False,
            "do_not_enforce_on_create": False,
            "required_status_checks": [
                {"context": name, **({"integration_id": GITHUB_ACTIONS} if name in bound else {})} for name in names],
        },
    }


def _pull_request(methods):
    return {
        "type": "pull_request",
        "parameters": {
            # A single maintainer cannot approve their own pull request, and Jenkins merges release
            # pull requests itself: the checks are the gate, not reviews.
            "required_approving_review_count": 0,
            "dismiss_stale_reviews_on_push": False,
            "require_code_owner_review": False,
            "require_last_push_approval": False,
            "required_review_thread_resolution": False,
            "allowed_merge_methods": methods,
        },
    }


def _ruleset(name, target, ref, rule_list, bypass=GITHUB_ADMIN_BYPASS):
    return {
        "name": name,
        "target": target,
        "enforcement": "active",
        "bypass_actors": list(bypass),
        "conditions": {"ref_name": {"include": [ref], "exclude": []}},
        "rules": rule_list,
    }


def _fixed_tags(name, r):
    """A version names one commit forever: a ruleset that keeps the repository's version tags from moving
    or being deleted, which nobody bypasses -- the owner neither, an administrator: these tags are the
    record a moved or deleted Forgejo tag is repaired from (docs/setup.md, step 12). To fix a tag that is
    wrong, the owner edits the ruleset on GitHub first."""
    return _ruleset(name, "tag", f"refs/tags/{r.tag_pattern}", [{"type": "update"}, {"type": "deletion"}],
                    bypass=NO_BYPASS)


def github_rulesets(r):
    """The ruleset payloads of one repository, in the order they are written: `develop`, `main`, for an
    owner-tagged repository `release tag creation`, and (release model) `release tags`. The first three names are the ones
    github/rulesets.py always used, so existing rulesets are updated in place. A basic repository gets
    `develop`, `main` and `master` (BASIC_BRANCHES)."""
    if r.model == "basic":
        # Protection from deletion and force push, nothing else: no pull request, checks or tags.
        return [_ruleset(name, "branch", f"refs/heads/{name}", [{"type": "deletion"}, {"type": "non_fast_forward"}])
                for name in BASIC_BRANCHES]

    # A repository the owner tags: only the owner creates its tags, through the bypass of a ruleset of its
    # own -- in the same ruleset as `update` and `deletion`, the bypass would let the owner move and delete
    # them too. An application's tags are created by Jenkins, which a creation rule would lock out. It is
    # written before `release tags`: an older `release tags` held the creation rule, and a run that stopped
    # between the two writes must not leave the creation of the tags unrestricted.
    creation = ([_ruleset("release tag creation", "tag", f"refs/tags/{r.tag_pattern}", [{"type": "creation"}])]
                if r.owner_tags else [])

    return [
        _ruleset("develop", "branch", "refs/heads/develop", [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            _pull_request(["squash", "merge"]),
            _status_checks(r.develop_checks, r.actions_checks),
        ]),
        _ruleset("main", "branch", "refs/heads/main", [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            # Merge commits only: squashing a release would give main commits develop never had, and
            # the next release branch would conflict.
            _pull_request(["merge"]),
            _status_checks(r.main_checks),
        ]),
        *creation,
        _fixed_tags("release tags", r),
    ]


def github_mirror_rulesets(r):
    """The ruleset payloads of a Forgejo repository's GitHub copy (a Forgejo installation with a `mirror`):
    `mirror tags` alone, for the release model (a basic repository has no version tags). No creation rule
    (the mirror creates the tags), no branch ruleset and no settings: the mirror force-pushes the branches
    and the copy is Forgejo's, nothing of it the owner changes on GitHub. A mirror push that would move or
    delete a version tag is refused, and Forgejo shows that mirror sync failing: intended."""
    if r.model == "basic":
        return []
    return [_fixed_tags(MIRROR_TAGS, r)]


def _github_write(api, dry_run, method, path, body, done, would):
    """One write to GitHub as lines: sent (and `done` reported), or with dry_run only described."""
    if dry_run:
        yield f"  would {would}: {method} {path}"
        if body is not None:
            yield "    " + json.dumps(body)
    else:
        api.request(method, path, body)
        yield f"  {done}"


def _ruleset_steps(api, base, payloads, dry_run):
    """The repository's rulesets made or updated: matched by name, updated in place. Yields lines, and
    returns {name: id} of the rulesets the repository had."""
    existing = {entry["name"]: entry["id"] for entry in api.request("GET", f"{base}/rulesets?per_page=100") or []}
    for payload in payloads:
        name = payload["name"]
        if name in existing:
            yield from _github_write(api, dry_run, "PUT", f"{base}/rulesets/{existing[name]}", payload,
                                     f"updated ruleset '{name}'", f"update ruleset '{name}'")
        else:
            yield from _github_write(api, dry_run, "POST", f"{base}/rulesets", payload,
                                     f"created ruleset '{name}'", f"create ruleset '{name}'")
    return existing


def _github_steps(api, owner, r, dry_run):
    """What applying one repository does, as lines, as it happens (a generator, so a failure halfway
    still shows what was done before it)."""
    base = f"/repos/{owner}/{r.repo}"
    yield f"{owner}/{r.repo}"

    # A basic repository keeps its default branch: it may have no develop (a site that only had main).
    if r.model == "basic":
        settings = {"delete_branch_on_merge": True}
        yield from _github_write(api, dry_run, "PATCH", base, settings, "delete head branches on merge",
                                 "delete head branches on merge")
    else:
        settings = {"default_branch": "develop", "delete_branch_on_merge": True}
        yield from _github_write(api, dry_run, "PATCH", base, settings,
                                 "default branch develop, delete head branches on merge",
                                 "set the default branch to develop and delete head branches on merge")

    payloads = github_rulesets(r)
    existing = yield from _ruleset_steps(api, base, payloads, dry_run)

    # The previous, ad-hoc protection of the default branch: the rulesets above replace it, and it
    # would otherwise start protecting develop, with its own different rules, once develop is the default.
    if "default" in existing:
        yield from _github_write(api, dry_run, "DELETE", f"{base}/rulesets/{existing['default']}", None,
                                 "removed ruleset 'default'", "remove ruleset 'default'")

    # A ruleset the repository's model no longer has -- a tag one of a repository turned `rules: basic`, of
    # an owner-tagged one that became an application, the `master` one of a basic repository turned
    # release -- is kept: the run says so, the owner decides.
    for name in sorted(((set(TAG_RULESETS) | {"master"}) & set(existing)) - {p["name"] for p in payloads}):
        yield f"  {_stale('ruleset', name)}"


def _mirror_steps(api, mirror_owner, r, dry_run):
    """What applying one repository's GitHub copy (<mirror_owner>/<repo>) does, as lines, as it happens:
    github_mirror_rulesets, matched by name and updated in place like _github_steps' rulesets. A basic
    repository has none, and its copy is not even asked: it may not exist yet, or be a private one GitHub
    refuses rulesets on (a free plan), which must cost nothing."""
    base = f"/repos/{mirror_owner}/{r.repo}"
    yield f"{mirror_owner}/{r.repo} (the GitHub copy)"
    payloads = github_mirror_rulesets(r)
    if not payloads:
        yield "  no version tags (rules: basic): nothing to apply"
        return
    yield from _ruleset_steps(api, base, payloads, dry_run)


def _stale(kind, name):
    """The note for a protection the model no longer has, which is never deleted."""
    return (f"note: {kind} '{name}' is not in this repository's model any more; left as it is "
            "(delete it by hand if it is stale)")


def apply_github(api, owner, r, dry_run):
    """Sets one repository's settings and rulesets on GitHub; rulesets are matched by name and
    updated in place. Returns the lines of what it did (or, with dry_run, would do: no write is sent)."""
    return list(_github_steps(api, owner, r, dry_run))


def apply_mirror(api, mirror_owner, r, dry_run):
    """Sets one repository's GitHub copy's rulesets (github_mirror_rulesets), under the mirror's GitHub
    user or organisation. Returns the lines of what it did (or, with dry_run, would do)."""
    return list(_mirror_steps(api, mirror_owner, r, dry_run))


# --- Forgejo: settings, protections, tags, webhook ----------------------------------------------------

# The branch protections either model makes (forgejo_branch_protections).
MODEL_BRANCHES = {"develop", "main", "release/*", *BASIC_BRANCHES}

# What Jenkins is told about: branches and tags appearing and disappearing, pushes, pull requests.
WEBHOOK_EVENTS = ["create", "delete", "push", "pull_request"]


def forgejo_settings(model="release"):
    """The repository settings this script owns: develop is the default branch (release model only),
    merged branches are deleted, merge commits (and squashes, for develop) are allowed, rebasing is not.
    A basic repository keeps the default branch it was migrated with: it may have no develop at all."""
    settings = {"default_branch": "develop", "default_delete_branch_after_merge": True, "allow_merge_commits": True,
                "allow_squash_merge": True, "allow_rebase": False, "allow_rebase_explicit": False,
                "default_merge_style": "merge"}
    if model == "basic":
        del settings["default_branch"]
    return settings


def forgejo_branch_protections(r):
    """The branch protections of one repository, `rule_name` being the branch pattern. Every one leaves
    the owner (an administrator) unbound -- `apply_to_admins: false` -- for emergencies. Forgejo blocks
    force push and deletion under any protection."""
    if r.model == "basic":
        # Pushing allowed, and every other rule the release model sets turned off explicitly, so a
        # repository turned basic loses them (and they are compared on every run).
        return [{"rule_name": name, "enable_push": True, "enable_merge_whitelist": False, "enable_status_check": False,
                 "status_check_contexts": [], "protected_file_patterns": "", "apply_to_admins": False}
                for name in BASIC_BRANCHES]

    def guarded(name, mergers, checks, files):
        # Nobody pushes: a change gets in through a pull request that the checks passed, merged by
        # the listed users. `files` are protected files: a pull request that changes one can be merged
        # only by someone who may push to the branch (the owner), whoever else is on the merge list.
        return {"rule_name": name, "enable_push": False,
                "enable_merge_whitelist": True, "merge_whitelist_usernames": list(mergers),
                "enable_status_check": True, "status_check_contexts": list(checks),
                "required_approvals": 0, "protected_file_patterns": ";".join(files),
                "apply_to_admins": False}

    # The protected files are protected on develop only: every change to them reaches develop through a
    # merge the owner makes. main receives only snapshots of develop, merged by Jenkins, which a
    # protected file there would stop whenever a release changes yggdrasil.yml.
    return [guarded("develop", r.develop_mergers, r.develop_checks, r.protected_files),
            guarded("main", r.main_mergers, r.main_checks, ()),
            # Release branches are pushed to directly, by the owner and forge.releasers.
            {"rule_name": "release/*", "enable_push": True, "enable_push_whitelist": True,
             "push_whitelist_usernames": list(r.release_pushers), "enable_merge_whitelist": False,
             "apply_to_admins": False}]


def forgejo_tag_protection(r):
    """Who may create the repository's version tags (release model only: a basic repository has none).
    Forgejo's tag protection is one list of who may change a matching tag in any way, so they may also
    move and delete them: an accepted gap, which docs/setup.md (step 12) states and the live tests pin;
    the tag-check job detects it, and the GitHub copies (mirror tags) are the record to repair from."""
    return {"name_pattern": r.tag_pattern, "whitelist_usernames": list(r.tag_creators)}


def forgejo_webhook(webhook):
    """The hook Jenkins' Gitea plugin listens to: `webhook` is {"url", "secret"}."""
    return {"type": "gitea", "active": True, "events": list(WEBHOOK_EVENTS), "branch_filter": "*",
            "config": {"url": webhook["url"], "content_type": "json", "secret": webhook["secret"]}}


def _differs(current, desired):
    """Whether the server's object differs from the desired one in a field the desired one sets. The
    server answers with many more fields, and lists (whitelists, events) in any order, so only the
    desired fields are compared, lists as sets."""
    for key, want in desired.items():
        have = current.get(key)
        if isinstance(want, list):
            if set(have or []) != set(want):
                return True
        elif have != want:
            return True
    return False


def _write_step(api, dry_run, method, path, body, done, would, shown=None, what=None):
    """One write as lines: sent (and `done` reported), or with dry_run only described. `shown` is the
    body to print when it differs from the one sent (so a secret can be masked). `what` names the
    protection, for the warning about users the server left off its whitelists."""
    if dry_run:
        yield f"  would {would}: {method} {path}"
        if body is not None:
            yield "    " + json.dumps(body if shown is None else shown)
    else:
        answer = api.request(method, path, body)
        yield f"  {done}"
        if what is not None:
            yield from _left_out(body, answer or {}, what)


# The whitelists of branch and tag protections: Forgejo keeps only users with write access on them.
WHITELISTS = {"merge_whitelist_usernames": "merge", "push_whitelist_usernames": "push",
              "whitelist_usernames": "create tags"}


def _left_out(sent, answer, what):
    """A warning for each whitelist the server's answer is missing a user of. Forgejo drops a user
    without write access to the repository without saying so; the protection would then look changed
    on every run, and the user could not do what the model says they do."""
    for field, verb in WHITELISTS.items():
        missing = sorted(set(sent.get(field) or []) - set(answer.get(field) or []))
        if missing:
            yield (f"  warning: Forgejo left {', '.join(missing)} off who may {verb} ({what}): "
                   "give them write access to the repository and run again")


def _forgejo_steps(api, owner, r, webhook, dry_run):
    """What applying one repository does, as lines, as it happens (a generator, like _github_steps).
    A write is sent only when the server's object differs in a field this script owns."""
    base = f"/repos/{owner}/{r.repo}"
    yield f"{owner}/{r.repo}"

    def write(*args, **kwargs):
        return _write_step(api, dry_run, *args, **kwargs)

    settings = forgejo_settings(r.model)
    if _differs(api.request("GET", base) or {}, settings):
        if "default_branch" in settings:
            yield from write("PATCH", base, settings,
                             "default branch develop, delete head branches on merge, merge settings",
                             "set the default branch to develop, delete head branches on merge and set the merge "
                             "settings")
        else:
            yield from write("PATCH", base, settings, "delete head branches on merge, merge settings (default "
                             "branch kept)", "delete head branches on merge and set the merge settings")
    else:
        yield "  repository settings unchanged"

    existing = {p.get("rule_name") or p.get("branch_name"): p
                for p in api.request("GET", f"{base}/branch_protections") or []}
    desired = forgejo_branch_protections(r)
    for payload in desired:
        name = payload["rule_name"]
        body = {k: v for k, v in payload.items() if k != "rule_name"}
        if name not in existing:
            yield from write("POST", f"{base}/branch_protections", payload, f"protected branch '{name}'",
                             f"protect branch '{name}'", what=f"branch '{name}'")
        elif _differs(existing[name], body):
            # The pattern goes in the path as one segment: release/* must not read as a sub-path.
            yield from write("PATCH", f"{base}/branch_protections/{urllib.parse.quote(name, safe='')}", body,
                             f"updated protection of branch '{name}'", f"update the protection of branch '{name}'",
                             what=f"branch '{name}'")
        else:
            yield f"  protection of branch '{name}' unchanged"
    # Only what the model itself may have made is noted: other protections are the owner's own.
    for name in sorted((MODEL_BRANCHES & set(existing)) - {p["rule_name"] for p in desired}):
        yield f"  {_stale('branch protection', name)}"

    tags = {t["name_pattern"]: t for t in api.request("GET", f"{base}/tag_protections") or []}
    for pattern in sorted(set(tags) - ({r.tag_pattern} if r.model == "release" else set())):
        yield f"  {_stale('tag protection', pattern)}"
    if r.model == "release":
        tag = forgejo_tag_protection(r)
        found = tags.get(r.tag_pattern)
        if found is None:
            yield from write("POST", f"{base}/tag_protections", tag, f"protected tags '{r.tag_pattern}'",
                             f"protect tags '{r.tag_pattern}'", what=f"tags '{r.tag_pattern}'")
        elif _differs(found, tag):
            yield from write("PATCH", f"{base}/tag_protections/{found['id']}", tag,
                             f"updated tag protection '{r.tag_pattern}'", f"update the tag protection '{r.tag_pattern}'",
                             what=f"tags '{r.tag_pattern}'")
        else:
            yield f"  tag protection '{r.tag_pattern}' unchanged"

    if webhook is not None:
        yield from _webhook_steps(api, base, webhook, write)


def _hook_events(answered, sent):
    """A hook's events as they were sent. Forgejo stores "pull_request" as the whole group and answers
    with it spelled out (pull_request, pull_request_assign, pull_request_sync, ...): an event that is a
    sent one's sub-event is folded back into it, so an unchanged hook does not look changed."""
    return [event for event in answered
            if event in sent or not any(event.startswith(f"{group}_") for group in sent)]


def _webhook_steps(api, base, webhook, write):
    desired = forgejo_webhook(webhook)
    # Shown instead of the body when describing a write: the secret is never printed.
    shown = {**desired, "config": {**desired["config"], "secret": "***"}}
    found = next((h for h in api.request("GET", f"{base}/hooks") or []
                  if (h.get("config") or {}).get("url") == webhook["url"]), None)
    if found is None:
        yield from write("POST", f"{base}/hooks", desired, "created the Jenkins webhook", "create the Jenkins webhook",
                         shown=shown)
        return
    # Forgejo does not return a hook's secret, so it cannot be compared: only the fields it does return
    # decide whether the hook is rewritten (and the secret with it).
    owned = {k: desired[k] for k in ("active", "events", "branch_filter")}
    owned["content_type"] = desired["config"]["content_type"]
    seen = {**found, "content_type": (found.get("config") or {}).get("content_type"),
            "events": _hook_events(found.get("events") or [], desired["events"])}
    if _differs(seen, owned):
        yield from write("PATCH", f"{base}/hooks/{found['id']}", desired, "updated the Jenkins webhook",
                         "update the Jenkins webhook", shown=shown)
    else:
        yield "  Jenkins webhook unchanged (its secret cannot be read: to change it, delete the hook and run again)"


def apply_forgejo(api, owner, r, webhook, dry_run):
    """Sets one repository's settings, branch protections, tag protection and (webhook given as
    {"url", "secret"}) Jenkins webhook on Forgejo. Returns the lines of what it did (or, with dry_run,
    would do: no write is sent). The secret is not in any of them."""
    return list(_forgejo_steps(api, owner, r, webhook, dry_run))


# --- Command line -------------------------------------------------------------------------------------

USAGE = """usage: python3 scripts/rules.py [--dry-run] [<repo>...]

Applies the branching model's rules to every repository of catalog.yaml (or only the <repo>s given) on
the catalog's git server. --dry-run reads from the server but sends no write.

  GitHub (no forge block, or forge.type github)
    GH_TOKEN         a token with repository administration; else `gh auth token` is used
  Forgejo (forge.type forgejo)
    FORGE_TOKEN      a token with write:repository (required)
    FORGE_JENKINS_URL, FORGE_WEBHOOK_SECRET
                     both or neither: they add the Jenkins webhook
                     <FORGE_JENKINS_URL>/gitea-webhook/post; with neither, webhooks are skipped
                     (JENKINS_URL, which Jenkins sets in every build, is not read). A hook's secret
                     cannot be read back, so to change it delete the hook in Forgejo and run again.
  Forgejo with a mirror (catalog.yaml mirror)
    GH_TOKEN         a token with administration of the GitHub copies (<mirror.github>/<repo>); else
                     `gh auth token` is used. Each copy gets the ruleset `mirror tags`: nobody moves or
                     deletes a version tag there. Without a token the Forgejo rules are still applied,
                     the mirror tags are not, and the run exits 1. A copy GitHub refuses (missing,
                     or private on a free plan) is skipped with its error; the run goes on and exits 1.

The tokens and the secret are never printed."""


def _forgejo_connection(forge):
    """(api, webhook, secret): the Forgejo client and, when FORGE_JENKINS_URL and FORGE_WEBHOOK_SECRET
    are set, the webhook to apply (else None). Refuses before any request on a missing token or only
    one of the two webhook variables."""
    token = os.environ.get("FORGE_TOKEN", "").strip()
    if not token:
        sys.exit("no Forgejo token: set FORGE_TOKEN")
    jenkins = os.environ.get("FORGE_JENKINS_URL", "").strip()
    secret = os.environ.get("FORGE_WEBHOOK_SECRET", "").strip()
    if bool(jenkins) != bool(secret):
        sys.exit("set FORGE_JENKINS_URL and FORGE_WEBHOOK_SECRET together (or neither, to skip webhooks): "
                 + ("FORGE_WEBHOOK_SECRET" if jenkins else "FORGE_JENKINS_URL") + " is missing")
    webhook = {"url": jenkins.rstrip("/") + "/gitea-webhook/post", "secret": secret} if jenkins else None
    return Api(forge["api"], token, "token"), webhook, secret


def _copy_refusal_cause(error):
    """Why GitHub most likely refused a copy, in brackets after its error, or "" when its answer does not say:
    the status alone is not enough (403 is both a token without the permission and a plan without rulesets),
    so GitHub's own words decide."""
    message = error.message.lower()
    if error.status == 401:
        return " (GitHub did not accept the token: it is wrong, expired or revoked)"
    if error.status == 404:
        return " (the push mirror has not made this copy yet, or the token cannot see it)"
    if error.status == 403 and ("resource not accessible" in message or "admin rights" in message):
        return (" (the token may not administer this copy: it needs Administration: read and write on it, and a "
                "fine-grained token must list the repository)")
    if error.status == 403 and "upgrade" in message:
        return " (a private copy on a plan without rulesets)"
    return ""


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--help" in argv or "-h" in argv:
        print(USAGE)
        sys.exit(0)
    bad_options = [a for a in argv if a.startswith("-") and a != "--dry-run"]
    if bad_options:
        sys.exit(f"unknown option: {', '.join(bad_options)}\n{USAGE}")
    dry_run = "--dry-run" in argv
    only = [a for a in argv if not a.startswith("-")]

    try:
        catalog = catalog_module.load()
    except catalog_module.CatalogError as error:
        sys.exit(str(error))
    modelled = desired_rules(catalog)

    unknown = set(only) - {r.repo for r in modelled}
    if unknown:
        sys.exit(f"not repositories in catalog.yaml: {', '.join(sorted(unknown))}")

    forge = catalog_module.forge(catalog)
    secret = ""
    mirror, mirror_api = None, None
    copies_failed = []  # the repositories whose GitHub copy GitHub refused
    if forge["type"] == "forgejo":
        api, webhook, secret = _forgejo_connection(forge)
        if webhook is None:
            print("webhooks skipped: FORGE_JENKINS_URL and FORGE_WEBHOOK_SECRET are not set", flush=True)
        # The GitHub copies of a mirror: the record a moved or deleted Forgejo tag is repaired from, so
        # their tags are fixed too. Without a GitHub token Forgejo's rules are still applied (they need
        # none), and the run fails at the end: the catalog asks for the copies, and an exit 0 would read
        # as if they were protected.
        mirror = catalog_module.mirror(catalog)
        if mirror is not None:
            token = find_github_token()
            if token:
                mirror_api = Api(GITHUB_API, token, "Bearer", GITHUB_HEADERS)
            else:
                print(f"mirror tags not applied: no GitHub token for the copies under {mirror['github']} "
                      "(set GH_TOKEN, or log in with `gh auth login`)", flush=True)

        def steps(r):
            yield from _forgejo_steps(api, catalog["owner"], r, webhook, dry_run)
            if mirror_api is None:
                return
            # A copy GitHub refuses -- one the push mirror has not made yet (404), a private one on a free
            # plan or a token that may not administer it (403) -- is reported with its likely cause, and the
            # run goes on: every later repository still gets its Forgejo rules. It fails at the end, naming
            # the copies.
            try:
                yield from _mirror_steps(mirror_api, mirror["github"], r, dry_run)
            except ApiError as error:
                copies_failed.append(r.repo)
                yield (f"{r.repo} (GitHub copy {mirror['github']}/{r.repo}): not applied: {error}"
                       f"{_copy_refusal_cause(error)}")
    else:
        api = Api(forge["api"], github_token(), "Bearer", GITHUB_HEADERS)

        def steps(r):
            return _github_steps(api, catalog["owner"], r, dry_run)

    for r in modelled:
        if only and r.repo not in only:
            continue
        try:
            for line in steps(r):
                print(line, flush=True)
        except ApiError as error:
            # A server may echo what it was sent: the webhook secret is masked like the token is.
            sys.exit(f"{r.repo}: {str(error).replace(secret, '***') if secret else error}")

    # What the run did on Forgejo, for the two endings below: a dry run wrote nothing there either.
    forgejo = ("this was a dry run: nothing was written to Forgejo either" if dry_run
               else "the Forgejo rules above were applied")
    if mirror is not None and mirror_api is None:
        sys.exit(f"the mirror tags were not applied to the GitHub copies under {mirror['github']}: no GitHub token "
                 f"(set GH_TOKEN, or log in with `gh auth login`, and run again); {forgejo}")
    if copies_failed:
        count = len(copies_failed)
        sys.exit(f"the mirror tags were not applied to {count} GitHub {'copy' if count == 1 else 'copies'}: "
                 f"{', '.join(copies_failed)} (each one's error and its likely cause are above); {forgejo}")


if __name__ == "__main__":
    main()
