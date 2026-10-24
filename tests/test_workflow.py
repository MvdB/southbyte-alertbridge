# SPDX-License-Identifier: Apache-2.0
"""Der CI-Workflow pinnt jede Action und jedes Hilfs-Image und pusht nur im Tag-Job."""

import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")


def job(name: str) -> str:
    """Text eines Jobs bis zum nächsten Job."""
    return re.split(r"^  [a-z_]+:\n", TEXT.split(f"\n  {name}:\n", 1)[1], maxsplit=1, flags=re.M)[0]


def test_jede_action_per_commit_sha_gepinnt():
    uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)(.*)$", TEXT, re.M)
    assert uses
    for ziel, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ziel), ziel
        assert re.match(r"\s*# v\d", rest), f"{ziel}: Versionskommentar fehlt"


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
