# SPDX-License-Identifier: MIT
import base64
import http.client
import json
import logging
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock
from urllib.parse import urlsplit

import pytest
from testdaten import APP_SECRET, BUBBLE_A, BUBBLE_B, JETZT, PASSWORT, NetzZugriff, jwt

from alertbridge import rainbow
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
AUFBAU = ["verbindung", "verbindungen", "join", "konversation"]


class Uhr:
    """Gefälschte monotone Uhr; ``wand`` liefert die passende Wanduhr für JWT-Abläufe."""

    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def wand(self) -> float:
        return JETZT + (self.t - 1000.0)


class EchteUhr:
    """Echte Zeit, für Tests, in denen Threads wirklich warten."""

    def __call__(self) -> float:
        return time.monotonic()

    def wand(self) -> float:
        return time.time()


class FakeRainbow:
    """Antwortet wie die genutzten Rainbow-Endpunkte. ``plan[schritt]`` enthält vorgegebene
    Antworten (Status, Daten) oder Ausnahmen, die der Reihe nach verbraucht werden.
    ``max_parallel`` zählt, wie viele Aufrufe höchstens gleichzeitig liefen."""

    def __init__(self, uhr) -> None:
        self.uhr = uhr
        self.aufrufe: list[dict] = []
        self.plan: dict[str, list] = {}
        self.token_laufzeit = 3600
        self.nachrichten = 0
        self.verzoegerung = 0.0
        self.max_parallel = 0
        self._aktiv = 0
        self._zaehler = threading.Lock()

    def schritte(self) -> list[str]:
        return [a["schritt"] for a in self.aufrufe]

    def __call__(self, methode, url, kopf, body, timeout):
        with self._zaehler:
            self._aktiv += 1
            self.max_parallel = max(self.max_parallel, self._aktiv)
        try:
            if self.verzoegerung:
                time.sleep(self.verzoegerung)
            return self._antworten(methode, urlsplit(url).path, url, kopf, body, timeout)
        finally:
            with self._zaehler:
                self._aktiv -= 1

    def _antworten(self, methode, pfad, url, kopf, body, timeout):
        schritt = self._schritt(methode, pfad)
        inhalt = json.loads(body) if body else None
        self.aufrufe.append(
            {
                "schritt": schritt,
                "methode": methode,
                "url": url,
                "kopf": kopf,
                "inhalt": inhalt,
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
        return self._standard(schritt, inhalt)

    @staticmethod
    def _schritt(methode: str, pfad: str) -> str:
        if pfad.endswith("/authentication/v1.0/login"):
            return "login"
        if pfad.endswith("/authentication/v1.0/renew"):
            return "renew"
        if pfad.endswith("/ucs/v1.0/connections"):
            return "verbindung" if methode == "POST" else "verbindungen"
        if pfad.endswith("/join"):
            return "join"
        if pfad.endswith("/conversations"):
            return "konversation"
        if pfad.endswith("/messages"):
            return "nachricht"
        if pfad.endswith("/enduser/v1.0/rooms"):
            return "bubbles"
        return f"unbekannt {methode} {pfad}"

    def _standard(self, schritt: str, inhalt: object = None):
        if schritt == "login":
            token = jwt(self.uhr.wand() + self.token_laufzeit)
            return 200, {"token": token, "loggedInUser": {"id": "nutzer1"}}
        if schritt == "renew":
            return 200, {"token": jwt(self.uhr.wand() + self.token_laufzeit)}
        if schritt == "bubbles":
            return 200, {"data": [{"id": BUBBLE_A, "name": "Alarme"}, {"id": BUBBLE_B}]}
        if schritt == "verbindung":
            return 201, {"data": {"id": "cnx1"}}
        if schritt == "verbindungen":
            return 200, {"data": [{"id": "cnx1", "callback_url": CALLBACK_PLATZHALTER}]}
        if schritt == "join":
            return 200, {"role": "member"}
        if schritt == "konversation":
            peer = inhalt["conversation"]["peer"] if isinstance(inhalt, dict) else BUBBLE_A
            return 201, {"data": {"id": "cv1" if peer == BUBBLE_A else "cv2", "peer": peer}}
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


def fehler(status: int):
    return status, {"errorCode": status, "errorDetailsCode": status * 1000 + 1}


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


# --- Bubbles beim Start


def test_bubbles_listet_id_und_name(rb, fake):
    assert rb.bubbles() == [(BUBBLE_A, "Alarme"), (BUBBLE_B, "")]
    assert fake.schritte() == ["login", "bubbles"]
    aufruf = fake.aufrufe[1]
    assert aufruf["methode"] == "GET"
    assert aufruf["url"] == (
        "https://rainbow.beispiel.invalid/api/rainbow/enduser/v1.0/rooms"
        "?userId=nutzer1&format=small&limit=100"
    )
    assert aufruf["kopf"]["Authorization"].startswith("Bearer ")


def test_sendung_nach_bubbles_nutzt_denselben_login(rb, fake):
    rb.bubbles()
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte() == ["login", "bubbles", *AUFBAU, "nachricht"]


def test_bubbles_nach_einer_sendung_ohne_nutzer_id_meldet_neu_an(rb, fake):
    fake.plan["login"] = [(200, {"token": jwt(fake.uhr.wand() + 3600)})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert rb.bubbles()[0] == (BUBBLE_A, "Alarme")
    assert fake.schritte().count("login") == 2


def test_bubbles_ohne_nutzer_id_im_login(rb, fake):
    fake.plan["login"] = [(200, {"token": jwt(fake.uhr.wand() + 3600)})]
    with pytest.raises(RainbowFehler, match="ohne Nutzer-ID"):
        rb.bubbles()
    assert fake.schritte() == ["login"]


def test_bubbles_abgelehnt_nennt_status_und_code(rb, fake):
    fake.plan["bubbles"] = [fehler(403)]
    with pytest.raises(RainbowFehler, match="Bubbles: abgelehnt") as e:
        rb.bubbles()
    assert (e.value.status, e.value.code) == (403, 403001)


def test_bubbles_ueberspringt_unbrauchbare_eintraege_und_kuerzt_namen(rb, fake):
    fake.plan["bubbles"] = [
        (200, {"data": ["x", {"name": "ohne ID"}, {"id": 7}, {"id": "b1", "name": "n" * 500}]})
    ]
    assert rb.bubbles() == [("b1", "n" * 200)]


def test_abgewiesener_login_bei_bubbles_zaehlt_fuer_die_sperre(rb, fake):
    fake.plan["login"] = [abgelehnt(), abgelehnt(), abgelehnt()]
    for _ in range(3):
        with pytest.raises(RainbowFehler, match="Login abgelehnt"):
            rb.bubbles()
    with pytest.raises(LoginGesperrt):
        rb.bubbles()
    assert fake.schritte() == ["login"] * 3


# --- Gehaltene Verbindung


def test_erste_sendung_baut_auf_und_sendet(rb, fake):
    assert rb.senden(BUBBLE_A, STUECKE) == ["msg1", "msg2"]
    assert fake.schritte() == ["login", *AUFBAU, "nachricht", "nachricht"]
    verbindung, verbindungen, join, konversation, nachricht = fake.aufrufe[1:6]
    assert verbindung["inhalt"] == {
        "connection": {"resource": "alertbridge", "callback_url": CALLBACK_PLATZHALTER}
    }
    assert verbindungen["methode"] == "GET"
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
        assert aufruf["methode"] == ("GET" if aufruf["schritt"] == "verbindungen" else "POST")
        assert aufruf["kopf"]["Authorization"].startswith("Bearer ")
        erwartet = "application/json" if aufruf["inhalt"] is not None else None
        assert aufruf["kopf"].get("Content-Type") == erwartet


@pytest.mark.parametrize(
    ("dringlichkeit", "urgency"),
    [("information", "low"), ("important", "middle"), ("emergency", "high")],
)
def test_dringlichkeit_setzt_urgency_in_jedem_stueck(rb, fake, dringlichkeit, urgency):
    rb.senden(BUBBLE_A, STUECKE, dringlichkeit)
    nachrichten = [a["inhalt"]["message"] for a in fake.aufrufe if a["schritt"] == "nachricht"]
    assert [n["urgency"] for n in nachrichten] == [urgency, urgency]


def test_standard_sendet_kein_urgency_feld(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1], "standard")
    rb.senden(BUBBLE_A, STUECKE[:1])
    nachrichten = [a["inhalt"]["message"] for a in fake.aufrufe if a["schritt"] == "nachricht"]
    assert all("urgency" not in n for n in nachrichten)


def test_dringlichkeiten_passen_zur_konfiguration():
    from alertbridge.config import DRINGLICHKEITEN

    assert tuple(rainbow.URGENCY) == DRINGLICHKEITEN


def test_folgende_sendungen_sind_nur_noch_nachrichten_und_nie_ein_loeschen(rb, fake):
    for _ in range(3):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte() == ["login", *AUFBAU, "nachricht", "nachricht", "nachricht"]
    assert all(a["methode"] != "DELETE" for a in fake.aufrufe)


def test_zweite_bubble_nutzt_dieselbe_verbindung(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_B, STUECKE[:1])
    rb.senden(BUBBLE_B, STUECKE[:1])
    assert fake.schritte()[6:] == ["join", "konversation", "nachricht", "nachricht"]
    assert fake.schritte().count("verbindung") == 1
    assert fake.aufrufe[6]["url"].endswith(f"/connections/cnx1/rooms/{BUBBLE_B}/join")
    assert fake.aufrufe[8]["url"].endswith("/connections/cnx1/conversations/cv2/messages")


def test_parallele_sendungen_laufen_nacheinander_ueber_eine_verbindung(rb, fake):
    fake.verzoegerung = 0.002
    fehlerliste: list[Exception] = []

    def senden():
        try:
            rb.senden(BUBBLE_A, STUECKE[:1])
        except Exception as e:  # pragma: no cover - nur zur Diagnose
            fehlerliste.append(e)

    faeden = [threading.Thread(target=senden) for _ in range(20)]
    for f in faeden:
        f.start()
    for f in faeden:
        f.join()
    assert fehlerliste == []
    schritte = fake.schritte()
    for schritt in ("login", "verbindung", "verbindungen", "join", "konversation"):
        assert schritte.count(schritt) == 1, schritt
    assert schritte.count("nachricht") == 20
    assert fake.max_parallel == 1


def test_wartezeit_auf_den_sendekanal_zaehlt_zur_frist(konfig, monkeypatch):
    monkeypatch.setattr(rainbow, "SENDEFRIST_S", 0.5)
    echt = EchteUhr()
    fake = FakeRainbow(echt)
    rb = Rainbow(konfig, transport=fake, uhr=echt, wanduhr=echt.wand)
    belegt = threading.Event()

    def haengt():
        belegt.set()
        time.sleep(1.0)
        return fake._standard("nachricht")

    fake.plan["nachricht"] = [haengt]
    erster = threading.Thread(target=lambda: rb.senden(BUBBLE_A, STUECKE[:1]))
    erster.start()
    assert belegt.wait(5)
    beginn = time.monotonic()
    with pytest.raises(Zeitueberschreitung, match="Sendekanal belegt"):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert time.monotonic() - beginn < 0.9
    erster.join()


def test_frist_wird_als_timeout_weitergegeben(rb, fake, uhr):
    def langsam():
        uhr.t += 4
        return 200, {"token": jwt(uhr.wand() + 3600)}

    fake.plan["login"] = [langsam]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.aufrufe[0]["timeout"] == SENDEFRIST_S
    assert fake.aufrufe[1]["timeout"] == SENDEFRIST_S - 4


def test_aufbau_loggt_die_anzahl_der_verbindungen(rb, fake, caplog):
    with caplog.at_level(logging.INFO, logger="alertbridge"):
        rb.senden(BUBBLE_A, STUECKE[:1])
    (eintrag,) = [r for r in caplog.records if r.getMessage() == "Verbindung aufgebaut"]
    assert eintrag.felder == {"verbindungen": 1}


def test_fehler_beim_zaehlen_stoert_das_senden_nicht(rb, fake, caplog):
    fake.plan["verbindungen"] = [fehler(500)]
    with caplog.at_level(logging.INFO, logger="alertbridge"):
        assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]
    (eintrag,) = [r for r in caplog.records if r.getMessage() == "Verbindung aufgebaut"]
    assert eintrag.felder == {"verbindungen": None}


# --- Neuaufbau der Verbindung


@pytest.mark.parametrize("status", [404, 500, 503])
def test_neuaufbau_bei_gestoerter_nachricht(rb, fake, status, caplog):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["nachricht"] = [fehler(status)]
    with caplog.at_level(logging.WARNING, logger="alertbridge"):
        assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg2"]
    assert fake.schritte()[6:] == ["nachricht", *AUFBAU, "nachricht"]
    (warnung,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnung.felder == {
        "schritt": "Nachricht",
        "rainbow_status": status,
        "rainbow_code": status * 1000 + 1,
    }


@pytest.mark.parametrize("schritt", ["join", "konversation", "verbindung"])
def test_neuaufbau_beim_ersten_aufbau(rb, fake, schritt):
    fake.plan[schritt] = [fehler(500)]
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]
    assert fake.schritte().count("verbindung") == 2
    assert fake.schritte()[-1] == "nachricht"


def test_neuaufbau_hoechstens_einmal_je_sendung(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["nachricht"] = [fehler(500), fehler(500)]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert (str(info.value), info.value.status, info.value.code) == (
        "Nachricht: abgelehnt",
        500,
        500001,
    )
    assert fake.schritte()[6:] == ["nachricht", *AUFBAU, "nachricht"]


def test_neuaufbau_setzt_mit_offenen_stuecken_fort(rb, fake):
    fake.plan["nachricht"] = [lambda: fake._standard("nachricht"), fehler(500)]
    assert rb.senden(BUBBLE_A, STUECKE) == ["msg1", "msg2"]
    gesendet = [a["inhalt"]["message"]["body"] for a in fake.aufrufe if a["schritt"] == "nachricht"]
    assert gesendet == ["eins", "(2/2) zwei", "(2/2) zwei"]


def test_nach_neuaufbau_wird_die_neue_verbindung_gehalten(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["nachricht"] = [fehler(404)]
    fake.plan["verbindung"] = [(201, {"data": {"id": "cnx2"}})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.aufrufe[-1]["url"].endswith("/connections/cnx2/conversations/cv1/messages")
    assert fake.schritte().count("verbindung") == 2


# --- JWT: wiederverwenden, erneuern, neu anmelden


def test_gueltiger_jwt_wird_wiederverwendet(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 1


def test_erneuern_bei_weniger_als_fuenf_minuten(rb, fake):
    fake.token_laufzeit = 299
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.token_laufzeit = 3600
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["renew", "nachricht"]
    assert fake.aufrufe[6]["kopf"]["Authorization"].startswith("Bearer ")


def test_hoechstzahl_erreicht_jwt_bis_kurz_vor_ablauf_nutzen(rb, fake, uhr):
    fake.plan["login"] = [(200, {"token": jwt(uhr.wand() + 200, gezaehlt=5, hoechstens=5)})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["nachricht"]
    uhr.t += 200 - SENDEFRIST_S
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[7:] == ["login", "nachricht"]
    assert "renew" not in fake.schritte()


def test_kurzlebiger_jwt_ohne_zaehler_fuehrt_nicht_zu_dauerlogins(rb, fake, uhr):
    nutzlast = base64.urlsafe_b64encode(json.dumps({"exp": uhr.wand() + 240}).encode())
    token = f"e30.{nutzlast.decode().rstrip('=')}.signatur"
    fake.plan["login"] = [(200, {"token": token})]
    for _ in range(5):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 1
    assert "renew" not in fake.schritte()


def test_neu_anmelden_wenn_abgelaufen(rb, fake, uhr):
    rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += 3601
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["login", "nachricht"]


def test_erneuern_fehlgeschlagen_jwt_weiter_nutzen(rb, fake):
    fake.token_laufzeit = 100
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["renew"] = [fehler(500)]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["renew", "nachricht"]


def test_erneuern_fehlgeschlagen_kurz_vor_ablauf_login(rb, fake, uhr):
    fake.token_laufzeit = 100
    rb.senden(BUBBLE_A, STUECKE[:1])
    uhr.t += 100 - SENDEFRIST_S
    fake.plan["renew"] = [fehler(500)]
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["renew", "login", "nachricht"]


def test_jwt_ohne_lesbaren_ablauf_wird_bis_401_genutzt(rb, fake):
    fake.plan["login"] = [(200, {"token": "kein.jwt"})]
    rb.senden(BUBBLE_A, STUECKE[:1])
    rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte().count("login") == 1
    assert jwt_nutzlast("kein.jwt") == {}


def test_s2s_401_meldet_einmal_neu_an_und_wiederholt(rb, fake):
    rb.senden(BUBBLE_A, STUECKE[:1])
    fake.plan["nachricht"] = [abgelehnt()]
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg2"]
    assert fake.schritte()[6:] == ["nachricht", "login", "nachricht"]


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
    fake.plan["nachricht"] = [abgelehnt(), abgelehnt()]
    with pytest.raises(RainbowFehler):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert fake.schritte()[6:] == ["nachricht", "login", "nachricht"]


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


@pytest.mark.parametrize("antwort", [fehler(500), RainbowFehler("nicht erreichbar")])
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
    for geheim in (PASSWORT, APP_SECRET, "bot@beispiel.invalid", BUBBLE_A, "eins", "cnx1"):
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
    fake.plan["nachricht"] = [lambda: fake._standard("nachricht"), fehler(400)]
    with pytest.raises(RainbowFehler) as info:
        rb.senden(BUBBLE_A, STUECKE)
    assert info.value.gesendet == ["msg1"]
    assert (info.value.status, info.value.code) == (400, 400001)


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
    assert fake.schritte().count("verbindung") == 1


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


def test_nach_einem_fehler_ist_der_sendekanal_wieder_frei(rb, fake):
    fake.plan["join"] = [(403, {"errorDetailsCode": 403000})]
    with pytest.raises(RainbowFehler):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert rb.senden(BUBBLE_A, STUECKE[:1]) == ["msg1"]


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


class _Troepfelnd(BaseHTTPRequestHandler):
    """Antwortet vollständigen Kopf, dann den Body Byte für Byte: Jede Pause bleibt weit
    unter dem Timeout, nur eine Gesamtfrist beendet das."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "200")
        self.end_headers()
        self.wfile.flush()
        try:
            for _ in range(200):
                self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass  # die Bridge hat die Verbindung beendet


@pytest.fixture
def troepfelnd():
    server = HTTPServer(("127.0.0.1", 0), _Troepfelnd)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_transport_gesamtfrist_gegen_troepfelnden_body(troepfelnd):
    beginn = time.monotonic()
    with pytest.raises(Zeitueberschreitung):
        urllib_transport("GET", troepfelnd + "/", {}, None, 0.5)
    assert time.monotonic() - beginn < 2  # ohne Gesamtfrist gut 10 s


@pytest.fixture
def tls_troepfelnd():
    """Nimmt TCP an und beantwortet den TLS-Handshake tröpfchenweise mit Unsinn."""
    lauscher = socket.create_server(("127.0.0.1", 0))
    fertig = threading.Event()

    def bedienen():
        lauscher.settimeout(5)
        try:
            verbindung, _ = lauscher.accept()
        except OSError:
            return
        with verbindung:
            try:
                verbindung.sendall(b"\x16\x03\x03\x02\x00")  # Handshake-Record, 512 Bytes
                for _ in range(200):
                    if fertig.is_set():
                        break
                    verbindung.sendall(b"\x00")
                    time.sleep(0.05)
            except OSError:
                pass

    threading.Thread(target=bedienen, daemon=True).start()
    yield f"https://127.0.0.1:{lauscher.getsockname()[1]}"
    fertig.set()
    lauscher.close()


def test_transport_gesamtfrist_gegen_troepfelnden_tls_handshake(tls_troepfelnd):
    beginn = time.monotonic()
    with pytest.raises(Zeitueberschreitung):
        urllib_transport("GET", tls_troepfelnd + "/", {}, None, 0.5)
    assert time.monotonic() - beginn < 2


def test_transport_gesamtfrist_gegen_langsame_namensaufloesung(lokal, monkeypatch):
    """getaddrinfo lässt sich nicht abbrechen; gewartet wird trotzdem nur bis zum Fristende."""
    echt = socket.getaddrinfo

    def langsam(*argumente, **kw):
        time.sleep(1.5)
        return echt(*argumente, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", langsam)
    url = lokal.replace("127.0.0.1", "localhost") + "/"
    beginn = time.monotonic()
    with pytest.raises(Zeitueberschreitung):
        urllib_transport("GET", url, {}, None, 0.3)
    assert time.monotonic() - beginn < 1.0


def test_dauerhaft_haengender_resolver_bindet_nur_wenige_threads(lokal, monkeypatch):
    """getaddrinfo hängt, bis der Test es freigibt: Jeder Aufruf endet in seiner Frist, und es
    laufen nie mehr als MAX_AUFLOESUNGEN Hilfsthreads; danach enden sie alle."""
    frei = threading.Event()
    echt = socket.getaddrinfo

    def haengt(*argumente, **kw):
        frei.wait(10)
        return echt(*argumente, **kw)

    monkeypatch.setattr(socket, "getaddrinfo", haengt)
    url = lokal.replace("127.0.0.1", "localhost") + "/"
    try:
        for _ in range(rainbow.MAX_AUFLOESUNGEN + 3):
            beginn = time.monotonic()
            with pytest.raises(Zeitueberschreitung):
                urllib_transport("GET", url, {}, None, 0.1)
            assert time.monotonic() - beginn < 1
        dns = [t for t in threading.enumerate() if t.name == "dns" and t.is_alive()]
        assert len(dns) <= rainbow.MAX_AUFLOESUNGEN
    finally:
        frei.set()
    for t in dns:
        t.join(5)
    assert not [t for t in threading.enumerate() if t.name == "dns" and t.is_alive()]
    # Danach sind alle Plätze wieder frei: ein normaler Aufruf gelingt.
    monkeypatch.setattr(socket, "getaddrinfo", echt)
    assert urllib_transport("GET", url, {}, None, 5)[0] == 200


@pytest.fixture
def troepfelnder_proxy():
    """Nimmt CONNECT an und antwortet Byte für Byte (ohne je fertig zu werden)."""
    lauscher = socket.create_server(("127.0.0.1", 0))
    fertig = threading.Event()

    def bedienen():
        lauscher.settimeout(5)
        try:
            verbindung, _ = lauscher.accept()
        except OSError:
            return
        with verbindung:
            try:
                verbindung.recv(4096)
                for zeichen in b"HTTP/1.1 200 Connection established" + b" " * 200:
                    if fertig.is_set():
                        break
                    verbindung.sendall(bytes([zeichen]))
                    time.sleep(0.05)
            except OSError:
                pass

    threading.Thread(target=bedienen, daemon=True).start()
    yield f"http://127.0.0.1:{lauscher.getsockname()[1]}"
    fertig.set()
    lauscher.close()


def test_transport_gesamtfrist_gegen_troepfelnden_proxy(troepfelnder_proxy, monkeypatch):
    """Über den Proxy (CONNECT): Der Zielname wird nicht lokal aufgelöst, die Frist gilt auch
    für den Tunnelaufbau."""
    monkeypatch.setattr(rainbow, "_PROXIES", {"https": troepfelnder_proxy})
    beginn = time.monotonic()
    with pytest.raises(Zeitueberschreitung):
        urllib_transport("GET", "https://rainbow.beispiel.invalid/", {}, None, 0.5)
    assert time.monotonic() - beginn < 2


def test_transport_raeumt_die_frist_auf(lokal):
    """Nach einem Aufruf läuft kein Timer der Frist weiter."""
    vorher = {t for t in threading.enumerate() if isinstance(t, threading.Timer)}
    for _ in range(5):
        urllib_transport("GET", lokal + "/", {}, None, 5)
    danach = {t for t in threading.enumerate() if isinstance(t, threading.Timer)} - vorher
    for t in danach:
        t.join(1)
    assert not [t for t in danach if t.is_alive()]


def test_rainbow_reicht_den_rest_der_sendefrist_als_gesamtfrist_weiter(konfig, troepfelnd):
    """Ende zu Ende: Ein tröpfelndes Gegenüber hält den Sendekanal nicht über die Sendefrist."""
    rb = Rainbow(konfig, transport=urllib_transport)
    rb._basis = troepfelnd  # nur im Test: lokaler Server ohne TLS
    beginn = time.monotonic()
    with mock.patch.object(rainbow, "SENDEFRIST_S", 0.8), pytest.raises(Zeitueberschreitung):
        rb.senden(BUBBLE_A, STUECKE[:1])
    assert time.monotonic() - beginn < 2.5


def test_transport_nicht_erreichbar():
    # Großzügiger Timeout: Windows wiederholt den Verbindungsaufbau zu geschlossenen Ports.
    with pytest.raises(RainbowFehler, match="nicht erreichbar") as info:
        urllib_transport("GET", "http://127.0.0.1:1/", {}, None, 10)
    assert info.value.ursache == "verbindung abgelehnt"


@pytest.mark.parametrize(
    ("ausnahme", "ursache"),
    [
        (urllib.error.URLError(socket.gaierror(-2, "Name or service not known")), "dns"),
        (
            urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
            "verbindung abgelehnt",
        ),
        (urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden")), "proxy 403"),
        (urllib.error.URLError(ssl.SSLCertVerificationError(1, "geheim.intern")), "zertifikat"),
        (urllib.error.URLError(ssl.SSLError(1, "wrong version number")), "tls"),
        (urllib.error.URLError(OSError(101, "Network is unreachable")), "OSError"),
        (http.client.RemoteDisconnected("geheim.intern"), "RemoteDisconnected"),
    ],
)
def test_netz_ursache_nennt_die_art_ohne_namen_und_adressen(ausnahme, ursache):
    assert rainbow.netz_ursache(ausnahme) == ursache


def test_zertifikatspruefung_standard_an_und_nur_ausdruecklich_aus(monkeypatch):
    assert rainbow._KONTEXT.verify_mode == ssl.CERT_REQUIRED and rainbow._KONTEXT.check_hostname
    monkeypatch.setattr(rainbow, "_KONTEXT", ssl.create_default_context())
    rainbow.zertifikatspruefung_abschalten()
    assert rainbow._KONTEXT.verify_mode == ssl.CERT_NONE and not rainbow._KONTEXT.check_hostname


PROXY_VARIABLEN = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")


@pytest.fixture
def proxy_umgebung(monkeypatch):
    """Nur die Umgebung zählt (unter Windows läse urllib sonst auch die Registry)."""
    for name in PROXY_VARIABLEN:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", urllib.request.getproxies_environment)
    return monkeypatch


def test_ohne_proxy(proxy_umgebung):
    assert "https" not in rainbow.proxies()
    assert rainbow.proxy_quelle() == "keiner"


def test_nur_http_proxy_gilt_auch_fuer_https(proxy_umgebung):
    proxy_umgebung.setenv("HTTP_PROXY", "http://proxy.beispiel.invalid:3128")
    assert rainbow.proxies()["https"] == "http://proxy.beispiel.invalid:3128"
    assert rainbow.proxy_quelle() == "HTTP-Proxy, auch für HTTPS"


def test_https_proxy_hat_vorrang(proxy_umgebung):
    proxy_umgebung.setenv("HTTP_PROXY", "http://alt.beispiel.invalid:3128")
    proxy_umgebung.setenv("HTTPS_PROXY", "http://neu.beispiel.invalid:3128")
    assert rainbow.proxies()["https"] == "http://neu.beispiel.invalid:3128"
    assert rainbow.proxy_quelle() == "HTTPS-Proxy"


def test_proxy_quelle_nennt_keine_zugangsdaten(proxy_umgebung):
    proxy_umgebung.setenv("HTTPS_PROXY", "http://nutzer:geheim@proxy.beispiel.invalid:3128")
    assert "geheim" not in rainbow.proxy_quelle()


def test_netzsperre_greift():
    with pytest.raises(NetzZugriff):
        urllib_transport("GET", "https://rainbow.beispiel.invalid/", {}, None, 2)
