#!/usr/bin/env python3
"""Select geographically separated, matched dev and hidden SF tiles."""

import argparse
from dataclasses import dataclass
from itertools import combinations
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import ConvexHull, cKDTree


ORIGIN = np.array([-122.45, 37.75])
SCALE = 111_320 * np.array([np.cos(np.deg2rad(ORIGIN[1])), 1])
AREA_PERCENTILES = (30, 60, 90)
MIN_GAP = 600
DISTRICTS = ("West", "Central", "East")
LON_CUTS = (-122.47, -122.43)
STRIP_WIDTH = 4
PROBE_COUNT = 384
MIN_TRACE_LENGTH = 33
TRACE_GAP = 13


@dataclass
class Tile:
    record: dict
    points: np.ndarray
    corners: np.ndarray
    area: float
    aspect: float
    fill: float
    stacked: float
    hot_cell: float
    spacing: float
    covered: float
    connected: float
    lines: list
    junctions: list

    @property
    def id(self):
        return self.record["id"]

    @property
    def district(self):
        return int(np.searchsorted(LON_CUTS, self.record["centroid"][1]))

    @property
    def density(self):
        return len(self.points) * 10_000 / self.area


def read_tiles(manifest, latlon):
    records = {record["id"]: record for record in manifest["tiles"]}
    nodes = {node["id"]: node for node in manifest["tree"]}
    root = next(node for node in nodes.values() if node["parent"] is None)

    def descend(node_id, indices):
        if node_id in records:
            record = records[node_id]
            coords = latlon[indices]
            bbox = np.r_[coords.min(axis=0), coords.max(axis=0)]
            if len(indices) != record["count"] or not np.array_equal(bbox, record["bbox"]):
                yield record, None
                return
            yield record, indices
            return
        node = nodes[node_id]
        south, west, north, east = node["bbox"]
        axis = int(north - south < east - west)
        ordered = indices[np.argsort(latlon[indices, axis], kind="stable")]
        middle = len(ordered) // 2
        yield from descend(node["children"][0], ordered[:middle])
        yield from descend(node["children"][1], ordered[middle:])

    return descend(root["id"], np.arange(len(latlon)))


def cell_centers(points, meters):
    cells, inverse, counts = np.unique(
        np.floor(points / meters).astype(int), axis=0, return_inverse=True, return_counts=True
    )
    x = np.bincount(inverse, weights=points[:, 0], minlength=len(cells))
    y = np.bincount(inverse, weights=points[:, 1], minlength=len(cells))
    return np.column_stack((x / counts, y / counts)), counts


def best_trace(points, rng):
    pairs = rng.integers(len(points), size=(PROBE_COUNT, 2))
    starts, ends = points[pairs].transpose(1, 0, 2)
    vectors = ends - starts
    lengths = np.linalg.norm(vectors, axis=1)
    valid = lengths >= MIN_TRACE_LENGTH / 2
    starts = starts[valid]
    directions = vectors[valid] / lengths[valid, None]
    if not len(starts):
        return None
    normals = directions[:, ::-1] * [1, -1]
    residuals = np.abs(points @ normals.T - (starts * normals).sum(axis=1))
    support = (residuals <= STRIP_WIDTH).sum(axis=0)
    best = None
    best_score = 0
    for index in np.argsort(-support, kind="stable")[:20]:
        direction = directions[index]
        origin = starts[index]
        along = (points - origin) @ direction
        members = np.flatnonzero(residuals[:, index] <= STRIP_WIDTH)
        ordered = members[np.argsort(along[members], kind="stable")]
        for run in np.split(ordered, np.flatnonzero(np.diff(along[ordered]) > TRACE_GAP) + 1):
            span = along[run[-1]] - along[run[0]]
            if span < MIN_TRACE_LENGTH or len(run) < 8:
                continue
            score = len(run) + span / 10
            if score <= best_score:
                continue
            best_score = score
            best = (origin + along[run[0]] * direction, origin + along[run[-1]] * direction, run)
    return best


