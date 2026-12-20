# Betrieb

```
Absender-Pod ──HTTPS POST /hooks/<token>──▶ Bridge (ClusterIP) ──HTTPS über Proxy──▶ Rainbow
```

## 1. Vorbereiten

1. **Anwendung** im Rainbow-Hub anlegen (App-ID, App-Secret); für die Produktion deployen.
2. **Technischer Nutzer** nur für die Bridge, als Mitglied der Bubble.
3. **Bubble-ID:** `python werkzeuge/rainbow_spike.py --bubbles`.
4. **Token** je Bubble, mindestens 20 Zeichen: `openssl rand -hex 24`.

## 2. Konfiguration

Nur Umgebungsvariablen, Vorlage `env.example`. Format `NAME=wert`, ohne Anführungszeichen.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `RAINBOW_HOST` | ja | `openrainbow.com` oder `sandbox.openrainbow.com` |
| `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET` | ja | Anwendung |
| `RAINBOW_LOGIN`, `RAINBOW_PASSWORD` | ja | technischer Nutzer |
| `BRIDGE_ROUTES` | ja | `token1=bubbleId1,token2=bubbleId2:important` |
| `BRIDGE_TLS_CERT`, `BRIDGE_TLS_KEY` | ja | Zertifikat und Schlüssel, PEM |
| `BRIDGE_OHNE_TLS` | nein | statt `BRIDGE_TLS_*`: `lokal` (nur `127.0.0.1`) oder `mesh` (Abschnitt 6) |
| `BRIDGE_MAX_CHARS` | nein | Standard `1000`, höchstens `4000` |
| `BRIDGE_LANG`, `LOG_LEVEL`, `BRIDGE_PORT` | nein | Standard `de`, `INFO`, `8080` |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | nein | Proxy nach Rainbow |
| `SSL_CERT_FILE` | nein | CA-Bundle bei TLS-Inspektion |

Dringlichkeit je Route, optional: `:information`, `:important`, `:emergency`.

## 3. Image beziehen oder bauen

Digest und Commit stehen in den Release-Notizen.

```bash
docker pull ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest>

# Signatur prüfen (ab 0.5.2, cosign v3)
cosign verify ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest> \
  --certificate-identity "https://github.com/MvdB/southbyte-alertbridge/.github/workflows/ci.yml@refs/tags/v<Version>" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# Selbst bauen
docker build \
  --build-arg PYTHON_VERSION="$(cat .python-version)" \
  --build-arg VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' src/alertbridge/__init__.py)" \
  --build-arg GIT_COMMIT="$(git rev-parse --short=7 HEAD)" \
  --build-arg REVISION="$(git rev-parse HEAD)" \
  -t southbyte-alertbridge .
```

## 4. Starten

### Kubernetes

Braucht `kubectl` und `openssl`.

```bash
NS=<namespace>
N=southbyte-alertbridge.$NS.svc
mkdir -p ~/alertbridge && cd ~/alertbridge

# 1. Zugangsdaten
cat > alertbridge.env <<'EOF'
RAINBOW_HOST=openrainbow.com
RAINBOW_APP_ID=<appId>
RAINBOW_APP_SECRET=<appSecret>
RAINBOW_LOGIN=<login>
RAINBOW_PASSWORD=<hier: Passwort>
BRIDGE_ROUTES=<token>=<bubbleId>
HTTPS_PROXY=http://<proxy>:<port>
EOF
kubectl create secret generic southbyte-alertbridge --from-env-file=alertbridge.env -n $NS

# 2. Zertifikat (gilt 10 Jahre, nichts erneuert es; mit cert-manager stattdessen
#    beispiel-overlay/certificate.yaml, das erneuert selbst)
openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
  -subj "/CN=alertbridge CA" -addext "basicConstraints=critical,CA:TRUE" \
  -keyout ca.key -out ca.crt
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -subj "/CN=$N" -keyout tls.key -out tls.csr
echo "subjectAltName=DNS:$N,DNS:$N.cluster.local" > san.ext
openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -days 3650 -extfile san.ext -out tls.crt
kubectl create secret tls southbyte-alertbridge-tls --cert=tls.crt --key=tls.key -n $NS

# 3. Overlay (Commit und Digest aus den Release-Notizen)
cat > kustomization.yaml <<EOF
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: $NS
resources:
  - https://github.com/MvdB/southbyte-alertbridge//deploy/k8s?ref=<Commit>
  - egress.yaml
images:
  - name: southbyte-alertbridge
    newName: ghcr.io/mvdb/southbyte-alertbridge
    digest: sha256:<Digest>
EOF
cat > egress.yaml <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: southbyte-alertbridge-egress-proxy
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: southbyte-alertbridge
  policyTypes: [Egress]
  egress:
    - to:
        - ipBlock:
            cidr: <Proxy-IP>/32
      ports:
        - port: <Proxy-Port>
          protocol: TCP
EOF

# 4. Starten
kubectl apply -k .
kubectl logs deploy/southbyte-alertbridge -n $NS   # „gestartet“
```

