#!/usr/bin/env python3
"""Regenerate the assistant portraits (agents/<slug>/avatar.png).

Drawn in the nano-workos lineArt portrait style: warm-grey background, ink
outline, flat fills, blush cheeks, half-body figure holding one prop.
Needs: pip install cairosvg
Usage: python3 scripts/gen_icons.py [--svg-dir DIR]
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


# ---- shared drawing kit (same in both repos) -------------------------------
# Style derived from nano-workos dashboard/public/avatars/*.png (lineArt set):
# 512x512, warm-grey #f9f9f9 flat background, near-black ink outline with round
# caps/joins, flat colour fills, soft blush cheeks, one prop per picture.
INK = "#141414"
BG = "#f9f9f9"
BLUSH = "#f2b9ae"
SKIN = "#fffdfa"
SW = 8


def _mix(hex_a, hex_b, t):
    a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join("%02x" % round(x + (y - x) * t) for x, y in zip(a, b))


def tint(color, t=0.62):
    return _mix(color, "#ffffff", t)


def shade(color, t=0.22):
    return _mix(color, "#000000", t)


def P(d, fill="none", sw=SW, stroke=INK, extra=""):
    return '<path d="%s" fill="%s" stroke="%s" stroke-width="%s" stroke-linecap="round" stroke-linejoin="round" %s/>' % (d, fill, stroke, sw, extra)


def R(x, y, w, h, r=14, fill="#fff", sw=SW, stroke=INK, extra=""):
    return '<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s" stroke="%s" stroke-width="%s" stroke-linejoin="round" %s/>' % (x, y, w, h, r, fill, stroke, sw, extra)


def C(cx, cy, r, fill="#fff", sw=SW, stroke=INK, extra=""):
    return '<circle cx="%s" cy="%s" r="%s" fill="%s" stroke="%s" stroke-width="%s" %s/>' % (cx, cy, r, fill, stroke, sw, extra)


def E(cx, cy, rx, ry, fill="#fff", sw=SW, stroke=INK, extra=""):
    return '<ellipse cx="%s" cy="%s" rx="%s" ry="%s" fill="%s" stroke="%s" stroke-width="%s" %s/>' % (cx, cy, rx, ry, fill, stroke, sw, extra)


def L(x1, y1, x2, y2, sw=SW, stroke=INK):
    return P("M%s %sL%s %s" % (x1, y1, x2, y2), "none", sw, stroke)


def G(body, transform=""):
    return '<g transform="%s">%s</g>' % (transform, body) if transform else "<g>%s</g>" % body


def sparkle(cx, cy, r, fill="#fff", sw=SW - 1):
    d = "M%s %sQ%s %s %s %sQ%s %s %s %sQ%s %s %s %sQ%s %s %s %sZ" % (
        cx, cy - r, cx, cy, cx + r, cy, cx, cy, cx, cy + r, cx, cy, cx - r, cy, cx, cy, cx, cy - r)
    return P(d, fill, sw)


def svg_doc(body):
    return '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512"><rect width="512" height="512" fill="%s"/>%s</svg>' % (BG, body)


def render_png(svg, path, size=512):
    import cairosvg  # pip install cairosvg
    cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=str(path), output_width=size, output_height=size)


def torso(fill, collar=None):
    out = P("M92 512C92 424 128 364 208 340L256 380L304 340C384 364 420 424 420 512Z", fill)
    if collar:
        out += P("M208 340L256 410L304 340L284 330H228Z", collar)
    return out


NECK = P("M236 296V360H276V296", SKIN)


def head(hair_back="", ears=True):
    out = hair_back
    if ears:
        out += E(180, 216, 13, 20, SKIN) + E(332, 216, 13, 20, SKIN)
    out += E(256, 206, 76, 88, SKIN)
    return out


def face(glasses=False):
    out = ""
    if glasses:
        out += C(224, 210, 27, "none", 5) + C(288, 210, 27, "none", 5) + L(251, 208, 261, 208, 5)
    out += E(224, 212, 6.5, 9, INK, 0) + E(288, 212, 6.5, 9, INK, 0)
    out += P("M208 186Q224 176 240 184", "none", 5) + P("M272 184Q288 176 304 186", "none", 5)
    out += P("M256 222Q250 236 260 238", "none", 4) + P("M234 254Q256 274 278 254", "none", 5)
    out += E(198, 244, 17, 11, BLUSH, 0, "none") + E(314, 244, 17, 11, BLUSH, 0, "none")
    return out


def hand(x, y, rot=0):
    return G(E(x, y, 27, 22, SKIN) + P("M%d %dq6 -12 14 -12" % (x - 14, y - 6), "none", 4), "rotate(%d %d %d)" % (rot, x, y))


def a_engineering(a):
    hood = P("M168 372C168 330 206 316 256 316C306 316 344 330 344 372L330 392H182Z", "#aeb3bb")
    body = torso("#c9ced6") + hood
    strings = L(236, 384, 236, 430, 5) + L(276, 384, 276, 430, 5) + C(236, 436, 6, INK, 0) + C(276, 436, 6, INK, 0)
    hair = P("M178 200C168 122 212 84 262 84C320 84 348 128 336 200C330 170 318 150 298 142C268 152 228 152 200 136C190 152 182 174 178 200Z", INK) + P("M246 88C246 66 266 56 282 62C270 70 268 80 272 90Z", INK)
    phones = P("M172 206C164 96 348 96 340 206", "none", 12) + R(158, 188, 28, 62, 12, a) + R(326, 188, 28, 62, 12, a)
    laptop = R(142, 396, 228, 150, 16, "#e4e6ea") + sparkle(256, 462, 20, "#fff", 5)
    return NECK + body + strings + head(ears=True) + face(True) + hair + phones + laptop + hand(142, 452, -20) + hand(370, 452, 20)


def a_knowledge(a):
    cardigan = P("M92 512C92 424 128 364 208 340L256 380L304 340C384 364 420 424 420 512Z", "#e8cfa6")
    blouse = P("M208 340L256 412L304 340L284 330H228Z", "#fff") + L(256, 412, 256, 512, 5)
    hair_back = P("M172 214C158 122 200 80 256 80C312 80 354 122 340 214C346 250 340 274 324 284H188C172 274 166 250 172 214Z", INK)
    bun = C(256, 64, 34, INK)
    fringe = P("M180 196C184 134 224 108 262 110C308 110 332 142 332 196C312 164 290 146 256 142C224 146 198 164 180 196Z", INK)
    pen = P("M330 120l36-30", "none", 7, a)
    book = (P("M126 430L250 410V504L126 520Z", "#fff") + P("M386 430L262 410V504L386 520Z", "#fff") + P("M116 424V526L256 508L396 526V424", "none", SW, INK)
            + P("M262 410V506", "none", SW) + P("M148 446L228 434M148 470L228 458M148 494L216 484", "none", 4) + P("M364 446L284 434M364 470L284 458M364 494L296 484", "none", 4)
            + P("M120 536L256 516L392 536", "none", 0))
    cover = P("M112 428V530L256 512L400 530V428L256 408Z", a, 0) 
    return NECK + cardigan + blouse + hair_back + head(hair_back="", ears=False) + face(False) + fringe + bun + P("M226 76Q256 56 286 76", "none", 5, "#fff") + cover_book(a) + hand(132, 440, -10) + hand(380, 440, 10)


def cover_book(a):
    return (P("M104 420L256 396L408 420V528L256 506L104 528Z", a)
            + P("M120 428L250 410V500L120 516Z", "#fff") + P("M392 428L262 410V500L392 516Z", "#fff")
            + P("M262 410V500", "none", 5)
            + P("M146 446L226 434M146 468L226 456M146 490L210 480", "none", 4) + P("M366 446L286 434M366 468L286 456M366 490L302 480", "none", 4))


def a_operations(a):
    blazer = torso(a, "#fff") + P("M208 340L172 420L214 440L256 410Z", shade(a, 0.12)) + P("M304 340L340 420L298 440L256 410Z", shade(a, 0.12))
    tie = P("M246 380L256 396L266 380Z", "#e0705a", SW - 2) + P("M254 396L246 456L256 468L266 456L258 396Z", "#e0705a", SW - 2)
    hair = P("M178 202C166 122 210 84 262 86C322 86 350 128 336 202C330 172 318 150 296 142C262 156 226 154 200 138C188 156 180 178 178 202Z", INK)
    mega = (P("M236 410L336 372V492L236 454Z", "#f7d154") + R(204, 408, 44, 48, 10, "#e8cfa6") + P("M336 372Q356 372 356 432Q356 492 336 492", "#fff"))
    return NECK + blazer + tie + head() + face(False) + hair + mega + hand(214, 458, 0) + hand(256, 484, 0)


AGENTS = {"engineering": a_engineering, "knowledge": a_knowledge, "operations": a_operations}
ACCENT = {"tech": "#4a78c2", "knowledge": "#8a6cc4", "business": "#e58a4a"}


def main():
    svg_dir = Path(sys.argv[sys.argv.index("--svg-dir") + 1]) if "--svg-dir" in sys.argv else None
    for slug, fn in AGENTS.items():
        market = ROOT / "agents" / slug / "market.json"
        data = json.loads(market.read_text(encoding="utf-8"))
        svg = svg_doc(fn(ACCENT[data["scene"]]))
        if svg_dir:
            svg_dir.mkdir(parents=True, exist_ok=True)
            (svg_dir / (slug + ".svg")).write_text(svg, encoding="utf-8")
        out = market.parent / (data.get("avatar") or "avatar.png")
        render_png(svg, out)
        print("wrote", out.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