def street_structure(points, rng):
    cells, _ = cell_centers(points, 4)
    leftover = cells
    lines = []
    for _ in range(8):
        if len(leftover) < 8:
            break
        result = best_trace(leftover, rng)
        if result is None:
            break
        start, end, members = result
        lines.append(np.array([start, end]))
        leftover = np.delete(leftover, members, axis=0)

    junctions = []
    tree = cKDTree(cells)
    for first, second in combinations(lines, 2):
        vectors = np.array([first[1] - first[0], second[1] - second[0]])
        lengths = np.linalg.norm(vectors, axis=1)
        normals = vectors / lengths[:, None]
        matrix = np.column_stack((normals[0], -normals[1]))
        if abs(np.linalg.det(matrix)) < 0.55:
            continue
        positions = np.linalg.solve(matrix, second[0] - first[0])
        if np.any(positions < -8) or np.any(positions > lengths + 8):
            continue
        arms = np.r_[positions, lengths - positions]
        if (arms >= 13).sum() < 3:
            continue
        crossing = first[0] + positions[0] * normals[0]
        if len(tree.query_ball_point(crossing, 12)) < 3:
            continue
        if any(np.linalg.norm(crossing - known) < 23 for known in junctions):
            continue
        junctions.append(crossing)

    return lines, junctions, 1 - len(leftover) / len(cells)


def connected_share(points):
    cells, _ = cell_centers(points, 4)
    rows, cols = cKDTree(cells).query_pairs(18, output_type="ndarray").T
    edges = coo_matrix((np.ones(len(rows)), (rows, cols)), shape=(len(cells), len(cells)))
    _, labels = connected_components(edges.tocsr(), directed=False)
    return np.bincount(labels).max() / len(cells)


def measure(record, points, corners, area, rng):
    width, height = corners[1] - corners[0]
    aspect = max(width, height) / min(width, height)
    if aspect > 2.6:
        return None
    distinct, _ = cell_centers(points, 1)
    stacked = 1 - len(distinct) / len(points)
    _, coarse_counts = cell_centers(points, 15)
    hot_cell = coarse_counts.max() / len(points)
    if stacked > 0.48 or hot_cell > 0.14:
        return None
    fill = ConvexHull(distinct).volume / area
    if fill < 0.32:
        return None
    connected = connected_share(points)
    if connected < 0.73:
        return None
    spacing = np.median(cKDTree(distinct).query(distinct, k=2)[0][:, 1])
    lines, junctions, covered = street_structure(points, rng)
    if len(lines) < 3 or not junctions or covered < 0.42:
        return None
    return Tile(record, points, corners, area, aspect, fill, stacked, hot_cell, spacing, covered, connected, lines, junctions)


def gap(first, second):
    offset = np.maximum(first.corners[0] - second.corners[1], second.corners[0] - first.corners[1])
    return np.linalg.norm(np.maximum(offset, 0))


def match_cost(first, second):
    values = np.array([
        np.log(first.area / second.area) / 0.30,
        np.log(first.density / second.density) / 0.30,
        (first.aspect - second.aspect) / 0.8,
        (first.stacked - second.stacked) / 0.17,
        (first.fill - second.fill) / 0.25,
        (first.hot_cell - second.hot_cell) / 0.07,
        np.log(first.spacing / second.spacing) / 0.55,
        (first.covered - second.covered) / 0.22,
        (first.connected - second.connected) / 0.22,
        (len(first.lines) - len(second.lines)) / 2,
        (len(first.junctions) - len(second.junctions)) / 1.5,
    ])
    if max(abs(values)) > 1.35:
        return None
    return np.linalg.norm(values) / np.sqrt(len(values))


def pair_options(group, rng):
    options = []
    for first, second in combinations(group, 2):
        if gap(first, second) < MIN_GAP:
            continue
        cost = match_cost(first, second)
        if cost is None:
            continue
        if rng.integers(2):
            first, second = second, first
        # Seeded sampling among close matches, with a modest preference for stronger coverage.
        penalty = 0.32 * (first.stacked + second.stacked) - 0.10 * (first.covered + second.covered)
        options.append((float(cost + penalty + rng.uniform(0, 0.25)), first, second))
    return sorted(options, key=lambda option: option[0])


