# Betrieb

```
Absender-Pod ──POST /hooks/<token>──▶ Bridge (ClusterIP) ──HTTPS ausgehend, ggf. via Proxy──▶ Rainbow
```

Die Bridge nimmt nur clusterintern Anfragen an und baut selbst nur ausgehende
HTTPS-Verbindungen auf. Rainbow ruft sie nie zurück.

## 1. Rainbow vorbereiten

1. **Anwendung:** im Rainbow-Hub (developers.openrainbow.com) anlegen. Das liefert App-ID
   und App-Secret.
   - Sandbox- und Produktions-Apps sind getrennt; eine Sandbox-App-ID gilt nicht in der
     Produktion und umgekehrt.
   - Für die Produktion muss die App im Hub deployt sein, und der Betreiber braucht ein
     Rainbow-Abonnement.
2. **Technischer Nutzer:** einen eigenen Rainbow-Nutzer für die Bridge anlegen, z. B.
   „Alert Bridge“. Die Nachrichten erscheinen unter seinem Namen; die Bridge meldet sich mit
   seinem Login und Passwort an.
3. **Mitgliedschaft:**
   - Der Eigentümer der Bubble lädt den technischen Nutzer als Mitglied ein.
   - Der Nutzer nimmt die Einladung einmal im Rainbow-Client an.
   - Die Bubble bleibt geschlossen, ohne öffentlichen Einladungslink.
4. **Bubble-ID ermitteln:** `python werkzeuge/rainbow_spike.py --bubbles`.
   - Der Befehl liest `RAINBOW_*` aus der `.env`, meldet sich genau einmal an und zeigt Name
     und ID der Bubbles des Nutzers.
   - Ausgegeben wird nur auf der Konsole.
5. **Tokens erzeugen:** je Bubble bzw. Meldungsart eines, z. B. mit
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Tokens sind Geheimnisse,
   wie die Pfade von Slack-Webhooks.

## 2. Konfiguration

Nur über Umgebungsvariablen; Vorlage ist `env.example`. Fehler meldet die Bridge beim Start
gesammelt, nur mit Variablennamen, und endet mit Exit-Code 2.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `RAINBOW_HOST` | ja | `openrainbow.com` (Betrieb) oder `sandbox.openrainbow.com` |
| `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET` | ja | Anwendung aus dem Rainbow-Hub |
| `RAINBOW_LOGIN`, `RAINBOW_PASSWORD` | ja | technischer Nutzer |
| `BRIDGE_ROUTES` | ja | `token1=bubbleId1,token2=bubbleId2:important`; Token mindestens 20 Zeichen aus `A–Z a–z 0–9 _ -`; Dringlichkeit je Route optional (siehe unten) |
| `BRIDGE_PORT` | nein | Standard `8080`; muss zu `containerPort` im Deployment passen (dort 8080) |
| `BRIDGE_MAX_CHARS` | nein | Standard `1000`, höchstens `4000` |
| `BRIDGE_LANG` | nein | Standard `de` |
| `LOG_LEVEL` | nein | Standard `INFO` |
| `GIT_COMMIT` | nein | setzt der Image-Bau; erscheint als `v<version>+<commit>` |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | nein | Proxy für die Verbindung zu Rainbow, siehe Abschnitt 6 |
| `SSL_CERT_FILE` | nein | eigenes CA-Bundle, z. B. bei TLS-Inspektion |

**Dringlichkeit je Route:** Hinter der Bubble-ID steht optional `:<stufe>`. Alle Nachrichten
dieser Route erscheinen in Rainbow mit dieser Dringlichkeit; die Namen folgen der englischen
Rainbow-Oberfläche.

| Wert | Rainbow-Oberfläche (englisch / deutsch) | Hinweis |
|---|---|---|
| `standard` (oder ohne Angabe) | Standard / Standard | normale Nachricht |
| `information` | Information / Information | |
| `important` | Important / Wichtig | |
| `emergency` | Emergency / Notfall | Darstellung als Notfall noch nicht geprüft (`docs/offene-punkte.md`) |

