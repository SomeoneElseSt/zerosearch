"""Literature scout: Kimi turns the current bottleneck into queries, arXiv +
Semantic Scholar (plain HTTP, no keys) supply papers, Kimi picks the promising ones.

Runs every SCOUT_INTERVAL_SECONDS from the director loop, offset from the
fresh-eyes review. Like the reviewer it is not a Pi agent, never blocks the
loop and never raises: a failed step is logged and skipped.
"""

import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import reviewer

SCOUT_INTERVAL_SECONDS = 30 * 60
FIRST_SCOUT_SECONDS = 20 * 60  # 15 min after the first review
MAX_QUERIES = 4
PER_QUERY = 8
KEEP_PAPERS = 20
ABSTRACT_CHARS = 1200
HTTP_TIMEOUT_S = 20
ARXIV_API = "http://export.arxiv.org/api/query"
S2_API = "https://api.semanticscholar.org/graph/v1/paper/search"
S2_FIELDS = "title,abstract,year,citationCount,externalIds,url"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}
USER_AGENT = "zerosearch-scout/1.0 (mailto:research@zerosearch.local)"
SUGGESTED_KEEP = 500

PROBLEM = ("city-scale 3D reconstruction and novel-view synthesis from sparse, "
           "unposed street-level Mapillary photos")

QUERY_PROMPT = """You scout the literature for a research population working on: {problem}

The fresh-eyes review of the population (latest; may be empty):
{review}

Reply with ONLY a JSON list of {n} short, concrete search queries (English, 3-8 words each)
that would find published methods relevant to the current bottleneck. No prose."""

PICK_PROMPT = """You are picking literature for a research population working on: {problem}

What the population has tried, found and falsified (notes, truncated):
{notes}

Candidate papers (title, year, citations, abstract):
{papers}

Pick the 2-3 most promising papers/methods for us. For each: title + link + year, the core
idea in one line, why it targets our bottleneck, the cheapest first experiment on our data
(one tile, honest held-out split), and whether code/weights are public. Be brief."""


def _chat(system: str, user: str, max_tokens: int = 2000) -> str | None:
    return reviewer.chat(system, user, max_tokens=max_tokens)


# ---- step 1: queries --------------------------------------------------------

def parse_queries(reply: str | None, max_queries: int = MAX_QUERIES) -> list[str]:
    """JSON list from the model reply, tolerating fences and surrounding prose."""
    if not reply:
        return []
    match = re.search(r"\[[^\[\]]*\]", reply, re.S)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
    except ValueError:
        return []
    queries = []
    for item in items if isinstance(items, list) else []:
        text = item.get("query") if isinstance(item, dict) else item
        if isinstance(text, str) and text.strip():
            queries.append(" ".join(text.split())[:200])
    return queries[:max_queries]


def queries_for(review_text: str, max_queries: int = MAX_QUERIES) -> list[str]:
    reply = _chat("You turn research bottlenecks into literature search queries.",
                  QUERY_PROMPT.format(problem=PROBLEM, review=(review_text or "(none yet)")[:6000],
                                      n=max_queries))
    return parse_queries(reply, max_queries)


# ---- step 2: papers ---------------------------------------------------------

def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _arxiv_id(url: str) -> str:
    match = re.search(r"(?:abs|pdf)/([^/?#\s]+)", url or "")
    return re.sub(r"v\d+$", "", match.group(1)) if match else ""


def paper_key(paper: dict) -> str:
    return paper.get("arxiv_id") or _norm_title(paper.get("title", "")) or paper.get("url", "")


def parse_arxiv(body: bytes) -> list[dict]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return []
    papers = []
    for entry in root.findall("a:entry", ATOM_NS):
        url = entry.findtext("a:id", "", ATOM_NS).strip()
        title = " ".join(entry.findtext("a:title", "", ATOM_NS).split())
        abstract = " ".join(entry.findtext("a:summary", "", ATOM_NS).split())
        year = (entry.findtext("a:published", "", ATOM_NS) or "")[:4]
        if not title:
            continue
        papers.append({"title": title, "abstract": abstract[:ABSTRACT_CHARS],
                       "year": int(year) if year.isdigit() else 0,
                       "citations": 0, "arxiv_id": _arxiv_id(url),
                       "url": url or f"https://arxiv.org/abs/{_arxiv_id(url)}",
                       "source": "arxiv"})
    return papers


