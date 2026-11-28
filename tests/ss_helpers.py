"""Shared helpers for the Subsequence pipeline tests (not a conftest, so it
cannot collide with other test modules in this directory)."""

from __future__ import annotations

import pytest

from subsequence.edgar import fixtures_dir

FIXTURES = fixtures_dir()
needs_fixtures = pytest.mark.skipif(
    FIXTURES is None, reason="fixtures not available (set SUBSEQUENCE_FIXTURES to the fixtures directory)")


def ix_doc(body: str) -> bytes:
    """Wrap body HTML in a minimal inline-XBRL document."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL" '
        'xmlns:us-gaap="http://fasb.org/us-gaap/2024"><head><title>t</title></head><body>'
        '<div style="display:none"><ix:header><ix:hidden>HIDDEN</ix:hidden></ix:header></div>'
        + body + "</body></html>").encode("utf-8")


def p(text: str, bold: bool = False, **attrs) -> str:
    style = "font-weight:700" if bold else "font-weight:400"
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<div{extra}><span style="{style}">{text}</span></div>'


def page_break(page_no: int, header: str = "") -> str:
    out = f'<div style="text-align:center"><span>{page_no}</span></div>'
    out += '<div style="height:42pt"><hr style="page-break-after:always"/></div>'
    if header:
        out += f"<div><span>{header}</span></div>"
    return out