Dieselbe Bubble kann über mehrere Tokens mit verschiedenen Stufen erreicht werden, z. B.
`token-a=<bubbleId>,token-b=<bubbleId>:important`. Der Absender wählt die Stufe dann über
die Webhook-URL.

**Format der `.env`:** `NAME=wert`, ohne Anführungszeichen, ohne `export`, Kommentare nur
als eigene Zeile.
- Wörtlich übernehmen `docker run --env-file` und `kubectl create secret --from-env-file`,
  geprüft mit `$`, `#`, `\`, `%`, Anführungszeichen und `=` im Wert.
- **Nicht** wörtlich arbeitet `uv run --env-file`: uv ersetzt `$…` und `${…}`, schneidet ab
  ` #` ab und verwirft nach einem Parse-Fehler alle folgenden Zeilen. Ein Passwort mit `$`
  kommt dann falsch an, und Rainbow lehnt den Login ab.
- Anführungszeichen oder Leerzeichen am Rand eines Werts weist die Bridge beim Start
  zurück, damit sie nicht als falsches Passwort Fehlversuche erzeugen.

## 3. Image bauen

Die Python-Version steht nur in `.python-version`, die Bridge-Version nur in
`src/alertbridge/__init__.py`. Der Bau bricht ab, wenn das Basis-Image, `PYTHON_VERSION` und
`VERSION` nicht zusammenpassen.

```bash
docker build \
  --build-arg PYTHON_VERSION="$(cat .python-version)" \
  --build-arg VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)" \
  --build-arg GIT_COMMIT="$(git rev-parse --short=7 HEAD)" \
  -t southbyte-alertbridge .
```

PowerShell:

```powershell
$py = (Get-Content .python-version).Trim()
$ver = (Select-String -Path src/alertbridge/__init__.py -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
docker build --build-arg PYTHON_VERSION=$py --build-arg VERSION=$ver --build-arg GIT_COMMIT=$(git rev-parse --short=7 HEAD) -t southbyte-alertbridge .
```

Eigenschaften des Images:

| Eigenschaft | Wert |
|---|---|
| Basis | `python:3.14.10-slim`, per Digest gepinnt |
| Plattformen | `linux/amd64`, `linux/arm64` |
| Zusätzlich installiert | nichts |
| Größe laut `docker image inspect` | amd64 119,8 MB, arm64 144,9 MB (steht je Release im Beleg) |
| Download des Basis-Images (komprimiert, amd64) | 43,5 MB |
| Anteil der Bridge | etwa 0,1 MB (Quelltext 66 KB) |
| Laufzeit-Nutzer | `10001:10001` |
| Lauschender Port | nur TCP 8080 |
| Speicher nach Start und einer Anfrage | 24 MiB |

## 4. Starten

**Lokal mit Docker:**

```bash
docker run --rm --env-file .env -p 127.0.0.1:8080:8080 \
  --read-only --cap-drop ALL --security-opt no-new-privileges southbyte-alertbridge
curl http://127.0.0.1:8080/healthz      # → v<version>+<commit>
```

**Lokal ohne Container (Entwicklung, PowerShell):** Zuerst die `.env` wörtlich laden.
Danach starten; die Variablen gelten nur in diesem Terminal.

```powershell
Get-Content -Encoding UTF8 .env | Where-Object { $_ -match '^[A-Za-z_]\w*=' } | ForEach-Object { $n, $w = $_ -split '=', 2; Set-Item "env:$n" $w }
uv run python -m alertbridge
```

Ist dem installierten uv die Version aus `.python-version` noch unbekannt, uv aktualisieren
oder vorübergehend `uv run --python 3.14 …` verwenden.

**Kubernetes:** Die Kustomize-Basis liegt in `deploy/k8s` (ohne Namespace). Am
einfachsten entsteht das Secret aus derselben `.env`. Zeilen für `werkzeuge/` (`SPIKE_*`)
stören nicht, gehören aber nicht hinein.

```bash
kubectl create secret generic southbyte-alertbridge --from-env-file=.env -n <namespace>
kubectl apply -k deploy/k8s -n <namespace>
```

