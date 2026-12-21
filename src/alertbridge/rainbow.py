# SPDX-License-Identifier: MIT
"""Rainbow-Client: JWT-Login, Erneuern, Login-Sperre und eine gehaltene S2S-Verbindung.

Ein Sendekanal je Prozess: Alle Sendungen laufen nacheinander unter einem Lock, über einen
JWT und eine Verbindung. Verbindung, join und Konversation entstehen nur bei der ersten
Sendung in eine Bubble; danach ist jede Sendung ein Aufruf je Stück. Auch wenn mehrere
Webhooks zugleich eintreffen, gibt es so höchstens eine Anmeldung und eine Verbindung zur
selben Zeit. Die Verbindung wird nie gelöscht.

Quellen: Authentication Portal auf developers.openrainbow.com (Login, Renew, Inhalt des
JWT, Kontosperre) und die Doku des ALE-Starterkits rainbow-s2s-starterkit-nodejs für die
S2S-Endpunkte; die Liste der Bubbles kommt aus dem Enduser Portal. Welche Endpunkte und
Felder die Bridge nutzt: docs/rainbow-s2s.md.
"""

import base64
import functools
import hashlib
import http.client
import json
import logging
import re
import socket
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
ENDUSER = "/api/rainbow/enduser/v1.0"
# Die Liste beim Start fragt eine Seite ab; mehr Bubbles hat ein technischer Nutzer kaum.
MAX_BUBBLES = 100
MAX_NAME_ZEICHEN = 200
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
# Dringlichkeit je Route (Namen wie in der Rainbow-Oberfläche) → Feld ``urgency``.
# Werte laut Doku des Rainbow-Node-SDK: 'low' information, 'middle' important, 'high' urgent.
# Für Standard lässt die Bridge das Feld weg.
URGENCY = {"standard": None, "information": "low", "important": "middle", "emergency": "high"}

log = logging.getLogger("alertbridge.rainbow")

# (Methode, URL, Header, Body, Timeout in s) → (HTTP-Status, JSON oder None)
Transport = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, object]]


class Sendefehler(Exception):
    """Basis aller Fehler beim Senden. ``gesendet`` enthält die IDs der schon gesendeten
    Stücke; ``status`` und ``code`` (errorDetailsCode) stammen von Rainbow, falls vorhanden.
    ``ursache`` nennt bei Netzfehlern die Art des Fehlers, ohne Namen und Adressen."""

    def __init__(
        self,
        grund: str,
        status: int | None = None,
        code: int | None = None,
        ursache: str | None = None,
    ):
        super().__init__(grund)
        self.status = status
        self.code = code
        self.ursache = ursache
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


class _VerbindungGestoert(Exception):
    """S2S antwortet 404 oder 5xx: Verbindung oder Konversation vermutlich nicht mehr gültig."""

    def __init__(self, schritt: str, status: int, code: int | None):
        super().__init__(schritt)
        self.schritt = schritt
        self.status = status
        self.code = code


