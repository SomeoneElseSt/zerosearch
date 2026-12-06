"""Generate mockups/logo/coalesce-v2.html: Coalesce logo variants at every size, dark + light.

Run: uv run --with fonttools,uharfbuzz python mockups/logo/gen_coalesce_v2.py
"""
import base64
import math
from bisect import bisect_right
from pathlib import Path

import uharfbuzz as hb
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

HERE = Path(__file__).parent
FONTS = HERE / "fonts"
OUT = HERE / "coalesce-v2.html"
VIEW = 32
THEMES = {
    "dark": {"bg": "#101114", "panel": "#191b20", "main": "#f1f3f7", "accent": "#a9c5ff",
             "muted": "#aeb5c1", "line": "#2c3038", "tab": "#35363a", "tabbar": "#202124", "tabtext": "#e8eaed"},
    "light": {"bg": "#f7f7f8", "panel": "#ffffff", "main": "#111113", "accent": "#1d4ed8",
              "muted": "#60606c", "line": "#ececef", "tab": "#ffffff", "tabbar": "#dee1e6", "tabtext": "#3c4043"},
}


def fmt(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


# ---------- contour: a (super)ellipse "0", parameterised by perimeter fraction ----------

class Contour:
    """Closed curve starting at 12 o'clock, running clockwise on screen. f in [0,1) = perimeter fraction."""

    def __init__(self, cx: float, cy: float, a: float, b: float, n: float = 2.0, samples: int = 3000):
        self.cx, self.cy, self.a, self.b, self.n = cx, cy, a, b, n
        self.pts = [self._raw(2 * math.pi * i / samples) for i in range(samples)]
        self.cum = [0.0]
        for i in range(1, samples + 1):
            self.cum.append(self.cum[-1] + math.dist(self.pts[i - 1], self.pts[i % samples]))
        self.total = self.cum[-1]

    def _raw(self, t: float):
        ang = t - math.pi / 2
        c, s = math.cos(ang), math.sin(ang)
        e = 2 / self.n
        return (self.cx + self.a * math.copysign(abs(c) ** e, c), self.cy + self.b * math.copysign(abs(s) ** e, s))

    def at(self, f: float):
        """(x, y, tangent_angle) at perimeter fraction f (wraps)."""
        s = (f % 1.0) * self.total
        i = min(bisect_right(self.cum, s) - 1, len(self.pts) - 1)
        p, q = self.pts[i], self.pts[(i + 1) % len(self.pts)]
        seg = self.cum[i + 1] - self.cum[i]
        k = (s - self.cum[i]) / seg if seg else 0
        return (p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k, math.atan2(q[1] - p[1], q[0] - p[0]))

    def offset(self, f: float, d: float):
        """Point at f pushed d units along the outward normal."""
        x, y, t = self.at(f)
        return x + d * math.sin(t), y - d * math.cos(t)

    def arc(self, f0: float, f1: float) -> str:
        """Open path from f0 to f1 (f1 > f0) along the contour."""
        if self.n == 2.0:
            return self._ellipse_arc(f0, f1)
        steps = max(8, int((f1 - f0) * self.total / 0.5))
        pts = [self.at(f0 + (f1 - f0) * i / steps) for i in range(steps + 1)]
        return "M" + " L".join(f"{fmt(x)} {fmt(y)}" for x, y, _ in pts)

    def _ellipse_arc(self, f0: float, f1: float) -> str:
        # split into <=180deg chunks so the large-arc flag is always 0
        chunks = max(1, math.ceil((f1 - f0) / 0.45))
        x0, y0, _ = self.at(f0)
        d = f"M{fmt(x0)} {fmt(y0)}"
        for i in range(1, chunks + 1):
            x, y, _ = self.at(f0 + (f1 - f0) * i / chunks)
            d += f" A{fmt(self.a)} {fmt(self.b)} 0 0 1 {fmt(x)} {fmt(y)}"
        return d


# ---------- shapes ----------

def stroke(role, d, w, cap="round"):
    return {"k": "stroke", "role": role, "d": d, "w": w, "cap": cap}


def dot(role, x, y, r, op=1.0):
    return {"k": "circle", "role": role, "x": x, "y": y, "r": r, "op": op}


def splat(role, x, y, rx, ry, rot, op=1.0):
    return {"k": "ellipse", "role": role, "x": x, "y": y, "rx": rx, "ry": ry, "rot": rot, "op": op}


def blob(role, d):
    return {"k": "fill", "role": role, "d": d}


def shape_svg(s, colors) -> str:
    fill = colors[s["role"]]
    op = f' opacity="{fmt(s["op"])}"' if s.get("op", 1) < 1 else ""
    if s["k"] == "stroke":
        return f'<path d="{s["d"]}" fill="none" stroke="{fill}" stroke-width="{fmt(s["w"])}" stroke-linecap="{s["cap"]}"/>'
    if s["k"] == "circle":
        return f'<circle cx="{fmt(s["x"])}" cy="{fmt(s["y"])}" r="{fmt(s["r"])}" fill="{fill}"{op}/>'
    if s["k"] == "ellipse":
        rot = f' transform="rotate({fmt(s["rot"])} {fmt(s["x"])} {fmt(s["y"])})"'
        return f'<ellipse cx="{fmt(s["x"])}" cy="{fmt(s["y"])}" rx="{fmt(s["rx"])}" ry="{fmt(s["ry"])}" fill="{fill}"{op}{rot}/>'
    return f'<path d="{s["d"]}" fill="{fill}"/>'


def mark_svg(shapes, colors, tile=None) -> str:
    bg = f'<rect width="32" height="32" rx="7.5" fill="{tile}"/>' if tile else ""
    defs, body = "", ""
    for i, s in enumerate(shapes):
        if s["k"] != "clip":
            body += shape_svg(s, colors)
            continue
        defs += f'<clipPath id="c{i}"><path d="{s["d"]}" clip-rule="evenodd"/></clipPath>'
        body += f'<g clip-path="url(#c{i})">' + "".join(shape_svg(k, colors) for k in s["kids"]) + "</g>"
    bg = (f"<defs>{defs}</defs>" if defs else "") + bg
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEW} {VIEW}">{bg}{body}</svg>'


