"""LLM vision judges — binary answers only (ARCH.md).

Panel = 3 vision models on Modal Shared Endpoints (GLM / Qwen-VL / Kimi):
each gets 1 vote per question, majority decides. Checklist per sampled
flythrough frame + randomized A-vs-B vs champion. Reached via Modal's
OpenAI-compatible inference gateway:
Authorization = MODAL_PROXY_TOKEN_ID.MODAL_PROXY_TOKEN_SECRET, model = the
endpoint's hostname. Images go as base64 data URLs.
"""

import base64
import io
import os
import random
import re
from concurrent.futures import ThreadPoolExecutor

import requests

INFERENCE_BASE = "https://inference.us-west.modal.direct/v1"
MAX_TOKENS = 300  # judge endpoints are thinking models; reasoning eats tokens
TIMEOUT_S = 120
MAX_CONCURRENT_REQUESTS = 8

CHECKLIST = [
    ("street", "Answer only YES or NO: does this look like a real street photograph of a city neighborhood?"),
    ("coherent", "Answer only YES or NO: is the scene geometry coherent — buildings, road and cars have consistent, solid shapes (not chaotic noise or a jumble)?"),
    ("clean", "Answer only YES or NO: is the image mostly free of severe artifacts — floating blobs, smeared streaks, or black/blank voids covering a large part of the view?"),
]
AB_PROMPT = (
    "Two renders labeled A (left) and B (right) show the same street viewpoint. "
    "Answer only A or B: which looks more like a real street photograph?"
)


def _auth() -> str:
    tid = os.environ["MODAL_PROXY_TOKEN_ID"]
    secret = os.environ["MODAL_PROXY_TOKEN_SECRET"]
    return f"{tid}.{secret}"


def _png_data_url(rgb_uint8) -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(rgb_uint8).save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


_ATTENTION_ERRORS: list = []  # (endpoint, status, snippet) needing human eyes
_RAW_REPLIES: list = []  # every judge reply, raw + parsed; private detail only


def drain_attention_errors() -> list:
    errs, _ATTENTION_ERRORS[:] = _ATTENTION_ERRORS[:], []
    return errs


def drain_replies() -> list:
    """Every raw judge reply since last drain (incl. unparseable + None on
    endpoint errors). Replies can reveal hidden-tile details — private volume
    only, never hub events."""
    out, _RAW_REPLIES[:] = _RAW_REPLIES[:], []
    return out


def _chat(prompt: str, data_urls: list[str], endpoint: str) -> str | None:
    content = [{"type": "text", "text": prompt}] + [
        {"type": "image_url", "image_url": {"url": u}} for u in data_urls
    ]
    body = {
        "model": endpoint,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": MAX_TOKENS,
        "temperature": 0,
    }
    try:
        r = requests.post(
            f"{INFERENCE_BASE}/chat/completions",
            headers={"Authorization": f"Bearer {_auth()}"},
            json=body,
            timeout=TIMEOUT_S,
        )
        if r.status_code != 200:
            if r.status_code in (401, 402, 403) or any(
                k in r.text.lower()
                for k in ("quota", "credit", "payment", "billing", "insufficient")
            ):
                _ATTENTION_ERRORS.append((endpoint, r.status_code, r.text[:160]))
            print(f"[judge] HTTP {r.status_code}: {r.text[:200]}")
            return None
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as exc:
        print(f"[judge] {exc}")
        return None


_WORD_YESNO = re.compile(r"\b(YES|NO)\b")
_WORD_AB = re.compile(r"\b(A|B)\b")


def _parse_yesno(raw: str) -> bool | None:
    """Last whole-word YES/NO in the reply (thinking models put it at the end)."""
    ms = _WORD_YESNO.findall(raw.upper())
    return None if not ms else ms[-1] == "YES"


def _parse_ab(raw: str) -> bool | None:
    """Last standalone A/B in the reply's tail -> True = picked A (left)."""
    ms = _WORD_AB.findall(raw.upper()[-160:])
    return None if not ms else ms[-1] == "A"


