#!/bin/sh
# The `build` check of a Hugo site: the Dockerfile builds the image a deploy builds, with the build arguments the
# stack passes, so the pull request is built with the Hugo, the theme and the Dart Sass a deploy uses. Hugo runs
# inside the build; a broken page or a theme that no longer installs fails it. Build only, no push and no run.
#
# Set PUBLIC_HOST and PUBLIC_PATH below to the site's address (the catalog's host and domain, and its `path`: empty
# for a host's root, /<repository> for a site under a shared host). The script refuses to run while the
# placeholder is there.
#
# yggdrasil.yml runs it in the pinned Docker CLI image (Alpine: no bash, so this is POSIX sh) with the CI engine's
# socket, from the repository's root. By hand, with your own engine:
#   docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD:/src" -w /src <image from yggdrasil.yml> sh ci/build.sh
set -eu

PUBLIC_HOST='<host>'
PUBLIC_PATH=

case $PUBLIC_HOST in
  *'<'*) echo "ci/build.sh: set PUBLIC_HOST at the top of the script to the site's host (it still has the placeholder $PUBLIC_HOST)" >&2; exit 2 ;;
esac

# The repository's root, wherever this is run from.
cd "$(dirname "$0")/.."

# The commit, as deploy.sh passes it; empty where the checkout is not a git repository git can read.
commit=$(git -c safe.directory='*' rev-parse HEAD 2>/dev/null || true)

# A tag of this run's own (the container's hostname is its id): two builds at once never share one.
tag="site-check:$(hostname)"
# The image is only built to prove the Dockerfile works: remove it afterwards, whatever the outcome.
trap 'docker image rm --force "$tag" >/dev/null 2>&1 || true' EXIT

DOCKER_BUILDKIT=1 docker build --tag "$tag" \
  --build-arg PUBLIC_HOST="$PUBLIC_HOST" \
  --build-arg PUBLIC_PATH="$PUBLIC_PATH" \
  --build-arg YGG_ENVIRONMENT=production \
  --build-arg GIT_COMMIT="$commit" \
  .
