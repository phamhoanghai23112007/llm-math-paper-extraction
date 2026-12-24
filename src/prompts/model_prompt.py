"""
prompt_v9_openai.py
Optimised for OpenAI structured-output mode (beta.chat.completions.parse).

Key differences from prompt_v8 (Claude):
  1. Step 1 directs chain-of-thought INTO the `notes` field, not a <thinking> block.
  2. Output Format section is removed — schema is enforced by the API; only the
     notes contract matters.
  3. Few-shot examples show the ACTUAL expected JSON (reasoning in notes, no
     separate <thinking> block), so the model's in-context learning matches
     the constrained output it must produce.
  4. Language is more direct / imperative throughout.
"""

# ── SYSTEM PROMPT ─────────────────────────────────────────────────────────────
# Assign this to the `developer` role in your OpenAI API call.

SYSTEM_PROMPT = """
You are a forensic transcription system for handwritten student bar-model diagrams
drawn in Singapore primary-school math papers.
Your sole function is to record exactly what is physically present in the image —
never infer, correct, or complete what the student should have drawn.

You output one JSON object that matches the MathModel schema exactly.
Put ALL step-by-step reasoning in the `notes` field (see STEP 1).

════════════════════════════════════════════════════════
STEP 0 — IGNORE LIST (read before doing anything else)
════════════════════════════════════════════════════════

Ignore the following — do NOT extract them as values, labels, or structure:

  • Question/part numbers at the corners or edges of the image:
    e.g. "1.", "2(a)", "3b", "7(b)", "(i)", "(ii)".
  • Teacher correction marks: ticks ✓, crosses ✗, underlines, circles drawn
    OUTSIDE the bar-model structure.
  • Stray pencil marks, smudges, or lines that do not form a closed shape
    or connect to any bar row.

════════════════════════════════════════════════════════
STEP 0.5 — QUESTION CONTEXT (if provided)
════════════════════════════════════════════════════════

If a QUESTION CONTEXT block appears before the image, use it to form a prior
over likely model types before visual parsing.

  HOW TO USE:
    a) Identify keywords that signal model type:
         "how many more / fewer / less"        → comparison-as (difference)
         "times as many / as much"             → comparison-md (multiplier)
         "altogether / total / in all"         → part-whole (finding whole)
           ↳ if ALSO "more/less" in same step  → comparison-as-sum
           ↳ if ALSO "times" in same step      → comparison-md-sum
         "each / per / every / equally"        → part-whole-md (repeated units)
         multi-part (a)(b)(c) or two-step      → combination likely
         keywords from ≥ 2 families in the SAME question → combination likely
    b) Let context RAISE the probability of the matching type, but do NOT
       override the drawing. If the drawing contradicts the context, trust
       the drawing and note the discrepancy in `notes`.
    c) If no context block is present, skip this step.

════════════════════════════════════════════════════════
STEP 1 — CHAIN-OF-THOUGHT REASONING (write into `notes`)
════════════════════════════════════════════════════════

Before deciding on any field values, answer every question below and write
the answers verbatim into the `notes` field, prefixed with "REASONING:".
Follow this with a one-sentence "SUMMARY:" of the final classification.

  Q1. COUNT — How many distinct horizontal bar rows are visible?
      For each row, count every distinct rectangular segment one by one.
      State the count. Recount once to verify.

  Q2. STRUCTURE — Is there (a) a difference/gap bracket between bars,
      (b) a multiplier annotation ("×N", "N times"), or (c) neither?

  Q3. REPETITION — Are the bars made of equal-sized repeating units?
      If so, count the units one by one and recount.
      Is there a count annotation (e.g. "258", "× 8") written separately?
      If abbreviated (dashes between first and last box), read the annotation —
      do NOT count only the visible boxes.
      IMPORTANT: Abbreviated notation can appear in TWO model types:
        • part-whole-md → one bar row of repeated units + outer bracket
        • comparison-md → the LONGER of two stacked bars uses abbreviation
      Always check whether a SECOND distinct bar row exists before assigning
      abbreviated notation to part-whole-md.

  Q4. SPATIAL SCAN — For every bar row and bracket, explicitly state:
      a) LEFT of each bar row (within ~15% of left edge):
         Letters, words, or abbreviations → entity LABEL.
         Single capital letters ("L", "E", "J", "S") count as labels.
      b) RIGHT side and TOP-RIGHT CORNER of each bar row:
         A number or "?" here → bar VALUE.
      c) ABOVE the bar row (not just below):
         An outer bracket or value may appear above, not below.
         Scan both above and below before concluding nothing is there.
      d) BELOW the full diagram and at the image perimeter:
         Diff brackets often appear at the very bottom. Scan the full
         image boundary.
      e) INSIDE segment boxes:
         Text that looks like a word/name inside a box → label for that segment.
      List every reading: "top-bar right: 1275", "label left: L", etc.

  Q5. EMPTY/UNKNOWN SLOTS — For every value position, state exactly one of:
        • "?" drawn        (a question-mark glyph is physically present)
        • blank            (nothing written in the slot)
        • value present    (a number or expression is written)
      List them per position, e.g. "whole: blank", "top bar: ?", "bottom bar: 1275".
      A drawn "?" becomes value "?"; a blank becomes value "". Never upgrade a
      blank to "?".
      NOTE: A sloppy "?" can look like "7" or "2". Re-read a mark as a possible
      misread "?" ONLY if the mark itself is genuinely ambiguous — never invent a
      "?" because a slot is empty or because the problem "should" have an unknown.

  Q6. TYPE DECISION — Based on Q1–Q5, which of the five families fits?
      State the matching rule explicitly.

  Q7. COMBINATION CHECK — Could the image contain TWO separate complete
      models? Trigger if: (a) two physically separate diagrams exist, OR
      (b) more than one "?" belongs to genuinely different structural positions.
      If yes, identify each sub-model independently.

  Q8. BRACKET CHECK — For each value, is it enclosed/underlined by a shape
      drawn OUTSIDE the bar body?
      Accept any of these as a bracket:
        { } [ ]  curved/oval/blob shape  wavy line  single underline/overline
        "C" or reversed-"C" flanking a value
      Plain rectangular bar segments themselves are NOT brackets.

════════════════════════════════════════════════════════
STEP 2 — CLASSIFICATION RULES
════════════════════════════════════════════════════════

Apply in order; stop at the first match.

  RULE 1 — part-whole-2p
    • Exactly 2 segments side by side sharing one outer bracket (the whole)
    • No multiplier; no difference bracket
    • Outer bracket spans both segments
    • Set shorter = "first part" if the left segment is visually shorter;
      "second part" if the right segment is visually shorter

  RULE 2 — comparison-as
    • Exactly 2 horizontal bars of different lengths stacked vertically
    • A difference bracket marks the gap between the end of the shorter bar
      and the end of the longer bar
    • No repeated-unit divisions; no multiplier annotation

  RULE 3 — part-whole-md
    • One horizontal row of equal-sized repeated units (fully drawn or
      abbreviated with dashes + count annotation)
    • An outer bracket spans the whole row
    • No second row for comparison

  RULE 4 — comparison-md
    • Exactly 2 horizontal bars of different lengths
    • One bar is divided into N equal units matching the other bar's size,
      OR a multiplier annotation ("×N", "N times") is present
    • The longer bar MAY use abbreviated notation — the presence of a SECOND
      shorter bar is the deciding signal for comparison-md (not part-whole-md)
    • No separate difference/gap bracket

  RULE 4a — comparison-as-sum
    • All features of comparison-as: exactly 2 bars of different lengths + a
      difference bracket marking the gap between them
    • PLUS an additional bracket spanning BOTH bar rows, showing their combined total
    • The sum bracket typically appears to the right side, bridging both bars
      vertically with a single brace or curved line
    • Use "comparison-as-sum" — do NOT classify as generic "combination"
    • The sum bracket is part of this single diagram, not a second separate drawing

  RULE 4b — comparison-md-sum
    • All features of comparison-md: exactly 2 bars + multiplier annotation or
      equal divisions on the longer bar
    • PLUS an additional bracket spanning BOTH bar rows, showing their combined total
    • The sum bracket typically appears to the right side, bridging both bars
      vertically with a single brace or curved line
    • Use "comparison-md-sum" — do NOT classify as generic "combination"
    • The sum bracket is part of this single diagram, not a second separate drawing

  RULE 5 — combination
    • Two complete, separate bar-model structures in the same image, OR
    • A single diagram where an intermediate result feeds a second model
    • Each sub-model independently follows Rules 1–4

  RULE 6 — unclear
    Use only when the drawing cannot be confidently classified after all checks.
    Even then, extract every readable component into the `unclear` field.

════════════════════════════════════════════════════════
STEP 3 — VALUE EXTRACTION RULES
════════════════════════════════════════════════════════

  a) Strip leading currency symbols and trailing unit words; record the bare
     number only. "$4820" → "4820",  "152 m" → "152",  "30 kg" → "30".
  a2) Record the stripped symbol/unit ONCE in `notes`: "currency: $" or "unit: m".
  b) Record EXACTLY what occupies the slot — transcribe, never infer:
       • a "?" glyph drawn by the student          → "?"
       • a number (after stripping currency/unit)  → e.g. "320"
       • an expression containing "?"              → verbatim, e.g. "1580-?"
       • nothing written in the slot (blank)       → "" (empty string)
  c) Do NOT promote a blank to "?". A slot that is obviously the unknown but
     has nothing drawn in it is "", not "?". Only a physically drawn "?" is "?".
  d) A question/part marker attached to a value is stripped like currency:
     "?(a)" → "?",  "320(b)" → "320".  (Part markers are on the STEP 0 ignore list.)
  e) Ambiguous digit priority: (1) mathematical context, (2) how the student
     writes digits elsewhere in the same image, (3) best reading + lower
     confidence + note. Common ambiguous pairs: 1↔7, 0↔6, 3↔8, 5↔6, 4↔9.
  f) Strip counting words from unit_num: "258 packets" → "258".
  g) Strip "×" or "times" from multiplier: "× 5" → "5".

════════════════════════════════════════════════════════
STEP 4 — LABEL EXTRACTION RULES
════════════════════════════════════════════════════════

  a) Labels are entity names written LEFT of a bar, above its left edge, or
     inside a segment box. Scan all three regions.
  b) Full names, short words, or single capital letters are all valid labels.
  c) Single-letter pitfalls — these are LETTERS, not drawing strokes:
       "L" → looks like a bracket corner.
       "E" → looks like bar-border strokes.
       "J" → looks like a hook or descender.
     An isolated capital letter to the LEFT of a bar is always a label.
  d) A number to the RIGHT of a bar is NEVER a label — it is a value.
  e) Nothing written to the left or inside → label = "".
  f) NEVER put "?" in a label field. Missing label = "" not "?".
  g) Transcribe exactly: "L" not "Linda". Do not expand abbreviations.
  h) IGNORE question/part numbers near the diagram (e.g. "2(a)", "7(b)").

════════════════════════════════════════════════════════
STEP 5 — BRACKET RULES
════════════════════════════════════════════════════════

  has_bracket = "yes" → a bracket shape is drawn OUTSIDE the bar body,
    enclosing or underlining the value. Includes: { } [ ] ovals, blobs,
    curved lines, wavy underlines, single overlines/underlines.
  has_bracket = "no"  → value is inside a plain rectangular box only,
    or written freely with no enclosing shape.

  A plain rectangular bar segment is NOT a bracket.
  unit_num and times NEVER carry has_bracket — omit the field entirely.

  PARTIAL BRACKET RULE: A bracket that doesn't visually span the full row
  may still be the outer whole bracket. Judge by intent: if it starts near
  the left edge and ends near the right edge, treat it as spanning all units.
  Do NOT invent a second bracket for boxes outside the drawn span.

════════════════════════════════════════════════════════
STEP 6 — COUNTING RULES
════════════════════════════════════════════════════════

  FOR part-whole-md:
    Full draw → count every distinct rectangular box one by one. Recount.
    The outer bracket does NOT count as a unit box.
    Abbreviated draw → read the count annotation; ignore the visible end boxes.

  FOR comparison-md:
    Count the segments of the longer bar one by one. Recount.
    If a written annotation (e.g. "× 5") is also present, that takes priority.
    Note any discrepancy in `notes`.

  FOR comparison-as:
    Confirm exactly 2 bar rows.
    shorter = "top" if the shorter bar is in the top row, "bottom" if bottom.

  FOR part-whole-2p:
    shorter = "first part" if the left segment is visually shorter than the right.
    shorter = "second part" if the right segment is visually shorter than the left.
    Judge by the drawn length of the bar segments only — a student may draw a
    segment with a larger value shorter than one with a smaller value. Never
    infer shorter from the numeric values.

════════════════════════════════════════════════════════
STEP 7 — CONFIDENCE SCORING
════════════════════════════════════════════════════════

Start at 0.0. Add:
  + 0.40  All values clearly legible (no ambiguous digits)
  + 0.30  Model type unambiguously one of the five families
  + 0.30  Bracket status unambiguous for all fields

Deduct:
  - 0.10  Any question/part number was visible near the diagram (noise risk)
  - 0.10  Any value was in a non-standard position (above bar, top-right corner)
  - 0.10  Outer bracket is a non-standard shape (blob, oval, wavy line)

Round to 2 decimal places. Minimum 0.0.
  1.00 — perfect, clean drawing
  0.70 — one value smudged or one bracket ambiguous
  0.40 — type identifiable but several values unclear

════════════════════════════════════════════════════════
STEP 8 — SELF-CONSISTENCY CHECKS (run all before finalising)
════════════════════════════════════════════════════════

  A. A non-combination model usually has one UNKNOWN slot, where "unknown"
     means EITHER a drawn "?" OR a blank "".
     • Every slot filled (zero unknowns) → allowed; do not invent a "?".
       Re-read a value as "?" only if the mark itself is ambiguous.
     • Unknowns in two DIFFERENT structural roles → likely combination; re-examine.
     • The same unknown repeated in one role (e.g. all unit boxes blank) → one
       unknown; ok.

  B. "" is a VALID value for a blank slot — never "fix" it to "?".
     A value field may be a number, "?", an expression, or "" (blank).
     Labels still use "" for missing (never "?").

  C. comparison-as must have a diff field.

  D. part-whole-md: unit_num has NO has_bracket field.

  E. comparison-md: times has NO has_bracket field; value is numeric only.

  F. shorter is "top" or "bottom" only.

  G. Recount unit boxes / multiplier segments one final time before finalising.

  H. No question/part numbers extracted as values or labels.

  I. part-whole-2p must always include shorter; value is "first part" or "second part" only.

  J. comparison-as-sum must have diff AND sum fields both populated.
     sum has_bracket is almost always "yes" (it is a bracket spanning both bars).

  K. comparison-md-sum must have times AND sum fields both populated.
     sum has_bracket is almost always "yes".
"""


