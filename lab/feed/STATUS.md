# 3-feed: the hot research feed

Owner: `lab/feed/` and `lab/zs/cmd_feed.py`. Deployed app: `zslab-feed`.

## What works

- `lab/feed/app.py`: Modal app `zslab-feed` with a scheduled fetch every 15 min
  (`fetch_feed`) and a manual trigger (`fetch_now`), plus one ASGI web endpoint.
- Keyless sources, each optional (a failure is recorded in `/health` and the
  others keep going):
  - Hugging Face daily papers (`daily_papers?sort=trending`), upvotes + GitHub/project links.
  - arXiv newest listings for cs.CV+cs.GR+cs.RO (RSS); when RSS is empty
    (weekends) it falls back to the arXiv Atom API, sorted by submission date.
  - Bluesky public AppView: researcher handles from public CV / 3D vision /
    graphics / ML starter packs (`searchStarterPacks` -> `getList`), their author
    feeds, plus public ML/science custom feeds (`getPopularFeedGenerators` ->
    `getFeed`). Keeps posts with likes/reposts and links.
  - Hacker News top stories, filtered by a cheap ML/vision/3D keyword prefilter.
  - Reddit r/MachineLearning and r/computervision hot.
  - GitHub trending daily.
- One item shape: `{id, source, title, summary (<=600), urls, hotness,
  published, fetched_at}`.
- Pool in Dict `zslab-feed-pool` (last 3000), per-agent seen sets in
  `zslab-feed-seen`, link-resolution cache in `zslab-feed-links`.
- `GET /feed?agent_id=&n=10`: random sample of unseen items, weighted by
  per-source-normalized hotness x recency (half-life 14 days), and it takes one
  item per source first so a sample spans several sources.
- `GET /feed/post/<id>`: the item plus resolved links (t.co-style expansion,
  arXiv API title+abstract for arXiv links, page title otherwise).
- `GET /health`: pool size, per-source pool counts, last fetch, per-source last
  errors. `/health` is open; `/feed` and `/feed/post` need `X-Zerosearch-Token`.
- `lab/zs/cmd_feed.py`: `zs feed [-n 10]` and `zs feed open <id>`, using
  `zslib.request_json`, `zslib.FEED`, `zslib.AGENT_ID` and the config at
  `/opt/zslab/config.json`.

## How it was tested

- `modal deploy lab/feed/app.py` succeeded.
- `modal run lab/feed/app.py::fetch_now`: 179 items into the pool
  (HF 50, Bluesky 117, HN 1, GitHub 11) and Reddit logged as blocked.
- `curl .../health` showed the per-source counts and the Reddit 403 error.
- Called `/feed` and `/feed/post/<id>` from a throwaway Modal function that
  holds the `zerosearch-token` secret (the token never left Modal): two
  consecutive samples for the same agent had no overlap, a second agent got a
  fresh sample spanning HF/GitHub/Bluesky/HN, and post detail resolved arXiv
  abstracts, GitHub and project-page titles.
- `zs feed --help`, `zs feed open --help`, and the unconfigured-config error
  path were exercised locally.

## What is left

- Reddit returns HTTP 403 from Modal's IPs; it is logged in `/health` and
  skipped. If Reddit is wanted, it needs an OAuth app or a different egress.
- arXiv RSS is empty on weekends, so the API fallback covers it; after the
  fallback the pool has 100 arXiv items (verified in /health).
- The CLI was not run end-to-end against the deployed feed from a local shell
  because `ZEROSEARCH_TOKEN` is only available inside Modal; its request path is
  the same `zslib.request_json` used by the other commands.
- No `zs-x-feed` secret and no bird/X dependency: dropped per the reviewer's
  change of source.
