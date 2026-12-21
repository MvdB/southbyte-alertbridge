# SPDX-License-Identifier: MIT
"""Konfiguration aus Umgebungsvariablen: einmal beim Start lesen und vollständig prüfen.

Fehler werden gesammelt und gemeinsam gemeldet, immer nur mit dem Variablennamen, nie mit
dem Wert. Werte kommen wörtlich an (``docker run --env-file``, Kubernetes-Secret); deshalb
gelten Anführungszeichen oder Leerzeichen am Rand als Fehler statt als Teil des Werts –
ein falsches Passwort würde sonst Fehlversuche bis zur Kontosperre erzeugen.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from alertbridge import __version__

MAX_ZEICHEN_GRENZEN = (100, 4000)
TOKEN_MIN_LAENGE = 20
LOG_STUFEN = ("DEBUG", "INFO", "WARNING", "ERROR")
# Dringlichkeit je Route, benannt wie in der englischen Rainbow-Oberfläche (deutsch: Standard,
# Information, Wichtig, Notfall); die Umsetzung steht in rainbow.py.
DRINGLICHKEITEN = ("standard", "information", "important", "emergency")
# Der Eingang läuft per TLS (Zertifikat und Schlüssel als PEM-Dateien). Ohne TLS startet die
# Bridge nur ausdrücklich, und zwar
#   lokal: nur auf 127.0.0.1, für die Entwicklung auf dem eigenen Rechner;
#   mesh:  auf allen Schnittstellen, nur wenn ein Service-Mesh den Eingang verschlüsselt
#          (Istio u. a. leiten an die Pod-IP weiter, nicht an Loopback). Ob das Mesh wirklich
#          verschlüsselt, kann die Bridge nicht prüfen; das bleibt Pflicht des Betreibers.
OHNE_TLS = {"lokal": "127.0.0.1", "mesh": ""}

_HOST = re.compile(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?")
_OHNE_DOPPELPUNKT = re.compile(r"[^\s:]+")
_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_BUBBLE = re.compile(r"[A-Za-z0-9_-]+")
_SPRACHE = re.compile(r"[a-z]{2}")
_COMMIT = re.compile(r"[0-9a-f]{7,40}")
# Nur ASCII-Ziffern und höchstens 9 Stellen: str.isdigit() ließe auch „²“ durch, an dem int()
# mit ValueError scheitert (samt Wert in der Meldung), und int() lehnt sehr lange Ziffernfolgen
# ab. Alle Grenzen hier sind kleiner als 10**9.
_ZAHL = re.compile(r"[0-9]{1,9}")


class KonfigFehler(Exception):
    """Die Konfiguration ist unvollständig oder ungültig; enthält nur Variablennamen."""


@dataclass(frozen=True)
class Route:
    """Ein Token, seine Bubble und die Dringlichkeit der Nachrichten. ``nummer`` (ab 1) steht
    im Webhook-Log statt Token oder Bubble-ID."""

    nummer: int
    token: str = field(repr=False)
    bubble: str = field(repr=False)
    dringlichkeit: str = "standard"


@dataclass(frozen=True)
class Konfig:
    rainbow_host: str
    app_id: str = field(repr=False)
    app_secret: str = field(repr=False)
    login: str = field(repr=False)
    passwort: str = field(repr=False)
    routen: tuple[Route, ...] = field(repr=False)
    port: int = 8080
    max_zeichen: int = 1000
    sprache: str = "de"
    log_stufe: str = "INFO"
    commit: str = ""
    tls_zertifikat: str = ""
    tls_schluessel: str = ""
    # "" (TLS an), "lokal" oder "mesh"
    ohne_tls: str = ""
    # Zertifikat von Rainbow bzw. des Proxys nicht prüfen (RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja).
    ohne_zertifikatspruefung: bool = False

    @property
    def version(self) -> str:
        return versionstext(self.commit)

    @property
    def adresse(self) -> str:
        """Adresse, auf der der Eingang lauscht: mit TLS und für ``mesh`` alle Schnittstellen."""
        return OHNE_TLS.get(self.ohne_tls, "")


def versionstext(commit: str) -> str:
    """Anzeige ``v<version>+<commit>``; ohne Commit sichtbar ``+unbekannt``."""
    return f"v{__version__}+{commit or 'unbekannt'}"


def laden(env: Mapping[str, str] = os.environ) -> Konfig:
    fehler: list[str] = []

    def lesen(name: str, pflicht: bool) -> str:
        wert = env.get(name, "")
        # Nicht ersetzte Platzhalter aus env.example (<…>) gelten als nicht gesetzt.
        if wert == "" or (wert.startswith("<") and wert.endswith(">")):
            if pflicht:
                fehler.append(f"{name} fehlt")
            return ""
        if wert != wert.strip():
            fehler.append(f"{name} hat Leerzeichen am Anfang oder Ende")
        elif len(wert) >= 2 and wert[0] == wert[-1] and wert[0] in "\"'":
            fehler.append(f"{name} steht in Anführungszeichen (werden wörtlich übernommen)")
        return wert

    def zahl(name: str, standard: int, grenzen: tuple[int, int]) -> int:
        roh = lesen(name, pflicht=False)
        if not roh:
            return standard
        if not _ZAHL.fullmatch(roh) or not grenzen[0] <= int(roh) <= grenzen[1]:
            fehler.append(f"{name} muss eine Zahl von {grenzen[0]} bis {grenzen[1]} sein")
            return standard
        return int(roh)

    host = lesen("RAINBOW_HOST", pflicht=True)
    if host and not _HOST.fullmatch(host):
        fehler.append("RAINBOW_HOST muss ein Hostname ohne Schema und Pfad sein")
    app_id = lesen("RAINBOW_APP_ID", pflicht=True)
    if app_id and not _OHNE_DOPPELPUNKT.fullmatch(app_id):
        fehler.append("RAINBOW_APP_ID darf weder Leerzeichen noch Doppelpunkt enthalten")
    app_secret = lesen("RAINBOW_APP_SECRET", pflicht=True)
    login = lesen("RAINBOW_LOGIN", pflicht=True)
    # Basic-Auth (RFC 7617): Der Nutzername darf keinen Doppelpunkt enthalten.
    if login and not _OHNE_DOPPELPUNKT.fullmatch(login):
        fehler.append("RAINBOW_LOGIN darf weder Leerzeichen noch Doppelpunkt enthalten")
    passwort = lesen("RAINBOW_PASSWORD", pflicht=True)
    routen = _routen(lesen("BRIDGE_ROUTES", pflicht=True), fehler)
    port = zahl("BRIDGE_PORT", 8080, (1, 65535))
    max_zeichen = zahl("BRIDGE_MAX_CHARS", 1000, MAX_ZEICHEN_GRENZEN)
    sprache = lesen("BRIDGE_LANG", pflicht=False) or "de"
    if not _SPRACHE.fullmatch(sprache):
        fehler.append("BRIDGE_LANG muss ein Sprachkürzel aus zwei Kleinbuchstaben sein")
    log_stufe = (lesen("LOG_LEVEL", pflicht=False) or "INFO").upper()
    if log_stufe not in LOG_STUFEN:
        fehler.append(f"LOG_LEVEL muss einer von {', '.join(LOG_STUFEN)} sein")
    commit = lesen("GIT_COMMIT", pflicht=False)
    if commit and not _COMMIT.fullmatch(commit):
        fehler.append("GIT_COMMIT muss ein Commit-Hash (7–40 Hex-Zeichen) sein")
    tls_zertifikat = lesen("BRIDGE_TLS_CERT", pflicht=False)
    tls_schluessel = lesen("BRIDGE_TLS_KEY", pflicht=False)
    ohne_tls = lesen("BRIDGE_OHNE_TLS", pflicht=False)
    if ohne_tls and ohne_tls not in OHNE_TLS:
        fehler.append("BRIDGE_OHNE_TLS ist lokal, mesh oder nicht gesetzt")
        ohne_tls = ""
    elif ohne_tls and (tls_zertifikat or tls_schluessel):
        fehler.append("BRIDGE_OHNE_TLS widerspricht BRIDGE_TLS_CERT und BRIDGE_TLS_KEY")
    elif not ohne_tls:
        for name, wert in (("BRIDGE_TLS_CERT", tls_zertifikat), ("BRIDGE_TLS_KEY", tls_schluessel)):
            if not wert:
                fehler.append(f"{name} fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)")
    # Nur ausdrücklich und nur mit genau diesem Wert: Ohne Prüfung kann jeder auf dem Weg zu
    # Rainbow Login, Passwort und App-Secret mitlesen. Der sichere Weg ist SSL_CERT_FILE.
    ungeprueft = lesen("RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG", pflicht=False)
    if ungeprueft and ungeprueft != "ja":
        fehler.append("RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG ist ja oder nicht gesetzt")

    if fehler:
        raise KonfigFehler("; ".join(fehler))
    return Konfig(
        rainbow_host=host,
        app_id=app_id,
        app_secret=app_secret,
        login=login,
        passwort=passwort,
        routen=routen,
        port=port,
        max_zeichen=max_zeichen,
        sprache=sprache,
        log_stufe=log_stufe,
        commit=commit,
        tls_zertifikat=tls_zertifikat,
        tls_schluessel=tls_schluessel,
        ohne_tls=ohne_tls,
        ohne_zertifikatspruefung=ungeprueft == "ja",
    )


def _routen(roh: str, fehler: list[str]) -> tuple[Route, ...]:
    """``token1=bubbleId1,token2=bubbleId2:important``; die Dringlichkeit ist optional
    (Standard ``standard``). Fehler nennen nur die Position des Eintrags."""
    if not roh:
        return ()
    routen: list[Route] = []
    tokens: set[str] = set()
    for nummer, eintrag in enumerate(roh.split(","), start=1):
        token, gleich, ziel = eintrag.partition("=")
        bubble, _, dringlichkeit = ziel.partition(":")
        dringlichkeit = dringlichkeit.lower() or "standard"
        if not gleich or not _TOKEN.fullmatch(token) or not _BUBBLE.fullmatch(bubble):
            fehler.append(
                f"BRIDGE_ROUTES Eintrag {nummer}: erwartet token=bubbleId oder "
                "token=bubbleId:dringlichkeit (Token aus A–Z, a–z, 0–9, _ und -)"
            )
            continue
        if dringlichkeit not in DRINGLICHKEITEN:
            fehler.append(
                f"BRIDGE_ROUTES Eintrag {nummer}: Dringlichkeit muss "
                f"{', '.join(DRINGLICHKEITEN)} sein"
            )
            continue
        if len(token) < TOKEN_MIN_LAENGE:
            fehler.append(
                f"BRIDGE_ROUTES Eintrag {nummer}: Token kürzer als {TOKEN_MIN_LAENGE} Zeichen"
            )
            continue
        if token in tokens:
            fehler.append(f"BRIDGE_ROUTES Eintrag {nummer}: Token doppelt")
            continue
        tokens.add(token)
        routen.append(Route(nummer, token, bubble, dringlichkeit))
    return tuple(routen)
