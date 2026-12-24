"""Stage 3 — assemble the judge's decisions into a full result.json (GT schema).

Reads `output/consolidated/<paper>/problem_NNN.decision.json` (Stage 2 output),
casts each field to its native type, un-flattens the slots back into the
extraction schema, and writes
`output/consolidated/<paper>/problems/problem_NNN/result.json`.

`consolidated` then behaves like any other provider and can be scored against GT
with eval_calc.py / eval_answer.py / the notebook.

Fields we consolidate are filled from the decisions; fields we do NOT consolidate
(partial_products, raw_working, bar-model `models[]`) are defaulted — the calc /
answer metrics do not read them. (Carrying partial_products from a source model
is a later refinement.)

Usage (from eval/):
    python assemble.py --paper ES2_sample01           # all decided problems in a paper
    python assemble.py                                # every paper with decisions
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from collections import Counter

import eval_calc as ec
import consolidate as co

COMMITTEE = ["claude-sonnet-4-6", "gemini-3.5-flash", "gpt-5.4"]

ROOT = Path("../output").resolve()
CONS = ROOT / "consolidated"


# ── type casting (judged fields arrive as strings; T1 fields are already native) ─
def _to_int(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        return int(str(v).replace(",", "").strip())
    except Exception:
        return None


def _to_bool(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("true", "1", "yes")


def _to_list(v):
    if isinstance(v, list):
        return v
    if v in (None, ""):
        return []
    try:
        out = json.loads(v)
        return out if isinstance(out, list) else []
    except Exception:
        return []


def _clean_rename(lst):
    """Keep only real marks: '' or digit strings. Drop stray punctuation ('.'/','/…)."""
    out = []
    for t in lst:
        t = str(t).strip()
        out.append(t if (t == "" or t.isdigit()) else "")
    return out


def _final(dec: dict, field: str, default=None):
    return dec.get(field, {}).get("final", default)


def _norm_null(v):
    """The judge returns the string 'null' for an absent value -> real None."""
    if isinstance(v, str) and v.strip().lower() in ("null", "none", ""):
        return None
    return v


_OP_MAP = {"÷": "/", ":": "/", "／": "/", "//": "/",
           "−": "-", "–": "-", "—": "-",
           "×": "*", "x": "*", "X": "*", "∗": "*"}


def _norm_operator(op):
    """Map equivalent operator glyphs to canonical +,-,*,/ (the judge often
    outputs '÷', a Unicode minus '−', or '//' — same operator, different symbol)."""
    if op is None:
        return None
    op = str(op).strip()
    return _OP_MAP.get(op, op)


def _step_confidence(dec: dict) -> float:
    cs = [d.get("confidence") for d in dec.values() if isinstance(d.get("confidence"), (int, float))]
    return round(min(cs), 3) if cs else 0.0


# ── build one calc step / one answer from a slot's decisions ──────────────────
def _calc_step(dec: dict) -> dict:
    return {
        "operator": _norm_operator(_final(dec, "operator")),
        "operand_1": _to_int(_final(dec, "operand_1")),
        "operand_2": _to_int(_final(dec, "operand_2")),
        "result": _to_int(_final(dec, "result")),
        "rename": _clean_rename(_to_list(_final(dec, "rename"))),
        "partial_products": [],                       # not consolidated (yet)
        "long_div": _to_list(_final(dec, "long_div")),
        "has_vertical": _to_bool(_final(dec, "has_vertical", False)),
        "has_horizontal": _to_bool(_final(dec, "has_horizontal", False)),
        "raw_working": "",
        "confidence": _step_confidence(dec),
    }


def _answer(dec: dict) -> dict:
    return {
        "answer_text": "",
        "answer_value": _norm_null(_final(dec, "value")),
        "answer_label": _norm_null(_final(dec, "label")),
        "raw_output": "",
        "is_crossed_out": _to_bool(_final(dec, "crossed", False)),
        "is_final_answer": _to_bool(_final(dec, "is_final", True)),
        "location_note": "",
        "confidence": _step_confidence(dec),
    }


def _ans_majority(case_ans_slot: dict, field: str):
    """The >=2-model majority value of an answer field, or None if no majority.
    The judge is net-negative on answer text, so a clear majority is trusted over it."""
    if not case_ans_slot:
        return None
    by = case_ans_slot["fields"].get(field, {}).get("by_provider", {})
    if not by:
        return None
    votes = Counter(co._key(v) for v in by.values())
    key, n = votes.most_common(1)[0]
    if n < 2:
        return None
    return next(v for v in by.values() if co._key(v) == key)


_VALID_OPS = {"+", "-", "*", "/"}


def _pick_operator(op, long_div, case_slot: dict | None):
    """Operator must be one of +,-,*,/. The judge occasionally emits garbage in
    this field (placeholder text, a stray glyph) even when its observation reads
    the symbol correctly. Recover deterministically: a long-division grid IS
    division; otherwise fall back to the models' plurality (valid ops only)."""
    if long_div:
        return "/"
    if op in _VALID_OPS:
        return op
    cands = []
    if case_slot:
        for v in case_slot["fields"].get("operator", {}).get("by_provider", {}).values():
            nv = _norm_operator(v)
            if nv in _VALID_OPS:
                cands.append(nv)
    return Counter(cands).most_common(1)[0][0] if cands else op


def _model_grids(case_slot: dict | None) -> list:
    """Non-empty long_div grids each model proposed for this slot."""
    if not case_slot:
        return []
    by = case_slot["fields"].get("long_div", {}).get("by_provider", {})
    return [g for g in by.values() if g]


