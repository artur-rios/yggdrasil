"""Static tests of the pipeline library, jenkins/library/vars/yggdrasilPipeline.groovy.

    python3 -m unittest discover -s scripts -p test_pipeline_library.py

They read the Groovy and never run it: there is no Groovy or Jenkins here, and the live suite (Task 10 of
plan 3, gated by YGG_JENKINS_TESTS=1) is what proves the flow. What these pin are the library's security
rules, the ones a later edit could break without any test noticing:

  - a credential is bound only through the allow-list helpers: the forge's own ids live in
    forgeCredential() alone, and a check binds only the ids its plan names (withCheckCredentials);
  - the write credential is asked for by reportStatus() alone, which posts from the controller (outside
    node()), so neither the ci nor the release agent ever holds it;
  - nothing waits (sleep, input) while holding an agent;
  - no `sh` script is a Groovy string with interpolation: every value reaches the shell as an
    environment variable, so a branch name, a check's command or an image cannot rewrite the script.

How honest this is: Groovy is not parsed here. A small lexer blanks comments and string literals (so a
brace or a word inside them does not count), braces are matched to find each top-level function and each
node(...) { } block, and a function's calls are the names followed by "(" in its body. Calls are followed
transitively from a node block through the library's own functions, so moving a sleep into a helper that
a node block calls is still caught; but a call through a variable (a closure passed around, a method
called by name) or dynamic dispatch is invisible, and the lexer's guess between a slashy string and a
division is a heuristic. The rules below are written so that the code they accept is easy to read as
correct, not so that every possible evasion is caught.
"""

import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

import catalog as catalog_module

ROOT = pathlib.Path(__file__).resolve().parent.parent
LIBRARY = ROOT / "jenkins" / "library" / "vars" / "yggdrasilPipeline.groovy"

# The Jenkins credential ids of the forge itself (platform/jenkins/controller/casc.*.yaml).
FORGE_CREDENTIAL_IDS = ("forge-read", "forge-write", "forge-webhook", "github-app", "github-read")
# Constants whose value is a shell script, accepted as `sh(script: <NAME>, ...)` when the constant itself
# is a single-quoted literal (checked below).
SCRIPT_CONSTANTS = ("TOOL", "LINK_GUARD", "RELEASE_SUMS", "DUPLICATE_NAMES")
# A top-level function definition: a return type (or def) at the start of a line, then name(.
FUNCTION = re.compile(r"^(?:def|void|String|Map|List|boolean|int|long|Object)\s+([A-Za-z_]\w*)\s*\(", re.M)
CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
# Characters after which a `/` starts a slashy string (a regular expression) rather than a division.
SLASHY_AFTER = set("(=,~[:!&|?{;}+-*") | {""}


def lex(source):
    """-> (code, masked, strings).

    code     the source with comments blanked (strings kept), so a regex can look at literal arguments
    masked   comments blanked (spaces) and string literals blanked (NULs), for brace matching and
             finding calls
    strings  [(start, end, opening quote, body)] for every string literal, slashy strings included

    Blanking keeps every newline and the length, so offsets are the source's. A GString's ${...} is
    skipped as part of its string (strings nested in it included)."""
    n = len(source)
    code = list(source)
    masked = list(source)
    strings = []

    def blank(chars, start, end, filler=" "):
        for k in range(start, end):
            if chars[k] != "\n":
                chars[k] = filler

    def string_end(start, quote):
        """The offset just after the literal that opens with `quote` at `start`."""
        i = start + len(quote)
        triple = len(quote) == 3
        while i < n:
            c = source[i]
            if c == "\\":
                i += 2
                continue
            if quote.startswith('"') and source.startswith("${", i):
                i = gstring_expression_end(i + 2)
                continue
            if source.startswith(quote, i):
                return i + len(quote)
            if c == "\n" and not triple and quote != "/":
                raise ValueError(f"unterminated string at offset {start}")
            i += 1
        raise ValueError(f"unterminated string at offset {start}")

    def gstring_expression_end(i):
        depth = 1
        while i < n and depth:
            c = source[i]
            if c in "'\"":
                quote = source[i:i + 3] if source[i:i + 3] in ("'''", '"""') else c
                i = string_end(i, quote)
                continue
            depth += {"{": 1, "}": -1}.get(c, 0)
            i += 1
        return i

    i = 0
    previous = ""
    while i < n:
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end < 0 else end
            blank(code, i, end)
            blank(masked, i, end)
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(code, i, end)
            blank(masked, i, end)
            i = end
            continue
        c = source[i]
        quote = None
        if source.startswith("'''", i) or source.startswith('"""', i):
            quote = source[i:i + 3]
        elif c in "'\"":
            quote = c
        elif c == "/" and previous in SLASHY_AFTER:
            quote = "/"
        if quote:
            end = string_end(i, quote)
            strings.append((i, end, quote, source[i + len(quote):end - len(quote)]))
            # NUL, not a space: `sh '...'` must not read as `sh` followed by nothing, and a NUL is
            # neither a word character nor a bracket.
            blank(masked, i, end, "\0")
            previous = "a"  # a value: a `/` after it divides
            i = end
            continue
        if not c.isspace():
            # A keyword before a slashy string (return /x/) is rare enough here to leave out.
            previous = c if not (c.isalnum() or c == "_") else "a"
        i += 1
    return "".join(code), "".join(masked), strings


def matching(masked, start, opening, closing):
    """The offset of the bracket closing the one at `start` (in the masked text)."""
    depth = 0
    for k in range(start, len(masked)):
        if masked[k] == opening:
            depth += 1
        elif masked[k] == closing:
            depth -= 1
            if depth == 0:
                return k
    raise ValueError(f"unbalanced {opening}{closing} from offset {start}")


class Library:
    def __init__(self, source):
        self.source = source
        self.code, self.masked, self.strings = lex(source)
        # name -> (body start, body end): from the function's { to its }.
        self.functions = {}
        for match in FUNCTION.finditer(self.masked):
            paren = self.masked.index("(", match.start(1))
            close = matching(self.masked, paren, "(", ")")
            brace = self.masked.index("{", close)
            assert not self.masked[close + 1:brace].strip(), f"{match.group(1)}: no body after its parameters"
            self.functions[match.group(1)] = (brace, matching(self.masked, brace, "{", "}"))
        self.calls = {name: self.called(start, end) for name, (start, end) in self.functions.items()}

    def line(self, offset):
        return self.source.count("\n", 0, offset) + 1

    def function_at(self, offset):
        for name, (start, end) in self.functions.items():
            if start <= offset <= end:
                return name
        return None

    def called(self, start, end):
        return {name for name in CALL.findall(self.masked[start:end])}

    def reachable(self, start, end, leaving_out=()):
        """Every name called from the span, following the library's own functions transitively, but not into
        those in leaving_out (they are still named)."""
        seen, todo = set(), list(self.called(start, end))
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            if name not in leaving_out:
                todo.extend(self.calls.get(name, ()))
        return seen

    def code_reached(self, start, end, leaving_out=()):
        """The code (comments blanked, strings kept) of the span and of the library functions it reaches,
        but those in leaving_out, joined."""
        spans = [(start, end)] + [self.functions[name] for name in self.reachable(start, end)
                                  if name in self.functions and name not in leaving_out]
        return "\n".join(self.code[a:b] for a, b in spans)

    def words_reached(self, start, end):
        """Every word in the span and in the library functions it reaches. A word, not only a call: a
        step called without parentheses (`sleep time: 60`, `input message: ...`) has no "(" after it."""
        spans = [(start, end)] + [self.functions[name] for name in self.reachable(start, end) if name in self.functions]
        return {word for a, b in spans for word in re.findall(r"[A-Za-z_]\w*", self.masked[a:b])}

    def node_blocks(self):
        """[(label source text, block start, block end)] for every node(<label>) { ... }."""
        blocks = []
        for match in re.finditer(r"\bnode\s*\(", self.masked):
            paren = match.end() - 1
            close = matching(self.masked, paren, "(", ")")
            brace = close + 1
            while self.masked[brace].isspace():
                brace += 1
            assert self.masked[brace] == "{", f"line {self.line(match.start())}: node(...) without a block"
            blocks.append((self.code[paren + 1:close].strip(), brace, matching(self.masked, brace, "{", "}")))
        return blocks

    def call_blocks(self, name):
        """[(block start, block end)] for every call `name(...) { ... }` (the closure given as its last
        argument), the function's own definition left out."""
        blocks = []
        for match in re.finditer(rf"\b{name}\s*\(", self.masked):
            if re.search(r"(?:def|void|String|Map|List|boolean|int)\s+$", self.masked[max(0, match.start() - 20):match.start()]):
                continue
            paren = match.end() - 1
            close = matching(self.masked, paren, "(", ")")
            brace = close + 1
            while self.masked[brace] in " \t":
                brace += 1
            if self.masked[brace] == "{":
                blocks.append((brace, matching(self.masked, brace, "{", "}")))
        return blocks

    def agent_blocks(self):
        """[(label, start, end)]: every node(...) block, and every closure given to onPublishAgent(), which
        runs it inside that function's node(ctx.forge.publishAgent) -- lexically outside any node block."""
        return self.node_blocks() + [("publish agent closure", start, end) for start, end in self.call_blocks("onPublishAgent")]

    def inside(self, offset, blocks):
        return any(start <= offset <= end for start, end in blocks)

    def string_at(self, offset):
        for start, end, quote, body in self.strings:
            if start == offset:
                return quote, body
        return None


def library():
    return Library(LIBRARY.read_text(encoding="utf-8"))


def field_literal(lib, name):
    """(quote, body) of a @Field static final String constant's literal."""
    match = re.search(rf"@Field static final String {name}\s*=\s*", lib.masked)
    assert match, name
    return lib.string_at(match.end())


def link_guard(lib):
    """LINK_GUARD's script."""
    quote, body = field_literal(lib, "LINK_GUARD")
    assert quote == "'''"
    return body


def release_sums(lib):
    """RELEASE_SUMS' script."""
    quote, body = field_literal(lib, "RELEASE_SUMS")
    assert quote == "'''"
    return body


def duplicate_names(lib):
    """DUPLICATE_NAMES' script as the shell gets it (Groovy's \\\\ is one backslash)."""
    quote, body = field_literal(lib, "DUPLICATE_NAMES")
    assert quote == "'''"
    return body.replace("\\\\", "\\")


def field_pattern(lib, name):
    """A single-quoted @Field regex constant as Python's re reads it (Groovy's escaped backslashes undone)."""
    quote, body = field_literal(lib, name)
    assert quote == "'", name
    return body.replace("\\\\", "\\")


class LexerTests(unittest.TestCase):
    """The lexer the other tests stand on: if it miscounted, they would check the wrong spans."""

    def test_given_braces_in_strings_and_comments_when_lexed_then_only_code_braces_remain(self):
        source = "def f() { // }\n  x = '}' + \"${a ? '{' : b}\" + /[0-9]{40}/\n}\n"
        _, masked, strings = lex(source)
        self.assertEqual(len(masked), len(source))
        self.assertEqual(masked.count("{"), 1)
        self.assertEqual(masked.count("}"), 1)
        self.assertEqual([quote for _, _, quote, _ in strings], ["'", '"', "/"])

    def test_given_a_division_when_lexed_then_it_is_not_a_slashy_string(self):
        _, masked, strings = lex("int x = (a + b) / 2 / c\n")
        self.assertEqual(strings, [])

    def test_given_functions_and_node_blocks_when_read_then_calls_are_followed_through_helpers(self):
        lib = Library("void a() {\n  node('ci') { b() }\n}\n\nvoid b() {\n  c('x')\n}\n\nvoid c(String s) {\n  sleep(1)\n}\n")
        self.assertEqual(set(lib.functions), {"a", "b", "c"})
        (label, start, end), = lib.node_blocks()
        self.assertEqual(label, "'ci'")
        self.assertIn("sleep", lib.reachable(start, end))
        self.assertIn("sleep", lib.words_reached(start, end))
        self.assertNotIn("a", lib.reachable(start, end))


