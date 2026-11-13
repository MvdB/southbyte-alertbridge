# SPDX-License-Identifier: MIT
"""Handler gegen einen gefälschten Rainbow-Client; der Server lauscht nur auf 127.0.0.1."""

import http.client
import json
import logging
import socket
import threading
import time

import pytest
from testdaten import BUBBLE_A, BUBBLE_B, ENV, TOKEN_A, TOKEN_B

from alertbridge import __version__, config, server
from alertbridge.rainbow import (
    LoginGesperrt,
    RainbowFehler,
    RainbowUeberlastet,
    Zeitueberschreitung,
)
from alertbridge.server import MAX_BODY, BridgeServer, Handler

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
        "nachrichten": ["msg1"],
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


def test_teilweise_gesendet_steht_im_log(bridge, sender, protokoll):
    fehler = RainbowFehler("Nachricht: abgelehnt", 500)
    fehler.gesendet = ["msg1"]
    sender.fehler = fehler
    text = "\n".join("y" * 90 for _ in range(30))
    assert hook(bridge, {"text": text})[0] == 502
    felder = webhook_felder(protokoll)[0]
    assert (felder["gesendet"], felder["nachrichten"]) == ("1/3", ["msg1"])
    assert felder["rainbow_status"] == 500


def test_log_ohne_token_bubble_und_inhalt(bridge, sender, protokoll):
    hook(bridge, {"text": "Geheimer Alarmtext"})
    hook(bridge, {"text": "Geheimer Alarmtext"}, token="tokenA_falschfalschfalschfalsch")
    sender.fehler = RainbowFehler("join: abgelehnt", 403, 403000)
    hook(bridge, {"text": "Geheimer Alarmtext"})
    zeilen = " ".join(f"{r.getMessage()} {getattr(r, 'felder', '')}" for r in protokoll.records)
    assert "msg1" in zeilen and "abgewiesen" in zeilen
    for verboten in (TOKEN_A, BUBBLE_A, "Alarmtext", "falschfalsch"):
        assert verboten not in zeilen
