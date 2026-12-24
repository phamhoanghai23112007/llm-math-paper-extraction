"""
store.py
────────
Filesystem layer for the review backend.

Folder layout
─────────────
  OUTPUT_ROOT/
  ├── <provider>/<paper>/            ← model outputs (READ-ONLY sources)
  │   ├── results.json
  │   ├── metadata.json
  │   └── problems/problem_NNN/
  │       ├── model_1.png, calculation_1.png, answer_1.png, …
  │       ├── annotated_page.png
  │       └── result.json            (ProblemResult)
  └── ground_truth/<paper>/          ← provider-neutral reviewed truth (WRITES)
      ├── results.json               (assembled on export)
      ├── metadata.json              (bare StudentMetadata)
      ├── _metadata_provenance.json
      └── problems/problem_NNN/
          ├── result.json            (bare ProblemResult)
          └── _provenance.json       (reviewer/timestamp/seeded_from/edited_regions)

Workflow (decision B — "source always wins")
─────────────────────────────────────────────
  • Reads ALWAYS come from the chosen <provider>; ground truth is never loaded
    back into the form.  Crops and region_ids come from that provider too.
  • The FIRST save to a problem copies that provider's WHOLE source ProblemResult
    into ground truth as a baseline, then applies the edited region on top.
    Later saves modify the existing ground-truth file.
  • Ground truth is stored as CLEAN bare models (no envelope) so it is directly
    usable for evaluation.  Provenance lives in sidecar _provenance.json files.
"""

from __future__ import annotations

import json
import io
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

import config
from models_bridge import (
    AnswerExtraction,
    CalculationExtraction,
    MathModelExtraction,
    ProblemResult,
    StudentMetadata,
)

_TYPE_MODEL = {
    "model": MathModelExtraction,
    "calculation": CalculationExtraction,
    "answer": AnswerExtraction,
}
TYPE_ORDER = {"model": 0, "calculation": 1, "answer": 2, "unknown": 9}

_IGNORE_CROP_NAMES = {"annotated_page.png"}
_IGNORE_CROP_PREFIXES = ("_grid_",)

_GT = config.GROUND_TRUTH_DIRNAME


# ─────────────────────────────────────────────────────────────────────────────
# small helpers
# ─────────────────────────────────────────────────────────────────────────────

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def natural_key(s: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def region_type_of(region_id: str) -> str:
    """
    Map a region id to its type, tolerating reviewer-added ids.

      'model_1'          → 'model'
      'calculation_2'    → 'calculation'
      'model_added_1'    → 'model'
      'answer_added_3'   → 'answer'
    """
    for t in _TYPE_MODEL:                       # model | calculation | answer
        if region_id == t or region_id.startswith(t + "_"):
            return t
    return "unknown"


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")


def _is_within(child: Path, parent: Path) -> bool:
    return parent == child or parent in child.parents


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(value, hi))


# ─────────────────────────────────────────────────────────────────────────────
# providers & source papers (READ)
# ─────────────────────────────────────────────────────────────────────────────

# Directories under OUTPUT_ROOT that are NOT model providers.
_RESERVED_DIRS = {_GT, "silver_gt"}


def list_providers() -> list[str]:
    if not config.OUTPUT_ROOT.exists():
        return []
    return sorted(
        c.name
        for c in config.OUTPUT_ROOT.iterdir()
        if c.is_dir() and c.name not in _RESERVED_DIRS
    )


def provider_dir(provider: str) -> Path:
    if provider == _GT:
        raise ValueError(f"{provider!r} is the ground-truth tree, not a model provider")
    d = (config.OUTPUT_ROOT / provider).resolve()
    if not _is_within(d, config.OUTPUT_ROOT) or config.OUTPUT_ROOT not in d.parents:
        raise ValueError(f"Invalid provider: {provider!r}")
    if not d.is_dir():
        raise FileNotFoundError(f"No such provider: {provider!r}")
    return d


