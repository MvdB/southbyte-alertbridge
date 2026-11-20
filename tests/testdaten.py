# SPDX-License-Identifier: MIT
"""Gemeinsame Testdaten (frei erfunden, keine echten Werte)."""

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

TOKEN_A = "tokenA_abcdefghijklmnopqrstuvwxyz"
TOKEN_B = "tokenB_abcdefghijklmnopqrstuvwxyz"
BUBBLE_A = "bubbleA0000000000000000a"
BUBBLE_B = "bubbleB0000000000000000b"
PASSWORT = "Passwort1"
APP_SECRET = "Geheimnis"

ENV = {
    "RAINBOW_HOST": "rainbow.beispiel.invalid",
    "RAINBOW_APP_ID": "beispielapp",
    "RAINBOW_APP_SECRET": APP_SECRET,
    "RAINBOW_LOGIN": "bot@beispiel.invalid",
    "RAINBOW_PASSWORD": PASSWORT,
    "BRIDGE_ROUTES": f"{TOKEN_A}={BUBBLE_A},{TOKEN_B}={BUBBLE_B}",
    "GIT_COMMIT": "abc1234",
    # Die meisten Tests prüfen den HTTP-Teil; TLS prüfen eigene Tests mit Zertifikat.
    "BRIDGE_OHNE_TLS": "lokal",
}

# Feste Wanduhr für JWT-Abläufe (Sekunden seit 1970).
JETZT = 1_800_000_000


class NetzZugriff(RuntimeError):
    """Ein Test hat versucht, eine Verbindung außerhalb von Loopback aufzubauen."""


def jwt(ablauf: float, gezaehlt: int = 0, hoechstens: int = 5) -> str:
    """Unsignierter Test-JWT mit dem Payload-Aufbau aus der Rainbow-Doku."""

    def teil(daten: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(daten).encode()).decode().rstrip("=")

    nutzlast = {"countRenewed": gezaehlt, "maxTokenRenew": hoechstens, "exp": int(ablauf)}
    return f"{teil({'alg': 'HS256'})}.{teil(nutzlast)}.signatur"


ZERTIFIKATSKRIPT = Path(__file__).resolve().parent.parent / "werkzeuge" / "tls_zertifikate.sh"


def zertifikate(ziel: Path, tage: int = 90) -> Path:
    """Interne Test-CA und Server-Zertifikat für localhost/127.0.0.1 (werkzeuge/), gültig
    ``tage`` Tage ab jetzt."""
    bash = shutil.which("bash")
    if bash is None or shutil.which("openssl") is None:
        pytest.skip("braucht bash und openssl")
    subprocess.run(
        [bash, str(ZERTIFIKATSKRIPT), str(ziel), "localhost", "127.0.0.1"],
        check=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "TAGE": str(tage)},
    )
    return ziel
