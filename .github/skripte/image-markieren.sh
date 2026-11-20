#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Kopiert ein geprüftes Image aus dem privaten Zwischenpaket unverändert ins öffentliche Paket
# und setzt dort den Versions-Tag. Danach muss der Tag auf genau den geprüften Digest zeigen,
# sonst scheitert der Schritt (und damit das Release).
# Laut Docker-Doku kopiert `imagetools create` mit nur einer Quelle den Index unverändert
# („carbon copy“); der Digest bleibt also gleich.
# Aufruf: image-markieren.sh <zwischenpaket>@sha256:<digest> <paket>:<tag>
set -euo pipefail

quelle=${1:?Quelle <name>@sha256:<digest> fehlt}
ziel=${2:?Ziel <name>:<tag> fehlt}
docker=${DOCKER:-docker}
digest=${quelle##*@}
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "::error::Quelle ohne Digest: $quelle"; exit 1; }
[[ $ziel =~ ^[a-z0-9./_-]+:[A-Za-z0-9_.-]+$ ]] || { echo "::error::Ziel ohne Tag: $ziel"; exit 1; }

"$docker" buildx imagetools create --tag "$ziel" "$quelle"
# Die Textausgabe nennt den Digest des Index in der ersten Zeile „Digest:“. Erst ganz lesen,
# dann auswerten: Ein vorzeitig endendes awk ließe docker an SIGPIPE scheitern (pipefail).
ausgabe=$("$docker" buildx imagetools inspect "$ziel")
tatsaechlich=$(awk '$1 == "Digest:" && !gefunden { print $2; gefunden = 1 }' <<< "$ausgabe")
if [ "$tatsaechlich" != "$digest" ]; then
  echo "::error::$ziel zeigt auf '${tatsaechlich:-nichts}', erwartet $digest"
  exit 1
fi
echo "$ziel -> $digest"
