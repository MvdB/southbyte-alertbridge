# SPDX-License-Identifier: MIT
"""Start als Prozess (``python -m alertbridge``): Konfigurationsfehler, Health-Check, SIGTERM."""

import http.client
import json
import logging
import os
import signal
import socket
import ssl
import subprocess
import sys
import time

import pytest
from testdaten import ENV, PASSWORT

from alertbridge import __version__
from alertbridge.__main__ import JsonFormat


def umgebung(**werte: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("RAINBOW_", "BRIDGE_")) and k not in ("LOG_LEVEL", "GIT_COMMIT")
    }
    return {**env, "PYTHONUTF8": "1", **werte}


def freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def zeilen(ausgabe: str) -> list[dict]:
    return [json.loads(z) for z in ausgabe.splitlines() if z.strip()]


def starten(port: int, **zusatz: str) -> subprocess.Popen:
    # Ein nicht erreichbarer Rainbow-Host: Jeder Rainbow-Aufruf beim Start fiele auf.
    werte = {**ENV, "RAINBOW_HOST": "127.0.0.1:1", "BRIDGE_PORT": str(port), **zusatz}
    env = umgebung(**{k: v for k, v in werte.items() if v is not None})
    return subprocess.Popen(
        [sys.executable, "-m", "alertbridge"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def health(port: int, frist_s: float = 15) -> tuple[int, str]:
    ende = time.monotonic() + frist_s
    while True:
        try:
            verbindung = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            verbindung.request("GET", "/healthz")
            antwort = verbindung.getresponse()
            return antwort.status, antwort.read().decode()
        except OSError:
            if time.monotonic() > ende:
                raise
            time.sleep(0.1)


def test_start_mit_ungueltiger_konfiguration():
    ergebnis = subprocess.run(
        [sys.executable, "-m", "alertbridge"],
        env=umgebung(**{"RAINBOW_PASSWORD": f'"{PASSWORT}"'}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert ergebnis.returncode == 2
    (zeile,) = zeilen(ergebnis.stdout)
    assert zeile["stufe"] == "ERROR"
    assert zeile["ereignis"] == "Konfiguration ungültig"
    assert "RAINBOW_HOST fehlt" in zeile["fehler"]
    assert any(f.startswith("RAINBOW_PASSWORD steht in Anführungszeichen") for f in zeile["fehler"])
    assert PASSWORT not in ergebnis.stdout + ergebnis.stderr


def test_healthz_ohne_rainbow_aufruf_beim_start():
    port = freier_port()
    prozess = starten(port)
    try:
        assert health(port) == (200, f"v{__version__}+abc1234")
    finally:
        prozess.kill()
        ausgabe, fehler = prozess.communicate(timeout=10)
    start, ohne_tls = zeilen(ausgabe)
    assert start["ereignis"] == "gestartet"
    assert start["proxy"] in ("keiner", "HTTPS-Proxy", "HTTP-Proxy, auch für HTTPS")
    assert start["tls"] == "aus"
    assert (ohne_tls["ereignis"], ohne_tls["stufe"]) == ("Eingang ohne TLS", "WARNING")
    # Ohne TLS für die Entwicklung: nur Loopback, nicht alle Schnittstellen.
    assert ohne_tls["adresse"] == "127.0.0.1"
    assert ohne_tls["grund"] == "BRIDGE_OHNE_TLS=lokal"
    assert fehler == ""


def test_start_ohne_zertifikatspruefung_warnt():
    port = freier_port()
    prozess = starten(port, RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG="ja")
    try:
        assert health(port)[0] == 200
    finally:
        prozess.kill()
        ausgabe, _ = prozess.communicate(timeout=10)
    warnung = zeilen(ausgabe)[-1]
    assert (warnung["ereignis"], warnung["stufe"]) == ("Rainbow ohne Zertifikatsprüfung", "WARNING")
    assert warnung["grund"] == "RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja"


def test_start_mit_tls(tls_dateien):
    port = freier_port()
    prozess = starten(
        port,
        BRIDGE_OHNE_TLS=None,
        BRIDGE_TLS_CERT=str(tls_dateien / "bridge" / "tls.crt"),
        BRIDGE_TLS_KEY=str(tls_dateien / "bridge" / "tls.key"),
    )
    kontext = ssl.create_default_context(cafile=str(tls_dateien / "ca" / "ca.crt"))
    try:
        ende = time.monotonic() + 15
        while True:
            try:
                verbindung = http.client.HTTPSConnection(
                    "127.0.0.1", port, context=kontext, timeout=2
                )
                verbindung.request("GET", "/healthz")
                antwort = verbindung.getresponse()
                assert (antwort.status, antwort.read().decode()) == (200, f"v{__version__}+abc1234")
                break
            except ConnectionRefusedError:
                assert time.monotonic() < ende
                time.sleep(0.1)
    finally:
        prozess.kill()
        ausgabe, fehler = prozess.communicate(timeout=10)
    (start,) = zeilen(ausgabe)
    assert (start["ereignis"], start["tls"]) == ("gestartet", "an")
    assert 89 <= start["tls_gueltig_tage"] <= 90
    assert fehler == ""


@pytest.fixture
def logger_zuruecksetzen():
    """main() richtet den Logger ``alertbridge`` neu ein; danach wieder wie vorher, sonst
    sähe caplog in späteren Tests nichts mehr."""
    log = logging.getLogger("alertbridge")
    vorher = (list(log.handlers), log.propagate, log.level)
    yield
    log.handlers[:], log.propagate = vorher[0], vorher[1]
    log.setLevel(vorher[2])


def test_start_mit_abgelaufenem_zertifikat_endet_mit_exit_2(
    tls_dateien, monkeypatch, capsys, logger_zuruecksetzen
):
    """Im Prozess, mit vorgestellter Uhr: Ein abgelaufenes Zertifikat nimmt die Bridge nicht."""
    from alertbridge import __main__ as haupt
    from alertbridge import tls as tls_modul

    for name, wert in {**ENV, "RAINBOW_HOST": "127.0.0.1:1"}.items():
        monkeypatch.setenv(name, wert)
    monkeypatch.delenv("BRIDGE_OHNE_TLS")
    monkeypatch.setenv("BRIDGE_TLS_CERT", str(tls_dateien / "bridge" / "tls.crt"))
    monkeypatch.setenv("BRIDGE_TLS_KEY", str(tls_dateien / "bridge" / "tls.key"))
    monkeypatch.setattr(tls_modul, "_jetzt", lambda: time.time() + 91 * 86400)
    assert haupt.main() == 2
    (zeile,) = zeilen(capsys.readouterr().out)
    assert (zeile["ereignis"], zeile["stufe"]) == ("TLS-Zertifikat abgelaufen", "ERROR")
    assert str(tls_dateien) not in json.dumps(zeile)


def test_start_bricht_ab_wenn_das_zertifikat_fehlt(tmp_path):
    fehlt = tmp_path / "geheimer-ordnername" / "tls.crt"
    ergebnis = subprocess.run(
        [sys.executable, "-m", "alertbridge"],
        env=umgebung(
            **{
                **{k: v for k, v in ENV.items() if k != "BRIDGE_OHNE_TLS"},
                "BRIDGE_TLS_CERT": str(fehlt),
                "BRIDGE_TLS_KEY": str(fehlt),
            }
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert ergebnis.returncode == 2
    (zeile,) = zeilen(ergebnis.stdout)
    assert (zeile["ereignis"], zeile["art"]) == ("TLS-Zertifikat nicht ladbar", "FileNotFoundError")
    assert "geheimer-ordnername" not in ergebnis.stdout + ergebnis.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM gibt es unter Windows nicht")
def test_sigterm_beendet_geordnet():
    port = freier_port()
    prozess = starten(port)
    try:
        assert health(port)[0] == 200
        prozess.send_signal(signal.SIGTERM)
        ausgabe, fehler = prozess.communicate(timeout=15)
    finally:
        prozess.kill()
    assert prozess.returncode == 0
    ereignisse = [z["ereignis"] for z in zeilen(ausgabe)]
    assert ereignisse == ["gestartet", "Eingang ohne TLS", "Signal empfangen", "beendet"]
    assert fehler == ""


def test_json_format():
    eintrag = logging.LogRecord(
        "alertbridge.server", logging.INFO, __file__, 1, "Webhook", None, None
    )
    eintrag.felder = {"route": 1, "status": 200}
    zeile = json.loads(JsonFormat().format(eintrag))
    assert (zeile["stufe"], zeile["quelle"], zeile["ereignis"]) == (
        "INFO",
        "alertbridge.server",
        "Webhook",
    )
    assert (zeile["route"], zeile["status"]) == (1, 200)
    assert zeile["zeit"].endswith("+00:00")