def parse_s2(body: bytes) -> list[dict]:
    try:
        data = json.loads(body)
    except ValueError:
        return []
    papers = []
    for item in data.get("data") or []:
        title = (item.get("title") or "").strip()
        if not title:
            continue
        arxiv_id = ((item.get("externalIds") or {}).get("ArXiv") or "")
        papers.append({"title": title,
                       "abstract": (item.get("abstract") or "")[:ABSTRACT_CHARS],
                       "year": int(item.get("year") or 0),
                       "citations": int(item.get("citationCount") or 0),
                       "arxiv_id": re.sub(r"v\d+$", "", arxiv_id),
                       "url": item.get("url") or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else ""),
                       "source": "semanticscholar"})
    return papers


def _http(url: str, timeout: int = HTTP_TIMEOUT_S) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except Exception:
        return b""  # 429 / network / timeout: skip this source, keep going


def arxiv_query(query: str) -> str:
    """AND the words (like zs lit): a single quoted phrase is too restrictive."""
    terms = [f'all:"{term}"' for term in query.split()]
    return " AND ".join(terms) if terms else f'all:"{query}"'


def fetch_arxiv(query: str, n: int = PER_QUERY) -> list[dict]:
    params = urllib.parse.urlencode({"search_query": arxiv_query(query),
                                    "sortBy": "relevance", "max_results": n})
    return parse_arxiv(_http(f"{ARXIV_API}?{params}"))


def fetch_s2(query: str, n: int = PER_QUERY) -> list[dict]:
    params = urllib.parse.urlencode({"query": query, "limit": n, "fields": S2_FIELDS})
    return parse_s2(_http(f"{S2_API}?{params}"))


def select_papers(papers: list[dict], suggested: set[str] | list[str] = (),
                  keep: int = KEEP_PAPERS) -> list[dict]:
    """Dedupe by title, drop already-suggested keys, keep the newest/most cited
    with an abstract."""
    seen_keys = set(suggested)
    seen_titles: set[str] = set()
    kept = []
    for paper in sorted(papers, key=lambda p: (p.get("year") or 0, p.get("citations") or 0),
                        reverse=True):
        title = _norm_title(paper.get("title", ""))
        key = paper_key(paper)
        if not title or title in seen_titles or key in seen_keys:
            continue
        if not (paper.get("abstract") or "").strip():
            continue
        seen_titles.add(title)
        seen_keys.add(key)
        kept.append(paper)
        if len(kept) >= keep:
            break
    return kept


# ---- step 3: pick ----------------------------------------------------------

def format_papers(papers: list[dict]) -> str:
    lines = []
    for paper in papers:
        lines.append(f"- {paper['title']} ({paper.get('year') or '?'}, "
                     f"{paper.get('citations', 0)} cites) {paper.get('url', '')}\n"
                     f"  {paper.get('abstract', '')[:600]}")
    return "\n".join(lines) or "(none)"


def pick_papers(notes: str, papers: list[dict]) -> str:
    reply = _chat("You pick the most relevant papers for a research population.",
                  PICK_PROMPT.format(problem=PROBLEM, notes=(notes or "(none)")[:12000],
                                     papers=format_papers(papers)),
                  max_tokens=reviewer.MAX_TOKENS + 2000)  # Kimi reasons first; 3000 left no answer
    return (reply or "").strip()


# ---- the whole scout -------------------------------------------------------

def run_scout(review_text: str, notes: str, suggested: set[str] | list[str] = ()) -> dict:
    """Queries -> papers -> pick. Returns {text, urls, suggested, queries, papers}."""
    queries = queries_for(review_text)
    if not queries:
        return {"text": "", "urls": [], "suggested": [], "queries": [], "papers": 0}
    papers = []
    for query in queries:  # sequential: be polite to both APIs
        papers += fetch_arxiv(query) + fetch_s2(query)
    kept = select_papers(papers, suggested)
    if not kept:
        return {"text": "", "urls": [], "suggested": [], "queries": queries, "papers": 0}
    text = pick_papers(notes, kept)
    return {"text": text, "urls": [p["url"] for p in kept if p.get("url")],
            "suggested": [paper_key(p) for p in kept],
            "queries": queries, "papers": len(kept)}
