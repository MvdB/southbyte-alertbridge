# southbyte-alertbridge

Empfängt Meldungen im Format von Slack Incoming Webhooks und postet sie in eine Bubble von
Alcatel-Lucent Rainbow.

```
Absender ──HTTPS POST /hooks/<token>──▶ Bridge ──HTTPS ausgehend──▶ Rainbow
```

- Keine Laufzeitabhängigkeiten, nur Python-Standardbibliothek.
- Eingang nur per HTTPS und clusterintern; nach außen nur ausgehend.
- Image für `linux/amd64` und `linux/arm64`, signiert, mit SBOM:
  `ghcr.io/mvdb/southbyte-alertbridge`.

## Inbetriebnahme

1. In Rainbow eine Anwendung und einen technischen Nutzer anlegen, Nutzer in die Bubble
   aufnehmen.
2. `env.example` nach `alertbridge.env` kopieren und ausfüllen.
3. Zertifikat für den Eingang besorgen.
4. Starten: im Cluster mit einem Overlay nach `deploy/k8s/beispiel-overlay`, sonst mit
   Docker.
5. Beim Absender die Slack-Webhook-URL ersetzen durch
   `https://southbyte-alertbridge.<namespace>.svc.cluster.local:8080/hooks/<token>`.

Befehle und Fehlerbilder: [docs/betrieb.md](docs/betrieb.md). Genutzte Rainbow-Endpunkte:
[docs/rainbow-s2s.md](docs/rainbow-s2s.md).

## Grenzen

- **Nur Text:** `text`, ersatzweise `attachments`; Block Kit wird nicht dargestellt.
- **Länge:** je Alert bis zu 5 Nachrichten zu höchstens 1000 Zeichen (einstellbar bis 4000).
- **Fire and forget:** keine Warteschlange. Ist Rainbow nicht erreichbar, bekommt der
  Absender `502`, `503` oder `504`.
- **Ein Nutzer, eine Instanz:** eigener technischer Rainbow-Nutzer, genau ein Replikat.
- **Last:** höchstens 32 Webhooks gleichzeitig, 15 s je Alert.
- **Token im Pfad:** Komponenten vor der Bridge dürfen den Pfad nicht protokollieren.
- **Datenschutz:** Alert-Texte gehen in die Rainbow-Cloud; die Bridge loggt keine Inhalte,
  Tokens oder IDs.

Offene Punkte: [docs/offene-punkte.md](docs/offene-punkte.md). Sicherheitslücken vertraulich
melden: [SECURITY.md](SECURITY.md). Lizenz: MIT.

Unabhängiges Projekt, nicht von Alcatel-Lucent Enterprise herausgegeben oder unterstützt.
Alcatel-Lucent, Rainbow und Slack sind Marken ihrer jeweiligen Inhaber.

Built by [southbyte](https://southbyte.de).
