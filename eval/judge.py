"""Consolidator judge — Stage 2 (step 1): resolve disputed fields with an
image-grounded LLM.

Pipeline: extractor LLMs -> consolidate.py (case file) -> THIS (judge) ->
consolidated decisions.

Decision tiers (fully-automatic, no human in the loop):
  T1  unanimous field                         -> accept as-is
  T2  majority AND arithmetic-consistent      -> accept the provisional (auto)
  T3  otherwise (real dispute)                -> ask the image-grounded judge
  T5  judge unavailable / unresolved          -> deterministic tie-break
                                                 (= the arithmetic-aware provisional)

The judge sees the crop image + a compact candidate table (per field: what each
model said, votes, arithmetic consistency / rename feasibility, provisional). It
must decide by looking at the image; arithmetic is a PRIOR, never an override
(faithfulness: record what the student wrote, not what is mathematically correct).

Usage (from eval/, needs the pipeline venv for a real run):
    python judge.py --paper ES2_sample01 --dry              # show what the judge is asked
    python judge.py --paper ES2_sample01 --model gemini     # real run -> output/consolidated/
"""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path

import consolidate as co
import eval_calc as ec
import crop_utils

SRC = (Path(__file__).resolve().parent.parent / "src")

SYSTEM_PROMPT = """\
You are the CONSOLIDATOR. Several extractor models independently read the SAME
cropped image of a pupil's handwritten math and produced candidate values. For
each field you are asked about, decide the value that matches what is ACTUALLY
WRITTEN, by re-reading the image yourself. The candidates are hypotheses to
check, not authorities. The candidate table (in the user message) shows, per
value, which models produced it (`from=...`) and any arithmetic flags.

Procedure for EACH field — do it in this order:
  a) OBSERVATION FIRST. Look at the relevant part of the image and describe the
     ink you actually see (digits; carry/borrow marks and the column each sits
     over). Fill `observation` BEFORE deciding anything.
  b) THEN set `final_value` to the reading that matches your observation. Prefer a
     candidate that matches; introduce a new value only if the image clearly shows
     none of them is right.

Rules:
1. FAITHFULNESS. Record what the pupil wrote, not what is mathematically correct.
   A wrong-but-written result stays as written.
2. IMAGE FIRST. Your own re-reading of the image is the primary decider. Where
   models disagree, scrutinise those pixels — a 2-vs-1 majority can be wrong.
3. ARITHMETIC IS A LAST RESORT. Use the arith_consistent / arith_possible flags
   ONLY when the ink is genuinely too faint or ambiguous for you to read and you
   would otherwise be guessing; then lean toward the consistent / feasible
   candidate and set a LOW confidence with needs_review=true. If the ink is
   legible, IGNORE the arithmetic even if it contradicts the writing.
4. NO INVENTION. Never add carry/borrow marks that are not physically on the page.
   Horizontal-only working => rename = []. Rename marks are DIGITS only (e.g. "1",
   "10", "14"): never record stray punctuation — a dot ".", a comma ",", a tick or
   a smudge is NOT a mark; leave that column empty ("").
4b. UNWRITTEN VALUES. If the result (or an operand) is written as "?", is left
   blank, or is otherwise not an actual number on the page, record it as null.
   NEVER compute the arithmetic and fill in a value the pupil did not write — read
   only what is visible. A calculation ending in "= ?" has result = null, not the
   computed answer (e.g. "3405 + 687 = ?" -> result null, never 4092).
5. COLUMN-AWARE. For carry/borrow marks the column matters as much as the digit;
   anchor each mark to the digit directly below it. (An addition carry can never
   sit in the units column.)
5b. OPERAND vs REGROUPING vs LABEL. A small digit written level with or above the
   operand digits — especially next to a crossed-out digit — is a REGROUPING
   (carry/borrow) mark and belongs in `rename`, NOT in the operand. A digit next
   to a problem label like "(a)" or "b)" is part of the LABEL. NEVER merge a
   carry/borrow/label digit into an operand: e.g. "2505" with a borrow "1" written
   beside the crossed thousands digit is operand 2505 (the "1" goes to rename),
   never 12505. The operand is the base number only.
6. CONFIDENCE. ~1.0 only when the ink is unambiguous; ~0.5 when choosing between
   plausible readings; <0.4 when barely legible. Set needs_review=true when the
   image is ambiguous or when you overrode the majority.
7. EDGE / CLIPPING. The image is a PADDED view (the region plus a margin). The
   extractor models saw a TIGHTER crop and may have clipped a digit at an edge,
   so a candidate can be a truncation (e.g. "92" when the full number is "4092").
   Read the COMPLETE number/marks visible in this padded image; if a candidate is
   a truncation of what you actually see, correct it (chosen_source="corrected")
   and mention the clipping in `observation`.
8. COMPLETENESS — do not assume the candidates are complete. Models frequently
   MISS content, and agreement on an incomplete set is a shared blind spot. For
   the field you are checking, count what is ACTUALLY WRITTEN on the image (every
   carry/borrow mark, every answer number) and make final_value contain ALL of it
   and nothing spurious:
     - a mark/number visibly written but missing from every candidate → ADD it
       (chosen_source="corrected"), consistent with rule 4 (only what is visible);
     - a candidate item that is NOT on the page → drop it.
   If the note says some models omitted this step, confirm on the image that the
   step/answer really exists before accepting it.

9. EXISTENCE (single-model steps) — STRICT, default to reject. If only ONE model
   reported this step, the burden of proof is on KEEPING it. Set `exists=true`
   ONLY if you can CLEARLY see a complete, genuine, separately-written calculation
   with its own operands, operator and result. Set `exists=false` if ANY of these
   hold: it looks truncated / malformed / cut off; you are unsure about the
   operator or an operand; the operands are tiny stray digits (like "10", "14",
   "6"); it could be regrouping/borrow marks around another calculation; or it is a
   nonsensical mini-sum (e.g. "10-6=4"). When in doubt, `exists=false`. For steps
   that more than one model reported, always `exists=true`.

Output: a slot-level `exists` (bool), and per field `observation` (what you see on
the image), `final_value`, `chosen_source` (one of the model names shown in `from=`,
or "corrected" if you introduced a new value), `confidence`, `needs_review`.
final_value is a string; for rename use a JSON array string like ["","1",""].
"""


