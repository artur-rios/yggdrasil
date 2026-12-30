# Changelog

All notable changes to yggdrasil are recorded in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- **The Hugo templates build with Hugo's own release (0.173.2), not the `hugomods/hugo` image.** That image stopped
  at Hugo 0.165.0 in August 2026, and Docsy 0.19 needs Hugo 0.173.1 or newer. `templates/site-hugo/Dockerfile` and
  `templates/library/Dockerfile` now fetch the extended release by version, check it against the release's
  checksum (amd64 and arm64) and run it on the pinned `node:26.15.1-bookworm` image. A comment above `HUGO_VERSION`
  lets Renovate propose the next one; the two checksums are copied by hand on its pull request. Hugo's own image
  was tried and does not fit: it is Alpine, its Dart Sass is too old for Docsy and the npm one does not run there.
  - The `build` check of `templates/site-hugo/yggdrasil.yml` no longer runs Hugo in that image: it builds the
    Dockerfile (`ci/build.sh`, new in the template, in the Docker CLI image with the CI engine's socket), as the
    docs sites and the blog already do, so Hugo is pinned in one place. A site made from the earlier template keeps
    working until it copies the new files.
  - `dev-toolchains` installs Hugo 0.173.2 (was 0.165.0), the version the Dockerfiles build with: run it again on
    the dev machine to move `~/sdk/hugo`.
- **Forgejo 17 and Grafana 13 (two major versions: read this before `platform.sh up`).** `platform/compose.yml`
  moves Forgejo from 16.0.6 to 17.0.5 and Grafana from 12.1.0 to 13.4.1. Forgejo 16 reached its end of life on
  2026-10-29 and no longer gets security fixes. Both rewrite their database at the first start and neither goes
  back: the way back is the copy made before.
  - **Before the next `platform.sh up`, on each server**: copy the `yggdrasil_grafana` volume aside (it is in no
    backup item), and on the DevOps Server make sure last night's `forgejo` backup is there (or run
    `scripts/backup.sh run`). Then pull and `platform.sh up`: Forgejo migrates its database as it starts, and
    `docker exec <forgejo container> forgejo doctor check --all` should then report nothing.
  - Nothing in yggdrasil's use of Forgejo changes: the live suites (`forge.sh`, `rules.py`, `migrate.py`, backup and
    restore) pass on 17.0.5 as they are, and the pinned Renovate opens its pull requests against it. Only the test
    server needed a setting: since 17, a migration or mirror over `http://` is refused unless
    `[migrations] ALLOW_UNENCRYPTED` is on, which the tests set for their local server and production does not need
    (every mirror is `https://github.com`).
  - Grafana 13 loads the rendered provisioning exactly as 12 did (the same rules, templates, contact points, data
    sources and dashboards, compared through the API) and keeps hand-made dashboards, folders, stars and users. The
    Overview is still the home page (13 serves it as `/d/default-home-dashboard/overview`).
  - Grafana runs on both servers; Forgejo only on the DevOps Server (the `forge` profile).
- **The pinned tools and images are at their latest releases.** Flutter 3.50.4 (the console's image, its checks and
  workflows, and `dev-toolchains`, which also moves Go to 1.27.5, the docs sites' `golang` image: on a development
  machine, run `ygg install` and then `dev-toolchains` as `dev` to get them); in `ci/tools.sh`, the Docker client
  29.10.2, buildx 0.39.1, Compose 5.8.1, jq 1.8.2 and ShellCheck 0.12.0, each with its new checksum; the Jenkins
  agent's base image, Debian 13.8 and the .NET 10 images; and the console's Android build
  (Gradle 9.9.4, the Android Gradle plugin 9.5.3, Kotlin 2.5.0), which Renovate now follows (the `gradle` and
  `gradle-wrapper` managers in `renovate.json`). ShellCheck 0.12 warns about `grep -q` at the end of a pipeline under
  `pipefail` (SC2337: grep can leave before the writer ends, and the pipeline then fails on the writer's SIGPIPE):
  the three places in `scripts/host.sh` that asked whether a package is installed, or whether a user is in the
  `docker` group, read the command's output from a here-string instead.
- **Renovate 45.** `scripts/renovate.sh` pins `renovate/renovate:45.60.0-full` (from 44.257.9). Its full image
  updates lock files with Flutter 3.50.4, the version the applications are on now (44 had 3.50.1). Renovate 45's
  breaking changes do not reach this setup: onboarding is off, and the rules that go by path match as before. On the
  same commits of five repositories, 45 proposed exactly what 44 did. The image's .NET SDK is 11, which nothing runs
  here (no repository has a NuGet lock file): the preset's rules are what keep the packages on .NET 10. It takes
  effect at the first daily run after the pull, which downloads the new image (about 10 GB).
- **The platform's images are at their latest releases, except the two that need a migration.** In
  `platform/compose.yml`: socket-proxy 1.14.0, Traefik v3.8, Prometheus v3.17.0, node-exporter v1.13.1, cAdvisor
  v0.62.0 (from `ghcr.io/google/cadvisor`: its old registry stopped at v0.55.1), blackbox-exporter v0.30.0, Loki 3.7.11
  and Alloy v1.23.0. They take effect at the next `platform.sh up` after the pull, which recreates those containers;
  Prometheus and Loki upgrade their data in place. Every metric the dashboards, the alert rules and the scrape filters
  read is still exposed by the new exporters, and Traefik 3.8 keeps the metrics paths private as 3.6 did. Prometheus
  v3.17.0 is the latest release: the long-term support line is v3.13.7, for whoever prefers it.
- **The templates' pins are current again.** Renovate leaves `templates/` alone, so their images had fallen behind
  what the repositories copied from them run: they move to Node 26.15.1, the .NET SDK 10.0.405, static-web-server
  2.44.4, Debian 13.8, Alpine 3.25.1, busybox 1.38.0 and ReportGenerator 5.6.5. The Hugo image stays (it has no newer
  release). Nothing changes in an existing repository.

### Fixed

- **Renovate holds the .NET SDK at 10 in workflow files too.** The rules that keep the repositories off .NET 11 went
  by the NuGet manager and the SDK images, so a workflow's `dotnet-version: 10.0.x` (read by the github-actions
  manager) was offered 11: "update dependency dotnet-sdk to v11" waited on chimera's dashboard. The shared preset
  (`renovate/default.json`) now holds a .NET SDK at 10 by its datasource, whichever manager reads it. Repositories
  read the preset from `develop`: no release is needed.

## [0.21.13] - 2026-12-30

### Fixed

- **`rules.py` says what it did, and why GitHub refused a copy.** With a mirror and no GitHub token, or a copy GitHub
  refused, a `--dry-run` ended with "the Forgejo rules above were applied", though it had written nothing: it now
  ends with "this was a dry run: nothing was written to Forgejo either". And the closing line blamed every refused
  copy on a missing or private one, which misled when the token lacked the permission (bifrost's copy, public and
  there: `403 Resource not accessible by personal access token`). Each copy's line now carries the likely cause of
  its own error: a token GitHub did not accept, a copy the push mirror has not made or the token cannot see, a token
  that may not administer the copy, or a private copy on a plan without rulesets. The lines still start as before.

## [0.21.12] - 2026-12-30

### Added

- **`bifrost` is in the catalog.** The family's design system is a `repositories` entry with the release branch
  rules, the owner's bare version tags and two checks, `tools` (the token generator's tests, the contrast gate and
  the generated files up to date) and `analyze-and-test` (format, analysis and tests of the Flutter packages and the
  gallery). It deploys nothing and has no documentation site. **Upgrading:** until a release carries this entry, and
  the owner pulls `/opt/yggdrasil` and runs `platform.sh up`, Jenkins posts no status for bifrost.

- `ygg setup mosaic-api` offers `MOSAIC_CLOUDFLARE_PROXIED` (mosaic-api 1.0.1 or later), with the hint
  `MONETA_CLOUDFLARE_PROXIED` has: `true` when the platform's `CLOUDFLARE_PROXIED` is, so Mosaic counts each visitor
  rather than the Cloudflare address that served them.

### Changed

- **Renovate assigns its pull requests to the owner.** Forgejo's **Pull requests** page lists what you wrote, are
  assigned or are asked to review; a pull request by `renovate` had no assignee, so it showed only under **In your
  repositories**. The shared preset (`renovate/default.json`) now sets `assignees` to the catalog's owner. Renovate
  assigns when it opens a pull request: the ones already open stay unassigned. Repositories read the preset from
  `develop`, so this takes effect at Renovate's next run after the merge, without a release.

## [0.21.11] - 2026-12-22

### Added

- **Mosaic is deployed: the `mosaic` system.** `mosaic-api` (host `mosaic-api`, its own PostgreSQL per environment,
  metrics and detailed health on the private port 9464, integrations with Heimdall and Moneta) and `mosaic-ui`
  (host `mosaic`, the web version) deploy to development, homologation and production, production behind the
  approval (IR-22 of mosaic-docs' Operations & Infrastructure Document). Their `repositories` entries go: the
  applications carry the same checks, and mosaic-ui the same seven releaseCredentials. mosaic-ui is no longer
  released by the owner's tag: as an application, Jenkins tags `v*` once production is deployed, and that release
  still publishes its installers, APK, CLI and update manifest. `stacks/mosaic-api.proxy.yml` overlays mosaic-api's
  own `docker-compose.yml` and, like moneta-api's, its database creates the API's role and database from
  `MOSAIC_DATA_CONNECTIONSTRING` on a new volume (`mosaic-db-init`); `stacks/mosaic-ui.yml` builds the web image
  from the workspace's root (`apps/app/web/Dockerfile`). `ygg setup` describes both (`stacks/mosaic-*.vars.yml`).
  **Upgrading:** needs mosaic-api's `docker-compose.yml` on its `develop` (mosaic-api #47) before its first deploy.
  Apply the release rules again, since both repositories' `main` and tags become Jenkins' (`python3 scripts/rules.py
  mosaic-api mosaic-ui`); pull and restart as in setup.md, "Where Jenkins and the hosts read the catalog"; set each
  environment's variables (`ygg setup mosaic-api <environment>`, `ygg setup mosaic-ui <environment>`, or
  `docs/examples/docker-desktop-and-vps/env/<environment>/mosaic-*.env.example`), with the Mosaic scope in that
  environment's Heimdall and the "Mosaic" integration in its Moneta first. After each environment's first deploy,
  add its `postgres mosaic-api-<environment>-db-1 postgres` and `volume mosaic-api-<environment>_storage` items to
  `backup.conf`.

### Changed

- **Renovate holds Dart Sass below 2.** Bootstrap 5.3, which Docsy's styles build on, still calls the global color
  functions Dart Sass 2 removed, so the sass-embedded 2 updates broke every docs site's build (heimdall-docs #36,
  alexandria-docs #21, cerberus-docs #15, fortuna-docs #23). The shared preset (`renovate/default.json`) now keeps
  `sass-embedded` and the `sass/dart-sass` binary on 1.x, and closes those pull requests; minors and patches of 1.x
  still come. The rule comes out once the sites build on 2.x.

## [0.21.10] - 2026-12-19

### Added

- **fortuna-api's `native-web` check runs.** fortuna-api declares it in its `yggdrasil.yml` (the native core built
  for browsers, then smoke-tested in Chromium, Firefox and WebKit in Playwright's image), and its catalog entry now
  lists it beside `native-android`, so the pipeline runs it instead of skipping it.

## [0.21.9] - 2026-12-19

### Added

- **fortuna-ui's release build may bind an Android signing key.** Its catalog entry lists three
  `releaseCredentials`: `fortuna-ui-android-keystore`, `fortuna-ui-android-keystore-password` and
  `fortuna-ui-android-key-alias` (no key password: the keystore is PKCS12, whose key shares its password).
  [hosts.md](docs/hosts.md#repository-credentials) has their rows. **Upgrading:** create the three files in
  `JENKINS_CREDENTIALS_DIR` only after this release is on `/opt/yggdrasil`: `platform.sh up` refuses a credential
  file the catalog does not list.

## [0.21.8] - 2026-12-19

### Removed

- `stacks/heimdall-ui.yml` no longer passes `HEIMDALL_BILLING_PROVIDER`, `HEIMDALL_PADDLE_CLIENT_TOKEN` and
  `HEIMDALL_PADDLE_ENVIRONMENT` to heimdall-ui's image build, and the example env files drop them: heimdall-ui 5.0
  bills through Moneta, learns from the API whether billing is on, and has no billing build setting. Remove them
  from each environment's store with `ygg vars unset heimdall-ui@<env> <NAME>` once heimdall-ui 5.0 is deployed;
  until then they are unused build arguments.

### Fixed

- **fortuna-api's `native-android` check runs.** fortuna-api declares it in its `yggdrasil.yml` (the native core
  for Android, arm64-v8a and x86_64), but its catalog entry did not list it, so the pipeline skipped it with
  "not in any catalog entry of fortuna-api: it never runs". The entry now lists it beside `native-build`.

## [0.21.7] - 2026-12-18

### Fixed