Wer nicht geheime Werte getrennt pflegen will, legt sie in eine ConfigMap gleichen Namens.
Das Deployment liest zuerst die ConfigMap (optional) und dann das Secret; bei gleichem
Schlüssel gewinnt laut Kubernetes die letzte Quelle, also das Secret.

| Ablage | Variablen |
|---|---|
| ConfigMap (optional) | `RAINBOW_APP_ID`, `BRIDGE_PORT`, `BRIDGE_LANG`, `BRIDGE_MAX_CHARS`, `LOG_LEVEL` |
| Secret | `RAINBOW_HOST`, `RAINBOW_APP_SECRET`, `RAINBOW_LOGIN`, `RAINBOW_PASSWORD`, `BRIDGE_ROUTES` (die Tokens), `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` |

`RAINBOW_HOST`, die Proxy-Variablen und `SSL_CERT_FILE` bestimmen, wohin Login und Passwort
gehen. Sie stehen deshalb im Secret, auch ohne Zugangsdaten in der URL: Wer sie ändern
kann, kann die Zugangsdaten an einen eigenen Host umleiten. Aus demselben Grund darf die
ConfigMap nur ändern, wer auch das Secret lesen darf: Über sie lässt sich jede
Umgebungsvariable setzen, die nicht im Secret steht, etwa ein Proxy.

```bash
kubectl create configmap southbyte-alertbridge --from-env-file=konfig.env -n <namespace>
kubectl create secret generic southbyte-alertbridge --from-env-file=.env -n <namespace>
```

- Den Port bestimmt `containerPort: 8080` im Deployment; Probes und Service hängen daran.
  Ein abweichender `BRIDGE_PORT` braucht dort dieselbe Zahl.
- Image-Name und Tag stehen in `deploy/k8s/kustomization.yaml` (`images:`) und lassen sich
  im Overlay überschreiben, z. B. auf einen Digest.
- Für die private Registry ein Image-Pull-Secret am ServiceAccount des Namespace oder per
  Overlay ergänzen.
- `deploy/k8s/secret.example.yaml` und `deploy/k8s/configmap.example.yaml` zeigen nur den
  Aufbau.

**Konfiguration ändern:** Die Bridge liest ihre Umgebung nur beim Start des Containers.
- Docker übernimmt `--env-file` beim Erstellen des Containers. `docker restart` und
  `docker stop`/`docker start` behalten die alten Werte (geprüft). Nach einer Änderung den
  Container entfernen und mit demselben `docker run` neu erstellen.
- In Kubernetes entsteht die Umgebung aus Secret und ConfigMap beim Start des Containers.
  Für ConfigMaps sagt die Kubernetes-Doku ausdrücklich, dass sie als Umgebungsvariablen
  nicht nachgeführt werden und einen Neustart des Pods brauchen. Nach einer Änderung an
  Secret oder ConfigMap deshalb:
  `kubectl rollout restart deployment/southbyte-alertbridge -n <namespace>`.

**Zugangsdaten wechseln** (Passwort des technischen Nutzers oder App-Secret): Abgelehnte
Logins zählen bei Rainbow zur Kontosperre. Deshalb in dieser Reihenfolge, ohne Pause
zwischen Schritt 2 und 3:
1. `.env` bzw. Secret mit dem neuen Wert vorbereiten, noch nicht anwenden.
2. In Rainbow das Passwort ändern bzw. im Rainbow-Hub das App-Secret erneuern.
3. Neue Werte anwenden und die Bridge neu starten, wie oben unter „Konfiguration ändern“.
4. Funktionstest (Abschnitt 5): `200`, im Log `angemeldet`.

Zwischen Schritt 2 und 3 arbeitet die laufende Bridge mit ihrem JWT weiter und meldet sich
erst neu an, wenn er abläuft oder Rainbow `401` antwortet. Scheitern Logins, pausiert die Bridge nach 3 Ablehnungen 15 Minuten (`docs/rainbow-s2s.md`); aus
eigenem Antrieb treibt sie das Konto also nicht in die Sperre.