class _KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen nicht folgen, sonst gingen Auth-Header an ein anderes Ziel."""

    def redirect_request(self, *args, **kwargs):
        return None


def proxies() -> dict[str, str]:
    """Proxy-Zuordnung aus der Umgebung, wie urllib sie liest (``<schema>_proxy``).

    Die Bridge spricht nur HTTPS. Ist kein HTTPS-Proxy gesetzt, wohl aber ein HTTP-Proxy,
    gilt dieser auch für HTTPS – manche Umgebungen setzen nur ``HTTP_PROXY``. ``NO_PROXY``
    wirkt weiterhin.
    """
    zuordnung = dict(urllib.request.getproxies())
    if "https" not in zuordnung and "http" in zuordnung:
        zuordnung["https"] = zuordnung["http"]
    return zuordnung


def proxy_quelle() -> str:
    """Welcher Proxy für HTTPS gilt, fürs Log – nie die URL, sie kann Zugangsdaten enthalten."""
    zuordnung = urllib.request.getproxies()
    if "https" in zuordnung:
        return "HTTPS-Proxy"
    if "http" in zuordnung:
        return "HTTP-Proxy, auch für HTTPS"
    return "keiner"


# SSL_CERT_FILE wirkt über den Standard-Kontext.
_KONTEXT = ssl.create_default_context()


def zertifikatspruefung_abschalten() -> None:
    """Zertifikat und Name der Gegenstelle nicht mehr prüfen
    (``RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja``); gilt für alle weiteren Aufrufe des Prozesses.
    Die Verbindung bleibt verschlüsselt, aber mit wem, ist dann nicht gesichert."""
    _KONTEXT.check_hostname = False
    _KONTEXT.verify_mode = ssl.CERT_NONE


_PROXIES = proxies()
# Höchstens so viele Namensauflösungen gleichzeitig: Ein hängender Resolver bindet je Aufruf
# einen Hilfsthread bis zu seinem eigenen Timeout. Sind alle Plätze belegt, scheitert der
# Aufruf sofort, statt weitere Threads anzulegen.
MAX_AUFLOESUNGEN = 4
_AUFLOESUNGEN = threading.BoundedSemaphore(MAX_AUFLOESUNGEN)


class _Frist:
    """Gesamtfrist eines Aufrufs. Das Socket-Timeout begrenzt nur jede einzelne Pause; ein
    Gegenüber, das Byte für Byte liefert, hielte den einen Sendekanal sonst beliebig lange.
    - Namensauflösung: in einem Hilfsthread, gewartet wird höchstens die Restzeit (getaddrinfo
      lässt sich nicht abbrechen; der Thread endet mit dem Resolver).
    - Verbindungsaufbau: je Adresse höchstens die Restzeit.
    - Danach beendet ein Timer zum Fristende jede TCP-Verbindung des Aufrufs (``shutdown`` auf
      einer Kopie des Sockets): CONNECT zum Proxy, TLS-Handshake, Senden und Lesen enden dann
      sofort."""

    def __init__(self, sekunden: float):
        self.abgelaufen = False
        self._ende = time.monotonic() + max(0.0, sekunden)
        self._lock = threading.Lock()
        self._kopien: list[socket.socket] = []
        self._timer = threading.Timer(max(0.0, sekunden), self._ablaufen)
        self._timer.daemon = True
        self._timer.start()

    def rest(self) -> float:
        """Restzeit; ``TimeoutError``, wenn nichts mehr übrig ist."""
        rest = self._ende - time.monotonic()
        if rest <= 0 or self.abgelaufen:
            raise TimeoutError("Gesamtfrist überschritten")
        return rest

    def vorbei(self) -> bool:
        return self.abgelaufen or time.monotonic() >= self._ende

    def aufloesen(self, host: str, port: int) -> list:
        ergebnis: list = []
        fertig = threading.Event()
        if not _AUFLOESUNGEN.acquire(blocking=False):
            raise TimeoutError("Namensauflösung: zu viele hängende Auflösungen")

        def nachschlagen() -> None:
            try:
                ergebnis.append(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
            except BaseException as e:  # im Aufrufer erneut ausgelöst
                ergebnis.append(e)
            finally:
                fertig.set()
                _AUFLOESUNGEN.release()

        try:
            threading.Thread(target=nachschlagen, name="dns", daemon=True).start()
        except BaseException:
            _AUFLOESUNGEN.release()
            raise
        if not fertig.wait(self.rest()):
            raise TimeoutError("Namensauflösung: Gesamtfrist überschritten")
        if isinstance(ergebnis[0], BaseException):
            raise ergebnis[0]
        return ergebnis[0]

    def verbinden(self, adresse: tuple, source_address=None) -> socket.socket:
        """Wie ``socket.create_connection``, aber Auflösung und jeder Versuch in der Frist."""
        fehler: OSError | None = None
        for familie, art, proto, _, ziel in self.aufloesen(*adresse[:2]):
            sock = socket.socket(familie, art, proto)
            try:
                self.ueberwachen(sock)
                sock.settimeout(self.rest())
                if source_address:
                    sock.bind(source_address)
                sock.connect(ziel)
                return sock
            except OSError as e:
                sock.close()
                fehler = e
                if isinstance(e, TimeoutError):
                    break
        raise fehler or OSError("keine Adresse")

    def ueberwachen(self, sock: socket.socket) -> None:
        kopie = sock.dup()
        with self._lock:
            self._kopien.append(kopie)
            if self.abgelaufen:
                self._beenden(kopie)

    @staticmethod
    def _beenden(kopie: socket.socket) -> None:
        try:
            kopie.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # schon geschlossen

    def _ablaufen(self) -> None:
        with self._lock:
            self.abgelaufen = True
            for kopie in self._kopien:
                self._beenden(kopie)

    def aufraeumen(self) -> None:
        self._timer.cancel()
        with self._lock:
            for kopie in self._kopien:
                kopie.close()
            self._kopien.clear()


class _MitFrist:
    """Meldet jede TCP-Verbindung, die ``http.client`` aufbaut, bei der Frist an."""

    def __init__(self, *args, frist: _Frist, **kwargs):
        super().__init__(*args, **kwargs)

        def verbinden(adresse, timeout=None, source_address=None) -> socket.socket:
            # Statt des Timeouts von urllib gilt die Restzeit der Frist.
            return frist.verbinden(adresse, source_address)

        # http.client setzt _create_connection im Konstruktor als Attribut der Instanz und
        # ruft es mit (Adresse, Timeout, Quelladresse) auf, auch für den Proxy.
        self._create_connection = verbinden


class _HTTPSVerbindung(_MitFrist, http.client.HTTPSConnection):
    pass


class _HTTPVerbindung(_MitFrist, http.client.HTTPConnection):
    """Nur für Tests gegen einen lokalen Server; Rainbow spricht die Bridge nur per HTTPS an."""


class _HTTPSMitFrist(urllib.request.HTTPSHandler):
    def __init__(self, frist: _Frist):
        super().__init__(context=_KONTEXT)
        self._frist = frist

    def https_open(self, req):
        klasse = functools.partial(_HTTPSVerbindung, frist=self._frist)
        return self.do_open(klasse, req, context=_KONTEXT)


class _HTTPMitFrist(urllib.request.HTTPHandler):
    def __init__(self, frist: _Frist):
        super().__init__()
        self._frist = frist

    def http_open(self, req):
        return self.do_open(functools.partial(_HTTPVerbindung, frist=self._frist), req)


def netz_ursache(e: BaseException) -> str:
    """Art eines Netzfehlers fürs Log: ``dns``, ``verbindung abgelehnt``, ``proxy <status>``,
    ``zertifikat``, ``tls``, sonst der Name der Ausnahme. Nie der Fehlertext: Er kann Namen
    und Adressen enthalten. Mit Proxy betreffen ``dns`` und ``verbindung abgelehnt`` den
    Proxy, ``zertifikat`` und ``tls`` den Weg durch ihn hindurch."""
    grund = getattr(e, "reason", None)
    if not isinstance(grund, BaseException):
        grund = e
    if isinstance(grund, socket.gaierror):
        return "dns"
    if isinstance(grund, ssl.SSLCertVerificationError):
        return "zertifikat"
    if isinstance(grund, ssl.SSLError):
        return "tls"
    if isinstance(grund, ConnectionRefusedError):
        return "verbindung abgelehnt"
    # http.client meldet eine abgelehnte CONNECT-Anfrage nur als Text.
    tunnel = re.match(r"Tunnel connection failed: (\d{3})\b", str(grund))
    if tunnel:
        return f"proxy {tunnel[1]}"
    return type(grund).__name__


def urllib_transport(
    methode: str, url: str, kopf: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, object]:
    """Ein Aufruf; ``timeout`` ist seine Gesamtfrist (Verbindung, Proxy, TLS, Senden,
    Antwort samt Body). Nach Ablauf zählt kein Ergebnis mehr: ``Zeitueberschreitung``."""
    frist = _Frist(timeout)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler(_PROXIES),
        _HTTPMitFrist(frist),
        _HTTPSMitFrist(frist),
        _KeineWeiterleitung,
    )
    anfrage = urllib.request.Request(url, data=body, headers=kopf, method=methode)
    try:
        try:
            with opener.open(anfrage, timeout=timeout) as antwort:
                ergebnis = antwort.status, _json(antwort.read(MAX_ANTWORT_BYTES))
        except urllib.error.HTTPError as e:
            with e:
                ergebnis = e.code, _json(e.read(MAX_ANTWORT_BYTES))
    except (OSError, http.client.HTTPException) as e:
        zeit = frist.vorbei() or isinstance(e, TimeoutError)
        if zeit or isinstance(getattr(e, "reason", None), TimeoutError):
            raise Zeitueberschreitung("Rainbow antwortet nicht rechtzeitig") from e
        if isinstance(e, urllib.error.URLError):
            raise RainbowFehler("Rainbow nicht erreichbar", ursache=netz_ursache(e)) from e
        raise RainbowFehler("Verbindung zu Rainbow gestört", ursache=netz_ursache(e)) from e
    finally:
        frist.aufraeumen()
    if frist.vorbei():
        raise Zeitueberschreitung("Rainbow antwortet nicht rechtzeitig")
    return ergebnis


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
    """Ein Sendekanal je Prozess: JWT, eine S2S-Verbindung und je Bubble die Konversation."""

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
        # Schützt alles Folgende; Sendungen laufen dadurch strikt nacheinander.
        self._lock = threading.Lock()
        self._token: str | None = None
        self._nutzer_id: str | None = None
        self._fehlversuche = 0
        self._gesperrt_bis = 0.0
        self._cnx: str | None = None
        self._konversationen: dict[str, str] = {}

    def senden(
        self, bubble: str, stuecke: list[tuple[str, str]], dringlichkeit: str = "standard"
    ) -> list[str]:
        """Sendet die Stücke (Markdown, Klartext) in die Bubble; liefert die Nachrichten-IDs.

        Wartet auf den Sendekanal höchstens bis zum Ende der eigenen Frist. Je Sendung
        höchstens ein neuer Login (bei 401) und ein Neuaufbau der Verbindung (bei 404 oder
        5xx); danach geht es mit den noch offenen Stücken weiter. Alle Stücke tragen die
        Dringlichkeit der Route.
        """
        urgency = URGENCY[dringlichkeit]
        frist = self._uhr() + SENDEFRIST_S
        gesendet: list[str] = []
        try:
            if not self._lock.acquire(timeout=max(0.0, frist - self._uhr())):
                raise Zeitueberschreitung("Sendekanal belegt, Sendefrist überschritten")
            try:
                self._senden(bubble, stuecke, urgency, gesendet, frist)
            finally:
                self._lock.release()
        except Sendefehler as e:
            e.gesendet = gesendet
            raise
        return gesendet

    def bubbles(self) -> list[tuple[str, str]]:
        """Bubbles des technischen Nutzers als (ID, Name), höchstens ``MAX_BUBBLES``. Läuft
        wie eine Sendung über den Sendekanal und in dessen Frist; meldet sich an, falls noch
        kein JWT vorliegt."""
        frist = self._uhr() + SENDEFRIST_S
        if not self._lock.acquire(timeout=SENDEFRIST_S):
            raise Zeitueberschreitung("Sendekanal belegt, Sendefrist überschritten")
        try:
            # Die Nutzer-ID steht nur in der Login-Antwort.
            token = self._token_holen(frist)[0] if self._nutzer_id else self._anmelden(frist)
            if not self._nutzer_id:
                raise RainbowFehler("Login: Antwort ohne Nutzer-ID")
            pfad = f"{ENDUSER}/rooms?userId={_q(self._nutzer_id)}&format=small&limit={MAX_BUBBLES}"
            status, daten = self._aufruf(
                "GET", pfad, {"Authorization": f"Bearer {token}"}, None, frist
            )
        finally:
            self._lock.release()
        if status == 429:
            raise RainbowUeberlastet("Bubbles: Ratenlimit", status, _code(daten))
        liste = daten.get("data") if isinstance(daten, dict) else None
        if status != 200 or not isinstance(liste, list):
            raise RainbowFehler("Bubbles: abgelehnt", status, _code(daten))
        bubbles = []
        for raum in liste:
            kennung = raum.get("id") if isinstance(raum, dict) else None
            if isinstance(kennung, str) and kennung:
                name = raum.get("name")
                bubbles.append((kennung, name[:MAX_NAME_ZEICHEN] if isinstance(name, str) else ""))
        return bubbles

    def _senden(
        self,
        bubble: str,
        stuecke: list[tuple[str, str]],
        urgency: str | None,
        gesendet: list[str],
        frist: float,
    ) -> None:
        token, neu_angemeldet = self._token_holen(frist)
        neu_verbunden = False
        while True:
            try:
                cv = self._konversation(token, bubble, frist)
                for markdown, klartext in stuecke[len(gesendet) :]:
                    gesendet.append(self._nachricht(token, cv, markdown, klartext, urgency, frist))
                return
            except _NichtAngemeldet:
                if neu_angemeldet:
                    raise RainbowFehler("S2S lehnt den neuen JWT ab", 401) from None
                token, neu_angemeldet = self._anmelden(frist), True
            except _VerbindungGestoert as e:
                if neu_verbunden:
                    raise RainbowFehler(f"{e.schritt}: abgelehnt", e.status, e.code) from None
                log.warning(
                    "Verbindung gestört, baue sie neu auf",
                    extra={
                        "felder": {
                            "schritt": e.schritt,
                            "rainbow_status": e.status,
                            "rainbow_code": e.code,
                        }
                    },
                )
                self._cnx = None
                self._konversationen.clear()
                neu_verbunden = True

    def _konversation(self, token: str, bubble: str, frist: float) -> str:
        """Konversations-ID zur Bubble. Verbindung, join und Konversation entstehen nur beim
        ersten Mal bzw. nach einem Neuaufbau."""
        if bubble in self._konversationen:
            return self._konversationen[bubble]
        if self._cnx is None:
            verbindung = {"resource": RESSOURCE, "callback_url": CALLBACK_PLATZHALTER}
            antwort = self._s2s(
                "Verbindung", "/connections", {"connection": verbindung}, token, frist
            )
            self._cnx = _id(antwort, "Verbindung")
            log.info(
                "Verbindung aufgebaut",
                extra={"felder": {"verbindungen": self._verbindungen_zaehlen(token, frist)}},
            )
        cnx = _q(self._cnx)
        self._s2s("join", f"/connections/{cnx}/rooms/{_q(bubble)}/join", None, token, frist)
        konversation = {"conversation": {"type": "room", "peer": bubble}}
        antwort = self._s2s(
            "Konversation", f"/connections/{cnx}/conversations", konversation, token, frist
        )
        self._konversationen[bubble] = _id(antwort, "Konversation")
        return self._konversationen[bubble]

    def _nachricht(
        self,
        token: str,
        cv: str,
        markdown: str,
        klartext: str,
        urgency: str | None,
        frist: float,
    ) -> str:
        nachricht: dict[str, object] = {
            "body": klartext,
            "lang": self._k.sprache,
            "contents": [{"type": "text/markdown", "data": markdown}],
        }
        if urgency:
            nachricht["urgency"] = urgency
        pfad = f"/connections/{_q(self._cnx or '')}/conversations/{_q(cv)}/messages"
        return _id(self._s2s("Nachricht", pfad, {"message": nachricht}, token, frist), "Nachricht")

    def _verbindungen_zaehlen(self, token: str, frist: float) -> int | None:
        """Anzahl der S2S-Verbindungen des Nutzers, nur fürs Log. Sammeln sich Verbindungen
        an, fällt es dort auf; ein Fehler hier stört das Senden nicht."""
        try:
            status, daten = self._aufruf(
                "GET", UCS + "/connections", {"Authorization": f"Bearer {token}"}, None, frist
            )
        except Sendefehler:
            return None
        liste = daten.get("data") if isinstance(daten, dict) else None
        return len(liste) if status == 200 and isinstance(liste, list) else None

    def _s2s(self, schritt: str, pfad: str, inhalt: object, token: str, frist: float) -> object:
        status, daten = self._aufruf(
            "POST", UCS + pfad, {"Authorization": f"Bearer {token}"}, inhalt, frist
        )
        if status == 401:
            raise _NichtAngemeldet
        if status == 429:
            raise RainbowUeberlastet(f"{schritt}: Ratenlimit", status, _code(daten))
        if status == 404 or status >= 500:
            raise _VerbindungGestoert(schritt, status, _code(daten))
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
        """Gültiger JWT und ob er in diesem Aufruf per Login entstand (unter dem Sende-Lock)."""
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
            # Nicht erneuerbar: weiterverwenden, solange er die Sendung sicher überdauert.
            # So meldet sich die Bridge so selten wie möglich neu an.
            if rest > SENDEFRIST_S:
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
            nutzer = daten.get("loggedInUser")
            kennung = nutzer.get("id") if isinstance(nutzer, dict) else None
            self._nutzer_id = kennung if isinstance(kennung, str) and kennung else None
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

    def _laufzeit(self) -> dict:
        ablauf = jwt_nutzlast(self._token or "").get("exp")
        if not isinstance(ablauf, int | float):
            return {}
        return {"gueltig_min": int((ablauf - self._wanduhr()) // 60)}
