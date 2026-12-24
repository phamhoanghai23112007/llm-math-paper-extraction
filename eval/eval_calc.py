"""
eval_calc.py — Evaluation for the CALCULATION part
===================================================
TIER 0: Detection (step detection) — does the model produce the right NUMBER
        of calculation steps?  Precision / Recall / F1 over step counts.

TIER 1: Core arithmetic — on the matched step pairs, are operator, operands and
        result read correctly?  Two views:
          - exact (headline): each field right/wrong; "fully correct step" = all
            three right.
          - soft (diagnostic): numeric fields scored by 1 - CER so a single
            wrong digit (1082 -> 1820) loses less than a totally wrong number.
        Operands are compared order-insensitively for + and *, order-sensitively
        for - and /.  A mismatch log lists exactly what each model got wrong.

NOTE: we score the model against GT *as written*, i.e. faithfulness of reading,
not mathematical correctness (a student may legitimately write a wrong result).

Run:
  python3 eval_calc.py                         # all papers, all tiers
  python3 eval_calc.py --paper ES2_sample01    # one paper
  python3 eval_calc.py --tier 1                # only Tier 1
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path


# ─────────────────────────────────────────────────────────────────────────────
# Load & flatten calculation steps
# ─────────────────────────────────────────────────────────────────────────────

def load_problem(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def flatten_calc_steps(problem: dict) -> list[dict]:
    """Return a flat list of the calculation steps in a problem.

    Each element: {region_id, operator, operand_1, operand_2, result}
    (lightly normalized; working detail is ignored at these tiers).
    """
    steps: list[dict] = []
    for region in problem.get("calculations", []) or []:
        rid = region.get("region_id", "")
        for c in region.get("calculations", []) or []:
            steps.append({
                "region_id": rid,
                "operator": _norm_op(c.get("operator")),
                "operand_1": c.get("operand_1"),
                "operand_2": c.get("operand_2"),
                "result": c.get("result"),
                "confidence": c.get("confidence"),
                "rename": c.get("rename"),
                "long_div": c.get("long_div"),
                # layout / working presence (Tier 2)
                "has_vertical": bool(c.get("has_vertical", False)),
                "has_horizontal": bool(c.get("has_horizontal", False)),
                "has_long_div": bool(c.get("long_div")),
                "has_partial": bool(c.get("partial_products")),
            })
    return steps


def _norm_op(op) -> str | None:
    if op is None:
        return None
    return str(op).strip()


# ─────────────────────────────────────────────────────────────────────────────
# Similarity between two steps (used for matching)
# ─────────────────────────────────────────────────────────────────────────────

def _operands_overlap(g: dict, p: dict) -> float:
    """Fraction of matching operands (0 / 0.5 / 1). Commutative for + and *."""
    go = [g.get("operand_1"), g.get("operand_2")]
    po = [p.get("operand_1"), p.get("operand_2")]
    if g.get("operator") in ("+", "*"):
        matched = 0
        pool = list(po)
        for v in go:
            if v in pool:
                pool.remove(v)
                matched += 1
        return matched / 2
    else:
        m = sum(1 for a, b in zip(go, po) if a == b)
        return m / 2


def similarity(g: dict, p: dict) -> float:
    """Similarity score 0..3: operator (1) + operands (1) + result (1).
    Used to pick the best pairing at the detection tier (and reused in Tier 1)."""
    s = 0.0
    if g["operator"] is not None and g["operator"] == p["operator"]:
        s += 1
    s += _operands_overlap(g, p)
    if g["result"] is not None and g["result"] == p["result"]:
        s += 1
    return s


def greedy_match(gt: list[dict], pred: list[dict]) -> list[tuple[int, int, float]]:
    """Greedy matching by descending similarity.
    Returns a list of (idx_gt, idx_pred, sim). Number of pairs = min(len(gt),
    len(pred)) as long as pairs have sim>0; leftovers stay unmatched."""
    candidates = []
    for i, g in enumerate(gt):
        for j, p in enumerate(pred):
            candidates.append((similarity(g, p), i, j))
    candidates.sort(reverse=True)

    used_g, used_p = set(), set()
    pairs: list[tuple[int, int, float]] = []
    for sim, i, j in candidates:
        if i in used_g or j in used_p:
            continue
        if sim <= 0:
            continue
        used_g.add(i); used_p.add(j)
        pairs.append((i, j, sim))
    return pairs


# ─────────────────────────────────────────────────────────────────────────────
# Tier 0: detection metrics
# ─────────────────────────────────────────────────────────────────────────────

def detection_for_problem(gt_steps: list[dict], pred_steps: list[dict]) -> dict:
    n_gt, n_pred = len(gt_steps), len(pred_steps)
    matched = len(greedy_match(gt_steps, pred_steps))
    return {"n_gt": n_gt, "n_pred": n_pred, "matched": matched,
            "missed": n_gt - matched, "extra": n_pred - matched}


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if (tp + fp) else 1.0
    r = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = 2 * p * r / (p + r) if (p + r) else 0.0
    return p, r, f1


# ─────────────────────────────────────────────────────────────────────────────
# Tier 1: core arithmetic (exact + soft CER)
# ─────────────────────────────────────────────────────────────────────────────

# Weights for the per-step soft score (core arithmetic only).
W_OPERATOR = 0.2
W_OPERANDS = 0.4
W_RESULT = 0.4


def _levenshtein(a: str, b: str) -> int:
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


def num_sim(a, b) -> float:
    """Similarity 0..1 for two numeric values via 1 - CER on their digit strings.
    None vs None = 1.0; None vs value = 0.0."""
    if a is None and b is None:
        return 1.0
    if a is None or b is None:
        return 0.0
    sa, sb = str(a), str(b)
    denom = max(len(sa), len(sb)) or 1
    return 1.0 - _levenshtein(sa, sb) / denom


def operands_exact(g: dict, p: dict) -> bool:
    go = [g["operand_1"], g["operand_2"]]
    po = [p["operand_1"], p["operand_2"]]
    if g["operator"] in ("+", "*"):
        return sorted(map(str, go)) == sorted(map(str, po))
    return go == po


def operands_soft(g: dict, p: dict) -> float:
    """Average numeric similarity of the two operands, choosing the better
    pairing when the operator is commutative (+ or *)."""
    g1, g2 = g["operand_1"], g["operand_2"]
    p1, p2 = p["operand_1"], p["operand_2"]
    straight = (num_sim(g1, p1) + num_sim(g2, p2)) / 2
    if g["operator"] in ("+", "*"):
        swapped = (num_sim(g1, p2) + num_sim(g2, p1)) / 2
        return max(straight, swapped)
    return straight


def score_pair(g: dict, p: dict) -> dict:
    op_ok = g["operator"] == p["operator"]
    operands_ok = operands_exact(g, p)
    result_ok = g["result"] == p["result"]
    fully = op_ok and operands_ok and result_ok

    soft = (W_OPERATOR * (1.0 if op_ok else 0.0)
            + W_OPERANDS * operands_soft(g, p)
            + W_RESULT * num_sim(g["result"], p["result"]))
    return {"op_ok": op_ok, "operands_ok": operands_ok, "result_ok": result_ok,
            "fully": fully, "soft": soft}


def _fmt_step(s: dict) -> str:
    return f"{s['operand_1']} {s['operator']} {s['operand_2']} = {s['result']}"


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


# Substrings that mark a directory as a scratch / backup / experiment copy
# (e.g. "claude-sonnet-4-6.bak_20260703", "gemini-3.5-flash.nohalluc").
# These must never be treated as real providers in the evaluation.
_EXPERIMENT_MARKERS = ("bak", "fewshot", "nohalluc", "oldprompt",
                       "backup", "archive", "scratch", "_old", ".old",
                       "consolidated_pro", "_sc")


def _is_experiment_dir(name: str) -> bool:
    low = name.lower()
    return any(m in low for m in _EXPERIMENT_MARKERS)


def _providers(output_root: Path, paper: str, gt_name: str) -> list[str]:
    reserved = {gt_name, "silver_gt"}
    return sorted(
        d.name for d in output_root.iterdir()
        # a real provider has ASSEMBLED results (<paper>/problems/), not just a
        # <paper>/ dir — this excludes decision-only dirs like consolidated_sc*
        if d.is_dir() and d.name not in reserved and (d / paper / "problems").is_dir()
        and not _is_experiment_dir(d.name)
    )


def _load_pair(output_root, gt_dir, prov, paper, pid):
    gt = flatten_calc_steps(load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {})
    pf = load_problem(output_root / prov / paper / "problems" / f"problem_{pid:03d}" / "result.json")
    pred = flatten_calc_steps(pf) if pf else []
    return gt, pred


def tier0(output_root: Path, paper: str, gt_name: str) -> None:
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 0 — DETECTION | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        tp = fp = fn = perfect = 0
        for pid in pids:
            gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
            d = detection_for_problem(gt, pred)
            tp += d["matched"]; fp += d["extra"]; fn += d["missed"]
            if d["missed"] == 0 and d["extra"] == 0:
                perfect += 1
        p, r, f1 = prf(tp, fp, fn)
        print(f"  {prov:<22} P={p:.3f} R={r:.3f} F1={f1:.3f} "
              f"| exact step-count: {perfect}/{len(pids)} (TP={tp} extra={fp} missed={fn})")


def tier1(output_root: Path, paper: str, gt_name: str) -> None:
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 1 — CORE ARITHMETIC | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        n = op_ok = operands_ok = result_ok = fully = 0
        soft_sum = 0.0
        by_op: dict[str, list[int]] = {}   # operator -> [fully_correct, total]
        mismatches: list[str] = []

        for pid in pids:
            gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
            for i, j, _ in greedy_match(gt, pred):
                g, p = gt[i], pred[j]
                sc = score_pair(g, p)
                n += 1
                op_ok += sc["op_ok"]; operands_ok += sc["operands_ok"]
                result_ok += sc["result_ok"]; fully += sc["fully"]
                soft_sum += sc["soft"]
                key = g["operator"] or "?"
                bucket = by_op.setdefault(key, [0, 0])
                bucket[0] += int(sc["fully"]); bucket[1] += 1
                if not sc["fully"]:
                    wrong = [k for k, ok in (("operator", sc["op_ok"]),
                                             ("operands", sc["operands_ok"]),
                                             ("result", sc["result_ok"])) if not ok]
                    mismatches.append(
                        f"      problem {pid:>2} [{g['region_id']}]: "
                        f"GT  {_fmt_step(g)}   |   pred  {_fmt_step(p)}   "
                        f"(wrong: {', '.join(wrong)})")

        if n == 0:
            print(f"\n  -- {prov} --  (no matched steps)")
            continue
        print(f"\n  -- {prov} --  matched steps: {n}")
        print(f"    operator acc : {op_ok/n:.3f}   ({op_ok}/{n})")
        print(f"    operands acc : {operands_ok/n:.3f}   ({operands_ok}/{n})")
        print(f"    result acc   : {result_ok/n:.3f}   ({result_ok}/{n})")
        print(f"    FULLY correct: {fully/n:.3f}   ({fully}/{n})   <-- strict headline")
        print(f"    soft score   : {soft_sum/n:.3f}   (avg; 1 - CER weighted)")
        by = "  ".join(f"{op}:{c}/{t}" for op, (c, t) in sorted(by_op.items()))
        print(f"    fully-correct by operator: {by}")
        if mismatches:
            print(f"    mismatch log ({len(mismatches)}):")
            for m in mismatches:
                print(m)


def check_gt(output_root: Path, paper: str, gt_name: str) -> None:
    """Flag GT steps that are internally inconsistent (operand op operand != result).

    A flag means EITHER a GT reading error OR a faithfully transcribed student
    error — it needs a human glance. But combined with two other models agreeing
    on a different (consistent) reading, it is strong evidence the GT is wrong.
    """
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nGT CONSISTENCY CHECK | paper: {paper}\n{'='*72}")
    flagged = 0
    for pid in pids:
        gt = flatten_calc_steps(load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {})
        for s in gt:
            op, a, b, r = s["operator"], s["operand_1"], s["operand_2"], s["result"]
            if op is None or a is None or b is None or r is None:
                continue
            try:
                if op == "+":
                    ok = (a + b == r)
                elif op == "-":
                    ok = (a - b == r)
                elif op == "*":
                    ok = (a * b == r)
                elif op == "/":
                    ok = (b != 0 and r * b == a)  # exact division (ignores remainder)
                else:
                    continue
            except TypeError:
                continue
            if not ok:
                flagged += 1
                print(f"  problem {pid:>2} [{s['region_id']}]: {_fmt_step(s)}   "
                      f"<-- inconsistent (review GT)")
    if flagged == 0:
        print("  No inconsistencies found.")
    else:
        print(f"  {flagged} step(s) flagged for review.")


def tier2(output_root: Path, paper: str, gt_name: str) -> None:
    """Layout & working-presence accuracy on matched step pairs."""
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    print(f"\n{'='*72}\nTIER 2 — LAYOUT / WORKING | paper: {paper} | {len(pids)} problems with GT\n{'='*72}")
    for prov in _providers(output_root, paper, gt_name):
        n = v_ok = h_ok = work_ok = 0
        for pid in pids:
            gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
            for i, j, _ in greedy_match(gt, pred):
                g, p = gt[i], pred[j]
                n += 1
                v_ok += (g["has_vertical"] == p["has_vertical"])
                h_ok += (g["has_horizontal"] == p["has_horizontal"])
                # "working present" = has long_div OR partial_products
                gw = g["has_long_div"] or g["has_partial"]
                pw = p["has_long_div"] or p["has_partial"]
                work_ok += (gw == pw)
        if n == 0:
            print(f"  {prov:<22} (no matched steps)")
            continue
        print(f"  {prov:<22} vertical={v_ok/n:.3f}  horizontal={h_ok/n:.3f}  "
              f"working-present={work_ok/n:.3f}   (over {n} matched steps)")


def _consistent(s: dict) -> bool | None:
    """True/False if the step is internally consistent; None if not checkable."""
    op, a, b, r = s["operator"], s["operand_1"], s["operand_2"], s["result"]
    if op is None or a is None or b is None or r is None:
        return None
    try:
        if op == "+":
            return a + b == r
        if op == "-":
            return a - b == r
        if op == "*":
            return a * b == r
        if op == "/":
            return b != 0 and r * b == a
    except TypeError:
        return None
    return None


def suggest_gt_fixes(output_root: Path, paper: str, gt_name: str) -> list[dict]:
    """For every inconsistent GT step, gather what each provider read and propose
    a fix when other models agree on a consistent, different reading."""
    gt_dir = output_root / gt_name / paper
    pids = gt_problem_ids(gt_dir)
    providers = _providers(output_root, paper, gt_name)
    proposals: list[dict] = []

    for pid in pids:
        gt = flatten_calc_steps(load_problem(gt_dir / "problems" / f"problem_{pid:03d}" / "result.json") or {})
        for s in gt:
            if _consistent(s) is not False:
                continue  # only act on definitely-inconsistent steps
            # Best-matching step from each provider.
            readings = {}
            for prov in providers:
                pf = load_problem(output_root / prov / paper / "problems" / f"problem_{pid:03d}" / "result.json")
                pred = flatten_calc_steps(pf) if pf else []
                best, best_sim = None, -1.0
                for p in pred:
                    sim = similarity(s, p)
                    if sim > best_sim:
                        best, best_sim = p, sim
                readings[prov] = best
            # Candidate readings that are consistent and differ from GT.
            consistent_readings = [
                (prov, p) for prov, p in readings.items()
                if p is not None and _consistent(p) is True
                and (p["operand_1"], p["operand_2"], p["operator"], p["result"])
                    != (s["operand_1"], s["operand_2"], s["operator"], s["result"])
            ]
            proposals.append({
                "pid": pid, "region_id": s["region_id"], "gt": s,
                "readings": readings, "consistent_readings": consistent_readings,
            })
    return proposals


def report_suggestions(output_root: Path, paper: str, gt_name: str) -> None:
    props = suggest_gt_fixes(output_root, paper, gt_name)
    print(f"\n{'='*72}\nGT FIX SUGGESTIONS | paper: {paper}\n{'='*72}")
    if not props:
        print("  No inconsistent GT steps.")
        return
    for pr in props:
        s = pr["gt"]
        print(f"\n  problem {pr['pid']} [{s['region_id']}]  GT: {_fmt_step(s)}   (inconsistent)")
        for prov, p in pr["readings"].items():
            tag = ""
            if p is not None and _consistent(p) is True:
                tag = "  [consistent]"
            print(f"      {prov:<22} {_fmt_step(p) if p else '(none)'}{tag}")
        cr = pr["consistent_readings"]
        if cr:
            # agreement among providers on a consistent reading
            sigs = {}
            for prov, p in cr:
                key = (p["operand_1"], p["operand_2"], p["operator"], p["result"])
                sigs.setdefault(key, []).append(prov)
            best_key = max(sigs, key=lambda k: len(sigs[k]))
            agree = sigs[best_key]
            print(f"      => HIGH-CONFIDENCE FIX (agreed by {', '.join(agree)}): "
                  f"{best_key[0]} {best_key[2]} {best_key[1]} = {best_key[3]}")
        else:
            print(f"      => likely a real STUDENT error (no model gives a consistent "
                  f"different reading) — keep GT, eyeball the image")


def _rename_marks(lst) -> list:
    """Turn a rename list (column-aligned marks) into (col_from_right, value)
    tokens for the non-empty cells. Indexing from the right so lists of
    different lengths still align on the units column."""
    if not isinstance(lst, list):
        return []
    n = len(lst)
    out = []
    for i, cell in enumerate(lst):
        v = str(cell).strip()
        if v:
            out.append((n - 1 - i, v))
    return out


def _mi(a: list, b: list) -> int:
    """Multiset intersection size."""
    from collections import Counter
    return sum((Counter(a) & Counter(b)).values())


def _rename_counts(g_ren, p_ren) -> tuple[int, int, int, int]:
    """Return (gt_n, pred_n, strict_tp, loose_tp) for two rename lists.
    strict = (col,value) match; loose = value match ignoring column."""
    gm, pm = _rename_marks(g_ren), _rename_marks(p_ren)
    strict = _mi(gm, pm)
    loose = _mi([v for _, v in gm], [v for _, v in pm])
    return len(gm), len(pm), strict, loose


def _ld_numbers(ld) -> list:
    """All numbers appearing in a long_div structure (underscores → gaps)."""
    nums = []

    def walk(x):
        if isinstance(x, list):
            for e in x:
                walk(e)
        elif isinstance(x, str):
            for tok in re.findall(r"\d+", x.replace("_", " ")):
                nums.append(int(tok))
    walk(ld)
    return nums


def _ld_cells(ld) -> list:
    """(row, col_from_right, digit) cells; strings get sequential row indices,
    nested lists expand into consecutive rows. Underscores/spaces = empty."""
    cells = []
    row = [0]

    def walk(x):
        if isinstance(x, list):
            for e in x:
                walk(e)
        elif isinstance(x, str):
            n = len(x)
            for i, ch in enumerate(x):
                if ch not in ("_", " "):
                    cells.append((row[0], n - 1 - i, ch))
            row[0] += 1
    walk(ld)
    return cells


def _ld_counts(g_ld, p_ld):
    """(num_gt, num_pred, num_tp, cell_gt, cell_pred, cell_tp)."""
    gn, pn = _ld_numbers(g_ld), _ld_numbers(p_ld)
    gc, pc = _ld_cells(g_ld), _ld_cells(p_ld)
    return len(gn), len(pn), _mi(gn, pn), len(gc), len(pc), _mi(gc, pc)


def _layout(s: dict) -> str:
    """Orientation label of a calc step: vertical / horizontal / both / none."""
    v, h = s.get("has_vertical"), s.get("has_horizontal")
    if v and h:
        return "both"
    if v:
        return "vertical"
    if h:
        return "horizontal"
    return "none"


def error_type_calc(g: dict, p: dict, sc: dict) -> str:
    """Classify a calc mismatch into a single error category."""
    if sc["fully"]:
        return "correct"
    if p["operand_1"] is None or p["operand_2"] is None or p["result"] is None:
        return "extraction_failure"       # dropped / None fields
    if not sc["op_ok"]:
        return "operator_confusion"
    if sc["operands_ok"] and not sc["result_ok"]:
        return "result_error"             # operands right, result wrong (e.g. truncation)
    if not sc["operands_ok"] and sc["result_ok"]:
        return "operand_misread"          # a digit off in an operand
    return "operand+result_error"


def export_csv(output_root: Path, papers: list[str], gt_name: str, out_path: Path) -> None:
    """Write one tidy CSV (calc + answer rows) with per-step error info.

    One row per matched GT step/answer per provider; GT items a provider failed
    to match are recorded as error_type='missed'. Imports eval_answer for the
    answer rows so everything lands in a single file.
    """
    import csv
    import eval_answer as ea

    fields = ["paper", "problem_id", "gt_index", "region_id", "provider", "kind",
              "operator", "gt", "pred", "op_ok", "operands_ok", "result_ok",
              "layout_ok", "gt_layout", "pred_layout", "label_ok",
              "rename_gt_n", "rename_pred_n", "rename_strict_tp", "rename_loose_tp",
              "ld_num_gt", "ld_num_pred", "ld_num_tp",
              "ld_cell_gt", "ld_cell_pred", "ld_cell_tp",
              "correct", "soft", "confidence", "error_type"]
    rows: list[dict] = []

    for paper in papers:
        gt_dir = output_root / gt_name / paper
        pids = gt_problem_ids(gt_dir)

        # ── calculation rows ───────────────────────────────────────────────
        for prov in _providers(output_root, paper, gt_name):
            for pid in pids:
                gt, pred = _load_pair(output_root, gt_dir, prov, paper, pid)
                matched = set()
                for i, j, _ in greedy_match(gt, pred):
                    g, p = gt[i], pred[j]
                    sc = score_pair(g, p)
                    layout_ok = (g["has_vertical"] == p["has_vertical"]
                                 and g["has_horizontal"] == p["has_horizontal"])
                    rn_gt, rn_pred, rn_s, rn_l = _rename_counts(g.get("rename"), p.get("rename"))
                    ld = _ld_counts(g.get("long_div"), p.get("long_div"))
                    rows.append(dict(
                        paper=paper, problem_id=pid, gt_index=i, region_id=g["region_id"],
                        provider=prov, kind="calc", operator=g["operator"],
                        gt=_fmt_step(g), pred=_fmt_step(p),
                        op_ok=sc["op_ok"], operands_ok=sc["operands_ok"],
                        result_ok=sc["result_ok"], layout_ok=layout_ok,
                        gt_layout=_layout(g), pred_layout=_layout(p), label_ok="",
                        rename_gt_n=rn_gt, rename_pred_n=rn_pred,
                        rename_strict_tp=rn_s, rename_loose_tp=rn_l,
                        ld_num_gt=ld[0], ld_num_pred=ld[1], ld_num_tp=ld[2],
                        ld_cell_gt=ld[3], ld_cell_pred=ld[4], ld_cell_tp=ld[5],
                        correct=sc["fully"],
                        soft=round(sc["soft"], 4), confidence=p.get("confidence"),
                        error_type=error_type_calc(g, p, sc)))
                    matched.add(i)
                for i, g in enumerate(gt):
                    if i not in matched:
                        rows.append(dict(
                            paper=paper, problem_id=pid, gt_index=i, region_id=g["region_id"],
                            provider=prov, kind="calc", operator=g["operator"],
                            gt=_fmt_step(g), pred="", op_ok=False, operands_ok=False,
                            result_ok=False, layout_ok=False,
                            gt_layout=_layout(g), pred_layout="", label_ok="",
                            rename_gt_n=len(_rename_marks(g.get("rename"))),
                            rename_pred_n=0, rename_strict_tp=0, rename_loose_tp=0,
                            ld_num_gt=len(_ld_numbers(g.get("long_div"))), ld_num_pred=0, ld_num_tp=0,
                            ld_cell_gt=len(_ld_cells(g.get("long_div"))), ld_cell_pred=0, ld_cell_tp=0,
                            correct=False, soft=0.0, confidence="",
                            error_type="missed"))

        # ── answer rows (via eval_answer) ──────────────────────────────────
        for prov in ea._providers(output_root, paper, gt_name):
            for pid in pids:
                gt, pred = ea._load_pair(output_root, gt_dir, prov, paper, pid)
                matched = set()
                for i, j, _ in ea.greedy_match(gt, pred):
                    g, p = gt[i], pred[j]
                    ve = ea.norm_value(g["value"]) == ea.norm_value(p["value"])
                    label_ok = ea.norm_label(g.get("label")) == ea.norm_label(p.get("label"))
                    rows.append(dict(
                        paper=paper, problem_id=pid, gt_index=i, region_id=g["region_id"],
                        provider=prov, kind="answer", operator="",
                        gt=str(g["value"]), pred=str(p["value"]),
                        op_ok="", operands_ok="", result_ok="", layout_ok="",
                        gt_layout="", pred_layout="", label_ok=label_ok,
                        rename_gt_n="", rename_pred_n="", rename_strict_tp="", rename_loose_tp="",
                        ld_num_gt="", ld_num_pred="", ld_num_tp="",
                        ld_cell_gt="", ld_cell_pred="", ld_cell_tp="",
                        correct=ve,
                        soft=round(ea.str_sim(ea.norm_value(g["value"]), ea.norm_value(p["value"])), 4),
                        confidence=p.get("confidence"),
                        error_type=ea.error_type_answer(p, ve)))
                    matched.add(i)
                for i, g in enumerate(gt):
                    if i not in matched:
                        rows.append(dict(
                            paper=paper, problem_id=pid, gt_index=i, region_id=g["region_id"],
                            provider=prov, kind="answer", operator="",
                            gt=str(g["value"]), pred="", op_ok="", operands_ok="",
                            result_ok="", layout_ok="", gt_layout="", pred_layout="",
                            label_ok=False,
                            rename_gt_n="", rename_pred_n="", rename_strict_tp="", rename_loose_tp="",
                            ld_num_gt="", ld_num_pred="", ld_num_tp="",
                            ld_cell_gt="", ld_cell_pred="", ld_cell_tp="",
                            correct=False,
                            soft=0.0, confidence="", error_type="missed"))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} rows -> {out_path}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Eval calculation (Tier 0 detection, Tier 1 core arithmetic).")
    ap.add_argument("--output-root", default="../output")
    ap.add_argument("--paper", default=None, help="A specific paper; empty = all papers with GT.")
    ap.add_argument("--gt-name", default="ground_truth")
    ap.add_argument("--tier", choices=["0", "1", "2", "gt", "suggest", "all"], default="all")
    ap.add_argument("--csv", action="store_true",
                    help="Export a combined calc+answer CSV (with error info) and exit.")
    ap.add_argument("--csv-out", default="eval_results.csv",
                    help="CSV output path (default: eval_results.csv in the current folder).")
    args = ap.parse_args()

    root = Path(args.output_root).expanduser().resolve()
    gt_root = root / args.gt_name
    if not gt_root.is_dir():
        print(f"[!] Not found: {gt_root}")
        return

    papers = [args.paper] if args.paper else sorted(
        d.name for d in gt_root.iterdir() if d.is_dir() and (d / "problems").is_dir()
    )

    if args.csv:
        export_csv(root, papers, args.gt_name, Path(args.csv_out))
        return

    for paper in papers:
        if args.tier == "suggest":
            report_suggestions(root, paper, args.gt_name)
            continue
        if args.tier in ("gt", "all"):
            check_gt(root, paper, args.gt_name)
        if args.tier in ("0", "all"):
            tier0(root, paper, args.gt_name)
        if args.tier in ("1", "all"):
            tier1(root, paper, args.gt_name)
        if args.tier in ("2", "all"):
            tier2(root, paper, args.gt_name)


if __name__ == "__main__":
    main()
