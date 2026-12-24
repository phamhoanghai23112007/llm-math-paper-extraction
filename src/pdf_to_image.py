from __future__ import annotations
 
import logging
from pathlib import Path
import re 
import fitz  # PyMuPDF
 
logger = logging.getLogger(__name__)
 
# ── Constants ────────────────────────────────────────────────────────────────
 
# Page 0 is the cover; problem pages start here (0-indexed).
_FIRST_PROBLEM_PAGE: int = 1
 
# Default resolution.  200 DPI gives ~1654 × 2339 px for A4 —
# sharp enough for handwriting OCR without making files huge.
_DEFAULT_DPI: int = 200
 
def _slugify(text: str) -> str:
    """Convert PDF filename into a safe prefix."""
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "worksheet"


def _get_page_matrix(
    page: fitz.Page,
    dpi: int,
    max_width_px: int | None = None,
    max_height_px: int | None = None,
) -> fitz.Matrix:
    """
    Build a rendering matrix for a page.

    If max_width_px or max_height_px is provided, the page is rendered directly
    at a smaller size instead of rendering a large image and resizing after save.
    This is faster and uses less memory.
    """
    base_zoom = dpi / 72

    width_zoom = (
        max_width_px / page.rect.width
        if max_width_px is not None
        else base_zoom
    )
    height_zoom = (
        max_height_px / page.rect.height
        if max_height_px is not None
        else base_zoom
    )

    zoom = min(base_zoom, width_zoom, height_zoom)

    if zoom <= 0:
        raise ValueError("dpi, max_width_px, and max_height_px must be positive values.")

    return fitz.Matrix(zoom, zoom)


def pdf_to_images(
    pdf_path: str | Path,
    output_dir: str | Path = "data/normalized_pages",
    dpi: int = 200,
    max_width_px: int | None = None,
    max_height_px: int | None = None,
    include_pdf_prefix: bool = False,
    overwrite: bool = True,
) -> list[Path]:
    """
    Convert one PDF file into multiple PNG images.

    Output naming:
        page 1 / metadata page -> page_000.png
        page 2                -> page_001.png
        page 3                -> page_002.png
        ...

    Example:
        from pdf_to_png_pages_function import pdf_to_png_pages

        paths = pdf_to_png_pages(
            pdf_path="data/pdfs/student_01.pdf",
            output_dir="data/normalized_pages",
            dpi=200,
            max_width_px=1200,
        )

    Args:
        pdf_path: Input PDF path.
        output_dir: Folder to save PNG files.
        dpi: Maximum rendering quality. Use 150, 200, or 300.
        max_width_px: Optional maximum output image width in pixels.
        max_height_px: Optional maximum output image height in pixels.
        include_pdf_prefix: If True, add PDF name before each PNG name.
        overwrite: If True, overwrite existing PNG files.

    Returns:
        A list of generated PNG paths in page order.
    """
    pdf_path = Path(pdf_path).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()

    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    if pdf_path.suffix.lower() != ".pdf":
        raise ValueError(f"Input file must be a PDF: {pdf_path}")

    if dpi <= 0:
        raise ValueError("dpi must be a positive integer.")

    if max_width_px is not None and max_width_px <= 0:
        raise ValueError("max_width_px must be a positive integer or None.")

    if max_height_px is not None and max_height_px <= 0:
        raise ValueError("max_height_px must be a positive integer or None.")

    output_dir.mkdir(parents=True, exist_ok=True)

    pdf_prefix = _slugify(pdf_path.stem)
    output_paths: list[Path] = []

    with fitz.open(pdf_path) as doc:
        for page_index in range(doc.page_count):
            page = doc.load_page(page_index)

            page_name = f"page_{page_index:03d}"

            if include_pdf_prefix:
                file_name = f"{pdf_prefix}_{page_name}.png"
            else:
                file_name = f"{page_name}.png"

            output_path = output_dir / file_name

            if output_path.exists() and not overwrite:
                output_paths.append(output_path)
                continue

            matrix = _get_page_matrix(
                page=page,
                dpi=dpi,
                max_width_px=max_width_px,
                max_height_px=max_height_px,
            )

            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            pixmap.save(str(output_path))
            output_paths.append(output_path)

    return output_paths[1:]  # Skip page_000.png (metadata page)