def _pick_long_div(judged, case_slot: dict | None):
    """long_div is a 2-D spatial grid, not a scalar: the image-grounded judge is
    weak at it (calibration ~0.65) and can even invent an incoherent hybrid that
    matches no model. So for this field bypass the judge and take the PLURALITY
    *whole* grid the models proposed. Never invent — always fall back to a real
    model grid; keep `judged` only when it already equals a candidate and no
    unique plurality overrides it."""
    if not judged:
        return judged
    cands = _model_grids(case_slot)
    if not cands:
        return judged
    keys = Counter(json.dumps(g) for g in cands)
    jk = json.dumps(judged)
    top = keys.most_common()
    tops = [k for k, n in top if n == top[0][1]]
    if len(tops) == 1 and jk != tops[0]:
        return json.loads(tops[0])          # unique plurality -> trust the vote
    if jk not in keys:
        return json.loads(tops[0])          # judged invented a grid -> use a real one
    return judged                            # judged is a candidate; tie -> keep it


def assemble_problem(paper: str, pid: int, decision: dict) -> dict:
    case = co.consolidate_problem(paper, pid, COMMITTEE)   # for answer-majority override
    calc_regions = []
    for k, sl in enumerate(decision.get("calc", []), 1):
        if sl.get("exists", True) is False:          # judge rejected a single-model spurious step
            continue
        step = _calc_step(sl["decisions"])
        case_slot = case["calc"][k - 1] if k - 1 < len(case["calc"]) else None
        step["long_div"] = _pick_long_div(step["long_div"], case_slot)  # grid = model plurality, not judge
        step["operator"] = _pick_operator(step["operator"], step["long_div"], case_slot)  # reject garbage ops
        out_steps = [step]
        # a step flagged BOTH vertical AND horizontal is a twin-merge artifact.
        # When there is vertical evidence (regrouping / long division), split it
        # into the vertical working (keeps rename + grid) and a separate horizontal
        # statement (no regrouping) — so both layouts survive and the rename marks
        # are not double-counted. dedup below then collapses any exact repeat.
        if step["has_vertical"] and step["has_horizontal"] and (
                step["long_div"] or ec._rename_marks(step["rename"])):
            step["has_horizontal"] = False
            horiz = dict(step)
            horiz["has_vertical"] = False
            horiz["has_horizontal"] = True
            horiz["rename"] = []
            horiz["long_div"] = []
            out_steps.append(horiz)
        for st in out_steps:
            calc_regions.append({
                "problem_id": pid, "region_id": f"consolidated_calc_{len(calc_regions) + 1}",
                "calculations": [st], "notes": "", "confidence": st["confidence"],
            })
    # de-duplicate: step-alignment can emit the same division twice (both slots
    # carry the identical grid) -> drop exact-repeat steps so the grid isn't doubled
    seen, unique = set(), []
    for region in calc_regions:
        st = region["calculations"][0]
        sig = (st["operator"], st["operand_1"], st["operand_2"], st["result"],
               json.dumps(st["long_div"]), json.dumps(st["rename"]),
               st["has_vertical"], st["has_horizontal"])  # keep V/H twins distinct
        if sig in seen:
            continue
        seen.add(sig)
        unique.append(region)
    calc_regions = unique
    ans_regions = []
    for k, sl in enumerate(decision.get("answer", []), 1):
        if sl.get("exists", True) is False:
            continue
        a = _answer(sl["decisions"])
        # respect a >=2-model majority on answer value/label (judge is net-negative here)
        case_slot = case["answer"][k - 1] if k - 1 < len(case["answer"]) else None
        for fld, akey in (("value", "answer_value"), ("label", "answer_label")):
            maj = _ans_majority(case_slot, fld)
            if maj is not None:
                a[akey] = _norm_null(maj)
        ans_regions.append({
            "problem_id": pid, "region_id": f"consolidated_ans_{k}",
            "has_answer": a["answer_value"] not in (None, ""),
            "answer_text": "", "answer_value": a["answer_value"],
            "answers": [a], "raw_output": "", "confidence": a["confidence"],
        })
    return {
        "problem_id": pid, "models": [],
        "calculations": calc_regions, "answers": ans_regions,
        "detection_notes": "consolidated",
    }


def _validate(pr: dict) -> str | None:
    """Optional pydantic validation; returns an error string or None."""
    try:
        import sys
        src = str(Path(__file__).resolve().parent.parent / "src")
        if src not in sys.path:
            sys.path.insert(0, src)
        from pyd_models import ProblemResult          # type: ignore
        ProblemResult.model_validate(pr)
        return None
    except ImportError:
        return None                                    # pyd_models not importable here -> skip
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paper", default=None)
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--dir", default="consolidated",
                    help="which consolidated dir to assemble (e.g. consolidated_pro)")
    args = ap.parse_args()
    cons = ROOT / args.dir

    papers = [args.paper] if args.paper else sorted(
        p.name for p in cons.iterdir() if p.is_dir() and not p.name.startswith("_"))

    n_ok = n_bad = 0
    for paper in papers:
        for dfile in sorted((cons / paper).glob("problem_*.decision.json")):
            pid = int(dfile.stem.split("_")[1].split(".")[0])
            if args.pid is not None and pid != args.pid:
                continue
            decision = json.loads(dfile.read_text(encoding="utf-8"))
            pr = assemble_problem(paper, pid, decision)
            err = _validate(pr)
            outdir = cons / paper / "problems" / f"problem_{pid:03d}"
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / "result.json").write_text(json.dumps(pr, indent=2, ensure_ascii=False), encoding="utf-8")
            if err:
                n_bad += 1
                print(f"  ! {paper} P{pid}: schema warning — {err}")
            else:
                n_ok += 1
                print(f"{paper} P{pid}: wrote result.json ({len(pr['calculations'])} calc, {len(pr['answers'])} answer)")
    print(f"\nassembled: {n_ok} ok, {n_bad} with warnings")


if __name__ == "__main__":
    main()
