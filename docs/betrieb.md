# Betrieb

```
Absender ──HTTPS POST /hooks/<token>──▶ Bridge ──HTTPS über Proxy──▶ Rainbow
```

| Variante | Absender | TLS endet | Abschnitt |
|---|---|---|---|
| Docker | Container im selben Docker-Netz | in der Bridge, eigenes Zertifikat | 2 |
| Kubernetes intern | Pods im Cluster | im Service-Mesh, Bridge ohne Zertifikat | 3 |
| Kubernetes extern | Systeme außerhalb des Clusters | im Ingress, dahinter in der Bridge, eigenes Zertifikat | 4 |

Ein Kubernetes-Service verschlüsselt nicht, und hinter einem Ingress ist der Weg zum Pod
Klartext. Ohne Zertifikat läuft die Bridge deshalb nur hinter einem Service-Mesh.

## 1. Allgemein

### Vorbereiten

1. **Anwendung** im Rainbow-Hub anlegen (App-ID, App-Secret); für die Produktion deployen.
2. **Technischer Nutzer** nur für die Bridge, als Mitglied der Bubble.
3. **Bubble-ID:** Die Bridge loggt beim Start alle Bubbles des technischen Nutzers
   (Abschnitt 8). Für den ersten Start genügt in `BRIDGE_ROUTES` eine vorläufige ID. Ohne
   Bridge: `python werkzeuge/rainbow_spike.py --bubbles`.
4. **Token** je Bubble, mindestens 20 Zeichen: `openssl rand -hex 24`.

### Konfiguration

Nur Umgebungsvariablen, Vorlage `env.example`. Format `NAME=wert`, ohne Anführungszeichen.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `RAINBOW_HOST` | ja | `openrainbow.com` oder `sandbox.openrainbow.com` |
| `RAINBOW_APP_ID`, `RAINBOW_APP_SECRET` | ja | Anwendung |
| `RAINBOW_LOGIN`, `RAINBOW_PASSWORD` | ja | technischer Nutzer |
| `BRIDGE_ROUTES` | ja | `token1=bubbleId1,token2=bubbleId2:important` |
| `BRIDGE_TLS_CERT`, `BRIDGE_TLS_KEY` | ja | Zertifikat und Schlüssel, PEM |
| `BRIDGE_OHNE_TLS` | nein | statt `BRIDGE_TLS_*`: `lokal` (nur `127.0.0.1`) oder `mesh` (Abschnitt 3) |
| `BRIDGE_MAX_CHARS` | nein | Standard `1000`, höchstens `4000` |
| `BRIDGE_LANG`, `LOG_LEVEL`, `BRIDGE_PORT` | nein | Standard `de`, `INFO`, `8080` |
| `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` | nein | Proxy nach Rainbow |
| `SSL_CERT_FILE` | nein | CA-Bundle bei TLS-Inspektion |
| `RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG` | nein | `ja`: Zertifikat von Rainbow bzw. des Proxys nicht prüfen; unsicher (Abschnitt 6) |

Dringlichkeit je Route, optional: `:information`, `:important`, `:emergency`.

```bash
mkdir -p ~/alertbridge && cd ~/alertbridge
cat > alertbridge.env <<'EOF'
RAINBOW_HOST=openrainbow.com
RAINBOW_APP_ID=<appId>
RAINBOW_APP_SECRET=<appSecret>
RAINBOW_LOGIN=<login>
RAINBOW_PASSWORD=<hier: Passwort>
BRIDGE_ROUTES=<token>=<bubbleId>
HTTPS_PROXY=http://<proxy>:<port>
EOF
```

### Image beziehen oder bauen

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

### Zertifikat der Bridge

Braucht `openssl`. Gilt 3 Jahre, nichts erneuert es. `N` ist der Name, unter dem die
Absender die Bridge ansprechen.

```bash
N=<Name>   # Docker: alertbridge; Kubernetes: southbyte-alertbridge.<namespace>.svc
openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1095 \
  -subj "/CN=alertbridge CA" -addext "basicConstraints=critical,CA:TRUE" \
  -keyout ca.key -out ca.crt
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -subj "/CN=$N" -keyout tls.key -out tls.csr
echo "subjectAltName=DNS:$N,DNS:$N.cluster.local" > san.ext
openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -days 1095 -extfile san.ext -out tls.crt
```

`ca.crt` bekommt, wer die Bridge direkt anspricht; `ca.key` nie in den Cluster.

### Antworten