class PipelineLibraryTests(unittest.TestCase):
    def setUp(self):
        self.lib = library()

    def test_given_the_library_when_read_then_it_takes_no_arguments_and_names_the_job_by_catalog_id(self):
        # The one Jenkinsfile kept in Jenkins calls yggdrasilPipeline() with nothing; stack: is what old
        # Jenkinsfiles passed.
        self.assertIsNotNone(re.search(r"def call\(Map config = \[:\]\)", self.lib.code), "call(Map config = [:])")
        self.assertIn("config.stack ?:", self.lib.code)
        self.assertIn("env.JOB_NAME", self.lib.code)

    def test_given_the_library_when_read_then_a_job_keeps_20_builds_and_the_archives_of_10(self):
        # The properties step sets the job's discarder on every build: what Jenkins' disk holds per head.
        self.assertIn("buildDiscarder(logRotator(numToKeepStr: '20', artifactNumToKeepStr: '10'))", self.lib.code)
        self.assertEqual(self.lib.code.count("logRotator("), 1)

    def test_given_every_catalog_id_when_the_library_checks_its_job_name_then_it_accepts_it(self):
        # catalogContext checks the job's name, an application's or a repositories entry's id, before it
        # reads the catalog. catalog.py lets a repositories entry's id be any repository name, dots included
        # (reveal.js), and the library used to allow only an application's: every build of such a job failed
        # in its first second, before any status.
        body = self.lib.code[slice(*self.lib.functions["catalogContext"])]
        self.assertIn("app ==~ CATALOG_ID || app ==~ REPOSITORY_ID", body)
        patterns = [re.compile(field_literal(self.lib, name)[1]) for name in ("CATALOG_ID", "REPOSITORY_ID")]
        catalog = catalog_module.load()
        ids = ([application["id"] for system in catalog["systems"] for application in system.get("applications") or []]
               + [entry["id"] for entry in catalog["repositories"]])
        self.assertIn("reveal.js", ids)
        for job in ids:
            self.assertTrue(any(pattern.fullmatch(job) for pattern in patterns), f"'{job}' is refused")
        # Still a single path segment: never one that walks the job tree or a path.
        for job in (".", "..", "a/b", "", "-x"):
            self.assertFalse(any(pattern.fullmatch(job) for pattern in patterns), f"'{job}' is accepted")

    def test_given_every_actions_check_in_the_catalog_when_reported_then_it_is_a_status_context(self):
        # copyActionsChecks reports each actionsChecks name as a status, and reportStatus refuses a context
        # STATUS_CONTEXT does not match. chimera's ".NET project evaluation (windows-latest)" did not (a dot
        # first, and a comma in another): the build stopped after four of its nine pending statuses and left
        # them pending. catalog.py validates the names with the same rule, so a name the library would refuse
        # is a catalog error instead.
        context = field_literal(self.lib, "STATUS_CONTEXT")[1]
        self.assertEqual(rf"^{context}\Z",catalog_module.STATUS_CONTEXT.pattern)
        pattern = re.compile(context)
        catalog = catalog_module.load()
        entries = ([application for system in catalog["systems"] for application in system.get("applications") or []]
                   + catalog["repositories"])
        names = [name for entry in entries for name in entry.get("actionsChecks") or []]
        self.assertIn(".NET build, coverage and process lifecycle (windows-latest)", names)
        for name in names + ["branch-policy", "deploy/production", "Console (Windows)"]:
            self.assertIsNotNone(pattern.fullmatch(name), f"'{name}' is refused")

    def test_given_a_basic_repository_when_the_branch_policy_runs_then_it_passes_without_running_anything(self):
        # entry.rules is describe's: the repository's model. Under "basic" there is no branching model, so
        # the stage reports success for any pair of refs, before it checks out or runs branch-policy.sh or the
        # file's own branchPolicy.
        body = self.lib.code[slice(*self.lib.functions["branchPolicy"])]
        guard = body.index("state.entry?.rules == 'basic'")
        self.assertLess(guard, body.index("node('ci')"))
        self.assertLess(guard, body.index("branch-policy.sh"))
        self.assertIn("'success', 'branch-policy', 'basic: nothing to check'", body[guard:body.index("node('ci')")])
        self.assertIn("return true", body[guard:body.index("node('ci')")])

    def test_given_a_basic_repository_when_read_then_master_is_checked_like_main(self):
        # A fork's default branch: a pull request into master and a push to it get the branch policy (which
        # passes, basic) and the checks, under the basic rules only; release/* and the release model are as
        # they were.
        lib = self.lib
        body = lib.code[slice(*lib.functions["checkedBranches"])]
        self.assertIn("rules == 'basic' ? ['develop', 'main', 'master'] : ['develop', 'main']", body)
        body = lib.code[slice(*lib.functions["pullRequest"])]
        self.assertIn("if (!(target in checkedBranches(ctx.rules)))", body)
        self.assertIn("if (target == 'main' && (env.CHANGE_BRANCH ?: '') ==~ RELEASE_BRANCH)", body)
        body = lib.code[slice(*lib.functions["branchBuild"])]
        self.assertIn("branch in checkedBranches(ctx.rules) || (branch.startsWith('release/') && targets)", body)
        body = lib.code[slice(*lib.functions["catalogContext"])]
        self.assertIn("rules: repositoryModel(catalog, repo)", body)

    def test_given_the_repository_model_when_read_then_it_decides_as_the_catalog_does(self):
        # catalog.py repository_model: a releasing application, else the repositories entry's rules
        # (default release), else basic; release for a repository the catalog does not have.
        body = self.lib.code[slice(*self.lib.functions["repositoryModel"])]
        releasing = body.index("it.trigger == 'release'")
        entry = body.index("(entry.rules ?: 'release')")
        self.assertLess(releasing, entry)
        self.assertLess(entry, body.index("applications ? 'basic' : 'release'"))
        self.assertIn("it.kind != 'platform' && (it.repository ?: it.id) == repository", body)

    def test_given_the_library_when_read_then_credentials_are_bound_only_through_the_allow_list_helper(self):
        lib = self.lib
        self.assertIn("forgeCredential", lib.functions)
        self.assertIn("withCheckCredentials", lib.functions)
        # The forge's credential ids, as literals, only in forgeCredential().
        for start, _, _, body in lib.strings:
            if body in FORGE_CREDENTIAL_IDS:
                self.assertEqual(lib.function_at(start), "forgeCredential",
                                 f"line {lib.line(start)}: credential id '{body}' outside forgeCredential()")
        # withCredentials only in the four binding helpers: the forge's token, a check's allow-listed ids,
        # the NuGet key and the build notices' bot.
        for match in re.finditer(r"\bwithCredentials\s*\(", lib.masked):
            self.assertIn(lib.function_at(match.start()), ("withForgeToken", "withCheckCredentials", "withNugetKey",
                                                            "telegram"),
                          f"line {lib.line(match.start())}: withCredentials outside the binding helpers")
        # Every credentialsId names forgeCredential(...), except the check bindings, whose ids the plan gives
        # and withCheckCredentials checks against the catalog entry first, and the NuGet key's fixed id.
        for match in re.finditer(r"\bcredentialsId\s*:\s*", lib.code):
            function = lib.function_at(match.start())
            if function == "withCheckCredentials":
                continue
            if function == "withNugetKey":
                self.assertTrue(lib.code.startswith("NUGET_CREDENTIAL,", match.end()), f"line {lib.line(match.start())}")
                continue
            if function == "telegram":
                self.assertTrue(lib.code.startswith("NOTICE_CREDENTIAL,", match.end()), f"line {lib.line(match.start())}")
                continue
            self.assertTrue(lib.code.startswith("forgeCredential(", match.end()),
                            f"line {lib.line(match.start())}: credentialsId not from forgeCredential()")
        # withCheckCredentials compares each id with the catalog entry's list for its context before
        # binding it: a check with `credentials`, the release build with `releaseCredentials` (C1).
        start, end = lib.functions["withCheckCredentials"]
        body = lib.code[start:end]
        self.assertRegex(lib.code, r"void withCheckCredentials\(Map check, Map entry, String allowList, Closure body\)")
        self.assertIn("allowList in ['credentials', 'releaseCredentials']", body)
        self.assertIn("entry[allowList]", body)
        self.assertNotIn("entry.credentials", body)

    def test_given_check_and_release_bindings_when_read_then_each_uses_its_own_catalog_list(self):
        # A check runs any branch's code: a signing key the owner allows for the release build must never
        # be bindable there. Each caller names its list; nothing else calls the helper.
        lib = self.lib
        calls = [(lib.function_at(m.start()), lib.code[m.start():m.start() + 200])
                 for m in re.finditer(r"(?<!void )\bwithCheckCredentials\(", lib.masked)]
        self.assertEqual(sorted(f for f, _ in calls), ["buildReleaseFiles", "finalizeInWorkspace", "runCheck"])
        for function, call in calls:
            # release.finalize signs the whole set: the release's own list, as the release build.
            wanted = "'releaseCredentials'" if function in ("buildReleaseFiles", "finalizeInWorkspace") else "'credentials'"
            self.assertRegex(call, r"^withCheckCredentials\([^{]*, " + re.escape(wanted) + r"\) \{", function)
        # The plan's second look (planProblem) is about checks: `credentials` only.
        body = lib.code[slice(*lib.functions["planProblem"])]
        self.assertIn("entry.credentials", body)
        self.assertNotIn("releaseCredentials", body)

    def test_given_the_library_when_read_then_only_report_status_and_the_publish_agent_ask_for_write(self):
        lib = self.lib
        # forge-write only in forgeCredential (above); the 'write' access only in reportStatus (the
        # controller) and onPublishAgent (inside its node on the publish agent: tested below).
        for match in re.finditer(r"\b(?:forgeCredential|withForgeToken)\s*\(\s*'write'", lib.code):
            self.assertIn(lib.function_at(match.start()), ("reportStatus", "onPublishAgent"),
                          f"line {lib.line(match.start())}: the write credential outside reportStatus()/onPublishAgent()")
        self.assertRegex(lib.code[slice(*lib.functions["reportStatus"])], r"withForgeToken\(\s*'write'")
        # reportStatus posts with httpRequest, and only telegram (the build notices, which never binds a forge
        # credential) does too.
        for match in re.finditer(r"\bhttpRequest\s*\(", lib.masked):
            self.assertIn(lib.function_at(match.start()), ("reportStatus", "telegram"),
                          f"line {lib.line(match.start())}: httpRequest outside reportStatus()/telegram()")
        self.assertNotIn("withForgeToken", lib.code[slice(*lib.functions["telegram"])])

    def test_given_ci_node_blocks_when_read_then_none_binds_the_github_app(self):
        # The ci agent runs the repositories' check code: the GitHub App's token (which can write to the
        # mirror, or to every repository on a GitHub installation) is never bound there. forgeCredential()
        # itself is left out of the scan: it is the table of ids, and its 'read' answer on GitHub without
        # github-read is the accepted, logged fallback; what matters is which access a ci block binds.
        lib = self.lib
        ci_blocks = [(label, start, end) for label, start, end in lib.node_blocks() if re.search(r"\bci\b", label)]
        self.assertTrue(ci_blocks)
        for label, start, end in ci_blocks:
            where = f"line {lib.line(start)}: node({label})"
            code = lib.code_reached(start, end, leaving_out=("forgeCredential",))
            self.assertNotRegex(code, r"(?:withForgeToken|forgeCredential)\(\s*'github'", f"{where} binds the GitHub App")
            self.assertNotIn("'github-app'", code, where)
            self.assertNotIn("github", lib.reachable(start, end), f"{where} runs github.sh with the App")
        # The Actions lookup is where the App is bound for a check build: on the publish agent.
        start, end = lib.functions["githubLook"]
        self.assertRegex(lib.code[start:end], r"onPublishAgent\(ctx, false, true\)")
        (label, start, end), = [block for block in lib.node_blocks() if lib.function_at(block[1]) == "onPublishAgent"]
        self.assertEqual(label, "ctx.forge.publishAgent")
        self.assertIn("withForgeToken('github')", lib.code[start:end])

    def test_given_github_when_read_then_the_ci_agent_reads_with_github_read_when_it_is_configured(self):
        start, end = self.lib.functions["forgeCredential"]
        body = self.lib.code[start:end]
        self.assertIn("credentialExists('github-read')", body)
        self.assertIn("? 'github-read' : 'github-app'", body)
        self.assertIn("'github-read is not configured: the CI agent uses the GitHub App'", body)
        start, end = self.lib.functions["credentialExists"]
        self.assertIn("CredentialsProvider.lookupCredentials", self.lib.code[start:end])
        # A check never gets one of the pipeline's own credentials, the read-only App included.
        start, end = self.lib.functions["withCheckCredentials"]
        self.assertIn("id.startsWith('github-')", self.lib.code[start:end])

    def test_given_node_blocks_when_read_then_none_reaches_the_write_credential_or_a_status(self):
        # httpRequest inside node() runs on that agent; the write token must stay on the controller. And on
        # the ci and release agents, nothing may ask for the write credential at all.
        blocks = self.lib.node_blocks()
        self.assertTrue(any(label == "'ci'" for label, _, _ in blocks), "no node('ci') block found")
        for label, start, end in blocks:
            reached = self.lib.words_reached(start, end)
            for forbidden in ("reportStatus", "httpRequest"):
                self.assertNotIn(forbidden, reached,
                                 f"line {self.lib.line(start)}: node({label}) reaches {forbidden}")
            if label in ("'ci'", "'release'"):
                self.assertNotRegex(self.lib.code[start:end], r"'write'",
                                    f"line {self.lib.line(start)}: node({label}) asks for the write credential")

    def test_given_the_library_when_read_then_no_wait_loop_sleeps_inside_a_node(self):
        lib = self.lib
        self.assertIsNotNone(re.search(r"\bsleep\b", lib.masked), "no sleep at all: the GitHub Actions wait loop is missing")
        # Every node block, and every closure run on the publish agent (onPublishAgent), never waits.
        for label, start, end in lib.agent_blocks():
            reached = lib.words_reached(start, end)
            for waiting in ("sleep", "input", "pollGithub", "askToSkip"):
                self.assertNotIn(waiting, reached, f"line {lib.line(start)}: {label} reaches {waiting}")
        # The loop itself: a sleep of the poll interval between looks, each look on the publish agent.
        start, end = lib.functions["pollGithub"]
        self.assertRegex(lib.masked[start:end], r"\bwhile\s*\(")
        self.assertRegex(lib.masked[start:end], r"\bsleep\b")
        self.assertIn("githubLook", lib.calls["pollGithub"])
        self.assertIn("onPublishAgent", lib.calls["githubLook"])
        self.assertIn("pollGithub", lib.calls["copyActionsChecks"])

    def test_given_sh_steps_when_read_then_no_script_is_an_interpolated_groovy_string(self):
        # Every script is a single-quoted literal ('...' or '''...''', where Groovy interpolates nothing),
        # or one of the SCRIPT_CONSTANTS, itself a single-quoted literal. Allow-list of interpolated scripts:
        # none. Values reach the shell through withEnv, quoted "$VAR" there.
        lib = self.lib
        found = 0
        for match in re.finditer(r"\bsh\b\s*(\(\s*)?(script\s*:\s*)?", lib.masked):
            found += 1
            where = f"line {lib.line(match.start())}"
            literal = lib.string_at(match.end())
            if literal is not None:
                quote, _ = literal
                self.assertIn(quote, ("'", "'''"), f"{where}: sh script in {quote}...{quote}, which interpolates")
                continue
            name = re.match(r"[A-Za-z_]\w*", lib.masked[match.end():])
            self.assertIsNotNone(name, f"{where}: sh without a literal script")
            self.assertIn(name.group(0), SCRIPT_CONSTANTS, f"{where}: sh(script: {name.group(0)}) is not allow-listed")
        self.assertGreater(found, 5)
        for constant in SCRIPT_CONSTANTS:
            match = re.search(rf"@Field static final String {constant}\s*=\s*", lib.masked)
            self.assertIsNotNone(match, f"{constant} is not a static final String")
            literal = lib.string_at(match.end())
            self.assertIsNotNone(literal, f"{constant} is not a literal")
            self.assertIn(literal[0], ("'", "'''"), f"{constant} interpolates")

    def test_given_report_status_when_read_then_descriptions_are_sanitized_and_the_token_masked(self):
        start, end = self.lib.functions["reportStatus"]
        body = self.lib.code[start:end]
        self.assertRegex(body, r"description:\s*safeText\(")
        self.assertIn("maskValue: true", body)
        signature = (r"void reportStatus\(String repo, String sha, String state, String context, "
                     r"String description, String targetUrl = null\)")
        self.assertIsNotNone(re.search(signature, self.lib.code), "reportStatus' signature")

    def test_given_the_ci_checkouts_when_read_then_history_branches_and_tags_are_fetched_with_the_read_token(self):
        start, end = self.lib.functions["checkoutCommit"]
        body = self.lib.code[start:end]
        self.assertIn("withForgeToken('read')", body)
        # Every branch (origin/develop and origin/main with them), the pull request's head, the tags, and
        # no depth: a shallow clone or missing tags would make branch-policy.sh pass what it should fail.
        for wanted in ("+refs/heads/*:refs/remotes/origin/*", "+refs/pull/$YGG_CHANGE_ID/head:", "--tags",
                       'checkout --quiet --detach "$YGG_SHA"'):
            self.assertIn(wanted, body)
        self.assertNotIn("--depth", body)
        self.assertIn("sameCommit(head, sha)", body)

    def test_given_the_tools_checkout_when_read_then_scripts_are_the_librarys_version_and_data_comes_from_main(self):
        # The library is pinned (YGGDRASIL_LIBRARY_VERSION); the scripts it calls must be that release too,
        # not whatever main has. Only the owner's data (catalog.yaml, stacks/) comes from main.
        lib = self.lib
        body = lib.code[slice(*lib.functions["checkoutTools"])]
        self.assertIn("withForgeToken('read')", body)
        self.assertIn('"YGG_TOOLS_VERSION=${libraryVersion()}"', body)
        self.assertIn('fetch "refs/tags/$YGG_TOOLS_VERSION" 2>/dev/null || fetch "refs/heads/$YGG_TOOLS_VERSION"', body)
        self.assertIn("checkout --quiet --detach FETCH_HEAD", body)
        self.assertLess(body.index("--detach FETCH_HEAD"), body.index("fetch refs/heads/main"))
        self.assertLess(body.index("fetch refs/heads/main"), body.index('git checkout --quiet FETCH_HEAD -- "$path"'))
        self.assertNotIn("branch: 'main'", body)
        self.assertNotIn("git url:", body)
        self.assertEqual(re.search(r"OWNER_DATA = (\[[^\]]*\])", lib.code)[1], "['catalog.yaml', 'stacks']")
        version = lib.code[slice(*lib.functions["libraryVersion"])]
        self.assertIn("env['library.yggdrasil.version']", version)
        self.assertRegex(version, r"if \(!\(version ==~ LIBRARY_VERSION\) \|\| version\.contains\('\.\.'\)\) \{\s*error ")

    def test_given_ci_node_blocks_when_read_then_none_checks_out_with_the_jobs_credential(self):
        # checkout scm uses the job's branch-source credential (the main GitHub App on GitHub): on the ci
        # agent the build's commit is fetched by checkoutCommit() with the read credential instead. The
        # word scm must not occur at all in what a ci block reaches (no checkout scm, no checkout(scm),
        # no GitSCM built from scm's remotes).
        lib = self.lib
        ci_blocks = [(label, start, end) for label, start, end in lib.node_blocks() if re.search(r"\bci\b", label)]
        self.assertTrue(ci_blocks)
        for label, start, end in ci_blocks:
            where = f"line {lib.line(start)}: node({label})"
            self.assertNotIn("scm", lib.words_reached(start, end), f"{where} reaches the job's scm")
            self.assertNotIn("checkoutBuild", lib.reachable(start, end), where)
            # tag-check's block reads releases and tags through the API: it checks out no repository at all.
            if lib.function_at(start) == "tagCheck":
                self.assertNotIn("checkoutCommit", lib.reachable(start, end), where)
                continue
            # CLEAR_CACHE's block runs yggdrasil's own package_cache.py: nothing of the repository is checked out.
            if lib.function_at(start) == "clearPackageCache":
                self.assertNotIn("checkoutCommit", lib.reachable(start, end), where)
                self.assertIn("checkoutTools", lib.reachable(start, end), where)
                continue
            self.assertIn("checkoutCommit", lib.reachable(start, end), f"{where} checks out nothing")
        # The commit is known on the controller, from the build's revision, before any ci checkout.
        start, end = lib.functions["prepare"]
        self.assertRegex(lib.masked[start:end], r"sha:\s*buildCommit\(\)")
        # checkout scm is left only where the deploy agents check out.
        for match in re.finditer(r"\bcheckout\s+scm\b|\bcheckout\s*\(\s*scm\b", lib.masked):
            self.assertEqual(lib.function_at(match.start()), "checkoutBuild", f"line {lib.line(match.start())}")

    def test_given_a_build_without_a_revision_action_when_its_commit_is_asked_then_the_source_is_asked_once(self):
        # pipelineBranchDefaultsProjectFactory records no SCMRevisionAction (test_jenkins_live.py): the
        # branch source is asked for the head's revision on the controller, and the answer is recorded
        # on the build so every later step sees the same commit.
        start, end = self.lib.functions["revisionHash"]
        body = self.lib.code[start:end]
        self.assertIn("run.getAction(jenkins.scm.api.SCMRevisionAction)", body)
        for wanted in ("SCMHead.HeadByItem.findHead(run.parent)", "SCMSource.SourceByItem.findSource(run.parent)",
                       "source.fetch(head, hudson.model.TaskListener.NULL)",
                       "run.addAction(new jenkins.scm.api.SCMRevisionAction(source, revision))"):
            self.assertIn(wanted, body)
        self.assertLess(body.index("source.fetch("), body.index("run.addAction("))
        self.assertRegex(self.lib.code[self.lib.functions["buildCommit"][0]:], r"^\{\s*String sha = revisionHash\(currentBuild\.rawBuild\)")

    def test_given_a_checked_push_when_deployed_then_the_deployed_commit_must_be_the_checked_one(self):
        # A push that lands while the checks run must not be deployed by `checkout scm` on the deploy agent:
        # branchBuild hands the checked commit to deployTo, which refuses any other checkout before deploy.sh.
        lib = self.lib
        start, end = lib.functions["branchBuild"]
        body = lib.code[start:end]
        self.assertRegex(body, r"checkedSha = state\.sha")
        self.assertRegex(body, r"deployTo\([^\n]*, inputs, checkedSha\)")
        self.assertLess(body.index("checkedSha = state.sha"), body.index("deployTo("))
        self.assertIsNotNone(re.search(r"void deployTo\([^)]*String expectedSha = null[,)]", lib.code))
        start, end = lib.functions["deployTo"]
        body = lib.code[start:end]
        guard = body.index("sameCommit(sha, expectedSha)")
        self.assertLess(body.index("sha = checkoutBuild()"), guard)
        self.assertLess(guard, body.index("deploy.sh"))
        self.assertLess(guard, body.index("unstash"))
        # No status for it: branch builds post none.
        self.assertNotRegex(body[guard - 200:guard + 50], r"reportStatus")

    def test_given_describe_when_read_then_a_failed_run_without_errors_fails_the_build(self):
        # describe exits 0 with a document, or 1 with the document's errors. A run that failed some other
        # way must not be read as "no yggdrasil.yml" (which turns every check off).
        start, end = self.lib.functions["describeCheckout"]
        body = self.lib.code[start:end]
        self.assertIn("pipeline_config.py describe", body)
        self.assertIn("returnStatus: true", body)
        self.assertRegex(body, r"!\(document instanceof Map\) \|\| \(code != 0 && !document\.errors\)")
        failed = body.index("code != 0 && !document.errors")
        self.assertLess(failed, body.index("described = [entry: document.entry, config: document.config"))
        start, end = self.lib.functions["prepare"]
        body = self.lib.code[start:end]
        self.assertLess(body.index("describeCheckout(ctx)"), body.index("state.config = document.config"))

    def test_given_a_plan_when_read_then_it_must_cover_exactly_the_checks_the_job_needs_once(self):
        # A job runs its own catalog entry's checks (and deploy.inputs when it deploys), not every check of
        # yggdrasil.yml: another entry of the same repository may name the rest.
        start, end = self.lib.functions["planChecks"]
        self.assertRegex(self.lib.code[start:end],
                         r"List wanted = neededChecks\(state\.entry, state\.config, deploying,\s*"
                         r"releasing \? state\.repositoryChecks as List : null, syncing && state\.syncs\)\s*"
                         r"String problem = planProblem\(planned, state\.entry\) \?: planCoverage\(planned, wanted\)")
        start, end = self.lib.functions["planCoverage"]
        body = self.lib.code[start:end]
        self.assertNotIn("config.checks", body)
        for wanted in ("leaves out", "does not need", "more than once"):
            self.assertIn(wanted, body)
        start, end = self.lib.functions["neededChecks"]
        body = self.lib.code[start:end]
        self.assertIn("entry.checks", body)
        self.assertRegex(body, r"if \(deploying\)")
        self.assertIn(".inputs", body)
        # The checks left out are named in the log, sorted: the parsed document's maps keep no order.
        body = self.lib.code[slice(*self.lib.functions["notNeeded"])]
        self.assertIn(".sort().join(', ')", body)

    def test_given_a_build_that_deploys_when_planned_then_plan_is_told_with_deploying(self):
        start, end = self.lib.functions["planChecks"]
        body = self.lib.code[start:end]
        self.assertIn("\"YGG_DEPLOYING=${deploying ? '1' : ''}\"", body)
        self.assertRegex(body, r'if \[ -n "\$YGG_DEPLOYING" \]; then set -- "\$@" --deploying; fi')
        self.assertRegex(body, r'--branch "\$YGG_BRANCH" --library "\$YGG_LIBRARY" "\$@"')

    def test_given_a_release_pull_request_when_planned_then_the_releasing_job_runs_the_repositorys_checks(self):
        # It deploys production before it merges: every check main requires (each entry's of the
        # repository, describe's repositoryChecks) must pass first, not only its own entry's.
        lib = self.lib
        start, end = lib.functions["planChecks"]
        body = lib.code[start:end]
        self.assertIn("\"YGG_RELEASING=${releasing ? '1' : ''}\"", body)
        self.assertRegex(body, r'if \[ -n "\$YGG_RELEASING" \]; then set -- "\$@" --release; fi')
        self.assertRegex(body, r"neededChecks\(state\.entry, state\.config, deploying,\s*"
                               r"releasing \? state\.repositoryChecks as List : null, ")
        body = lib.code[slice(*lib.functions["neededChecks"])]
        self.assertRegex(body, r"releaseChecks != null \? releaseChecks : \(entry\.checks \?: \[\]\)")
        body = lib.code[slice(*lib.functions["prepare"])]
        self.assertIn("state.repositoryChecks = document.repositoryChecks", body)
        self.assertIn("planChecks(ctx, state, mode, deploying, releasing, ", body)
        body = lib.code[slice(*lib.functions["describeCheckout"])]
        self.assertIn("repositoryChecks: document.repositoryChecks", body)

    def test_given_a_release_pull_request_that_fails_when_the_job_does_not_release_then_it_says_failed(self):
        code = self.lib.code
        lock = code.index('lock(resource: "release-${app}")')
        self.assertRegex(code[lock:], r"error releasing \? \"Not releasing: \$\{failed\.join\(', '\)\} failed\.\"\s*"
                                      r": \"Failed: \$\{failed\.join\(', '\)\}\.\"")

    def test_given_a_failed_check_when_it_has_reported_then_its_branch_is_red_and_the_build_waits_for_the_rest(self):
        # The check's sh returns its status, so nothing failed its parallel branch: Jenkins drew a failed
        # check green, and only the build's end said "Failed". After the status is posted (outside the node),
        # catchError marks the branch failed and leaves the build's result alone: the other checks go on, and
        # verify() fails the build once all have reported, as before.
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        status = body.index("reportStatus(ctx.repo, state.sha, passed ? 'success' : 'failure', check.name, description)")
        self.assertRegex(body[status:], r"^[^\n]*\n\s*if \(!passed\) \{\s*"
                                        r"catchError\(buildResult: 'SUCCESS', stageResult: 'FAILURE'\) \{\s*"
                                        r"error\(\"\$\{check\.name\}: \$\{printable\(description\)\}\"\)\s*\}\s*\}\s*"
                                        r"return passed")
        # Outside the node, where the status is posted: after the try around node('ci') has ended.
        self.assertLess(body.index("catch (Exception failure)"), status)

    def test_given_a_failed_branch_policy_when_it_has_reported_then_its_stage_is_red_and_the_checks_still_run(self):
        # Its sh returns the status too, so Jenkins drew a refused branch name green. After the status, catchError
        # marks the stage failed and leaves the build's result alone: verify() still runs the checks, and the
        # build fails once they have reported.
        body = self.lib.code[slice(*self.lib.functions["branchPolicy"])]
        status = body.index("reportStatus(ctx.repo, state.sha, passed ? 'success' : 'failure', 'branch-policy', reason)")
        self.assertRegex(body[status:], r"^[^\n]*\n\s*if \(!passed\) \{\s*(//[^\n]*\n\s*)*"
                                        r"catchError\(buildResult: 'SUCCESS', stageResult: 'FAILURE'\) \{\s*"
                                        r"error\(\"branch-policy: \$\{printable\(reason\)\}\"\)\s*\}\s*\}\s*\}\s*"
                                        r"return passed")
        self.assertLess(body.index("catch (Exception problem)"), status)
        # Unless the build stops at its first failure: then a failed branch policy runs no check.
        verify = self.lib.code[slice(*self.lib.functions["verify"])]
        self.assertRegex(verify, r"if \(!branchPolicy\(ctx, state\)\) \{\s*failed << 'branch-policy'\s*"
                                 r"if \(stopsAtFirstFailure\(state\)\) \{[^}]*return failed\s*\}\s*\}\s*"
                                 r"failed\.addAll\(runChecks\(ctx, state\)\)")

    def test_given_warnings_when_the_build_is_marked_unstable_then_the_last_checked_commit_still_counts(self):
        # An UNSTABLE build (describe's warnings) passed its checks: the next push compares with it.
        body = self.lib.code[slice(*self.lib.functions["lastCheckedCommit"])]
        self.assertNotIn("previousSuccessfulBuild", body)
        self.assertIn("build.result in ['SUCCESS', 'UNSTABLE']", body)

    def test_given_describe_warnings_when_read_then_each_is_shown_in_the_log(self):
        start, end = self.lib.functions["describeCheckout"]
        body = self.lib.code[start:end]
        self.assertRegex(body, r"for \(Object warning : \(document\.warnings \?: \[\]\)\)")
        self.assertIn('echo "Warning: ${printable(warning)}"', body)
        # And the build is UNSTABLE: a warning seen in the build's status, not only in its log.
        self.assertRegex(body, r"if \(document\.warnings\) \{\s*unstable\(")

    def test_given_collected_results_when_read_then_no_link_out_of_the_checkout_is_followed(self):
        lib = self.lib
        start, end = lib.functions["collectResults"]
        body = lib.code[start:end]
        self.assertRegex(body, r"archiveArtifacts [^\n]*followSymlinks: false")
        # junit and stash cannot be told not to follow links: the refusal comes before all three.
        refusal = body.index("sh(script: LINK_GUARD")
        for step in ("junit testResults", "archiveArtifacts", "stash name"):
            self.assertLess(refusal, body.index(step), step)
        self.assertRegex(body, r"if \(links != 0\) \{\s*error ")

    @unittest.skipUnless(os.name == "posix" and shutil.which("realpath"), "runs the embedded script with sh")
    def test_given_links_in_a_checkout_when_the_collect_guard_runs_then_only_links_leading_out_refuse(self):
        lib = self.lib
        script = link_guard(lib)
        self.assertNotIn("\\", script, "the guard has Groovy escapes this test does not undo")
        with tempfile.TemporaryDirectory() as temp:
            outside = pathlib.Path(temp) / "secret"
            outside.write_text("host file\n")
            app = pathlib.Path(temp) / "app"
            (app / "results").mkdir(parents=True)
            (app / "results" / "a.xml").write_text("<testsuite/>")
            (app / "inside.xml").symlink_to("results/a.xml")
            (app / "here").symlink_to(".")

            def guard(**env):
                return subprocess.run(["sh", "-c", script], cwd=app, capture_output=True, text=True, timeout=30,
                                      env={**os.environ, "YGG_ANY_LINK": "", **env})

            done = guard()
            self.assertEqual(done.returncode, 0, done.stderr)
            for name, target in (("results/b.xml", outside), ("up.xml", "../secret"), ("etc", "/etc")):
                link = app / name
                link.symlink_to(target)
                done = guard()
                self.assertEqual(done.returncode, 3, name)
                self.assertIn(name, done.stderr)
                link.unlink()
            # A release's files (YGG_ANY_LINK): no link at all, even one that stays inside.
            done = guard(YGG_ANY_LINK="1")
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertIn("inside.xml", done.stderr)
            (app / "inside.xml").unlink()
            (app / "here").unlink()
            self.assertEqual(guard(YGG_ANY_LINK="1").returncode, 0)

    @unittest.skipUnless(os.name == "posix" and shutil.which("realpath"), "runs the embedded script with sh")
    def test_given_flutters_plugin_links_when_the_collect_guard_runs_then_they_go_and_nothing_else_is_let_through(self):
        # flutter pub get links each desktop plugin from the pub cache, outside the checkout, under
        # <platform>/flutter/ephemeral/.plugin_symlinks: generated and git-ignored, never collected.
        script = link_guard(self.lib)
        with tempfile.TemporaryDirectory() as temp:
            cache = pathlib.Path(temp) / "pub-cache" / "url_launcher_linux"
            cache.mkdir(parents=True)
            (cache / "kept").write_text("the plugin's own files\n")
            app = pathlib.Path(temp) / "app"
            for platform in ("linux", "windows"):
                links = app / platform / "flutter" / "ephemeral" / ".plugin_symlinks"
                links.mkdir(parents=True)
                (links / "url_launcher").symlink_to(cache)

            def guard():
                return subprocess.run(["sh", "-c", script], cwd=app, capture_output=True, text=True, timeout=30,
                                      env={**os.environ, "YGG_ANY_LINK": ""})

            done = guard()
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse((app / "linux" / "flutter" / "ephemeral" / ".plugin_symlinks").exists())
            self.assertFalse((app / "windows" / "flutter" / "ephemeral" / ".plugin_symlinks").exists())
            # What the links pointed at is untouched: rm removes the links, it never follows them.
            self.assertEqual((cache / "kept").read_text(), "the plugin's own files\n")

            # A .plugin_symlinks that is itself a link out is no directory: refused like any other.
            (app / "linux" / "flutter" / "ephemeral" / ".plugin_symlinks").symlink_to(cache.parent)
            done = guard()
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertIn(".plugin_symlinks", done.stderr)
            # And the name alone lets nothing through elsewhere.
            (app / "linux" / "flutter" / "ephemeral" / ".plugin_symlinks").unlink()
            (app / "results" / ".plugin_symlinks").mkdir(parents=True)
            (app / "results" / ".plugin_symlinks" / "secret").symlink_to(cache / "kept")
            done = guard()
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertIn("results/.plugin_symlinks/secret", done.stderr)

    def test_given_the_release_path_when_read_then_it_still_runs_under_the_application_lock(self):
        # test_catalog pins the same; the release pull request's checks run inside it too.
        code = self.lib.code
        lock = code.index('lock(resource: "release-${app}")')
        self.assertLess(lock, code.index("verify(ctx, state)", lock))
        self.assertLess(lock, code.index("releasePullRequest(ctx, state, environments)", lock))
        # The path it always had, kept for GitHub repositories without yggdrasil.yml, under the same lock.
        self.assertLess(lock, code.index("release(app, environments, releaseArtifacts, ctx.repo)", lock))
        self.assertRegex(code, r"if \(ctx\.forge\.type == 'github' && state\.config == null\) \{\s*(//[^\n]*\s*)*"
                               r"release\(app, environments")

    def test_given_a_release_pull_request_when_read_then_it_deploys_with_the_deploy_inputs(self):
        # A release pull request deploys like a push does: the checks deploy.inputs names run (not reused
        # or skipped), and their archives go into the image build on the deploy agent.
        lib = self.lib
        code = lib.code
        lock = code.index('lock(resource: "release-${app}")')
        self.assertTrue(code.startswith("state = prepare(ctx, 'pull-request', releasing, releasing)",
                                        code.index("state = prepare(", lock)))
        self.assertIn("boolean releasing = environments as boolean", code[lock:code.index("state = prepare(", lock)])
        # Deploying only when a release environment exists: a library or a docs site sharing the repository
        # builds the same release pull request, and must run only its own checks.
        self.assertLess(code.index("List environments = plan.findAll { it.trigger == 'release' }", lock),
                        code.index("state = prepare(", lock))
        body = lib.code[slice(*lib.functions["releasePullRequest"])]
        self.assertIn("List inputs = state.config != null ? deployInputs(state.config) : []", body)
        self.assertRegex(body, r"deployTo\(app, environment, version, state\.sha, false, ctx\.repo, inputs, null, note\)")
        self.assertNotIn("ctx.repo, [], null, note)", body)

    def test_given_the_sync_when_read_then_its_push_runs_only_on_the_publish_agent_with_the_write_token(self):
        # The push is the only step of a sync that holds the write token, and nothing of the repository runs
        # next to it: the files arrive as a stash, and only sync.py push (and the git it calls) runs there.
        lib = self.lib
        publish = lib.call_blocks("onPublishAgent")
        pushes = [m.start() for m in re.finditer(r"sync\.py push", lib.code)]
        self.assertTrue(pushes, "sync.py push is never run")
        for offset in pushes:
            where = f"line {lib.line(offset)}"
            blocks = [(start, end) for start, end in publish if start <= offset <= end]
            self.assertEqual(len(blocks), 1, f"{where}: sync.py push outside a closure given to onPublishAgent")
            (start, end), = blocks
            call = lib.code.rindex("onPublishAgent(", 0, start)
            self.assertEqual(lib.code[call:start].strip(), "onPublishAgent(ctx, true, false)", where)
            self.assertEqual(lib.function_at(offset), "syncRepository", where)
            # Its one script is the push: no check, no command of the repository's file.
            scripts = [m.end() for m in re.finditer(r"\bsh\b\s*(\(\s*)?(script\s*:\s*)?", lib.masked[start:end])]
            self.assertEqual(len(scripts), 1, f"{where}: the push's closure runs more than the push")
            quote, script = lib.string_at(start + scripts[0])
            self.assertEqual(quote, "'", where)
            self.assertTrue(script.startswith("python3 yggdrasil/scripts/sync.py push "), where)
            reached = lib.reachable(start, end)
            for forbidden in ("runCheck", "withCheckCredentials", "checkoutCommit", "tool", "toolStatus"):
                self.assertNotIn(forbidden, reached, f"{where}: the push's closure reaches {forbidden}")
            closure = lib.code[start:end]
            self.assertIn("unstash 'sync-files'", closure, where)
            self.assertIn('"YGG_SYNC_URL=${env.FORGE_URL}/${env.GITHUB_OWNER}/${repository}.git"', closure, where)
        # The target is checked before it reaches a URL.
        body = lib.code[slice(*lib.functions["syncRepository"])]
        self.assertIn("!(repository ==~ REPOSITORY_ID)", body)
        self.assertLess(body.index("!(repository ==~ REPOSITORY_ID)"), body.index("YGG_SYNC_URL"))

    def test_given_the_sync_when_read_then_gathering_runs_on_the_ci_agent_without_the_write_token(self):
        # The files are gathered where the repository's code runs anyway, with the read credential only, and
        # cross to the publish agent as a stash (with the commit message, written next to them).
        lib = self.lib
        self.assertRegex(lib.code, r"void syncRepository\(Map ctx, Map state\)")
        start, end = lib.functions["syncRepository"]
        body = lib.code[start:end]
        self.assertIn('stage("Sync to ${repository}")', body)
        self.assertNotRegex(body, r"withForgeToken\(\s*'write'")
        ci = [(s, e) for label, s, e in lib.node_blocks() if label == "'ci'" and start < s < end]
        self.assertEqual(len(ci), 1, "syncRepository has one node('ci') block")
        gathers = [m.start() for m in re.finditer(r"sync\.py gather", lib.code)]
        self.assertTrue(gathers, "sync.py gather is never run")
        for offset in gathers:
            self.assertTrue(lib.inside(offset, ci), f"line {lib.line(offset)}: sync.py gather outside syncRepository's node('ci')")
        (s, e), = ci
        block = lib.code[s:e]
        code = lib.code_reached(s, e, leaving_out=("forgeCredential", "withForgeToken"))
        self.assertEqual(set(re.findall(r"withForgeToken\(\s*'(\w+)'", code)), {"read"})
        self.assertNotIn("onPublishAgent", lib.reachable(s, e))
        self.assertLess(block.index("checkoutCommit(ctx, state.sha)"), block.index('unstash "check-${name}"'))
        self.assertLess(block.index('unstash "check-${name}"'), block.index("sync.py gather"))
        self.assertIn("for (String name : syncInputs(state.config))", block)
        self.assertRegex(block, r'sync\.py message "\$YGG_REPO" app "\$YGG_TMP/sync\.json" >"\$YGG_SYNC_DIR/message\.txt"')
        self.assertIn('"YGG_REPO=${ctx.repo}"', block)
        self.assertLess(block.index("sync.py gather"), block.index("stash name: 'sync-files'"))
        # The push comes after, on the publish agent.
        self.assertLess(body.index("node('ci')"), body.index("onPublishAgent(ctx, true, false)"))
        body = lib.code[slice(*lib.functions["syncInputs"])]
        self.assertIn(".archive", body)

    def test_given_a_branch_build_when_read_then_it_syncs_only_on_main_after_the_checks(self):
        # A push to main whose checks all passed, for the job describe says syncs: never a pull request, another
        # branch, or a DEPLOY_TO build (which runs no check).
        lib = self.lib
        body = lib.code[slice(*lib.functions["branchBuild"])]
        self.assertIn("boolean syncing = branch == 'main' && !deployToParameter", body)
        self.assertIn("prepare(ctx, 'push', targets as boolean, false, syncing)", body)
        self.assertRegex(body, r"if \(syncing && state\.syncs\) \{\s*syncRepository\(ctx, state\)\s*\}")
        self.assertEqual(body.count("syncRepository("), 1, "one call, behind the guard")
        failed = body.index('error "Failed: ${failed.join(\', \')}. Nothing is deployed."')
        self.assertLess(failed, body.index("syncRepository("))
        self.assertLess(body.index("syncRepository("), body.index("if (!targets)"))
        callers = {lib.function_at(m.start()) for m in re.finditer(r"(?<!void )\bsyncRepository\(", lib.masked)}
        self.assertEqual(callers, {"branchBuild"})
        # describe's syncs, kept by prepare.
        self.assertIn("syncs: document.syncs == true", lib.code[slice(*lib.functions["describeCheckout"])])
        self.assertIn("state.syncs = document.syncs", lib.code[slice(*lib.functions["prepare"])])

    def test_given_syncing_when_planned_then_sync_inputs_are_forced_to_run(self):
        # Their archives are what the sync copies: a reused or skipped check would leave no stash.
        lib = self.lib
        body = lib.code[slice(*lib.functions["planChecks"])]
        self.assertIn("\"YGG_SYNCING=${syncing ? '1' : ''}\"", body)
        self.assertRegex(body, r'if \[ -n "\$YGG_SYNCING" \]; then set -- "\$@" --syncing; fi')
        self.assertRegex(body, r"neededChecks\(state\.entry, state\.config, deploying,\s*"
                               r"releasing \? state\.repositoryChecks as List : null, syncing && state\.syncs\)")
        self.assertRegex(body, r"if \(syncing && state\.syncs\) \{\s*List inputs = syncInputs\(state\.config\)\s*"
                               r"for \(Map check : planned\) \{\s*if \(check\.name in inputs && check\.action != 'run'\) \{\s*"
                               r"check\.action = 'run'")
        body = lib.code[slice(*lib.functions["neededChecks"])]
        self.assertRegex(body, r"if \(syncing\) \{\s*names\.addAll\(\(\(config\.sync \?: \[:\]\)\.inputs \?: \[\]\) as List\)")
        self.assertIn("planChecks(ctx, state, mode, deploying, releasing, syncing)", lib.code[slice(*lib.functions["prepare"])])


