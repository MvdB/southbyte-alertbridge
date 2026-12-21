# SPDX-License-Identifier: MIT
from pathlib import Path

import pytest
from testdaten import APP_SECRET, BUBBLE_A, BUBBLE_B, ENV, PASSWORT, TOKEN_A, TOKEN_B

from alertbridge import __version__, config
from alertbridge.config import KonfigFehler

PFLICHT = (
    "RAINBOW_HOST",
    "RAINBOW_APP_ID",
    "RAINBOW_APP_SECRET",
    "RAINBOW_LOGIN",
    "RAINBOW_PASSWORD",
    "BRIDGE_ROUTES",
)


def laden(**aenderungen: str) -> config.Konfig:
    return config.laden({**ENV, **aenderungen})


def fehler(**aenderungen: str) -> str:
    with pytest.raises(KonfigFehler) as info:
        laden(**aenderungen)
    return str(info.value)


def test_gueltige_konfiguration_mit_standardwerten():
    k = laden()
    assert k.rainbow_host == "rainbow.beispiel.invalid"
    assert [(r.nummer, r.token, r.bubble) for r in k.routen] == [
        (1, TOKEN_A, BUBBLE_A),
        (2, TOKEN_B, BUBBLE_B),
    ]
    assert (k.port, k.max_zeichen, k.sprache, k.log_stufe) == (8080, 1000, "de", "INFO")
    assert k.version == f"v{__version__}+abc1234"


def test_alle_fehlenden_pflichtvariablen_auf_einmal():
    with pytest.raises(KonfigFehler) as info:
        config.laden({})
    for name in PFLICHT:
        assert f"{name} fehlt" in str(info.value)


def test_platzhalter_aus_der_vorlage_gelten_als_fehlend():
    meldung = fehler(RAINBOW_APP_ID="<appId>", BRIDGE_ROUTES="<token1>=<bubbleId1>")
    assert "RAINBOW_APP_ID fehlt" in meldung
    assert "BRIDGE_ROUTES fehlt" in meldung


def test_env_example_ergibt_nur_fehlende_geheimnisse():
    """Die Vorlage selbst ist gültig formatiert; es fehlen nur die Platzhalter-Werte."""
    vorlage = Path(__file__).parent.parent / "env.example"
    env = {}
    for zeile in vorlage.read_text(encoding="utf-8").splitlines():
        if zeile and not zeile.startswith("#"):
            name, _, wert = zeile.partition("=")
            env[name] = wert
    with pytest.raises(KonfigFehler) as info:
        config.laden(env)
    assert str(info.value).split("; ") == [
        "RAINBOW_APP_ID fehlt",
        "RAINBOW_APP_SECRET fehlt",
        "RAINBOW_LOGIN fehlt",
        "RAINBOW_PASSWORD fehlt",
        "BRIDGE_ROUTES fehlt",
        "BRIDGE_TLS_CERT fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)",
        "BRIDGE_TLS_KEY fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)",
    ]


@pytest.mark.parametrize("wert", ['"Passwort1"', "'Passwort1'", "Passwort1 ", " Passwort1"])
def test_anfuehrungszeichen_und_randleerzeichen_ohne_wert_in_der_meldung(wert):
    meldung = fehler(RAINBOW_PASSWORD=wert)
    assert "RAINBOW_PASSWORD" in meldung
    assert PASSWORT not in meldung


@pytest.mark.parametrize("host", ["https://openrainbow.com", "openrainbow.com/api", "a b"])
def test_host_ohne_schema_und_pfad(host):
    assert "RAINBOW_HOST" in fehler(RAINBOW_HOST=host)


def test_host_mit_port_ist_erlaubt():
    assert laden(RAINBOW_HOST="127.0.0.1:8443").rainbow_host == "127.0.0.1:8443"


def test_login_ohne_doppelpunkt():
    assert "RAINBOW_LOGIN" in fehler(RAINBOW_LOGIN="bot:x@beispiel.invalid")