| Antwort | Bedeutung |
|---|---|
| `200`, `ok` | gesendet |
| `4xx` | ungültige Eingabe oder unbekanntes Token |
| `502` | Rainbow-Fehler |
| `503` | Login-Sperre, Ratenlimit oder mehr als 32 Webhooks gleichzeitig |
| `504` | länger als 15 s |
| keine | mehr als 64 offene Verbindungen, TLS gescheitert oder Anfrage nicht binnen 15 s da |

Keine Warteschlange, ein technischer Nutzer, genau ein Replikat.

## 2. Docker

Zertifikat mit `N=alertbridge`, lesbar für Nutzer 10001.

```bash
docker network create alertbridge
docker run -d --name alertbridge --network alertbridge --env-file alertbridge.env \
  -e BRIDGE_TLS_CERT=/tls/tls.crt -e BRIDGE_TLS_KEY=/tls/tls.key -v <verzeichnis>:/tls:ro \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest>
```

Absender ins selbe Netz, mit `ca.crt`; URL `https://alertbridge:8080/hooks/<token>`. Mit
`-p` nur `127.0.0.1:8080:8080`.

## 3. Kubernetes intern

Absender sind Pods im selben Cluster und sprechen den Service (ClusterIP) direkt an. Die
Bridge läuft ohne Zertifikat (`BRIDGE_OHNE_TLS=mesh`) und nimmt Klartext an.

**Voraussetzung:** Ein Service-Mesh verschlüsselt den Weg zwischen Absender und Bridge mit
mTLS im Modus „strict“, und Bridge wie Absender gehören zum Mesh. Ohne Mesh gehen Token und
Alert-Text unverschlüsselt durchs Clusternetz; dann Abschnitt 4 ohne Ingress.

Braucht `kubectl`.

```bash
NS=<namespace>

# 1. Zugangsdaten
kubectl create secret generic southbyte-alertbridge --from-env-file=alertbridge.env -n $NS

# 2. Overlay (Commit und Digest aus den Release-Notizen)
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

# 3. Starten
kubectl apply -k .
kubectl logs deploy/southbyte-alertbridge -n $NS   # „gestartet“, "tls": "aus"
```

Die Manifeste setzen `BRIDGE_OHNE_TLS=mesh`; der Service-Port heißt `http`, weil Istio das
Protokoll aus dem Namen liest. Aufnahme ins Mesh (Sidecar, Probes) nach der Doku des
Meshes; nicht erprobt (`docs/offene-punkte.md`).

**Proxy aus einer ConfigMap:** `HTTPS_PROXY` in `alertbridge.env` weglassen, in
`kustomization.yaml` `patches: [{path: proxy.yaml}]` ergänzen und `proxy.yaml` anlegen:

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

### Absender anbinden

URL: `http://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`

- Das Mesh verschlüsselt; der Absender braucht kein `ca.crt`.
- Pod **und** Namespace des Absenders brauchen das Label
  `southbyte-alertbridge/absender: "true"`.

```bash
kubectl label namespace <namespace-des-absenders> southbyte-alertbridge/absender=true

# Test aus dem Absender-Pod
curl -X POST \
  "http://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>" \
  -H 'Content-Type: application/json' -d '{"text":"Test"}'
```

## 4. Kubernetes extern

Absender liegen außerhalb des Clusters und kommen über einen Ingress. Die Bridge hat ein
eigenes Zertifikat, damit auch der Weg vom Ingress zum Pod verschlüsselt ist. Nicht erprobt
(`docs/offene-punkte.md`).

Aufbau wie Abschnitt 3, vor dem Starten zusätzlich:

1. **Zertifikat der Bridge** aus Abschnitt 1 mit `N=southbyte-alertbridge.<namespace>.svc`
   (mit cert-manager stattdessen `beispiel-overlay/certificate.yaml`, das erneuert selbst):
   `kubectl create secret tls southbyte-alertbridge-tls --cert=tls.crt --key=tls.key -n $NS`
2. **TLS einschalten:** in `kustomization.yaml` `patches: [{path: tls.yaml}]` ergänzen und
   `tls.yaml` anlegen (Vorlage: `deploy/k8s/beispiel-overlay/tls.yaml`):

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: southbyte-alertbridge
spec:
  template:
    spec:
      securityContext:
        fsGroup: 10001
      containers:
        - name: alertbridge
          env:
            - name: BRIDGE_OHNE_TLS
              $patch: delete
            - name: BRIDGE_TLS_CERT
              value: /tls/tls.crt
            - name: BRIDGE_TLS_KEY
              value: /tls/tls.key
          volumeMounts:
            - name: tls
              mountPath: /tls
              readOnly: true
          readinessProbe:
            httpGet:
              scheme: HTTPS
          livenessProbe:
            httpGet:
              scheme: HTTPS
      volumes:
        - name: tls
          secret:
            secretName: southbyte-alertbridge-tls
            defaultMode: 0440
