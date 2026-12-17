# SPDX-License-Identifier: MIT
"""Die Workflows pinnen jede Action und jedes Hilfs-Image; gepusht wird nur im Tag-Job."""

import re
from pathlib import Path

import pytest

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
    assert "push: true" not in TEXT  # gepusht wird nur per Digest (outputs)
    assert TEXT.count("push=true") == 1 and "push=true" in job("veroeffentlichen")
    assert TEXT.count("packages: write") == 3
    for name in ("veroeffentlichen", "markieren", "signieren"):
        assert "packages: write" in job(name), name
    assert "contents: write" in job("release")
    assert TEXT.count("contents: write") == 1
    # OIDC-Token (Sigstore-Zertifikat) nur für den Job, der signiert.
    assert TEXT.count("id-token: write") == 1 and "id-token: write" in job("signieren")


def test_oeffentliches_paket_erst_nach_dem_nachweis_auf_beiden_plattformen():
    """Gepusht und geprüft wird im privaten Zwischenpaket; ins öffentliche Paket (mit Tag)
    kommt das Image erst danach, unverändert (Digest geprüft in image-markieren.sh)."""
    assert re.search(
        r"^  IMAGE_PRUEFUNG: ghcr\.io/mvdb/southbyte-alertbridge-pruefung$", TEXT, re.M
    )
    veroeffentlichen = job("veroeffentlichen")
    assert "name=${{ env.IMAGE_PRUEFUNG }},push-by-digest=true" in veroeffentlichen
    assert "tags:" not in veroeffentlichen and "$IMAGE@" not in veroeffentlichen
    nachweis = job("nachweis")
    assert "$IMAGE@" not in nachweis and "env.IMAGE }}@" not in nachweis
    assert nachweis.count("${{ env.IMAGE_PRUEFUNG }}@") == 2  # beide SBOMs vom Zwischenpaket
    markieren = job("markieren")
    assert "needs: [veroeffentlichen, nachweis]" in markieren
    assert 'image-markieren.sh "$IMAGE_PRUEFUNG@$DIGEST" "$IMAGE:$IMAGE_TAG"' in markieren
    assert TEXT.count("image-markieren.sh") == 1
    assert "needs: [pruefen, veroeffentlichen, nachweis, markieren, signieren]" in job("release")


def test_signatur_erst_im_oeffentlichen_paket_per_digest_und_sofort_geprueft():
    """Signiert wird das Image, das Nutzer ziehen: im öffentlichen Paket, nach „markieren“,
    per Digest (nie per Tag). Die Prüfung bindet die Signatur an diesen Workflow und Tag."""
    signieren = job("signieren")
    assert "needs: [veroeffentlichen, markieren]" in signieren
    assert "uses: sigstore/cosign-installer@" in signieren
    assert TEXT.count("cosign sign ") == 1
    assert 'cosign sign --yes "$IMAGE@$DIGEST"' in signieren
    assert "DIGEST: ${{ needs.veroeffentlichen.outputs.digest }}" in signieren
    assert "--key" not in signieren and "$IMAGE_PRUEFUNG" not in signieren
    pruefung = signieren.split("cosign verify ", 1)[1]
    assert pruefung.startswith('"$IMAGE@$DIGEST"')
    assert (
        '--certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/'
        'ci.yml@$GITHUB_REF"' in pruefung
    )
    assert "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in pruefung
    assert "regexp" not in signieren


def run_bloecke(text: str) -> list[str]:
    """Inhalt aller run:-Schritte (einzeilig und als Block)."""
    bloecke, zeilen = [], text.splitlines()
    for nr, zeile in enumerate(zeilen):
        treffer = re.match(r"^(\s*)run: (.*)$", zeile)
        if not treffer:
            continue
        if treffer[2] != "|":
            bloecke.append(treffer[2])
            continue
        einzug, block = len(treffer[1]), []
        for folgend in zeilen[nr + 1 :]:
            if folgend.strip() and len(folgend) - len(folgend.lstrip()) <= einzug:
                break
            block.append(folgend)
        bloecke.append("\n".join(block))
    return bloecke


