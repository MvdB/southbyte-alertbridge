# Betrieb

```
Absender-Pod ──HTTPS POST /hooks/<token>──▶ Bridge (ClusterIP) ──HTTPS über Proxy──▶ Rainbow
```

## 1. Vorbereiten

1. **Anwendung** im Rainbow-Hub anlegen (App-ID, App-Secret). Sandbox und Produktion sind
   getrennt; für die Produktion muss die App deployt sein.
2. **Technischer Nutzer** nur für die Bridge; unter seinem Namen erscheinen die Nachrichten.
3. **Mitgliedschaft:** Nutzer in die Bubble einladen, Einladung einmal im Client annehmen.
4. **Bubble-ID:** `python werkzeuge/rainbow_spike.py --bubbles` (liest `RAINBOW_*` aus `.env`).
5. **Token** je Bubble: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
6. **Zertifikat** für den Eingang: cert-manager, PKI des Hauses oder
   `werkzeuge/tls_zertifikate.sh` (braucht nur `bash` und `openssl`).

## 2. Konfiguration

Nur Umgebungsvariablen. Vorlage: `env.example` → `alertbridge.env`. Fehler meldet die Bridge
beim Start mit Variablennamen und endet mit Exit-Code 2.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `RAINBOW_HOST` | ja | `openrainbow.com` oder `sandbox.openrainbow.com` |
| `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET` | ja | Anwendung aus dem Rainbow-Hub |
| `RAINBOW_LOGIN`, `RAINBOW_PASSWORD` | ja | technischer Nutzer |
| `BRIDGE_ROUTES` | ja | `token1=bubbleId1,token2=bubbleId2:important`; Token mindestens 20 Zeichen aus `A–Z a–z 0–9 _ -` |
| `BRIDGE_TLS_CERT`, `BRIDGE_TLS_KEY` | ja | Zertifikat (mit Zwischenzertifikaten) und Schlüssel, PEM |
| `BRIDGE_OHNE_TLS` | nein | statt `BRIDGE_TLS_*`: `lokal` (nur `127.0.0.1`) oder `mesh` (Abschnitt 6) |
| `BRIDGE_PORT` | nein | Standard `8080`; im Cluster nicht ändern |
| `BRIDGE_MAX_CHARS` | nein | Standard `1000`, höchstens `4000` |
| `BRIDGE_LANG`, `LOG_LEVEL` | nein | Standard `de`, `INFO` |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | nein | Proxy nach Rainbow (Abschnitt 6) |
| `SSL_CERT_FILE` | nein | CA-Bundle für die Verbindung nach Rainbow, z. B. bei TLS-Inspektion |

**Dringlichkeit** je Route, optional hinter der Bubble-ID: `standard`, `information`,
`important`, `emergency` (Darstellung als Notfall ungeprüft, `docs/offene-punkte.md`).

**Format:** `NAME=wert`, ohne Anführungszeichen, ohne `export`. `docker run --env-file` und
`kubectl create secret --from-env-file` übernehmen Werte wörtlich. `uv run --env-file` nicht
verwenden: uv ersetzt `$…` und schneidet ab ` #` ab.

## 3. Image beziehen oder bauen

Jedes Release liegt öffentlich in der GitHub Container Registry; Digest und Commit stehen in
den Release-Notizen.

```bash
docker pull ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest>
```

Selbst bauen:

```bash
docker build \
  --build-arg PYTHON_VERSION="$(cat .python-version)" \
  --build-arg VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)" \
  --build-arg GIT_COMMIT="$(git rev-parse --short=7 HEAD)" \
  --build-arg REVISION="$(git rev-parse HEAD)" \
  -t southbyte-alertbridge .
```

Das Image läuft als Nutzer `10001:10001`, lauscht nur auf TCP 8080 und braucht etwa 24 MiB.

## 4. Starten

### Kubernetes

