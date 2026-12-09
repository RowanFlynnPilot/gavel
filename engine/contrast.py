"""WCAG contrast for the colours a newsroom picks.

A theme's primary or a board's accent is chosen as a brand colour, not as a
text colour: a light teal that looks right on a masthead fails as 12px text
on cream and under a white label. `readable` keeps the hue and deepens the
colour in small steps until it has 4.5:1 (WCAG AA) against what it sits on; a
colour that already passes comes back untouched.

The same arithmetic as `_readable` in frontend/src/App.jsx, so a board's
colour on a static page is the one the tracker shows. (A three-digit colour
is deepened here too; the frontend leaves those as written.)
"""

from __future__ import annotations

import re

AA_TEXT = 4.5
WHITE = "#ffffff"
_HEX3 = re.compile(r"[0-9a-fA-F]{3}")
_HEX6 = re.compile(r"[0-9a-fA-F]{6}")


def _rgb(colour: str) -> tuple[int, int, int] | None:
    n = (colour or "").strip().lstrip("#")
    if _HEX3.fullmatch(n):
        n = "".join(c * 2 for c in n)
    if not _HEX6.fullmatch(n):
        return None
    return int(n[0:2], 16), int(n[2:4], 16), int(n[4:6], 16)


def luminance(colour: str) -> float | None:
    """WCAG 2 relative luminance of "#rgb" / "#rrggbb"; None for anything else."""
    rgb = _rgb(colour)
    if rgb is None:
        return None
    lin = [v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in (c / 255 for c in rgb)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float | None:
    """WCAG contrast ratio (1 to 21) of two hex colours; None if either isn't hex."""
    la, lb = luminance(a), luminance(b)
    if la is None or lb is None:
        return None
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _js_round(x: float) -> int:
    """Math.round: halves go up (Python's round sends them to the even number)."""
    return int(x + 0.5)


def readable(colour: str, against: str, minimum: float = AA_TEXT) -> str:
    """`colour`, darkened 3% at a time until it has `minimum` contrast against
    `against`. Unchanged when it already has, or when either isn't a hex colour."""
    out = colour
    for _ in range(60):
        ratio = contrast(out, against)
        if ratio is None or ratio >= minimum:
            return out
        out = "#" + "".join(f"{max(0, min(255, _js_round(c * 0.97))):02x}" for c in _rgb(out))
    return out


def readable_both_ways(colour: str, background: str) -> str:
    """Deep enough to be text on `background` and to carry a white label."""
    return readable(readable(colour, background), WHITE)
