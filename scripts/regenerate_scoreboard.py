#!/usr/bin/env python3
"""Regenerate the public Titan Signal scoreboard from the paper engine's data.

Reads the REAL track record out of the forecasting engine's data files and
rewrites ``scoreboard.html`` + ``scoreboard-data.json`` in the site root.
No numbers are hand-typed anywhere: every figure on the page comes from the
engine's own calibration harness (``kalshi.calibration`` in kalshi-trader-v2)
run over the source files below.

Sources
-------
1. Legacy / pre-Ergo consensus record (agent ``titan_composite``):
   - signals:     <engine>/backtests/v0-paper-replay-2026-11-17/v0-signals.jsonl
                  (the v0 paper system's 48 bets, converted to v2 format)
   - resolutions: ~/workspace/kalshi-trader/logs/resolutions.jsonl
                  (the live resolution log the hourly sweep keeps updating;
                  carries ticker -> outcome plus the side-aware bet record)
2. Live v2 signal log (per-agent, incl. the Ergo forecaster):
   - signals:     <engine>/signals/titan_signals.jsonl
   - resolutions: <engine>/signals/resolutions.jsonl (optional; signals may
                  also carry an inline ``outcome``)
3. The desk's own scoreboard (settlement-watcher output, split by verdict):
   - <engine>/signals/scoreboard.json — passed forecasts, skeptic kills and
     risk vetoes, each with its own Brier vs the market baseline, copied
     verbatim into the ``desk_scoreboard`` section of the data file.
4. The paper books (one state file per book):
   - <engine>/logs/paper_state.json, paper_state_run100.json,
     paper_state_run1000.json, paper_state_run10000.json — starting
     bankroll, cash, open positions and realised P&L per book. Open
     positions are carried at their entry prices (the state files record
     no live marks), so a book's value-vs-start moves only on realised
     P&L; ``capital_at_risk`` is the most the open positions can still
     lose from entry.

Usage
-----
    python3 scripts/regenerate_scoreboard.py [--engine PATH] [--out-dir PATH]

Defaults: engine = ~/workspace/kalshi-trader-v2, out-dir = the site root
(the parent directory of this script's folder). Paper-only data; this
script never trades, never sends anything, and never touches the network.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

GATE_MIN_RESOLVED = 100
ERGO_AGENT = "ergo_forecaster"
LEGACY_LABEL = "titan_composite (pre-Ergo consensus)"
ERGO_MILESTONES = (25, 50, 75, 100)


def fmt(value, digits=4):
    return "—" if value is None else f"{value:.{digits}f}"


def fmt_pct(value):
    return "—" if value is None else f"{value:.1f}%"


def load_engine(engine_dir: Path):
    sys.path.insert(0, str(engine_dir))
    from kalshi.calibration import (  # noqa: E402
        brier_score,
        load_resolved,
        log_loss,
        pct_right_side,
        reliability_bins,
    )
    return load_resolved, brier_score, log_loss, pct_right_side, reliability_bins


def agent_stats(rows, brier_score, log_loss, pct_right_side):
    """Stats for one row set, incl. its own market-consensus baseline."""
    with_mid = [r for r in rows if r["mid"] is not None]
    base_brier = None
    if with_mid:
        base_brier = brier_score(
            [{"probability": r["mid"], "outcome": r["outcome"]} for r in with_mid])
    return {
        "n": len(rows),
        "brier": brier_score(rows),
        "log_loss": log_loss(rows),
        "hit_rate_pct": pct_right_side(rows),
        "hits": sum(1 for r in rows
                    if (r["probability"] > 0.5 and r["outcome"] == 1)
                    or (r["probability"] < 0.5 and r["outcome"] == 0)),
        "baseline_n": len(with_mid),
        "baseline_brier": base_brier,
    }


PAPER_BOOKS = (
    ("Main book", "paper_state.json"),
    ("$100 run book", "paper_state_run100.json"),
    ("$1,000 run book", "paper_state_run1000.json"),
    ("$10,000 run book", "paper_state_run10000.json"),
)


def load_paper_books(engine: Path):
    """Per-book standing, computed only from each book's state file."""
    books = []
    for label, filename in PAPER_BOOKS:
        path = engine / "logs" / filename
        if not path.exists():
            continue
        state = json.loads(path.read_text(encoding="utf-8"))
        positions = state.get("positions") or {}
        entry_marks = sum(
            (pos.get("qty", 0) * pos.get("avg_price", 0)
             if pos.get("side") == "buy"
             else -pos.get("qty", 0) * pos.get("avg_price", 0))
            for pos in positions.values())
        capital_at_risk = sum(pos.get("risk_capital", 0)
                              for pos in positions.values())
        realised = sum((state.get("daily_realised") or {}).values())
        book_value = round(state.get("cash", 0) + entry_marks, 2)
        start = state.get("starting_bankroll")
        books.append({
            "label": label,
            "state_file": str(path),
            "state_saved_at": state.get("saved_at"),
            "starting_bankroll": start,
            "cash": state.get("cash"),
            "fills": state.get("fills"),
            "open_positions": len(positions),
            "capital_at_risk": round(capital_at_risk, 2),
            "realised_pnl": round(realised, 2),
            "book_value_entry_marks": book_value,
            "value_vs_start": (round(book_value - start, 2)
                               if start is not None else None),
            "value_vs_start_pct": (
                round(100.0 * (book_value - start) / start, 2)
                if start else None),
        })
    return books


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", default=str(Path.home() / "workspace" / "kalshi-trader-v2"))
    parser.add_argument("--legacy-resolutions",
                        default=str(Path.home() / "workspace" / "kalshi-trader" / "logs" / "resolutions.jsonl"))
    parser.add_argument("--out-dir", default=str(Path(__file__).resolve().parent.parent))
    args = parser.parse_args()

    engine = Path(args.engine)
    out_dir = Path(args.out_dir)
    (load_resolved, brier_score, log_loss,
     pct_right_side, reliability_bins) = load_engine(engine)

    # --- Source 1: legacy pre-Ergo consensus record -------------------------
    legacy_signals = engine / "backtests" / "v0-paper-replay-2026-11-17" / "v0-signals.jsonl"
    legacy = load_resolved(legacy_signals, args.legacy_resolutions)
    legacy_rows = []
    for r in legacy["rows"]:
        r = dict(r)
        r["agent_id"] = LEGACY_LABEL
        legacy_rows.append(r)

    # Side-aware paper-bet record from the live resolution log ("correct").
    bet_rows = []
    res_path = Path(args.legacy_resolutions)
    if res_path.exists():
        for line in res_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    bet_rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    bets_correct = sum(1 for b in bet_rows if b.get("correct") is True)
    bets_n = len(bet_rows)

    # --- Source 2: live v2 signal log (per-agent, incl. Ergo) ---------------
    live_signals = engine / "signals" / "titan_signals.jsonl"
    live_resolutions = engine / "signals" / "resolutions.jsonl"
    live = load_resolved(live_signals, live_resolutions if live_resolutions.exists() else None)
    live_rows = [dict(r) for r in live["rows"]]

    # --- Merge (dedupe on ticker+timestamp+probability) --------------------
    seen = set()
    all_rows = []
    for r in legacy_rows + live_rows:
        key = (r["ticker"], r["timestamp"], round(r["probability"], 6))
        if key in seen:
            continue
        seen.add(key)
        all_rows.append(r)

    overall = agent_stats(all_rows, brier_score, log_loss, pct_right_side)

    per_agent: dict[str, list[dict]] = {}
    for r in all_rows:
        per_agent.setdefault(r["agent_id"] or "unknown", []).append(r)
    agent_reports = {
        name: agent_stats(rows, brier_score, log_loss, pct_right_side)
        for name, rows in sorted(per_agent.items())
    }
    ergo = agent_reports.get(ERGO_AGENT) or {
        "n": 0, "brier": None, "log_loss": None, "hit_rate_pct": None,
        "hits": 0, "baseline_n": 0, "baseline_brier": None,
    }

    # --- Source 3: the desk's own scoreboard (split by verdict) -------------
    desk_path = engine / "signals" / "scoreboard.json"
    desk = (json.loads(desk_path.read_text(encoding="utf-8"))
            if desk_path.exists() else None)

    # --- Source 4: the paper books -------------------------------------------
    paper_books = load_paper_books(engine)

    # --- The gate ------------------------------------------------------------
    beats_baseline = {}
    for name, rep in agent_reports.items():
        beats_baseline[name] = (
            rep["brier"] is not None and rep["baseline_brier"] is not None
            and rep["brier"] < rep["baseline_brier"])
    gate_count_ok = overall["n"] >= GATE_MIN_RESOLVED
    gate_skill_ok = any(beats_baseline.values())
    gate_open = gate_count_ok and gate_skill_ok

    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    data = {
        "generated_at_utc": generated,
        "sources": {
            "legacy_signals": str(legacy_signals),
            "legacy_resolutions": str(res_path),
            "live_signals": str(live_signals),
            "live_signals_read": live["signals_read"],
            "legacy_signals_read": legacy["signals_read"],
            "legacy_unresolved_skipped": legacy["unresolved_skipped"],
        },
        "overall": overall,
        "per_agent": agent_reports,
        "ergo": ergo,
        "desk_scoreboard": desk,
        "paper_books": paper_books,
        "paper_bets_side_aware": {"n": bets_n, "correct": bets_correct,
                                  "pct": round(100.0 * bets_correct / bets_n, 1) if bets_n else None},
        "reliability_bins": reliability_bins(all_rows),
        "gate": {"min_resolved": GATE_MIN_RESOLVED, "resolved": overall["n"],
                 "count_ok": gate_count_ok, "skill_ok": gate_skill_ok,
                 "open": gate_open, "beats_baseline_by_agent": beats_baseline},
        "resolved_forecasts": [
            {"ticker": r["ticker"], "timestamp": r["timestamp"],
             "agent": r["agent_id"], "probability": r["probability"],
             "market_mid": r["mid"], "outcome": r["outcome"]}
            for r in sorted(all_rows, key=lambda x: x["timestamp"] or "")
        ],
    }
    (out_dir / "scoreboard-data.json").write_text(
        json.dumps(data, indent=2), encoding="utf-8")

    html = render_html(data, fmt, fmt_pct)
    (out_dir / "scoreboard.html").write_text(html, encoding="utf-8")

    print(f"resolved={overall['n']} brier={fmt(overall['brier'])} "
          f"hit={fmt_pct(overall['hit_rate_pct'])} "
          f"baseline_brier={fmt(overall['baseline_brier'])} "
          f"ergo_n={ergo['n']} gate_open={gate_open}")
    print(f"wrote {out_dir / 'scoreboard.html'} and {out_dir / 'scoreboard-data.json'}")
    return 0