```bash
# 1. Zugangsdaten
kubectl create secret generic southbyte-alertbridge --from-env-file=alertbridge.env -n <namespace>

# 2. Zertifikat (mit cert-manager stattdessen beispiel-overlay/certificate.yaml)
bash werkzeuge/tls_zertifikate.sh ~/alertbridge-tls \
  southbyte-alertbridge.<namespace>.svc southbyte-alertbridge.<namespace>.svc.cluster.local
kubectl create secret tls southbyte-alertbridge-tls -n <namespace> \
  --cert="$HOME/alertbridge-tls/bridge/tls.crt" --key="$HOME/alertbridge-tls/bridge/tls.key"

# 3. Overlay: deploy/k8s/beispiel-overlay kopieren, alle <Platzhalter> ersetzen
#    (Namespace, Commit und Digest aus den Release-Notizen, Proxy-IP und -Port)

# 4. Prüfen und anwenden
bash werkzeuge/overlay_pruefen.sh <overlay>
kubectl apply --dry-run=server -k <overlay>
kubectl apply -k <overlay>
kubectl logs deploy/southbyte-alertbridge -n <namespace>   # „gestartet“
```

- Ohne Overlay startet nichts (`InvalidImageName`), und der Egress bleibt zu.
- Das Image zieht der Knoten: Er muss `ghcr.io` erreichen. Bei eigener Registry das Image
  spiegeln und `newName` anpassen; der Digest bleibt gleich.
- Das Zertifikat aus dem Skript gilt 90 Tage (`TAGE=…`). `ca/ca.crt` bekommen die Absender,
  `ca/ca.key` nie in den Cluster.

| Ablage | Variablen |
|---|---|
| Secret `southbyte-alertbridge` | `RAINBOW_*`, `BRIDGE_ROUTES`; optional `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` |
| ConfigMap `southbyte-alertbridge` (optional) | `BRIDGE_LANG`, `BRIDGE_MAX_CHARS`, `LOG_LEVEL` |
| fest im Deployment | `BRIDGE_TLS_CERT`, `BRIDGE_TLS_KEY` |

**Proxy aus einer ConfigMap** statt aus dem Secret, als Patch im Overlay
(`patches: [{path: proxy.yaml}]`). Wer die ConfigMap ändern darf, bestimmt dann den Weg der
Zugangsdaten.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: southbyte-alertbridge
spec:
  template:
    spec:
      containers:
        - name: alertbridge
          env:
            - name: HTTPS_PROXY
              valueFrom:
                secretKeyRef: null
                configMapKeyRef: {name: <configmap>, key: <schlüssel>}
```

### Docker

```bash
bash werkzeuge/tls_zertifikate.sh ~/alertbridge-tls localhost alertbridge
sudo chown -R 10001:10001 ~/alertbridge-tls/bridge
docker run --rm --env-file alertbridge.env \
  -e BRIDGE_TLS_CERT=/tls/tls.crt -e BRIDGE_TLS_KEY=/tls/tls.key \
  -v ~/alertbridge-tls/bridge:/tls:ro \
  -p 127.0.0.1:8080:8080 --read-only --cap-drop ALL --security-opt no-new-privileges \
  southbyte-alertbridge
curl --cacert ~/alertbridge-tls/ca/ca.crt https://localhost:8080/healthz
```

Port nie ohne Adresse veröffentlichen. Absender in Containern besser über ein eigenes
Docker-Netz ohne `-p`; URL dann `https://alertbridge:8080/hooks/<token>`.

### Lokal (Entwicklung, PowerShell)

```powershell
Get-Content -Encoding UTF8 alertbridge.env | Where-Object { $_ -match '^[A-Za-z_]\w*=' } | ForEach-Object { $n, $w = $_ -split '=', 2; Set-Item "env:$n" $w }
uv run python -m alertbridge
```

Ohne Zertifikat mit `BRIDGE_OHNE_TLS=lokal`.

### Ändern im Betrieb

- **Konfiguration:** wirkt nur beim Start. Kubernetes:
  `kubectl rollout restart deployment/southbyte-alertbridge -n <namespace>`. Docker:
  Container entfernen und neu erstellen; `docker restart` behält die alten Werte.
- **Zertifikat:** lädt die Bridge ohne Neustart nach.
- **Passwort oder App-Secret:** neuen Wert vorbereiten, in Rainbow ändern, sofort anwenden
  und neu starten, Funktionstest. Abgelehnte Logins zählen zur Kontosperre.
- **Token:** neue Route zusätzlich eintragen, neu starten, Absender umstellen, alte Route
  entfernen, neu starten.

Beim Start ruft die Bridge Rainbow nicht auf; der erste Login folgt mit der ersten Sendung.
Bei `SIGTERM` lässt sie laufende Sendungen bis zu 10 s fertig laufen.

## 5. Absender anbinden

