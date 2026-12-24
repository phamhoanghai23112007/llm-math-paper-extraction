"""Consolidator framework — Stage 1: the INTERMEDIARY between the extractor
LLMs and the consolidator/judge.

This module makes NO LLM call and takes NO decision. Its only job is to turn the
three models' separate outputs into one clean "case file" that the consolidator
can act on. Think of it as a clerk preparing evidence for a judge: it collects
the witnesses' statements, lines up where they agree and where they contradict,
and attaches the physical evidence — so the judge only has to rule.

What it does, per problem:
  1. GATHER  — load each provider's result.json and flatten it into comparable
               calculation steps.
  2. ALIGN   — the models may split/order steps differently, so cluster "the same
               step" across providers into one slot (by content similarity), e.g.
               Claude's "3405+687" lines up with Gemini's "3405+687" even when the
               region_ids differ.
  3. COMPARE — for each slot x field (operator, operands, result, rename, layout,
               long_div): record what each model said, count votes, compute the
               agreement ratio, and mark whether the field is `disputed`.
  4. EVIDENCE — attach a model-independent arithmetic-consistency flag
               (does operand_1 op operand_2 == result?) the judge can rely on.

Output per slot reads directly as: "for this field, model A/B/C said X/Y/Z,
agreement = k/n, arithmetic-consistent = yes/no, disputed = yes/no" — exactly the
briefing a judge/consolidator needs.

What it does NOT do (later stages): call an LLM, read the image, auto-resolve, or
produce a final answer. Run it to inspect exactly what the judge will face.

Usage (from eval/):
    python consolidate.py --paper ES2_sample01                 # dispute summary
    python consolidate.py --paper ES2_sample01 --pid 5 --show  # one problem, detail
    python consolidate.py --dump ../output/_consolidation      # export JSON per problem
    python consolidate.py --providers claude-sonnet-4-6,gemini-3.5-flash,gpt-5.4 ...
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from collections import Counter

import eval_calc as ec
import eval_answer as ea

ROOT = Path("../output").resolve()
GT = "ground_truth"

# fields we consolidate, per side
CALC_FIELDS = ["operator", "operand_1", "operand_2", "result",
               "rename", "has_vertical", "has_horizontal", "long_div"]
ANSWER_FIELDS = ["value", "label", "is_final", "crossed"]


def all_providers() -> list[str]:
    return sorted(d.name for d in ROOT.iterdir()
                  if d.is_dir() and d.name not in {GT, "silver_gt"}
                  and not ec._is_experiment_dir(d.name))


def _key(v):
    """Hashable, order-stable key for voting (lists -> JSON string)."""
    if isinstance(v, list):
        return json.dumps(v, sort_keys=True, ensure_ascii=False)
    return v


def _distinct(by_prov: dict) -> list[tuple]:
    """[(value, vote_count)] over a field's per-provider values, de-duped by _key."""
    seen: dict = {}
    for v in by_prov.values():
        k = _key(v)
        if k not in seen:
            seen[k] = [v, 0]
        seen[k][1] += 1
    return [(v, c) for v, c in seen.values()]


# ── arithmetic evidence (prior for the judge — never overrides) ───────────────
def _digits_rl(n: int) -> list[int]:
    return [int(c) for c in str(abs(n))[::-1]]


def _add_marks(a: int, b: int) -> set:
    da, db = _digits_rl(a), _digits_rl(b)
    n = max(len(da), len(db)); da += [0]*(n-len(da)); db += [0]*(n-len(db))
    marks, carry = set(), 0
    for i in range(n):
        s = da[i] + db[i] + carry; carry = s // 10
        if carry:
            marks.add((i + 1, "1"))
    return marks


def _sub_marks(a: int, b: int):
    da, db = _digits_rl(a), _digits_rl(b)
    n = max(len(da), len(db)); da += [0]*(n-len(da)); db += [0]*(n-len(db))
    marks, borrow, chained = set(), 0, False
    for i in range(n):
        top = da[i] - borrow; lent = borrow == 1
        if top < db[i]:
            cur = top + 10; borrow = 1
            if lent:
                chained = True
            marks.add((i, str(cur)))
        else:
            borrow = 0
            if lent:
                marks.add((i, str(top)))
    return None if chained else marks


def _eq_consistent(op, o1, o2, r):
    """Does o1 op o2 == r? None when undecidable (division / missing / non-int)."""
    try:
        if op is None or o1 is None or o2 is None or r is None:
            return None
        val = {"+": o1 + o2, "-": o1 - o2, "*": o1 * o2}.get(op)
        return None if val is None else (val == r)
    except Exception:
        return None


def _rename_feasible(op, o1, o2, cand):
    """Is a candidate rename arithmetically possible given the operands?
    True/False for +/-, None when undecidable (division, chained borrow, missing)."""
    if op not in ("+", "-") or o1 is None or o2 is None:
        return None
    exp = _add_marks(o1, o2) if op == "+" else _sub_marks(o1, o2)
    if exp is None:
        return None
    return set(ec._rename_marks(cand)).issubset(exp)


