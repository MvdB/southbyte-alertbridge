# SPDX-License-Identifier: Apache-2.0
"""Rainbow-Client: JWT-Login, Erneuern, Login-Sperre und der zustandslose Sendeablauf.

Je Sendung: Verbindung anlegen bzw. wiederverwenden, Bubble betreten (join), Konversation
zur Bubble öffnen, je Stück eine Nachricht senden. Die Verbindung wird nie gelöscht; im
Speicher liegt nur der JWT.

Quellen: Authentication Portal auf developers.openrainbow.com (Login, Renew, Inhalt des
JWT, Kontosperre) und die Doku des ALE-Starterkits rainbow-s2s-starterkit-nodejs für die
S2S-Endpunkte. Welche Endpunkte und Felder die Bridge nutzt: docs/rainbow-s2s.md.
"""

import base64
import hashlib
import http.client
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from alertbridge import __version__
from alertbridge.config import Konfig

UCS = "/api/rainbow/ucs/v1.0"
AUTH = "/api/rainbow/authentication/v1.0"
RESSOURCE = "alertbridge"
# RFC 2606: .invalid ist nie auflösbar. Die Bridge empfängt keine Ereignisse.
CALLBACK_PLATZHALTER = "https://callback.invalid/alertbridge"
SENDEFRIST_S = 15.0
ERNEUERN_AB_S = 300
FEHLVERSUCHE_BIS_SPERRE = 3
SPERRE_S = 15 * 60
# Kontosperre laut Doku (Login): errorDetailsCode 401501, Standarddauer 60 min. Während der
# Sperre scheitern auch richtige Zugangsdaten, und ein falscher Versuch startet sie neu –
# deshalb ruht der Login so lange.
KONTO_GESPERRT = 401501
KONTO_SPERRE_S = 60 * 60
MAX_ANTWORT_BYTES = 1 << 20

log = logging.getLogger("alertbridge.rainbow")

# (Methode, URL, Header, Body, Timeout in s) → (HTTP-Status, JSON oder None)
Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, object]]


class Sendefehler(Exception):
    """Basis aller Fehler beim Senden. ``gesendet`` enthält die IDs der schon gesendeten
    Stücke; ``status`` und ``code`` (errorDetailsCode) stammen von Rainbow, falls vorhanden."""

    def __init__(self, grund: str, status: int | None = None, code: int | None = None):
        super().__init__(grund)
        self.status = status
        self.code = code
        self.gesendet: list[str] = []


class RainbowFehler(Sendefehler):
    """Rainbow lehnt ab, antwortet unerwartet oder ist nicht erreichbar (→ 502)."""


class RainbowUeberlastet(RainbowFehler):
    """Ratenlimit (429); keine Wiederholung (→ 503)."""


class LoginGesperrt(Sendefehler):
    """Die Login-Sperre im Dienst ist aktiv (→ 503)."""


class Zeitueberschreitung(Sendefehler):
    """Die Sendefrist ist abgelaufen (→ 504)."""


class _NichtAngemeldet(Exception):
    """S2S antwortet 401: JWT ungültig."""


