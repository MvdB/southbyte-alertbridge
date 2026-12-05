# Sicherheit

## Unterstützte Versionen

Sicherheitskorrekturen erscheinen nur für die jeweils neueste veröffentlichte Version, als
neue Patch-Version mit Release und Image-Digest. Ältere Versionen werden nicht nachgepflegt;
bitte auf die neueste Version aktualisieren.

| Version | Unterstützt |
|---|---|
| neueste Version (siehe Releases) | ja |
| alle älteren | nein |

## Schwachstelle melden

Bitte **nicht** über öffentliche Issues, Pull Requests oder Diskussionen, sondern vertraulich
über **GitHub Private Vulnerability Reporting**: im Reiter „Security“ des Repositorys auf
„Report a vulnerability“. Geht das nicht, ersatzweise per E-Mail an
**security@southbyte.de** mit „southbyte-alertbridge“ im Betreff.

Hilfreich in der Meldung:
- betroffene Version bzw. Image-Digest und Plattform (`linux/amd64`, `linux/arm64`);
- Beschreibung, Auswirkung und Schritte zum Nachstellen;
- ob ein Angreifer dafür im Cluster-Netz sein muss oder ein gültiges Token braucht.

Bitte keine echten Zugangsdaten, Tokens, Bubble-IDs oder Alert-Inhalte mitschicken; frei
erfundene Werte genügen.

Das Projekt pflegt eine einzelne Person. Ziel ist eine Eingangsbestätigung binnen 14 Tagen
und danach eine Einschätzung mit Zeitplan. Nach einer Korrektur erscheint ein Security
Advisory; wer meldet, wird auf Wunsch genannt.

## Abgrenzung

- **Im Rahmen:** Quelltext der Bridge, `Dockerfile`, Kubernetes-Manifeste unter
  `deploy/k8s`, Workflows und Skripte unter `.github/`, Werkzeuge unter `werkzeuge/`.
- **Nicht im Rahmen:** Alcatel-Lucent Rainbow selbst (bitte an den Hersteller), Pakete des
  Basis-Images (bitte an Debian bzw. das Python-Projekt; die Bridge zieht Korrekturen über
  ein neues Basis-Image nach, siehe `docs/betrieb.md`, Abschnitt 11) und die Absender der
  Webhooks.

Wie die Bridge gehärtet ist und welche Grenzen sie bewusst hat, steht in
[docs/betrieb.md](docs/betrieb.md) (Abschnitte 6, 7 und 10) und
[docs/offene-punkte.md](docs/offene-punkte.md).
