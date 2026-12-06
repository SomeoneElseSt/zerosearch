"""zslab-feed: the hot research feed pool for the lab.

    uv run --with modal modal deploy lab/feed/app.py
    uv run --with modal modal run lab/feed/app.py::fetch_now

Keyless sources, pulled every 15 minutes into one pool (each optional: a
failing or blocked source is logged in /health and the rest keep going):
  - Hugging Face daily papers (community upvotes, GitHub/project links)
  - arXiv newest listings for cs.CV, cs.GR, cs.RO (RSS)
  - Bluesky public AppView (CV/3D/graphics/ML researcher lists + public feeds)
  - Hacker News top stories (ML/vision/3D keyword prefilter)
  - Reddit r/MachineLearning and r/computervision hot
  - GitHub trending (daily)

`GET /feed?agent_id=&n=10` returns a random sample of unseen items weighted by
per-source-normalized hotness x recency, spanning several sources.
`GET /feed/post/<id>` returns the item plus resolved links.
"""

import email.utils
import html
import json
import os
import random
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import modal

APP_NAME = "zslab-feed"
POOL_DICT_NAME = "zslab-feed-pool"
SEEN_DICT_NAME = "zslab-feed-seen"
LINKS_DICT_NAME = "zslab-feed-links"
TOKEN_SECRET_NAME = "zerosearch-token"

HF_URL = "https://huggingface.co/api/daily_papers?sort=trending&limit=50"
ARXIV_RSS_URL = "https://rss.arxiv.org/rss/cs.CV+cs.GR+cs.RO"
ARXIV_API = "https://export.arxiv.org/api/query?id_list="
ARXIV_FALLBACK_URL = (
    "https://export.arxiv.org/api/query?search_query=cat:cs.CV+OR+cat:cs.GR+OR+cat:cs.RO"
    "&sortBy=submittedDate&sortOrder=descending&max_results=100"
)
BSKY_API = "https://public.api.bsky.app/xrpc"
HN_TOP_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{item_id}.json"
REDDIT_URL = "https://www.reddit.com/r/{sub}/hot.json?limit=50&raw_json=1"
GITHUB_TRENDING_URL = "https://github.com/trending?since=daily"

FETCH_PERIOD_MINUTES = 15
FETCH_TIMEOUT_S = 600
POOL_LIMIT = 3000
SUMMARY_MAX_CHARS = 600
TITLE_MAX_CHARS = 300
SAMPLE_DEFAULT = 10
SAMPLE_MAX = 50
RECENCY_HALF_LIFE_DAYS = 14.0
UNKNOWN_AGE_DAYS = 365.0
WEIGHT_FLOOR = 0.05
SOURCE_TIMEOUT_S = 20
WORKERS = 8
LINK_TIMEOUT_S = 15
LINK_MAX_BYTES = 2 * 1024 * 1024
USER_AGENT = "zslab-feed/1.0"
REDDIT_USER_AGENT = "zslab-feed/1.0 (research paper feed; +https://zerosearch.ai)"
ARXIV_NS = {"atom": "http://www.w3.org/2005/Atom"}
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
ARXIV_DESCRIPTION_PREFIX_RE = re.compile(r"^arXiv:\S+\s+Announce Type:\s*\S+\s*", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"']+")
URL_TRAILING = ".,);:!?]}'"
TAG_RE = re.compile(r"<[^>]+>")

BSKY_STARTER_QUERIES = ("computer vision", "3d vision", "computer graphics", "machine learning")
BSKY_PACKS_PER_QUERY = 2
BSKY_LIST_PAGE = 100
BSKY_ACTOR_LIMIT = 40
BSKY_POSTS_PER_ACTOR = 5
BSKY_FEED_QUERIES = ("machine learning", "science")
BSKY_FEEDS_PER_QUERY = 2
BSKY_FEED_LIMIT = 20
BSKY_CACHE_TTL_DAYS = 1.0

HN_MAX_ITEMS = 40
HN_KEYWORDS = (
    "machine learning", " ml ", "llm", "vision", "3d", "graphics", "neural",
    "diffusion", "gaussian", "splat", "robot", "arxiv", "transformer",
    "training", "inference", "dataset", "model",
)

