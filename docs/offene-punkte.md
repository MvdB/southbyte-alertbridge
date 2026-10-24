# Offene Punkte

Was v0.1.0 bewusst nicht enthält oder noch geprüft werden muss. Vorschläge stehen hier,
statt sie ungefragt zu bauen.

## Noch zu prüfen

1. **Fehlende Mitgliedschaft.** Zu prüfen ist, wie Rainbow antwortet, wenn der technische
   Nutzer nicht Mitglied der Bubble ist, und wie bei einer geschlossenen Bubble ohne
   Mitgliedschaft.
   - Für den Test stand noch kein zweiter Nutzer zur Verfügung.
   - Die Bridge meldet solche Fehler derzeit als `502`; das Log enthält `rainbow_status`
     und `rainbow_code`.
2. **Test mit dem echten technischen Nutzer.** Bisher wurde unter dem Entwicklerkonto
   getestet. Mit dem eigenen Nutzer der Bridge noch einmal beobachten, ob `join` in der
   Bubble etwas Sichtbares auslöst, z. B. eine Meldung, einen Ton oder einen
   Präsenzwechsel.
3. **Proxy und TLS-Inspektion.** Den Betrieb hinter einem Unternehmens-Proxy mit
   `HTTPS_PROXY`, `NO_PROXY` und eigenem CA-Bundle (`SSL_CERT_FILE`) in der Zielumgebung
   prüfen.
4. **Nachrichtenlänge.** Stücke über 1000 Zeichen (`BRIDGE_MAX_CHARS` bis 4000) nur nach
   Absprache mit ALE einsetzen.

## Vorschläge, nicht gebaut

5. **Verbindung verloren.** Beendet Rainbow die Verbindung serverseitig, antwortet die
   Bridge mit `502` und wiederholt nicht. Ob eine einmalige Wiederholung mit neuer
   Verbindung nötig ist, zeigt erst der Betrieb.
6. **Parallele Anfragen begrenzen.** Der Server startet je Anfrage einen Thread. Die
   Bridge ist nur clusterintern erreichbar (NetworkPolicy); bei Bedarf eine Obergrenze
   ergänzen.

7. **Gepinnte Actions aktuell halten.** Die Commit-SHAs in `.github/workflows/ci.yml`
   veralten. Vorschlag: Dependabot für `github-actions`, Updates frühestens 14 Tage nach
   dem Release übernehmen.
8. **arm64.** Das Image wird nur für `linux/amd64` gebaut. Läuft der Zielcluster auf arm64,
   `platforms` im Workflow erweitern; das Basis-Image unterstützt es.

## Bewusst nicht in v0.1.0

9. **Image-Signatur** mit cosign.
10. **Übergabe der SBOM** an Dependency-Track.