class ToolchainCacheLibraryTests(unittest.TestCase):
    """Which steps get the ci agent's toolchain cache (scripts/toolchains.sh): a check and the branch policy, which
    run on the ci agent, and never a release step, which must build from nothing but its tag."""

    def setUp(self):
        self.lib = library()

    def run_check_calls(self):
        """{function name: [the line of each run-check.sh call in it]}."""
        calls = {}
        for match in re.finditer(r"run-check\.sh [a-z$\"{}_-]+", self.lib.code):
            calls.setdefault(self.lib.function_at(match.start()), []).append(match.group(0))
        return calls

    def test_given_a_check_when_read_then_run_check_gets_the_agents_toolchain_cache_when_it_has_one(self):
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        self.assertIn('if [ -n "${YGG_TOOLCHAIN_CACHE:-}" ]; then\n'
                      '                      set -- "$@" --toolchains "$YGG_TOOLCHAIN_CACHE" --scope "$YGG_CHECK_SCOPE"\n'
                      '                      if [ -n "$YGG_CHECK_PROMOTE" ]; then set -- "$@" --promote; fi\n'
                      '                    fi', body)
        call = body.index('bash yggdrasil/scripts/run-check.sh "$YGG_CHECK_NAME"')
        self.assertLess(body.index("--toolchains"), call)
        self.assertIn('"$WORKSPACE/app" "$@"', body[call:])

    def test_given_a_check_when_read_then_its_package_cache_is_its_repository_s(self):
        # The scope is the job's repository, never anything the repository's file says.
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        self.assertIn('"YGG_CHECK_SCOPE=${ctx.repo}", "YGG_CHECK_PROMOTE=${keepsPackages() ? \'1\' : \'\'}"', body)

    def test_given_a_build_when_read_then_only_a_push_to_a_protected_branch_keeps_packages(self):
        # A pull request (a Renovate one included) never writes its repository's package cache.
        body = self.lib.code[slice(*self.lib.functions["keepsPackages"])]
        self.assertIn("return !env.CHANGE_ID && ['develop', 'main', 'master'].contains(env.BRANCH_NAME)", body)
        # Called inside a GString, which the lexer masks: found by its text.
        callers = {self.lib.function_at(m.start())
                   for m in re.finditer(r"(?<!boolean )\bkeepsPackages\(\)", self.lib.code)}
        self.assertEqual(callers, {"runCheck"})

    def test_given_the_branch_policy_when_read_then_run_check_reads_the_pin_from_the_applications_root(self):
        body = self.lib.code[slice(*self.lib.functions["branchPolicy"])]
        self.assertIn('set -- --toolchains "$YGG_TOOLCHAIN_CACHE" --checkout "$WORKSPACE/app"', body)
        call = body.index("bash yggdrasil/scripts/run-check.sh branch-policy")
        self.assertIn('--env-file "$env_file" "$@"', body[call:call + 200])

    def test_given_the_release_steps_when_read_then_none_gets_the_toolchain_cache(self):
        # A check runs any branch's code, and a docker: true one holds the ci engine: what such a check could leave
        # in the cache must never reach what a release ships.
        others = set(self.run_check_calls()) - {"runCheck", "branchPolicy"}
        self.assertTrue(others, "the release steps run run-check.sh too")
        for function in others:
            body = self.lib.code[slice(*self.lib.functions[function])]
            for word in ("--toolchains", "YGG_TOOLCHAIN_CACHE", "--scope", "--promote", "keepsPackages"):
                self.assertNotIn(word, body, f"{function} gets the toolchain cache")
        for match in re.finditer(r"YGG_TOOLCHAIN_CACHE|--toolchains", self.lib.code):
            self.assertIn(self.lib.function_at(match.start()), {"runCheck", "branchPolicy", "clearPackageCache"},
                          f"line {self.lib.line(match.start())}")

    def test_given_clear_cache_when_a_build_runs_checks_then_the_repository_s_cache_is_emptied_first(self):
        body = self.lib.code[slice(*self.lib.functions["call"])]
        self.assertIn("booleanParam(name: 'CLEAR_CACHE', defaultValue: false,", body)
        body = self.lib.code[slice(*self.lib.functions["runChecks"])]
        self.assertRegex(body, r"if \(params\.CLEAR_CACHE as boolean\) \{\s*clearPackageCache\(ctx\)\s*\}")
        self.assertLess(body.index("clearPackageCache(ctx)"), body.index("Map branches = [:]"))
        body = self.lib.code[slice(*self.lib.functions["clearPackageCache"])]
        self.assertIn('python3 -I yggdrasil/scripts/package_cache.py clear "$YGG_TOOLCHAIN_CACHE" "$YGG_SCOPE"', body)
        self.assertIn('"YGG_SCOPE=${ctx.repo}"', body)
        # Never a check slot: a few seconds on an executor, like the other short steps.
        self.assertNotIn("CI_CHECK_SLOTS", body)
        self.assertNotIn("--promote", body)

    def test_given_a_check_when_run_then_it_gets_the_agent_s_cpus_and_no_release_step_does(self):
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        self.assertIn('if [ -n "${YGG_CHECK_CPUS:-}" ]; then set -- "$@" --cpus "$YGG_CHECK_CPUS"; fi', body)
        for match in re.finditer(r"YGG_CHECK_CPUS|--cpus", self.lib.code):
            self.assertEqual(self.lib.function_at(match.start()), "runCheck", f"line {self.lib.line(match.start())}")


