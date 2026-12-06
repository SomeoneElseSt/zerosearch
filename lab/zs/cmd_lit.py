"""`zs lit`: literature search/read (arXiv + Semantic Scholar, GitHub repos).

Ported verbatim from orchestrator/zs (the `lit` section) to the lab plugin
interface: `register(subparsers)` wires `zs lit search|read|repos|repo`.
No hub config or token is needed.
"""

import hashlib
import html as html_lib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree


def fail(message: str) -> int:
    print(json.dumps({"error": message}))
    return 1


# ---- lit: literature search/read (arXiv + Semantic Scholar; no keys needed) ---

LIT_CACHE_DIR = os.environ.get("ZS_LIT_CACHE", "/tmp/zs-lit-cache")
LIT_HOST_INTERVAL_SECONDS = 1.1  # <=1 req/s per host
LIT_SEARCH_CACHE_SECONDS = 7 * 24 * 3600
LIT_READ_CHARS = 6000
LIT_ABSTRACT_CHARS = 600
ARXIV_API = "https://export.arxiv.org/api/query"
S2_API = "https://api.semanticscholar.org/graph/v1/paper/search"
LIT_USER_AGENT = "zerosearch-lit/1.0 (mailto:research@zerosearch.local)"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
CODE_URL_RE = re.compile(
    r"https?://(?:github\.com|paperswithcode\.com|gitlab\.com|bitbucket\.org)/[^\s)\]>\"']+")
METHOD_HEADING_RE = re.compile(
    r"\b(method|approach|methodology|our model|the model|framework|pipeline|system|"
    r"proposed|technique|algorithm)\b", re.I)


