# Betrieb

```
Absender-Pod ──HTTPS POST /hooks/<token>──▶ Bridge (ClusterIP) ──HTTPS ausgehend über Proxy──▶ Rainbow
```

Die Bridge nimmt nur clusterintern Anfragen an, und zwar per HTTPS mit eigenem Zertifikat.
Selbst baut sie nur ausgehende HTTPS-Verbindungen auf. Rainbow ruft sie nie zurück.

## 1. Vorbereiten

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
   - Der Befehl liest `RAINBOW_*` aus der lokalen `.env`, meldet sich genau einmal an und
     zeigt Name und ID der Bubbles des Nutzers.
   - Ausgegeben wird nur auf der Konsole.
5. **Tokens erzeugen:** je Bubble bzw. Meldungsart eines, z. B. mit
   `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Tokens sind Geheimnisse,
   wie die Pfade von Slack-Webhooks.
6. **Zertifikat für den Eingang** (Abschnitt 6): im Cluster von cert-manager oder der PKI des
   Hauses, für Docker notfalls mit `werkzeuge/tls_zertifikate.sh` in ein Verzeichnis
   außerhalb des Repositorys (im Repository bricht das Skript ab, damit der CA-Schlüssel nie
   in einen Commit gerät). Die Absender müssen der ausstellenden CA vertrauen.

## 2. Konfiguration

Nur über Umgebungsvariablen. Vorlage ist `env.example`; daraus entsteht die Laufzeitdatei
`alertbridge.env`, und nur sie geht in den Container bzw. ins Secret. Die lokale `.env` im
Projektverzeichnis ist für `werkzeuge/` (z. B. `SPIKE_*`) und gehört nicht in den Betrieb.
Fehler meldet die Bridge beim Start gesammelt, nur mit Variablennamen, und endet mit
Exit-Code 2.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `RAINBOW_HOST` | ja | `openrainbow.com` (Betrieb) oder `sandbox.openrainbow.com` |
| `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET` | ja | Anwendung aus dem Rainbow-Hub |
| `RAINBOW_LOGIN`, `RAINBOW_PASSWORD` | ja | technischer Nutzer |
| `BRIDGE_ROUTES` | ja | `token1=bubbleId1,token2=bubbleId2:important`; Token mindestens 20 Zeichen aus `A–Z a–z 0–9 _ -`; Dringlichkeit je Route optional (siehe unten) |
| `BRIDGE_TLS_CERT`, `BRIDGE_TLS_KEY` | ja | Pfade zu Zertifikat (mit Zwischenzertifikaten) und Schlüssel im PEM-Format |
| `BRIDGE_OHNE_TLS` | nein | Eingang ohne TLS, dann ohne `BRIDGE_TLS_*`: `lokal` lauscht nur auf `127.0.0.1` (Entwicklung), `mesh` auf allen Schnittstellen, nur wenn ein Service-Mesh verschlüsselt (Abschnitt 6) |
| `BRIDGE_PORT` | nein | Standard `8080`; im Kubernetes-Deployment nicht gesetzt, Probes und Service hängen an 8080 |
| `BRIDGE_MAX_CHARS` | nein | Standard `1000`, höchstens `4000` |
| `BRIDGE_LANG` | nein | Standard `de` |
| `LOG_LEVEL` | nein | Standard `INFO` |
| `GIT_COMMIT` | nein | setzt der Image-Bau; erscheint als `v<version>+<commit>` |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | nein | Proxy für die Verbindung zu Rainbow, siehe Abschnitt 6 |
| `SSL_CERT_FILE` | nein | eigenes CA-Bundle für die Verbindung zu Rainbow, z. B. bei TLS-Inspektion |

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

**Format der Laufzeitdatei:** `NAME=wert`, ohne Anführungszeichen, ohne `export`,
Kommentare nur als eigene Zeile.
- Wörtlich übernehmen `docker run --env-file` und `kubectl create secret --from-env-file`,
  geprüft mit `$`, `#`, `\`, `%`, Anführungszeichen und `=` im Wert.
- **Nicht** wörtlich arbeitet `uv run --env-file`: uv ersetzt `$…` und `${…}`, schneidet ab
  ` #` ab und verwirft nach einem Parse-Fehler alle folgenden Zeilen. Ein Passwort mit `$`
  kommt dann falsch an, und Rainbow lehnt den Login ab.
- Anführungszeichen oder Leerzeichen am Rand eines Werts weist die Bridge beim Start
  zurück, damit sie nicht als falsches Passwort Fehlversuche erzeugen.

## 3. Image beziehen oder bauen

**Fertiges Image:** Jedes Release liegt öffentlich in der GitHub Container Registry und
lässt sich ohne Anmeldung ziehen. Den Digest nennen die Release-Notizen („Pull“); die
Signatur prüft `cosign verify` (Abschnitt 11).

```bash
docker pull ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest aus den Release-Notizen>
```

Die Beispiele in Abschnitt 4 und 5 verwenden den lokalen Namen `southbyte-alertbridge`; mit
dem fertigen Image steht dort stattdessen der Name mit Digest.

**Selbst bauen:** Die Python-Version steht nur in `.python-version`, die Bridge-Version nur in
`src/alertbridge/__init__.py`. Der Bau bricht ab, wenn das Basis-Image, `PYTHON_VERSION` und
`VERSION` nicht zusammenpassen.

```bash
docker build \
  --build-arg PYTHON_VERSION="$(cat .python-version)" \
  --build-arg VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)" \
  --build-arg GIT_COMMIT="$(git rev-parse --short=7 HEAD)" \
  --build-arg REVISION="$(git rev-parse HEAD)" \
  -t southbyte-alertbridge .
```

PowerShell:

```powershell
$py = (Get-Content .python-version).Trim()
$ver = (Select-String -Path src/alertbridge/__init__.py -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
docker build --build-arg PYTHON_VERSION=$py --build-arg VERSION=$ver --build-arg GIT_COMMIT=$(git rev-parse --short=7 HEAD) --build-arg REVISION=$(git rev-parse HEAD) -t southbyte-alertbridge .
```

`REVISION` (voller Commit-Hash) steht im Label `org.opencontainers.image.revision`; daran
prüft der Betrieb, dass Image und Kubernetes-Manifeste zusammengehören (Abschnitt 4).

Eigenschaften des Images:

| Eigenschaft | Wert |
|---|---|
| Basis | `python:3.15.3-slim`, per Digest gepinnt |
| Plattformen | `linux/amd64`, `linux/arm64` |
| Zusätzlich installiert | nichts |
| Größe laut `docker image inspect` | amd64 119,8 MB, arm64 144,9 MB (steht je Release im Beleg) |
| Download des Basis-Images (komprimiert, amd64) | 43,5 MB |
| Anteil der Bridge | etwa 0,1 MB |
| Laufzeit-Nutzer | `10001:10001` |
| Lauschender Port | nur TCP 8080 (HTTPS) |
| Speicher nach Start und einer Anfrage | 24 MiB |

## 4. Starten

