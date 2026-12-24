"""
pipeline.py
───────────
End-to-end pipeline: PDF → per-problem JSON extraction.

Public API
──────────
  process_pdf(pdf_path, output_dir, config)  thin wrapper; prefer PdfProcessor
  PdfProcessor                               class that owns the full run

Full flow (inside PdfProcessor.run)
────────────────────────────────────
  _setup_dirs()       resolve and create output directory tree
  _render_pages()     PDF → PNG via PyMuPDF
  _process_pages()    ThreadPoolExecutor across pages → list[ProblemResult]
    _process_page()   detect → crop → _extract_regions() for one page
    _extract_regions() ThreadPoolExecutor across crops → (model, calcs, answer)
  _write_result()     assemble PdfResult and write results.json

On parallelism
──────────────
Two independent levels of parallelism:

  Level 1 — page-level:  up to config.max_page_workers pages concurrently.
  Level 2 — region-level: up to config.max_region_workers crops per page.

  Max simultaneous LLM calls ≤ max_page_workers × max_region_workers.
  Reduce either if you hit rate-limit errors (HTTP 429).

Thread safety
─────────────
  client and segmentor are created once in PdfProcessor.__init__ and shared
  read-only across threads.  Both the LLM SDK and GridSegmentor are safe for
  concurrent calls.  Each page writes to its own isolated output directory.

Output layout
─────────────
  output/<pdf_stem>/
  ├── pages/
  │   ├── page_001.png
  │   └── …
  ├── problems/
  │   ├── problem_001/
  │   │   ├── model_1.png
  │   │   ├── calculation_1.png
  │   │   ├── answer_1.png
  │   │   ├── annotated_page.png
  │   │   └── result.json
  │   └── …
  └── results.json
"""

from __future__ import annotations

import logging
import json
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from multiprocessing import pool
from pathlib import Path
from typing import Optional
from PIL import Image
from pyd_models import *
from extractors import (
    extract_answer_from_image,
    extract_calculations_from_image,
    extract_model_from_image,
    extract_metadata_from_image,
    get_problem_id_from_filename,
)

from grid_region_utils import GridSegmentor, draw_region_boxes, compute_region_boxes
from llm_utils import make_client
from pdf_to_image import pdf_to_images
from retry_utils import retry_call
from enhance_image import enhance_pil

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# NEW: _OutputPaths
# ─────────────────────────────────────────────────────────────────────────────
# WHY: _setup_dirs() derives root_dir and pages_dir from the same inputs.
# Without a named container, it would either return a 2-tuple (opaque) or
# set instance variables (leaks transient state onto self between runs).
# A small private dataclass gives named access with no overhead.

@dataclass
class _OutputPaths:
    root_dir:  Path
    pages_dir: Path


# ─────────────────────────────────────────────────────────────────────────────
# Module-level private dispatcher
# ─────────────────────────────────────────────────────────────────────────────
# Kept as a free function (not a method) so it can be submitted to
# ThreadPoolExecutor without capturing self.  Each call is independent:
# it receives only what it needs and has no side effects on shared state.

def _extract_crop(
    region_id: str,
    region_type: RegionType,
    crop_path: Path,
    client,
    problem_id: int,
) -> tuple[str, object] | None:
    """
    Dispatch one crop image to the appropriate extractor function.

    Parameters
    ----------
    region_id   : e.g. "model_1", "calculation_2", "answer_1"
    region_type : authoritative type from GridRegion.region_type.
    crop_path   : absolute path to the saved crop PNG.
    client      : LLM client (shared, thread-safe).
    problem_id  : correct problem number for the extraction prompt.

    Returns (region_id, result) or None for unrecognised region_type.
    """
    match region_type:
        case RegionType.MODEL:
            result = extract_model_from_image(crop_path, client, problem_id=problem_id)
        case RegionType.CALCULATION:
            result = extract_calculations_from_image(crop_path, client, problem_id=problem_id)
        case RegionType.ANSWER:
            result = extract_answer_from_image(crop_path, client, problem_id=problem_id)
        case _:
            logger.warning(
                "Unknown region_type %r for region %r; skipping.", region_type, region_id
            )
            return None

    return region_id, result


