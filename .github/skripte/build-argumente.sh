#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Liest die Build-Argumente aus ihrer jeweils einzigen Quelle und schreibt sie nach
# $GITHUB_OUTPUT: Python-Version aus .python-version, Version aus src/alertbridge/__init__.py,
# Commit aus $GITHUB_SHA (7 Zeichen für /healthz, voll fürs Label revision). Mit Tag als
# Argument wird zusätzlich geprüft, dass er v<VERSION> (Release) oder v<VERSION>-rc.<n>
# (Vorabversion) lautet.
set -euo pipefail

python=$(tr -d '[:space:]' < .python-version)
version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)
commit=${GITHUB_SHA:0:7}
revision=${GITHUB_SHA:-}
# Streng nach Format, denn die Werte stammen aus dem Repository (also auch aus einem PR) und
# landen in Build-Argumenten, Image-Tags und Release-Notizen. Ausgegeben wird bei einem
# Verstoß nur, welcher Wert nicht passt, nicht der Wert selbst.
x_y_z='^[0-9]+\.[0-9]+\.[0-9]+$'
[[ $python =~ $x_y_z ]] || { echo "::error::.python-version ist nicht x.y.z"; exit 1; }
[[ $version =~ $x_y_z ]] || { echo "::error::__version__ ist nicht x.y.z"; exit 1; }
[[ $revision =~ ^[0-9a-f]{40}$ ]] || { echo "::error::GITHUB_SHA ist kein voller Commit-Hash"; exit 1; }
{
  echo "python=$python"
  echo "version=$version"
  echo "commit=$commit"
  echo "revision=$revision"
} >> "${GITHUB_OUTPUT:-/dev/null}"
echo "PYTHON_VERSION=$python VERSION=$version GIT_COMMIT=$commit REVISION=$revision"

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
