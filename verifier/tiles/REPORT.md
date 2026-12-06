# San Francisco benchmark tile selection

The development and evaluation sets each contain six street-level tiles, one in each combination of west, central, and east San Francisco and two area bands. The tile order puts all three regions and both area bands in the first three entries, which is the subset the verifier uses by default.

## Method

- Reconstructed the stable median splits from the 575,450 downloaded GPS records and checked the count and bounding box of every shard against the 1,024-tile manifest. Checked each final shard's exact image IDs against its tar index during photo review.
- Kept bounding boxes between the 30th and 90th area percentiles, **4.13–24.08 ha**, with a **9.89 ha** split for sampling. The low cutoff removes the smallest, often highly concentrated patches. The high cutoff excludes the largest sparse tiles. Capped aspect ratio at **2.6:1** and required GPS points to fill at least **32%** of the box by convex hull to filter out strips or boxes inflated by a few outliers.
- Limited repeated positions to **48%** after grouping into 1 m cells, and limited the busiest 15 m cell to **14%** of images. Required at least **73%** of occupied 4 m cells to be in a single component when linking cell centers within 18 m. This filters out concentrated clusters and disconnected fragments. GPS stack rates and spatial connectivity are proxies for capture diversity. The data has no capture sequence, creator, or heading.
- Fit up to eight street-like traces by seeded random sampling. Each trace fits an occupied-cell corridor within 4 m of its centerline, runs for at least 33 m, has at least eight occupied 4 m cells, and has no gap over 13 m. At least three traces must jointly cover **42%** of occupied 4 m cells. A junction needs an angle of at least 33°, proximity to both trace extents, at least three arms of 13 m or longer, and three occupied cells within 12 m. Nearby junction detections are merged within 23 m. A trace can represent part of a street or a separate lane.
- Split the city at longitude −122.47 and −122.43. Within each region and area band, matched tiles on area, image density, aspect, hull fill, 1 m stacking, 15 m cell concentration, median nearest-neighbor spacing, trace coverage, connected share, trace count, and junction count. The seeded search favors close matches and enforces **600 m** of bounding-box separation between every pair of selected tiles across both splits.
- Inspected scatter plots for all **176** GPS-screened candidates. Read five geographically dispersed JPEGs from each proposed shard via tar offsets, starting near its median position and selecting farthest points in succession. Iterated on selections that showed repeated large banners, overpasses that looked like junctions in GPS, or severe camera obstruction. The spot-check is a sample of each shard, so occasional banners, glare and unusual camera angles can remain.

## Development tiles

| Tile | Region | Images | Area (ha) | Img/ha | Aspect | Hull | Stacked | Hot cell | NN (m) | Traces | Junctions | Trace coverage | Connected |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| tile-0097 | West | 562 | 8.74 | 64 | 1.05 | 97% | 2% | 2% | 2.58 | 8 | 1 | 65% | 87% |
| tile-0180 | Central | 562 | 14.25 | 39 | 1.16 | 89% | 3% | 3% | 2.25 | 8 | 1 | 52% | 76% |
| tile-0560 | East | 562 | 9.51 | 59 | 1.61 | 85% | 6% | 4% | 2.02 | 8 | 3 | 92% | 97% |
| tile-0291 | West | 562 | 12.19 | 46 | 1.52 | 87% | 3% | 3% | 2.35 | 8 | 3 | 79% | 94% |
| tile-0469 | Central | 562 | 7.29 | 77 | 1.23 | 91% | 7% | 4% | 2.06 | 8 | 1 | 66% | 93% |
| tile-0742 | East | 562 | 11.41 | 49 | 1.23 | 94% | 4% | 2% | 2.09 | 8 | 2 | 62% | 84% |

The closest bounding boxes across the twelve selected tiles are **770 m** apart. See [citywide overview](overview.png) and [development scatter plots](dev_scatter.png). Hidden plots, per-tile statistics, matching diagnostics, and the selection seed are on `zerosearch-private:/tile_selection/`.

## Reproduce

From the repo root, download `/tiles/tiles.json` and `/coordinates/download_metadata.json` from `cityzero-sf`. An authorized reviewer can download `seed` and `excludes` from `zerosearch-private:/tile_selection/` and run the selector locally. The selector writes candidate outputs and does not publish them.

```sh
uv run --no-project --with numpy==2.5.5 --with scipy==1.18.1 --with matplotlib==3.11.2 \
  python verifier/tiles/select_tiles.py \
  --tiles /path/to/tiles.json --metadata /path/to/download_metadata.json \
  --seed-file /path/to/private/seed --exclude-file /path/to/private/excludes \
  --public /path/to/dev-output --private /path/to/private-output --gallery
```
