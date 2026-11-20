# SPDX-License-Identifier: MIT
"""Prüfskript für Commit-Adressen gegen ein Wegwerf-Repository (nichts geht ins Netz)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parent.parent / ".github" / "skripte" / "autoren-pruefen.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")
PRIVAT = "jemand@beispiel.invalid"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or BASH is None or GIT is None,
    reason="braucht bash und git wie in der CI",
)


def git(repo: Path, *argumente: str, **umgebung: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **umgebung}
    return subprocess.run(
        [GIT, "-C", str(repo), *argumente],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
    ).stdout.strip()


def commit(repo: Path, autor: str, committer: str) -> str:
    git(
        repo,
        "commit",
        "--allow-empty",
        "--no-gpg-sign",
        "-m",
        "x",
        GIT_AUTHOR_NAME="A",
        GIT_AUTHOR_EMAIL=autor,
        GIT_COMMITTER_NAME="C",
        GIT_COMMITTER_EMAIL=committer,
    )
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    return tmp_path


def pruefen(repo: Path, basis: str, kopf: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(SKRIPT), basis, kopf], cwd=repo, capture_output=True, encoding="utf-8"
    )


def test_nur_noreply_adressen(repo):
    basis = commit(repo, "1+start@users.noreply.github.com", "noreply@github.com")
    commit(repo, "3404630+MvdB@users.noreply.github.com", "3404630+MvdB@users.noreply.github.com")
    commit(repo, "MvdB@users.noreply.github.com", "noreply@github.com")
    kopf = commit(
        repo,
        "49699333+dependabot[bot]@users.noreply.github.com",
        "noreply@github.com",
    )
    lauf = pruefen(repo, basis, kopf)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    assert "3 Commits geprüft" in lauf.stdout


@pytest.mark.parametrize(
    ("autor", "committer", "feld"),
    [
        (PRIVAT, "noreply@github.com", "Autor"),
        ("1+a@users.noreply.github.com", PRIVAT, "Committer"),
        ("1+a@users.noreply.github.com.beispiel.invalid", "noreply@github.com", "Autor"),
    ],
)
def test_persoenliche_adresse_scheitert_ohne_sie_zu_nennen(repo, autor, committer, feld):
    basis = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    kopf = commit(repo, autor, committer)
    lauf = pruefen(repo, basis, kopf)
    assert lauf.returncode == 1
    assert f"Commit {kopf[:7]}: {feld}-Adresse ist keine GitHub-noreply-Adresse" in lauf.stdout
    assert "beispiel.invalid" not in lauf.stdout + lauf.stderr


def test_nur_der_bereich_des_pull_requests_zaehlt(repo):
    commit(repo, PRIVAT, PRIVAT)  # Altlast vor dem PR
    basis = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    kopf = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    assert pruefen(repo, basis, kopf).returncode == 0


# --- Tag-Push: Tagger des annotierten Tags (über die API) und getaggter Commit

GH_STUB = """#!/usr/bin/env bash
# Stub für gh api: liefert das Ergebnis nach --jq aus der Umgebung.
case "$2" in
  */git/ref/tags/*) echo "$STUB_REF" ;;
  */git/tags/*) echo "$STUB_TAG" ;;
  *) exit 99 ;;
esac
"""


def tag_pruefen(repo: Path, ref: str, tag: str) -> subprocess.CompletedProcess:
    stub = repo / "stub"
    stub.mkdir(exist_ok=True)
    (stub / "gh").write_text(GH_STUB, encoding="utf-8")
    (stub / "gh").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "o/r",
        "STUB_REF": ref,
        "STUB_TAG": tag,
    }
    return subprocess.run(
        [BASH, str(SKRIPT), "--tag", "v1.0.0"],
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        env=env,
    )


def test_tag_mit_noreply_tagger_und_commit(repo):
    kopf = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    lauf = tag_pruefen(repo, "tag " + "f" * 40, f"1+a@users.noreply.github.com {kopf}")
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    assert f"Tag v1.0.0 und 1 Commits bis {kopf[:7]} geprüft" in lauf.stdout


def test_tag_prueft_auch_alle_vorfahren(repo):
    """Etwa ein Merge-Commit der Web-Oberfläche mit persönlicher Adresse, danach ein sauberer
    Versions-Commit mit sauberem Tag: Die Adresse stünde sonst in der veröffentlichten Historie."""
    alt = commit(repo, "1+a@users.noreply.github.com", PRIVAT)
    commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    kopf = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    lauf = tag_pruefen(repo, "tag " + "f" * 40, f"1+a@users.noreply.github.com {kopf}")
    assert lauf.returncode == 1
    assert f"Commit {alt[:7]}: Committer-Adresse ist keine GitHub-noreply-Adresse" in lauf.stdout
    assert "beispiel.invalid" not in lauf.stdout + lauf.stderr


def test_tag_prueft_nicht_im_flachen_checkout(repo, tmp_path_factory):
    commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    flach = tmp_path_factory.mktemp("flach") / "klon"
    git(repo, "clone", "-q", "--depth", "1", f"file://{repo.as_posix()}", str(flach))
    kopf = git(flach, "rev-parse", "HEAD")
    lauf = tag_pruefen(flach, "tag " + "f" * 40, f"1+a@users.noreply.github.com {kopf}")
    assert lauf.returncode == 1
    assert "Flacher Checkout" in lauf.stdout


def test_tag_mit_persoenlichem_tagger_scheitert_ohne_ihn_zu_nennen(repo):
    kopf = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    lauf = tag_pruefen(repo, "tag " + "f" * 40, f"{PRIVAT} {kopf}")
    assert lauf.returncode == 1
    assert "Tag v1.0.0: Tagger-Adresse ist keine GitHub-noreply-Adresse" in lauf.stdout
    assert "beispiel.invalid" not in lauf.stdout + lauf.stderr


def test_getaggter_commit_mit_persoenlicher_adresse_scheitert(repo):
    kopf = commit(repo, PRIVAT, "noreply@github.com")
    lauf = tag_pruefen(repo, "tag " + "f" * 40, f"1+a@users.noreply.github.com {kopf}")
    assert lauf.returncode == 1
    assert f"Commit {kopf[:7]}: Autor-Adresse" in lauf.stdout


def test_leichtgewichtiger_tag_scheitert(repo):
    kopf = commit(repo, "1+a@users.noreply.github.com", "noreply@github.com")
    lauf = tag_pruefen(repo, f"commit {kopf}", "")
    assert lauf.returncode == 1
    assert "kein annotierter Tag" in lauf.stdout
