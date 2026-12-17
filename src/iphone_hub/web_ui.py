"""Inline the console CSS and JavaScript into one self-contained HTML response."""

from __future__ import annotations

from pathlib import Path


_STATIC = Path(__file__).resolve().parent / "static"


def _read(name: str) -> str:
    return (_STATIC / name).read_text(encoding="utf-8")


WEB_UI_HTML: str = (
    _read("index.html")
    .replace("/*__STYLE__*/", _read("style.css"))
    .replace("/*__SCRIPT__*/", _read("app.js"))
)
