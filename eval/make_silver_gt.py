"""
make_silver_gt.py — materialize a SILVER ground truth for human review.
=======================================================================
Silver = a copy of the current gold GT tree PLUS a per-problem `_silver.json`
overlay that records, for each region, the cross-model audit (bucket, suggested
value, the 3 models' readings). The review interface highlights the flagged
regions and shows the suggestion; the human turns silver -> gold.

We do NOT auto-edit values here (safe): silver mirrors gold; the overlay carries
the consensus evidence so the reviewer only needs to look at the flagged spots.

Output:  <output>/silver_gt/<paper>/...   (mirrors ground_truth + _silver.json)

Run:  python3 make_silver_gt.py
"""
from __future__ import annotations
import argparse
import json
import shutil
from collections import defaultdict
from pathlib import Path
import debias_gt as dg
import eval_calc as ec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-root", default="../output")
    ap.add_argument("--gt-name", default="ground_truth")
    ap.add_argument("--silver-name", default="silver_gt")
    args = ap.parse_args()
    root = Path(args.output_root).expanduser().resolve()
    gt_root, sv_root = root / args.gt_name, root / args.silver_name
    papers = sorted(n.name for n in gt_root.iterdir() if n.is_dir() and (n / "problems").is_dir())

    tot = defaultdict(int)
    for paper in papers:
        # 1) mirror the gold GT tree into silver_gt (fresh copy)
        src, dst = gt_root / paper, sv_root / paper
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)

        # 2) audit vs the 3 models, group flags per problem
        rows = dg.audit(root, paper, args.gt_name)
        byp = defaultdict(list)
        for kind, pap, pid, region, gtxt, sug, bucket, readings in rows:
            byp[pid].append(dict(kind=kind, region=region, gt=gtxt, suggest=sug,
                                 bucket=bucket, readings=readings))
            if bucket != "OK":
                tot[bucket] += 1

        # 3) write the _silver.json overlay next to each problem's result.json
        for pid, items in byp.items():
            pdir = dst / "problems" / f"problem_{pid:03d}"
            if not pdir.exists():
                continue
            flags = [it for it in items if it["bucket"] != "OK"]
            (pdir / "_silver.json").write_text(
                json.dumps({"problem_id": pid,
                            "n_flags": len(flags),
                            "items": items}, indent=2, ensure_ascii=False),
                encoding="utf-8")

    print("Silver GT written to", sv_root)
    print("Flag totals:", dict(tot))
    print("Papers:", len(papers))


if __name__ == "__main__":
    main()