REDDIT_SUBS = ("MachineLearning", "computervision")

app = modal.App(APP_NAME)
pool = modal.Dict.from_name(POOL_DICT_NAME, create_if_missing=True)
seen = modal.Dict.from_name(SEEN_DICT_NAME, create_if_missing=True)
links = modal.Dict.from_name(LINKS_DICT_NAME, create_if_missing=True)

feed_image = modal.Image.debian_slim(python_version="3.12").pip_install("fastapi[standard]")


# ---------------------------------------------------------------- helpers

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_text(text: str) -> str:
    return " ".join((text or "").split())


def _summary(text: str) -> str:
    return _clean_text(text)[:SUMMARY_MAX_CHARS]


def _strip_html(text: str) -> str:
    return html.unescape(TAG_RE.sub(" ", text or ""))


def _urls(text: str) -> list[str]:
    found = []
    for match in URL_RE.findall(text or ""):
        url = match.rstrip(URL_TRAILING)
        if url not in found:
            found.append(url)
    return found


def _dedupe(values) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _http_get(url: str, timeout: int = SOURCE_TIMEOUT_S,
              user_agent: str = USER_AGENT) -> tuple[bytes | None, str | None]:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), None
    except Exception as error:
        return None, f"{type(error).__name__}: {error}"


def _get_json(url: str, timeout: int = SOURCE_TIMEOUT_S,
              user_agent: str = USER_AGENT) -> tuple[object | None, str | None]:
    body, error = _http_get(url, timeout, user_agent)
    if error:
        return None, error
    try:
        return json.loads(body), None
    except json.JSONDecodeError as error:
        return None, f"invalid JSON: {error}"


def _gather(function, values) -> list:
    values = list(values)
    if not values:
        return []
    with ThreadPoolExecutor(max_workers=WORKERS) as executor:
        return list(executor.map(function, values))


def _from_epoch(seconds) -> str | None:
    if not seconds:
        return None
    return datetime.fromtimestamp(float(seconds), tz=timezone.utc).isoformat()


