# SPDX-License-Identifier: MIT
"""HTTP-Eingang: ``POST /hooks/<token>`` und ``GET /healthz``, sonst nichts.

``http.server`` ist laut Python-Doku nicht für den Produktivbetrieb gedacht. Ausgleich:
TLS, Obergrenze für offene Verbindungen, Gesamtfrist für Handshake, Kopf und Body,
Größenlimits für Kopf und Body, eindeutige Längenangaben (sonst ``400`` vor dem Lesen des
Bodys), genau eine Anfrage je Verbindung, nur bekannte Pfade und Methoden, nur JSON, keine
Datei-Ausgabe und Antworten, die nie Teile der Anfrage enthalten.
"""

import hmac
import http.client
import io
import json
import logging
import re
import ssl
import sys
import threading
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol

from alertbridge import formatting
from alertbridge.config import Konfig, Route
from alertbridge.rainbow import LoginGesperrt, RainbowUeberlastet, Sendefehler, Zeitueberschreitung
from alertbridge.tls import Tls, handshake

MAX_BODY = 64 * 1024
# Anfragezeile und Kopf zusammen, einschließlich der Zeilenumbrüche. http.server ließe je
# Zeile 64 KiB und 100 Kopfzeilen zu, also gut 6 MiB je Verbindung vor der Tokenprüfung.
MAX_KOPF_BYTES = 8 * 1024
MAX_KOPFZEILEN = 32
# Ungelesene Bodies werden vor der Antwort verworfen (siehe unten): mit gültigem Token bis zu
# dieser Größe, ohne nur bis MAX_BODY.
MAX_VERWERFEN = 1024 * 1024
# Längste Pause beim Lesen und Schreiben.
SOCKET_TIMEOUT_S = 10
# TLS-Handshake, Kopf und Body einer Anfrage müssen zusammen in dieser Zeit ankommen. Das
# Socket-Timeout begrenzt nur Pausen; wer Byte für Byte schickt, hielte die Verbindung sonst
# beliebig lange.
LESEFRIST_S = 15
# Höchstens so viele offene Verbindungen, jede mit eigenem Thread. Die Grenze greift vor dem
# Lesen der Anfrage, also auch ohne Token; darüber schließt die Bridge die Verbindung sofort.
MAX_VERBINDUNGEN = 64
# Abgewiesene Verbindungen (Grenze erreicht, TLS gescheitert) erscheinen je Grund höchstens
# einmal in diesem Abstand im Log, mit Anzahl.
MELDEABSTAND_S = 60
# Höchstens so viele Webhooks gleichzeitig. Gesendet wird ohnehin nacheinander über einen
# Kanal; weitere Anfragen warteten meist nur bis zur Sendefrist und banden so lange je einen
# Thread. Darüber antwortet die Bridge sofort mit 503.
MAX_GLEICHZEITIG = 32
HOOK_PRAEFIX = "/hooks/"
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
# Nur ASCII-Ziffern: str.isdigit() ließe auch „²“ oder „١“ durch, an denen int() scheitert.
_LAENGE = re.compile(r"[0-9]+")

log = logging.getLogger("alertbridge.server")