**Docker:** Zertifikat und Schlüssel als Verzeichnis einhängen, nur lesend, und nur dieses
Verzeichnis (nie den Schlüssel der CA). Der Schlüssel muss für den Nutzer 10001 lesbar sein.
Den Port nur auf Loopback veröffentlichen; Absender in Containern erreichen die Bridge besser
über ein eigenes Docker-Netz (Abschnitt 5) ganz ohne veröffentlichten Port.

```bash
# Nur ohne eigene PKI, und nie ins Repository: das Skript bricht dort ab.
bash werkzeuge/tls_zertifikate.sh ~/alertbridge-tls localhost alertbridge
sudo chown -R 10001:10001 ~/alertbridge-tls/bridge   # Linux: lesbar für Nutzer 10001
docker run --rm --env-file alertbridge.env \
  -e BRIDGE_TLS_CERT=/tls/tls.crt -e BRIDGE_TLS_KEY=/tls/tls.key \
  -v ~/alertbridge-tls/bridge:/tls:ro \
  -p 127.0.0.1:8080:8080 --read-only --cap-drop ALL --security-opt no-new-privileges \
  southbyte-alertbridge
curl --cacert ~/alertbridge-tls/ca/ca.crt https://localhost:8080/healthz   # → v<version>+<commit>
```

**Lokal ohne Container (Entwicklung, PowerShell):** Zuerst die Laufzeitdatei wörtlich laden.
Danach starten; die Variablen gelten nur in diesem Terminal. Ohne Zertifikat lokal mit
`BRIDGE_OHNE_TLS=lokal`; der Server lauscht dann ohne Verschlüsselung, aber nur auf
`127.0.0.1`, ist also von anderen Rechnern nicht erreichbar.

```powershell
Get-Content -Encoding UTF8 alertbridge.env | Where-Object { $_ -match '^[A-Za-z_]\w*=' } | ForEach-Object { $n, $w = $_ -split '=', 2; Set-Item "env:$n" $w }
uv run python -m alertbridge
```

Ist dem installierten uv die Version aus `.python-version` noch unbekannt, uv aktualisieren
oder vorübergehend `uv run --python 3.15 …` verwenden.

**Kubernetes:** Die Kustomize-Basis liegt in `deploy/k8s`. Sie ist absichtlich nicht allein
lauffähig: Namespace, Image-Digest, Egress-Freigabe und Zertifikat setzt das Overlay des
Betriebs. Vorlage ist `deploy/k8s/beispiel-overlay/`.

1. **Secret mit der Konfiguration**, nur aus der Laufzeitdatei:

   ```bash
   kubectl create secret generic southbyte-alertbridge --from-env-file=alertbridge.env -n <namespace>
   ```

   Das Deployment liest einzeln benannte Schlüssel, kein ganzes Secret: Weitere Schlüssel
   (etwa `SPIKE_*`) bleiben ungenutzt.
2. **Zertifikat** im Secret `southbyte-alertbridge-tls` (Typ `kubernetes.io/tls`):
   mit cert-manager über `beispiel-overlay/certificate.yaml`, sonst aus Dateien der PKI:

   ```bash
   kubectl create secret tls southbyte-alertbridge-tls --cert=tls.crt --key=tls.key -n <namespace>
   ```

   Das Zertifikat braucht als Namen `southbyte-alertbridge.<namespace>.svc` und
   `southbyte-alertbridge.<namespace>.svc.cluster.local`. Ein erneuertes Zertifikat lädt die
   Bridge ohne Neustart; dafür hängt das Deployment das Secret als Verzeichnis ein, nicht per
   `subPath`. Im Testcluster (k3s) war das neue Zertifikat etwa eine Minute nach der Änderung
   des Secrets aktiv; so lange braucht das Kubelet, um das geänderte Secret einzuhängen.
3. **Overlay anlegen** aus `deploy/k8s/beispiel-overlay/` und alle `<Platzhalter>` ersetzen:
   - `ref=<Commit>` und `digest:` gehören zum selben Release; beide stehen in den
     Release-Notizen unter „Kubernetes“ (aus demselben CI-Lauf). Die CI hat genau dieses
     Image je Plattform geprüft und den Commit ins Label `org.opencontainers.image.revision`
     geschrieben.
   - Nur der volle Commit-Hash, kein Tag und kein Branch: Ein Tag ließe sich verschieben,
     und dann änderten sich Deployment, NetworkPolicy oder Secret-Bezüge, obwohl das Image
     per Digest fest ist. Kustomize nimmt als `ref` Branch, Tag oder vollen Commit-Hash,
     keinen kurzen.
   - Proxy-IP und -Port für die Egress-Freigabe (Abschnitt 6).
4. **Prüfen und anwenden:**

   ```bash
   bash werkzeuge/overlay_pruefen.sh <overlay>
   kubectl apply --dry-run=server -k <overlay>
   kubectl apply -k <overlay>
   ```

   `overlay_pruefen.sh` prüft, dass die Basis auf einen vollen Commit-Hash festgelegt ist,
   das Image per Digest, dass jedes Plattform-Image unter dem Digest genau diesen Commit im
   Label trägt und dass die gerenderten Manifeste genau dieses Image nennen (braucht
   `docker buildx` mit Lesezugriff auf die Registry, `kubectl` und `python3`). Scheitert eine
   der Prüfungen oder meldet der Probelauf einen Fehler, nicht anwenden. Ohne Overlay oder
   mit stehen gebliebenen Platzhaltern startet nichts: Das
   Basis-Image ist ein ungültiger Name (`InvalidImageName`, es wird nichts gezogen),
   Platzhalter in Namespace, CIDR und Port lehnt Kubernetes ab (im Testcluster geprüft). Die
   Proxy-Freigabe ist eine eigene NetworkPolicy (`egress-proxy.yaml`), die zur Basis-Policy
   hinzukommt: Lehnt Kubernetes nur sie ab, bleibt die Bridge trotzdem abgeschottet.

Quellen der Variablen im Deployment:

| Ablage | Variablen |
|---|---|
| Secret `southbyte-alertbridge` | `RAINBOW_HOST`, `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET`, `RAINBOW_LOGIN`, `RAINBOW_PASSWORD`, `BRIDGE_ROUTES`; optional `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `SSL_CERT_FILE` |
| ConfigMap `southbyte-alertbridge` (optional) | `BRIDGE_LANG`, `BRIDGE_MAX_CHARS`, `LOG_LEVEL` |
| fest im Deployment | `BRIDGE_TLS_CERT=/tls/tls.crt`, `BRIDGE_TLS_KEY=/tls/tls.key` |

Was bestimmt, wohin Login und Passwort gehen (Host, Proxy, CA-Bundle), steht nur im Secret.
Die ConfigMap kann nur die drei genannten Werte setzen, keine anderen Variablen.

- Das Image zieht der Knoten, nicht der Pod: Seine Container-Runtime muss `ghcr.io`
  erreichen; die NetworkPolicy und der Proxy der Bridge gelten dafür nicht. Ein
  Image-Pull-Secret ist nicht nötig.
- Lässt der Cluster nur eine eigene Registry zu, das Image dorthin spiegeln und im Overlay
  `newName` anpassen. Der Digest bleibt gleich, wenn der Spiegel den Multi-Arch-Index
  unverändert kopiert; braucht die Registry eine Anmeldung, ein Image-Pull-Secret ergänzen.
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
  Ausnahme: das TLS-Zertifikat, das die Bridge selbst nachlädt.

**Zugangsdaten wechseln** (Passwort des technischen Nutzers oder App-Secret): Abgelehnte
Logins zählen bei Rainbow zur Kontosperre. Deshalb in dieser Reihenfolge, ohne Pause
zwischen Schritt 2 und 3:
1. Laufzeitdatei bzw. Secret mit dem neuen Wert vorbereiten, noch nicht anwenden.
2. In Rainbow das Passwort ändern bzw. im Rainbow-Hub das App-Secret erneuern.
3. Neue Werte anwenden und die Bridge neu starten, wie oben unter „Konfiguration ändern“.
4. Funktionstest (Abschnitt 5): `200`, im Log `angemeldet`.

Zwischen Schritt 2 und 3 arbeitet die laufende Bridge mit ihrem JWT weiter und meldet sich
erst neu an, wenn er abläuft oder Rainbow `401` antwortet. Scheitern Logins, pausiert die
Bridge nach 3 Ablehnungen 15 Minuten (`docs/rainbow-s2s.md`); aus eigenem Antrieb treibt sie
das Konto also nicht in die Sperre.

**Tokens wechseln** ohne Unterbrechung: das neue Token als zusätzliche Route zur selben
Bubble eintragen (`<alt>=<bubbleId>,<neu>=<bubbleId>`), neu starten, den Absender umstellen,
die alte Route entfernen und noch einmal neu starten.

Beim Start ruft die Bridge Rainbow nicht auf; der erste Login folgt mit der ersten Sendung.
`/healthz` prüft nur, ob der Prozess antwortet. Bei `SIGTERM` nimmt die Bridge keine neuen
Anfragen mehr an, lässt laufende Sendungen bis zu 10 s fertig laufen und endet mit Exit-Code
0 (`terminationGracePeriodSeconds: 15`).

## 5. Absender anbinden

Die Slack-Webhook-URL des Absenders ersetzen durch
`https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`.

Der Absender muss der CA vertrauen, die das Zertifikat der Bridge ausgestellt hat (bei
cert-manager die CA des Issuers, sonst `ca.crt` aus der eigenen PKI). Wie, hängt vom Absender
ab; häufig über das CA-Bundle des Containers oder eine Variable wie `SSL_CERT_FILE`. Die
Prüfung des Zertifikats im Absender nicht abschalten: Sonst kann ein Angreifer im Netz die
Verbindung übernehmen und das Token mitlesen.

Der Name folgt dem Kubernetes-Schema `<service>.<namespace>.svc.<cluster-domain>`. Die
Cluster-Domain ist meist `cluster.local`, kann aber abweichen; der Name in der URL muss im
Zertifikat stehen.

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
| ungültige Eingabe | `4xx`; Anfragezeile zu lang `414`, Kopf zu groß `431` |
| mehrdeutiger Kopf: `Content-Length` oder `Content-Type` doppelt, Länge nicht nur aus Ziffern, `Transfer-Encoding` zusammen mit `Content-Length`, gefaltete oder unlesbare Kopfzeile | `400`, sofort, ohne den Body zu lesen |
| Rainbow-Fehler | `502` |
| Login-Sperre, Ratenlimit oder mehr als 32 Webhooks gleichzeitig | `503` |
| Zeitüberschreitung | `504` |
| mehr als 64 offene Verbindungen, TLS-Handshake gescheitert, oder Handshake, Kopf und Body nicht binnen 15 s angekommen | Verbindung wird ohne Antwort geschlossen |

Die Bridge speichert keine Alerts zwischen. Treffen mehrere Webhooks gleichzeitig ein,
sendet sie sie nacheinander über eine Anmeldung und eine Rainbow-Verbindung. Jeder Webhook
wartet dabei höchstens 15 s, sonst `504`. Die 15 s sind eine Gesamtfrist für Wartezeit,
Verbindungsaufbau, Proxy, TLS und Antwort: Ein Gegenüber, das Byte für Byte antwortet, hält
den Sendekanal nicht länger. Mehr als 32 gleichzeitige Webhooks weist die
Bridge sofort mit `503` ab; `/healthz` bleibt davon unberührt. Wiederholt wird nur einmal
nach einem Neuaufbau der Verbindung (siehe `docs/rainbow-s2s.md`).

**Ein Prozess je Rainbow-Nutzer.** Jede laufende Instanz der Bridge hält eine eigene
Anmeldung und Verbindung. Deshalb bekommt die Bridge einen eigenen technischen Nutzer, den
kein Mensch im Rainbow-Client verwendet, und das Deployment läuft mit genau einem Replikat
(`strategy: Recreate`).

**Mit Docker ohne Kubernetes,** wenn der Absender auf demselben Host als Container läuft:
- Ein eigenes Docker-Netz für Bridge und Absender, die Bridge ohne `-p`. Dann ist sie nur aus
  diesem Netz erreichbar, nicht vom Host und nicht von anderen Rechnern:

  ```bash
  docker network create alertbridge
  docker run -d --name alertbridge --network alertbridge --env-file alertbridge.env \
    -e BRIDGE_TLS_CERT=/tls/tls.crt -e BRIDGE_TLS_KEY=/tls/tls.key -v ~/alertbridge-tls/bridge:/tls:ro \
    --read-only --cap-drop ALL --security-opt no-new-privileges southbyte-alertbridge
  docker network connect alertbridge <absender-container>
  ```

  Webhook-URL im Absender: `https://alertbridge:8080/hooks/<token>`; das Zertifikat braucht
  den Namen `alertbridge` (`werkzeuge/tls_zertifikate.sh <ziel außerhalb des Repos> alertbridge`).
- Muss ein Prozess auf dem Host selbst senden: `-p 127.0.0.1:<port>:8080`, nie ohne Adresse.
  Ohne Adresse veröffentlicht Docker den Port auf allen Schnittstellen, und die Bridge wäre
  aus dem ganzen Netz erreichbar.
- Läuft auf dem Host Watchtower o. ä., die Bridge per Label davon ausnehmen
  (`com.centurylinklabs.watchtower.enable=false`), damit sie nicht ungeprüft getauscht wird.
- Ein Zertifikat aus `werkzeuge/tls_zertifikate.sh` läuft nach 90 Tagen ab (`TAGE=…`
  ändert das). Rechtzeitig neu erzeugen; die Bridge lädt es ohne Neustart nach. Das
  Start-Log nennt die Restlaufzeit (`tls_gueltig_tage`). Ein abgelaufenes Zertifikat nimmt
  die Bridge nicht (Abschnitt 6). Den CA-Schlüssel (`ca/ca.key`) nie einhängen und nie ins
  Repository legen, sondern offline verwahren oder vernichten; Absender bekommen nur
  `ca/ca.crt`.

**Funktionstest** aus dem Absender-Pod oder von einem Rechner, der die Bridge erreicht:

```bash
curl --cacert ca.crt -X POST \
  "https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>" \
  -H 'Content-Type: application/json' -d '{"text":"*Test* von der Bridge"}'
# → ok, und die Nachricht steht in der Bubble; im Log ein „Webhook“ mit Status 200
```