**Tokens wechseln** ohne Unterbrechung: das neue Token als zusätzliche Route zur selben
Bubble eintragen (`<alt>=<bubbleId>,<neu>=<bubbleId>`), neu starten, den Absender umstellen,
die alte Route entfernen und noch einmal neu starten.

Beim Start ruft die Bridge Rainbow nicht auf; der erste Login folgt mit der ersten Sendung.
`/healthz` prüft nur, ob der Prozess antwortet. Bei `SIGTERM` nimmt die Bridge keine neuen
Anfragen mehr an, lässt laufende Sendungen bis zu 10 s fertig laufen und endet mit Exit-Code
0 (`terminationGracePeriodSeconds: 15`).

## 5. Absender anbinden

Die Slack-Webhook-URL des Absenders ersetzen durch
`http://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`.

Der Name folgt dem Kubernetes-Schema `<service>.<namespace>.svc.<cluster-domain>`. Die
Cluster-Domain ist meist `cluster.local`, kann aber abweichen. Aus einem Pod heraus reicht
über die DNS-Suchliste meist auch `southbyte-alertbridge.<namespace>.svc`.

Für mehrere Bubbles oder Meldungsarten bekommt jede ihr eigenes Token. Kann der Absender je
Meldungsart eine eigene Webhook-URL eintragen, landen die Arten so in verschiedenen Bubbles
oder mit verschiedener Dringlichkeit in derselben Bubble.

Der Absender-Pod **und** sein Namespace brauchen das Label
`southbyte-alertbridge/absender: "true"`, sonst blockt die NetworkPolicy:

```bash
kubectl label namespace <namespace-des-absenders> southbyte-alertbridge/absender=true
# und im Pod-Template des Absenders:  metadata.labels: southbyte-alertbridge/absender: "true"
```

Antworten der Bridge:

| Fall | Antwort |
|---|---|
| alles gesendet | `200` mit Body `ok` |
| ungültige Eingabe | `4xx` |
| Rainbow-Fehler | `502` |
| Login-Sperre, Ratenlimit oder mehr als 32 Webhooks gleichzeitig | `503` |
| Zeitüberschreitung | `504` |
| mehr als 64 offene Verbindungen, oder Kopf und Body nicht binnen 15 s angekommen | Verbindung wird ohne Antwort geschlossen |

Die Bridge speichert keine Alerts zwischen. Treffen mehrere Webhooks gleichzeitig ein,
sendet sie sie nacheinander über eine Anmeldung und eine Rainbow-Verbindung. Jeder Webhook
wartet dabei höchstens 15 s, sonst `504`. Mehr als 32 gleichzeitige Webhooks weist die
Bridge sofort mit `503` ab; `/healthz` bleibt davon unberührt. Wiederholt wird nur einmal nach einem Neuaufbau
der Verbindung (siehe `docs/rainbow-s2s.md`).

**Ein Prozess je Rainbow-Nutzer.** Jede laufende Instanz der Bridge hält eine eigene
Anmeldung und Verbindung. Deshalb bekommt die Bridge einen eigenen technischen Nutzer, den
kein Mensch im Rainbow-Client verwendet, und das Deployment läuft mit genau einem Replikat
(`strategy: Recreate`).

**Mit Docker ohne Kubernetes,** wenn der Absender auf demselben Host als Container läuft:
- Bridge mit `-p 8091:8080` veröffentlichen (Port nach Bedarf). Die Bridge ist damit auch
  von anderen Rechnern im Netz erreichbar; geschützt ist sie dann nur durch das Token.
- Den Absender-Container mit `--add-host=host.docker.internal:host-gateway` starten und
  `http://host.docker.internal:8091/hooks/<token>` als Webhook-URL eintragen.
- Läuft auf dem Host Watchtower o. ä., die Bridge per Label davon ausnehmen
  (`com.centurylinklabs.watchtower.enable=false`), damit sie nicht ungeprüft getauscht wird.

**Funktionstest** aus dem Absender-Pod oder von einem Rechner, der die Bridge erreicht:

```bash
curl -X POST "http://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>" \
  -H 'Content-Type: application/json' -d '{"text":"*Test* von der Bridge"}'
# → ok, und die Nachricht steht in der Bubble; im Log ein „Webhook“ mit Status 200
```

## 6. Netzwerk

- **Eingehend:** kein Ingress, kein NodePort, kein LoadBalancer. Der Service ist ClusterIP.
- **NetworkPolicy:** Ohne Policy ist ein Pod in Kubernetes für jeden Verkehr offen. Die
  Policy `deploy/k8s/networkpolicy.yaml` gehört zur Bridge und schottet nur deren Pod ab.
  - **Eingehend** erlaubt sie nur TCP 8080 von Absendern, deren Pod **und** Namespace das
    Label `southbyte-alertbridge/absender: "true"` tragen. Das Label ist frei gewählt; wer
    lieber nach Namespace-Namen auswählt, ersetzt den Selektor im Overlay, z. B. durch
    `kubernetes.io/metadata.name: <namespace>`.
  - **Ausgehend** erlaubt sie nur DNS (CoreDNS mit Label `k8s-app: kube-dns` im Namespace
    `kube-system`) und TCP 443. Weicht das DNS-Label in der Distribution ab, die Policy
    anpassen.
  - Verbindungen vom eigenen Knoten (Probes des Kubelets) erlaubt Kubernetes immer.
  - **Wirkung nur mit passendem Netz-Plugin:** Laut Kubernetes-Doku hat eine NetworkPolicy
    ohne ein Netz-Plugin, das sie umsetzt, keine Wirkung.
- **Proxy:** Für HTTPS gilt `HTTPS_PROXY`. Ist nur `HTTP_PROXY` gesetzt, nimmt die Bridge
  diesen auch für HTTPS (Python selbst täte das nicht). `NO_PROXY` gilt wie üblich, und
  kleingeschriebene Varianten haben Vorrang, wenn beide gesetzt sind und sich
  widersprechen. Das Start-Log nennt im Feld `proxy`, welcher Proxy gilt, nie die URL.
  Die Proxy-Variablen gehören ins Secret (Abschnitt 4). In der NetworkPolicy statt „443
  überall“ den auskommentierten Proxy-Block verwenden.
- **TLS-Inspektion:** das CA-Bundle einhängen und `SSL_CERT_FILE` (im Secret) darauf zeigen
  lassen. Wer das Bundle ändern darf, kann die Verbindung zu Rainbow mitlesen; es gehört
  deshalb in ein Secret oder in eine ConfigMap mit denselben Rechten (Abschnitt 4).
- Die Bridge folgt keinen HTTP-Weiterleitungen, damit Auth-Header nicht an ein anderes Ziel
  gehen.

## 7. Datenschutz

Alert-Texte verlassen die eigene Infrastruktur und landen in der Rainbow-Cloud.
- Im Absender, soweit er das kann, Inhalte in Alerts schwärzen und nur die nötigen
  Meldungsarten senden.
- Die Bridge selbst loggt keine Inhalte, Tokens, Passwörter oder Bubble-IDs. Im Log stehen
  nur Route-Nummer, Länge, Anzahl Stücke, Status, Dauer und die Rainbow-Nachrichten-IDs,
  beim Verbindungsaufbau zusätzlich die Anzahl der S2S-Verbindungen des Nutzers. Von
  weiteren Feldern der Nutzlast nennt das Log nur bekannte Slack-Feldnamen wie `blocks`;
  andere zählt es nur.

## 8. Logs

Je Ereignis eine JSON-Zeile auf stdout: `zeit` (UTC), `stufe`, `quelle`, `ereignis` und
Zusatzfelder.

