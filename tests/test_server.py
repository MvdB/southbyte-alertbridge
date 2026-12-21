# SPDX-License-Identifier: MIT
"""Handler gegen einen gefälschten Rainbow-Client; der Server lauscht nur auf 127.0.0.1."""

import http.client
import json
import logging
import os
import shutil
import socket
import ssl
import sys
import threading
import time

import pytest
from testdaten import BUBBLE_A, BUBBLE_B, ENV, TOKEN_A, TOKEN_B, zertifikate

from alertbridge import __version__, config, server
from alertbridge import tls as tls_modul
from alertbridge.rainbow import (
    LoginGesperrt,
    RainbowFehler,
    RainbowUeberlastet,
    Zeitueberschreitung,
)
from alertbridge.server import MAX_BODY, BridgeServer, Handler
from alertbridge.tls import Tls

JSON = {"Content-Type": "application/json"}


class FakeSender:
    def __init__(self) -> None:
        self.aufrufe: list[tuple[str, list[tuple[str, str]]]] = []
        self.dringlichkeiten: list[str] = []
        self.fehler: Exception | None = None

    def senden(
        self, bubble: str, stuecke: list[tuple[str, str]], dringlichkeit: str = "standard"
    ) -> list[str]:
        self.aufrufe.append((bubble, stuecke))
        self.dringlichkeiten.append(dringlichkeit)
        if self.fehler:
            raise self.fehler
        return [f"msg{nr}" for nr in range(1, len(stuecke) + 1)]


@pytest.fixture
def sender() -> FakeSender:
    return FakeSender()


@pytest.fixture
def bridge(konfig, sender):
    server = BridgeServer(("127.0.0.1", 0), konfig, sender)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def protokoll(caplog):
    caplog.set_level(logging.DEBUG, logger="alertbridge")
    return caplog


def anfrage(server, methode, pfad, body=None, kopf=None):
    verbindung = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        verbindung.request(methode, pfad, body=body, headers=kopf or {})
        antwort = verbindung.getresponse()
        return antwort.status, antwort.read().decode(), antwort
    finally:
        verbindung.close()


def hook(server, nutzlast, token=TOKEN_A, kopf=None):
    body = nutzlast if isinstance(nutzlast, bytes) else json.dumps(nutzlast).encode()
    status, text, _ = anfrage(
        server, "POST", f"/hooks/{token}", body, JSON if kopf is None else kopf
    )
    return status, text


def roh(server, daten: bytes, schreiben_schliessen: bool = False) -> bytes:
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=5) as s:
        s.sendall(daten)
        if schreiben_schliessen:
            s.shutdown(socket.SHUT_WR)
        teile = []
        while teil := s.recv(4096):
            teile.append(teil)
    return b"".join(teile)


def webhook_felder(protokoll) -> list[dict]:
    return [r.felder for r in protokoll.records if r.getMessage() == "Webhook"]


# --- Erfolg


def test_healthz_nennt_version_ohne_rainbow_aufruf(bridge, sender):
    status, text, antwort = anfrage(bridge, "GET", "/healthz")
    assert (status, text) == (200, f"v{__version__}+abc1234")
    assert antwort.getheader("Content-Type") == "text/plain; charset=utf-8"
    assert antwort.getheader("Server") == "alertbridge"
    assert sender.aufrufe == []


def test_text_wird_umgesetzt_und_gesendet(bridge, sender, protokoll):
    assert hook(bridge, {"text": "*Test* `ok`"}) == (200, "ok")
    assert sender.aufrufe == [(BUBBLE_A, [("**Test** `ok`", "Test ok")])]
    (felder,) = webhook_felder(protokoll)
    assert felder == {
        "route": 1,
        "dringlichkeit": "standard",
        "zeichen": 11,
        "stuecke": 1,
        "nachrichten": 1,
        "status": 200,
        "dauer_ms": felder["dauer_ms"],
    }


def test_zweites_token_geht_in_die_zweite_bubble(bridge, sender):
    assert hook(bridge, {"text": "x"}, token=TOKEN_B)[0] == 200
    assert sender.aufrufe[0][0] == BUBBLE_B
    assert sender.dringlichkeiten == ["standard"]


@pytest.fixture
def bridge_important(sender):
    """Zwei Routen in dieselbe Bubble: Token A normal, Token B als „important“."""
    routen = f"{TOKEN_A}={BUBBLE_A},{TOKEN_B}={BUBBLE_A}:important"
    server = BridgeServer(("127.0.0.1", 0), config.laden({**ENV, "BRIDGE_ROUTES": routen}), sender)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def test_dringlichkeit_der_route_wird_weitergegeben_und_geloggt(
    bridge_important, sender, protokoll
):
    assert hook(bridge_important, {"text": "normal"}, token=TOKEN_A)[0] == 200
    assert hook(bridge_important, {"text": "eilt"}, token=TOKEN_B)[0] == 200
    assert sender.dringlichkeiten == ["standard", "important"]
    assert [a[0] for a in sender.aufrufe] == [BUBBLE_A, BUBBLE_A]
    assert [f["dringlichkeit"] for f in webhook_felder(protokoll)] == ["standard", "important"]