## 6. Netzwerk

**Eingang:**
- Kein Ingress, kein NodePort, kein LoadBalancer. Der Service ist ClusterIP.
- **TLS:** Die Bridge spricht auf Port 8080 nur HTTPS (mindestens TLS 1.2, ohne Neuverhandlung), mit Zertifikat
  aus `BRIDGE_TLS_CERT`/`BRIDGE_TLS_KEY`. Klartext auf demselben Port beantwortet sie nicht.
  Handshake, Kopf und Body müssen zusammen binnen 15 s ankommen.
- **Zertifikatswechsel:** Ändern sich die Dateien, lädt die Bridge sie bei der nächsten
  Verbindung. Ist der neue Stand kaputt (etwa Schlüssel und Zertifikat passen kurz nicht
  zusammen, oder das neue Zertifikat ist schon abgelaufen), bleibt das bisherige Zertifikat
  aktiv, niemand wird getrennt; derselbe Stand
  wird nach 10 s erneut versucht, ein geänderter sofort. Solange es scheitert, steht
  höchstens einmal je Minute `TLS-Zertifikat nicht ladbar` (`ERROR`) im Log.
- **Abgelaufenes Zertifikat:** Beim Start endet die Bridge mit Exit-Code 2
  (`TLS-Zertifikat abgelaufen`). Läuft das aktive Zertifikat im Betrieb ab, ohne dass ein
  gültiges nachgeladen werden konnte, lehnt sie neue Verbindungen ab, bis ein gültiges da
  ist. Prüfende Absender scheiterten ohnehin; so schlagen auch die Probes fehl (das Kubelet
  prüft das Zertifikat nicht), der Pod wird neu gestartet und bleibt bei kaputten Dateien
  sichtbar in `CrashLoopBackOff`, statt still mit abgelaufenem Zertifikat weiterzulaufen.
- **Mit Service-Mesh (mTLS im Sidecar):** Statt eigener Zertifikate kann der Sidecar den
  Eingang verschlüsseln. Dann `BRIDGE_OHNE_TLS=mesh` setzen, Volume und `BRIDGE_TLS_*` aus
  dem Deployment entfernen und die Probes auf `scheme: HTTP` stellen (Overlay-Patch). Mit
  `mesh` lauscht die Bridge auf allen Schnittstellen, weil Meshes wie Istio den Verkehr an
  die Pod-IP weiterleiten, nicht an Loopback. Ob das Mesh wirklich verschlüsselt, kann die
  Bridge nicht feststellen; sie meldet beim Start `Eingang ohne TLS` (`WARNING`). Pflichten
  des Betreibers:
  - mTLS im Modus „strict“ für den Pod der Bridge erzwingen (Istio: `PeerAuthentication`
    mit `mtls.mode: STRICT`), sodass das Mesh Klartext an Port 8080 ablehnt;
  - prüfen, dass es wirkt, z. B. mit einem Klartext-Aufruf aus einem Pod ohne Sidecar, der
    scheitern muss;
  - die NetworkPolicy der Bridge behalten; sie gilt zusätzlich zum Mesh;
  - kein `BRIDGE_OHNE_TLS=mesh` ohne Mesh, auch nicht vorübergehend: Dann ginge das Token im
    Pfad im Klartext durchs Netz.

**Token im Pfad:** Slack-kompatible Absender kennen nur eine URL, das Token steht deshalb im
Pfad. Die Bridge schreibt kein Zugriffslog. Komponenten davor dürfen den Pfad ebenfalls nicht
protokollieren:
- **Ingress-NGINX** (falls doch ein Ingress davor steht): Annotation
  `nginx.ingress.kubernetes.io/enable-access-log: "false"` am Ingress der Bridge.
- **NGINX als Reverse Proxy:** `access_log off;` im `location`-Block für `/hooks/`. Zum
  Zusammenspiel: Die Bridge beantwortet je Verbindung genau eine Anfrage und schließt sie
  danach (`Connection: close`); was ein Proxy dahinter noch schickt, liest sie nie als
  Anfrage. Mehrdeutige Längenangaben weist sie mit `400` zurück, bevor sie einen Body liest
  (RFC 9112, Abschnitt 6.3), statt wie `http.server` den ersten von mehreren Werten zu nehmen.
- **Istio:** Zugriffslog für die Bridge abschalten (Envoy schreibt sonst den Pfad):

  ```yaml
  apiVersion: telemetry.istio.io/v1
  kind: Telemetry
  metadata:
    name: alertbridge-ohne-zugriffslog
  spec:
    selector:
      matchLabels:
        app.kubernetes.io/name: southbyte-alertbridge
    accessLogging:
      - disabled: true
  ```

  Gilt nur für die Seite der Bridge; auch der Sidecar des Absenders protokolliert, und zwar
  den Pfad, wenn der Absender selbst Klartext spricht. Mit HTTPS zur Bridge sieht ein
  Sidecar des Absenders nur noch TLS.
- **Forward-Proxy des Absenders:** Setzt der Absender `HTTPS_PROXY`, gehört die Bridge in
  sein `NO_PROXY` (z. B. `.svc,.cluster.local`), sonst läuft der Alert über den
  Unternehmens-Proxy. Bei HTTPS sieht ein Proxy zwar nur Host und Port (CONNECT), aber der
  Weg ist unnötig.
- **Logs des Absenders:** Manche Absender schreiben die Webhook-URL in Debug- oder
  Fehlerlogs. Log-Stufe und Schwärzung dort prüfen.

**NetworkPolicy:** Ohne Policy ist ein Pod in Kubernetes für jeden Verkehr offen. Die Policy
`deploy/k8s/networkpolicy.yaml` gehört zur Bridge und schottet nur deren Pod ab.
- **Eingehend** erlaubt sie nur TCP 8080 von Absendern, deren Pod **und** Namespace das
  Label `southbyte-alertbridge/absender: "true"` tragen. Das Label ist frei gewählt; wer
  lieber nach Namespace-Namen auswählt, ersetzt den Selektor im Overlay, z. B. durch
  `kubernetes.io/metadata.name: <namespace>`.
- **Ausgehend** erlaubt das Basis-Manifest nur DNS (CoreDNS mit Label `k8s-app: kube-dns`
  im Namespace `kube-system`). Weicht das DNS-Label in der Distribution ab, die Policy
  anpassen. Den Weg nach Rainbow öffnet erst das Overlay, im Unternehmen nur zum Proxy
  (IP-Adresse bzw. Netz und Port des Proxys). Ohne diese Freigabe antwortet die Bridge mit
  `502` und loggt `Rainbow nicht erreichbar`.
- **Grenzen von NetworkPolicies:** Sie kennen keine DNS-Namen, nur Pods, Namespaces und
  IP-Bereiche (`ipBlock`, gedacht für Ziele außerhalb des Clusters). Rainbow direkt
  freizugeben hieße, dessen IP-Adressen einzutragen; die nennt Rainbow nicht als festen
  Bereich. Deshalb ist der Proxy das feste Ziel; welche Ziele dahinter erlaubt sind, regelt
  der Proxy (Freigabe nur für Rainbow, siehe unten). Laut Kubernetes-Doku ist außerdem nicht
  festgelegt, ob eine
  Adressumsetzung (NAT) vor oder nach der Policy greift; das Verhalten hängt vom Netz-Plugin
  ab. Netz-Plugins mit Namensregeln (z. B. FQDN-Policies) sind eine Alternative zum Proxy,
  gehören aber nicht zur Basis.
