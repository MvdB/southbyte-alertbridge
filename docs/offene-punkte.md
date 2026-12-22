# Offene Punkte

Was die Bridge bewusst nicht enthält oder noch geprüft werden muss. Vorschläge stehen hier,
statt sie ungefragt zu bauen.

## Noch zu prüfen

1. **Fehlende Mitgliedschaft.** Zu prüfen ist, wie Rainbow antwortet, wenn der technische
   Nutzer nicht Mitglied der Bubble ist, und wie bei einer geschlossenen Bubble ohne
   Mitgliedschaft. Die Bridge meldet solche Fehler derzeit als `502`; das Log enthält
   `rainbow_status` und `rainbow_code`.
2. **Sichtbarkeit von `join`.** Mit einem eigenen technischen Nutzer der Bridge beobachten, ob
   `join` in der Bubble etwas Sichtbares auslöst, z. B. eine Meldung, einen Ton oder einen
   Präsenzwechsel.
3. **Proxy und TLS-Inspektion.** Erprobt mit 0.8.0 in Kubernetes hinter einem Proxy mit
   TLS-Inspektion: Login, Liste der Bubbles und Senden laufen, allerdings mit
   `RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja`. Noch zu prüfen: der sichere Weg mit eigenem
   CA-Bundle (`SSL_CERT_FILE`).
4. **Nachrichtenlänge.** Ob Stücke über 1000 Zeichen (`BRIDGE_MAX_CHARS` bis 4000) im
   Betrieb sinnvoll sind, ist noch offen; bis dahin den Standard verwenden.
5. **Neuaufbau beobachten.** Bei `404` oder `5xx` baut die Bridge die Verbindung einmal
   neu auf und sendet die offenen Stücke erneut.
   - Hat Rainbow eine Nachricht trotz `5xx` angenommen, erscheint sie doppelt.
   - Ob ein Neuaufbau im Betrieb genügt, zeigt das Log (`Verbindung gestört …`).
6. **Dringlichkeit `emergency` (Notfall).** Prüfen, ob die Nachricht im Client als Notfall
   erscheint und welche Voraussetzungen Rainbow dafür stellt.
7. **Markdown im Rainbow-Client.** Prüfen, ob der Client rohes HTML (`<a href=…>`) oder
   Bilder (`![x](https://…)`, Abruf externer Adressen beim Anzeigen) darstellt. Die Bridge
   entschärft nur Linkziele mit anderem Schema als `http`, `https`, `mailto` (`docs/betrieb.md`,
   Abschnitt 10); HTML und Bilder lässt sie unverändert.
8. **Betrieb hinter einem Ingress.** Die Variante „Kubernetes extern“ (`docs/betrieb.md`,
   Abschnitt 4) ist aus der Doku von Kubernetes, ingress-nginx und Traefik abgeleitet und
   nicht erprobt. Zu prüfen: HTTPS vom Controller zum Pod, NetworkPolicy für den Controller
   und dass sein Zugriffslog den Pfad nicht enthält.
9. **Betrieb im Service-Mesh.** Die Variante „Kubernetes intern“ (`docs/betrieb.md`,
   Abschnitt 3) ist der Standard der Manifeste. Erprobt mit 0.8.0 in Kubernetes: Der Pod
   wird bereit, die Probes laufen per HTTP, ein Absender aus einem anderen Namespace
   erreicht die Bridge durch die NetworkPolicy, und die Nachricht kommt in der Bubble an.
   Noch zu prüfen: ob ein Mesh den Weg dabei mit mTLS „strict“ verschlüsselt, und das
   Zusammenspiel von Sidecar und NetworkPolicy beim ausgehenden Verkehr.

## Vorschläge, nicht gebaut

10. **Zugangsdaten aus Dateien** (z. B. `RAINBOW_PASSWORD_FILE`) statt aus der Umgebung.
   Unter Docker landen Werte aus `--env-file` in der Container-Konfiguration und sind für
   jeden mit Zugriff auf den Docker-Socket per `docker inspect` lesbar; in Kubernetes ist
   der Gewinn gegenüber `secretKeyRef` aus einem Secret klein. Noch zu besprechen.
11. **Vorgeschalteter, gepflegter Server oder Proxy** (z. B. Envoy als Sidecar) statt des
   eigenen Eingangs auf Basis von `http.server`. Für den vorgesehenen Einsatz – nur
   clusterintern, hinter der NetworkPolicy, wenig Verkehr – genügen die Schutzmaßnahmen
   der Bridge (`docs/betrieb.md`, Abschnitt 10). Muss die Bridge breiter erreichbar sein,
   gehört ein solcher Proxy davor.

## Bewusst nicht enthalten

12. **Auswertung der SBOM**, etwa in Dependency-Track. Die Bridge liefert die SBOM-Dateien
    an jedem Release; die Auswertung liegt beim Betreiber.
