# SPDX-License-Identifier: MIT
"""Rainbow-S2S-Spike (Phase 0): beantwortet die Fragen 1–11 an der echten Plattform.

Wegwerf-Werkzeug, nur Standardbibliothek. Zugangsdaten kommen ausschließlich aus
Umgebungsvariablen, auf Wunsch aus der ``.env`` im Projektverzeichnis (bereits gesetzte
Variablen haben Vorrang). Die RAINBOW_*-Zeilen wie in ``env.example``; die SPIKE_*-Zeilen
stehen nur in dieser lokalen ``.env``, nie in der Laufzeit-Konfiguration der Bridge
(``alertbridge.env`` bzw. Kubernetes-Secret). Das Format entspricht
``docker run --env-file`` und ``kubectl create secret --from-env-file``: ``NAME=wert``,
ohne Anführungszeichen. Das Protokoll unter ``lokal/`` enthält keine Geheimnisse;
IDs erscheinen dort als stabile Aliase (``cnx#1``, ``bubble#test`` …).
Pro Lauf gibt es höchstens einen Login-Versuch (Kontosperre nach 5 Fehlversuchen).

Quellen für Endpunkte und Felder: REST-Doku auf developers.openrainbow.com (Authentication
Portal, Enduser Portal) und für S2S (UCS) die Doku des ALE-Starterkits
rainbow-s2s-starterkit-nodejs 1.0.1-alpha-002.

Aufruf aus dem Projektverzeichnis:

    python werkzeuge/rainbow_spike.py --bubbles     # Bubble-IDs ermitteln (nur Konsole)
    python werkzeuge/rainbow_spike.py --verbindungen  # S2S-Verbindungen zählen (nur Konsole)
    python werkzeuge/rainbow_spike.py --dringlichkeit  # Probe urgency (4 Nachrichten, ~20 s)
    python werkzeuge/rainbow_spike.py               # Fragen 1–7 und 9–11, mit Pausen
    python werkzeuge/rainbow_spike.py --fragen 8    # Lebensdauer, dauert gut 60 min

Umgebungsvariablen:

    RAINBOW_HOST         sandbox.openrainbow.com (Sandbox) oder openrainbow.com
    RAINBOW_APP_ID       Anwendung aus dem Rainbow-Hub
    RAINBOW_APP_SECRET
    RAINBOW_LOGIN        technischer Nutzer
    RAINBOW_PASSWORD
    SPIKE_BUBBLE_ID      geschlossene Test-Bubble, Nutzer ist Mitglied
                         (entfällt bei --bubbles und --verbindungen)
    RAINBOW_API_KEY      optional; ohne erzeugt der Spike einen Key mit 24 h Ablauf
    SPIKE_BUBBLE_FREMD   optional; geschlossene Bubble ohne Mitgliedschaft (Frage 11)

HTTPS_PROXY, NO_PROXY und SSL_CERT_FILE wirken wie gewohnt.
"""

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import platform
import re
import secrets
import ssl
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

UCS = "/api/rainbow/ucs/v1.0"
AUTH = "/api/rainbow/authentication/v1.0"
PLATZHALTER_CALLBACK = "https://callback.invalid/alertbridge"  # RFC 2606, nie erreichbar
RESOURCE = "alertbridge-spike"
ZEITLIMIT_S = 15
KEY_LAUFZEIT = dt.timedelta(hours=24)
WIEDERHOLUNGEN = 20
LAENGEN = (1500, 4000, 10000)
LEBENSDAUER_MIN = (30, 60)
# Werte laut Doku des Rainbow-Node-SDK (ImsService, Parameter urgency): 'high' urgent,
# 'middle' important, 'low' information, 'std' standard.
DRINGLICHKEITEN = ("std", "low", "middle", "high")
DRINGLICHKEIT_ABSTAND_S = 5
STANDARD_FRAGEN = "1-7,9-11"
PFLICHT = (
    "RAINBOW_HOST",
    "RAINBOW_APP_ID",
    "RAINBOW_APP_SECRET",
    "RAINBOW_LOGIN",
    "RAINBOW_PASSWORD",
)
WURZEL = Path(__file__).resolve().parent.parent
LOKAL = WURZEL / "lokal"
ENV_DATEI = WURZEL / ".env"

TITEL = {
    "1": "Frage 1 – App-Zugang, Host, Status der App",
    "2": "Frage 2 – JWT-Login, API-Key, S2S nur mit API-Key",
    "3": "Frage 3 – Platzhalter-callbackUrl",
    "4": "Frage 4 – Wiederverwendung bei gleicher resource",
    "5": "Frage 5 – Sichtbarkeit von join und Löschen",
    "6": "Frage 6 – Senden ohne join",
    "7": "Frage 7 – Ablauf pro Sendung, 2 × 20 Durchläufe",
    "8": "Frage 8 – Lebensdauer einer Verbindung",
    "9": "Frage 9 – Darstellung von text/markdown",
    "10": "Frage 10 – Lange Nachrichten",
    "11": "Frage 11 – Kein Mitglied einer geschlossenen Bubble",
    "Aufräumen": "Aufräumen",
    "Abbruch": "Abbruch",
}

PROBE_MARKDOWN = (
    "[Spike] Frage 9: Darstellungsprobe\n"
    "**fett** und `code` in einer Zeile\n"
    "Zeile mit Umbruch danach\n"
    "\n"
    "Nach einer Leerzeile: Emojis 🔥 ✅ ⚠️\n"
    "Link: [Beispielseite](https://example.org)\n"
    "- Listenpunkt eins\n"
    "- Listenpunkt zwei"
)
PROBE_KLARTEXT = (
    "[Spike] Frage 9: Darstellungsprobe\n"
    "fett und code in einer Zeile\n"
    "Zeile mit Umbruch danach\n"
    "\n"
    "Nach einer Leerzeile: Emojis 🔥 ✅ ⚠️\n"
    "Link: Beispielseite (https://example.org)\n"
    "- Listenpunkt eins\n"
    "- Listenpunkt zwei"
)

# Feldnamen, deren Werte nie ins Protokoll gelangen bzw. durch Aliase ersetzt werden.
_GEHEIM_FELD = re.compile(r"token|key|secret|passw|pwd|hash|auth|jwt|credential|challenge", re.I)
_ID_FELD = re.compile(r"^(id|peer)$|^jid|Id$|_id$|Jid$")
# Herkunfts- und Metadaten (Geodaten, Adressen, User-Agent) samt Unterstruktur weglassen,
# auch Zahlen.
_HERKUNFT_FELD = re.compile(r"geoloc|latitude|longitude|ipAddress|userAgent|metadata", re.I)
# Nur diese Textfelder erscheinen im Klartext; alle anderen als <text:Länge>.
_KLAR_FELD = re.compile(
    r"^(status|state|env|type|role|privilege|lang|scope|isActive|resource|urgency"
    r"|callbackUrl|callback_url|presence|mode|visibility|activity|platform"
    r"|code|reason|message|msg|result)$|^error|Date$|Url$"
)
_JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*")
_ADRESSE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HEX24 = re.compile(r"\b[0-9a-f]{24}\b")