- **Policies addieren sich:** Jede weitere NetworkPolicy im Namespace, die den Pod der Bridge
  mit auswählt (etwa eine allgemeine Allow-Policy mit leerem `podSelector`), öffnet
  zusätzlich. Im Namespace der Bridge deshalb keine solche Policy, oder sie per Selektor von
  der Bridge fernhalten; prüfen mit
  `kubectl get networkpolicy -n <namespace> -o yaml`.
- Verbindungen vom eigenen Knoten (Probes des Kubelets) erlaubt Kubernetes immer.
- **Wirkung nur mit passendem Netz-Plugin:** Laut Kubernetes-Doku hat eine NetworkPolicy
  ohne ein Netz-Plugin, das sie umsetzt, keine Wirkung.

**Angaben des Betreibers für den Egress:** IP-Adresse (oder CIDR) und Port des Proxys,
`HTTPS_PROXY` im Secret mit derselben Adresse, im Proxy eine Freigabe für
`openrainbow.com:443` (bzw. `sandbox.openrainbow.com:443`), und – falls der Proxy TLS
aufbricht – dessen CA als Bundle mit `SSL_CERT_FILE`.

**Proxy:** Für HTTPS gilt `HTTPS_PROXY`. Ist nur `HTTP_PROXY` gesetzt, nimmt die Bridge diesen
auch für HTTPS (Python selbst täte das nicht). `NO_PROXY` gilt wie üblich, und
kleingeschriebene Varianten haben Vorrang, wenn beide gesetzt sind und sich widersprechen.
Das Start-Log nennt im Feld `proxy`, welcher Proxy gilt, nie die URL.

**TLS-Inspektion:** das CA-Bundle einhängen und `SSL_CERT_FILE` (im Secret) darauf zeigen
lassen. Wer das Bundle ändern darf, kann die Verbindung zu Rainbow mitlesen; es gehört
deshalb in ein Secret oder in eine ConfigMap, die nur ändern darf, wer auch das Secret lesen
darf.

Die Bridge folgt keinen HTTP-Weiterleitungen, damit Auth-Header nicht an ein anderes Ziel
gehen.

## 7. Datenschutz

Alert-Texte verlassen die eigene Infrastruktur und landen in der Rainbow-Cloud.
- Im Absender, soweit er das kann, Inhalte in Alerts schwärzen und nur die nötigen
  Meldungsarten senden.
- Die Bridge selbst loggt keine Inhalte, Tokens, Passwörter, Bubble-IDs oder Nachrichten-IDs,
  auf keiner Log-Stufe. Im Log stehen nur Route-Nummer, Länge, Anzahl Stücke und
  Nachrichten, Status und Dauer, beim Verbindungsaufbau zusätzlich die Anzahl der
  S2S-Verbindungen des Nutzers. Von weiteren Feldern der Nutzlast nennt das Log nur bekannte
  Slack-Feldnamen wie `blocks`; andere zählt es nur. Die Adressen der Absender loggt sie
  nicht.
- Rainbow-Nachrichten-IDs loggt die Bridge bewusst auch auf `DEBUG` nicht: Ohne Zugriff auf
  Rainbow nützen sie dem Betreiber nichts, und Logs mit `DEBUG` landen bei der Fehlersuche
  leicht dauerhaft in zentralen Systemen. Zur Fehlersuche mit dem Anbieter genügen Zeitpunkt,
  technischer Nutzer und Route.
- **Aufbewahrung:** Die Bridge schreibt nur auf stdout und speichert selbst nichts. Wie
  lange Logs aufbewahrt werden, legt der Betreiber in seinem Log-System fest; für die
  Fehlersuche genügen wenige Wochen. Wie lange Nachrichten in der Bubble bleiben, regelt
  Rainbow bzw. der Administrator des Rainbow-Kontos, nicht die Bridge.

## 8. Logs

Je Ereignis eine JSON-Zeile auf stdout: `zeit` (UTC), `stufe`, `quelle`, `ereignis` und
Zusatzfelder.

| Ereignis | Bedeutung |
|---|---|
| `gestartet` | Version, Port, Anzahl Routen, Rainbow-Host, `proxy` (welcher Proxy gilt, ohne URL), `tls` (`an`/`aus`), `tls_gueltig_tage` (Restlaufzeit des Zertifikats) |
| `Eingang ohne TLS` (`WARNING`) | Start mit `BRIDGE_OHNE_TLS`; `grund` und `adresse` (`127.0.0.1` oder alle Schnittstellen) |
| `TLS-Zertifikat nicht ladbar` | beim Start (`ERROR`, Exit 2) oder beim Nachladen (`ERROR`, das bisherige bleibt aktiv, höchstens einmal je Minute); nur `art` des Fehlers |
| `TLS-Zertifikat abgelaufen` (`ERROR`) | beim Start (Exit 2) oder im Betrieb (neue Verbindungen abgelehnt, höchstens einmal je Minute) |
| `TLS-Zertifikat neu geladen` | erneuertes Zertifikat aktiv, `gueltig_tage` |
| `angemeldet`, `JWT erneuert` | Login bzw. Erneuern erfolgreich, `gueltig_min` |
| `Verbindung aufgebaut` | Rainbow-Verbindung steht; `verbindungen` = Anzahl der S2S-Verbindungen des Nutzers (erwartet 1) |
| `Verbindung gestört, baue sie neu auf` | `schritt`, `rainbow_status`, `rainbow_code` des Fehlers vor dem Neuaufbau |
| `Webhook` | eine Sendung: `route` (Position in `BRIDGE_ROUTES`), `dringlichkeit`, `zeichen`, `stuecke`, `nachrichten` (Anzahl), `status`, `dauer_ms`; bei Fehlern `fehler`, `gesendet` (z. B. `1/3`), `rainbow_status`, `rainbow_code`; falls vorhanden `ignoriert` (bekannte Slack-Felder, die die Bridge nicht auswertet) und `unbekannte_felder` (Anzahl) |
| `abgewiesen` | unbekanntes Token oder unbekannter Pfad (`404`); mit `grund: kopf` mehrdeutiger Kopf (`400`, bzw. `411` bei `Transfer-Encoding` ohne Länge); mit `grund: ausgelastet` und `route` mehr als 32 Webhooks gleichzeitig (`503`); mit `grund: verbindungen` bzw. `grund: tls` und `anzahl` Verbindungen über der Grenze von 64 bzw. gescheiterte TLS-Handshakes, je Grund höchstens eine Zeile je Minute |
| `Verbindung abgebrochen` (`INFO`) | Absender hat die Verbindung mitten in der Anfrage getrennt; `art` |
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
| `TLS-Zertifikat nicht ladbar` (`stufe` `ERROR`) | jedes Auftreten | erneuertes Zertifikat kaputt; läuft das alte ab, scheitern alle Absender |
| `TLS-Zertifikat abgelaufen` (`stufe` `ERROR`) | jedes Auftreten | Eingang gesperrt, bis ein gültiges Zertifikat geladen ist |
| `abgewiesen` mit `grund: tls` | gehäuft | Absender vertraut der CA nicht, Name passt nicht, oder jemand spricht Klartext |
| `abgewiesen` mit `grund: ausgelastet` | gehäuft | mehr als 32 Webhooks gleichzeitig |
| `abgewiesen` mit `grund: verbindungen` | jedes Auftreten | mehr als 64 offene Verbindungen; ein Absender hängt oder jemand hält Verbindungen offen |
| `Eingang ohne TLS` | jedes Auftreten, wo kein Mesh verschlüsselt | Eingang unverschlüsselt |
| `Verbindung gestört, baue sie neu auf` | gehäuft | Rainbow-Verbindung instabil |
| `Verbindung aufgebaut` | `verbindungen` über 1 | weitere S2S-Verbindung des Nutzers |