def test_nur_anhaenge(bridge, sender):
    nutzlast = {"attachments": [{"fallback": "Kurzfassung", "color": "#ff0000"}]}
    assert hook(bridge, nutzlast)[0] == 200
    assert sender.aufrufe[0][1] == [("Kurzfassung", "Kurzfassung")]


def test_zusaetzliche_slack_felder_werden_ignoriert(bridge, sender, protokoll):
    nutzlast = {
        "text": "x",
        "blocks": [{"type": "section"}],
        "username": "u",
        "channel": "#c",
        "Feld_MARKE4711": 1,
    }
    assert hook(bridge, nutzlast) == (200, "ok")
    felder = webhook_felder(protokoll)[0]
    assert felder["ignoriert"] == ["blocks", "channel", "username"]
    assert felder["unbekannte_felder"] == 1
    assert "MARKE4711" not in json.dumps(felder)


def test_einzelnes_surrogat_kommt_ersetzt_an(bridge, sender):
    assert hook(bridge, b'{"text": "Alarm \\ud800 Ende"}') == (200, "ok")
    assert sender.aufrufe[0][1] == [("Alarm � Ende", "Alarm � Ende")]


def test_content_type_mit_zeichensatz(bridge):
    assert (
        hook(bridge, {"text": "x"}, kopf={"Content-Type": "application/json; charset=utf-8"})[0]
        == 200
    )


def test_langer_text_wird_aufgeteilt(bridge, sender, konfig):
    text = "\n".join(f"Zeile {i:03d}: Prüftext für die Aufteilung." for i in range(60))
    assert hook(bridge, {"text": text})[0] == 200
    stuecke = sender.aufrufe[0][1]
    assert len(stuecke) == 3
    assert all(len(md) <= konfig.max_zeichen for md, _ in stuecke)
    assert stuecke[1][0].startswith("(2/3) ")


def test_body_genau_an_der_grenze(bridge):
    rahmen = len(json.dumps({"text": ""}).encode())
    body = json.dumps({"text": "x" * (MAX_BODY - rahmen)}).encode()
    assert len(body) == MAX_BODY
    assert hook(bridge, body)[0] == 200


# --- Abweisungen


@pytest.mark.parametrize(
    "pfad",
    [
        "/hooks/tokenA_falschfalschfalschfalsch",
        "/hooks/kurz",
        "/hooks/",
        f"/hooks/{TOKEN_A}/mehr",
        f"/hooks/{TOKEN_A[:-1]}",
        "/sonstwo",
        "/healthz",
    ],
)
def test_unbekanntes_token_oder_pfad_404_ohne_detail(bridge, sender, pfad):
    status, text, _ = anfrage(bridge, "POST", pfad, b'{"text":"x"}', JSON)
    assert (status, text) == (404, "Not Found")
    assert sender.aufrufe == []


def test_get_auf_hook_404(bridge):
    assert anfrage(bridge, "GET", f"/hooks/{TOKEN_A}")[0] == 404


@pytest.mark.parametrize("kopf", [{"Content-Type": "text/plain"}, {}])
def test_falscher_content_type_415(bridge, kopf):
    assert hook(bridge, {"text": "x"}, kopf=kopf)[0] == 415


def test_zu_gross_413(bridge, sender):
    body = json.dumps({"text": "x" * 70 * 1024}).encode()
    assert hook(bridge, body)[0] == 413
    assert sender.aufrufe == []


@pytest.mark.parametrize(
    "body",
    [b"{kaputt", b"\xff\xfe", b"[" * 60000, b"[]", b'"text"', b"{}", b'{"text": ""}'],
    ids=["kaputt", "kein-utf8", "tief-verschachtelt", "liste", "zeichenkette", "leer", "text-leer"],
)
def test_ungueltige_eingabe_400(bridge, sender, body):
    assert hook(bridge, body)[0] == 400
    assert sender.aufrufe == []


def test_ohne_content_length_411(bridge):
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\n"
        "Content-Type: application/json\r\n\r\n".encode(),
    )
    assert antwort.startswith(b"HTTP/1.0 411 ")


def test_chunked_411(bridge):
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n".encode(),
    )
    assert antwort.startswith(b"HTTP/1.0 411 ")


MEHRDEUTIG = {
    "zwei-verschiedene-laengen": "Content-Length: 12\r\nContent-Length: 99\r\n",
    "zwei-gleiche-laengen": "Content-Length: 12\r\nContent-Length: 12\r\n",
    "laenge-als-liste": "Content-Length: 12, 12\r\n",
    "laenge-mit-vorzeichen": "Content-Length: +12\r\n",
    "laenge-negativ": "Content-Length: -1\r\n",
    "laenge-hochgestellt": "Content-Length: ²\r\n",
    "laenge-mit-leerzeichen-innen": "Content-Length: 1 2\r\n",
    "laenge-hex": "Content-Length: 0x0c\r\n",
    "transfer-encoding-und-laenge": "Transfer-Encoding: chunked\r\nContent-Length: 12\r\n",
    "zwei-content-types": "Content-Length: 12\r\nContent-Type: text/plain\r\n",
    "leerzeichen-vor-doppelpunkt": "Content-Length : 12\r\n",
    "gefaltete-kopfzeile": "Content-Length: 12\r\nX-Gefaltet: a\r\n b\r\n",
}