def list_papers(provider: str) -> list[str]:
    if provider == _GT:
        return all_papers()
    pdir = provider_dir(provider)
    return sorted(
        c.name for c in pdir.iterdir() if c.is_dir() and (c / "problems").is_dir()
    )


def all_papers() -> list[str]:
    """Union of papers across every model provider, plus any GT-only papers."""
    s: set[str] = set()
    for prov in list_providers():
        try:
            pdir = provider_dir(prov)
        except (ValueError, FileNotFoundError):
            continue
        for c in pdir.iterdir():
            if c.is_dir() and (c / "problems").is_dir():
                s.add(c.name)
    gtp = gt_root()
    if gtp.exists():
        for c in gtp.iterdir():
            if c.is_dir() and (c / "problems").is_dir():
                s.add(c.name)
    return sorted(s)


def all_problem_ids(paper: str) -> list[int]:
    """Union of problem ids for a paper across all providers and ground truth."""
    ids: set[int] = set()
    for prov in list_providers():
        try:
            ids.update(list_problem_ids(prov, paper))
        except (ValueError, FileNotFoundError):
            continue
    try:
        base = gt_paper_dir(paper) / "problems"
    except ValueError:
        base = None
    if base and base.is_dir():
        for c in base.iterdir():
            if c.is_dir() and c.name.startswith("problem_"):
                try:
                    ids.add(int(c.name.split("_")[-1]))
                except ValueError:
                    continue
    return sorted(ids)


def page_provider_for(paper: str, page_name: str) -> str | None:
    """First model provider that has the given page image for this paper."""
    for prov in list_providers():
        try:
            if (_pages_dir(prov, paper) / page_name).is_file():
                return prov
        except (ValueError, FileNotFoundError):
            continue
    return None


def annotated_page_provider_for(paper: str, pid: int) -> str | None:
    """First model provider that has this problem's annotated_page.png.
    Used as a fallback page image when pages/page_NNN.png is unavailable —
    every problem folder is guaranteed to contain annotated_page.png."""
    for prov in list_providers():
        try:
            if (source_problem_dir(prov, paper, pid) / "annotated_page.png").is_file():
                return prov
        except (ValueError, FileNotFoundError):
            continue
    return None


def source_paper_dir(provider: str, paper: str) -> Path:
    base = provider_dir(provider)
    d = (base / paper).resolve()
    if base not in d.parents:
        raise ValueError(f"Invalid paper: {paper!r}")
    if not d.is_dir():
        raise FileNotFoundError(f"No such paper: {provider}/{paper}")
    return d


def source_problem_dir(provider: str, paper: str, problem_id: int) -> Path:
    d = source_paper_dir(provider, paper) / "problems" / f"problem_{problem_id:03d}"
    if not d.is_dir():
        raise FileNotFoundError(f"No such problem: {provider}/{paper}/{problem_id}")
    return d


def list_problem_ids(provider: str, paper: str) -> list[int]:
    base = source_paper_dir(provider, paper) / "problems"
    ids: list[int] = []
    if base.is_dir():
        for child in base.iterdir():
            if child.is_dir() and child.name.startswith("problem_"):
                try:
                    ids.append(int(child.name.split("_")[-1]))
                except ValueError:
                    continue
    return sorted(ids)


_HEADER_KEYS = (
    "pdf", "processed_at", "provider", "dpi",
    "grid_size", "max_page_workers", "max_region_workers",
)


def load_paper_header(provider: str, paper: str) -> dict | None:
    res = source_paper_dir(provider, paper) / "results.json"
    if not res.exists():
        return None
    try:
        data = _read_json(res)
    except (json.JSONDecodeError, OSError):
        return None
    return {k: data.get(k) for k in _HEADER_KEYS}


def load_source_problem(provider: str, paper: str, problem_id: int) -> ProblemResult:
    p = source_problem_dir(provider, paper, problem_id) / "result.json"
    if not p.exists():
        raise FileNotFoundError(f"No result.json for {provider}/{paper}/problem {problem_id}")
    return ProblemResult.model_validate(_read_json(p))


