# SPDX-License-Identifier: Apache-2.0
"""Gemeinsame Testdaten (frei erfunden, keine echten Werte)."""

import base64
import json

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