`ca.crt` bekommen die Absender; `ca.key` nie in den Cluster.

**Proxy aus einer ConfigMap:** `HTTPS_PROXY` oben weglassen, in `kustomization.yaml`
`patches: [{path: proxy.yaml}]` ergänzen und `proxy.yaml` anlegen:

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

Zertifikat wie oben, mit `N=alertbridge`, lesbar für Nutzer 10001.

```bash
docker network create alertbridge
docker run -d --name alertbridge --network alertbridge --env-file alertbridge.env \
  -e BRIDGE_TLS_CERT=/tls/tls.crt -e BRIDGE_TLS_KEY=/tls/tls.key -v <verzeichnis>:/tls:ro \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest>
```

Absender ins selbe Netz; URL `https://alertbridge:8080/hooks/<token>`. Mit `-p` nur
`127.0.0.1:8080:8080`.

### Ändern

| Was | Wie |
|---|---|
| Konfiguration | Kubernetes: `kubectl rollout restart deployment/southbyte-alertbridge -n <namespace>`; Docker: Container neu erstellen (`docker restart` genügt nicht) |
| Zertifikat | Secret bzw. Dateien ersetzen; kein Neustart nötig |
| Passwort, App-Secret | in Rainbow ändern, sofort neuen Wert anwenden und neu starten |
| Token | neue Route zusätzlich eintragen, Absender umstellen, alte entfernen |

## 5. Absender anbinden

URL: `https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`

- Der Absender braucht `ca.crt`.
- Pod **und** Namespace des Absenders brauchen das Label
  `southbyte-alertbridge/absender: "true"`.

```bash
kubectl label namespace <namespace-des-absenders> southbyte-alertbridge/absender=true

# Test aus dem Absender-Pod
curl --cacert ca.crt -X POST \
  "https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>" \
  -H 'Content-Type: application/json' -d '{"text":"Test"}'
```

| Antwort | Bedeutung |
|---|---|
| `200`, `ok` | gesendet |
| `4xx` | ungültige Eingabe oder unbekanntes Token |
| `502` | Rainbow-Fehler |
| `503` | Login-Sperre, Ratenlimit oder mehr als 32 Webhooks gleichzeitig |
| `504` | länger als 15 s |
| keine | mehr als 64 offene Verbindungen, TLS gescheitert oder Anfrage nicht binnen 15 s da |

Keine Warteschlange, ein technischer Nutzer, genau ein Replikat.

## 6. Netzwerk

- **Eingang:** nur ClusterIP, nur HTTPS ab TLS 1.2.
- **NetworkPolicy:** eingehend nur TCP 8080 von gekennzeichneten Absendern; ausgehend nur
  DNS und, über das Overlay, der Proxy. Wirkt nur mit einem Netz-Plugin, das sie umsetzt.
- **Proxy:** `openrainbow.com:443` freigeben. Ist nur `HTTP_PROXY` gesetzt, gilt er auch
  für HTTPS.
- **TLS-Inspektion:** CA-Bundle einhängen und `SSL_CERT_FILE` setzen.
- **Service-Mesh statt Zertifikat:** `BRIDGE_OHNE_TLS=mesh`, Volume und `BRIDGE_TLS_*`
  entfernen, Probes auf `scheme: HTTP`. Nur mit mTLS im Modus „strict“.