@pytest.mark.parametrize("zusatz", MEHRDEUTIG.values(), ids=MEHRDEUTIG.keys())
@pytest.mark.parametrize("pfad", [f"/hooks/{TOKEN_A}", "/hooks/unbekannt", "/healthz"])
def test_mehrdeutiger_kopf_400_vor_dem_lesen_des_bodys(bridge, sender, protokoll, zusatz, pfad):
    """Ein Proxy davor könnte einen anderen Wert nehmen als die Bridge. Deshalb ``400``, und
    zwar sofort: Der angekündigte Body wird nie gesendet, die Bridge wartet nicht darauf."""
    beginn = time.monotonic()
    antwort = roh(
        bridge,
        f"POST {pfad} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n{zusatz}\r\n".encode(
            "latin-1"
        ),
    )
    assert antwort.startswith(b"HTTP/1.0 400 ")
    assert b"Connection: close" in antwort
    assert time.monotonic() - beginn < 3
    assert sender.aufrufe == []
    assert {"status": 400, "grund": "kopf"} in [
        r.felder for r in protokoll.records if r.getMessage() == "abgewiesen"
    ]
    assert not [r for r in protokoll.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("ziffern", ["1" * 19, "1" * 5000, "0" * 30 + "12"])
def test_lange_ziffernfolge_ohne_internen_fehler(bridge, sender, protokoll, ziffern):
    """``int()`` lehnt sehr lange Ziffernfolgen ab; das darf nicht als interner Fehler enden.
    Führende Nullen sind erlaubt (RFC 9110: 1*DIGIT)."""
    body = b'{"text":"x"}'
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        f"Content-Length: {ziffern}\r\n\r\n".encode()
        + (body if ziffern.endswith("12") else b""),
        schreiben_schliessen=True,
    )
    erwartet = b"HTTP/1.0 200 " if ziffern.endswith("12") else b"HTTP/1.0 413 "
    assert antwort.startswith(erwartet)
    assert not [r for r in protokoll.records if r.getMessage() == "interner Fehler"]


def test_transfer_encoding_ohne_laenge_bleibt_411_auch_ohne_token(bridge, sender):
    antwort = roh(
        bridge,
        b"POST /hooks/unbekannt HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n",
    )
    assert antwort.startswith(b"HTTP/1.0 411 ")
    assert sender.aufrufe == []


def test_genau_eine_anfrage_je_verbindung(bridge, sender):
    """Hinter der ersten Anfrage angehängte Bytes (etwa eine geschmuggelte zweite Anfrage)
    werden nie als Anfrage gelesen: Die Bridge antwortet einmal und schließt."""
    body = json.dumps({"text": "eins"}).encode()
    zweite = f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
    zweite += f"Content-Length: {len(body)}\r\n\r\n"
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
        + zweite.encode()
        + body,
        schreiben_schliessen=True,
    )
    assert antwort.count(b"HTTP/1.0 ") == 1
    assert len(sender.aufrufe) == 1


def test_body_kuerzer_als_angekuendigt_400(bridge):
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        'Content-Length: 100\r\n\r\n{"text":"x"}'.encode(),
        schreiben_schliessen=True,
    )
    assert antwort.startswith(b"HTTP/1.0 400 ")


def test_langsamer_absender_408(bridge, monkeypatch):
    monkeypatch.setattr(Handler, "timeout", 0.5)
    antwort = roh(
        bridge,
        f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
        'Content-Length: 100\r\n\r\n{"text":'.encode(),
    )
    assert antwort.startswith(b"HTTP/1.0 408 ")


def geschlossen(sock: socket.socket) -> bool:
    """Die Gegenseite hat die Verbindung ohne Antwort geschlossen."""
    try:
        return sock.recv(4096) == b""
    except ConnectionResetError, ConnectionAbortedError:
        return True


def test_lesefrist_gilt_auch_fuer_einen_tropfenden_body(bridge, monkeypatch):
    # Jede Pause bleibt weit unter dem Socket-Timeout; erst die Gesamtfrist greift.
    monkeypatch.setattr(server, "LESEFRIST_S", 0.5)
    beginn = time.monotonic()
    with socket.create_connection(("127.0.0.1", bridge.server_port), timeout=5) as s:
        s.sendall(
            f"POST /hooks/{TOKEN_A} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
            'Content-Length: 100\r\n\r\n{"te'.encode()
        )
        time.sleep(0.3)
        s.sendall(b'xt": "')
        antwort = s.recv(4096)
    assert antwort.startswith(b"HTTP/1.0 408 ")
    assert time.monotonic() - beginn < 3


def test_lesefrist_trennt_tropfenden_kopf_ohne_token(bridge, monkeypatch, sender):
    monkeypatch.setattr(server, "LESEFRIST_S", 0.5)
    beginn = time.monotonic()
    with socket.create_connection(("127.0.0.1", bridge.server_port), timeout=5) as s:
        try:
            for zeichen in b"GET /healthz HTTP/1.1\r\nX-Lang: " + b"x" * 200:
                s.sendall(bytes([zeichen]))
                time.sleep(0.02)
        except ConnectionResetError, ConnectionAbortedError, BrokenPipeError:
            pass
        assert geschlossen(s)
    assert time.monotonic() - beginn < 3
    assert sender.aufrufe == []