def load_source_metadata(provider: str, paper: str) -> StudentMetadata | None:
    pdir = source_paper_dir(provider, paper)
    m = pdir / "metadata.json"
    if m.exists():
        return StudentMetadata.model_validate(_read_json(m))
    res = pdir / "results.json"
    if res.exists():
        data = _read_json(res)
        if data.get("metadata"):
            return StudentMetadata.model_validate(data["metadata"])
    return None


# ─────────────────────────────────────────────────────────────────────────────
# crops (READ, provider-scoped)
# ─────────────────────────────────────────────────────────────────────────────

def list_crops(provider: str, paper: str, problem_id: int) -> list[str]:
    pdir = source_problem_dir(provider, paper, problem_id)
    names = [
        f.name
        for f in pdir.iterdir()
        if f.suffix.lower() == ".png"
        and f.name not in _IGNORE_CROP_NAMES
        and not any(f.name.startswith(p) for p in _IGNORE_CROP_PREFIXES)
    ]
    return sorted(names, key=natural_key)


def crop_path(provider: str, paper: str, problem_id: int, filename: str) -> Path:
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename")
    pdir = source_problem_dir(provider, paper, problem_id)
    p = (pdir / filename).resolve()
    if p.parent != pdir or p.suffix.lower() != ".png" or not p.is_file():
        raise FileNotFoundError(filename)
    return p


# ─────────────────────────────────────────────────────────────────────────────
# crop geometry (READ) — the pipeline's crops.json sidecar
# ─────────────────────────────────────────────────────────────────────────────

def source_geometry_path(provider: str, paper: str, problem_id: int) -> Path:
    return source_problem_dir(provider, paper, problem_id) / "crops.json"


def load_source_geometry(provider: str, paper: str, problem_id: int) -> dict[str, dict]:
    """
    region_id → geometry entry, read from the pipeline's crops.json.

    Returns {} when the sidecar is missing (e.g. outputs produced before this
    feature, or a provider whose problem wasn't reprocessed) so callers can
    degrade gracefully to "draw fresh".
    """
    try:
        p = source_geometry_path(provider, paper, problem_id)
    except (ValueError, FileNotFoundError):
        return {}
    if not p.exists():
        return {}
    try:
        data = _read_json(p)
    except (json.JSONDecodeError, OSError):
        return {}
    return data.get("regions", {}) or {}


def _pages_dir(provider: str, paper: str) -> Path:
    return source_paper_dir(provider, paper) / "pages"


def problem_page_name(pid: int) -> str:
    return f"page_{pid:03d}.png"


COVER_PAGE_NAME = "page_000.png"


def cover_page_exists(provider: str, paper: str) -> bool:
    return (_pages_dir(provider, paper) / COVER_PAGE_NAME).is_file()


def problem_page_exists(provider: str, paper: str, pid: int) -> bool:
    return (_pages_dir(provider, paper) / problem_page_name(pid)).is_file()


