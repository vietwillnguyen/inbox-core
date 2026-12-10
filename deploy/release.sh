#!/usr/bin/env bash
# Cut a demo release: tag the current main with the next demo-v* version and
# push the tag, which the deploy agent on the instance then deploys.
#
#   deploy/release.sh            # next patch version: demo-v0.1.4 -> demo-v0.1.5
#   deploy/release.sh 0.2.0      # an explicit version (demo-v0.2.0)
#   deploy/release.sh -y [...]   # do not ask before tagging and pushing
#
# It refuses unless the checkout is on main, the tree is clean and main matches
# the remote's main. RELEASE_REMOTE names the remote (default origin).
set -euo pipefail

remote=${RELEASE_REMOTE:-origin}
yes=0
version=
for arg in "$@"; do
  case $arg in
    -y|--yes) yes=1 ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    -*) echo "release: unknown option $arg" >&2; exit 2 ;;
    *) [ -z "$version" ] || { echo "release: one version only" >&2; exit 2; }
       version=${arg#demo-v}; version=${version#v} ;;
  esac
done

die() { echo "release: $*" >&2; exit 1; }

branch=$(git symbolic-ref --quiet --short HEAD || true)
[ "$branch" = main ] || die "not on main (on ${branch:-a detached HEAD})"
[ -z "$(git status --porcelain)" ] || die "the working tree is not clean"

git fetch --quiet --tags "$remote"
[ "$(git rev-parse HEAD)" = "$(git rev-parse "refs/remotes/$remote/main")" ] ||
  die "main is not the same as $remote/main; pull or push first"

latest=$(git tag --list 'demo-v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname | head -n 1)
if [ -z "$version" ]; then
  if [ -z "$latest" ]; then
    version=0.1.0
  else
    IFS=. read -r major minor patch <<<"${latest#demo-v}"
    version=$major.$minor.$((patch + 1))
  fi
fi
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version '$version' is not X.Y.Z"
tag=demo-v$version

git rev-parse --quiet --verify "refs/tags/$tag" >/dev/null && die "$tag already exists"
if [ -n "$latest" ] &&
   [ "$(printf '%s\n%s\n' "$latest" "$tag" | sort -V | tail -n 1)" != "$tag" ]; then
  die "$tag is not newer than $latest; the agent deploys only newer tags"
fi

echo "Tag:      $tag (latest ${latest:-none})"
echo "Commit:   $(git log -1 --format='%h %s')"
echo "Push to:  $remote"
if [ "$yes" != 1 ]; then
  printf 'Tag and push? [y/N] '
  read -r answer || answer=
  case $answer in y|Y|yes) ;; *) die "nothing tagged" ;; esac
fi

git tag -a "$tag" -m "demo $tag"
git push "$remote" "refs/tags/$tag"
echo "Pushed $tag; the agent deploys it within about five minutes."