# ---------- shared: band (ring outline as a fill) for clipping ----------

def band_path(c, w, steps=360) -> str:
    outer = [c.offset(i / steps, w / 2) for i in range(steps)]
    inner = [c.offset(i / steps, -w / 2) for i in range(steps)][::-1]
    ring = lambda pts: "M" + " L".join(f"{fmt(x)} {fmt(y)}" for x, y in pts) + "Z"
    return ring(outer) + ring(inner)


def nearest_f(c, x, y, samples=720):
    best = min(range(samples), key=lambda i: (c.at(i / samples)[0] - x) ** 2 + (c.at(i / samples)[1] - y) ** 2)
    bx, by, _ = c.at(best / samples)
    return best / samples, math.dist((x, y), (bx, by))


def in_arc(f, f0, f1):
    """Progress 0..1 of f through the clockwise arc f0->f1, or None if outside."""
    span, rel = (f1 - f0) % 1.0, (f - f0) % 1.0
    return rel / span if rel <= span else None


# ---------- variant 1: matrix (a dot-matrix 0; the top-right corner still settling) ----------

ZERO_5x7 = [".###.", "#...#", "#...#", "#...#", "#...#", "#...#", ".###."]


def matrix(p):
    P, r = p["pitch"], p["r"]
    x0, y0 = 16 - 2 * P + p["dx"], 16 - 3 * P + p["dy"]
    shapes = []
    for j, row in enumerate(ZERO_5x7):
        for i, ch in enumerate(row):
            if ch != "#":
                continue
            scale = p["settle"].get((i, j), 1.0)
            role = "accent" if scale < 1 else "main"
            shapes.append(dot(role, x0 + i * P, y0 + j * P, r * scale))
    for (i, j), scale in p["inbound"].items():
        shapes.append(dot("accent", x0 + i * P, y0 + j * P, r * scale))
    return shapes


# ---------- variant 2: dissolve (solid ring dithering into a halftone grid) ----------

