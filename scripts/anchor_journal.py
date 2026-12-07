#!/usr/bin/env python3
"""Anchor the Titan desk's hash-chained ledger head for one day.

The desk's back-office ledger (kalshi.signals.ledger in kalshi-trader-v2)
is a hash chain derived deterministically from the canonical sources —
the journal, the agent log, the resolutions file and the paper trades
log. This script re-derives that chain in memory (read-only: it never
writes the ledger or any engine file), verifies it end to end, and
records the chain head in ``anchors.txt`` in the site root:

    YYYY-MM-DD <chain-head-hash> <entry-count>

Committing that line to this git repository is the anchor: the GitHub
commit timestamp is public, third-party proof that the desk's record
existed in exactly this form on that date. Any later alteration,
reorder, or deletion in the source records changes the derived head
hash, so a re-derivation either reproduces the anchored hash or the
tampering is visible. Re-running for the same date replaces that
date's line (the earlier commit stays in git history).

Usage
-----
    python3 scripts/anchor_journal.py [--date YYYY-MM-DD] [--commit]

Defaults: date = today in America/Los_Angeles; engine =
~/workspace/kalshi-trader-v2. With ``--commit`` the script also runs
git add / commit / push for anchors.txt in the site repo.

FOR LATER SCHEDULING (e.g. from the hourly paper-run jobs), the exact
command is:

    python3 /home/hatch/workspace/titansignal-site/scripts/anchor_journal.py --commit
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HEADER = """# Titan Signal — daily journal hash anchors.
# One line per day: YYYY-MM-DD <ledger chain-head hash> <entry count>.
# The chain is the desk's back-office ledger (kalshi.signals.ledger),
# derived deterministically from its canonical sources; the git commit
# timestamp of each line is the public proof the record existed in
# this form on that date. Regenerate/verify with:
#   python3 scripts/anchor_journal.py --commit
"""


def load_chain(engine: Path):
    """Derive + verify the ledger chain from the canonical sources,
    resolving source files exactly as the ledger CLI does."""
    sys.path.insert(0, str(engine))
    from kalshi.runner import DEFAULT_CONFIG, _deep_merge, load_config
    from kalshi.signals.ledger import (
        DEFAULT_JOURNAL_FILE,
        DEFAULT_LEDGER_FILE,  # noqa: F401  (kept for parity with the CLI)
        DEFAULT_LOG_FILE,
        DEFAULT_RESOLUTIONS_FILE,
        DEFAULT_TRADES_LOG,
        _load_jsonl,
        derive_entries,
        head_hash,
        verify_chain,
    )

    config: dict = {}
    config_path = engine / "config.yaml"
    if config_path.exists():
        config = _deep_merge(DEFAULT_CONFIG, load_config(config_path))
    sig_cfg = config.get("signals", {})
    files = {
        "journal": engine / str(sig_cfg.get("desk_journal_file",
                                            DEFAULT_JOURNAL_FILE)),
        "log": engine / DEFAULT_LOG_FILE,
        "resolutions": engine / DEFAULT_RESOLUTIONS_FILE,
        "trades": engine / str(config.get("log_path", DEFAULT_TRADES_LOG)),
    }
    entries = derive_entries(
        _load_jsonl(files["journal"]), _load_jsonl(files["log"]),
        _load_jsonl(files["resolutions"]), _load_jsonl(files["trades"]))
    result = verify_chain(entries)
    if not result["ok"]:
        raise SystemExit(
            f"chain verification FAILED at entry {result['break_seq']}: "
            f"{result['detail']} — refusing to anchor")
    return entries, head_hash(entries)


def update_anchors(anchors_path: Path, date: str, head: str,
                   count: int) -> str:
    line = f"{date} {head} {count}"
    lines: list[str] = []
    if anchors_path.exists():
        for raw in anchors_path.read_text(encoding="utf-8").splitlines():
            if raw.startswith("#") or not raw.strip():
                continue
            if raw.split(" ", 1)[0] == date:
                continue  # same-day re-run replaces the line
            lines.append(raw.strip())
    lines.append(line)
    lines.sort(key=lambda item: item.split(" ", 1)[0])
    anchors_path.write_text(HEADER + "\n".join(lines) + "\n",
                            encoding="utf-8")
    return line


def git_commit(site_root: Path, date: str, head: str, count: int) -> None:
    def run(*argv: str) -> None:
        proc = subprocess.run(argv, cwd=site_root, capture_output=True,
                              text=True)
        if proc.returncode != 0:
            raise SystemExit(f"git {' '.join(argv[1:])} failed:\n"
                             f"{proc.stdout}{proc.stderr}")

    run("git", "add", "anchors.txt")
    run("git", "commit", "-m",
        f"Journal anchor {date}: chain head {head[:16]}… ({count} entries)")
    run("git", "push")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine",
                        default=str(Path.home() / "workspace"
                                    / "kalshi-trader-v2"))
    parser.add_argument("--anchors",
                        default=str(Path(__file__).resolve().parent.parent
                                    / "anchors.txt"))
    parser.add_argument("--date", default=None,
                        help="anchor date YYYY-MM-DD (default: today in "
                             "America/Los_Angeles)")
    parser.add_argument("--commit", action="store_true",
                        help="git add/commit/push anchors.txt afterwards")
    args = parser.parse_args()

    date = args.date or datetime.now(
        ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    entries, head = load_chain(Path(args.engine))
    line = update_anchors(Path(args.anchors), date, head, len(entries))
    print(f"chain verified intact: {len(entries)} entries")
    print(f"anchor: {line}")
    if args.commit:
        git_commit(Path(args.anchors).resolve().parent, date, head,
                   len(entries))
        print("committed + pushed anchors.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