def test_ohne_token_wartet_die_bridge_nicht_auf_den_body(bridge):
    # Mit gültigem Token würde sie bis 1 MiB lesen, damit der Absender den Status sieht.
    beginn = time.monotonic()
    antwort = roh(bridge, b"POST /sonstwo HTTP/1.1\r\nHost: x\r\nContent-Length: 1000000\r\n\r\n")
    assert antwort.startswith(b"HTTP/1.0 404 ")
    assert time.monotonic() - beginn < 3


@pytest.fixture
def eng(konfig, sender, monkeypatch):
    """Bridge mit Platz für nur zwei offene Verbindungen."""
    monkeypatch.setattr(server, "MAX_VERBINDUNGEN", 2)
    bridge = BridgeServer(("127.0.0.1", 0), konfig, sender)
    threading.Thread(target=bridge.serve_forever, args=(0.05,), daemon=True).start()
    yield bridge
    bridge.shutdown()
    bridge.server_close()


def test_ueber_der_verbindungsgrenze_sofort_geschlossen(eng, protokoll):
    adresse = ("127.0.0.1", eng.server_port)
    # Zwei Verbindungen ohne Anfrage belegen beide Plätze; die Bridge nimmt der Reihe nach an.
    offen = [socket.create_connection(adresse, timeout=5) for _ in range(2)]
    try:
        with socket.create_connection(adresse, timeout=2) as dritte:
            assert geschlossen(dritte)
    finally:
        for s in offen:
            s.close()

    frist = time.monotonic() + 5
    while True:
        try:
            if anfrage(eng, "GET", "/healthz")[0] == 200:
                break
        except OSError, http.client.HTTPException:
            pass
        assert time.monotonic() < frist, "Plätze werden nicht wieder frei"
        time.sleep(0.05)
    abgewiesen = [r.felder for r in protokoll.records if r.getMessage() == "abgewiesen"]
    assert {"grund": "verbindungen", "anzahl": 1} in abgewiesen


def test_abgewiesene_verbindungen_hoechstens_eine_zeile_je_abstand(bridge, protokoll, monkeypatch):
    for _ in range(3):
        bridge._abweisung_melden()
    monkeypatch.setattr(server, "MELDEABSTAND_S", 0)
    bridge._abweisung_melden()
    abgewiesen = [r.felder for r in protokoll.records if r.getMessage() == "abgewiesen"]
    assert abgewiesen == [
        {"grund": "verbindungen", "anzahl": 1},
        {"grund": "verbindungen", "anzahl": 3},
    ]


@pytest.mark.parametrize(
    "anfrage_roh",
    [
        b"PUT /hooks/MARKE4711 HTTP/1.1\r\nHost: x\r\n\r\n",
        b"GET /MARKE4711 HTTP/9.9\r\n\r\n",
        b"MARKE4711\r\n\r\n",
    ],
)
def test_fehlerantworten_spiegeln_nichts_aus_der_anfrage(bridge, anfrage_roh):
    antwort = roh(bridge, anfrage_roh)
    assert antwort
    assert b"MARKE4711" not in antwort
    assert b"Python" not in antwort


class WartenderSender(FakeSender):
    """Hält jede Sendung an, bis der Test sie freigibt."""

    def __init__(self) -> None:
        super().__init__()
        self.angekommen = threading.Semaphore(0)
        self.freigabe = threading.Event()

    def senden(
        self, bubble: str, stuecke: list[tuple[str, str]], dringlichkeit: str = "standard"
    ) -> list[str]:
        self.angekommen.release()
        self.freigabe.wait(5)
        return super().senden(bubble, stuecke, dringlichkeit)


@pytest.fixture
def wartend(konfig, monkeypatch):
    monkeypatch.setattr(server, "MAX_GLEICHZEITIG", 2)
    sender = WartenderSender()
    bridge = BridgeServer(("127.0.0.1", 0), konfig, sender)
    threading.Thread(target=bridge.serve_forever, args=(0.05,), daemon=True).start()
    yield bridge, sender
    sender.freigabe.set()
    bridge.shutdown()
    bridge.server_close()


def test_ueber_der_obergrenze_sofort_503(wartend, protokoll):
    bridge, sender = wartend
    status: list[int] = []
    laufend = [
        threading.Thread(target=lambda: status.append(hook(bridge, {"text": "x"})[0]))
        for _ in range(2)
    ]
    for t in laufend:
        t.start()
    for _ in laufend:
        assert sender.angekommen.acquire(timeout=5)

    assert hook(bridge, {"text": "x"}) == (503, "Service Unavailable")
    assert anfrage(bridge, "GET", "/healthz")[0] == 200
    assert hook(bridge, {"text": "x"}, token="tokenA_falschfalschfalschfalsch")[0] == 404

    sender.freigabe.set()
    for t in laufend:
        t.join(5)
    assert status == [200, 200]
    assert hook(bridge, {"text": "x"})[0] == 200
    assert len(sender.aufrufe) == 3
    abgewiesen = [r.felder for r in protokoll.records if r.getMessage() == "abgewiesen"]
    assert {"route": 1, "status": 503, "grund": "ausgelastet"} in abgewiesen