@pytest.mark.parametrize("datei", WORKFLOWS, ids=lambda p: p.name)
def test_keine_ausdruecke_in_run_bloecken(datei):
    """${{ … }} wird vor der Shell eingesetzt; Werte aus dem Repository (etwa __version__ aus
    einem PR) könnten so Befehle einschleusen. Alles nur über env."""
    bloecke = run_bloecke(datei.read_text(encoding="utf-8"))
    assert bloecke
    for block in bloecke:
        assert "${{" not in block, block[:120]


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


# --- Release-Schwelle für Schwachstellen und Ausnahmen

GRYPE = (WURZEL / ".grype.yaml").read_text(encoding="utf-8")
PRUEFDATUM = re.compile(r"Prüfen bis (\d{4}-\d{2}-\d{2})")


def grype_regeln() -> list[str]:
    """Regelblöcke aus .grype.yaml (Zeilen ab „  - vulnerability:“ bis zur nächsten)."""
    teil = GRYPE.split("\nignore:\n", 1)[1]
    return [b for b in re.split(r"\n  - ", "\n" + teil) if b.startswith("vulnerability:")]


def test_schwelle_fest_high_ohne_repo_variable_und_ohne_nur_fix():
    assert re.search(r"^  GRYPE_SCHWELLE: high$", TEXT, re.M)
    assert "vars.GRYPE_SCHWELLE" not in TEXT
    assert "only-fixed" not in TEXT
    schwellen = re.findall(r"fail-build: true\n(\s+.*\n){0,3}", TEXT)
    assert len(schwellen) == 2  # Pull Request und Nachweis nach dem Push


def test_jeder_grype_lauf_nutzt_die_ausnahmedatei():
    laeufe = re.findall(r"uses: anchore/scan-action@\S+.*\n\s+with:\n((?:\s{10}.*\n)+)", TEXT)
    assert len(laeufe) == 4
    for lauf in laeufe:
        assert "config: .grype.yaml" in lauf


REGEL = re.compile(
    r"vulnerability: (?P<cve>(?:CVE|GHSA)-[\w-]+)\n"
    r"    fix-state: (?P<fix>fixed|not-fixed|wont-fix|unknown)\n"
    r"    package:\n"
    r'      name: "\^\((?P<namen>[^"]+)\)\$"\n'
    r'      version: "(?P<version>[^"]+)"\n'
    r"      type: (?P<typ>deb|binary)\n"
    r'    reason: "(?P<grund>[^"]+)"\n?$'
)


def test_jede_ausnahme_ist_eng_gebunden_und_belegt():
    """Grype verknüpft alle Felder einer Regel mit UND. Jede Regel bindet deshalb CVE,
    Fix-Status, verankerte Paketnamen, exakte Version und Typ: Ein neues Basis-Image (andere
    Version) oder ein Fix von Debian (anderer Fix-Status) lässt den Fund wieder auftauchen.
    Die Begründung nennt Entscheidung, Quelle, Verantwortlichen und Prüfdatum."""
    regeln = grype_regeln()
    assert regeln, "keine Regeln gefunden"
    gesehen = set()
    for regel in regeln:
        teile = REGEL.match(regel.strip("\n") + "\n")
        assert teile, f"Regel nicht eng gebunden oder anders aufgebaut: {regel[:80]}"
        cve, grund = teile["cve"], teile["grund"]
        for feld in ("Entscheidung: ", "Quelle: ", "Verantwortlich: "):
            assert feld in grund, f"{cve}: „{feld.strip()}“ fehlt im Grund"
        assert PRUEFDATUM.search(grund), f"{cve}: kein „Prüfen bis JJJJ-MM-TT“"
        assert all(re.fullmatch(r"[a-z0-9.+\\-]+", n) for n in teile["namen"].split("|")), cve
        assert (cve, teile["version"], teile["typ"]) not in gesehen, f"{cve}: doppelt"
        gesehen.add((cve, teile["version"], teile["typ"]))


