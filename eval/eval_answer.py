"""
eval_answer.py — Evaluation for the ANSWER part
================================================
TIER 0: Detection — does the model produce the right number of FINAL answer
        candidates (not crossed out)?  Precision / Recall / F1.

TIER 1: Content — on the matched candidates, is answer_value read correctly?
          - exact (headline): normalized answer_value equal / not.
          - soft (diagnostic): 1 - CER on the value string (a one-char slip
            loses less than a totally wrong value).
          - answer_text similarity is reported too, but as a secondary signal
            (it is free-form prose like "Farmer Billy will collect 2940 eggs").

A problem may have several answer parts (a, b, ...); candidates are aligned by
best similarity (label + value). We score against GT as written (faithfulness),
not mathematical correctness.

Run:
  python3 eval_answer.py                       # all papers, all tiers
  python3 eval_answer.py --paper ES2_sample01
  python3 eval_answer.py --tier 1
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


# ─────────────────────────────────────────────────────────────────────────────
# Load & flatten answer candidates
# ─────────────────────────────────────────────────────────────────────────────

def load_problem(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def flatten_final_answers(problem: dict) -> list[dict]:
    """Return the FINAL (not crossed-out) answer candidates of a problem.

    Each element: {region_id, label, value, text, is_final, crossed}
    Falls back to the region's primary answer_value/answer_text when the
    answers[] list is empty.
    """
    out: list[dict] = []
    for region in problem.get("answers", []) or []:
        rid = region.get("region_id", "")
        cands = region.get("answers", []) or []
        if cands:
            for c in cands:
                out.append({
                    "region_id": rid,
                    "label": c.get("answer_label"),
                    "value": c.get("answer_value"),
                    "text": c.get("answer_text", ""),
                    "is_final": c.get("is_final_answer", True),
                    "crossed": c.get("is_crossed_out", False),
                    "confidence": c.get("confidence"),
                })
        elif region.get("has_answer", False) or region.get("answer_value") is not None:
            out.append({
                "region_id": rid,
                "label": None,
                "value": region.get("answer_value"),
                "text": region.get("answer_text", ""),
                "is_final": True,
                "crossed": False,
                "confidence": region.get("confidence"),
            })
    # keep only final, non-crossed candidates (the student's actual answers)
    return [a for a in out if a["is_final"] and not a["crossed"]]


def error_type_answer(p: dict, ve: bool) -> str:
    """Classify an answer mismatch."""
    if ve:
        return "correct"
    if p["value"] in (None, ""):
        return "extraction_failure"
    return "value_misread"


def flatten_all_answers(problem: dict) -> list[dict]:
    """Like flatten_final_answers but keeps ALL candidates (incl. crossed-out),
    used by Tier 2 to score the is_final / is_crossed_out / label flags."""
    out: list[dict] = []
    for region in problem.get("answers", []) or []:
        rid = region.get("region_id", "")
        cands = region.get("answers", []) or []
        if cands:
            for c in cands:
                out.append({
                    "region_id": rid, "label": c.get("answer_label"),
                    "value": c.get("answer_value"), "text": c.get("answer_text", ""),
                    "is_final": c.get("is_final_answer", True),
                    "crossed": c.get("is_crossed_out", False),
                })
        elif region.get("has_answer", False) or region.get("answer_value") is not None:
            out.append({
                "region_id": rid, "label": None,
                "value": region.get("answer_value"), "text": region.get("answer_text", ""),
                "is_final": True, "crossed": False,
            })
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Normalization & string similarity
# ─────────────────────────────────────────────────────────────────────────────

def norm_value(v) -> str:
    """Normalize an answer value for comparison: lowercase, drop spaces, commas,
    currency symbols. Keeps digits, letters and units glued (e.g. '2940')."""
    if v is None:
        return ""
    s = str(v).strip().lower()
    s = s.replace(",", "").replace("$", "").replace(" ", "")
    return s


def norm_text(t) -> str:
    if not t:
        return ""
    return re.sub(r"\s+", " ", str(t).strip().lower())


def norm_label(v) -> str:
    """Normalize an answer label so punctuation/format doesn't count as a mismatch:
    '(a)', 'a)', 'a.', 'A' all -> 'a'. Keeps word labels like 'part 2' intact."""
    if not v:
        return ""
    s = str(v).strip().lower()
    s = s.replace("(", "").replace(")", "").replace(".", "").replace(":", "")
    return re.sub(r"\s+", " ", s).strip()


def _lev(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def str_sim(a: str, b: str) -> float:
    """1 - CER between two strings (1.0 if both empty)."""
    if not a and not b:
        return 1.0
    denom = max(len(a), len(b)) or 1
    return 1.0 - _lev(a, b) / denom


# ─────────────────────────────────────────────────────────────────────────────
# Matching candidates
# ─────────────────────────────────────────────────────────────────────────────

def candidate_similarity(g: dict, p: dict) -> float:
    """0..2: label match (1) + value similarity (1). Used to align candidates."""
    s = 0.0
    gl, pl = g.get("label"), p.get("label")
    if gl is not None and pl is not None and norm_text(gl) == norm_text(pl):
        s += 1.0
    s += str_sim(norm_value(g["value"]), norm_value(p["value"]))
    return s


def greedy_match(gt: list[dict], pred: list[dict]) -> list[tuple[int, int, float]]:
    cands = []
    for i, g in enumerate(gt):
        for j, p in enumerate(pred):
            cands.append((candidate_similarity(g, p), i, j))
    cands.sort(reverse=True)
    used_g, used_p, pairs = set(), set(), []
    for sim, i, j in cands:
        if i in used_g or j in used_p or sim <= 0:
            continue
        used_g.add(i); used_p.add(j)
        pairs.append((i, j, sim))
    return pairs


# ─────────────────────────────────────────────────────────────────────────────
# Drivers
# ─────────────────────────────────────────────────────────────────────────────

def gt_problem_ids(gt_paper_dir: Path) -> list[int]:
    base = gt_paper_dir / "problems"
    ids = []
    if base.is_dir():
        for c in base.iterdir():
            if c.is_dir() and c.name.startswith("problem_") and (c / "result.json").exists():
                try:
                    ids.append(int(c.name.split("_")[-1]))
                except ValueError:
                    pass
    return sorted(ids)


_EXPERIMENT_MARKERS = ("bak", "fewshot", "nohalluc", "oldprompt",
                       "backup", "archive", "scratch", "_old", ".old",
                       "consolidated_pro", "_sc")


def _providers(output_root: Path, paper: str, gt_name: str) -> list[str]:
    reserved = {gt_name, "silver_gt"}
    return sorted(
        d.name for d in output_root.iterdir()
        # require ASSEMBLED results (<paper>/problems/), not just <paper>/ —
        # excludes decision-only dirs like consolidated_sc*
        if d.is_dir() and d.name not in reserved and (d / paper / "problems").is_dir()
        and not any(m in d.name.lower() for m in _EXPERIMENT_MARKERS)
    )


def _load_pair(output_root, gt_dir, prov, paper, pid):
    gt = flatten_final_answers(load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {})
    pf = load_problem(output_root / prov / paper / "problems" / f"problem_{pid:03d}" / "result.json")
    pred = flatten_final_answers(pf) if pf else []
    return gt, pred


def prf(tp, fp, fn):
    p = tp / (tp + fp) if (tp + fp) else 1.0
    r = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * p * r / (p + r) if (p + r) else 0.0
    return p, r, f1


def tier0(output_root: Path, paper: str, gt_name: str) -> None:
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 0 — ANSWER DETECTION | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        tp = fp = fn = perfect = 0
        for pid in pids:
            gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
            matched = len(greedy_match(gt, pred))
            tp += matched; fp += len(pred) - matched; fn += len(gt) - matched
            if len(gt) == len(pred):
                perfect += 1
        p, r, f1 = prf(tp, fp, fn)
        print(f"  {prov:<22} P={p:.3f} R={r:.3f} F1={f1:.3f} "
              f"| exact candidate-count: {perfect}/{len(pids)} (TP={tp} extra={fp} missed={fn})")


def tier1(output_root: Path, paper: str, gt_name: str) -> None:
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 1 — ANSWER CONTENT | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        n = value_ok = 0
        value_soft = text_soft = 0.0
        mismatches: list[str] = []
        for pid in pids:
            gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
            for i, j, _ in greedy_match(gt, pred):
                g, p = gt[i], pred[j]
                n += 1
                ve = norm_value(g["value"]) == norm_value(p["value"])
                value_ok += ve
                value_soft += str_sim(norm_value(g["value"]), norm_value(p["value"]))
                text_soft += str_sim(norm_text(g["text"]), norm_text(p["text"]))
                if not ve:
                    mismatches.append(
                        f"      problem {pid:>2} [{g['region_id']}]: "
                        f"GT value={g['value']!r}  |  pred value={p['value']!r}")
        if n == 0:
            print(f"\n  -- {prov} --  (no matched answers)")
            continue
        print(f"\n  -- {prov} --  matched answers: {n}")
        print(f"    answer_value acc : {value_ok/n:.3f}   ({value_ok}/{n})   <-- strict headline")
        print(f"    value soft (CER) : {value_soft/n:.3f}")
        print(f"    answer_text soft : {text_soft/n:.3f}   (secondary; free-form prose)")
        if mismatches:
            print(f"    mismatch log ({len(mismatches)}):")
            for m in mismatches:
                print(m)


def tier2(output_root: Path, paper: str, gt_name: str) -> None:
    """Secondary-flag accuracy on matched answer candidates (all candidates):
    answer_label, is_final_answer, is_crossed_out."""
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 2 — ANSWER FLAGS | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        n = label_ok = final_ok = crossed_ok = 0
        for pid in pids:
            gt = flatten_all_answers(load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {})
            pf = load_problem(output_root / prov / paper / "problems" / f"problem_{pid:03d}" / "result.json")
            pred = flatten_all_answers(pf) if pf else []
            for i, j, _ in greedy_match(gt, pred):
                g, p = gt[i], pred[j]
                n += 1
                label_ok += (norm_label(g["label"]) == norm_label(p["label"]))
                final_ok += (g["is_final"] == p["is_final"])
                crossed_ok += (g["crossed"] == p["crossed"])
        if n == 0:
            print(f"  {prov:<22} (no matched candidates)")
            continue
        print(f"  {prov:<22} label={label_ok/n:.3f}  is_final={final_ok/n:.3f}  "
              f"is_crossed_out={crossed_ok/n:.3f}   (over {n} matched candidates)")


def _calc_results(problem: dict) -> list[int]:
    """All calculation results in a problem (used to sanity-check the answer)."""
    out = []
    for region in problem.get("calculations", []) or []:
        for c in region.get("calculations", []) or []:
            r = c.get("result")
            if isinstance(r, int):
                out.append(r)
    return out


def _as_int(v) -> int | None:
    s = norm_value(v)
    return int(s) if s.lstrip("-").isdigit() else None


def suggest_answer_fixes(output_root: Path, paper: str, gt_name: str) -> None:
    """Flag GT answers whose value does not match any calculation result in the
    same problem, and propose a fix when the other models agree on a value that
    DOES match a calc result."""
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    providers = _providers(output_root, paper, gt_name)
    print(f"\n{'='*72}\nANSWER GT SUGGESTIONS | paper: {paper}\n{'='*72}")
    flagged = 0
    for pid in pids:
        gp = load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {}
        gt_ans = flatten_final_answers(gp)
        results = _calc_results(gp)
        for a in gt_ans:
            av = _as_int(a["value"])
            if av is None or not results:
                continue
            if av in results:
                continue  # answer matches a computed result -> fine
            flagged += 1
            print(f"\n  problem {pid:>2} [{a['region_id']}]  GT answer={a['value']!r}  "
                  f"(calc results: {results})  <-- answer != any calc result")
            for prov in providers:
                pf = load_problem(output_root / prov / paper / "problems" / f"problem_{pid:03d}" / "result.json")
                pa = flatten_final_answers(pf) if pf else []
                vals = [x["value"] for x in pa]
                consistent = [v for v in vals if _as_int(v) in results]
                tag = "  [matches a calc result]" if consistent else ""
                print(f"      {prov:<22} answer={vals}{tag}")
    if flagged == 0:
        print("  No answer/calc mismatches.")
    else:
        print(f"\n  {flagged} answer(s) flagged for review.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Eval answer (Tier 0 detection, Tier 1 content).")
    ap.add_argument("--output-root", default="../output")
    ap.add_argument("--paper", default=None, help="A specific paper; empty = all papers with GT.")
    ap.add_argument("--gt-name", default="ground_truth")
    ap.add_argument("--tier", choices=["0", "1", "2", "suggest", "all"], default="all")
    args = ap.parse_args()

    root = Path(args.output_root).expanduser().resolve()
    gt_root = root / args.gt_name
    if not gt_root.is_dir():
        print(f"[!] Not found: {gt_root}")
        return

    papers = [args.paper] if args.paper else sorted(
        d.name for d in gt_root.iterdir() if d.is_dir() and (d / "problems").is_dir()
    )
    for paper in papers:
        if args.tier == "suggest":
            suggest_answer_fixes(root, paper, args.gt_name)
            continue
        if args.tier in ("0", "all"):
            tier0(root, paper, args.gt_name)
        if args.tier in ("1", "all"):
            tier1(root, paper, args.gt_name)
        if args.tier in ("2", "all"):
            tier2(root, paper, args.gt_name)


if __name__ == "__main__":
    main()