def render_html(d, fmt, fmt_pct) -> str:
    o = d["overall"]
    ergo = d["ergo"]
    gate = d["gate"]
    bets = d["paper_bets_side_aware"]
    legacy = d["per_agent"].get(LEGACY_LABEL, {})
    pct_to_gate = min(100.0, 100.0 * gate["resolved"] / gate["min_resolved"])

    def money(value):
        return "—" if value is None else f"${value:,.2f}"

    def signed_money(value):
        if value is None:
            return "—"
        if value > 0:
            return f"+${value:,.2f}"
        if value < 0:
            return f"-${abs(value):,.2f}"
        return "$0.00"

    def signed4(value):
        return "—" if value is None else f"{value:+.4f}"

    def vs_market_phrase(diff):
        if diff is None:
            return "not yet scored against the market"
        if diff < 0:
            return f"ahead of the market by {abs(diff):.4f}"
        if diff > 0:
            return f"behind the market by {diff:.4f}"
        return "exactly level with the market"

    desk = d.get("desk_scoreboard") or {}
    desk_rows = ""
    desk_labels = (("passed", "Passed (traded)"),
                   ("skeptic_kills", "Stopped — skeptic kills"),
                   ("risk_vetoes", "Stopped — risk vetoes"),
                   ("stopped_total", "All stopped"),
                   ("all_forecasts", "All desk forecasts"))
    for key, label in desk_labels:
        rep = desk.get(key) or {}
        if not rep:
            continue
        unresolved = rep.get("unresolved")
        desk_rows += (
            f"<tr><td>{label}</td><td>{rep.get('forecasts', '—')}</td>"
            f"<td>{rep.get('resolved', '—')}</td>"
            f"<td>{unresolved if unresolved is not None else '—'}</td>"
            f"<td>{fmt(rep.get('brier'))}</td>"
            f"<td>{fmt(rep.get('market_brier'))}</td>"
            f"<td>{signed4(rep.get('brier_minus_market'))}</td></tr>\n")
    passed = desk.get("passed") or {}
    desk_sentence = (
        f"On the {passed.get('resolved', 0)} resolved markets the desk let "
        f"through, its Brier is {fmt(passed.get('brier'))} against the "
        f"market's own {fmt(passed.get('market_brier'))} — "
        f"{vs_market_phrase(passed.get('brier_minus_market'))}. "
        f"Gate value so far: {signed4(desk.get('gate_value'))} "
        f"(positive means the kills and vetoes improved the book's score).")

    book_rows = ""
    for b in d.get("paper_books") or []:
        pct = b.get("value_vs_start_pct")
        pct_text = "—" if pct is None else f" ({pct:+.2f}%)"
        book_rows += (
            f"<tr><td>{b['label']}</td>"
            f"<td>{money(b.get('starting_bankroll'))}</td>"
            f"<td>{money(b.get('cash'))}</td>"
            f"<td>{b.get('open_positions', '—')}</td>"
            f"<td>{money(b.get('capital_at_risk'))}</td>"
            f"<td>{signed_money(b.get('realised_pnl'))}</td>"
            f"<td>{signed_money(b.get('value_vs_start'))}{pct_text}</td>"
            f"</tr>\n")

    def status(ok):
        return ('<span style="color:#00f0ff;">MET</span>' if ok
                else '<span style="color:#ff5d73;">NOT MET</span>')

    next_ms = next((m for m in ERGO_MILESTONES if ergo["n"] < m), None)
    ergo_ms_text = (f"Next scoring milestone: {next_ms} resolutions "
                    f"({ergo['n']} so far). Milestones publish at 25 / 50 / 75 / 100."
                    if next_ms else "All scoring milestones reached.")

    agent_rows = ""
    for name, rep in d["per_agent"].items():
        agent_rows += (
            f"<tr><td>{name}</td><td>{rep['n']}</td><td>{fmt(rep['brier'])}</td>"
            f"<td>{fmt(rep['log_loss'])}</td><td>{fmt_pct(rep['hit_rate_pct'])}</td>"
            f"<td>{fmt(rep['baseline_brier'])}</td></tr>\n")
    if ergo["n"] == 0:
        agent_rows += (
            f"<tr><td>ergo_forecaster</td><td>0</td><td>—</td>"
            f"<td>—</td><td>—</td><td>—</td></tr>\n")

    bin_rows = ""
    for b in d["reliability_bins"]:
        if b["n"]:
            bin_rows += (f"<tr><td>{b['bin']}</td><td>{b['n']}</td>"
                         f"<td>{fmt(b['mean_predicted'], 3)}</td>"
                         f"<td>{fmt(b['observed_freq'], 3)}</td></tr>\n")

    forecast_rows = ""
    for r in d["resolved_forecasts"]:
        forecast_rows += (
            f"<tr><td style='word-break:break-all;'>{r['ticker']}</td>"
            f"<td>{fmt(r['probability'], 3)}</td><td>{fmt(r['market_mid'], 3)}</td>"
            f"<td>{'YES' if r['outcome'] == 1 else 'NO'}</td></tr>\n")

    gate_word = "OPEN" if gate["open"] else "CLOSED"
    legacy_line = (
        f"Legacy paper bets on the right side (side-aware): {bets['correct']} of "
        f"{bets['n']} ({fmt_pct(bets['pct'])}). The old system sometimes traded "
        "against its own forecasts — one of the flaws the current engine was "
        "rebuilt to remove.") if bets["n"] else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Titan Signal | Public Scoreboard — Calibration Record</title>
  <meta name="description" content="Titan Signal's public calibration scoreboard: every resolved forecast, Brier score, and hit rate, published whether it flatters us or not.">
  <link rel="stylesheet" href="index.css">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <style>
    .stat-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:2rem; margin:3rem 0; }}
    .stat {{ background:var(--glass-bg); border:1px solid var(--glass-border); border-radius:16px; padding:2rem; }}
    .stat .num {{ font-size:2.6rem; font-weight:800; color:#fff; letter-spacing:-0.02em; }}
    table {{ width:100%; border-collapse:collapse; margin:1.5rem 0 3rem 0; font-size:0.95rem; }}
    th, td {{ text-align:left; padding:0.7rem 0.9rem; border-bottom:1px solid var(--glass-border); color:var(--text-main); }}
    th {{ font-family:var(--font-mono); font-size:0.75rem; text-transform:uppercase; letter-spacing:0.05em; color:var(--accent-cyan); }}
    .bar {{ height:10px; background:rgba(255,255,255,0.08); border-radius:6px; overflow:hidden; margin:0.8rem 0 0.4rem 0; }}
    .bar > div {{ height:100%; background:var(--accent-cyan); }}
    .honest {{ border:1px solid rgba(255,93,115,0.45); background:rgba(255,93,115,0.06); border-radius:16px; padding:2rem; margin:3rem 0; }}
    .honest p {{ color:var(--text-main); max-width:760px; }}
    nav.top a {{ color:var(--text-muted); text-decoration:none; font-family:var(--font-mono); font-size:0.85rem; text-transform:uppercase; letter-spacing:0.05em; margin-left:1.5rem; }}
    nav.top a:hover {{ color:var(--accent-cyan); }}
  </style>
</head>
<body>

  <header class="container">
    <div class="logo">Titan<span>Signal</span></div>
    <nav class="top">
      <a href="index.html">Home</a>
      <a href="forecasting.html">Forecasting</a>
      <a href="scoreboard.html">Scoreboard</a>
      <a href="mailto:gary@titansignal.io" class="btn" style="margin-top: 0; padding: 0.5rem 1rem;">Contact</a>
    </nav>
  </header>

  <main class="container">
    <section class="hero" style="padding: 6rem 0 2rem 0;">
      <div class="mono">Public Scoreboard / Calibration Record</div>
      <h1 style="font-size: 3rem;">The Numbers, Whether They Flatter Us or Not.</h1>
      <p>Every forecast our engine resolves is scored and published here — Brier score, hit rate, and the market-consensus baseline we have to beat. This page is generated directly from the engine's data files by <span class="mono" style="text-transform:none;">scripts/regenerate_scoreboard.py</span>. Nothing is hand-picked and nothing is backtested into existence.</p>
    </section>

    <div class="stat-grid">
      <div class="stat"><div class="mono">Resolved Forecasts</div><div class="num">{o['n']}</div><p style="font-size:0.95rem;">{d['sources']['legacy_unresolved_skipped']} legacy forecasts still unresolved and excluded.</p></div>
      <div class="stat"><div class="mono">Brier Score (lower is better)</div><div class="num">{fmt(o['brier'])}</div><p style="font-size:0.95rem;">Predicting 50% on everything scores 0.250.</p></div>
      <div class="stat"><div class="mono">Hit Rate (right side of 0.5)</div><div class="num">{fmt_pct(o['hit_rate_pct'])}</div><p style="font-size:0.95rem;">{o['hits']} of {o['n']} forecasts on the correct side of 50%.</p></div>
      <div class="stat"><div class="mono">Market-Consensus Baseline Brier</div><div class="num">{fmt(o['baseline_brier'])}</div><p style="font-size:0.95rem;">The score for simply copying the market price (n={o['baseline_n']}). This is the bar.</p></div>
    </div>

    <div class="honest">
      <div class="mono" style="color:#ff5d73; margin-bottom: 1rem;">Read This First</div>
      <p><strong>Right now, our published record is worse than the market baseline.</strong> Brier {fmt(o['brier'])} vs the baseline's {fmt(o['baseline_brier'])}, on a thin sample of {o['n']} resolved forecasts. That is exactly why the probability feed is not for sale yet — see the gate below. {legacy_line}</p>
    </div>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">The Gate</div>
      <h2 style="font-size: 2rem;">Early Access Opens When the Numbers Earn It.</h2>
      <p style="max-width: 760px;">Two conditions, both public, both checked against this page's own data. Gate status: <strong style="color:#fff;">{gate_word}</strong>.</p>
      <table>
        <tr><th>Condition</th><th>Where we stand</th><th>Status</th></tr>
        <tr><td>At least {gate['min_resolved']} resolved forecasts published</td><td>{gate['resolved']} / {gate['min_resolved']}</td><td>{status(gate['count_ok'])}</td></tr>
        <tr><td>A forecasting agent's Brier score beats the market-consensus baseline</td><td>Best agent Brier vs its baseline is shown in the per-agent table below</td><td>{status(gate['skill_ok'])}</td></tr>
      </table>
      <div class="bar"><div style="width: {pct_to_gate:.1f}%;"></div></div>
      <p style="font-size:0.95rem;">Progress to {gate['min_resolved']} resolved forecasts: {gate['resolved']} / {gate['min_resolved']}.</p>
    </section>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">Per-Agent Record</div>
      <h2 style="font-size: 2rem;">Every Forecaster, Scored Separately.</h2>
      <table>
        <tr><th>Agent</th><th>Resolved</th><th>Brier</th><th>Log-loss</th><th>Hit rate</th><th>Its baseline Brier</th></tr>
        {agent_rows}
      </table>
      <p style="max-width: 760px;"><strong style="color:#fff;">Ergo forecaster:</strong> the desk's LLM forecaster seat (agent ergo_forecaster) began its own record on Dec 1, 2026 — Amazon Ergo at first, Qwen4 via Inworld since Dec 5, 2026. Resolved so far: {ergo['n']}. {ergo_ms_text} Until it has resolutions, it claims no score at all — that is the honest state, shown as 0 / pending rather than dressed up.</p>
    </section>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">The Desk, Split by Verdict</div>
      <h2 style="font-size: 2rem;">What the Desk Let Through — and What It Stopped.</h2>
      <p style="max-width: 760px;">The live desk scores every forecast it makes, including the ones its skeptic killed and its risk seat vetoed — a stopped forecast's Brier is what it would have scored had it traded. {desk_sentence}</p>
      <table>
        <tr><th>Verdict</th><th>Forecasts</th><th>Resolved</th><th>Unresolved</th><th>Brier</th><th>Market Brier</th><th>Brier − market</th></tr>
        {desk_rows}
      </table>
      <p style="max-width: 760px; font-size: 0.95rem;">Desk scoreboard as of {desk.get('generated_at', '—')} (UTC): {desk.get('outcomes_known', '—')} market outcomes known, {desk.get('journal_entries', '—')} journal entries, {desk.get('no_forecast_stops', '—')} additional no-forecast stops. The desk's record is hash-chained in its back-office ledger, and the chain head is anchored daily in <span class="mono" style="text-transform:none;">anchors.txt</span> in this site's repository — the git commit timestamp is third-party proof the record existed in this form on that date.</p>
    </section>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">Paper Books</div>
      <h2 style="font-size: 2rem;">The Paper Books, Book by Book.</h2>
      <table>
        <tr><th>Book</th><th>Started with</th><th>Cash</th><th>Open positions</th><th>Capital at risk</th><th>Realised P&amp;L</th><th>Value vs start</th></tr>
        {book_rows}
      </table>
      <p style="max-width: 760px; font-size: 0.95rem;">Paper only — no live money. Open positions are carried at their entry prices (the books' state files record no live marks), so value-vs-start moves only when P&amp;L is realised; nothing unrealised is claimed. Capital at risk is the most the open positions can still lose from entry.</p>
    </section>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">Reliability</div>
      <h2 style="font-size: 2rem;">When We Say X%, Does It Happen X% of the Time?</h2>
      <table>
        <tr><th>Predicted probability bin</th><th>n</th><th>Mean predicted</th><th>Observed YES frequency</th></tr>
        {bin_rows}
      </table>
    </section>

    <section style="margin: 4rem 0;">
      <div class="mono" style="margin-bottom: 1rem;">The Record Itself</div>
      <h2 style="font-size: 2rem;">Every Resolved Forecast.</h2>
      <table>
        <tr><th>Market</th><th>Our P(YES)</th><th>Market mid</th><th>Resolved</th></tr>
        {forecast_rows}
      </table>
      <p style="max-width: 760px; font-size: 0.95rem;">Methodology: Brier score is the mean squared error of the probability forecast against the 0/1 outcome (lower is better). Hit rate counts forecasts on the correct side of 0.5. The baseline scores the market mid at forecast time as if it were the forecast. All data comes from the paper-trading engine — no live money has ever traded on these numbers. Forecasts are research, not financial advice.</p>
      <p style="font-size: 0.85rem;">Scoreboard generated {d['generated_at_utc']} from the engine's data files. Machine-readable version: <a href="scoreboard-data.json" style="color: var(--accent-cyan);">scoreboard-data.json</a>.</p>
    </section>

    <section style="margin: 6rem 0; text-align: center; border-top: 1px solid var(--glass-border); padding-top: 6rem;">
      <div class="mono" style="margin-bottom: 1rem;">Early Access</div>
      <h2 style="font-size: 2rem;">Watch the Record. Join the Waitlist.</h2>
      <p style="margin: 0 auto;">The calibrated-probability feed opens when the gate above clears — not before.</p>
      <a href="forecasting.html" class="btn" style="margin-top: 3rem;">Join the Waitlist</a>
    </section>
  </main>

  <footer>
    <div class="container">
      <div class="mono" style="color: var(--text-muted); font-size: 0.75rem;">© 2026 Titan Signal Inc. | Public Scoreboard</div>
    </div>
  </footer>

</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