def dissolve(p):
    c = Contour(16, 16, p["a"], p["b"], p["n"])
    s0, s1 = p["start"], p["start"] + p["cover"]
    shapes = [stroke("main", c.arc(s0, s1), p["w"], cap="butt")]
    pitch, half = p["pitch"], int(16 / p["pitch"]) + 1
    dots = []
    for iy in range(-half, half + 1):
        for ix in range(-half, half + 1):
            x, y = 16 + (ix + p["phase"]) * pitch, 16 + (iy + p["phase"]) * pitch
            f, d = nearest_f(c, x, y)
            u = in_arc(f, s1 - p["overlap"], s0 + 1)
            if d > p["w"] / 2 + pitch * 0.5 or u is None:
                continue
            r = pitch * p["rmax"] * (1 - u) ** p["gamma"]
            if r >= p["rmin"]:
                dots.append(dot("accent", x, y, r))
    shapes.append({"k": "clip", "d": band_path(c, p["w"]), "kids": dots})
    return shapes


# ---------- variant 3: dotted (stroke resolves into equal points, spacing opening up) ----------

def dotted(p):
    c = Contour(16, 16, p["a"], p["b"], p["n"])
    R = p["w"] / 2
    s0 = p["gap_center"] + (1 - p["cover"]) / 2
    shapes = [stroke("main", c.arc(s0, s0 + p["cover"]), p["w"])]
    radii = [R * k for k in p["sizes"]]
    free = (1 - p["cover"]) * c.total - 2 * R
    gap = (free - 2 * sum(radii)) / (len(radii) + 1)
    s = (s0 + p["cover"]) * c.total + R
    for r in radii:
        s += gap + r
        x, y, _ = c.at(s / c.total)
        shapes.append(dot("accent", x, y, r))
        s += r
    return shapes


# ---------- variant 4: field v2 (quantised halftone, heavier band) ----------

def field(p):
    c = Contour(16, 16, p["a"], p["b"], p["n"])
    pitch, half = p["pitch"], p["grid"] / 2
    shapes = []
    for iy in range(p["grid"] + 1):
        for ix in range(p["grid"] + 1):
            x, y = 16 + (ix - half) * pitch, 16 + (iy - half) * pitch
            f, d = nearest_f(c, x, y)
            rel = (f - p["crisp"]) % 1.0
            u = min(rel, 1 - rel) * 2
            spread = p["sigma"] * (1 + p["soft"] * u ** 2)
            level = math.exp(-(d / spread) ** 2) * (1 - p["fade"] * u ** 2)
            steps = p["levels"]
            q = min(range(len(steps)), key=lambda k: abs(steps[k] - level))
            if steps[q] <= 0:
                continue
            shapes.append(dot("main" if steps[q] >= 1 else "accent", x, y, pitch / 2 * p["rmax"] * steps[q]))
    return shapes


# ---------- round 3: lattice dissolve (halftone wrapped onto the curve) ----------

def lattice(p):
    c = Contour(16, 16, p["a"], p["b"], p["n"])
    w, rows, span = p["w"], p["rows"], p["span"]
    d0 = p["gap_center"] - span / 2
    eps = 0.004
    shapes = [stroke("main", c.arc(d0 + span - eps, d0 + 1 + eps), w, cap="butt")]
    pitch = w / rows
    clipped, free = [], []
    for k in range(rows):
        off = -w / 2 + pitch * (k + 0.5)
        outer = k / max(1, rows - 1)
        row_len = span * (c.total + 2 * math.pi * off)
        n = max(2, round(row_len / (pitch * p["col"])))
        stagger = 0.5 * (k % 2) if p.get("hex") else 0
        for ci in range(n + 1):
            u = min(1.0, (ci + stagger) / n)
            peak = math.sin(math.pi * u) ** p["sharp"]
            fade = peak * (p["depth"] + p["outer"] * outer) / (1 + p["outer"])
            r = pitch * p["rmax"] * (1 - fade)
            if r < p["rmin"]:
                continue
            drift = p.get("drift", 0) * peak ** 3 * outer
            x, y = c.offset(d0 + u * span, off + drift)
            role = "accent" if peak > p.get("accent_at", 2) else "main"
            (free if drift > 0.15 else clipped).append(dot(role, x, y, r))
    shapes.append({"k": "clip", "d": band_path(c, w), "kids": clipped})
    return shapes + free


# ---------- wordmark: real shaping + outlines, so it looks identical everywhere ----------

