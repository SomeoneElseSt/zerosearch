"""Offline checks for gateway experiment-file staging (no Modal).

Run: cd gateway && python3 test_exp_files.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exp_files  # noqa: E402

AGENT = "L-w001"
EXP = f"{AGENT}-trial-v1"


def check(name, condition, detail=""):
    print(f"{'ok  ' if condition else 'FAIL'} {name}" + ("" if condition else f" :: {detail}"))
    if not condition:
        raise SystemExit(1)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        written = exp_files.write_experiment_files(root, AGENT, EXP, {
            "run.py": "print('hi')\n",
            "helpers/util.py": "X = 1\n",
            "config.json": '{"a": 1}',
        })
        check("writes run.py and helpers",
              sorted(written) == ["config.json", "helpers/util.py", "run.py"], written)
        base = root / AGENT / EXP
        check("files are on disk", (base / "run.py").read_text() == "print('hi')\n"
              and (base / "helpers" / "util.py").exists())

        for bad in ("../escape.py", "/etc/passwd.py", "a/../../b.py", "a/./b.py",
                    "run.txt", "run.py/", ""):
            written = exp_files.write_experiment_files(root, AGENT, EXP, {bad: "x"})
            check(f"rejects {bad!r}", written == [], written)
        check("nothing escaped", not (root / "escape.py").exists()
              and not (root / "b.py").exists())

        written = exp_files.write_experiment_files(root, "../agent", EXP, {"run.py": "x"})
        check("rejects a bad agent id", written == [], written)
        written = exp_files.write_experiment_files(root, AGENT, EXP,
                                                   {"run.py": "x" * 100}, max_bytes=10)
        check("rejects an over-cap upload", written == [], written)
        written = exp_files.write_experiment_files(root, AGENT, EXP, {"run.py": 42})
        check("rejects non-text content", written == [], written)
        written = exp_files.write_experiment_files(root, AGENT, EXP, {})
        check("empty upload is a no-op", written == [], written)
    print("all exp_files checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