# --- Rainbow-Fehler


@pytest.mark.parametrize(
    ("fehler", "status"),
    [
        (RainbowFehler("join: abgelehnt", 403, 403000), 502),
        (RainbowFehler("Rainbow nicht erreichbar"), 502),
        (RainbowUeberlastet("Nachricht: Ratenlimit", 429), 503),
        (LoginGesperrt("Login-Sperre aktiv, noch 900 s"), 503),
        (Zeitueberschreitung("Sendefrist überschritten"), 504),
    ],
)
def test_rainbow_fehler(bridge, sender, protokoll, fehler, status):
    sender.fehler = fehler
    assert hook(bridge, {"text": "x"})[0] == status
    felder = webhook_felder(protokoll)[0]
    assert felder["fehler"] == str(fehler)
    assert felder["gesendet"] == "0/1"
    assert "ursache" not in felder


def test_netz_ursache_steht_im_log(bridge, sender, protokoll):
    sender.fehler = RainbowFehler("Rainbow nicht erreichbar", ursache="proxy 403")
    assert hook(bridge, {"text": "x"})[0] == 502
    assert webhook_felder(protokoll)[0]["ursache"] == "proxy 403"


def test_teilweise_gesendet_steht_im_log(bridge, sender, protokoll):
    fehler = RainbowFehler("Nachricht: abgelehnt", 500)
    fehler.gesendet = ["msg1"]
    sender.fehler = fehler
    text = "\n".join("y" * 90 for _ in range(30))
    assert hook(bridge, {"text": text})[0] == 502
    felder = webhook_felder(protokoll)[0]
    assert felder["gesendet"] == "1/3"
    assert "nachrichten" not in felder
    assert felder["rainbow_status"] == 500
    assert "msg1" not in " ".join(str(getattr(r, "felder", "")) for r in protokoll.records)


def test_log_ohne_token_bubble_und_inhalt(bridge, sender, protokoll):
    hook(bridge, {"text": "Geheimer Alarmtext"})
    hook(bridge, {"text": "Geheimer Alarmtext"}, token="tokenA_falschfalschfalschfalsch")
    sender.fehler = RainbowFehler("join: abgelehnt", 403, 403000)
    hook(bridge, {"text": "Geheimer Alarmtext"})
    zeilen = " ".join(f"{r.getMessage()} {getattr(r, 'felder', '')}" for r in protokoll.records)
    assert "abgewiesen" in zeilen and "'nachrichten': 1" in zeilen
    # Auch auf Stufe DEBUG (protokoll) keine Rainbow-Nachrichten-IDs, nur ihre Anzahl.
    for verboten in (TOKEN_A, BUBBLE_A, "Alarmtext", "falschfalsch", "msg1"):
        assert verboten not in zeilen


# --- Grenzen für Anfragezeile und Kopf (vor der Tokenprüfung)

RAHMEN = b"GET /healthz HTTP/1.1\r\nHost: x\r\nX-Fuell: \r\n\r\n"


def kopf_mit_groesse(gesamt: int) -> bytes:
    """Vollständige Anfrage, deren Anfragezeile und Kopf zusammen genau ``gesamt`` Bytes haben."""
    return RAHMEN.replace(b"X-Fuell: ", b"X-Fuell: " + b"a" * (gesamt - len(RAHMEN)))


def test_kopf_genau_an_der_grenze(bridge):
    anfrage = kopf_mit_groesse(server.MAX_KOPF_BYTES)
    assert len(anfrage) == server.MAX_KOPF_BYTES
    assert roh(bridge, anfrage).startswith(b"HTTP/1.0 200 ")


def test_kopf_ein_byte_zu_gross_431(bridge, sender):
    assert roh(bridge, kopf_mit_groesse(server.MAX_KOPF_BYTES + 1)).startswith(b"HTTP/1.0 431 ")
    assert sender.aufrufe == []


def kopf_mit_zeilen(anzahl: int) -> bytes:
    zeilen = b"".join(f"X-Z{nr}: 1\r\n".encode() for nr in range(anzahl - 1))
    return b"GET /healthz HTTP/1.1\r\nHost: x\r\n" + zeilen + b"\r\n"


def test_kopfzeilen_genau_an_der_grenze(bridge):
    assert roh(bridge, kopf_mit_zeilen(server.MAX_KOPFZEILEN)).startswith(b"HTTP/1.0 200 ")


def test_eine_kopfzeile_zu_viel_431(bridge):
    assert roh(bridge, kopf_mit_zeilen(server.MAX_KOPFZEILEN + 1)).startswith(b"HTTP/1.0 431 ")


def unvollstaendig(server_, daten: bytes) -> bytes:
    """Schickt ``daten`` ohne Zeilenende und ohne zu schließen; liest bis zum Ende der Antwort."""
    with socket.create_connection(("127.0.0.1", server_.server_port), timeout=5) as s:
        s.sendall(daten)
        teile = []
        while teil := s.recv(4096):
            teile.append(teil)
    return b"".join(teile)


