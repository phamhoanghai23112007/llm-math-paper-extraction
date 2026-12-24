"""Calibration of the judge's confidence: for every field the JUDGE actually
decided (has an observation; not a tie-break / arith-guard / majority), bucket by
its confidence and measure the real accuracy vs GT.

Well-calibrated => higher-confidence buckets have higher accuracy. If so, a
confidence threshold is a valid signal for T4 escalation / human review.

Run from eval/:   python calibration.py [--dir consolidated]
"""
import argparse
import json
from pathlib import Path
from collections import defaultdict

import eval_calc as ec
import eval_answer as ea
import assemble as asm     # reuse the casters

ROOT = Path("../output").resolve()
GT = "ground_truth"
BUCKETS = [(0.0, 0.4), (0.4, 0.7), (0.7, 0.9), (0.9, 1.001)]

# a field counts as "judged" only when the judge itself decided it
_NON_JUDGE = ("arith-guard", "majority", "unanimous")


def _judged(fd: dict) -> bool:
    if "observation" not in fd:
        return False
    src = str(fd.get("source", ""))
    return src not in _NON_JUDGE and not src.startswith("provisional")


def _bucket(c):
    for lo, hi in BUCKETS:
        if lo <= c < hi:
            return (lo, hi)
    return None


def _marks(r): return set(ec._rename_marks(r))
def _cells(x): return set(ec._ld_cells(x or []))


def _calc_correct(field, dec_final, gt_step) -> bool | None:
    if field in ("operand_1", "operand_2", "result"):
        return asm._to_int(dec_final) == gt_step.get(field)
    if field == "operator":
        return asm._norm_operator(dec_final) == gt_step.get("operator")
    if field == "rename":
        return _marks(asm._to_list(dec_final)) == _marks(gt_step.get("rename"))
    if field == "long_div":
        return _cells(asm._to_list(dec_final)) == _cells(gt_step.get("long_div"))
    if field in ("has_vertical", "has_horizontal"):
        return asm._to_bool(dec_final) == bool(gt_step.get(field))
    return None


def _ans_correct(field, dec_final, gt_ans) -> bool | None:
    if field == "value":
        return ea.norm_value(asm._norm_null(dec_final)) == ea.norm_value(gt_ans.get("value"))
    if field == "label":
        return ea.norm_label(asm._norm_null(dec_final)) == ea.norm_label(gt_ans.get("label"))
    if field in ("is_final", "crossed"):
        key = "is_final" if field == "is_final" else "crossed"
        return asm._to_bool(dec_final) == bool(gt_ans.get(key))
    return None


def _dec_calc_step(slot):
    d = slot["decisions"]
    f = lambda k: d.get(k, {}).get("final")
    return {"region_id": "", "operator": f("operator"),
            "operand_1": asm._to_int(f("operand_1")), "operand_2": asm._to_int(f("operand_2")),
            "result": asm._to_int(f("result")), "_slot": slot}


def _dec_ans(slot):
    d = slot["decisions"]
    f = lambda k: d.get(k, {}).get("final")
    return {"region_id": "", "value": asm._norm_null(f("value")), "label": asm._norm_null(f("label")),
            "is_final": True, "crossed": False, "_slot": slot}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="consolidated")
    args = ap.parse_args()
    cons = ROOT / args.dir
    papers = sorted(p.name for p in cons.iterdir() if p.is_dir() and not p.name.startswith("_"))

    stats = defaultdict(lambda: [0, 0])           # bucket -> [correct, total]
    per_field = defaultdict(lambda: [0, 0])       # field -> [correct, total]

    for paper in papers:
        gd = ROOT / GT / paper
        for dfile in sorted((cons / paper).glob("problem_*.decision.json")):
            pid = int(dfile.stem.split("_")[1].split(".")[0])
            dec = json.loads(dfile.read_text(encoding="utf-8"))
            gcalc = ec.flatten_calc_steps(ec.load_problem(gd/"problems"/f"problem_{pid:03d}"/"result.json") or {})
            gans = ea.flatten_final_answers(ea.load_problem(gd/"problems"/f"problem_{pid:03d}"/"result.json") or {})

            # calc
            dsteps = [_dec_calc_step(sl) for sl in dec.get("calc", [])]
            for gi, dj, _ in ec.greedy_match(gcalc, dsteps):
                slot = dsteps[dj]["_slot"]
                for field, fd in slot["decisions"].items():
                    if field == "_request" or not _judged(fd):
                        continue
                    ok = _calc_correct(field, fd.get("final"), gcalc[gi])
                    if ok is None:
                        continue
                    b = _bucket(fd.get("confidence") or 0.0)
                    if b:
                        stats[b][0] += ok; stats[b][1] += 1
                        per_field[field][0] += ok; per_field[field][1] += 1
            # answer
            dans = [_dec_ans(sl) for sl in dec.get("answer", [])]
            for gi, dj, _ in ea.greedy_match(gans, dans):
                slot = dans[dj]["_slot"]
                for field, fd in slot["decisions"].items():
                    if field == "_request" or not _judged(fd):
                        continue
                    ok = _ans_correct(field, fd.get("final"), gans[gi])
                    if ok is None:
                        continue
                    b = _bucket(fd.get("confidence") or 0.0)
                    if b:
                        stats[b][0] += ok; stats[b][1] += 1
                        per_field[field][0] += ok; per_field[field][1] += 1

    print(f"Judge-confidence CALIBRATION ({args.dir})\n")
    print(f"{'conf bucket':14}{'n':>6}{'accuracy':>10}")
    for lo, hi in BUCKETS:
        c, t = stats[(lo, hi)]
        acc = f"{c/t:.2f}" if t else "-"
        print(f"[{lo:.1f}, {hi:.1f})   {t:>6}{acc:>10}")
    tot_c = sum(v[0] for v in stats.values()); tot_t = sum(v[1] for v in stats.values())
    print(f"\nTotal judged fields: {tot_t} | overall judge accuracy: {tot_c/tot_t:.2f}" if tot_t else "no judged fields")
    print("\nPer-field (judged only):")
    for f, (c, t) in sorted(per_field.items(), key=lambda x: -x[1][1]):
        print(f"  {f:14} n={t:<4} acc={c/t:.2f}")


if __name__ == "__main__":
    main()