@pytest.mark.parametrize(
    ("routen", "erwartet"),
    [
        (f"{TOKEN_A}", "Eintrag 1: erwartet token=bubbleId"),
        (f"{TOKEN_A}={BUBBLE_A},kurz={BUBBLE_B}", "Eintrag 2: Token kürzer als 20"),
        (f"{TOKEN_A}={BUBBLE_A},{TOKEN_A}={BUBBLE_B}", "Eintrag 2: Token doppelt"),
        (f"{TOKEN_A}/x={BUBBLE_A}", "Eintrag 1: erwartet token=bubbleId"),
        (f"{TOKEN_A}=", "Eintrag 1: erwartet token=bubbleId"),
    ],
)
def test_routen_fehler_nennen_nur_die_position(routen, erwartet):
    meldung = fehler(BRIDGE_ROUTES=routen)
    assert erwartet in meldung
    assert TOKEN_A not in meldung and BUBBLE_A not in meldung


def test_dringlichkeit_je_route():
    k = laden(BRIDGE_ROUTES=f"{TOKEN_A}={BUBBLE_A}:Important,{TOKEN_B}={BUBBLE_B}:information")
    assert [(r.bubble, r.dringlichkeit) for r in k.routen] == [
        (BUBBLE_A, "important"),
        (BUBBLE_B, "information"),
    ]


@pytest.mark.parametrize("eintrag", [f"{TOKEN_A}={BUBBLE_A}", f"{TOKEN_A}={BUBBLE_A}:standard"])
def test_ohne_angabe_gilt_standard(eintrag):
    assert laden(BRIDGE_ROUTES=eintrag).routen[0].dringlichkeit == "standard"


@pytest.mark.parametrize("stufe", ["high", "middle", "wichtig", "important:x"])
def test_unbekannte_dringlichkeit(stufe):
    meldung = fehler(BRIDGE_ROUTES=f"{TOKEN_A}={BUBBLE_A}:{stufe}")
    assert (
        "Eintrag 1: Dringlichkeit muss standard, information, important, emergency sein" in meldung
    )
    assert TOKEN_A not in meldung and BUBBLE_A not in meldung


def test_dieselbe_bubble_fuer_mehrere_tokens():
    k = laden(BRIDGE_ROUTES=f"{TOKEN_A}={BUBBLE_A},{TOKEN_B}={BUBBLE_A}")
    assert {r.bubble for r in k.routen} == {BUBBLE_A}


@pytest.mark.parametrize("wert", ["99", "4001", "tausend", "-5"])
def test_max_zeichen_ausserhalb_der_grenzen(wert):
    assert "BRIDGE_MAX_CHARS muss eine Zahl von 100 bis 4000" in fehler(BRIDGE_MAX_CHARS=wert)


# „²“ hält str.isdigit() für eine Ziffer, int() nicht; arabisch-indische Ziffern nimmt int()
# an. Sehr lange Ziffernfolgen lehnt int() ab. Alles das ist ein Konfigurationsfehler, ohne
# Wert in der Meldung.
@pytest.mark.parametrize("name", ["BRIDGE_MAX_CHARS", "BRIDGE_PORT"])
@pytest.mark.parametrize("wert", ["²", "1²", "١٢٠", "1" * 5000, "+120"])
def test_zahlen_nur_aus_ascii_ziffern(name, wert):
    meldung = fehler(**{name: wert})
    assert f"{name} muss eine Zahl von" in meldung
    assert wert not in meldung


def test_zahl_mit_fuehrenden_nullen():
    assert laden(BRIDGE_MAX_CHARS="0120", BRIDGE_PORT="08080").max_zeichen == 120


