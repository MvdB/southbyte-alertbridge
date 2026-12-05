# SPDX-License-Identifier: MIT
import json
import random

import pytest

from alertbridge.formatting import (
    KUERZUNGSHINWEIS,
    MAX_STUECKE,
    PRAEFIX_LAENGE,
    aufteilen,
    markdown_zu_klartext,
    slack_zu_markdown,
    text_aus_nutzlast,
    zerlegen,
)

# Nachgebaut nach dem Format der Slack-Alerts von LiteLLM (Referenzfall, keine echten Daten).
LITELLM_TEXT = (
    "[Num Alerts: 2]\n\n"
    "Alert type: `llm_exceptions`\n"
    "Level: `High`\n"
    "Timestamp: `14:03:22`\n\n"
    "Message: LLM-Aufruf fehlgeschlagen: *Zeitüberschreitung* beim Anbieter 🔥\n\n"
    "Proxy URL: `https://gateway.beispiel.invalid`"
)
LITELLM_BUDGET = "Budget Alert: `user_budget` 🚨\n*Ausgaben:* `12.5`\n*Budget:* `10.0`"


def test_litellm_alert():
    markdown = slack_zu_markdown(LITELLM_TEXT)
    assert markdown == LITELLM_TEXT.replace("*Zeitüberschreitung*", "**Zeitüberschreitung**")
    assert markdown_zu_klartext(markdown) == (
        "[Num Alerts: 2]\n\n"
        "Alert type: llm_exceptions\n"
        "Level: High\n"
        "Timestamp: 14:03:22\n\n"
        "Message: LLM-Aufruf fehlgeschlagen: Zeitüberschreitung beim Anbieter 🔥\n\n"
        "Proxy URL: https://gateway.beispiel.invalid"
    )


def test_litellm_budget_alert():
    assert slack_zu_markdown(LITELLM_BUDGET) == (
        "Budget Alert: `user_budget` 🚨\n**Ausgaben:** `12.5`\n**Budget:** `10.0`"
    )


def test_generisches_slack_beispiel():
    url = "https://ci.beispiel.invalid/lauf/42?a=1&b=2"
    text = f"*Deployment* fertig: <{url.replace('&', '&amp;')}|Lauf 42> &amp; Tests grün ✅"
    markdown = slack_zu_markdown(text)
    assert markdown == f"**Deployment** fertig: [Lauf 42]({url}) & Tests grün ✅"
    assert markdown_zu_klartext(markdown) == f"Deployment fertig: Lauf 42 ({url}) & Tests grün ✅"


@pytest.mark.parametrize(
    ("slack", "markdown"),
    [
        ("`*nicht fett*` und *fett*", "`*nicht fett*` und **fett**"),
        ("```\n*bleibt* im Block\n```", "```\n*bleibt* im Block\n```"),
        ("a &lt;b&gt; &amp;lt;", "a <b> &lt;"),
        ("`a &lt; b`", "`a < b`"),
        ("<https://beispiel.invalid/x>", "<https://beispiel.invalid/x>"),
        ("<!channel> Achtung <@U123>", "<!channel> Achtung <@U123>"),
        ("2*3*4 bleibt", "2*3*4 bleibt"),
        ("* Liste", "* Liste"),
        ("**schon Markdown**", "**schon Markdown**"),
        ("*Größe*: *Ölstand*!", "**Größe**: **Ölstand**!"),
        ("<mailto:team@beispiel.invalid|Team>", "[Team](mailto:team@beispiel.invalid)"),
    ],
)
def test_slack_zu_markdown(slack, markdown):
    assert slack_zu_markdown(slack) == markdown


TAB = "\t"