URL: `https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`

- Der Absender muss der CA des Zertifikats vertrauen; die Prüfung nicht abschalten.
- Pod **und** Namespace des Absenders brauchen das Label
  `southbyte-alertbridge/absender: "true"`:
  `kubectl label namespace <namespace-des-absenders> southbyte-alertbridge/absender=true`
- Je Bubble oder Meldungsart ein eigenes Token.

Funktionstest aus dem Absender-Pod:

```bash
curl --cacert ca.crt -X POST \
  "https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>" \
  -H 'Content-Type: application/json' -d '{"text":"*Test* von der Bridge"}'
```

| Fall | Antwort |
|---|---|
| alles gesendet | `200`, Body `ok` |
| ungültige Eingabe | `4xx` |
| Rainbow-Fehler | `502` |
| Login-Sperre, Ratenlimit, mehr als 32 Webhooks gleichzeitig | `503` |
| länger als 15 s | `504` |
| mehr als 64 offene Verbindungen, TLS gescheitert, Anfrage nicht binnen 15 s da | Verbindung ohne Antwort geschlossen |

Die Bridge speichert nichts zwischen und sendet nacheinander über eine Anmeldung und eine
Verbindung. Deshalb: ein eigener technischer Nutzer, genau ein Replikat.

## 6. Netzwerk

- **Eingang:** nur ClusterIP, kein Ingress. Nur HTTPS ab TLS 1.2; Klartext bleibt ohne
  Antwort.
- **Zertifikatswechsel:** ohne Neustart. Ein kaputter neuer Stand ersetzt das gültige
  Zertifikat nicht. Ein abgelaufenes Zertifikat nimmt die Bridge nicht: Start endet mit
  Exit-Code 2, im Betrieb lehnt sie neue Verbindungen ab.
- **Service-Mesh statt Zertifikat:** `BRIDGE_OHNE_TLS=mesh`, Volume und `BRIDGE_TLS_*`
  entfernen, Probes auf `scheme: HTTP`. Nur mit mTLS im Modus „strict“; ohne Mesh ginge das
  Token im Klartext durchs Netz.
- **Token im Pfad:** Die Bridge schreibt kein Zugriffslog. Komponenten davor (Ingress,
  Reverse Proxy, Mesh-Sidecar) dürfen den Pfad auch nicht protokollieren. Setzt der Absender
  `HTTPS_PROXY`, gehört die Bridge in sein `NO_PROXY`.
- **NetworkPolicy:** eingehend nur TCP 8080 von gekennzeichneten Absendern; ausgehend in der
  Basis nur DNS. Den Weg zum Proxy öffnet `egress-proxy.yaml` im Overlay (IP und Port; eine
  NetworkPolicy kennt keine DNS-Namen). Policies addieren sich, und sie wirken nur mit einem
  Netz-Plugin, das sie umsetzt.
- **Proxy:** `HTTPS_PROXY`; ist nur `HTTP_PROXY` gesetzt, gilt er auch für HTTPS. Im Proxy
  `openrainbow.com:443` freigeben. Das Start-Log nennt im Feld `proxy`, welcher gilt.
- **TLS-Inspektion:** CA-Bundle einhängen, `SSL_CERT_FILE` darauf zeigen lassen. Wer das
  Bundle ändern darf, kann die Verbindung nach Rainbow mitlesen.
- Die Bridge folgt keinen HTTP-Weiterleitungen.

## 7. Datenschutz

- Alert-Texte landen in der Rainbow-Cloud. Inhalte möglichst schon im Absender schwärzen.
- Die Bridge loggt keine Inhalte, Tokens, Passwörter, Bubble- oder Nachrichten-IDs und keine
  Adressen der Absender, auf keiner Log-Stufe.
- Sie schreibt nur auf stdout und speichert nichts. Aufbewahrung der Logs regelt der
  Betreiber, die der Nachrichten Rainbow.

## 8. Logs

Je Ereignis eine JSON-Zeile auf stdout: `zeit`, `stufe`, `quelle`, `ereignis`, Zusatzfelder.