def _agreed_value(field_out: dict):
    """The single agreed value (all present providers equal)."""
    vals = list(field_out["by_provider"].values())
    return vals[0] if vals else None


def _fmt_candidates(field: str, d: dict) -> str:
    """One line per candidate: value, WHICH models gave it, and arithmetic evidence."""
    # map each distinct candidate value -> the providers that produced it
    prov_of: dict = {}
    for pv, v in d["by_provider"].items():
        prov_of.setdefault(co._key(v), []).append(pv)
    sizes = sorted((len(p) for p in prov_of.values()), reverse=True)
    if len(sizes) <= 1:
        split = "unanimous"
    elif sizes[0] > sizes[1]:
        split = f"{'-vs-'.join(map(str, sizes))} (weak majority — majority CAN be wrong, verify on image)"
    else:
        split = f"{'-vs-'.join(map(str, sizes))} (NO majority — no prior, decide purely from the image)"
    cands = d.get("candidates") or [
        {"value": v} for v in {co._key(x): x for x in d["by_provider"].values()}.values()]
    lines = []
    for c in cands:
        who = prov_of.get(co._key(c["value"]), [])
        bits = [f"value={json.dumps(c['value'], ensure_ascii=False)}",
                f"from={','.join(who) or '—'}"]
        if c.get("consistent") is not None:
            bits.append(f"arith_consistent={c['consistent']}")
        if c.get("possible") is not None:
            bits.append(f"arith_possible={c['possible']}")
        lines.append("      - " + ", ".join(bits))
    prov = d.get("provisional")
    tail = f"    provisional (arithmetic prior — LAST RESORT only): {json.dumps(prov, ensure_ascii=False)}" \
        if prov is not None else ""
    abstain = d.get("abstain", 0)
    omit = f"; {abstain} model(s) did NOT report this step — confirm it exists on the image" if abstain else ""
    return f"    {field}  [split: {split}{omit}]:\n" + "\n".join(lines) + (("\n" + tail) if tail else "")


def build_request(slot: dict, side: str, fields: list[str], single_source: bool = False) -> str:
    """User prompt for the judge, covering the given fields of one slot."""
    note = ""
    if single_source:
        note = ("\nNOTE: only ONE model reported this step (no other model saw it). Apply rule 9 "
                "STRICTLY: keep it (exists=true) ONLY if you clearly see a complete, genuine, "
                "separately-written calculation. If it is truncated/malformed, uses tiny stray "
                "digits, could be regrouping/borrow marks, or you are unsure — set exists=false.\n")
    header = (f"Side: {side}. The models read the SAME crop. Below are the fields to decide, "
              f"with each candidate and its arithmetic evidence.\n"
              f"Arithmetic flags for this step: {json.dumps(slot.get('flags', {}))}\n{note}\n"
              f"Decide these fields by looking at the image:\n")
    body = "\n".join(_fmt_candidates(f, slot["fields"][f]) for f in fields)
    return header + body


