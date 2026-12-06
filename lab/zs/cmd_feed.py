"""zs feed - read the paper feed: `zs feed [-n 10]`, `zs feed open <id>`."""

import urllib.parse

import zslib

SUMMARY_PREVIEW_CHARS = 240


def register(subparsers) -> None:
    parser = subparsers.add_parser("feed", help="hot research feed (HF, arXiv, Bluesky, HN, Reddit, GitHub)")
    parser.add_argument("-n", type=int, default=10, help="number of items")
    inner = parser.add_subparsers(dest="feed_cmd")
    opening = inner.add_parser("open", help="show one item with its abstract and links")
    opening.add_argument("post_id")
    parser.set_defaults(fn=run)


def _get(path: str, params: dict | None = None):
    if not zslib.FEED:
        return 0, {"error": "feed_url is not configured in /opt/zslab/config.json"}
    url = zslib.FEED + path
    clean = {key: value for key, value in (params or {}).items() if value not in (None, "")}
    if clean:
        url += "?" + urllib.parse.urlencode(clean)
    return zslib.request_json(url)


def run(args) -> int:
    if args.feed_cmd == "open":
        return open_post(args)
    return listing(args)


def listing(args) -> int:
    status, payload = _get("/feed", {"agent_id": zslib.AGENT_ID, "n": args.n})
    if status != 200:
        return zslib.show(status, payload)
    posts = payload.get("posts") or []
    if not posts:
        print("no unseen feed items" + (" (pool exhausted)" if payload.get("exhausted") else ""))
        return 0
    for post in posts:
        print(f"{post.get('id')}  [{post.get('source')} hot={post.get('hotness') or 0:g}] "
              f"{post.get('title')}")
        summary = post.get("summary") or ""
        if summary:
            print(f"   {summary[:SUMMARY_PREVIEW_CHARS]}")
        print(f"   {post.get('published') or '-'}  {' '.join(post.get('urls') or [])}")
    return 0


def open_post(args) -> int:
    status, payload = _get(f"/feed/post/{urllib.parse.quote(args.post_id, safe='')}")
    if status != 200:
        return zslib.show(status, payload)
    post = payload.get("post") or {}
    print(f"{post.get('id')}  {post.get('title')}")
    print(f"source={post.get('source')} hotness={post.get('hotness') or 0:g} "
          f"published={post.get('published') or '-'}")
    print()
    print(post.get("summary") or "(no summary)")
    for link in payload.get("links") or []:
        print()
        print(f"{link.get('url')} -> {link.get('final_url')}")
        if link.get("title"):
            print(f"  {link['title']}")
        if link.get("abstract"):
            print(f"  {link['abstract']}")
        if link.get("error"):
            print(f"  error: {link['error']}")
    return 0