| Ereignis | Bedeutung |
|---|---|
| `gestartet` | Version, Port, Anzahl Routen, Rainbow-Host, `proxy` (welcher Proxy gilt, ohne URL) |
| `angemeldet`, `JWT erneuert` | Login bzw. Erneuern erfolgreich, `gueltig_min` |
| `Verbindung aufgebaut` | Rainbow-Verbindung steht; `verbindungen` = Anzahl der S2S-Verbindungen des Nutzers (erwartet 1) |
| `Verbindung gestört, baue sie neu auf` | `schritt`, `rainbow_status`, `rainbow_code` des Fehlers vor dem Neuaufbau |
| `Webhook` | eine Sendung: `route` (Position in `BRIDGE_ROUTES`), `dringlichkeit`, `zeichen`, `stuecke`, `nachrichten`, `status`, `dauer_ms`; bei Fehlern `fehler`, `gesendet` (z. B. `1/3`), `rainbow_status`, `rainbow_code`; falls vorhanden `ignoriert` (bekannte Slack-Felder, die die Bridge nicht auswertet) und `unbekannte_felder` (Anzahl) |
| `abgewiesen` | unbekanntes Token oder unbekannter Pfad (`404`); mit `grund: ausgelastet` und `route` mehr als 32 Webhooks gleichzeitig (`503`); mit `grund: verbindungen` und `anzahl` Verbindungen über der Grenze von 64, höchstens eine Zeile je Minute |
| `Login abgelehnt` | `rainbow_code`, `fehlversuche`, `sperre_s` |
| `Konfiguration ungültig` | Liste der Fehler beim Start |
| `Signal empfangen`, `beendet` | geordnetes Ende |

**Überwachung:** `/healthz` zeigt nur, dass der Prozess antwortet. Fällt der Weg nach
Rainbow aus, läuft die Bridge weiter und antwortet dem Absender mit `502`, `503` oder
`504`; ob der Absender das meldet, hängt vom Absender ab. Ursachen sind etwa ein
geändertes Passwort, eine Login-Sperre, eine entzogene Mitgliedschaft oder ein nicht
erreichbares Rainbow. Einen eigenen Ausfall kann die Bridge nicht über sich selbst melden.
Die Überwachung braucht deshalb einen zweiten Weg:
- **Lebenszeichen:** Ein Absender schickt regelmäßig eine Meldung, z. B. einen
  Tagesbericht. Bleibt sie in der Bubble aus, ist der Weg gestört.
- **Alarm aus dem Log** über das vorhandene Monitoring, mit einem anderen Kanal als Rainbow
  (z. B. E-Mail):

| Ereignis | Bedingung | Bedeutung |
|---|---|---|
| `Login abgelehnt` (`stufe` `ERROR`) | jedes Auftreten | Zugangsdaten falsch oder geändert; Sperre droht |
| `Webhook` (`stufe` `ERROR`) | `status` ab 500 | Alert nicht zugestellt; `fehler` nennt den Grund |
| `abgewiesen` mit `grund: ausgelastet` | gehäuft | mehr als 32 Webhooks gleichzeitig |
| `abgewiesen` mit `grund: verbindungen` | jedes Auftreten | mehr als 64 offene Verbindungen; ein Absender hängt oder jemand hält Verbindungen offen |
| `Verbindung gestört, baue sie neu auf` | gehäuft | Rainbow-Verbindung instabil |
| `Verbindung aufgebaut` | `verbindungen` über 1 | weitere S2S-Verbindung des Nutzers |

Die ersten beiden Zeilen erfasst ein Filter auf die Stufe, mit Docker z. B.:

```bash
docker logs --since 24h alertbridge 2>&1 | grep '"stufe": "ERROR"'
```

## 9. Fehlerbilder

