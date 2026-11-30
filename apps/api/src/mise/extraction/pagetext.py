"""Visible text of a web page for the LLM fallback (SSD 4.2): chrome stripped, whitespace
collapsed, cut to a fixed size. Pure functions, stdlib parser only."""

import html
import re
from html.parser import HTMLParser

MAX_PAGE_CHARS = 6000
_SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "template", "iframe"}
_BREAKS = {
    "p", "div", "br", "li", "tr", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "table", "main", "dt", "dd",
}  # fmt: skip


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skip = dict.fromkeys(_SKIP, 0)
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._skip:
            self._skip[tag] += 1
        elif tag == "title":
            self._in_title = True
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip:
            self._skip[tag] = max(self._skip[tag] - 1, 0)
        elif tag == "title":
            self._in_title = False
        elif tag in _BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title.append(data)
        elif not any(self._skip.values()):
            self.parts.append(data)


def collapse(text: str) -> str:
    """Spaces collapsed within lines, blank lines dropped."""
    lines = (re.sub(r"[ \t\r\f\v ]+", " ", line).strip() for line in text.split("\n"))
    return "\n".join(line for line in lines if line)


def page_text(page: str, limit: int = MAX_PAGE_CHARS) -> tuple[str, str]:
    """(title, body text) of a page; the body is cleaned and cut to `limit` characters."""
    parser = _Text()
    try:
        parser.feed(page)
        parser.close()
    except Exception:  # noqa: BLE001 - malformed markup must never fail an import
        pass
    title = collapse(html.unescape("".join(parser.title)))[:300]
    return title, collapse("".join(parser.parts))[:limit]
