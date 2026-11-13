# SPDX-License-Identifier: MIT
"""Prüfskript für Basis- und QEMU-Image gegen ein nachgestelltes Docker Hub.

``curl`` und ``gh`` sind Stubs: Docker Hub antwortet aus Dateien, Aufrufe von ``gh`` landen
in einem Protokoll. Es geht nichts ins Netz und es entsteht kein Issue.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parent.parent
SKRIPT = WURZEL / ".github" / "skripte" / "basis-image-pruefen.sh"
ALT = "sha256:" + "a" * 64
NEU = "sha256:" + "b" * 64
QEMU = "sha256:" + "c" * 64
# Über PATH gesucht: Unter Windows fände subprocess sonst womöglich die WSL-bash.exe zuerst.
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or BASH is None, reason="braucht bash und python3 wie in der CI"
)

CURL = r"""#!/usr/bin/env bash
# Stub: Tag-Abfragen an Docker Hub aus $HUB_DATEN/<namespace>_<repo>_<tag>.json;
# mit -w nur der Statuscode (HUB_STATUS ersetzt 404 für fehlende Tags).
url="" format=""
while [ $# -gt 0 ]; do
  case $1 in
    -w) format=$2; shift ;;
    https://*) url=$1 ;;
  esac
  shift
done
pfad=${url#https://hub.docker.com/v2/repositories/}
datei="$HUB_DATEN/$(printf '%s' "${pfad/\/tags\//_}" | tr '/' '_').json"
if [ -f "$datei" ]; then
  if [ -n "$format" ]; then printf 200; else cat "$datei"; fi
elif [ -n "$format" ]; then
  printf '%s' "${HUB_STATUS:-404}"
else
  exit 22
fi
"""

GH = r"""#!/usr/bin/env bash
# Stub: protokolliert jeden Aufruf; ein offenes Issue gibt es nur mit GH_ISSUE.
printf '%s\n' "$*" >> "$GH_PROTOKOLL"
case "$1 $2" in
  "issue list") [ -n "${GH_ISSUE:-}" ] && printf '%s\n' "$GH_ISSUE" ;;
  "issue view") printf '%s\n' "${GH_ISSUE_TEXT:-}" ;;
