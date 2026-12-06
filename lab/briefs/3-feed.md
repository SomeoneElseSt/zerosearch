# Brief 3: the X feed
Read `lab/CONTRACT.md` first. You own `lab/feed/` and `lab/zs/cmd_feed.py`.

The tool is `bird` (X CLI by Peter Steinberger, npm `@steipete/bird`; the original GitHub repo was taken down, forks such as github.com/Oceanswave/bird exist). `bird home -n N --json` returns the For You feed; auth is the X web session cookies via env `AUTH_TOKEN` and `CT0`. Find the installable version that works (check npm first), pin it.

Build:
1. `lab/feed/app.py`: Modal app `zslab-feed`. Image with node + pinned bird. Secret `zs-x-feed` (AUTH_TOKEN, CT0) — it may not exist yet: the app must still deploy (look the secret up at runtime or deploy the fetch function separately) and the fetch must log a clear "secret zs-x-feed missing: create it with AUTH_TOKEN and CT0 from a logged-in x.com session" and post nothing. Scheduled fetch every 15 min (+ a manual trigger function): `bird home -n 100 --json`, normalize to `{id, author, text, urls, created_at, likes, fetched_at}`, dedupe into the pool (Volume `zslab` under `/feed/` or Dict `zslab-feed-pool`). Keep the last ~3000 posts.
2. Web endpoint (auth header `X-Zerosearch-Token`, secret `zerosearch-token`): `GET /feed?agent_id=&n=10` -> random sample of posts this agent has not seen yet, marked seen (per-agent seen set). Randomized, not chronological. `GET /feed/post/<id>` -> the post + resolved links: expand t.co, for arxiv.org links fetch title + abstract from the arXiv API, for other links the page title. `GET /health` -> pool size, last fetch time, last error.
3. `lab/zs/cmd_feed.py`: `zs feed [-n 10]` prints the posts compactly with ids; `zs feed open <id>`. Use `lab/zs/zslib.py` helpers if they exist (pane 2 writes them in parallel; if missing, keep a tiny local `_get()` and note it).
4. Test: deploy; show health reporting the missing secret clearly. If `zs-x-feed` exists by the time you finish, run the fetch and show real posts. Do not ask the user for cookies and never print them.
Write `lab/feed/STATUS.md`. Reply DONE.
