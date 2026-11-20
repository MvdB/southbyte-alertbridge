#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Sucht nach Geheimnissen, bevor sie veröffentlicht werden: private Schlüssel (PEM-Blöcke),
# Schlüssel- und Keystore-Dateien, Zugangs-Tokens bekannter Anbieter, JWTs und URLs mit
# Zugangsdaten. Geprüft werden Dateiinhalte, hinzugefügte Zeilen der Commits sowie Commit- und
# Tag-Nachrichten (die Tag-Nachricht wird zu den Release-Notizen). Ergänzt das Secret Scanning
# von GitHub, ersetzt es nicht. Ausgegeben werden nur Ort und Regel, nie der gefundene Wert.
#
# Aufruf:
#   geheimnisse-pruefen.sh                  Dateien, ganze Historie, alle Commit- und
#                                           Tag-Nachrichten (Release)
#   geheimnisse-pruefen.sh <basis> <kopf>   Dateien, Commits basis..kopf samt Nachrichten (PR)
#   geheimnisse-pruefen.sh --vorgemerkt     nur vorgemerkte Änderungen (pre-commit-Hook)
set -euo pipefail

# Name|erweiterter regulärer Ausdruck (grep -E). Die Muster passen nicht auf sich selbst.
REGELN=(
  "privater-schluessel|-----BEGIN ([A-Z0-9]+ )*PRIVATE KEY( BLOCK)?-----"
  "github-token|(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})"
  "aws-zugangsschluessel|(AKIA|ASIA)[0-9A-Z]{16}"
  "slack-token|xox[abprs]-[A-Za-z0-9-]{10,}"
  "slack-webhook|hooks\.slack\.com/services/T[A-Z0-9]+/B[A-Z0-9]+/[A-Za-z0-9]+"
  "google-api-key|AIza[0-9A-Za-z_-]{35}"
  "api-key-sk|sk-(ant-|proj-)?[A-Za-z0-9_-]{32,}"
  "jwt|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
  "url-mit-zugangsdaten|[a-z][a-z0-9+.-]*://[^/[:space:]:@\"'<>]+:[^/[:space:]@\"'<>]+@[^/[:space:]:@\"'<>]+"
)
# Nur für url-mit-zugangsdaten und nur für den gefundenen Treffer selbst (nicht die ganze
# Zeile): URLs zu reservierten Beispiel-Hosts nach RFC 2606, etwa
# http://nutzer:geheim@proxy.beispiel.invalid:3128
BEISPIELHOST='@([^@]*\.)?(invalid|example|test|localhost)$|@([^@]*\.)?example\.(com|net|org)$'
SCHLUESSELDATEI='\.(key|pem|p8|p12|pfx|jks|keystore)$|(^|/)id_(rsa|dsa|ecdsa|ed25519)$'

funde=0
melden() {  # $1 = Ort, $2 = Regel
  local ort=$1 regel
  # Auch ein Ort (Dateiname, Tag-Name) kann ein Geheimnis enthalten; dann wird er verdeckt.
  for regel in "${REGELN[@]}"; do
    if grep -qE -e "${regel#*|}" <<< "$ort"; then
      ort="<Ort verdeckt: enthält selbst ein Geheimnis>"
      break
    fi
  done
  echo "::error::$ort: $2 (Wert nicht ausgegeben)"
  funde=$((funde + 1))
}

treffer_zeilen() {  # $1 = Regel, $2 = Muster, $3 = Datei mit Inhalten; gibt Zeilennummern aus
  # -o: jeder Treffer einzeln als "<zeile>:<treffer>"; ausgenommen wird nur ein Treffer selbst.
  if [ "$1" = url-mit-zugangsdaten ]; then
    grep -noE -e "$2" "$3" | grep -vE -e "$BEISPIELHOST" | cut -d: -f1 | sort -un
  else
    grep -noE -e "$2" "$3" | cut -d: -f1 | sort -un
  fi
}