def page_path(provider: str, paper: str, filename: str) -> Path:
    """Resolve a full-page image under <provider>/<paper>/pages/ safely."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename")
    pdir = _pages_dir(provider, paper).resolve()
    p = (pdir / filename).resolve()
    if p.parent != pdir or p.suffix.lower() != ".png" or not p.is_file():
        raise FileNotFoundError(filename)
    return p


def match_crops(pr: ProblemResult, crop_names: list[str]) -> list[dict[str, Any]]:
    """Pair each crop with its extraction by region_id (gap-proof, order-proof)."""
    by_type = {"model": pr.models, "calculation": pr.calculations, "answer": pr.answers}

    crops_by_type: dict[str, list[str]] = defaultdict(list)
    for name in crop_names:
        stem = name[:-4] if name.lower().endswith(".png") else name
        crops_by_type[region_type_of(stem)].append(name)

    out: list[dict[str, Any]] = []
    for rtype, names in crops_by_type.items():
        names_sorted = sorted(names, key=natural_key)
        extractions = by_type.get(rtype, [])
        id_index = {e.region_id: e for e in extractions if getattr(e, "region_id", "")}
        use_fallback = (not id_index) and bool(extractions)

        for pos, name in enumerate(names_sorted):
            stem = name[:-4] if name.lower().endswith(".png") else name
            if id_index:
                ext, fb = id_index.get(stem), False
            elif use_fallback:
                ext = extractions[pos] if pos < len(extractions) else None
                fb = ext is not None
            else:
                ext, fb = None, False
            out.append({
                "region_id": stem,
                "region_type": rtype,
                "crop_name": name,
                "extraction": ext,
                "fallback_match": fb,
            })

    out.sort(key=lambda r: (TYPE_ORDER.get(r["region_type"], 9), natural_key(r["region_id"])))
    return out


# ─────────────────────────────────────────────────────────────────────────────
# ground truth (WRITE, provider-neutral)
# ─────────────────────────────────────────────────────────────────────────────

def gt_root() -> Path:
    return (config.OUTPUT_ROOT / _GT).resolve()


def gt_paper_dir(paper: str, create: bool = False) -> Path:
    d = (gt_root() / paper).resolve()
    if gt_root() not in d.parents:
        raise ValueError(f"Invalid paper: {paper!r}")
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def gt_problem_dir(paper: str, problem_id: int, create: bool = False) -> Path:
    d = gt_paper_dir(paper, create) / "problems" / f"problem_{problem_id:03d}"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def _gt_problem_path(paper: str, problem_id: int) -> Path:
    return gt_problem_dir(paper, problem_id) / "result.json"


def _gt_problem_prov_path(paper: str, problem_id: int) -> Path:
    return gt_problem_dir(paper, problem_id) / "_provenance.json"


def _gt_crops_path(paper: str, problem_id: int) -> Path:
    return gt_problem_dir(paper, problem_id) / "_crops.json"


def gt_crop_path(paper: str, problem_id: int, filename: str) -> Path:
    """Resolve a baked ground-truth crop PNG safely (mirrors crop_path)."""
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ValueError("Invalid filename")
    pdir = gt_problem_dir(paper, problem_id).resolve()
    p = (pdir / filename).resolve()
    if p.parent != pdir or p.suffix.lower() != ".png" or not p.is_file():
        raise FileNotFoundError(filename)
    return p


def load_gt_geometry(paper: str, problem_id: int) -> dict[str, dict]:
    """region_id → saved-box entry from ground truth's _crops.json (or {})."""
    try:
        p = _gt_crops_path(paper, problem_id)
    except ValueError:
        return {}
    if not p.exists():
        return {}
    try:
        data = _read_json(p)
    except (json.JSONDecodeError, OSError):
        return {}
    return data.get("regions", {}) or {}


def _gt_metadata_path(paper: str) -> Path:
    return gt_paper_dir(paper) / "metadata.json"


def _gt_metadata_prov_path(paper: str) -> Path:
    return gt_paper_dir(paper) / "_metadata_provenance.json"


def load_gt_problem(paper: str, problem_id: int) -> tuple[ProblemResult | None, dict | None]:
    """Ground-truth problem + provenance, or (None, None) if not yet saved."""
    p = _gt_problem_path(paper, problem_id)
    if not p.exists():
        return None, None
    pr = ProblemResult.model_validate(_read_json(p))
    prov_path = _gt_problem_prov_path(paper, problem_id)
    prov = _read_json(prov_path) if prov_path.exists() else None
    return pr, prov


def gt_problem_status(paper: str, problem_id: int) -> dict[str, Any]:
    """Lightweight status for summaries: saved? which regions verified?"""
    try:
        if not _gt_problem_path(paper, problem_id).exists():
            return {"saved": False, "verified_regions": [], "seeded_from": None}
    except ValueError:
        return {"saved": False, "verified_regions": [], "seeded_from": None}
    prov_path = _gt_problem_prov_path(paper, problem_id)
    prov = _read_json(prov_path) if prov_path.exists() else {}
    return {
        "saved": True,
        "verified_regions": prov.get("edited_regions", []),
        "seeded_from": prov.get("seeded_from"),
    }