class TestedTreeLibraryTests(unittest.TestCase):
    """A push to develop whose tree a commit already passed (the head of the pull request it merged): the plan reuses
    those passes (pipeline_config.py plan --tested), and only there. Every other build runs as before."""

    def setUp(self):
        self.lib = library()

    def test_given_a_build_when_read_then_develop_and_the_release_path_count_a_tested_tree(self):
        # A push to develop or release/*, and a release pull request into main. Never another pull request, a tag,
        # main or master: those run their checks (main after a release's merge runs every one again).
        body = self.lib.code[slice(*self.lib.functions["reusesTestedTrees"])]
        self.assertRegex(body, r"if \(env\.TAG_NAME \|\| refreshingCache\(\)\) \{\s*return false\s*\}")
        self.assertRegex(body, r"if \(env\.CHANGE_ID\) \{\s*return env\.CHANGE_TARGET == 'main' && "
                               r"\(env\.CHANGE_BRANCH \?: ''\) ==~ RELEASE_BRANCH\s*\}")
        self.assertIn("return env.BRANCH_NAME == 'develop' || (env.BRANCH_NAME ?: '') ==~ RELEASE_BRANCH", body)
        self.assertNotIn("'main'", body.replace("env.CHANGE_TARGET == 'main'", ""))
        callers = {self.lib.function_at(m.start())
                   for m in re.finditer(r"(?<!boolean )\breusesTestedTrees\(\)", self.lib.code)}
        self.assertEqual(callers, {"planChecks"})
        body = self.lib.code[slice(*self.lib.functions["planChecks"])]
        self.assertIn("\"YGG_TESTED=${reusesTestedTrees() ? '1' : ''}\"", body)

    def test_given_a_push_to_develop_when_planned_then_the_parents_of_the_same_tree_are_read_with_the_read_token(self):
        lib = self.lib
        start, end = lib.functions["planChecks"]
        body = lib.code[start:end]
        script = body[body.index('if [ -n "$YGG_TESTED" ]; then'):]
        # The parents of the commit whose tree is the commit's own: a merge's second parent is the pull request's
        # head. Their statuses are read like the commit's, each line after its commit; one that cannot be read
        # gives nothing, so its checks run.
        self.assertIn('tree=$(git -C app rev-parse "HEAD^{tree}")', script)
        self.assertIn("git -C app rev-list --parents -n 1 HEAD", script)
        self.assertIn('[ "$(git -C app rev-parse "$parent^{tree}")" = "$tree" ] || continue', script)
        self.assertIn('bash yggdrasil/scripts/forge.sh get-statuses "$YGG_REPO" "$parent" >"$YGG_TMP/parent"', script)
        # Groovy's \\t is the shell's \t: printf writes a tab between the commit and the status.
        self.assertIn("printf '%s\\\\t%s\\\\n' \"$parent\" \"$line\"", script)
        self.assertIn('>>"$YGG_TMP/tested"', script)
        # In the same step as the commit's own statuses: under the read credential, never the write one.
        reads = [(a, b) for a, b in lib.call_blocks("withForgeToken") if start <= a <= end]
        self.assertEqual(len(reads), 1)
        self.assertEqual(lib.code[lib.code.rindex("withForgeToken(", 0, reads[0][0]):reads[0][0]].strip(),
                         "withForgeToken('read')")
        offset = start + body.index('get-statuses "$YGG_REPO" "$parent"')
        self.assertTrue(lib.inside(offset, reads), "the parents' statuses are read outside withForgeToken('read')")

    def test_given_the_plan_when_read_then_it_gets_the_library_version_and_the_tested_file_only_on_develop(self):
        body = self.lib.code[slice(*self.lib.functions["planChecks"])]
        self.assertIn('"YGG_LIBRARY=${libraryVersion()}"', body)
        self.assertIn('--library "$YGG_LIBRARY"', body)
        self.assertRegex(body, r'if \[ -n "\$YGG_TESTED" \]; then set -- "\$@" --tested "\$YGG_TMP/tested"; fi')
        # The options before the flags: plan reads its flags from the end.
        self.assertLess(body.index('--tested "$YGG_TMP/tested"; fi'), body.index('if [ -n "$YGG_DEPLOYING" ]'))

    def test_given_a_check_that_passed_when_reported_then_its_status_names_the_plan(self):
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        self.assertIn('String description = passed ? "Passed in Jenkins (plan ${check.fingerprint})"', body)

    def test_given_a_plan_when_checked_then_every_check_has_a_fingerprint(self):
        body = self.lib.code[slice(*self.lib.functions["planProblem"])]
        self.assertIn("!(check.fingerprint instanceof String) || !(check.fingerprint ==~ FINGERPRINT)", body)
        self.assertEqual(field_pattern(self.lib, "FINGERPRINT"), "[0-9a-f]{12}")

    def test_given_a_tested_tree_when_a_build_deploys_or_syncs_then_its_inputs_still_run(self):
        # A reused check runs nothing, so it leaves no archive and no check-<name> stash: deploy.inputs and
        # sync.inputs are set back to run after the plan, whatever it said.
        body = self.lib.code[slice(*self.lib.functions["planChecks"])]
        self.assertRegex(body, r"if \(deploying\) \{\s*List inputs = deployInputs\(state\.config\)\s*"
                               r"for \(Map check : planned\) \{\s*if \(check\.name in inputs && check\.action != 'run'\) \{\s*"
                               r"check\.action = 'run'")
        self.assertLess(body.index("List planned = parseJson("), body.index("List inputs = deployInputs(state.config)"))


class NoRetestLibraryTests(unittest.TestCase):
    """What keeps one commit from being checked twice: its builds plan and check one at a time (withCommitLock), so
    each reuses what the one before posted; and a check another job of the repository runs as a deploy input is
    left to it (plan's defer)."""

    def setUp(self):
        self.lib = library()

    def test_given_the_commit_lock_when_read_then_it_is_per_repository_and_commit_and_holds_no_executor(self):
        lib = self.lib
        body = lib.code[slice(*lib.functions["withCommitLock"])]
        self.assertIn('lock(resource: "checks-${ctx.repo}-${buildCommit()}") {', body)
        start, _ = lib.functions["withCommitLock"]
        self.assertFalse(any(lib.inside(start, [(a, b)]) for _, a, b in lib.node_blocks()))
        # Never inside a node: a build waiting for another's checks holds no executor.
        for a, b in lib.call_blocks("withCommitLock"):
            self.assertFalse(any(na <= a <= nb for _, na, nb in lib.node_blocks()))

    def test_given_each_build_that_checks_when_read_then_it_plans_and_checks_under_the_commit_lock(self):
        lib = self.lib
        blocks = lib.call_blocks("withCommitLock")
        for function, prepared in (("pullRequest", "state = prepare(ctx, 'pull-request', releasing, releasing)"),
                                   ("pullRequest", "state = prepare(ctx, 'pull-request')\n"),
                                   ("branchBuild", "state = prepare(ctx, 'push', targets as boolean, false, syncing)")):
            with self.subTest(prepared=prepared):
                start, end = lib.functions[function]
                offset = lib.code.index(prepared, start)
                self.assertLess(offset, end)
                self.assertTrue(lib.inside(offset, blocks), f"{prepared} is outside withCommitLock")
        for call in ("failed = verify(ctx, state)", "failed = runChecks(ctx, state)"):
            for match in re.finditer(re.escape(call), lib.code):
                self.assertTrue(lib.inside(match.start(), blocks), f"{call} is outside withCommitLock")
        # Only the plan and the checks: the deploys, the merge and the release come after the lock.
        start, end = lib.functions["branchBuild"]
        self.assertFalse(lib.inside(lib.code.index("deployTo(app, environment", start), blocks))
        start, end = lib.functions["pullRequest"]
        self.assertFalse(lib.inside(lib.code.index("releasePullRequest(ctx, state, environments)", start), blocks))

    def test_given_a_deferred_check_when_the_checks_run_then_it_posts_nothing_and_runs_nothing(self):
        body = self.lib.code[slice(*self.lib.functions["runChecks"])]
        self.assertRegex(body, r"if \(planned\.action == 'defer'\) \{\s*echo [^\n]*\n\s*continue\s*\}")
        self.assertLess(body.index("planned.action == 'defer'"), body.index("planned.action != 'run'"))
        body = self.lib.code[slice(*self.lib.functions["planProblem"])]
        self.assertIn("check.action in ['run', 'reuse', 'skip', 'defer']", body)

    def test_given_a_push_when_planned_then_plan_is_told_it_is_a_push(self):
        body = self.lib.code[slice(*self.lib.functions["planChecks"])]
        self.assertIn("\"YGG_PUSH=${mode in ['push', 'refresh'] ? '1' : ''}\"", body)
        self.assertRegex(body, r'if \[ -n "\$YGG_PUSH" \]; then set -- "\$@" --push; fi')
        self.assertLess(body.index('--tested "$YGG_TMP/tested"; fi'), body.index('if [ -n "$YGG_PUSH" ]'))


class FailFastLibraryTests(unittest.TestCase):
    """A build stops at its first failure, unless yggdrasil.yml says failFast: false or it is started with
    ALL_CHECKS: a failed check stops the others (running or waiting for a slot), each saying so on the commit."""

    def setUp(self):
        self.lib = library()

    def test_given_the_switch_when_read_then_failfast_is_on_unless_the_file_or_the_build_turns_it_off(self):
        body = self.lib.code[slice(*self.lib.functions["stopsAtFirstFailure"])]
        self.assertIn("return !(params.ALL_CHECKS as boolean) && state.config?.failFast != false", body)
        body = self.lib.code[slice(*self.lib.functions["call"])]
        self.assertIn("booleanParam(name: 'ALL_CHECKS', defaultValue: false,", body)

    def test_given_failfast_when_a_check_fails_then_its_branch_fails_and_parallel_stops_the_others(self):
        body = self.lib.code[slice(*self.lib.functions["runChecks"])]
        self.assertIn("boolean failFast = stopsAtFirstFailure(state)", body)
        self.assertRegex(body, r"if \(!runCheck\(ctx, state, planned\)\) \{\s*failed << planned\.name\s*"
                               r"if \(failFast\) \{\s*(//[^\n]*\n\s*)*error\(")
        self.assertRegex(body, r"if \(failFast\) \{\s*branches\.failFast = true\s*\}\s*try \{\s*parallel branches")
        # The stop failFast made is the build's own; any other stop (a newer push, an abort) goes on.
        self.assertRegex(body, r"catch \(FlowInterruptedException interruption\) \{\s*(//[^\n]*\n\s*)*"
                               r"if \(!failed \|\| !stoppedByFailFast\(interruption\)\) \{\s*throw interruption")
        self.assertRegex(body, r"catch \(Exception failure\) \{\s*if \(!failed\) \{\s*throw failure")

    def test_given_a_stopped_check_when_read_then_it_says_so_on_the_commit_and_is_never_left_pending(self):
        body = self.lib.code[slice(*self.lib.functions["runCheck"])]
        stopped = body.index("catch (FlowInterruptedException interruption)")
        self.assertRegex(body[stopped:], r"^catch \(FlowInterruptedException interruption\) \{\s*(//[^\n]*\n\s*)*"
                                         r"reportStatus\(ctx\.repo, state\.sha, 'failure', check\.name,")
        self.assertIn("'Stopped: another check failed first' : 'Stopped before it finished'", body)
        self.assertRegex(body[stopped:], r"'Stopped before it finished'\)\s*throw interruption")
        # Posted from the controller, after the node: the write credential never reaches an agent.
        self.assertFalse(any(na <= body.index("Stopped before") + self.lib.functions["runCheck"][0] <= nb
                             for _, na, nb in self.lib.node_blocks()))


class CheckTimeLimitLibraryTests(unittest.TestCase):
    """A check that writes nothing for its quiet limit (30 minutes unless yggdrasil.yml's quietTimeout says), or runs
    past its timeout, is stopped and fails with a status that says which; any other stop goes on as before."""

    def setUp(self):
        self.lib = library()

    def body(self, name):
        return self.lib.code[slice(*self.lib.functions[name])]

    def test_given_the_default_when_read_then_a_check_may_be_quiet_for_thirty_minutes(self):
        self.assertIn("@Field static final int CHECK_QUIET_MINUTES = 30", self.lib.code)

    def test_given_a_check_when_run_then_its_command_runs_under_its_limits(self):
        body = self.body("runCheck")
        self.assertRegex(body, r"long started = System\.currentTimeMillis\(\)\s*try \{\s*withCheckLimits\(check\) \{\s*"
                               r"code = sh\(script: '''")
        limits = self.body("withCheckLimits")
        self.assertIn("int quiet = (check.quietTimeout ?: CHECK_QUIET_MINUTES) as int", limits)
        self.assertIn("timeout(time: quiet, unit: 'MINUTES', activity: true) {", limits)
        self.assertRegex(limits, r"if \(check\.timeout\) \{\s*timeout\(time: check\.timeout as int, unit: 'MINUTES'\) \{"
                                 r"\s*quietly\(\)")

    def test_given_a_stop_that_is_not_its_own_limit_when_caught_then_it_goes_on(self):
        body = self.body("runCheck")
        self.assertRegex(body, r"catch \(FlowInterruptedException limit\) \{\s*timedOut = checkTimedOut\(check, limit, "
                               r"started\)\s*if \(timedOut == null\) \{\s*throw limit")
        timed = self.body("checkTimedOut")
        self.assertRegex(timed, r"if \(!exceededTimeout\(interruption\)\) \{\s*return null")
        # The build's own four hours are a timeout too: a limit is the check's only once it has run that long.
        self.assertIn("return minutes >= quiet ? \"Timed out: no output for ${quiet} minutes\" : null", timed)
        self.assertIn("\"Timed out: ran past its ${check.timeout}-minute timeout\"", timed)
        self.assertIn("it.getClass().simpleName == 'ExceededTimeout'", self.body("exceededTimeout"))

    def test_given_a_check_its_limit_stopped_when_reported_then_it_fails_with_the_limits_words(self):
        body = self.body("runCheck")
        self.assertIn("boolean passed = code == 0 && problem == null && timedOut == null", body)
        self.assertRegex(body, r": timedOut != null \? timedOut\s*: problem != null")


class BuildNoticeLibraryTests(unittest.TestCase):
    """The build notices (Telegram): a build that runs a check, deploys or releases says it started and how it
    ended; any build that fails says so. Sent from the controller only, with a credential of their own, and never
    able to fail or stop a build."""

    def setUp(self):
        self.lib = library()

    def test_given_the_notices_when_read_then_their_credential_is_a_fixed_id_bound_by_telegram_alone(self):
        lib = self.lib
        self.assertEqual(field_literal(lib, "NOTICE_CREDENTIAL"), ("'", "pipeline-telegram"))
        for start, _, _, body in lib.strings:
            if body == "pipeline-telegram":
                self.assertIsNone(lib.function_at(start), f"line {lib.line(start)}: the id outside its field")
        self.assertEqual(len(re.findall(r"\bNOTICE_CREDENTIAL\b", lib.masked)), 3,
                         "the field, noticesOn's lookup and telegram's binding")
        body = lib.code[slice(*lib.functions["telegram"])]
        self.assertIn("usernamePassword(credentialsId: NOTICE_CREDENTIAL, usernameVariable: 'YGG_TELEGRAM_CHAT',", body)
        self.assertIn('"${TELEGRAM_API}/bot${env.YGG_TELEGRAM_TOKEN}/sendMessage"', body)
        self.assertIn("consoleLogResponseBody: false, quiet: true", body)

    def test_given_node_blocks_when_read_then_none_reaches_a_notice(self):
        # The token, like the forge's write token, never reaches an agent: every notice is sent from the controller.
        lib = self.lib
        for label, a, b in lib.node_blocks():
            reached = lib.reachable(a, b)
            for name in ("telegram", "noticeStart", "noticeWait", "noticeEnd", "withBuildNotice"):
                self.assertNotIn(name, reached, f"line {lib.line(a)}: node({label}) reaches {name}")

    def test_given_telegram_when_it_fails_then_the_build_goes_on_but_a_stop_still_stops_it(self):
        body = self.lib.code[slice(*self.lib.functions["telegram"])]
        self.assertRegex(body, r"catch \(FlowInterruptedException interruption\) \{\s*throw interruption\s*\}\s*"
                               r"catch \(Exception problem\) \{\s*echo ")
        self.assertNotIn("error ", body)
        self.assertNotIn("error(", body)

    def test_given_a_build_when_read_then_it_starts_a_notice_only_where_it_does_something(self):
        lib = self.lib
        callers = sorted({lib.function_at(m.start()) for m in re.finditer(r"(?<!void )\bnoticeStart\(", lib.masked)})
        self.assertEqual(callers, ["deployTo", "releasePullRequest", "releaseTag", "runChecks", "withBuildNotice"])
        body = lib.code[slice(*lib.functions["runChecks"])]
        self.assertRegex(body, r"List running = state\.plan\.findAll \{ it\.action == 'run' \}\.collect \{ it\.name \}\s*"
                               r"(//[^\n]*\n\s*)*if \(running && !state\.refresh\) \{\s*noticeStart\(")
        # Once per build: the first call sends it.
        body = lib.code[slice(*lib.functions["noticeStart"])]
        self.assertRegex(body, r"if \(env\.YGG_NOTICE_ID \|\| !noticesOn\(\)\) \{\s*return")
        # A deploy that waits for approval says so before it waits, in a notice of its own (noticeWait).
        body = lib.code[slice(*lib.functions["deployTo"])]
        self.assertLess(body.index("noticeWait("), body.index("input message:"))

    def test_given_an_input_step_when_read_then_a_wait_notice_is_sent_before_it(self):
        # Every wait for a person (an approval, the skip) sends its own notice first, naming what waits: the
        # build's start may have been told long before (a release pull request's checks), and noticeStart sends
        # only the first one, so without this the owner would never hear that production waits for the click.
        lib = self.lib
        inputs = list(re.finditer(r"\binput\s+(?:id|message):", lib.masked))
        self.assertGreaterEqual(len(inputs), 2, "the approval and the skip")
        for match in inputs:
            name = lib.function_at(match.start())
            start, _ = lib.functions[name]
            before = lib.code[start:match.start()]
            self.assertIn("noticeWait(", before, f"line {lib.line(match.start())}: {name} waits without a notice")
        callers = sorted({lib.function_at(m.start()) for m in re.finditer(r"(?<!void )\bnoticeWait\(", lib.masked)})
        self.assertEqual(callers, ["askToSkip", "deployTo"])
        body = lib.code[slice(*lib.functions["deployTo"])]
        self.assertRegex(body, r"if \(environment\.approval\) \{\s*(//[^\n]*\n\s*)*noticeWait\(\"[^\"]*\$\{app\} "
                               r"\$\{version\} to \$\{environment\.name\}")
        body = lib.code[slice(*lib.functions["askToSkip"])]
        self.assertRegex(body, r"noticeWait\([^\n]*SKIP_QUESTION")

    def test_given_a_wait_notice_when_read_then_it_is_always_sent_as_a_reply_linking_the_input_page(self):
        body = self.lib.code[slice(*self.lib.functions["noticeWait"])]
        # Not once per build, as noticeStart: every wait is told. Off only without the credential.
        self.assertNotRegex(body, r"if \(env\.YGG_NOTICE_ID[^)]*\) \{\s*return")
        self.assertRegex(body, r"if \(!noticesOn\(\)\) \{\s*return")
        self.assertIn('"${env.BUILD_URL}input/"', body)
        self.assertIn("safeText(what, 300)", body)
        # A reply to the build's start, so it notifies and reads with it; without one, it is the start.
        self.assertRegex(body, r"if \(env\.YGG_NOTICE_ID\) \{\s*fields\.reply_parameters = \[message_id: "
                               r"env\.YGG_NOTICE_ID as long, allow_sending_without_reply: true\]")
        self.assertRegex(body, r"String id = telegram\(fields\)\s*if \(id && !env\.YGG_NOTICE_ID\) \{\s*"
                               r"env\.YGG_NOTICE_ID = id")

    def test_given_a_quiet_build_when_it_ends_then_only_a_failure_is_told_and_a_started_one_gets_a_reply(self):
        body = self.lib.code[slice(*self.lib.functions["noticeEnd"])]
        self.assertRegex(body, r"if \(!started && outcome != 'failed'\) \{\s*return")
        self.assertIn("fields.reply_parameters = [message_id: env.YGG_NOTICE_ID as long", body)

    def test_given_every_job_when_read_then_its_end_is_told_and_a_timeout_or_stop_is_one_too(self):
        lib = self.lib
        for function in ("call", "releaseResume", "actionsRelease", "tagCheck"):
            self.assertIn("withBuildNotice", lib.calls[function], function)
        body = lib.code[slice(*lib.functions["call"])]
        self.assertLess(body.index("withBuildNotice("), body.index("timeout(time: 4"))
        body = lib.code[slice(*lib.functions["tagCheck"])]
        self.assertLess(body.index("withBuildNotice("), body.index("loadCatalog()"))
        self.assertLess(body.index("withBuildNotice("), body.index("Repair a moved or deleted tag"))
        body = lib.code[slice(*lib.functions["withBuildNotice"])]
        self.assertRegex(body, r"catch \(FlowInterruptedException interruption\) \{\s*noticeEnd\('stopped', "
                               r"interruptionText\(interruption\)\)\s*throw interruption")
        self.assertRegex(body, r"catch \(Exception problem\) \{\s*noticeEnd\('failed', failureText\(problem\)\)\s*"
                               r"throw problem")
        self.assertIn("env.YGG_NOTICE_SUBJECT = safeText(subject, 200)", body)


