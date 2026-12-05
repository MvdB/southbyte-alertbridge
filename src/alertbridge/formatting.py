# SPDX-License-Identifier: MIT
"""Slack-Nutzlast → Text, Slack-mrkdwn → Markdown und Klartext, Aufteilen in Stücke.

Umgesetzt wird nur, was der Auftrag nennt: ``*fett*`` → ``**fett**`` (außerhalb von
Code), ``<url|text>`` → ``[text](url)``, ``<url>`` bleibt, ``&lt;``/``&gt;``/``&amp;``
werden dekodiert. Alles andere bleibt unverändert, mit einer Ausnahme: Linkziele außer
``http://``, ``https://``, ``mailto:`` und ``#`` werden entschärft (``_links_entschaerfen``).
"""

import re

MAX_STUECKE = 5
KUERZUNGSHINWEIS = "\n… (gekürzt)"
# Präfix ab dem zweiten Stück, z. B. „(2/3) “; bei höchstens 5 Stücken immer 6 Zeichen.
PRAEFIX_LAENGE = len(f"({MAX_STUECKE}/{MAX_STUECKE}) ")

# Codeblöcke (```…```) und Inline-Code (`…`) bleiben von der Umsetzung ausgenommen.
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
# Slack-fett: Stern an Wortgrenze, Inhalt ohne Stern und Zeilenumbruch, kein Leerraum innen
# am Rand. ``**schon Markdown**`` und ``2*3*4`` passen deshalb nicht.
_FETT = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![\w*])")
_LINK_MIT_TEXT = re.compile(r"<((?:https?://|mailto:)[^<>|\s]+)\|([^<>]+)>")
# Für den Klartext
_MD_FETT = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_MD_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_MD_AUTOLINK = re.compile(r"<((?:https?://|mailto:)[^<>\s]+)>")
_MD_CODEBLOCK = re.compile(r"```[^\n`]*\n?(.*?)```", re.S)
_MD_CODE = re.compile(r"`([^`\n]*)`")

TEXTFELDER = ("text", "attachments")
# Felder einer Slack-Nutzlast, die die Bridge kennt, aber nicht auswertet. Nur diese Namen
# erscheinen im Log; andere Schlüssel stammen frei vom Absender und werden nur gezählt.
SLACK_FELDER = frozenset(
    {
        "blocks",
        "channel",
        "icon_emoji",
        "icon_url",
        "mrkdwn",
        "thread_ts",
        "unfurl_links",
        "unfurl_media",
        "username",
    }
)
# Linkziele, die der Markdown-Text enthalten darf: Webadressen, E-Mail und Sprungziele in der
# Seite. Alle anderen (javascript:, data:, file:, relative Pfade, per Entität oder Leerraum
# verschleierte Schemata) bekommen ein „#“ vorangestellt und werden so zum Sprung innerhalb der
# Seite. Erkannt wird nach CommonMark: Inline-Links und Bilder („](ziel)“), Autolinks
# („<schema:…>“) und Link-Definitionen („[name]: ziel“ als ganze Zeile). Wie der Rainbow-Client
# Markdown darstellt und ob er Linkziele selbst prüft, ist nicht dokumentiert; dies ist eine
# zusätzliche Schranke.
_ERLAUBTES_ZIEL = r"(?:https?://|mailto:|#)"
_INLINE_ZIEL = re.compile(rf"\]\((?![ \t]*(?:\n[ \t]*)?<?{_ERLAUBTES_ZIEL})", re.I)
_AUTOLINK_ZIEL = re.compile(rf"<(?=[A-Za-z][A-Za-z0-9+.-]{{1,31}}:)(?!{_ERLAUBTES_ZIEL})", re.I)
_DEFINITION_ZIEL = re.compile(
    # Zeilenanfang, auch in Zitat oder Liste, Name in Klammern, Doppelpunkt, Ziel ggf. in der
    # nächsten Zeile
    r"^((?:[ \t]*(?:>|[-+*]|[0-9]{1,9}[.)]))*[ \t]*\[[^\]\n]+\]:[ \t]*(?:\n[ \t]*)?)"
    rf"(?!<?{_ERLAUBTES_ZIEL})"
    # Nur, wenn die Zeile wirklich eine Definition sein kann: ein Ziel, optional ein Titel in
    # Anführungszeichen oder Klammern, sonst nichts. „[WARN]: Platte voll“ bleibt so, wie es ist.
    r"(?=(?:<[^<>\n]*>|[^\s<]\S*)(?:[ \t]+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*$)",
    re.M | re.I,
)
# Einzelne UTF-16-Surrogate (aus JSON-Escapes wie \ud800) lassen sich nicht als UTF-8
# senden. Sie werden durch das Ersatzzeichen ersetzt, damit der Alert trotzdem ankommt.
_SURROGAT = re.compile("[\ud800-\udfff]")


