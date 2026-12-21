# Rainbow-Schnittstellen der Bridge

Diese Seite führt auf, welche Endpunkte und Felder von Alcatel-Lucent Rainbow die Bridge
benutzt. Sie ersetzt nicht die Dokumentation des Herstellers.

Basis-URL: `https://<RAINBOW_HOST>`, z. B. `openrainbow.com` (Betrieb) oder
`sandbox.openrainbow.com` (Entwicklung).

## Quellen

- **Anmeldung:** REST-Dokumentation auf developers.openrainbow.com, Authentication Portal.
- **Bubbles:** REST-Dokumentation auf developers.openrainbow.com, Enduser Portal.
- **Senden (S2S):** Dokumentation des ALE-Starterkits `rainbow-s2s-starterkit-nodejs`
  (Version 1.0.1-alpha-002).
- **Dringlichkeit:** Doku des Rainbow-Node-SDK (`ImsService`, Parameter `urgency`).

## Anmeldung

| Zweck | Aufruf | Header |
|---|---|---|
| Login | `GET /api/rainbow/authentication/v1.0/login` | `Authorization: Basic base64(<login>:<passwort>)`<br>`x-rainbow-app-auth: Basic base64(<appId>:SHA256(<appSecret><passwort>))` |
| JWT erneuern | `GET /api/rainbow/authentication/v1.0/renew` | `Authorization: Bearer <JWT>` |

Aus der Antwort nutzt die Bridge `token` und, für die Liste der Bubbles, `loggedInUser.id`.

Vor jeder Sendung liest sie aus dem JWT-Payload `exp`, `countRenewed` und `maxTokenRenew`:

| Restlaufzeit des JWT | Vorgehen |
|---|---|
| mindestens 5 Minuten | JWT weiterverwenden |
| unter 5 Minuten und `countRenewed < maxTokenRenew` | erneuern |
| nicht erneuerbar oder Erneuern scheitert | weiterverwenden, solange mehr als 15 s übrig sind (die Sendefrist) |
| abgelaufen oder höchstens 15 s übrig | neu anmelden |

So meldet sich die Bridge so selten wie möglich neu an. Alle Sendungen eines Prozesses
nutzen denselben JWT.

**Schutz vor der Kontosperre:** Rainbow sperrt ein Konto nach mehreren abgewiesenen
Anmeldungen. Die Antwort ist dann `401` mit `errorDetailsCode` `401501`. Die Bridge
verhält sich so:

- Sie meldet sich je Sendung höchstens einmal an.
- Nach 3 abgewiesenen Anmeldungen in Folge (`401`) unternimmt sie 15 Minuten lang keinen
  Login.
- Bei `401501` unternimmt sie 60 Minuten lang keinen Login, die Standarddauer der Sperre.
  Während der Sperre scheitern auch richtige Zugangsdaten, und ein Versuch mit falschen
  Zugangsdaten startet sie neu.
- Solange eine Sperre läuft, antwortet sie dem Absender mit `503`.
- Netz- und Serverfehler beim Login zählen nicht als abgewiesene Anmeldung.

## Bubbles beim Start

Nach dem Start meldet sich die Bridge an und fragt einmal die Bubbles des technischen
Nutzers ab:

| Zweck | Aufruf | genutzt aus der Antwort |
|---|---|---|
| Bubbles des Nutzers | `GET /api/rainbow/enduser/v1.0/rooms?userId=<loggedInUser.id>&format=small&limit=100` | je Eintrag in `data`: `id`, `name` |

- Der Aufruf geht mit `Authorization: Bearer <JWT>` über denselben Sendekanal wie eine
  Sendung, mit derselben Frist von 15 s.
- Die Bridge fragt eine Seite mit höchstens 100 Bubbles ab und blättert nicht.
- Scheitert Login oder Abruf, loggt sie eine Warnung und läuft weiter. Ein abgewiesener
  Login zählt wie jeder andere für den Schutz vor der Kontosperre.
- Der Aufruf ist derselbe wie in `werkzeuge/rainbow_spike.py --bubbles`.

## Senden (S2S)

Alle Aufrufe gehen mit `Authorization: Bearer <JWT>` und JSON-Body (`Content-Type:
application/json`) an `/api/rainbow/ucs/v1.0`.