zeilen_pruefen() {  # stdin: "<Ort>\t<Inhalt>" je Zeile
  local stand inhalt regel name nr
  stand=$(mktemp)
  inhalt=$(mktemp)
  cat > "$stand"
  cut -f2- "$stand" > "$inhalt"
  for regel in "${REGELN[@]}"; do
    name=${regel%%|*}
    while IFS= read -r nr; do
      melden "$(sed -n "${nr}p" "$stand" | cut -f1)" "$name"
    done < <(treffer_zeilen "$name" "${regel#*|}" "$inhalt" || true)
  done
  rm -f "$stand" "$inhalt"
}

dateinamen_pruefen() {  # stdin: Pfade
  local pfad
  while IFS= read -r pfad; do
    melden "$pfad" "schluesseldatei"
  done < <(grep -E -e "$SCHLUESSELDATEI" || true)
}

# Hinzugefügte Zeilen eines Patches als "<commit>:<datei>\t<inhalt>".
patch_zeilen() {  # $1 = Beschriftung für vorgemerkte Änderungen, stdin: git log -p bzw. git diff
  awk -v vorgabe="$1" '
    /^commit [0-9a-f]+$/ { c = substr($2, 1, 7); next }
    /^\+\+\+ / { f = substr($0, 5); sub(/^b\//, "", f); next }
    /^\+/ { print (c != "" ? c : vorgabe) ":" f "\t" substr($0, 2) }'
}

# Nachrichten als "<commit>:<Commit-Nachricht>\t<zeile>" bzw. "<tag>:<Tag-Nachricht>\t<zeile>".
nachricht_zeilen() {  # stdin: Kopfzeilen "@@commit <sha>" bzw. "@@tag <name>", dann die Nachricht
  awk '
    /^@@commit [0-9a-f]+$/ { o = substr($2, 1, 7) ":<Commit-Nachricht>"; next }
    /^@@tag / { o = $2 ":<Tag-Nachricht>"; next }
    { print o "\t" $0 }'
}

# Die Prüffunktionen zählen Funde in $funde; sie laufen deshalb nie hinter einer Pipe (dort
# wären sie eine Subshell, und der Zähler ginge verloren), sondern lesen per < <(...).
baum_pruefen() {
  dateinamen_pruefen < <(git ls-files)
  # Je getrackte Textdatei: "<datei>:<zeile>\t<inhalt>"
  zeilen_pruefen < <(git grep -I -n -e '' -- . |
    awk -F: '{ o = $1 ":" $2; sub(/^[^:]*:[^:]*:/, ""); print o "\t" $0 }')
}

if [ "${1:-}" = "--vorgemerkt" ]; then
  dateinamen_pruefen < <(git diff --cached --name-only --diff-filter=AR)
  zeilen_pruefen < <(git diff --cached --no-color --unified=0 | patch_zeilen vorgemerkt)
  umfang="vorgemerkte Änderungen"
elif [ $# -eq 2 ]; then
  baum_pruefen
  dateinamen_pruefen < <(git diff --name-only --diff-filter=AR "$1" "$2")
  zeilen_pruefen < <(git log -p --no-color --unified=0 --format='commit %H' "$1..$2" | patch_zeilen "?")
  zeilen_pruefen < <(git log --format='@@commit %H%n%B' "$1..$2" | nachricht_zeilen)
  umfang="getrackte Dateien und $(git rev-list --count "$1..$2") Commits samt Nachrichten"
else
  baum_pruefen
  dateinamen_pruefen < <(git log --all --name-only --format= --diff-filter=AR | sort -u)
  zeilen_pruefen < <(git log --all -p --no-color --unified=0 --format='commit %H' | patch_zeilen "?")
  zeilen_pruefen < <(git log --all --format='@@commit %H%n%B' | nachricht_zeilen)
  zeilen_pruefen < <(git for-each-ref refs/tags --format='@@tag %(refname:short)%0a%(contents)' |
    nachricht_zeilen)
  umfang="getrackte Dateien, alle $(git rev-list --all --count) Commits und $(git tag | grep -c . || true) Tags samt Nachrichten"
fi

if [ "$funde" -gt 0 ]; then
  echo "$funde Funde in: $umfang. Geheimnis widerrufen bzw. erneuern, dann entfernen (docs/betrieb.md, Abschnitt 11)." >&2
  exit 1
fi
echo "Keine Geheimnisse gefunden in: $umfang"