def text_aus_nutzlast(nutzlast: object) -> tuple[str | None, list[str], int]:
    """Liefert den zu sendenden Text, die bekannten ignorierten Felder und die Anzahl
    unbekannter Felder.

    ``text`` hat Vorrang; fehlt es, gilt je Anhang ``fallback``, ersatzweise ``title`` und
    ``text``. ``None`` heißt: nichts Verwertbares (→ 400).
    """
    if not isinstance(nutzlast, dict):
        return None, [], 0
    ignoriert = sorted(str(k) for k in nutzlast if k in SLACK_FELDER)
    unbekannt = sum(1 for k in nutzlast if k not in SLACK_FELDER and k not in TEXTFELDER)
    text = nutzlast.get("text")
    if isinstance(text, str) and text.strip():
        if "attachments" in nutzlast:
            ignoriert = sorted([*ignoriert, "attachments"])
        return _ohne_surrogate(text.strip()), ignoriert, unbekannt
    teile: list[str] = []
    anhaenge = nutzlast.get("attachments")
    for anhang in anhaenge if isinstance(anhaenge, list) else []:
        if not isinstance(anhang, dict):
            continue
        fallback = _text(anhang.get("fallback"))
        if fallback:
            teile.append(fallback)
            continue
        titel = _text(anhang.get("title"))
        inhalt = _text(anhang.get("text"))
        titel_und_text = "\n".join(t for t in (titel, inhalt) if t)
        if titel_und_text:
            teile.append(titel_und_text)
    return (_ohne_surrogate("\n\n".join(teile)) or None), ignoriert, unbekannt


def _text(wert: object) -> str:
    return wert.strip() if isinstance(wert, str) else ""


def _ohne_surrogate(text: str) -> str:
    return _SURROGAT.sub("\N{REPLACEMENT CHARACTER}", text)


def slack_zu_markdown(text: str) -> str:
    teile: list[str] = []
    pos = 0
    for code in _CODE.finditer(text):
        teile.append(_ausserhalb_code(text[pos : code.start()]))
        teile.append(_entitaeten(code.group()))
        pos = code.end()
    teile.append(_ausserhalb_code(text[pos:]))
    return _links_entschaerfen("".join(teile))


def _links_entschaerfen(markdown: str) -> str:
    """Stellt Linkzielen außer ``http://``, ``https://``, ``mailto:`` und ``#`` ein ``#``
    voran. Läuft über den ganzen Text, auch über Code: Was die Bridge für Code hält, muss der
    Renderer nicht genauso sehen (z. B. ```` ``` ```` mitten in der Zeile). Ändert erlaubte
    Ziele nicht und ist idempotent, weil ``#`` selbst erlaubt ist."""
    markdown = _INLINE_ZIEL.sub("](#", markdown)
    markdown = _AUTOLINK_ZIEL.sub("<#", markdown)
    return _DEFINITION_ZIEL.sub(r"\1#", markdown)


def _ausserhalb_code(text: str) -> str:
    text = _LINK_MIT_TEXT.sub(lambda m: f"[{m[2]}]({m[1]})", text)
    text = _FETT.sub(r"**\1**", text)
    return _entitaeten(text)


def _entitaeten(text: str) -> str:
    # &amp; zuletzt, sonst würde aus „&amp;lt;“ fälschlich „<“.
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def markdown_zu_klartext(markdown: str) -> str:
    """Markdown ohne Auszeichnungen, für Clients ohne Markdown-Darstellung."""
    text = _MD_CODEBLOCK.sub(r"\1", markdown)
    text = _MD_CODE.sub(r"\1", text)
    text = _MD_FETT.sub(r"\1", text)
    text = _MD_LINK.sub(r"\1 (\2)", text)
    return _MD_AUTOLINK.sub(r"\1", text)


def zerlegen(text: str, budget_erstes: int, budget_rest: int) -> list[str]:
    """Zerlegt an Zeilengrenzen; ``"".join(ergebnis) == text``.

    Jedes Stück endet am Zeilenumbruch, der es vom nächsten trennt; ohne diesen einen
    Umbruch ist es höchstens so lang wie sein Budget. Nur eine einzelne Zeile, die länger
    ist als das Budget, wird mitten in der Zeile getrennt.
    """
    stuecke: list[str] = []
    aktuell = ""
    # Nur „\n“ trennt Zeilen (splitlines kennt weitere Trenner, die hier Inhalt sind).
    zeilen = text.split("\n")
    zeilen = [z + "\n" for z in zeilen[:-1]] + ([zeilen[-1]] if zeilen[-1] else [])
    for zeile in zeilen:
        budget = budget_erstes if not stuecke else budget_rest
        if aktuell and len(aktuell) + len(zeile.removesuffix("\n")) > budget:
            stuecke.append(aktuell)
            aktuell = ""
            budget = budget_rest
        while len(zeile.removesuffix("\n")) > budget:
            stuecke.append(zeile[:budget])
            zeile = zeile[budget:]
            budget = budget_rest
        aktuell += zeile
    if aktuell or not stuecke:
        stuecke.append(aktuell)
    return stuecke


def aufteilen(markdown: str, limit: int) -> list[str]:
    """Stücke ≤ ``limit`` Zeichen inklusive Präfix ``(k/n)`` ab dem zweiten Stück.

    Mehr als ``MAX_STUECKE`` Stücke werden gekürzt; das letzte endet dann mit Hinweis.
    """
    roh = zerlegen(markdown, limit, limit - PRAEFIX_LAENGE)
    stuecke = [s.strip("\n") for s in roh]
    stuecke = [s for s in stuecke if s] or [""]
    if len(stuecke) > MAX_STUECKE:
        stuecke = stuecke[:MAX_STUECKE]
        platz = limit - PRAEFIX_LAENGE - len(KUERZUNGSHINWEIS)
        letztes = stuecke[-1]
        if len(letztes) > platz:
            umbruch = letztes.rfind("\n", 0, platz + 1)
            letztes = letztes[: umbruch if umbruch > 0 else platz]
        stuecke[-1] = letztes + KUERZUNGSHINWEIS
    anzahl = len(stuecke)
    if anzahl == 1:
        return stuecke
    return [s if k == 1 else f"({k}/{anzahl}) {s}" for k, s in enumerate(stuecke, start=1)]
