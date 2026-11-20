# SPDX-License-Identifier: MIT
"""Prüft, ob ein Schwachstellen-Scan überhaupt etwas aussagt, unabhängig von scan-action.

Grype scannt die SBOM. Ist sie leer oder unvollständig, stammt sie von der falschen Plattform
oder erkennt Grype die Distribution nicht, findet es nichts, und die Schwelle wäre grün,
ohne dass geprüft wurde (fail-open). Deshalb hier, je Plattform:
  - SBOM (CycloneDX): mindestens MIN_DEBIAN Debian-Pakete, jedes für die erwartete
    Architektur (oder „all“), dazu die sicherheitsrelevanten Pakete PFLICHT und das Python
    des Images;
  - SBOM (SPDX, optional): gültiges SPDX mit mindestens MIN_DEBIAN Paketen;
  - Grype-JSON: Distribution Debian in der erwarteten Hauptversion;
  - kein Fund ab der Schwelle (High, Critical), der nicht über .grype.yaml ausgenommen ist;
  - Ausgabe: Pakete, Funde je Schwere, angewandte Ausnahmen ab High (CVEs und Paketfunde).

Aufruf: python3 scan-pruefen.py <sbom.cdx.json> <grype.json> --arch <amd64|arm64>
        [--spdx <sbom.spdx.json>] [--debian 13] [--ausnahmen-nach <datei>]
Läuft mit dem Python des Runners (3.12): keine Syntax neuerer Versionen.
"""

import argparse
import json
import sys

MIN_DEBIAN = 30
SCHWELLE = ("Critical", "High")
# Fehlt eines davon, fehlen auch seine Funde (z. B. alle OpenSSL-CVEs ohne libssl3t64).
PFLICHT = ("libc6", "libssl3t64", "zlib1g")


def laden(pfad: str) -> dict:
    with open(pfad, encoding="utf-8") as f:
        daten = json.load(f)
    if not isinstance(daten, dict):
        raise ValueError("kein JSON-Objekt")
    return daten


def architektur(purl: str) -> str:
    for teil in purl.partition("?")[2].split("&"):
        if teil.startswith("arch="):
            return teil[5:]
    return ""


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # Meldungen mit Umlauten, auch unter Windows
    argumente = argparse.ArgumentParser()
    argumente.add_argument("sbom")
    argumente.add_argument("grype")
    argumente.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    argumente.add_argument("--spdx")
    argumente.add_argument("--debian", default="13")
    argumente.add_argument("--ausnahmen-nach", help="angewandte Ausnahmen ab High anhängen")
    a = argumente.parse_args()
    fehler = []
    try:
        sbom = laden(a.sbom)
        scan = laden(a.grype)
        spdx = laden(a.spdx) if a.spdx else None
    except (OSError, ValueError) as e:
        print(f"::error::Bericht fehlt oder ist kein JSON-Objekt: {type(e).__name__}")
        return 1

    purls = [k.get("purl", "") for k in sbom.get("components", []) if isinstance(k, dict)]
    debian = [p for p in purls if p.startswith("pkg:deb/debian/")]
    if len(debian) < MIN_DEBIAN:
        fehler.append(
            f"SBOM nennt nur {len(debian)} Debian-Pakete (erwartet mindestens {MIN_DEBIAN})"
        )
    fremd = sorted({architektur(p) or "ohne" for p in debian} - {a.arch, "all"})
    if fremd:
        fehler.append(f"SBOM enthält Debian-Pakete anderer Architektur: {', '.join(fremd)}")
    if debian and not any(architektur(p) == a.arch for p in debian):
        fehler.append(f"SBOM enthält kein Debian-Paket für {a.arch}")
    namen = {p.split("/", 2)[2].split("@", 1)[0] for p in debian}
    fehlend = [n for n in PFLICHT if n not in namen]
    if fehlend:
        fehler.append(f"SBOM ohne sicherheitsrelevante Pakete: {', '.join(fehlend)}")
    if not any(p.startswith("pkg:generic/python@") or "/python@" in p for p in purls):
        fehler.append("SBOM nennt kein Python")
    if spdx is not None:
        pakete = spdx.get("packages")
        if not str(spdx.get("spdxVersion", "")).startswith("SPDX-") or not isinstance(pakete, list):
            fehler.append("SPDX-Datei ohne spdxVersion oder packages")
        elif len(pakete) < MIN_DEBIAN:
            fehler.append(f"SPDX nennt nur {len(pakete)} Pakete")
        else:
            # Beide Stücklisten stammen vom selben Image: Jedes Debian-Paket der CycloneDX-SBOM
            # muss mit derselben Version auch in der SPDX-Datei stehen.
            cdx = {
                (k.get("name"), k.get("version"))
                for k in sbom.get("components", [])
                if isinstance(k, dict) and str(k.get("purl", "")).startswith("pkg:deb/debian/")
            }
            in_spdx = {(p.get("name"), p.get("versionInfo")) for p in pakete if isinstance(p, dict)}
            abweichend = cdx - in_spdx
            if abweichend:
                fehler.append(
                    f"SPDX und CycloneDX passen nicht zusammen: {len(abweichend)} Debian-Pakete "
                    "fehlen in der SPDX-Datei oder haben eine andere Version"
                )

    distro = scan.get("distro") or {}
    if distro.get("name") != "debian" or not str(distro.get("version", "")).startswith(a.debian):
        fehler.append(f"Grype erkennt nicht Debian {a.debian}: {distro.get('name')!r}")

    matches = scan.get("matches")
    if not isinstance(matches, list):
        fehler.append("Grype-JSON ohne matches")
        matches = []
    schwere: dict = {}
    for m in matches:
        s = m.get("vulnerability", {}).get("severity", "Unknown")
        schwere[s] = schwere.get(s, 0) + 1
    offen = sorted(
        {
            m["vulnerability"]["id"]
            for m in matches
            if m["vulnerability"].get("severity") in SCHWELLE
        }
    )
    if offen:
        fehler.append(f"Funde ab High ohne Ausnahme: {', '.join(offen)}")
    ausnahmen = sorted(
        {
            (
                m["vulnerability"]["id"],
                f"{m['artifact']['name']}@{m['artifact']['version']}",
                m["artifact"].get("type", "?"),
            )
            for m in scan.get("ignoredMatches") or []
            if m.get("vulnerability", {}).get("severity") in SCHWELLE
        }
    )
    cves = sorted({kennung for kennung, _, _ in ausnahmen})

    print(
        f"linux/{a.arch}: Pakete {len(purls)} (Debian {len(debian)}), Distribution "
        f"{distro.get('name')} {distro.get('version')}, Funde: "
        + (", ".join(f"{k} {v}" for k, v in sorted(schwere.items())) or "keine")
        + f", angewandte Ausnahmen ab High: {len(cves)} CVEs in {len(ausnahmen)} Paketfunden"
        + (f" ({', '.join(cves)})" if cves else "")
    )
    for f in fehler:
        print(f"::error::{f}")
    if a.ausnahmen_nach and not fehler:
        # Mit Plattform: Ein Paketfund auf amd64 und arm64 zählt im Release-Beleg zweimal.
        with open(a.ausnahmen_nach, "a", encoding="utf-8") as f:
            f.writelines(
                f"{kennung}\t{paket}\t{typ}\t{a.arch}\n" for kennung, paket, typ in ausnahmen
            )
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
