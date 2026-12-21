#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Erzeugt eine kleine interne CA und ein Server-Zertifikat für den Eingang der Bridge
# (ECDSA P-256). Für Tests, die CI und Docker ohne eigene PKI; im Unternehmen besser die
# PKI des Hauses oder cert-manager verwenden (docs/betrieb.md, Abschnitte 1 und 4).
#
# Aufruf: tls_zertifikate.sh <Zielverzeichnis> <Name> [<Name> ...]
#   Zielverzeichnis außerhalb des Repositorys, z. B. ~/alertbridge-tls. In einem
#   Git-Arbeitsbaum bricht das Skript ab (auch in ignorierten Verzeichnissen) und legt nichts
#   an: Der CA-Schlüssel darf nie versehentlich committet werden.
#   Namen sind DNS-Namen oder IP-Adressen, unter denen Absender die Bridge erreichen.
#   Optional TAGE (Laufzeit des Server-Zertifikats, Standard 90).
# Ergebnis, in zwei getrennten Verzeichnissen:
#   <Ziel>/bridge/tls.crt, tls.key  nur dieses Verzeichnis in die Bridge einhängen
#                                    (BRIDGE_TLS_CERT, BRIDGE_TLS_KEY)
#   <Ziel>/ca/ca.crt                 an die Absender verteilen (sie müssen der CA vertrauen)
#   <Ziel>/ca/ca.key                 nie in einen Container; offline verwahren oder vernichten,
#                                    damit lassen sich weitere Zertifikate ausstellen
set -euo pipefail
# Git Bash unter Windows würde "/CN=…" sonst als Pfad umschreiben.
export MSYS_NO_PATHCONV=1

ziel=${1:?Zielverzeichnis fehlt}
shift
[ $# -ge 1 ] || { echo "Mindestens ein DNS-Name oder eine IP-Adresse" >&2; exit 2; }
tage=${TAGE:-90}

san=""
for name in "$@"; do
  if [[ $name =~ ^[0-9.]+$ || $name == *:* ]]; then
    san+="IP:$name,"
  else
    san+="DNS:$name,"
  fi
done
san=${san%,}

umask 077
ca="$ziel/ca"
bridge="$ziel/bridge"
# Nie in einen Git-Arbeitsbaum, auch nicht in ignorierte Verzeichnisse: Ignore-Regeln wie
# *.key würden sonst jeden Ort im Repository freigeben. Geprüft wird am nächsten schon
# vorhandenen Verzeichnis, bevor irgendetwas angelegt wird.
pruefort=$ziel
while [ ! -d "$pruefort" ]; do pruefort=$(dirname "$pruefort"); done
if command -v git > /dev/null && git -C "$pruefort" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
  echo "Abbruch: $ziel liegt in einem Git-Arbeitsbaum; der CA-Schlüssel gehört nicht ins Repository." >&2
  echo "Ziel außerhalb des Repositorys wählen, z. B. ~/alertbridge-tls." >&2
  exit 3
fi
mkdir -p "$ca" "$bridge"
# Im Zielverzeichnis statt unter /tmp: Mit MSYS_NO_PATHCONV fände ein Windows-openssl /tmp nicht.
erweiterungen="$ca/server.ext"
trap 'rm -f "$erweiterungen" "$ca/tls.csr"' EXIT
printf '%s\n' \
  "basicConstraints=critical,CA:FALSE" \
  "keyUsage=critical,digitalSignature" \
  "extendedKeyUsage=serverAuth" \
  "subjectAltName=$san" \
  "subjectKeyIdentifier=hash" \
  "authorityKeyIdentifier=keyid:always" > "$erweiterungen"

openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
  -subj "/CN=southbyte-alertbridge CA" \
  -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
  -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -keyout "$ca/ca.key" -out "$ca/ca.crt" 2> /dev/null
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=$1" \
  -keyout "$bridge/tls.key" -out "$ca/tls.csr" 2> /dev/null
openssl x509 -req -in "$ca/tls.csr" -CA "$ca/ca.crt" -CAkey "$ca/ca.key" \
  -set_serial "0x$(openssl rand -hex 16)" -days "$tage" -extfile "$erweiterungen" \
  -out "$bridge/tls.crt" 2> /dev/null
echo "CA: $ca/ca.crt (Schlüssel $ca/ca.key), Bridge: $bridge/ für $san ($tage Tage)"
