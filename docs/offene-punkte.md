# Offene Punkte

Was die Bridge bewusst nicht enthält oder noch geprüft werden muss. Vorschläge stehen hier,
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
5. **Neuaufbau beobachten.** Bei `404` oder `5xx` baut die Bridge die Verbindung einmal
   neu auf und sendet die offenen Stücke erneut.
   - Hat Rainbow eine Nachricht trotz `5xx` angenommen, erscheint sie doppelt.
   - Ob ein Neuaufbau im Betrieb genügt, zeigt das Log (`Verbindung gestört …`).
6. **Dringlichkeit `emergency` (Notfall).** Sie erfordert nach aktuellem Stand eine
   gesonderte Rainbow-Lizenz. Mit einer solchen Lizenz prüfen, ob die Nachricht als Notfall
   erscheint.

## Vorschläge, nicht gebaut

7. **Gepinnte Actions aktuell halten.** Die Commit-SHAs in `.github/workflows/ci.yml`
   veralten. Vorschlag: Dependabot für `github-actions`, Updates frühestens 14 Tage nach
   dem Release übernehmen.
8. **Image-Signatur** mit cosign. Die schlüssellose Signatur trägt jede Signatur in das
   öffentliche Transparenzlog von Sigstore ein, samt Repo-Name und Commit; deshalb erst
   sinnvoll, wenn das Repo öffentlich ist.

## Bewusst nicht enthalten

9. **Übergabe der SBOM** an Dependency-Track aus der CI. Die SBOM-Dateien hängen an jedem
   Release; wer sie in Dependency-Track braucht, lädt sie von dort hoch.