def pick_pairs(candidates, area_split, exclude, rng):
    groups = [
        [tile for tile in candidates if tile.district == district and (tile.area >= area_split) == large]
        for large in (False, True)
        for district in range(len(DISTRICTS))
    ]
    options = [
        [option for option in pair_options(group, rng) if option[1].id not in exclude and option[2].id not in exclude]
        for group in groups
    ]
    print("Candidates by stratum:", [len(group) for group in groups], flush=True)
    print("Matched options by stratum:", [len(group) for group in options], flush=True)
    search_order = sorted(range(len(groups)), key=lambda index: len(options[index]))

    def search(depth, used):
        if depth == len(groups):
            return {}
        group = search_order[depth]
        for _, first, second in options[group]:
            if any(min(gap(first, tile), gap(second, tile)) < MIN_GAP for tile in used):
                continue
            result = search(depth + 1, [*used, first, second])
            if result is not None:
                return {group: (first, second), **result}
        return None

    result = search(0, [])
    if result is None:
        return []
    # The verifier defaults to the first three tiles. Give it all regions and both area bands.
    return [result[index] for index in (0, 4, 2, 3, 1, 5)]


def plot_panels(tiles, path, caption, color):
    columns = 4 if len(tiles) > 6 else 3
    rows = (len(tiles) + columns - 1) // columns
    fig, axes = plt.subplots(rows, columns, figsize=(4 * columns, 3.35 * rows), squeeze=False)
    for ax in axes.flat:
        ax.set_visible(False)
    for ax, tile in zip(axes.flat, tiles):
        ax.set_visible(True)
        origin = tile.corners[0]
        x, y = (tile.points - origin).T
        ax.scatter(x, y, s=5, c=color, alpha=0.28, linewidths=0)
        for line in tile.lines:
            ax.plot(*(line - origin).T, linewidth=1.05, color="#446477", alpha=0.72)
        for junction in tile.junctions:
            ax.scatter(*(junction - origin), color="#bd411d", s=35, marker="+", linewidths=1.4)
        ax.set_aspect("equal")
        junction_label = "junction" if len(tile.junctions) == 1 else "junctions"
        ax.set_title(f"{tile.id} · {tile.area / 10_000:.2f} ha\n{len(tile.lines)} traces · {len(tile.junctions)} {junction_label}",
                     fontsize=10, loc="left")
        ax.set_xlabel("East (m)")
        ax.set_ylabel("North (m)")
    fig.suptitle(caption, fontsize=16)
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_overview(points, sets, path):
    fig, ax = plt.subplots(figsize=(11, 10))
    ax.hexbin(*points.T, gridsize=285, bins="log", cmap="Greys", mincnt=1, linewidths=0)
    for tiles, color in sets:
        for tile in tiles:
            low, high = tile.corners
            ax.add_patch(Rectangle(low, *(high - low), ec=color, fill=False, linewidth=1.7))
            ax.annotate(tile.id[-4:], high, xytext=(3, 3), textcoords="offset points",
                        fontsize=9, color=color, weight="bold")
    ax.set_title("San Francisco tile selection · all image locations (log density)")
    ax.set_aspect("equal")
    ax.set_xlabel("East of origin (m)")
    ax.set_ylabel("North of origin (m)")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def stats_table(tiles):
    header = (
        "| Tile | Region | Images | Area (ha) | Img/ha | Aspect | Hull | Stacked | Hot cell | NN (m) | Traces | Junctions | Trace coverage | Connected |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    rows = [
        f"| {tile.id} | {DISTRICTS[tile.district]} | {len(tile.points)} | {tile.area / 10_000:.2f} "
        f"| {tile.density:.0f} | {tile.aspect:.2f} | {tile.fill:.0%} | {tile.stacked:.0%} "
        f"| {tile.hot_cell:.0%} | {tile.spacing:.2f} | {len(tile.lines)} | {len(tile.junctions)} | {tile.covered:.0%} | {tile.connected:.0%} |"
        for tile in tiles
    ]
    return "\n".join([header, *rows]) + "\n"