| Schritt | wann | Aufruf | Body | genutzt aus der Antwort |
|---|---|---|---|---|
| Verbindung anlegen bzw. wiederverwenden | einmal | `POST /connections` | `{"connection": {"resource": "alertbridge", "callback_url": "https://callback.invalid/alertbridge"}}` | `data.id` |
| Verbindungen zählen (nur fürs Log) | einmal | `GET /connections` | – | Anzahl in `data` |
| Bubble betreten | einmal je Bubble | `POST /connections/{cnxId}/rooms/{bubbleId}/join` | – | – |
| Konversation zur Bubble | einmal je Bubble | `POST /connections/{cnxId}/conversations` | `{"conversation": {"type": "room", "peer": "<bubbleId>"}}` | `data.id` |
| Nachricht | je Stück | `POST /connections/{cnxId}/conversations/{cvId}/messages` | `{"message": {"body": "<Klartext>", "lang": "<BRIDGE_LANG>", "contents": [{"type": "text/markdown", "data": "<Markdown>"}], "urgency": "<Wert>"}}`, `urgency` nur bei anderer Dringlichkeit als Standard | `data.id` |

„Einmal“ heißt: bei der ersten Sendung des Prozesses und nach einem Neuaufbau. Der Login
liegt meist schon vor, weil die Bridge sich beim Start für die Liste der Bubbles anmeldet.

- **Ein Sendekanal je Prozess.** Alle Sendungen laufen nacheinander über einen JWT und
  eine gehaltene Verbindung, auch wenn mehrere Webhooks gleichzeitig eintreffen. Ein
  Webhook wartet höchstens bis zum Ende seiner 15-s-Frist auf den Kanal.
- **Wiederverwendung:** Laut Starterkit-Doku verwendet Rainbow eine bestehende Verbindung
  des Nutzers mit gleicher `resource` oder `callback_url` wieder. Auch nach einem Neustart
  landet die Bridge deshalb auf derselben Verbindung. Sie löscht Verbindungen nie und
  benutzt `DELETE` nicht.
- **Neuaufbau:** Antwortet Rainbow bei `join`, Konversation oder Nachricht mit `404` oder
  `5xx`, verwirft die Bridge Verbindung und Konversationen und baut sie genau einmal neu
  auf; danach sendet sie die noch offenen Stücke.
- **Dringlichkeit:** Die Werte für `urgency` stammen aus der Doku des Rainbow-Node-SDK
  (Parameter `urgency`: `low` information, `middle` important, `high` urgent). Die Bridge
  setzt `information` → `low`, `important` → `middle`, `emergency` → `high` und lässt das
  Feld bei `standard` weg.
- **`callback_url`** ist ein Platzhalter unter `.invalid` (RFC 2606) und damit nie
  erreichbar. Die Bridge empfängt keine Ereignisse aus Rainbow.
- **Lange Alerts** teilt die Bridge an Zeilengrenzen in Stücke von höchstens
  `BRIDGE_MAX_CHARS` Zeichen (Standard 1000, einstellbar bis 4000).
  - Ab dem zweiten Stück steht `(2/3)` usw. vor dem Text.
  - Mehr als 5 Stücke werden gekürzt; das letzte Stück endet dann mit dem Hinweis „gekürzt“.

## Antwort an den Absender

| Rainbow | Bridge |
|---|---|
| alle Stücke gesendet | `200`, Body `ok` |
| `401` bei S2S | einmal neu anmelden und mit den offenen Stücken fortsetzen |
| `404` oder `5xx` bei S2S | Verbindung einmal neu aufbauen und fortsetzen; scheitert es wieder, `502` |
| `429` (Ratenlimit) | `503`, keine Wiederholung |
| andere Fehler, Antwort ohne ID, nicht erreichbar | `502` |
| Sendung dauert insgesamt länger als 15 s, Wartezeit auf den Sendekanal eingerechnet | `504` |

Bereits gesendete Stücke bleiben in der Bubble; das Log nennt, wie viele es waren.

Die Bridge folgt keinen Weiterleitungen, damit die Auth-Header nicht an ein anderes Ziel
gehen. `HTTPS_PROXY`, `NO_PROXY` und `SSL_CERT_FILE` wirken wie in Python üblich; ist nur
`HTTP_PROXY` gesetzt, gilt er auch für HTTPS.
