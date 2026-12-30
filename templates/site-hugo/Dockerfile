# A Hugo site, built with a pinned Hugo release and served by static-web-server. Copy this file to the repository's
# root as `Dockerfile` (README.md next to it says what else to copy and how to use it).
#
# The build arguments are the stack file's (templates/stacks/site.yml), which scripts/deploy.sh feeds:
#   PUBLIC_HOST, PUBLIC_PATH   the address the site is served at: Hugo's baseURL is https://<host><path>/ (just
#                    <path>/ when there is no host, as on a machine without a domain). The proxy does not strip
#                    the path, so the files are put under it too. Leave the baseURL of hugo.toml alone: this
#                    overrides it.
#   HUGO_DIR         the directory of the repository where Hugo's site is (default ., docs for a library's).
#   GIT_COMMIT, YGG_ENVIRONMENT   the commit and the environment this image is built for. Templates read them as
#                    {{ getenv "HUGO_GIT_COMMIT" }} and {{ getenv "HUGO_YGG_ENVIRONMENT" }}: Hugo's getenv only
#                    allows names that start with HUGO_.
#
# Hugo is the release from github.com/gohugoio/hugo (the extended build), fetched by version and checked against the
# release's checksum, on the pinned Node image (Debian). The hugomods/hugo images this template used stopped at
# Hugo 0.165.0 (their last tag is from 2026-08). Hugo's own image (ghcr.io/gohugoio/hugo) is Alpine: its bundled
# Dart Sass is too old for Docsy's SCSS, and the sass-embedded package does not run there. Renovate follows the
# version (the comment above it), not the checksums: when it moves Hugo, copy the sha256 of the release's two linux
# archives (hugo_<version>_checksums.txt) into this file by hand.
#
# A theme installed with npm (Docsy: @docsy/theme in package.json, themesDir = node_modules) is installed with
# `npm ci` when HUGO_DIR has a package-lock.json. The build stage has Hugo extended, Node, npm and git, and no Go:
# a theme as a Hugo module needs the Go toolchain, copied from a pinned golang image (`FROM golang:... AS go`, then
# `COPY --from=go /usr/local/go /usr/local/go` and /usr/local/go/bin on the PATH).
#
# Docsy 0.17 and newer compile their SCSS with Dart Sass, which Hugo runs as `sass` from the PATH, and the image has
# none. Add the sass-embedded package to package.json's devDependencies: pinned and hashed by the lock file like the
# theme, the install puts it in node_modules/.bin, and the build puts that directory on the PATH.
FROM node:26.15.1-bookworm@sha256:46b1474ea201f33d5e7e48161021d9951de265d886ec0e638ebfb430ac3e84be AS build

# renovate: datasource=github-releases depName=gohugoio/hugo
ARG HUGO_VERSION=v0.173.2
ARG HUGO_SHA256_AMD64=39c0e752107a8c38249cc44d5202c702b449a691619f977c4d011bec052c8d02
ARG HUGO_SHA256_ARM64=403364b52817f753c4e14915b3f847e6ec4ece5c8628b21b8801c0cf1f7c7048
ARG TARGETARCH
RUN set -eu; \
    case "$TARGETARCH" in \
        amd64) sha256=$HUGO_SHA256_AMD64 ;; \
        arm64) sha256=$HUGO_SHA256_ARM64 ;; \
        *) echo "no pinned Hugo build for $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl --fail --silent --show-error --location --retry 3 -o /tmp/hugo.tar.gz \
        "https://github.com/gohugoio/hugo/releases/download/${HUGO_VERSION}/hugo_extended_${HUGO_VERSION#v}_linux-${TARGETARCH}.tar.gz"; \
    echo "$sha256  /tmp/hugo.tar.gz" | sha256sum --check --strict -; \
    tar -xzf /tmp/hugo.tar.gz -C /usr/local/bin hugo; \
    rm /tmp/hugo.tar.gz; \
    hugo version

WORKDIR /src
COPY . .

ARG HUGO_DIR=.
ARG PUBLIC_HOST=
ARG PUBLIC_PATH=
ARG GIT_COMMIT=
ARG YGG_ENVIRONMENT=
ENV HUGO_GIT_COMMIT=${GIT_COMMIT} \
    HUGO_YGG_ENVIRONMENT=${YGG_ENVIRONMENT}

RUN set -eu; \
    cd "$HUGO_DIR"; \
    if [ -f package-lock.json ]; then npm ci; fi; \
    export PATH="$PWD/node_modules/.bin:$PATH"; \
    if [ -n "$PUBLIC_HOST" ]; then base="https://$PUBLIC_HOST$PUBLIC_PATH/"; else base="$PUBLIC_PATH/"; fi; \
    hugo --environment production --minify --gc --baseURL "$base" --destination /out

FROM joseluisq/static-web-server:2.44.4@sha256:9816c7236b4ff2b591f0866870943efd56887803bf6fd4e7d7195790933b58d9

# Declared again: an argument lives in the stage that declares it.
ARG PUBLIC_PATH=
ARG GIT_COMMIT=
ARG YGG_ENVIRONMENT=

# The server has no shell, so nothing is run here: the site is copied under its path, and /healthz is a file of
# its own at the root. Port 8080, a numeric non-root user.
COPY --from=build /out/ /public${PUBLIC_PATH}/
COPY <<EOF /public/healthz
ok
EOF

# Hugo writes 404.html at the site's root (under the path): an address the site does not have is a 404.
ENV SERVER_PORT=8080 \
    SERVER_ROOT=/public \
    SERVER_ERROR_PAGE_404=/public${PUBLIC_PATH}/404.html

LABEL org.opencontainers.image.revision="${GIT_COMMIT}" \
      yggdrasil.built-for="${YGG_ENVIRONMENT}"

USER 65532:65532
EXPOSE 8080
