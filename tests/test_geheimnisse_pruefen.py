# SPDX-License-Identifier: MIT
"""Secret-Scan (.github/skripte/geheimnisse-pruefen.sh) gegen ein Wegwerf-Repository.

Die Testwerte entstehen erst zur Laufzeit aus Teilen, damit diese Datei selbst keinen Fund
auslöst; sie sind frei erfunden und nirgends gültig.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parent.parent / ".github" / "skripte" / "geheimnisse-pruefen.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")

pytestmark = pytest.mark.skipif(BASH is None or GIT is None, reason="braucht bash und git")

FUNDE = {
    "privater-schluessel": "-----BEGIN " + "EC PRIVATE KEY-----",
    "github-token": "ghp_" + "Ab1" * 12,
    "aws-zugangsschluessel": "AKIA" + "QWERTZUIOPASDFGH",
    "slack-token": "xoxb-" + "1234567890-abcdefghij",
    "slack-webhook": "https://hooks.slack.com/services/T" + "ABC123/B" + "DEF456/" + "xyz789",
    "google-api-key": "AIza" + "Bc9" * 11 + "xy",
    "api-key-sk": "sk-" + "ant-" + "Zz7" * 14,
    "jwt": "eyJ" + "hbGciOiJIUzI1" + ".eyJ" + "zdWIiOiIxMjM0" + "." + "c2lnbmF0dXJl",
    "url-mit-zugangsdaten": "https://nutzer:" + "geheimgeheim" + "@proxy.firma.example.de/",
}


def git(repo: Path, *argumente: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "A",
        "GIT_AUTHOR_EMAIL": "1+a@users.noreply.github.com",
        "GIT_COMMITTER_NAME": "C",
        "GIT_COMMITTER_EMAIL": "noreply@github.com",
    }
    return subprocess.run(
        [GIT, "-C", str(repo), *argumente],
        check=True,
        capture_output=True,
        encoding="utf-8",
        env=env,
    ).stdout.strip()


def einchecken(repo: Path, name: str, inhalt: str) -> str:
    datei = repo / name
    datei.parent.mkdir(parents=True, exist_ok=True)
    datei.write_text(inhalt, encoding="utf-8")
    git(repo, "add", "-f", name)
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", f"{name} geändert")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    einchecken(
        tmp_path,
        "README.md",
        "Beispiel: HTTPS_PROXY=http://nutzer:geheim@proxy.beispiel.invalid:3128\n"
        "Platzhalter: http://<proxy>:<port> und https://github.com/o/r//deploy?ref=abc\n",
    )
    return tmp_path


def pruefen(repo: Path, *argumente: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [BASH, str(SKRIPT), *argumente], cwd=repo, capture_output=True, encoding="utf-8"
    )


def test_beispielwerte_und_platzhalter_sind_kein_fund(repo):
    lauf = pruefen(repo)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    assert "Keine Geheimnisse gefunden" in lauf.stdout


@pytest.mark.parametrize("regel", FUNDE)
def test_jede_regel_findet_ihren_fund_ohne_ihn_auszugeben(repo, regel):
    einchecken(repo, "src/konfig.txt", f"wert = {FUNDE[regel]}\n")
    lauf = pruefen(repo)
    assert lauf.returncode == 1
    assert f"src/konfig.txt:1: {regel} (Wert nicht ausgegeben)" in lauf.stdout
    assert FUNDE[regel] not in lauf.stdout + lauf.stderr


def test_beispiel_url_auf_derselben_zeile_verdeckt_keinen_fund(repo):
    """Ausgenommen wird nur der Treffer zur Beispiel-URL selbst, nicht die ganze Zeile."""
    zeile = f"proxy=http://a:b@proxy.beispiel.invalid:3128 token={FUNDE['github-token']}\n"
    einchecken(repo, "konfig.txt", zeile)
    lauf = pruefen(repo)
    assert lauf.returncode == 1
    assert "konfig.txt:1: github-token" in lauf.stdout
    assert "url-mit-zugangsdaten" not in lauf.stdout


@pytest.mark.parametrize(
    ("url", "fund"),
    [
        ("https://a:b@host.example.com/", False),
        ("https://a:b@dienst.test/", False),
        ("https://a:b@proxy.invalid:8080/", False),
        ("https://a:" + "b" + "@proxy.firma.example.de/", True),
        ("https://a:" + "b" + "@invalid.firma.de/", True),
    ],
)
def test_beispielhosts_nur_nach_rfc_2606(repo, url, fund):
    einchecken(repo, "doku.md", f"Siehe {url}\n")
    assert (pruefen(repo).returncode == 1) is fund


def test_geheimnis_in_commit_nachricht(repo):
    basis = git(repo, "rev-parse", "HEAD")
    (repo / "x.txt").write_text("x\n", encoding="utf-8")
    git(repo, "add", "x.txt")
    git(repo, "commit", "-q", "--no-gpg-sign", "-m", f"Zugang: {FUNDE['slack-token']}")
    kopf = git(repo, "rev-parse", "HEAD")
    for argumente in ((basis, kopf), ()):
        lauf = pruefen(repo, *argumente)
        assert lauf.returncode == 1, argumente
        assert f"{kopf[:7]}:<Commit-Nachricht>: slack-token" in lauf.stdout
        assert FUNDE["slack-token"] not in lauf.stdout + lauf.stderr


def test_geheimnis_in_tag_nachricht_vor_dem_release(repo):
    """Die Nachricht des annotierten Tags wird zu den Release-Notizen."""
    git(repo, "tag", "-a", "v1.0.0", "-m", f"Änderungen\n\nkey {FUNDE['aws-zugangsschluessel']}")
    lauf = pruefen(repo)
    assert lauf.returncode == 1
    assert "v1.0.0:<Tag-Nachricht>: aws-zugangsschluessel" in lauf.stdout


def test_wieder_entfernter_fund_bleibt_in_der_historie(repo):
    basis = git(repo, "rev-parse", "HEAD")
    einchecken(repo, "notiz.txt", FUNDE["github-token"] + "\n")
    kopf = einchecken(repo, "notiz.txt", "entfernt\n")
    # Der aktuelle Stand ist sauber, die Historie nicht: im PR-Bereich wie im Release.
    for argumente in ((basis, kopf), ()):
        lauf = pruefen(repo, *argumente)
        assert lauf.returncode == 1, argumente
        assert "notiz.txt: github-token" in lauf.stdout


def test_pr_bereich_ohne_altlasten_davor(repo):
    einchecken(repo, "alt.txt", FUNDE["aws-zugangsschluessel"] + "\n")
    basis = einchecken(repo, "alt.txt", "bereinigt\n")
    kopf = einchecken(repo, "neu.txt", "harmlos\n")
    assert pruefen(repo, basis, kopf).returncode == 0
    assert pruefen(repo).returncode == 1  # Release prüft die ganze Historie


@pytest.mark.parametrize("name", ["tls/ca/ca.key", "server.pem", "keystore.p12", ".ssh/id_ed25519"])
def test_schluesseldatei_wird_gefunden(repo, name):
    einchecken(repo, name, "harmloser Inhalt\n")
    lauf = pruefen(repo)
    assert lauf.returncode == 1
    assert f"{name}: schluesseldatei" in lauf.stdout


def test_geheimnis_im_dateinamen_erscheint_nicht_im_log(repo):
    name = f"schluessel-{FUNDE['github-token']}.pem"
    einchecken(repo, name, "harmloser Inhalt\n")
    lauf = pruefen(repo)
    assert lauf.returncode == 1
    assert "<Ort verdeckt: enthält selbst ein Geheimnis>: schluesseldatei" in lauf.stdout
    assert FUNDE["github-token"] not in lauf.stdout + lauf.stderr


def test_vorgemerkt_fuer_den_pre_commit_hook(repo):
    assert pruefen(repo, "--vorgemerkt").returncode == 0
    (repo / "neu.txt").write_text(FUNDE["privater-schluessel"] + "\n", encoding="utf-8")
    git(repo, "add", "neu.txt")
    lauf = pruefen(repo, "--vorgemerkt")
    assert lauf.returncode == 1
    assert "vorgemerkt:neu.txt: privater-schluessel" in lauf.stdout


def test_skript_und_tests_loesen_selbst_nichts_aus():
    """Die Muster im Skript und die Teile hier passen nicht auf sich selbst."""
    wurzel = SKRIPT.parent.parent.parent
    if not (wurzel / ".git").exists():
        pytest.skip("braucht das Git-Repository")
    lauf = subprocess.run(
        [BASH, str(SKRIPT)],
        cwd=wurzel,
        capture_output=True,
        encoding="utf-8",
    )
    assert "geheimnisse-pruefen.sh" not in lauf.stdout
    assert "test_geheimnisse_pruefen.py" not in lauf.stdout


# --- werkzeuge/tls_zertifikate.sh schreibt den CA-Schlüssel nicht ins Repository

ZERTIFIKATSKRIPT = SKRIPT.parent.parent.parent / "werkzeuge" / "tls_zertifikate.sh"


def zertifikate_erzeugen(ziel: Path) -> subprocess.CompletedProcess:
    if shutil.which("openssl") is None:
        pytest.skip("braucht openssl")
    return subprocess.run(
        [BASH, str(ZERTIFIKATSKRIPT), str(ziel), "localhost"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )


@pytest.mark.parametrize("ziel", ["tls", "docs/tief/tls", "lokal/tls"])
def test_zertifikatskript_bricht_im_git_arbeitsbaum_ab_auch_wenn_ignoriert(repo, ziel):
    """Auch unter ignorierten Pfaden (*.key, lokal/): Ignore-Regeln dürfen nicht entscheiden,
    wo ein CA-Schlüssel entsteht. Angelegt wird nichts, auch kein Zwischenverzeichnis."""
    einchecken(repo, ".gitignore", "lokal/\n*.key\ntls/\n")
    lauf = zertifikate_erzeugen(repo / ziel)
    assert lauf.returncode == 3
    assert "Git-Arbeitsbaum" in lauf.stderr
    assert not (repo / ziel.split("/")[0]).exists()
    assert pruefen(repo).returncode == 0


def test_zertifikatskript_ausserhalb_eines_repositorys(tmp_path):
    lauf = zertifikate_erzeugen(tmp_path / "tls")
    assert lauf.returncode == 0, lauf.stderr
    assert (tmp_path / "tls" / "bridge" / "tls.key").exists()