def _lit_cache_path(kind: str, key: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", key)
    return os.path.join(LIT_CACHE_DIR, f"{kind}-{safe}.json")


def _lit_throttle(url: str) -> None:
    host = urllib.parse.urlparse(url).netloc
    stamp = os.path.join(LIT_CACHE_DIR, "rate-" + host.replace(".", "_"))
    os.makedirs(LIT_CACHE_DIR, exist_ok=True)
    try:
        with open(stamp) as fh:
            last = float(fh.read().strip() or 0)
    except Exception:
        last = 0.0
    wait = LIT_HOST_INTERVAL_SECONDS - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    with open(stamp, "w") as fh:
        fh.write(str(time.time()))


def _lit_get(url: str, timeout: int = 40) -> tuple[int, bytes, str]:
    """GET with a per-host throttle and 429 backoff. Returns (status, body, final_url)."""
    for attempt in range(3):
        _lit_throttle(url)
        request = urllib.request.Request(url, headers={"User-Agent": LIT_USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read(), response.geturl()
        except urllib.error.HTTPError as error:
            if error.code == 429 and attempt < 2:
                time.sleep(5 * (attempt + 1))
                continue
            return error.code, b"", url
        except Exception as error:
            return 0, f"{type(error).__name__}: {error}".encode(), url
    return 0, b"", url


def _norm_arxiv_id(raw: str) -> str:
    raw = raw.strip()
    match = re.search(r"(?:abs|pdf|html)/([^/?#\s]+)", raw)
    if match:
        raw = match.group(1)
    raw = re.sub(r"^arxiv:?", "", raw, flags=re.I).removesuffix(".pdf")
    return re.sub(r"v\d+$", "", raw.strip("/"))


def _code_link(text: str) -> str:
    match = CODE_URL_RE.search(text or "")
    return match.group(0).rstrip(".,;") if match else ""


def _arxiv_search(query: str, n: int) -> list[dict]:
    terms = [f'all:"{term}"' for term in query.split()]
    params = {"search_query": " AND ".join(terms) if terms else f'all:"{query}"',
              "max_results": str(n), "sortBy": "relevance"}
    status, body, _ = _lit_get(f"{ARXIV_API}?{urllib.parse.urlencode(params)}")
    if status != 200:
        return []
    try:
        root = xml.etree.ElementTree.fromstring(body)
    except xml.etree.ElementTree.ParseError:
        return []
    results = []
    for entry in root.findall("a:entry", ATOM_NS):
        link = entry.findtext("a:id", "", ATOM_NS)
        results.append({
            "title": " ".join(entry.findtext("a:title", "", ATOM_NS).split()),
            "year": (entry.findtext("a:published", "", ATOM_NS) or "")[:4],
            "arxiv_id": _norm_arxiv_id(link),
            "abstract": " ".join(entry.findtext("a:summary", "", ATOM_NS).split()),
            "source": "arxiv",
        })
    return results


def _s2_search(query: str, n: int) -> list[dict]:
    params = {"query": query, "limit": str(n),
              "fields": "title,year,abstract,externalIds,url"}
    status, body, _ = _lit_get(f"{S2_API}?{urllib.parse.urlencode(params)}")
    if status != 200:
        return []
    try:
        data = json.loads(body)
    except Exception:
        return []
    results = []
    for paper in data.get("data") or []:
        arxiv_id = (paper.get("externalIds") or {}).get("ArXiv") or ""
        results.append({
            "title": paper.get("title") or "",
            "year": str(paper.get("year") or ""),
            "arxiv_id": _norm_arxiv_id(arxiv_id) if arxiv_id else "",
            "abstract": paper.get("abstract") or "",
            "url": paper.get("url") or "",
            "source": "semanticscholar",
        })
    return results


def cmd_lit_search(args) -> int:
    query = " ".join(args.query)
    cache = _lit_cache_path("search", hashlib.sha1(query.encode()).hexdigest()[:16])
    if not args.fresh and os.path.exists(cache) and \
            time.time() - os.path.getmtime(cache) < LIT_SEARCH_CACHE_SECONDS:
        with open(cache) as fh:
            out = json.load(fh)
        out["cached"] = True
        print(json.dumps(out, indent=2))
        return 0

    merged: dict[str, dict] = {}
    for paper in _s2_search(query, args.n) + _arxiv_search(query, args.n):
        key = paper["arxiv_id"] or paper["title"].strip().lower()
        if not key:
            continue
        existing = merged.get(key)
        if existing is None:
            merged[key] = paper
            continue
        for field in ("arxiv_id", "abstract", "year"):
            if not existing.get(field) and paper.get(field):
                existing[field] = paper[field]

    results = list(merged.values())[: args.n]
    for paper in results:
        abstract = paper.get("abstract") or ""
        paper["abstract"] = abstract[:LIT_ABSTRACT_CHARS]
        code = _code_link(abstract)
        if code:
            paper["code"] = code
    out = {"query": query, "count": len(results), "results": results}
    os.makedirs(LIT_CACHE_DIR, exist_ok=True)
    with open(cache, "w") as fh:
        json.dump(out, fh)
    print(json.dumps(out, indent=2))
    return 0 if results else 1


def _strip_html(fragment: str) -> str:
    fragment = re.sub(r"(?is)<(script|style|math)[^>]*>.*?</\1>", " ", fragment)
    text = re.sub(r"(?s)<[^>]+>", " ", fragment)
    return " ".join(html_lib.unescape(text).split())


def _abs_page(url: str) -> dict:
    status, body, _ = _lit_get(url)
    if status != 200:
        return {}
    page = body.decode("utf-8", "replace")
    title = ""
    match = re.search(r'(?is)<h1[^>]*class="title[^"]*"[^>]*>(.*?)</h1>', page)
    if match:
        title = _strip_html(match.group(1)).removeprefix("Title:").strip()
    abstract = ""
    match = re.search(r'(?is)<blockquote[^>]*class="abstract[^"]*"[^>]*>(.*?)</blockquote>', page)
    if match:
        abstract = _strip_html(match.group(1)).removeprefix("Abstract:").strip()
    return {"title": title, "abstract": abstract}


def _html_full_text(arxiv_id: str) -> tuple[str, str]:
    """Returns (page_html, resolved_url) for the arXiv HTML full text, or ("", url)."""
    url = f"https://arxiv.org/html/{arxiv_id}"
    status, body, final = _lit_get(url)
    if status != 200:
        return "", url
    page = body.decode("utf-8", "replace")
    # Versionless requests land on a version list; follow the first version link.
    if f"/html/{arxiv_id}v" in page and "ltx_title" not in page:
        match = re.search(r'href="(/html/[^"]+)"', page)
        if not match:
            return "", url
        status, body, final = _lit_get("https://arxiv.org" + match.group(1))
        if status != 200:
            return "", final
        page = body.decode("utf-8", "replace")
    if "ltx_" not in page:
        return "", final
    return page, final


def _full_text(page: str) -> str:
    """Page text without arXiv site chrome: start at the LaTeXML content div."""
    for pattern in (r'(?is)<div[^>]*class="[^"]*ltx_page_content', r"(?is)<h[1-6][^>]*>"):
        match = re.search(pattern, page)
        if match:
            return _strip_html(page[match.start():])
    return _strip_html(page)


def _method_section(page: str) -> tuple[str, str]:
    """Find the method-ish section: heading match → text until next same-level heading."""
    headings = [(m.start(), m.end(), int(m.group(1)), _strip_html(m.group(2)))
                for m in re.finditer(r"(?is)<h([1-6])[^>]*>(.*?)</h\1>", page)]
    picked = -1
    for index, (_, _, level, text) in enumerate(headings):
        if 2 <= level <= 4 and METHOD_HEADING_RE.search(text):
            picked = index
            break
    if picked == -1:
        return "", ""
    start, _, level, title = headings[picked]
    end = len(page)
    for h_start, _, h_level, _ in headings[picked + 1:]:
        if h_level <= level:
            end = h_start
            break
    return title, _strip_html(page[headings[picked][1]:end])


def _pdf_text(arxiv_id: str) -> str:
    status, body, _ = _lit_get(f"https://arxiv.org/pdf/{arxiv_id}", timeout=60)
    if status != 200 or not body.startswith(b"%PDF"):
        return ""
    try:
        import fitz  # pymupdf — present in the research image, not the Pi sandbox
    except ImportError:
        return ""
    path = os.path.join(LIT_CACHE_DIR, f"pdf-{arxiv_id}.pdf")
    os.makedirs(LIT_CACHE_DIR, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(body)
    try:
        with fitz.open(path) as doc:
            return "\n".join(page.get_text() for page in doc)
    except Exception:
        return ""


def _pdf_method_section(text: str) -> tuple[str, str]:
    match = re.search(r"(?im)^\s*\d*\.?\s*(method|approach|methodology|our method|"
                      r"proposed method|the proposed).{0,40}$", text)
    if not match:
        return "", ""
    rest = text[match.end():]
    nxt = re.search(r"(?m)^\s*\d+\.?\s*[A-Z][A-Za-z ]{2,40}$", rest)
    return match.group(0).strip(), rest[: nxt.start() if nxt else None]


def cmd_lit_read(args) -> int:
    arxiv_id = _norm_arxiv_id(args.arxiv_id)
    if not arxiv_id:
        return fail(f"could not parse arXiv id from {args.arxiv_id!r}")
    cache = _lit_cache_path("read", arxiv_id)
    if not args.fresh and os.path.exists(cache):
        with open(cache) as fh:
            out = json.load(fh)
        out["cached"] = True
        print(json.dumps(out, indent=2))
        return 0

    meta = _abs_page(f"https://arxiv.org/abs/{arxiv_id}")
    if not meta:
        return fail(f"could not fetch arXiv page for {arxiv_id}")

    text, section_title, source = "", "", ""
    page, resolved = _html_full_text(arxiv_id)
    if page:
        section_title, text = _method_section(page)
        source = "html"
        if len(text) < 400:  # thin section — take the body text instead
            text = _full_text(page)
            section_title = "(full text)"
    if not text:
        pdf = _pdf_text(arxiv_id)
        if pdf:
            section_title, text = _pdf_method_section(pdf)
            source = "pdf"
            if not text:
                text, section_title = pdf, "(full text)"
    if not text:
        text, section_title, source = meta["abstract"], "(abstract only)", "abstract"

    out = {"arxiv_id": arxiv_id, "title": meta["title"], "abstract": meta["abstract"],
           "section": section_title, "source": source or "abstract",
           "url": resolved if page else f"https://arxiv.org/abs/{arxiv_id}",
           "text": text[:LIT_READ_CHARS], "chars": min(len(text), LIT_READ_CHARS)}
    code = _code_link(meta["abstract"])
    if code:
        out["code"] = code
    os.makedirs(LIT_CACHE_DIR, exist_ok=True)
    with open(cache, "w") as fh:
        json.dump(out, fh)
    print(json.dumps(out, indent=2))
    return 0


GH_API = "https://api.github.com"
GH_README_CHARS = 6000


def _gh_json(url: str) -> tuple[int, object]:
    status, body, _ = _lit_get(url)
    if status != 200:
        return status, body.decode(errors="replace")[:200]
    return status, json.loads(body)


def _cached(kind: str, key: str, fresh: bool):
    cache = _lit_cache_path(kind, key)
    if not fresh and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < LIT_SEARCH_CACHE_SECONDS:
        with open(cache) as fh:
            return cache, json.load(fh)
    return cache, None


def _save(cache: str, data) -> None:
    os.makedirs(LIT_CACHE_DIR, exist_ok=True)
    with open(cache, "w") as fh:
        json.dump(data, fh)


def cmd_lit_repos(args) -> int:
    """GitHub repo search: papers' official/unofficial implementations."""
    query = " ".join(args.query)
    cache, hits = _cached("gh", f"{query}-{args.n}", args.fresh)
    if hits is None:
        url = f"{GH_API}/search/repositories?" + urllib.parse.urlencode(
            {"q": query, "sort": "stars", "order": "desc", "per_page": args.n})
        status, data = _gh_json(url)
        if status != 200:
            return fail(f"github search failed ({status}): {data} (unauthenticated limit: 10 searches/min)")
        hits = [{"repo": r["full_name"], "stars": r["stargazers_count"], "updated": r["pushed_at"][:10],
                 "language": r.get("language"), "description": (r.get("description") or "")[:LIT_ABSTRACT_CHARS],
                 "url": r["html_url"]} for r in data.get("items", [])]
        _save(cache, hits)
    print(json.dumps(hits, indent=2))
    return 0


def cmd_lit_repo(args) -> int:
    """README (trimmed) + top-level file listing of one repo, e.g. `zs lit repo facebookresearch/vggt`."""
    name = re.sub(r"^https?://github\.com/", "", args.repo).strip("/")
    cache, info = _cached("ghrepo", name, args.fresh)
    if info is None:
        status, readme = _lit_get(f"{GH_API}/repos/{name}/readme")[:2]
        text = ""
        if status == 200:
            meta = json.loads(readme)
            raw_status, raw, _ = _lit_get(meta["download_url"])
            text = raw.decode(errors="replace") if raw_status == 200 else ""
        status, tree = _gh_json(f"{GH_API}/repos/{name}/contents")
        files = [f"{x['name']}{'/' if x['type'] == 'dir' else ''}" for x in tree] if status == 200 else []
        if not text and not files:
            return fail(f"could not read github repo {name} ({status})")
        info = {"repo": name, "url": f"https://github.com/{name}", "files": files,
                "readme": text[:GH_README_CHARS], "readme_truncated": len(text) > GH_README_CHARS}
        _save(cache, info)
    print(json.dumps(info, indent=2))


LIT_COMMANDS = {
    "search": cmd_lit_search,
    "read": cmd_lit_read,
    "repos": cmd_lit_repos,
    "repo": cmd_lit_repo,
}


def register(subparsers) -> None:
    p = subparsers.add_parser("lit", help="literature search/read (arXiv, S2, GitHub)")
    sub = p.add_subparsers(dest="lit_cmd", required=True)
    s = sub.add_parser("search", help="arXiv + Semantic Scholar paper search")
    s.add_argument("query", nargs="+")
    s.add_argument("--n", type=int, default=10)
    s.add_argument("--fresh", action="store_true")
    r = sub.add_parser("read", help="abstract + method section of one paper (~6k chars)")
    r.add_argument("arxiv_id")
    r.add_argument("--fresh", action="store_true")
    g = sub.add_parser("repos", help="GitHub repo search for implementations")
    g.add_argument("query", nargs="+")
    g.add_argument("--n", type=int, default=10)
    g.add_argument("--fresh", action="store_true")
    g = sub.add_parser("repo", help="README (trimmed) + file listing of one repo")
    g.add_argument("repo")
    g.add_argument("--fresh", action="store_true")
    p.set_defaults(fn=lambda a: LIT_COMMANDS[a.lit_cmd](a))
