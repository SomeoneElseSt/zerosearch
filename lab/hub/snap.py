"""SubQ Snap decision client for the lab hub.

This is the only module in the lab that talks to Snap. It turns a state plus a
set of questions into typed answers, retries rate limits and server errors, and
returns None (with a logged reason) when no answer can be had.

API: POST https://api.subq.ai/v1/systemone
Docs: https://docs.subq.ai/markdown/endpoints/decisions-api.md
"""

import json
import os
import time
import urllib.error
import urllib.request

SNAP_URL = "https://api.subq.ai/v1/systemone"
SNAP_MODEL = "subq-snap-latest"
REQUEST_TIMEOUT_S = 180
MAX_ATTEMPTS = 4
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 20.0
RETRY_STATUS = {429, 500, 502, 503, 504, 529}
ERROR_BODY_CHARS = 500


def _backoff(attempt: int) -> float:
    return min(BACKOFF_MAX_S, BACKOFF_START_S * 2 ** (attempt - 1))


def _post(body: dict, api_key: str) -> tuple[dict | None, int | None, str]:
    """One POST. Returns (payload, status, error_text). status is None on a
    network failure. payload is None unless the call succeeded."""
    data = json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    request = urllib.request.Request(SNAP_URL, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
            raw = response.read()
    except urllib.error.HTTPError as error:
        return None, error.code, error.read().decode("utf-8", "replace")[:ERROR_BODY_CHARS]
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return None, None, f"{type(error).__name__}: {error}"
    try:
        payload = json.loads(raw)
    except ValueError as error:
        return None, 0, f"malformed response: {error}: {raw[:ERROR_BODY_CHARS]!r}"
    return payload, 200, ""


def decide(state, questions: dict, images: list | None = None) -> dict | None:
    """Ask Snap `questions` about `state`. Returns the answers mapping
    {question_name: answer} or None when Snap cannot answer.

    state: text, object or array. questions: {name: {type, instructions,
    criteria}}. images: optional list of {mediaType, base64} objects.
    """
    api_key = os.environ.get("SUBQ_API_KEY", "")
    if not api_key:
        print("snap: SUBQ_API_KEY is not set", flush=True)
        return None
    if not questions:
        print("snap: no questions to ask", flush=True)
        return None
    body = {"model": SNAP_MODEL, "state": state, "questions": questions}
    if images:
        body["images"] = images

    for attempt in range(1, MAX_ATTEMPTS + 1):
        payload, status, error = _post(body, api_key)
        if status == 200 and isinstance(payload, dict):
            answers = payload.get("answers")
            if isinstance(answers, dict):
                return answers
            print(f"snap: response has no answers: {str(payload)[:ERROR_BODY_CHARS]}", flush=True)
            return None
        retryable = status is None or status in RETRY_STATUS or status == 0
        if not retryable or attempt == MAX_ATTEMPTS:
            print(f"snap: giving up after {attempt} attempt(s), status={status}: {error}", flush=True)
            return None
        wait = _backoff(attempt)
        print(f"snap: status={status}, retrying in {wait:.1f}s: {error}", flush=True)
        time.sleep(wait)
    return None


def fit(items, max_chars: int) -> str:
    """Join items (newest first) into one context string of at most max_chars.

    Whole items are kept while they fit; a single oversized first item is cut.
    Used to keep the novelty context inside Snap's context window.
    """
    kept: list[str] = []
    used = 0
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        room = max_chars - used
        if room <= 0:
            break
        if len(text) > room:
            if not kept:
                kept.append(text[:room])
            break
        kept.append(text)
        used += len(text) + 2  # the "\n\n" separator
    return "\n\n".join(kept)