def wordmark(font_file: str, text: str, tracking_em: float):
    tt = TTFont(FONTS / font_file)
    upm, order, gs = tt["head"].unitsPerEm, tt.getGlyphOrder(), tt.getGlyphSet()
    font = hb.Font(hb.Face(hb.Blob.from_file_path(str(FONTS / font_file))))
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf, {"kern": True, "liga": True})
    pen, bounds, x = SVGPathPen(gs), BoundsPen(gs), 0.0
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        name = order[info.codepoint]
        m = (1, 0, 0, -1, x + pos.x_offset, -pos.y_offset)
        gs[name].draw(TransformPen(pen, m))
        gs[name].draw(TransformPen(bounds, m))
        x += pos.x_advance + tracking_em * upm
    x -= tracking_em * upm
    x0, y0, x1, y1 = bounds.bounds
    return {"d": pen.getCommands(), "upm": upm, "x0": x0, "top": y0, "x1": x1, "bottom": y1}


def wordmark_svg(wm, color, px) -> str:
    w, h = wm["x1"] - wm["x0"], wm["bottom"] - wm["top"]
    scale = px / wm["upm"]
    return (f'<svg class="wm" viewBox="{fmt(wm["x0"])} {fmt(wm["top"])} {fmt(w)} {fmt(h)}" '
            f'style="width:{fmt(w * scale)}px;height:{fmt(h * scale)}px"><path d="{wm["d"]}" fill="{color}"/></svg>')


# ---------- page ----------

def data_url(svg: str) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def theme_row(v, theme, wm) -> str:
    t = THEMES[theme]
    colors = {"main": t["main"], "accent": t["accent"] if v.get("accent", True) else t["main"]}
    big, small = mark_svg(v["build"](v["large"]), colors), mark_svg(v["build"](v["small"]), colors)
    mid = mark_svg(v["build"](v.get("mid", v["large"])), colors)
    fav_colors = {"main": THEMES["dark"]["main"], "accent": THEMES["dark"]["accent"] if v.get("accent", True) else THEMES["dark"]["main"]}
    fav = mark_svg(v["build"](v["small"]), fav_colors, tile="#101114")
    sizes = "".join(f'<div class="sz"><img src="{data_url(small if s <= 16 else mid if s <= 32 else big)}" width="{s}" height="{s}"><i>{s}</i></div>'
                    for s in (16, 20, 24, 32, 48))
    return f"""
    <div class="row" style="--bg:{t['bg']};--panel:{t['panel']};--line:{t['line']};--muted:{t['muted']};--text:{t['main']}">
      <div class="tile hero"><img src="{data_url(big)}" width="132" height="132">{wordmark_svg(wm, t['main'], 60)}</div>
      <div class="tile side"><div class="brand"><img src="{data_url(mid)}" width="24" height="24">
        <div><div class="bn">{wordmark_svg(wm, t['main'], 16)}</div><div class="bs">autoresearch · Modal</div></div></div></div>
      <div class="tile sizes">{sizes}</div>
      <div class="tile pix">
        <div class="sz"><canvas data-src="{data_url(small)}" data-bg="{t['bg']}"></canvas><i>16 @1x ×4</i></div>
        <div class="sz"><canvas data-src="{data_url(fav)}" data-bg="{t['tabbar']}"></canvas><i>favicon @1x ×4</i></div>
        <div class="tab" style="background:{t['tabbar']}"><div style="background:{t['tab']};color:{t['tabtext']}">
          <img src="{data_url(fav)}" width="16" height="16"><span>zerosearch</span></div></div>
      </div>
    </div>"""


def variant_block(i, v, wm) -> str:
    rows = theme_row(v, "dark", wm) + theme_row(v, "light", wm)
    return f"""
  <section class="opt"><div class="head"><b>{i} · {v['name']}</b><span>{v['note']}</span></div>{rows}</section>"""


