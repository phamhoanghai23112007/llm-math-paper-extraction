"""
flags.py
────────
Confidence flagging.  For v1 the flag sources are the extraction-level
confidences plus the cover-page metadata confidence:

  MathModelExtraction.confidence       → one flag per model region
  Calculation.confidence (per item)    → one flag per low-confidence calc line
  AnswerExtraction.confidence          → one flag per answer region
  StudentMetadata.confidence           → one flag on the metadata panel

Detection (GridRegion) confidence is intentionally NOT flagged in v1 — it is
not persisted to result.json yet; it returns when boxes.json is added for the
spatial overlay.

A "flag" is a small JSON-friendly dict the frontend renders as a badge.
"""

from __future__ import annotations

from typing import Any

import config


def _flag(region_id: str, kind: str, field: str, confidence: float) -> dict[str, Any]:
    return {
        "region_id": region_id,
        "kind": kind,            # "model" | "calculation" | "answer" | "metadata"
        "field": field,         # JSON path to the offending confidence
        "confidence": confidence,
        "threshold": config.CONFIDENCE_THRESHOLD,
        "message": (
            f"Low confidence ({confidence:.2f} < {config.CONFIDENCE_THRESHOLD:.2f})"
        ),
    }


def model_flags(m, threshold: float) -> list[dict[str, Any]]:
    if m.confidence < threshold:
        return [_flag(m.region_id, "model", "confidence", m.confidence)]
    return []


def calculation_flags(c, threshold: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, calc in enumerate(c.calculations):
        if calc.confidence < threshold:
            out.append(
                _flag(c.region_id, "calculation", f"calculations[{i}].confidence", calc.confidence)
            )
    return out


def answer_flags(a, threshold: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    # Overall extraction confidence for the region.
    if a.confidence < threshold:
        out.append(_flag(a.region_id, "answer", "confidence", a.confidence))
    # Per-candidate confidence, mirroring calculation_flags. A crossed-out
    # candidate is not flagged — its low confidence is expected and not actionable.
    for i, ans in enumerate(getattr(a, "answers", []) or []):
        if getattr(ans, "is_crossed_out", False):
            continue
        if ans.confidence < threshold:
            out.append(
                _flag(a.region_id, "answer", f"answers[{i}].confidence", ans.confidence)
            )
    return out


def metadata_flags(md, threshold: float) -> list[dict[str, Any]]:
    if md is not None and md.confidence < threshold:
        return [_flag("metadata", "metadata", "confidence", md.confidence)]
    return []


def region_flags(region_id: str, region_type: str, extraction, threshold: float) -> list[dict[str, Any]]:
    """Flags for a single region's extraction (None → no flags)."""
    if extraction is None:
        return []
    if region_type == "model":
        return model_flags(extraction, threshold)
    if region_type == "calculation":
        return calculation_flags(extraction, threshold)
    if region_type == "answer":
        return answer_flags(extraction, threshold)
    return []


def problem_flags(pr, threshold: float) -> list[dict[str, Any]]:
    """All flags for one problem (used for the paper-level triage counts)."""
    out: list[dict[str, Any]] = []
    for m in pr.models:
        out += model_flags(m, threshold)
    for c in pr.calculations:
        out += calculation_flags(c, threshold)
    for a in pr.answers:
        out += answer_flags(a, threshold)
    return out