class NightlyCacheRefreshLibraryTests(unittest.TestCase):
    """develop's pushes mostly reuse their pull requests' passes and keep nothing in the package cache: develop's job
    runs its checks once a night, reusing nothing, when develop moved since the last refresh."""

    def setUp(self):
        self.lib = library()

    def test_given_the_job_properties_when_read_then_only_develop_with_checks_gets_the_nightly_trigger(self):
        lib = self.lib
        self.assertEqual(field_literal(lib, "CACHE_REFRESH_CRON"), ("'", "H H(4-7) * * *"))
        body = lib.code[slice(*lib.functions["call"])]
        self.assertIn("boolean refreshes = env.BRANCH_NAME == 'develop' && !env.CHANGE_ID && ctx.checks", body)
        self.assertIn("pipelineTriggers(refreshes ? [cron(CACHE_REFRESH_CRON)] : []),", body)

    def test_given_a_timer_build_of_develop_when_read_then_it_refreshes_and_deploys_nothing(self):
        lib = self.lib
        body = lib.code[slice(*lib.functions["refreshingCache"])]
        self.assertIn("env.BRANCH_NAME == 'develop' && !env.CHANGE_ID", body)
        self.assertIn("getBuildCauses('hudson.triggers.TimerTrigger$TimerTriggerCause')", body)
        body = lib.code[slice(*lib.functions["branchBuild"])]
        self.assertRegex(body, r"String branch = env\.BRANCH_NAME\s*if \(refreshingCache\(\)\) \{\s*"
                               r"cacheRefresh\(ctx\)\s*return\s*\}")
        reached = lib.reachable(*lib.functions["cacheRefresh"])
        for forbidden in ("deployTo", "syncRepository", "releasePullRequest", "releaseTag"):
            self.assertNotIn(forbidden, reached, forbidden)
        self.assertIn("runChecks", reached)

    def test_given_a_refresh_when_planned_then_it_reuses_nothing_and_counts_from_the_last_refresh(self):
        lib = self.lib
        body = lib.code[slice(*lib.functions["planChecks"])]
        self.assertIn("String base = mode == 'refresh' ? lastCheckedCommit('YGG_CACHED_COMMIT') : lastCheckedCommit()", body)
        self.assertIn("\"YGG_FRESH=${mode == 'refresh' ? '1' : ''}\"", body)
        self.assertRegex(body, r'if \[ -n "\$YGG_FRESH" \]; then\s*: >"\$YGG_TMP/statuses"\s*elif ')
        body = lib.code[slice(*lib.functions["cacheRefresh"])]
        self.assertIn("state = prepare(ctx, 'refresh')", body)
        # Kept by a passing check of develop: keepsPackages, unchanged.
        self.assertIn("'develop'", lib.code[slice(*lib.functions["keepsPackages"])])

    def test_given_a_refresh_when_its_checks_run_then_it_posts_only_theirs_and_starts_no_notice(self):
        body = self.lib.code[slice(*self.lib.functions["runChecks"])]
        self.assertRegex(body, r"if \(planned\.action != 'run'\) \{\s*(//[^\n]*\n\s*)*if \(state\.refresh\) \{\s*echo ")
        self.assertIn("if (running && !state.refresh) {", body)

    def test_given_a_refresh_when_it_ends_then_the_commits_it_counts_from_are_kept_and_a_failure_retries(self):
        body = self.lib.code[slice(*self.lib.functions["cacheRefresh"])]
        self.assertRegex(body, r"String checked = lastCheckedCommit\(\)\s*if \(checked\) \{\s*env\.YGG_CHECKED_COMMIT = checked")
        self.assertRegex(body, r"if \(head == last\) \{\s*env\.YGG_CACHED_COMMIT = last\s*echo [^\n]*\n\s*return")
        # Only after its checks passed: a failed night leaves the last refresh where it was.
        self.assertLess(body.index("if (failed) {"), body.rindex("env.YGG_CACHED_COMMIT = head"))
        self.assertRegex(body, r"withCommitLock\(ctx\) \{\s*state = prepare\(ctx, 'refresh'\)")
        body = self.lib.code[slice(*self.lib.functions["lastCheckedCommit"])]
        self.assertIn("String lastCheckedCommit(String variable = 'YGG_CHECKED_COMMIT')", self.lib.code)
        self.assertIn("build.buildVariables?.get(variable)", body)


class CiCapacityLibraryTests(unittest.TestCase):
    """How a build waits for the ci agent: checks take one of the ci-check slots before they ask for an
    executor, so the ci agent's other executors stay free for the short steps; and a job that has nothing of
    its own to check on a pull request (a library's docs site) asks for no executor at all."""

    def setUp(self):
        self.lib = library()

    def test_given_a_check_when_read_then_it_takes_a_ci_check_slot_before_its_executor(self):
        # The slot is waited for outside node(): a check waiting its turn holds no ci executor, and the
        # executors beyond the slots are left to Read yggdrasil.yml and Branch policy.
        lib = self.lib
        self.assertEqual(field_literal(lib, "CI_CHECK_SLOTS"), ("'", "ci-check"))
        start, end = lib.functions["runCheck"]
        body = lib.code[start:end]
        self.assertRegex(body, r"try \{\s*lock\(label: CI_CHECK_SLOTS, quantity: 1\) \{\s*"
                               r"reportStatus\(ctx\.repo, state\.sha, 'pending', check\.name, 'Running in Jenkins'\)\s*"
                               r"node\('ci'\) \{")
        locks = [(a, b) for a, b in lib.call_blocks("lock") if start <= a <= end]
        self.assertEqual(len(locks), 1, "runCheck takes one slot")
        ci = [(a, b) for label, a, b in lib.node_blocks() if label == "'ci'" and start <= a <= end]
        self.assertEqual(len(ci), 1, "runCheck has one node('ci') block")
        self.assertTrue(lib.inside(ci[0][0], locks) and lib.inside(ci[0][1], locks), "the node is inside the lock")
        # Inside the try, so a slot that cannot be had (casc.yaml without the ci-check resources) is a failed
        # check with its reason, not a build that stops before the other checks have reported.
        self.assertLess(body.index("try {"), body.index("lock(label: CI_CHECK_SLOTS"))
        self.assertLess(body.index("lock(label: CI_CHECK_SLOTS"), body.index("catch (Exception failure)"))

    def test_given_a_planned_check_when_it_waits_for_a_slot_then_its_status_says_waiting_not_running(self):
        # The slots are shared by every build: a check is "Running in Jenkins" only once it has one, so the
        # status's time from there is the check's own and the wait before it shows as a wait.
        lib = self.lib
        body = lib.code[slice(*lib.functions["runChecks"])]
        self.assertIn("reportStatus(ctx.repo, state.sha, 'pending', planned.name, 'Waiting for a ci slot')", body)
        self.assertNotIn("Running in Jenkins", body)
        self.assertLess(body.index("Waiting for a ci slot"), body.index("branches[planned.name] = {"))
        start, end = lib.functions["runCheck"]
        running = lib.code.index("'Running in Jenkins'", start)
        self.assertLess(running, end)
        self.assertTrue(lib.inside(running, [(a, b) for a, b in lib.call_blocks("lock") if start <= a <= end]))
        self.assertFalse(lib.inside(running, [(a, b) for _, a, b in lib.agent_blocks()]),
                         "posted from the controller, never inside a node")
        self.assertEqual(lib.code.count("'Running in Jenkins'"), 1)

    def test_given_the_ci_check_slots_when_read_then_no_node_block_waits_for_one(self):
        # A lock taken inside node() would hold the executor while it waits: what the slots are there to avoid.
        lib = self.lib
        slots = [m.start() for m in re.finditer(r"\block\(label: CI_CHECK_SLOTS", lib.code)]
        self.assertEqual(len(slots), 1, "one place takes a check slot")
        blocks = [(a, b) for _, a, b in lib.agent_blocks()]
        for offset in slots:
            self.assertFalse(lib.inside(offset, blocks), f"line {lib.line(offset)}: a check slot taken inside a node")
        # Every check runs through runCheck, the one place a slot is taken.
        self.assertIn("runCheck", lib.calls["runChecks"])

    def test_given_the_short_steps_when_read_then_they_take_no_check_slot(self):
        # Reading yggdrasil.yml and the branch policy are seconds of git and Python: they use the ci executors
        # the slots leave free, never a slot.
        lib = self.lib
        for function in ("prepare", "branchPolicy"):
            self.assertIn("node('ci')", lib.code[slice(*lib.functions[function])])
            reached = lib.code_reached(*lib.functions[function])
            self.assertNotIn("CI_CHECK_SLOTS", reached, f"{function} waits for a check slot")

    def test_given_a_job_left_to_the_deciding_entry_when_a_pull_request_builds_then_nothing_runs(self):
        # A library's docs site has no checks: its pull request build ran Read yggdrasil.yml and Branch policy,
        # two ci executors, to report the branch-policy status the library's own build reports on the same
        # commit. It returns first now, before any node, lock or status.
        lib = self.lib
        body = lib.code[slice(*lib.functions["pullRequest"])]
        guard = body.index("if (leavesToDecidingEntry(ctx)) {")
        self.assertIn("prepare(", body)
        self.assertIn("lock(", body)
        first = min(body.index(word) for word in ("prepare(", "lock(", "node(", "reportStatus(", "verify(")
                    if word in body)
        self.assertLess(guard, first)
        self.assertIn("return", body[guard:first])
        body = lib.code[slice(*lib.functions["leavesToDecidingEntry"])]
        self.assertIn("ctx.deciding != null && ctx.deciding != ctx.app && !ctx.checks && !ctx.actionsChecks", body)

    def test_given_a_job_left_to_the_deciding_entry_when_a_push_deploys_nothing_then_nothing_runs(self):
        # A push to develop of a docs site's repository: nothing to deploy (it deploys on main), no checks, no
        # sync (only the deciding entry syncs). A push it deploys still reads the file and runs deploy.inputs.
        body = self.lib.code[slice(*self.lib.functions["branchBuild"])]
        guard = body.index("if (!deployToParameter && checked && (targets || !leavesToDecidingEntry(ctx))) {")
        self.assertLess(guard, body.index("state = prepare(ctx, 'push'"))
        # A release branch is checked only when it deploys: its release pull request reuses develop's results.
        self.assertIn("boolean checked = branch in checkedBranches(ctx.rules) || (branch.startsWith('release/') && targets)",
                      body)

    def test_given_the_job_context_when_read_then_it_knows_the_deciding_entry_and_its_own_checks(self):
        body = self.lib.code[slice(*self.lib.functions["catalogContext"])]
        self.assertIn("Map entry = application ?: repositoryEntry", body)
        self.assertIn("deciding: decidingEntry(catalog, repo), checks: (entry.checks ?: []) as List", body)
        self.assertIn("actionsChecks: (entry.actionsChecks ?: []) as List", body)

    def test_given_the_deciding_entry_when_read_then_it_decides_as_the_catalog_does(self):
        # catalog.py repository_entries: the entry that releases, else the repositories entry, else the first
        # application. The catalog allows one entry that releases, so a releasing application first and then
        # the repositories entry (releasing or not) is the same order.
        body = self.lib.code[slice(*self.lib.functions["decidingEntry"])]
        self.assertIn("it.kind != 'platform' && (it.repository ?: it.id) == repository", body)
        releasing = body.index("it.trigger == 'release'")
        entry = body.index("findRepositoryEntry(catalog, repository)")
        self.assertLess(releasing, entry)
        self.assertLess(entry, body.index("applications ? applications[0].id.toString() : null"))

    def test_given_the_catalog_when_the_jobs_left_to_the_deciding_entry_are_listed_then_they_are_the_docs_sites(self):
        # The same rule over this installation's catalog, with catalog.py's deciding entry: every library's
        # docs site is left out on its pull requests, and no deciding entry, nor any job with checks, ever is.
        catalog = catalog_module.load()
        left, deciding = set(), set()
        for entries in catalog_module.repository_entries(catalog).values():
            deciding.add(entries[0]["id"])
            for entry in entries[1:]:
                if not entry["entry"].get("checks") and not entry["entry"].get("actionsChecks"):
                    left.add(entry["id"])
        self.assertFalse(left & deciding)
        libraries = [entry["id"] for entry in catalog["repositories"]
                     if entry["id"].startswith("dotnet-") and entry.get("release") == "owner-tag"]
        self.assertTrue(libraries)
        # No code yet, so no docs site to deploy: take each off this set with the change that adds its site.
        without_site = {"dotnet-billing", "dotnet-billing-moneta", "dotnet-billing-paddle", "dotnet-billing-polar",
                        "dotnet-billing-stripe", "dotnet-billing-testing"}
        self.assertLessEqual(without_site, set(libraries))
        for library_id in libraries:
            with self.subTest(library=library_id):
                self.assertEqual(f"{library_id}-docs" in left, library_id not in without_site)
        for _, app in catalog_module.applications(catalog, deployable=True):
            if app["id"] in left:
                self.assertFalse(app.get("checks"), app["id"])