class Abbruch(Exception):
    """Der Spike endet geordnet; der Grund kommt ins Protokoll."""


@dataclass
class Aufruf:
    nr: int
    frage: str
    methode: str
    pfad: str
    auth: str
    status: int | None
    dauer_ms: int
    daten: object
    fehler: str
    detail: bool

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300

    @property
    def ergebnis(self) -> str:
        return str(self.status) if self.status is not None else self.fehler


@dataclass
class Durchlauf:
    cnx: str | None
    cv: str | None
    msg: str | None
    dauer_ms: int


def finde_feld(daten: object, namen: tuple[str, ...]) -> str | None:
    """Erster Textwert eines der Felder `namen`, in die Tiefe gesucht (data → … → id)."""
    if isinstance(daten, dict):
        for name in namen:
            if isinstance(daten.get(name), str):
                return daten[name]
        for wert in daten.values():
            if (gefunden := finde_feld(wert, namen)) is not None:
                return gefunden
    return None


def anzahl(aufruf: Aufruf) -> str:
    """Anzahl der Einträge einer Listenantwort, sonst „?“."""
    daten = aufruf.daten.get("data") if isinstance(aufruf.daten, dict) else aufruf.daten
    return str(len(daten)) if isinstance(daten, list) else "?"


def fuelltext(laenge: int) -> str:
    """Prüftext mit genau `laenge` Zeichen; die letzte Zeile zeigt Kürzungen an."""
    ende = f"\nEnde {laenge}"
    zeilen = [f"[Spike] Frage 10: {laenge} Zeichen"]
    nr = 1
    while sum(len(z) + 1 for z in zeilen) + len(ende) < laenge:
        zeilen.append(f"Zeile {nr:03d}: Prüftext für die Längenmessung.")
        nr += 1
    return "\n".join(zeilen)[: laenge - len(ende)] + ende


class Protokoll:
    """Sammelt Aufrufe und Befunde; bereinigt alles erst beim Schreiben."""

    def __init__(self) -> None:
        self.aufrufe: list[Aufruf] = []
        self.befunde: dict[str, list[str]] = {}
        self._geheim: set[str] = set()
        self._aliase: dict[str, str] = {}
        self._zaehler: dict[str, int] = {}

    def geheim(self, *werte: str | None) -> None:
        self._geheim.update(w for w in werte if w and len(w) >= 8)

    def alias(self, wert: str, art: str = "id", name: str | None = None) -> str:
        # Leere oder sehr kurze Werte nie als Alias führen: replace("") träfe jede Stelle.
        if len(wert) < 4:
            return wert
        if wert not in self._aliase:
            if name is None:
                self._zaehler[art] = self._zaehler.get(art, 0) + 1
                name = str(self._zaehler[art])
            self._aliase[wert] = f"{art}#{name}"
        return self._aliase[wert]

    def maskieren(self, wert: str, label: str) -> None:
        """Ersetzt `wert` in allen Ausgaben fest durch `label`."""
        self._aliase[wert] = label

    def name(self, wert: str | None) -> str:
        return self._aliase.get(wert, "–") if wert else "–"

    def befund(self, frage: str, text: str) -> None:
        self.befunde.setdefault(frage, []).append(text)
        print(f"  [{frage}] {self.schrubben(text)}")

    def schrubben(self, text: str) -> str:
        """Ersetzt Geheimnisse, bekannte IDs, JWTs, Adressen und Rainbow-IDs im Text."""
        for wert in sorted(self._geheim, key=len, reverse=True):
            text = text.replace(wert, "<geheim>")
        for wert, alias in sorted(self._aliase.items(), key=lambda p: -len(p[0])):
            if len(wert) >= 4:
                text = text.replace(wert, alias)
        text = _JWT.sub("<jwt>", text)
        text = _ADRESSE.sub("<adresse>", text)
        return _HEX24.sub(lambda m: self.alias(m.group()), text)

    def bereinigen(self, wert: object, feld: str = "") -> object:
        """Antwortstruktur ohne Inhalte: Geheimes entfernt, IDs als Alias, Text als Länge."""
        if _HERKUNFT_FELD.search(feld):
            return "<entfernt>"
        if isinstance(wert, dict):
            return {k: self.bereinigen(v, k) for k, v in wert.items()}
        if isinstance(wert, list):
            teile = [self.bereinigen(v, feld) for v in wert[:3]]
            return teile + ([f"… (+{len(wert) - 3})"] if len(wert) > 3 else [])
        if not isinstance(wert, str):
            return wert
        if _GEHEIM_FELD.search(feld):
            return "<geheim>"
        if _ID_FELD.search(feld):
            return self.alias(wert)
        if _KLAR_FELD.search(feld):
            return wert if len(wert) <= 160 else wert[:160] + "…"
        return f"<text:{len(wert)}>"

    def text(self, kopf: list[str]) -> str:
        z = ["# Rainbow-Spike", "", *kopf, "", "## Befunde", ""]
        for frage in sorted(self.befunde, key=lambda f: int(f) if f.isdigit() else 99):
            z += [f"### {TITEL.get(frage, frage)}", ""]
            z += [f"- {b}" for b in self.befunde[frage]]
            z.append("")
        z += [
            "## Aufrufe",
            "",
            "| # | Frage | Aufruf | Auth | Ergebnis | ms |",
            "|---|---|---|---|---|---|",
        ]
        z += [
            f"| {a.nr} | {a.frage} | `{a.methode} {a.pfad}` | {a.auth} "
            f"| {a.ergebnis} | {a.dauer_ms} |"
            for a in self.aufrufe
        ]
        z += ["", "## Antworten (bereinigt)", ""]
        for a in self.aufrufe:
            if not (a.detail or not a.ok):
                continue
            z.append(f"### #{a.nr} `{a.methode} {a.pfad}` – {a.ergebnis}")
            z.append("")
            if a.daten is None:
                z += ["(kein Inhalt)", ""]
            elif isinstance(a.daten, str):
                z += ["```text", a.daten, "```", ""]
            else:
                inhalt = json.dumps(self.bereinigen(a.daten), ensure_ascii=False, indent=2)
                z += ["```json", inhalt, "```", ""]
        return self.schrubben("\n".join(z))

    def schreiben(self, kopf: list[str]) -> Path:
        """Schreibt nach lokal/spike-<datum>.md; vorhandene Protokolle bleiben erhalten."""
        LOKAL.mkdir(exist_ok=True)
        datum = dt.date.today().isoformat()
        pfad, n = LOKAL / f"spike-{datum}.md", 2
        while pfad.exists():
            pfad, n = LOKAL / f"spike-{datum}-{n}.md", n + 1
        pfad.write_text(self.text(kopf), encoding="utf-8")
        return pfad


class KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen nicht folgen: urllib nähme sonst alle Header mit, auch Authorization,
    x-rainbow-api-key und x-rainbow-app-auth, zu jedem Ziel. Die 3xx-Antwort wird zum Befund."""

    def redirect_request(self, *args, **kwargs):
        return None


class Rainbow:
    """Minimaler HTTPS-Client für die vom Spike benötigten Rainbow-Endpunkte."""

    def __init__(self, host: str, app_id: str, app_secret: str, protokoll: Protokoll) -> None:
        self.basis = f"https://{host}"
        self.app_id = app_id
        self.app_secret = app_secret
        self.protokoll = protokoll
        self.jwt: str | None = None
        self.api_key: str | None = None
        self.s2s_auth = "jwt"
        self.frage = "-"
        kontext = ssl.create_default_context()
        self._oeffner = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=kontext), KeineWeiterleitung
        )

    def app_auth(self, zusatz: str, *, gross: bool = True) -> str:
        """x-rainbow-app-auth: Basic base64("<appId>:" + sha256_hex(appSecret + zusatz)).

        Hex in Großbuchstaben wie im Beispiel der Doku (Authentication Portal, GET /login:
        „Basic bXlBcHA6OUYyMDJC…“ = myApp:9F202BCF…); das Node-SDK sendet Kleinbuchstaben.
        `gross=False` nur für den Vergleich in Frage 2.
        """
        pruefwert = hashlib.sha256((self.app_secret + zusatz).encode()).hexdigest()
        pruefwert = pruefwert.upper() if gross else pruefwert
        return "Basic " + base64.b64encode(f"{self.app_id}:{pruefwert}".encode()).decode()

    def aufruf(
        self,
        methode: str,
        pfad: str,
        body: object = None,
        *,
        auth: str | None = None,
        kopf: dict[str, str] | None = None,
        detail: bool = True,
    ) -> Aufruf:
        auth = auth or self.s2s_auth
        # Nur dokumentierte Header (REST-Doku Authentication Portal, Schemata Bearer und
        # Bearer-x-rainbow-api-key); keine Client-Kennungen aus den SDKs.
        kopfzeilen = {"Accept": "application/json", "User-Agent": "alertbridge-spike"}
        if auth == "jwt":
            kopfzeilen["Authorization"] = f"Bearer {self.jwt}"
        elif auth in ("apikey", "apikey-klein"):
            challenge = secrets.token_hex(16)
            kopfzeilen["x-rainbow-api-key"] = self.api_key or ""
            kopfzeilen["x-rainbow-challenge"] = challenge
            kopfzeilen["x-rainbow-app-auth"] = self.app_auth(challenge, gross=auth == "apikey")
        kopfzeilen |= kopf or {}
        daten = None
        if body is not None:
            daten = json.dumps(body).encode()
            kopfzeilen["Content-Type"] = "application/json"
        elif methode == "POST":
            daten = b""
        anfrage = urllib.request.Request(
            self.basis + pfad, data=daten, headers=kopfzeilen, method=methode
        )
        status, roh, fehler = None, b"", ""
        start = time.monotonic()
        try:
            with self._oeffner.open(anfrage, timeout=ZEITLIMIT_S) as antwort:
                status, roh = antwort.status, antwort.read()
        except urllib.error.HTTPError as e:
            status, roh = e.code, e.read()
        except OSError as e:
            fehler = f"{type(e).__name__}: {e}"
        dauer_ms = round((time.monotonic() - start) * 1000)
        try:
            inhalt = json.loads(roh) if roh else None
        except ValueError:
            inhalt = roh.decode("utf-8", "replace")[:300]
        eintrag = Aufruf(
            len(self.protokoll.aufrufe) + 1,
            self.frage,
            methode,
            pfad,
            auth,
            status,
            dauer_ms,
            inhalt,
            fehler,
            detail,
        )
        self.protokoll.aufrufe.append(eintrag)
        print(
            f"  #{eintrag.nr} {methode} {self.protokoll.schrubben(pfad)}: "
            f"{self.protokoll.schrubben(eintrag.ergebnis)} ({dauer_ms} ms)"
        )
        return eintrag

    def anmelden(self, login: str, passwort: str) -> Aufruf:
        basic = base64.b64encode(f"{login}:{passwort}".encode()).decode()
        a = self.aufruf(
            "GET",
            f"{AUTH}/login",
            auth="ohne",
            kopf={"Authorization": f"Basic {basic}", "x-rainbow-app-auth": self.app_auth(passwort)},
        )
        if a.ok and isinstance(a.daten, dict) and isinstance(a.daten.get("token"), str):
            self.jwt = a.daten["token"]
            self.protokoll.geheim(self.jwt)
        return a

    def jwt_restlaufzeit(self) -> float | None:
        """Sekunden bis `exp` laut JWT-Nutzlast, None falls nicht lesbar."""
        try:
            nutzlast = self.jwt.split(".")[1]
            nutzlast += "=" * (-len(nutzlast) % 4)
            return json.loads(base64.urlsafe_b64decode(nutzlast))["exp"] - time.time()
        except AttributeError, IndexError, KeyError, TypeError, ValueError:
            return None

    def jwt_auffrischen(self) -> None:
        """Erneuert das JWT, wenn es in weniger als 5 min abläuft (§3.2)."""
        rest = self.jwt_restlaufzeit()
        if rest is None or rest >= 300:
            return
        a = self.aufruf("GET", f"{AUTH}/renew", auth="jwt")
        if a.ok and isinstance(a.daten, dict) and isinstance(a.daten.get("token"), str):
            self.jwt = a.daten["token"]
            self.protokoll.geheim(self.jwt)


class Spike:
    def __init__(self, env: dict[str, str], fragen: set[int]) -> None:
        self.env = env
        self.fragen = fragen
        self.p = Protokoll()
        self.rb = Rainbow(
            env["RAINBOW_HOST"], env["RAINBOW_APP_ID"], env["RAINBOW_APP_SECRET"], self.p
        )
        self.p.geheim(
            env["RAINBOW_APP_SECRET"],
            env["RAINBOW_PASSWORD"],
            env["RAINBOW_LOGIN"],
            env.get("RAINBOW_API_KEY"),
        )
        self.p.maskieren(env["RAINBOW_APP_ID"], "[RAINBOW_APP_ID]")
        self.bubble = env.get("SPIKE_BUBBLE_ID", "")
        self.fremd = env.get("SPIKE_BUBBLE_FREMD", "")
        if self.bubble:
            self.p.alias(self.bubble, "bubble", "test")
        if self.fremd:
            self.p.alias(self.fremd, "bubble", "fremd")
        # Wie in der Bridge.
        self.callback_feld: str | None = "callback_url"
        self.letzte_verbindung: Aufruf | None = None
        self.nutzer_id: str | None = None
        self.key_id: str | None = None
        self.cnx: str | None = None  # Verbindung mit der festen resource RESOURCE

    # --- Bausteine -------------------------------------------------------------

    def _id(self, a: Aufruf, art: str) -> str | None:
        wert = finde_feld(a.daten, ("id",)) if a.ok else None
        if wert:
            self.p.alias(wert, art)
        return wert

    def verbindung(self, resource: str, *, detail: bool = True) -> str | None:
        inhalt = {"resource": resource}
        if self.callback_feld:
            inhalt[self.callback_feld] = PLATZHALTER_CALLBACK
        a = self.rb.aufruf("POST", f"{UCS}/connections", {"connection": inhalt}, detail=detail)
        self.letzte_verbindung = a
        return self._id(a, "cnx")

    def zurueck_resource(self) -> str:
        """resource aus der letzten Verbindungs-Antwort."""
        a = self.letzte_verbindung
        return finde_feld(a.daten, ("resource",)) or "–" if a and a.ok else "–"

    def verbindungen(self) -> Aufruf:
        return self.rb.aufruf("GET", f"{UCS}/connections")

    def loeschen(self, cnx: str, *, detail: bool = True) -> Aufruf:
        return self.rb.aufruf("DELETE", f"{UCS}/connections/{cnx}", detail=detail)

    def join(self, cnx: str, bubble: str, *, detail: bool = True) -> Aufruf:
        return self.rb.aufruf("POST", f"{UCS}/connections/{cnx}/rooms/{bubble}/join", detail=detail)

    def konversation(self, cnx: str, bubble: str, *, detail: bool = True) -> str | None:
        # Starterkit-Doku (ConversationCreateConversation): type, peer.
        a = self.rb.aufruf(
            "POST",
            f"{UCS}/connections/{cnx}/conversations",
            {"conversation": {"type": "room", "peer": bubble}},
            detail=detail,
        )
        return self._id(a, "cv")

    def senden(
        self,
        cnx: str,
        cv: str,
        markdown: str,
        *,
        klartext: str | None = None,
        detail: bool = True,
    ) -> tuple[Aufruf, str | None]:
        nachricht = {
            "body": klartext or markdown,
            "lang": "de",
            "contents": [{"type": "text/markdown", "data": markdown}],
        }
        a = self.rb.aufruf(
            "POST",
            f"{UCS}/connections/{cnx}/conversations/{cv}/messages",
            {"message": nachricht},
            detail=detail,
        )
        return a, self._id(a, "msg")

    def durchlauf(
        self,
        markdown: str,
        *,
        loeschen: bool,
        detail: bool,
        klartext: str | None = None,
    ) -> Durchlauf:
        """Eine Sendung „zustandslos“ wie in der Bridge: Verbindung, join, Konversation, senden."""
        start = time.monotonic()
        cnx = self.verbindung(RESOURCE, detail=detail)
        cv = msg = None
        try:
            if cnx:
                self.join(cnx, self.bubble, detail=detail)
            cv = self.konversation(cnx, self.bubble, detail=detail) if cnx else None
            if cv:
                _, msg = self.senden(cnx, cv, markdown, klartext=klartext, detail=detail)
        finally:
            if cnx and loeschen:
                self.loeschen(cnx, detail=detail)
        self.cnx = None if loeschen else cnx
        return Durchlauf(cnx, cv, msg, round((time.monotonic() - start) * 1000))

    def pause(self, text: str) -> None:
        print(f"\n>>> {text}")
        try:
            input("    Weiter mit Enter … ")
        except EOFError:
            pass

    def beobachtung(self, frage: str, kurz: str, text: str) -> None:
        print(f"\n>>> {text}")
        try:
            antwort = input("    Deine Beobachtung: ").strip()
        except EOFError:
            antwort = ""
        self.p.befund(frage, f"Beobachtung ({kurz}): {antwort or '(keine Angabe)'}")

    # --- Fragen ----------------------------------------------------------------

    def anmelden(self) -> None:
        """Frage 1 und erster Teil von Frage 2: genau ein Login-Versuch."""
        self.rb.frage = "1"
        host = self.env["RAINBOW_HOST"]
        self.login_methode_pruefen(host)
        a = self.rb.anmelden(self.env["RAINBOW_LOGIN"], self.env["RAINBOW_PASSWORD"])
        if not self.rb.jwt:
            antwort = json.dumps(self.p.bereinigen(a.daten), ensure_ascii=False)
            self.p.befund(
                "1",
                f"Login auf {host} abgelehnt ({a.ergebnis}), Antwort: `{antwort}`. Kein "
                "weiterer Versuch in diesem Lauf (Sperre nach 5 Fehlversuchen).",
            )
            raise Abbruch("Login fehlgeschlagen")
        self.nutzer_id = finde_feld(a.daten.get("loggedInUser"), ("id",))
        if self.nutzer_id:
            self.p.alias(self.nutzer_id, "nutzer", "selbst")
        app = self.p.bereinigen(a.daten.get("loggedInApplication") or {})
        kurz = {
            k: v
            for k, v in app.items()
            if not isinstance(v, (dict, list)) and not str(v).startswith("<")
        }
        self.p.befund("1", f"Login auf {host}: {a.ergebnis}, appId/appSecret akzeptiert.")
        self.p.befund(
            "1", f"loggedInApplication (Auszug): `{json.dumps(kurz, ensure_ascii=False)}`"
        )
        rest = self.rb.jwt_restlaufzeit()
        laufzeit = f"{rest / 60:.0f} min" if rest is not None else "nicht lesbar"
        self.p.befund("2", f"JWT-Login: {a.ergebnis}, Token-Restlaufzeit {laufzeit}.")

    def login_methode_pruefen(self, host: str) -> None:
        """GET /urls (ohne App-Prüfung, kein Login-Versuch): Methode und loginUrl des Nutzers.

        Laut Doku liefert `data[]` je Methode `type` (RAINBOW = Login + Passwort) und
        `loginUrl`. Passt beides nicht zum Passwort-Login auf `host`, endet der Lauf hier.
        """
        login = self.env["RAINBOW_LOGIN"]
        uid = urllib.parse.quote(login, safe="")
        self.p.geheim(uid)
        u = self.rb.aufruf("GET", f"{AUTH}/urls?uid={uid}", auth="ohne")
        antwort = json.dumps(self.p.bereinigen(u.daten), ensure_ascii=False)
        self.p.befund("1", f"Login-Methode (GET /urls): {u.ergebnis}, Antwort: `{antwort}`.")
        methoden = u.daten.get("data") if u.ok and isinstance(u.daten, dict) else None
        if not isinstance(methoden, list):
            raise Abbruch("Login-Methode nicht ermittelbar, deshalb kein Login-Versuch")
        rainbow = [m for m in methoden if isinstance(m, dict) and m.get("type") == "RAINBOW"]
        if not rainbow:
            typen = ", ".join(str(m.get("type")) for m in methoden if isinstance(m, dict))
            raise Abbruch(f"Kein Passwort-Login (RAINBOW) für dieses Konto, sondern: {typen}")
        ziel = urllib.parse.urlsplit(str(rainbow[0].get("loginUrl") or "")).netloc
        if ziel and ziel != host:
            raise Abbruch(f"loginUrl zeigt auf {ziel}, nicht auf RAINBOW_HOST={host}")

    def api_key(self) -> None:
        """Rest von Frage 2: API-Key besorgen und S2S nur damit aufrufen."""
        self.rb.frage = "2"
        if self.env.get("RAINBOW_API_KEY"):
            self.rb.api_key = self.env["RAINBOW_API_KEY"]
            self.p.befund("2", "API-Key aus RAINBOW_API_KEY verwendet, keiner erzeugt.")
        else:
            self.api_key_erzeugen()
        if self.rb.api_key:
            # GET /apikeys/current akzeptiert laut Doku nur das API-Key-Schema und liest nur:
            # Vergleich der Hex-Schreibweise ohne Login-Versuch.
            gross = self.rb.aufruf("GET", f"{AUTH}/apikeys/current", auth="apikey")
            klein = self.rb.aufruf("GET", f"{AUTH}/apikeys/current", auth="apikey-klein")
            self.p.befund(
                "2",
                f"Hex-Schreibweise in x-rainbow-app-auth (GET /apikeys/current): "
                f"Großbuchstaben {gross.ergebnis}, Kleinbuchstaben {klein.ergebnis}.",
            )
            a = self.rb.aufruf("GET", f"{UCS}/connections", auth="apikey")
            if a.ok:
                self.rb.s2s_auth = "apikey"
            self.p.befund("2", f"S2S nur mit API-Key (GET /connections): {a.ergebnis}.")
        if self.rb.s2s_auth == "jwt":
            a = self.rb.aufruf("GET", f"{UCS}/connections", auth="jwt")
            self.p.befund("2", f"S2S mit JWT (Rückfall): {a.ergebnis}.")
            if not a.ok:
                raise Abbruch("S2S weder mit API-Key noch mit JWT erreichbar")
        self.p.befund("2", f"Weitere S2S-Aufrufe in diesem Lauf mit: {self.rb.s2s_auth}.")

    def api_key_erzeugen(self) -> None:
        # POST /apikeys laut Doku: description, isActive, scope Pflicht; expirationDate als
        # date-time, ohne Angabe läuft der Key nie ab – deshalb immer mit Ablaufdatum.
        ablauf = dt.datetime.now(dt.UTC) + KEY_LAUFZEIT
        body = {
            "description": "alertbridge-spike, läuft nach 24 h ab",
            "isActive": True,
            "scope": ["all"],
            "expirationDate": ablauf.isoformat(timespec="seconds").replace("+00:00", "Z"),
        }
        a = self.rb.aufruf("POST", f"{AUTH}/apikeys", body, auth="jwt")
        if not a.ok:
            self.p.befund("2", f"API-Key-Erzeugung abgelehnt ({a.ergebnis}); S2S weiter mit JWT.")
            return
        daten = a.daten.get("data") if isinstance(a.daten, dict) else None
        daten = daten if isinstance(daten, dict) else {}
        key, self.key_id = daten.get("apiKey"), daten.get("id")  # Felder laut Doku
        if self.key_id:
            self.p.alias(self.key_id, "apikey", "spike")
        self.p.befund(
            "2",
            f"API-Key erzeugt: {a.ergebnis}, "
            f"data.apiKey {'vorhanden' if key else 'FEHLT (siehe Antwort)'}.",
        )
        if key:
            self.p.geheim(key)
            self.rb.api_key = key

    def f3(self) -> None:
        self.rb.frage = "3"
        angenommen = []
        # „Ohne Feld“ prüft der Spike, weil Frage 3 es ausdrücklich verlangt.
        for kennung, feld in (("a", "callback_url"), ("c", None)):
            inhalt = {"resource": f"{RESOURCE}-f3{kennung}"}
            if feld:
                inhalt[feld] = PLATZHALTER_CALLBACK
            a = self.rb.aufruf("POST", f"{UCS}/connections", {"connection": inhalt})
            cnx = self._id(a, "cnx")
            echo = PLATZHALTER_CALLBACK in json.dumps(a.daten)
            self.p.befund(
                "3",
                f"{f'`{feld}`' if feld else 'ohne Callback-Feld'}: {a.ergebnis}"
                f"{', Platzhalter-URL in der Antwort zurückgemeldet' if echo else ''}.",
            )
            if a.ok:
                angenommen.append(feld)
                self.p.befund(
                    "3",
                    f"gesendete resource `{inhalt['resource']}`, zurückgemeldet "
                    f"`{finde_feld(a.daten, ('resource',)) or '–'}`, {self.p.name(cnx)}.",
                )
            # Nicht löschen: Frage 4 ff. arbeiten mit derselben callback_url weiter.
        if not angenommen:
            raise Abbruch("Abbruchkriterium §4: keine Verbindung ohne erreichbare callbackUrl")
        self.callback_feld = angenommen[0]
        self.p.befund("3", f"Weiter mit: {self.callback_feld or 'ohne Callback-Feld'}.")

    def f4(self) -> None:
        self.rb.frage = "4"
        vorher = self.verbindungen()
        erste = self.verbindung(RESOURCE)
        zweite = self.verbindung(RESOURCE)
        dritte = self.verbindung(f"{RESOURCE}-andere")  # andere resource, gleiche callback_url
        nachher = self.verbindungen()
        self.p.befund(
            "4",
            f"Zweimal resource `{RESOURCE}`, dann `{RESOURCE}-andere` (gleiche callback_url): "
            f"{self.p.name(erste)}, {self.p.name(zweite)}, {self.p.name(dritte)}. "
            f"Zurückgemeldete resource zuletzt: `{self.zurueck_resource()}`. "
            f"Gelistete Verbindungen vorher/nachher: {anzahl(vorher)}/{anzahl(nachher)}.",
        )
        self.cnx = zweite

    def f5_join(self) -> None:
        self.rb.frage = "5"
        self.cnx = self.cnx or self.verbindung(RESOURCE)
        if not self.cnx:
            self.p.befund("5", "Keine Verbindung, join nicht prüfbar.")
            return
        self.pause(
            "Frage 5: Öffne die Test-Bubble im Rainbow-Client mit deinem eigenen Konto "
            "(Verlauf und Mitgliederliste sichtbar). Nach Enter führe ich `join` aus."
        )
        a = self.join(self.cnx, self.bubble)
        rolle = finde_feld(a.daten, ("role",)) or "–"
        self.p.befund("5", f"join: {a.ergebnis}, Rolle laut Antwort: {rolle}.")
        self.beobachtung(
            "5",
            "join",
            "Hast du beim join etwas bemerkt (Meldung im Verlauf, Ton, Präsenzwechsel des "
            "technischen Nutzers)? Kurz beschreiben oder 'nichts'.",
        )

    def f5_loeschen(self) -> None:
        self.rb.frage = "5"
        if not self.cnx:
            self.p.befund("5", "Keine Verbindung, Löschen nicht prüfbar.")
            return
        self.pause(
            "Frage 5, Teil 2: Nach Enter lösche ich die Verbindung. Bubble im Blick behalten."
        )
        a = self.loeschen(self.cnx)
        self.cnx = None
        self.p.befund("5", f"Verbindung löschen: {a.ergebnis}.")
        self.beobachtung(
            "5",
            "Löschen",
            "Hast du beim Löschen etwas bemerkt (Meldung, Ton, Präsenzwechsel)? "
            "Kurz beschreiben oder 'nichts'.",
        )

    def f6(self) -> None:
        # Läuft auf der gemeinsamen Verbindung vor dem ersten join und löscht sie nicht,
        # damit die folgenden Fragen mit ihr weiterarbeiten.
        self.rb.frage = "6"
        self.cnx = self.cnx or self.verbindung(RESOURCE)
        if not self.cnx:
            self.p.befund("6", "Keine Verbindung, Frage nicht beantwortbar.")
            return
        cv = self.konversation(self.cnx, self.bubble)
        if not cv:
            self.p.befund("6", "Senden ohne join: Konversation anlegen fehlgeschlagen.")
            return
        a, msg = self.senden(self.cnx, cv, "[Spike] Frage 6: gesendet ohne vorheriges join")
        self.p.befund(
            "6",
            f"Senden ohne join: API {a.ergebnis}{f', {self.p.name(msg)}' if msg else ''}. "
            "Ob sie ankommt, zeigt nur die Beobachtung; weitere Sendungen immer mit join.",
        )
        if msg:
            self.beobachtung("6", "Ankunft", "Ist '[Spike] Frage 6' in der Bubble angekommen?")

    def f7(self, loeschen: bool) -> None:
        self.rb.frage = "7"
        teil = "7b" if loeschen else "7a"
        laeufe = [
            self.durchlauf(
                f"[Spike] Frage {teil}: Nachricht {i}/{WIEDERHOLUNGEN}",
                loeschen=loeschen,
                detail=i == 1,
            )
            for i in range(1, WIEDERHOLUNGEN + 1)
        ]
        dauern = [d.dauer_ms for d in laeufe]
        self.p.befund(
            "7",
            f"{teil} ({'mit' if loeschen else 'ohne'} Löschen danach): "
            f"{sum(1 for d in laeufe if d.msg)}/{WIEDERHOLUNGEN} laut API gesendet; "
            f"Dauer je Durchlauf min/Median/max {min(dauern)}/"
            f"{statistics.median(dauern):.0f}/{max(dauern)} ms; "
            f"verschiedene cnxId: {len({d.cnx for d in laeufe if d.cnx})}, "
            f"verschiedene cvId: {len({d.cv for d in laeufe if d.cv})}.",
        )

    def f9(self) -> None:
        self.rb.frage = "9"
        d = self.durchlauf(PROBE_MARKDOWN, klartext=PROBE_KLARTEXT, loeschen=False, detail=True)
        self.p.befund("9", f"Darstellungsprobe: {'gesendet' if d.msg else 'nicht gesendet'}.")
        self.beobachtung(
            "9",
            "Darstellung",
            "Wie zeigen Web- und Desktop-Client '[Spike] Frage 9'? Fett, Code, "
            "Zeilenumbrüche, Leerzeile, Emojis, Link, Liste: was passt, was nicht?",
        )

    def f10(self) -> None:
        self.rb.frage = "10"
        for laenge in LAENGEN:
            text = fuelltext(laenge)
            d = self.durchlauf(text, loeschen=False, detail=True)
            self.p.befund(
                "10",
                f"{laenge} Zeichen ({len(text.encode())} Byte UTF-8): "
                f"{'gesendet' if d.msg else 'nicht gesendet'}.",
            )
        self.beobachtung(
            "10",
            "Länge",
            "Welche der drei langen Nachrichten (1500/4000/10000) sind angekommen, vollständig "
            "oder gekürzt? Die letzte Zeile lautet jeweils 'Ende <Länge>'.",
        )

    def f11(self) -> None:
        self.rb.frage = "11"
        if not self.fremd:
            self.p.befund("11", "Übersprungen: SPIKE_BUBBLE_FREMD nicht gesetzt.")
            return
        self.p.befund(
            "11",
            "bubble#fremd: geschlossen (kein öffentlicher Einladungslink), technischer Nutzer "
            "ist kein Mitglied. Senden als Mitglied in die geschlossene Test-Bubble deckt "
            "Frage 7 ab.",
        )
        self.cnx = self.cnx or self.verbindung(RESOURCE)
        if not self.cnx:
            self.p.befund("11", "Keine Verbindung, Frage nicht beantwortbar.")
            return
        j = self.join(self.cnx, self.fremd)
        cv = self.konversation(self.cnx, self.fremd)
        msg = None
        if cv:
            _, msg = self.senden(self.cnx, cv, "[Spike] Frage 11: darf nicht ankommen")
        self.p.befund(
            "11",
            f"join: {j.ergebnis}; Konversation: {'angelegt' if cv else 'abgelehnt'}; "
            f"Senden: {'ERFOLGREICH, bitte prüfen' if msg else 'nicht möglich'}. "
            "Fehlerkörper siehe Antworten zu Frage 11.",
        )

    def f8(self) -> None:
        """Lebensdauer im Leerlauf, unbeaufsichtigt: T+0, T+30, T+60 je ein zustandsloser
        Durchlauf (Verbindung wiederverwenden, join, Konversation, senden), ohne Rückfrage.
        Ob die drei Nachrichten angekommen sind, sieht man danach in der Bubble."""
        self.rb.frage = "8"
        start = time.monotonic()
        d = self.durchlauf("[Spike] Frage 8: Start (T+0)", loeschen=False, detail=True)
        if not d.msg:
            raise Abbruch("Frage 8: Senden bei T+0 fehlgeschlagen")
        erste = d.cnx
        self.p.befund("8", f"T+0: {self.p.name(erste)}, gesendet ({d.dauer_ms} ms).")
        for minuten in LEBENSDAUER_MIN:
            self.warten_bis(start + minuten * 60, f"T+{minuten}")
            gelistet = erste in json.dumps(self.verbindungen().daten)
            d = self.durchlauf(
                f"[Spike] Frage 8: nach {minuten} min Leerlauf (T+{minuten})",
                loeschen=False,
                detail=True,
            )
            self.p.befund(
                "8",
                f"T+{minuten}: Verbindung von T+0 {'noch' if gelistet else 'nicht mehr'} "
                f"gelistet; Durchlauf: {self.p.name(d.cnx)} "
                f"({'dieselbe' if d.cnx == erste else 'neue'} Verbindung), "
                f"{'gesendet' if d.msg else 'NICHT gesendet'} ({d.dauer_ms} ms).",
            )
        print("\nFertig. Bitte in der Bubble nachsehen, ob T+0, T+30 und T+60 angekommen sind.")

    def warten_bis(self, ziel: float, marke: str) -> None:
        """Wartet bis `ziel` (monotonic); hält dabei ein JWT gültig."""
        naechste_meldung = 0.0
        while (rest := ziel - time.monotonic()) > 0:
            if time.monotonic() >= naechste_meldung:
                print(f"    noch {rest / 60:.0f} min bis {marke}")
                naechste_meldung = time.monotonic() + 300
            time.sleep(min(60.0, rest))
            self.rb.jwt_auffrischen()

    # --- Ablauf ----------------------------------------------------------------

    def lauf(self) -> None:
        f = self.fragen
        self.anmelden()
        self.api_key()
        if 3 in f:
            self.f3()
        if 4 in f:
            self.f4()
        if 6 in f:
            self.f6()  # vor 5, weil join den Zustand der Verbindung verändert
        if 5 in f:
            self.f5_join()
        if 7 in f:
            self.f7(loeschen=False)
        if 5 in f:
            self.f5_loeschen()  # vor 7b, damit ein einzelnes Löschen beobachtbar bleibt
        if 7 in f:
            self.f7(loeschen=True)
            self.beobachtung(
                "7",
                "Ankunft",
                "Wie viele Nachrichten '[Spike] Frage 7a' und '7b' siehst du (je 20 erwartet)? "
                "Gab es bei 7b sichtbares Rauschen?",
            )
        if 9 in f:
            self.f9()
        if 10 in f:
            self.f10()
        if 11 in f:
            self.f11()
        if 8 in f:
            self.f8()

    def aufraeumen(self) -> None:
        if not self.rb.jwt:
            return
        self.rb.frage = "Aufräumen"
        if self.cnx:
            self.p.befund("Aufräumen", f"Verbindung löschen: {self.loeschen(self.cnx).ergebnis}.")
            self.cnx = None
        if self.key_id:
            self.rb.jwt_auffrischen()
            a = self.rb.aufruf("DELETE", f"{AUTH}/apikeys/{self.key_id}", auth="jwt")
            hinweis = "" if a.ok else ", der Key läuft spätestens nach 24 h ab"
            self.p.befund("Aufräumen", f"Spike-API-Key löschen: {a.ergebnis}{hinweis}.")

    def ausfuehren(self) -> int:
        beginn = dt.datetime.now()
        code = 0
        try:
            self.lauf()
        except Abbruch as e:
            self.p.befund("Abbruch", str(e))
            code = 1
        except KeyboardInterrupt:
            self.p.befund("Abbruch", "Strg+C durch den Benutzer.")
            code = 130
        except Exception as e:
            self.p.befund("Abbruch", f"Unerwarteter Fehler: {type(e).__name__}: {e}")
            raise
        finally:
            try:
                self.aufraeumen()
            finally:
                kopf = [
                    f"- Lauf: {beginn:%Y-%m-%d %H:%M} bis {dt.datetime.now():%H:%M}",
                    f"- Host: {self.env['RAINBOW_HOST']}",
                    f"- Fragen: {', '.join(map(str, sorted(self.fragen)))}",
                    f"- S2S-Authentifizierung: {self.rb.s2s_auth}",
                    f"- Python {platform.python_version()}",
                    "- Geheimnisse entfernt; IDs als Alias ([RAINBOW_APP_ID] = App-ID aus der "
                    "Konfiguration, bubble#test = Test-Bubble, cnx = Verbindung, "
                    "cv = Konversation, msg = Nachricht).",
                ]
                print(f"\nProtokoll: {self.p.schreiben(kopf)}")
        return code

    def bubbles(self) -> int:
        """Listet die Bubbles des technischen Nutzers mit ID auf (nur Konsole, kein Protokoll)."""
        try:
            self.anmelden()
        except Abbruch as e:
            print(f"Abbruch: {e}", file=sys.stderr)
            return 1
        a = self.rb.aufruf(
            "GET",
            f"/api/rainbow/enduser/v1.0/rooms?userId={self.nutzer_id}&format=small&limit=100",
            auth="jwt",
        )
        raeume = a.daten.get("data") if isinstance(a.daten, dict) else None
        if not a.ok or not isinstance(raeume, list):
            print(json.dumps(self.p.bereinigen(a.daten), ensure_ascii=False, indent=2))
            return 1
        print("\nBubbles des technischen Nutzers (ID, Name):")
        for raum in raeume:
            print(f"  {raum.get('id')}  {raum.get('name')}")
        return 0

    def dringlichkeit_pruefen(self) -> int:
        """Probe: Nimmt S2S beim Senden das Feld urgency an, und was speichert Rainbow?

        Vier Nachrichten in die Test-Bubble (std, low, middle, high) im Abstand von wenigen
        Sekunden, danach den Verlauf lesen. Löscht nichts: Die Verbindung teilt sich der
        Spike mit einer laufenden Bridge desselben Nutzers (gleiche callback_url).
        """
        beginn = dt.datetime.now()
        code = 0
        try:
            self.anmelden()
            self.rb.frage = "Dringlichkeit"
            cnx = self.verbindung(RESOURCE)
            if not cnx:
                raise Abbruch("Keine Verbindung")
            self.join(cnx, self.bubble)
            cv = self.konversation(cnx, self.bubble)
            if not cv:
                raise Abbruch("Keine Konversation zur Test-Bubble")
            gesendet: dict[str, str] = {}
            for nr, stufe in enumerate(DRINGLICHKEITEN):
                if nr:
                    time.sleep(DRINGLICHKEIT_ABSTAND_S)
                text = f"[Spike] Dringlichkeit {stufe} ({nr + 1}/{len(DRINGLICHKEITEN)})"
                nachricht = {
                    "body": text,
                    "lang": "de",
                    "contents": [{"type": "text/markdown", "data": text}],
                    "urgency": stufe,
                }
                a = self.rb.aufruf(
                    "POST",
                    f"{UCS}/connections/{cnx}/conversations/{cv}/messages",
                    {"message": nachricht},
                )
                msg = self._id(a, "msg")
                echo = finde_feld(a.daten, ("urgency",))
                self.p.befund(
                    "Dringlichkeit",
                    f"Senden mit urgency={stufe}: {a.ergebnis}, {self.p.name(msg)}, "
                    f"Antwort enthält urgency={echo or '–'}.",
                )
                if msg:
                    gesendet[msg] = stufe
            verlauf = self.rb.aufruf("GET", f"{UCS}/connections/{cnx}/conversations/{cv}/messages")
            daten = verlauf.daten
            eintraege = daten.get("data") if isinstance(daten, dict) else daten
            eintraege = eintraege if isinstance(eintraege, list) else None
            gefunden = [
                e for e in eintraege or [] if isinstance(e, dict) and e.get("id") in gesendet
            ]
            self.p.befund(
                "Dringlichkeit",
                f"Verlauf: {verlauf.ergebnis}, {len(eintraege or [])} Einträge, davon "
                f"{len(gefunden)} von {len(gesendet)} gesendeten gefunden.",
            )
            for e in gefunden:
                self.p.befund(
                    "Dringlichkeit",
                    f"{self.p.name(e['id'])}: gesendet {gesendet[e['id']]}, im Verlauf "
                    f"urgency={e.get('urgency', '–')}.",
                )
            print(
                "\nBitte im Rainbow-Client nachsehen: Wie sind die vier Nachrichten "
                "„[Spike] Dringlichkeit …“ gekennzeichnet, und gab es unterschiedliche Töne?"
            )
        except Abbruch as e:
            self.p.befund("Abbruch", str(e))
            code = 1
        finally:
            kopf = [
                f"- Lauf: {beginn:%Y-%m-%d %H:%M} bis {dt.datetime.now():%H:%M}",
                f"- Host: {self.env['RAINBOW_HOST']}",
                "- Probe: Dringlichkeit (urgency) beim Senden über S2S",
                f"- Python {platform.python_version()}",
                "- Geheimnisse entfernt; IDs als Alias (bubble#test = Test-Bubble, cnx = "
                "Verbindung, cv = Konversation, msg = Nachricht). Nichts gelöscht.",
            ]
            print(f"\nProtokoll: {self.p.schreiben(kopf)}")
        return code

    def verbindungen_auflisten(self) -> int:
        """Listet die S2S-Verbindungen des Nutzers (nur Konsole, kein Protokoll, löscht nichts).

        IDs erscheinen als Alias; fremde Callback-URLs werden nicht ausgegeben.
        """
        try:
            self.anmelden()
        except Abbruch as e:
            print(f"Abbruch: {e}", file=sys.stderr)
            return 1
        a = self.verbindungen()
        liste = a.daten.get("data") if isinstance(a.daten, dict) else None
        if not a.ok or not isinstance(liste, list):
            print(json.dumps(self.p.bereinigen(a.daten), ensure_ascii=False, indent=2))
            return 1
        eigene = [v for v in liste if v.get("callback_url") == PLATZHALTER_CALLBACK]
        print(
            f"\nS2S-Verbindungen des Nutzers: {len(liste)}, davon {len(eigene)} mit der "
            f"Platzhalter-callback_url der Bridge ({PLATZHALTER_CALLBACK})"
        )
        for nr, v in enumerate(liste, 1):
            herkunft = "Bridge" if v in eigene else "andere callback_url"
            print(
                f"  {nr}. {self.p.alias(str(v.get('id', '')), 'cnx')}  "
                f"resource {v.get('resource', '–')}  ({herkunft})"
            )
        return 0


def fragen_lesen(text: str) -> set[int]:
    """„1-7,9-11“ → {1, …, 7, 9, 10, 11}."""
    fragen: set[int] = set()
    for teil in text.split(","):
        von, _, bis = teil.strip().partition("-")
        fragen.update(range(int(von), int(bis or von) + 1))
    if not fragen or not fragen <= set(range(1, 12)):
        raise ValueError(text)
    return fragen


def env_datei_laden(pfad: Path) -> None:
    """Lädt `NAME=wert`-Zeilen wörtlich, wie Docker und kubectl sie lesen.

    Verdächtige Werte (Anführungszeichen, Leerzeichen am Ende) brechen vor jedem
    Netzaufruf ab, damit kein Fehl-Login die Kontosperre näher bringt. Nicht
    ersetzte <Platzhalter> gelten als nicht gesetzt. Werte werden nie ausgegeben.
    """
    if not pfad.is_file():
        return
    geladen, vorrang, platzhalter = 0, [], []
    for nr, zeile in enumerate(pfad.read_text(encoding="utf-8").splitlines(), 1):
        zeile = zeile.lstrip()
        if not zeile or zeile.startswith("#"):
            continue
        name, gleich, wert = zeile.partition("=")
        ort = f"{pfad.name}, Zeile {nr}"
        if not gleich or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise SystemExit(f"{ort}: erwartet NAME=wert (ohne export, kein Leerzeichen vor '=')")
        if len(wert) >= 2 and wert[0] == wert[-1] and wert[0] in "\"'":
            raise SystemExit(f"{ort}: {name} ohne Anführungszeichen angeben")
        if wert != wert.rstrip():
            raise SystemExit(f"{ort}: {name} endet mit Leerzeichen")
        if wert.startswith("<") and wert.endswith(">"):
            platzhalter.append(name)
        elif name in os.environ:
            vorrang.append(name)
        else:
            os.environ[name] = wert
            geladen += 1
    hinweis = f"; Umgebung hat Vorrang für {', '.join(vorrang)}" if vorrang else ""
    if platzhalter:
        hinweis += f"; Platzhalter übersprungen: {', '.join(platzhalter)}"
    print(f"{pfad.name}: {geladen} Variablen geladen{hinweis}.")


def main() -> int:
    sys.stdout.reconfigure(errors="backslashreplace")
    env_datei_laden(ENV_DATEI)
    parser = argparse.ArgumentParser(description="Rainbow-S2S-Spike (Phase 0)")
    parser.add_argument(
        "--fragen",
        type=fragen_lesen,
        default=fragen_lesen(STANDARD_FRAGEN),
        help=f"Fragen als Liste/Bereich, Standard {STANDARD_FRAGEN}; 8 dauert gut 60 min",
    )
    parser.add_argument(
        "--bubbles", action="store_true", help="nur die Bubbles des Nutzers mit ID auflisten"
    )
    parser.add_argument(
        "--verbindungen",
        action="store_true",
        help="nur die S2S-Verbindungen des Nutzers auflisten (löscht nichts)",
    )
    parser.add_argument(
        "--dringlichkeit",
        action="store_true",
        help="Probe: vier Nachrichten mit urgency std/low/middle/high (löscht nichts)",
    )
    args = parser.parse_args()
    nur_auflisten = args.bubbles or args.verbindungen
    pflicht = PFLICHT if nur_auflisten else (*PFLICHT, "SPIKE_BUBBLE_ID")
    if fehlend := [n for n in pflicht if not os.environ.get(n)]:
        print(f"Fehlende Umgebungsvariablen: {', '.join(fehlend)}", file=sys.stderr)
        return 2
    if not re.fullmatch(r"[0-9a-fA-F]{24,64}", app_id := os.environ["RAINBOW_APP_ID"]):
        print(
            f"RAINBOW_APP_ID ({len(app_id)} Zeichen) sieht nicht wie eine App-ID aus: erwartet "
            "die Hex-Kennung von der App-Seite im Developer Hub, nicht den App-Namen. "
            "Abbruch vor dem Login.",
            file=sys.stderr,
        )
        return 2
    spike = Spike(dict(os.environ), args.fragen)
    if args.verbindungen:
        return spike.verbindungen_auflisten()
    if args.dringlichkeit:
        return spike.dringlichkeit_pruefen()
    return spike.bubbles() if args.bubbles else spike.ausfuehren()


if __name__ == "__main__":
    sys.exit(main())