| Bild | Ursache | Abhilfe |
|---|---|---|
| Start endet mit Exit 2, `Konfiguration ungültig` | Variable fehlt, Platzhalter, Anführungszeichen, ungültiges Format | genannte Variablen in `.env` bzw. Secret korrigieren |
| `404`, `abgewiesen` | Token in der URL passt zu keiner Route | URL des Absenders mit `BRIDGE_ROUTES` abgleichen |
| `400` / `411` / `413` / `415` | kein verwertbarer Text, keine Länge, mehr als 64 KiB, nicht `application/json` | Absender prüfen |
| `502`, `Login abgelehnt`, `rainbow_code` 401500 | Login/Passwort oder App-ID/Secret falsch; laut Doku unterscheidet Rainbow das nicht | Werte und Host prüfen (Sandbox-App nur mit `sandbox.openrainbow.com`); `.env` nicht mit `uv run --env-file` laden |
| `503`, `Login-Sperre aktiv` | 3 abgelehnte Logins in Folge (15 min Pause) oder Kontosperre `401501` (60 min) | Zugangsdaten korrigieren, dann warten oder Passwort zurücksetzen; falsche Versuche während der Sperre starten sie neu |
| `502`, `join: abgelehnt` o. ä. | vermutlich falsche Bubble-ID oder fehlende Mitgliedschaft; das genaue Fehlerbild ist noch offen (`docs/offene-punkte.md`) | Bubble-ID mit `--bubbles` prüfen, Mitgliedschaft prüfen |
| `502`, `Rainbow nicht erreichbar` | DNS, Egress, Proxy oder TLS (CA-Bundle) | Abschnitt 6 |
| `503`, `Ratenlimit` | Rainbow antwortet `429` | Menge der Alerts im Absender senken |
| `503`, `abgewiesen` mit `grund: ausgelastet` | mehr als 32 Webhooks gleichzeitig in Arbeit | Menge der Alerts im Absender senken oder bündeln |
| geänderte Werte wirken nicht | Container nur neu gestartet bzw. Pod nicht neu gestartet | Abschnitt 4, „Konfiguration ändern“ |
| `504` | Sendung dauerte über 15 s, Wartezeit auf den Sendekanal eingerechnet | Netzweg und Proxy prüfen; bei sehr vielen gleichzeitigen Alerts die Menge im Absender senken |
| Log nennt `gesendet: 1/3` | späteres Stück auch nach Neuaufbau gescheitert, frühere sind in der Bubble | Ursache wie oben |
| `Verbindung aufgebaut` mit `verbindungen` über 1 | weitere S2S-Verbindungen des Nutzers, z. B. eine zweite Instanz der Bridge | nur eine Instanz je Nutzer betreiben; Bestand mit `python werkzeuge/rainbow_spike.py --verbindungen` ansehen |
| Verbindung wird ohne Antwort geschlossen | mehr als 64 offene Verbindungen (Log `abgewiesen`, `grund: verbindungen`) oder Kopf und Body nicht binnen 15 s angekommen | Absender und Netzweg prüfen; wer hält Verbindungen offen? |

## 10. Warum keine Webframework-Abhängigkeit

Die Bridge hat zur Laufzeit null Fremdabhängigkeiten. Die Stückliste des Images besteht
damit nur aus dem Basis-Image und dem eigenen Code; es gibt keine Bibliotheken, deren
Schwachstellen nachgezogen werden müssten.

`http.server` ist laut Python-Doku nicht für den Produktivbetrieb empfohlen. Die Bridge
gleicht das so aus:
- **Verbindungen:** höchstens 64 offen, jede mit eigenem Thread. Die Grenze greift vor dem
  Lesen der Anfrage, also auch ohne Token und auch für `/healthz`; darüber wird die
  Verbindung sofort geschlossen.
- **Eingang:** Pausen höchstens 10 s, Kopf und Body zusammen höchstens 15 s; Body höchstens
  64 KiB (sonst `413`); nur `GET /healthz` und `POST /hooks/<token>`; nur
  `application/json`; höchstens 32 Webhooks gleichzeitig (sonst `503`). Einzelne
  Unicode-Surrogate im Text (z. B. `\ud800`) ersetzt die Bridge durch `�`, damit der Alert
  trotzdem ankommt.
- **Antworten:** keine Datei-Ausgabe; Antworten enthalten nie Teile der Anfrage; ungelesene
  Bodies werden vor dem Schließen verworfen, damit Absender den Statuscode sehen – mit
  gültigem Token bis 1 MiB, sonst bis 64 KiB.
- **Log:** kein Zugriffslog mit Token im Pfad; aus der Nutzlast nur bekannte Slack-Feldnamen.

Sie läuft nur clusterintern hinter der NetworkPolicy und bekommt Alert-Verkehr, also wenige
Anfragen.

