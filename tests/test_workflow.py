# SPDX-License-Identifier: MIT
"""Die Workflows pinnen jede Action und jedes Hilfs-Image; gepusht wird nur im Tag-Job."""

import re
from pathlib import Path

WURZEL = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((WURZEL / ".github" / "workflows").glob("*.yml"))
TEXT = (WURZEL / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
BASIS = (WURZEL / ".github" / "workflows" / "basis-image.yml").read_text(encoding="utf-8")
DEPENDABOT = (WURZEL / ".github" / "dependabot.yml").read_text(encoding="utf-8")


def job(name: str) -> str:
    """Text eines Jobs bis zum nächsten Job."""
    return re.split(r"^  [a-z_]+:\n", TEXT.split(f"\n  {name}:\n", 1)[1], maxsplit=1, flags=re.M)[0]


def test_jede_action_per_commit_sha_gepinnt():
    assert len(WORKFLOWS) == 2
    for datei in WORKFLOWS:
        uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)(.*)$", datei.read_text(encoding="utf-8"), re.M)
        assert uses, datei.name
        for ziel, rest in uses:
            assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ziel), f"{datei.name}: {ziel}"
            assert re.match(r"\s*# v\d", rest), f"{datei.name}: {ziel}: Versionskommentar fehlt"


def test_qemu_image_per_digest_gepinnt():
    assert re.search(r"^  BINFMT: \S+:qemu-v[\d.]+@sha256:[0-9a-f]{64}$", TEXT, re.M)
    for treffer in re.finditer(r"setup-qemu-action@\S+.*\n(?:.*\n){0,3}?\s+image: (\S+)", TEXT):
        assert treffer[1] == "${{", treffer[0]


def test_beide_plattformen_werden_geprueft_und_gepusht():
    assert TEXT.count("plattform: [amd64, arm64]") == 2  # Pull Request und Nachweis nach Push
    assert "platforms: linux/amd64,linux/arm64" in job("veroeffentlichen")


def test_push_und_schreibrechte_nur_wo_noetig():
    assert TEXT.count("push: true") == 1
    assert "push: true" in job("veroeffentlichen")
    assert "packages: write" in job("veroeffentlichen")
    assert TEXT.count("packages: write") == 1
    assert "contents: write" in job("release")
    assert TEXT.count("contents: write") == 1


def test_basis_image_job_nur_zeitplan_und_nur_issues_schreiben():
    ausloeser = BASIS.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert "schedule:" in ausloeser and "workflow_dispatch:" in ausloeser
    assert "pull_request" not in ausloeser and "push" not in ausloeser
    rechte = re.findall(r"^\s+(\w+): (read|write)$", BASIS, re.M)
    assert [r for r in rechte if r[1] == "write"] == [("issues", "write")]
    assert "persist-credentials: false" in BASIS


def test_pruefskript_findet_die_gepinnten_digests():
    """Das Skript liest diese beiden Zeilen per sed; ändert sich ihr Aufbau, muss es mit."""
    dockerfile = (WURZEL / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(
        r"^FROM python:\$\{PYTHON_VERSION\}-slim@sha256:[0-9a-f]{64}$", dockerfile, re.M
    )
    assert re.search(
        r"^  BINFMT: docker\.io/tonistiigi/binfmt:[^@]+@sha256:[0-9a-f]{64}$", TEXT, re.M
    )


def test_dependabot_nur_actions_woechentlich_mit_wartezeit():
    assert re.search(r"^version: 2$", DEPENDABOT, re.M)
    assert re.findall(r"package-ecosystem: \"([\w-]+)\"", DEPENDABOT) == ["github-actions"]
    assert 'interval: "weekly"' in DEPENDABOT
    tage = re.search(r"default-days: (\d+)", DEPENDABOT)
    assert tage and int(tage[1]) >= 14