Die Zeilen mit `ERROR` erfasst ein Filter auf die Stufe, mit Docker z. B.:

```bash
docker logs --since 24h alertbridge 2>&1 | grep '"stufe": "ERROR"'
```

Die Bridge nennt die Restlaufzeit nur beim Start und beim Nachladen und nimmt kein
abgelaufenes Zertifikat. Die rechtzeitige Erneuerung überwacht cert-manager bzw. das
Monitoring der PKI.

## 9. Fehlerbilder

| Bild | Ursache | Abhilfe |
|---|---|---|
| Start endet mit Exit 2, `Konfiguration ungültig` | Variable fehlt, Platzhalter, Anführungszeichen, ungültiges Format, `BRIDGE_TLS_*` fehlt | genannte Variablen in Laufzeitdatei bzw. Secret korrigieren |
| Start endet mit Exit 2, `TLS-Zertifikat nicht ladbar` | Datei fehlt, nicht lesbar für Nutzer 10001, Schlüssel passt nicht zum Zertifikat | Einhängen und Rechte prüfen (Abschnitt 4) |
| Start endet mit Exit 2 bzw. Verbindungen scheitern, `TLS-Zertifikat abgelaufen` | Erneuerung ausgeblieben oder kaputt | Zertifikat erneuern; die laufende Bridge lädt es ohne Neustart |
| `400`, `abgewiesen` mit `grund: kopf` | doppelte oder ungültige Längenangabe, doppelter `Content-Type`, gefaltete Kopfzeile, oft von einem Proxy dazwischen | Absender bzw. Proxy prüfen |
| Pod `InvalidImageName` | ohne Overlay angewendet oder Digest-Platzhalter stehen geblieben | Overlay mit Digest aus den Release-Notizen (Abschnitt 4) |
| Absender meldet Zertifikatsfehler, Log `abgewiesen` mit `grund: tls` | Absender vertraut der CA nicht, oder der Name in der URL steht nicht im Zertifikat | CA im Absender hinterlegen; Namen im Zertifikat prüfen |
| `404`, `abgewiesen` | Token in der URL passt zu keiner Route | URL des Absenders mit `BRIDGE_ROUTES` abgleichen |
| `400` / `411` / `413` / `414` / `415` / `431` | kein verwertbarer Text, keine Länge, mehr als 64 KiB, Anfragezeile oder Kopf über 8 KiB bzw. 32 Kopfzeilen, nicht `application/json` | Absender prüfen |
| `502`, `Login abgelehnt`, `rainbow_code` 401500 | Login/Passwort oder App-ID/Secret falsch; laut Doku unterscheidet Rainbow das nicht | Werte und Host prüfen (Sandbox-App nur mit `sandbox.openrainbow.com`); Laufzeitdatei nicht mit `uv run --env-file` laden |
| `503`, `Login-Sperre aktiv` | 3 abgelehnte Logins in Folge (15 min Pause) oder Kontosperre `401501` (60 min) | Zugangsdaten korrigieren, dann warten oder Passwort zurücksetzen; falsche Versuche während der Sperre starten sie neu |
| `502`, `join: abgelehnt` o. ä. | vermutlich falsche Bubble-ID oder fehlende Mitgliedschaft; das genaue Fehlerbild ist noch offen (`docs/offene-punkte.md`) | Bubble-ID mit `--bubbles` prüfen, Mitgliedschaft prüfen |
| `502`, `Rainbow nicht erreichbar` | Egress nicht freigegeben (Overlay), DNS, Proxy oder TLS (CA-Bundle) | Abschnitt 6 |
| `503`, `Ratenlimit` | Rainbow antwortet `429` | Menge der Alerts im Absender senken |
| `503`, `abgewiesen` mit `grund: ausgelastet` | mehr als 32 Webhooks gleichzeitig in Arbeit | Menge der Alerts im Absender senken oder bündeln |
| geänderte Werte wirken nicht | Container nur neu gestartet bzw. Pod nicht neu gestartet | Abschnitt 4, „Konfiguration ändern“ |
| `504` | Sendung dauerte über 15 s, Wartezeit auf den Sendekanal eingerechnet | Netzweg und Proxy prüfen; bei sehr vielen gleichzeitigen Alerts die Menge im Absender senken |
| Log nennt `gesendet: 1/3` | späteres Stück auch nach Neuaufbau gescheitert, frühere sind in der Bubble | Ursache wie oben |
| `Verbindung aufgebaut` mit `verbindungen` über 1 | weitere S2S-Verbindungen des Nutzers, z. B. eine zweite Instanz der Bridge | nur eine Instanz je Nutzer betreiben; Bestand mit `python werkzeuge/rainbow_spike.py --verbindungen` ansehen |
| Verbindung wird ohne Antwort geschlossen | mehr als 64 offene Verbindungen (Log `abgewiesen`, `grund: verbindungen`), TLS gescheitert oder Anfrage nicht binnen 15 s angekommen | Absender und Netzweg prüfen; wer hält Verbindungen offen? |

## 10. Warum keine Webframework-Abhängigkeit

Die Bridge hat zur Laufzeit null Fremdabhängigkeiten. Die Stückliste des Images besteht
damit nur aus dem Basis-Image und dem eigenen Code; es gibt keine Bibliotheken, deren
Schwachstellen nachgezogen werden müssten.

`http.server` ist laut Python-Doku nicht für den Produktivbetrieb empfohlen. Die Bridge
gleicht das so aus:
- **Verbindungen:** höchstens 64 offen, jede mit eigenem Thread. Die Grenze greift vor dem
  Lesen der Anfrage, also auch ohne Token und auch für `/healthz`; darüber wird die
  Verbindung sofort geschlossen.
- **TLS:** Python-`ssl` mit TLS ab 1.2, ohne Neuverhandlung (TLS 1.2; Python schaltet sie
  nicht von selbst ab); der Handshake läuft im Thread der Verbindung, nicht im annehmenden,
  und zählt zur Frist von 15 s.
