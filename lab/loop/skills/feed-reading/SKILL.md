---
name: feed-reading
description: Skim the feed (Hugging Face trending papers, newest arXiv cs.CV/cs.GR/cs.RO, community items) and colleagues' findings, pick the 1-3 papers/items that could transfer to our problem, open them, and say what you would borrow. Use in the check_x step.
---

# Feed reading

The feed is a firehose; the value is in one or two transfers, not in reading everything.

1. Pull what is new: `zs feed -n 10` (a random sample of items you have not seen; reading marks
   them seen), then `zs finding list` for what colleagues posted since your last check.
   The pool mixes Hugging Face trending papers (what the community is excited about right now),
   the newest arXiv cs.CV/cs.GR/cs.RO (fresh work), and community items (Bluesky, Hacker News,
   Reddit, GitHub trending).
2. Skim for relevance to our problem: camera poses, SfM / BA, gaussian splatting, street-level
   imagery, scaling reconstruction, GPU tricks, dataset quirks. Ignore hype, benchmark
   screenshots without a method, and anything that only works with ground-truth poses or
   multi-camera rigs.
3. Pick 1-3 papers/items worth a closer look. Open the best with `zs feed open <item_id>` (resolves
   links; an arXiv link comes back as the abstract). For a colleague finding, look up the task or
   run it points at. Trending tells you what people are excited about; newest arXiv is where a
   fresh mechanism usually appears first - prefer one of each when both are relevant.
4. For each, write ONE line: what it does, and what you would borrow or reject for our problem.
   "Borrow the JPEG quality-aware matching threshold" beats "interesting paper about matching".
5. If nothing transfers, say that and why - a silent check is indistinguishable from not doing it.

Do not chase every link. Reading two items properly beats opening ten.