# ── tiers ────────────────────────────────────────────────────────────────────
def resolve_slot(slot: dict, side: str, client=None, dry: bool = False) -> dict:
    """Return {field: {final, source, confidence, needs_review, [evidence]}}."""
    # single-source = only ONE model produced this whole step -> verify every field
    # on the image (it may be a hallucination, or a step the others missed).
    single_source = len(slot.get("providers_present", [])) == 1
    out = {}
    to_judge = []
    for f, d in slot["fields"].items():
        if d["disputed"] or single_source:                     # T3 (dispute or existence check)
            to_judge.append(f)
        else:                                                  # T1 unanimous
            out[f] = {"final": _agreed_value(d), "source": "unanimous", "confidence": 1.0,
                      "needs_review": False}

    if not to_judge:
        return out, True

    prompt = build_request(slot, side, to_judge, single_source)
    if dry:
        out["_request"] = prompt
        # tie-break preview (what fully-auto mode would fall back to)
        for f in to_judge:
            d = slot["fields"][f]
            out[f] = {"final": d.get("provisional", _agreed_value(d)), "source": "provisional(tie-break)",
                      "confidence": None, "needs_review": True}
        return out, True

    # ── real judge call (needs pipeline deps) ───────────────────────────────
    if SRC.as_posix() not in sys.path:
        sys.path.insert(0, SRC.as_posix())
    from llm_utils import make_client, llm_structured_with_image      # noqa
    from pydantic import BaseModel                                     # noqa

    class FieldDecision(BaseModel):
        field: str
        observation: str          # what I actually see on the image (fill FIRST)
        final_value: str
        chosen_source: str
        confidence: float
        needs_review: bool

    class SlotDecision(BaseModel):
        exists: bool = True       # false only if a single-model step is not a real calculation
        decisions: list[FieldDecision]

    crop = slot.get("crop")
    if crop is None:                                            # no image -> tie-break (T5)
        for f in to_judge:
            d = slot["fields"][f]
            out[f] = {"final": d.get("provisional", _agreed_value(d)),
                      "source": "provisional(no-crop)", "confidence": 0.3, "needs_review": True}
        return out, True

    # Widen the view: re-crop the region from the full page with a margin so the
    # judge can catch/read anything the tight extractor crop clipped (falls back
    # to the tight crop if the page or OpenCV is unavailable).
    rel = Path(crop)
    page_png = co.ROOT / rel.parent / "annotated_page.png"
    cache = co.ROOT / "consolidated" / "_crops" / rel.parent / (rel.stem + "_padded.png")
    image_for_judge = crop_utils.padded_crop(co.ROOT / rel, page_png, cache)

    import time as _time
    for _attempt in range(4):                 # retry transient API errors (deployment still
        try:                                   # propagating -> 404, rate limits, timeouts)
            res = llm_structured_with_image(
                user_prompt=prompt,
                image_path=image_for_judge,
                system_prompt=SYSTEM_PROMPT,
                pydantic_model=SlotDecision,
                client=client,
                llm_effort="high",
            )
            break
        except Exception:
            if _attempt == 3:
                raise
            _time.sleep(5 * (_attempt + 1))    # 5s, 10s, 15s backoff
    decided = {dd.field: dd for dd in res.decisions}
    for f in to_judge:
        dd = decided.get(f)
        if dd is None:                                         # judge skipped it -> tie-break
            d = slot["fields"][f]
            out[f] = {"final": d.get("provisional", _agreed_value(d)),
                      "source": "provisional(judge-missing)", "confidence": 0.3, "needs_review": True}
        else:
            out[f] = {"final": dd.final_value, "source": dd.chosen_source,
                      "confidence": dd.confidence, "needs_review": dd.needs_review,
                      "observation": dd.observation}

    # ── arithmetic guard (calc): if the judge's equation value BROKE the arithmetic
    # but a model-supported, arithmetic-consistent candidate exists, revert to it.
    # Catches the judge misreading a regrouping/label digit into an operand
    # (e.g. 2505 -> 12505). Fires only when a consistent candidate restores the
    # equation, so genuine student errors (all candidates inconsistent) are kept.
    if side == "calc":
        def _fi(f):
            v = out.get(f, {}).get("final")
            try:
                return int(str(v).replace(",", "").strip())
            except Exception:
                return None
        op = out.get("operator", {}).get("final")
        o = {"operand_1": _fi("operand_1"), "operand_2": _fi("operand_2"), "result": _fi("result")}
        if co._eq_consistent(op, o["operand_1"], o["operand_2"], o["result"]) is False:
            for f in ("operand_1", "operand_2", "result"):
                prov = slot["fields"].get(f, {}).get("provisional")
                if prov is None or f not in out:
                    continue
                # FAITHFULNESS: if >=2 models read the current (inconsistent) value,
                # it is a genuine student error, not a judge misread — never "fix" it.
                byp = slot["fields"][f].get("by_provider", {})
                cur = _fi(f)
                if sum(1 for v in byp.values() if isinstance(v, int) and v == cur) >= 2:
                    continue
                try:
                    provi = int(prov)
                except Exception:
                    continue
                trial = dict(o); trial[f] = provi
                if (str(out[f]["final"]) != str(prov)
                        and co._eq_consistent(op, trial["operand_1"], trial["operand_2"], trial["result"])):
                    out[f] = {"final": prov, "source": "arith-guard", "confidence": 0.8,
                              "needs_review": True,
                              "observation": (out[f].get("observation", "") +
                                              " [arith-guard: judge value broke the equation; reverted to the consistent candidate]")}
                    o[f] = provi

    # only a single-source slot may be rejected; consensus steps always exist
    exists = bool(res.exists) if single_source else True
    return out, exists