@pytest.mark.parametrize(
    ("slack", "markdown"),
    [
        # Inline-Links und Bilder
        ("[ok](javascript:alert(1))", "[ok](#javascript:alert(1))"),
        ("![bild](data:image/png;base64,AAAA)", "![bild](#data:image/png;base64,AAAA)"),
        ("[x]( JavaScript:alert(1))", "[x](# JavaScript:alert(1))"),
        ("[x](\njavascript:alert(1))", "[x](#\njavascript:alert(1))"),
        (f"[x](<java{TAB}script:alert(1)>)", f"[x](#<java{TAB}script:alert(1)>)"),
        ("[x](&#106;avascript:alert(1))", "[x](#&#106;avascript:alert(1))"),
        ("[x](/relativ)", "[x](#/relativ)"),
        # Autolinks, auch aus Entitäten und aus Slack-Links mit anderem Schema
        ("<javascript:alert(1)>", "<#javascript:alert(1)>"),
        ("&lt;javascript:alert(1)&gt;", "<#javascript:alert(1)>"),
        ("<javascript:alert(1)|klick>", "<#javascript:alert(1)|klick>"),
        # Link-Definitionen, auch in Zitat und Liste
        ("[r]: javascript:alert(1)", "[r]: #javascript:alert(1)"),
        ('> [r]: data:x "Titel"', '> [r]: #data:x "Titel"'),
        ("- [r]:\n  vbscript:x", "- [r]:\n  #vbscript:x"),
        # Linktext eines Slack-Links, der selbst ein Linkziel einschleust
        (
            "<https://ok.beispiel.invalid|a](javascript:x>",
            "[a](#javascript:x](https://ok.beispiel.invalid)",
        ),
        # Auch in Code: Was die Bridge für Code hält, sieht der Renderer womöglich anders.
        ("`[x](javascript:1)`", "`[x](#javascript:1)`"),
        ("x ```\n\n[a](javascript:1)\n\n```", "x ```\n\n[a](#javascript:1)\n\n```"),
    ],
)
def test_linkziele_ausser_web_mail_und_anker_werden_entschaerft(slack, markdown):
    assert slack_zu_markdown(slack) == markdown
    assert slack_zu_markdown(markdown) == markdown


@pytest.mark.parametrize(
    "text",
    [
        "[x](https://ok.beispiel.invalid/a?b=1)",
        "[x](HTTPS://OK.BEISPIEL.INVALID)",
        "[x](http://ok.beispiel.invalid)",
        "[x](mailto:team@beispiel.invalid)",
        "[x](#anker)",
        "[x]( <https://ok.beispiel.invalid>)",
        "<https://ok.beispiel.invalid>",
        "<mailto:team@beispiel.invalid>",
        "<team@beispiel.invalid>",
        "[r]: https://ok.beispiel.invalid",
        "[WARN]: Platte voll",
        "[INFO]: (gleich wieder da",
        "Status [OK] (2 von 3 Knoten)",
        "[Num Alerts: 2]",
        "Zeit 10:30, Quote 3:1",
    ],
)
def test_erlaubte_linkziele_und_normaler_text_bleiben(text):
    assert slack_zu_markdown(text) == text


def test_klartext_zeigt_entschaerftes_ziel():
    markdown = slack_zu_markdown("[ok](javascript:alert(1))")
    assert markdown_zu_klartext(markdown) == "ok (#javascript:alert(1))"


def test_klartext_aus_codeblock_und_autolink():
    assert markdown_zu_klartext("```text\nZeile\n```\n<https://beispiel.invalid>") == (
        "Zeile\n\nhttps://beispiel.invalid"
    )


# --- Nutzlast


def test_text_hat_vorrang_vor_anhaengen():
    nutzlast = {"text": " Hallo ", "attachments": [{"fallback": "x"}]}
    assert text_aus_nutzlast(nutzlast) == ("Hallo", ["attachments"], 0)


def test_anhaenge_fallback_sonst_titel_und_text():
    nutzlast = {
        "attachments": [
            {"fallback": "Kurzfassung", "title": "nicht genutzt", "color": "#ff0000"},
            {"title": "Titel", "text": "Inhalt"},
            {"text": "nur Text"},
            "kein Objekt",
            {"color": "#00ff00"},
        ]
    }
    assert text_aus_nutzlast(nutzlast) == ("Kurzfassung\n\nTitel\nInhalt\n\nnur Text", [], 0)


def test_zusaetzliche_felder_werden_als_ignoriert_gemeldet():
    nutzlast = {"text": "x", "blocks": [], "username": "u", "icon_emoji": ":x:", "channel": "#c"}
    assert text_aus_nutzlast(nutzlast)[1:] == (["blocks", "channel", "icon_emoji", "username"], 0)


def test_unbekannte_felder_nur_gezaehlt_nie_mit_namen():
    nutzlast = {"text": "x", "username": "u", "GeheimerName": 1, "noch_einer": {}}
    assert text_aus_nutzlast(nutzlast)[1:] == (["username"], 2)


@pytest.mark.parametrize(
    "nutzlast",
    [
        {"text": "Alarm \ud800 Ende"},
        {"attachments": [{"fallback": "Alarm \ud800 Ende"}]},
        {"attachments": [{"title": "Alarm \ud800", "text": "Ende"}]},
    ],
    ids=["text", "fallback", "titel"],
)
def test_einzelne_surrogate_werden_ersetzt(nutzlast):
    text = text_aus_nutzlast(nutzlast)[0]
    assert "�" in text and "\ud800" not in text
    text.encode("utf-8")


def test_surrogatpaare_aus_json_bleiben_erhalten():
    text = text_aus_nutzlast(json.loads('{"text": "Feuer \\ud83d\\udd25"}'))[0]
    assert text == "Feuer 🔥"


