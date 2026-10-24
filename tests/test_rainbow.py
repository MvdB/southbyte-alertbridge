# SPDX-License-Identifier: Apache-2.0
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import pytest
from testdaten import APP_SECRET, BUBBLE_A, JETZT, PASSWORT, NetzZugriff, jwt

from alertbridge.rainbow import (
    CALLBACK_PLATZHALTER,
    KONTO_SPERRE_S,
    SENDEFRIST_S,
    SPERRE_S,
    LoginGesperrt,
    Rainbow,
    RainbowFehler,
    RainbowUeberlastet,
    Zeitueberschreitung,
    app_auth,
    jwt_nutzlast,
    urllib_transport,
)

# Selbst gerechnet: SHA-256("Geheimnis" + "Passwort1") in Hex-Großbuchstaben, dann Basic.
APP_AUTH_BEISPIEL = (
    "Basic YmVpc3BpZWxhcHA6OUQxODFCMDdDQzk3MkQwNTczMEY4NTkwMzJFMUFERDNF"
    "QTk4MzUxQjFCRjg3Q0M0MjRCOTBCNjNFQzg5NDYyRQ=="
)
LOGIN_BASIC = "Basic Ym90QGJlaXNwaWVsLmludmFsaWQ6UGFzc3dvcnQx"  # bot@beispiel.invalid:Passwort1
STUECKE = [("**eins**", "eins"), ("(2/2) zwei", "(2/2) zwei")]