class Sender(Protocol):
    def senden(
        self, bubble: str, stuecke: list[tuple[str, str]], dringlichkeit: str = "standard"
    ) -> list[str]: ...


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self, adresse: tuple[str, int], konfig: Konfig, sender: Sender, tls: Tls | None = None
    ):
        self.konfig = konfig
        self.sender = sender
        self.tls = tls
        self._aktiv = 0
        self._aktiv_cv = threading.Condition()
        self._verbindungen = threading.BoundedSemaphore(MAX_VERBINDUNGEN)
        self._abgewiesen: dict[str, int] = {}
        self._abgewiesen_gemeldet: dict[str, float] = {}
        self._abgewiesen_lock = threading.Lock()
        super().__init__(adresse, Handler)

    def get_request(self):
        """Mit TLS wird jede Verbindung sofort eingepackt; den Handshake führt erst ihr eigener
        Thread aus, damit ein langsamer Client das Annehmen nicht aufhält."""
        sock, adresse = super().get_request()
        if self.tls is not None:
            try:
                sock = self.tls.einpacken(sock)
            except OSError:
                sock.close()
                raise
        return sock, adresse

    def process_request(self, request, client_address) -> None:
        """Startet den Thread für die Verbindung, solange ein Platz frei ist; sonst wird sie
        sofort geschlossen, ohne die Anfrage zu lesen."""
        if not self._verbindungen.acquire(blocking=False):
            self._abweisung_melden()
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._verbindungen.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._verbindungen.release()

    def _abweisung_melden(self, grund: str = "verbindungen") -> None:
        with self._abgewiesen_lock:
            anzahl = self._abgewiesen.get(grund, 0) + 1
            jetzt = time.monotonic()
            if jetzt - self._abgewiesen_gemeldet.get(grund, float("-inf")) < MELDEABSTAND_S:
                self._abgewiesen[grund] = anzahl
                return
            self._abgewiesen[grund], self._abgewiesen_gemeldet[grund] = 0, jetzt
        log.warning("abgewiesen", extra={"felder": {"grund": grund, "anzahl": anzahl}})

    def route(self, token: str) -> Route | None:
        """Vergleicht mit allen Routen in konstanter Zeit je Vergleich, ohne frühen Abbruch."""
        treffer = None
        for route in self.konfig.routen:
            if hmac.compare_digest(token.encode(), route.token.encode()):
                treffer = route
        return treffer

    @contextmanager
    def sendung(self) -> Iterator[bool]:
        """Belegt einen von ``MAX_GLEICHZEITIG`` Plätzen; ``False``, wenn alle belegt sind."""
        with self._aktiv_cv:
            frei = self._aktiv < MAX_GLEICHZEITIG
            if frei:
                self._aktiv += 1
        if not frei:
            yield False
            return
        try:
            yield True
        finally:
            with self._aktiv_cv:
                self._aktiv -= 1
                self._aktiv_cv.notify_all()

    def warten_bis_leer(self, frist_s: float) -> bool:
        """Wartet, bis keine Sendung mehr läuft; ``False`` nach Ablauf der Frist."""
        with self._aktiv_cv:
            return self._aktiv_cv.wait_for(lambda: self._aktiv == 0, timeout=frist_s)

    def handle_error(self, request, client_address) -> None:
        # Kein Traceback ins Log (Ausnahmetexte könnten Inhalte tragen), nur Art und Ort.
        art, wert, tb = sys.exc_info()
        if isinstance(wert, OSError):
            # Abgebrochene Verbindung, TLS-Fehler nach dem Handshake o. ä.: kein Fehler der Bridge.
            log.info("Verbindung abgebrochen", extra={"felder": {"art": art.__name__}})
            return
        ort = traceback.extract_tb(tb)[-1] if tb else None
        log.error(
            "interner Fehler",
            extra={
                "felder": {
                    "art": art.__name__ if art else "?",
                    "ort": f"{Path(ort.filename).name}:{ort.lineno}" if ort else "?",
                }
            },
        )


class _Lesefrist(io.RawIOBase):
    """Liest vom Socket bis zu einer festen Frist; jede Pause dauert höchstens ``pause_s``."""

    def __init__(self, sock, frist: float, pause_s: float):
        self._sock = sock
        self._frist = frist
        self._pause_s = pause_s

    def readable(self) -> bool:
        return True

    def readinto(self, puffer) -> int:
        rest = self._frist - time.monotonic()
        if rest <= 0:
            raise TimeoutError("Lesefrist überschritten")
        self._sock.settimeout(min(self._pause_s, rest))
        return self._sock.recv_into(puffer)


def _rahmen(kopf: http.client.HTTPMessage) -> tuple[int | None, HTTPStatus | None]:
    """Länge des Bodys aus dem Kopf, streng nach RFC 9112 Abschnitt 6.3 und 5.2 sowie RFC 9110
    Abschnitt 8.6 (doppelte Längen darf der Empfänger als ungültig ablehnen); ``(laenge, fehler)``.

    Mehrdeutige Anfragen weist die Bridge vor dem Lesen des Bodys zurück, statt wie
    ``http.server`` den ersten von mehreren Werten zu nehmen: Ein Proxy davor könnte einen
    anderen nehmen. Dazu zählen doppelte ``Content-Length`` oder ``Content-Type``, eine Länge
    aus anderem als ASCII-Ziffern, ``Transfer-Encoding`` zusammen mit ``Content-Length``,
    gefaltete Kopfzeilen (obs-fold) und Kopfzeilen, die der Parser nicht als solche erkennt
    (z. B. ``Content-Length : 5``)."""
    if kopf.defects or kopf.get_payload():
        return None, HTTPStatus.BAD_REQUEST
    if any("\r" in wert or "\n" in wert for wert in kopf.values()):
        return None, HTTPStatus.BAD_REQUEST
    laengen = kopf.get_all("Content-Length") or []
    if len(laengen) > 1 or len(kopf.get_all("Content-Type") or []) > 1:
        return None, HTTPStatus.BAD_REQUEST
    if "Transfer-Encoding" in kopf:
        return None, HTTPStatus.BAD_REQUEST if laengen else HTTPStatus.LENGTH_REQUIRED
    if not laengen:
        return None, None
    if not _LAENGE.fullmatch(laengen[0]):
        return None, HTTPStatus.BAD_REQUEST
    # Führende Nullen sind erlaubt; mehr als 18 Stellen sind ohnehin zu groß (und int() lehnt
    # sehr lange Ziffernfolgen ab).
    ziffern = laengen[0].lstrip("0") or "0"
    return (int(ziffern) if len(ziffern) <= 18 else 10**18), None