- **Token im Pfad:** Komponenten vor der Bridge dürfen den Pfad nicht protokollieren.
- **Zertifikat abgelaufen:** Die Bridge startet nicht bzw. lehnt neue Verbindungen ab.

## 7. Datenschutz

- Alert-Texte landen in der Rainbow-Cloud.
- Die Bridge loggt keine Inhalte, Tokens, Passwörter, IDs oder Absender-Adressen.
- Sie schreibt nur auf stdout und speichert nichts.

## 8. Logs

Je Ereignis eine JSON-Zeile auf stdout.

| Ereignis | Bedeutung |
|---|---|
| `gestartet` | Version, Routen, `proxy`, `tls`, `tls_gueltig_tage` |
| `angemeldet`, `JWT erneuert` | Login bzw. Erneuern |
| `Verbindung aufgebaut` | `verbindungen` (erwartet 1) |
| `Verbindung gestört, baue sie neu auf` | einmaliger Neuaufbau |
| `Webhook` | `route`, `status`, `dauer_ms`, `stuecke`, `nachrichten`; bei Fehlern `fehler`, `rainbow_status`, `rainbow_code` |
| `abgewiesen` | `status` oder `grund`: `kopf`, `ausgelastet`, `verbindungen`, `tls` |
| `Login abgelehnt` | `fehlversuche`, `sperre_s` |
| `TLS-Zertifikat …` | `neu geladen`, `nicht ladbar`, `abgelaufen` |

**Überwachung:** `/healthz` prüft nur den Prozess. Zusätzlich ein regelmäßiger Bericht als
Lebenszeichen und ein Alarm bei `"stufe": "ERROR"` über einen anderen Kanal.

## 9. Fehlerbilder

| Bild | Ursache |
|---|---|
| Pod: `MountVolume.SetUp failed for volume "tls"` | Secret `southbyte-alertbridge-tls` fehlt im Namespace |
| Pod: `InvalidImageName` | Digest im Overlay fehlt |
| Exit 2, `Konfiguration ungültig` | Variable fehlt, Platzhalter oder Anführungszeichen |
| Exit 2, `TLS-Zertifikat nicht ladbar` | Datei fehlt, nicht lesbar für Nutzer 10001 oder Schlüssel passt nicht |
| Absender meldet Zertifikatsfehler | CA fehlt beim Absender oder Name nicht im Zertifikat |
| `curl` bekommt keine Antwort | Label an Pod oder Namespace fehlt, oder Klartext statt HTTPS |
| `404` | Token passt zu keiner Route |
| `502`, `Login abgelehnt` | Login, Passwort, App-ID, Secret oder Host falsch |
| `503`, `Login-Sperre aktiv` | 3 abgelehnte Logins (15 min) oder Kontosperre (60 min) |
| `502`, `join: abgelehnt` | Bubble-ID falsch oder Mitgliedschaft fehlt |
| `502`, `Rainbow nicht erreichbar` | Egress, DNS, Proxy oder CA-Bundle |
| `503`, `Ratenlimit` oder `ausgelastet` | zu viele Alerts |
| `504` | Sendung über 15 s; Netzweg und Proxy prüfen |
| `verbindungen` über 1 | zweite Instanz mit demselben Nutzer |
| geänderte Werte wirken nicht | nicht neu gestartet (Abschnitt 4, „Ändern“) |

## 10. Warum keine Webframework-Abhängigkeit

Keine Laufzeitabhängigkeiten. `http.server` ist laut Python-Doku nicht für den
Produktivbetrieb empfohlen; Ausgleich:

- höchstens 64 offene Verbindungen und 32 Webhooks gleichzeitig;
- Handshake, Kopf und Body binnen 15 s; Kopf höchstens 8 KiB, Body höchstens 64 KiB;
- nur `GET /healthz` und `POST /hooks/<token>`, nur JSON, eine Anfrage je Verbindung;
- Antworten ohne Teile der Anfrage, kein Zugriffslog;
- Linkziele außer `http://`, `https://`, `mailto:` und `#` werden entschärft.

Gedacht für clusterinternen Alert-Verkehr. Ein gekennzeichneter Absender kann den Eingang
mit 64 offenen Verbindungen je bis zu 15 s blockieren; für breiteren Zugriff gehört ein Proxy
davor.