# ─────────────────────────────────────────────────────────────────────────────
# NEW: PdfProcessor
# ─────────────────────────────────────────────────────────────────────────────
# WHY A CLASS?
#   client and segmentor are stable state — created once and shared across
#   every page in a run.  Previously they were either recreated on every call
#   or threaded through every function signature (process_pdf →
#   process_problem_page → detect_and_crop_regions → _extract_crop).
#
#   Holding them on self means:
#     • Inner methods have clean signatures — they only receive what changes
#       per call (page_path, problem_dir, dispatch_items, …).
#     • The class is easy to test: inject a mock GridSegmentor and the LLM
#       is never called.  Subclass and override _process_page() to test error
#       handling without running the full pipeline.
#     • Adding a progress callback, retry policy, or rate-limit budget later
#       is a single new field on __init__ — no function-signature changes.
#
# WHAT STAYS AS MODULE-LEVEL?
#   _extract_crop — a pure dispatcher submitted to thread pools; keeping it
#   off the class avoids passing self into thread workers unnecessarily.
#   _OutputPaths  — a private dataclass, not behaviour.

class PdfProcessor:
    """
    Runs the end-to-end extraction pipeline for one PDF.

    Create once, call run() once.  The same instance must not be reused across
    different PDFs because _setup_dirs() sets output paths for one PDF stem.

    Typical usage
    -------------
    result = PdfProcessor(PipelineConfig(max_page_workers=5)).run(pdf, out)

    Testing
    -------
    Inject a subclassed GridSegmentor to avoid real LLM calls:

        class FixedSegmentor(GridSegmentor):
            def detect_and_crop(self, image_path, output_dir=None):
                return {}, GridDetection(regions=[...])

        processor = PdfProcessor(
            config,
            segmentor=FixedSegmentor(client=None),
        )
        result = processor.run(pdf_path, out_dir)
    """

    def __init__(
        self,
        config: PipelineConfig | None = None,
        # NEW: segmentor is injectable for testing.
        # Default: built automatically from config inside __init__.
        segmentor: GridSegmentor | None = None,
    ) -> None:
        """
        Parameters
        ----------
        config    : pipeline configuration.  Defaults to PipelineConfig().
        segmentor : GridSegmentor instance.  If None, one is built from config.
                    Pass a custom instance to override detection behaviour
                    (e.g. for unit tests or alternate prompt strategies).
        """
        self.config = config or PipelineConfig()
        self.client = make_client(self.config.provider)

        # NEW: segmentor created here once, reused across all page threads.
        # If the caller supplies one (e.g. in tests), use it directly.
        self.segmentor = segmentor or GridSegmentor(
            client=self.client,
            grid_size=self.config.grid_size,
        )

    # ── Public entry point ────────────────────────────────────────────────────

    def run(self, pdf_path: Path | str, output_dir: Path | str) -> PdfResult:
        """
        Execute the full pipeline and return the aggregated result.

        Also writes results.json and per-problem result.json files under
        output_dir/<pdf_stem>/.

        Parameters
        ----------
        pdf_path   : path to the scanned PDF.
        output_dir : root directory; a subdirectory named after the PDF stem
                     is created automatically.
        """
        pdf_path   = Path(pdf_path)
        output_dir = Path(output_dir)

        self._log_header(pdf_path)

        paths    = self._setup_dirs(pdf_path, output_dir)
        pages    = self._render_pages(paths.pages_dir, pdf_path)
        metadata = self._extract_metadata(paths.pages_dir, total_pages=len(pages) + 1,)
        problems = self._process_pages(pages, paths.root_dir)
        return   self._write_result(problems, paths.root_dir, pdf_path, metadata)

    # ── NEW: private pipeline stages ─────────────────────────────────────────
    # WHY SPLIT?
    #   The original process_pdf() was ~80 lines doing four distinct things:
    #   logging + dir setup, PDF render, concurrent page processing, and JSON
    #   write.  Splitting into named methods makes each step independently
    #   readable, testable (subclass and override one method), and debuggable
    #   (stack traces name the failing stage).

    def _setup_dirs(self, pdf_path: Path, output_dir: Path) -> _OutputPaths:
        """Derive and create the output directory tree for this PDF."""
        root_dir  = output_dir / pdf_path.stem
        pages_dir = root_dir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)
        return _OutputPaths(root_dir=root_dir, pages_dir=pages_dir)

    def _render_pages(self, pages_dir: Path, pdf_path: Path) -> list[Path]:
        """Convert the PDF to per-page PNGs and return their paths."""
        pages = pdf_to_images(
            pdf_path=pdf_path,
            output_dir=pages_dir,
            dpi=self.config.dpi,
        )
        logger.info("Converted %d problem page(s).", len(pages))
        if self.config.enhance_pages:
            for page_path in pages:
                img = Image.open(page_path).convert("RGB")
                enhanced = enhance_pil(img)
                enhanced.save(page_path, format="PNG")   # overwrite in place
            logger.info("Enhanced %d page(s) for faint pencil recognition.", len(pages))
        return pages
    def _extract_metadata(
        self,
        pages_dir: Path,
        total_pages: int | None = None,
    ) -> StudentMetadata | None:
        """
        Extract cover-page metadata from page_000.png.

        page_000.png is always written by pdf_to_images() even though it is
        excluded from the return list, so no change to pdf_to_image.py is needed.
        Failures are non-fatal: the rest of the pipeline continues without metadata.
        """
        cover_path = pages_dir / "page_000.png"
        if not cover_path.exists():
            logger.warning("Cover page not found at %s; skipping metadata.", cover_path)
            return None
        try:
            metadata = retry_call(
                fn=lambda: extract_metadata_from_image(
                    cover_path, self.client, total_pages=total_pages
                ),
                config=self.config.retry,
                label="metadata extraction",
            )
            logger.info(
                "Metadata: student=%s  test_type=%s  questions=%s",
                metadata.student_mark, metadata.test_type, metadata.number_of_questions,
            )
            return metadata
        except Exception:
            logger.exception("Metadata extraction failed; continuing without it.")
            return None
    def _process_pages(
        self, pages: list[Path], root_dir: Path
    ) -> list[ProblemResult]:
        """
        Process all pages concurrently; return results sorted by problem_id.

        Up to config.max_page_workers pages run simultaneously.
        Each page calls _process_page() which itself spawns a nested
        ThreadPoolExecutor for region-level concurrency.
        """
        page_futures:  dict[Future, int]          = {}
        results_by_id: dict[int, ProblemResult]   = {}

        with ThreadPoolExecutor(
            max_workers=min(self.config.max_page_workers, len(pages) or 1),
            thread_name_prefix="page",
        ) as pool:
            for page_path in pages:
                problem_id  = get_problem_id_from_filename(page_path)
                problem_dir = root_dir / "problems" / f"problem_{problem_id:03d}"
                future = pool.submit(
                    retry_call,
                    fn=lambda pp=page_path, pd=problem_dir: self._process_page(pp, pd),
                    config=self.config.retry,
                    label=f"page {problem_id}",
                )
                page_futures[future] = problem_id
                logger.info("Submitted page %d for processing.", problem_id)

            for future in as_completed(page_futures):
                problem_id = page_futures[future]
                try:
                    results_by_id[problem_id] = future.result()
                except Exception:
                    logger.exception(
                        "Failed to process problem %d; recording error.", problem_id
                    )
                    results_by_id[problem_id] = ProblemResult(
                        problem_id=problem_id,
                        error="extraction_failed",
                    )

        return [results_by_id[pid] for pid in sorted(results_by_id)]

    def _process_page(
        self, page_path: Path, problem_dir: Path
    ) -> ProblemResult:
        """
        Run detection, cropping, and extraction for one problem page.

        Called from a thread inside _process_pages(); every call operates on
        its own page_path and problem_dir so there is no shared mutable state.
        """
        problem_id = get_problem_id_from_filename(page_path)
        problem_dir.mkdir(parents=True, exist_ok=True)

        logger.info("── Problem %d ─────────────────────────────", problem_id)

        # Step 1: detect regions and save crops
        # NEW: self.segmentor replaces the module-level detect_and_crop_regions()
        # call that previously required client and grid_size threaded through.
        crops, detection = self.segmentor.detect_and_crop(
            image_path=page_path,
            output_dir=problem_dir,
        )
        logger.info(
            "  Problem %d: detected %d region(s): %s",
            problem_id, len(crops), list(crops.keys()),
        )

        # Step 1b: save an annotated copy of the page showing each padded crop box.
        # Color coding: model → purple, calculation → blue, answer → green.
        draw_region_boxes(
            image_path=page_path,
            detection=detection,
            grid_size=self.segmentor.grid_size,
            output_path=problem_dir / "annotated_page.png",
            padding_override=self.segmentor.padding_override,
        )
        logger.info("  Problem %d: saved annotated_page.png", problem_id)

        # Step 1c: persist crop geometry so the box is editable downstream.
        # crops.json is the machine-readable record the review backend reads to
        # seed the box editor and to re-crop; result.json stays a bare
        # ProblemResult with no geometry. compute_region_boxes() is the SAME
        # geometry that produced the crops above, so the two never diverge.
        page_w, page_h = Image.open(page_path).size
        geometry = compute_region_boxes(
            detection=detection,
            image_w=page_w, image_h=page_h,
            grid_size=self.segmentor.grid_size,
            padding_override=self.segmentor.padding_override,
        )
        (problem_dir / "crops.json").write_text(
            json.dumps(
                {
                    "page": page_path.name,
                    "page_size": [page_w, page_h],
                    "grid_size": self.segmentor.grid_size,
                    "regions": geometry,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        logger.info(
            "  Problem %d: saved crops.json (%d region boxes)",
            problem_id, len(geometry),
        )

        # Step 2: build (region_id, region_type, crop_path) triples
        # region_type comes from detection.regions — the authoritative source —
        # not from prefix-matching on the region_id string.
        region_type_by_id: dict[str, RegionType] = {
            r.id: r.region_type
            for r in detection.regions
            if not r.crossed_out
        }
        dispatch_items = [
            (rid, region_type_by_id[rid], problem_dir / f"{rid}.png")
            for rid in crops
            if rid in region_type_by_id
        ]

        # Step 3: extract from each crop concurrently
        models, calculations, answers = self._extract_regions(
            dispatch_items, problem_id
        )

        # Step 4: assemble and write per-problem result
        result = ProblemResult(
            problem_id=problem_id,
            models=models,
            calculations=calculations,
            answers=answers,
            detection_notes=detection.notes if detection else None,
        )
        (problem_dir / "result.json").write_text(
            result.model_dump_json(indent=2), encoding="utf-8"
        )
        logger.info("  Problem %d: saved result.json", problem_id)

        return result

    def _extract_regions(
        self,
        dispatch_items: list[tuple[str, RegionType, Path]],
        problem_id: int,
    ) -> tuple[
        list[MathModelExtraction],
        list[CalculationExtraction],
        list[AnswerExtraction],
    ]:
        """
        Submit all region extractions to a thread pool and collect results.

        NEW: previously this logic lived inline in process_problem_page(),
        making that function ~70 lines.  Extracting it here makes _process_page
        read as a clear 4-step sequence (detect → dispatch → extract → write).

        Parameters
        ----------
        dispatch_items : list of (region_id, region_type, crop_path).
        problem_id     : passed through to each extractor for the LLM prompt.

        Returns
        -------
        (model_result, calculation_results, answer_result)
        """
        model_results: list[MathModelExtraction] = []
        calculation_results: list[CalculationExtraction] = []
        answer_results: list[AnswerExtraction] = []

        region_futures: dict[Future, tuple[str, RegionType]] = {}

        with ThreadPoolExecutor(
            max_workers=min(self.config.max_region_workers, len(dispatch_items) or 1),
            thread_name_prefix=f"region-p{problem_id}",
        ) as pool:
            for region_id, region_type, crop_path in dispatch_items:
                logger.info(
                    "  Problem %d: submitting extraction for '%s'",
                    problem_id, region_id,
                )
                future = pool.submit(
                    retry_call,
                    fn=lambda rid=region_id, rt=region_type, cp=crop_path: _extract_crop(
                        rid, rt, cp, self.client, problem_id
                    ),
                    config=self.config.retry,
                    label=f"region {region_id} p{problem_id}",
                )
                region_futures[future] = (region_id, region_type)

            for future in as_completed(region_futures):
                region_id, region_type = region_futures[future]
                try:
                    dispatch = future.result()
                except Exception:
                    logger.exception(
                        "  Problem %d: extraction failed for '%s'.",
                        problem_id, region_id,
                    )
                    continue

                if dispatch is None:
                    continue

                _, result = dispatch
                result.region_id = region_id  # inject region_id into the result for later reference
                logger.info(
                    "  Problem %d: finished extraction for '%s'",
                    problem_id, region_id,
                )

                match region_type:
                    case RegionType.MODEL:
                        model_results.append(result)
                    case RegionType.CALCULATION:
                        calculation_results.append(result)
                    case RegionType.ANSWER:
                        answer_results.append(result)

        return model_results, calculation_results, answer_results

    def _write_result(
        self,
        problems: list[ProblemResult],
        root_dir: Path,
        pdf_path: Path,
        metadata: StudentMetadata | None = None,   
    ) -> PdfResult:
        """
        Assemble PdfResult, write results.json, and return the result.

        NEW: previously this block was inline at the bottom of process_pdf().
        Extracting it removes JSON-writing logic from the orchestration method,
        which should only coordinate stages, not produce output directly.
        """
        result = PdfResult(
            pdf=pdf_path.name,
            processed_at=datetime.now(timezone.utc).isoformat(),
            provider=str(self.config.provider),
            dpi=self.config.dpi,
            grid_size=self.config.grid_size,
            max_page_workers=self.config.max_page_workers,
            max_region_workers=self.config.max_region_workers,
            metadata=metadata, 
            problems=problems,
        )
         # Write metadata.json separately for easy access without parsing results.json
        if metadata is not None:
            (root_dir / "metadata.json").write_text(
                metadata.model_dump_json(indent=2), encoding="utf-8"
            )

        results_path = root_dir / "results.json"
        results_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")

        logger.info("═══════════════════════════════════════════")
        logger.info("Done. Full results → %s", results_path)
        logger.info("═══════════════════════════════════════════")

        return result

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _log_header(self, pdf_path: Path) -> None:
        logger.info("═══════════════════════════════════════════")
        logger.info("PDF    : %s", pdf_path.name)
        logger.info("LLM    : %s  |  DPI: %d", self.config.provider, self.config.dpi)
        logger.info(
            "Workers: pages=%d  regions/page=%d",
            self.config.max_page_workers, self.config.max_region_workers,
        )
        logger.info("═══════════════════════════════════════════")


# ─────────────────────────────────────────────────────────────────────────────
# Module-level convenience wrapper
# ─────────────────────────────────────────────────────────────────────────────

def process_pdf(
    pdf_path: Path | str,
    output_dir: Path | str,
    config: PipelineConfig | None = None,
) -> PdfResult:
    """
    Convenience wrapper: construct a PdfProcessor and run it.

    Keeps the public API stable — callers that used process_pdf() before the
    class refactor don't need to change.  For programmatic use (e.g. injecting
    a custom GridSegmentor for tests) construct PdfProcessor directly.

    Parameters
    ----------
    pdf_path   : path to the scanned PDF.
    output_dir : root directory for all outputs.
    config     : pipeline configuration. Defaults to PipelineConfig().
    """
    return PdfProcessor(config).run(Path(pdf_path), Path(output_dir))
