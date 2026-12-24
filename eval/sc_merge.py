"""Self-consistency merge for the judge.

Runs of `judge.py` are non-deterministic (one LLM call per disputed field). This
script takes K independent judge-decision directories and, for every field,
keeps the MAJORITY value across the K runs (self-consistency). This reduces the
run-to-run variance of a single judge sample and is fully GT-independent — it
never looks at the ground truth, so it does not overfit the test set.

Usage (from eval/):
    python sc_merge.py --runs ../output/consolidated_sc1 ../output/consolidated_sc2 \
                              ../output/consolidated_sc3 --out ../output/consolidated
"""
from __future__ import annotations
import argparse
import json
from collections import Counter
from pathlib import Path


def _key(v):
    return json.dumps(v, ensure_ascii=False, sort_keys=True)


def _vote_field(field_dicts: list[dict]) -> dict:
    """Majority vote on `final` across runs; return a coherent field dict
    (source/observation taken from a run that produced the winning value).
    Tie-break: the value with the highest summed confidence, then run order."""
    finals = [d.get("final") for d in field_dicts]
    counts = Counter(_key(f) for f in finals)
    top = counts.most_common()
    top_n = top[0][1]
    winners = [k for k, n in top if n == top_n]
    if len(winners) > 1:                       # tie -> highest total confidence
        def conf(kk):
            return sum(d.get("confidence", 0) or 0
                       for d in field_dicts if _key(d.get("final")) == kk)
        winners.sort(key=conf, reverse=True)
    win = winners[0]
    for d in field_dicts:                      # first run with the winning value
        if _key(d.get("final")) == win:
            out = dict(d)
            out["sc_votes"] = f"{top_n}/{len(field_dicts)}"
            return out
    return field_dicts[0]


def _vote_bool(vals: list[bool]) -> bool:
    return sum(bool(v) for v in vals) * 2 >= len(vals)


def merge_problem(run_files: list[Path]) -> dict:
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in run_files]
    base = runs[0]
    out = {"calc": [], "answer": []}
    for side in ("calc", "answer"):
        for i, slot in enumerate(base.get(side, [])):
            # gather the same slot from every run that has it
            peers = [r[side][i] for r in runs if i < len(r.get(side, []))]
            merged = {"slot": slot["slot"], "crop": slot["crop"],
                      "exists": _vote_bool([p.get("exists", True) for p in peers]),
                      "decisions": {}}
            for f in slot["decisions"]:
                fds = [p["decisions"][f] for p in peers if f in p.get("decisions", {})]
                merged["decisions"][f] = _vote_field(fds) if fds else slot["decisions"][f]
            out[side].append(merged)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", required=True,
                    help="K judge-decision dirs (e.g. consolidated_sc1 sc2 sc3)")
    ap.add_argument("--out", default="../output/consolidated")
    args = ap.parse_args()
    run_dirs = [Path(r) for r in args.runs]
    out_root = Path(args.out)

    base = run_dirs[0]
    n = 0
    for paper_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        for dfile in sorted(paper_dir.glob("problem_*.decision.json")):
            rel = dfile.relative_to(base)
            files = [d / rel for d in run_dirs if (d / rel).exists()]
            merged = merge_problem(files)
            outp = out_root / rel
            outp.parent.mkdir(parents=True, exist_ok=True)
            outp.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
            n += 1
    print(f"self-consistency merge: wrote {n} decision files "
          f"from {len(run_dirs)} runs -> {out_root}")


if __name__ == "__main__":
    main()
