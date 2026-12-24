"""
debias_gt.py — de-bias the ground truth for FIXED fields (calc + answer)
=======================================================================
GT was seeded from one model, so it inherits that model's bias. This audits GT
against the 3 providers using the model-INDEPENDENT consistency anchor as the
tie-breaker (not raw majority, which is circular when two models share a
mistake). Every GT item is put into one bucket:

  OK                 — GT arithmetically valid (or matches consensus + anchor).
  KEEP_STUDENT_ERROR — GT is internally inconsistent but every model reads it the
                       same as GT  ->  a real student error, faithfully captured.
  FIX_AUTO           — GT inconsistent AND >=2 models agree on a *consistent*
                       different reading  ->  adopt it (low-risk; image spot-check
                       for high-stakes only).
  FIX_REVIEW         — GT inconsistent, only one / conflicting consistent readings
                       ->  a fix is likely but needs the image to confirm.
  REVIEW_IMAGE       — GT inconsistent and no consistent alternative  ->  must read
                       the image; also answers where the 3 models don't agree.

Run:
  python3 debias_gt.py                 # worklist for all papers
  python3 debias_gt.py --paper ES2_sample01
"""
from __future__ import annotations
import argparse
from collections import Counter
from pathlib import Path
import eval_calc as ec
import eval_answer as ea

F = ["operator", "operand_1", "operand_2", "result"]


def consistent(op, a, b, r):
    if None in (op, a, b, r):
        return None
    try:
        return {"+": a + b == r, "-": a - b == r, "*": a * b == r,
                "/": (b != 0 and r * b == a)}.get(op)
    except TypeError:
        return None


def _tup(s):
    return (s["operator"], s["operand_1"], s["operand_2"], s["result"])


def _fmt(t):
    return f"{t[1]} {t[0]} {t[2]} = {t[3]}"


def matched(gt, pred):
    return {i: pred[j] for i, j, _ in ec.greedy_match(gt, pred)}


def bucket_calc(g, readings):
    gt = _tup(g)
    if gt[0] is None and gt[1] is None and gt[2] is None:
        return None, None                      # empty GT step -> skip
    gcons = consistent(*gt)
    reads = [(_tup(r)) for r in readings.values() if r]
    if gcons is True:
        return "OK", None
    # GT is inconsistent (or unknown): look for consistent alternatives
    if reads and all(t == gt for t in reads):
        return "KEEP_STUDENT_ERROR", None      # everyone reads the same wrong thing
    alts = [t for t in reads if consistent(*t) is True and t != gt]
    if alts:
        best, cnt = Counter(alts).most_common(1)[0]
        return ("FIX_AUTO" if cnt >= 2 else "FIX_REVIEW"), _fmt(best)
    return "REVIEW_IMAGE", None


def bucket_answer(gtv, reads, calc_results):
    vals = [v for v in reads.values() if v not in (None, "")]
    norm = [ea.norm_value(v) for v in vals]
    g = ea.norm_value(gtv)
    maj = None
    if norm:
        v, c = Counter(norm).most_common(1)[0]
        maj = v if c >= 2 else None
    anchor = (g.isdigit() and int(g) in calc_results) if calc_results else None
    if maj is None:
        return "REVIEW_IMAGE", None
    if maj == g:
        return ("OK" if anchor is not False else "KEEP_STUDENT_ERROR"), None
    # majority disagrees with GT
    maj_anchor = (maj.isdigit() and int(maj) in calc_results) if calc_results else None
    return ("FIX_AUTO" if maj_anchor is True else "FIX_REVIEW"), maj


def audit(root, paper, gt):
    provs = ec._providers(root, paper, gt)
    d = root / gt / paper
    rows = []
    for pid in ec.gt_problem_ids(d):
        # calc
        gsteps = ec.flatten_calc_steps(ec.load_problem(d / "problems" / f"problem_{pid:03d}" / "result.json") or {})
        mp = {}
        for pr in provs:
            pf = ec.load_problem(root / pr / paper / "problems" / f"problem_{pid:03d}" / "result.json")
            mp[pr] = matched(gsteps, ec.flatten_calc_steps(pf) if pf else [])
        for i, g in enumerate(gsteps):
            rd = {pr: mp[pr].get(i) for pr in provs}
            b, sug = bucket_calc(g, rd)
            if b is None:
                continue
            rows.append(("calc", paper, pid, g["region_id"], ec._fmt_step(g), sug, b,
                         {k: (ec._fmt_step(v) if v else None) for k, v in rd.items()}))
        # answer
        gp = ea.load_problem(d / "problems" / f"problem_{pid:03d}" / "result.json") or {}
        gans = ea.flatten_final_answers(gp)
        cres = {c.get("result") for r in gp.get("calculations", []) for c in r.get("calculations", []) if isinstance(c.get("result"), int)}
        mpa = {}
        for pr in provs:
            pf = ea.load_problem(root / pr / paper / "problems" / f"problem_{pid:03d}" / "result.json")
            pred = ea.flatten_final_answers(pf) if pf else []
            mpa[pr] = {i: pred[j] for i, j, _ in ea.greedy_match(gans, pred)}
        for i, g in enumerate(gans):
            rd = {pr: (mpa[pr].get(i) or {}).get("value") for pr in provs}
            b, sug = bucket_answer(g["value"], rd, cres)
            rows.append(("answer", paper, pid, g["region_id"], str(g["value"]), sug, b, rd))
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-root", default="../output")
    ap.add_argument("--paper", default=None)
    ap.add_argument("--gt-name", default="ground_truth")
    args = ap.parse_args()
    root = Path(args.output_root).expanduser().resolve()
    papers = [args.paper] if args.paper else sorted(
        n.name for n in (root / args.gt_name).iterdir() if n.is_dir() and (n / "problems").is_dir())
    rows = [r for p in papers for r in audit(root, p, args.gt_name)]

    cnt = Counter((r[0], r[6]) for r in rows)
    print("=== FLAG SUMMARY (kind, bucket, count) ===")
    for (k, b), n in sorted(cnt.items()):
        print(f"  {k:7} {b:20} {n}")
    for bucket in ("FIX_AUTO", "FIX_REVIEW", "REVIEW_IMAGE", "KEEP_STUDENT_ERROR"):
        items = [r for r in rows if r[6] == bucket]
        if not items:
            continue
        print(f"\n===== {bucket}  ({len(items)}) =====")
        for kind, paper, pid, region, gtxt, sug, b, rd in items:
            print(f"\n[{kind}] {paper} P{pid} [{region}]   GT: {gtxt}"
                  + (f"   -> suggest: {sug}" if sug else ""))
            for k, v in rd.items():
                print(f"     {k:20}: {v}")


if __name__ == "__main__":
    main()