CSS = """
* { box-sizing: border-box; }
body { margin: 0; padding: 28px; background: #0b0c0e; color: #e8eaf0; font: 13px/1.45 -apple-system, system-ui, sans-serif; }
h1 { font-size: 15px; margin: 0 0 4px; } .lead { color: #9aa1ad; margin: 0 0 22px; max-width: 900px; }
.opt { border: 1px solid #23262d; border-radius: 14px; padding: 16px; margin-bottom: 22px; background: #121317; }
.head { display: flex; gap: 18px; align-items: baseline; margin-bottom: 12px; } .head span { color: #9aa1ad; }
.row { display: grid; grid-template-columns: 1.6fr 1fr 1fr 1.1fr; gap: 10px; margin-bottom: 10px; }
.tile { background: var(--bg); border: 1px solid var(--line); border-radius: 12px; padding: 18px; display: flex; align-items: center; justify-content: center; gap: 14px; min-height: 170px; }
.hero { gap: 26px; } .wm { display: block; }
.brand { display: flex; align-items: center; gap: 10px; } .bn { margin-bottom: 4px; } .bs { font-size: 11.5px; color: var(--muted); }
.side { justify-content: flex-start; background: var(--bg); }
.sz { display: flex; flex-direction: column; align-items: center; gap: 6px; } .sz i { font-style: normal; font-size: 10px; color: var(--muted); }
.sizes { gap: 16px; align-items: flex-end; }
.pix { flex-wrap: wrap; } canvas { width: 64px; height: 64px; image-rendering: pixelated; border-radius: 4px; }
.tab { padding: 6px 8px 0; border-radius: 8px; width: 100%; } .tab > div { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-radius: 8px 8px 0 0; font-size: 12px; width: 170px; }
.wmgrid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
.wmgrid .tile { min-height: 110px; flex-direction: column; gap: 10px; } .wmgrid i { font-style: normal; font-size: 10.5px; color: var(--muted); }
"""

JS = """
for (const cv of document.querySelectorAll('canvas[data-src]')) {
  cv.width = 16; cv.height = 16;
  const ctx = cv.getContext('2d'), img = new Image();
  img.onload = () => { ctx.fillStyle = cv.dataset.bg; ctx.fillRect(0, 0, 16, 16); ctx.drawImage(img, 0, 0, 16, 16); };
  img.src = cv.dataset.src;
}
"""


def wordmark_block(mark_variant) -> str:
    t = THEMES["dark"]
    mk = mark_svg(mark_variant["build"](mark_variant["large"]), {"main": t["main"], "accent": t["accent"]})
    cells = []
    for font, label in (("geist-600.ttf", "Geist 600"), ("geist-500.ttf", "Geist 500")):
        for text in ("zerosearch", "ZeroSearch", "Zerosearch"):
            wm = wordmark(font, text, -0.03)
            cells.append(f'<div class="tile"><div class="brand"><img src="{data_url(mk)}" width="40" height="40">'
                         f'{wordmark_svg(wm, t["main"], 30)}</div><i>{label} · {text} · −0.03em</i></div>')
    style = f"--bg:{t['bg']};--line:{t['line']};--muted:{t['muted']}"
    return f'<section class="opt" style="{style}"><div class="head"><b>Wordmark</b><span>typeface + casing</span></div><div class="wmgrid">{"".join(cells)}</div></section>'


