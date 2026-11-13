# SPDX-License-Identifier: MIT
"""HTTP-Eingang: ``POST /hooks/<token>`` und ``GET /healthz``, sonst nichts.

``http.server`` ist laut Python-Doku nicht für den Produktivbetrieb gedacht. Ausgleich:
Obergrenze für offene Verbindungen, Gesamtfrist für Kopf und Body, Größenlimit für den
Body, nur bekannte Pfade und Methoden, nur JSON, keine Datei-Ausgabe und Antworten, die
nie Teile der Anfrage enthalten.
"""

import hmac
import io
import json
import logging
import re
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

MAX_BODY = 64 * 1024
# Ungelesene Bodies werden vor der Antwort verworfen (siehe unten): mit gültigem Token bis zu
# dieser Größe, ohne nur bis MAX_BODY.
MAX_VERWERFEN = 1024 * 1024
# Längste Pause beim Lesen und Schreiben.
SOCKET_TIMEOUT_S = 10
# Kopf und Body einer Anfrage müssen zusammen in dieser Zeit ankommen. Das Socket-Timeout
# begrenzt nur Pausen; wer Byte für Byte schickt, hielte die Verbindung sonst beliebig lange.
LESEFRIST_S = 15
# Höchstens so viele offene Verbindungen, jede mit eigenem Thread. Die Grenze greift vor dem
# Lesen der Anfrage, also auch ohne Token; darüber schließt die Bridge die Verbindung sofort.
MAX_VERBINDUNGEN = 64
# Abgewiesene Verbindungen erscheinen höchstens einmal in diesem Abstand im Log, mit Anzahl.
MELDEABSTAND_S = 60
# Höchstens so viele Webhooks gleichzeitig. Gesendet wird ohnehin nacheinander über einen
# Kanal; weitere Anfragen warteten meist nur bis zur Sendefrist und banden so lange je einen
# Thread. Darüber antwortet die Bridge sofort mit 503.
MAX_GLEICHZEITIG = 32
HOOK_PRAEFIX = "/hooks/"
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")

log = logging.getLogger("alertbridge.server")


class Sender(Protocol):
    def senden(
        self, bubble: str, stuecke: list[tuple[str, str]], dringlichkeit: str = "standard"
    ) -> list[str]: ...


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, adresse: tuple[str, int], konfig: Konfig, sender: Sender):
        self.konfig = konfig
        self.sender = sender
        self._aktiv = 0
        self._aktiv_cv = threading.Condition()
        self._verbindungen = threading.BoundedSemaphore(MAX_VERBINDUNGEN)
        self._abgewiesen = 0
        self._abgewiesen_gemeldet = float("-inf")
        self._abgewiesen_lock = threading.Lock()
        super().__init__(adresse, Handler)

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

    def _abweisung_melden(self) -> None:
        with self._abgewiesen_lock:
            self._abgewiesen += 1
            jetzt = time.monotonic()
            if jetzt - self._abgewiesen_gemeldet < MELDEABSTAND_S:
                return
            anzahl, self._abgewiesen, self._abgewiesen_gemeldet = self._abgewiesen, 0, jetzt
        log.warning("abgewiesen", extra={"felder": {"grund": "verbindungen", "anzahl": anzahl}})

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
        art, _, tb = sys.exc_info()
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


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    timeout = SOCKET_TIMEOUT_S
    _body_gelesen = False
    _verwerfen_bis = MAX_BODY

    def setup(self) -> None:
        super().setup()
        # Kopf (http.server) und Body (unten) lesen über die Frist; läuft sie ab, endet das
        # Lesen mit TimeoutError, und http.server schließt die Verbindung ohne Antwort.
        self.rfile.close()
        frist = time.monotonic() + LESEFRIST_S
        self.rfile = io.BufferedReader(_Lesefrist(self.connection, frist, self.timeout))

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
        art = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if art != "application/json":
            return HTTPStatus.UNSUPPORTED_MEDIA_TYPE
        laenge = self.headers.get("Content-Length")
        if "Transfer-Encoding" in self.headers or laenge is None:
            return HTTPStatus.LENGTH_REQUIRED
        if not laenge.isdigit():
            return HTTPStatus.BAD_REQUEST
        if int(laenge) > MAX_BODY:
            return HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        self._body_gelesen = True
        try:
            roh = self.rfile.read(int(laenge))
        except TimeoutError:
            return HTTPStatus.REQUEST_TIMEOUT
        if len(roh) < int(laenge):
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
        try:
            felder["nachrichten"] = self.server.sender.senden(
                route.bubble, paare, route.dringlichkeit
            )
        except Sendefehler as e:
            felder["fehler"] = str(e)
            felder["gesendet"] = f"{len(e.gesendet)}/{len(stuecke)}"
            if e.gesendet:
                felder["nachrichten"] = e.gesendet
            if e.status is not None:
                felder["rainbow_status"] = e.status
            if e.code is not None:
                felder["rainbow_code"] = e.code
            if isinstance(e, LoginGesperrt | RainbowUeberlastet):
                return HTTPStatus.SERVICE_UNAVAILABLE
            if isinstance(e, Zeitueberschreitung):
                return HTTPStatus.GATEWAY_TIMEOUT
            return HTTPStatus.BAD_GATEWAY
        return HTTPStatus.OK

    def _pfad(self) -> str:
        return self.path.split("?", 1)[0]

    def _rest_verwerfen(self) -> None:
        """Ungelesenen Body verwerfen: Schließt der Server mit ungelesenen Daten, sendet das
        Betriebssystem ein RST, und der Absender sieht einen Abbruch statt der Antwort.
        Ohne gültiges Token nur bis ``MAX_BODY``; die Lesefrist gilt auch hier."""
        laenge = self.headers.get("Content-Length", "") if getattr(self, "headers", None) else ""
        if self._body_gelesen or not laenge.isdigit() or int(laenge) > self._verwerfen_bis:
            return
        self._body_gelesen = True
        rest = int(laenge)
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