## 11. CI und Release

Der Workflow `.github/workflows/ci.yml` läuft bei jedem Pull Request und bei jedem Tag `v*`.
Alle Actions sind per Commit-SHA gepinnt, das QEMU-Image per Digest. Das Image gibt es für
`linux/amd64` und `linux/arm64`; arm64 wird in der CI unter QEMU gebaut und geprüft.

- **Pull Request:** ruff, pytest. Je Plattform: Image bauen ohne Push, danach die Kette bis
  `/healthz` (`v<version>+<commit>`) prüfen, Nutzer 10001, nur Port 8080, SIGTERM.
  Zusätzlich SBOM (CycloneDX und SPDX) und Grype-Scan; Berichte als Artefakte.
- **Tag:** Der Tag muss `v<VERSION>` lauten, für eine Vorabversion `v<VERSION>-rc.<n>`.
  Dann folgen:
  1. Multi-Arch-Push nach `ghcr.io/mvdb/southbyte-alertbridge:<version>` mit SBOM- und
     Provenienz-Attestierung.
  2. Je Plattform: Prüfung des gepushten Images, SBOM-Dateien vom Digest, erneuter Scan.
  3. GitHub-Release mit Beleg und Pull-Befehl. Assets: `sbom.cdx.json` und
     `sbom.spdx.json` (amd64), `sbom-arm64.cdx.json` und `sbom-arm64.spdx.json`.
- **Schwelle:** Der Lauf scheitert bei Funden ab `critical`, für die ein Fix verfügbar ist.
  Die Schwelle lässt sich über die Repo-Variable `GRYPE_SCHWELLE` ändern.

Release anlegen: Version in `src/alertbridge/__init__.py` erhöhen, committen, dann einen
annotierten Tag pushen. Die Tag-Nachricht wird zum Abschnitt „Änderungen“ im Release.

```bash
git tag -a v0.1.0 -m "Was sich ändert"
git push origin v0.1.0
```

**Aktualisierung der Pins:**
- **Actions:** Dependabot (`.github/dependabot.yml`) prüft wöchentlich und öffnet einen
  gemeinsamen PR, frühestens 14 Tage nach dem Release einer Action. Die CI läuft darauf
  wie auf jedem PR. Die Änderung betrifft nur die CI; das nächste Release nimmt sie mit.
- **Basis-Image und QEMU-Image:** `.github/workflows/basis-image.yml` prüft montags (und
  auf Knopfdruck über „Run workflow“) gegen Docker Hub:
  - ob es eine neuere Patch-Version von Python gibt als in `.python-version`, z. B.
    `python:3.14.10-slim` bei `3.14.9`. Der Digest-Vergleich allein genügt nicht: Den Tag
    einer alten Patch-Version baut Docker Hub nicht mehr neu, ihr Digest bleibt „aktuell“.
  - ob die gepinnten Digests von Basis- und QEMU-Image noch aktuell sind.

  Bei einem Fund legt der Job ein Issue an oder ergänzt das offene. Ein Issue statt eines
  PR, weil laut GitHub-Doku Ereignisse aus dem `GITHUB_TOKEN` keine Workflow-Läufe
  auslösen; ein solcher PR bliebe ohne Checks am Ruleset hängen.
- **Übernehmen:** Digest im `Dockerfile` bzw. `BINFMT` in `ci.yml` ersetzen. Bei einer
  neuen Patch-Version zusätzlich `.python-version` und `UV_VERSION` in `ci.yml` heben, auf
  eine uv-Version, die diese Python-Version kennt. Version an der dritten Stelle erhöhen,
  PR. Nach dem Merge Tag und Release; erst dann enthält das Image die Sicherheitsupdates
  des Basis-Images.

Die Attestierungen am Image ansehen:

```bash
docker buildx imagetools inspect ghcr.io/mvdb/southbyte-alertbridge:0.1.0 --format '{{json .SBOM}}'
docker buildx imagetools inspect ghcr.io/mvdb/southbyte-alertbridge:0.1.0 --format '{{json .Provenance}}'
```