def test_zu_lange_anfragezeile_414_ohne_auf_das_zeilenende_zu_warten(bridge):
    # Genau ein Byte über der Grenze und ohne Zeilenende: Ohne Grenze läse http.server bis
    # 64 KiB weiter und wartete auf mehr, statt sofort zu antworten.
    anfrage = b"GET /" + b"a" * (server.MAX_KOPF_BYTES + 1 - 5)
    beginn = time.monotonic()
    assert unvollstaendig(bridge, anfrage).startswith(b"HTTP/1.0 414 ")
    assert time.monotonic() - beginn < 3


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Unter Windows können lokale Netzfilter unvollständige HTTP-Köpfe auf Loopback "
    "zurückhalten (auf dem Entwicklungsrechner beobachtet); läuft in der CI unter Linux",
)
def test_zu_lange_kopfzeile_431_ohne_auf_das_zeilenende_zu_warten(bridge):
    anfragezeile = b"GET /healthz HTTP/1.1\r\n"
    kopf = b"X-Gross: " + b"a" * (server.MAX_KOPF_BYTES + 1 - len(anfragezeile) - 9)
    beginn = time.monotonic()
    assert unvollstaendig(bridge, anfragezeile + kopf).startswith(b"HTTP/1.0 431 ")
    assert time.monotonic() - beginn < 3


def test_viele_zu_grosse_koepfe_gleichzeitig_bridge_bleibt_erreichbar(bridge):
    zu_gross = kopf_mit_groesse(server.MAX_KOPF_BYTES + 1)
    antworten: list[bytes] = []
    laufend = [
        threading.Thread(target=lambda: antworten.append(roh(bridge, zu_gross))) for _ in range(40)
    ]
    for t in laufend:
        t.start()
    for t in laufend:
        t.join(10)
    assert len(antworten) == 40
    assert all(a.startswith(b"HTTP/1.0 431 ") for a in antworten)
    assert anfrage(bridge, "GET", "/healthz")[0] == 200


# --- TLS


@pytest.fixture
def bridge_tls(konfig, sender, tls_dateien, tmp_path):
    # Eigene Kopie der Dateien, damit Tests sie austauschen können.
    for name in ("tls.crt", "tls.key"):
        shutil.copy(tls_dateien / "bridge" / name, tmp_path / name)
    shutil.copy(tls_dateien / "ca" / "ca.crt", tmp_path / "ca.crt")
    tls = Tls(str(tmp_path / "tls.crt"), str(tmp_path / "tls.key"))
    server_ = BridgeServer(("127.0.0.1", 0), konfig, sender, tls)
    server_.dateien = tmp_path
    threading.Thread(target=server_.serve_forever, args=(0.05,), daemon=True).start()
    yield server_
    server_.shutdown()
    server_.server_close()


def https(server_, ca: os.PathLike, methode="GET", pfad="/healthz", body=None, kopf=None):
    kontext = ssl.create_default_context(cafile=str(ca))
    verbindung = http.client.HTTPSConnection(
        "127.0.0.1", server_.server_port, context=kontext, timeout=5
    )
    try:
        verbindung.request(methode, pfad, body=body, headers=kopf or {})
        antwort = verbindung.getresponse()
        return antwort.status, antwort.read().decode()
    finally:
        verbindung.close()


def test_tls_healthz_und_webhook(bridge_tls, sender):
    ca = bridge_tls.dateien / "ca.crt"
    assert https(bridge_tls, ca) == (200, f"v{__version__}+abc1234")
    body = json.dumps({"text": "per TLS"}).encode()
    assert https(bridge_tls, ca, "POST", f"/hooks/{TOKEN_A}", body, JSON) == (200, "ok")
    assert sender.aufrufe == [(BUBBLE_A, [("per TLS", "per TLS")])]


def test_tls_kontext_ab_1_2_ohne_neuverhandlung(tls_dateien):
    bridge = tls_dateien / "bridge"
    kontext = tls_modul.kontext_laden(str(bridge / "tls.crt"), str(bridge / "tls.key"))
    assert kontext.minimum_version == ssl.TLSVersion.TLSv1_2
    assert kontext.options & ssl.OP_NO_RENEGOTIATION