def gt_paper_exists(paper: str) -> bool:
    try:
        d = gt_paper_dir(paper)
    except ValueError:
        return False
    return d.exists() and ((d / "problems").exists() or _gt_metadata_path(paper).exists())


def save_region(
    paper: str,
    problem_id: int,
    region_id: str,
    data: dict,
    source_provider: str,
) -> tuple[ProblemResult, dict]:
    """
    Validate one region's edit and persist it into ground truth.

    First save to a problem seeds the WHOLE source ProblemResult from
    `source_provider` as a baseline, then applies the edited region on top.

    Raises
      pydantic.ValidationError  — body fails schema (caller → 422)
      ValueError                — unknown region type / bad provider
      FileNotFoundError         — source problem missing (cannot seed baseline)
    """
    rtype = region_type_of(region_id)
    Model = _TYPE_MODEL.get(rtype)
    if Model is None:
        raise ValueError(f"Cannot determine region type from id {region_id!r}")

    obj = Model.model_validate(data)        # may raise ValidationError
    obj.problem_id = problem_id
    obj.region_id = region_id

    gt_path = _gt_problem_path(paper, problem_id)
    if gt_path.exists():
        pr = ProblemResult.model_validate(_read_json(gt_path))
        prov_path = _gt_problem_prov_path(paper, problem_id)
        prov = _read_json(prov_path) if prov_path.exists() else {}
    elif source_provider == _GT:
        # Editing directly in the ground-truth view with nothing saved yet:
        # start from an empty problem (no model baseline to copy).
        pr = ProblemResult(problem_id=problem_id)
        prov = {"seeded_from": _GT, "edited_regions": []}
    else:
        # First save while reviewing a model: seed the whole source problem.
        pr = load_source_problem(source_provider, paper, problem_id)
        prov = {"seeded_from": source_provider, "edited_regions": []}

    target = {"model": pr.models, "calculation": pr.calculations, "answer": pr.answers}[rtype]
    for i, existing in enumerate(target):
        if getattr(existing, "region_id", "") == region_id:
            target[i] = obj
            break
    else:
        target.append(obj)   # region absent from baseline (e.g. different source) → add it

    edited = set(prov.get("edited_regions", []))
    edited.add(region_id)
    prov.update({
        "seeded_from": prov.get("seeded_from", source_provider),
        "edited_regions": sorted(edited, key=natural_key),
        "reviewed_by": config.REVIEWER_NAME,
        "reviewed_at": now_iso(),
        "last_source": source_provider,
    })

    gt_problem_dir(paper, problem_id, create=True)
    _write_json(gt_path, pr.model_dump())
    _write_json(_gt_problem_prov_path(paper, problem_id), prov)

    # Persist the crop alongside the extraction, so saving a region from a model
    # (or in the GT view) also lands its crop in ground truth. Uses the detected
    # box; skipped if the reviewer already saved a box for this region.
    box_provider = source_provider if source_provider != _GT else prov.get("seeded_from")
    _autobake_gt_crop(paper, problem_id, region_id, box_provider, source_provider)
    return pr, prov


def _box_norm_to_px(box_norm: list[float], w: int, h: int) -> tuple[int, int, int, int]:
    """Normalized [x0,y0,x1,y1] → pixel box, clamped, with a 1px minimum size."""
    x0, y0, x1, y1 = box_norm
    left  = _clamp(round(x0 * w), 0, w)
    upper = _clamp(round(y0 * h), 0, h)
    right = _clamp(round(x1 * w), 0, w)
    lower = _clamp(round(y1 * h), 0, h)
    if right <= left:
        right = _clamp(left + 1, 0, w)
    if lower <= upper:
        lower = _clamp(upper + 1, 0, h)
    return left, upper, right, lower


