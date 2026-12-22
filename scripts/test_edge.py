"""Tests for the edge configuration: Traefik's file middlewares and the routers the stacks' labels add.

    python3 -m unittest discover -s scripts
"""

import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
STACKS = ROOT / "stacks"
MIDDLEWARES = ROOT / "platform" / "traefik" / "dynamic" / "middlewares.yml"
ARTUR_RIOS_COM = ROOT / "platform" / "traefik" / "dynamic" / "artur-rios-com.yml"
TECHCRAFTSMEN_COM_BR = ROOT / "platform" / "traefik" / "dynamic" / "techcraftsmen-com-br.yml"
TECHCRAFTSMEN_DEV = ROOT / "platform" / "traefik" / "dynamic" / "techcraftsmen-dev.yml"
HEIMDALL_API_DOCS = ROOT / "platform" / "traefik" / "dynamic" / "heimdall-api-docs.yml"
PLATFORM = ROOT / "platform" / "compose.yml"
EXAMPLES = ROOT / "docs" / "examples" / "docker-desktop-and-vps" / "env"
UI_STACKS = ("heimdall-ui.proxy.yml", "fortuna-ui.proxy.yml", "moneta-ui.proxy.yml", "mosaic-ui.proxy.yml")
API_STACKS = ("heimdall-api.proxy.yml", "fortuna-api.proxy.yml", "moneta-api.proxy.yml", "mosaic-api.proxy.yml")
INTERNAL_STACK = "hermes-api.proxy.yml"  # no public route, so no routers and no labels
# The sites whose contact form posts to /api/contact: their stacks hand them their variables and limit that route.
CONTACT_SITES = ("personal-page", "tech-craftsmen-company-page")

AUTH = "traefik.http.routers.heimdall-api-${YGG_ENVIRONMENT}-auth"
AUTH_LIMIT = "traefik.http.middlewares.heimdall-api-${YGG_ENVIRONMENT}-auth-limit"
PUBLIC_HOST = "${PUBLIC_HOST:?set PUBLIC_HOST in the env file}"
UI_HOST = "${UI_HOST:?set UI_HOST in the env file}"
# Every method but the safe ones: Traefik's Method matcher is case-sensitive, while ASP.NET routes a
# lowercase `post` to [HttpPost], so Method(`POST`) would let `post` skip the limit.
SAFE_METHODS_EXCLUDED = " && !Method(`GET`) && !Method(`HEAD`) && !Method(`OPTIONS`)"
AUTH_RULE = (f"(Host(`{PUBLIC_HOST}`) || Host(`{UI_HOST}`))"
             f" && PathRegexp(`(?i)^/api/auth/`){SAFE_METHODS_EXCLUDED}")
HOSTS = {"PUBLIC_HOST": "heimdall-api.example.com", "UI_HOST": "heimdall.example.com"}


class ComposeLoader(yaml.SafeLoader):
    """Compose's merge tags (!reset, !override) read as their plain values."""


for _tag in ("!reset", "!override"):
    ComposeLoader.add_constructor(_tag, lambda loader, node: (
        loader.construct_sequence(node) if isinstance(node, yaml.SequenceNode)
        else loader.construct_mapping(node) if isinstance(node, yaml.MappingNode)
        else loader.construct_scalar(node)))


def labels(stack):
    """The label list of the overlay's routed service, the only one with labels (an API's database has none)."""
    services = yaml.load((STACKS / stack).read_text(), Loader=ComposeLoader)["services"]
    labelled = [service for service in services.values() if "labels" in service]
    assert len(labelled) == 1, f"{stack} has {len(labelled)} labelled services"
    return labelled[0]["labels"]


def rule(stack, router):
    prefix = f"traefik.http.routers.{router}.rule="
    values = [label[len(prefix):] for label in labels(stack) if label.startswith(prefix)]
    assert len(values) == 1, f"{stack}: {len(values)} rule labels for {router}"
    return values[0]