def test_tls_kein_klartext(bridge_tls, protokoll):
    try:
        antwort = roh(bridge_tls, b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
    except ConnectionResetError, ConnectionAbortedError:
        antwort = b""  # zurückgesetzt statt geschlossen: ebenfalls keine Klartext-Antwort
    assert not antwort.startswith(b"HTTP/")
    frist = time.monotonic() + 5
    while not any(r.getMessage() == "abgewiesen" for r in protokoll.records):
        assert time.monotonic() < frist, "Abweisung nicht geloggt"
        time.sleep(0.05)
    abgewiesen = [r.felder for r in protokoll.records if r.getMessage() == "abgewiesen"]
    assert {"grund": "tls", "anzahl": 1} in abgewiesen


def test_tls_handshake_mit_gesamtfrist(bridge_tls, monkeypatch, sender):
    monkeypatch.setattr(server, "LESEFRIST_S", 0.5)
    beginn = time.monotonic()
    with socket.create_connection(("127.0.0.1", bridge_tls.server_port), timeout=5) as s:
        try:
            # Kopf eines TLS-Records (Handshake, 512 Bytes angekündigt), dann tröpfchenweise.
            s.sendall(b"\x16\x03\x01\x02\x00")
            for _ in range(200):
                s.sendall(b"\x00")
                time.sleep(0.02)
        except ConnectionResetError, ConnectionAbortedError, BrokenPipeError:
            pass
        assert geschlossen(s)
    assert time.monotonic() - beginn < 3
    assert sender.aufrufe == []


def test_tls_erneuertes_zertifikat_greift_ohne_neustart(bridge_tls, tmp_path_factory, protokoll):
    alt_ca = bridge_tls.dateien / "ca.crt"
    assert https(bridge_tls, alt_ca)[0] == 200
    neu = zertifikate(tmp_path_factory.mktemp("tls-neu"))
    for name in ("tls.key", "tls.crt"):
        shutil.copy(neu / "bridge" / name, bridge_tls.dateien / name)
    assert https(bridge_tls, neu / "ca" / "ca.crt")[0] == 200
    with pytest.raises(ssl.SSLCertVerificationError):
        https(bridge_tls, alt_ca)
    assert "TLS-Zertifikat neu geladen" in [r.getMessage() for r in protokoll.records]


def meldungen(protokoll, ereignis: str) -> list[logging.LogRecord]:
    return [r for r in protokoll.records if r.getMessage() == ereignis]


def austauschen(ziel, quelle) -> None:
    """Zertifikat und Schlüssel aus ``quelle/bridge`` nach ``ziel`` (erst Schlüssel, dann
    Zertifikat, wie bei einer nicht atomaren Rotation)."""
    for name in ("tls.key", "tls.crt"):
        shutil.copy(quelle / "bridge" / name, ziel / name)


def test_tls_kaputte_rotation_trennt_niemanden_und_die_reparatur_greift(
    bridge_tls, tmp_path_factory, protokoll
):
    alt_ca = bridge_tls.dateien / "ca.crt"
    (bridge_tls.dateien / "tls.crt").write_text("kein Zertifikat")
    # Das bisherige Zertifikat bleibt aktiv, der Fehler steht einmal im Log.
    assert https(bridge_tls, alt_ca)[0] == 200
    assert https(bridge_tls, alt_ca)[0] == 200
    fehler = meldungen(protokoll, "TLS-Zertifikat nicht ladbar")
    assert len(fehler) == 1 and fehler[0].levelno == logging.ERROR
    assert fehler[0].felder == {"art": "SSLError", "bisheriges": "bleibt aktiv"}
    # Später repariert: Der neue Dateistand wird sofort geladen.
    neu = zertifikate(tmp_path_factory.mktemp("tls-repariert"))
    austauschen(bridge_tls.dateien, neu)
    assert https(bridge_tls, neu / "ca" / "ca.crt")[0] == 200
    assert meldungen(protokoll, "TLS-Zertifikat neu geladen")[0].felder["gueltig_tage"] in (89, 90)


def test_tls_derselbe_dateistand_wird_nach_der_wartezeit_erneut_versucht(
    bridge_tls, monkeypatch, protokoll
):
    """Scheitert das Laden, ohne dass die Dateien kaputt sind (z. B. kurz nicht lesbar), darf
    der unveränderte Dateistand nicht für immer als erledigt gelten."""
    echt = tls_modul.kontext_laden
    versuche = []

    def einmal_scheitern(*dateien):
        versuche.append(dateien)
        if len(versuche) == 1:
            raise PermissionError("kurz nicht lesbar")
        return echt(*dateien)

    monkeypatch.setattr(tls_modul, "kontext_laden", einmal_scheitern)
    ca = bridge_tls.dateien / "ca.crt"
    inhalt = (bridge_tls.dateien / "tls.crt").read_bytes()
    (bridge_tls.dateien / "tls.crt").write_bytes(inhalt + b"\n")  # neuer Dateistand
    assert https(bridge_tls, ca)[0] == 200
    assert https(bridge_tls, ca)[0] == 200
    assert len(versuche) == 1  # innerhalb der Wartezeit kein neuer Versuch
    monkeypatch.setattr(tls_modul, "WIEDERHOLEN_S", 0)
    bridge_tls.tls._naechster_versuch = 0.0
    assert https(bridge_tls, ca)[0] == 200
    assert len(versuche) == 2
    assert meldungen(protokoll, "TLS-Zertifikat neu geladen")


def test_tls_waehrend_des_ladens_geaendert_wird_nicht_uebernommen(
    bridge_tls, monkeypatch, tmp_path_factory
):
    alt_ca = bridge_tls.dateien / "ca.crt"
    neu = zertifikate(tmp_path_factory.mktemp("tls-bewegt"))
    echt = tls_modul.kontext_laden
    laeufe = []

    def mittendrin_geaendert(*dateien):
        kontext = echt(*dateien)
        if not laeufe:
            # Während des ersten Ladens schreibt die Rotation weiter.
            austauschen(bridge_tls.dateien, neu)
        laeufe.append(1)
        return kontext

    monkeypatch.setattr(tls_modul, "kontext_laden", mittendrin_geaendert)
    (bridge_tls.dateien / "tls.crt").write_bytes((bridge_tls.dateien / "tls.crt").read_bytes())
    # Erste Verbindung: Ergebnis verworfen, das bisherige Zertifikat gilt noch.
    assert https(bridge_tls, alt_ca)[0] == 200
    # Nächste Verbindung: lädt den fertigen Stand.
    assert https(bridge_tls, neu / "ca" / "ca.crt")[0] == 200
    assert len(laeufe) == 2


def test_tls_schon_abgelaufenes_neues_zertifikat_ersetzt_das_gueltige_nicht(
    bridge_tls, monkeypatch, tmp_path_factory, protokoll
):
    alt_ca = bridge_tls.dateien / "ca.crt"
    neu = zertifikate(tmp_path_factory.mktemp("tls-abgelaufen"))
    # Das neue Zertifikat gilt (vorgestellt) schon nicht mehr; das bisherige noch 90 Tage.
    monkeypatch.setattr(tls_modul, "ablauf", lambda _datei: time.time() - 60)
    austauschen(bridge_tls.dateien, neu)
    assert https(bridge_tls, alt_ca)[0] == 200
    fehler = meldungen(protokoll, "TLS-Zertifikat nicht ladbar")
    assert fehler[0].felder == {"art": "ZertifikatAbgelaufen", "bisheriges": "bleibt aktiv"}
    assert not meldungen(protokoll, "TLS-Zertifikat neu geladen")


def test_tls_ohne_lesbaren_ablauf_kein_start_und_kein_wechsel(
    bridge_tls, tls_dateien, monkeypatch, tmp_path_factory, protokoll
):
    """Fail-closed: Fehlt der Decoder oder ist notAfter unlesbar, gilt das Zertifikat nicht."""
    alt_ca = bridge_tls.dateien / "ca.crt"
    monkeypatch.setattr(tls_modul, "ablauf", lambda _datei: None)
    with pytest.raises(tls_modul.AblaufUnbekannt):
        Tls(str(tls_dateien / "bridge" / "tls.crt"), str(tls_dateien / "bridge" / "tls.key"))
    austauschen(bridge_tls.dateien, zertifikate(tmp_path_factory.mktemp("tls-unlesbar")))
    assert https(bridge_tls, alt_ca)[0] == 200
    fehler = meldungen(protokoll, "TLS-Zertifikat nicht ladbar")
    assert fehler[0].felder == {"art": "AblaufUnbekannt", "bisheriges": "bleibt aktiv"}


def test_tls_ablauf_wird_aus_dem_zertifikat_gelesen(tls_dateien):
    bis = tls_modul.ablauf(str(tls_dateien / "bridge" / "tls.crt"))
    assert bis is not None
    assert 89 <= tls_modul.gueltig_tage(bis) <= 90


def test_tls_start_mit_abgelaufenem_zertifikat_scheitert(tls_dateien, monkeypatch):
    monkeypatch.setattr(tls_modul, "_jetzt", lambda: time.time() + 91 * 86400)
    with pytest.raises(tls_modul.ZertifikatAbgelaufen):
        Tls(str(tls_dateien / "bridge" / "tls.crt"), str(tls_dateien / "bridge" / "tls.key"))


def test_tls_abgelaufenes_bisheriges_zertifikat(
    bridge_tls, monkeypatch, tmp_path_factory, protokoll
):
    """Rotation gescheitert und das bisherige Zertifikat abgelaufen: keine Verbindung mehr mit
    dem abgelaufenen Zertifikat, Fehler im Log; nach der Reparatur geht es weiter."""
    alt_ca = bridge_tls.dateien / "ca.crt"
    (bridge_tls.dateien / "tls.crt").write_text("kein Zertifikat")
    assert https(bridge_tls, alt_ca)[0] == 200  # noch gültig: das bisherige bleibt
    monkeypatch.setattr(tls_modul, "_jetzt", lambda: time.time() + 91 * 86400)
    with pytest.raises((ConnectionError, ssl.SSLError, OSError)):
        https(bridge_tls, alt_ca)
    abgelaufen = meldungen(protokoll, "TLS-Zertifikat abgelaufen")
    assert len(abgelaufen) == 1 and abgelaufen[0].levelno == logging.ERROR
    assert anfrage_ueber_tls_scheitert_auch_ohne_pruefung(bridge_tls)
    # Repariert mit einem Zertifikat, das über den (vorgestellten) Zeitpunkt hinaus gilt.
    neu = zertifikate(tmp_path_factory.mktemp("tls-lang"), tage=400)
    austauschen(bridge_tls.dateien, neu)
    assert https(bridge_tls, neu / "ca" / "ca.crt")[0] == 200


def anfrage_ueber_tls_scheitert_auch_ohne_pruefung(server_) -> bool:
    """Auch ein Absender, der das Zertifikat nicht prüft (wie die Probes des Kubelets),
    bekommt mit abgelaufenem Zertifikat keine Antwort: Der Ausfall bleibt nicht unbemerkt."""
    kontext = ssl._create_unverified_context()
    try:
        with socket.create_connection(("127.0.0.1", server_.server_port), timeout=5) as roh_:
            with kontext.wrap_socket(roh_) as s:
                s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
                return not s.recv(100)
    except ConnectionError, ssl.SSLError, OSError:
        return True