class KopfZuGross(http.client.HTTPException):
    """Anfragezeile und Kopf überschreiten MAX_KOPF_BYTES oder MAX_KOPFZEILEN."""


class _Kopfgrenze:
    """Begrenzt, was http.server zeilenweise liest (Anfragezeile und Kopf), bevor es im
    Speicher landet. ``read`` für den Body reicht es unverändert durch."""

    def __init__(self, roh: io.BufferedReader):
        self._roh = roh
        self._rest = MAX_KOPF_BYTES
        self._zeilen = 0

    def readline(self, limit: int = -1) -> bytes:
        # Höchstens ein Byte mehr als erlaubt: genug, um die Überschreitung zu erkennen.
        hoechstens = self._rest + 1 if limit < 0 else min(limit, self._rest + 1)
        zeile = self._roh.readline(hoechstens)
        self._rest -= len(zeile)
        self._zeilen += 1
        # Anfragezeile + Kopfzeilen + Leerzeile am Ende
        if self._rest < 0 or self._zeilen > MAX_KOPFZEILEN + 2:
            raise KopfZuGross("Anfragezeile und Kopf zu groß")
        return zeile

    def read(self, n: int = -1) -> bytes:
        return self._roh.read(n)

    def close(self) -> None:
        self._roh.close()


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    timeout = SOCKET_TIMEOUT_S
    _body_gelesen = False
    _verwerfen_bis = MAX_BODY
    _abgebrochen = False
    # Aus dem Kopf (``_rahmen``); ohne gültigen Kopf bleibt die Länge unbekannt.
    _laenge: int | None = None
    _rahmen_fehler: HTTPStatus | None = None

    def setup(self) -> None:
        # Eine Frist für TLS-Handshake, Kopf (http.server) und Body (unten). Läuft sie ab,
        # endet das Lesen mit TimeoutError, und die Verbindung schließt ohne Antwort.
        frist = time.monotonic() + LESEFRIST_S
        if isinstance(self.request, ssl.SSLSocket):
            try:
                handshake(self.request, frist)
            except OSError:  # auch ssl.SSLError und TimeoutError
                self._abgebrochen = True
                self.server._abweisung_melden("tls")
        super().setup()
        self.rfile.close()
        roh = io.BufferedReader(_Lesefrist(self.connection, frist, self.timeout))
        self.rfile = _Kopfgrenze(roh)

    def handle(self) -> None:
        if not self._abgebrochen:
            super().handle()

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except KopfZuGross:
            # Hier landet nur eine zu lange Anfragezeile; einen zu großen Kopf beantwortet
            # http.server selbst mit 431 (parse_request fängt HTTPException).
            self.close_connection = True
            self.requestline = self.request_version = self.command = ""
            self._antwort(HTTPStatus.REQUEST_URI_TOO_LONG)

    def parse_request(self) -> bool:
        """Nach dem Kopf und vor jedem Lesen des Bodys: mehrdeutige Anfragen mit ``400``
        (bzw. ``411`` bei ``Transfer-Encoding`` ohne Länge) beantworten und schließen."""
        if not super().parse_request():
            return False
        self._laenge, self._rahmen_fehler = _rahmen(self.headers)
        if self._rahmen_fehler is None:
            return True
        abweisung = {"status": int(self._rahmen_fehler), "grund": "kopf"}
        log.info("abgewiesen", extra={"felder": abweisung})
        self._antwort(self._rahmen_fehler)
        return False

    def version_string(self) -> str:
        return "alertbridge"

    def log_message(self, format: str, *args: object) -> None:
        # Das Zugriffslog von http.server enthielte den Pfad und damit das Token.
        pass

    def send_error(self, code: int, message: str | None = None, explain: str | None = None):
        # http.server bettet sonst Teile der Anfrage (Methode, Pfad) in die Fehlerseite ein.
        self._antwort(code)

    def do_GET(self) -> None:
        if self._pfad() == "/healthz":
            self._antwort(HTTPStatus.OK, self.server.konfig.version)
        else:
            self._antwort(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        beginn = time.monotonic()
        pfad = self._pfad()
        token = pfad.removeprefix(HOOK_PRAEFIX)
        route = None
        if pfad.startswith(HOOK_PRAEFIX) and _TOKEN.fullmatch(token):
            route = self.server.route(token)
        if route is None:
            log.info("abgewiesen", extra={"felder": {"status": 404}})
            self._antwort(HTTPStatus.NOT_FOUND)
            return
        self._verwerfen_bis = MAX_VERWERFEN
        with self.server.sendung() as frei:
            if not frei:
                abweisung = {"route": route.nummer, "status": 503, "grund": "ausgelastet"}
                log.warning("abgewiesen", extra={"felder": abweisung})
                self._antwort(HTTPStatus.SERVICE_UNAVAILABLE)
                return
            felder: dict[str, object] = {
                "route": route.nummer,
                "dringlichkeit": route.dringlichkeit,
            }
            status = self._webhook(route, felder)
        felder["status"] = int(status)
        felder["dauer_ms"] = int((time.monotonic() - beginn) * 1000)
        stufe = logging.INFO if status < 400 else logging.WARNING if status < 500 else logging.ERROR
        log.log(stufe, "Webhook", extra={"felder": felder})
        self._antwort(status, "ok" if status == HTTPStatus.OK else None)

    def _webhook(self, route: Route, felder: dict[str, object]) -> HTTPStatus:
        # Kopf eindeutig (parse_request); Content-Type und Content-Length höchstens einmal.
        art = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if art != "application/json":
            return HTTPStatus.UNSUPPORTED_MEDIA_TYPE
        laenge = self._laenge
        if laenge is None:
            return HTTPStatus.LENGTH_REQUIRED
        if laenge > MAX_BODY:
            return HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        self._body_gelesen = True
        try:
            roh = self.rfile.read(laenge)
        except TimeoutError:
            return HTTPStatus.REQUEST_TIMEOUT
        if len(roh) < laenge:
            return HTTPStatus.BAD_REQUEST
        try:
            nutzlast = json.loads(roh.decode("utf-8"))
        except UnicodeDecodeError, ValueError, RecursionError:
            return HTTPStatus.BAD_REQUEST
        text, ignoriert, unbekannt = formatting.text_aus_nutzlast(nutzlast)
        if ignoriert:
            felder["ignoriert"] = ignoriert
        if unbekannt:
            felder["unbekannte_felder"] = unbekannt
        if text is None:
            return HTTPStatus.BAD_REQUEST
        stuecke = formatting.aufteilen(
            formatting.slack_zu_markdown(text), self.server.konfig.max_zeichen
        )
        felder["zeichen"] = len(text)
        felder["stuecke"] = len(stuecke)
        paare = [(s, formatting.markdown_zu_klartext(s)) for s in stuecke]
        # Rainbow-Nachrichten-IDs erscheinen nirgends im Log, auch nicht auf DEBUG (nur ihre
        # Anzahl): Zur Fehlersuche genügen Zeit, Route und Status.
        try:
            nachrichten = self.server.sender.senden(route.bubble, paare, route.dringlichkeit)
        except Sendefehler as e:
            felder["fehler"] = str(e)
            felder["gesendet"] = f"{len(e.gesendet)}/{len(stuecke)}"
            if e.status is not None:
                felder["rainbow_status"] = e.status
            if e.code is not None:
                felder["rainbow_code"] = e.code
            if e.ursache is not None:
                felder["ursache"] = e.ursache
            if isinstance(e, LoginGesperrt | RainbowUeberlastet):
                return HTTPStatus.SERVICE_UNAVAILABLE
            if isinstance(e, Zeitueberschreitung):
                return HTTPStatus.GATEWAY_TIMEOUT
            return HTTPStatus.BAD_GATEWAY
        felder["nachrichten"] = len(nachrichten)
        return HTTPStatus.OK

    def _pfad(self) -> str:
        return self.path.split("?", 1)[0]

    def _rest_verwerfen(self) -> None:
        """Ungelesenen Body verwerfen: Schließt der Server mit ungelesenen Daten, sendet das
        Betriebssystem ein RST, und der Absender sieht einen Abbruch statt der Antwort.
        Ohne gültiges Token nur bis ``MAX_BODY``; die Lesefrist gilt auch hier. Bei
        mehrdeutigem Kopf ist die Länge unbekannt; dann wird nichts gelesen."""
        laenge = self._laenge
        if self._body_gelesen or laenge is None or laenge > self._verwerfen_bis:
            return
        self._body_gelesen = True
        rest = laenge
        try:
            while rest > 0 and (teil := self.rfile.read(min(rest, MAX_BODY))):
                rest -= len(teil)
        except OSError:
            pass

    def _antwort(self, status: int, text: str | None = None) -> None:
        self._rest_verwerfen()
        # Die Lesefrist hat das Socket-Timeout womöglich verkürzt; fürs Schreiben gilt wieder
        # die normale Pause.
        self.connection.settimeout(self.timeout)
        status = HTTPStatus(status)
        roh = (text if text is not None else status.phrase).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(roh)))
        self.send_header("Connection", "close")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(roh)
        self.close_connection = True
