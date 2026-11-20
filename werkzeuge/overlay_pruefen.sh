#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Prüft vor dem Anwenden, dass Kustomize-Basis und Image eines Overlays zusammengehören:
#   1. Die Basis aus dem Repository ist auf einen vollen Commit-Hash festgelegt (kein Tag,
#      kein Branch, die sich verschieben lassen).
#   2. Das Image ist per Digest festgelegt.
#   3. Jedes Plattform-Image unter dem Digest trägt genau diesen Commit im Label
#      org.opencontainers.image.revision (setzt die CI beim Bau, siehe Dockerfile).
#   4. Die gerenderte Ausgabe enthält genau dieses Image (kubectl kustomize).
# Braucht docker (buildx imagetools, Lesezugriff auf die Registry), kubectl und python3.
# Aufruf: overlay_pruefen.sh <overlay-verzeichnis>
set -euo pipefail

overlay=${1:?Overlay-Verzeichnis fehlt}
datei=$overlay/kustomization.yaml
docker=${DOCKER:-docker}
kubectl=${KUBECTL:-kubectl}
[ -f "$datei" ] || { echo "Keine kustomization.yaml in $overlay" >&2; exit 2; }

fehler() { echo "FEHLER: $1" >&2; exit 1; }
ws='[[:space:]]*'

basis=$(grep -E "^$ws- https://github\.com/MvdB/southbyte-alertbridge//deploy/k8s\?" "$datei" || true)
[ "$(printf '%s' "$basis" | grep -c .)" = 1 ] || fehler "genau eine Remote-Basis southbyte-alertbridge//deploy/k8s erwartet"
commit=$(printf '%s' "$basis" | sed -nE 's/.*[?&]ref=([0-9a-f]{40})(&[^[:space:]]*)?[[:space:]]*$/\1/p')
[ -n "$commit" ] || fehler "Basis nicht auf einen vollen Commit-Hash festgelegt (ref=<40 Hex-Zeichen>)"

name=$(sed -nE "s/^${ws}newName:${ws}([^[:space:]]+)${ws}$/\1/p" "$datei")
digest=$(sed -nE "s/^${ws}digest:${ws}(sha256:[0-9a-f]{64})${ws}$/\1/p" "$datei")
{ [ -n "$name" ] && [ -n "$digest" ]; } ||
  fehler "Image nicht per newName und digest (sha256:<64 Hex-Zeichen>) festgelegt"

# Konfiguration je Plattform; bei einem Index eine Zuordnung Plattform -> Konfiguration.
konfiguration=$("$docker" buildx imagetools inspect "$name@$digest" --format '{{json .Image}}')
ergebnis=$(printf '%s' "$konfiguration" | python3 -c '
import json, sys
daten = json.load(sys.stdin)
bilder = daten.items() if "config" not in daten else [("einzeln", daten)]
for plattform, bild in bilder:
    labels = (bild.get("config") or {}).get("Labels") or {}
    print(plattform, labels.get("org.opencontainers.image.revision") or "-")
' | tr -d '\r')
[ -n "$ergebnis" ] || fehler "keine Image-Konfiguration für $name@$digest"
while read -r plattform revision; do
  [ "$revision" = "$commit" ] || fehler "$plattform: Label revision ist $revision, Basis ist $commit"
  echo "$plattform: Label revision = Basis-Commit"
done <<< "$ergebnis"

gerendert=$("$kubectl" kustomize "$overlay")
bilder=$(printf '%s\n' "$gerendert" | sed -nE "s/^${ws}image:${ws}([^[:space:]]+)${ws}$/\1/p" | sort -u)
[ "$bilder" = "$name@$digest" ] || fehler "gerendert wird nicht genau $name@$digest"
echo "Overlay passt: Basis $commit, Image $name@$digest"
