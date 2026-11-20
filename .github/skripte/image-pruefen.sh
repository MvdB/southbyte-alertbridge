#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Prüft ein Image: Laufzeit-Nutzer 10001:10001, /healthz zeigt per HTTPS genau
# v<version>+<commit>, derselbe Port antwortet nicht im Klartext, nur TCP 8080 lauscht,
# SIGTERM beendet mit Exit-Code 0. Läuft gehärtet wie im Deployment, mit frei erfundener
# Konfiguration und einem Wegwerf-Zertifikat; Rainbow wird dabei nicht aufgerufen.
# Aufruf: image-pruefen.sh <image> <erwartete /healthz-Antwort> <voller Commit-Hash>
# Der Commit muss im Label org.opencontainers.image.revision stehen: Daran prüft der Betrieb,
# dass Kustomize-Basis (ref=<Commit>) und Image zusammengehören.
set -euo pipefail

image=$1
erwartet=$2
revision=$3
name=ab-pruefung-$$
konfig=$(mktemp)
tls=$(mktemp -d)
trap 'docker rm -f "$name" > /dev/null 2>&1 || true; rm -rf "$tls" "$konfig"' EXIT
printf '%s\n' \
  RAINBOW_HOST=127.0.0.1:1 RAINBOW_APP_ID=ci RAINBOW_APP_SECRET=ci \
  RAINBOW_LOGIN=ci@beispiel.invalid RAINBOW_PASSWORD=ci \
  BRIDGE_ROUTES=ciToken_abcdefghijklmnopqrstu=bubble \
  BRIDGE_TLS_CERT=/tls/tls.crt BRIDGE_TLS_KEY=/tls/tls.key > "$konfig"
# Wegwerf-CA und -Zertifikat, lesbar für den Container-Nutzer 10001 (nur für diese Prüfung).
bash "$(dirname "$0")/../../werkzeuge/tls_zertifikate.sh" "$tls" localhost > /dev/null
chmod 755 "$tls" "$tls/bridge"
chmod 644 "$tls/bridge/tls.crt" "$tls/bridge/tls.key"

fehler() {
  echo "::error::$1"
  docker logs "$name" 2>&1 || true
  exit 1
}

nutzer=$(docker image inspect -f '{{.Config.User}}' "$image")
[ "$nutzer" = "10001:10001" ] || fehler "Laufzeit-Nutzer ist '$nutzer', erwartet 10001:10001"
label=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
[ "$label" = "$revision" ] || fehler "Label revision ist '$label', erwartet $revision"
groesse=$(docker image inspect -f '{{.Size}}' "$image" | awk '{printf "%.1f MB", $1 / 1000 / 1000}')

docker run -d --name "$name" --read-only --cap-drop ALL --security-opt no-new-privileges \
  --env-file "$konfig" -v "$tls/bridge:/tls:ro" -p 127.0.0.1:18080:8080 "$image" > /dev/null
healthz=""
# Bis zu 30 s: Unter QEMU (arm64 auf amd64) startet Python deutlich langsamer.
for _ in $(seq 1 150); do
  healthz=$(curl -fsS --cacert "$tls/ca/ca.crt" https://localhost:18080/healthz 2> /dev/null) && break
  sleep 0.2
done
[ "$healthz" = "$erwartet" ] || fehler "/healthz liefert per HTTPS '$healthz', erwartet '$erwartet'"
if curl -fsS --max-time 5 http://127.0.0.1:18080/healthz > /dev/null 2>&1; then
  fehler "Der Port antwortet im Klartext, erwartet nur HTTPS"
fi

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

echo "healthz=$healthz (HTTPS, kein Klartext) nutzer=$nutzer groesse=$groesse ports=$ports sigterm=Exit $code"
{
  echo "healthz=$healthz"
  echo "nutzer=$nutzer"
  echo "groesse=$groesse"
} >> "${GITHUB_OUTPUT:-/dev/null}"