class _KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen nicht folgen, sonst gingen Auth-Header an ein anderes Ziel."""

    def redirect_request(self, *args, **kwargs):
        return None


# HTTPS_PROXY/NO_PROXY wirken über den Standard-ProxyHandler, SSL_CERT_FILE über den
# Standard-Kontext.
_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    _KeineWeiterleitung,
)


def urllib_transport(
    methode: str, url: str, kopf: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, object]:
    anfrage = urllib.request.Request(url, data=body, headers=kopf, method=methode)
    try:
        with _OPENER.open(anfrage, timeout=timeout) as antwort:
            return antwort.status, _json(antwort.read(MAX_ANTWORT_BYTES))
    except urllib.error.HTTPError as e:
        with e:
            return e.code, _json(e.read(MAX_ANTWORT_BYTES))
    except TimeoutError as e:
        raise Zeitueberschreitung("Rainbow antwortet nicht rechtzeitig") from e
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise Zeitueberschreitung("Rainbow antwortet nicht rechtzeitig") from e
        raise RainbowFehler("Rainbow nicht erreichbar") from e
    except (OSError, http.client.HTTPException) as e:
        raise RainbowFehler("Verbindung zu Rainbow gestört") from e


def _json(roh: bytes) -> object:
    try:
        return json.loads(roh) if roh else None
    except ValueError:
        return None


def app_auth(app_id: str, app_secret: str, zusatz: str) -> str:
    """``x-rainbow-app-auth``: Basic base64(appId:SHA-256(appSecret + zusatz)), Hex in
    Großbuchstaben wie im Beispiel der Doku. Beim Login ist ``zusatz`` das Passwort."""
    pruefsumme = hashlib.sha256((app_secret + zusatz).encode()).hexdigest().upper()
    return "Basic " + base64.b64encode(f"{app_id}:{pruefsumme}".encode()).decode()


def jwt_nutzlast(token: str) -> dict:
    """Payload des JWT ohne Signaturprüfung (die prüft Rainbow); bei Fehlern leer."""
    try:
        teil = token.split(".")[1]
        nutzlast = json.loads(base64.urlsafe_b64decode(teil + "=" * (-len(teil) % 4)))
    except IndexError, ValueError:
        return {}
    return nutzlast if isinstance(nutzlast, dict) else {}


def _erneuerbar(nutzlast: dict) -> bool:
    # Laut Doku stehen Zähler und Höchstzahl der Erneuerungen im JWT-Payload.
    gezaehlt, hoechstens = nutzlast.get("countRenewed"), nutzlast.get("maxTokenRenew")
    return isinstance(gezaehlt, int) and isinstance(hoechstens, int) and gezaehlt < hoechstens


def _code(daten: object) -> int | None:
    code = daten.get("errorDetailsCode") if isinstance(daten, dict) else None
    return code if isinstance(code, int) else None


def _id(daten: object, art: str) -> str:
    inhalt = daten.get("data") if isinstance(daten, dict) else None
    wert = inhalt.get("id") if isinstance(inhalt, dict) else None
    if not isinstance(wert, str) or not wert:
        raise RainbowFehler(f"{art}: Antwort ohne ID")
    return wert


def _q(wert: str) -> str:
    return urllib.parse.quote(wert, safe="")


class Rainbow:
    def __init__(
        self,
        konfig: Konfig,
        transport: Transport = urllib_transport,
        uhr: Callable[[], float] = time.monotonic,
        wanduhr: Callable[[], float] = time.time,
    ):
        self._k = konfig
        self._basis = f"https://{konfig.rainbow_host}"
        self._transport = transport
        self._uhr = uhr
        self._wanduhr = wanduhr
        self._lock = threading.Lock()
        self._token: str | None = None
        self._fehlversuche = 0
        self._gesperrt_bis = 0.0

    def senden(self, bubble: str, stuecke: list[tuple[str, str]]) -> list[str]:
        """Sendet die Stücke (Markdown, Klartext) in die Bubble; liefert die Nachrichten-IDs.

        Höchstens ein Login je Sendung: Meldet S2S 401, wird einmal neu angemeldet und mit
        den noch offenen Stücken fortgesetzt.
        """
        frist = self._uhr() + SENDEFRIST_S
        gesendet: list[str] = []
        try:
            token, frisch = self._token_holen(frist)
            try:
                self._ablauf(token, bubble, stuecke, gesendet, frist)
            except _NichtAngemeldet:
                if frisch:
                    raise RainbowFehler("S2S lehnt den neuen JWT ab", 401) from None
                self._verwerfen(token)
                token, _ = self._token_holen(frist)
                try:
                    self._ablauf(token, bubble, stuecke, gesendet, frist)
                except _NichtAngemeldet:
                    raise RainbowFehler("S2S lehnt den neuen JWT ab", 401) from None
        except Sendefehler as e:
            e.gesendet = gesendet
            raise
        return gesendet

    def _ablauf(
        self,
        token: str,
        bubble: str,
        stuecke: list[tuple[str, str]],
        gesendet: list[str],
        frist: float,
    ) -> None:
        # Feldname callback_url so, wie die API ihn erwartet.
        verbindung = {"resource": RESSOURCE, "callback_url": CALLBACK_PLATZHALTER}
        antwort = self._s2s("Verbindung", "/connections", {"connection": verbindung}, token, frist)
        cnx = _q(_id(antwort, "Verbindung"))
        self._s2s("join", f"/connections/{cnx}/rooms/{_q(bubble)}/join", None, token, frist)
        konversation = {"conversation": {"type": "room", "peer": bubble}}
        antwort = self._s2s(
            "Konversation", f"/connections/{cnx}/conversations", konversation, token, frist
        )
        cv = _q(_id(antwort, "Konversation"))
        for markdown, klartext in stuecke[len(gesendet) :]:
            nachricht = {
                "body": klartext,
                "lang": self._k.sprache,
                "contents": [{"type": "text/markdown", "data": markdown}],
            }
            pfad = f"/connections/{cnx}/conversations/{cv}/messages"
            antwort = self._s2s("Nachricht", pfad, {"message": nachricht}, token, frist)
            gesendet.append(_id(antwort, "Nachricht"))

    def _s2s(self, schritt: str, pfad: str, inhalt: object, token: str, frist: float) -> object:
        status, daten = self._aufruf(
            "POST", UCS + pfad, {"Authorization": f"Bearer {token}"}, inhalt, frist
        )
        if status == 401:
            raise _NichtAngemeldet
        if status == 429:
            raise RainbowUeberlastet(f"{schritt}: Ratenlimit", status, _code(daten))
        if not 200 <= status < 300:
            raise RainbowFehler(f"{schritt}: abgelehnt", status, _code(daten))
        return daten

    def _aufruf(
        self, methode: str, pfad: str, kopf: dict[str, str], inhalt: object, frist: float
    ) -> tuple[int, object]:
        rest = frist - self._uhr()
        if rest <= 0:
            raise Zeitueberschreitung("Sendefrist überschritten")
        kopf = {
            "Accept": "application/json",
            "User-Agent": f"southbyte-alertbridge/{__version__}",
            **kopf,
        }
        body = None
        if inhalt is not None:
            body = json.dumps(inhalt, ensure_ascii=False).encode()
            kopf["Content-Type"] = "application/json"
        return self._transport(methode, self._basis + pfad, kopf, body, rest)

    def _token_holen(self, frist: float) -> tuple[str, bool]:
        """Gültiger JWT und ob er in diesem Aufruf per Login entstand."""
        with self._lock:
            if self._token:
                nutzlast = jwt_nutzlast(self._token)
                ablauf = nutzlast.get("exp")
                if not isinstance(ablauf, int | float):
                    # Ablauf unbekannt: verwenden, bis S2S 401 meldet.
                    return self._token, False
                rest = ablauf - self._wanduhr()
                if rest > ERNEUERN_AB_S:
                    return self._token, False
                if rest > 0 and _erneuerbar(nutzlast) and self._erneuern(frist):
                    return self._token, False
            return self._anmelden(frist), True

    def _erneuern(self, frist: float) -> bool:
        status, daten = self._aufruf(
            "GET", AUTH + "/renew", {"Authorization": f"Bearer {self._token}"}, None, frist
        )
        token = daten.get("token") if isinstance(daten, dict) else None
        if status == 200 and isinstance(token, str) and token:
            self._token = token
            log.info("JWT erneuert", extra={"felder": self._laufzeit()})
            return True
        log.warning(
            "JWT erneuern fehlgeschlagen, melde neu an",
            extra={"felder": {"rainbow_status": status, "rainbow_code": _code(daten)}},
        )
        return False

    def _anmelden(self, frist: float) -> str:
        jetzt = self._uhr()
        if self._gesperrt_bis > jetzt:
            raise LoginGesperrt(f"Login-Sperre aktiv, noch {int(self._gesperrt_bis - jetzt)} s")
        self._token = None
        k = self._k
        kopf = {
            "Authorization": "Basic "
            + base64.b64encode(f"{k.login}:{k.passwort}".encode()).decode(),
            "x-rainbow-app-auth": app_auth(k.app_id, k.app_secret, k.passwort),
        }
        status, daten = self._aufruf("GET", AUTH + "/login", kopf, None, frist)
        token = daten.get("token") if isinstance(daten, dict) else None
        if status == 200 and isinstance(token, str) and token:
            self._token = token
            self._fehlversuche = 0
            log.info("angemeldet", extra={"felder": self._laufzeit()})
            return token
        code = _code(daten)
        if status == 429:
            raise RainbowUeberlastet("Login: Ratenlimit", status, code)
        if status == 401:
            # Nur abgewiesene Anmeldungen zählen; Netz- und Serverfehler nicht.
            self._fehlversuche += 1
            if code == KONTO_GESPERRT:
                self._gesperrt_bis = jetzt + KONTO_SPERRE_S
            elif self._fehlversuche >= FEHLVERSUCHE_BIS_SPERRE:
                self._gesperrt_bis = jetzt + SPERRE_S
            log.error(
                "Login abgelehnt",
                extra={
                    "felder": {
                        "rainbow_status": status,
                        "rainbow_code": code,
                        "fehlversuche": self._fehlversuche,
                        "sperre_s": max(0, int(self._gesperrt_bis - jetzt)),
                    }
                },
            )
        raise RainbowFehler("Login abgelehnt", status, code)

    def _verwerfen(self, token: str) -> None:
        with self._lock:
            if self._token == token:
                self._token = None

    def _laufzeit(self) -> dict:
        ablauf = jwt_nutzlast(self._token or "").get("exp")
        if not isinstance(ablauf, int | float):
            return {}
        return {"gueltig_min": int((ablauf - self._wanduhr()) // 60)}