- **Inhalt:** Linkziele außer `http://`, `https://`, `mailto:` und `#` (z. B. `javascript:`,
  `data:`, relative Pfade) bekommen ein `#` vorangestellt und werden so zum Sprung innerhalb
  der Seite – in Inline-Links und Bildern, Autolinks und Link-Definitionen, auch innerhalb
  von Code. Wie der Rainbow-Client Markdown darstellt, ist nicht dokumentiert; das ist eine
  zusätzliche Schranke, kein Ersatz für die Prüfung im Client.
- **Eingang:** Pausen höchstens 10 s; Handshake, Kopf und Body zusammen höchstens 15 s;
  Anfragezeile und Kopf zusammen höchstens 8 KiB und 32 Kopfzeilen (sonst `414` bzw. `431`),
  geprüft, bevor sie vollständig im Speicher liegen; Body höchstens 64 KiB (sonst `413`);
  nur `GET /healthz` und `POST /hooks/<token>`; nur `application/json`; höchstens 32
  Webhooks gleichzeitig (sonst `503`). Einzelne Unicode-Surrogate im Text (z. B. `\ud800`)
  ersetzt die Bridge durch `�`, damit der Alert trotzdem ankommt.
- **Speicher:** Je Verbindung höchstens etwa 8 KiB Kopf, 64 KiB Body und Lesepuffer; bei 64
  Verbindungen bleibt das weit unter dem Limit von 128 MiB im Deployment.
- **Antworten:** keine Datei-Ausgabe; Antworten enthalten nie Teile der Anfrage; ungelesene
  Bodies werden vor dem Schließen verworfen, damit Absender den Statuscode sehen – mit
  gültigem Token bis 1 MiB, sonst bis 64 KiB.
- **Log:** kein Zugriffslog mit Token im Pfad; aus der Nutzlast nur bekannte Slack-Feldnamen.
- **Rahmen der Anfrage:** genau eine Anfrage je Verbindung; doppelte oder ungültige
  Längenangaben, `Transfer-Encoding` neben `Content-Length`, doppelter `Content-Type` und
  gefaltete Kopfzeilen weist die Bridge vor dem Lesen des Bodys mit `400` ab, statt wie
  `http.server` den ersten Wert zu nehmen.
- **Ausgehend:** eine Gesamtfrist je Aufruf nach Rainbow (Verbindungsaufbau, Proxy, TLS,
  Antwort), nicht nur ein Timeout je Lesevorgang.

**Bedrohungsgrenze und Entscheidung:** Die Bridge läuft nur clusterintern hinter der
NetworkPolicy; erreichbar ist sie nur für gekennzeichnete Absender und bekommt Alert-Verkehr,
also wenige Anfragen. Vor der Tokenprüfung erreicht ein Angreifer nur den TLS-Handshake und
höchstens 8 KiB Kopf. Für diesen Einsatz genügen die Schutzmaßnahmen oben; ein eigener
Webserver oder ein Proxy brächte Abhängigkeiten ohne messbaren Gewinn. Bleibendes Risiko:
Wer im Cluster als Absender gekennzeichnet ist, kann mit 64 offen gehaltenen Verbindungen den
Eingang je bis zu 15 s blockieren (gemessen: danach wieder frei). Muss die Bridge breiter
erreichbar sein, gehört ein gepflegter Proxy mit Begrenzung je Absender davor
(`docs/offene-punkte.md`).

Gemessen unter Linux (Python 3.14.10, Prozess mit TLS, nur Loopback):

| Last | Ergebnis |
|---|---|
| Start | 34 MB RSS, 2 Threads |
| 1000 TLS-Verbindungen mit `/healthz` nacheinander | alle `200`, etwa 1,2 ms je Anfrage, Speicher unverändert |
| 200 TLS-Verbindungen gleichzeitig | alle `200` in 2,1 s, 36 MB, danach wieder 2 Threads |
| 64 Verbindungen offen gehalten, ohne Handshake | `/healthz` vorübergehend abgewiesen, Spitze 42 MB und 59 Threads, danach wieder frei |
| Zertifikatswechsel während 300 Verbindungen | 150 mit altem, 150 mit neuem Zertifikat, keine fehlgeschlagen |
| 200 abgebrochene Handshakes (RST) | kein Fehler im Log, `/healthz` danach `200`, keine offenen Dateien übrig |

## 11. CI und Release

Der Workflow `.github/workflows/ci.yml` läuft bei jedem Pull Request und bei jedem Tag `v*`.
Alle Actions sind per Commit-SHA gepinnt, das QEMU-Image per Digest. Das Image gibt es für
`linux/amd64` und `linux/arm64`; arm64 wird in der CI unter QEMU gebaut und geprüft.

- **Pull Request:** Commit-Adressen und Geheimnisse (siehe unten), ruff, pytest. Je
  Plattform: Image bauen ohne Push, danach mit Wegwerf-Zertifikat die Kette bis `/healthz`
  per HTTPS (`v<version>+<commit>`) prüfen, Label `org.opencontainers.image.revision` (voller
  Commit), kein Klartext auf dem Port, Nutzer 10001, nur Port 8080, SIGTERM. Zusätzlich SBOM
  (CycloneDX und SPDX), Grype-Scan und die Prüfung, dass der Scan etwas aussagt (unten);
  Berichte als Artefakte.
- **Tag:** Der Tag muss `v<VERSION>` lauten, für eine Vorabversion `v<VERSION>-rc.<n>`.
  `v*`-Tags darf laut Ruleset nur der Maintainer anlegen, ändern oder löschen. Vor allem
  anderen prüft die CI den Tagger und alle vom getaggten Commit erreichbaren Commits (nur
  GitHub-noreply) und die ganze Historie samt Commit- und Tag-Nachrichten auf Geheimnisse.
  Dann folgen:
  1. Multi-Arch-Push in das **private Zwischenpaket**
     `ghcr.io/mvdb/southbyte-alertbridge-pruefung`, mit SBOM- und Provenienz-Attestierung,
     nur per Digest, ohne Tag.
  2. Je Plattform: Prüfung des gepushten Images, SBOM-Dateien vom Digest, erneuter Scan.
  3. Erst danach kopiert der Job `markieren` (`.github/skripte/image-markieren.sh`) das Image
     unverändert in das öffentliche Paket `ghcr.io/mvdb/southbyte-alertbridge:<version>` und
     prüft, dass der Tag genau auf den geprüften Digest zeigt. Scheitert eine Prüfung, landet
     nichts im öffentlichen Paket. Das Zwischenpaket muss in GHCR privat bleiben (beim ersten
     Lauf prüfen: Paket-Einstellungen, „Change visibility“ nicht auf öffentlich).
  4. Der Job `signieren` signiert das Image im öffentlichen Paket keyless mit cosign
     (Sigstore), per Digest des Multi-Arch-Index, und prüft die Signatur sofort gegen diesen
     Workflow und Tag (siehe unten). Nur dieser Job darf ein OIDC-Token anfordern.
  5. GitHub-Release mit Beleg, Digest, Commit, Pull-Befehl und der Kustomize-Basis
     (`ref=<Commit>`, Digest). Vorher prüft das Release-Skript je Plattform, dass SBOM und
     Scan-Bericht da sind und nichts ab `high` offen ist, und dass der Tag noch auf den
     gebauten Commit zeigt; sonst entsteht kein Release. Assets: `sbom.cdx.json` und
     `sbom.spdx.json` (amd64), `sbom-arm64.cdx.json` und `sbom-arm64.spdx.json`.