def _crop_path(pv: str, paper: str, pid: int, region_id: str) -> str | None:
    """Path (relative to the output root) of the crop image for a region, if it
    exists. region_id 'calculation_1' -> calculation_1.png, 'answer_1' -> answer_1.png."""
    if not region_id:
        return None
    rel = f"{pv}/{paper}/problems/problem_{pid:03d}/{region_id}.png"
    return rel if (ROOT / rel).exists() else None


def _align(per: dict[str, list[dict]], greedy_fn) -> list[dict]:
    """Cluster steps across providers into slots. Anchor = provider with most steps.
    Returns a list of slots; each slot is {provider: step_dict}. `greedy_fn` is the
    side-specific matcher (ec.greedy_match for calc, ea.greedy_match for answers)."""
    present = [pv for pv, steps in per.items() if steps]
    if not present:
        return []
    anchor = max(present, key=lambda pv: len(per[pv]))
    slots: list[dict] = [{anchor: s} for s in per[anchor]]
    for pv in present:
        if pv == anchor:
            continue
        a, b = per[anchor], per[pv]
        matched = set()
        for i, j, sim in greedy_fn(a, b):
            if sim > 0 and pv not in slots[i]:
                slots[i][pv] = b[j]
                matched.add(j)
        for j, s in enumerate(b):          # steps this provider has that anchor lacks
            if j not in matched:
                slots.append({pv: s})
    return slots


def _align_answers(per: dict[str, list[dict]]) -> list[dict]:
    """Align answers across providers by LABEL (a/b/c), falling back to position.

    Aligning by VALUE (the generic matcher) would hide value-disputes — two
    readings of the same answer (335 vs 325) would land in separate slots and the
    disagreement would never reach the judge. Keying on label/position keeps them
    in ONE slot so the dispute surfaces.
    """
    present = [pv for pv, a in per.items() if a]
    if not present:
        return []
    use_label = all(ea.norm_label(a.get("label")) for pv in present for a in per[pv])
    slots: dict = {}
    order: list = []
    for pv in present:
        used: set = set()
        for i, a in enumerate(per[pv]):
            key = ea.norm_label(a.get("label")) if use_label else i
            if key in used:                      # a provider that read the SAME label twice
                continue                         # (over-segmentation) -> keep the first, drop the rest
            used.add(key)
            if key not in slots:
                slots[key] = {}
                order.append(key)
            slots[key][pv] = a
    return [slots[k] for k in order]


def _majority(slot: dict, field: str):
    c = Counter(_key(s.get(field)) for s in slot.values())
    return c.most_common(1)[0][0] if c else None


