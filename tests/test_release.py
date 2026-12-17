# SPDX-License-Identifier: MIT
"""Release-Gate gegen Stubs (nichts geht ins Netz): Prüfung der Scan-Berichte
(.github/skripte/scan-pruefen.py), Anlegen des Releases (release-anlegen.sh) und Prüfung eines
Overlays auf zusammengehörige Basis und Image (werkzeuge/overlay_pruefen.sh)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parent.parent
SKRIPTE = WURZEL / ".github" / "skripte"
BASH = shutil.which("bash")
COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab" * 32

pytestmark = pytest.mark.skipif(BASH is None, reason="braucht bash")


PFLICHT = ("libc6", "libssl3t64", "zlib1g")


def debian_pakete(debian: int = 40, ohne: str = "") -> list[tuple[str, str]]:
    namen = [n for n in PFLICHT if n != ohne] + [f"paket{i}" for i in range(debian - 3)]
    return [(n, "1.0-1") for n in namen[:debian]] + [("tzdata", "2026a-1")]


def sbom(debian: int = 40, python: bool = True, arch: str = "amd64", ohne: str = "") -> dict:
    komponenten = [
        {
            "name": name,
            "version": version,
            "purl": f"pkg:deb/debian/{name}@{version}?arch="
            + ("all" if name == "tzdata" else arch)
            + "&distro=debian-13",
        }
        for name, version in debian_pakete(debian, ohne)
    ]
    if python:
        komponenten.append(
            {"name": "python", "version": "3.14.10", "purl": "pkg:generic/python@3.14.10"}
        )
    return {"bomFormat": "CycloneDX", "components": komponenten}


def spdx(pakete=None) -> dict:
    """SPDX zu sbom(): dieselben Debian-Pakete mit denselben Versionen."""
    eintraege = [{"name": n, "versionInfo": v} for n, v in (pakete or debian_pakete())]
    return {"spdxVersion": "SPDX-2.3", "packages": eintraege}


def scan(matches=(), ausnahmen=(), distro=("debian", "13")) -> dict:
    def fund(kennung, schwere, paket="libssl3t64"):
        return {
            "vulnerability": {"id": kennung, "severity": schwere},
            "artifact": {"name": paket, "version": "1.0-1", "type": "deb"},
        }

    return {
        "distro": {"name": distro[0], "version": distro[1]},
        "matches": [fund(*m) for m in matches],
        **({"ignoredMatches": [fund(*m) for m in ausnahmen]} if ausnahmen else {}),
    }


def schreiben(pfad: Path, daten) -> Path:
    pfad.write_text(json.dumps(daten) if not isinstance(daten, str) else daten, encoding="utf-8")
    return pfad


def scan_pruefen(tmp_path, sbom_daten, scan_daten, *zusatz) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            sys.executable,
            str(SKRIPTE / "scan-pruefen.py"),
            str(schreiben(tmp_path / "sbom.cdx.json", sbom_daten)),
            str(schreiben(tmp_path / "grype.json", scan_daten)),
            *(zusatz or ("--arch", "amd64")),
        ],
        capture_output=True,
        encoding="utf-8",
    )


# --- scan-pruefen.py: Ein grüner Scan muss etwas aussagen


def test_vollstaendiger_scan_ohne_offene_funde(tmp_path):
    ausnahmen = [("CVE-2", "High"), ("CVE-2", "High", "openssl"), ("CVE-3", "Low")]
    lauf = scan_pruefen(tmp_path, sbom(), scan([("CVE-1", "Medium")], ausnahmen))
    assert lauf.returncode == 0, lauf.stdout
    assert "Debian 41" in lauf.stdout and "Medium 1" in lauf.stdout
    assert "angewandte Ausnahmen ab High: 1 CVEs in 2 Paketfunden (CVE-2)" in lauf.stdout


@pytest.mark.parametrize(
    ("sbom_daten", "scan_daten", "meldung"),
    [
        (sbom(debian=0), scan(), "nur 1 Debian-Pakete"),
        ({"components": []}, scan(), "nur 0 Debian-Pakete"),
        (sbom(python=False), scan(), "kein Python"),
        (sbom(arch="arm64"), scan(), "anderer Architektur: arm64"),
        (sbom(ohne="libssl3t64"), scan(), "ohne sicherheitsrelevante Pakete: libssl3t64"),
        (sbom(), scan(distro=("", "")), "erkennt nicht Debian 13"),
        (sbom(), scan(distro=("debian", "12")), "erkennt nicht Debian 13"),
        (sbom(), {"distro": {"name": "debian", "version": "13"}}, "ohne matches"),
        (sbom(), scan([("CVE-9", "High"), ("CVE-8", "Critical")]), "CVE-8, CVE-9"),
    ],
    ids=[
        "ohne-debian",
        "leere-sbom",
        "ohne-python",
        "falsche-plattform",
        "ohne-libssl",
        "ohne-distro",
        "falsches-debian",
        "ohne-matches",
        "offene-funde",
    ],
)
def test_aussageloser_oder_roter_scan_scheitert(tmp_path, sbom_daten, scan_daten, meldung):
    lauf = scan_pruefen(tmp_path, sbom_daten, scan_daten)
    assert lauf.returncode == 1
    assert meldung in lauf.stdout


def test_ausgefallenes_openssl_paket_versteckt_keine_funde(tmp_path):
    """Fehlt libssl3t64 in der SBOM, fehlen auch alle OpenSSL-Funde; das darf nicht grün sein."""
    lauf = scan_pruefen(tmp_path, sbom(ohne="libssl3t64"), scan())
    assert lauf.returncode == 1


@pytest.mark.parametrize(
    "spdx_daten",
    [
        {"spdxVersion": "SPDX-2.3"},
        spdx(debian_pakete()[:3]),
        {"packages": []},
        [],
        spdx(debian_pakete()[1:] + [("paketX", "1.0-1")]),
        spdx([(n, "9.9-9" if n == "libssl3t64" else v) for n, v in debian_pakete()]),
    ],
    ids=[
        "ohne-pakete",
        "zu-wenige",
        "ohne-version",
        "kein-objekt",
        "anderes-paket",
        "andere-version",
    ],
)
def test_aussagelose_oder_fremde_spdx_scheitert(tmp_path, spdx_daten):
    datei = schreiben(tmp_path / "sbom.spdx.json", spdx_daten)
    lauf = scan_pruefen(tmp_path, sbom(), scan(), "--arch", "amd64", "--spdx", str(datei))
    assert lauf.returncode == 1


def test_passende_spdx(tmp_path):
    datei = schreiben(tmp_path / "sbom.spdx.json", spdx())
    lauf = scan_pruefen(tmp_path, sbom(), scan(), "--arch", "amd64", "--spdx", str(datei))
    assert lauf.returncode == 0, lauf.stdout


def test_fehlender_oder_kaputter_bericht_scheitert(tmp_path):
    assert scan_pruefen(tmp_path, sbom(), "{kaputt").returncode == 1


# --- release-anlegen.sh

GH_STUB = """#!/usr/bin/env bash
# Stub für gh: api liefert das Ergebnis nach --jq, release create protokolliert.
if [ "$1" = api ]; then
  case "$2|${4:-}" in
    */git/ref/tags/*) echo "tag $STUB_TAGOBJEKT" ;;
    */git/tags/*'|.message') echo "Änderungen der Version" ;;
    */git/tags/*'|.object.sha') echo "$STUB_ZIEL" ;;
    *) exit 99 ;;
  esac
elif [ "$1 $2" = "release create" ]; then
  printf '%s\\n' "$@" > "$STUB_PROTOKOLL"
  while [ $# -gt 0 ]; do
    [ "$1" = --notes-file ] && cp "$2" "$STUB_PROTOKOLL.notizen"
    shift
  done
else
  exit 98
fi
"""


def nachweis(plattform: str) -> str:
    """Wie der Schritt „Nachweis festhalten“ in ci.yml."""
    return (
        f"- linux/{plattform} (`sha256:{'cd' * 32}`): `/healthz` `v9.9.9+0123456`, "
        "Nutzer `10001:10001`, Größe 120.0 MB\n"
    )


@pytest.fixture
def release(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    for name, plattform in (("sbom", "amd64"), ("sbom-arm64", "arm64")):
        schreiben(dist / f"{name}.cdx.json", sbom(arch=plattform))
        schreiben(dist / f"{name}.spdx.json", spdx())
        schreiben(dist / f"nachweis-{plattform}.md", nachweis(plattform))
    schreiben(dist / "grype-schwelle-amd64.json", scan(ausnahmen=[("CVE-2026-1", "High")]))
    schreiben(
        dist / "grype-schwelle-arm64.json",
        scan(
            ausnahmen=[
                ("CVE-2026-1", "High"),
                ("CVE-2026-1", "High", "openssl"),
                ("CVE-2026-2", "Critical"),
                ("CVE-5", "Low"),
            ]
        ),
    )
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "gh").write_text(GH_STUB, encoding="utf-8", newline="\n")
    (stub / "gh").chmod(0o755)
    return tmp_path


def release_anlegen(platz: Path, **zusatz: str) -> subprocess.CompletedProcess:
    env = {
        **os.environ,
        "PATH": f"{platz / 'stub'}{os.pathsep}{os.environ['PATH']}",
        "TAG": "v9.9.9",
        "DIGEST": DIGEST,
        "IMAGE": "ghcr.io/mvdb/southbyte-alertbridge",
        "GITHUB_REPOSITORY": "MvdB/southbyte-alertbridge",
        "GRYPE_SCHWELLE": "high",
        "GITHUB_SHA": COMMIT,
        "TESTS": "1 passed",
        "STUB_TAGOBJEKT": "f" * 40,
        "STUB_ZIEL": COMMIT,
        "STUB_PROTOKOLL": str(platz / "release.txt"),
        **zusatz,
    }
    return subprocess.run(
        [BASH, str(SKRIPTE / "release-anlegen.sh"), str(platz / "dist")],
        capture_output=True,
        encoding="utf-8",
        env=env,
    )


def test_release_mit_beleg_commit_und_basis(release):
    lauf = release_anlegen(release)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    notizen = (release / "release.txt.notizen").read_text(encoding="utf-8")
    assert f"Gebaut aus Commit `{COMMIT}`" in notizen
    assert f"//deploy/k8s?ref={COMMIT}" in notizen
    assert f"digest: {DIGEST}" in notizen
    # Ausnahmen ab High über beide Plattformen, jede nur einmal; Low zählt nicht. CVEs und
    # Paketfunde (CVE, Paket, Typ) getrennt gezählt.
    # amd64: CVE-2026-1/libssl3t64; arm64: CVE-2026-1/libssl3t64, CVE-2026-1/openssl,
    # CVE-2026-2/libssl3t64 → 4 Paketfunde je Plattform, 2 CVEs.
    assert "(2 CVEs in 4 Paketfunden, je\n  Plattform gezählt)" in notizen
    assert "- linux/amd64 (`sha256:" in notizen and "- linux/arm64 (`sha256:" in notizen
    argumente = (release / "release.txt").read_text(encoding="utf-8").split("\n")
    assert sum(a.endswith((".cdx.json", ".spdx.json")) for a in argumente) == 4


def test_release_nennt_signaturpruefung_fuer_genau_diesen_tag(release):
    """Der Befehl muss kopierbar sein: Digest, Workflow und Tag eingesetzt, Zeilen fortgesetzt."""
    lauf = release_anlegen(release)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    notizen = (release / "release.txt.notizen").read_text(encoding="utf-8")
    assert "## Signatur prüfen" in notizen
    assert (
        f"cosign verify ghcr.io/mvdb/southbyte-alertbridge@{DIGEST} \\\n"
        '  --certificate-identity "https://github.com/MvdB/southbyte-alertbridge/.github/'
        'workflows/ci.yml@refs/tags/v9.9.9" \\\n'
        "  --certificate-oidc-issuer https://token.actions.githubusercontent.com\n"
    ) in notizen
    assert "keyless mit cosign signiert" in notizen


@pytest.mark.parametrize(
    "datei", ["grype-schwelle-arm64.json", "sbom-arm64.cdx.json", "nachweis-amd64.md"]
)
def test_ohne_vollstaendige_berichte_kein_release(release, datei):
    (release / "dist" / datei).unlink()
    lauf = release_anlegen(release)
    assert lauf.returncode == 1
    assert not (release / "release.txt").exists()


@pytest.mark.parametrize(
    ("datei", "inhalt"),
    [
        ("sbom-arm64.spdx.json", {"spdxVersion": "SPDX-2.3"}),
        ("nachweis-arm64.md", "- linux/arm64: geprüft\n"),
        ("nachweis-arm64.md", nachweis("amd64")),
        ("sbom-arm64.cdx.json", sbom(arch="amd64")),
    ],
    ids=[
        "spdx-ohne-pakete",
        "nachweis-ohne-inhalt",
        "nachweis-andere-plattform",
        "sbom-vertauscht",
    ],
)
def test_aussagelose_oder_vertauschte_belege_kein_release(release, datei, inhalt):
    schreiben(release / "dist" / datei, inhalt)
    lauf = release_anlegen(release)
    assert lauf.returncode == 1
    assert not (release / "release.txt").exists()


def test_offener_fund_auf_einer_plattform_kein_release(release):
    schreiben(release / "dist" / "grype-schwelle-arm64.json", scan([("CVE-7", "High")]))
    lauf = release_anlegen(release)
    assert lauf.returncode == 1
    assert "CVE-7" in lauf.stdout
    assert not (release / "release.txt").exists()


def test_verschobener_tag_kein_release(release):
    lauf = release_anlegen(release, STUB_ZIEL="e" * 40)
    assert lauf.returncode == 1
    assert "nicht auf den gebauten Commit" in lauf.stdout
    assert not (release / "release.txt").exists()


# --- werkzeuge/overlay_pruefen.sh

OVERLAY = """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - https://github.com/MvdB/southbyte-alertbridge//deploy/k8s?ref={ref}
images:
  - name: southbyte-alertbridge
    newName: ghcr.io/mvdb/southbyte-alertbridge
    digest: {digest}
"""

DOCKER_STUB = """#!/usr/bin/env bash
[ "$1 $2 $3" = "buildx imagetools inspect" ] || exit 97
cat "$STUB_KONFIGURATION"
"""

KUBECTL_STUB = """#!/usr/bin/env bash
[ "$1" = kustomize ] || exit 96
echo "        image: $STUB_GERENDERT"
"""


def konfiguration(*revisionen: str) -> dict:
    plattformen = ("linux/amd64", "linux/arm64")
    return {
        p: {"config": {"Labels": {"org.opencontainers.image.revision": r}}}
        for p, r in zip(plattformen, revisionen, strict=False)
    }


def overlay_pruefen(tmp_path, ref=COMMIT, digest=DIGEST, labels=(COMMIT, COMMIT), gerendert=None):
    overlay = tmp_path / "overlay"
    overlay.mkdir(exist_ok=True)
    (overlay / "kustomization.yaml").write_text(
        OVERLAY.format(ref=ref, digest=digest), encoding="utf-8"
    )
    for name, inhalt in (("docker", DOCKER_STUB), ("kubectl", KUBECTL_STUB)):
        (tmp_path / name).write_text(inhalt, encoding="utf-8", newline="\n")
        (tmp_path / name).chmod(0o755)
    schreiben(tmp_path / "konfiguration.json", konfiguration(*labels))
    env = {
        **os.environ,
        "DOCKER": str(tmp_path / "docker"),
        "KUBECTL": str(tmp_path / "kubectl"),
        "STUB_KONFIGURATION": str(tmp_path / "konfiguration.json"),
        "STUB_GERENDERT": gerendert or f"ghcr.io/mvdb/southbyte-alertbridge@{digest}",
    }
    return subprocess.run(
        [BASH, str(WURZEL / "werkzeuge" / "overlay_pruefen.sh"), str(overlay)],
        capture_output=True,
        encoding="utf-8",
        env=env,
    )


def test_overlay_basis_und_image_gehoeren_zusammen(tmp_path):
    lauf = overlay_pruefen(tmp_path)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    assert "linux/amd64: Label revision = Basis-Commit" in lauf.stdout
    assert "linux/arm64: Label revision = Basis-Commit" in lauf.stdout


@pytest.mark.parametrize(
    ("aenderung", "meldung"),
    [
        ({"ref": "v0.5.0"}, "vollen Commit-Hash"),
        ({"ref": "main"}, "vollen Commit-Hash"),
        ({"ref": COMMIT[:7]}, "vollen Commit-Hash"),
        ({"digest": "sha256:<Digest aus den Release-Notizen>"}, "per newName und digest"),
        ({"labels": (COMMIT, "f" * 40)}, "linux/arm64: Label revision"),
        ({"labels": (COMMIT, "")}, "linux/arm64: Label revision ist -"),
        ({"gerendert": "ghcr.io/mvdb/southbyte-alertbridge:latest"}, "gerendert wird nicht"),
    ],
    ids=[
        "tag",
        "branch",
        "kurzer-hash",
        "ohne-digest",
        "anderer-commit",
        "ohne-label",
        "anderes-image",
    ],
)
def test_overlay_passt_nicht(tmp_path, aenderung, meldung):
    lauf = overlay_pruefen(tmp_path, **aenderung)
    assert lauf.returncode == 1
    assert meldung in lauf.stderr


# --- .github/skripte/image-markieren.sh (Kopie ins öffentliche Paket, Tag, Digest-Prüfung)

MARKIEREN_STUB = """#!/usr/bin/env bash
# Stub für docker buildx imagetools: create protokolliert, inspect gibt die Textausgabe aus,
# wie die Docker-Doku sie zeigt (Name, MediaType, Digest).
case "$1 $2 $3" in
  "buildx imagetools create") printf '%s\n' "$@" > "$STUB_PROTOKOLL" ;;
  "buildx imagetools inspect")
    printf 'Name:      %s\nMediaType: application/vnd.oci.image.index.v1+json\n' "$4"
    [ -n "$STUB_DIGEST" ] && printf 'Digest:    %s\n' "$STUB_DIGEST"
    printf '\nManifests:\n  Name:      %s@sha256:%s\n' "$4" "$(printf 'e%.0s' {1..64})" ;;
  *) exit 97 ;;
esac
"""


def markieren(tmp_path, quelle, ziel, angezeigt) -> subprocess.CompletedProcess:
    stub = tmp_path / "docker"
    stub.write_text(MARKIEREN_STUB, encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    env = {
        **os.environ,
        "DOCKER": str(stub),
        "STUB_DIGEST": angezeigt,
        "STUB_PROTOKOLL": str(tmp_path / "create.txt"),
    }
    return subprocess.run(
        [BASH, str(SKRIPTE / "image-markieren.sh"), quelle, ziel],
        capture_output=True,
        encoding="utf-8",
        env=env,
    )


QUELLE = f"ghcr.io/mvdb/southbyte-alertbridge-pruefung@{DIGEST}"
ZIEL = "ghcr.io/mvdb/southbyte-alertbridge:9.9.9"


def test_markieren_kopiert_und_prueft_den_digest(tmp_path):
    lauf = markieren(tmp_path, QUELLE, ZIEL, DIGEST)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    assert (tmp_path / "create.txt").read_text(encoding="utf-8").split("\n")[3:6] == [
        "--tag",
        ZIEL,
        QUELLE,
    ]
    assert f"{ZIEL} -> {DIGEST}" in lauf.stdout


@pytest.mark.parametrize(
    ("quelle", "ziel", "angezeigt", "meldung"),
    [
        (QUELLE, ZIEL, "sha256:" + "f" * 64, "zeigt auf 'sha256:fff"),
        (QUELLE, ZIEL, "", "zeigt auf 'nichts'"),
        ("ghcr.io/mvdb/southbyte-alertbridge-pruefung:9.9.9", ZIEL, DIGEST, "Quelle ohne Digest"),
        (QUELLE, "ghcr.io/mvdb/southbyte-alertbridge", DIGEST, "Ziel ohne Tag"),
        (QUELLE, "ghcr.io/mvdb/x:$(id)", DIGEST, "Ziel ohne Tag"),
    ],
    ids=["anderer-digest", "kein-digest", "quelle-ohne-digest", "ziel-ohne-tag", "ziel-mit-shell"],
)
def test_markieren_scheitert_fail_closed(tmp_path, quelle, ziel, angezeigt, meldung):
    lauf = markieren(tmp_path, quelle, ziel, angezeigt)
    assert lauf.returncode == 1
    assert meldung in lauf.stdout


# --- .github/skripte/build-argumente.sh: Werte aus dem Repository streng nach Format


def build_argumente(tmp_path, version: str, python: str = "3.14.10", sha: str = COMMIT, *tag):
    (tmp_path / "src" / "alertbridge").mkdir(parents=True)
    (tmp_path / "src" / "alertbridge" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    (tmp_path / ".python-version").write_text(python + "\n", encoding="utf-8")
    ausgabe = tmp_path / "ausgabe.txt"
    lauf = subprocess.run(
        [BASH, str(SKRIPTE / "build-argumente.sh"), *tag],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        env={**os.environ, "GITHUB_SHA": sha, "GITHUB_OUTPUT": str(ausgabe)},
    )
    return lauf, ausgabe.read_text(encoding="utf-8") if ausgabe.exists() else ""


def test_build_argumente_gueltig(tmp_path):
    lauf, ausgabe = build_argumente(tmp_path, "9.9.9", "3.14.10", COMMIT, "v9.9.9-rc.1")
    assert lauf.returncode == 0, lauf.stdout
    assert f"revision={COMMIT}" in ausgabe and "image_tag=9.9.9-rc.1" in ausgabe


@pytest.mark.parametrize(
    ("version", "python", "sha"),
    [
        ("9.9.9$(id)", "3.14.10", COMMIT),
        ("9.9", "3.14.10", COMMIT),
        ("9.9.9", "3.14.10;id", COMMIT),
        ("9.9.9", "3.14.10", COMMIT[:7]),
    ],
    ids=["version-mit-shell", "version-kurz", "python-mit-shell", "sha-kurz"],
)
def test_build_argumente_lehnen_ungueltige_werte_ab(tmp_path, version, python, sha):
    lauf, ausgabe = build_argumente(tmp_path, version, python, sha)
    assert lauf.returncode == 1
    assert "$(id)" not in lauf.stdout and ";id" not in lauf.stdout
    assert ausgabe == ""