def _persist_gt_crop(
    paper: str,
    problem_id: int,
    region_id: str,
    box_norm: list[float],
    crop_provider: str,
    *,
    origin: str,
) -> dict:
    """
    Bake <region_id>.png from crop_provider's page and upsert _crops.json.

    `crop_provider` is a model name, or _GT to crop from the first provider that
    has the page (used when editing the ground-truth view). `origin` records how
    the box got here: "reviewer" (drawn/adjusted by hand) or "seeded" (carried
    over from a model on seed / first save), so a downstream consumer can tell a
    human-confirmed box from an inherited one.

    Raises FileNotFoundError (no page) or ValueError (page won't open).
    """
    page_name = problem_page_name(problem_id)
    if crop_provider == _GT:
        pv = page_provider_for(paper, page_name)
        if pv is None:
            raise FileNotFoundError(
                f"No page image available for {paper}/problem {problem_id}"
            )
    else:
        pv = crop_provider
    page_file = page_path(pv, paper, page_name)

    try:
        img = Image.open(page_file).convert("RGB")
    except OSError as e:
        raise ValueError(f"Could not open page image {page_file.name}: {e}") from e

    w, h = img.size
    left, upper, right, lower = _box_norm_to_px(box_norm, w, h)

    gt_dir = gt_problem_dir(paper, problem_id, create=True)
    img.crop((left, upper, right, lower)).save(gt_dir / f"{region_id}.png", format="PNG")

    cpath = _gt_crops_path(paper, problem_id)
    data = _read_json(cpath) if cpath.exists() else {"page": page_name, "regions": {}}
    data.setdefault("regions", {})
    data["regions"][region_id] = {
        "box_norm": [round(float(v), 6) for v in box_norm],
        "box_px": [left, upper, right, lower],
        "source_provider": pv,
        "source_page": page_name,
        "origin": origin,
        "edited_by": config.REVIEWER_NAME,
        "edited_at": now_iso(),
    }
    _write_json(cpath, data)
    return data["regions"][region_id]


def _autobake_gt_crop(paper: str, problem_id: int, region_id: str,
                      box_provider: str, crop_provider: str) -> None:
    """
    Bake a region's crop from its detected box, if a box exists and the region
    has no crop yet. Used by seed / first save so GT ships with crops without a
    manual "save crop" step. Never overwrites a box the reviewer already saved,
    and never lets a crop failure break the extraction save it rides along with.
    """
    if region_id in load_gt_geometry(paper, problem_id):
        return                                   # don't clobber an existing box
    if not box_provider or box_provider == _GT:
        return
    box = (load_source_geometry(box_provider, paper, problem_id).get(region_id) or {}).get("box_norm")
    if not box:
        return
    try:
        _persist_gt_crop(paper, problem_id, region_id, box, crop_provider, origin="seeded")
    except (FileNotFoundError, OSError, ValueError):
        pass


def save_gt_region_box(
    paper: str,
    problem_id: int,
    region_id: str,
    box_norm: list[float],
    source_provider: str,
) -> dict:
    """
    Persist an edited or newly-drawn crop box into ground truth.

    Writes the normalized box into _crops.json and bakes <region_id>.png by
    cropping the page. Deliberately does NOT touch result.json or seed the
    baseline: geometry is decoupled from the extraction, so dragging a box is
    cheap and reversible and never silently copies a whole problem into GT.

    The page to crop is resolved from `source_provider` when reviewing a model,
    or from the first provider that has the page when editing in the GT view
    (source_provider == ground_truth). Because box_norm is normalized, it lands
    correctly regardless of that page's resolution.

    Raises
      FileNotFoundError — no page image available to crop
      ValueError        — page cannot be opened
    Returns the saved geometry entry.
    """
    return _persist_gt_crop(paper, problem_id, region_id, box_norm,
                            source_provider, origin="reviewer")


_GT_BOX_COLORS = {
    "model": (15, 110, 86),
    "calculation": (166, 106, 14),
    "answer": (64, 60, 140),
}