---
apiVersion: v1
kind: Service
metadata:
  name: southbyte-alertbridge
spec:
  ports:
    - name: https
      port: 8080
      protocol: TCP
```

3. **Öffentliches Zertifikat** für `<hostname>` als Secret vom Typ `kubernetes.io/tls` im
   Namespace der Bridge.
4. **Ingress und NetworkPolicy** als `ingress.yaml` in `resources` des Overlays:

```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: southbyte-alertbridge
spec:
  ingressClassName: <Klasse>
  tls:
    - hosts: [<hostname>]
      secretName: <Secret mit dem öffentlichen Zertifikat>
  rules:
    - host: <hostname>
      http:
        paths:
          - path: /hooks/
            pathType: Prefix
            backend:
              service:
                name: southbyte-alertbridge
                port:
                  name: https
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: southbyte-alertbridge-ingress-controller
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: southbyte-alertbridge
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: <Namespace des Ingress-Controllers>
          podSelector:
            matchLabels:
              app.kubernetes.io/name: <Name des Ingress-Controllers>
      ports:
        - port: 8080
          protocol: TCP
```

5. **Controller einstellen:**

| | ingress-nginx | Traefik |
|---|---|---|
| HTTPS zum Pod | Annotation am Ingress: `nginx.ingress.kubernetes.io/backend-protocol: "HTTPS"` | von selbst, weil der Service-Port mit `tls.yaml` `https` heißt |
| Zertifikat der Bridge | wird nicht geprüft; einschalten mit `proxy-ssl-verify`, `proxy-ssl-secret`, `proxy-ssl-name` | wird geprüft; CA und Name über einen `ServersTransport` hinterlegen |
| Zugriffslog | an; für diesen Ingress abschalten: `nginx.ingress.kubernetes.io/enable-access-log: "false"` | prüfen, ob eines geschrieben wird |

URL: `https://<hostname>/hooks/<token>`. Der Absender braucht kein `ca.crt`.

- **Ohne Ingress, ohne Mesh:** nur Schritte 1 und 2; Absender im Cluster wie in Abschnitt 3
  anbinden, aber mit `https://` und `curl --cacert ca.crt`.
- Das Zugriffslog des Controllers enthält sonst den Pfad und damit das Token.
- Das Token ist der einzige Schutz; Quelladressen am Controller oder an der Firewall
  einschränken.
- Läuft der Controller im Host-Netz, greift der `podSelector` nicht; dann per `ipBlock` die
  Adressen der Knoten freigeben.

## 5. Ändern

| Was | Wie |
|---|---|
| Konfiguration | Kubernetes: `kubectl rollout restart deployment/southbyte-alertbridge -n <namespace>`; Docker: Container neu erstellen (`docker restart` genügt nicht) |
| Zertifikat | Secret bzw. Dateien ersetzen; kein Neustart nötig |
| Passwort, App-Secret | in Rainbow ändern, sofort neuen Wert anwenden und neu starten |
| Token | neue Route zusätzlich eintragen, Absender umstellen, alte entfernen |

## 6. Netzwerk

- **Eingang:** HTTPS ab TLS 1.2, mit `BRIDGE_OHNE_TLS=mesh` Klartext hinter dem Mesh; in
  Kubernetes nur ClusterIP.
- **NetworkPolicy:** eingehend nur TCP 8080 von gekennzeichneten Absendern; ausgehend nur
  DNS und, über das Overlay, der Proxy. Wirkt nur mit einem Netz-Plugin, das sie umsetzt.
- **Proxy:** `openrainbow.com:443` freigeben. Ist nur `HTTP_PROXY` gesetzt, gilt er auch
  für HTTPS.
- **TLS-Inspektion:** CA-Bundle einhängen und `SSL_CERT_FILE` setzen.
- **Ohne Zertifikatsprüfung:** `RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja` nur, wenn sich die CA
  des Proxys nicht einhängen lässt. Wer auf dem Weg zum Proxy oder zu Rainbow sitzt, kann dann
  Login, Passwort und App-Secret mitlesen. In Kubernetes nur aus dem Secret; die Bridge warnt
  beim Start.
- **Token im Pfad:** Komponenten vor der Bridge dürfen den Pfad nicht protokollieren.
- **Zertifikat abgelaufen:** Die Bridge startet nicht bzw. lehnt neue Verbindungen ab.