def arith_flag(slot: dict) -> dict:
    """Arithmetic-consistency signal from the majority operator/operands/result."""
    op = _majority(slot, "operator")
    o1, o2, r = (_majority(slot, "operand_1"), _majority(slot, "operand_2"), _majority(slot, "result"))
    consistent = None
    try:
        if op and o1 is not None and o2 is not None and r is not None:
            calc = {"+": o1 + o2, "-": o1 - o2, "*": o1 * o2,
                    "/": (o1 // o2 if o2 else None)}.get(op)
            consistent = (calc == r)
    except Exception:
        consistent = None
    return {"operator": op, "result_consistent": consistent}


def _calc_evidence(field_out: dict) -> None:
    """Attach arithmetic evidence to a calc slot's fields (prior for the judge).
    Never overrides a value — only annotates candidates and suggests a provisional."""
    def maj(f):
        d = _distinct(field_out[f]["by_provider"])
        return max(d, key=lambda x: x[1])[0] if d else None

    op, o1, o2, r = maj("operator"), maj("operand_1"), maj("operand_2"), maj("result")
    base = {"operand_1": o1, "operand_2": o2, "result": r}
    for f in ("operand_1", "operand_2", "result"):
        ann = []
        for val, votes in _distinct(field_out[f]["by_provider"]):
            sub = dict(base); sub[f] = val
            ann.append({"value": val, "votes": votes,
                        "consistent": _eq_consistent(op, sub["operand_1"], sub["operand_2"], sub["result"])})
        field_out[f]["candidates"] = ann
        if field_out[f]["disputed"]:
            best = max(ann, key=lambda a: (a["consistent"] is True, a["votes"]))
            field_out[f]["provisional"] = best["value"]

    ann = [{"value": val, "votes": votes, "possible": _rename_feasible(op, o1, o2, val)}
           for val, votes in _distinct(field_out["rename"]["by_provider"])]
    field_out["rename"]["candidates"] = ann
    if field_out["rename"]["disputed"]:
        best = max(ann, key=lambda a: (a["possible"] is True, a["votes"]))
        field_out["rename"]["provisional"] = best["value"]


def _build_section(slots: list[dict], fields: list[str], paper: str, pid: int,
                   n_committee: int, with_arith: bool) -> list[dict]:
    out = []
    for idx, slot in enumerate(slots):
        present = sorted(slot.keys())
        field_out = {}
        for f in fields:
            by_prov = {pv: slot[pv].get(f) for pv in present}
            votes = Counter(_key(v) for v in by_prov.values())
            # agreement over the FULL committee: absent providers count as abstain
            n_abstain = n_committee - len(present)
            top = votes.most_common(1)[0][1] if votes else 0
            field_out[f] = {
                "by_provider": by_prov,
                "n_distinct": len(votes),
                "disputed": len(votes) > 1,
                "agreement": top / n_committee,          # k / N (committee-wide)
                "abstain": n_abstain,
            }
        if with_arith:
            _calc_evidence(field_out)
        # representative crop + per-provider crops for the judge
        crops = {pv: _crop_path(pv, paper, pid, slot[pv].get("region_id", "")) for pv in present}
        crops = {pv: c for pv, c in crops.items() if c}
        out.append({
            "slot": idx,
            "providers_present": present,
            "crop": next(iter(crops.values()), None),
            "crops": crops,
            "flags": arith_flag(slot) if with_arith else {},
            "fields": field_out,
        })
    return out


def consolidate_problem(paper: str, pid: int, provs: list[str]) -> dict:
    """Return {'calc': [slots], 'answer': [slots]} — the case file for one problem."""
    n = len(provs)
    calc_per = {pv: (ec.flatten_calc_steps(ec.load_problem(
        ROOT / pv / paper / "problems" / f"problem_{pid:03d}" / "result.json") or {})) for pv in provs}
    ans_per = {pv: (ea.flatten_final_answers(ea.load_problem(
        ROOT / pv / paper / "problems" / f"problem_{pid:03d}" / "result.json") or {})) for pv in provs}
    calc_slots = _build_section(_align(calc_per, ec.greedy_match), CALC_FIELDS, paper, pid, n, with_arith=True)
    ans_slots = _build_section(_align_answers(ans_per), ANSWER_FIELDS, paper, pid, n, with_arith=False)
    return {"calc": calc_slots, "answer": ans_slots}


# ── CLI ──────────────────────────────────────────────────────────────────────
def _fmt(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, list) else str(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paper", default=None, help="One paper; default = all papers with GT.")
    ap.add_argument("--pid", type=int, default=None, help="One problem id (with --show).")
    ap.add_argument("--providers", default=None, help="Comma-separated provider dirs; default = all real providers.")
    ap.add_argument("--show", action="store_true", help="Print full candidate detail.")
    ap.add_argument("--dump", default=None, help="Directory to export one JSON per problem.")
    args = ap.parse_args()

    provs = args.providers.split(",") if args.providers else all_providers()
    papers = ([args.paper] if args.paper else
              sorted(n.name for n in (ROOT / GT).iterdir()
                     if n.is_dir() and (n / "problems").is_dir()))

    print(f"Providers ({len(provs)}): {provs}\n")
    tot_slots = tot_disp = 0
    field_disputes = Counter()
    no_crop = 0

    for paper in papers:
        pids = ec.gt_problem_ids(ROOT / GT / paper)
        for pid in pids:
            if args.pid is not None and pid != args.pid:
                continue
            case = consolidate_problem(paper, pid, provs)
            for side in ("calc", "answer"):
                for sl in case[side]:
                    tot_slots += 1
                    if sl["crop"] is None:
                        no_crop += 1
                    disp = [f for f, d in sl["fields"].items() if d["disputed"]]
                    tot_disp += bool(disp)
                    for f in disp:
                        field_disputes[f] += 1
            if args.show:
                print(f"── {paper} P{pid} ──")
                for side in ("calc", "answer"):
                    for sl in case[side]:
                        print(f"  [{side}] slot {sl['slot']}  present={sl['providers_present']}  "
                              f"crop={sl['crop']}  flags={sl['flags']}")
                        for f, d in sl["fields"].items():
                            tag = "  ⚠ DISPUTE" if d["disputed"] else ""
                            if d["disputed"] or args.pid is not None:
                                vals = ", ".join(f"{pv}={_fmt(v)}" for pv, v in d["by_provider"].items())
                                print(f"        {f:14} {vals}{tag}")
                print()
            if args.dump:
                outdir = Path(args.dump) / paper
                outdir.mkdir(parents=True, exist_ok=True)
                (outdir / f"problem_{pid:03d}.json").write_text(
                    json.dumps(case, indent=2, ensure_ascii=False), encoding="utf-8")

    if tot_slots:
        print(f"\nSlots: {tot_slots} | with >=1 disputed field: {tot_disp} "
              f"({tot_disp/tot_slots*100:.0f}%) | slots without a crop: {no_crop}")
        print("Disputes by field:", dict(field_disputes.most_common()))
    else:
        print("no slots")


if __name__ == "__main__":
    main()