def effective_gt_boxes(paper: str, problem_id: int) -> dict[str, tuple[str, list[float]]]:
    """
    region_id → (region_type, box_norm) for the ground-truth view.

    Uses the confirmed GT box where the reviewer has saved one, otherwise falls
    back to the box from the provider this problem was seeded from. Includes
    geometry-only drafts (boxes drawn before an extraction exists). This is the
    single source the GT payload and the GT annotated overlay both read, so the
    boxes shown on cards and burned into the overlay can never disagree.
    """
    gt_pr, gt_prov = load_gt_problem(paper, problem_id)
    gt_geo = load_gt_geometry(paper, problem_id)
    seeded_from = (gt_prov or {}).get("seeded_from")
    src_geo = load_source_geometry(seeded_from, paper, problem_id) if seeded_from else {}

    out: dict[str, tuple[str, list[float]]] = {}
    if gt_pr is not None:
        for rid, rtype, _obj in gt_region_entries(gt_pr):
            box = (gt_geo.get(rid) or {}).get("box_norm") or (src_geo.get(rid) or {}).get("box_norm")
            if box:
                out[rid] = (rtype, box)
    for rid, entry in gt_geo.items():            # geometry-only drafts
        if rid not in out and entry.get("box_norm"):
            out[rid] = (region_type_of(rid), entry["box_norm"])
    return out


def render_gt_annotated_png(paper: str, problem_id: int) -> bytes:
    """
    Draw the current ground-truth boxes onto the page and return PNG bytes.

    Regenerated on each request, so it always reflects the latest confirmed /
    fallback boxes. Boxes are colored by region type and tagged with region id.
    """
    page_name = problem_page_name(problem_id)
    pv = page_provider_for(paper, page_name)
    if pv is None:
        raise FileNotFoundError(f"No page image for {paper}/problem {problem_id}")

    img = Image.open(page_path(pv, paper, page_name)).convert("RGB")
    w, h = img.size
    draw = ImageDraw.Draw(img)
    line_w = max(2, round(min(w, h) / 400))

    for rid, (rtype, box) in effective_gt_boxes(paper, problem_id).items():
        x0, y0, x1, y1 = box
        left, upper, right, lower = round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h)
        color = _GT_BOX_COLORS.get(rtype, (110, 111, 102))
        draw.rectangle([left, upper, right, lower], outline=color, width=line_w)
        ty = max(0, upper - 15)
        tw = draw.textlength(rid)
        draw.rectangle([left, ty, left + tw + 6, ty + 13], fill=color)
        draw.text((left + 3, ty + 1), rid, fill=(255, 255, 255))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def seed_problem(paper: str, problem_id: int, source_provider: str) -> tuple[ProblemResult, dict]:
    """
    Copy a model's whole source problem into ground truth as a starting point.
    No-op (returns existing) if ground truth for this problem already exists.
    """
    gt_path = _gt_problem_path(paper, problem_id)
    if gt_path.exists():
        return load_gt_problem(paper, problem_id)  # type: ignore[return-value]

    pr = load_source_problem(source_provider, paper, problem_id)
    prov = {
        "seeded_from": source_provider,
        "edited_regions": [],
        "reviewed_by": config.REVIEWER_NAME,
        "reviewed_at": now_iso(),
    }
    gt_problem_dir(paper, problem_id, create=True)
    _write_json(gt_path, pr.model_dump())
    _write_json(_gt_problem_prov_path(paper, problem_id), prov)

    # Seeding copies the model wholesale, so bake every region's crop too.
    for rid, _rtype, _obj in gt_region_entries(pr):
        _autobake_gt_crop(paper, problem_id, rid, source_provider, source_provider)
    return pr, prov


