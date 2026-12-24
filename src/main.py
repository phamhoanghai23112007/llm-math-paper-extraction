#!/usr/bin/env python3
"""
main.py
───────
CLI entry point for the math test-paper extraction pipeline.

Usage
─────
    # Single file
    python main.py data/sample01.pdf
    python main.py data/sample01.pdf output/

    # Multiple files — processed sequentially, all into the same output dir
    python main.py data/sample01.pdf data/sample02.pdf data/sample03.pdf output/
    python main.py data/*.pdf output/

    # With options
    python main.py data/sample01.pdf data/sample02.pdf output/ --provider anthropic
    python main.py data/sample01.pdf data/sample02.pdf output/ --page-workers 5 --region-workers 4
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from pipeline import process_pdf
from pyd_models import PipelineConfig, RetryConfig


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python main.py",
        description="Extract bar models, calculations, and answers from scanned student PDFs.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    # ── Positional ────────────────────────────────────────────────────────────
    p.add_argument(
        "pdfs",
        metavar="PDF",
        type=Path,
        nargs="+",
        help=(
            "One or more scanned student PDF files. "
            "If the last path has no .pdf extension it is treated as the output directory."
        ),
    )
    p.add_argument(
        "--output-dir",
        metavar="OUTPUT_DIR",
        type=Path,
        default=Path("output"),
        dest="output_dir",
        help="Root output directory. A sub-folder per PDF stem is created inside.",
    )

    # ── PipelineConfig fields ─────────────────────────────────────────────────
    p.add_argument(
        "--provider",
        choices=["openai", "anthropic", "gemini"],
        default="openai",
        help="LLM provider.",
    )
    p.add_argument(
        "--dpi",
        type=int,
        default=200,
        help="PDF render resolution. Recommended: 150–300.",
    )
    p.add_argument(
        "--grid-size",
        type=int,
        default=25,
        dest="grid_size",
        help="Grid overlay dimensions (N × N cells) for region detection.",
    )
    p.add_argument(
        "--page-workers",
        type=int,
        default=3,
        dest="max_page_workers",
        help="Number of pages to process concurrently within each PDF.",
    )
    p.add_argument(
        "--region-workers",
        type=int,
        default=4,
        dest="max_region_workers",
        help="Number of region extractions to run concurrently per page.",
    )
    p.add_argument(
        "--no-enhance",
        action="store_false",
        dest="enhance_pages",
        default=True,
        help="Skip image enhancement (contrast + sharpening for faint pencil).",
    )

    # ── RetryConfig fields ────────────────────────────────────────────────────
    p.add_argument(
        "--retry-attempts",
        type=int,
        default=4,
        dest="retry_attempts",
        help="Max LLM call attempts per extraction (1 = no retry).",
    )
    p.add_argument(
        "--retry-delay",
        type=float,
        default=5.0,
        dest="retry_delay",
        help="Base delay in seconds before the first retry.",
    )
    p.add_argument(
        "--retry-backoff",
        type=float,
        default=2.0,
        dest="retry_backoff",
        help="Exponential backoff multiplier per retry attempt.",
    )

    # ── Logging ───────────────────────────────────────────────────────────────
    p.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
        dest="log_level",
        help="Logging verbosity.",
    )

    return p.parse_args(argv)


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level),
        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_logging(args.log_level)
    logger = logging.getLogger(__name__)

    # ── Validate all PDFs up front ────────────────────────────────────────────
    bad = False
    for pdf in args.pdfs:
        if not pdf.exists():
            logger.error("PDF not found: %s", pdf)
            bad = True
        elif pdf.suffix.lower() != ".pdf":
            logger.error("Not a .pdf file: %s", pdf)
            bad = True
    if bad:
        return 1

    # ── Build config (shared across all PDFs) ─────────────────────────────────
    config = PipelineConfig(
        provider=args.provider,
        dpi=args.dpi,
        grid_size=args.grid_size,
        max_page_workers=args.max_page_workers,
        max_region_workers=args.max_region_workers,
        enhance_pages=args.enhance_pages,
        retry=RetryConfig(
            max_attempts=args.retry_attempts,
            base_delay=args.retry_delay,
            backoff=args.retry_backoff,
        ),
    )

    # ── Run sequentially ──────────────────────────────────────────────────────
    total   = len(args.pdfs)
    passed  = 0
    failed  = []

    for i, pdf_path in enumerate(args.pdfs, 1):
        logger.info("━━━ [%d/%d] %s ━━━", i, total, pdf_path.name)
        try:
            result = process_pdf(pdf_path, args.output_dir, config)
        except KeyboardInterrupt:
            logger.warning("Interrupted.")
            return 130
        except Exception:
            logger.exception("Failed: %s", pdf_path.name)
            failed.append(pdf_path.name)
            continue

        n_ok  = sum(1 for p in result.problems if not p.error)
        n_err = sum(1 for p in result.problems if p.error)
        logger.info(
            "  ✓ %s — %d problem(s): %d ok, %d failed  →  %s",
            pdf_path.name, len(result.problems), n_ok, n_err,
            args.output_dir / pdf_path.stem / "results.json",
        )

        if n_err == 0:
            passed += 1
        else:
            failed.append(pdf_path.name)

    # ── Final summary ─────────────────────────────────────────────────────────
    logger.info("━━━ Done: %d/%d PDFs fully successful ━━━", passed, total)
    if failed:
        logger.warning("PDFs with errors: %s", ", ".join(failed))

    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