def test_max_zeichen_obergrenze_4000():
    assert laden(BRIDGE_MAX_CHARS="4000").max_zeichen == 4000


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("BRIDGE_PORT", "0"),
        ("BRIDGE_PORT", "70000"),
        ("BRIDGE_LANG", "deutsch"),
        ("LOG_LEVEL", "laut"),
        ("GIT_COMMIT", "nicht-hex"),
    ],
)
def test_ungueltige_optionale_werte(name, wert):
    assert name in fehler(**{name: wert})


def test_log_stufe_ohne_rücksicht_auf_schreibweise():
    assert laden(LOG_LEVEL="debug").log_stufe == "DEBUG"


def test_ohne_commit_zeigt_die_version_unbekannt():
    env = {k: v for k, v in ENV.items() if k != "GIT_COMMIT"}
    assert config.laden(env).version == f"v{__version__}+unbekannt"


def test_repr_enthaelt_keine_geheimnisse():
    text = repr(laden())
    for geheim in (PASSWORT, APP_SECRET, TOKEN_A, BUBBLE_A, "bot@beispiel.invalid"):
        assert geheim not in text


# --- TLS für den Eingang


def ohne_tls_variablen(**werte: str) -> dict[str, str]:
    env = {k: v for k, v in ENV.items() if k != "BRIDGE_OHNE_TLS"}
    return {**env, **werte}


def test_ohne_zertifikat_startet_die_bridge_nicht():
    with pytest.raises(KonfigFehler) as info:
        config.laden(ohne_tls_variablen())
    assert str(info.value).split("; ") == [
        "BRIDGE_TLS_CERT fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)",
        "BRIDGE_TLS_KEY fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)",
    ]


def test_mit_zertifikat_und_schluessel():
    k = config.laden(
        ohne_tls_variablen(BRIDGE_TLS_CERT="/tls/tls.crt", BRIDGE_TLS_KEY="/tls/tls.key")
    )
    assert (k.tls_zertifikat, k.tls_schluessel, k.ohne_tls) == (
        "/tls/tls.crt",
        "/tls/tls.key",
        "",
    )
    assert k.adresse == ""


def test_nur_zertifikat_ohne_schluessel():
    with pytest.raises(KonfigFehler) as info:
        config.laden(ohne_tls_variablen(BRIDGE_TLS_CERT="/tls/tls.crt"))
    assert (
        str(info.value) == "BRIDGE_TLS_KEY fehlt (ohne TLS nur mit BRIDGE_OHNE_TLS=lokal oder mesh)"
    )


def test_ohne_tls_nur_ausdruecklich():
    for wert in ("ja", "nein", "true", "1", "Lokal", "MESH", "alle"):
        assert "BRIDGE_OHNE_TLS ist lokal, mesh oder nicht gesetzt" in fehler(BRIDGE_OHNE_TLS=wert)


def test_ohne_tls_lokal_lauscht_nur_auf_loopback():
    k = laden(BRIDGE_OHNE_TLS="lokal")
    assert (k.ohne_tls, k.adresse) == ("lokal", "127.0.0.1")


def test_ohne_tls_mesh_lauscht_auf_allen_schnittstellen():
    k = laden(BRIDGE_OHNE_TLS="mesh")
    assert (k.ohne_tls, k.adresse) == ("mesh", "")


def test_ohne_tls_und_zertifikat_widersprechen_sich():
    assert "widerspricht" in fehler(BRIDGE_TLS_CERT="/tls/tls.crt", BRIDGE_TLS_KEY="/tls/tls.key")


# --- Zertifikatsprüfung zu Rainbow


def test_zertifikatspruefung_ist_standard():
    assert laden().ohne_zertifikatspruefung is False


def test_ohne_zertifikatspruefung_nur_mit_ja():
    assert laden(RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG="ja").ohne_zertifikatspruefung is True
    for wert in ("Ja", "JA", "true", "1", "nein", "aus"):
        meldung = fehler(RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=wert)
        assert meldung == "RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG ist ja oder nicht gesetzt"