def _ask_question(job):
    key, prompt, url, name, endpoint = job
    return key, name, _chat(prompt, [url], endpoint)


def _judge_batch(questions, endpoints: dict):
    """Keep request concurrency bounded and record replies in submission order."""
    jobs = (
        (key, prompt, url, name, endpoint)
        for key, prompt, url in questions
        for name, endpoint in endpoints.items()
    )
    with ThreadPoolExecutor(max_workers=MAX_CONCURRENT_REQUESTS) as pool:
        for key, name, raw in pool.map(_ask_question, jobs):
            _RAW_REPLIES.append({"endpoint": name, "raw": raw})
            yield key, raw


def _yesno_votes(questions, endpoints: dict):
    for key, raw in _judge_batch(questions, endpoints):
        if raw is None:
            continue
        vote = _parse_yesno(raw)
        if vote is not None:
            yield key, vote


FAITHFUL_PROMPT = (
    "Two images side by side: left is a real street photograph, right is a "
    "reconstruction rendered from the same camera. Answer only YES or NO: do "
    "these two images show the same place with the same layout?"
)


def judge_faithful(pair_frames: list, endpoints: dict) -> dict:
    """pairs: list of [real|render] strips. Per pair: one vote per model."""
    questions = ((None, FAITHFUL_PROMPT, _png_data_url(frame)) for frame in pair_frames)
    votes = [vote for _, vote in _yesno_votes(questions, endpoints)]
    yes, n = sum(votes), len(votes)
    return {"pass": None if n == 0 else yes > n / 2, "yes": yes, "n": n}


def judge_checklist(frames: list, endpoints: dict) -> dict:
    """frames: list of HxWx3 uint8. Per question: votes = models x frames."""
    urls = [_png_data_url(frame) for frame in frames]
    questions = ((qid, prompt, url) for qid, prompt in CHECKLIST for url in urls)
    votes = {qid: [] for qid, _ in CHECKLIST}
    for qid, vote in _yesno_votes(questions, endpoints):
        votes[qid].append(vote)
    results = {}
    for qid, answers in votes.items():
        yes, n = sum(answers), len(answers)
        results[qid] = {"pass": n > 0 and yes > n / 2, "yes": yes, "n": n}
    valid_questions = [result for result in results.values() if result["n"]]
    all_pass = all(result["pass"] for result in valid_questions) if valid_questions else None
    return {"pass": all_pass, "questions": results}


def _ab_questions(cand_frames: list, champ_frames: list, seed: int):
    import numpy as np

    rng = random.Random(seed)
    for cf, hf in zip(cand_frames, champ_frames):
        cand_left = rng.random() < 0.5
        pair = np.concatenate([cf, hf] if cand_left else [hf, cf], axis=1)
        strip = np.full((pair.shape[0], 12, 3), 255, dtype=np.uint8)
        half = pair.shape[1] // 2
        pair = np.concatenate([pair[:, :half], strip, pair[:, half:]], axis=1)
        yield cand_left, AB_PROMPT, _png_data_url(pair)


def judge_ab(cand_frames: list, champ_frames: list, endpoints: dict,
             seed: int = 0) -> dict:
    """Randomized A-vs-B on matched viewpoints; 3 model votes per pair."""
    wins = n_votes = 0
    questions = _ab_questions(cand_frames, champ_frames, seed)
    for cand_left, raw in _judge_batch(questions, endpoints):
        if raw is None:
            continue
        picked_left = _parse_ab(raw)
        if picked_left is None:
            continue
        n_votes += 1
        wins += int(picked_left == cand_left)
    return {
        "wins": wins,
        "n_votes": n_votes,
        "beats_champion": None if n_votes == 0 else wins > n_votes / 2,
        "win_share": None if n_votes == 0 else wins / n_votes,
    }


def elo_update(ra: float, rb: float, score_a: float, k: float = 32.0) -> tuple[float, float]:
    ea = 1.0 / (1.0 + 10 ** ((rb - ra) / 400.0))
    return ra + k * (score_a - ea), rb + k * ((1 - score_a) - (1 - ea))