| Ereignis | Bedeutung |
|---|---|
| `gestartet` | Version, Routen, Rainbow-Host, `proxy`, `tls`, `tls_gueltig_tage` |
| `angemeldet`, `JWT erneuert` | Login bzw. Erneuern, `gueltig_min` |
| `Verbindung aufgebaut` | `verbindungen` = S2S-Verbindungen des Nutzers (erwartet 1) |
| `Verbindung gestört, baue sie neu auf` | Fehler vor dem einmaligen Neuaufbau |
| `Webhook` | eine Sendung: `route`, `zeichen`, `stuecke`, `nachrichten`, `status`, `dauer_ms`; bei Fehlern `fehler`, `gesendet`, `rainbow_status`, `rainbow_code` |
| `abgewiesen` | `404` unbekanntes Token; `grund`: `kopf`, `ausgelastet`, `verbindungen`, `tls` |
| `Login abgelehnt` | `rainbow_code`, `fehlversuche`, `sperre_s` |
| `TLS-Zertifikat …` | `neu geladen`, `nicht ladbar`, `abgelaufen` |
| `Eingang ohne TLS` | Start mit `BRIDGE_OHNE_TLS` |
| `Konfiguration ungültig` | Liste der Fehler beim Start |

**Überwachung:** `/healthz` prüft nur den Prozess, nicht den Weg nach Rainbow. Deshalb:
- ein regelmäßiger Bericht eines Absenders als Lebenszeichen;
- Alarm über einen anderen Kanal bei `"stufe": "ERROR"` (`Login abgelehnt`, `Webhook` mit
  Status ab 500, `TLS-Zertifikat …`) und bei `verbindungen` über 1.

## 9. Fehlerbilder

| Bild | Ursache | Abhilfe |
|---|---|---|
| Pod: `MountVolume.SetUp failed for volume "tls"` | Secret `southbyte-alertbridge-tls` fehlt im Namespace | Abschnitt 4, Schritt 2 |
| Pod: `InvalidImageName` | Overlay fehlt oder Digest-Platzhalter steht noch | Abschnitt 4, Schritt 3 |
| Exit 2, `Konfiguration ungültig` | Variable fehlt, Platzhalter, Anführungszeichen | genannte Variablen korrigieren |
| Exit 2, `TLS-Zertifikat nicht ladbar` | Datei fehlt, nicht lesbar für Nutzer 10001, Schlüssel passt nicht | Einhängen und Rechte prüfen |
| `TLS-Zertifikat abgelaufen` | Erneuerung ausgeblieben | Zertifikat erneuern; kein Neustart nötig |
| Absender meldet Zertifikatsfehler | CA unbekannt oder Name nicht im Zertifikat | CA hinterlegen, Namen prüfen |
| `curl` bekommt keine Antwort | Label an Pod oder Namespace fehlt, oder Klartext statt HTTPS | Abschnitt 5 |
| `404` | Token passt zu keiner Route | URL mit `BRIDGE_ROUTES` abgleichen |
| `400`, `411`, `413`, `414`, `415`, `431` | kein Text, keine Länge, über 64 KiB, Kopf über 8 KiB, nicht `application/json`, mehrdeutiger Kopf | Absender bzw. Proxy davor prüfen |
| `502`, `Login abgelehnt`, Code 401500 | Login, Passwort, App-ID oder Secret falsch | Werte und Host prüfen |
| `503`, `Login-Sperre aktiv` | 3 abgelehnte Logins (15 min) oder Kontosperre 401501 (60 min) | korrigieren, dann warten |
| `502`, `join: abgelehnt` o. ä. | vermutlich falsche Bubble-ID oder fehlende Mitgliedschaft | mit `--bubbles` prüfen |
| `502`, `Rainbow nicht erreichbar` | Egress, DNS, Proxy oder CA-Bundle | Abschnitt 6 |
| `503`, `Ratenlimit` oder `ausgelastet` | Rainbow antwortet `429` bzw. mehr als 32 Webhooks gleichzeitig | Menge im Absender senken |
| `504` | Sendung über 15 s | Netzweg und Proxy prüfen |
| `gesendet: 1/3` | späteres Stück gescheitert, frühere sind in der Bubble | Ursache wie oben |
| `verbindungen` über 1 | zweite Instanz mit demselben Nutzer | nur eine Instanz je Nutzer |
| geänderte Werte wirken nicht | nicht neu gestartet bzw. Container nicht neu erstellt | Abschnitt 4, „Ändern im Betrieb“ |

## 10. Warum keine Webframework-Abhängigkeit

