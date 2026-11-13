#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Vergleicht die gepinnten Images mit dem aktuellen Stand auf Docker Hub:
#   - neuere Patch-Version von Python als in .python-version (python:<x.y.z+n>-slim)
#   - Basis-Image python:<.python-version>-slim (Digest im Dockerfile)
#   - QEMU-Image tonistiigi/binfmt (BINFMT in .github/workflows/ci.yml)
# Der Digest-Vergleich allein genügt nicht: Nach einer neuen Patch-Version wandert der Tag
# der alten nicht mehr, ihr Digest bleibt also „aktuell“.
# Bei einem Fund legt das Skript ein Issue an oder ergänzt das offene mit gleichem Titel,
# sofern der neue Stand dort noch nicht steht. TROCKEN=1: nur ausgeben.
set -euo pipefail

HUB=https://hub.docker.com/v2/repositories

hub() {  # $1 = Repository auf Docker Hub, $2 = Tag → "digest datum"
  curl -fsS --retry 3 "$HUB/$1/tags/$2" | python3 -c '
import json, sys
t = json.load(sys.stdin)
print(t["digest"], (t.get("tag_last_pushed") or t.get("last_pushed") or "?")[:10])'
}

vorhanden() {  # $1 = Repository, $2 = Tag → Exit 0 bei 200, 1 bei 404, sonst Abbruch
  local status
  status=$(curl -sS --retry 3 -o /dev/null -w '%{http_code}' "$HUB/$1/tags/$2")
  case $status in
    200) return 0 ;;
    404) return 1 ;;
    *) echo "Docker Hub antwortete $status für $1:$2" >&2; exit 1 ;;
  esac
}

melden() {  # $1 = Titel, $2 = Text, $3 = Marke, an der ein schon gemeldeter Stand erkennbar ist
  local titel=$1 text=$2 marke=$3 nummer
  [ "${TROCKEN:-}" = 1 ] && return
  nummer=$(gh issue list --state open --search "\"$titel\" in:title" --json number,title \
    --jq "map(select(.title == \"$titel\")) | .[0].number // empty")
  if [ -z "$nummer" ]; then
    gh issue create --title "$titel" --body "$text"
  elif gh issue view "$nummer" --json body,comments --jq '.body, .comments[].body' | grep -qF "$marke"; then
    echo "Issue #$nummer nennt $marke schon"
  else
    gh issue comment "$nummer" --body "$text"
  fi
}

patch_pruefen() {  # $1 = Python-Version x.y.z aus .python-version
  local version=$1 linie patch neueste="" stand digest datum
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo ".python-version ist nicht x.y.z: $version" >&2; exit 1; }
  linie=${version%.*}
  patch=${version##*.}
  # Patch-Versionen sind fortlaufend; gesucht wird bis zur ersten, die es nicht gibt.
  while vorhanden library/python "$linie.$((patch + 1))-slim"; do
    patch=$((patch + 1))
    neueste=$linie.$patch
  done
  if [ -z "$neueste" ]; then
    echo "Python $linie: keine neuere Patch-Version als $version"
    return
  fi
  # Erst zuweisen, dann lesen: Nur so bricht set -e ab, wenn Docker Hub scheitert.
  stand=$(hub library/python "$neueste-slim")
  read -r digest datum <<< "$stand"
  echo "Python $linie: neuere Patch-Version $neueste (python:$neueste-slim, $digest vom $datum)"
  melden "Basis-Image: neue Patch-Version von Python $linie" \
    "\`.python-version\` steht auf \`$version\`. Auf Docker Hub gibt es \`python:$neueste-slim\`
(Digest \`$digest\`, Tag zuletzt gepusht $datum, geprüft $(date -u +%F)).

Übernehmen: \`.python-version\` und den Digest samt Kommentar im \`Dockerfile\` ersetzen;
\`UV_VERSION\` in \`.github/workflows/ci.yml\` auf eine uv-Version heben, die Python $neueste
kennt; Version an der dritten Stelle erhöhen, PR, nach dem Merge Tag und Release
(docs/betrieb.md, Abschnitt 11)." \
    "python:$neueste-slim"
}

digest_pruefen() {  # $1 = Anzeigename, $2 = Repository, $3 = Tag, $4 = gepinnter Digest, $5 = Datei
  local name=$1 repo=$2 tag=$3 gepinnt=$4 datei=$5 stand aktuell datum
  [[ $gepinnt =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "$name: kein Digest in $datei gefunden" >&2; exit 1; }
  stand=$(hub "$repo" "$tag")
  read -r aktuell datum <<< "$stand"
  [[ $aktuell =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "$name: Docker Hub lieferte keinen Digest" >&2; exit 1; }
  if [ "$aktuell" = "$gepinnt" ]; then
    echo "$name: aktuell ($gepinnt)"
    return
  fi
  echo "$name: neuer Digest $aktuell vom $datum (gepinnt $gepinnt)"
  melden "Basis-Image: neuer Digest für $name" \
    "Gepinnt in \`$datei\`: \`$gepinnt\`
Aktuell auf Docker Hub: \`$aktuell\` (Tag zuletzt gepusht $datum, geprüft $(date -u +%F))

Übernehmen: Digest in \`$datei\` ersetzen, Version an der dritten Stelle erhöhen, PR, nach dem
Merge Tag und Release (docs/betrieb.md, Abschnitt 11)." \
    "$aktuell"
}

# tr -d '\r': auch bei einem Checkout mit CRLF (Windows) passen die Muster.
python=$(tr -d '[:space:]' < .python-version)
patch_pruefen "$python"

# ${PYTHON_VERSION} steht wörtlich im Dockerfile und ist hier Teil des Suchmusters.
# shellcheck disable=SC2016
basis=$(tr -d '\r' < Dockerfile | sed -n 's/^FROM python:\${PYTHON_VERSION}-slim@\(sha256:[0-9a-f]*\)$/\1/p')
digest_pruefen "python:$python-slim" library/python "$python-slim" "$basis" Dockerfile

binfmt=$(tr -d '\r' < .github/workflows/ci.yml |
  sed -n 's/^  BINFMT: docker\.io\/tonistiigi\/binfmt:\([^@]*\)@\(sha256:[0-9a-f]*\)$/\1 \2/p')
read -r qemu_tag qemu_digest <<< "$binfmt"
digest_pruefen "tonistiigi/binfmt:$qemu_tag" tonistiigi/binfmt "$qemu_tag" "$qemu_digest" .github/workflows/ci.yml