## 7. Datenschutz

- Alert-Texte landen in der Rainbow-Cloud.
- Die Bridge loggt keine Inhalte, Tokens, Passwörter oder Absender-Adressen.
- IDs loggt sie nur beim Start: je Bubble des technischen Nutzers ID und Name. Wer das Log
  lesen darf, sieht damit, in welchen Bubbles der Nutzer Mitglied ist.
- Sie schreibt nur auf stdout und speichert nichts.

## 8. Logs

Je Ereignis eine JSON-Zeile auf stdout.

| Ereignis | Bedeutung |
|---|---|
| `gestartet` | Version, Routen, `proxy`, `tls`, `tls_gueltig_tage` |
| `Bubble` | beim Start je Bubble des technischen Nutzers: `id`, `name` |
| `Bubbles aufgelistet` | `anzahl`; ab 100 der `hinweis`, dass die Liste dort endet |
| `Bubbles nicht abrufbar` | Warnung mit `fehler`, wie bei `Webhook`; die Bridge läuft weiter |
| `angemeldet`, `JWT erneuert` | Login bzw. Erneuern |
| `Verbindung aufgebaut` | `verbindungen` (erwartet 1) |
| `Verbindung gestört, baue sie neu auf` | einmaliger Neuaufbau |
| `Webhook` | `route`, `status`, `dauer_ms`, `stuecke`, `nachrichten`; bei Fehlern `fehler`, `rainbow_status`, `rainbow_code`, bei Netzfehlern `ursache` |
| `abgewiesen` | `status` oder `grund`: `kopf`, `ausgelastet`, `verbindungen`, `tls` |
| `Login abgelehnt` | `fehlversuche`, `sperre_s` |
| `TLS-Zertifikat …` | `neu geladen`, `nicht ladbar`, `abgelaufen` |
| `Eingang ohne TLS`, `Rainbow ohne Zertifikatsprüfung` | Warnung beim Start, mit `grund` |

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
| `curl` bekommt keine Antwort | Label an Pod oder Namespace fehlt, oder Klartext und HTTPS verwechselt |
| Fehler vom Ingress, im Log der Bridge kein `Webhook` | NetworkPolicy für den Controller fehlt, er spricht Klartext zum Pod oder lehnt das Zertifikat der Bridge ab |
| `404` | Token passt zu keiner Route |
| `502`, `Login abgelehnt` | Login, Passwort, App-ID, Secret oder Host falsch |
| `503`, `Login-Sperre aktiv` | 3 abgelehnte Logins (15 min) oder Kontosperre (60 min) |
| `502`, `join: abgelehnt` | Bubble-ID falsch oder Mitgliedschaft fehlt |
| `502`, `Rainbow nicht erreichbar` | laut `ursache`: `dns` (Name des Proxys bzw. von Rainbow nicht auflösbar), `verbindung abgelehnt` (Proxy-Adresse oder -Port), `proxy <status>` (Proxy lehnt das Ziel ab, z. B. `403`, `407`), `zertifikat` (TLS-Inspektion: CA-Bundle per `SSL_CERT_FILE`), `tls`; sonst Egress |
| `503`, `Ratenlimit` oder `ausgelastet` | zu viele Alerts |
| `504` | Sendung über 15 s; Netzweg und Proxy prüfen |
| `verbindungen` über 1 | zweite Instanz mit demselben Nutzer |
| geänderte Werte wirken nicht | nicht neu gestartet (Abschnitt 5) |

## 10. Warum keine Webframework-Abhängigkeit

Keine Laufzeitabhängigkeiten. `http.server` ist laut Python-Doku nicht für den
Produktivbetrieb empfohlen; Ausgleich:

- höchstens 64 offene Verbindungen und 32 Webhooks gleichzeitig;
- Handshake, Kopf und Body binnen 15 s; Kopf höchstens 8 KiB, Body höchstens 64 KiB;
- nur `GET /healthz` und `POST /hooks/<token>`, nur JSON, eine Anfrage je Verbindung;
- Antworten ohne Teile der Anfrage, kein Zugriffslog;
- Linkziele außer `http://`, `https://`, `mailto:` und `#` werden entschärft.

Gedacht für clusterinternen Alert-Verkehr. Ein gekennzeichneter Absender kann den Eingang
mit 64 offenen Verbindungen je bis zu 15 s blockieren; für Zugriff von außen gehört ein
Proxy davor, etwa der Ingress-Controller aus Abschnitt 4.
