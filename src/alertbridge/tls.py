# SPDX-License-Identifier: MIT
"""TLS für den Eingang: Server-Kontext aus Zertifikat und Schlüssel (PEM-Dateien).

Bei jeder neuen Verbindung prüft die Bridge, ob sich die Dateien geändert haben, und lädt sie
dann neu. So greift ein erneuertes Zertifikat (z. B. aus einem Kubernetes-Secret, das als
Verzeichnis eingehängt ist) ohne Neustart.

- Schlägt das Laden fehl, bleibt der bisherige Kontext aktiv; eine kurz fehlerhafte Rotation
  trennt also niemanden. Derselbe Dateistand wird nach ``WIEDERHOLEN_S`` erneut versucht,
  ein geänderter sofort. Solange es scheitert, meldet das Log es höchstens einmal je
  ``MELDEABSTAND_S`` als Fehler.
- Ändern sich die Dateien während des Ladens, wird das Ergebnis verworfen und bei der
  nächsten Verbindung neu geladen (nicht atomar geschriebene Dateien).
- Ein abgelaufenes Zertifikat verwendet die Bridge nicht: Beim Start endet sie, im Betrieb
  lehnt sie neue Verbindungen ab, bis ein gültiges Zertifikat geladen ist. Prüfende Absender
  scheiterten ohnehin; so fallen auch die Probes aus, und der Ausfall wird sichtbar. Ein
  Zertifikat, dessen Ablauf sich nicht lesen lässt, nimmt sie ebenfalls nicht.
"""

import logging
import os
import select
import socket
import ssl
import time

log = logging.getLogger("alertbridge.tls")

WIEDERHOLEN_S = 10
MELDEABSTAND_S = 60
# Wanduhr für den Ablauf des Zertifikats; Tests setzen sie vor.
_jetzt = time.time


class ZertifikatAbgelaufen(OSError):
    """Das Zertifikat ist abgelaufen (``notAfter`` liegt in der Vergangenheit)."""


class AblaufUnbekannt(OSError):
    """``notAfter`` ist nicht lesbar; ohne Ablaufprüfung nimmt die Bridge kein Zertifikat."""


def kontext_laden(zertifikat: str, schluessel: str) -> ssl.SSLContext:
    kontext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    kontext.minimum_version = ssl.TLSVersion.TLSv1_2
    # Keine Neuverhandlung unter TLS 1.2 (TLS 1.3 kennt sie nicht): Ein Absender könnte sonst
    # innerhalb der Lesefrist wiederholt Handshakes auslösen. Python setzt das nicht von selbst.
    kontext.options |= ssl.OP_NO_RENEGOTIATION
    kontext.load_cert_chain(zertifikat, schluessel)
    return kontext


def ablauf(zertifikat: str) -> float | None:
    """``notAfter`` des ersten Zertifikats der Datei (Sekunden seit 1970), ``None`` wenn
    nicht lesbar. Dekodiert wird mit OpenSSL über das ssl-Modul von CPython (dieselbe
    Funktion, die ``getpeercert`` nutzt); öffentlich gibt es dafür keine Schnittstelle."""
    dekodieren = getattr(getattr(ssl, "_ssl", None), "_test_decode_cert", None)
    if dekodieren is None:
        return None
    try:
        return float(ssl.cert_time_to_seconds(dekodieren(zertifikat)["notAfter"]))
    except OSError, ssl.SSLError, KeyError, ValueError:
        return None