def judge_problem(paper: str, pid: int, provs: list[str], client=None, dry: bool = False) -> dict:
    case = co.consolidate_problem(paper, pid, provs)
    result: dict = {}
    for side in ("calc", "answer"):
        slots = []
        for sl in case[side]:
            decisions, exists = resolve_slot(sl, side, client, dry)
            slots.append({"slot": sl["slot"], "crop": sl["crop"],
                          "exists": exists, "decisions": decisions})
        result[side] = slots
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paper", default=None)
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--providers", default=None)
    ap.add_argument("--model", default="gemini", choices=["gemini", "anthropic", "openai"],
                    help="judge model provider (real run)")
    ap.add_argument("--dry", action="store_true", help="show judge requests, no API call")
    ap.add_argument("--out", default="../output/consolidated")
    ap.add_argument("--resume", action="store_true",
                    help="skip problems whose decision file already exists (resume a partial run)")
    args = ap.parse_args()

    provs = args.providers.split(",") if args.providers else co.all_providers()
    papers = ([args.paper] if args.paper else
              sorted(n.name for n in (co.ROOT / co.GT).iterdir()
                     if n.is_dir() and (n / "problems").is_dir()))

    client = None
    if not args.dry:
        if SRC.as_posix() not in sys.path:
            sys.path.insert(0, SRC.as_posix())
        from llm_utils import make_client
        client = make_client(args.model)

    failures = []
    for paper in papers:
        for pid in ec.gt_problem_ids(co.ROOT / co.GT / paper):
            if args.pid is not None and pid != args.pid:
                continue
            outfile = Path(args.out) / paper / f"problem_{pid:03d}.decision.json"
            if args.resume and not args.dry and outfile.exists():
                print(f"{paper} P{pid}: skip (exists)")
                continue
            try:
                result = judge_problem(paper, pid, provs, client, args.dry)
            except Exception as e:                     # one bad problem must not abort the run
                failures.append((paper, pid, str(e)[:120]))
                print(f"{paper} P{pid}: FAILED -> {str(e)[:120]}")
                continue
            if args.dry:
                for side in ("calc", "answer"):
                    for sl in result[side]:
                        reqs = sl["decisions"].get("_request")
                        if reqs:
                            print(f"\n===== {paper} P{pid} [{side}] slot {sl['slot']} "
                                  f"crop={sl['crop']} =====\n{reqs}")
            else:
                outfile.parent.mkdir(parents=True, exist_ok=True)
                outfile.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
                print(f"{paper} P{pid}: wrote decisions")
    if failures:
        print(f"\n{len(failures)} problem(s) failed (re-run with --resume to retry only these):")
        for pa, pid, e in failures:
            print(f"  {pa} P{pid}: {e}")


if __name__ == "__main__":
    main()