Null Laufzeitabhängigkeiten: Die Stückliste besteht nur aus Basis-Image und eigenem Code.
`http.server` ist laut Python-Doku nicht für den Produktivbetrieb empfohlen; Ausgleich:

- höchstens 64 offene Verbindungen und 32 Webhooks gleichzeitig;
- Handshake, Kopf und Body zusammen binnen 15 s; Kopf höchstens 8 KiB und 32 Zeilen, Body
  höchstens 64 KiB;
- nur `GET /healthz` und `POST /hooks/<token>`, nur `application/json`, eine Anfrage je
  Verbindung; mehrdeutige Längenangaben `400`;
- Antworten enthalten nie Teile der Anfrage; kein Zugriffslog;
- Linkziele außer `http://`, `https://`, `mailto:` und `#` werden entschärft („#“ davor);
- Gesamtfrist je Aufruf nach Rainbow.

**Grenze:** gedacht für clusterinternen Alert-Verkehr hinter der NetworkPolicy. Ein
gekennzeichneter Absender kann den Eingang mit 64 offenen Verbindungen je bis zu 15 s
blockieren. Muss die Bridge breiter erreichbar sein, gehört ein Proxy davor
(`docs/offene-punkte.md`).

## 11. CI und Release

`.github/workflows/ci.yml` läuft bei jedem Pull Request und jedem Tag `v*`; Actions sind per
Commit-SHA gepinnt.

- **Pull Request:** Commit-Adressen, Geheimnisse, ruff, pytest; je Plattform Image bauen und
  prüfen, SBOM, Grype-Scan.
- **Tag** `v<VERSION>` oder `v<VERSION>-rc.<n>`: Push ins private Zwischenpaket, Prüfung und
  Scan des gepushten Images, erst dann Kopie ins öffentliche Paket, cosign-Signatur, Release
  mit Digest, Commit und SBOM-Dateien. Scheitert eine Prüfung, wird nichts veröffentlicht.

**Schwachstellen:** Jeder Fund ab `high` lässt den Lauf scheitern. Einziger Weg vorbei ist
eine Ausnahme in `.grype.yaml`:
- gebunden an CVE, Paketname, Version, Typ und Fix-Status; ändert sich eines, meldet sich
  der Fund wieder;
- `reason` mit `Entscheidung:`, `Quelle:`, `Verantwortlich:`, `Prüfen bis JJJJ-MM-TT`;
- nach dem Prüfdatum (höchstens 120 Tage voraus) scheitert die CI: neu bewerten anhand des
  Debian Security Trackers, verlängern oder beheben.

**Geheimnisse:** `.github/skripte/geheimnisse-pruefen.sh` prüft Dateien, Commits und
Nachrichten. Bei einem Fund zuerst das Geheimnis erneuern, dann entfernen. Lokal als Hook:

```bash
printf '#!/bin/sh\nexec bash .github/skripte/geheimnisse-pruefen.sh --vorgemerkt\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

**Commit-Adressen:** Autor, Committer und Tagger nur mit GitHub-noreply-Adresse. Lokal
`git config user.email <ID>+<login>@users.noreply.github.com`; auf GitHub „Keep my email
addresses private“ einschalten.

**Release:** Version in `src/alertbridge/__init__.py` erhöhen, mergen, annotierten Tag
pushen; die Tag-Nachricht wird zu den Release-Notizen.

```bash
git tag -a v<version> -m "Was sich ändert"
git push origin v<version>
```

**Pins aktualisieren:**
- Actions: Dependabot, wöchentlich, frühestens 14 Tage nach deren Release.
- Basis-Image: `basis-image.yml` prüft montags und legt bei neuer Python-Patch-Version oder
  neuem Digest ein Issue an. Dann Digest im `Dockerfile`, ggf. `.python-version` und
  `UV_VERSION` heben, Patch-Version erhöhen, PR, Tag. Überholte Ausnahmen in `.grype.yaml`
  entfernen.

**Signatur prüfen** (ab 0.5.2, cosign v3):

```bash
cosign verify ghcr.io/mvdb/southbyte-alertbridge@sha256:<digest> \
  --certificate-identity "https://github.com/MvdB/southbyte-alertbridge/.github/workflows/ci.yml@refs/tags/v<version>" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

SBOM und Provenienz hängen am Image:
`docker buildx imagetools inspect <image>@sha256:<digest> --format '{{json .SBOM}}'`.
