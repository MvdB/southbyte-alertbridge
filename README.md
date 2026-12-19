# southbyte-alertbridge

Empfängt Meldungen im Format von Slack Incoming Webhooks und postet sie in eine Bubble von
Alcatel-Lucent Rainbow. Eingang nur per HTTPS, nach außen nur ausgehend, ohne
Laufzeitabhängigkeiten.

## Was tut die Bridge?

Ein Absender schickt `POST /hooks/<token>` mit Slack-JSON per HTTPS. Die Bridge sucht die
Bubble zum Token und setzt Slack-mrkdwn in Markdown um. Linkziele bleiben nur mit
`http://`, `https://`, `mailto:` oder `#` als Link; andere (etwa `javascript:`) entschärft
sie. Dann sendet sie den Text als Nachricht eines technischen Rainbow-Nutzers in diese Bubble.

| Kennzahl | Wert |
|---|---|
| Laufzeitabhängigkeiten | 0 (nur Python-Standardbibliothek, Python 3.15) |
| Eingang | HTTPS ab TLS 1.2 ohne Neuverhandlung, mit eigenem Zertifikat; `text`, ersatzweise `attachments[].fallback` bzw. `title` + `text` |
| Ausgaben je Alert | bis zu 5 Nachrichten zu höchstens 1000 Zeichen (einstellbar bis 4000) |
| Dringlichkeit je Route | Standard, Information, Important, Emergency |
| Antwortzeit-Grenze | 15 s je Alert, sonst `504` |
| Gleichzeitige Webhooks | höchstens 32, darüber sofort `503` |
| Offene Verbindungen | höchstens 64, darüber sofort geschlossen; Handshake, Kopf und Body müssen binnen 15 s ankommen |
| Kopf und Body | Anfragezeile und Kopf höchstens 8 KiB und 32 Zeilen, Body höchstens 64 KiB |
| Container | `linux/amd64` und `linux/arm64`; läuft als Nutzer 10001, nur Port 8080; 24 MiB Speicher nach Start und einer Anfrage |
| Release-Schwelle | kein Fund ab `high` im Image, außer begründeten Ausnahmen mit Prüfdatum |
| Herkunft | SBOM- und Provenienz-Attestierung am Image; ab 0.5.2 keyless signiert (cosign, Prüfbefehl in den Release-Notizen) |

## Für wen ist sie?

Für alle, die Alerts aus Monitoring, Gateways oder CI nach Rainbow statt nach Slack schicken
wollen, ohne dafür einen öffentlich erreichbaren Endpunkt zu betreiben. Jeder Absender, der
eine Slack-Webhook-URL konfigurieren kann, lässt sich anbinden. Mehrere Tokens bedienen
mehrere Bubbles, z. B. eine je Meldungsart.

## Wie nehme ich sie in Betrieb?

1. In Rainbow eine Anwendung und einen technischen Nutzer anlegen und den Nutzer in die
   Bubble aufnehmen.
2. `env.example` nach `alertbridge.env` kopieren und ausfüllen.
3. Ein Zertifikat für den Eingang besorgen: im Cluster von cert-manager oder der PKI des
   Hauses, für Docker notfalls mit `werkzeuge/tls_zertifikate.sh` in ein Verzeichnis
   außerhalb des Repositorys. Die Absender müssen der ausstellenden CA vertrauen.
4. Das Image liegt öffentlich unter `ghcr.io/mvdb/southbyte-alertbridge`; den Digest nennen
   die Release-Notizen. Starten: im Cluster mit einem Overlay nach
   `deploy/k8s/beispiel-overlay` (Commit und Digest aus den Release-Notizen, Proxy-Freigabe, Namespace; prüfen mit
   `werkzeuge/overlay_pruefen.sh`) und einem Secret aus `alertbridge.env`; mit Docker über
   ein eigenes Docker-Netz oder nur auf `127.0.0.1`.
5. Beim Absender die Slack-Webhook-URL durch
   `https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>` ersetzen.

Einzelheiten und Fehlerbilder stehen in [docs/betrieb.md](docs/betrieb.md). Welche
Rainbow-Endpunkte die Bridge nutzt, steht in [docs/rainbow-s2s.md](docs/rainbow-s2s.md).

## Wo sind die Grenzen?

- **Nur ausgehend:** keine Ereignisse oder Antworten aus Rainbow, kein Callback-Endpunkt.
  Im Kubernetes-Cluster ist die Bridge nur intern erreichbar (ClusterIP, NetworkPolicy);
  nach außen öffnet das Basis-Manifest nur DNS, den Weg zum Proxy gibt der Betrieb frei.
- **Token im Pfad:** Slack-kompatible Absender kennen nur eine URL. Die Bridge schreibt kein
  Zugriffslog; vorgeschaltete Komponenten dürfen den Pfad ebenfalls nicht protokollieren
  (`docs/betrieb.md`, Abschnitt 6).
- **Nur Text:** `blocks`, `username`, `icon_*` und `channel` werden ignoriert, Block Kit wird
  nicht dargestellt.
- **Fire and forget:** keine Warteschlange, kein Zwischenspeicher. Gleichzeitige Alerts
  gehen nacheinander über eine Anmeldung und eine Rainbow-Verbindung; nach einer gestörten
  Verbindung wird einmal neu aufgebaut. Ist Rainbow nicht erreichbar, bekommt der Absender
  `502`, `503` oder `504`.
- **Ein Nutzer, eine Instanz:** Die Bridge braucht einen eigenen technischen Rainbow-Nutzer
  und läuft je Nutzer genau einmal.
- **Datenschutz:** Alert-Texte gehen in die Rainbow-Cloud; die Bridge selbst loggt keine
  Inhalte, Tokens, Bubble- oder Nachrichten-IDs.

Sicherheitslücken bitte vertraulich melden: [SECURITY.md](SECURITY.md).

Offene Punkte und bewusst nicht gebaute Erweiterungen:
[docs/offene-punkte.md](docs/offene-punkte.md). Lizenz: MIT.

Unabhängiges Projekt, nicht von Alcatel-Lucent Enterprise herausgegeben oder unterstützt.
Alcatel-Lucent, Rainbow und Slack sind Marken ihrer jeweiligen Inhaber.

Built by [southbyte](https://southbyte.de).