class Uhr:
    """Gefälschte monotone Uhr; ``wand`` liefert die passende Wanduhr für JWT-Abläufe."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def wand(self) -> float:
        return JETZT + (self.t - 1000.0)


class FakeRainbow:
    """Antwortet wie die genutzten Rainbow-Endpunkte. ``plan[schritt]`` enthält vorgegebene
    Antworten (Status, Daten) oder Ausnahmen, die der Reihe nach verbraucht werden."""

    def __init__(self, uhr: Uhr) -> None:
        self.uhr = uhr
        self.aufrufe: list[dict] = []
        self.plan: dict[str, list] = {}
        self.token_laufzeit = 3600
        self.nachrichten = 0

    def schritte(self) -> list[str]:
        return [a["schritt"] for a in self.aufrufe]

    def __call__(self, methode, url, kopf, body, timeout):
        pfad = urlsplit(url).path
        schritt = self._schritt(methode, pfad)
        self.aufrufe.append(
            {
                "schritt": schritt,
                "methode": methode,
                "url": url,
                "kopf": kopf,
                "inhalt": json.loads(body) if body else None,
                "timeout": timeout,
            }
        )
        if self.plan.get(schritt):
            antwort = self.plan[schritt].pop(0)
            if isinstance(antwort, Exception):
                raise antwort
            if callable(antwort):
                return antwort()
            return antwort
        return self._standard(schritt)

    @staticmethod
    def _schritt(methode: str, pfad: str) -> str:
        if pfad.endswith("/authentication/v1.0/login"):
            return "login"
        if pfad.endswith("/authentication/v1.0/renew"):
            return "renew"
        if methode == "POST" and pfad.endswith("/ucs/v1.0/connections"):
            return "verbindung"
        if pfad.endswith("/join"):
            return "join"
        if pfad.endswith("/conversations"):
            return "konversation"
        if pfad.endswith("/messages"):
            return "nachricht"
        return f"unbekannt {methode} {pfad}"

    def _standard(self, schritt: str):
        if schritt in ("login", "renew"):
            return 200, {"token": jwt(self.uhr.wand() + self.token_laufzeit)}
        if schritt == "verbindung":
            return 201, {"data": {"id": "cnx1", "resource": "s2s_1"}}
        if schritt == "join":
            return 200, {"role": "member"}
        if schritt == "konversation":
            return 201, {"data": {"id": "cv1", "peer": BUBBLE_A, "type": "room"}}
        if schritt == "nachricht":
            self.nachrichten += 1
            return 201, {"data": {"id": f"msg{self.nachrichten}"}}
        return 404, {"errorCode": 404}


@pytest.fixture
def uhr() -> Uhr:
    return Uhr()


@pytest.fixture
def fake(uhr) -> FakeRainbow:
    return FakeRainbow(uhr)


@pytest.fixture
def rb(konfig, fake, uhr) -> Rainbow:
    return Rainbow(konfig, transport=fake, uhr=uhr, wanduhr=uhr.wand)


def abgelehnt(code: int = 401500):
    return 401, {"errorCode": 401, "errorDetailsCode": code, "errorMsg": "Unauthorized"}


# --- Header


def test_app_auth_gegen_selbst_gerechnetes_beispiel():
    assert app_auth("beispielapp", APP_SECRET, PASSWORT) == APP_AUTH_BEISPIEL


def test_login_header(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    login = fake.aufrufe[0]
    assert login["methode"] == "GET"
    assert login["url"] == "https://rainbow.beispiel.invalid/api/rainbow/authentication/v1.0/login"
    assert login["kopf"]["Authorization"] == LOGIN_BASIC
    assert login["kopf"]["x-rainbow-app-auth"] == APP_AUTH_BEISPIEL
    assert login["kopf"]["Accept"] == "application/json"


# --- Ablauf „zustandslos“


def test_ablauf_reihenfolge_und_inhalte(rb, fake):
    assert rb.senden(BUBBLE_A, STUECKE) == ["msg1", "msg2"]
    assert fake.schritte() == [
        "login",
        "verbindung",
        "join",
        "konversation",
        "nachricht",
        "nachricht",
    ]
    verbindung, join, konversation, nachricht = fake.aufrufe[1:5]
    assert verbindung["inhalt"] == {
        "connection": {"resource": "alertbridge", "callback_url": CALLBACK_PLATZHALTER}
    }
    assert join["url"].endswith(f"/ucs/v1.0/connections/cnx1/rooms/{BUBBLE_A}/join")
    assert join["inhalt"] is None
    assert konversation["inhalt"] == {"conversation": {"type": "room", "peer": BUBBLE_A}}
    assert nachricht["url"].endswith("/ucs/v1.0/connections/cnx1/conversations/cv1/messages")
    assert nachricht["inhalt"] == {
        "message": {
            "body": "eins",
            "lang": "de",
            "contents": [{"type": "text/markdown", "data": "**eins**"}],
        }
    }
    for aufruf in fake.aufrufe[1:]:
        assert aufruf["methode"] == "POST"
        assert aufruf["kopf"]["Authorization"].startswith("Bearer ")
        erwartet = "application/json" if aufruf["inhalt"] is not None else None
        assert aufruf["kopf"].get("Content-Type") == erwartet


def test_jede_sendung_durchlaeuft_den_ganzen_ablauf_und_loescht_nie(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte() == [
        "login",
        *["verbindung", "join", "konversation", "nachricht"] * 2,
    ]
    assert all(a["methode"] != "DELETE" for a in fake.aufrufe)


def test_frist_wird_als_timeout_weitergegeben(rb, fake, uhr):
    def langsam():
        uhr.t += 4
        return 200, {"token": jwt(uhr.wand() + 3600)}

    fake.plan["login"] = [langsam]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.aufrufe[0]["timeout"] == SENDEFRIST_S
    assert fake.aufrufe[1]["timeout"] == SENDEFRIST_S - 4


# --- JWT: wiederverwenden, erneuern, neu anmelden


def test_gueltiger_jwt_wird_wiederverwendet(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 1


def test_erneuern_bei_weniger_als_fuenf_minuten(rb, fake, uhr):
    fake.token_laufzeit = 299
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.token_laufzeit = 3600
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[5] == "renew"
    assert fake.schritte().count("login") == 1
    assert fake.aufrufe[5]["kopf"]["Authorization"].startswith("Bearer ")


def test_neu_anmelden_statt_erneuern_wenn_hoechstzahl_erreicht(rb, fake, uhr):
    fake.plan["login"] = [(200, {"token": jwt(uhr.wand() + 200, gezaehlt=5, hoechstens=5)})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 2
    assert "renew" not in fake.schritte()


def test_neu_anmelden_wenn_abgelaufen(rb, fake, uhr):
    rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += 3601
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 2
    assert "renew" not in fake.schritte()


def test_erneuern_fehlgeschlagen_dann_login(rb, fake):
    fake.token_laufzeit = 100
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["renew"] = [(500, {"errorCode": 500})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[5:7] == ["renew", "login"]


def test_jwt_ohne_lesbaren_ablauf_wird_bis_401_genutzt(rb, fake):
    fake.plan["login"] = [(200, {"token": "kein.jwt"})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 1
    assert jwt_nutzlast("kein.jwt") == {}


def test_s2s_401_meldet_einmal_neu_an_und_wiederholt(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["verbindung"] = [abgelehnt()]
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg2"]
    assert fake.schritte()[5:] == [
        "verbindung",
        "login",
        "verbindung",
        "join",
        "konversation",
        "nachricht",
    ]


def test_s2s_401_mitten_im_senden_setzt_mit_offenen_stuecken_fort(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.nachrichten = 0
    fake.plan["nachricht"] = [lambda: fake._standard("nachricht"), abgelehnt()]
    assert rb.senden(BUBBLE_A, STUECKE) == ["msg1", "msg2"]
    gesendet = [a["inhalt"]["message"]["body"] for a in fake.aufrufe if a["schritt"] == "nachricht"]
    assert gesendet == ["eins", "eins", "(2/2) zwei", "(2/2) zwei"]
    assert fake.schritte().count("login") == 2


def test_hoechstens_ein_login_je_sendung(rb, fake):
    fake.plan["verbindung"] = [abgelehnt(), abgelehnt()]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert info.value.status == 401
    assert fake.schritte() == ["login", "verbindung"]


def test_zweites_401_nach_neuem_login_bricht_ab(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["verbindung"] = [abgelehnt(), abgelehnt()]
    with pytest.raises(RainbowFehler):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[5:] == ["verbindung", "login", "verbindung"]


# --- Login-Sperre


def test_drei_fehlschlaege_sperren_den_login_fuer_15_minuten(rb, fake, uhr):
    fake.plan["login"] = [abgelehnt(), abgelehnt(), abgelehnt()]
    for _ in range(3):
        with pytest.raises(RainbowFehler) as info:
            rb.senden(BUBBLE_A, STUECKE[:1])
        assert (info.value.status, info.value.code) == (401, 401500)
    with pytest.raises(LoginGesperrt):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte() == ["login"] * 3
    uhr.t += SPERRE_S - 1
    with pytest.raises(LoginGesperrt):
        rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += 2
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]
    assert fake.schritte().count("login") == 4


def test_nach_ablauf_der_sperre_sperrt_ein_weiterer_fehlschlag_sofort(rb, fake, uhr):
    fake.plan["login"] = [abgelehnt()] * 4
    for _ in range(3):
        with pytest.raises(RainbowFehler):
            rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += SPERRE_S + 1
    with pytest.raises(RainbowFehler):
        rb.senden(BUBBLE_A, STUECKE[:1])
    with pytest.raises(LoginGesperrt):
        rb.senden(BUBBLE_A, STUECKE[:1])


def test_kontosperre_401501_ruht_60_minuten(rb, fake, uhr):
    fake.plan["login"] = [abgelehnt(401501)]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert info.value.code == 401501
    uhr.t += SPERRE_S + 1
    with pytest.raises(LoginGesperrt):
        rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t = 1000.0 + KONTO_SPERRE_S + 1
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]
    assert fake.schritte().count("login") == 2


def test_erfolg_setzt_die_fehlversuche_zurueck(rb, fake, uhr):
    fake.plan["login"] = [abgelehnt(), abgelehnt()]
    for _ in range(2):
        with pytest.raises(RainbowFehler):
            rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += 3601
    fake.plan["login"] = [abgelehnt(), abgelehnt()]
    for _ in range(2):
        with pytest.raises(RainbowFehler):
            rb.senden(BUBBLE_A, STUECKE[:1])
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg2"]


@pytest.mark.parametrize("antwort", [(500, {"errorCode": 500}), RainbowFehler("nicht erreichbar")])
def test_server_und_netzfehler_beim_login_zaehlen_nicht(rb, fake, antwort):
    fake.plan["login"] = [antwort] * 3
    for _ in range(3):
        with pytest.raises(RainbowFehler):
            rb.senden(BUBBLE_A, STUECKE[:1])
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]


def test_login_fehler_loggt_keine_geheimnisse(rb, fake, caplog):
    fake.plan["login"] = [abgelehnt()]
    with caplog.at_level(logging.DEBUG, logger="alertbridge"), pytest.raises(RainbowFehler):
        rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    text = " ".join(f"{r.getMessage()} {getattr(r, 'felder', {})}" for r in caplog.records)
    assert "Login abgelehnt" in text
    for geheim in (PASSWORT, APP_SECRET, "bot@beispiel.invalid", BUBBLE_A, "eins"):
        assert geheim not in text


# --- Fehlerbilder beim Senden


def test_ratenlimit(rb, fake):
    fake.plan["join"] = [(429, {"errorCode": 429})]
    with pytest.raises(RainbowUeberlastet):
        rb.senden(BUBBLE_A, STUECKE[:1])


def test_ratenlimit_beim_login(rb, fake):
    fake.plan["login"] = [(429, None)]
    with pytest.raises(RainbowUeberlastet):
        rb.senden(BUBBLE_A, STUECKE[:1])


def test_teilweise_gesendet(rb, fake):
    fake.plan["nachricht"] = [
        lambda: fake._standard("nachricht"),
        (500, {"errorDetailsCode": 500001}),
    ]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE)
    assert info.value.gesendet == ["msg1"]
    assert (info.value.status, info.value.code) == (500, 500001)


@pytest.mark.parametrize("schritt", ["verbindung", "konversation", "nachricht"])
def test_antwort_ohne_id(rb, fake, schritt):
    fake.plan[schritt] = [(201, {"data": {}})]
    with pytest.raises(RainbowFehler, match="ohne ID"):
        rb.senden(BUBBLE_A, STUECKE[:1])


def test_join_abgelehnt(rb, fake):
    fake.plan["join"] = [(403, {"errorDetailsCode": 403000})]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert (str(info.value), info.value.status) == ("join: abgelehnt", 403)


def test_sendefrist(rb, fake, uhr):
    def haengt():
        uhr.t += SENDEFRIST_S + 1
        return fake._standard("join")

    fake.plan["join"] = [haengt]
    with pytest.raises(Zeitueberschreitung) as info:
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert info.value.gesendet == []
    assert fake.schritte()[-1] == "join"


def test_zeitueberschreitung_im_transport(rb, fake):
    fake.plan["nachricht"] = [Zeitueberschreitung("Rainbow antwortet nicht rechtzeitig")]
    with pytest.raises(Zeitueberschreitung):
        rb.senden(BUBBLE_A, STUECKE[:1])


def test_parallele_sendungen_melden_nur_einmal_an(rb, fake):
    fehler: list[Exception] = []

    def senden():
        try:
            rb.senden(BUBBLE_A, STUECKE[:1])
        except Exception as e:  # pragma: no cover - nur zur Diagnose
            fehler.append(e)

    faeden = [threading.Thread(target=senden) for _ in range(8)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert fehler == []
    assert fake.schritte().count("login") == 1
    assert fake.schritte().count("nachricht") == 8


# --- Echter Transport gegen einen lokalen Server (nur Loopback)


class _Lokal(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/umleitung":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/ziel")
            self.end_headers()
            return
        if self.path == "/langsam":
            time.sleep(1)
        status = 401 if self.path == "/abgelehnt" else 200
        roh = json.dumps({"errorDetailsCode": 401500} if status == 401 else {"ok": True}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(roh)))
        self.end_headers()
        self.wfile.write(roh)


@pytest.fixture
def lokal():
    server = HTTPServer(("127.0.0.1", 0), _Lokal)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_transport_liefert_status_und_json(lokal):
    assert urllib_transport("GET", lokal + "/", {}, None, 5) == (200, {"ok": True})
    assert urllib_transport("GET", lokal + "/abgelehnt", {}, None, 5) == (
        401,
        {"errorDetailsCode": 401500},
    )


def test_transport_folgt_keiner_weiterleitung(lokal):
    assert urllib_transport("GET", lokal + "/umleitung", {}, None, 5)[0] == 302


def test_transport_zeitueberschreitung(lokal):
    with pytest.raises(Zeitueberschreitung):
        urllib_transport("GET", lokal + "/langsam", {}, None, 0.2)


def test_transport_nicht_erreichbar():
    # Großzügiger Timeout: Windows wiederholt den Verbindungsaufbau zu geschlossenen Ports.
    with pytest.raises(RainbowFehler, match="nicht erreichbar"):
        urllib_transport("GET", "http://127.0.0.1:1/", {}, None, 10)


def test_netzsperre_greift():
    with pytest.raises(NetzZugriff):
        urllib_transport("GET", "https://rainbow.beispiel.invalid/", {}, None, 2)