class ReleaseLibraryTests(unittest.TestCase):
    """The release pull request, its files and the actions-release job: who holds which token, where
    the waits are, and what goes into a release."""

    def setUp(self):
        self.lib = library()

    def release_blocks(self):
        blocks = [(label, start, end) for label, start, end in self.lib.node_blocks() if label == "'release'"]
        self.assertGreaterEqual(len(blocks), 3, "the release build, the gathering and actions-release's reading")
        return blocks

    def only_on_publish_agent(self, function, publish, depth=0):
        """Whether every call of the library function is inside a closure given to onPublishAgent, or in a
        function that is itself only called there."""
        lib = self.lib
        own = lib.functions[function]
        # Its calls: not inside itself, and not its definition (a return type before the name).
        calls = [m.start() for m in re.finditer(rf"\b{function}\s*\(", lib.masked)
                 if not own[0] <= m.start() <= own[1]
                 and not re.search(r"(?:def|void|String|Map|List|boolean|int)\s+$", lib.masked[max(0, m.start() - 20):m.start()])]
        if not calls or depth > 5:
            return False
        return all(lib.inside(offset, publish)
                   or (lib.function_at(offset) and self.only_on_publish_agent(lib.function_at(offset), publish, depth + 1))
                   for offset in calls)

    def test_given_release_agent_blocks_when_read_then_they_bind_only_the_read_token_and_allow_listed_ids(self):
        # The release agent runs a repository's build and validation: no write token, no GitHub App, nothing
        # posted, nothing published from there. It reads with the read credential and binds the ids of
        # release.build.credentials through withCheckCredentials (checked against the catalog entry).
        lib = self.lib
        for label, start, end in self.release_blocks():
            where = f"line {lib.line(start)}: node({label})"
            reached = lib.reachable(start, end)
            for forbidden in ("onPublishAgent", "github", "githubLook", "pollGithub", "reportStatus", "httpRequest",
                              "mergeAndTag", "publishRelease", "windowsFiles"):
                self.assertNotIn(forbidden, reached, f"{where} reaches {forbidden}")
            code = lib.code_reached(start, end, leaving_out=("forgeCredential", "withForgeToken", "github"))
            self.assertLessEqual(set(re.findall(r"withForgeToken\(\s*'(\w+)'", code)), {"read"}, where)
            for literal in ("'write'", "'github'", "'github.sh'", "'publish-release.sh'", "'github-app'"):
                self.assertNotIn(literal, code, f"{where} has {literal}")
        start, end = lib.functions["buildReleaseFiles"]
        self.assertRegex(lib.code[start:end], r"withCheckCredentials\(\[name: 'release-build', credentials: build\.credentials\], entry, 'releaseCredentials'\)")

    def test_given_the_publish_agent_when_read_then_it_alone_gets_the_write_token_and_the_github_app(self):
        lib = self.lib
        start, end = lib.functions["onPublishAgent"]
        (label, node_start, node_end), = [b for b in lib.node_blocks() if start < b[1] < end]
        self.assertEqual(label, "ctx.forge.publishAgent")
        for access in ("write", "github"):
            for match in re.finditer(rf"withForgeToken\(\s*'{access}'", lib.code):
                function = lib.function_at(match.start())
                if function == "onPublishAgent":
                    self.assertTrue(node_start < match.start() < node_end, f"line {lib.line(match.start())}: outside its node")
                else:
                    # reportStatus posts from the controller; github() is the GitHub path that has always
                    # run on the last release environment's agent (the default publish agent).
                    self.assertIn((access, function), (("write", "reportStatus"), ("github", "github")),
                                  f"line {lib.line(match.start())}: {access} bound in {function}")
        self.assertEqual({name for name, calls in lib.calls.items() if "github" in calls and name in lib.functions},
                         {"release"}, "github() is only the old GitHub path's")
        # Every merge, tag, upload, release, branch deletion and GitHub Actions call runs in a closure given to
        # onPublishAgent (or is the old GitHub path's github() call).
        publish = lib.call_blocks("onPublishAgent")
        for start, _, quote, body in lib.strings:
            if body in ("merge-pr", "create-tag", "delete-branch", "publish-release.sh", "download-artifacts", "github.sh"):
                function = lib.function_at(start)
                if function in ("release", "githubLook") or (body == "github.sh" and function == "github"):
                    continue
                self.assertTrue(lib.inside(start, publish) or self.only_on_publish_agent(function, publish),
                                f"line {lib.line(start)}: '{body}' outside onPublishAgent")
        # The Windows files are downloaded and stashed there, and only unstashed on the release agent.
        start, end = lib.functions["windowsFiles"]
        body = lib.code[start:end]
        self.assertRegex(body, r"onPublishAgent\(ctx, false, true\)")
        self.assertLess(body.index("'download-artifacts'"), body.index("stashGlob("))

    def test_given_the_release_waits_when_read_then_each_is_outside_node_with_short_looks(self):
        lib = self.lib
        # The skip: exactly the design's words, an input outside any node, Abort failing the release.
        self.assertEqual(field_literal(lib, "SKIP_QUESTION"), ('"', "GitHub Actions checks didn't finish. Deploy without them?"))
        self.assertEqual(field_literal(lib, "SKIP_BUTTON"), ("'", "Deploy without GitHub Actions checks"))
        start, end = lib.functions["askToSkip"]
        self.assertRegex(lib.code[start:end], r"input id: 'SkipActions', message: SKIP_QUESTION, ok: SKIP_BUTTON")
        self.assertIn("rejected(interruption)", lib.code[start:end])
        for label, start, end in lib.agent_blocks():
            self.assertNotIn("askToSkip", lib.reachable(start, end), f"line {lib.line(start)}: {label}")
        # The Actions checks, the tag reaching GitHub and the Windows run: each a poll, never a blocking call
        # (wait-ref is asked with a timeout of 0: one look).
        start, end = lib.functions["waitForReleaseActions"]
        self.assertRegex(lib.code[start:end], r"pollGithub\(ctx, seconds, 'GitHub Actions', \['actions-status'")
        start, end = lib.functions["windowsFiles"]
        body = lib.code[start:end]
        self.assertRegex(body, r"pollGithub\([^\n]*\['wait-ref', ctx\.repo, \"refs/tags/\$\{tag\}\", '0'\]")
        self.assertRegex(body, r"pollGithub\([^\n]*\['run-status', ctx\.repo, run\]")
        self.assertNotIn("'wait-checks'", lib.code[slice(*lib.functions["releasePullRequest"])])
        start, end = lib.functions["publishRelease"]
        self.assertRegex(lib.code[start:end], r"pollGithub\([^\n]*\['wait-ref', ctx\.repo, \"refs/tags/\$\{tag\}\", '0'\]")

    def test_given_release_files_when_read_then_only_the_declared_globs_get_in_and_links_are_refused(self):
        lib = self.lib
        start, end = lib.functions["buildReleaseFiles"]
        body = lib.code[start:end]
        self.assertIn("List globs = (build.files ?: []) as List", body)
        self.assertLess(body.index("refuseLinks(false"), body.index("stashGlob("))
        self.assertRegex(lib.code[slice(*lib.functions["stashGlob"])], r"stash name: name, includes: glob, allowEmpty: false")
        start, end = lib.functions["windowsFiles"]
        body = lib.code[start:end]
        self.assertIn("List globs = windows.files ? (windows.files as List) : ['**']", body)
        self.assertLess(body.index("refuseLinks(true"), body.index("stashGlob("))
        # Gathered on the release agent from those stashes only, no link among them, and stashed as the set
        # publish-release.sh gets BEFORE the validation runs: the validation (repository code, root, the
        # whole workspace mounted) is pass or fail only and reads a copy, so nothing it adds or rewrites is
        # uploaded.
        start, end = lib.functions["gatherReleaseFiles"]
        body = lib.code[start:end]
        first = body.index("refuseLinks(true, 'the release files')")
        self.assertLess(body.index("unstash name"), first)
        stashed = body.index("stash name: 'release-files'")
        self.assertEqual(body.count("stash name:"), 1)
        self.assertLess(first, stashed)
        validated = body.index("run-check.sh release-validate")
        self.assertLess(stashed, validated)
        self.assertLess(body.index("cp -R release-files release-check"), validated)
        self.assertIn("printf 'RELEASE_FILES=%s\\\\n' \"$WORKSPACE/release-check\"", body)
        self.assertNotIn("$WORKSPACE/release-files", body)
        self.assertNotRegex(body[validated:], r"\bstash\b")
        # publish-release.sh gets a directory emptied first, holding only that stash, checked again.
        start, end = lib.functions["publishRelease"]
        body = lib.code[start:end]
        cleared = body.index("deleteDir()")
        self.assertLess(cleared, body.index("unstash files.stash"))
        self.assertLess(body.index("unstash files.stash"), body.index("refuseLinks(true, 'the release files')"))
        self.assertLess(body.index("refuseLinks(true, 'the release files')"), body.index("'publish-release.sh'"))
        self.assertIn('"${env.WORKSPACE}/release-files"]', body)
        # A glob is relative, with nothing the stash step would split on.
        glob = re.compile(field_pattern(lib, "RELEASE_GLOB"))
        for good in ("dist/*.tar.gz", "*/*.msi", "**", "out/app-1.0.0+linux.zip"):
            self.assertTrue(glob.fullmatch(good), good)
        for bad in ("a,b", "a b", "/etc/passwd", "-x", "dist/*.zip\n", ""):
            self.assertFalse(glob.fullmatch(bad), repr(bad))
        start, end = lib.functions["usableGlob"]
        self.assertIn("!glob.split('/').any { it in ['.', '..', ''] }", lib.code[start:end])
        self.assertIn("usableGlob", lib.calls["releaseProblem"])
        self.assertIn("usableGlob", lib.calls["nugetProblem"])

    def body(self, name):
        start, end = self.lib.functions[name]
        return self.lib.code[start:end]

    def test_given_release_finalize_when_read_then_it_runs_after_the_validation_in_a_node_of_its_own(self):
        # The order the controller ruled: build's and the Windows files gathered, release.validate passed, then
        # release.finalize, then the upload set stashed. finalize is called once the gathering's node is
        # over: the validation ran there as root with the whole workspace, yggdrasil/scripts/ included.
        lib = self.lib
        start, end = lib.functions["gatherReleaseFiles"]
        body = self.body("gatherReleaseFiles")
        self.assertIn("Map finalize = releaseConfig.finalize as Map", body)
        # The gathering's checkout is the validation's alone now.
        self.assertIn("if (validate) {\n        checkoutTag(ctx, tag, sha)", body)
        self.assertNotIn("validate || finalize", body)
        finalized = body.index("return finalize ? finalizeReleaseFiles(ctx, entry, finalize, tag, sha) : 'release-files'")
        self.assertLess(body.index("stash name: 'release-files'"), finalized)
        self.assertLess(body.index('error "release.validate failed'), finalized)
        (label, node_start, node_end), = [b for b in lib.node_blocks() if start < b[1] < end]
        self.assertEqual(label, "'release'")
        self.assertGreater(start + finalized, node_end, "finalize is called after the gathering's node, not in it")
        # Nothing of the gathering's node reaches finalize's steps or a script of its workspace after the
        # validation: the validation's sh step is the last one there.
        node_code = lib.code[node_start:node_end]
        self.assertNotIn("finalizeReleaseFiles", lib.reachable(node_start, node_end))
        after = node_code[node_code.index("run-check.sh release-validate"):node_code.index("} finally {")]
        self.assertNotRegex(after, r"yggdrasil/scripts|\bsh\s*\(script")
        self.assertNotIn("finalizeInWorkspace", lib.reachable(node_start, node_end))
        # Only the gathering calls it, and releaseFiles hands the entry down for its credentials.
        self.assertEqual({name for name, calls in lib.calls.items() if "finalizeReleaseFiles" in calls
                          and name != "finalizeReleaseFiles"}, {"gatherReleaseFiles"})
        self.assertIn("gatherReleaseFiles(ctx, entry, releaseConfig, tag, sha, built, windows)", self.body("releaseFiles"))

    def test_given_release_finalize_when_read_then_its_node_starts_from_a_fresh_checkout_of_the_tag_and_tools(self):
        # The ruling's fix: finalize binds credentials and runs yggdrasil/scripts/run-check.sh on the host, so its
        # node must not inherit anything a container could have written. Its first step is checkoutTag, which
        # deletes and fetches app/ and yggdrasil/ again (checkoutCommit, then checkoutTools), as release.build's
        # node does; its steps (finalizeInWorkspace) run only after that, there, and are called from nowhere else.
        lib = self.lib
        start, end = lib.functions["finalizeReleaseFiles"]
        (label, node_start, node_end), = [b for b in lib.node_blocks() if start < b[1] < end]
        self.assertEqual(label, "'release'")
        inside = lib.code[node_start:node_end]
        self.assertRegex(inside, r"^\{\s*try \{\s*checkoutTag\(ctx, tag, sha\)\s*upload = finalizeInWorkspace\(entry, finalize, tag\)")
        self.assertRegex(inside, r"\} finally \{\s*cleanScratch\(\)\s*cleanWs\(\)")
        self.assertEqual({name for name, calls in lib.calls.items() if "finalizeInWorkspace" in calls
                          and name != "finalizeInWorkspace"}, {"finalizeReleaseFiles"})
        # What "fresh" means: the checkout is deleted and made again, and so are the tools, from the library's tag.
        self.assertIn("checkoutCommit(ctx, sha)", self.body("checkoutTag"))
        commit = self.body("checkoutCommit")
        self.assertLess(commit.index("rm -rf app"), commit.index("git init --quiet app"))
        self.assertIn("checkoutTools()", commit)
        tools = self.body("checkoutTools")
        self.assertLess(tools.index("rm -rf yggdrasil"), tools.index("git init --quiet yggdrasil"))
        # The step's own directories are made again before anything is put there.
        steps = self.body("finalizeInWorkspace")
        self.assertIn("for (String directory : ['release-check', 'release-upload']) {\n    dir(directory) {\n      deleteDir()", steps)
        self.assertLess(steps.index("deleteDir()"), steps.index("unstash 'release-files'"))

    def test_given_release_finalize_when_read_then_it_sees_the_set_as_validate_and_binds_only_release_credentials(self):
        body = self.body("finalizeInWorkspace")
        # A fresh copy of the gathered set, from its stash, in the node's fresh workspace.
        cleared = body.index("deleteDir()")
        unstashed = body.index("unstash 'release-files'")
        self.assertLess(cleared, unstashed)
        self.assertLess(body.index("dir('release-check') {\n    unstash 'release-files'"), body.index("releaseSums()"))
        # The validation's layout: RELEASE_FILES is release-check/, the whole workspace mounted, run from app/.
        self.assertIn("printf 'RELEASE_FILES=%s\\\\n' \"$WORKSPACE/release-check\"", body)
        self.assertIn("printf 'RELEASE_TAG=%s\\\\n' \"$YGG_TAG\"", body)
        self.assertIn("printf 'RELEASE_VERSION=%s\\\\n' \"$YGG_VERSION\"", body)
        self.assertIn('run-check.sh release-finalize "$YGG_IMAGE" "$WORKSPACE" --env-file "$YGG_ENV_FILE"', body)
        self.assertIn("-- sh -c 'cd app && exec sh -c \"$1\"' sh \"$YGG_RUN\"", body)
        # Its credentials: release.finalize.credentials, checked against releaseCredentials (as release.build's),
        # written to the env file the step reads and nowhere else.
        self.assertRegex(body, r"withCheckCredentials\(\[name: 'release-finalize', credentials: finalize\.credentials\], "
                               r"entry, 'releaseCredentials'\) \{ String envFile ->")
        self.assertIn('"YGG_ENV_FILE=${envFile ?: "${scratch()}/release-finalize.env"}"', body)
        self.assertIn('>>"$YGG_ENV_FILE"', body)

    def test_given_release_finalize_when_read_then_it_may_only_add_and_its_files_join_the_upload_set(self):
        lib = self.lib
        body = self.body("finalizeInWorkspace")
        before = body.index("String before = releaseSums()")
        ran = body.index("run-check.sh release-finalize")
        after = body.index("String after = releaseSums()")
        compared = body.index("if (after != before) {")
        # The set checksummed after it is copied and before the step, again after it, and compared before
        # anything of the step's is used.
        self.assertLess(body.index("unstash 'release-files'"), before)
        self.assertLess(before, ran)
        self.assertLess(ran, after)
        self.assertLess(after, compared)
        self.assertRegex(body[compared:], r"^if \(after != before\) \{\s*error \"release\.finalize changed the release files")
        self.assertRegex(body, r"if \(code != 0\) \{\s*error \"release\.finalize failed \(exit \$\{code\}\): nothing is published")
        self.assertIn("sh(script: RELEASE_SUMS, returnStdout: true)", self.body("releaseSums"))
        self.assertIn("dir('release-check')", self.body("releaseSums"))
        # Its files: the declared globs only, matched in the checkout past the link guard, like release.build's.
        self.assertIn("List globs = (finalize.files ?: []) as List", body)
        globbed = body.index("stashGlob(name, globs[i] as String, 'release.finalize.files')")
        self.assertLess(compared, globbed)
        self.assertLess(body.index("refuseLinks(false, 'the release finalize step')"), globbed)
        # The upload set: the stash taken before validate and finalize ran, and finalize's files under
        # finalize/, no link among them -- stashed last, under its own name, which gatherReleaseFiles returns.
        upload = body[globbed:]
        # release-upload/ is deleted and made again after the container (which had the whole workspace as
        # root and may have written there) and before anything is put in it; rm, which never follows a link.
        container = body.index("run-check.sh release-finalize")
        remade = body.index("sh(script: 'rm -rf -- release-upload && mkdir -p release-upload/finalize')")
        self.assertLess(container, remade)
        self.assertLess(remade, body.index("dir('release-upload') {\n    unstash 'release-files'"))
        self.assertLess(remade, body.index("stash name: 'release-upload'"))
        self.assertLess(upload.index("mkdir -p release-upload/finalize"), upload.index("unstash 'release-files'"))
        self.assertLess(upload.index("unstash 'release-files'"), upload.index("dir('release-upload/finalize')"))
        self.assertLess(upload.index("unstash name"), upload.index("refuseLinks(true, 'the release files')"))
        self.assertLess(upload.index("refuseLinks(true, 'the release files')"),
                        upload.index("stash name: 'release-upload', includes: '**', allowEmpty: true"))
        self.assertIn("return 'release-upload'", upload)
        self.assertEqual(body.count("stash name:"), 1)
        # Nothing published from here: that is publishRelease's, on the publish agent, after this returns.
        self.assertNotIn("publish-release", body)
        # releaseProblem checks it before anything runs: image, run, and its globs as release.build's.
        problem = self.body("releaseProblem")
        self.assertIn("for (String part : ['build', 'validate', 'finalize'])", problem)
        self.assertIn("[field: 'release.finalize.files', globs: finalize?.files]", problem)

    def test_given_a_failing_finalize_when_read_then_publish_release_is_never_reached_and_resume_runs_it_again(self):
        # A failure in finalizeReleaseFiles is an error inside releaseFiles, which releaseFromTag calls before the
        # packages and the publication with nothing in between to swallow it; and every release path -- the
        # release pull request, a tag build, release-resume -- goes through releaseFromTag, so a resume runs
        # the step again.
        lib = self.lib
        body = self.body("releaseFromTag")
        self.assertLess(body.index("releaseFiles("), body.index("publishRelease("))
        self.assertNotRegex(body[:body.index("publishRelease(")], r"\btry\b|\bcatch\b")
        self.assertNotRegex(self.body("releaseFiles"), r"\btry\b|\bcatch\b")
        # finalizeReleaseFiles' try has a finally (the cleanup) and no catch: a failure goes through.
        self.assertNotRegex(self.body("finalizeReleaseFiles"), r"\bcatch\b")
        self.assertNotRegex(self.body("finalizeInWorkspace"), r"\btry\b|\bcatch\b")
        for entry_point in ("releasePullRequest", "tagBuild", "releaseResume"):
            start, end = lib.functions[entry_point]
            self.assertIn("finalizeReleaseFiles", lib.reachable(start, end), entry_point)

    @unittest.skipUnless(os.name == "posix" and shutil.which("sha256sum"), "runs the embedded script with sh")
    def test_given_the_release_sums_when_the_set_changes_then_the_list_differs_and_only_then(self):
        # RELEASE_SUMS is the whole of the "may only add" rule: every way of touching a file of the set must
        # change its output, and leaving the set alone must not.
        script = release_sums(self.lib)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp) / "release-check"
            (root / "build" / "dist").mkdir(parents=True)
            (root / "windows" / "app-windows").mkdir(parents=True)
            (root / "build" / "dist" / "app.tar.gz").write_text("app 1.0.0\n")
            (root / "windows" / "app-windows" / "setup.msi").write_text("installer\n")

            def sums():
                done = subprocess.run(["sh", "-c", script], cwd=root, capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout

            first = sums()
            self.assertIn("./build/dist/app.tar.gz", first)
            self.assertIn(hashlib.sha256(b"app 1.0.0\n").hexdigest(), first)
            self.assertEqual(sums(), first, "an untouched set gives the same list")
            target = root / "build" / "dist" / "app.tar.gz"
            changes = (
                ("a file rewritten", lambda: target.write_text("app 1.0.1\n"), lambda: target.write_text("app 1.0.0\n")),
                ("a file removed", target.unlink, lambda: target.write_text("app 1.0.0\n")),
                ("a file added", lambda: (root / "build" / "extra.txt").write_text("x"),
                 lambda: (root / "build" / "extra.txt").unlink()),
                ("an empty file added", lambda: (root / "SHA256SUMS").write_text(""), lambda: (root / "SHA256SUMS").unlink()),
                ("a directory added", lambda: (root / "signed").mkdir(), lambda: (root / "signed").rmdir()),
                ("a file renamed", lambda: target.rename(root / "build" / "dist" / "app2.tar.gz"),
                 lambda: (root / "build" / "dist" / "app2.tar.gz").rename(target)),
            )
            for what, change, undo in changes:
                with self.subTest(change=what):
                    change()
                    self.assertNotEqual(sums(), first, what)
                    undo()
                    self.assertEqual(sums(), first, f"{what}, undone")
            # A file replaced by a link to the same bytes: its content is unchanged, its type is not.
            elsewhere = pathlib.Path(temp) / "copy"
            elsewhere.write_text("app 1.0.0\n")
            target.unlink()
            target.symlink_to(elsewhere)
            self.assertNotEqual(sums(), first, "a file replaced by a link")

    @unittest.skipUnless(os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() != 0, "needs a user root does not override")
    def test_given_a_file_the_release_sums_cannot_read_when_run_then_it_fails(self):
        # A step that makes a file of the set unreadable must not get past the comparison by an empty sum.
        script = release_sums(self.lib)
        with tempfile.TemporaryDirectory() as temp:
            locked = pathlib.Path(temp) / "locked.bin"
            locked.write_text("secret\n")
            locked.chmod(0)
            try:
                done = subprocess.run(["sh", "-c", script], cwd=temp, capture_output=True, text=True, timeout=30)
            finally:
                locked.chmod(0o600)
            self.assertNotEqual(done.returncode, 0, done.stdout)

    def test_given_finalize_and_windows_when_the_actions_checks_do_not_finish_then_the_skip_is_never_offered(self):
        # The skip publishes without the Windows files, which release.finalize must cover: such a release fails
        # before anything is deployed instead of asking.
        self.assertIn("return releaseConfig != null && releaseConfig.windows != null && releaseConfig.finalize != null",
                      self.body("needsWindowsFiles"))
        body = self.body("waitForReleaseActions")
        refused = body.index("if (needsWindowsFiles(state.config?.release as Map)) {")
        self.assertLess(body.index("didn't finish within"), refused)
        self.assertLess(refused, body.index("askToSkip()"))
        self.assertRegex(body[refused:], r"^if \(needsWindowsFiles\(state\.config\?\.release as Map\)\) \{\s*"
                                         r"error \"Not releasing: yggdrasil\.yml's release\.finalize must cover the Windows files")
        # It is asked before the deploys: nothing deployed, nothing merged.
        body = self.body("releasePullRequest")
        self.assertLess(body.index("waitForReleaseActions("), body.index("deployTo("))

    def test_given_finalize_and_missing_windows_files_when_read_then_the_release_stops_before_publishing(self):
        # Never a partial set: missing Windows files stop a release with release.finalize, inside releaseFiles,
        # before the gathering, the packages and the publication -- the way a failed validation does -- and the
        # release pull request adds the resume note to any failure after its merge.
        body = self.body("releaseFiles")
        missing = body.index("if (got.stashes == null) {")
        stopped = body.index("if (needsWindowsFiles(releaseConfig)) {")
        self.assertLess(missing, stopped)
        self.assertLess(stopped, body.index("The release goes on without them."))
        self.assertLess(stopped, body.index("gatherReleaseFiles("))
        self.assertRegex(body[stopped:], r"^if \(needsWindowsFiles\(releaseConfig\)\) \{\s*error \"The Windows files are missing "
                                         r"\(\$\{got\.reason\}\): \$\{files\.missing\.join\(', '\)\}\. release\.finalize must cover the whole set")
        self.assertIn("nothing is published, and no draft release was made.", body[stopped:])
        release = self.body("releaseFromTag")
        self.assertLess(release.index("releaseFiles("), release.index("publishPackages("))
        self.assertLess(release.index("releaseFiles("), release.index("publishRelease("))
        self.assertRegex(self.body("releasePullRequest"),
                         r"releaseFromTag\([^\n]*\n\s*\} catch \(FlowInterruptedException interruption\) \{\s*echo resumeNote\(ctx, tag\)"
                         r"[\s\S]*catch \(Exception problem\) \{\s*error \"\$\{failureText\(problem\)\}\\n\$\{resumeNote\(ctx, tag\)\}\"")

    def test_given_the_upload_set_when_read_then_its_names_are_checked_unique_before_it_is_stashed(self):
        # publish-release.sh uploads by name, and refused two files of one name only after a library's NuGet push:
        # the check is on the release agent, on the whole set, before its stash (and so before any push or draft).
        gather = self.body("gatherReleaseFiles")
        self.assertLess(gather.index("refuseDuplicateNames('the release files')"), gather.index("stash name: 'release-files'"))
        self.assertLess(gather.index("refuseLinks(true, 'the release files')"), gather.index("refuseDuplicateNames("))
        final = self.body("finalizeInWorkspace")
        checked = final.index("refuseDuplicateNames(\"the release files and release.finalize's\")")
        self.assertLess(final.index("dir('release-upload/finalize')"), checked)
        self.assertLess(checked, final.index("stash name: 'release-upload'"))
        body = self.body("refuseDuplicateNames")
        self.assertIn("sh(script: DUPLICATE_NAMES, returnStdout: true)", body)
        self.assertRegex(body, r"if \(names\) \{\s*error ")
        self.assertIn("Nothing is published, and no draft release was made.", body)
        self.assertEqual({name for name, calls in self.lib.calls.items() if "refuseDuplicateNames" in calls
                          and name != "refuseDuplicateNames"}, {"gatherReleaseFiles", "finalizeInWorkspace"})

    def test_given_the_duplicate_names_script_when_read_then_it_is_bash_with_pipefail_and_nul_separated(self):
        # Jenkins' sh runs a script that starts with #! by that interpreter: pipefail needs bash. Names travel
        # NUL-separated (a file name may hold a newline), and refuseDuplicateNames splits them on NUL.
        script = duplicate_names(self.lib)
        self.assertTrue(script.startswith("#!/usr/bin/env bash\nset -euo pipefail\n"), script)
        self.assertIn("find . -type f -printf '%f\\0' | sort -z | uniq -zd", script)
        self.assertNotIn("head", script, "a head in the pipe would fail it by SIGPIPE under pipefail")
        self.assertIn("names.split('\\u0000')", self.body("duplicateText"))
        self.assertIn("if (names) {", self.body("refuseDuplicateNames"))

    @unittest.skipUnless(os.name == "posix" and shutil.which("uniq") and shutil.which("bash"), "runs the embedded script with bash")
    def test_given_files_of_one_name_in_different_directories_when_checked_then_the_name_is_reported(self):
        script = duplicate_names(self.lib)
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            (root / "build" / "dist").mkdir(parents=True)
            (root / "windows" / "app-windows").mkdir(parents=True)
            (root / "finalize" / "signed").mkdir(parents=True)
            (root / "build" / "dist" / "app.tar.gz").write_text("a")
            (root / "windows" / "app-windows" / "setup.msi").write_text("b")
            (root / "finalize" / "signed" / "SHA256SUMS").write_text("c")

            def names():
                done = subprocess.run(["bash", "-c", script], cwd=root, capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout == "" or done.stdout.endswith("\0"), repr(done.stdout))
                return [name for name in done.stdout.split("\0") if name]

            self.assertEqual(names(), [], "unique names pass")
            # A name in two places, from two steps: what the release would show twice.
            (root / "build" / "dist" / "SHA256SUMS").write_text("d")
            self.assertEqual(names(), ["SHA256SUMS"])
            (root / "windows" / "app-windows" / "app.tar.gz").write_text("e")
            self.assertEqual(names(), ["SHA256SUMS", "app.tar.gz"])
            # A directory of that name is not a file: only files are uploaded.
            (root / "windows" / "setup.msi").mkdir()
            self.assertEqual(names(), ["SHA256SUMS", "app.tar.gz"])
            # A name with a newline in it is one name, not two lines that could each look unique.
            (root / "build" / "a\nb").write_text("f")
            (root / "windows" / "a\nb").write_text("g")
            self.assertEqual(names(), ["SHA256SUMS", "a\nb", "app.tar.gz"])
            # Many clashes: all of them, nothing cut off in the pipe (refuseDuplicateNames names 20).
            for n in range(30):
                (root / "build" / f"dup-{n:02}").write_text("h")
                (root / "windows" / f"dup-{n:02}").write_text("i")
            self.assertEqual(len(names()), 33)

    def test_given_the_finalize_container_when_it_is_done_then_the_directories_the_host_reads_are_checked(self):
        # After the container, the host reads app/ (finalize's globs) and release-check/ (the checksums): each
        # must still be a real directory, not a link a root container left in its place pointing anywhere on the
        # agent (a glob over a linked app/ would upload the agent's files). Checked before either is read.
        body = self.body("finalizeInWorkspace")
        container = body.index("run-check.sh release-finalize")
        layout = body.index("int layout = sh(script:")
        self.assertLess(container, layout)
        self.assertLess(layout, body.index("String after = releaseSums()"))
        self.assertLess(layout, body.index("dir('app')"))
        script = body[layout:body.index("returnStatus: true)", layout)]
        self.assertIn("for directory in app release-check; do", script)
        self.assertIn('if [ -L "$directory" ] || [ ! -d "$directory" ]; then', script)
        self.assertRegex(body[layout:], r"if \(layout != 0\) \{\s*error \"release\.finalize replaced app/ or release-check/")

    @unittest.skipUnless(os.name == "posix", "runs the embedded script with sh")
    def test_given_a_linked_or_missing_directory_when_the_layout_is_checked_then_it_refuses(self):
        body = self.body("finalizeInWorkspace")
        start = body.index("int layout = sh(script: '''") + len("int layout = sh(script: '''")
        script = body[start:body.index("''', returnStatus: true)", start)]
        with tempfile.TemporaryDirectory() as temp:
            work = pathlib.Path(temp)
            (work / "app").mkdir()
            (work / "release-check").mkdir()

            def check():
                return subprocess.run(["sh", "-c", script], cwd=work, capture_output=True, text=True, timeout=30)

            self.assertEqual(check().returncode, 0)
            (work / "app").rename(work / "app-real")
            (work / "app").symlink_to("/etc")
            done = check()
            self.assertEqual(done.returncode, 3)
            self.assertIn("app is no longer a directory", done.stderr)
            (work / "app").unlink()
            (work / "app").write_text("not a directory")
            self.assertEqual(check().returncode, 3)
            (work / "app").unlink()
            (work / "app-real").rename(work / "app")
            (work / "release-check").rmdir()
            self.assertEqual(check().returncode, 3)

    def test_given_release_finalize_when_published_then_a_drafts_files_are_uploaded_again(self):
        # A resumed release with finalize must not keep a draft's older file of the same name and size: the
        # upload set's map says so (replace), and publishRelease passes --replace-files to publish-release.sh.
        self.assertIn("files.replace = releaseConfig.finalize != null", self.body("releaseFiles"))
        body = self.body("publishRelease")
        self.assertRegex(body, r"if \(files\.replace\) \{\s*arguments << '--replace-files'")
        self.assertLess(body.index("'--replace-files'"), body.index("'publish-release.sh'"))
        script = (ROOT / "scripts" / "publish-release.sh").read_text(encoding="utf-8")
        self.assertIn('"$replace" == true && "${release_draft[$side]:-}" == true', script)

    def test_given_a_release_with_finalize_and_windows_when_actions_release_runs_then_it_points_at_release_resume(self):
        # Windows files attached afterwards would be outside what finalize's manifest covers: refused before
        # anything is asked of GitHub, naming release-resume.
        body = self.body("actionsRelease")
        refused = body.index("if (needsWindowsFiles(releaseConfig)) {")
        self.assertLess(body.index("releaseProblem(releaseConfig)"), refused)
        self.assertLess(refused, body.index("windowsFiles("))
        self.assertRegex(body[refused:], r"^if \(needsWindowsFiles\(releaseConfig\)\) \{\s*error \"\$\{app\}'s yggdrasil\.yml at "
                                         r"\$\{tag\} declares release\.finalize[^\n]*release-resume job \(REPOSITORY=\$\{app\}, TAG=\$\{tag\}\)")

    def test_given_a_failing_validation_when_read_then_publish_release_is_never_reached(self):
        # The drafts are made by publish-release.sh: a validation that fails before it is called leaves
        # nothing published (and no draft at all).
        lib = self.lib
        start, end = lib.functions["gatherReleaseFiles"]
        body = lib.code[start:end]
        self.assertRegex(body, r"if \(code != 0\) \{\s*error \"release\.validate failed")
        self.assertNotIn("publish-release", body)
        start, end = lib.functions["releasePullRequest"]
        body = lib.code[start:end]
        self.assertLess(body.index("deployTo("), body.index("mergeAndTag("))
        self.assertLess(body.index("mergeAndTag("), body.index("releaseFromTag("))
        self.assertLess(body.index("releaseFromTag("), body.index("deleteReleaseBranch("))
        start, end = lib.functions["releaseFromTag"]
        body = lib.code[start:end]
        self.assertLess(body.index("releaseFiles("), body.index("publishRelease("))
        # The merge's title is the one release_notes.py leaves out of the notes.
        self.assertIn('"release: v${version} (#${env.CHANGE_ID})"', lib.code[slice(*lib.functions["mergeAndTag"])])
        notes = (ROOT / "scripts" / "release_notes.py").read_text(encoding="utf-8")
        self.assertIn('JENKINS_RELEASE_MERGE = re.compile(r"^release: v?\\d")', notes)

    def test_given_a_failure_after_the_merge_when_read_then_it_says_to_finish_with_release_resume(self):
        # Steps 4-5 are one function (releaseFromTag) the tag builds and the release-resume job (Task 12)
        # call too; a failure there, after the merge, says the release is merged and tagged and how to
        # finish it, whatever failed (an error, or an interruption, which stays one).
        lib = self.lib
        self.assertIsNotNone(re.search(r"Map releaseFromTag\(Map ctx, Map entry, Map releaseConfig, String tag, String sha, "
                                       r"Map opts\)", lib.code))
        start, end = lib.functions["releasePullRequest"]
        body = lib.code[start:end]
        merged = body.index("mergeAndTag(")
        attempt = body.index("try {", merged)
        self.assertLess(attempt, body.index("releaseFromTag(", merged))
        handled = body[body.index("releaseFromTag(", merged):body.index("deleteReleaseBranch(")]
        self.assertRegex(handled, r"catch \(FlowInterruptedException interruption\) \{\s*echo resumeNote\(ctx, tag\)\s*"
                                  r"throw interruption")
        self.assertRegex(handled, r"catch \(Exception problem\) \{\s*error ")
        self.assertIn('error "${failureText(problem)}\\n${resumeNote(ctx, tag)}"', handled)
        start, end = lib.functions["resumeNote"]
        self.assertIn("the pull request is merged and tagged ${tag}; finish the release with the release-resume job "
                      "(REPOSITORY=${ctx.app}, TAG=${tag})", lib.code[start:end])

    def test_given_a_merge_with_a_github_mirror_when_read_then_the_tag_waits_for_the_mirror_to_push_the_merge(self):
        # Forgejo pushes the merge and the tag to the mirror in two pushes, one each; started together, the
        # second can fail on main (its old value moved under it) and take the tag down with it, and the
        # Windows workflow then never starts on the tag (chimera v0.1.3). So the tag waits for GitHub's main to
        # be at the merge commit -- a poll outside node(), one look at a time -- and is made either way.
        lib = self.lib
        self.assertRegex(lib.code, r"String mergeAndTag\(Map ctx, String sha, String version, String tag, boolean skipped\)")
        start, end = lib.functions["releasePullRequest"]
        self.assertIn("mergeAndTag(ctx, state.sha, version, tag, skipped)", lib.code[start:end])
        start, end = lib.functions["mergeAndTag"]
        body = lib.code[start:end]
        merged = body.index("'merge-pr'")
        waited = body.index("waitForMirroredMerge(ctx, commit)")
        self.assertLess(merged, waited)
        self.assertLess(waited, body.index("ensureTag(ctx, tag, commit)"))
        # Only with a mirror, and not after a skip (GitHub may not be answering at all).
        self.assertRegex(body, r"if \(ctx\.mirror != null && !skipped\) \{\s*waitForMirroredMerge\(ctx, commit\)")
        # The merge and the tag are each a short stay on the publish agent; the wait is between them.
        for label, node_start, node_end in lib.agent_blocks():
            self.assertNotIn("waitForMirroredMerge", lib.reachable(node_start, node_end), f"line {lib.line(node_start)}: {label}")
        start, end = lib.functions["waitForMirroredMerge"]
        body = lib.code[start:end]
        self.assertRegex(body, r"pollGithub\(ctx, MERGE_WAIT_SECONDS, \"[^\"\n]*\",\s*\['wait-ref', ctx\.repo, 'refs/heads/main', '0', "
                               r"commit\], \[0\], TAG_POLL_SECONDS\)")
        # Not there in time: the tag is made anyway (its own push may carry both), with a note.
        self.assertNotIn("error ", body)
        self.assertIn("echo ", body)
        self.assertRegex(lib.code, r"@Field static final int MERGE_WAIT_SECONDS = [1-9][0-9]*\n")

    def test_given_a_failure_between_the_merge_and_the_tag_when_read_then_it_says_how_to_finish(self):
        lib = self.lib
        start, end = lib.functions["mergeAndTag"]
        body = lib.code[start:end]
        merged = body.index("'merge-pr'")
        guarded = body.index("try {", merged)
        self.assertLess(guarded, body.index("ensureTag(ctx, tag, commit)"))
        self.assertRegex(body, r"catch \(FlowInterruptedException interruption\) \{\s*echo untaggedNote\(ctx, tag, commit\)\s*"
                               r"throw interruption")
        self.assertIn('error "${failureText(problem)}\\n${untaggedNote(ctx, tag, commit)}"', body)
        start, end = lib.functions["untaggedNote"]
        # On Forgejo only forge.jenkinsUser may create the v* tags: the note never says to tag by hand, it
        # names the release-resume run that tags the merge commit and finishes the release.
        note = lib.code[start:end]
        self.assertIn("the pull request is merged as ${merge}, but not tagged ${tag}; finish the release with the "
                      "release-resume job (REPOSITORY=${ctx.app}, TAG=${tag}, COMMIT=${merge}), which tags the merge "
                      "commit first", note)
        self.assertNotIn("tag ${tag} on the merge commit", note)
        # A failure without a message (a NullPointerException) still says what it was.
        start, end = lib.functions["failureText"]
        self.assertIn("problem.message ?: problem.toString()", lib.code[start:end])
        start, end = lib.functions["releasePullRequest"]
        self.assertNotIn("problem.message", lib.code[start:end])

    def test_given_a_skip_with_release_copies_when_read_then_github_gets_none_and_it_is_pending(self):
        # After a skip GitHub may be down: the release is published on the git server only (no
        # --mirror-releases), and the description and the log say the GitHub copy is pending.
        lib = self.lib
        start, end = lib.functions["releaseFromTag"]
        body = lib.code[start:end]
        self.assertIn("boolean githubPending = mirrorsReleases(ctx) && skipped", body)
        self.assertIn("publishRelease(ctx, entry, tagVersion(tag), tag, sha, files, mirrorsReleases(ctx) && !skipped)", body)
        self.assertRegex(body, r"if \(githubPending\) \{\s*echo \"GitHub copy pending: ")
        start, end = lib.functions["publishRelease"]
        body = lib.code[start:end]
        self.assertNotIn("mirrorsReleases(", body)
        self.assertRegex(body, r"if \(mirrorReleases\) \{\s*arguments << '--mirror-releases'")
        start, end = lib.functions["releasePullRequest"]
        body = lib.code[start:end]
        self.assertIn("' (deployed without GitHub Actions checks; GitHub copy pending)'", body)
        # The Windows files missing with the GitHub copy pending: release-resume, not actions-release.
        self.assertRegex(body, r"String finish = published\.githubPending\s*\? \"The release-resume job "
                               r"\(REPOSITORY=\$\{ctx\.app\}, TAG=\$\{tag\}\) makes the GitHub copy and adds them\.\"")

    def test_given_a_skip_when_read_then_it_is_recorded_and_missing_files_make_the_build_unstable(self):
        lib = self.lib
        start, end = lib.functions["releasePullRequest"]
        body = lib.code[start:end]
        self.assertIn("String note = skipped ? \" (${SKIPPED})\" : ''", body)
        self.assertIn("deployTo(app, environment, version, state.sha, false, ctx.repo, inputs, null, note)", body)
        self.assertIn(": ' (deployed without GitHub Actions checks)'", body)
        self.assertIn("currentBuild.description = description", body)
        self.assertRegex(body, r"if \(published\.missing\) \{(\s*//[^\n]*)*\s*String finish = [^\n]*\n[^\n]*\n[^\n]*\n\s*unstable ")
        start, end = lib.functions["releaseFiles"]
        self.assertIn("skipped ? [stashes: null", lib.code[start:end])
        start, end = lib.functions["publishRelease"]
        self.assertIn("arguments += ['--missing', files.missing.join(',')]", lib.code[start:end])
        start, end = lib.functions["deleteReleaseBranch"]
        body = lib.code[start:end]
        self.assertRegex(body, r"if \(code == 3\) \{\s*echo ")
        self.assertEqual(field_literal(lib, "KEPT_BRANCH"),
                         ("'", "kept: release branches are protected on Forgejo; the owner deletes them"))

    def test_given_the_actions_release_job_when_read_then_it_checks_its_parameters_before_anything(self):
        lib = self.lib
        start, end = lib.functions["actionsRelease"]
        body = lib.code[start:end]
        context = body.index("catalogContext(app)")
        self.assertLess(context, body.index("isVersionTag(ctx.tags, tag)"))
        self.assertLess(body.index("isVersionTag(ctx.tags, tag)"), body.index("readReleaseTag(ctx, tag)"))
        # The tag read (it exists, it is on main) like every other release from a tag.
        self.assertLess(body.index("readReleaseTag(ctx, tag)"), body.index("windowsFiles("))
        self.assertIn("declares no release.windows", body)
        self.assertLess(body.index("windowsFiles("), body.index("['attach', ctx.repo, tag"))
        self.assertIn('lock(resource: "release-${app}")', body)
        entry = (ROOT / "jenkins" / "library" / "vars" / "yggdrasilActionsRelease.groovy").read_text(encoding="utf-8")
        self.assertIn("yggdrasilPipeline.actionsRelease()", entry)

    def test_given_actions_release_while_the_github_copy_is_pending_when_read_then_it_points_at_release_resume(self):
        # publish-release.sh attach exits 5 when GitHub has no release of the tag (after a skip): the files
        # are on the git server's release only, and the owner is told how the GitHub copy is made.
        start, end = self.lib.functions["actionsRelease"]
        body = self.lib.code[start:end]
        self.assertRegex(body, r"toolStatus\('publish-release\.sh', arguments, ")
        self.assertIn("code != 0 && code != 5", body)
        self.assertIn("pending: code == 5", body)
        self.assertRegex(body, r"if \(attached\.pending\) \{\s*currentBuild\.description = [^\n]*\n\s*"
                               r"unstable \"GitHub has no release of \$\{tag\} yet")
        self.assertIn("The release-resume job (REPOSITORY=${app}, TAG=${tag}) makes the GitHub copy, with them.", body)


class TagReleaseLibraryTests(unittest.TestCase):
    """Owner-tagged releases (a tag build), NuGet packages and the release-resume job: the tag checked to be
    on main before anything, one copy of the release logic, and the NuGet key bound only around the push."""

    def setUp(self):
        self.lib = library()

    def body(self, name):
        start, end = self.lib.functions[name]
        return self.lib.code[start:end]

    def test_given_package_at_version_tags_when_checked_then_they_are_tags_but_never_start_with_an_at(self):
        # A library that versions each package apart (dotnet-data) tags <package>@<version>; the TAG pattern
        # every release path checks (tag builds, release-resume, actions-release, tag-check) must take it.
        match = re.search(r"static final String TAG = '([^']+)'", self.lib.code)
        tag = re.compile(match[1])
        for good in ("v1.4.0", "1.4.0", "ArturRios.Data.Sqlite@3.1.0"):
            self.assertIsNotNone(tag.fullmatch(good), good)
        for bad in ("@3.1.0", "@", "-v1", "a b", "x/y", "a@{1}"):
            self.assertIsNone(tag.fullmatch(bad), bad)

    def test_given_a_release_tag_when_its_version_is_read_then_an_at_tag_gives_what_follows_its_last_at(self):
        # RELEASE_VERSION is what a package must carry (pack.sh compares it): 3.1.0 for
        # ArturRios.Data.Sqlite@3.1.0, 1.4.0 for v1.4.0 and 1.4.0. One helper for every place that sets it.
        body = self.body("tagVersion")
        self.assertIn("int at = tag.lastIndexOf('@')", body)
        self.assertIn("return at >= 0 ? tag.substring(at + 1) : tag.replaceFirst('^v', '')", body)
        self.assertEqual(self.lib.code.count("replaceFirst('^v', '')"), 1, "only tagVersion strips the v")
        # The release build, the validation, the finalize step and the NuGet packing.
        self.assertEqual(self.lib.code.count('"YGG_VERSION=${tagVersion(tag)}"'), 4)

    def test_given_an_at_tag_with_no_version_when_checked_then_it_is_not_a_version_tag(self):
        # ArturRios.Data.Sqlite@ matches a pattern like *@*, and v matches v*, but neither names a version: an
        # empty RELEASE_VERSION must never reach a release build or a pack. Every release path from a tag (a tag
        # build, release-resume, actions-release) asks isVersionTag, and nothing else decides.
        body = self.body("isVersionTag")
        self.assertIn("return tag ==~ TAG && globMatches(tags, tag) && !tagVersion(tag).isEmpty()", body)
        for name in ("tagBuild", "releaseResume", "actionsRelease"):
            self.assertIn("if (!isVersionTag(ctx.tags, tag))", self.body(name), name)
        self.assertNotIn("|| !globMatches(ctx.tags, tag)", self.lib.code)

    def test_given_an_at_tag_when_the_notes_look_for_the_previous_tag_then_only_its_package_is_matched(self):
        # git describe --match takes the previous release of the same package, so a package's notes never
        # start from another package's tag; any other tag keeps the entry's pattern.
        body = self.body("previousTagPattern")
        self.assertIn("return at >= 0 ? tag.substring(0, at) + '@*' : tags", body)
        publish = self.body("publishRelease")
        self.assertIn('"YGG_TAGS=${previousTagPattern(tag, (entry?.tags ?: ctx.tags) as String)}"', publish)
        self.assertIn('--match "$YGG_TAGS" --exclude "$YGG_TAG"', publish)

    def test_given_a_tag_build_when_read_then_only_an_owner_tag_matching_its_pattern_releases(self):
        call = self.body("call")
        self.assertRegex(call, r"if \(env\.TAG_NAME\) \{\s*tagBuild\(ctx\)\s*return")
        body = self.body("tagBuild")
        owner = body.index("ctx.release != 'owner-tag'")
        pattern = body.index("isVersionTag(ctx.tags, tag)")
        lock = body.index('lock(resource: "release-${ctx.app}")')
        self.assertLess(owner, lock)
        self.assertLess(pattern, lock)
        self.assertLess(lock, body.index("readReleaseTag(ctx, tag)"))
        self.assertLess(body.index("readReleaseTag(ctx, tag)"), body.index("releaseTag(ctx, tag, described)"))
        self.assertIn("Nothing to do for the tag", body)
        # catalogContext says which path an entry is on.
        self.assertIn("release: application != null", self.body("catalogContext"))

    def test_given_a_tag_when_read_then_its_commit_must_be_on_main_before_anything_else(self):
        lib = self.lib
        body = self.body("readReleaseTag")
        # On the release agent, with the read token only.
        (label, start, end), = [b for b in lib.node_blocks() if lib.function_at(b[1]) == "readReleaseTag"]
        self.assertEqual(label, "'release'")
        self.assertIn("withForgeToken('read')", body)
        self.assertLess(body.index("'tag-sha'"), body.index("checkoutTag(ctx, tag, sha)"))
        main = body.index('merge-base --is-ancestor "$YGG_SHA" refs/remotes/origin/main')
        self.assertLess(body.index("checkoutTag(ctx, tag, sha)"), main)
        self.assertIn("the tag is not on main", body)
        self.assertLess(main, body.index("the tag is not on main"))
        self.assertLess(body.index("the tag is not on main"), body.index("describeCheckout(ctx)"))
        # Nothing of the repository runs while it is read: no run-check.sh, no release step, no key.
        for forbidden in ("packPackages", "pushPackages", "buildReleaseFiles", "withNugetKey", "withCheckCredentials"):
            self.assertNotIn(forbidden, lib.reachable(start, end))
        # And every path that releases from a tag reads it first.
        for name in ("tagBuild", "releaseResume", "actionsRelease"):
            self.assertIn("readReleaseTag", lib.calls[name], name)

    def test_given_the_release_logic_when_read_then_there_is_one_copy_of_it(self):
        lib = self.lib
        # releaseFromTag is called by the release pull request and by releaseTag, which the tag build and
        # release-resume share; publishRelease and the files only from releaseFromTag.
        callers = {name for name, calls in lib.calls.items() if "releaseFromTag" in calls and name != "releaseFromTag"}
        self.assertEqual(callers, {"releasePullRequest", "releaseTag"})
        callers = {name for name, calls in lib.calls.items() if "releaseTag" in calls and name != "releaseTag"}
        self.assertEqual(callers, {"tagBuild", "releaseResume"})
        for step in ("publishRelease", "releaseFiles", "publishPackages"):
            callers = {name for name, calls in lib.calls.items() if step in calls and name != step}
            self.assertEqual(callers, {"releaseFromTag"}, step)
        body = self.body("releaseFromTag")
        self.assertLess(body.index("publishPackages("), body.index("publishRelease("))
        # The release pull request passes no packages: applications have none.
        self.assertNotIn("nuget", self.body("releasePullRequest"))
        # A library declaring only publish.nuget is published, not released; anything else releases.
        self.assertIn("boolean releasing = releaseConfig != null || nuget == null", self.body("releaseTag"))
        self.assertIn("ctx.release == 'owner-tag'", self.body("releaseTag"))

    def test_given_release_files_and_packages_when_read_then_the_files_are_validated_before_any_push(self):
        # A NuGet push cannot be taken back: an entry declaring both release and publish.nuget builds and
        # validates its release files first (a failed validation is an error in gatherReleaseFiles, so
        # nothing after it runs), then packs and pushes, then publishes the release.
        body = self.body("releaseFromTag")
        files = body.index("releaseFiles(")
        packages = body.index("publishPackages(")
        self.assertLess(files, packages)
        self.assertLess(packages, body.index("publishRelease("))
        # Nothing in between can swallow a failure of the files.
        self.assertNotRegex(body[:packages], r"\btry\b|\bcatch\b")
        self.assertRegex(self.body("gatherReleaseFiles"), r"if \(code != 0\) \{\s*error \"release\.validate failed")
        self.assertIn("releasing && releaseConfig != null ? releaseFiles(", body)

    def test_given_packages_when_read_then_they_are_packed_without_any_credential_and_stashed_past_the_link_guard(self):
        lib = self.lib
        (label, start, end), = [b for b in lib.node_blocks() if lib.function_at(b[1]) == "packPackages"]
        self.assertEqual(label, "'release'")
        reached = lib.reachable(start, end)
        # The checkout's read token (withForgeToken) is the only binding there.
        for forbidden in ("withNugetKey", "withCheckCredentials", "onPublishAgent", "github"):
            self.assertNotIn(forbidden, lib.words_reached(start, end), forbidden)
        self.assertEqual({lib.function_at(m.start()) for m in re.finditer(r"\bwithCredentials\b", lib.masked)}
                         & {name for name in reached if name in lib.functions}, {"withForgeToken"})
        self.assertLessEqual(set(re.findall(r"withForgeToken\(\s*'(\w+)'", lib.code_reached(start, end, ("withForgeToken",)))),
                             {"read"})
        body = self.body("packPackages")
        self.assertIn("run-check.sh nuget-pack", body)
        self.assertLess(body.index("run-check.sh nuget-pack"), body.index("refuseLinks(false, 'the packages')"))
        self.assertLess(body.index("refuseLinks(false, 'the packages')"), body.index("stashGlob('nuget-packages'"))
        self.assertIn("nugetProblem", lib.calls["releaseTag"])

    def test_given_the_nuget_key_when_read_then_it_is_bound_only_around_nuget_push_on_the_release_agent(self):
        lib = self.lib
        self.assertEqual(field_literal(lib, "NUGET_CREDENTIAL"), ("'", "nuget-api-key"))
        # Called without parentheses (a closure only): every use of the word, but its definition, is there.
        uses = {lib.function_at(m.start()) for m in re.finditer(r"\bwithNugetKey\b", lib.masked)
                if not re.search(r"def\s+$", lib.masked[max(0, m.start() - 10):m.start()])}
        self.assertEqual(uses, {"pushPackages"})
        (label, start, end), = [b for b in lib.node_blocks() if lib.function_at(b[1]) == "pushPackages"]
        self.assertEqual(label, "'release'")
        # No repository code where the key is: no checkout of the repository, no run-check.sh, no build.
        reached = lib.reachable(start, end)
        for forbidden in ("checkoutCommit", "checkoutTag", "describeCheckout", "withCheckCredentials", "onPublishAgent"):
            self.assertNotIn(forbidden, reached, forbidden)
        code = lib.code[start:end]
        self.assertNotIn("run-check.sh", code)
        self.assertEqual(code.count("withNugetKey"), 1)
        # The packages from the stash only, no link among them, then nuget-push.sh inside the binding.
        self.assertLess(code.index("deleteDir()"), code.index("unstash 'nuget-packages'"))
        self.assertLess(code.index("unstash 'nuget-packages'"), code.index("refuseLinks(true, 'the packages')"))
        key = code.index("withNugetKey")
        self.assertLess(code.index("refuseLinks(true, 'the packages')"), key)
        self.assertIn("bash yggdrasil/scripts/nuget-push.sh", code[key:])
        self.assertIn('"$WORKSPACE/packages/**/*.nupkg"', code[key:])
        self.assertRegex(self.body("withNugetKey"), r"string\(credentialsId: NUGET_CREDENTIAL, variable: 'NUGET_API_KEY'\)")
        # A check (or a release build) never gets it, whatever the catalog says.
        self.assertIn("id == NUGET_CREDENTIAL", self.body("withCheckCredentials"))

    def test_given_the_release_resume_job_when_read_then_it_checks_its_parameters_then_releases_the_tag(self):
        body = self.body("releaseResume")
        context = body.index("catalogContext(app)")
        self.assertLess(context, body.index("ctx.release in ['deploy', 'owner-tag']"))
        self.assertLess(body.index("ctx.release in ['deploy', 'owner-tag']"), body.index("isVersionTag(ctx.tags, tag)"))
        lock = body.index('lock(resource: "release-${app}")')
        self.assertLess(body.index("isVersionTag(ctx.tags, tag)"), lock)
        self.assertLess(lock, body.index("readReleaseTag(ctx, tag)"))
        self.assertLess(body.index("readReleaseTag(ctx, tag)"), body.index("releaseTag(ctx, tag, described)"))
        self.assertNotIn("node(", body)
        # COMMIT (optional): checked before the lock, only for an application (Jenkins makes its tags);
        # under the lock the merge is tagged before the tag is read.
        commit = body.index("(params.COMMIT ?: '').toString().trim()")
        self.assertLess(commit, lock)
        self.assertRegex(body, r"if \(commit && !\(commit ==~ COMMIT\)\) \{\s*error ")
        self.assertRegex(body, r"if \(commit && ctx\.release != 'deploy'\) \{\s*error ")
        self.assertLess(lock, body.index("tagReleaseMerge(ctx, tag, commit)"))
        self.assertLess(body.index("tagReleaseMerge(ctx, tag, commit)"), body.index("readReleaseTag(ctx, tag)"))
        entry = (ROOT / "jenkins" / "library" / "vars" / "yggdrasilReleaseResume.groovy").read_text(encoding="utf-8")
        self.assertRegex(entry, r"def call\(\) \{\s*yggdrasilPipeline\.releaseResume\(\)\s*\}")

    def test_given_a_commit_to_tag_when_read_then_only_a_release_merge_on_main_is_tagged_and_on_the_publish_agent(self):
        lib = self.lib
        body = self.body("tagReleaseMerge")
        # Read on the release agent with the read credential (nothing of the repository runs there).
        reading = body.index("node('release')")
        self.assertLess(reading, body.index("checkoutCommit(ctx, commit)"))
        self.assertIn("toolStatus('forge.sh', ['tag-sha', ctx.repo, tag]", body)
        # On main's first-parent line (main's own merges, not a commit merged into it from a branch), a
        # merge commit (two parents), titled as mergeAndTag titles the release's merge.
        for wanted in ('git -C app rev-list --first-parent refs/remotes/origin/main | grep -qx "$YGG_SHA"',
                       'git -C app rev-list --parents -n 1 "$YGG_SHA"', 'git -C app log -1 --format=%s "$YGG_SHA"',
                       "java.util.regex.Pattern.quote(tag)"):
            self.assertIn(wanted, body)
        # Being an ancestor of main is not enough: a branch can carry a hand-made merge with that title.
        self.assertNotIn("merge-base --is-ancestor", body)
        self.assertIn(r"'release: ' + java.util.regex.Pattern.quote(tag) + ' \\(#[0-9]+\\)'", body)
        # The checks come before the tag, which is made by ensureTag on the publish agent, with the write
        # token (onPublishAgent's write), and nowhere else.
        tagging = body.index("onPublishAgent(ctx, true, false)")
        for check in ("rev-list --first-parent", "rev-list --parents", "log -1 --format=%s"):
            self.assertLess(body.index(check), tagging)
        self.assertLess(tagging, body.index("ensureTag(ctx, tag, commit)"))
        self.assertNotIn("create-tag", body)
        calls = {lib.function_at(m.start()) for m in re.finditer(r"\btagReleaseMerge\(", lib.masked)} - {None}
        self.assertEqual(calls, {"releaseResume"})


class TagCheckLibraryTests(unittest.TestCase):
    """The tag-check job: it reads, on the ci agent with the read credential, and never writes, runs a
    repository's code or reaches GitHub; a moved or deleted release tag fails the build by name."""

    def setUp(self):
        self.lib = library()

    def body(self, name):
        start, end = self.lib.functions[name]
        return self.lib.code[start:end]

    def blocks(self):
        """Every node block tagCheck reaches (its own and those of the functions it calls)."""
        lib = self.lib
        start, end = lib.functions["tagCheck"]
        reached = {name for name in lib.reachable(start, end) if name in lib.functions} | {"tagCheck"}
        return [(label, s, e) for label, s, e in lib.node_blocks() if lib.function_at(s) in reached]

    def test_given_tag_check_when_read_then_it_runs_on_the_ci_agent_only(self):
        lib = self.lib
        blocks = self.blocks()
        self.assertEqual([label for label, _, _ in blocks], ["'ci'"])
        start, end = lib.functions["tagCheck"]
        reached = lib.reachable(start, end)
        # No other agent: not the publish agent (write, the GitHub App), not the release agent.
        self.assertNotIn("onPublishAgent", reached)
        self.assertEqual(lib.calls["tagCheck"] & {"lock", "input", "sleep"}, set())
        (_, node_start, node_end), = blocks
        self.assertIn("checkReleaseTags", lib.reachable(node_start, node_end))

    def test_given_tag_check_when_read_then_it_binds_the_read_credential_only_and_writes_nothing(self):
        lib = self.lib
        start, end = lib.functions["tagCheck"]
        code = lib.code_reached(start, end, leaving_out=("forgeCredential", "withForgeToken"))
        self.assertEqual(set(re.findall(r"withForgeToken\(\s*'(\w+)'", code)), {"read"})
        self.assertNotRegex(code, r"forgeCredential\(\s*'(?:write|github)'")
        # Its only request of its own is the failure notice (telegram, the notices' bot, no forge credential).
        reached = lib.reachable(start, end, leaving_out=("telegram",))
        for forbidden in ("reportStatus", "httpRequest", "github", "githubLook", "withCheckCredentials", "withNugetKey",
                          "ensureTag", "mergeAndTag", "publishRelease"):
            self.assertNotIn(forbidden, reached, forbidden)
        # forge.sh's reading commands only: the releases and each tag's commit.
        tools = set(re.findall(r"toolStatus\('forge\.sh', \['([a-z-]+)'", code))
        self.assertEqual(tools, {"release-tags", "tag-sha"})
        for literal in ("'create-tag'", "'merge-pr'", "'delete-branch'", "'publish-release.sh'", "'github.sh'"):
            self.assertNotIn(literal, code)

    def test_given_tag_check_when_read_then_no_repository_is_checked_out_or_run(self):
        lib = self.lib
        start, end = lib.functions["tagCheck"]
        reached = lib.reachable(start, end)
        # This repository's tools at the library's version (forge.sh), nothing of the repositories it checks.
        self.assertIn("checkoutTools", reached)
        for forbidden in ("checkoutCommit", "checkoutTag", "checkoutBuild", "describeCheckout", "runCheck",
                          "runChecks", "buildReleaseFiles", "packPackages"):
            self.assertNotIn(forbidden, reached, forbidden)
        self.assertNotIn("run-check.sh", lib.code_reached(start, end))

    def test_given_tag_check_when_read_then_every_value_from_the_server_reaches_forge_sh_as_an_argument(self):
        # Tag names and targets are the server's answer: as toolStatus arguments (environment variables),
        # never in a script, and through printable() in the log when they are not what the pipeline makes.
        body = self.body("checkReleaseTags")
        self.assertIn("toolStatus('forge.sh', ['release-tags', repo]", body)
        self.assertIn("toolStatus('forge.sh', ['tag-sha', repo, tag]", body)
        start, end = self.lib.functions["checkReleaseTags"]
        self.assertNotRegex(self.lib.masked[start:end], r"\bsh\b")
        # A tag name the pipeline would not make is skipped before it is used, a target that is not a
        # commit is printed through printable(), and so is an answer of tag-sha that is not a commit.
        self.assertLess(body.index("if (release.tag ==~ TAG)"), body.index("['tag-sha', repo, tag]"))
        self.assertIn("printable(release.tag)", body)
        self.assertIn("printable(target)", body)
        self.assertIn("printable(sha)", body)
        self.assertIn("target ==~ COMMIT ? target : null", body)
        self.assertIn("sha ==~ COMMIT", body)

    def test_given_moved_deleted_or_unknown_tags_when_read_then_the_first_two_fail_the_build_by_name(self):
        body = self.body("checkReleaseTags")
        # exit 4: no such tag; a known target that differs: moved; an unknown one is only logged.
        self.assertRegex(body, r"if \(found == 4\) \{\s*problems << \"DELETED: \$\{repo\} \$\{tag\} \(released from \$\{from\}\)")
        self.assertRegex(body, r"\} else if \(sha != known\) \{\s*problems << \"MOVED: \$\{repo\} \$\{tag\} "
                               r"\(tag on \$\{sha\}, released from \$\{known\}\)\$\{unlisted\}\"")
        self.assertIn("unknown target", body)
        self.assertRegex(body, r"if \(known == null\) \{\s*echo ")
        main = self.body("tagCheck")
        self.assertIn("release ${problems.size() == 1 ? 'tag' : 'tags'} moved or deleted", main)
        self.assertIn("release ${checked == 1 ? 'tag' : 'tags'} checked", main)
        # A problem fails the build (error, after a line per problem); none is a success with the count.
        self.assertRegex(main, r"for \(Object line : problems \+ unreadable\) \{\s*echo line\.toString\(\)\s*\}\s*error ")
        self.assertRegex(main, r"if \(!problems && !unreadable\) \{\s*currentBuild\.description = ")

    def test_given_a_deleted_tags_release_turned_draft_when_read_then_the_record_of_the_last_run_still_checks_it(self):
        # Forgejo and GitHub make a deleted tag's release a draft, which the read credential does not see:
        # what the previous run knew of is read back (on the controller, before any node) and checked too.
        lib = self.lib
        self.assertEqual(field_literal(lib, "TAG_RECORD"), ("'", "release-tags.tsv"))
        main = self.body("tagCheck")
        node = main.index("node('ci')")
        self.assertLess(main.index("tagRecordLines(previousTagRecord(currentBuild.rawBuild))"), node)
        self.assertLess(node, main.index("report = checkReleaseTags(entries, previous)"))
        # Archived from the ci workspace before it is cleaned, problems found or not: tagCheck fails the build
        # only after the node. A step that throws there archives nothing, and the next run falls back on the
        # record of the run before.
        written = main.index("writeFile file: TAG_RECORD, text: tagRecordText(report.record as List)")
        self.assertLess(main.index("report = checkReleaseTags(entries, previous)"), written)
        self.assertLess(written, main.index("archiveArtifacts artifacts: TAG_RECORD"))
        self.assertLess(main.index("archiveArtifacts artifacts: TAG_RECORD"), main.index("cleanWs()"))
        body = self.body("checkReleaseTags")
        self.assertIn("List checking = published + unpublished(remembered, published)", body)
        self.assertIn("record << [repo: repo, tag: tag, target: target]", body)
        # A repository that could not be read keeps what was known of it.
        self.assertRegex(body, r"unreadable << [^\n]+\n\s*record\.addAll\(remembered\)\s*continue")
        self.assertIn("build.artifactManager.root().child(TAG_RECORD)", self.body("previousTagRecord"))
        self.assertIn("columns[1] ==~ TAG", self.body("tagRecordLines"))

    def test_given_forget_when_read_then_it_is_checked_first_and_only_drops_record_entries(self):
        # FORGET clears a release deleted on purpose: each line "<repository> <tag>", checked against the
        # repositories tag-check visits and TAG before anything runs (an invalid line fails the build), then
        # those entries leave the record this build starts from. It never reaches a shell.
        main = self.body("tagCheck")
        parsed = main.index("forgetLines((params.FORGET ?: '').toString(), entries)")
        self.assertLess(main.index("List entries = releasingRepositories(catalog)"), parsed)
        self.assertRegex(main, r"if \(forget\.problem\) \{\s*error ")
        self.assertLess(parsed, main.index("previousTagRecord(currentBuild.rawBuild)"))
        self.assertLess(main.index("forgotten(previous, forget.lines as List)"), main.index("stage('Check the release tags')"))
        self.assertLess(main.index("stage('Check the release tags')"), main.index("checkReleaseTags(entries, previous)"))
        self.assertIn("Forgotten: ", main)
        self.assertIn("is not in the record: nothing to forget", main)
        lines = self.body("forgetLines")
        self.assertIn("columns[1] ==~ TAG", lines)
        self.assertIn("repos.contains(columns[0])", lines)
        self.assertIn("printable(line)", lines)
        start, end = self.lib.functions["tagCheck"]
        for name in ("forgetLines", "forgotten"):
            self.assertIn(name, self.lib.reachable(start, end))
        # Not in any shell script: the only uses of params.FORGET are here.
        uses = {self.lib.function_at(m.start()) for m in re.finditer(r"params\.FORGET", self.lib.code)}
        self.assertEqual(uses, {"tagCheck"})

    def test_given_the_catalog_when_read_then_tag_check_visits_every_entry_that_releases_once(self):
        body = self.body("releasingRepositories")
        self.assertIn("it.kind != 'platform'", body)
        self.assertIn("resolve(catalog, app.id as String).any { it.trigger == 'release' }", body)
        self.assertIn("(app.repository ?: app.id)", body)
        self.assertIn("(entry.release ?: 'none') == 'owner-tag'", body)
        self.assertIn("unique()", body)

    def test_given_the_entry_point_when_read_then_it_calls_tag_check(self):
        entry = (ROOT / "jenkins" / "library" / "vars" / "yggdrasilTagCheck.groovy").read_text(encoding="utf-8")
        self.assertRegex(entry, r"def call\(\) \{\s*yggdrasilPipeline\.tagCheck\(\)\s*\}")


if __name__ == "__main__":
    unittest.main()
