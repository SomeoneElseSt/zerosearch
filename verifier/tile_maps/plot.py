import json, math
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

DEV = ["tile-0004", "tile-0245", "tile-0109", "tile-0199", "tile-0006", "tile-0005"]
HIDDEN = ["tile-0139", "tile-0065", "tile-0088", "tile-0240", "tile-0145", "tile-0076"]
M_PER_DEG_LAT = 111_320

meta = json.load(open("meta.json"))["downloaded_ids"]
pts = np.array([(float(v["lat"]), float(v["lon"])) for v in meta.values()])
tiles = {t["id"]: t for t in json.load(open("tiles.json"))["tiles"]}

def in_bbox(b):
    return (pts[:, 0] >= b[0]) & (pts[:, 0] <= b[2]) & (pts[:, 1] >= b[1]) & (pts[:, 1] <= b[3])

fig, ax = plt.subplots(figsize=(11, 11))
ax.hexbin(pts[:, 1], pts[:, 0], gridsize=300, bins="log", cmap="Greys", mincnt=1)
for ids, color in ((DEV, "tab:blue"), (HIDDEN, "tab:orange")):
    for tid in ids:
        b = tiles[tid]["bbox"]
        ax.add_patch(plt.Rectangle((b[1], b[0]), b[3] - b[1], b[2] - b[0], fill=False, ec=color, lw=2))
        ax.annotate(tid[-4:], (b[3], b[2]), color=color, fontsize=8)
ax.set_aspect(1 / math.cos(math.radians(37.76)))
ax.set_title("All 575k images (log density) — dev tiles blue, hidden tiles orange")
fig.savefig("overview.png", dpi=110, bbox_inches="tight")

fig, axes = plt.subplots(3, 4, figsize=(16, 12))
for ax, tid in zip(axes.flat, DEV + HIDDEN):
    b = tiles[tid]["bbox"]
    p = pts[in_bbox(b)]
    lat0 = (b[0] + b[2]) / 2
    x = (p[:, 1] - b[1]) * M_PER_DEG_LAT * math.cos(math.radians(lat0))
    y = (p[:, 0] - b[0]) * M_PER_DEG_LAT
    w = (b[3] - b[1]) * M_PER_DEG_LAT * math.cos(math.radians(lat0))
    h = (b[2] - b[0]) * M_PER_DEG_LAT
    uniq = len({(round(a, 6), round(c, 6)) for a, c in p})
    ax.scatter(x, y, s=3, c="tab:blue" if tid in DEV else "tab:orange")
    ax.set_aspect("equal")
    ax.set_title(f"{tid} {'dev' if tid in DEV else 'hidden'}\n{len(p)} imgs, {uniq} unique pos, {w:.0f}×{h:.0f} m", fontsize=9)
fig.tight_layout()
fig.savefig("tiles.png", dpi=90)

areas = []
for t in tiles.values():
    b = t["bbox"]
    areas.append((b[3] - b[1]) * M_PER_DEG_LAT * math.cos(math.radians(37.76)) * (b[2] - b[0]) * M_PER_DEG_LAT)
areas = np.array(areas)
print("tile bbox area m2 percentiles 5/25/50/75/95:", [int(np.percentile(areas, q)) for q in (5, 25, 50, 75, 95)])
for tid in DEV + HIDDEN:
    b = tiles[tid]["bbox"]
    a = (b[3] - b[1]) * M_PER_DEG_LAT * math.cos(math.radians(37.76)) * (b[2] - b[0]) * M_PER_DEG_LAT
    print(tid, int(a), "m2  pct", int((areas < a).mean() * 100))
