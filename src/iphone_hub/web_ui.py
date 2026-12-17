"""Assemble the single-response console, including when loaded through runpy."""

from pathlib import Path


_STATIC = Path(__file__).resolve().parent / "static"


def _read(name: str) -> str:
    return (_STATIC / name).read_text(encoding="utf-8")


WEB_UI_HTML = (
    _read("index.html")
    .replace("/*__STYLE__*/", _read("style.css"))
    .replace("/*__SCRIPT__*/", _read("app.js"))
)
