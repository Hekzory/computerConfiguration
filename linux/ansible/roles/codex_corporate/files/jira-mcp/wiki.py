def _html_to_text(raw: str) -> str:
    """Plain text from Jira's rendered HTML (good enough for eyeballing markup)."""
    import html as _html
    import re as _re

    txt = _re.sub(r"</(p|li|h[1-6]|div|tr)>", "\n", raw or "")
    txt = _re.sub(r"<li>", "* ", txt)
    txt = _re.sub(r"<br\s*/?>", "\n", txt)
    txt = _re.sub(r"<[^>]+>", "", txt)
    txt = _html.unescape(txt)
    return _re.sub(r"\n{3,}", "\n\n", txt).strip()


def _rendered_warnings(txt: str) -> list[str]:
    """Heuristics for the classic breakages in already-rendered text."""
    warns = []
    if "{{" in txt or "}}" in txt:
        warns.append("literal '{{' or '}}' in rendered text — monospace markup broke "
                     "(place escaped braces outside monospace or use {noformat})")
    return warns


_WIKI_MACROS = ("code", "noformat", "quote", "panel", "color", "anchor", "toc", "csv", "table")


def lint_wiki(text: str) -> list[str]:
    """Return warnings for macros and braces which Jira renders unexpectedly."""
    import re as _re

    warns: list[str] = []
    # drop {code…}…{code} / {noformat}…{noformat} blocks: braces are literal there
    body = _re.sub(r"\{(code|noformat)(?::[^}]*)?\}.*?\{\1\}", " ", text, flags=_re.S)
    # {{…}} spans: inner unescaped braces break monospace
    spans = []
    for m in _re.finditer(r"\{\{(.+?)\}\}", body, flags=_re.S):
        inner = m.group(1)
        if _re.search(r"[{}]", inner):
            warns.append("braces inside {{…}} break monospace (even escaped: the closing '}}' "
                         f"is matched first): {{{{{inner[:60]}}}}} — move the text out of "
                         "{{…}} and escape braces as \\{ \\}, or use {noformat}")
        spans.append((m.start(), m.end()))
    # single {…} in the rest of the text = macro → line breaks
    rest = list(body)
    for a, b in spans:
        rest[a:b] = " " * (b - a)
    rest_s = "".join(rest)
    for m in _re.finditer(r"(?<!\\)\{([^{}\n]*)\}", rest_s):
        name = m.group(1).split(":")[0].strip().lower()
        if name in _WIKI_MACROS:
            continue
        warns.append("single {…} in plain text is parsed as a macro and breaks the line: "
                     + repr(m.group(0)[:60]) + " — escape both braces: metric\\{a,b\\}")
    return warns
