#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Vergleicht gepinnte Digests mit dem aktuellen Stand auf Docker Hub:
#   - Basis-Image python:<.python-version>-slim (Dockerfile)
#   - QEMU-Image tonistiigi/binfmt (BINFMT in .github/workflows/ci.yml)
# Weicht ein Digest ab, legt das Skript je Image ein Issue an oder ergänzt das offene mit
# gleichem Titel, sofern der neue Digest dort noch nicht steht. TROCKEN=1: nur ausgeben.
set -euo pipefail

hub() {  # $1 = Repository auf Docker Hub, $2 = Tag → "digest datum"
  curl -fsS --retry 3 "https://hub.docker.com/v2/repositories/$1/tags/$2" | python3 -c '
import json, sys
t = json.load(sys.stdin)
print(t["digest"], (t.get("tag_last_pushed") or t.get("last_pushed") or "?")[:10])'
}

pruefen() {  # $1 = Anzeigename, $2 = Repository, $3 = Tag, $4 = gepinnter Digest, $5 = Datei
  local name=$1 repo=$2 tag=$3 gepinnt=$4 datei=$5 stand aktuell datum titel text nummer
  [[ $gepinnt =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "$name: kein Digest in $datei gefunden" >&2; exit 1; }
  stand=$(hub "$repo" "$tag")
  read -r aktuell datum <<< "$stand"
  [[ $aktuell =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "$name: Docker Hub lieferte keinen Digest" >&2; exit 1; }
  if [ "$aktuell" = "$gepinnt" ]; then
    echo "$name: aktuell ($gepinnt)"
    return
  fi
  echo "$name: neuer Digest $aktuell vom $datum (gepinnt $gepinnt)"
  titel="Basis-Image: neuer Digest für $name"
  text="Gepinnt in \`$datei\`: \`$gepinnt\`
Aktuell auf Docker Hub: \`$aktuell\` (Tag zuletzt gepusht $datum, geprüft $(date -u +%F))

Übernehmen: Digest in \`$datei\` ersetzen, Version an der dritten Stelle erhöhen, PR, nach dem
Merge Tag und Release (docs/betrieb.md, Abschnitt 11)."
  [ "${TROCKEN:-}" = 1 ] && return
  nummer=$(gh issue list --state open --search "\"$titel\" in:title" --json number,title \
    --jq "map(select(.title == \"$titel\")) | .[0].number // empty")
  if [ -z "$nummer" ]; then
    gh issue create --title "$titel" --body "$text"
  elif gh issue view "$nummer" --json body,comments --jq '.body, .comments[].body' | grep -qF "$aktuell"; then
    echo "$name: Issue #$nummer nennt den Digest schon"
  else
    gh issue comment "$nummer" --body "$text"
  fi
}

# tr -d '\r': auch bei einem Checkout mit CRLF (Windows) passen die Muster.
python=$(tr -d '[:space:]' < .python-version)
basis=$(tr -d '\r' < Dockerfile | sed -n 's/^FROM python:\${PYTHON_VERSION}-slim@\(sha256:[0-9a-f]*\)$/\1/p')
pruefen "python:$python-slim" library/python "$python-slim" "$basis" Dockerfile

binfmt=$(tr -d '\r' < .github/workflows/ci.yml |
  sed -n 's/^  BINFMT: docker\.io\/tonistiigi\/binfmt:\([^@]*\)@\(sha256:[0-9a-f]*\)$/\1 \2/p')
read -r qemu_tag qemu_digest <<< "$binfmt"
pruefen "tonistiigi/binfmt:$qemu_tag" tonistiigi/binfmt "$qemu_tag" "$qemu_digest" .github/workflows/ci.yml