esac
exit 0
"""


@pytest.fixture
def platz(tmp_path):
    """Arbeitsverzeichnis mit .python-version 3.14.9, Dockerfile-Pin ALT und QEMU-Pin."""
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".python-version").write_text("3.14.9\n")
    (tmp_path / "Dockerfile").write_text(
        f"ARG PYTHON_VERSION\nFROM python:${{PYTHON_VERSION}}-slim@{ALT}\n"
    )
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(
        f"env:\n  BINFMT: docker.io/tonistiigi/binfmt:qemu-v1.0.0@{QEMU}\n"
    )
    werkzeuge = tmp_path / "bin"
    werkzeuge.mkdir()
    for name, inhalt in (("curl", CURL), ("gh", GH)):
        (werkzeuge / name).write_text(inhalt)
        (werkzeuge / name).chmod(0o755)
    (tmp_path / "hub").mkdir()
    return tmp_path


def laufen(platz: Path, tags: dict[str, str], **umgebung: str) -> subprocess.CompletedProcess:
    """Docker Hub kennt genau ``tags`` von library/python (Tag → Digest) und das QEMU-Image."""
    stand = {f"library_python_{tag}": digest for tag, digest in tags.items()}
    stand["tonistiigi_binfmt_qemu-v1.0.0"] = QEMU
    for name, digest in stand.items():
        eintrag = {"digest": digest, "tag_last_pushed": "2026-11-08T02:08:05.123Z"}
        (platz / "hub" / f"{name}.json").write_text(json.dumps(eintrag))
    env = {k: v for k, v in os.environ.items() if k != "TROCKEN"}
    env.update(
        PATH=f"{platz / 'bin'}{os.pathsep}{os.environ['PATH']}",
        HUB_DATEN=str(platz / "hub"),
        GH_PROTOKOLL=str(platz / "gh.log"),
        **umgebung,
    )
    return subprocess.run(
        [BASH, str(SKRIPT)],
        cwd=platz,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
    )


def gh_aufrufe(platz: Path) -> str:
    protokoll = platz / "gh.log"
    return protokoll.read_text(encoding="utf-8") if protokoll.exists() else ""


def test_alles_aktuell_kein_issue(platz):
    lauf = laufen(platz, {"3.14.9-slim": ALT})
    assert lauf.returncode == 0, lauf.stderr
    assert "keine neuere Patch-Version als 3.14.9" in lauf.stdout
    assert "python:3.14.9-slim: aktuell" in lauf.stdout
    assert gh_aufrufe(platz) == ""


def test_neuere_patch_version_wird_gemeldet_auch_wenn_der_digest_aktuell_ist(platz):
    lauf = laufen(platz, {"3.14.9-slim": ALT, "3.14.10-slim": NEU, "3.14.11-slim": NEU})
    assert lauf.returncode == 0, lauf.stderr
    assert f"neuere Patch-Version 3.14.11 (python:3.14.11-slim, {NEU} vom 2026-11-08)" in (
        lauf.stdout
    )
    assert "python:3.14.9-slim: aktuell" in lauf.stdout
    aufrufe = gh_aufrufe(platz)
    assert aufrufe.count("issue create") == 1
    assert "--title Basis-Image: neue Patch-Version von Python 3.14 " in aufrufe
    assert "python:3.14.11-slim" in aufrufe and "UV_VERSION" in aufrufe


def test_neuer_digest_derselben_version_wird_gemeldet(platz):
    lauf = laufen(platz, {"3.14.9-slim": NEU})
    assert lauf.returncode == 0, lauf.stderr
    aufrufe = gh_aufrufe(platz)
    assert aufrufe.count("issue create") == 1
    assert "--title Basis-Image: neuer Digest für python:3.14.9-slim " in aufrufe
    assert NEU in aufrufe


def test_schon_gemeldeter_stand_wird_nicht_wiederholt(platz):
    lauf = laufen(
        platz,
        {"3.14.9-slim": ALT, "3.14.10-slim": NEU},
        GH_ISSUE="7",
        GH_ISSUE_TEXT="… `python:3.14.10-slim` …",
    )
    assert lauf.returncode == 0, lauf.stderr
    assert "Issue #7 nennt python:3.14.10-slim schon" in lauf.stdout
    aufrufe = gh_aufrufe(platz)
    assert "issue create" not in aufrufe and "issue comment" not in aufrufe


def test_neuer_stand_ergaenzt_das_offene_issue(platz):
    lauf = laufen(
        platz,
        {"3.14.9-slim": ALT, "3.14.10-slim": NEU, "3.14.11-slim": NEU},
        GH_ISSUE="7",
        GH_ISSUE_TEXT="… `python:3.14.10-slim` …",
    )
    assert lauf.returncode == 0, lauf.stderr
    aufrufe = gh_aufrufe(platz)
    assert "issue comment 7 " in aufrufe and "python:3.14.11-slim" in aufrufe
    assert "issue create" not in aufrufe


def test_trocken_legt_kein_issue_an(platz):
    lauf = laufen(platz, {"3.14.9-slim": NEU, "3.14.10-slim": NEU}, TROCKEN="1")
    assert lauf.returncode == 0, lauf.stderr
    assert "neuere Patch-Version 3.14.10" in lauf.stdout
    assert gh_aufrufe(platz) == ""


def test_fehler_von_docker_hub_bricht_ab(platz):
    lauf = laufen(platz, {"3.14.9-slim": ALT}, HUB_STATUS="503")
    assert lauf.returncode != 0
    assert "Docker Hub antwortete 503 für library/python:3.14.10-slim" in lauf.stderr
    assert gh_aufrufe(platz) == ""