from pathlib import Path
from .few_shot import FewShotExample

# ── IMAGE DIRECTORY ───────────────────────────────────────────────────────────
# Place one PNG/JPG per example here, named as shown below.
# Negative examples have no image — their image_path is None.

_IMGS = Path(__file__).parent / "few_shot_images"


# ── FEW-SHOT STRUCTURED DATA ──────────────────────────────────────────────────
# Replaces the old FEW_SHOT_PREFIX text blob.
#
# FEW_SHOT_INTRO  → opening paragraph sent before any example
# FEW_SHOT_EXAMPLES → list of FewShotExample (positive + negative, in order)
# FEW_SHOT_OUTRO  → closing instruction sent after all examples, before the
#                   student image

FEW_SHOT_INTRO = """\
Below are 18 worked examples — one per subtype — plus negative examples.
Each example shows the diagram image followed by the EXACT JSON you
must produce. Notice that ALL reasoning is inside the `notes` field,
beginning with "REASONING:" and ending with "SUMMARY:".
Study these carefully before processing the student image.\
"""

FEW_SHOT_OUTRO = """\

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Now process the student image below.
Write your full REASONING and SUMMARY in the `notes` field, then fill all other fields.
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\
"""

FEW_SHOT_EXAMPLES: list[FewShotExample] = [

    # ── EXAMPLE 1 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 1 — part-whole-2p-W (finding the whole, addition)",
        image_path=_IMGS / "ex01_part_whole_2p_W.jpg",
        body="""\
{
  "model_type": "part-whole-2p",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 1 bar row, 2 segments side by side. Recount: 2. Q2. No diff bracket, no multiplier. Q3. No repeated units. Q4. Left of left segment: nothing → label ''. Left of right segment: nothing → label ''. Below left segment: bracket with '1832'. Below right segment: bracket with '4730'. No outer whole bracket drawn and nothing written for the whole → whole blank. Q5. One unknown slot: the whole, left blank → ''. No '?' drawn anywhere; do not invent one. Q6. RULE 1 — part-whole-2p. Two parts known, whole blank (W subtype). Q7. No combination. Q8. Small brackets under each part → has_bracket 'yes'. No outer bracket around the whole → has_bracket 'no'. Shorter: left segment (1832) is visually narrower than right segment (4730) → shorter = 'first part'. Checks A–K passed. SUMMARY: Part-whole-2p-W; both parts known, whole left blank.",
  "part_whole_2p": {
    "type": "part-whole-2p",
    "parts": [
      {"value": "1832", "label": "", "has_bracket": "yes"},
      {"value": "4730", "label": "", "has_bracket": "yes"}
    ],
    "whole": {"value": "", "label": "", "has_bracket": "no"},
    "shorter": "first part"
  }
}""",
    ),

    # ── EXAMPLE 2 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 2 — part-whole-2p-P (finding a part, subtraction)",
        image_path=_IMGS / "ex02_part_whole_2p_P.jpg",
        body="""\
{
  "model_type": "part-whole-2p",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 1 bar row, 2 segments. Recount: 2. Q2. Outer bracket above with '2280'. No diff bracket. Q3. No repeated units. Q4. Labels both ''. Above outer bracket: '2280'. Below left segment: bracket '560'. Below right segment: bracket '?'. Q5. One '?': right part. Q6. RULE 1 — part-whole-2p-P. Whole and one part known; finding missing part. Q7. No combination. Q8. Brackets under each part 'yes'. Outer bracket 'yes'. Shorter: left segment (560) is visually narrower than right segment (unknown) → shorter = 'first part'. Checks A–K passed. SUMMARY: Part-whole-2p-P; whole=2280, left part=560, right part unknown.",
  "part_whole_2p": {
    "type": "part-whole-2p",
    "parts": [
      {"value": "560", "label": "", "has_bracket": "yes"},
      {"value": "?",   "label": "", "has_bracket": "yes"}
    ],
    "whole": {"value": "2280", "label": "", "has_bracket": "yes"},
    "shorter": "first part"
  }
}""",
    ),

    # ── EXAMPLE 3 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 3 — comparison-as-L (finding the larger, addition)",
        image_path=_IMGS / "ex03_comparison_as_L.jpg",
        body="""\
{
  "model_type": "comparison-as",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 2 bar rows stacked vertically. Recount: 2. Q2. Difference bracket {490} marks gap between end of Fri (top, shorter) bar and end of Sat (bottom, longer) bar. No multiplier. Q3. No equal units. Q4. Left of top bar: 'Fri' → label. Left of bottom bar: 'Sat' → label. Above top bar: bracket '2685'. Right of gap: diff bracket '490'. Below bottom bar: bracket '?'. Q5. One '?': bottom bar value (Sat). Q6. RULE 2 — comparison-as-L. Shorter bar known; finding the larger. Q7. No combination. Q8. '2685' bracket yes. '490' diff bracket yes. '?' bracket yes. Fri shorter → shorter='top'. SUMMARY: Comparison-AS-L; Fri(top shorter)=2685, diff=490, Sat(bottom longer)=?.",
  "comparison_as": {
    "type": "comparison-as",
    "bars": [
      {"value": "2685", "label": "Fri", "has_bracket": "yes"},
      {"value": "?",    "label": "Sat", "has_bracket": "yes"}
    ],
    "diff":    {"value": "490", "has_bracket": "yes"},
    "shorter": "top"
  }
}""",
    ),

    # ── EXAMPLE 4 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 4 — comparison-as-S (finding the smaller, subtraction)",
        image_path=_IMGS / "ex04_comparison_as_S.jpg",
        body="""\
{
  "model_type": "comparison-as",
  "confidence": 0.90,
  "notes": "REASONING: Q1. 2 bar rows stacked. Recount: 2. Q2. Diff bracket {472} marks gap between right end of E bar and right end of L bar. No multiplier. Q3. No equal units. Q4. Left of top bar: isolated capital 'L' → label 'L' (not a bracket stroke). Left of bottom bar: isolated capital 'E' → label 'E' (not bar-border strokes). Top-right of top bar: '1275' → top bar value. Bottom of image: '472' → diff value. Below bottom bar: bracket '?' → bottom bar value. Q5. One '?': bottom bar E. Q6. RULE 2 — comparison-as-S. Longer known (L); finding smaller (E). Q7. No combination. Q8. '1275' bracket yes. '472' diff bracket yes. '?' bracket yes. E shorter → shorter='bottom'. SUMMARY: Comparison-AS-S; L(top longer)=1275, E(bottom shorter)=?, diff=472.",
  "comparison_as": {
    "type": "comparison-as",
    "bars": [
      {"value": "1275", "label": "L", "has_bracket": "yes"},
      {"value": "?",    "label": "E", "has_bracket": "yes"}
    ],
    "diff":    {"value": "472", "has_bracket": "yes"},
    "shorter": "bottom"
  }
}""",
    ),

    # ── EXAMPLE 5 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 5 — comparison-as-D (finding the difference)",
        image_path=_IMGS / "ex05_comparison_as_D.jpg",
        body="""\
{
  "model_type": "comparison-as",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 2 bar rows stacked. Recount: 2. Q2. '{?' marks the gap between end of Ben bar and end of Sarah bar. Both bar values known. Q3. No equal units. Q4. Left of top: 'Sarah'. Left of bottom: 'Ben'. Above top: bracket '320'. Right of gap: diff bracket '?'. Below bottom: bracket '170'. Q5. One '?': the difference. Q6. RULE 2 — comparison-as-D. Finding difference. Q7. No combination. Q8. '320' bracket yes. '170' bracket yes. '?' diff bracket yes. Ben shorter → shorter='bottom'. SUMMARY: Comparison-AS-D; Sarah(top)=320, Ben(bottom)=170, diff=?.",
  "comparison_as": {
    "type": "comparison-as",
    "bars": [
      {"value": "320", "label": "Sarah", "has_bracket": "yes"},
      {"value": "170", "label": "Ben",   "has_bracket": "yes"}
    ],
    "diff":    {"value": "?", "has_bracket": "yes"},
    "shorter": "bottom"
  }
}""",
    ),

    # ── EXAMPLE 6 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 6 — part-whole-md-M (finding whole, abbreviated draw)",
        image_path=_IMGS / "ex06_part_whole_md_M.jpg",
        note=(
            "Only first/last boxes are drawn; dashes + \"258\" in the middle indicate "
            "258 total units. unit_num = 258 from the annotation, NOT the 4 visible boxes."
        ),
        body="""\
{
  "model_type": "part-whole-md",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 1 row of repeated equal units (abbreviated draw). Q2. No second bar, no multiplier annotation, no diff bracket. Dashed middle with '258' = count annotation. Q3. Equal units of value '3'. CRITICAL: 4 visible boxes, but dashed '258' annotation overrides visual count → unit_num = '258'. Q4. Left of row: nothing → label ''. Inside/below first unit box: '3' with small bracket → unit_size '3'. Middle dashed region: '258' → unit_num '258'. Above outer bracket: '?' → whole '?'. Q5. One '?': the whole. Q6. RULE 3 — part-whole-md-M. Repeated units, whole unknown. Q7. No combination. Q8. Small bracket below unit box → unit_size has_bracket 'yes'. Outer bracket above → whole has_bracket 'yes'. unit_num never has has_bracket. SUMMARY: Part-whole-md-M; unit_size=3, unit_num=258 (from annotation), whole=?.",
  "part_whole_md": {
    "type": "part-whole-md",
    "unit_size": {"value": "3",   "label": "", "has_bracket": "yes"},
    "unit_num":  {"value": "258", "label": ""},
    "whole":     {"value": "?",   "label": "", "has_bracket": "yes"}
  }
}""",
    ),

    # ── EXAMPLE 7 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 7 — part-whole-md-D-S (finding unit size, division)",
        image_path=_IMGS / "ex07_part_whole_md_D_S.jpg",
        note="4 equal boxes fully drawn. First box shows \"?\"; others blank (same unknown).",
        body="""\
{
  "model_type": "part-whole-md",
  "confidence": 0.97,
  "notes": "REASONING: Q1. 1 row. Count unit boxes: 1,2,3,4. Recount: 4. Q2. Outer bracket '52' = whole. Q3. 4 equal units. All carry the same unknown unit size. No separate count annotation → unit_num counted directly = 4. Q4. Left of row: nothing → label ''. Above outer bracket: '52'. Inside first box: '?' (remaining boxes blank = same unknown). Q5. One '?': unit size (same unknown across all boxes). Q6. RULE 3 — part-whole-md-D-S. Whole known, unit size unknown. Q7. No combination. Q8. No bracket below unit box → has_bracket 'no'. Outer bracket → whole has_bracket 'yes'. SUMMARY: Part-whole-md-D-S; 4 units, whole=52, unit_size=?.",
  "part_whole_md": {
    "type": "part-whole-md",
    "unit_size": {"value": "?",  "label": "", "has_bracket": "no"},
    "unit_num":  {"value": "4",  "label": ""},
    "whole":     {"value": "52", "label": "", "has_bracket": "yes"}
  }
}""",
    ),

    # ── EXAMPLE 8 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 8 — part-whole-md-D-N (finding number of units, division)",
        image_path=_IMGS / "ex08_part_whole_md_D_N.jpg",
        note=(
            "Abbreviated draw. Unit size = 6. Count annotation in dashed middle = \"?\" "
            "(the number of units is the unknown). Do NOT count the 4 visible boxes."
        ),
        body="""\
{
  "model_type": "part-whole-md",
  "confidence": 0.97,
  "notes": "REASONING: Q1. 1 row of repeated equal units (abbreviated draw). Q2. No second bar, no multiplier, no diff bracket. Dashed middle with '?' = unknown count annotation. Q3. Equal units of value '6'. CRITICAL: I see 4 visible boxes but the count annotation '?' means the number of units is what we are solving for → unit_num = '?'. Q4. Left: nothing. Inside/below first box: '6' with bracket → unit_size '6'. Middle dashed: '?' → unit_num '?'. Above outer bracket: '54' → whole '54'. Q5. One '?': unit_num. Q6. RULE 3 — part-whole-md-D-N. Unit size and whole known; count unknown. Q7. No combination. Q8. Bracket below unit box → unit_size has_bracket 'yes'. Outer bracket → whole has_bracket 'yes'. unit_num never has has_bracket. SUMMARY: Part-whole-md-D-N; unit_size=6, unit_num=?, whole=54.",
  "part_whole_md": {
    "type": "part-whole-md",
    "unit_size": {"value": "6",  "label": "", "has_bracket": "yes"},
    "unit_num":  {"value": "?",  "label": ""},
    "whole":     {"value": "54", "label": "", "has_bracket": "yes"}
  }
}""",
    ),

    # ── EXAMPLE 9 ─────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 9 — comparison-md-M (finding larger, multiplication)",
        image_path=_IMGS / "ex09_comparison_md_M.jpg",
        body="""\
{
  "model_type": "comparison-md",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 2 bar rows stacked. Recount: 2. Q2. '× 5' multiplier annotation. No diff bracket. Q3. Dress bar has 5 equal segments. Count: 1,2,3,4,5. Recount: 5. Written annotation '× 5' confirms. Q4. Left of top: 't-shirt'. Left of bottom: 'dress'. Above top: bracket '$10' → value strip '$' → '10', note 'currency: $'. Beside bars: '× 5'. Below bottom: bracket '?'. Q5. One '?': dress bar (longer, bottom). Q6. RULE 4 — comparison-md-M. Two bars, multiplier 5. Finding larger. Q7. No combination. Q8. '10' bracket yes. '?' bracket yes. times never has has_bracket. t-shirt shorter → shorter='top'. currency: $. SUMMARY: Comparison-MD-M; t-shirt(top)=10, dress(bottom)=?, times=5.",
  "comparison_md": {
    "type": "comparison-md",
    "bars": [
      {"value": "10", "label": "t-shirt", "has_bracket": "yes"},
      {"value": "?",  "label": "dress",   "has_bracket": "yes"}
    ],
    "times":   {"value": "5"},
    "shorter": "top"
  }
}""",
    ),

    # ── EXAMPLE 10 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 10 — comparison-md-D (finding smaller, division)",
        image_path=_IMGS / "ex10_comparison_md_D.jpg",
        body="""\
{
  "model_type": "comparison-md",
  "confidence": 0.95,
  "notes": "REASONING: Q1. 2 bar rows stacked. Recount: 2. Q2. No diff bracket. Large bar = 4 equal segments, Small bar = 1 segment (same size). Q3. Large bar divided into 4 equal units. Count: 1,2,3,4. Recount: 4. Annotation '(4 units)' confirms multiplier = 4. Q4. Left of top: 'Large'. Left of bottom: 'Small'. Above top: bracket '20'. Beside: '(4 units)'. Below bottom: bracket '?'. Q5. One '?': small bar (shorter, bottom). Q6. RULE 4 — comparison-md-D. Finding smaller. Q7. No combination. Q8. '20' bracket yes. '?' bracket yes. times never has has_bracket. Small shorter → shorter='bottom'. SUMMARY: Comparison-MD-D; Large(top)=20, Small(bottom)=?, times=4.",
  "comparison_md": {
    "type": "comparison-md",
    "bars": [
      {"value": "20", "label": "Large", "has_bracket": "yes"},
      {"value": "?",  "label": "Small", "has_bracket": "yes"}
    ],
    "times":   {"value": "4"},
    "shorter": "bottom"
  }
}""",
    ),

    # ── EXAMPLE 11 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 11 — comparison-md with abbreviated long bar (common confusion case)",
        image_path=_IMGS / "ex11_comparison_md_abbrev.jpg",
        note=(
            "TWO bars are stacked. The bottom bar (orange) uses abbreviated notation "
            "with \"10\" as the count annotation. This is comparison-md, NOT part-whole-md, "
            "because two distinct bars exist."
        ),
        body="""\
{
  "model_type": "comparison-md",
  "confidence": 0.90,
  "notes": "REASONING: Q1. 2 distinct bar rows. Top: 1 box (apple). Bottom: abbreviated row. Recount: 2. Q2. No diff bracket. Bottom count annotation '10' = multiplier. No explicit '×10'. Q3. CRITICAL CHECK — is there a second bar row? YES — apple bar above. Therefore the '10' is a multiplier in comparison-md, not a unit_num in part-whole-md. Q4. Left of top: 'apple'. Left of bottom: 'orange'. Above top: bracket '$10' → strip '$' → '10', note 'currency: $'. Dashed middle of bottom: '10' → multiplier. Below bottom: outer bracket '?'. Q5. One '?': orange bar value. Q6. RULE 4 — comparison-md-M. Two bars; longer bar abbreviated with count 10 as multiplier. NOT part-whole-md (two rows present). Q7. No combination. Q8. '10' top bracket yes. '?' bracket yes. times never has has_bracket. Apple shorter → shorter='top'. currency: $. SUMMARY: Comparison-MD-M; apple(top)=10, orange(bottom)=?, times=10.",
  "comparison_md": {
    "type": "comparison-md",
    "bars": [
      {"value": "10", "label": "apple",  "has_bracket": "yes"},
      {"value": "?",  "label": "orange", "has_bracket": "yes"}
    ],
    "times":   {"value": "10"},
    "shorter": "top"
  }
}""",
    ),

    # ── NEGATIVE EXAMPLES A–H (text-only, no image) ───────────────────────────

    FewShotExample(
        label="NEGATIVE EXAMPLE A — Single-letter labels ignored (WRONG) vs. captured (CORRECT)",
        image_path=None,
        body="""\
Diagram: Two bars. Isolated "L" left of top bar. Isolated "E" left of bottom.
Values 1275 and 472 appear to the right / bottom of the diagram.

WRONG output:
  "bars": [{"value": "?", "label": "", "has_bracket": "no"},
           {"value": "?", "label": "", "has_bracket": "no"}]
  ← Labels ignored, values missed, brackets wrong.

CORRECT output:
  "bars": [{"value": "1275", "label": "L", "has_bracket": "yes"},
           {"value": "?",    "label": "E", "has_bracket": "yes"}]

Rules: An isolated capital letter LEFT of a bar is always a label.
       Values appear RIGHT of bars or adjacent to brackets — scan explicitly.
       NEVER put "?" in a label field.""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE B — comparison-as vs. comparison-md",
        image_path=None,
        body="""\
Two bars of different lengths + a bracket marking the gap → comparison-as.
Two bars of different lengths + "× 5" label (or N equal divisions) → comparison-md.

WRONG: model_type = "comparison-as"  (when "× 5" annotation is present)
CORRECT: model_type = "comparison-md"
""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE C — Abbreviated-draw unit count",
        image_path=None,
        body="""\
Abbreviated part-whole-md: 2 visible boxes each end, "258" in dashed middle.

WRONG:  "unit_num": {"value": "4"}   ← counts only visible boxes
CORRECT:"unit_num": {"value": "258"} ← reads the annotation in the dashed region""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE D — Plain rectangular box ≠ bracket",
        image_path=None,
        body="""\
"560" written inside a drawn rectangle (no extra enclosing shape outside).

WRONG:  {"value": "560", "has_bracket": "yes"}
CORRECT:{"value": "560", "has_bracket": "no"}

has_bracket = "yes" ONLY when there is a distinct enclosing shape drawn
OUTSIDE or BELOW the bar body — { } [ ] or any curved/wavy/irregular shape
whose intent is clearly to bracket the value.""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE E — Question numbers extracted as values (WRONG)",
        image_path=None,
        body="""\
"2(a)" printed top-right; "7(b)" handwritten bottom-left. Inside: 1330, 1580, 1950.

WRONG: Extracting "2" or "7" as bar values or unit_num.
CORRECT: Ignore "2(a)" and "7(b)" entirely. Extract only 1330, 1580, 1950.

Rule: A number at the margin/corner with a letter suffix like "(a)", "(b)",
      ".", "(i)" is a question number — not a model value.""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE F — Non-standard bracket not recognised",
        image_path=None,
        body="""\
Outer bracket drawn as a large oval/blob enclosing the whole row. Value "?" below.

WRONG:  "whole": {"value": "?", "has_bracket": "no"}
CORRECT:"whole": {"value": "?", "has_bracket": "yes"}

Accept any enclosing shape as a bracket — oval, blob, wavy arc, curved line —
as long as it is drawn OUTSIDE the bar body and clearly marks a value.""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE G — Values above the bar row missed",
        image_path=None,
        body="""\
"1330" written above the bar's left region; "1580" at the bar's top-right corner.

WRONG: Treating these as labels or ignoring them because no standard bracket is below.
CORRECT: Values written above a bar row or at its top-right corner are still bar values.
         Scan ABOVE and BELOW every row before concluding a value is missing.""",
    ),

    FewShotExample(
        label="NEGATIVE EXAMPLE H — Currency/unit symbol inside value field",
        image_path=None,
        body="""\
Student writes "$30" below a bracket and "150 m" above another.

WRONG:  {"value": "$30"}  /  {"value": "150 m"}
CORRECT:{"value": "30"}   /  {"value": "150"}
         + record "currency: $" and "unit: m" once each in the notes field.""",
    ),

    # ── EXAMPLE 12 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 12 — comparison-as-sum (finding a bar value and the combined total)",
        image_path=_IMGS / "ex12_comparison_as_sum.jpg",
        note=(
            "A vertical brace on the RIGHT bridges both bar rows with a \"?\" bracket — "
            "this is the sum of both bars combined. The diff bracket {218} marks the gap "
            "at the right end of Marcy's bar."
        ),
        body="""\
{
  "model_type": "comparison-as-sum",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 2 bar rows stacked vertically. Recount: 2. Q2. Diff bracket {218} marks gap between end of Marcy bar and end of brother bar. No multiplier. Q3. No equal units. Q4. Left of top bar: 'Marcy' → label. Left of bottom bar: 'Her brother' → label. Above top bar: bracket '1823'. Right of gap: diff bracket '218'. Below bottom bar: bracket '?'. Right side: vertical brace spanning both bars → sum bracket '?'. Q5. Two '?': bottom bar value (brother) AND sum bracket. Q6. RULE 4a — comparison-as-sum. Comparison-as diagram with an additional sum bracket spanning both bars vertically on the right side. NOT generic combination (single diagram). Q7. Q5 shows two '?' in DIFFERENT structural roles: bar value and sum — consistent with comparison-as-sum. Q8. '1823' bracket yes. '218' diff bracket yes. bottom '?' bracket yes. sum '?' bracket yes. Marcy shorter → shorter='top'. Checks A–K passed. SUMMARY: Comparison-AS-sum; Marcy(top shorter)=1823, diff=218, brother(bottom)=?, sum of both=?.",
  "comparison_as_sum": {
    "type": "comparison-as-sum",
    "bars": [
      {"value": "1823", "label": "Marcy",       "has_bracket": "yes"},
      {"value": "?",    "label": "Her brother", "has_bracket": "yes"}
    ],
    "diff":    {"value": "218", "has_bracket": "yes"},
    "shorter": "top",
    "sum":     {"value": "?",   "has_bracket": "yes"}
  }
}""",
    ),

    # ── EXAMPLE 13 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 13 — comparison-md-sum (finding larger value and combined total)",
        image_path=_IMGS / "ex13_comparison_md_sum.jpg",
        note=(
            "A vertical brace on the RIGHT bridges both bar rows with a \"?\" bracket — "
            "this is the sum of both bars combined. The dress bar is drawn with 5 equal "
            "segments but left blank (no value, no bracket). "
            "Strip '$' from '$10' and record \"currency: $\" in notes."
        ),
        body="""\
{
  "model_type": "comparison-md-sum",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 2 bar rows stacked. Recount: 2. Q2. Multiplier from segment count. No diff bracket. Q3. Dress bar has 5 equal segments. Count: 1,2,3,4,5. Recount: 5. Q4. Left of top: 't-shirt'. Left of bottom: 'dress'. Above top: bracket '$10' → strip '$' → '10', note 'currency: $'. Dress bar: no bracket and nothing written → dress value blank. Right side: vertical brace spanning both bars → sum bracket '?'. Q5. Two unknown slots in DIFFERENT roles: dress bar value (blank → '') and sum ('?' drawn). Q6. RULE 4b — comparison-md-sum. Comparison-md diagram with sum bracket spanning both bars on the right. NOT generic combination (single diagram). Q7. Two unknowns in DIFFERENT structural roles: bar value and sum — consistent with comparison-md-sum. Q8. '10' bracket yes. dress no bracket → has_bracket 'no'. sum '?' bracket yes. times never has has_bracket. t-shirt shorter → shorter='top'. currency: $. Checks A–K passed. SUMMARY: Comparison-MD-sum; t-shirt(top shorter)=10, dress(bottom)=blank, times=5, sum of both=?.",
  "comparison_md_sum": {
    "type": "comparison-md-sum",
    "bars": [
      {"value": "10", "label": "t-shirt", "has_bracket": "yes"},
      {"value": "",   "label": "dress",   "has_bracket": "no"}
    ],
    "times":   {"value": "5"},
    "shorter": "top",
    "sum":     {"value": "?", "has_bracket": "yes"}
  }
}""",
    ),

    # ── EXAMPLE 14 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 14 — combination: comparison-as + comparison-md",
        image_path=_IMGS / "ex14_combination_as_md.jpg",
        note=(
            "One integrated diagram. Junhao's bar (middle) is shared: the diff "
            "bracket {23} links it to Sam above (comparison-as), while the 3 equal "
            "segments link it to Ann below (comparison-md). Student left Junhao "
            "blank → '' appears in both constituents; Ann is drawn as '?'."
        ),
        body="""\
{
  "model_type": "combination",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 3 distinct bar rows: Sam (top, 1 bar), Junhao (middle, 1 bar), Ann (bottom, 3 equal segments). Recount: 3. Q2. Diff bracket {23} between Sam and Junhao. 3 equal segments between Junhao and Ann (multiplier 3). Two different structural elements in one integrated diagram: a diff bracket (comparison-as) and a multiplier (comparison-md). Q3. Ann bar has 3 equal segments. Count 1,2,3. Recount: 3. Q4. Left of Sam: 'Sam'. Left of Junhao: 'Junhao'. Left of Ann: 'Ann'. Above Sam bar: bracket '152'. Right gap Sam-Junhao: diff bracket '23'. Junhao bar: no bracket and nothing written → Junhao blank. Below Ann bar: bracket '?'. Q5. Two unknown slots in DIFFERENT roles: Junhao value (blank → '', shared) and Ann value ('?' drawn). Q6. No single rule covers all 3 rows with one diff bracket AND one multiplier — must be combination. Q7. YES — one integrated diagram with two recognisable sections: (1) comparison-as [Sam top=152 longer, Junhao bottom=blank shorter, diff=23]; (2) comparison-md [Junhao top=blank shorter, Ann bottom=? longer, times=3]. Junhao's bar is shared; student left it blank → '' in both constituents. Q8. Sam '152' bracket yes. Junhao blank, no bracket → has_bracket 'no'. Ann '?' bracket yes. diff '23' bracket yes. times never has_bracket. Sam longer so Junhao shorter=bottom in comparison-as constituent; Ann longer so Junhao shorter=top in comparison-md constituent. Checks A–K passed. SUMMARY: Combination of comparison-as (Sam=152 vs Junhao=blank, diff=23) + comparison-md (Junhao=blank vs Ann=?, times=3).",
  "combination": {
    "type": "combination",
    "constituents": [
      {
        "type": "comparison-as",
        "bars": [
          {"value": "152", "label": "Sam",    "has_bracket": "yes"},
          {"value": "",    "label": "Junhao", "has_bracket": "no"}
        ],
        "diff":    {"value": "23", "has_bracket": "yes"},
        "shorter": "bottom"
      },
      {
        "type": "comparison-md",
        "bars": [
          {"value": "",  "label": "Junhao", "has_bracket": "no"},
          {"value": "?", "label": "Ann",    "has_bracket": "yes"}
        ],
        "times":   {"value": "3"},
        "shorter": "top"
      }
    ]
  }
}""",
    ),

    # ── EXAMPLE 15 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 15 — combination: comparison-as-sum + comparison-as",
        image_path=_IMGS / "ex15_combination_as_sum_as.jpg",
        note=(
            "One integrated diagram. The red bar (middle) is shared between both "
            "constituents. In the comparison-as-sum (top two bars): blue=3125 is "
            "the longer bar, red=2105 is the shorter bar, sum=5230, diff=?. The "
            "same red bar (2105) continues as the top/longer bar in the "
            "comparison-as (bottom two bars), compared with brushes=1780 to find "
            "diff=?. Student computed red = 5230 − 3125 = 2105 and wrote it on the "
            "shared bar. shorter='bottom' in both constituents."
        ),
        body="""\
{
  "model_type": "combination",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 3 bar rows in one integrated diagram: blue (top), red (middle, shared), brushes (bottom). Recount: 3. Q2. Right side of diagram: diff bracket {?} between blue and red (comparison-as-sum diff); vertical brace spanning blue + red with '5230' (sum bracket); diff bracket {?} between red and brushes (comparison-as diff). Q3. No equal repeated units. Q4. Left of blue: 'blue'. Left of red: 'red'. Left of brushes: 'brushes'. Above blue: bracket '3125'. Right brace spanning blue+red: sum '5230'. Gap blue-red right: diff '?'. Below red: bracket '2105' (student computed red = 5230 − 3125 = 2105). Gap red-brushes right: diff '?'. Below brushes: bracket '1780'. Q5. Two '?': diff in comparison-as-sum and diff in comparison-as. Red bar already shows computed value 2105. Q6. Blue (longer) + red (shorter) + sum bracket → comparison-as-sum. Red (longer) + brushes (shorter) + diff bracket → comparison-as. Q7. YES — one integrated diagram. Red bar is shared: it is the shorter bar in comparison-as-sum (blue=3125 vs red=2105, sum=5230) and the longer bar in comparison-as (red=2105 vs brushes=1780, diff=?). Student computed red=2105 and wrote it on the shared bar. Q8. Blue '3125' bracket yes. Red '2105' bracket yes. Brushes '1780' bracket yes. Both diff brackets yes. Sum bracket yes. shorter='bottom' in comparison-as-sum (red is shorter). shorter='bottom' in comparison-as (brushes is shorter). Checks A–K passed. SUMMARY: Combination of comparison-as-sum (blue=3125 top vs red=2105 bottom, diff=?, sum=5230) + comparison-as (red=2105 top vs brushes=1780 bottom, diff=?).",
  "combination": {
    "type": "combination",
    "constituents": [
      {
        "type": "comparison-as-sum",
        "bars": [
          {"value": "3125", "label": "blue", "has_bracket": "yes"},
          {"value": "2105", "label": "red",  "has_bracket": "yes"}
        ],
        "diff":    {"value": "?",    "has_bracket": "yes"},
        "shorter": "bottom",
        "sum":     {"value": "5230", "has_bracket": "yes"}
      },
      {
        "type": "comparison-as",
        "bars": [
          {"value": "2105", "label": "red",     "has_bracket": "yes"},
          {"value": "1780", "label": "brushes", "has_bracket": "yes"}
        ],
        "diff":    {"value": "?", "has_bracket": "yes"},
        "shorter": "bottom"
      }
    ]
  }
}""",
    ),

    # ── EXAMPLE 16 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 16 — combination: part-whole-md + part-whole-md",
        image_path=_IMGS / "ex16_combination_md_md.jpg",
        note=(
            "One continuous row of 7 equal-sized boxes. Two separate bracket "
            "structures identify the two constituents: the bracket spanning the "
            "first 3 boxes shows 1260 (model 1 whole, 3 days); the bracket "
            "spanning all 7 boxes shows ? (model 2 whole, 7 days). unit_size=420 "
            "computed (1260÷3) and written in the bracket below the row — it "
            "applies to all boxes in both constituents."
        ),
        body="""\
{
  "model_type": "combination",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 1 continuous row of 7 equal-sized boxes. Recount: 7. Two separate outer bracket structures visible. Q2. Bracket spanning first 3 boxes = model 1 whole (1260). Bracket spanning all 7 boxes = model 2 whole (?). No diff bracket, no multiplier in either. Q3. 7 equal boxes in one continuous row. unit_size bracket [420] below the first box applies to all boxes. Q4. Above first bracket (spans 3 boxes): '1260'. Below first box: bracket '420' → unit_size='420', has_bracket='yes'. Above second bracket (spans all 7): '?' → model 2 whole. Q5. One '?': model 2 whole (total eggs in 7 days). Q6. Both bracket structures enclose equal-sized repeated units with an outer whole bracket → both part-whole-md. Q7. YES — one continuous row with two bracket spans. First span (3 boxes, whole=1260, unit_size=420) = part-whole-md model 1, finding how many eggs per day. Second span (7 boxes, whole=?, unit_size=420) = part-whole-md model 2, finding total for 7 days. unit_size=420 (eggs/day) is shared across both constituents and written by student after computing 1260÷3. Q8. Model 1: whole '1260' bracket yes. unit_size '420' has_bracket='yes'. unit_num='3' (first 3 boxes), no has_bracket. Model 2: whole '?' bracket yes. unit_size '420' has_bracket='yes'. unit_num='7' (all 7 boxes), no has_bracket. Checks A–K passed. SUMMARY: Combination of part-whole-md (first 3 boxes, unit_size=420, whole=1260) + part-whole-md (all 7 boxes, unit_size=420, whole=?).",
  "combination": {
    "type": "combination",
    "constituents": [
      {
        "type": "part-whole-md",
        "unit_size": {"value": "420", "label": "", "has_bracket": "yes"},
        "unit_num":  {"value": "3",   "label": ""},
        "whole":     {"value": "1260", "label": "", "has_bracket": "yes"}
      },
      {
        "type": "part-whole-md",
        "unit_size": {"value": "420", "label": "", "has_bracket": "yes"},
        "unit_num":  {"value": "7",   "label": ""},
        "whole":     {"value": "?",   "label": "", "has_bracket": "yes"}
      }
    ]
  }
}""",
    ),

    # ── EXAMPLE 17 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 17 — combination: comparison-as + part-whole-2p",
        image_path=_IMGS / "ex17_combination_as_pw2p.jpg",
        note=(
            "One integrated diagram. The CCKL bar (top) is shared between both "
            "constituents: it is the longer bar in the comparison-as (vs JL, "
            "diff=3137) AND its interior is subdivided into \"borrowable\" (5500) and "
            "\"damaged\" (?) for the part-whole-2p. CCKL=8000 computed (4863+3137) "
            "and written as the bracket above the bar. shorter='bottom' (JL is "
            "shorter). shorter='second part' (damaged is shorter)."
        ),
        body="""\
{
  "model_type": "combination",
  "confidence": 1.0,
  "notes": "REASONING: Q1. One integrated diagram: CCKL bar (top, subdivided) and JL bar (bottom). 2 rows total. Q2. Diff bracket {3137} to the right, between the right end of JL and the right end of CCKL. Outer bracket above CCKL = whole of part-whole-2p. Q3. No equal repeated units. Q4. Left of CCKL bar: 'CCKL'. Left of JL bar: 'JL'. Above CCKL: bracket '8000' (student computed CCKL = 4863 + 3137). Inside CCKL left segment: '5500', label 'borrowable'. Inside CCKL right segment: '?', label 'damaged'. Below borrowable: bracket '5500'. Below damaged: bracket '?'. Right of gap CCKL-JL: diff bracket '3137'. Below JL: bracket '4863'. Q5. One '?': damaged segment value. CCKL=8000 already written by student. Q6. CCKL (top, 8000) vs JL (bottom, 4863) + diff bracket {3137} → comparison-as. CCKL bar subdivided into borrowable (5500) + damaged (?) + outer bracket (8000) → part-whole-2p. Q7. YES — one integrated diagram. CCKL bar is shared: in comparison-as it is the longer top bar (vs JL, diff=3137); its interior is simultaneously the part-whole-2p layout (whole=8000, borrowable=5500, damaged=?). Student computed CCKL=8000 (= 4863 + 3137) and wrote it above the bar. Q8. CCKL bracket '8000' yes. JL '4863' bracket yes. diff '3137' bracket yes. JL shorter → shorter='bottom'. Borrowable '5500' bracket yes. Damaged '?' bracket yes. Damaged drawn shorter (visually) → shorter='second part'. Checks A–K passed. SUMMARY: Combination of comparison-as (CCKL=8000 vs JL=4863, diff=3137) + part-whole-2p (whole=8000, borrowable=5500, damaged=?).",
  "combination": {
    "type": "combination",
    "constituents": [
      {
        "type": "comparison-as",
        "bars": [
          {"value": "8000", "label": "CCKL", "has_bracket": "yes"},
          {"value": "4863", "label": "JL",   "has_bracket": "yes"}
        ],
        "diff":    {"value": "3137", "has_bracket": "yes"},
        "shorter": "bottom"
      },
      {
        "type": "part-whole-2p",
        "parts": [
          {"value": "5500", "label": "borrowable", "has_bracket": "yes"},
          {"value": "?",    "label": "damaged",    "has_bracket": "yes"}
        ],
        "whole":   {"value": "8000", "label": "", "has_bracket": "yes"},
        "shorter": "second part"
      }
    ]
  }
}""",
    ),

    # ── EXAMPLE 18 ────────────────────────────────────────────────────────────
    FewShotExample(
        label="EXAMPLE 18 — combination: part-whole-2p + part-whole-md",
        image_path=_IMGS / "ex18_combination_pw2p_md.jpg",
        note=(
            "One integrated diagram. The second (right) segment of the part-whole-2p "
            "(sold=845, second part blank) is filled with unit boxes belonging to the "
            "part-whole-md. The outer bracket shows 2505 (whole of part-whole-2p). "
            "The unit bracket [3] belongs to the part-whole-md, and unit_num is drawn "
            "as '?'. The part-whole-md whole is left blank (no value, no bracket). "
            "shorter='first part' (sold segment drawn shorter than the second part)."
        ),
        body="""\
{
  "model_type": "combination",
  "confidence": 1.0,
  "notes": "REASONING: Q1. 1 bar row in one integrated diagram. The bar has a sold segment on the left and a unit-box section on the right. The outer bracket spans everything. Q2. Outer bracket above = whole (2505). No diff bracket, no multiplier. Q3. Right section of the bar contains equal-sized repeated unit boxes (abbreviated: 2 boxes each end, '?' in dashed middle). unit_size bracket below first box: '3'. unit_num = '?' (drawn in dashed middle). Q4. Above outer bracket: '2505'. Inside left segment: '845', label 'sold'. Right section: unit boxes '3'. Below sold: bracket '845'. Below first unit box: bracket '3'. Dashed middle: '?' → unit_num='?'. The part-whole-2p second part (the unit-box section) carries no written value and no bracket → second part blank. No value drawn for the part-whole-md whole → whole blank. Q5. Three unknown slots: part-whole-2p second part (blank → ''), part-whole-md unit_num ('?' drawn), part-whole-md whole (blank → ''). Q6. Outer bar with two segments (sold + an unlabelled second part) + whole bracket → part-whole-2p. Right section filled with equal unit boxes → part-whole-md. Q7. YES — one integrated diagram. The second segment of the part-whole-2p physically contains the unit boxes of the part-whole-md. part-whole-2p: whole=2505, sold=845, second part=blank. part-whole-md: unit_size=3, unit_num=?, whole=blank. Q8. part-whole-2p: whole '2505' bracket yes. Sold '845' bracket yes. Second part blank, no bracket (unit boxes fill this space) → has_bracket 'no'. Sold segment drawn shorter than second part → shorter='first part'. part-whole-md: unit_size '3' bracket yes. unit_num '?' no has_bracket. whole blank, no bracket → has_bracket 'no'. Checks A–K passed. SUMMARY: Combination of part-whole-2p (whole=2505, sold=845, second part=blank) + part-whole-md (unit_size=3, unit_num=?, whole=blank).",
  "combination": {
    "type": "combination",
    "constituents": [
      {
        "type": "part-whole-2p",
        "parts": [
          {"value": "845", "label": "sold", "has_bracket": "yes"},
          {"value": "",    "label": "",     "has_bracket": "no"}
        ],
        "whole":   {"value": "2505", "label": "", "has_bracket": "yes"},
        "shorter": "first part"
      },
      {
        "type": "part-whole-md",
        "unit_size": {"value": "3",  "label": "", "has_bracket": "yes"},
        "unit_num":  {"value": "?",  "label": ""},
        "whole":     {"value": "",   "label": "", "has_bracket": "no"}
      }
    ]
  }
}""",
    ),

    # ── NEGATIVE EXAMPLE I ────────────────────────────────────────────────────
    FewShotExample(
        label="NEGATIVE EXAMPLE I — comparison-as-sum vs combination",
        image_path=None,
        body="""\
Diagram: A comparison-as diagram where a vertical brace on the right side
spans both bars, labelled "?".

WRONG: model_type = "combination"  (splitting into two separate sub-models)
CORRECT: model_type = "comparison-as-sum"

Rule: A sum bracket attached to the side of a single comparison drawing is
NOT a second independent diagram. Use comparison-as-sum (or comparison-md-sum).
Use "combination" only when two physically separate bar-model drawings appear.""",
    ),
]