def delete_region(paper: str, problem_id: int, region_id: str) -> tuple[ProblemResult, dict]:
    """
    Remove a region from the ground-truth problem entirely.

    Raises
      FileNotFoundError — no ground truth for this problem
      KeyError          — region id not present in ground truth
    """
    gt_path = _gt_problem_path(paper, problem_id)
    if not gt_path.exists():
        raise FileNotFoundError(f"No ground truth for {paper}/problem {problem_id}")

    pr = ProblemResult.model_validate(_read_json(gt_path))
    rtype = region_type_of(region_id)
    attr = {"model": "models", "calculation": "calculations", "answer": "answers"}.get(rtype)
    if attr is None:
        raise KeyError(region_id)

    current = getattr(pr, attr)
    kept = [x for x in current if getattr(x, "region_id", "") != region_id]
    if len(kept) == len(current):
        raise KeyError(region_id)
    setattr(pr, attr, kept)

    prov_path = _gt_problem_prov_path(paper, problem_id)
    prov = _read_json(prov_path) if prov_path.exists() else {}
    prov["edited_regions"] = [r for r in prov.get("edited_regions", []) if r != region_id]
    prov["reviewed_by"] = config.REVIEWER_NAME
    prov["reviewed_at"] = now_iso()

    _write_json(gt_path, pr.model_dump())
    _write_json(prov_path, prov)

    # Drop any saved crop geometry + baked PNG for this region so a deleted
    # region leaves nothing behind.
    cpath = _gt_crops_path(paper, problem_id)
    if cpath.exists():
        try:
            cdata = _read_json(cpath)
            if region_id in cdata.get("regions", {}):
                del cdata["regions"][region_id]
                _write_json(cpath, cdata)
        except (json.JSONDecodeError, OSError):
            pass
    try:
        (gt_problem_dir(paper, problem_id) / f"{region_id}.png").unlink()
    except OSError:
        pass

    return pr, prov


def region_ids_of(pr: ProblemResult) -> set[str]:
    out: set[str] = set()
    for lst in (pr.models, pr.calculations, pr.answers):
        for x in lst:
            rid = getattr(x, "region_id", "")
            if rid:
                out.add(rid)
    return out


def gt_region_entries(pr: ProblemResult) -> list[tuple[str, str, Any]]:
    """(region_id, region_type, extraction_obj) for every region in a GT problem."""
    out: list[tuple[str, str, Any]] = []
    for rtype, lst in (("model", pr.models), ("calculation", pr.calculations), ("answer", pr.answers)):
        for x in lst:
            out.append((getattr(x, "region_id", ""), rtype, x))
    return out


def save_metadata(paper: str, data: dict, source_provider: str) -> tuple[StudentMetadata, dict]:
    """Validate StudentMetadata and write it (bare) into ground truth."""
    md = StudentMetadata.model_validate(data)   # may raise ValidationError
    gt_paper_dir(paper, create=True)
    _write_json(_gt_metadata_path(paper), md.model_dump())
    prov = {
        "seeded_from": source_provider,
        "reviewed_by": config.REVIEWER_NAME,
        "reviewed_at": now_iso(),
    }
    _write_json(_gt_metadata_prov_path(paper), prov)
    return md, prov


def load_gt_metadata(paper: str) -> tuple[StudentMetadata | None, dict | None]:
    p = _gt_metadata_path(paper)
    if not p.exists():
        return None, None
    md = StudentMetadata.model_validate(_read_json(p))
    prov_path = _gt_metadata_prov_path(paper)
    prov = _read_json(prov_path) if prov_path.exists() else None
    return md, prov


def export_ground_truth(paper: str) -> dict[str, Any]:
    """Assemble ground_truth/<paper>/results.json from the saved parts."""
    gtdir = gt_paper_dir(paper)
    if not gtdir.exists():
        raise FileNotFoundError(f"No ground truth for paper {paper!r}")

    problems: list[dict] = []
    base = gtdir / "problems"
    pids: list[int] = []
    if base.is_dir():
        for child in base.iterdir():
            if child.is_dir() and child.name.startswith("problem_"):
                try:
                    pids.append(int(child.name.split("_")[-1]))
                except ValueError:
                    continue
    for pid in sorted(pids):
        pr, _ = load_gt_problem(paper, pid)
        if pr is not None:
            problems.append(pr.model_dump())

    md, _ = load_gt_metadata(paper)
    out = {
        "paper": paper,
        "provider": _GT,
        "processed_at": now_iso(),
        "metadata": md.model_dump() if md else None,
        "problems": problems,
    }
    _write_json(gtdir / "results.json", out)
    return {"written": f"{_GT}/{paper}/results.json", "problems": len(problems)}
