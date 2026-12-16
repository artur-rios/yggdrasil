"""`ygg setup`: an application's variables in one environment, walked with proposals, and `ygg setup
--check`, what is missing on this host (docs/variables.md, "Set up an application").

The variables are the ones the Compose files deploy.sh combines read: the service file (stacks/<id>.yml,
else the checkout's docker-compose.yml), stacks/<id>.<mode>.yml and stacks/<id>.<environment>.yml.
A `${NAME:?...}` anywhere makes NAME required. `$${...}` is Compose's escape for a literal `$`."""

import dataclasses
import pathlib
import re

from . import context

# Set by scripts/deploy.sh itself: never asked for (host.sh's DEPLOY_VARIABLES).
DEPLOY_VARIABLES = frozenset({"APP_DIR", "APP_ENV_FILE", "IMAGE_TAG", "API_IMAGE_TAG", "YGG_ENVIRONMENT"})

# ${NAME}, ${NAME:-default}, ${NAME:?message}; not after another `$` (the escape).
READ = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([-?])([^}]*))?\}")


@dataclasses.dataclass
class Var:
    name: str
    required: bool
    default: str
    files: tuple


@dataclasses.dataclass
class VarList:
    variables: list
    complete: bool
    missing_checkout: pathlib.Path | None


def compose_files(ctx, app, env):
    """The Compose files deploy.sh would combine for the pair, as they exist, and the checkout whose
    docker-compose.yml was needed but is missing (None when nothing is missing)."""
    stacks = ctx.root / "stacks"
    files, missing = [], None
    service = stacks / f"{app}.yml"
    if service.is_file():
        files.append(service)
    else:
        own = ctx.apps_dir / app / "docker-compose.yml"
        if own.is_file():
            files.append(own)
        else:
            missing = ctx.apps_dir / app
    mode = ctx.app_options(app, env).get("mode")
    for name in (f"{app}.{mode}.yml", f"{app}.{env}.yml"):
        if (stacks / name).is_file():
            files.append(stacks / name)
    return files, missing


def _shown_path(ctx, path):
    try:
        return str(path.relative_to(ctx.root))
    except ValueError:
        return str(path)


def read_variables(paths, shown=str):
    """Every variable the files read, in the order they first appear."""
    found = {}
    for path in paths:
        for match in READ.finditer(pathlib.Path(path).read_text()):
            name, operator, rest = match[1], match[2], match[3] or ""
            var = found.setdefault(name, Var(name, False, "", ()))
            if operator == "?":
                var.required = True
            elif operator == "-" and not var.default:
                var.default = rest
            where = shown(path)
            if where not in var.files:
                var.files += (where,)
    return list(found.values())


def stack_variables(ctx, app, env):
    files, missing = compose_files(ctx, app, env)
    variables = [var for var in read_variables(files, lambda path: _shown_path(ctx, path))
                 if var.name not in DEPLOY_VARIABLES]
    return VarList(variables, missing is None, missing)


def public_host(ctx, app, env):
    """The application's public host in the environment ('' when it has none or DOMAIN is unset)."""
    return context.catalog_module().public_host(ctx.catalog(), app, env, ctx.platform_value("DOMAIN"))
