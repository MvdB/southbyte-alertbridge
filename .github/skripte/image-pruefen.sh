#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Prüft ein Image: Laufzeit-Nutzer 10001:10001, /healthz zeigt genau v<version>+<commit>,
# nur TCP 8080 lauscht, SIGTERM beendet mit Exit-Code 0. Läuft gehärtet wie im Deployment,
# mit frei erfundener Konfiguration; Rainbow wird dabei nicht aufgerufen.
# Aufruf: image-pruefen.sh <image> <erwartete /healthz-Antwort>
set -euo pipefail

image=$1
erwartet=$2
name=ab-pruefung-$$
konfig=$(mktemp)
trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT
printf '%s\n' \
  RAINBOW_HOST=127.0.0.1:1 RAINBOW_APP_ID=ci RAINBOW_APP_SECRET=ci \
  RAINBOW_LOGIN=ci@beispiel.invalid RAINBOW_PASSWORD=ci \
  BRIDGE_ROUTES=ciToken_abcdefghijklmnopqrstu=bubble > "$konfig"

fehler() {
  echo "::error::$1"
  docker logs "$name" 2>&1 || true
  exit 1
}

nutzer=$(docker image inspect -f '{{.Config.User}}' "$image")
[ "$nutzer" = "10001:10001" ] || fehler "Laufzeit-Nutzer ist '$nutzer', erwartet 10001:10001"
groesse=$(docker image inspect -f '{{.Size}}' "$image" | awk '{printf "%.1f MB", $1 / 1000 / 1000}')

docker run -d --name "$name" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --env-file "$konfig" -p 127.0.0.1:18080:8080 "$image" > /dev/null
healthz=""
# Bis zu 30 s: Unter QEMU (arm64 auf amd64) startet Python deutlich langsamer.
for _ in $(seq 1 150); do
  healthz=$(curl -fsS http://127.0.0.1:18080/healthz 2> /dev/null) && break
  sleep 0.2
done
[ "$healthz" = "$erwartet" ] || fehler "/healthz liefert '$healthz', erwartet '$erwartet'"

ports=$(docker exec -i "$name" python - << 'PY'
ports = set()
for art in ("tcp", "tcp6", "udp", "udp6"):
    for zeile in open(f"/proc/net/{art}").read().splitlines()[1:]:
        f = zeile.split()
        if art.startswith("udp") or f[3] == "0A":  # 0A = LISTEN
            ports.add(f"{art[:3]}:{int(f[1].rsplit(':', 1)[1], 16)}")
print(" ".join(sorted(ports)))
PY
)
[ "$ports" = "tcp:8080" ] || fehler "Im Container lauscht '$ports', erwartet nur tcp:8080"

docker stop -t 15 "$name" > /dev/null
code=$(docker inspect -f '{{.State.ExitCode}}' "$name")
[ "$code" = "0" ] || fehler "Exit-Code nach SIGTERM ist $code, erwartet 0"
docker logs "$name" 2>&1 | grep -q '"ereignis": "beendet"' || fehler "Kein Ereignis 'beendet' im Log nach SIGTERM"

echo "healthz=$healthz nutzer=$nutzer groesse=$groesse ports=$ports sigterm=Exit $code"
{
  echo "healthz=$healthz"
  echo "nutzer=$nutzer"
  echo "groesse=$groesse"
} >> "${GITHUB_OUTPUT:-/dev/null}"
