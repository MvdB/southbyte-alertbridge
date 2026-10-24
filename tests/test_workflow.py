# SPDX-License-Identifier: Apache-2.0
"""Der CI-Workflow pinnt jede Action per Commit-SHA und baut nur für linux/amd64."""

import re
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"


def test_jede_action_per_commit_sha_gepinnt():
    uses = re.findall(r"^\s*(?:- )?uses:\s*(\S+)(.*)$", WORKFLOW.read_text(encoding="utf-8"), re.M)
    assert uses
    for ziel, rest in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ziel), ziel
        assert re.match(r"\s*# v\d", rest), f"{ziel}: Versionskommentar fehlt"


def test_nur_amd64_und_push_nur_im_tag_job():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert set(re.findall(r"platforms:\s*(\S+)", text)) == {"linux/amd64"}
    assert text.count("push: true") == 1
    tag_job = text.split("  veroeffentlichen:")[1]
    assert "push: true" in tag_job and "packages: write" in tag_job
    assert "packages: write" not in text.split("  veroeffentlichen:")[0]