def test_kein_pruefdatum_ist_verstrichen_oder_zu_weit_weg():
    import datetime as dt

    heute = dt.date.today()
    for datum in PRUEFDATUM.findall(GRYPE):
        tag = dt.date.fromisoformat(datum)
        assert tag >= heute, f"Ausnahme bis {datum} abgelaufen: neu bewerten (docs/betrieb.md, 11)"
        assert tag <= heute + dt.timedelta(days=120), f"Prüfdatum {datum} zu weit in der Zukunft"


def test_adresspruefung_nur_im_pull_request_mit_ganzer_historie():
    pruefen = job("pruefen")
    assert "fetch-depth: 0" in pruefen
    schritt = pruefen.split("- name: Commit-Adressen", 1)[1].split("\n      - ", 1)[0]
    assert "if: github.event_name == 'pull_request'" in schritt
    assert "github.event.pull_request.base.sha" in schritt
    assert "${{" not in schritt.split("run:", 1)[1], "Ausdrücke nur über env, nicht im Skript"


def schritt(job_text: str, name: str) -> str:
    return job_text.split(f"- name: {name}", 1)[1].split("\n      - ", 1)[0]


def test_alle_regeln_werden_gelesen():
    assert len(grype_regeln()) == GRYPE.count("  - vulnerability:")


def test_tag_push_prueft_tagger_und_ganze_historie_vor_allem_anderen():
    pruefen = job("pruefen")
    tag = schritt(pruefen, "Tag-Adressen")
    assert "if: startsWith(github.ref, 'refs/tags/v')" in tag
    assert "autoren-pruefen.sh --tag" in tag
    assert "${{" not in tag.split("run:", 1)[1]
    geheimnisse = schritt(pruefen, "Geheimnisse")
    assert 'geheimnisse-pruefen.sh "$BASIS" "$KOPF"' in geheimnisse  # PR
    assert re.search(r"else\n\s+bash \.github/skripte/geheimnisse-pruefen\.sh\n", geheimnisse)
    assert "if:" not in geheimnisse.split("run:", 1)[0]  # läuft bei PR und Tag
    # Image und Release hängen an diesem Job.
    assert "needs: pruefen" in job("image")
    assert "needs: [pruefen, image]" in job("veroeffentlichen")


def test_jeder_scan_wird_auf_aussagekraft_geprueft():
    pruefungen = re.findall(r"run: python3 \.github/skripte/scan-pruefen\.py (.+)", TEXT)
    assert len(pruefungen) == 2  # Pull Request und Nachweis nach dem Push
    assert "sbom.cdx.json grype-schwelle.json" in pruefungen[0]
    assert '"$SBOM_NAME.cdx.json"' in pruefungen[1]
    for aufruf in pruefungen:
        assert '--arch "$ARCH"' in aufruf and "--spdx" in aufruf


def test_image_traegt_den_vollen_commit_und_wird_darauf_geprueft():
    assert TEXT.count("REVISION=${{ steps.args.outputs.revision }}") == 2
    assert TEXT.count('image-pruefen.sh "$') == 2
    for aufruf in re.findall(r"image-pruefen\.sh .*", TEXT):
        assert aufruf.endswith('"$ERWARTET" "$REVISION"'), aufruf
    assert TEXT.count("REVISION: ${{ ") == 2  # über env an image-pruefen.sh
    assert "revision: ${{ steps.args.outputs.revision }}" in job("veroeffentlichen")


@pytest.mark.parametrize(
    "name",
    ["pruefen", "image", "veroeffentlichen", "nachweis", "markieren", "signieren", "release"],
)
def test_jeder_job_mit_repository_skript_checkt_vorher_aus(name):
    """Ein Job läuft auf eigenem Runner; ohne Checkout fehlen die Skripte."""
    text = job(name)
    aufrufe = [m.start() for m in re.finditer(r"(?:bash|python3) \.github/skripte/", text)]
    if aufrufe:
        checkout = text.find("uses: actions/checkout@")
        assert 0 <= checkout < aufrufe[0], f"{name}: Skript vor dem Checkout"
        assert "persist-credentials: false" in text[checkout : checkout + 200]
