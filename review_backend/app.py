"""
app.py
──────
FastAPI backend for the NIE extraction-review interface.

Goal: produce and store provider-neutral GROUND TRUTH for each paper, to later
evaluate multiple LLM extractions against.

Run:
  PROJECT_ROOT=/path/to/project \
  OUTPUT_ROOT=/path/to/output \
  uvicorn app:app --reload --port 8000

Reads are provider-scoped; writes go to the ground-truth tree.

  GET  /api/health
  GET  /api/providers
  GET  /api/providers/{provider}/papers
  GET  /api/providers/{provider}/papers/{paper}
  GET  /api/providers/{provider}/papers/{paper}/metadata
  GET  /api/providers/{provider}/papers/{paper}/problems/{pid}
  GET  /api/providers/{provider}/papers/{paper}/problems/{pid}/crop/{filename}
  PUT  /api/papers/{paper}/problems/{pid}/regions/{region_id}?source=<provider>
  PUT  /api/papers/{paper}/metadata?source=<provider>
  POST /api/papers/{paper}/export
  POST /api/process            (guarded; future process_pdf trigger)

Contract
  • "Source always wins": the form is ALWAYS seeded from the chosen provider;
    ground truth is never re-loaded into the form (write-only target).
  • First save to a problem seeds the whole source ProblemResult as a baseline,
    then applies the edited region on top.
  • Every save validates through the project's real Pydantic models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ValidationError, model_validator

import config
import flags
import store

_STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="MWP Extraction Review", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _validation_detail(exc: ValidationError) -> list[dict[str, Any]]:
    return [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]


class RegionCropBody(BaseModel):
    """Body for the box-save endpoint: a normalized [x0, y0, x1, y1] rectangle."""
    box_norm: list[float]

    @model_validator(mode="after")
    def _check(self) -> "RegionCropBody":
        b = self.box_norm
        if len(b) != 4:
            raise ValueError("box_norm must have exactly 4 values: [x0, y0, x1, y1]")
        if any(not (0.0 <= v <= 1.0) for v in b):
            raise ValueError("box_norm values must each be within [0, 1]")
        x0, y0, x1, y1 = b
        if (x1 - x0) < 0.005 or (y1 - y0) < 0.005:
            raise ValueError("box is too small or inverted (need x1 > x0 and y1 > y0)")
        return self


# ─────────────────────────────────────────────────────────────────────────────
# payload builders
# ─────────────────────────────────────────────────────────────────────────────

def _region_dict(provider, paper, pid, *, region_id, region_type, extraction_dump,
                 crop_name, in_gt, verified, fallback, missing, added, threshold,
                 box_norm=None, llm_box_norm=None, is_draft=False, crop_url=None):
    if crop_url is None:
        crop_url = (
            f"/api/providers/{provider}/papers/{paper}/problems/{pid}/crop/{crop_name}"
            if crop_name else None
        )
    return {
        "region_id": region_id,
        "region_type": region_type,
        "crop_url": crop_url,
        "box_norm": box_norm,           # effective box the editor seeds from
        "llm_box_norm": llm_box_norm,   # original LLM box, for a "reset" affordance
        "is_draft": is_draft,           # geometry saved but extraction not filled yet
        "extraction": extraction_dump,
        "flags": flags.region_flags(region_id, region_type, None, threshold) if extraction_dump is None
                 else _flags_for(region_id, region_type, extraction_dump, threshold),
        "fallback_match": fallback,
        "missing_extraction": missing,
        "verified": verified,
        "in_ground_truth": in_gt,
        "added": added,
    }


def _gt_crop_url(paper, pid, region_id) -> str:
    return f"/api/papers/{paper}/problems/{pid}/gt-crop/{region_id}.png"


def _gt_crop_exists(paper, pid, region_id) -> bool:
    try:
        return (store.gt_problem_dir(paper, pid) / f"{region_id}.png").exists()
    except (ValueError, OSError):
        return False


def _draft_region_dicts(paper, pid, exclude_ids, threshold) -> list[dict[str, Any]]:
    """
    Regions that have a saved box in GT but no extraction yet (reviewer drew a
    box before filling the form). Surfaced as draft cards so the crop is visible.
    """
    out: list[dict[str, Any]] = []
    for rid, entry in store.load_gt_geometry(paper, pid).items():
        if rid in exclude_ids:
            continue
        out.append(_region_dict(
            config.GROUND_TRUTH_DIRNAME, paper, pid,
            region_id=rid, region_type=store.region_type_of(rid),
            extraction_dump=None, crop_name=None,
            crop_url=(_gt_crop_url(paper, pid, rid) if _gt_crop_exists(paper, pid, rid) else None),
            box_norm=entry.get("box_norm"), is_draft=True,
            in_gt=True, verified=False, fallback=False, missing=True,
            added=True, threshold=threshold))
    return out


def _flags_for(region_id, region_type, dump, threshold):
    """Compute confidence flags from a plain dump (used when we only have the dict)."""
    out = []
    if region_type == "model":
        c = dump.get("confidence")
        if c is not None and c < threshold:
            out.append({"region_id": region_id, "kind": "model", "field": "confidence",
                        "confidence": c, "threshold": threshold,
                        "message": f"Low confidence ({c:.2f} < {threshold:.2f})"})
    elif region_type == "answer":
        c = dump.get("confidence")
        if c is not None and c < threshold:
            out.append({"region_id": region_id, "kind": "answer", "field": "confidence",
                        "confidence": c, "threshold": threshold,
                        "message": f"Low confidence ({c:.2f} < {threshold:.2f})"})
        for i, ans in enumerate(dump.get("answers", []) or []):
            if ans.get("is_crossed_out"):
                continue
            ac = ans.get("confidence")
            if ac is not None and ac < threshold:
                out.append({"region_id": region_id, "kind": "answer",
                            "field": f"answers[{i}].confidence", "confidence": ac,
                            "threshold": threshold,
                            "message": f"Low confidence ({ac:.2f} < {threshold:.2f})"})
    elif region_type == "calculation":
        for i, calc in enumerate(dump.get("calculations", []) or []):
            c = calc.get("confidence")
            if c is not None and c < threshold:
                out.append({"region_id": region_id, "kind": "calculation",
                            "field": f"calculations[{i}].confidence", "confidence": c,
                            "threshold": threshold,
                            "message": f"Low confidence ({c:.2f} < {threshold:.2f})"})
    return out


def _gt_problem_payload(paper: str, pid: int, t: float) -> dict[str, Any]:
    gt_pr, gt_prov = store.load_gt_problem(paper, pid)
    gt_geo = store.load_gt_geometry(paper, pid)
    # Borrow the LLM box from the provider this problem was seeded from, so GT
    # regions open with the detected box pre-filled (mirrors the model view).
    seeded_from = (gt_prov or {}).get("seeded_from")
    src_geo = store.load_source_geometry(seeded_from, paper, pid) if seeded_from else {}
    regions: list[dict[str, Any]] = []
    if gt_pr is not None:
        for rid, rtype, obj in store.gt_region_entries(gt_pr):
            has_png = _gt_crop_exists(paper, pid, rid)
            gt_box = (gt_geo.get(rid) or {}).get("box_norm")
            llm_box = (src_geo.get(rid) or {}).get("box_norm")
            regions.append(_region_dict(
                config.GROUND_TRUTH_DIRNAME, paper, pid,
                region_id=rid, region_type=rtype, extraction_dump=obj.model_dump(),
                crop_name=None,
                crop_url=(_gt_crop_url(paper, pid, rid) if has_png else None),
                box_norm=(gt_box or llm_box), llm_box_norm=llm_box,
                in_gt=True, verified=True, fallback=False, missing=False,
                added=("_added_" in rid), threshold=t))
    # Boxes drawn but not yet given an extraction.
    seen_ids = {r["region_id"] for r in regions}
    regions.extend(_draft_region_dicts(paper, pid, seen_ids, t))
    regions.sort(key=lambda r: (store.TYPE_ORDER.get(r["region_type"], 9), store.natural_key(r["region_id"])))

    page_name = store.problem_page_name(pid)
    page_prov = store.page_provider_for(paper, page_name)
    has_boxes = any(r.get("box_norm") for r in regions)
    # Prefer the clean full page; fall back to any model's annotated_page.png
    # (always present per problem) so the reviewer always sees the student's work.
    if page_prov:
        page_url = f"/api/providers/{page_prov}/papers/{paper}/page/{page_name}"
    else:
        ann_prov = store.annotated_page_provider_for(paper, pid)
        page_url = (f"/api/providers/{ann_prov}/papers/{paper}/problems/{pid}/crop/annotated_page.png"
                    if ann_prov else None)
    return {
        "provider": config.GROUND_TRUTH_DIRNAME,
        "view": "ground_truth",
        "paper": paper,
        "problem_id": pid,
        "detection_notes": gt_pr.detection_notes if gt_pr else None,
        "error": None,
        "confidence_threshold": t,
        "ground_truth_saved": gt_pr is not None,
        "ground_truth_seeded_from": seeded_from,
        "verified_regions": (gt_prov or {}).get("edited_regions", []),
        "page_url": page_url,
        "annotated_page_url": (
            f"/api/papers/{paper}/problems/{pid}/gt-annotated-page.png"
            if (page_prov and has_boxes) else None
        ),
        "seed_providers": store.list_providers(),
        "regions": regions,
    }


def _problem_payload(provider: str, paper: str, pid: int) -> dict[str, Any]:
    """Per-problem view. Branches on the ground-truth pseudo-provider."""
    t = config.CONFIDENCE_THRESHOLD
    if provider == config.GROUND_TRUTH_DIRNAME:
        return _gt_problem_payload(paper, pid, t)

    pr = store.load_source_problem(provider, paper, pid)
    crop_names = store.list_crops(provider, paper, pid)
    matches = store.match_crops(pr, crop_names)

    gt_pr, gt_prov = store.load_gt_problem(paper, pid)
    gt_ids = store.region_ids_of(gt_pr) if gt_pr else set()
    verified = set((gt_prov or {}).get("edited_regions", []))

    src_geo = store.load_source_geometry(provider, paper, pid)
    gt_geo = store.load_gt_geometry(paper, pid)

    regions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for m in matches:
        rid = m["region_id"]; seen.add(rid)
        ext = m["extraction"]
        dump = ext.model_dump() if ext is not None else None
        llm_box = (src_geo.get(rid) or {}).get("box_norm")
        gt_box = (gt_geo.get(rid) or {}).get("box_norm")
        # crop_url is left as the original LLM crop on purpose: the reviewer
        # compares against it while adjusting. The editor seeds from gt_box if
        # they have already saved an adjustment, else the LLM box.
        regions.append(_region_dict(
            provider, paper, pid, region_id=rid, region_type=m["region_type"],
            extraction_dump=dump, crop_name=m["crop_name"], in_gt=rid in gt_ids,
            verified=rid in verified, fallback=m["fallback_match"],
            missing=ext is None, added=False, threshold=t,
            box_norm=(gt_box or llm_box), llm_box_norm=llm_box))

    # GT-only added regions not present in this model's crops.
    if gt_pr is not None:
        for rid, rtype, obj in store.gt_region_entries(gt_pr):
            if rid in seen:
                continue
            seen.add(rid)
            has_png = _gt_crop_exists(paper, pid, rid)
            regions.append(_region_dict(
                provider, paper, pid, region_id=rid, region_type=rtype,
                extraction_dump=obj.model_dump(), crop_name=None,
                crop_url=(_gt_crop_url(paper, pid, rid) if has_png else None),
                box_norm=(gt_geo.get(rid) or {}).get("box_norm"),
                in_gt=True, verified=rid in verified, fallback=False, missing=False,
                added=True, threshold=t))

    # Boxes drawn in the GT view but not yet given an extraction.
    regions.extend(_draft_region_dicts(paper, pid, seen, t))

    regions.sort(key=lambda r: (store.TYPE_ORDER.get(r["region_type"], 9), store.natural_key(r["region_id"])))

    annotated = store.source_problem_dir(provider, paper, pid) / "annotated_page.png"
    page_name = store.problem_page_name(pid)
    return {
        "provider": provider,
        "view": "source",
        "paper": paper,
        "problem_id": pid,
        "detection_notes": pr.detection_notes,
        "error": pr.error,
        "confidence_threshold": t,
        "ground_truth_saved": gt_pr is not None,
        "ground_truth_seeded_from": (gt_prov or {}).get("seeded_from"),
        "verified_regions": sorted(verified),
        "page_url": (
            f"/api/providers/{provider}/papers/{paper}/page/{page_name}"
            if store.problem_page_exists(provider, paper, pid) else None
        ),
        "annotated_page_url": (
            f"/api/providers/{provider}/papers/{paper}/problems/{pid}/crop/annotated_page.png"
            if annotated.exists() else None
        ),
        "seed_providers": store.list_providers(),
        "regions": regions,
    }


def _gt_paper_payload(paper: str, t: float) -> dict[str, Any]:
    md, _ = store.load_gt_metadata(paper)
    cover_prov = store.page_provider_for(paper, store.COVER_PAGE_NAME)

    summaries: list[dict[str, Any]] = []
    total_low = 0
    for pid in store.all_problem_ids(paper):
        gt_pr, _ = store.load_gt_problem(paper, pid)
        if gt_pr is None:
            summaries.append({"problem_id": pid, "low_confidence_count": 0,
                              "crop_count": 0, "ground_truth_saved": False,
                              "verified_region_count": 0})
            continue
        pflags = flags.problem_flags(gt_pr, t)
        total_low += len(pflags)
        n = len(store.region_ids_of(gt_pr))
        summaries.append({"problem_id": pid, "low_confidence_count": len(pflags),
                          "crop_count": n, "ground_truth_saved": True,
                          "verified_region_count": n})

    return {
        "provider": config.GROUND_TRUTH_DIRNAME,
        "view": "ground_truth",
        "paper": paper,
        "header": None,
        "metadata": md.model_dump() if md else None,
        "metadata_flags": flags.metadata_flags(md, t),
        "confidence_threshold": t,
        "ground_truth_exists": store.gt_paper_exists(paper),
        "cover_page_url": (
            f"/api/providers/{cover_prov}/papers/{paper}/page/{store.COVER_PAGE_NAME}"
            if cover_prov else None
        ),
        "problems": summaries,
        "total_low_confidence": total_low + len(flags.metadata_flags(md, t)),
    }


def _metadata_payload(provider: str, paper: str) -> dict[str, Any]:
    is_gt = provider == config.GROUND_TRUTH_DIRNAME
    if is_gt:
        md, gt_prov = store.load_gt_metadata(paper)
    else:
        md = store.load_source_metadata(provider, paper)
        _, gt_prov = store.load_gt_metadata(paper)
    gt_md, _ = store.load_gt_metadata(paper)
    cover_prov = store.page_provider_for(paper, store.COVER_PAGE_NAME) if is_gt else provider
    cover_url = (
        f"/api/providers/{cover_prov}/papers/{paper}/page/{store.COVER_PAGE_NAME}"
        if cover_prov and store.cover_page_exists(cover_prov, paper) else None
    )
    return {
        "provider": provider,
        "paper": paper,
        "metadata": md.model_dump() if md else None,
        "flags": flags.metadata_flags(md, config.CONFIDENCE_THRESHOLD),
        "ground_truth_saved": gt_md is not None,
        "ground_truth_seeded_from": gt_prov.get("seeded_from") if gt_prov else None,
        "cover_page_url": cover_url,
    }


# ─────────────────────────────────────────────────────────────────────────────
# routes — read (provider-scoped)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/")
def index() -> FileResponse:
    return FileResponse(_STATIC_DIR / "index.html")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "output_root": str(config.OUTPUT_ROOT),
        "ground_truth_dir": config.GROUND_TRUTH_DIRNAME,
        "confidence_threshold": config.CONFIDENCE_THRESHOLD,
        "reviewer": config.REVIEWER_NAME,
    }


@app.get("/api/providers")
def get_providers() -> dict[str, Any]:
    gt = config.GROUND_TRUTH_DIRNAME
    return {
        "providers": store.list_providers() + [gt],
        "ground_truth": gt,
        "output_root": str(config.OUTPUT_ROOT),
    }


# ── Silver-GT review overlay (read-only) ─────────────────────────────────────
# Serves the cross-model audit flags (bucket, suggestion, the 3 models' readings)
# for one problem, produced by eval/make_silver_gt.py. The frontend uses it to
# highlight which regions of the gold-GT editor need a second look and to show
# the suggested value. Does not modify anything.

_SILVER_DIRNAME = "silver_gt"


def _safe_name(name: str) -> str:
    if not name or "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "invalid name")
    return name


@app.get("/api/silver/{paper}/problems/{pid}")
def get_silver_flags(paper: str, pid: int) -> dict[str, Any]:
    paper = _safe_name(paper)
    f = (config.OUTPUT_ROOT / _SILVER_DIRNAME / paper / "problems"
         / f"problem_{pid:03d}" / "_silver.json")
    if not f.exists():
        return {"paper": paper, "problem_id": pid, "n_flags": 0, "items": []}
    return json.loads(f.read_text(encoding="utf-8"))


@app.get("/api/silver/{paper}")
def get_silver_paper(paper: str) -> dict[str, Any]:
    """Per-paper flag counts, so the left rail can badge which problems need review."""
    paper = _safe_name(paper)
    base = config.OUTPUT_ROOT / _SILVER_DIRNAME / paper / "problems"
    out = []
    if base.is_dir():
        for d in sorted(base.iterdir()):
            sf = d / "_silver.json"
            if sf.exists():
                data = json.loads(sf.read_text(encoding="utf-8"))
                out.append({"problem_id": data.get("problem_id"),
                            "n_flags": data.get("n_flags", 0)})
    return {"paper": paper, "problems": out}


@app.get("/api/providers/{provider}/papers")
def get_papers(provider: str) -> dict[str, Any]:
    try:
        papers = store.list_papers(provider)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return {
        "provider": provider,
        "papers": [{"paper": p, "ground_truth_exists": store.gt_paper_exists(p)} for p in papers],
    }


@app.get("/api/providers/{provider}/papers/{paper}")
def get_paper(provider: str, paper: str) -> dict[str, Any]:
    t = config.CONFIDENCE_THRESHOLD
    if provider == config.GROUND_TRUTH_DIRNAME:
        return _gt_paper_payload(paper, t)

    try:
        store.source_paper_dir(provider, paper)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))

    md = store.load_source_metadata(provider, paper)

    summaries: list[dict[str, Any]] = []
    total_low = 0
    for pid in store.list_problem_ids(provider, paper):
        try:
            pr = store.load_source_problem(provider, paper, pid)
        except FileNotFoundError:
            summaries.append({
                "problem_id": pid, "error": "no_result_json",
                "low_confidence_count": 0, "crop_count": len(store.list_crops(provider, paper, pid)),
                "ground_truth_saved": store.gt_problem_status(paper, pid)["saved"],
            })
            continue
        pflags = flags.problem_flags(pr, t)
        total_low += len(pflags)
        gt = store.gt_problem_status(paper, pid)
        summaries.append({
            "problem_id": pid,
            "error": pr.error,
            "low_confidence_count": len(pflags),
            "crop_count": len(store.list_crops(provider, paper, pid)),
            "ground_truth_saved": gt["saved"],
            "verified_region_count": len(gt["verified_regions"]),
        })

    return {
        "provider": provider,
        "paper": paper,
        "header": store.load_paper_header(provider, paper),
        "metadata": md.model_dump() if md else None,
        "metadata_flags": flags.metadata_flags(md, t),
        "confidence_threshold": t,
        "ground_truth_exists": store.gt_paper_exists(paper),
        "cover_page_url": (
            f"/api/providers/{provider}/papers/{paper}/page/{store.COVER_PAGE_NAME}"
            if store.cover_page_exists(provider, paper) else None
        ),
        "problems": summaries,
        "total_low_confidence": total_low + len(flags.metadata_flags(md, t)),
    }


@app.get("/api/providers/{provider}/papers/{paper}/metadata")
def get_metadata(provider: str, paper: str) -> dict[str, Any]:
    if provider != config.GROUND_TRUTH_DIRNAME:
        try:
            store.source_paper_dir(provider, paper)
        except (ValueError, FileNotFoundError) as e:
            raise HTTPException(404, str(e))
    return _metadata_payload(provider, paper)


@app.get("/api/providers/{provider}/papers/{paper}/problems/{pid}")
def get_problem(provider: str, paper: str, pid: int) -> dict[str, Any]:
    try:
        return _problem_payload(provider, paper, pid)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))


@app.get("/api/providers/{provider}/papers/{paper}/problems/{pid}/crop/{filename}")
def get_crop(provider: str, paper: str, pid: int, filename: str) -> FileResponse:
    try:
        path = store.crop_path(provider, paper, pid, filename)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return FileResponse(path, media_type="image/png")


@app.get("/api/providers/{provider}/papers/{paper}/page/{filename}")
def get_page(provider: str, paper: str, filename: str) -> FileResponse:
    """Serve a full-page scan (cover page_000.png or a problem page_NNN.png)."""
    try:
        path = store.page_path(provider, paper, filename)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return FileResponse(path, media_type="image/png")


@app.get("/api/papers/{paper}/problems/{pid}/gt-crop/{filename}")
def get_gt_crop(paper: str, pid: int, filename: str) -> FileResponse:
    """Serve a baked ground-truth crop PNG (provider-neutral)."""
    try:
        path = store.gt_crop_path(paper, pid, filename)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return FileResponse(path, media_type="image/png")


@app.get("/api/papers/{paper}/problems/{pid}/gt-annotated-page.png")
def get_gt_annotated_page(paper: str, pid: int) -> Response:
    """Render the page with current ground-truth boxes drawn on it."""
    try:
        png = store.render_gt_annotated_png(paper, pid)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return Response(content=png, media_type="image/png")


# ─────────────────────────────────────────────────────────────────────────────
# routes — ground-truth read (provider-neutral, read-only)
# ─────────────────────────────────────────────────────────────────────────────

@app.get("/api/papers/{paper}/ground-truth/problems/{pid}")
def get_gt_problem(paper: str, pid: int) -> dict[str, Any]:
    try:
        pr, prov = store.load_gt_problem(paper, pid)
    except (ValueError, FileNotFoundError):
        pr, prov = None, None
    return {
        "paper": paper,
        "problem_id": pid,
        "exists": pr is not None,
        "problem": pr.model_dump() if pr else None,
        "provenance": prov,
    }


@app.get("/api/papers/{paper}/ground-truth/metadata")
def get_gt_metadata(paper: str) -> dict[str, Any]:
    try:
        md, prov = store.load_gt_metadata(paper)
    except (ValueError, FileNotFoundError):
        md, prov = None, None
    return {
        "paper": paper,
        "exists": md is not None,
        "metadata": md.model_dump() if md else None,
        "provenance": prov,
    }


# ─────────────────────────────────────────────────────────────────────────────
# routes — write (provider-neutral ground truth)
# ─────────────────────────────────────────────────────────────────────────────

@app.put("/api/papers/{paper}/problems/{pid}/regions/{region_id}")
def put_region(
    paper: str,
    pid: int,
    region_id: str,
    source: str = Query(..., description="provider whose output is being reviewed"),
    body: dict = Body(...),
) -> dict[str, Any]:
    try:
        store.save_region(paper, pid, region_id, body, source)
    except ValidationError as e:
        raise HTTPException(422, detail=_validation_detail(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    # Return the source-seeded view (display still follows the source) with the
    # just-saved region now marked verified.
    return _problem_payload(source, paper, pid)


@app.put("/api/papers/{paper}/problems/{pid}/regions/{region_id}/crop")
def put_region_crop(
    paper: str,
    pid: int,
    region_id: str,
    source: str = Query(..., description="provider being reviewed, or 'ground_truth'"),
    body: RegionCropBody = Body(...),
) -> dict[str, Any]:
    """
    Save an adjusted or newly-drawn crop box into ground truth.

    Writes _crops.json + bakes <region_id>.png. Does not touch the extraction or
    seed the baseline. Renders back the same view the editor is in.
    """
    try:
        store.save_gt_region_box(paper, pid, region_id, body.box_norm, source)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    try:
        return _problem_payload(source, paper, pid)
    except (ValueError, FileNotFoundError):
        return _gt_problem_payload(paper, pid, config.CONFIDENCE_THRESHOLD)


@app.delete("/api/papers/{paper}/problems/{pid}/regions/{region_id}")
def delete_region(
    paper: str,
    pid: int,
    region_id: str,
    view: str = Query("source", description="provider/view to render back after delete"),
) -> dict[str, Any]:
    try:
        store.delete_region(paper, pid, region_id)
    except KeyError:
        raise HTTPException(404, f"No region {region_id!r} in ground truth for problem {pid}")
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    try:
        return _problem_payload(view, paper, pid)
    except (ValueError, FileNotFoundError):
        return _problem_payload(config.GROUND_TRUTH_DIRNAME, paper, pid)


@app.post("/api/papers/{paper}/problems/{pid}/seed")
def seed_problem(
    paper: str,
    pid: int,
    source: str = Query(..., description="model provider to copy a baseline from"),
) -> dict[str, Any]:
    try:
        store.seed_problem(paper, pid, source)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return _problem_payload(config.GROUND_TRUTH_DIRNAME, paper, pid)


@app.put("/api/papers/{paper}/metadata")
def put_metadata(
    paper: str,
    source: str = Query(..., description="provider whose metadata is being reviewed"),
    body: dict = Body(...),
) -> dict[str, Any]:
    try:
        store.save_metadata(paper, body, source)
    except ValidationError as e:
        raise HTTPException(422, detail=_validation_detail(e))
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, str(e))
    return _metadata_payload(source, paper)


@app.post("/api/papers/{paper}/export")
def export_reviewed(paper: str) -> dict[str, Any]:
    try:
        return store.export_ground_truth(paper)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.post("/api/process")
def trigger_process() -> dict[str, Any]:
    """Future hook to run the extraction pipeline. Disabled in v1."""
    if not config.ENABLE_PROCESS_PDF:
        raise HTTPException(
            501,
            "process_pdf triggering is disabled. "
            "Set ENABLE_PROCESS_PDF=1 and wire up the lazy import to enable it.",
        )
    raise HTTPException(501, "Not implemented in v1.")