def page(title, lead, variants, wm, wm_mark=None) -> str:
    blocks = "".join(variant_block(i + 1, v, wm) for i, v in enumerate(variants))
    extra = wordmark_block(wm_mark) if wm_mark else ""
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title><style>{CSS}</style></head>
<body><h1>{title}</h1><p class="lead">{lead}</p>{blocks}{extra}<script>{JS}</script></body></html>"""


ZERO = {"a": 10.0, "b": 12.6, "n": 2.5}
ZERO_SMALL = {"a": 10.8, "b": 13.4, "n": 2.6}
TOP_RIGHT_SETTLE = {(3, 0): 0.78, (4, 1): 0.78}

Z = {"a": 10.0, "b": 12.6, "n": 2.5}
Z_SMALL = {"a": 10.3, "b": 12.3, "n": 2.6}
GAP = 0.125  # upper-right, 1:30 — where a slashed zero's stroke would exit
LAT = {"gap_center": GAP, "span": 0.22, "sharp": 1.0, "depth": 1.0, "outer": 0.5, "rmax": 0.8, "col": 1.0, "hex": True}

DOT = {**Z, "gap_center": GAP}

VARIANTS = [
    {"name": "Taper · 3 steps", "build": dotted,
     "note": "points step down big → small in equal ratios with equal gaps; 3 at hero, 3 at 24px, 1 at 16px",
     "large": {**DOT, "w": 5.0, "cover": 0.7, "sizes": [0.86, 0.68, 0.5]},
     "mid": {**DOT, "w": 5.4, "cover": 0.71, "sizes": [0.8, 0.62, 0.44]},
     "small": {**Z_SMALL, "gap_center": GAP, "w": 6.0, "cover": 0.76, "sizes": [0.8]}},
    {"name": "Taper · 3 steps · 2 at small sizes", "build": dotted,
     "note": "same hero; 24px and 16px keep two points so the taper survives at the smallest sizes",
     "large": {**DOT, "w": 5.0, "cover": 0.7, "sizes": [0.86, 0.68, 0.5]},
     "mid": {**DOT, "w": 5.4, "cover": 0.72, "sizes": [0.84, 0.56]},
     "small": {**Z_SMALL, "gap_center": GAP, "w": 6.0, "cover": 0.73, "sizes": [0.82, 0.52]}},
    {"name": "Taper · 4 steps", "build": dotted,
     "note": "a longer, finer trail at hero size — more motion",
     "large": {**DOT, "w": 5.0, "cover": 0.67, "sizes": [0.86, 0.7, 0.54, 0.38]},
     "mid": {**DOT, "w": 5.4, "cover": 0.72, "sizes": [0.84, 0.56]},
     "small": {**Z_SMALL, "gap_center": GAP, "w": 6.0, "cover": 0.73, "sizes": [0.82, 0.52]}},
]


def main():
    wm = wordmark("geist-600.ttf", "zerosearch", -0.03)
    html = page("Coalesce v2 · round 6 (taper)", "User: keep big → small. History — r1: lumpy, letter-like. r2: heavier zero; Dissolve best. r3: halftone wrapped on the curve. r4 fixes: wordmark no longer clipped at the baseline (overshoot kept); dots equally spaced (equal edge gaps; halftone rows spaced by their own arc length); gap moved to the upper-right so it reads 0, not Ü. Four takes on particles coalescing into a 0. All geometry is computed "
                "(oval contour, arc-length spacing, metaball necks) — no hand-placed dots. Rows: dark / light. "
                "Tiles: hero, real sidebar size (24px), size ladder, true 1x pixels + browser tab.",
                VARIANTS, wm, wm_mark=VARIANTS[1])
    OUT.write_text(html)
    print(f"wrote {OUT} ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()


# ---------- export: production assets for frontend/static ----------

def export_final():
    import urllib.parse
    v = VARIANTS[1]
    css_colors = {"main": "var(--text)", "accent": "var(--blue)"}
    sidebar = mark_svg(v["build"](v["large"]), css_colors).replace(' xmlns="http://www.w3.org/2000/svg"', ' aria-hidden="true"')
    theme_css = ("<style>:root{--m:#111113;--a:#1d4ed8}"
                 "@media (prefers-color-scheme:dark){:root{--m:#f1f3f7;--a:#a9c5ff}}</style>")
    fav = mark_svg(v["build"](v["small"]), {"main": "var(--m)", "accent": "var(--a)"}).replace('32 32">', '32 32">' + theme_css, 1)
    wm = wordmark("geist-600.ttf", "ZeroSearch", -0.03)
    w, h = wm["x1"] - wm["x0"], wm["bottom"] - wm["top"]
    word = (f'<svg class="wordmark" role="img" aria-label="ZeroSearch" viewBox="{fmt(wm["x0"])} {fmt(wm["top"])} {fmt(w)} {fmt(h)}">'
            f'<path d="{wm["d"]}" fill="currentColor"/></svg>')
    out = HERE / "final"
    out.mkdir(exist_ok=True)
    (out / "mark-sidebar.svg").write_text(sidebar)
    (out / "favicon.svg").write_text(fav)
    (out / "wordmark.svg").write_text(word)
    (out / "favicon.datauri").write_text("data:image/svg+xml," + urllib.parse.quote(fav, safe=" =:/'-.,"))
    print(f"wordmark aspect {w / h:.4f}  height@16px {h / wm['upm'] * 16:.2f}px")


if __name__ == "__main__" and "--export" in __import__("sys").argv:
    export_final()
