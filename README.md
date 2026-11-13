# southbyte-alertbridge

Empfängt Meldungen im Format von Slack Incoming Webhooks und postet sie in eine Bubble von
Alcatel-Lucent Rainbow. Nur ausgehend, ohne Laufzeitabhängigkeiten.

## Was tut die Bridge?

Ein Absender schickt `POST /hooks/<token>` mit Slack-JSON. Die Bridge sucht die Bubble zum
Token und setzt Slack-mrkdwn in Markdown um. Dann sendet sie den Text als Nachricht eines
technischen Rainbow-Nutzers in diese Bubble.

| Kennzahl | Wert |
|---|---|
| Laufzeitabhängigkeiten | 0 (nur Python-Standardbibliothek, Python 3.14) |
| Eingang | `text`; ersatzweise `attachments[].fallback` bzw. `title` + `text` |
| Ausgaben je Alert | bis zu 5 Nachrichten zu höchstens 1000 Zeichen (einstellbar bis 4000) |
| Dringlichkeit je Route | Standard, Information, Important, Emergency |
| Antwortzeit-Grenze | 15 s je Alert, sonst `504` |
| Gleichzeitige Webhooks | höchstens 32, darüber sofort `503` |
| Offene Verbindungen | höchstens 64, darüber sofort geschlossen; Kopf und Body müssen binnen 15 s ankommen |
| Body | höchstens 64 KiB |
| Container | `linux/amd64` und `linux/arm64`; läuft als Nutzer 10001, nur Port 8080; 24 MiB Speicher nach Start und einer Anfrage |

## Für wen ist sie?

Für alle, die Alerts aus Monitoring, Gateways oder CI nach Rainbow statt nach Slack schicken
wollen, ohne dafür einen öffentlich erreichbaren Endpunkt zu betreiben. Jeder Absender, der
eine Slack-Webhook-URL konfigurieren kann, lässt sich anbinden. Mehrere Tokens bedienen
mehrere Bubbles, z. B. eine je Meldungsart.

## Wie nehme ich sie in Betrieb?

1. In Rainbow eine Anwendung und einen technischen Nutzer anlegen und den Nutzer in die
   Bubble aufnehmen.
2. `env.example` nach `.env` kopieren und ausfüllen.
3. Image bauen und starten: lokal mit `docker run --env-file .env …`, im Cluster mit der
   Kustomize-Basis in `deploy/k8s` und einem Secret aus derselben `.env`.
4. Beim Absender die Slack-Webhook-URL durch
   `http://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>` ersetzen.

Einzelheiten und Fehlerbilder stehen in [docs/betrieb.md](docs/betrieb.md). Welche Rainbow-Endpunkte die Bridge nutzt, steht in
[docs/rainbow-s2s.md](docs/rainbow-s2s.md).

## Wo sind die Grenzen?

- **Nur ausgehend:** keine Ereignisse oder Antworten aus Rainbow, kein Callback-Endpunkt.
  Im Kubernetes-Cluster ist die Bridge nur intern erreichbar (ClusterIP, NetworkPolicy).
- **Nur Text:** `blocks`, `username`, `icon_*` und `channel` werden ignoriert, Block Kit wird
  nicht dargestellt.
- **Fire and forget:** keine Warteschlange, kein Zwischenspeicher. Gleichzeitige Alerts
  gehen nacheinander über eine Anmeldung und eine Rainbow-Verbindung; nach einer gestörten
  Verbindung wird einmal neu aufgebaut. Ist Rainbow nicht erreichbar, bekommt der Absender
  `502`, `503` oder `504`.
- **Ein Nutzer, eine Instanz:** Die Bridge braucht einen eigenen technischen Rainbow-Nutzer
  und läuft je Nutzer genau einmal.
- **Datenschutz:** Alert-Texte gehen in die Rainbow-Cloud; die Bridge selbst loggt keine
  Inhalte.

Offene Punkte und bewusst nicht gebaute Erweiterungen:
[docs/offene-punkte.md](docs/offene-punkte.md). Lizenz: MIT.

Built by [southbyte](https://southbyte.de).
