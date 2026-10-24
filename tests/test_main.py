# SPDX-License-Identifier: Apache-2.0
"""Start als Prozess (``python -m alertbridge``): Konfigurationsfehler, Health-Check, SIGTERM."""

import http.client
import json
import logging
import os
import signal
import socket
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


def starten(port: int) -> subprocess.Popen:
    # Ein nicht erreichbarer Rainbow-Host: Jeder Rainbow-Aufruf beim Start fiele auf.
    env = umgebung(**{**ENV, "RAINBOW_HOST": "127.0.0.1:1", "BRIDGE_PORT": str(port)})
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
    (start,) = zeilen(ausgabe)
    assert start["ereignis"] == "gestartet"
    assert start["proxy"] in ("keiner", "HTTPS-Proxy", "HTTP-Proxy, auch für HTTPS")
    assert fehler == ""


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
    assert ereignisse == ["gestartet", "Signal empfangen", "beendet"]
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