@pytest.mark.parametrize(
    "nutzlast",
    [
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 5},
        {"attachments": []},
        {"attachments": "x"},
        [],
        "x",
        None,
    ],
)
def test_nichts_verwertbares(nutzlast):
    assert text_aus_nutzlast(nutzlast)[0] is None


# --- Aufteilen


def test_kurzer_text_ein_stueck_ohne_praefix():
    assert aufteilen("Zeile 1\nZeile 2", 100) == ["Zeile 1\nZeile 2"]


def test_aufteilen_an_zeilengrenzen_mit_praefix_ab_dem_zweiten_stueck():
    zeilen = [f"Zeile {i:02d}: " + "x" * 40 for i in range(6)]  # je 50 Zeichen
    stuecke = aufteilen("\n".join(zeilen), 110)
    assert stuecke == [
        "\n".join(zeilen[0:2]),
        "(2/3) " + "\n".join(zeilen[2:4]),
        "(3/3) " + "\n".join(zeilen[4:6]),
    ]


def test_zu_lange_einzelzeile_wird_mitten_getrennt():
    stuecke = aufteilen("a" * 250, 100)
    assert stuecke == ["a" * 100, "(2/3) " + "a" * 94, "(3/3) " + "a" * 56]


def test_mehr_als_fuenf_stuecke_werden_gekuerzt():
    text = "\n".join(f"Zeile {i:03d} " + "y" * 80 for i in range(40))
    stuecke = aufteilen(text, 200)
    assert len(stuecke) == MAX_STUECKE
    assert stuecke[-1].startswith(f"({MAX_STUECKE}/{MAX_STUECKE}) ")
    assert stuecke[-1].endswith(KUERZUNGSHINWEIS)
    assert all(len(s) <= 200 for s in stuecke)


def test_leerzeilen_an_stueckgrenzen_entfallen():
    stuecke = aufteilen("a" * 90 + "\n\n\n" + "b" * 90, 100)
    assert stuecke == ["a" * 90, "(2/2) " + "b" * 90]


# --- Eigenschaften (zufällige Eingaben, feste Seeds)

# Ohne Auszeichnungen: kein *, `, <, &, und kein [ (sonst entstehen Markdown-Links „[x](y)“).
ZEICHEN = "abcxyzäöüßABC0123 .,:;!?-_(){}#%/🔥✅"
SLACK_ZEICHEN = ZEICHEN + "[]**``"


def zufallstext(rnd: random.Random, zeichen: str) -> str:
    zeilen = []
    for _ in range(rnd.randint(0, 60)):
        laenge = rnd.choice([0, rnd.randint(1, 80), rnd.randint(80, 600)])
        zeilen.append("".join(rnd.choice(zeichen) for _ in range(laenge)))
    return "\n".join(zeilen)


@pytest.mark.parametrize("seed", range(300))
def test_eigenschaften_aufteilen(seed):
    rnd = random.Random(seed)
    text = zufallstext(rnd, ZEICHEN)
    limit = rnd.randint(100, 1200)
    roh = zerlegen(text, limit, limit - PRAEFIX_LAENGE)
    # Zusammenfügen ergibt den Inhalt, Reihenfolge erhalten.
    assert "".join(roh) == text
    for nr, stueck in enumerate(roh):
        budget = limit if nr == 0 else limit - PRAEFIX_LAENGE
        assert len(stueck.removesuffix("\n")) <= budget
    stuecke = aufteilen(text, limit)
    assert all(len(s) <= limit for s in stuecke)
    assert 1 <= len(stuecke) <= MAX_STUECKE
    inhalt = [s.strip("\n") for s in roh if s.strip("\n")] or [""]
    if len(inhalt) <= MAX_STUECKE:
        n = len(inhalt)
        assert stuecke == [
            s if k == 1 or n == 1 else f"({k}/{n}) {s}" for k, s in enumerate(inhalt, 1)
        ]
    else:
        assert stuecke[-1].endswith(KUERZUNGSHINWEIS)


@pytest.mark.parametrize("seed", range(200))
def test_eigenschaft_text_ohne_slack_markup_bleibt_unveraendert(seed):
    text = zufallstext(random.Random(seed), ZEICHEN)
    assert slack_zu_markdown(text) == text
    assert markdown_zu_klartext(text) == text


@pytest.mark.parametrize("seed", range(200))
def test_eigenschaft_umsetzung_ist_idempotent(seed):
    text = zufallstext(random.Random(seed), SLACK_ZEICHEN)
    einmal = slack_zu_markdown(text)
    assert slack_zu_markdown(einmal) == einmal
