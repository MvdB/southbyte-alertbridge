# SPDX-License-Identifier: MIT
"""Start: Konfiguration prüfen, TLS laden, HTTP-Server starten, bei SIGTERM/SIGINT geordnet
enden.

Beim Start ruft die Bridge Rainbow nicht auf; der erste Login folgt mit der ersten Sendung.
"""

import json
import logging
import signal
import ssl
import sys
import threading
from datetime import UTC, datetime

from alertbridge import config
from alertbridge.rainbow import Rainbow, proxy_quelle, zertifikatspruefung_abschalten
from alertbridge.server import BridgeServer
from alertbridge.tls import Tls, ZertifikatAbgelaufen, gueltig_tage

NACHLAUF_S = 10

log = logging.getLogger("alertbridge")


class JsonFormat(logging.Formatter):
    """Eine JSON-Zeile je Ereignis; Zusatzfelder kommen über ``extra={"felder": {...}}``."""

    def format(self, record: logging.LogRecord) -> str:
        zeile: dict[str, object] = {
            "zeit": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "stufe": record.levelname,
            "quelle": record.name,
            "ereignis": record.getMessage(),
        }
        zeile.update(getattr(record, "felder", {}))
        return json.dumps(zeile, ensure_ascii=False)


def logging_einrichten(stufe: str) -> None:
    ausgabe = logging.StreamHandler(sys.stdout)
    ausgabe.setFormatter(JsonFormat())
    log.handlers[:] = [ausgabe]
    log.setLevel(stufe)
    log.propagate = False


def main() -> int:
    logging_einrichten("INFO")
    try:
        konfig = config.laden()
    except config.KonfigFehler as e:
        log.error("Konfiguration ungültig", extra={"felder": {"fehler": str(e).split("; ")}})
        return 2
    log.setLevel(konfig.log_stufe)
    tls = None
    if not konfig.ohne_tls:
        try:
            tls = Tls(konfig.tls_zertifikat, konfig.tls_schluessel)
        except ZertifikatAbgelaufen:
            log.error("TLS-Zertifikat abgelaufen", extra={"felder": {"art": "abgelaufen"}})
            return 2
        except (OSError, ssl.SSLError) as e:
            # Nur die Art: Meldungen von OpenSSL können Pfade oder Dateiinhalte nennen.
            log.error("TLS-Zertifikat nicht ladbar", extra={"felder": {"art": type(e).__name__}})
            return 2
    if konfig.ohne_zertifikatspruefung:
        zertifikatspruefung_abschalten()
    try:
        server = BridgeServer((konfig.adresse, konfig.port), konfig, Rainbow(konfig), tls)
    except OSError as e:
        log.error(
            "Port nicht verfügbar", extra={"felder": {"port": konfig.port, "art": type(e).__name__}}
        )
        return 1

    ende = threading.Event()

    def signal_empfangen(nummer: int, _rahmen: object) -> None:
        log.info("Signal empfangen", extra={"felder": {"signal": signal.Signals(nummer).name}})
        ende.set()

    signal.signal(signal.SIGTERM, signal_empfangen)
    signal.signal(signal.SIGINT, signal_empfangen)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    log.info(
        "gestartet",
        extra={
            "felder": {
                "version": konfig.version,
                "port": konfig.port,
                "routen": len(konfig.routen),
                "rainbow_host": konfig.rainbow_host,
                "max_zeichen": konfig.max_zeichen,
                "proxy": proxy_quelle(),
                "tls": "aus" if tls is None else "an",
                **({} if tls is None else {"tls_gueltig_tage": gueltig_tage(tls.ablauf)}),
            }
        },
    )
    if tls is None:
        felder = {
            "grund": f"BRIDGE_OHNE_TLS={konfig.ohne_tls}",
            "adresse": konfig.adresse or "alle Schnittstellen",
        }
        log.warning("Eingang ohne TLS", extra={"felder": felder})
    if konfig.ohne_zertifikatspruefung:
        felder = {"grund": "RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG=ja"}
        log.warning("Rainbow ohne Zertifikatsprüfung", extra={"felder": felder})
    # Mit Zeitlimit warten, damit Signale auch unter Windows zeitnah ankommen.
    while not ende.wait(0.5):
        pass
    server.shutdown()
    leer = server.warten_bis_leer(NACHLAUF_S)
    server.server_close()
    log.info("beendet", extra={"felder": {"sendungen_abgebrochen": not leer}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
