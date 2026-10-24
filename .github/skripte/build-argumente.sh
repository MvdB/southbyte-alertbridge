#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Liest die Build-Argumente aus ihrer jeweils einzigen Quelle und schreibt sie nach
# $GITHUB_OUTPUT: Python-Version aus .python-version, Version aus src/alertbridge/__init__.py,
# Commit (7 Zeichen) aus $GITHUB_SHA. Mit Tag als Argument wird zusätzlich geprüft, dass er
# v<VERSION> (Release) oder v<VERSION>-rc.<n> (Vorabversion) lautet.
set -euo pipefail

python=$(tr -d '[:space:]' < .python-version)
version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)
commit=${GITHUB_SHA:0:7}
if [ -z "$python" ] || [ -z "$version" ] || [ ${#commit} -ne 7 ]; then
  echo "::error::Build-Argumente unvollständig (Python '$python', Version '$version', Commit '$commit')"
  exit 1
fi
{
  echo "python=$python"
  echo "version=$version"
  echo "commit=$commit"
} >> "${GITHUB_OUTPUT:-/dev/null}"
echo "PYTHON_VERSION=$python VERSION=$version GIT_COMMIT=$commit"

if [ $# -ge 1 ]; then
  tag=$1
  if [ "$tag" = "v$version" ]; then
    vorab=false
  elif [[ "$tag" =~ ^v${version//./\\.}-rc\.[0-9]+$ ]]; then
    vorab=true
  else
    echo "::error::Tag $tag passt nicht zur Version $version (erwartet v$version oder v$version-rc.<n>)"
    exit 1
  fi
  {
    echo "image_tag=${tag#v}"
    echo "vorab=$vorab"
  } >> "${GITHUB_OUTPUT:-/dev/null}"
  echo "Tag $tag: Image-Tag ${tag#v}, Vorabversion $vorab"
fi
