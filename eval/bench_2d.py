"""Focused 2-D benchmark: compare EXTRACTOR models on the structural / 2-D fields
(long-division grid, layout, rename) over the subset of problems that actually
contain long division. Scored vs ground truth, on the COMMON subset so a model
that only extracted some papers is still compared fairly.

Run from eval/:   python bench_2d.py
"""
import eval_calc as ec
from pathlib import Path
from collections import Counter

ROOT = Path("../output").resolve()
GT = "ground_truth"


def _f1(tp, g, p):
    pr = tp / p if p else 1.0
    rc = tp / g if g else 1.0
    return 2 * pr * rc / (pr + rc) if (pr + rc) else 0.0


def _mi(a, b):
    return sum((Counter(a) & Counter(b)).values())


def _calc(pv, pa, pid):
    return ec.flatten_calc_steps(
        ec.load_problem(ROOT / pv / pa / "problems" / f"problem_{pid:03d}" / "result.json") or {})


def main():
    papers = sorted(n.name for n in (ROOT / GT).iterdir()
                    if n.is_dir() and (n / "problems").is_dir())

    # problems that contain long division in the GT (the 2-D subset)
    subset = [(pa, pid) for pa in papers for pid in ec.gt_problem_ids(ROOT / GT / pa)
              if any(s.get("long_div") for s in _calc(GT, pa, pid))]

    # EXTRACTOR models only (skip consolidated / experiment dirs)
    provs = sorted(
        d.name for d in ROOT.iterdir()
        if d.is_dir() and d.name not in {GT, "silver_gt"}
        and not d.name.startswith("consolidated")
        and not ec._is_experiment_dir(d.name))

    print(f"2-D benchmark on {len(subset)} long-division problems\n")
    hdr = f"{'model':22}{'LongDiv':>9}{'Layout':>8}{'Rename':>8}{'Calc':>7}{'papers':>8}"
    print(hdr); print("-" * len(hdr))

    for pv in provs:
        lg = lp = ltp = rg = rp = rtp = 0
        n = cf = lay_ok = lay_tot = 0
        seen = set()
        for pa, pid in subset:
            # only score problems this model actually extracted (fair common subset)
            if not (ROOT / pv / pa / "problems" / f"problem_{pid:03d}" / "result.json").exists():
                continue
            seen.add(pa)
            g = _calc(GT, pa, pid); p = _calc(pv, pa, pid)
            gc = [x for s in g for x in ec._ld_cells(s.get("long_div") or [])]
            pc = [x for s in p for x in ec._ld_cells(s.get("long_div") or [])]
            lg += len(gc); lp += len(pc); ltp += _mi(gc, pc)
            gm = [m for s in g for m in ec._rename_marks(s.get("rename"))]
            pm = [m for s in p for m in ec._rename_marks(s.get("rename"))]
            rg += len(gm); rp += len(pm); rtp += _mi(gm, pm)
            # layout is POOLED per problem (does the problem have any vertical / any
            # horizontal working?) — per-step layout cross-matches the vertical/
            # horizontal twins of one equation and scores spurious swaps.
            gV = any(s.get("has_vertical") for s in g); gH = any(s.get("has_horizontal") for s in g)
            pV = any(s.get("has_vertical") for s in p); pH = any(s.get("has_horizontal") for s in p)
            lay_ok += (gV == pV) + (gH == pH); lay_tot += 2
            for i, j, _ in ec.greedy_match(g, p):
                a, b = g[i], p[j]; n += 1
                cf += (a.get("operator") == b.get("operator")
                       and a.get("operand_1") == b.get("operand_1")
                       and a.get("operand_2") == b.get("operand_2")
                       and a.get("result") == b.get("result"))
        if n == 0:
            continue
        print(f"{pv:22}{_f1(ltp, lg, lp):>9.3f}{lay_ok/lay_tot:>8.3f}"
              f"{_f1(rtp, rg, rp):>8.3f}{cf/n:>7.3f}{len(seen):>8}")


if __name__ == "__main__":
    main()