def write_manifest(directory, split, tiles):
    data = {f"{split}_tiles": [tile.id for tile in tiles], "tiles": [tile.record for tile in tiles]}
    (directory / f"{split}_tiles.json").write_text(json.dumps(data, indent=2) + "\n")
    (directory / f"{split}_stats.md").write_text(stats_table(tiles))


def write_outputs(args, pairs, candidates, points, limits):
    dev, hidden = map(list, zip(*pairs))
    args.public.mkdir(parents=True, exist_ok=True)
    args.private.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_manifest(args.public, "dev", dev)
    write_manifest(args.private, "hidden", hidden)
    pair_rows = ["| Dev | Hidden | Match cost | Bbox gap (m) |", "|---|---|---:|---:|"]
    for first, second in pairs:
        pair_rows.append(f"| {first.id} | {second.id} | {match_cost(first, second):.2f} | {gap(first, second):.0f} |")
    (args.private / "pair_stats.md").write_text("\n".join(pair_rows) + "\n")
    plot_panels(dev, args.public / "dev_scatter.png", "Development tiles", "#17718c")
    plot_panels(hidden, args.private / "hidden_scatter.png", "Hidden evaluation tiles", "#ac5b3f")
    plot_overview(points, [(dev, "#006696")], args.public / "overview.png")
    plot_overview(points, [(dev, "#006696"), (hidden, "#a7451b")], args.private / "overview.png")
    if args.gallery:
        for start in range(0, len(candidates), 16):
            path = args.private / f"candidates-{start // 16 + 1:02d}.png"
            plot_panels(candidates[start:start + 16], path, "Candidate GPS traces and supported junctions", "#277d8f")
    closest = min(gap(first, second) for first, second in combinations(dev + hidden, 2))
    print(f"Area P30/P60/P90 (m²): {limits.round().astype(int).tolist()}")
    print(f"{len(candidates)} candidates. Minimum selected bbox gap: {closest:.0f} m.")
    print("Dev IDs:", ", ".join(tile.id for tile in dev))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tiles", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--seed-file", type=Path, required=True, help="Private file containing the match seed")
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--private", type=Path, required=True)
    parser.add_argument("--exclude-file", type=Path, help="Private text file with visually rejected candidate IDs")
    parser.add_argument("--gallery", action="store_true")
    args = parser.parse_args()
    rng = np.random.default_rng(int(args.seed_file.read_text().strip()))
    exclude = set(args.exclude_file.read_text().split()) if args.exclude_file else set()

    manifest = json.loads(args.tiles.read_bytes())
    metadata = json.loads(args.metadata.read_bytes())["downloaded_ids"]
    latlon = np.array([(float(item["lat"]), float(item["lon"])) for item in metadata.values()])
    points = (latlon[:, ::-1] - ORIGIN) * SCALE
    boxes = {
        record["id"]: (np.array(record["bbox"]).reshape(2, 2)[:, ::-1] - ORIGIN) * SCALE
        for record in manifest["tiles"]
    }
    areas = {key: np.prod(box[1] - box[0]) for key, box in boxes.items()}
    limits = np.percentile(list(areas.values()), AREA_PERCENTILES)
    candidates = []
    for record, indices in read_tiles(manifest, latlon):
        tile_id = record["id"]
        if indices is None:
            parser.exit(1, f"Metadata does not reproduce the packed bounds for {tile_id}.\n")
        area = areas[tile_id]
        if not limits[0] <= area <= limits[-1]:
            continue
        # Keep the geometric fit stable when a visual exclusion changes.
        tile_rng = np.random.default_rng(int(tile_id.split("-")[-1]))
        measured = measure(record, points[indices], boxes[tile_id], area, tile_rng)
        if measured is not None:
            candidates.append(measured)
    pairs = pick_pairs(candidates, limits[1], exclude, rng)
    if not pairs:
        parser.exit(1, "Could not find six separated pairs satisfying all match tolerances.\n")
    write_outputs(args, pairs, candidates, points, limits)


if __name__ == "__main__":
    main()
