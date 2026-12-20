#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Prüft Adressen in Commits und Tags. Erlaubt sind nur die noreply-Adressen von GitHub
# (persönlich, Bots, Web-Oberfläche), damit keine persönliche Adresse in die Historie gelangt.
# Bei einem Verstoß nennt das Skript Commit bzw. Tag und Feld, nie die Adresse selbst (sie
# stünde sonst im CI-Log).
# Aufruf:
#   autoren-pruefen.sh <basis> <kopf>   Autor und Committer aller Commits in basis..kopf (PR)
#   autoren-pruefen.sh --tag <tag>      Tagger des annotierten Tags (über die GitHub-API, weil
#                                       der Checkout Tags nicht verlässlich als Objekt holt) und
#                                       Autor und Committer ALLER vom getaggten Commit
#                                       erreichbaren Commits (Tag-Push). So fallen auch
#                                       Merge-Commits der Web-Oberfläche auf, die die
#                                       PR-Prüfung nie sieht. Braucht die ganze Historie.
set -euo pipefail

erlaubt='^([0-9]+\+)?[A-Za-z0-9-]+(\[bot\])?@users\.noreply\.github\.com$|^noreply@github\.com$'
verstoesse=0

pruefen() {  # $1 = Bezeichnung, $2 = Feld, $3 = Adresse
  if ! [[ $3 =~ $erlaubt ]]; then
    echo "::error::$1: $2-Adresse ist keine GitHub-noreply-Adresse"
    verstoesse=$((verstoesse + 1))
  fi
}

if [ "${1:-}" = "--tag" ]; then
  tag=${2:?Tag fehlt}
  : "${GITHUB_REPOSITORY:?}"
  ref=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$tag" --jq '.object.type + " " + .object.sha')
  if [ "${ref%% *}" != "tag" ]; then
    echo "::error::$tag ist kein annotierter Tag"
    exit 1
  fi
  daten=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/${ref#* }" --jq '.tagger.email + " " + .object.sha')
  read -r tagger commit <<< "$daten"
  pruefen "Tag $tag" Tagger "$tagger"
  if [ "$(git rev-parse --is-shallow-repository)" = true ]; then
    echo "::error::Flacher Checkout: für die Tag-Prüfung wird die ganze Historie gebraucht"
    exit 1
  fi
  anzahl=0
  while IFS=$'\t' read -r sha autor committer; do
    anzahl=$((anzahl + 1))
    pruefen "Commit ${sha:0:7}" Autor "$autor"
    pruefen "Commit ${sha:0:7}" Committer "$committer"
  done < <(git log --format='%H%x09%ae%x09%ce' "$commit")
  [ "$anzahl" -gt 0 ] || { echo "::error::Commit ${commit:0:7} nicht gefunden"; exit 1; }
  umfang="Tag $tag und $anzahl Commits bis ${commit:0:7}"
else
  basis=${1:?Basis-Commit fehlt}
  kopf=${2:?Kopf-Commit fehlt}
  anzahl=0
  while IFS=$'\t' read -r commit autor committer; do
    anzahl=$((anzahl + 1))
    pruefen "Commit ${commit:0:7}" Autor "$autor"
    pruefen "Commit ${commit:0:7}" Committer "$committer"
  done < <(git log --format='%H%x09%ae%x09%ce' "$basis..$kopf")
  umfang="$anzahl Commits"
fi

if [ "$verstoesse" -gt 0 ]; then
  echo "$verstoesse Verstöße ($umfang); nur GitHub-noreply-Adressen sind erlaubt" >&2
  exit 1
fi
if [ "${1:-}" = "--tag" ]; then
  echo "$umfang geprüft: nur GitHub-noreply-Adressen"
else
  echo "$umfang geprüft: Autor und Committer nur mit GitHub-noreply-Adresse"
fi