def gueltig_tage(bis: float | None) -> int | None:
    return None if bis is None else int((bis - _jetzt()) // 86400)


def gueltig_bis(zertifikat: str) -> float:
    """``notAfter`` eines noch gültigen Zertifikats; sonst ``ZertifikatAbgelaufen`` bzw.
    ``AblaufUnbekannt`` (fail-closed: ein Zertifikat ohne prüfbaren Ablauf gilt nicht)."""
    bis = ablauf(zertifikat)
    if bis is None:
        raise AblaufUnbekannt("Ablauf des TLS-Zertifikats nicht lesbar")
    if _jetzt() >= bis:
        raise ZertifikatAbgelaufen("TLS-Zertifikat abgelaufen")
    return bis


class Tls:
    """Hält den Server-Kontext; nur der annehmende Thread ruft ``einpacken`` auf."""

    def __init__(self, zertifikat: str, schluessel: str):
        self._dateien = (zertifikat, schluessel)
        self._stand = self._dateistand()
        # Fehler beim Start brechen ab (OSError, ssl.SSLError, ZertifikatAbgelaufen,
        # AblaufUnbekannt).
        self._kontext = kontext_laden(zertifikat, schluessel)
        self.ablauf: float | None = gueltig_bis(zertifikat)
        self._fehlstand: object = None
        self._naechster_versuch = 0.0
        self._gemeldet: dict[str, float] = {}

    def _dateistand(self) -> tuple | None:
        try:
            return tuple((s.st_ino, s.st_mtime_ns, s.st_size) for s in map(os.stat, self._dateien))
        except OSError:
            return None

    def _melden(self, ereignis: str, felder: dict | None = None) -> None:
        """Fehler höchstens einmal je ``MELDEABSTAND_S`` und Ereignis."""
        jetzt = time.monotonic()
        if jetzt - self._gemeldet.get(ereignis, float("-inf")) >= MELDEABSTAND_S:
            self._gemeldet[ereignis] = jetzt
            log.error(ereignis, extra={"felder": felder or {}})

    def kontext(self) -> ssl.SSLContext:
        jetzt = time.monotonic()
        stand = self._dateistand()
        if stand is None:
            self._melden("TLS-Zertifikat nicht ladbar", {"art": "Datei fehlt"})
        elif stand != self._stand and (
            stand != self._fehlstand or jetzt >= self._naechster_versuch
        ):
            self._nachladen(stand, jetzt)
        if self.ablauf is not None and _jetzt() >= self.ablauf:
            self._melden("TLS-Zertifikat abgelaufen", {"art": "abgelaufen"})
            raise ZertifikatAbgelaufen("TLS-Zertifikat abgelaufen")
        return self._kontext

    def _nachladen(self, stand: tuple, jetzt: float) -> None:
        zertifikat, schluessel = self._dateien
        try:
            kontext = kontext_laden(zertifikat, schluessel)
            # Ein schon abgelaufenes oder nicht prüfbares neues Zertifikat ersetzt nie ein
            # noch gültiges.
            bis = gueltig_bis(zertifikat)
            fehler = None
        except (OSError, ssl.SSLError) as e:
            fehler = e
        if self._dateistand() != stand:
            return  # während des Ladens geändert: bei der nächsten Verbindung neu
        if fehler is not None:
            if stand != self._fehlstand:
                self._gemeldet.pop("TLS-Zertifikat nicht ladbar", None)
            self._fehlstand, self._naechster_versuch = stand, jetzt + WIEDERHOLEN_S
            # Nur die Art: Meldungen von OpenSSL können Pfade oder Dateiinhalte nennen.
            felder = {"art": type(fehler).__name__, "bisheriges": "bleibt aktiv"}
            self._melden("TLS-Zertifikat nicht ladbar", felder)
            return
        self._kontext, self.ablauf, self._stand, self._fehlstand = kontext, bis, stand, None
        self._gemeldet.clear()
        log.info(
            "TLS-Zertifikat neu geladen", extra={"felder": {"gueltig_tage": gueltig_tage(bis)}}
        )

    def einpacken(self, sock: socket.socket) -> ssl.SSLSocket:
        """Ohne Handshake: Den führt der Thread der Verbindung aus, nicht der annehmende."""
        return self.kontext().wrap_socket(sock, server_side=True, do_handshake_on_connect=False)


def handshake(sock: ssl.SSLSocket, frist: float) -> None:
    """Handshake mit fester Frist (``time.monotonic``). Ein Socket-Timeout begrenzte nur
    Pausen; wer den Handshake Byte für Byte in die Länge zieht, scheitert so trotzdem."""
    sock.setblocking(False)
    try:
        while True:
            try:
                sock.do_handshake()
                return
            except ssl.SSLWantReadError:
                lesen, schreiben = [sock], []
            except ssl.SSLWantWriteError:
                lesen, schreiben = [], [sock]
            rest = frist - time.monotonic()
            if rest <= 0 or not any(select.select(lesen, schreiben, [], rest)):
                raise TimeoutError("TLS-Handshake: Frist überschritten")
    finally:
        sock.setblocking(True)