**Release-Schwelle für Schwachstellen:** Der Lauf scheitert bei jedem Fund ab `high`, mit
oder ohne verfügbaren Fix (PR und Tag, je Plattform). Die Schwelle steht fest im Workflow;
ändern lässt sie sich nur per PR. Einziger Weg an einem Fund vorbei ist eine Ausnahme in
`.grype.yaml`, sichtbar im Diff und im Release-Beleg (Anzahl angewandter Ausnahmen). Jede
Regel ist eng und belegt:
- **Bindung:** CVE, Paketname(n), installierte Paketversion, Pakettyp und Fix-Status. Alle
  Felder müssen passen. Ändert sich die Paketversion (neues Basis-Image) oder der Fix-Status
  (Debian liefert einen Fix), greift die Regel nicht mehr, und der Fund meldet sich wieder.
- **Begründung** im Feld `reason`, immer gleich aufgebaut: `Entscheidung: …`, `Quelle: …`
  (Debian Security Tracker bzw. Hersteller), `Verantwortlich: …`, `Prüfen bis JJJJ-MM-TT`.
- `tests/test_workflow.py` lässt die CI scheitern, sobald ein Prüfdatum verstrichen ist,
  weiter als 120 Tage entfernt liegt oder eine Regel Bindung oder Begründung nicht hat. Dann
  neu bewerten und Datum verlängern oder den Fund beheben.
- **Neu bewerten:** mit frischer Grype-Datenbank die SBOM des gebauten Images je Plattform
  scannen, einmal ohne und einmal mit `.grype.yaml`; je Fund ab `high` den Eintrag im Debian
  Security Tracker lesen (Status, behobene Version, Hinweis „no-dsa“) und prüfen, ob die
  Bridge den betroffenen Teil überhaupt nutzt. Regeln, die nichts mehr treffen, entfernen.

Ein grüner Scan muss etwas aussagen: `.github/skripte/scan-pruefen.py` prüft je Plattform,
dass die SBOM mindestens 30 Debian-Pakete nennt, alle für diese Architektur (oder `all`),
dazu `libc6`, `libssl3t64`, `zlib1g` und das Python des Images; dass die SPDX-Datei Pakete
enthält; dass Grype Debian 13 erkannt hat und dass kein Fund ab `high` offen ist. Ohne diese
Prüfung bliebe die Schwelle bei einer leeren, unvollständigen oder vertauschten SBOM grün.
Grype selbst bricht ab, wenn seine Datenbank älter als fünf Tage ist. Der Release-Beleg
nennt die angewandten Ausnahmen getrennt als CVEs und Paketfunde.

Die angewandten Ausnahmen stehen im Artefakt (`grype-schwelle*.json`, `ignoredMatches`);
die Tabelle `grype*.txt` zeigt die übrigen Funde.

**Geheimnisse:** `.github/skripte/geheimnisse-pruefen.sh` sucht nach privaten Schlüsseln,
Schlüssel- und Keystore-Dateien, Tokens bekannter Anbieter, JWTs und URLs mit Zugangsdaten;
im PR in den Dateien und allen Commits des PR samt Commit-Nachrichten, beim Tag in den
Dateien, der ganzen Historie und allen Commit- und Tag-Nachrichten (die Tag-Nachricht wird
zu den Release-Notizen). Ausgenommen sind nur URLs zu reservierten Beispiel-Hosts (RFC 2606,
z. B. `.invalid`), und zwar nur der Treffer selbst, nicht die ganze Zeile. Das Log nennt nur
Ort und Regel, nie den Wert. Es ergänzt das Secret Scanning von GitHub, ersetzt es nicht.
Vor jedem Commit lokal als Hook:

```bash
printf '#!/bin/sh\nexec bash .github/skripte/geheimnisse-pruefen.sh --vorgemerkt\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

Meldet es einen Fund, zuerst das Geheimnis widerrufen bzw. erneuern; danach entfernen. Ist es
schon gepusht, gilt es als veröffentlicht, auch wenn der Commit später verschwindet.

**Commit-Adressen:** Die CI lässt einen PR nur durch, wenn Autor und Committer aller seiner
Commits eine GitHub-noreply-Adresse haben (`<ID>+<login>@users.noreply.github.com`, Bots,
`noreply@github.com`); bei einem Tag ebenso der Tagger und alle vom getaggten Commit
erreichbaren Commits, auch Merge-Commits der Web-Oberfläche, die die PR-Prüfung nicht sieht.
Solange die Historie ältere Commits mit persönlicher Adresse enthält, scheitert deshalb
jeder Release-Lauf. Das Log nennt nur Commit bzw. Tag und Feld, nie die Adresse. Die
Prüfung beim Tag läuft erst nach dem Push; sie verhindert Image-Tag und Release, nicht die
Veröffentlichung des Git-Tags selbst. Die GitHub-Einstellung unten prüft laut Doku nur den
Autor des jüngsten Commits, keine Tagger.
Voraussetzungen beim Mitwirken:
- lokal `git config user.email <ID>+<login>@users.noreply.github.com` im Repository (gilt
  auch für Tags);
- auf GitHub unter „Emails“ **Keep my email addresses private** (sonst trägt ein Merge über
  die Oberfläche die persönliche Adresse; diesen Merge-Commit sieht die PR-Prüfung nicht) und
  **Block command line pushes that expose my email**.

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
  des Basis-Images. Ausnahmen in `.grype.yaml`, die an der alten Paketversion hängen,
  danach entfernen.

Die Attestierungen am Image ansehen:

```bash
docker buildx imagetools inspect ghcr.io/mvdb/southbyte-alertbridge@sha256:<digest> --format '{{json .SBOM}}'
docker buildx imagetools inspect ghcr.io/mvdb/southbyte-alertbridge@sha256:<digest> --format '{{json .Provenance}}'
```

**Signatur prüfen** (ab 0.5.2; ältere Images sind nicht signiert). Die Signatur entsteht ohne
langlebigen Schlüssel: Das OIDC-Token des Release-Laufs belegt Repository, Workflow und Tag,
Sigstore stellt dafür ein kurzlebiges Zertifikat aus, und jede Signatur steht im öffentlichen
Transparenzlog Rekor. Prüfen heißt deshalb: Stammt die Signatur aus `ci.yml` dieses
Repositorys beim erwarteten Tag? Mit cosign v3, Digest und Tag aus den Release-Notizen:

```bash
cosign verify ghcr.io/mvdb/southbyte-alertbridge@sha256:<digest> \
  --certificate-identity "https://github.com/MvdB/southbyte-alertbridge/.github/workflows/ci.yml@refs/tags/v<version>" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Im Cluster kann eine Admission-Policy (etwa Kyverno oder der Sigstore Policy Controller) mit
denselben zwei Angaben nur signierte Images zulassen; als Identität dann einen regulären
Ausdruck auf `…/ci.yml@refs/tags/v*` statt eines festen Tags.