def _parse_published(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _research_related(title: str) -> bool:
    padded = f" {title.lower()} "
    return any(keyword in padded for keyword in HN_KEYWORDS)


def _item(post_id: str, source: str, title: str, summary: str, urls: list[str],
          hotness: float, published: str | None, fetched_at: str) -> dict:
    return {
        "id": post_id,
        "source": source,
        "title": _clean_text(title)[:TITLE_MAX_CHARS],
        "summary": _summary(summary),
        "urls": _dedupe(urls),
        "hotness": float(hotness or 0),
        "published": published,
        "fetched_at": fetched_at,
    }


# ---------------------------------------------------------------- Hugging Face

def _normalize_hf(item: dict, fetched_at: str) -> dict | None:
    paper = item.get("paper") or {}
    paper_id = paper.get("id") or item.get("id")
    title = paper.get("title") or item.get("title")
    if not paper_id or not title:
        return None
    urls = [f"https://arxiv.org/abs/{paper_id}", paper.get("githubRepo") or "",
            paper.get("projectPage") or ""]
    return _item(f"hf:{paper_id}", "huggingface", title,
                 paper.get("summary") or item.get("summary") or "", urls,
                 paper.get("upvotes") or 0,
                 paper.get("publishedAt") or item.get("publishedAt"), fetched_at)


def _fetch_hf(fetched_at: str) -> tuple[list[dict], str | None]:
    payload, error = _get_json(HF_URL)
    if error:
        return [], f"huggingface: {error}"
    if not isinstance(payload, list):
        return [], "huggingface: response is not a list"
    items = [_normalize_hf(item, fetched_at) for item in payload if isinstance(item, dict)]
    return [item for item in items if item], None


# ---------------------------------------------------------------- arXiv

def _arxiv_id_from_url(url: str) -> str:
    return urllib.parse.urlparse(url).path.rstrip("/").split("/")[-1]


def _normalize_arxiv(item, fetched_at: str) -> dict | None:
    title = _clean_text(item.findtext("title") or "")
    link = (item.findtext("link") or "").strip()
    if not title or not link:
        return None
    description = ARXIV_DESCRIPTION_PREFIX_RE.sub("", item.findtext("description") or "")
    description = re.sub(r"^Abstract:\s*", "", description, flags=re.IGNORECASE)
    description = description.split("Authors:")[0]
    return _item(f"arxiv:{_arxiv_id_from_url(link)}", "arxiv", title, description, [link],
                 0, _parse_published(item.findtext("pubDate")), fetched_at)


def _fetch_arxiv(fetched_at: str) -> tuple[list[dict], str | None]:
    body, error = _http_get(ARXIV_RSS_URL)
    if error:
        return [], f"arxiv: {error}"
    try:
        root = xml.etree.ElementTree.fromstring(body)
    except xml.etree.ElementTree.ParseError as error:
        return [], f"arxiv: bad RSS XML: {error}"
    items = [_normalize_arxiv(item, fetched_at) for item in root.findall("./channel/item")]
    items = [item for item in items if item]
    if items:
        return items, None
    return _fetch_arxiv_api(fetched_at)


def _strip_arxiv_version(arxiv_id: str) -> str:
    return re.sub(r"v\d+$", "", arxiv_id)


def _normalize_arxiv_api(entry, fetched_at: str) -> dict | None:
    title = _clean_text(entry.findtext("atom:title", default="", namespaces=ARXIV_NS))
    entry_id = entry.findtext("atom:id", default="", namespaces=ARXIV_NS)
    if not title or not entry_id:
        return None
    arxiv_id = _strip_arxiv_version(_arxiv_id_from_url(entry_id))
    if not arxiv_id:
        return None
    summary = entry.findtext("atom:summary", default="", namespaces=ARXIV_NS)
    published = entry.findtext("atom:published", default="", namespaces=ARXIV_NS)
    return _item(f"arxiv:{arxiv_id}", "arxiv", title, summary,
                 [f"https://arxiv.org/abs/{arxiv_id}"], 0, published or None, fetched_at)


def _fetch_arxiv_api(fetched_at: str) -> tuple[list[dict], str | None]:
    body, error = _http_get(ARXIV_FALLBACK_URL)
    if error:
        return [], f"arxiv: RSS empty and API fallback failed: {error}"
    try:
        root = xml.etree.ElementTree.fromstring(body)
    except xml.etree.ElementTree.ParseError as error:
        return [], f"arxiv: RSS empty and API fallback returned bad XML: {error}"
    items = [_normalize_arxiv_api(entry, fetched_at)
             for entry in root.findall("atom:entry", ARXIV_NS)]
    return [item for item in items if item], None


# ---------------------------------------------------------------- Bluesky

def _bsky(path: str, params: dict | None = None):
    url = BSKY_API + "/" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return _get_json(url)


def _bsky_urls(record: dict, post: dict) -> list[str]:
    found = _urls(record.get("text") or "")
    for facet in record.get("facets") or []:
        for feature in facet.get("features") or []:
            if str(feature.get("$type", "")).endswith("#link"):
                found.append(feature.get("uri") or "")
    embed = post.get("embed") or {}
    found.append((embed.get("external") or {}).get("uri") or "")
    return _dedupe(found)


def _normalize_bsky(entry: dict, fetched_at: str) -> dict | None:
    post = entry.get("post") or {}
    record = post.get("record") or {}
    text = _clean_text(record.get("text") or "")
    likes = int(post.get("likeCount") or 0)
    reposts = int(post.get("repostCount") or 0)
    urls = _bsky_urls(record, post)
    if not text or likes + reposts <= 0 or not urls:
        return None
    post_id = post.get("cid") or post.get("uri") or ""
    if not post_id:
        return None
    hotness = likes + 2 * reposts
    return _item(f"bsky:{post_id}", "bluesky", text, text, urls, hotness,
                 record.get("createdAt"), fetched_at)


def _bsky_list_members(list_uri: str) -> list[str]:
    payload, error = _bsky("app.bsky.graph.getList",
                           {"list": list_uri, "limit": BSKY_LIST_PAGE})
    if error or not isinstance(payload, dict):
        return []
    return [item.get("subject", {}).get("handle") or ""
            for item in payload.get("items") or []]


def _bsky_researchers() -> list[str]:
    cached = pool.get("bsky_researchers") or {}
    if cached.get("actors") and _age_days(cached.get("fetched_at")) < BSKY_CACHE_TTL_DAYS:
        return cached["actors"]
    actors = []
    for query in BSKY_STARTER_QUERIES:
        payload, _ = _bsky("app.bsky.graph.searchStarterPacks",
                           {"q": query, "limit": BSKY_PACKS_PER_QUERY})
        for pack in (payload or {}).get("starterPacks") or []:
            list_uri = (pack.get("record") or {}).get("list")
            if list_uri:
                actors.extend(_bsky_list_members(list_uri))
    actors = _dedupe(actors)[:BSKY_ACTOR_LIMIT]
    pool["bsky_researchers"] = {"fetched_at": _now(), "actors": actors}
    return actors


def _bsky_feed_uris() -> list[str]:
    cached = pool.get("bsky_feeds") or {}
    if cached.get("uris") and _age_days(cached.get("fetched_at")) < BSKY_CACHE_TTL_DAYS:
        return cached["uris"]
    uris = []
    for query in BSKY_FEED_QUERIES:
        payload, _ = _bsky("app.bsky.unspecced.getPopularFeedGenerators",
                           {"query": query, "limit": BSKY_FEEDS_PER_QUERY})
        uris.extend(feed.get("uri") or "" for feed in (payload or {}).get("feeds") or [])
    uris = _dedupe(uris)
    pool["bsky_feeds"] = {"fetched_at": _now(), "uris": uris}
    return uris


def _bsky_author_feed(actor: str):
    return _bsky("app.bsky.feed.getAuthorFeed",
                 {"actor": actor, "limit": BSKY_POSTS_PER_ACTOR, "filter": "posts_no_replies"})


def _bsky_custom_feed(feed_uri: str):
    return _bsky("app.bsky.feed.getFeed", {"feed": feed_uri, "limit": BSKY_FEED_LIMIT})


def _fetch_bluesky(fetched_at: str) -> tuple[list[dict], str | None]:
    actors = _bsky_researchers()
    feeds = _bsky_feed_uris()
    results = _gather(_bsky_author_feed, actors) + _gather(_bsky_custom_feed, feeds)
    items = []
    errors = []
    for payload, error in results:
        if error:
            errors.append(error)
            continue
        entries = (payload or {}).get("feed") or []
        items.extend(item for item in
                     (_normalize_bsky(entry, fetched_at) for entry in entries) if item)
    if not actors and not feeds:
        return [], "bluesky: no researcher lists or feeds found"
    if not items and errors:
        return [], f"bluesky: {errors[0]}"
    return items, None


# ---------------------------------------------------------------- Hacker News

def _hn_item(item_id: int):
    return _get_json(HN_ITEM_URL.format(item_id=item_id))


def _normalize_hn(item: dict, fetched_at: str) -> dict | None:
    title = item.get("title") or ""
    if not title or not _research_related(title):
        return None
    discussion = f"https://news.ycombinator.com/item?id={item.get('id')}"
    urls = [item.get("url") or discussion, discussion]
    return _item(f"hn:{item.get('id')}", "hackernews", title, _strip_html(item.get("text") or ""),
                 urls, item.get("score") or 0, _from_epoch(item.get("time")), fetched_at)


def _fetch_hn(fetched_at: str) -> tuple[list[dict], str | None]:
    top, error = _get_json(HN_TOP_URL)
    if error:
        return [], f"hackernews: {error}"
    if not isinstance(top, list):
        return [], "hackernews: topstories is not a list"
    results = _gather(_hn_item, top[:HN_MAX_ITEMS])
    errors = [error for payload, error in results if error]
    items = [item for item in
             (_normalize_hn(payload, fetched_at) for payload, error in results
              if not error and isinstance(payload, dict)) if item]
    if errors and not items:
        return [], f"hackernews: {errors[0]}"
    return items, None


# ---------------------------------------------------------------- Reddit

def _normalize_reddit(data: dict, sub: str, fetched_at: str) -> dict | None:
    title = data.get("title") or ""
    if not title:
        return None
    permalink = f"https://www.reddit.com{data.get('permalink') or ''}"
    external = data.get("url_overridden_by_dest") or data.get("url") or ""
    urls = [permalink] + ([external] if external and "reddit.com" not in external else [])
    return _item(f"reddit:{data.get('id')}", f"reddit:{sub}", title, data.get("selftext") or "",
                 urls, data.get("score") or 0, _from_epoch(data.get("created_utc")), fetched_at)


def _fetch_reddit_sub(sub: str, fetched_at: str):
    payload, error = _get_json(REDDIT_URL.format(sub=sub), user_agent=REDDIT_USER_AGENT)
    if error:
        return [], f"reddit {sub}: {error}"
    children = ((payload or {}).get("data") or {}).get("children") or []
    items = [item for item in
             (_normalize_reddit(child.get("data") or {}, sub, fetched_at) for child in children) if item]
    return items, None


def _fetch_reddit(fetched_at: str) -> tuple[list[dict], str | None]:
    items = []
    errors = []
    for sub in REDDIT_SUBS:
        sub_items, error = _fetch_reddit_sub(sub, fetched_at)
        items.extend(sub_items)
        if error:
            errors.append(error)
    if errors and not items:
        return [], "; ".join(errors)
    return items, None


# ---------------------------------------------------------------- GitHub trending

def _github_blocks(body: str) -> list[str]:
    return re.findall(r"<article[^>]*Box-row[^>]*>(.*?)</article>", body, re.DOTALL)


def _normalize_github(block: str, fetched_at: str) -> dict | None:
    repo = re.search(r'<h2[^>]*>\s*<a[^>]*href="/([^"]+)"', block, re.DOTALL)
    if not repo:
        return None
    name = repo.group(1).strip("/")
    description = re.search(r'<p[^>]*class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', block, re.DOTALL)
    stars = re.search(r"([\d,]+)\s+stars today", block)
    hotness = int(stars.group(1).replace(",", "")) if stars else 0
    return _item(f"gh:{name}", "github", name, _strip_html(description.group(1) if description else ""),
                 [f"https://github.com/{name}"], hotness, fetched_at, fetched_at)


def _fetch_github(fetched_at: str) -> tuple[list[dict], str | None]:
    body, error = _http_get(GITHUB_TRENDING_URL)
    if error:
        return [], f"github: {error}"
    blocks = _github_blocks(body.decode("utf-8", "replace"))
    if not blocks:
        return [], "github: no trending repositories parsed (page layout changed?)"
    items = [item for item in (_normalize_github(block, fetched_at) for block in blocks) if item]
    return items, None


SOURCES = (
    ("huggingface", _fetch_hf),
    ("arxiv", _fetch_arxiv),
    ("bluesky", _fetch_bluesky),
    ("hackernews", _fetch_hn),
    ("reddit", _fetch_reddit),
    ("github", _fetch_github),
)


# ---------------------------------------------------------------- pool

def _merge_posts(existing: list[dict], fresh: list[dict]) -> list[dict]:
    fresh_ids = {post["id"] for post in fresh}
    merged = list(fresh)
    merged.extend(post for post in existing if post["id"] not in fresh_ids)
    return merged[:POOL_LIMIT]


def _fetch_feed() -> dict:
    fetched_at = _now()
    fresh = []
    errors = []
    sources = {}
    for name, fetch in SOURCES:
        items, error = fetch(fetched_at)
        fresh.extend(items)
        sources[name] = {"ok": error is None, "count": len(items), "error": error}
        if error:
            errors.append(error)
    merged = _merge_posts(pool.get("posts") or [], fresh)
    pool["posts"] = merged
    pool["meta"] = {
        "last_fetch": fetched_at,
        "last_ok": not errors,
        "last_count": len(fresh),
        "last_error": "; ".join(errors) or None,
        "sources": sources,
    }
    print(f"feed fetch: {len(fresh)} items, pool {len(merged)}, errors {errors}", flush=True)
    return {"ok": not errors, "fetched": len(fresh), "pool": len(merged), "sources": sources}


@app.function(
    image=feed_image,
    schedule=modal.Period(minutes=FETCH_PERIOD_MINUTES),
    timeout=FETCH_TIMEOUT_S + 120,
)
def fetch_feed() -> dict:
    return _fetch_feed()


@app.function(image=feed_image, timeout=FETCH_TIMEOUT_S + 120)
def fetch_now() -> dict:
    return _fetch_feed()


# ---------------------------------------------------------------- sampling

def _age_days(published: str | None) -> float:
    if not published:
        return UNKNOWN_AGE_DAYS
    try:
        stamp = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return UNKNOWN_AGE_DAYS
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return max(0.0, (datetime.now(timezone.utc) - stamp).total_seconds() / 86400)


def _source_maxima(posts: list[dict]) -> dict:
    maxima = {}
    for post in posts:
        source = post["source"]
        maxima[source] = max(maxima.get(source, 0.0), float(post.get("hotness") or 0))
    return maxima


def _weight(post: dict, maxima: dict) -> float:
    top = maxima.get(post["source"], 0.0)
    normalized = float(post.get("hotness") or 0) / top if top else 0.0
    recency = 0.5 ** (_age_days(post.get("published")) / RECENCY_HALF_LIFE_DAYS)
    return (WEIGHT_FLOOR + normalized) * recency


def _weighted_sample(posts: list[dict], count: int, weights: dict) -> list[dict]:
    keyed = [(random.random() ** (1.0 / max(weights[post["id"]], 1e-9)), post) for post in posts]
    keyed.sort(key=lambda pair: pair[0], reverse=True)
    return [post for _, post in keyed[:count]]


def _unseen_posts(agent_id: str) -> list[dict]:
    posts = pool.get("posts") or []
    seen_ids = set(seen.get(f"agent:{agent_id}") or [])
    return [post for post in posts if post["id"] not in seen_ids]


def _mark_seen(agent_id: str, post_ids: list[str]) -> None:
    current_ids = {post["id"] for post in (pool.get("posts") or [])}
    seen_ids = list(seen.get(f"agent:{agent_id}") or [])
    seen_ids.extend(post_id for post_id in post_ids if post_id not in seen_ids)
    seen[f"agent:{agent_id}"] = [post_id for post_id in seen_ids if post_id in current_ids]


def _sample(agent_id: str, n: int) -> list[dict]:
    unseen = _unseen_posts(agent_id)
    count = min(max(1, min(n, SAMPLE_MAX)), len(unseen))
    if count == 0:
        return []
    maxima = _source_maxima(unseen)
    weights = {post["id"]: _weight(post, maxima) for post in unseen}
    by_source = {}
    for post in unseen:
        by_source.setdefault(post["source"], []).append(post)
    ordered = sorted(by_source, key=lambda source: max(weights[post["id"]]
                                                      for post in by_source[source]), reverse=True)
    picked = [random.choices(by_source[source], weights=[weights[post["id"]]
                                                         for post in by_source[source]], k=1)[0]
              for source in ordered[:count]]
    picked_ids = {post["id"] for post in picked}
    rest = [post for post in unseen if post["id"] not in picked_ids]
    picked.extend(_weighted_sample(rest, count - len(picked), weights))
    random.shuffle(picked)
    _mark_seen(agent_id, [post["id"] for post in picked])
    return picked


# ---------------------------------------------------------------- links + API

def _find_post(post_id: str) -> dict | None:
    for post in pool.get("posts") or []:
        if post["id"] == post_id:
            return post
    return None


def _pool_by_source() -> dict:
    counts = {}
    for post in pool.get("posts") or []:
        counts[post["source"]] = counts.get(post["source"], 0) + 1
    return counts


def _health() -> dict:
    meta = pool.get("meta") or {}
    return {
        "ok": True,
        "service": APP_NAME,
        "pool_size": len(pool.get("posts") or []),
        "pool_by_source": _pool_by_source(),
        "last_fetch": meta.get("last_fetch"),
        "last_ok": meta.get("last_ok"),
        "last_count": meta.get("last_count"),
        "last_error": meta.get("last_error"),
        "sources": meta.get("sources") or {},
    }


def _arxiv_id(final_url: str) -> str | None:
    parts = [part for part in urllib.parse.urlparse(final_url).path.split("/") if part]
    for marker in ("abs", "pdf"):
        if marker in parts and parts.index(marker) + 1 < len(parts):
            return parts[parts.index(marker) + 1].removesuffix(".pdf")
    return None


def _arxiv_metadata(arxiv_id: str) -> dict:
    body, error = _http_get(ARXIV_API + urllib.parse.quote(arxiv_id), timeout=LINK_TIMEOUT_S)
    if error:
        return {"arxiv_id": arxiv_id, "error": error}
    try:
        root = xml.etree.ElementTree.fromstring(body)
    except xml.etree.ElementTree.ParseError as error:
        return {"arxiv_id": arxiv_id, "error": f"bad arXiv XML: {error}"}
    entry = root.find("atom:entry", ARXIV_NS)
    if entry is None:
        return {"arxiv_id": arxiv_id, "error": "arXiv returned no entry"}
    return {
        "arxiv_id": arxiv_id,
        "title": _clean_text(entry.findtext("atom:title", default="", namespaces=ARXIV_NS)),
        "abstract": _clean_text(entry.findtext("atom:summary", default="", namespaces=ARXIV_NS)),
    }


def _page_title(body: str) -> str:
    match = TITLE_RE.search(body)
    if not match:
        return ""
    return _clean_text(html.unescape(match.group(1)))[:TITLE_MAX_CHARS]


def _fetch_link(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=LINK_TIMEOUT_S) as response:
            final_url = response.geturl()
            body = response.read(LINK_MAX_BYTES).decode("utf-8", errors="replace")
    except Exception as error:
        return {"url": url, "final_url": url, "error": f"{type(error).__name__}: {error}"}
    arxiv_id = _arxiv_id(final_url)
    if arxiv_id:
        return {"url": url, "final_url": final_url, **_arxiv_metadata(arxiv_id)}
    return {"url": url, "final_url": final_url, "title": _page_title(body)}


def _resolve_link(url: str) -> dict:
    cached = links.get(url)
    if cached is not None:
        return cached
    resolved = _fetch_link(url)
    links[url] = resolved
    return resolved


@app.function(
    image=feed_image,
    secrets=[modal.Secret.from_name(TOKEN_SECRET_NAME)],
    scaledown_window=300,
    max_containers=1,
)
@modal.concurrent(max_inputs=16)
@modal.asgi_app()
def api():
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    token = os.environ.get("ZEROSEARCH_TOKEN", "")
    web = FastAPI(title=APP_NAME)

    @web.middleware("http")
    async def auth(request: Request, call_next):
        if request.url.path in ("/", "/health"):
            return await call_next(request)
        if not token or request.headers.get("x-zerosearch-token") != token:
            return JSONResponse({"error": "missing or bad X-Zerosearch-Token"}, status_code=401)
        return await call_next(request)

    @web.get("/")
    def root():
        return {"ok": True, "service": APP_NAME}

    @web.get("/health")
    def health():
        return _health()

    @web.get("/feed")
    def feed(agent_id: str = "", n: int = SAMPLE_DEFAULT):
        if not agent_id:
            return JSONResponse({"error": "agent_id is required"}, status_code=400)
        posts = _sample(agent_id, n)
        return {
            "agent_id": agent_id,
            "n": len(posts),
            "posts": posts,
            "exhausted": not posts and bool(pool.get("posts")),
        }

    @web.get("/feed/post/{post_id}")
    def feed_post(post_id: str):
        post = _find_post(post_id)
        if post is None:
            return JSONResponse({"error": "unknown post id"}, status_code=404)
        return {"post": post, "links": [_resolve_link(url) for url in post.get("urls") or []]}

    return web
