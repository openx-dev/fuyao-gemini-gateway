"""Guard rails for the vanilla-JS admin templates.

The console ships no jQuery: app.js defines ``$`` as ``querySelector``. A
stray ``$(...).html(...)`` therefore throws at click time and silently breaks
the page (it once broke the F05 diagnostics button).
"""

from __future__ import annotations

import re
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[2] / "app" / "admin" / "templates"


def test_templates_never_use_jquery_style_html():
    offenders = []
    pattern = re.compile(r"\$\([^)]*\)\.html\(")
    for tpl in TEMPLATES.glob("*.html"):
        for i, line in enumerate(tpl.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                offenders.append(f"{tpl.name}:{i}")
    assert not offenders, f"jQuery-style .html() calls (use innerHTML): {offenders}"
