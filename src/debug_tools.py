"""
debug_tools.py
──────────────
Developer utilities for inspecting pipeline stages without running the full
extraction.

CHANGED: test_pdf_to_crops now constructs a GridSegmentor once and passes it
into the per-page detection closure, instead of calling the module-level
detect_and_crop_regions() wrapper (which would rebuild a GridSegmentor on
every page).  This matches how PdfProcessor uses GridSegmentor in production.
"""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

from extractors import get_problem_id_from_filename
from grid_region_utils import GridSegmentor
from llm_utils import make_client
from pdf_to_image import pdf_to_images
from pyd_models import PipelineConfig

logger = logging.getLogger(__name__)


def test_pdf_to_crops(
    pdf_path: Path | str,
    output_dir: Path | str = "test_output",
    config: PipelineConfig | None = None,
    keep_grid_image: bool = True,
    # NEW: accept an optional pre-built segmentor so tests can inject a
    # fixed or mocked one without any real LLM calls.
    segmentor: GridSegmentor | None = None,
) -> None:
    """
    Smoke-test stages 1–2 only: PDF → pages → crops.

    No model/calculation/answer extraction calls are made.  Use this to verify
    that PyMuPDF renders pages correctly and that detect_and_crop finds
    reasonable regions before running the costly extraction stage.

    Parameters
    ----------
    pdf_path        : path to the test-paper PDF.
    output_dir      : root for all test outputs (default "test_output").
    config          : pipeline configuration. Defaults to PipelineConfig().
    keep_grid_image : save the grid-overlay PNG alongside each crop so you
                      can visually inspect the cell boundaries the LLM saw.
    segmentor       : optional pre-built GridSegmentor. If None, one is built
                      from config.  Pass a custom instance for testing.

    Console output
    ──────────────
    PDF: sample01.pdf  |  5 problem page(s)

    [Problem 1]  page_001.png  1654×2339 px
      detection notes : Detected one model, one calculation, one answer.
      model_1         conf=0.93  cells B5→K9   → saved
      calculation_1   conf=0.91  cells D11→J16 → saved
      answer_1        conf=0.95  cells C17→G19 → saved
    ...
    All pages done.
    Crops saved to: test_output/<pdf_stem>/problems/
    """
    if config is None:
        config = PipelineConfig()

    pdf_path = Path(pdf_path)
    root_dir = Path(output_dir) / pdf_path.stem
    client   = make_client(config.provider)

    # NEW: build the segmentor once here and reuse it across all pages,
    # matching the production pattern in PdfProcessor.__init__.
    # If the caller supplied one (e.g. a mocked segmentor), use it as-is.
    if segmentor is None:
        segmentor = GridSegmentor(
            client=client,
            grid_size=config.grid_size,
            keep_grid_image=keep_grid_image,
        )

    # Stage 1: PDF → PNG
    pages = pdf_to_images(
        pdf_path=pdf_path,
        output_dir=root_dir / "pages",
        dpi=config.dpi,
    )
    print(f"\nPDF: {pdf_path.name}  |  {len(pages)} problem page(s)\n")

    # Stage 2: detect and crop, concurrently across pages
    # CHANGED: _detect_one captures `segmentor` from the enclosing scope
    # rather than rebuilding a new one on every call.
    def _detect_one(page_path: Path) -> tuple[int, str, int, int, object] | None:
        """Run detection for one page. Returns (problem_id, fname, w, h, detection)."""
        problem_id  = get_problem_id_from_filename(page_path)
        problem_dir = root_dir / "problems" / f"problem_{problem_id:03d}"
        problem_dir.mkdir(parents=True, exist_ok=True)

        with Image.open(page_path) as img:
            w, h = img.size

        _, detection = segmentor.detect_and_crop(
            image_path=page_path,
            output_dir=problem_dir,
        )

        return problem_id, page_path.name, w, h, detection

    detect_futures: dict[Future, Path] = {}

    with ThreadPoolExecutor(
        max_workers=min(config.max_page_workers, len(pages) or 1),
        thread_name_prefix="detect",
    ) as pool:
        for page_path in pages:
            detect_futures[pool.submit(_detect_one, page_path)] = page_path

        detected: dict[int, tuple] = {}
        for future in as_completed(detect_futures):
            try:
                payload = future.result()
            except Exception:
                path = detect_futures[future]
                logger.exception("Detection failed for %s", path.name)
                continue
            if payload is None:
                continue
            problem_id, fname, w, h, detection = payload
            detected[problem_id] = (fname, w, h, detection)

    # Print results in problem_id order
    for problem_id in sorted(detected):
        fname, w, h, detection = detected[problem_id]
        print(f"[Problem {problem_id}]  {fname}  {w}×{h} px")

        if notes := getattr(detection, "notes", None):
            print(f"  detection notes : {notes}")

        for region in detection.regions:
            status = "skipped (crossed out)" if region.crossed_out else "saved"
            print(
                f"  {region.id:<20}"
                f"conf={region.confidence:.2f}  "
                f"cells {region.top_left_label}→{region.bottom_right_label}  "
                f"→ {status}"
            )

        if not detection.regions:
            print("  (no regions detected)")

        print()

    print(f"All pages done.\nCrops saved to: {root_dir / 'problems'}")