- **A rollback runs the previous version with the Compose files that deployed it.** `deploy.sh` rolled back to
  the previous image with the failed version's files: when heimdall-api 9.0.0 failed its health check in
  homologation, 8.5.1 came back with 9.0.0's `docker-compose.yml`, which no longer passed `HEIMDALL_PADDLE_*`, and
  the rollback failed too. Every deploy now records its Compose files, as written (placeholders, never values), on
  its containers (label `yggdrasil.compose`, `scripts/compose_record.py`), and a rollback runs them, their
  relative paths resolved as then, removing a service only the failed version had. Anyone who can inspect a
  container can read its files. See [docs/setup.md](docs/setup.md#4-write-the-stack-files). **Upgrading:**
  nothing to do, but only versions deployed after this release roll back with their own files: a container
  deployed before it rolls back as before, which the log says (`recorded no Compose files`).
- **A build that waits for someone says so on Telegram, every time.** The approval of an environment only told
  Telegram when it was the build's first notice, so a release pull request, which had already announced its
  checks, never said that production waited for the **Deploy** click. Each wait for a person (an environment's
  approval, the skip of GitHub Actions checks that did not finish) now sends a notice of its own, naming what waits
  and linking the build's input page, as a reply to the build's start. See
  [docs/setup.md](docs/setup.md#build-notices). **Upgrading:** nothing to do; it takes effect once the controller's
  `YGGDRASIL_LIBRARY_VERSION` is a release with this change.

## [0.21.6] - 2026-12-16

### Changed

- **moneta-api's first deploy in a new environment creates its database role.** It failed until the `moneta` role
  and database were made by hand in psql. The stack's PostgreSQL now runs an init script on a new volume
  (`moneta-db-init` in `stacks/moneta-api.proxy.yml`) that creates them from `MONETA_DATA_CONNECTIONSTRING` when its
  `Host` is `db`; otherwise it logs why it skipped, and the database still starts. The password is never printed.
  **Upgrading:** nothing to do. An existing volume never runs the script, and its role is already there. The `db`
  service now also reads `MONETA_DATA_CONNECTIONSTRING`, so the next moneta-api deploy restarts its database
  container once (data untouched), and so does any later change to that variable.

## [0.21.5] - 2026-12-16

### Added

- **`ygg setup` walks an application's variables, and `ygg setup --check` finds what is missing.** It lists
  the variables the application's Compose files read, says which are set, and asks for each missing one with
  a proposal: a generated secret, a host from the catalog and `DOMAIN`, a reference, or the Compose default.
  It replaces a set value, or a broken reference, only after showing the old and the new one (masked for a
  secret) and a yes, and writes only to `<application>@<environment>`. `--check` reports every required
  variable without a value on the host and offers to set them; its exit status says whether anything is
  missing, or can't be listed because a checkout isn't there. An optional
  `stacks/<application>.vars.yml` describes the proposals (docs/variables.md, Description files);
  `moneta-api` and `moneta-ui` ship with one. **Upgrading:** pull and use it; nothing changes otherwise.

### Fixed

- **Variables created from the stack files no longer include ones that aren't the application's.** `ygg add`
  and `ygg config` read the proxy overlays' escaped `PGDATA` expansion as a variable `PGDATA`, and stored the
  sites' `YGG_PUBLIC_HOST`, `YGG_PUBLIC_PATH`, `YGG_APEX_HOST` and `GIT_COMMIT`, which `deploy.sh` sets itself,
  as empty values, along with any variable named only in a comment. They now take their list from the same
  code as `ygg setup`, which reads the files' keys and values (not their comments) and also reads an
  application's own `docker-compose.yml` from its checkout, as `deploy.sh` does. **Upgrading:** those empty
  values are harmless; remove them with `ygg vars unset <application>@<environment> <KEY>` if you like.

## [0.21.4] - 2026-12-13

### Changed

- **moneta-api reads its visitors behind Cloudflare, and no longer needs a sender address.** Its stack passes the
  new optional `MONETA_CLOUDFLARE_PROXIED` through, so the API's own rate limits count the visitor Cloudflare reports
  rather than an edge address, and no longer requires `MONETA_EMAIL_FROM_ADDRESS`: Hermes sends from its client's
  sender, and moneta-api stopped reading it. **Upgrading:** where the machine is behind Cloudflare's proxy
  (`CLOUDFLARE_PROXIED=true`), `ygg vars set moneta-api@<environment> MONETA_CLOUDFLARE_PROXIED=true` in each
  environment, then deploy. `MONETA_EMAIL_FROM_ADDRESS` may be unset; a moneta-api older than its `develop` of
  2026-12-13 still requires it.

### Fixed

- **0.21.2's upgrade note for Moneta's repositories was wrong.** It said "Upgrading: nothing to do" for
  `moneta-api` and `moneta-ui`, but Jenkins could neither see nor report on them until the bots were their
  collaborators and their branches were protected. **Upgrading:** for a repository added to the catalog, run
  `python3 scripts/migrate.py collaborators --only <repository>` and `python3 scripts/rules.py <repository>`, then
  **Scan Repository Now** on its Jenkins job; for `moneta-api`, `moneta-ui` and `moneta-docs` this is already done.

## [0.21.3] - 2026-12-13

### Fixed

- **The console reads Moneta's Heimdall and Hermes lines.** moneta-api's integrations named the checks `Heimdall`
  and `Hermes`, but its detailed health report names them `heimdall` and `hermes`, and the status API matches
  the name exactly: both lines would have stayed unknown. **Upgrading:** pull and restart as in setup.md, "Where
  Jenkins and the hosts read the catalog".
- **`migrate.py collaborators` no longer asks for a `claude` account.** The catalog has had no
  `forge.developers` since the AI development user moved to the owner's token, and the `claude` account was
  made inactive, yet the command still granted it write on every repository: each run ended with one
  `500 collaborator's account is inactive` failure per repository, after the real bots were granted. The bots are
  now `forge.jenkinsUser`, `jenkins-ci` and `renovate`, and `verify` checks only those. setup.md (9.7) and
  cutover.md no longer ask for the account. **Upgrading:** nothing to do; a `claude` collaborator already on a
  repository is left as it is (remove it by hand in **Settings → Collaborators** if you want it gone).

## [0.21.2] - 2026-12-12

### Added

- **Moneta's code repositories are checked.** `moneta-api` (checks `check`, `docker` and `test`) and `moneta-ui`
  (`analyze-and-test`, `api-client-drift`, `build-web` and `integration`) are `repositories` entries with the
  release branch rules, so Jenkins checks their foundation pull requests (moneta-docs#1) and every one after.
  Nothing of theirs deploys yet: the `moneta` system, with its environments and moneta-docs' site, comes in a
  later change once their images exist and their variables are set. **Upgrading:** nothing to do.
- **Moneta is deployed: the `moneta` system.** `moneta-api` (host `moneta-api`, its own PostgreSQL per
  environment, metrics and detailed health on the private port 9464, integrations with Heimdall and Hermes) and
  `moneta-ui` (host `moneta`) deploy to development, homologation and production, production behind the approval;
  `moneta-docs`' site is published from its `main` at `docs.artur-rios.tech/moneta-docs`, with the `build` check
  (IR-26 of moneta-docs' Operations & Infrastructure Document). Their `repositories` entries go: the applications
  carry the same checks. moneta-api's file syncs its OpenAPI document into moneta-docs. The API's stack names each
  `MONETA_*` variable rather than handing it the env file, which holds the database's superuser password.
  **Upgrading:** give the bot accounts access to moneta-docs (`python3 scripts/migrate.py collaborators --only
  moneta-docs`) and apply its rules (`python3 scripts/rules.py moneta-docs`), which are basic, since a site deployed
  from `main` takes the sync's pushes; set each environment's variables for `moneta-api` and `moneta-ui`
  (`docs/examples/docker-desktop-and-vps/env/<environment>/moneta-*.env.example`); pull and restart as in setup.md,
  "Where Jenkins and the hosts read the catalog". At each environment's first deploy, create the API's database role
  as the example says and deploy again, then add the environment's `postgres moneta-api-<environment>-db-1
  postgres` item to `backup.conf`.

## [0.21.1] - 2026-12-12

### Added

- **The `dotnet-billing` libraries are in the catalog.** `dotnet-billing`, `dotnet-billing-moneta`,
  `dotnet-billing-paddle`, `dotnet-billing-polar`, `dotnet-billing-stripe` and `dotnet-billing-testing` are
  `repositories` entries like the other .NET libraries': the release branch rules, the `coverage` check and the
  owner's bare version tags. They have no code yet, so each one's checks start with the pull request that adds its
  `yggdrasil.yml`, and its documentation site joins the `dotnet-libraries` system once there is one to deploy.
  **Upgrading:** nothing to do.

## [0.21.0] - 2026-12-11

### Added

- **A hung check is stopped.** A check that writes nothing to its log for 30 minutes is stopped, its container with
  it, and fails with `Timed out: no output for 30 minutes`; until now only the build's four hours ended it, and it
  kept its ci slot all that time (chimera's `analyze-and-test` printed its result and then held one for an hour).
  yggdrasil.yml's `quietTimeout` changes the 30 for a check, and `timeout` limits how long one may run in all. See
  [docs/catalog.md](docs/catalog.md#repository-pipeline-file). **Upgrading:** nothing to do; a check that is quiet
  for longer while it works needs a `quietTimeout`.

### Changed

- **`YGG_CPUS` is documented as a ceiling, not a share.** Up to four checks run at once and each may use all of
  it, so docs/catalog.md no longer suggests one Playwright worker per CPU: a suite of browsers gets half, and a
  unit test runner keeps the whole. chimera's `browser-tests` timed out in all three browsers with a worker per
  CPU while the other slots were busy. **Upgrading:** nothing to do; a repository whose browser or end-to-end
  suite passes `--workers=$YGG_CPUS` can halve it.

## [0.20.0] - 2026-12-11

### Added

- **Build notices on Telegram.** With the alerts' bot set on the DevOps Server (`TELEGRAM_BOT_TOKEN`), a build that
  runs a check, deploys or releases says when it starts, and how it ended in a reply: passed, failed with the
  reason, or stopped, with its duration and a link. A build that only reused or skipped its checks sends nothing
  unless it fails; every failed build says so, `tag-check` included. They go to the alerts' chat, or to
  `PIPELINE_TELEGRAM_CHAT_ID` (`off` for none). A notice Telegram does not take never fails a build. See
  [docs/setup.md](docs/setup.md#build-notices). **Upgrading:** nothing to do for the alerts' chat; `platform.sh up`
  on the DevOps Server turns them on.
- **A nightly refresh of the package cache.** A push to `develop` reuses its pull request's passes and keeps
  nothing in the cache, so it was refreshed only by `main`'s checks at a release, and pull requests started from the
  last release's packages and compiled crates. `develop`'s job (every entry with checks) now runs once a night,
  between 04:00 and 07:59 UTC, when `develop` moved since its last refresh: the checks whose `paths` changed since
  then run on `develop`'s head without reusing anything, and keep what they downloaded and compiled. No deploy, no
  sync, no start notice; a failure is told and retried the next night. See
  [docs/setup.md](docs/setup.md#the-toolchain-cache). **Upgrading:** the trigger is a property `develop`'s build sets, so a
  repository's refreshes start after its first build of `develop` on this release; its first refresh runs every
  check once.

### Changed

- **A check waiting for a ci slot says so.** Its status was `Running in Jenkins` from the plan on, while it could
  still be queued behind other repositories' checks for one of the four ci-check slots. It is now `Waiting for a ci
  slot` until it has one, then `Running in Jenkins`, so a status's time from there is the check's own, and a slow
  check can be told from a long queue.
- **heimdall-api drops its `check`.** Its `test` now checks the committed OpenAPI document on the build it already
  made (heimdall-api's `ci/test.sh`), as fortuna-api's does since 0.19.0. **Upgrading:** after the pin moves to this
  release, run `python3 scripts/rules.py heimdall-api`, so its branch rules stop requiring `check`.

## [0.19.0] - 2026-12-11

### Added

- **`ygg cache ls` and `ygg cache clear`: look at and empty the checks' caches.** `ls` lists each repository's
  package cache (size, age, last use), the Flutter SDKs and the ci engine's disk use; `clear <repository>` or
  `clear --all` empties package caches, and `--docker` the engine's build cache. Safe while checks run: a running
  check keeps the snapshot it started from. Run by the admin, as `ci` (`scripts/cache.sh`). See
  [docs/cli.md](docs/cli.md#caches).
- **A download cache for what a check's script fetches itself.** A check with a package cache now also gets
  `YGG_DOWNLOAD_CACHE` (`/opt/yggdrasil/cache/downloads`), kept like the rest, for a JDK, a browser or a tool's
  release that the script checks against its pinned checksum before each use.
- **Build with Parameters → `CLEAR_CACHE`.** Empties the repository's package cache on the ci agent before that
  build's checks run, from Jenkins, without a shell on the server.
- **Each check is limited to the ci user's CPUs (`YGG_CHECK_CPUS`, default 6).** Checks run with `docker run
  --cpus 6`, so Cargo, Gradle and .NET start 6 jobs instead of one per host CPU (the DevOps Server has 8, and the ci
  user's slice allows 6 for its four checks at once). The checks' scripts get `YGG_CPUS` (and pytest-xdist
  `PYTEST_XDIST_AUTO_NUM_WORKERS`) for the tools that count the host's processors; `scripts/run_tests.py` uses
  it. `0` in the ci agent's `agent.env` turns it off. Takes effect after `ygg agent up --user ci`.

### Changed

- **A release no longer checks again the code `develop` checked.** A release branch is cut from `develop`'s head,
  so its push and its release pull request now reuse the passes of the commits of the same tree, as the push to
  `develop` does since 0.17.0 (`Passed in Jenkins on <short hash>, the same tree`), and only their `deploy.inputs`
  run. A `release/*` push that no environment deploys runs no check at all. `main` still runs every check after a
  release's merge. See [docs/catalog.md](docs/catalog.md#which-checks-run).
- **The builds of one commit take turns.** The push to `develop` of a merge, the release branch cut from it and its
  release pull request used to start within seconds of each other and each run every check, none seeing the others'
  results (a library's 2026.12.07 release ran its checks three times on one commit). Each build now plans and runs
  its checks under a lock of its own commit (`checks-<repository>-<commit>`), holding no executor while it waits, so
  it reuses what the build before it posted.
- **A library's `coverage` runs once on `main`, not twice.** Its job and its docs site's both ran it on the same
  commit; the library's job now leaves a check that another application of the repository runs as a deploy input on
  a push of the same branch to that job (`plan`'s new `defer` action, `--push`), which posts its status.
- **A build stops at its first failure.** A check that fails stops the build's other checks, running or still
  waiting for a slot, each posting `Stopped: another check failed first` (a failure: never reused, run again by
  the next build), and a failed branch policy runs no check; the ci agent's slots go to the next build at once.
  `failFast: false` in `yggdrasil.yml`, or **Build with Parameters → `ALL_CHECKS`** for one build, runs every check
  to its end as before. A check stopped by a newer push or by hand now says so too, instead of staying pending.
  See [docs/catalog.md](docs/catalog.md#repository-pipeline-file).
- **A check with a package cache sees its checkout at `/workspace`.** The agent's workspace path differs per branch
  and per executor, and a compiler cache keys on absolute paths, so sccache could never reuse on a pull request what
  `develop`'s build kept. A `docker: true` check, and the branch policy, still see the host path. A script that
  wrote the agent's workspace path into its check should use `$PWD` instead.
- **Checks that another check already does are dropped from the catalog.** The 12 .NET libraries keep
  `coverage` only: their `ci/coverage.sh` now runs `ci/test.sh` (restore, `dotnet format`, the Release build)
  before the tests. fortuna-api drops `check`, whose `scripts/openapi.py --check` its `test` now runs.
  alexandria-ui keeps `test` and `integration`: `test` runs `ci/analyze.sh` first and `integration` ends with the
  release build. chimera keeps `analyze-and-test`, `browser-tests`, `native-linux`, `container` and
  `accessibility-performance`: `analyze-and-test` already ran the six contract checks' tests, and now also does
  the extra steps of `build-contract` and `generated-library`. `docs/migration-checklist.md` ("Check names") says
  which check does each dropped one's work. **Upgrading:** right after moving the pin, run
  `python3 scripts/rules.py` with the owner's token for those 15 repositories (dotnet-configuration, dotnet-data,
  dotnet-extensions, dotnet-jwt, dotnet-logging, dotnet-mediator, dotnet-messaging, dotnet-output,
  dotnet-test-util, dotnet-util, dotnet-validation, dotnet-webapi-util, chimera, fortuna-api, alexandria-ui):
  until it runs, their branch rules still require the dropped statuses, which nothing posts any more, and their
  pull requests wait. The dropped definitions can then leave each repository's `yggdrasil.yml`; chimera's cleanup
  also updates `REQUIRED_CHECKS` in `tool/validate_yggdrasil_contract.py`, so release chimera only after it.
- **mosaic-ui, fortuna-api and fortuna-ui list their checks cheapest first.** A build's checks take the ci
  agent's slots in the catalog's order and it stops at the first failure, so a quick check that fails now stops
  the build before the long ones take slots. Branch rules compare the required checks as a set: nothing to apply.

## [0.18.0] - 2026-12-10

### Added

- **Rust checks can keep their downloads and compiled crates in the package cache.** A check with a package cache
  is now also given `YGG_CARGO_CACHE` (Cargo's registry and git), `SCCACHE_DIR` with `SCCACHE_CACHE_SIZE=8G`
  (sccache's compiled crates), `XWIN_CACHE_DIR` (cargo-xwin's Windows SDK) and `YGG_RUSTUP_CACHE` (rustup's
  toolchains, for an image without Rust). They are locations only: the check's own script uses them (mosaic-ui's
  `ci/lib/rust.sh`), and nothing changes for a check that does not. Kept, like the rest of the cache, only from a
  passing check of a push to `develop`, `main` or `master`. See
  [docs/setup.md](docs/setup.md#package-caches).

### Fixed

- **Restarting a server no longer shows every application as degraded for 10 minutes.** The status API counted
  each container the Docker engine started again after a reboot (or an engine restart) as a crash restart, so every
  application, environment and host read `degraded` in the console and Grafana until the 10 minutes passed. A
  container started within 5 minutes of the engine's own start is now not a restart; one that crashes later still
  is. It is still read from the container list only, with one more request for the running containers when a
  container has restarted. See [docs/status-api.md](docs/status-api.md#status-values).

## [0.17.0] - 2026-12-10

### Changed

- **A push to `develop` reuses the checks its pull request passed on the same tree.** The merge of a pull request
  that was up to date with `develop` has the tree of the pull request's head, whose checks just passed; the push's
  build now posts each of those passes on the merge commit (`Passed in Jenkins on <short hash>, the same tree`)
  instead of running the check again. Only a pass of the same plan counts: a check that passes is now posted
  `Passed in Jenkins (plan <fingerprint>)`, the fingerprint covering its image, command, `docker`, credentials,
  `junit`, `archive` and the library's version, so a `renovate/*` build without credentials, a skip by `paths`, or
  a result from before an upgrade is never reused, and those checks run. `main`, `release/*`, `master` and tags
  always run every check; `deploy.inputs` and `sync.inputs` still run, and the deploys are unchanged. A reused check
  collects no `junit` or `archive` in the push's build (they are in the pull request's) and keeps nothing in the
  package cache. `forge.sh get-statuses` prints a fourth column, the status' description. See
  [docs/catalog.md](docs/catalog.md#which-checks-run).

## [0.16.0] - 2026-12-09

### Added

- **Grafana dashboards for ASP.NET Core, Traefik and Jenkins ship with the platform.** Four more dashboards (ASP.NET
  Core, its endpoint drill-down, Traefik and Jenkins) are provisioned into the folder `yggdrasil`, so nothing is
  imported by hand. ASP.NET Core and its endpoint dashboard come from microsoft/aspire-samples and Traefik's from
  traefik/traefik, both MIT, with their changes listed in
  [THIRD-PARTY-NOTICES.md](platform/grafana/dashboards/THIRD-PARTY-NOTICES.md); the Jenkins dashboard is original.
  What each shows: [docs/monitoring.md](docs/monitoring.md#dashboards). After upgrading, delete the dashboards
  imported from grafana.com (19924, 17346, 9964) once the shipped ones appear: Grafana keeps them otherwise.

### Changed

- **The telemetry tree is split into parts, and the first `up` recreates Grafana, Prometheus and node-exporter
  once.** The render is now `<secrets>/telemetry/{grafana,prometheus,textfile}-<hash>`, so a Grafana-only change
  (a dashboard, a threshold, a server name, Telegram) recreates only Grafana.
  See [docs/monitoring.md](docs/monitoring.md#upgrading).

### Security

- **Jenkins' and Grafana's own metrics are no longer public.** `https://jenkins.<DOMAIN>/prometheus/` (the
  Prometheus plugin: every job, branch, pull request, build result and timing, the agents' names and the plugin
  updates) and `https://grafana.<DOMAIN>/metrics` (and `grafana-dev.`) answered anyone. Traefik now leaves those
  paths out of the `jenkins` and `grafana` routers, in any case, encoding or path-parameter form, and answers `404`;
  every other page of both is routed as before. Monitoring is unaffected: Prometheus scrapes both over the Docker
  network, not through Traefik. `platform.sh up` on each server applies it.

## [0.15.0] - 2026-12-08

### Changed

- **The provisioned Grafana data sources were renamed, and `--last-good` needs one `up` first.** They are now
  `Prometheus (local)` and `Loki (local)` (uids `prometheus-local` and `loki-local`), and the old `Prometheus` and
  `Loki` are removed by the first `platform.sh up`. Dashboards imported earlier (setup.md's 19924, 17346 and 9964)
  must be imported again, choosing `Prometheus (local)`. `platform.sh ... --last-good` stops until one
  `platform.sh up` from the store has saved a telemetry tree, so run one after upgrading.
  See [docs/monitoring.md](docs/monitoring.md#upgrading).

### Added

- **Grafana dashboards and alerts for both servers, with Telegram notifications.** Four dashboards (Overview,
  Servers, Application errors, Logs) and the alert rules (CPU, memory, disk, application down, degraded and errors,
  error logs, the status API, an unreachable server and a watchdog) are provisioned from git into every Grafana, in
  the folder `yggdrasil`. The DevOps Server's Grafana shows both servers, side by side in the Overview and Servers.
  Alerts go to Telegram when `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set. What each shows, the thresholds
  (constants in [scripts/telemetry_config.py](scripts/telemetry_config.py)), the three host roles, the rollout order
  and the Telegram setup: [docs/monitoring.md](docs/monitoring.md).
- **New platform settings.** `TELEMETRY_LOCAL_NAME`, `TELEMETRY_REMOTE_NAME`, `TELEMETRY_REMOTE_URL`,
  `TELEMETRY_REMOTE_USER`, `TELEMETRY_REMOTE_PASSWORD`, `TELEMETRY_USERS`, `TELEMETRY_WATCHDOG_URL`,
  `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, all optional and empty by default, in
  [env/platform.env.example](env/platform.env.example). `scripts/telemetry_config.py` renders the provisioning from
  them at every `platform.sh up` into `<secrets>/telemetry/<hash>`, and what a render drops (a rule, a remote data
  source, the Telegram contact point) is deleted from Grafana.
- **The Application Server serves its metrics and logs to the DevOps Server.** With `TELEMETRY_USERS` set, Traefik
  routes `telemetry.<DOMAIN>` behind basic auth to the read endpoints of Prometheus and Loki only; pushes, the admin
  API and the UIs answer `404`. The DevOps Server's Grafana reads it through `TELEMETRY_REMOTE_*`, and the Application
  Server's own Grafana alerts when the DevOps Server stops answering (`TELEMETRY_WATCHDOG_URL`).
- **The status API publishes application health as metrics.** `GET /internal/metrics` (internal port) gives
  `yggdrasil_application_status` per application, environment and status, with `yggdrasil_status_ready` and
  `yggdrasil_status_last_refresh_timestamp_seconds`, and Prometheus scrapes it as the `status` component. It is what
  the alerts read to say that an application of any kind is down ([docs/status-api.md](docs/status-api.md)).
- **Each host's Prometheus collects the host's and the containers' usage.** node-exporter (the host's CPU, memory,
  disk and network), cAdvisor (CPU and memory per user and per container, read from the cgroups, not the Docker
  socket) and the blackbox exporter join the platform as catalog components. Two jobs join them: `containers`,
  which publishes `yggdrasil_container_info` (name, stack, service and environment of each container, read through
  its own read-only socket proxy), and `watchdog`, which probes the URLs of telemetry's `watchdog.json`.

## [0.14.1] - 2026-12-08

### Added

- **techcraftsmen.com.br and techcraftsmen.dev point to the company page.** Both domains, with and without `www.`,
  redirect permanently to `https://www.techcraftsmen.net`: `techcraftsmen.dev` keeping the path, and
  `techcraftsmen.com.br` to the site in Brazilian Portuguese (`/` to `/pt-br`, `/about` to `/pt-br/about`; a path
  under `/pt-br` or `/en`, or a file, keeps its path). Two Traefik file routers,
  [techcraftsmen-dev.yml](platform/traefik/dynamic/techcraftsmen-dev.yml) and
  [techcraftsmen-com-br.yml](platform/traefik/dynamic/techcraftsmen-com-br.yml), as for artur-rios.com.
  `scripts/cloudflare_dns.py` makes both zones' records as it does the others'. The Application Server serves them
  once they are in `EXTRA_DOMAINS`, after the zones are on Cloudflare and the token reaches them:
  [hosts.md, A domain that only redirects](docs/hosts.md#a-domain-that-only-redirects).

### Fixed

- **Starting an environment again after a PostgreSQL upgrade.** `scripts/postgres-upgrade.sh upgrade` ended with a
  bare `ygg deploy <environment> <application>`, and docs/hosts.md's section 10 ran one in a loop. `ygg deploy` builds
  whatever the application's checkout in `~/yggdrasil-apps` holds, which nothing keeps at the deployed version: on a
  host whose checkout was months old, it put that old version into the environment. The upgrade now ends with the
  version the environment ran and the two commands that deploy it again from its commit, and the section runs one
  environment at a time with them. The section's `git pull` runs as `ygg`, who owns `/opt/yggdrasil`: as the admin,
  git refused it as someone else's repository.

## [0.14.0] - 2026-12-07

### Added

- **Upgrading PostgreSQL to a new major version.** `scripts/postgres-upgrade.sh upgrade <application>
  <environment>` moves an environment's database to the major version the stacks run, inside its volume: it dumps
  the old version's roles and databases, restores them into the new version's directory next to the old one,
  compares each with what was dumped, and only then marks the directory upgraded; on any failure the environment
  starts again on the old version. `remove-old` deletes the old data once the new version runs well.
  [docs/hosts.md, section 10](docs/hosts.md#10-upgrading-postgresql) is the procedure.

- **The company page's contact form.** tech-craftsmen-company-page's form now sends its messages through Hermes, as
  personal-page's does. `stacks/tech-craftsmen-company-page.yml` hands the application's variables to the container,
  and its `POST /api/contact` is limited per visitor as personal-page's is: 3 requests at once and one more every 10
  minutes, counted by the address Cloudflare reports, an IPv6 caller by its /56.

### Changed

- **PostgreSQL 19.** The `db` services of `stacks/heimdall-api.proxy.yml` and `stacks/fortuna-api.proxy.yml` run
  `postgres:19.0`, pinned by digest, instead of `postgres:18.6`. A guard in front of the image's entrypoint refuses to
  start the new version's data of an upgrade that did not finish, as the image already refuses to initialise an
  empty database next to the old version's data. **After the `git pull`, upgrade each environment before its next
  deploy** ([docs/hosts.md, section 10](docs/hosts.md#10-upgrading-postgresql)).
- **Renovate keeps the repositories on .NET 10.** The shared preset (`renovate/default.json`) no longer proposes a
  major update for a NuGet package at 10.x, nor a move of the `mcr.microsoft.com/dotnet/*` images from 10.x to 11.
  The .NET release train and the libraries built on it carry .NET's major version, and their 11.x targets only
  `net11.0` or brings Microsoft.Extensions 11 in (EFCore.NamingConventions and Serilog.AspNetCore failed fortuna-api's
  checks that way). Their 10.x minors and patches still come; coverlet, whose 10.x is its own, is left out. The rules
  go when the repositories move to .NET 11.

### Upgrading

- A deploy of `tech-craftsmen-company-page` now needs its variables, as any application with an `env_file` does.
  Before this release reaches a host, set them for each of its environments
  (`ygg vars set tech-craftsmen-company-page@<environment> ...`: `HERMES_BASE_URL`, `HERMES_API_KEY`,
  `CONTACT_OWNER_EMAIL`, `TURNSTILE_SECRET_KEY` and `TURNSTILE_SITE_KEY`, as its README lists them), or its deploys
  fail. Hermes needs a client for the site in each environment's `hermes-api.env`, with a `fixed` recipient policy
  that lists only `CONTACT_OWNER_EMAIL`. The running site is not affected, and a site released before the form
  ignores the variables.

## [0.13.24] - 2026-12-06

### Added

- **heimdall-ui's billing build arguments.** The `heimdall-ui` stack passes `HEIMDALL_BILLING_PROVIDER` (empty,
  or `paddle`), `HEIMDALL_PADDLE_CLIENT_TOKEN` (Paddle's client-side token, public by design) and
  `HEIMDALL_PADDLE_ENVIRONMENT` (`sandbox` or `production`) to its image build, all empty by default, so
  heimdall-ui's checkout page can be set up per environment. The variables store masks a name ending in `TOKEN`
  as a secret by default; for the client-side token set it with
  `ygg vars set heimdall-ui@<env> HEIMDALL_PADDLE_CLIENT_TOKEN=<token> --no-secret` (it is rendered in clear
  either way). The env examples list the three.

## [0.13.23] - 2026-12-03

### Added

- **Mosaic's code repositories are checked.** `mosaic-api` (checks `test` and `docker`) and `mosaic-ui`
  (`lint-and-test`, `e2e`, `build-web`, `cli`, `linux`, `windows`, `android` and `drives`, which passes skipped
  except on release branches) are `repositories` entries with the release branch rules, so Jenkins checks their
  foundation pull requests and every one after. `mosaic-ui` is released by the owner's tag, like alexandria-ui
  and orpheus: its desktop installers, APK, CLI and signed update manifest, with seven `mosaic-ui-*`
  releaseCredentials (its Android keystore and the updater's key pair). Nothing of theirs deploys yet: the
  `mosaic` system, with its environments, comes in a later change once their images exist and their variables
  are set.

## [0.13.22] - 2026-12-02

### Added

- **The accounting reconciliation study site.** `ml-accounting-reconciliation-docs`, in the `personal` system: the
  study site of the TCC in the repository `ml-accounting-reconciliation` (its `site/`, built by the repository's
  `Dockerfile`), served at `docs.artur-rios.tech/ml-accounting-reconciliation` and deployed to production from
  `main`, with its stack files from the site templates. Its check `site` builds the site's image; the
  repositories entry `ml-accounting-reconciliation` keeps `lint` and `build`, like `personal-lab` and its site.

### Changed

- **The console builds with Flutter 3.50.1**, from 3.50.0: the Jenkins check and the APK release
  (`ci/flutter-env.sh`, with the 3.50.1 archive's checksum), the web image (`console/Dockerfile`) and the GitHub
  workflows (`ci.yml`, `release-windows.yml`). `dev-toolchains` installs 3.50.1 too: run it again as `dev`
  after upgrading. The Android NDK stays at 28.2.13676358, Flutter 3.50.1's default.

## [0.13.21] - 2026-11-28

### Changed

- **Jenkins 2.580.3 LTS.** The controller image moves from 2.580.2 to 2.580.3 (newer ASM, Spring, Spring Security,
  Guava and Node.js, no behaviour change), and the deploy-agent and build-agent images from inbound-agent
  3391.va_37fa_a_305d6d-6 to 3396.ve02b_5cde31b_2-5, still on JDK 25. `platform.sh up` on the controller host
  rebuilds them; the plugins resolve again to their latest compatible versions in that rebuild.

## [0.13.20] - 2026-11-25

### Fixed

- **An application release no longer loses its tag on the way to GitHub.** Forgejo pushes the release's merge
  and its tag to the GitHub mirror in a push each, and started together the tag's push can find `main` moved
  under it: GitHub refuses that push whole, the tag with it, so the Windows workflow never starts on the tag and
  the release fails on its missing Windows files (chimera v0.1.3), until the owner syncs the mirror by hand and
  runs `release-resume`. The release pull request now makes the tag once GitHub's `main` is at the merge commit,
  waiting up to five minutes for it (and tagging anyway after that, the tag's push then carrying the merge too);
  `scripts/github.sh wait-ref` takes the commit a branch must be at.

## [0.13.19] - 2026-11-23

### Fixed

- **Renovate updates the Flutter applications' lockfiles again.** It runs `renovate/renovate:44.257.9-full`
  (was 44.181.0), whose Flutter is 3.50.1 and Dart 3.14.1. The old image's Flutter 3.47.7 came with Dart 3.13.5,
  older than the Dart 3.14 that maestro and alexandria-ui's `screen_retriever` require since both moved to Flutter
  3.50, so every pub update failed to resolve: an "Artifact update problem" comment, a pull request that changed
  `pubspec.yaml` without `pubspec.lock`, and a red drift check. The full image uses its own toolchains, whatever
  a repository asks for, so it has to move up when the repositories' toolchains outgrow it
  ([scripts/renovate.sh](scripts/renovate.sh)). **Upgrading:** pull the new image once as `renovate` before the
  next run ([docs/hosts.md](docs/hosts.md#renovate-the-daily-run)).

## [0.13.18] - 2026-11-20

### Changed

- **`dev` works with the owner's Forgejo token.** Forgejo authors a merge as the account that merges, so for
  the agent's merges and releases to be the owner's, [hosts.md](docs/hosts.md#ai-development-as-dev) now gives
  `dev` a token of the owner's account (no `write:admin`) instead of `claude`'s. Forgejo's branch rules no
  longer hold the agent back; its Claude Code configuration does: `CLAUDE.md` keeps the branch, merge and
  release rules, and `settings.json` denies deleting branches and tags, `tea repo delete` and
  `tea api -X DELETE`. **Upgrading:** as `dev`, swap the `claude` token for the owner's in
  `~/.git-credentials` and `tea`'s login (step 1), then revoke `claude`'s `dev` token.
- **The catalog has no `forge.developers` or `forge.releasers`.** `claude` left both: with `dev` on the owner's
  token nothing uses that account. `develop`, `main`, `release/*` and the tags of the repositories released by
  tag are again the owner's alone (and Jenkins', where it merges). **Upgrading:** run
  `python3 scripts/rules.py` with the owner's token (setup.md, step 12) to take `claude` out of the branch
  rules. Its write access to the repositories stays until it is removed in Forgejo.

## [0.13.17] - 2026-11-20

### Changed

- **`dev`'s commits are the owner's.** [hosts.md](docs/hosts.md#ai-development-as-dev) sets `dev`'s git author to
  the owner's name and email instead of `claude`, which only pushes the commits and opens the pull requests.
  Claude Code's `settings.json` there gets `"attribution": { "commit": "" }`, so its commits carry no
  Co-Authored-By line. **Upgrading:** as `dev`, `git config --global user.name` and `user.email` with the
  owner's, and that setting in `~/.claude/settings.json`.

## [0.13.16] - 2026-11-19

### Added

- **`ygg check` warns when Jenkins' library pin is not the checkout's release.** On the host that runs Jenkins
  (`jenkins` in `COMPOSE_PROFILES`), a `library pin` row compares `YGGDRASIL_LIBRARY_VERSION` (read as `ygg`,
  from the variables store or `platform.env`) with the release tag `/opt/yggdrasil` is on, and says the command
  that moves it. Builds read `main`'s `catalog.yaml` with the pinned tag's `scripts/`: after 0.13.15 added
  `forge.releasers`, every build failed with `forge: unknown key(s) ['releasers']` while the pin was still
  v0.13.9. CONTRIBUTING's release steps now end with moving the pin, and docs/setup.md and the README say when.

### Changed

- CONTRIBUTING.md: `v*` tags may be created by the owner and the catalog's `forge.releasers`, not the owner
  alone (since 0.13.15).

## [0.13.15] - 2026-11-19

### Added

- **`forge.releasers`: users who may cut releases.** On Forgejo, `scripts/rules.py` lets them:
  - push `release/*` branches in every repository of the release model;
  - in a `release: owner-tag` repository, also merge `main` and create its tags, as the owner does, which releases
    it.

  An application's `main` and `v*` tags stay `forge.jenkinsUser`'s alone, merged and tagged after its release
  environments deployed. This catalog makes `claude` a releaser.

  On Forgejo, whoever may create a tag may also move and delete it (the accepted gap of
  [setup.md, step 12](docs/setup.md#12-apply-the-branch-rules)), so that now holds for `claude` and the owner-tag
  repositories' tags. The `tag-check` job and the GitHub copies' `mirror tags` still catch and repair it.

  No effect on GitHub. **Upgrading:** nothing changes on the git server until `python3 scripts/rules.py` runs with
  the owner's token (setup.md, step 12).

### Changed

- **Every application's production waits for the owner.** A releaser's release branch deploys to homologation and
  can open the release pull request, so heimdall-api, heimdall-ui, hermes-api, fortuna-api, fortuna-ui,
  personal-page and tech-craftsmen-company-page join chimera with `production: { approval: true }`: Jenkins waits
  for a **Deploy** click before production. The merge, the tag and the release files follow that deploy. A test
  pins that every application's release environments ask. Their environments are otherwise unchanged.

## [0.13.14] - 2026-11-19

### Fixed

- **`sudo ygg check` no longer reports the SSH settings as changed.** `check` takes the admin to be whoever runs
  it, and under `sudo` that was `root`. So it expected `AllowUsers root ygg dev` where `install` had written
  `AllowUsers <admin> ygg dev`, and showed `ssh … differs: install rewrites it` on a server that was fine, though
  `check` itself suggests `sudo` for the rows it can't read. Run as root with `SUDO_USER` set, the admin is now the
  user who ran `sudo`. A root login keeps `root`, and `install` still refuses to run as root. Nothing to do when
  upgrading: `ygg check` reads the checkout.

## [0.13.13] - 2026-11-18

### Added

- **`ygg install --role dev` sets up the rest of the `dev` user for AI development**, the parts that were done by
  hand on the DevOps Server, so a rebuilt server gets them. The dev machine now installs `build-essential` (Rust
  links with `cc`), `unzip` (Flutter's SDK), `zip`, `pkg-config` and `jq`; the apps machine does not, and
  `ygg check`'s `packages` row counts them on the dev machine. A new step, `dev-tools`, has `dev` copy its two
  commands from [platform/dev](platform/dev) into its `~/.local/bin`. `ci-check <check> [repo-dir]` (and
  `ci-check --list`) runs a check of a repository's `yggdrasil.yml` in its image, through `scripts/run-check.sh`
  in `dev`'s engine, as Jenkins does; a `docker: true` check gets `dev`'s socket and the host's address for
  Testcontainers. `dev-toolchains`, run once by `dev`, installs Flutter 3.50.0 (the repositories' pin), rustup's
  stable Rust with clippy and rustfmt, Go 1.26.10, Hugo extended 0.165.0, the newest Node LTS and uv into its
  home, each download checked against its published checksum, with their `PATH` in `~/.profile`. `ygg check`
  has a `ci-check` and a `dev-toolchains` row, and a `dev sdks` row that warns until `dev-toolchains` has run.
  [hosts.md, AI development as `dev`](docs/hosts.md#ai-development-as-dev) has the whole setup. **Upgrading:**
  `git pull` the checkout on the DevOps Server, then `ygg install` as the admin: it asks before the `packages`
  and `dev-tools` steps. The copies replace the hand-made `ci-check` and `dev-toolchains` in `dev`'s
  `~/.local/bin`; the SDKs already there are kept.

### Fixed

- **`scripts/test_ygg.py` passes on the DevOps Server.** The test that hides the `cryptography` package ran a bare
  `ygg check`, which on a host with `/etc/yggdrasil-role` checks that role instead of a workstation: the dev
  machine's check has no `cryptography` row, so the test failed there and nowhere else. It now asks for
  `ygg check --role workstation`.

## [0.13.12] - 2026-11-18

### Added

- **The `dev` user is set up for AI development.** `ygg install --role dev` now caps `dev` at six CPUs and 8 GB
  (`limits.conf` on its slice, like `ci`'s 20 GB): its logins, its engine and its containers together, so a test
  suite that runs away in an AI session is killed inside `dev`'s share, not Forgejo or Jenkins next to it. It
  also prunes `dev`'s engine every day at 04:00 (`yggdrasil-prune-dev.service` and `.timer`): dangling images and
  build cache, as `ygg`'s prune does, never a container, a volume or a tagged image, so a database stopped
  between two sessions stays. `ygg check` has a `dev limits` and a `prune timer dev` row. The install step that
  was `ci-limits` is `limits`. [hosts.md, AI development as `dev`](docs/hosts.md#ai-development-as-dev) has what
  the owner adds once, in `dev`'s home: the `claude` account's Forgejo token, the agent, the toolchains and tmux.
  **Upgrading:** `git pull` the checkout on the DevOps Server, then `ygg install` as the admin: it asks before
  the `limits` and `prune-timer` steps.

## [0.13.11] - 2026-11-18

### Added

- **A Forgejo backup can leave out the releases' files.** `forgejo no-attachments` in `backup.conf` dumps Forgejo
  with `--skip-attachment-data`. On the DevOps Server the releases' installers (alexandria-ui's, orpheus', the
  console's) were 11 of the nightly dump's 12 GB: every night, kept `BACKUP_KEEP` days on both servers. The GitHub
  mirror has a copy of each release's files. Forgejo keeps what is uploaded to issues and comments in the same
  place, so those are then in no backup; plain `forgejo` still dumps everything. A restore from such a dump lists
  every release file but answers `500` for each, until it is uploaded again from GitHub's copy
  ([hosts.md, Restoring](docs/hosts.md#restoring)). **Upgrading:** nothing changes until `backup.conf` says
  `forgejo no-attachments`.

## [0.13.10] - 2026-11-18

### Fixed

- **`ygg check` proves the secrets isolation on a host with the variables store.** The four `→ ygg secrets` rows
  tried to read `/etc/yggdrasil/platform.env` as `ci`, `release`, `dev` and `renovate`. A host whose platform values
  moved into the [variables store](docs/variables.md) has no `platform.env` (the import renames it), so on the
  DevOps Server every row said `not checked`. They now try `vars.key`, the store's key, which decrypts every value,
  when it is there, and `platform.env` otherwise. Nothing to do when upgrading: `ygg check` reads the checkout.

## [0.13.9] - 2026-11-18

### Added

- **Checks no longer download Flutter.** Every check of the eight Flutter repositories (chimera, orpheus, maestro,
  alexandria-ui, heimdall-ui, cerberus-ui, fortuna-ui and the console) fetched the pinned SDK itself, 1.5 GB to
  download and 2.5 GB to unpack, about a minute and a half of each check (fortuna-ui's `api-client-drift` takes
  2.5 minutes on a quiet agent, its `header-drift` in the same image without Flutter 0.1, and its own work with a
  warm SDK 39 seconds). With a toolchain cache (`YGG_TOOLCHAIN_CACHE` in the `ci` agent's `agent.env`),
  `scripts/run-check.sh --toolchains` reads the checkout's `FLUTTER_VERSION` and `FLUTTER_SHA256` (in
  `ci/flutter-env.sh` or `ci/pins.sh`, as data), fetches that release once per machine from Flutter's archive into
  `<cache>/flutter/<version>-<sha256>/`, kept only when its checksum is the pinned one, and gives the check that
  directory as a copy-on-write overlay at `/opt/yggdrasil/flutter` with `FLUTTER_SDK_DIR` naming it, so the
  repository's own script fetches nothing. A check's writes into its SDK go to a run directory that is removed
  when it ends; a branch pinning something else gets a directory of its own. The pipeline library passes the
  cache to the checks and the branch policy only: a release builds from scratch on the release agent, which
  `agent.sh` refuses a cache for. A new `scripts/toolchains.sh` holds the cache's logic, a new row
  `toolchain overlay` in `scripts/prove-machine.sh dev` proves the engine can mount such an overlay, and the build
  agent's image gets `xz-utils`. **Upgrading:** nothing changes until the `ci` agent has a cache: prove the overlay
  (`scripts/prove-machine.sh dev`), set `YGG_TOOLCHAIN_CACHE=/home/ci/agent/toolchains` in
  `/etc/yggdrasil-ci/agent.env`, `ygg agent up --user ci`, and set `YGGDRASIL_LIBRARY_VERSION` to this release with
  `scripts/platform.sh up`.
- **Checks keep what they download, per repository.** With the same cache, every check gets its repository's package
  snapshot (`<cache>/packages/<repository>/`) as an overlay at `/opt/yggdrasil/cache`, with `PUB_CACHE`,
  `GRADLE_USER_HOME`, `NUGET_PACKAGES`, `npm_config_cache` and `APT_CONFIG` (`apt-get` keeps its `.deb` files there)
  pointing into it, and in an image with `ANDROID_HOME` the snapshot's NDKs at `$ANDROID_HOME/ndk`: pub's packages,
  Gradle's distributions and dependencies, the NDK Gradle installs (orpheus, the console), NuGet's and npm's packages
  and fortuna-ui's clang are downloaded once instead of in every check. A check's writes are its own, unless it
  passed on a push to `develop`, `main` or `master` (`run-check.sh --promote`, which the library passes only then):
  what it added becomes the repository's next snapshot, hard links to the last one plus the new files, its deletions
  applied. A pull request, Renovate's included, never writes a cache, and no repository sees another's: these packages
  are written by the tools and never checked again, so a cache holds only what was merged into that repository. A
  replaced snapshot is kept a day, a cache starts over every 30 days, and one no check used for 30 days is removed. A
  new `scripts/package_cache.py` makes and keeps the snapshots. Not covered: platforms `sdkmanager` installs into the
  image's own SDK, and `docker build` steps.

### Changed

- **Renovate keeps EF Core and ASP.NET Core on 10.x.** Their 11.x packages support only `net11.0`, and every
  repository targets .NET 10, so Renovate's pull requests for them could only fail restore with `NU1202`
  (dotnet-output #27, yggdrasil #206). The shared preset now allows only 10.x and earlier for
  `Microsoft.AspNetCore.*`, `Microsoft.EntityFrameworkCore*`, `Npgsql.EntityFrameworkCore.*` and `dotnet-ef`.
  Lift the hold when the repositories move to .NET 11.
- **Builds no longer wait behind the checks for a `ci` executor.** The `ci` agent had four executors, and each
  stage of a build asked for one again: reading `yggdrasil.yml` and the branch policy, seconds of work, queued
  behind every check of every other build (20 to 67 minutes on a busy day, most of a .NET library's 40 to 106).
  The `ci` agent now has ten executors, and a check first takes one of four `ci-check` lockable resources,
  declared in `platform/jenkins/controller/casc.yaml`, waiting for it without holding an executor: still at most
  four checks at once, the same load on the `ci` user's six CPUs and 20 GB, and six executors always free for the
  short steps. `init.groovy.d/agents.groovy` now also replaces a `ci` or `release` node whose executors or label
  differ from its own (it already did for the work directory), so the running `ci` node gets its ten on the next
  start. **Upgrading:** set `YGGDRASIL_LIBRARY_VERSION` to this release and run `scripts/platform.sh up` from
  this release's checkout, as for every release: the library takes the `ci-check` resources the controller's
  Configuration as Code declares, and a check run without them fails with the reason.
- **A library's docs site no longer builds the library's pull requests.** A job that is not its repository's
  deciding entry and has no `checks` or `actionsChecks` of its own (`<library>-docs`, `orpheus-docs`,
  `personal-lab-site`, `dotnet-libraries-docs`) ran Read yggdrasil.yml and Branch policy on every pull request,
  two `ci` executors to report the `branch-policy` status the library's own build reports on the same commit.
  Such a build now ends at once, before any agent, and so does its push to a branch it deploys nothing from
  (`develop`). Its deploys (a docs site's push to `main`) are unchanged.
- **`scripts/prune_release_branches.py` syncs the GitHub mirror after it deletes.** A Forgejo push mirror syncs on a
  push and on its 8-hour interval, and deleting a branch is not a push, so the deleted `release/*` branches stayed on
  the GitHub copy for up to 8 hours. With a `mirror` in the catalog, each repository that lost a branch now has its
  push mirrors synced (`POST /repos/<owner>/<repo>/push_mirrors-sync`) once its protection is back; `--dry-run` says
  it would. A sync Forgejo refuses is reported and does not fail the run: the next scheduled sync still drops the
  branches.

### Removed

- **user-management-api leaves the catalog.** The repository is archived on Forgejo and on GitHub (read-only, `main`
  its only branch), so yggdrasil no longer gives it branch rules or `lint`/`build` checks. **Upgrading:** on the
  DevOps Server, as `ygg`, run `cd /opt/yggdrasil && git pull` before the Jenkins controller next restarts: the
  controller reads that server's own `/opt/yggdrasil/catalog.yaml` when it starts, and one that restarts on the old
  catalog defines the job again. Check that `grep -c user-management-api /opt/yggdrasil/catalog.yaml` gives `0`.
  Then delete the `user-management-api` job in Jenkins by hand: the Job DSL in
  [casc.yaml](platform/jenkins/controller/casc.yaml) has no `removedJobAction`, so it never removes a job it no
  longer defines. The archived repository gets no pushes, so the job has nothing to build until then.

### Fixed

- **A failed volume backup no longer fills the disk.** `backup.sh` streams a volume's `tar` out of a throwaway
  container. When writing the archive failed, the `docker` client stopped but the container kept running, and
  the engine wrote the rest of the archive into the container's log, which nothing limits: on 2026-11-18 a
  failed Jenkins backup left a 40 GB log on the DevOps Server and filled its disk. The container is now named,
  keeps no log, and is removed when the dump fails or the run is stopped.
- **A failed or stopped `volumes.sh` leaves no tar container behind.** `export` streams each volume's `tar` out
  of a throwaway container the way `backup.sh` did, so a failed write (a full disk) or a stopped run left the
  container running and writing the rest of the archive into its unlimited log. An `import` stopped half-way
  left its untar's container holding the volume, so the rollback could not remove it. Both containers are now
  named, keep no log, and are removed when the tar fails or the run is stopped, the untar's before the
  rollback removes the volumes.
- **Every engine that builds or pulls is pruned, every day.** Nothing pruned `ygg`'s engine, where an Application
  Server's deploys build their images: its build cache reached 139 GB. `renovate`'s kept every Renovate image it
  ever ran (9.1 GB unused), and `ci`'s weekly prune kept a week of build cache, which a busy week makes 50 GB or
  more of. `ygg install` (step `prune-timer`) now also gives `ygg`, on both servers, a daily prune of its own
  (`yggdrasil-prune-ygg.service` and `.timer`, at 02:00): dangling images, build cache no build used for a week,
  then build cache over 20 GB, least used first. Never `system prune`, a container, a volume or a tagged image:
  the engine runs the platform and every environment, an on-demand one as stopped containers, and `deploy.sh`'s
  rollback images (`keepImages`) have no container. `ci`'s and `release`'s prune now runs every day instead of on
  Sundays, and keeps their build cache under 40 GB too, by a run of its own (`docker builder prune
  --max-used-space`): BuildKit never removes a record younger than `--filter until`, whatever the limit.
  `scripts/renovate.sh` removes, after each run, every image of `renovate`'s engine that is not the pinned one and
  that no container uses. `ygg check` has a `prune timer ygg` row on both roles. **Upgrading:** `git pull` the
  checkout on both servers, then run `ygg install` (as the admin) on each: it writes the units and enables the
  timers. Renovate's cleanup needs only the pull.
- **Switching hosts keeps the new host's remembered environment.** The overview remembers which environment
  (development, production...) was chosen on each saved host, and reads it when a host is selected. A read
  started for the host selected before could answer after the new host's, and then showed the old host's
  choice on the new host. Only the read for the host selected last applies now. `shared_preferences` answers
  in order, so it was not seen in practice.
- **A check's Testcontainers are removed when it ends, even killed.** `scripts/run-check.sh` turned Ryuk,
  Testcontainers' reaper, off for every `docker: true` check, so what a test process started was removed only by
  the tests' own disposal, which a killed process never reaches: a check that timed out, was aborted or hit the
  memory limit left its PostgreSQL containers running in `ci`'s engine (20 of them, up to a week old), and 114
  anonymous volumes outlived theirs (`system prune` removes a stopped container, not its volumes). Ryuk is now on (`TESTCONTAINERS_RYUK_DISABLED=false`), and
  `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE` is the socket's host path (`YGG_DOCKER_SOCKET`), which the engine
  resolves when Testcontainers mounts it into Ryuk, as it does the check's own; the check still reaches the engine
  at `/var/run/docker.sock`. Each test process starts its own Ryuk, which removes that process's containers,
  networks and volumes, and only those, about ten seconds after its connection drops: checks running at the same
  time are never touched. A `docker: true` check now pulls `testcontainers/ryuk` too, from Docker Hub like its
  databases. **Upgrading:** the checks run the `scripts/run-check.sh` of the release the controller pins: set
  `YGGDRASIL_LIBRARY_VERSION` to this release and run `scripts/platform.sh up`, as for every release.
- **The console's environment selector no longer fails with nothing selected.** `EnvironmentSelector` takes a
  `selectedId` that may be `null`, but its segmented layout (four environments or fewer, with room for them)
  hit Flutter's `SegmentedButton` assertion (`selected.length > 0 || emptySelectionAllowed`) and drew an error
  instead. It now draws the segments with none marked, and tapping one chooses it. With an environment selected,
  tapping the selected segment still does nothing. The overview always passes a selection, so the screen itself
  was not affected.
- **Closing the console during a load no longer raises an error.** When the status provider was disposed (the
  app closing, or a test ending) while a host's map or details were still being fetched, the answer read the
  disposed provider's state and failed with `Cannot use the Ref of NotifierProvider<StatusController, ...> after it
  has been disposed`. A load that is still pending, or whose answer comes after the disposal, is now dropped.
- **Loki keeps the logs of Compose's containers only.** Alloy shipped the output of every container of its
  engine, and `scripts/backup.sh` tars each volume to a throwaway container's stdout: every night the Jenkins
  volume's archive, 2.5 to 6 GB of gzip as it grew, went into the DevOps Server's Loki as the log of a container
  with a made-up name (`elastic_gagarin`), nearly all of its 28 GB (the Application Server's, with small volumes,
  had 0.2 GB). Since the backup's container keeps no log any more (above), that night's archive no longer
  reaches Loki; now no container that Compose did not start does either, whatever it prints: `volumes.sh`'s tar,
  `platform.sh`'s plugin listing, a `docker run` by hand. `platform/alloy/config.alloy` keeps only the targets
  with a `com.docker.compose.project` label, which every container of `platform.sh` and `deploy.sh` has, in a
  `discovery.relabel` before `loki.source.docker` (whose own relabel rules only rename labels and never stop a
  tail). The retention stays 31 days: what is left is about 50 MB a day on the DevOps Server. **Upgrading:** on
  each server, as `ygg`, `cd /opt/yggdrasil && git pull` and `docker restart yggdrasil-alloy-1`: Alloy reads its
  configuration, a mounted file, when it starts, and `platform.sh up` does not recreate it for a changed file.
  The archives already in Loki leave with the retention, over the next 31 days.
- **Jenkins keeps less of what it built.** Its volume on the DevOps Server was 35.6 GB: `jobs/` 24.8 GB, nearly
  all of it the checks' archives (a .NET API's test results are about 100 MB a build), and `workspace/` 14.4 GB
  on the controller, which builds nothing. Three changes:
  - A job keeps its last **20** builds (was 50) and the archives of the last **10** (was every kept build): the
    library's `buildDiscarder`. A pull request rarely gets 20 builds, a branch gets one per merge; an archive is
    for looking into a check, and a release's files are in the forge's releases.
  - A branch or pull request that is gone (merged, closed, deleted) loses its job a week after its last build,
    at the next scan (`orphanedItemStrategy { discardOldItems { daysToKeep(7) } }` in the Job DSL). It kept the 20
    newest gone heads of each repository for ever instead: 853 pull request jobs, 11.4 GB.
  - The controller's `workspace/` was the library: every job kept its own checkout of this whole repository at
    the library's version in `workspace/<job>@libs` (13 to 36 MB, 1,134 of them), which only the job's deletion
    removes. The library is now cloned into each build's own directory and only `vars/` is kept (`clone: true` in
    `casc.forgejo.yaml` and `casc.github.yaml`); `includeInChangesets` was already off, so nothing is lost.

  **Upgrading:** set `YGGDRASIL_LIBRARY_VERSION` to this release and run `scripts/platform.sh up` from this
  release's checkout, as for every release: the controller restarts with the new Job DSL and library retriever,
  and each job takes the new discarder at its next build. The gone heads' jobs go at the next daily scan. The
  `workspace/*@libs` directories of the jobs that stay are no longer used, and nothing removes them: once the
  controller runs this release, `docker exec yggdrasil-jenkins-1 sh -c 'rm -rf /var/jenkins_home/workspace/*@libs'`
  (as `ygg`) frees them.
- **Two hosts added in the same millisecond on the web console got the same id.** A new host's id was the time
  in microseconds, which a browser only moves every millisecond, so the second host shared the first one's id
  (and its saved token). An id made in the same microsecond as the previous one now takes the next microsecond.
  Ids keep their `env-<base 36>` form, and the ids of hosts already saved are unchanged.
- **Closing the console while a host was being saved no longer raises an error or loses its token.** When the
  environments provider was disposed (the app closing, or a test ending) while a host, its token or the selection
  was being written, the next step read the disposed provider and failed with `Cannot use the Ref of
  AsyncNotifierProvider<EnvironmentsController, EnvironmentsState> after it has been disposed`. A save stopped
  there, after the host list was written but before its token, so the new host came back next launch without its
  token and not selected; a removal kept the removed host's token. The same error came from naming a host after its
  first response (between a status load's map and its details), choosing a host, setting a token and adding the
  demo. Every write that has started now finishes, and only the on-screen update is dropped. Naming a host, or
  adding the demo, that has not started writing when the provider goes is dropped; the next response names the
  host again.

## [0.13.8] - 2026-11-14

### Fixed

- **A docs site made from `templates/library/` or `templates/site-hugo/` failed to build on Docsy 0.17 or newer.**
  Docsy 0.17 compiles its SCSS with Dart Sass, which Hugo runs as `sass` from the `PATH`, and the pinned
  `hugomods/hugo` image has none. The two Dockerfiles, and the `build` check of `templates/site-hugo/yggdrasil.yml`,
  now put the site's `node_modules/.bin` on the `PATH` after `npm ci`, and both READMEs say to add `sass-embedded`
  to the site's `package.json` as a dev dependency, as the existing docs sites did.

## [0.13.7] - 2026-11-14

### Fixed

- **A new catalog entry's Jenkins job appeared only after a second restart of the controller.** The job script
  of `platform/jenkins/controller/casc.yaml` runs early in Jenkins' startup, after Jenkins listed the job
  directories it will load, so it wrote the new job and Jenkins core then dropped it ("Cleaning up obsolete
  items deleted from the disk"): the directory was there, the job was not, until the next start. 0.13.6's
  nineteen new entries hit it. `scripts/platform.sh up` (and `update-plugins`) now waits for a new controller to
  finish starting and, when a job directory has no job, reloads its Configuration as Code, which registers it,
  printing `Jenkins loaded the new job <job>` for each. It only warns, and the platform stays up, when Jenkins
  does not answer within ten minutes (`YGG_JENKINS_START_TIMEOUT`) or a job still does not load.
- **docs/setup.md left out the bot accounts' access for a new repository on Forgejo.** Only moving from GitHub ran
  `migrate.py collaborators`, so a repository added later had no `jenkins` collaborator, and its first builds failed
  on `HTTP 403: user should have a permission to write to a repo`, as 0.13.6's nineteen did. "Adding things" now
  has that step for an application, and a new "A repository that is not deployed" with every step in order.

## [0.13.6] - 2026-11-13

### Added

- **Every repository has a pipeline: a `lint` check and, where there is something to build, a `build` check.**
  Nineteen repositories that had no Jenkins job are now `repositories` entries of the catalog (`rules: basic`,
  never deployed, nothing released): algorithm-practice, artur-rios, ballz, cli-utils, dotnet-tools, gui-challenges,
  the three Hugo themes, landing-page, maestro-cli, ml-accounting-reconciliation, personal-blog-comments,
  project-euler, project-template, python-dotnet-tools, sicp-exercises, tabnews and user-management-api.
  artur-rios, personal-blog-comments and sicp-exercises have only `lint`. Each repository's own `yggdrasil.yml`
  defines the checks, in a pull request of its own. The sites deployed with no checks (personal-blog,
  under-construction-template, file-tree-generator, tech-craftsmen-company-page) get `lint` and `build` (the
  Dockerfile's image, as a deploy builds it), and ai-coding-skills gets `lint`; their deploys are unchanged. Once
  this is on `main`, pull and restart Jenkins on the Linux DevOps Server so it creates the new jobs
  ([setup.md](docs/setup.md#where-jenkins-and-the-hosts-read-the-catalog)), and run
  `python3 scripts/rules.py <repository>` for each new entry ([setup.md](docs/setup.md#an-application), Apply).

## [0.13.5] - 2026-11-13

### Changed

- **The Jenkins controller's image carries the Dark Theme plugin** (`dark-theme` in
  `platform/jenkins/controller/plugins.txt`, and its dependency Theme Manager). Installed in the Jenkins UI, they were
  in Jenkins' volume only, where `ygg platform update-plugins` could not update them, and the UI kept offering
  Theme Manager's update. The controller also starts with `TRY_UPGRADE_IF_NO_MARKER=true`: a plugin installed in the
  UI has no `.version_from_image` marker, and without it the image leaves such a plugin alone, silently, even when it
  carries a newer version. `git pull` and `ygg platform update-plugins` on the DevOps Server build them into the image
  and, at the restart, upgrade the copies in the volume. [docs/cli.md](docs/cli.md#jenkins-plugins) says how to find
  any other plugin installed that way.

## [0.13.4] - 2026-11-13

### Fixed

- **`ygg platform update-plugins` could not update a plugin once it had been updated in the Jenkins UI.** At every
  start, the Jenkins image copies its plugins into Jenkins' volume, but it skips for good a plugin whose installed
  version moved past the one the image first put there (`SKIPPED … has been manually upgraded` in
  `/var/jenkins_home/copy_reference_file.log`): such a plugin stayed at the version picked in the UI, and the UI kept
  listing its update, whatever image `update-plugins` built. The controller now starts with
  `PLUGINS_FORCE_UPGRADE=true`, with which the image also upgrades such a plugin once it has a newer version (never
  downgrading one), as [docs/cli.md](docs/cli.md#jenkins-plugins) already said it did. `platform.sh up` on the DevOps
  Server recreates the controller with it, which restarts Jenkins: run it while no build runs. That restart upgrades
  the plugins the image has newer versions of; `update-plugins` afterwards brings any others to the latest.

## [0.13.3] - 2026-11-13

### Added

- **`ygg platform update-plugins`** (`scripts/platform.sh update-plugins`), on the Linux DevOps Server. `plugins.txt`
  names no versions, but `platform up` builds the controller from Docker's cache, so its plugins stayed as they were
  at the first build. The command rebuilds the image with the latest compatible plugins and prints which change.
  Then it puts Jenkins in quiet-down, waits until nothing blocks a restart, as Jenkins' safe restart does (pipelines
  pause and carry on after it; other builds finish first), and brings the platform up on the new image. `--now`
  skips the wait; with nothing to change, Jenkins keeps running. The controller's
  Dockerfile takes a `PLUGINS_REFRESHED` build argument for this, saved in `/etc/yggdrasil/jenkins-plugins-refreshed`
  and passed by every `up`, so a later `up` stays on the new plugins
  ([docs/cli.md](docs/cli.md#jenkins-plugins)).

### Changed

- **The console builds with Flutter 3.50.0** (Dart 3.14), from 3.47.4: the Jenkins check and the APK release
  (`ci/flutter-env.sh`), the web image (`console/Dockerfile`) and the GitHub workflows (`ci.yml`,
  `release-windows.yml`). Building it by hand needs Flutter 3.50.0 ([CONTRIBUTING.md](CONTRIBUTING.md)). Its
  Android build moves to the versions Flutter 3.50 requires (Android Gradle Plugin 9.3.1, Kotlin 2.4.20, Gradle
  9.5.0), and its widgets come from `package:material_ui`, which replaces Flutter's deprecated
  `package:flutter/material.dart`.
- **Renovate runs the `-full` image** (`renovate/renovate:44.181.0-full`), which comes with the package managers and
  toolchains it runs to update lockfiles. The default image downloads them on demand, several from GitHub releases,
  and without a GitHub token those lookups meet GitHub's anonymous rate limit: the tool is not found, the lockfile
  update fails ("Artifact update problem"), and the pull request changes the manifest only (Renovate's npm pull
  requests, for one). The image is several GB: pull it once as `renovate` before the next run
  ([docs/hosts.md](docs/hosts.md#renovate-the-daily-run)).

## [0.13.2] - 2026-11-11

### Fixed

- **The GitHub App credentials' migration notice.** `casc.github-app.yaml` and `casc.github-read.yaml` named the
  App's owner with the GitHub Branch Source plugin's deprecated `owner` field, which the plugin migrates at every
  start and then flags on the Jenkins UI ("Consider reconfiguring your existing GitHub App credentials"). They now
  set its replacement, `repositoryAccessStrategy` → `specificRepositories` with the same owner and no repository
  list, what that migration produced: tokens reach the same repositories with the same permissions as before.
  `git pull` and `platform.sh up` on the DevOps Server recreates the controller and clears it.
- **The library template's `ci/pack.sh` could count a test project as packable.** It told test projects apart
  with `printf "$text" | grep -q` under `pipefail`: when `grep` exited at its match before `printf` had finished
  writing, `printf` died of a broken pipe and the lookup read as no match, so a test project's package passed the
  release check. Seen once, on a loaded `ci` agent, as a failure of `test_templates`. It reads the text from a
  here-string now, and a test fails any script under `pipefail` that pipes `printf` or `echo` into `grep -q`.
  Libraries that copied `ci/pack.sh` from the template have the same line: change it there too.

## [0.13.1] - 2026-11-11

### Fixed

- **A pulled change to the controller's configuration reaches it.** The Jenkins controller reads its Configuration
  as Code, the Jenkinsfile and job scripts kept in Jenkins, `catalog.yaml` and `agents.groovy` only when it starts,
  from files mounted at fixed paths, so `platform.sh up` left it running on the old ones after a `git pull` that
  changed only them: 0.13.0's Content Security Policy setting was not applied. `platform.sh` now hashes those files
  into a label on the controller (`yggdrasil.jenkins-config-hash`), as it already did for Traefik's configuration and
  the credentials, and a changed file recreates the controller at the next `up`, which stops the builds running on
  it. A catalog change no longer needs `docker restart yggdrasil-jenkins-1`. `git pull` and `platform.sh up` on the
  DevOps Server applies it, and with it 0.13.0's CSP setting.

## [0.13.0] - 2026-11-11

### Security

- **Jenkins enforces its Content Security Policy.** `casc.yaml` sets `security.contentSecurityPolicy.enforce`, so
  browsers refuse inline scripts and other origins' resources on Jenkins' pages, which limits what a cross-site
  scripting flaw could do. Jenkins (2.539+) ships it off and shows a notice until an administrator chooses; none of
  the installed plugins is on Jenkins' list of plugins it breaks. `platform.sh up` on the DevOps Server applies it.

## [0.12.3] - 2026-11-11

### Changed

- **Jenkins on JDK 25.** The controller, deploy-agent and build-agent images move from their `-jdk21` builds to the
  `-jdk25` builds of the same versions (Jenkins 2.580.2 LTS, inbound-agent 3391.va_37fa_a_305d6d-6), ahead of Jenkins
  ending Java 21 support on or after 2027-09-30, which the controller now warns about. Renovate tracks the `-jdk25`
  agent tags. `platform.sh up` on the controller host rebuilds the images.

### Fixed

- **Configuration as Code's obsolete-format warning.** The shared library's retriever in `casc.forgejo.yaml` names
  the git plugin's source `gitSource`, its current symbol, instead of the obsolete `git`, which the Jenkins UI
  flagged. The source itself (`GitSCMSource`) is unchanged, so the library loads as before.

## [0.12.2] - 2026-11-11

### Changed

- **Jenkins 2.580.2 LTS.** The controller image moves from 2.580.1 to 2.580.2, a security release of the same
  baseline (Jetty 12.1.14, a newer ASM), still on JDK 21. `platform.sh up` on the controller host rebuilds it; the
  plugins resolve again to their latest compatible versions in that rebuild.

## [0.12.1] - 2026-11-11

### Added

- **Cerberus docs.** A `cerberus` system with its docs site, `cerberus-docs`, served at
  `docs.artur-rios.tech/cerberus-docs` and deployed to production from `main`, with its stack files from the site
  templates. `cerberus-api` and `cerberus-ui` stay repositories entries: nothing of theirs deploys yet.

## [0.12.0] - 2026-11-10

### Added

- **The catalog declares each system's icon and, for the three APIs, its detailed health report and the systems
  it depends on.** `icon` names the Material icon the console's system map shows for a system; `detailedHealth`
  and `integrations` (`{ system: <id> }` or `{ external: <name> }`, with the check's name in the report) draw the
  lines between systems and whether each works. See [docs/catalog.md](docs/catalog.md).

## [0.11.0] - 2026-11-10

### Changed

- **The console shows the systems as a map, one environment at a time.** An environment selector replaces the card
  per system: each system is a node with its catalog icon and status, a line joins the systems that depend on each
  other (or an external service) and shows whether the integration works, and selecting a node opens a panel with its
  applications. The console loads when it opens and when you press *Refresh now*, which also fetches the applications'
  detailed health reports (`POST /api/status/refresh`); *Auto-refresh* repeats it and is off by default. The offline
  demo and `console/tool/mock_status_server.dart` now show icons, integrations, a failing line and an API that does not
  answer, and the mock answers the refresh. See [docs/status-api.md](docs/status-api.md).

## [0.10.2] - 2026-11-09

### Added

- **`scripts/prune_release_branches.py` deletes the release branches Forgejo keeps.** Forgejo refuses to delete a
  protected branch, so every `release/x.y.z` stayed behind after its release and had to be removed by hand. The owner
  runs this instead (`--dry-run` to see what it would do). It deletes a branch only when no open pull request uses it,
  its tip is in `main` and a version tag contains it, lifting the `release/*` protection of that repository only for
  the deletion and putting it back.

## [0.10.1] - 2026-11-09

### Fixed

- **Jenkins stops at once when a GitHub Actions run ends without starting a job.** A run that GitHub ends early (an
  internal error, an invalid workflow) never creates its check, and `github.sh actions-status` took the missing check
  for one not started yet, so the build waited out `checksTimeout`, an hour by default. The check now fails straight
  away, with the run as its address and a log line that says to start the workflow again and then build again
  ([docs/setup.md](docs/setup.md#github-actions-and-the-skip)).
- **A GitHub-hosted release no longer passes or waits on a workflow that never ran.** `github.sh wait-checks` could
  report that every check passed while a workflow on the commit had ended without starting a job, or wait out its
  timeout when that workflow was the only one; it now fails at once. `github.sh publish-release` watched only the
  draft release, so a failed packaging run cost its two-hour wait; it now stops as soon as that run fails, and the
  draft stays private.
- **The test of the security signal job's heartbeat works with no signals to report.**
  [docs/hosts.md](docs/hosts.md#heimdalls-security-signals) said to stop Hermes for one run, which passes without
  proving anything when there are no new signals, because the job then never calls it. It now blanks a setting for one
  run, which always fails.

## [0.10.0] - 2026-11-09

### Added

- **Heimdall's security signal job runs on a schedule, and a failed run reaches a person.** `ygg install` adds, on the
  Application Server, a user timer of `ygg` that runs the job for production every fifteen minutes, on the `edge`
  network and in the API's volumes, through Hermes's `heimdall-signals` client. Each run sends its exit status, and
  nothing else, to a heartbeat monitor outside the machine, which mails its owner when a run fails or no ping arrives.
  `ygg check` reports the timer, the settings and the last run.
- **The personal page's contact form.** `stacks/personal-page.yml` hands the application's variables to the container,
  and `POST /api/contact` is limited per visitor to 3 requests at once and one more every 10 minutes, counted by the
  address Cloudflare reports, an IPv6 caller by its /56.

### Fixed

- **Heimdall's credential routes are limited per visitor behind Cloudflare.** The `heimdall-api-<environment>-auth-limit`
  middleware counted the connection's address, a Cloudflare edge address that unrelated users share. It now counts the
  visitor Cloudflare reports (`sourcecriterion.ipstrategy.depth=1`). [docs/hosts.md](docs/hosts.md#client-addresses) and
  [docs/dns.md](docs/dns.md#a7-optional-the-cloudflare-proxy) no longer say that trusting the header is enough. Applies
  to an environment once heimdall-api is redeployed there.
- **The docs no longer say heimdall-api's own limit always counts a Cloudflare address.** A release of heimdall-api
  that reads `HEIMDALL_CLOUDFLARE_PROXIED` counts the visitor there too, and logs the visitor's address.

### Upgrading

- Once a heimdall-api release that reads it reaches an environment behind Cloudflare, set
  `ygg vars set heimdall-api@<environment> HEIMDALL_CLOUDFLARE_PROXIED=true` and deploy. Until then its own limit and
  its request log keep using a Cloudflare address, as they do today.
- On a machine with no Cloudflare proxy in front, or with `CLOUDFLARE_PROXIED=false`, heimdall-api's next deploy puts
  every caller of its credential routes in one bucket of 10 a minute. Turn the proxy on first
  ([docs/dns.md, A7](docs/dns.md#a7-optional-the-cloudflare-proxy)).
- Heimdall's security signal job needs three things before its timer does anything useful, in this order: the
  `heimdall-signals` client in production's Hermes (hermes-api's Operations & Infrastructure Document), a check on a
  heartbeat monitor, and `/etc/yggdrasil/security-signals-production.env` filled in as `ygg`. Then `ygg install`.
  `docs/hosts.md`, "Heimdall's security signals", has each step. Until the settings are filled in every run fails and
  no ping is sent.
- A deploy of `personal-page` now needs its variables, as any application with an `env_file` does. Before this release
  reaches a host, set them for each of its environments (`ygg vars set personal-page@<environment> ...`), or its deploys
  fail. The running site is not affected.

## [0.9.12] - 2026-11-08

### Added

- **Hermes API.** `hermes-api` is in the catalog with no `host`, and `stacks/hermes-api.proxy.yml` joins the edge and
  telemetry networks with no Traefik labels and no published port: it is an internal service, one container per
  environment.

## [0.9.11] - 2026-11-03

### Added

- **A repository can copy files into another one on pushes to `main`.** A `sync` section in `yggdrasil.yml` names
  another repository of the catalog and the paths to copy (`{from, to}`), from the checkout or from the archives of
  the checks it lists in `inputs`. On a push to `main` whose checks all passed, the job of the repository's deciding
  entry replaces each `to` wholesale with its `from` and pushes one commit, `docs: sync <repository> <version>`,
  directly to the target's `main`. The target must be a basic repository (a `repositories` entry with
  `rules: basic`, or an application that only deploys on branches), whose `main` takes the publish account's
  direct pushes; `describe` refuses any other. An unchanged sync commits nothing. The files are gathered on the
  CI agent and pushed from the publish agent, where only `scripts/sync.py push` and git run with the write
  credential. A missing or empty `from`, a link or a nested `.git` fails the build of `main`, which then deploys
  nothing; a release already published stays as it is:
  [catalog.md, Copying files into another repository](docs/catalog.md#copying-files-into-another-repository-sync).

### Removed

- **The `heimdall-api-docs` application.** Heimdall's documentation moved to the heimdall-docs site, so heimdall-api's
  own docs site (`docs.artur-rios.tech/heimdall-api`) is retired: its catalog entry, `stacks/heimdall-api-docs.yml`
  and `stacks/heimdall-api-docs.proxy.yml` are gone, and no site builds a `docs.Dockerfile` now. `heimdall-api`'s own
  entry is unchanged. Every old address redirects permanently, page by page, to its page on heimdall-docs (the
  changelog and contributing pages to GitHub), sending anything unnamed to the API section's landing page: a page of
  the new site keeps its query string, and the two GitHub targets drop it. It is a Traefik file router,
  [heimdall-api-docs.yml](platform/traefik/dynamic/heimdall-api-docs.yml). The running site and its Jenkins job stay
  until you remove them, in this order, each step with its check:
  1. Merge heimdall-docs#7. Check that its pages are live: `curl -s -o /dev/null -w '%{http_code}\n'
     https://docs.artur-rios.tech/heimdall-docs/docs/api/requirements/documents/vision-document/` gives `200`.
  2. Release yggdrasil. Check that `main` has the release and holds `platform/traefik/dynamic/heimdall-api-docs.yml`.
  3. On the Application Server, as `ygg`, stop the site: `docker compose -p heimdall-api-docs-production down`.
     Confirm the project name with `docker compose ls` first. Check that `docker compose ls` no longer lists
     `heimdall-api-docs-production`. The site's images stay on the host; to free them (optional), remove the
     `<environment>-<version>` tags `deploy.sh` left:
     `docker image ls --format '{{.Repository}}:{{.Tag}}' heimdall-api-docs | xargs -r docker image rm`, and check
     that `docker image ls heimdall-api-docs` is empty.
  4. On the Application Server, as `ygg`, bring the update: `cd /opt/yggdrasil && git pull`, which brings the redirect
     file and the catalog without the entry. Traefik watches the folder, so the redirect applies at once. The status
     API mounts `catalog.yaml` as a single file and keeps the old one until it restarts, so run
     `docker restart yggdrasil-status-1`. Check the redirect with a GET, as a HEAD request gets a `308`:
     `curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' https://docs.artur-rios.tech/heimdall-api/docs/overview/`
     should give `301 https://docs.artur-rios.tech/heimdall-docs/docs/overview/`. The console no longer lists
     `heimdall-api-docs`.
  5. On the DevOps Server, as `ygg`, run `cd /opt/yggdrasil && git pull`, and `docker restart yggdrasil-status-1`
     where it runs the status API. The Jenkins controller reads that server's own `/opt/yggdrasil/catalog.yaml`, so
     pull it before the next step: a controller that restarts on the old catalog creates the job again. Check that
     `grep -c heimdall-api-docs /opt/yggdrasil/catalog.yaml` gives `0`.
  6. Delete the `heimdall-api-docs` job in Jenkins. The jobs are defined in the top-level `jobs:` of
     [casc.yaml](platform/jenkins/controller/casc.yaml), a Job DSL script that Jenkins runs when it starts and that
     has no `removedJobAction` (there is no seed job): it only creates the jobs it defines and never touches one it
     no longer defines, so the job stays in Jenkins until it is deleted by hand. A build of it before then fails
     cleanly, which is expected: its deploy finds no catalog entry. Check that the job is gone from Jenkins' list.
     Restarting the controller (`docker restart yggdrasil-jenkins-1`, on the DevOps Server) is optional, as it reads the
     catalog only when it starts; if you do, check that the job is still gone.

## [0.9.10] - 2026-11-02

### Added

- **artur-rios.com points to personal-page.** `artur-rios.com` and `www.artur-rios.com` redirect permanently, keeping
  the path, to `https://www.artur-rios.tech`: a Traefik file router,
  [artur-rios-com.yml](platform/traefik/dynamic/artur-rios-com.yml). `scripts/cloudflare_dns.py` makes the zone's
  records as it does the other two's. The Application Server serves the domain once it is in `EXTRA_DOMAINS`
  (`ygg vars set platform EXTRA_DOMAINS=artur-rios.tech,artur-rios.com`, then `platform.sh up`), after the zone is on
  Cloudflare and the token reaches it: [hosts.md, A domain that only redirects](docs/hosts.md#a-domain-that-only-redirects).

## [0.9.9] - 2026-11-01

### Fixed

- **Each Jenkins job shows its own name, this time.** 0.9.8 stopped setting the jobs' display name, but a
  multibranch job without one shows the name its source reports, which is the repository's, so `heimdall-api-docs`,
  the libraries' `-docs` jobs, `orpheus-docs` and `personal-lab-site` still looked like the job of their
  repository. The Job DSL now sets each job's display name to its name. Restart the controller after the update
  (`docker restart yggdrasil-jenkins-1`): Jenkins applies the Job DSL only when it starts.

## [0.9.8] - 2026-11-01

### Fixed

- **Each Jenkins job shows its own name.** Every job was shown under its repository's name, so two catalog entries
  that share a repository looked the same in Jenkins: `heimdall-api` and `heimdall-api-docs`, `orpheus` and
  `orpheus-docs`, `personal-lab` and `personal-lab-site`. A job now shows its name, the application's or the
  `repositories` entry's id, which is unique. The jobs keep their names, so their builds and webhooks are unchanged.
- **`migrate.py collaborators` adds `jenkins-ci` on a public repository.** It asked Forgejo's permission endpoint
  whether each bot was a collaborator, and on a public repository that endpoint answers `read` for anyone, so
  `jenkins-ci` (which is to have `read`) was reported `already read` and never added; `verify` then failed it as
  `not a collaborator`. It now reads the repository's list of collaborators first, as `verify` does. Run
  `collaborators` again to add the account.

## [0.9.7] - 2026-10-29

### Added

- **file-tree-generator is a site of its own.** The fork's React app was a sixth Vercel project, which the
  repository inventory missed. It is now the application `file-tree-generator` in the personal system, at
  `file-tree.artur-rios.tech`, deployed from `main`, and its stacks are
  `stacks/file-tree-generator.yml` and `.proxy.yml`, made from the site templates.

## [0.9.6] - 2026-10-29

### Fixed

- **The repositories' Jenkins credentials survive a restart.** The docs said to create `reportgenerator-license` and
  the signing keys in the Jenkins UI. But the controller replaces its whole list of system credentials with the
  configured ones at every start, so they were gone after the next `scripts/platform.sh up` that recreated it, and
  every check that binds them failed (`Could not find credentials entry with ID 'reportgenerator-license'`). They are
  now files: one per credential in the directory `JENKINS_CREDENTIALS_DIR` (`platform.env`) names, the file named by
  the id. `scripts/platform.sh` checks each file (a catalog id, not empty, no trailing newline, readable by the
  controller) with the new `scripts/jenkins_credentials.py`, and configures one secret text credential for each.
  Adding, removing or changing a file recreates the controller at the next `up`. How to write them:
  [hosts.md, Repository credentials](docs/hosts.md#repository-credentials).

## [0.9.5] - 2026-10-29

### Fixed

- **A site deploys without variables.** `deploy.sh` stops an application that has no variables in an environment,
  as never configured on that machine. Every static site (the docs sites, personal-page, personal-blog,
  personal-lab-site, under-construction-template, tech-craftsmen-company-page) reads none, so none of them could
  deploy: `heimdall-docs has no variables in production in the variables store`. An application whose Compose files
  read no variables of their own now deploys with none: no `env_file`, and no `${NAME}` but the ones `deploy.sh`
  sets. One that reads some (an API, heimdall-ui, github-readme-stats) is stopped as before.
- **A refused branch name is red in Jenkins.** The Branch policy stage posted `failure` to the forge but returned
  normally, so Jenkins drew it green, and the build failed with every stage green. It now marks its stage failed
  after posting the status, as a failed check does since 0.9.4. The checks still run, and the build fails once
  they have reported, as before.

## [0.9.4] - 2026-10-29

### Fixed

- **`ygg` no longer refuses a host's own environment now and then.** It checked whether a name was in a list with
  `printf '%s\n' <list> | grep -q`. Under pipefail that fails at random on a match: printf writes one line at a
  time, grep exits at the match, and printf's next line dies on a broken pipe. `ygg env`, `ygg deploy` and the
  others could then stop with "'homologation' (ENVIRONMENTS …) is not an environment in catalog.yaml", and the
  `platform` check failed three times on the CI agent while 0.9.4 was being prepared. host.sh now looks names up in bash
  (`in_list`), and a test keeps `printf | grep -q` out of the scripts.
- **A Flutter repository's check results are collected.** `flutter pub get` links each desktop plugin from the pub
  cache, outside the checkout (`<platform>/flutter/ephemeral/.plugin_symlinks`), and the pipeline refuses to collect
  anything from a checkout with a link that leads out of it: every Flutter repository's check (alexandria-ui,
  cerberus-ui, chimera, fortuna-ui, heimdall-ui, maestro, orpheus) ended unstable, its test results and archives not
  collected, and a release build's files would have been refused the same way. The pipeline's link guard now
  removes those generated directories first; a `.plugin_symlinks` that is itself a link, and every other link out,
  are refused as before.
- **The docs say what a missing check credential does.** moving-repositories.md and the library template said a
  check without `reportgenerator-license` falls back to the free report; Jenkins cannot start it at all (`Could not
  find credentials entry`), and a `renovate/*` build is refused a check with credentials.
- **A failed check is red in Jenkins.** Each check's `sh` returned its exit status, so nothing failed the check's
  parallel branch: Jenkins drew a failed check green, and only the build's end (`Failed: test`) and the forge's
  `failure` status said otherwise. After posting the status, a failed check now marks its branch failed, with the
  status's description as the reason. The build's result is untouched there: the other checks still run, and
  the build fails once all have reported, as before.
- **A repository whose name has a dot is checked.** The pipeline library refused any job name but an application's
  id (lowercase letters, digits and dashes), while `scripts/catalog.py` lets a `repositories` entry's id be its
  repository's name, dots included: every build of `reveal.js` failed in its first second with "is not a catalog
  id", before it posted any status, so its pull request never showed a check. The library now accepts a
  repository's name too, though never `.`, `..` or one starting with `-`.
- **Every GitHub Actions check the catalog names is copied.** A pull request's `actionsChecks` are reported as
  statuses, and the library refused a status name that started with anything but a letter or digit or had a comma
  in it. chimera's `.NET project evaluation (windows-latest)` stopped its build after four of its nine copied checks,
  which were left pending for good. A status name is now any printable ASCII up to 100 characters with no space at
  either end, and `scripts/catalog.py` validates `actionsChecks` with that same rule, so a name the pipeline could
  not report is a catalog error rather than a stuck pull request.

## [0.9.3] - 2026-10-27

### Fixed

- **The console's Repository links open the git server.** The status API built every application's `repository`
  as `https://github.com/<owner>/<repository>`, so on a Forgejo installation the console's Repository button
  opened the read-only GitHub copy. It now reads the catalog's `forge` block, as `scripts/catalog.py` does: Forgejo's
  `url` when there is one, `https://github.com` otherwise. The status API's contract is unchanged (still a string or
  `null`); its catalog errors no longer say GitHub where they mean the git server.
- **Ctrl-C at the menu's pause always returns to the menu.** After a command, "Enter to return to the menu"
  waited in `input()`, which a Ctrl-C ended through SIGINT; a SIGINT that came after the prompt but before
  `input()` was reading went unnoticed, and the pause waited on with Ctrl-C lost. On a busy machine that happened
  about one time in seven (and failed the TUI test in Jenkins). On a terminal the pause now reads keys with the
  terminal's signals off, switched before the prompt shows, as the menu itself does: Ctrl-C is a key, Enter and
  Ctrl-D return as before.
- **The socket proxies' live suite runs on a Jenkins agent.** Its fake Docker sockets live in the check's scratch
  directory, in the checkout, where the engine can mount them, and on an agent the checkout's path is long
  (`/home/ci/agent/workspace/<job>@<n>/app`): past the 107 bytes a Unix socket's path may have, every build's
  `platform` check stopped at `OSError: AF_UNIX path too long`. The fake binds through a short link in `/tmp`
  when the path is too long; the socket is still made where the engine mounts it. The suite's Traefik listens on
  8080: with no entry point it took :80, which a check may not bind even in its own container (the `ci` user's
  slice denies ports below 1024, docs/hosts.md), and it stopped at `bind: operation not permitted`. A client
  that does not get where the test waits for now fails with its own log and the requests its fake received, and
  Traefik waits up to 60 seconds, as Alloy does.
- **`catalog.yaml` has its `forge` and `mirror` blocks once.** Cutover step 5.9 had pasted both twice, identically,
  which YAML reads without a word (the last of two equal keys wins). A test now refuses a top-level key that is in
  the repository's catalog twice.

### Changed

- **yggdrasil is free and open source**, under the Artur Rios Attribution License (`LICENSE`): you may view, use,
  fork, modify and extend it, crediting the author. It was proprietary.
- **The docs name the two servers the Linux DevOps Server and the Linux Application Server**, defined in the
  README's Concepts, instead of "the dev machine", "the apps machine" and "the VPS": any Ubuntu 24.04 or 26.04
  LTS machine will do, rented, in a cloud, physical or at home. The roles keep their names (`dev`, `apps`), as
  does the deploy agent `vps`. The docs were reviewed for what the move to Forgejo and Jenkins made out of date;
  the README's overview diagram shows the two servers and the GitHub mirror, its Upgrading section links every
  upgrade note, and its note on the GitHub mirror is now at the end of Contributing.
- **The `platform` check runs the unit suite in parallel.** It took twenty minutes on its own, forty in Jenkins
  next to the other checks, most of it `test_machine` starting short processes one test after another.
  `scripts/run_tests.py` runs the same tests as `python3 -m unittest discover -s scripts`, with the same results,
  in chunks on up to eight workers (`-j`, or `YGG_TEST_WORKERS`); `ci/platform.sh` and CONTRIBUTING.md use it.
- **`machine check` starts far fewer processes.** A check asked `getent` for a user's uid or home over a thousand
  times, `sudo -n true` almost as often and `dpkg-query` once per package. Within one check (which adds no user,
  installs nothing and does not change sudo), each is now asked once, when it starts, and forgotten when it ends;
  `passwd_field` splits the entry itself instead of with `cut`. Outside a check, and for anything a listing does not
  hold, the system is asked as before. One check test went from 13 to 7.5 seconds; with the parallel runner the
  whole unit suite takes about two minutes instead of twenty.
- **setup.md explains the 403 at the end of every build.** The Gitea plugin posts a build status of its own with
  the read-only `forge-read` token, Forgejo refuses it, and the log ends with `Could not send notifications ...
  HTTP 403/Forbidden`. It is harmless (the pipeline posts the statuses that count with `forge-write`) and the plugin
  has no switch to stop it: [Forgejo details worth knowing](docs/setup.md#forgejo-details-worth-knowing).

## [0.9.2] - 2026-10-27

### Fixed

- **The unit suite passes on `main` again.** Cutover step 5.9 put the `forge` and `mirror` blocks in `main`'s
  `catalog.yaml` only, and twelve tests assumed this repository's catalog is a GitHub one: `test_catalog` said so,
  and `test_platform` added its scenarios' blocks on top of the real catalog. Every build of `main` failed its
  `platform` check, while every branch of `develop` passed. `develop` now has `main`'s catalog as it is, the
  platform tests start from a copy without the forge and mirror blocks, and the catalog test asserts Forgejo
  mirrored to the owner. (`main`'s catalog has each block twice, identically; that is left for a later change, so
  the next release merges cleanly.)

## [0.9.1] - 2026-10-26

### Fixed

- **Forgejo Actions is off.** Jenkins runs every check, but Forgejo's own Actions was on by default. It ran each
  repository's `.github/workflows` (Forgejo reads them when there is no `.forgejo/workflows`), and with no runner
  those jobs sat on every pull request as "Waiting for a runner with the following label: ubuntu-latest". The
  `forgejo` service of `platform/compose.yml` now sets `FORGEJO__actions__ENABLED=false`. It takes effect when the
  container is recreated (`ygg platform up`).
- **The `renovate` token's scopes.** The docs and `env/renovate.env.example` asked for `write:repository` and
  `write:issue` only, and Renovate stopped at once with `Authentication failure`: it asks Forgejo who it is when
  it starts, and Forgejo answers that only to a token with `read:user`. The token now has `read:user` and
  `read:organization` as well, as Renovate's docs for Forgejo ask, and setup.md 9.9 shows how to check a token's
  scopes without printing it. An installation with the old token makes a new one (setup.md 9.7) and puts it in
  `renovate.env`.
- **The Jenkins tokens' scopes.** setup.md 9.7 gave the `jenkins` token `write:repository` and the `jenkins-ci` token
  `read:repository` only. When Jenkins scans a repository, its Gitea plugin looks the owner up, which Forgejo answers
  only to a token with `read:user` and `read:organization`: every scan failed with `HTTP 403/Forbidden`, the jobs
  found no pull requests, and no pull request got a status from Jenkins. Both tokens now have both scopes, and 9.7
  shows how to check a token file without printing it. An installation with the old tokens makes new ones (9.7),
  writes them to `forge-write-token` and `forge-read-token`, restarts the controller and scans the jobs again.
- **The console check's APK is collected again.** `flutter pub get` links each plugin of the console's Windows build
  from the pub cache, outside the checkout (`console/windows/flutter/ephemeral/.plugin_symlinks`), and Jenkins refuses
  to collect anything from a checkout with a link that leads out of it: every build stopped at `a link in the
  checkout leads outside it (exit 3); nothing of console is collected` and was unstable, without the APK.
  `ci/console.sh` now deletes that generated folder when it ends, whether the check passed or failed;
  `scripts/test_ci_console.py` runs it with a fake Flutter to prove no such link is left.

## [0.9.0] - 2026-10-26

### Added

- **Templates for the sites and the libraries.** `templates/site-static/`, `site-hugo/`, `site-vite/`,
  `site-next-static/`, `site-next-server/` and `site-node-api/` (a Dockerfile, a `yggdrasil.yml` and a README each),
  `templates/library/` (`ci/test.sh`, `ci/coverage.sh`, `ci/pack.sh` and the docs site's Dockerfile, in place of a
  library's three workflows) and the stack files `templates/stacks/site.yml`, `site.proxy.yml`,
  `site-path.proxy.yml` and `site-apex-redirect.proxy.yml`. The images are pinned by version and digest
  (static-web-server, Node, Hugo, the .NET SDK); the sites listen on port 8080 as a non-root user and answer
  `/healthz`. `renovate/default.json` is the shared Renovate preset (nuget, npm, github-actions, docker, and the
  pinned images of `yggdrasil.yml`). `scripts/test_templates.py` tests them, and with `YGG_TEMPLATE_TESTS=1` builds
  each site around a sample and probes it. See [docs/catalog.md](docs/catalog.md#templates-for-repositories).
- **The guide to moving each repository**, [docs/moving-repositories.md](docs/moving-repositories.md): after the
  cutover, how to land the `feature/move-to-forgejo` branch prepared for each of 38 repositories (the table gives every
  head): push it to Forgejo, open the pull request, read Jenkins' results and merge with the owner's override, make
  the first release, publish or site deploy, switch GitHub Pages or Vercel off and drop `--skip-caa artur-rios.tech`,
  and tick [docs/migration-checklist.md](docs/migration-checklist.md). It lists what each repository needs from the
  owner (credentials, variables, tags, files to delete) and what the plan left undone. The checklist now records every
  prepared branch, maps github-readme-stats' workflows (its `test` job is the check `test`, the rest is upstream
  automation, dropped) and gives a reason for each of the 24 repositories without a branch.
  `scripts/repo_inventory.py` no longer lists a linked worktree (yggdrasil's own move branch) as a repository.

### Changed

- **yggdrasil lives at [git.techcraftsmen.net/artur-rios/yggdrasil](https://git.techcraftsmen.net/artur-rios/yggdrasil)**,
  with [github.com/artur-rios/yggdrasil](https://github.com/artur-rios/yggdrasil) as its read-only mirror, and its own
  CI and releases run on its pipeline: `yggdrasil.yml` declares the checks `status`, `console` and `platform`
  (`ci/*.sh`) and the release (the APK built by Jenkins, the Windows installer by `release-windows.yml` on the
  mirror). `ci.yml` keeps only `Console (Windows)`; `pipeline-live.yml` is the manual live suite; the Branch Policy
  workflow and Dependabot are gone (Renovate, `renovate.json`). A fork releases by pushing an annotated `v*` tag
  ([CONTRIBUTING.md](CONTRIBUTING.md#releasing)).

- **The cutover converts the old VPS in place.** [docs/cutover.md](docs/cutover.md) no longer rents a fresh apps
  machine: only the dev machine is new, and the old VPS becomes the apps machine during the window, as
  [docs/hosts.md](docs/hosts.md#9-upgrading-a-host-from-rootful-docker) section 9 describes. Section 3 now only reads
  the server days before (Ubuntu 24.04 or 26.04, the old VPS's being 26.04.1, which the dev machine, rented on
  26.04 too, proves before the window; `sudo` and the admin's key, the owners, the firewall, its PostgreSQL, cron
  jobs and timers, the room for the archives, the dumps and the backups until the clean-up) and keeps a record of it.
  **The databases move too**: heimdall-api's and fortuna-api's six databases leave the PostgreSQL on the host, which
  a rootless engine's containers cannot reach, for the stacks' `db` containers. Section 0 records their roles,
  owners and whole connection strings; the rehearsal archives one volume read-only from the rootful engine and
  restores one database, both on the dev machine's rootless engine; the window archives every volume and
  `/etc/yggdrasil` into `/srv/migration` with `volumes.sh`, dumps the roles and each database (`pg_dump`, a custom
  and a plain copy), checks every archive and dump against its checksum, copies them off the server, runs `ygg
  install --role apps`, hands the settings to `ygg`, changes the platform's settings in the variables store,
  restores the volumes into `ygg`'s engine, restores each database into a labelled `<application>-<environment>_db`
  volume through a temporary container with only its own roles and compares it with the plain dump, sets
  `DB_HOST=db` (and `Host=db` in a whole connection string) and a new `DB_SUPERUSER_PASSWORD`, turns Cloudflare's
  proxy on for the names that stay on the same address and sets up the backups, the six databases' dumps included.
  The rollback reverses each change of the install (rootful Docker unmasked, the `docker` group, the checkout at
  `v0.7.4`, the copy of `/etc/yggdrasil`, which brings `DB_HOST=host.docker.internal` back, the firewall rule),
  points `jenkins.` back in every rollback, carries production's writes back into the host's PostgreSQL or states
  that they are let go, and says what it cannot undo; the clean-up switches the host's PostgreSQL off, then deletes
  the archives, the rootful engine's data and the PostgreSQL packages once the apps machine has run a release. The
  window is now estimated at 4 to 8 hours. Since `main` stays `v0.8.0` until the window's 0.9.0, whose installer
  refuses 26.04, the dev machine (2.1) and the window (5.5) run `ygg install` from `<installer commit>`, the merge of
  this change on `develop`, then put the checkout back on `main`; homologation is deployed by hand at its recorded
  versions, as production is.
- **`backup.sh` backs up the variables store.** The new item `vars` takes a consistent copy of the machine's store and
  its key (`ygg vars backup`) into `vars.tar.gz` every night, and sends it to the other machine with the other
  backups: until now the store, with every application's secrets, had no copy off the machine.
  [docs/hosts.md](docs/hosts.md#7-backups-and-restore) says how to restore it, and the cutover's `backup.conf`
  (5.21) has it on both machines.
- **`backup.sh` dumps a stopped database too.** A `postgres <container> <user>` item whose container is stopped (an
  on-demand environment's database, most nights) failed, since `docker exec` cannot reach it. The container is now
  started for the dump, alone, waited for over TCP (60 seconds, `BACKUP_POSTGRES_START_WAIT`) and stopped again;
  one that never accepts connections fails the item and is stopped again too. Only an exited or created container
  is started: one that is restarting, paused or dead fails its item, since starting and stopping it would mark it
  stopped by hand and `restart: unless-stopped` would no longer bring it back. It stays up when another container
  of its Compose project runs by the end of the dump (a deploy or `ygg env start` meanwhile), and a run that is
  interrupted stops it on the way out.
- **The `dev` and `apps` roles install on Ubuntu 26.04 LTS too.** `ygg install --role dev|apps` accepted Ubuntu
  24.04 only; it now accepts 24.04 and 26.04 (`MACHINE_UBUNTU_VERSIONS` in `scripts/machine.sh`), and `ygg check`
  no longer warns about 26.04. Docker's apt repository was already picked by the release's codename.
- **heimdall-api and fortuna-api run their own PostgreSQL.** `stacks/heimdall-api.proxy.yml` and
  `stacks/fortuna-api.proxy.yml` add a `db` service (`postgres:18.6`, pinned by digest, its data in the volume
  `<application>-<environment>_db`) on the project's own network only, which the API waits for and reaches as
  `DB_HOST=db`; the image's superuser has the new variable `DB_SUPERUSER_PASSWORD`. A PostgreSQL on the host is no
  longer assumed: a rootless engine's containers cannot reach one. The env file examples say `DB_HOST=db`.
  **Upgrading:** an installation whose APIs use a PostgreSQL on the host moves each database first, into its
  `<application>-<environment>_db` volume ([docs/cutover.md](docs/cutover.md) 5.4 and 5.6a, or the new-environment
  steps of [the example's README](docs/examples/docker-desktop-and-vps/README.md#postgresql) with a restore in
  place of `new-deployment.sql`), then sets `DB_SUPERUSER_PASSWORD` (the one that volume was initialised with) and
  `DB_HOST=db`, then deploys. A deploy before the move fails on the missing `DB_SUPERUSER_PASSWORD`, and one with it
  set but no move initialises an empty database beside the old one, which the API then migrates and runs on.
- **The status API reports each application's real address.** `url` is now
  `https://<host><hostSuffix>.<domain><path>`: the application's own `domain` (else `YGGDRASIL_DOMAIN`) and `path`,
  and the bare domain for an `apex` site without a `host`, as `scripts/catalog.py public-host` and `public-path`
  form it for `deploy.sh`; the console links to it unchanged. A platform component stays
  `https://<host>.<YGGDRASIL_DOMAIN>`. The status API now refuses a catalog whose `domain`, `path` or `apex` is
  invalid, as `catalog.py validate` does. The contract stays version 2
  ([docs/status-api.md](docs/status-api.md)).
- **`scripts/deploy.sh` exports `GIT_COMMIT`**, the whole SHA of the checkout being deployed (it already exported
  `YGG_ENVIRONMENT`), so a stack passes both to a build in `build.args`, as the site templates' `site.yml` does:
  they replace Vercel's `VERCEL_GIT_COMMIT_SHA` and `VERCEL_ENV`.
- The Renovate documentation (docs/catalog.md, docs/setup.md 9.9,
  `scripts/renovate.sh`, `renovate/default.json`) says that Renovate targets `develop` and that a repository on `main`
  or `master` overrides `baseBranchPatterns` in its own `renovate.json`.
- **The branch policy passes for a repository under the `basic` rules.** A site deployed on pushes to `main`, a fork or
  a `repositories` entry with `rules: basic` has no release model, so its pull requests no longer report
  `branch-policy` failed (it demanded `release/x.y.z` into `main` of a repository that has no `develop`): the status
  says `basic: nothing to check`, and neither `scripts/branch-policy.sh` nor the file's own `branchPolicy` runs.
  `pipeline_config.py describe` adds `rules` to the entry (`catalog.py`'s new `repository_model`, which
  `scripts/rules.py` uses too).
- [docs/cutover.md](docs/cutover.md) has a new step, 5.8a, between 5.8 and 5.9: this plan and yggdrasil's own move
  branch go onto `develop`, yggdrasil is released (a `release/x.y.z` pull request into `main`, then an annotated
  `v<x.y.z>` tag) and the controller's `YGGDRASIL_LIBRARY_VERSION` is set to that tag, so that `main` has the catalog 5.9
  extends and the controller has this pipeline. That release is 0.9.0; 2.3 starts the controller on `v0.8.0` for the
  dry runs, and rollback step 6 pins the old controller's library to `v0.7.4` again.

### Fixed

- **The rootless engines start on Ubuntu 26.04.** 26.04's `apparmor` package ships its own profile for
  rootlesskit, `/etc/apparmor.d/rootlesskit`, and `ygg install` wrote a second one for the same program. AppArmor
  applied neither (`conflicting profile attachments`), and each engine's setup failed with `fork/exec
  /proc/self/exe: permission denied`. Where the system ships that profile, the install now writes none, and
  unloads and deletes the one an earlier install wrote; `ygg check` reports the system's profile.
- **A check's Testcontainers reaches the containers it starts.** A `docker: true` check was told
  `TESTCONTAINERS_HOST_OVERRIDE` = its container's default gateway (`172.17.0.1`), but the rootless engines' `slirp4netns`
  port driver opens a published port on the host only, so the gateway refused it, and `scripts/prove-machine.sh dev`
  failed its `testcontainers` proof. `scripts/agent.sh` now hands each build agent the host's own primary IPv4
  address (the source of its route to the internet, `host_published_address` in `scripts/docker-engine.sh`), or the
  `TESTCONTAINERS_HOST_OVERRIDE` of the user's `agent.env` when it sets one; `platform/build-agent.yml` passes it to the
  agent and `scripts/run-check.sh` to the check, falling back to the gateway when it is empty. The proof gives its
  client container the same value and names the address. **An agent started before this has no value: run
  `ygg agent up --user ci` and `ygg agent up --user release` again.**

## [0.8.0] - 2026-10-25

### Added

- **One interface to the git server, for Forgejo and GitHub.** `scripts/forge.sh` has the commands a release needs
  (set and read statuses, merge, tag, create, upload and publish releases, delete a branch) and does them on
  whichever server the catalog's `forge.type` names; `scripts/github.sh` now keeps only the GitHub Actions
  commands (`wait-checks` and the release-artifacts workflow) and calls it for the rest, with the same commands
  and arguments, and the same output on stdout, so the Jenkins pipeline is unchanged. What differs: its error
  lines start `forge:`, `delete-branch`'s "already deleted" note goes to stderr, and `merge-pr` and `release`
  fail when GitHub's answer has no merge commit or release address (before, they printed `null`). On Forgejo
  `merge-pr` waits while Forgejo says "try again later", and `delete-branch` leaves a protected branch alone
  (exit 3: every `release/x.y.z` is kept, the owner deletes them by hand). See
  [docs/setup.md](docs/setup.md#the-git-server-commands).
- **`scripts/rules.py`** applies the branching model to every repository of the catalog, on GitHub (rulesets) or
  Forgejo (settings, branch and tag protections, `yggdrasil.yml` and the `Jenkinsfile` as protected files on
  `develop`, so only the owner merges a change to what Jenkins runs (Renovate's image bumps there too), and Jenkins'
  webhook), with `--dry-run`. `github/rulesets.py` is now a shim that says it moved and runs it. Forgejo needs
  `FORGE_TOKEN`, and `FORGE_JENKINS_URL` with `FORGE_WEBHOOK_SECRET` for webhooks; the users it names must have
  write access to the repository, or Forgejo drops them (the script warns). On Forgejo it deletes nothing, and on
  GitHub only a ruleset named `default`, as `github/rulesets.py` did; a protection the model no longer has is
  noted. [docs/setup.md](docs/setup.md#12-apply-the-branch-rules) step 12 lists what each
  server gets. On Forgejo, the user who creates the version tags can also move and delete them: an accepted gap,
  which the `tag-check` job detects (below). With a `mirror`, every repository's GitHub copy gets the ruleset
  **`mirror tags`** (update and deletion, no bypass, administrators included; nothing on the copy's branches or
  settings), so the copies keep the tags as released and are what a moved or deleted Forgejo tag is repaired
  from; that needs a GitHub token with administration of the copies, and without one the Forgejo rules are still
  applied and the run exits 1. A copy GitHub refuses (one the push mirror has not made yet, a private copy on a
  free plan) is reported and skipped: the other repositories are still applied and the run exits 1 at the end. A
  mirror push that would move or delete a version tag is refused, and Forgejo shows the mirror sync failing:
  intended.
- **Catalog fields for the git server:** `forge` (`type` `forgejo` or `github`, `url`, `jenkinsUser`, `developers`;
  a catalog without it is GitHub), `mirror` (Forgejo to GitHub), `repositories` (libraries, CI-only repositories and
  yggdrasil itself, with `release`, `tags`, `rules`, `checks`, `actionsChecks`, `credentials`) and, on applications,
  `actionsChecks` (GitHub Actions jobs to require on `develop`), `domain`, `path` and `apex` (for the site routing
  to come). `catalog.py` reads them with `forge`, `mirror`, `repositories` and `repository-entry`.
  [docs/catalog.md](docs/catalog.md).
- `scripts/test_forgejo_live.py` runs forge.sh and rules.py against the pinned Forgejo in a container
  (`YGG_FORGEJO_TESTS=1`; CI runs it) and proves the protections hold.
- **Two machine roles.** `ygg check` and `ygg install` take `--role dev|apps|workstation`. `dev` and `apps` set up an
  Ubuntu 24.04 server: the service users (`ygg` on both; `ci`, `release`, `renovate` and `dev` on the dev machine),
  a rootless Docker engine for each, the system settings they need, SSH hardening that is verified against what
  sshd really runs (`00-yggdrasil.conf`), the firewall, unattended upgrades and the nightly backup timer. The apps
  machine's firewall opens 80 and 443 to Cloudflare's address ranges only, and `ygg check` compares it with
  Cloudflare's current list. `workstation`, the default on a machine with no role file, keeps the earlier behavior.
  The firewall fails closed (SSH in, incoming denied by default, even when Cloudflare's list can't be fetched), and
  `check` reports any rule that lets everyone in that `install` didn't make. On the dev machine `ci`, `release`,
  `renovate` and `dev` cannot bind ports below 1024, and `check` proves that no service user reaches `ygg`'s engine or
  secrets (nor `ci` the release agent's). `install` asks for the sudo password first, runs only from
  `/opt/yggdrasil`, and writes the role file before its first change. `check` shows whether backups work:
  `backup.conf`, the last run's result and the newest day's age. dns.md and hosts.md add a `CAA` record per zone
  (Let's Encrypt, DNS-01 only).
  [docs/hosts.md](docs/hosts.md) (new) explains the two machines, their users, every file the installer writes, the
  credentials and the backups; [docs/setup.md](docs/setup.md) step 8 explains each part of the install and the
  commands to do it by hand.
- **Forgejo** as a platform service, on its own profile (`forge`): `codeberg.org/forgejo/forgejo:16.0.6-rootless`,
  pinned by digest, at `git.<DOMAIN>`, git over SSH on port `FORGEJO_SSH_PORT` (2222), SQLite in the
  `yggdrasil_forgejo-data` volume, registration closed and sign-in required to view anything. The first account is
  made from the command line (setup.md 9.6).
- **Build agents** for the `ci` and `release` users: `platform/build-agent.yml` and `ygg agent up|down|ps|logs --user
  ci|release`, each on its user's own engine, configured by `/etc/yggdrasil-<user>/agent.env`
  (`env/agent.env.example`).
- **Backups**: `ygg backup run|list` and a systemd user timer (03:30) dump Forgejo, volumes and PostgreSQL databases
  into `~/backups` and send them to the other machine over SSH with a key restricted to `rrsync`. Configured in
  `backup.conf` (`env/backup.conf.example`); `ygg install` does not write it. Each item's newest good dump is kept
  even beyond `BACKUP_KEEP`, and `ygg backup list` says whether the newest day is complete. Restore steps are in
  [docs/hosts.md](docs/hosts.md#7-backups-and-restore).
- **Several domains on one machine** (`EXTRA_DOMAINS` in `platform.env`, each with its own wildcard certificate) and
  **Cloudflare in front** (`CLOUDFLARE_PROXIED`): Traefik trusts the forwarded client address from Cloudflare's ranges
  only, from `<secrets>/cloudflare-ips`, which `ygg install --role apps` writes. Traefik's static configuration is now a
  file rendered by `scripts/traefik_config.py` into `<secrets>/traefik.yml` (kept there, so Traefik starts again
  after a reboot); the settings are the same. Only `platform.sh up` replaces it (the other commands render a
  throwaway copy), and `platform.sh` now refuses to run as root: a root-owned `traefik.yml` is one the rootless
  Traefik can't read at its next start. Run it as the platform's user (`ygg`).
- **`PLATFORM_HOST_SUFFIX`** (optional, empty by default) in `platform.env`: put after `traefik` and `grafana` in
  the names of the Traefik dashboard and Grafana (and Grafana's root URL). The dev machine sets `-dev`, so it serves
  `traefik-dev.<DOMAIN>` and `grafana-dev.<DOMAIN>` instead of claiming the apps machine's `traefik.` and `grafana.`
  under the same domain; they need DNS-only records to the dev machine. Unset, nothing changes.
- A machine without the `apps` profile (the dev machine) has Prometheus read a written-out list of the platform's own
  targets (`platform/prometheus/prometheus-static.yml`).
- **The pipeline in Jenkins.** A repository describes its checks and releases in a `yggdrasil.yml` (data: images,
  commands, globs and the names of credentials; reference in [docs/catalog.md](docs/catalog.md#repository-pipeline-file)),
  and Jenkins runs them on two build agents of their own: `ci` (4 executors) for the branch policy and the checks,
  each reported as a commit status (`pending`, then `success` or `failure`) and reused for a commit only when
  `forge.jenkinsUser` already set it, and `release` (1 executor) for release files. `deploy.inputs` hands a check's
  archive to an image build. A push deploys only if its checks passed, and the commit they saw. A repository without
  the file deploys and releases as before. How it all fits, what happens on each push, pull request and tag, and the
  accepted risks: [docs/setup.md, The pipeline](docs/setup.md#the-pipeline).
- **Releases from Jenkins**: after the merge and the tag, `release.build` builds the files on the release agent
  (with only the credentials the catalog entry's new `releaseCredentials` allows: never its checks' `credentials`,
  since a check runs any branch's code),
  `release.windows` has GitHub Actions build the Windows ones, `release.validate` checks them (pass or fail; it cannot
  change them), and `scripts/publish-release.sh` uploads and checks them on a draft release on Forgejo and, with
  a `mirror`, on GitHub, then publishes Forgejo's and GitHub's last. The notes are the version's `CHANGELOG.md`
  section, else the titles of the merged pull requests (`scripts/release_notes.py`). If the GitHub Actions
  checks (`actionsChecks`: Windows, macOS) don't finish, Jenkins asks **Deploy without GitHub Actions checks**; after
  it the release goes out on Forgejo only (`GitHub copy pending`, the build unstable). The jobs **`release-resume`**
  (finishes a release from its tag: after a failure past the merge, to make the GitHub copy, for a tag never built)
  and **`actions-release`** (attaches Windows files later) are started by hand with `REPOSITORY` and `TAG`;
  `release-resume` also takes `COMMIT`, for a release merged but never tagged: it tags the merge commit (only when
  it is that release's merge on `main`'s first-parent line), since only Jenkins may create an application's `v*`
  tags.
- **The `tag-check` job**: every day (cron `H 4 * * *`) and by hand, on the `ci` agent with the read credential
  only, it checks that every published release of every catalog entry that releases still has its tag on the
  commit it was released from (`forge.sh release-tags`, new: each published release's tag and target, and
  `tag-sha`). A tag that moved or was deleted fails the build, named `MOVED` or `DELETED` at the end of the log,
  the count in the build's description; a release that names a branch, not a commit, is logged as an unknown
  target. A deleted tag's release becomes a draft (Forgejo, GitHub), which the read credential cannot see, so
  each run archives the releases it knows of (`release-tags.tsv`) and the next checks those too. Its optional
  `FORGET` parameter (`<repository> <tag>` a line, checked before anything runs) drops releases deleted on
  purpose from that record. [docs/setup.md](docs/setup.md#version-tags-tag-check-and-repairs) says how to read it and how to repair a
  tag from its GitHub copy. Its script, `jenkins/tag-check.groovy`, is mounted by `platform/compose.yml` like the
  other jobs'.
- **Owner-tagged releases and NuGet**: a `repositories` entry with `release: owner-tag` is released by the owner's
  tag on `main` (tag with `git tag -a`: Jenkins builds only tags at most a day old and dates a lightweight tag by its
  commit). `publish.nuget` packs a library's packages with no credential, then `scripts/nuget-push.sh` pushes them
  (`--skip-duplicate`) with the Jenkins credential `nuget-api-key`, bound only there (`NUGET_API_KEY_FILE`).
- **Renovate**: `scripts/renovate.sh run`, a daily systemd user timer of the `renovate` user (05:00), in its own
  rootless engine, against the catalog's repositories only, on Forgejo. Its branches are `renovate/*`; a repository with
  no Renovate configuration of its own is skipped. Settings in `/etc/yggdrasil-renovate/renovate.env`
  (`env/renovate.env.example`). Run it once by hand first ([docs/setup.md, 9.9](docs/setup.md#99-renovate)).
- **Settings for the pipeline** in `platform.env`: `YGGDRASIL_LIBRARY_VERSION` (required with the `jenkins` profile: a
  yggdrasil release tag of your fork, the version of `jenkins/library/` every pipeline loads), `CI_AGENT_WORKDIR` and
  `RELEASE_AGENT_WORKDIR` (required with it: each the `YGG_AGENT_WORKDIR` of that agent's `agent.env`),
  `FORGE_WRITE_TOKEN_FILE`, `FORGE_READ_TOKEN_FILE` and `FORGE_WEBHOOK_SECRET_FILE` (required on Forgejo),
  `GITHUB_READ_APP_ID` and `GITHUB_READ_APP_KEY_FILE` (optional, GitHub: a read-only App for the CI agent) and
  `NUGET_API_KEY_FILE` (optional). `scripts/platform.sh` chooses the Configuration as Code files the controller
  reads (`casc.yaml`, `casc.forgejo.yaml` or `casc.github.yaml`, and `casc.github-app.yaml`, `casc.github-read.yaml`,
  `casc.nuget.yaml` where they apply) from the catalog's `forge` and `mirror` and these settings.
  [docs/setup.md, 9.2 to 9.9](docs/setup.md#92-the-env-files-first-pass).
- **Sites**: `deploy.sh` exports `YGG_PUBLIC_HOST` and `YGG_PUBLIC_PATH` from the catalog's `host`, `domain`, `path`
  and `apex` (`catalog.py public-host` and `public-path`); the deploy agent gets the platform's `DOMAIN` as `YGG_DOMAIN`.
  An `apex` site without a `host` is on the bare domain in every environment, so deploy it to one environment.
- `scripts/test_jenkins_live.py` runs the pipeline against a real Jenkins controller, its agents and Forgejo
  (`YGG_JENKINS_TESTS=1`; CI job `pipeline-live`, by hand only). The GitHub paths and rootless Docker are not proven by it.
- **The cutover runbook**, [docs/cutover.md](docs/cutover.md): the move from one rootful VPS that deploys from GitHub
  to the two rootless machines, with Forgejo as the git server and GitHub as a push-mirrored copy. In order, each
  step with its commands, what success looks like and how to back out: Cloudflare (both zones, the token, SSL Full
  (strict) and the cache rule by hand, the records), the dev and apps machines, a rehearsal (one import, one mirror,
  the volumes compared, one database volume carried and started), the maintenance window (the volumes, the DNS switch, the repositories: `inventory`,
  `import`, `prepare-github`, `mirrors`, `collaborators`, `rules.py`, `verify` as the gate), what can and cannot be
  rolled back at each point, the clean-up, and the checks left to the owner. It drives the tools made for the move:
  `scripts/migrate.py` (the repositories, idempotent, with `--dry-run`; `mirrors` refuses a repository whose first
  `--mirror` push would delete or move a branch or tag only GitHub has, unless `--allow-prune`),
  `scripts/cloudflare_dns.py` (the records of both zones), `scripts/volumes.sh` (Docker volumes carried from a rootful engine to a rootless one, checked by size
  and SHA-256) and `scripts/prove-machine.sh` (the rootless setup proved on a real machine). The Forgejo token for
  the move needs `read:user` besides `write:repository`: `migrate.py collaborators` looks the bot accounts up, and
  Forgejo refuses that to a token without it. [docs/hosts.md](docs/hosts.md)'s restore and upgrade steps now run the
  pinned `busybox` image that `backup.sh` and `volumes.sh` use, not whatever `busybox` is current.

### Changed

- **The rules are applied by `python3 scripts/rules.py`** (replaces `python3 github/rulesets.py`, which still
  works and runs it). On a GitHub installation it changes what the rulesets require: on `develop` and `main`,
  `branch-policy` and the `checks` stay required but are bound to no app (any status of that name satisfies
  them; until now only GitHub Actions' could), because Jenkins is to report them (plan 3); the new
  `actionsChecks` (applications and repositories) are required, bound to GitHub Actions, on `develop` only, so a
  job moved there from `checks` is no longer required on `main`. **An existing GitHub installation should run the
  rules for a repository only once it has adopted `yggdrasil.yml`**, so that Jenkins reports those contexts: until
  then its rulesets stay as they are. GitHub cannot restrict who may merge one file, so the `Jenkinsfile`
  protection is Forgejo's only.
  [docs/setup.md](docs/setup.md#an-existing-github-installation).
- **Breaking, GitHub: nobody can move or delete a version tag any more, the owner included.** The `release tags`
  ruleset loses its administrator bypass. An owner-tagged repository's creation rule moves out of it into a new
  ruleset, `release tag creation`, which administrators bypass, so the owner still creates those tags. To fix a
  wrong tag, disable the ruleset first, then run `rules.py` again
  ([docs/setup.md](docs/setup.md#version-tags-tag-check-and-repairs)).
- **Breaking: the platform runs on rootless Docker only.** `platform.sh`, `agent.sh` and `backup.sh` use the Docker
  engine of the user who runs them (the socket from `DOCKER_HOST`, else `/run/user/<uid>/docker.sock`) and refuse a
  rootful one. Run them as `ygg`. Root inside a container is that user on the host, so the socket proxies and the
  agents run as container root. The `ufw` rules now apply to published ports, which rootful Docker bypassed.
- **Breaking: the `apps` profile.** The status API, its socket proxy and the console moved from the base platform to
  profile `apps`. A host that runs environments must have `apps` in `COMPOSE_PROFILES` (`apps,agent`, `apps,jenkins`,
  ...); `ENVIRONMENTS` without it is refused with that instruction.
- **Breaking: the secrets directories belong to the service users.** `/etc/yggdrasil` is owned by `ygg`, mode `750`,
  files `600`, with no `docker` group; other service users have `/etc/yggdrasil-<user>`. `ygg install` never touches a
  file that is already there, so a host moved from the earlier layout must hand its files to `ygg` (see Upgrading).
- The Jenkins controller's GitHub App key is mounted into a container whose user is not `ygg`: keep
  `/etc/yggdrasil/github-app.pem` at mode `644` (setup.md 9.1), not owned by uid 1000.
- Two example env files changed: `env/agent.env.example` leaves `JENKINS_URL`, `JENKINS_AGENT_NAME` and
  `YGG_AGENT_WORKDIR` empty on purpose (`https://jenkins.<DOMAIN>/`; `ci` and `/home/ci/agent`, or `release` and
  `/home/release/agent`); edit the copies with `sudoedit` as the admin, and `env/backup.conf.example` names the
  Jenkins volume `yggdrasil_jenkins`. `env/platform.env.example` gives the first-account command that finds Forgejo by
  its labels.
- [docs/setup.md](docs/setup.md) is organized around the two machines: step 0 plans the roles (one machine with role
  `apps` running the `jenkins` profile too is still supported), steps 6 and 8 to 11 and Troubleshooting follow the
  new layout, and [docs/dns.md](docs/dns.md) covers two zones, the proxy and the token's scope. [docs/cli.md](docs/cli.md)
  documents `check`/`install --role`, `agent` and `backup`.
- Chimera production releases now require an explicit Jenkins approval. After a successful deploy,
  Jenkins creates an immutable tag and private draft, dispatches Chimera's release-artifact
  workflow, and waits for its validated artifacts to publish before completing cleanup. Existing
  installations must grant the Jenkins GitHub App **Actions: Read and write** before the first such
  release. Release flows are serialized per application across multibranch jobs.
- The example's PostgreSQL steps create each heimdall-api database with heimdall-api's
  `scripts/sql/new-deployment.sql`: an owner role that migrates and a runtime login that owns nothing, with a
  `pg_hba.conf` line for each, and `HEIMDALL_MIGRATIONS_CONNECTIONSTRING` in the store. A database the API's own
  login owns is moved with heimdall-api's `separate-owner.sql` runbook.
- **Breaking: Jenkins never reads a repository's `Jenkinsfile`.** Every job runs `jenkins/Jenkinsfile.default`, kept in
  Jenkins, which calls the pinned library; a branch pushed by someone who is not the owner would otherwise run its own
  pipeline code with every credential in reach. The library is loaded at the tag `YGGDRASIL_LIBRARY_VERSION`, and
  the `scripts/` it calls are cloned at that same tag; only the owner's data, `catalog.yaml` and `stacks/`, still
  comes from `main`. A `Jenkinsfile` in a repository is ignored (and the Forgejo
  protection of it on `develop` protects nothing about the pipeline now); `templates/application/` has a
  `yggdrasil.yml` to start from in place of its `Jenkinsfile`. Every build now starts with a step on the
  `ci` agent that reads the commit, even for a repository without a `yggdrasil.yml`: an installation needs the CI
  agent, `CI_AGENT_WORKDIR`/`RELEASE_AGENT_WORKDIR` and `YGGDRASIL_LIBRARY_VERSION` before its next build.
- The branch policy accepts `renovate/...` into `develop` in place of `dependabot/...` (`scripts/branch-policy.sh`, run
  by Jenkins; this repository's own workflow still accepts `dependabot/...`).
- `scripts/github.sh` gains `actions-status`, `wait-ref`, `dispatch`, `run-status` and `download-artifacts`, the
  GitHub Actions commands the pipeline uses, and `scripts/forge.sh` gains `find-release`, `release-files` and
  `tag-sha`. `catalog.py` gains `public-host` and `public-path`.
- `platform/build-agent.yml` passes `YGG_DOCKER_SOCKET` (the host path of the user's socket) to the agent, and
  `platform/compose.yml` passes `YGG_DOMAIN` to the deploy agent: agents started by an earlier release need
  `ygg agent up --user ci` (and `release`), and `scripts/platform.sh up` on each apps machine, again.
- [docs/setup.md](docs/setup.md) adds 9.7 (the Forgejo accounts and tokens), 9.8 (the CI and release agents), 9.9
  (Renovate) and a reference section, [The pipeline](docs/setup.md#the-pipeline); the credentials table of
  [docs/hosts.md](docs/hosts.md#6-credentials) lists `forge-read`, `forge-write`, `forge-webhook`, `github-app`,
  `github-read` and `nuget-api-key` and where each lives.

### Removed

- `DOCKER_GID` and the `docker` group setup of the platform: nothing reads them. Delete `DOCKER_GID` from
  `platform.env`.
- The machine's own Docker engine on a `dev` or `apps` machine: its units are disabled and masked, and the `docker`
  group is emptied.

### Upgrading an existing GitHub installation to the pipeline

**First, before this reaches your fork's `main`:** pin the running controller's library to your current release
tag (**Manage Jenkins → System → Global Trusted Pipeline Libraries → `yggdrasil` → Default version**, e.g.
`v0.7.4`), and keep the controller host's checkout at that release until you upgrade. A controller from before
this release loads the library at `main`, so it would run the new library at once, before `scripts/platform.sh up`
(builds would wait for a `ci` agent that does not exist; the HTTP Request plugin is missing). The old library
keeps working pinned: it still clones `scripts/` from `main`, and the `github.sh` commands it calls (`wait-checks`,
`set-status`, `merge-pr`, `release`, `publish-release`, `delete-branch`) and `deploy.sh <environment> <application>
<checkout> <version>` take the same arguments as before. **Then, before relying on it on GitHub:** run a scratch
GitHub repository with `forge.type: github` through a pull request, its checks and a release, end to end; the
GitHub paths have been tested against fakes only ([docs/setup.md](docs/setup.md#an-existing-github-installation)).

Nothing in a repository has to change for it to keep deploying and releasing. On the dev (controller) host: set
`YGGDRASIL_LIBRARY_VERSION` (a release tag of your fork that has this pipeline), `CI_AGENT_WORKDIR` and
`RELEASE_AGENT_WORKDIR` in `platform.env`, fill in the `ci` and `release` agents' `agent.env` and start them
(`ygg agent up --user ci`, `--user release`), `scripts/platform.sh up`. Then adopt `yggdrasil.yml` one repository at
a time: move each Actions job's steps into `ci/` scripts, list them as `checks` in `yggdrasil.yml`, name them in the
catalog's `checks` and keep the Windows and macOS jobs in `actionsChecks`, and, now that Jenkins reports them,
run `scripts/rules.py` for that repository. Step by step: [docs/setup.md](docs/setup.md#an-existing-github-installation).

**Version tags.** The first `rules.py` run for a repository removes the administrator bypass from its `release
tags` ruleset (updated in place, by name): from then on you can no longer move or delete a version tag on GitHub
without disabling the ruleset first. For an owner-tagged repository it also creates the ruleset `release tag
creation` (only administrators create its tags), and `release tags` loses the creation rule it had.

### Upgrading: start tag-check's record

Right after `scripts/platform.sh up` has created the `tag-check` job, run it once by hand (**Build with
Parameters**, `FORGET` empty). It remembers only the releases it has seen published, and a deleted tag's release
turns into a draft it cannot see, so the sooner its first run, the fewer deletions can slip by
([docs/setup.md](docs/setup.md#version-tags-tag-check-and-repairs)).

### Upgrading a host from rootful Docker

For a VPS set up with the earlier guide, on the same server: stop the platform and applications with the old checkout,
back up the volumes, pull and run `ygg install --role apps`, hand `/etc/yggdrasil` to `ygg`, restore the volumes into
`ygg`'s engine, add `apps` to `COMPOSE_PROFILES`, start. Step by step:
[docs/hosts.md](docs/hosts.md#9-upgrading-a-host-from-rootful-docker). Plan for downtime.

A last-good copy saved by an earlier release lacks `traefik.yml` (Traefik's configuration is now a rendered file),
so `platform.sh config --last-good` and `logs --last-good` stop on it: run `platform.sh up` once from the
variables store after upgrading, which saves a complete copy.

## [0.7.5] - 2026-10-20

### Changed

- The examples and docs give heimdall-api an ES256 signing key and fortuna-api Heimdall's key set URL instead of a
  shared HS256 secret, and the rotation recipe rotates the signing key.

## [0.7.4] - 2026-10-20

### Added

- Chimera is registered as a web application across local, development,
  homologation and production, with hardened proxy and loopback-port stacks.
- Heimdall's credential routes are limited per source at the edge. A third router, `heimdall-api-<environment>-auth`,
  takes requests to `/api/auth/` (any case) on the API's host and on the web UI's same-origin `/api/`, with any
  method but `GET`, `HEAD` and `OPTIONS`, and its `heimdall-api-<environment>-auth-limit` middleware admits 10 a
  minute with a burst of 10 per source, an IPv6 caller counted by its /56. A refused request gets Traefik's own
  `429` and never reaches Heimdall. The profile and admin pages' `GET`s under `/api/auth/` stay on the other
  routers. The rule excludes the safe methods rather than naming `POST` because Traefik matches a method
  case-sensitively and ASP.NET does not: under ``Method(`POST`)``, a lowercase `post` would reach Heimdall's
  `[HttpPost]` actions unlimited. Applies to an environment once heimdall-api is redeployed there; see
  *Upgrading* below first. [docs/dns.md](docs/dns.md) (A7) notes that the limit, like Heimdall's own, counts the
  address Traefik sees: with the Cloudflare proxy on, or for IPv6 clients, many users share one bucket.

### Changed

- The heimdall-ui and fortuna-ui routers use the new `secure-headers-ui` middleware: the same headers as
  `secure-headers` without `Referrer-Policy`, so each UI's own Referrer-Policy reaches the browser, including
  heimdall-ui's `no-referrer` on the pages whose link carries a token. Pull this release onto the host before
  deploying a UI: a router that names a missing `secure-headers-ui@file` is disabled.
- The example fortuna-api env files point `FORTUNA_HEIMDALL_BASE_URL` at heimdall-api's alias on the edge network,
  `http://heimdall-api.<environment>:8080/`, instead of its public host, so Fortuna's users never share the
  edge limit on Heimdall's credential routes. Needs fortuna-api 3.1.0 or later, which accepts a plain-HTTP URL to a
  private address; an earlier version refuses it at start-up.
- The example fortuna-api env files list `FORTUNA_HEIMDALL_JWKS_URL` (heimdall-api's alias again) and an empty
  `FORTUNA_LOCAL_TOKEN_SECRET`, which fortuna-api 3.0.0 or later requires at start-up.

### Upgrading from 0.7.3 to 0.7.4

Order matters, per environment:

1. Pull this release onto the host (`git -C /opt/yggdrasil pull --ff-only`) before deploying any web UI. The UI
   routers name `secure-headers-ui@file`, which only this release's `middlewares.yml` defines, and Traefik
   disables a router whose middleware is missing.
2. Before redeploying heimdall-api with this release's labels, move Fortuna to fortuna-api 3.1.0 or later and point
   its `FORTUNA_HEIMDALL_BASE_URL` at `http://heimdall-api.<environment>:8080/`. A fortuna-api that still calls
   Heimdall's public host goes through Traefik from one source, so every sign-in it relays would share one edge
   bucket of 10 a minute.
3. Redeploy heimdall-api, heimdall-ui and fortuna-ui so that their containers carry the new labels. Labels only
   change when a container is recreated.

## [0.7.3] - 2026-10-13

### Fixed

- The Yggdrasil card is back to one chip per environment, like the other systems, and each chip now shows that
  environment's real state: *Stopped* in an on-demand environment that is stopped, the platform's own status
  elsewhere. 0.7.1 had replaced the chips with a single *All environments* one. The status API reports the platform
  system as `stopped` in a stopped environment; expanded, each component still shows its own status.

## [0.7.2] - 2026-10-13

### Changed

- The license now grants what the setup guide asks for: you may fork or copy the repository, change it and run
  it on hosts you control to deploy your own applications. Redistributing it or offering it as a service is still
  not allowed. See [LICENSE](LICENSE).

## [0.7.1] - 2026-10-13

### Fixed

- The console showed the Yggdrasil card as `Up` in every environment, so a stopped on-demand environment looked
  running while `ygg env stop` found nothing running in it. Platform components serve the whole host: the card
  now has one *All environments* chip and, expanded, lists each component once.

## [0.7.0] - 2026-10-09

### Added

- **`ygg`, the host's command line app** ([docs/cli.md](docs/cli.md)). Every command of the host scripts
  (`host.sh`, `vars.py`, `platform.sh`, `deploy.sh`, `catalog.py`'s read commands) is a `ygg` command and is in
  an arrow-key menu: forms built from the commands' own options, pick lists of applications, environments,
  scopes and keys (or type a value), the command line shown as you fill a form, confirmation before deleting
  or stopping, help on `?`. Without a terminal, or in one too small or that this machine has no terminfo for,
  the menu is numbered lines.
- **An application's variables and secrets in the menu**: Applications › `<app>` › `<environment>` lists them
  with the scope each comes from; select one to show its value (drawn, never printed), change it (hidden for a
  secret, in the scope you choose), mark it secret, remove it, or roll back one of its changes.
- `ygg self-install` (also offered by `ygg install`) links `/usr/local/bin/ygg` and installs bash tab
  completion (`ygg completion bash`) of commands, options, applications, environments, scopes and keys.
- `ygg deploy <environment> <app> [<app-dir>] [<version>] [--leave-running]`, `ygg platform ...`,
  `ygg catalog ...`, `ygg version`, `ygg help [<command>]`. Without a terminal, `ygg deploy` does not ask and
  does not leave a stopped on-demand application running unless `--leave-running` is given.
- The questions of the host operations (`add`, `install`, `deploy`, `status`, `env`, `config` without a store) are
  arrow-key prompts in a terminal, drawn below what the operation printed, which stays in view; a long question is
  wrapped, and each leaves one line with its answer. Esc goes back where there is a **Back** option, stops the
  operation on any other choice or text question, and answers no to a yes/no question; Ctrl-C stops the operation
  (exit 130). `YGG_PLAIN` (any value), `TERM=dumb` or a prompt that can't run fall back to plain numbered prompts.

### Changed

- `vars.py --help` (and `scripts/ygg.sh vars` with no command) explains every command, the scopes, examples, exit
  codes and environment variables; `vars <command> --help` explains each command and option.
- [docs/variables.md](docs/variables.md): exit status and environment variables, a recipes section (see what an
  application gets, add a hidden secret, rotate a signing secret, share a value, references, undo a change), the
  `render` commands, and the exact messages for a missing, damaged or foreign key. [docs/cli.md](docs/cli.md) gains
  a command summary of `ygg.sh vars`.
- `scripts/ygg.sh` now runs `ygg` (`scripts/ygg.py`); its operations moved to `scripts/host.sh`. Every existing
  `scripts/ygg.sh` command line works as before, except that an unknown command is now a usage error (exit 2,
  was 1) and `scripts/ygg.sh help` prints `ygg help`.
- `scripts/ygg.sh config <app> <environment>` (and `ygg config`), in a terminal on a host with a variables store,
  opens the menu's variables screen of that application instead of the numbered `config` screen. An application or
  environment that isn't on this host is refused with the same message as before (exit 1); in a pipe, or with
  `YGG_PLAIN`, and on a host without a store, `config` is the numbered screen as before.
- [docs/cli.md](docs/cli.md) is rewritten around `ygg`, its menu, the variables screens and tab completion; the
  other docs use `ygg` in their commands.

### Upgrading from 0.6 to 0.7

Nothing breaks and nothing is required, but each host that runs the helper gains from one step:

1. Update the checkout (`/opt/yggdrasil`) and run `scripts/ygg.sh self-install` once. It links
   `/usr/local/bin/ygg` to the checkout and installs bash tab completion for new shells. `ygg version` shows
   what is installed; `ygg check` warns when `ygg` is missing or points at another checkout.
2. Scripts that call `scripts/ygg.sh` keep working. If one tests for exit status 1 on an unknown command, it
   gets 2 now, and if one reads `scripts/ygg.sh help`, it gets `ygg help`'s text.

No container is touched and no variable or env file changes.

## [0.6.1] - 2026-10-08

### Fixed

- `vars import` names the line and the key of every value it refuses (a single quote, surrounding whitespace, a bad
  name, a reference outside an application scope), not only of a `$` it would change.
- `vars edit` keeps the text of a refused edit in a uniquely named file: two refused edits of one scope in the same
  second no longer lose the second one's text.
- `deploy.sh` says `(previous: <image>, running)` again, not `running` followed by the container ids.

## [0.6.0] - 2026-10-08

### Added

- **The variables store** ([docs/variables.md](docs/variables.md)): an encrypted SQLite database per machine
  (`vars.db` and `vars.key` in the secrets directory) for the platform's settings and every application's variables, managed by
  `scripts/vars.py` and `scripts/ygg.sh vars`. Values are defined in layers (`@<environment>`, `<application>`,
  `<application>@<environment>`), one application can take another's value with `${ref:<application>:<KEY>}`, every value is
  encrypted, secrets are masked, and every change is recorded in a history that `vars rollback` can undo. Also
  `vars import` (including `--all`, with move-up offers for shared values; values are stored as Compose read them, `$$` as
  `$`, and a value Compose would have interpolated is refused), `vars export`, `vars edit`,
  `vars backup` and `vars check` (strict for what the machine runs; `--platform` and `--usable` for the scripts
  that need less). It is opt-in.
- `scripts/platform.sh up --last-good`: starts the platform from the copy of its settings saved by the last successful
  `up` from the store, without opening the store (for a lost or wrong key). `down`, `ps`, `logs` and `config` take
  `--last-good` too.
- `ygg.sh` menu entry **Variables and secrets**.

### Changed

- `scripts/deploy.sh`, `scripts/platform.sh` and `scripts/ygg.sh` read the variables store when `vars.db` exists in the
  secrets directory, and the env files as before when it doesn't (with a notice). The store is checked before every deploy
  (that application's values) and platform start (the platform's values); `ygg.sh` checks only that it is usable. As a missing env file
  did, an application with no variables in the store for that environment stops its deploy.
- The deploy lock moved from the application's env file to `<secrets>/locks/<application>-<environment>.lock`. `platform.sh up`
  creates the directory (group `docker`, mode `2770`).
- `scripts/ygg.sh check` and `install` list and install `python3-cryptography` with the other packages.
- The Jenkins agent image installs `python3-cryptography`, and `platform/compose.yml` mounts `<secrets>/locks` read-write
  next to the read-only secrets directory.

### Upgrading from 0.5 to 0.6

Optional: nothing changes until you run `scripts/ygg.sh vars init`; env files keep working.

1. On every host, `git pull`, then `scripts/platform.sh up` once. The Jenkins agent gets its new package and the `locks`
   mount, after which deploys work with either source, files or the store. The scripts need `python3-cryptography` on the host
   only to use the store (`apt install python3-cryptography`).
2. To move a host to the store, as in [docs/variables.md](docs/variables.md#moving-to-the-store): copy `/etc/yggdrasil`,
   `scripts/ygg.sh vars init` (store the key it prints), `scripts/ygg.sh vars import --all` (answer the move-up offers),
   `scripts/ygg.sh vars check`, `scripts/platform.sh up`, redeploy one application, and delete the `*.env.imported` files
   once everything runs.
3. Schedule `scripts/ygg.sh vars backup <dir>`
   ([backup and recovery](docs/variables.md#backup-and-recovery)).

## [0.5.1] - 2026-10-08

### Fixed

- `scripts/deploy.sh`: a deploy that fails in an `onDemand` environment that wasn't running is stopped again, also
  when there was nothing to roll back to. A first deploy that never became healthy was left restarting.

## [0.5.0] - 2026-10-08

### Added

- **Several environments on one host.** One Docker engine can run any number of environments: the default catalog
  runs development, homologation and production on one VPS, plus `local` on a developer's Docker Desktop ([docs/examples/docker-desktop-and-vps](docs/examples/docker-desktop-and-vps/README.md)). Every name an
  environment's containers share is qualified with the environment (see Changed), and one platform stack, one Jenkins
  agent, one `DOMAIN` and one `*.DOMAIN` certificate and DNS record serve every environment of a host.
- Two environment options in `catalog.yaml`, overridable per application like the others:
  - `hostSuffix` (default empty), appended to every application's `host` in the environment, so environments sharing
    a host and its domain get their own host names (`heimdall-dev.<domain>`, `heimdall-hml.<domain>`). It must keep
    `<host><hostSuffix>` one DNS label of at most 63 characters.
  - `onDemand` (default `false`): the environment runs only while it is used.
- `scripts/ygg.sh env start <environment>`, `env stop <environment> [--force]` and `env status`, also in the menu
  ("Start or stop an environment (on demand)"): start or stop every application of one of the host's environments.
  `stop` refuses an environment that isn't `onDemand` unless `--force`.
- `scripts/deploy.sh` in an `onDemand` environment: an application that wasn't running before the deploy (switched off,
  or never deployed) is still started and waited for, so a broken build is caught and rolled back, then stopped again.
  `DEPLOY_START=1` leaves it running; Jenkins sets it for **Build with Parameters → `DEPLOY_TO`** builds, and `DEPLOY_TO` now
  offers `branch` environments as well as `manual` ones.
- A `stopped` application status in the status API and the console: an application stopped normally in an on-demand
  environment. Neutral, not a problem; it isn't probed.
- `scripts/catalog.py environment <environment> [<option>]`, an environment's own options with the defaults applied.
- `ENVIRONMENTS` in `platform.env`: the environments a host runs, comma-separated (`development,homologation,production`).
  The status container gets it as `YGGDRASIL_ENVIRONMENTS`.
- Prometheus targets and Loki log lines of applications carry an `environment` label.
- [docs/setup.md](docs/setup.md#on-demand-environments) has an *On-demand environments* section, a *Planning the
  hosts* table, and how to add an environment to a host that already runs others.
- A proprietary `LICENSE` (all rights reserved), and a Legal section in the README.

### Changed

- **The status API contract is version 2** ([docs/status-api.md](docs/status-api.md)): one response per host, with
  `host`, an `environments` list (`id`, `name`, `onDemand`, `status`) and, per system, `environments[]` each with its
  `status` and `applications`. Application objects are unchanged. The host, every environment and every system have a
  status from one roll-up rule in which `not_deployed` and `stopped` members never make anything worse. Consoles before
  0.5 can't read it; the 0.5 console reads v1 and v2.
- The status API serves every environment of its host (`YGGDRASIL_ENVIRONMENTS`; the legacy `YGGDRASIL_ENVIRONMENT`
  counts as a list of one). It finds an application in an environment as the Compose project
  `<container.project or id>-<environment>`, probes the catalog's `health` with the host qualified
  (`http://heimdall-api.production:8080/healthcheck`), and builds `url` with the environment's `hostSuffix`. Platform
  components are probed once per refresh and appear in every environment. `/internal/prometheus/targets` has one group
  per environment and application, `<metrics host>.<environment>:<port>`, labelled `environment`. Restarts no longer
  count as "restarted recently" in an on-demand environment, where `scripts/ygg.sh env start` restarts containers.
- The console shows a **host** with all its environments: one status chip per environment in the header and on each
  system card, and, expanded, a section per environment with its applications. The saved connections are called
  hosts in every screen and dialog (**Hosts**, **Add host**); a host adopts its name from the response's `host`. The
  offline demo shows the default setup on `example.com`.
- `scripts/deploy.sh` names everything per environment: the Compose project `<application>-<environment>`
  (`heimdall-api-production`), `YGG_ENVIRONMENT` exported for the overlays, image tags `<environment>-<version>`
  (`production-1.4.0-3f2a9c1`; rollback and pruning only consider the environment's own tags), and a
  `yggdrasil.environment` label on every container. The rollback target is the newest container of the project,
  running or not.
- The stack overlays give each application the network alias `<application>.<environment>` on `edge` and `telemetry`,
  and name its Traefik routers and services `<application>-<environment>`; their labels are a list, so the names can
  use `${YGG_ENVIRONMENT}`. `scripts/ygg.sh add` writes new stack files the same way.
- The catalog's `health` and `metrics` stay written with the plain id; for every application that isn't
  `kind: platform`, the status API and Prometheus qualify the host with the environment.
- `scripts/catalog.py validate` checks `hostSuffix` and `onDemand`, that `<host><hostSuffix>` stays one DNS label, and
  rejects two (application, environment) pairs whose Compose projects `<application>-<environment>` would be the same.
- `platform.env` takes `ENVIRONMENTS` instead of `ENVIRONMENT`. `scripts/platform.sh up` checks each of them against
  the catalog. A `platform.env` with only `ENVIRONMENT` still works, as a list of one; `ENVIRONMENTS` wins when both are
  set.
- Jenkins creates one agent per distinct `agent` of the catalog's environments: one per host. The default catalog's
  development, homologation and production share the agent `vps`.
- `scripts/ygg.sh` works with every environment of the host: `status` lists each of them, `config [<app>]
  [<environment>]` and `add` take or ask for the environment, and `YGG_ENVIRONMENT` still forces one.
- Alloy labels each log line with its container's `yggdrasil.environment` label instead of the host's `ENVIRONMENT`;
  platform containers have none. The `stack` label is the Compose project, so `heimdall-api-production`.
- The default `catalog.yaml` has four environments: `local` (Docker Desktop, `ports`, `manual`), and on one VPS with the
  agent `vps`, `development` (from `develop`, `hostSuffix: -dev`, on demand), `homologation` (from `release/*`,
  `hostSuffix: -hml`, on demand) and `production` (`release`).
- [docs/setup.md](docs/setup.md) follows that layout by default, a host per environment staying an option;
  [docs/dns.md](docs/dns.md) uses one `*.<DOMAIN>` record per host, environments told apart by `hostSuffix`, instead of
  a sub-domain per environment. `templates/application/` describes the default environments and on-demand
  environments.
- `templates/application/CONTRIBUTING.md` also sets out the commit message, changelog and Semantic Versioning
  conventions of an application repository, has each release's changelog (and version file, if any) finalized on
  `develop` before the release branch is cut, and covers releasing an application that has no release environment.
- [docs/setup.md](docs/setup.md) clones the fork's `main` branch, since `develop` is this repository's default branch.
- `release.yml` builds and attaches the console's installable apps only when the release's tag is on `main`.
- `scripts/catalog.py validate` also enforces the rules the status API applies when it loads the catalog (application
  and system names, at least one system and one application per system, unique system ids, `metrics` as host:port,
  `metricsPath`, `host`, `repository` and `checks` formats), so CI rejects a catalog that would stop the status API on
  every host. It also rejects `true`/`false` as a number, and an application that switches an environment to
  `trigger: branch` without any `branches`.
- `scripts/deploy.sh` runs one deploy of a stack to an environment at a time, locking the env file (with `flock`, when
  available): a second deploy waits for the first.
- `scripts/ygg.sh config` also masks `*_PREVIOUS` keys kept during a rotation and connection strings.
- `DOCKER_GID` is now required in every host's `platform.env`, not only with the `agent` profile: the Docker socket
  proxies run in the host's `docker` group.
- The status API reads only Docker's container list. `container.startedAt` is the container's creation time when it
  has not restarted, and as precise as Docker's "Up 5 minutes" when it has; "restarted in the last 10 minutes" now
  counts any start more than 5 minutes after the container's creation, so a reboot of the host or of Docker counts too.
- The console uses `flutter_riverpod` 3 (from 2.6.1). Its automatic retry of failing providers is turned off, so a
  failure to load the saved environments still shows at once and the status polling keeps its own schedule.

### Deprecated

- `container.restartCount` in the status API's responses is always `null`: Docker only gives the count with the
  container inspect, which the status API may no longer read. The console already shows nothing for `null`.

### Removed

- The rule "one environment per Docker engine".
- The plain `<application>` network alias: an application is `<application>.<environment>`. Calls between applications
  go to the one of their own environment.
- Version 1 of the status API's `/api/status` and `/api/systems/{id}` (`environment`, `environmentName`,
  `systems[].applications`).
- The `ENVIRONMENT` variable of the Alloy container.
- `docs/examples/docker-desktop-wsl-vps`, with its homologation in WSL on the workstation: replaced by
  [docs/examples/docker-desktop-and-vps](docs/examples/docker-desktop-and-vps/README.md), with env file templates for
  four applications in four environments.

### Fixed

- `scripts/deploy.sh` rolled a failed release of a stack that also runs a database (or any other service with an image
  of its own) back to that service's tag (`postgres:16` gave `16`), which failed and left the application down. It now
  rolls back to the previous image of the stack's own build, and prunes old images by the same names.
- `scripts/deploy.sh` reports an env file it cannot read up front, and labels deployments with the 7-character commit
  Jenkins puts in the tag even when `git` would abbreviate it longer.
- `scripts/github.sh wait-checks` no longer fails a release on a single unanswered request to GitHub while it waits for
  the checks, and every failed GitHub call (a refused merge, say) now prints GitHub's reason in the build log.
- `scripts/platform.sh up` and `scripts/ygg.sh` matched `ENVIRONMENT` and application ids as regular expressions, so
  `prod.*` passed for `production`.
- The console could show, after an environment's URL was edited, the late answer of the old URL, and keep it as that
  environment's last known status.

### Security

- The status API, which answers the internet behind its token, could read every container's environment (every
  application's database passwords, signing keys and tokens), logs and files: its Docker socket proxy
  (`tecnativa/docker-socket-proxy` with `CONTAINERS=1`) also allows the container inspect, `/logs` and `/archive`. It
  now reads Docker through a `wollomatic/socket-proxy` (pinned by digest) that allows only `GET /containers/json`, and
  only from the status API's container.
- Traefik and Alloy no longer mount the Docker socket, whose `:ro` doesn't restrict the API: either could create or
  exec into containers, i.e. take over the host. Each reads Docker through its own socket proxy on a private network,
  which allows only the read-only requests it makes (Traefik: version, container list, inspect and events; Alloy:
  container and network lists, inspect and logs). Only the Jenkins agent, which deploys, still holds the socket.
  `scripts/test_socket_proxies.py` checks the allowlists, and CI runs Traefik and Alloy through them.

### Upgrading from 0.4 to 0.5

For a host that runs one environment, as every 0.4 host does. Read it through first: steps 4 to 6 happen between the
pull and the first deploy of each application.

1. **Update the consoles first.** Install the Windows and Android apps of the 0.5 release: they read the status API of
   0.4 and 0.5 hosts, while a console before 0.5 can't read a 0.5 host. The web console updates with its host.
2. **Pull**, on every host: `cd /opt/yggdrasil && git pull`. If your fork carries its own catalog, merge the release
   into it first; to move several environments onto one host, give them the same `agent`, a `hostSuffix` each and,
   for those used only now and then, `onDemand: true` ([docs/catalog.md](docs/catalog.md#several-environments-on-one-host)).
3. **`platform.env`**: replace `ENVIRONMENT=<id>` with `ENVIRONMENTS=` listing every environment the host runs, e.g.
   `ENVIRONMENTS=development,homologation,production` (an `ENVIRONMENT` alone still works, as one environment). Then
   `scripts/platform.sh up` and `docker restart yggdrasil-status-1`.
4. **Your own stack files**, if you wrote any: give the proxy overlay the alias `<id>.${YGG_ENVIRONMENT}` instead of
   `<id>`, name its routers and services `<id>-${YGG_ENVIRONMENT}`, and write its labels as a list, as
   [stacks/heimdall-api.proxy.yml](stacks/heimdall-api.proxy.yml) does.
5. **Remove the old projects before the first deploy** of each application. The project was `<application>`; it is now
   `<application>-<environment>`, and the old containers keep their routers and aliases, which collide with the new
   ones. On each host, for each application:
   ```bash
   docker compose -p heimdall-api down
   ```
   The application is down from then until its first 0.5 deploy: do it right before deploying
   (`scripts/ygg.sh config <application> <environment>` → Apply, or a Jenkins build).
6. **Volumes** are named after the project, so they change name too: `heimdall-api_logs` becomes
   `heimdall-api-production_logs`. If the data matters, copy it after step 5 and before the first deploy:
   ```bash
   docker volume create heimdall-api-production_logs
   docker run --rm -v heimdall-api_logs:/from -v heimdall-api-production_logs:/to alpine cp -a /from/. /to/
   ```
   Then remove the old volume when you no longer need it.
7. **Images**: the old `<application>:<version>` images are neither rollback targets nor pruned, since only
   `<application>:<environment>-*` tags are. The first deploy after the upgrade has nothing to roll back to. Remove the
   old images by hand once it is healthy (`docker image ls heimdall-api`, then `docker image rm`).
8. **Application env files** keep their path, `<secrets>/<environment>/<application>.env`. Replace every URL that uses
   the old plain alias (`http://<application>:<port>`): with `http://<application>.<environment>:<port>`, or with the
   public HTTPS host where the application requires HTTPS (fortuna-api's `FORTUNA_HEIMDALL_BASE_URL`). An environment
   new on the host needs its own env files, with the suffixed host names in `PUBLIC_HOST` and `UI_HOST`
   (`heimdall-api-dev.example.com`).
9. **The Jenkins agent**, if the host's environments now share an `agent` (`vps` in the default catalog): restart the
   controller (`docker restart yggdrasil-jenkins-1`), which creates the new agent; set `JENKINS_AGENT_NAME=vps` and
   its secret (**Manage Jenkins → Nodes → vps**) in `platform.env` and run `scripts/platform.sh up`; then delete the old
   per-environment nodes in **Manage Jenkins → Nodes**, which Jenkins never deletes by itself.
10. **Grafana**: Loki and Prometheus queries that relied on the `environment` label of platform containers find none
    now, and Loki's `stack` label is the Compose project (`heimdall-api-production`, no longer `heimdall-api`). Update
    saved queries and dashboards.

## [0.4.0] - 2026-09-29

### Added

- `scripts/ygg.sh`, a host helper menu for Ubuntu hosts whose entries are also commands: check and install the tools
  (Docker from Docker's apt repository, the docker group, the secrets directory, ufw), set up an application (catalog
  entry, stack files, env file, first deploy), see what runs on the host, and change an application's env file and
  redeploy it ([docs/cli.md](docs/cli.md)).
- `scripts/catalog.py add-application`, which inserts into `catalog.yaml` keeping its comments, plus the `systems` and
  `show` commands.
- `scripts/deploy.sh` exports `APP_ENV_FILE`, so a stack can hand the env file to the container.

## [0.3.3] - 2026-09-28

### Fixed

- A release build no longer ends in failure after merging and tagging when GitHub has already deleted the release
  branch (`delete_branch_on_merge`, which `github/rulesets.py` turns on).

## [0.3.2] - 2026-09-25

### Fixed

- Traefik builds HTTPS routers again: the `websecure` entrypoint no longer refers to the unknown TLS options
  `default@file`, which made Traefik close every TLS handshake.

## [0.3.1] - 2026-09-25

### Added

- [docs/dns.md](docs/dns.md), a step-by-step DNS and certificates guide for Cloudflare with your own domain or a free
  DuckDNS subdomain, including a first run against the Let's Encrypt staging CA and troubleshooting.

### Changed

- [docs/setup.md](docs/setup.md) is rewritten as ordered steps from an empty GitHub account to a first release, with
  the GitHub App setup and host preparation detailed command by command.
- `env/platform.env.example` marks every required variable and ships `COMPOSE_PROFILES` empty, since an agent needs a
  secret that only exists once the controller has created it. Env files are expected to be mode 640 in
  `/etc/yggdrasil` (group docker, mode 2750) so the Jenkins agent can read them.
- `scripts/deploy.sh`'s missing env file error points at the real cause, including the agent's read access.

### Fixed

- Traefik is updated from v3.5 to v3.6, which negotiates the API version with Docker Engine 29; v3.5 saw no
  containers there, so it had no routes and no certificate.
- The Cloudflare API token documented in `env/acme.env.example` also needs Zone > Zone > Read.
- `scripts/__pycache__` is no longer tracked, so running the catalog tooling no longer leaves modified files.

## [0.3.0] - 2026-09-18

### Added

- Any number of environments in `catalog.yaml`, in promotion order, each with its options: `mode` (`proxy` or
  `ports`), `trigger` (`manual`, `branch` or `release`), `branches`, `agent`, `approval`, `waitTimeout`, `keepImages`
  and `checksTimeout`. An application deploys to every environment or to its own list, and can override any option per
  environment.
- `scripts/catalog.py` validates the catalog and resolves each application's environment options.
- The GitHub owner and repository come from the catalog, and the ACME DNS provider is configurable.
- [docs/catalog.md](docs/catalog.md) (catalog reference), [docs/setup.md](docs/setup.md) (setup guide),
  `templates/application/` (what each application repository needs) and the
  `docs/examples/docker-desktop-wsl-vps` worked example.

### Changed

- `deploy.sh`, the Jenkins pipeline (one stage per environment, approval, `deploy/<environment>` statuses), the
  Jenkins agents and job branches, `rulesets.py` and the status API follow the catalog's environments instead of a
  fixed development, homologation and production.

### Fixed

- `scripts/catalog.py` prints plain LF on Windows, so Git Bash callers get no trailing carriage return.

## [0.2.0] - 2026-09-18

### Added

- The console as an installable Windows app: an Inno Setup installer, per-user by default, with a Start menu entry, an
  optional desktop shortcut and in-place upgrades, and the Visual C++ runtime bundled.
- The Windows installer and the Android APK are attached to every `v*` GitHub release.

## [0.1.0] - 2026-09-18

### Added

- The platform each environment host runs: Traefik with Let's Encrypt DNS-01 (Cloudflare) wildcard certificates,
  Prometheus, Loki, Alloy and Grafana, and a Jenkins controller and WebSocket agents configured as code.
- `catalog.yaml`, listing every system and the applications it is made of. Jenkins jobs, GitHub rulesets, Prometheus
  targets and `deploy.sh` read it.
- `scripts/deploy.sh`, which builds, waits for health and rolls back an application, labels every container with the
  version, commit and time of its deployment and restores the previous labels on rollback.
- The shared Jenkins pipeline, which deploys release branches and green release pull requests into `main`, then
  merges, tags and deletes the branch through `scripts/github.sh`.
- `github/rulesets.py`, the repositories' branch and tag rulesets as code.
- The status API (.NET 10), one per environment host: it probes every application's health endpoint, reads container
  state and deployment labels through a read-only Docker socket proxy, and serves `/api/status` behind a bearer token
  and Prometheus HTTP service discovery ([docs/status-api.md](docs/status-api.md)).
- The console (Flutter) for the web and Android, showing every system's status and, expanded, each of its
  applications.

[Unreleased]: https://github.com/artur-rios/yggdrasil/compare/v0.21.13...HEAD
[0.21.13]: https://github.com/artur-rios/yggdrasil/compare/v0.21.12...v0.21.13
[0.21.12]: https://github.com/artur-rios/yggdrasil/compare/v0.21.11...v0.21.12
[0.21.11]: https://github.com/artur-rios/yggdrasil/compare/v0.21.10...v0.21.11
[0.21.10]: https://github.com/artur-rios/yggdrasil/compare/v0.21.9...v0.21.10
[0.21.9]: https://github.com/artur-rios/yggdrasil/compare/v0.21.8...v0.21.9
[0.21.8]: https://github.com/artur-rios/yggdrasil/compare/v0.21.7...v0.21.8
[0.21.7]: https://github.com/artur-rios/yggdrasil/compare/v0.21.6...v0.21.7
[0.21.6]: https://github.com/artur-rios/yggdrasil/compare/v0.21.5...v0.21.6
[0.21.5]: https://github.com/artur-rios/yggdrasil/compare/v0.21.4...v0.21.5
[0.21.4]: https://github.com/artur-rios/yggdrasil/compare/v0.21.3...v0.21.4
[0.21.3]: https://github.com/artur-rios/yggdrasil/compare/v0.21.2...v0.21.3
[0.21.2]: https://github.com/artur-rios/yggdrasil/compare/v0.21.1...v0.21.2
[0.21.1]: https://github.com/artur-rios/yggdrasil/compare/v0.21.0...v0.21.1
[0.21.0]: https://github.com/artur-rios/yggdrasil/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/artur-rios/yggdrasil/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/artur-rios/yggdrasil/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/artur-rios/yggdrasil/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/artur-rios/yggdrasil/compare/v0.16.0...v0.17.0
[0.16.0]: https://github.com/artur-rios/yggdrasil/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/artur-rios/yggdrasil/compare/v0.14.1...v0.15.0
[0.14.1]: https://github.com/artur-rios/yggdrasil/compare/v0.14.0...v0.14.1
[0.14.0]: https://github.com/artur-rios/yggdrasil/compare/v0.13.24...v0.14.0
[0.13.24]: https://github.com/artur-rios/yggdrasil/compare/v0.13.23...v0.13.24
[0.13.23]: https://github.com/artur-rios/yggdrasil/compare/v0.13.22...v0.13.23
[0.13.22]: https://github.com/artur-rios/yggdrasil/compare/v0.13.21...v0.13.22
[0.13.21]: https://github.com/artur-rios/yggdrasil/compare/v0.13.20...v0.13.21
[0.13.20]: https://github.com/artur-rios/yggdrasil/compare/v0.13.19...v0.13.20
[0.13.19]: https://github.com/artur-rios/yggdrasil/compare/v0.13.18...v0.13.19
[0.13.18]: https://github.com/artur-rios/yggdrasil/compare/v0.13.17...v0.13.18
[0.13.17]: https://github.com/artur-rios/yggdrasil/compare/v0.13.16...v0.13.17
[0.13.16]: https://github.com/artur-rios/yggdrasil/compare/v0.13.15...v0.13.16
[0.13.15]: https://github.com/artur-rios/yggdrasil/compare/v0.13.14...v0.13.15
[0.13.14]: https://github.com/artur-rios/yggdrasil/compare/v0.13.13...v0.13.14
[0.13.13]: https://github.com/artur-rios/yggdrasil/compare/v0.13.12...v0.13.13
[0.13.12]: https://github.com/artur-rios/yggdrasil/compare/v0.13.11...v0.13.12
[0.13.11]: https://github.com/artur-rios/yggdrasil/compare/v0.13.10...v0.13.11
[0.13.10]: https://github.com/artur-rios/yggdrasil/compare/v0.13.9...v0.13.10
[0.13.9]: https://github.com/artur-rios/yggdrasil/compare/v0.13.8...v0.13.9
[0.13.8]: https://github.com/artur-rios/yggdrasil/compare/v0.13.7...v0.13.8
[0.13.7]: https://github.com/artur-rios/yggdrasil/compare/v0.13.6...v0.13.7
[0.13.6]: https://github.com/artur-rios/yggdrasil/compare/v0.13.5...v0.13.6
[0.13.5]: https://github.com/artur-rios/yggdrasil/compare/v0.13.4...v0.13.5
[0.13.4]: https://github.com/artur-rios/yggdrasil/compare/v0.13.3...v0.13.4
[0.13.3]: https://github.com/artur-rios/yggdrasil/compare/v0.13.2...v0.13.3
[0.13.2]: https://github.com/artur-rios/yggdrasil/compare/v0.13.1...v0.13.2
[0.13.1]: https://github.com/artur-rios/yggdrasil/compare/v0.13.0...v0.13.1
[0.13.0]: https://github.com/artur-rios/yggdrasil/compare/v0.12.3...v0.13.0
[0.12.3]: https://github.com/artur-rios/yggdrasil/compare/v0.12.2...v0.12.3
[0.12.2]: https://github.com/artur-rios/yggdrasil/compare/v0.12.1...v0.12.2
[0.12.1]: https://github.com/artur-rios/yggdrasil/compare/v0.12.0...v0.12.1
[0.12.0]: https://github.com/artur-rios/yggdrasil/compare/v0.11.0...v0.12.0
[0.11.0]: https://github.com/artur-rios/yggdrasil/compare/v0.10.2...v0.11.0
[0.10.2]: https://github.com/artur-rios/yggdrasil/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/artur-rios/yggdrasil/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/artur-rios/yggdrasil/compare/v0.9.12...v0.10.0
[0.9.12]: https://github.com/artur-rios/yggdrasil/compare/v0.9.11...v0.9.12
[0.9.11]: https://github.com/artur-rios/yggdrasil/compare/v0.9.10...v0.9.11
[0.9.10]: https://github.com/artur-rios/yggdrasil/compare/v0.9.9...v0.9.10
[0.9.9]: https://github.com/artur-rios/yggdrasil/compare/v0.9.8...v0.9.9
[0.9.8]: https://github.com/artur-rios/yggdrasil/compare/v0.9.7...v0.9.8
[0.9.7]: https://github.com/artur-rios/yggdrasil/compare/v0.9.6...v0.9.7
[0.9.6]: https://github.com/artur-rios/yggdrasil/compare/v0.9.5...v0.9.6
[0.9.5]: https://github.com/artur-rios/yggdrasil/compare/v0.9.4...v0.9.5
[0.9.4]: https://github.com/artur-rios/yggdrasil/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/artur-rios/yggdrasil/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/artur-rios/yggdrasil/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/artur-rios/yggdrasil/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/artur-rios/yggdrasil/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/artur-rios/yggdrasil/compare/v0.7.4...v0.8.0
[0.7.5]: https://github.com/artur-rios/yggdrasil/compare/v0.7.4...78ee46c
[0.7.4]: https://github.com/artur-rios/yggdrasil/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/artur-rios/yggdrasil/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/artur-rios/yggdrasil/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/artur-rios/yggdrasil/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/artur-rios/yggdrasil/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/artur-rios/yggdrasil/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/artur-rios/yggdrasil/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/artur-rios/yggdrasil/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/artur-rios/yggdrasil/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/artur-rios/yggdrasil/compare/v0.3.3...v0.4.0
[0.3.3]: https://github.com/artur-rios/yggdrasil/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/artur-rios/yggdrasil/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/artur-rios/yggdrasil/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/artur-rios/yggdrasil/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/artur-rios/yggdrasil/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/artur-rios/yggdrasil/releases/tag/v0.1.0