PLACEHOLDER = re.compile(r"[$][{][A-Z_]+[^}]*[}]")


def substituted(value, hosts=None):
    """The rule as Traefik sees it: each ${NAME} or ${NAME:?message} replaced by its host."""
    hosts = HOSTS if hosts is None else hosts
    value = PLACEHOLDER.sub(lambda match: hosts[re.match(r"[$][{]([A-Z_]+)", match[0])[1]], value)
    assert "${" not in value, value
    return value


def placeholders(value):
    return set(PLACEHOLDER.findall(value))


def middlewares():
    return yaml.safe_load(MIDDLEWARES.read_text())["http"]["middlewares"]


def redirected(http, chain, url):
    """Where a chain of redirectRegex middlewares sends `url`: the first whose regex matches answers, as in
    Traefik, where a middleware whose regex does not match passes the request on. None when none matches."""
    for name in chain:
        redirect = http["middlewares"][name]["redirectRegex"]
        assert redirect["permanent"], name
        if re.search(redirect["regex"], url):
            return re.sub(redirect["regex"], re.sub(r"[$][{](\d+)[}]", r"\\\1", redirect["replacement"]), url)
    return None


class EdgeTests(unittest.TestCase):
    def test_given_the_ui_and_shared_header_middlewares_when_compared_then_the_ui_headers_match_the_shared_ones_without_referrer_policy(self):
        shared = middlewares()["secure-headers"]["headers"]
        ui = middlewares()["secure-headers-ui"]["headers"]
        self.assertNotIn("referrerPolicy", ui)
        self.assertEqual(ui, {k: v for k, v in shared.items() if k != "referrerPolicy"})
        self.assertEqual(shared["referrerPolicy"], "strict-origin-when-cross-origin")

    def test_given_a_ui_stack_when_its_routers_are_read_then_they_use_the_ui_headers(self):
        for stack in UI_STACKS:
            with self.subTest(stack=stack):
                chains = [label for label in labels(stack) if ".middlewares=" in label]
                self.assertTrue(chains)
                for label in chains:
                    self.assertTrue(label.endswith(".middlewares=secure-headers-ui@file"), label)

    def test_given_a_site_with_a_contact_form_when_its_stack_is_read_then_the_whole_env_file_reaches_it(self):
        for site in CONTACT_SITES:
            with self.subTest(site=site):
                web = yaml.load((STACKS / f"{site}.yml").read_text(), Loader=ComposeLoader)["services"]["web"]
                self.assertEqual(web["env_file"], "${APP_ENV_FILE:?APP_ENV_FILE is set by scripts/deploy.sh}")

    def test_given_the_contact_route_when_its_labels_are_read_then_it_is_limited_per_source(self):
        for site in CONTACT_SITES:
            with self.subTest(site=site):
                limit = f"traefik.http.middlewares.{site}-${{YGG_ENVIRONMENT}}-contact-limit.ratelimit"
                found = dict(label.split("=", 1) for label in labels(f"{site}.proxy.yml"))
                self.assertEqual(found[f"{limit}.average"], "1")
                self.assertEqual(found[f"{limit}.period"], "10m")
                self.assertEqual(found[f"{limit}.burst"], "3")
                self.assertEqual(found[f"{limit}.sourcecriterion.ipstrategy.depth"], "1")
                self.assertEqual(found[f"{limit}.sourcecriterion.ipstrategy.ipv6subnet"], "56")

    def test_given_the_contact_route_when_its_labels_are_read_then_every_unsafe_method_goes_through_the_limit(self):
        for site in CONTACT_SITES:
            with self.subTest(site=site):
                contact = f"{site}-${{YGG_ENVIRONMENT}}-contact"
                self.assertEqual(rule(f"{site}.proxy.yml", contact),
                                 "Host(`${YGG_PUBLIC_HOST:?YGG_PUBLIC_HOST is set by scripts/deploy.sh}`)"
                                 " && PathRegexp(`(?i)^/api/contact/?$`)" + SAFE_METHODS_EXCLUDED)
                found = dict(label.split("=", 1) for label in labels(f"{site}.proxy.yml"))
                self.assertEqual(found[f"traefik.http.routers.{contact}.middlewares"],
                                 f"secure-headers@file,{site}-${{YGG_ENVIRONMENT}}-contact-limit")
                self.assertEqual(found[f"traefik.http.routers.{contact}.service"], f"{site}-${{YGG_ENVIRONMENT}}")
                self.assertEqual(found[f"traefik.http.routers.{contact}.entrypoints"], "websecure")

    def internal_api(self):
        return yaml.load((STACKS / INTERNAL_STACK).read_text(), Loader=ComposeLoader)["services"]["api"]

    def test_given_the_internal_api_when_its_overlay_is_read_then_it_has_no_route(self):
        self.assertNotIn("labels", self.internal_api())

    def test_given_the_internal_api_when_its_overlay_is_read_then_it_publishes_no_port(self):
        self.assertEqual(self.internal_api()["ports"], [])

    def test_given_the_internal_api_when_its_overlay_is_read_then_it_joins_the_edge_and_telemetry_networks(self):
        self.assertLessEqual({"edge", "telemetry"}, set(self.internal_api()["networks"]))

    def test_given_the_internal_api_when_its_overlay_is_read_then_it_runs_one_container(self):
        api = self.internal_api()
        self.assertNotIn("deploy", api)
        self.assertNotIn("scale", api)
        self.assertEqual([path.name for path in STACKS.glob("hermes-api.*.yml")], [INTERNAL_STACK])

    def test_given_the_other_routers_when_their_middlewares_are_read_then_they_keep_the_shared_headers(self):
        stacks = sorted(path.name for path in STACKS.glob("*.proxy.yml")
                        if path.name not in UI_STACKS and path.name != INTERNAL_STACK)
        self.assertIn("heimdall-api.proxy.yml", stacks)
        for stack in stacks:
            for label in labels(stack):
                if ".middlewares=" in label:
                    with self.subTest(stack=stack, label=label):
                        self.assertIn("secure-headers@file", label.split("=", 1)[1].split(","))
        platform = yaml.safe_load(PLATFORM.read_text())["services"]
        chains = [(name, key, value) for name, service in platform.items()
                  for key, value in (service.get("labels") or {}).items() if key.endswith(".middlewares")]
        self.assertTrue(chains)
        for name, key, value in chains:
            with self.subTest(service=name, label=key):
                self.assertIn("secure-headers@file", value.split(","))

    def test_given_artur_rios_com_when_requested_then_it_redirects_permanently_to_the_personal_page(self):
        http = yaml.safe_load(ARTUR_RIOS_COM.read_text())["http"]
        router = http["routers"]["artur-rios-com"]
        self.assertEqual(router["rule"], "Host(`artur-rios.com`) || Host(`www.artur-rios.com`)")
        self.assertEqual(router["entryPoints"], ["websecure"])
        self.assertEqual(router["middlewares"], ["secure-headers", "artur-rios-com-redirect"])
        self.assertIn("secure-headers", middlewares())
        redirect = http["middlewares"]["artur-rios-com-redirect"]["redirectRegex"]
        self.assertTrue(redirect["permanent"])
        for url, target in (("https://artur-rios.com/", "https://www.artur-rios.tech/"),
                            ("https://www.artur-rios.com/about?x=1", "https://www.artur-rios.tech/about?x=1")):
            with self.subTest(url=url):
                self.assertEqual(re.sub(redirect["regex"], redirect["replacement"].replace("${1}", r"\1"), url), target)

    def test_given_techcraftsmen_dev_when_requested_then_it_redirects_permanently_to_the_company_page(self):
        http = yaml.safe_load(TECHCRAFTSMEN_DEV.read_text())["http"]
        router = http["routers"]["techcraftsmen-dev"]
        self.assertEqual(router["rule"], "Host(`techcraftsmen.dev`) || Host(`www.techcraftsmen.dev`)")
        self.assertEqual(router["entryPoints"], ["websecure"])
        self.assertEqual(router["service"], "noop@internal")
        self.assertEqual(router["middlewares"], ["secure-headers", "techcraftsmen-dev-redirect"])
        self.assertIn("secure-headers", middlewares())
        for url, target in (("https://techcraftsmen.dev/", "https://www.techcraftsmen.net/"),
                            ("https://www.techcraftsmen.dev/about?x=1", "https://www.techcraftsmen.net/about?x=1"),
                            ("https://www.techcraftsmen.dev/pt-br/services", "https://www.techcraftsmen.net/pt-br/services")):
            with self.subTest(url=url):
                self.assertEqual(redirected(http, ["techcraftsmen-dev-redirect"], url), target)

    def test_given_techcraftsmen_com_br_when_requested_then_it_redirects_permanently_to_the_company_page_in_portuguese(self):
        http = yaml.safe_load(TECHCRAFTSMEN_COM_BR.read_text())["http"]
        router = http["routers"]["techcraftsmen-com-br"]
        self.assertEqual(router["rule"], "Host(`techcraftsmen.com.br`) || Host(`www.techcraftsmen.com.br`)")
        self.assertEqual(router["entryPoints"], ["websecure"])
        self.assertEqual(router["service"], "noop@internal")
        chain = ["techcraftsmen-com-br-root", "techcraftsmen-com-br-as-is", "techcraftsmen-com-br-page"]
        self.assertEqual(router["middlewares"], ["secure-headers", *chain])
        self.assertIn("secure-headers", middlewares())
        self.assertEqual(list(http["middlewares"]), chain)
        site = "https://www.techcraftsmen.net"
        cases = (
            # The root opens the Portuguese home page, with no trailing slash for the site to redirect again.
            ("/", f"{site}/pt-br"),
            ("/?x=1", f"{site}/pt-br?x=1"),
            # A page opens in Portuguese.
            ("/about", f"{site}/pt-br/about"),
            ("/services/?x=1", f"{site}/pt-br/services/?x=1"),
            ("/contact?x=1", f"{site}/pt-br/contact?x=1"),
            # A path that already names its language keeps it.
            ("/pt-br", f"{site}/pt-br"),
            ("/pt-br/about", f"{site}/pt-br/about"),
            ("/en/about?x=1", f"{site}/en/about?x=1"),
            ("/en", f"{site}/en"),
            # A file keeps its path: it has no Portuguese copy.
            ("/favicon.ico", f"{site}/favicon.ico"),
            ("/robots.txt?x=1", f"{site}/robots.txt?x=1"),
            ("/brand/icon.svg", f"{site}/brand/icon.svg"),
            # Only a whole segment names a language, and only the last segment a file.
            ("/english", f"{site}/pt-br/english"),
            ("/pt-brx/about", f"{site}/pt-br/pt-brx/about"),
            ("/v1.0/about", f"{site}/pt-br/v1.0/about"),
        )
        for path, target in cases:
            for host in ("techcraftsmen.com.br", "www.techcraftsmen.com.br"):
                for scheme in ("https", "http"):
                    url = f"{scheme}://{host}{path}"
                    with self.subTest(url=url):
                        self.assertEqual(redirected(http, chain, url), target)

    def test_given_the_retired_heimdall_api_site_when_requested_then_each_page_redirects_to_heimdall_docs(self):
        http = yaml.safe_load(HEIMDALL_API_DOCS.read_text())["http"]
        router = http["routers"]["heimdall-api-docs"]
        self.assertEqual(router["rule"], "Host(`docs.artur-rios.tech`)"
                                         " && (Path(`/heimdall-api`) || PathPrefix(`/heimdall-api/`))")
        self.assertEqual(router["entryPoints"], ["websecure"])
        self.assertEqual(router["service"], "noop@internal")
        chain = [f"heimdall-api-docs-{n}" for n in range(1, 17)]
        self.assertEqual(router["middlewares"], ["secure-headers", *chain])
        self.assertIn("secure-headers", middlewares())
        self.assertEqual(list(http["middlewares"]), chain)

        new = "https://docs.artur-rios.tech/heimdall-docs"
        github = "https://github.com/artur-rios/heimdall-api/blob/main"
        cases = (
            # One per row of the path map, in its order.
            ("/heimdall-api/coverage-report/index.html", f"{new}/api/coverage-report/index.html"),
            ("/heimdall-api/coverage-report/a/b.html?x=1", f"{new}/api/coverage-report/a/b.html?x=1"),
            ("/heimdall-api/coverage-report", f"{new}/api/coverage-report/"),
            ("/heimdall-api/coverage-report?x=1", f"{new}/api/coverage-report/?x=1"),
            ("/heimdall-api/coverage-report/", f"{new}/api/coverage-report/"),
            ("/heimdall-api/openapi/heimdall.json", f"{new}/api/openapi/heimdall.json"),
            ("/heimdall-api/docs/overview/", f"{new}/docs/overview/"),
            ("/heimdall-api/docs/architecture/", f"{new}/docs/architecture/"),
            ("/heimdall-api/docs/domain-model/", f"{new}/docs/architecture/domain-model/"),
            ("/heimdall-api/docs/getting-started/", f"{new}/docs/installation/"),
            ("/heimdall-api/docs/environments-and-deployment/",
             f"{new}/docs/installation/environments-and-deployment/"),
            ("/heimdall-api/docs/api-reference/", f"{new}/docs/api/reference/"),
            ("/heimdall-api/docs/api-explorer/", f"{new}/docs/api/explorer/"),
            ("/heimdall-api/docs/operations/", f"{new}/docs/api/operations/"),
            ("/heimdall-api/docs/flows/", f"{new}/docs/api/flows/"),
            ("/heimdall-api/docs/flows/two-factor/?x=1", f"{new}/docs/api/flows/two-factor/?x=1"),
            ("/heimdall-api/docs/flows/two-factor?x=1", f"{new}/docs/api/flows/two-factor?x=1"),
            ("/heimdall-api/docs/flows?x=1", f"{new}/docs/api/flows/?x=1"),
            ("/heimdall-api/docs/flows/index.xml", f"{new}/docs/api/flows/index.xml"),
            ("/heimdall-api/docs/requirements/", f"{new}/docs/api/requirements/"),
            ("/heimdall-api/docs/requirements/vision-document/",
             f"{new}/docs/api/requirements/documents/vision-document/"),
            ("/heimdall-api/docs/requirements/operations-infrastructure-document/?x=1",
             f"{new}/docs/api/requirements/documents/operations-infrastructure-document/?x=1"),
            ("/heimdall-api/docs/changelog/", f"{github}/CHANGELOG.md"),
            ("/heimdall-api/docs/contributing/", f"{github}/CONTRIBUTING.md"),
            # The catch-all, the site's root included.
            ("/heimdall-api", f"{new}/docs/api/"),
            ("/heimdall-api/", f"{new}/docs/api/"),
            ("/heimdall-api/?x=1", f"{new}/docs/api/?x=1"),
            ("/heimdall-api/nothing/here/", f"{new}/docs/api/"),
            ("/heimdall-api/index.xml", f"{new}/docs/api/"),
            ("/heimdall-api/docs/overview/index.xml", f"{new}/docs/api/"),
            ("/heimdall-api/docs/overview/_print/", f"{new}/docs/api/"),
            ("/heimdall-api/docs/requirements/index.xml", f"{new}/docs/api/"),
            ("/heimdall-api/docs/requirements/vision-document/_print/", f"{new}/docs/api/"),
            ("/heimdall-api/docs/flowsx/", f"{new}/docs/api/"),
            ("/heimdall-api/docs/flows/_print/", f"{new}/docs/api/"),
            ("/heimdall-api/docs/flows/two-factor/_print/", f"{new}/docs/api/"),
            ("/heimdall-api/coverage-reportx", f"{new}/docs/api/"),
            # The /docs/ pages match with or without their trailing slash.
            ("/heimdall-api/docs/overview", f"{new}/docs/overview/"),
            ("/heimdall-api/docs/overview?x=1", f"{new}/docs/overview/?x=1"),
            ("/heimdall-api/docs/domain-model", f"{new}/docs/architecture/domain-model/"),
            ("/heimdall-api/docs/flows", f"{new}/docs/api/flows/"),
            ("/heimdall-api/docs/requirements", f"{new}/docs/api/requirements/"),
            ("/heimdall-api/docs/requirements/vision-document",
             f"{new}/docs/api/requirements/documents/vision-document/"),
            ("/heimdall-api/docs/changelog", f"{github}/CHANGELOG.md"),
        )
        for path, target in cases:
            for scheme in ("https", "http"):
                url = f"{scheme}://docs.artur-rios.tech{path}"
                with self.subTest(url=url):
                    for name in chain:
                        redirect = http["middlewares"][name]["redirectRegex"]
                        self.assertTrue(redirect["permanent"], name)
                        if re.search(redirect["regex"], url):
                            replacement = re.sub(r"[$][{](\d+)[}]", r"\\\1", redirect["replacement"])
                            self.assertEqual(re.sub(redirect["regex"], replacement, url), target)
                            break
                    else:
                        self.fail(f"no middleware matches {url}")

        # The router rule matches the site's root and what is under it, and no other path.
        def routed(path):
            return path == "/heimdall-api" or path.startswith("/heimdall-api/")

        for path in ("/heimdall-api", "/heimdall-api/", "/heimdall-api/docs/overview/"):
            self.assertTrue(routed(path), path)
        for path in ("/heimdall-apix/", "/heimdall-apix", "/heimdall-api-docs/", "/", "/heimdall-docs/docs/api/"):
            self.assertFalse(routed(path), path)

    def test_given_the_heimdall_api_stack_when_its_labels_are_read_then_the_auth_router_goes_through_its_rate_limit_without_a_priority_or_request_host(self):
        stack = labels("heimdall-api.proxy.yml")
        for label in (
                f"{AUTH}.rule={AUTH_RULE}",
                f"{AUTH}.entrypoints=websecure",
                f"{AUTH}.middlewares=secure-headers@file,heimdall-api-${{YGG_ENVIRONMENT}}-auth-limit",
                f"{AUTH}.service=heimdall-api-${{YGG_ENVIRONMENT}}",
                f"{AUTH_LIMIT}.ratelimit.average=10",
                f"{AUTH_LIMIT}.ratelimit.period=1m",
                f"{AUTH_LIMIT}.ratelimit.burst=10",
                f"{AUTH_LIMIT}.ratelimit.sourcecriterion.ipstrategy.depth=1",
                f"{AUTH_LIMIT}.ratelimit.sourcecriterion.ipstrategy.ipv6subnet=56"):
            with self.subTest(label=label):
                self.assertIn(label, stack)
        for label in stack:
            with self.subTest(label=label):
                self.assertNotIn("requesthost", label.lower())
                self.assertFalse(label.startswith(f"{AUTH}.priority"), label)

    def test_given_a_rate_limit_in_a_stack_when_its_labels_are_read_then_it_counts_the_visitor_cloudflare_reports(self):
        # Without depth a limit counts the connection's address: behind Cloudflare, an edge address
        # that unrelated visitors share.
        limited = set()
        for path in sorted(STACKS.glob("*.proxy.yml")):
            if path.name == INTERNAL_STACK:
                continue
            stack = labels(path.name)
            for label in stack:
                match = re.match(r"(traefik[.]http[.]middlewares[.][^.]+[.]ratelimit)[.]average=", label)
                if match:
                    limited.add(path.name)
                    with self.subTest(stack=path.name, limit=match[1]):
                        self.assertIn(f"{match[1]}.sourcecriterion.ipstrategy.depth=1", stack)
        self.assertLessEqual({"heimdall-api.proxy.yml"} | {f"{site}.proxy.yml" for site in CONTACT_SITES}, limited)

    def test_given_the_heimdall_auth_rule_when_read_then_it_is_case_insensitive_covers_both_hosts_and_is_longer_than_same_origin_and_ui(self):
        auth = rule("heimdall-api.proxy.yml", "heimdall-api-${YGG_ENVIRONMENT}-auth")
        for part in ("PathRegexp(`(?i)^/api/auth/`)", f"Host(`{PUBLIC_HOST}`)", f"Host(`{UI_HOST}`)"):
            self.assertIn(part, auth)
        same_origin = rule("heimdall-api.proxy.yml", "heimdall-api-${YGG_ENVIRONMENT}-same-origin")
        ui = rule("heimdall-ui.proxy.yml", "heimdall-ui-${YGG_ENVIRONMENT}")
        # Traefik ranks routers without a priority by rule length: the longest rule wins.
        self.assertGreater(len(substituted(auth)), len(substituted(same_origin)))
        self.assertGreater(len(substituted(same_origin)), len(substituted(ui)))

    def test_given_any_hosts_when_the_routers_are_ranked_then_the_auth_rule_outranks_same_origin_and_ui(self):
        # With every host empty, the fixed text alone keeps the order; and each rule holds every
        # host placeholder of the one below it, so real host names add at least as much above.
        auth = rule("heimdall-api.proxy.yml", "heimdall-api-${YGG_ENVIRONMENT}-auth")
        same_origin = rule("heimdall-api.proxy.yml", "heimdall-api-${YGG_ENVIRONMENT}-same-origin")
        ui = rule("heimdall-ui.proxy.yml", "heimdall-ui-${YGG_ENVIRONMENT}")
        empty = {name: "" for name in HOSTS}
        self.assertGreater(len(substituted(auth, empty)), len(substituted(same_origin, empty)))
        self.assertGreater(len(substituted(same_origin, empty)), len(substituted(ui, empty)))
        self.assertTrue(placeholders(ui))
        self.assertLessEqual(placeholders(same_origin), placeholders(auth))
        self.assertLessEqual(placeholders(ui), placeholders(same_origin))

    def test_given_a_get_route_when_the_auth_rule_is_read_then_it_bypasses_the_auth_limit(self):
        auth = rule("heimdall-api.proxy.yml", "heimdall-api-${YGG_ENVIRONMENT}-auth")
        self.assertTrue(auth.endswith(SAFE_METHODS_EXCLUDED), auth)
        self.assertNotIn("Method(`POST`)", auth)

    def test_given_an_api_overlay_when_read_then_its_database_is_private_to_the_project(self):
        for stack in API_STACKS:
            with self.subTest(stack=stack):
                overlay = yaml.load((STACKS / stack).read_text(), Loader=ComposeLoader)
                db, api = overlay["services"]["db"], overlay["services"]["api"]
                # On the project's own network only: no shared network, no port, no router.
                self.assertNotIn("networks", db)
                self.assertNotIn("ports", db)
                self.assertNotIn("labels", db)
                self.assertIn("default", api["networks"])
                self.assertEqual(api["depends_on"], {"db": {"condition": "service_healthy"}})
                self.assertEqual(overlay["volumes"], {"db": None})
                self.assertEqual(db["volumes"], ["db:/var/lib/postgresql"])

    def test_given_an_api_overlay_when_read_then_its_database_image_is_pinned(self):
        images = {yaml.load((STACKS / stack).read_text(), Loader=ComposeLoader)["services"]["db"]["image"]
                  for stack in API_STACKS}
        self.assertEqual(len(images), 1, images)
        (image,) = images
        # The major version the data was written by, pinned by digest: never a floating tag. A new major version
        # comes with scripts/postgres-upgrade.sh, which moves the data (test_postgres_upgrade.py).
        self.assertRegex(image, r"^postgres:19\.\d+@sha256:[0-9a-f]{64}$")

    def test_given_an_api_overlay_when_read_then_its_database_needs_the_superuser_password(self):
        for stack in API_STACKS:
            with self.subTest(stack=stack):
                db = yaml.load((STACKS / stack).read_text(), Loader=ComposeLoader)["services"]["db"]
                environment = dict(db["environment"])
                # moneta-api's and mosaic-api's databases also read the API's connection string, to create its
                # role on a new volume (test_moneta_db_role and test_mosaic_db_role pin that); nothing else is
                # handed to any of them.
                if stack == "moneta-api.proxy.yml":
                    environment.pop("MONETA_DATA_CONNECTIONSTRING")
                if stack == "mosaic-api.proxy.yml":
                    environment.pop("MOSAIC_DATA_CONNECTIONSTRING")
                self.assertEqual(environment,
                                 {"POSTGRES_PASSWORD": "${DB_SUPERUSER_PASSWORD:?set DB_SUPERUSER_PASSWORD in the env file}"})
                # Over TCP: the socket answers during the image's first initialisation too.
                self.assertEqual(db["healthcheck"]["test"],
                                 ["CMD", "pg_isready", "--username", "postgres", "--host", "127.0.0.1"])

    def test_given_the_api_examples_when_read_then_they_reach_the_database_container(self):
        for env in ("development", "homologation", "production"):
            for app in ("heimdall-api", "fortuna-api"):
                with self.subTest(env=env, app=app):
                    example = (EXAMPLES / env / f"{app}.env.example").read_text().splitlines()
                    self.assertEqual([line for line in example if line.startswith("DB_HOST=")], ["DB_HOST=db"])
                    self.assertEqual([line for line in example if line.startswith("DB_SUPERUSER_PASSWORD=")],
                                     ["DB_SUPERUSER_PASSWORD="])

    def test_given_the_fortuna_api_examples_when_read_then_they_use_the_internal_heimdall(self):
        for env in ("development", "homologation", "production"):
            with self.subTest(env=env):
                example = (EXAMPLES / env / "fortuna-api.env.example").read_text().splitlines()
                urls = [line for line in example if line.startswith("FORTUNA_HEIMDALL_BASE_URL=")]
                self.assertEqual(urls, [f"FORTUNA_HEIMDALL_BASE_URL=http://heimdall-api.{env}:8080/"])

    def test_given_the_fortuna_api_examples_when_read_then_they_have_the_keys_3_0_requires(self):
        jwks = {env: f"http://heimdall-api.{env}:8080/.well-known/jwks.json"
                for env in ("development", "homologation", "production")}
        jwks["local"] = "http://host.docker.internal:8080/.well-known/jwks.json"
        for env, url in jwks.items():
            with self.subTest(env=env):
                example = (EXAMPLES / env / "fortuna-api.env.example").read_text().splitlines()
                self.assertEqual([line for line in example if line.startswith("FORTUNA_HEIMDALL_JWKS_URL=")],
                                 [f"FORTUNA_HEIMDALL_JWKS_URL={url}"])
                # A placeholder only: never a real secret in an example.
                self.assertEqual([line for line in example if line.startswith("FORTUNA_LOCAL_TOKEN_SECRET=")],
                                 ["FORTUNA_LOCAL_TOKEN_SECRET="])


if __name__ == "__main__":
    unittest.main()
