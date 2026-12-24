"""
grid_region_utils.py
────────────────────
Grid-based region detection and cropping for scanned student work.

The LLM is poor at producing precise float coordinates from images.
Instead, we overlay a labelled grid onto the image and ask the LLM to
report which grid cells contain each region, then do the pixel maths here.

Pipeline:  draw_grid_overlay ──→ LLM call ──→ crop_regions_from_grid

Public surface
──────────────
Pure functions (stateless, no LLM):
  col_to_letter()            convert 0-based col index → "A", "B", … "AA"
  parse_cell_label()         "K7" → (row=6, col=10)
  draw_grid_overlay()        annotate a copy of the image with a labelled grid
  grid_cells_to_pixel_box()  convert grid-cell indices → pixel box
  compute_region_boxes()     per-region geometry map (single source of truth)
  crop_regions_from_grid()   crop an image using grid-based LLM output
  draw_region_boxes()        draw padded bounding boxes on the original page image

Stateful class (holds LLM client + configuration):
  GridSegmentor              runs the full overlay → LLM → crop pipeline;
                             create once per run and reuse across pages.

Backwards-compatible wrapper:
  detect_and_crop_regions()  thin wrapper around GridSegmentor.detect_and_crop()
                             for one-off calls; prefer GridSegmentor directly.
"""

from __future__ import annotations

import logging
import string
import tempfile
from pathlib import Path
from typing import TypeVar

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel

from llm_utils import llm_structured_with_image
from extractors import get_problem_id_from_filename
from pyd_models import GridDetection, RegionType

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

# Rename prompts/crop_prompt_v7.py → prompts/crop_prompt.py and track
# iterations in git / prompts/CHANGELOG.md instead of filenames.
from prompts.crop_prompt import STUDENT_WORK_REGION_PROMPT as _DEFAULT_CROP_SYSTEM_PROMPT

_DEFAULT_PADDING: dict[RegionType, dict[str, int]] = {
    RegionType.MODEL:       {"top": 40, "bottom": 30, "left": 30, "right": 40},
    RegionType.CALCULATION: {"top": 60, "bottom": 40, "left": 30, "right": 50},
    RegionType.ANSWER:      {"top": 30, "bottom": 30, "left": 90, "right": 90},
}

_FALLBACK_PADDING: dict[str, int] = {"top": 30, "bottom": 30, "left": 30, "right": 30}

# Color coding for draw_region_boxes() — one distinct color per region type.
_REGION_BOX_COLORS: dict[RegionType, tuple[int, int, int]] = {
    RegionType.MODEL:       (128,   0, 200),  # purple
    RegionType.CALCULATION: ( 30, 144, 255),  # blue
    RegionType.ANSWER:      ( 34, 139,  34),  # green
}
_FALLBACK_BOX_COLOR: tuple[int, int, int] = (160, 160, 160)  # gray

_FONT_SEARCH_PATHS = [
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/seguisym.ttf",
    "C:/Windows/Fonts/verdana.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
]


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _load_font(size: int = 20) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Try system TrueType fonts in order; fall back to PIL default."""
    for path in _FONT_SEARCH_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    logger.warning(
        "Unable to load TrueType font from search paths; using PIL default font which ignores requested size."
    )
    return ImageFont.load_default()


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(value, hi))


# ─────────────────────────────────────────────────────────────────────────────
# 1. Label conversion helpers
# ─────────────────────────────────────────────────────────────────────────────

def col_to_letter(col: int) -> str:
    """
    Convert a 0-based column index to an Excel-style letter string.

      col  0 →  "A"
      col 25 →  "Z"
      col 26 →  "AA"
      col 29 →  "AD"
    """
    result = ""
    col += 1
    while col > 0:
        col, remainder = divmod(col - 1, 26)
        result = string.ascii_uppercase[remainder] + result
    return result


def parse_cell_label(label: str) -> tuple[int, int]:
    """
    Parse a spreadsheet-style cell label back to (row, col), both 0-based.

    Called server-side so the LLM never has to do arithmetic.

    Examples:  "A1" → (0, 0)   "K7" → (6, 10)   "AA3" → (2, 26)

    Raises ValueError if the label cannot be parsed.
    """
    label = label.strip().upper()
    if not label:
        raise ValueError("Empty cell label")

    i = 0
    while i < len(label) and label[i].isalpha():
        i += 1

    col_str, row_str = label[:i], label[i:]

    if not col_str or not row_str:
        raise ValueError(
            f"Cannot parse cell label {label!r}: "
            "expected letter(s) followed by a positive integer, e.g. 'K7'."
        )

    col = 0
    for ch in col_str:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    col -= 1

    try:
        row = int(row_str) - 1
    except ValueError:
        raise ValueError(
            f"Cannot parse row number from {label!r}: {row_str!r} is not an integer."
        )

    if row < 0:
        raise ValueError(f"Row in label {label!r} must be ≥ 1.")

    return row, col


# ─────────────────────────────────────────────────────────────────────────────
# 2. draw_grid_overlay
# ─────────────────────────────────────────────────────────────────────────────

def draw_grid_overlay(
    image_path: Path | str,
    grid_size: int = 20,
    output_path: Path | str | None = None,
    line_color: tuple[int, int, int] = (200, 100, 100),
    line_width: int = 2,
    label_color: tuple[int, int, int] = (0, 0, 0),
    label_bg_color: tuple[int, int, int] = (255, 255, 255),
    font_size: int = 20,
    overlay_opacity: float = 0.35,
) -> Path:
    """
    Draw a grid_size × grid_size grid on a COPY of the image.

    Each cell is labelled with a spreadsheet-style string:
        label = col_to_letter(col) + str(row + 1)
        e.g. "A1", "K7", "T20", "AA3"

    The original image is never modified.

    Returns the path to the annotated image on disk.
    """
    original = Image.open(Path(image_path)).convert("RGB")
    img = original.copy()  
    w, h = img.size
    cell_w = w / grid_size
    cell_h = h / grid_size
    draw = ImageDraw.Draw(img)
    font = _load_font(font_size)

    for i in range(1, grid_size):
        draw.line([(int(i * cell_w), 0), (int(i * cell_w), h)],
                  fill=line_color, width=line_width)
    for j in range(1, grid_size):
        draw.line([(0, int(j * cell_h)), (w, int(j * cell_h))],
                  fill=line_color, width=line_width)

    bg_pad = 3
    for row in range(grid_size):
        for col in range(grid_size):
            label = col_to_letter(col) + str(row + 1)
            bbox = draw.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = int(col * cell_w + cell_w / 2) - tw // 2
            ty = int(row * cell_h + cell_h / 2) - th // 2
            draw.rectangle(
                [tx - bg_pad, ty - bg_pad, tx + tw + bg_pad, ty + th + bg_pad],
                fill=label_bg_color,
            )
            draw.text((tx, ty), label, fill=label_color, font=font)

    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False, prefix="grid_")
        output_path = Path(tmp.name)
        tmp.close()
    img = Image.blend(original, img, alpha=overlay_opacity)
    img.save(output_path, format="PNG")   #
    return output_path


# ─────────────────────────────────────────────────────────────────────────────
# 3. grid_cells_to_pixel_box
# ─────────────────────────────────────────────────────────────────────────────

def grid_cells_to_pixel_box(
    row_min: int,
    col_min: int,
    row_max: int,
    col_max: int,
    image_w: int,
    image_h: int,
    grid_size: int = 20,
    padding: dict[str, int] | None = None,
) -> tuple[int, int, int, int]:
    """
    Convert inclusive grid-cell indices to pixel coordinates.

    Parameters
    ----------
    row_min, col_min : top-left cell (inclusive, 0-based).
    row_max, col_max : bottom-right cell (inclusive, 0-based).
    image_w, image_h : pixel dimensions of the source image.
    grid_size        : must match draw_grid_overlay.
    padding          : extra pixels {"top", "bottom", "left", "right"}.

    Returns (left, upper, right, lower) clamped to image bounds.
    Raises ValueError if cell indices are out of range or inverted.
    """
    if not (0 <= row_min <= row_max < grid_size):
        raise ValueError(
            f"Invalid row range: row_min={row_min}, row_max={row_max}, "
            f"grid_size={grid_size}"
        )
    if not (0 <= col_min <= col_max < grid_size):
        raise ValueError(
            f"Invalid col range: col_min={col_min}, col_max={col_max}, "
            f"grid_size={grid_size}"
        )

    cell_w = image_w / grid_size
    cell_h = image_h / grid_size

    left  = int(col_min * cell_w)
    upper = int(row_min * cell_h)
    right = int((col_max + 1) * cell_w)
    lower = int((row_max + 1) * cell_h)

    if padding:
        left  -= padding.get("left",   0)
        upper -= padding.get("top",    0)
        right += padding.get("right",  0)
        lower += padding.get("bottom", 0)

    left  = _clamp(left,  0, image_w)
    upper = _clamp(upper, 0, image_h)
    right = _clamp(right, 0, image_w)
    lower = _clamp(lower, 0, image_h)

    return left, upper, right, lower


# ─────────────────────────────────────────────────────────────────────────────
# 3b. compute_region_boxes  (single source of crop geometry)
# ─────────────────────────────────────────────────────────────────────────────

def compute_region_boxes(
    detection: GridDetection,
    image_w: int,
    image_h: int,
    grid_size: int = 20,
    padding_override: dict[RegionType, dict[str, int]] | None = None,
) -> dict[str, dict]:
    """
    Compute the padded pixel box (and a normalized box) for EVERY region in a
    detection, keyed by region id.

    This is the single source of crop geometry: crop_regions_from_grid() calls it
    to produce its crops, and the pipeline calls it to write the crops.json
    sidecar, so a region's cropped PNG and its persisted box can never disagree.

    Unlike crop_regions_from_grid(), this does NOT skip anything: crossed-out
    regions and regions whose labels failed to parse are still included (with
    parse_ok=False and null box fields) so the sidecar is a faithful record of
    everything the LLM reported.

    Returns
    -------
    dict mapping region.id → {
        region_type   : str,
        grid          : {"top_left": str, "bottom_right": str},
        padding       : {"top","bottom","left","right"},
        crossed_out   : bool,
        parse_ok      : bool,
        box_px        : [left, upper, right, lower] | None,   # padded, clamped
        box_norm      : [x0, y0, x1, y1] | None,              # fractions of page
    }
    """
    pad_table = {**_DEFAULT_PADDING}
    if padding_override:
        pad_table.update(padding_override)

    out: dict[str, dict] = {}
    for region in detection.regions:
        padding = pad_table.get(region.region_type, _FALLBACK_PADDING)
        entry: dict = {
            "region_type": str(region.region_type),
            "grid": {
                "top_left": region.top_left_label,
                "bottom_right": region.bottom_right_label,
            },
            "padding": dict(padding),
            "crossed_out": bool(region.crossed_out),
            "parse_ok": False,
            "box_px": None,
            "box_norm": None,
        }

        try:
            row_min, col_min = parse_cell_label(region.top_left_label)
            row_max, col_max = parse_cell_label(region.bottom_right_label)
            left, upper, right, lower = grid_cells_to_pixel_box(
                row_min=row_min, col_min=col_min,
                row_max=row_max, col_max=col_max,
                image_w=image_w, image_h=image_h,
                grid_size=grid_size, padding=padding,
            )
        except ValueError as e:
            logger.warning(
                "No usable box for region %s (labels %r, %r): %s",
                region.id, region.top_left_label, region.bottom_right_label, e,
            )
            out[region.id] = entry
            continue

        entry["parse_ok"] = True
        entry["box_px"] = [left, upper, right, lower]
        if image_w and image_h:
            entry["box_norm"] = [
                round(left  / image_w, 6),
                round(upper / image_h, 6),
                round(right / image_w, 6),
                round(lower / image_h, 6),
            ]
        out[region.id] = entry

    return out


# ─────────────────────────────────────────────────────────────────────────────
# 4. crop_regions_from_grid
# ─────────────────────────────────────────────────────────────────────────────

def crop_regions_from_grid(
    img: Image.Image,
    detection: GridDetection,
    grid_size: int = 20,
    padding_override: dict[RegionType, dict[str, int]] | None = None,
    output_dir: Path | str | None = None,
) -> dict[str, Image.Image]:
    """
    Crop regions from an image using grid-cell bounding boxes.

    Parameters
    ----------
    img              : opened source image (no grid overlay).
    detection        : LLM result with top_left_label / bottom_right_label.
    grid_size        : must match draw_grid_overlay.
    padding_override : per-type padding overrides keyed by RegionType.
    output_dir       : if given, each crop is saved as <id>.png here.

    Returns dict mapping region.id → PIL.Image (skips crossed-out regions).
    """
    w, h = img.size

    if output_dir is not None:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

    # Single-source the geometry: compute_region_boxes() owns the label→pixel
    # math, so the crops produced here can never disagree with the crops.json
    # sidecar the pipeline writes from the same map.
    boxes = compute_region_boxes(
        detection=detection,
        image_w=w, image_h=h,
        grid_size=grid_size,
        padding_override=padding_override,
    )

    crops: dict[str, Image.Image] = {}

    for region in detection.regions:
        if region.crossed_out:
            logger.debug("Skipping crossed-out region: %s", region.id)
            continue

        info = boxes.get(region.id)
        if info is None or not info["parse_ok"]:
            # compute_region_boxes() has already logged the reason.
            continue

        cropped = img.crop(tuple(info["box_px"]))
        crops[region.id] = cropped

        if output_dir is not None:
            cropped.save(output_dir / f"{region.id}.png", format="PNG")

    return crops


# ─────────────────────────────────────────────────────────────────────────────
# 5. draw_region_boxes
# ─────────────────────────────────────────────────────────────────────────────

def draw_region_boxes(
    image_path: Path | str,
    detection: GridDetection,
    grid_size: int = 25,
    output_path: Path | str | None = None,
    padding_override: dict[RegionType, dict[str, int]] | None = None,
    box_width: int = 4,
    font_size: int = 22,
) -> Path:
    """
    Draw padded bounding boxes on a clean copy of the page image.

    One colored outline box is drawn per non-crossed-out region, using the
    same padded pixel coordinates that crop_regions_from_grid() produces.
    A filled label badge (region id, e.g. "model_1") is anchored above the
    top-left corner of each box.

    Color coding
    ------------
    MODEL       → purple
    CALCULATION → blue
    ANSWER      → green

    Parameters
    ----------
    image_path       : original full-page scan (never modified in-place).
    detection        : GridDetection returned by GridSegmentor.detect_and_crop().
    grid_size        : must match the grid size used during detection.
    output_path      : where to save the annotated image.
                       If None, a temp file is created and its path returned.
    padding_override : per-type padding overrides; merged on top of
                       _DEFAULT_PADDING, identical to crop_regions_from_grid().
    box_width        : outline thickness in pixels (default 4).
    font_size        : label badge font size in points (default 22).

    Returns
    -------
    Path to the saved annotated image.
    """
    img = Image.open(Path(image_path)).convert("RGB").copy()
    w, h = img.size
    draw = ImageDraw.Draw(img)
    font = _load_font(font_size)

    pad_table = {**_DEFAULT_PADDING}
    if padding_override:
        pad_table.update(padding_override)

    for region in detection.regions:
        if region.crossed_out:
            logger.debug("Skipping crossed-out region in annotation: %s", region.id)
            continue

        color   = _REGION_BOX_COLORS.get(region.region_type, _FALLBACK_BOX_COLOR)
        padding = pad_table.get(region.region_type, _FALLBACK_PADDING)

        try:
            row_min, col_min = parse_cell_label(region.top_left_label)
            row_max, col_max = parse_cell_label(region.bottom_right_label)
        except ValueError as e:
            logger.warning("Skipping annotation for region %s: %s", region.id, e)
            continue

        try:
            left, upper, right, lower = grid_cells_to_pixel_box(
                row_min=row_min, col_min=col_min,
                row_max=row_max, col_max=col_max,
                image_w=w, image_h=h,
                grid_size=grid_size,
                padding=padding,
            )
        except ValueError as e:
            logger.warning("Skipping annotation for region %s: %s", region.id, e)
            continue

        # Outline rectangle — thick border, no fill so the student work stays visible
        draw.rectangle([left, upper, right, lower], outline=color, width=box_width)

        # Label badge: filled rectangle with white text, anchored to top-left of box
        label  = region.id
        bg_pad = 4
        tbbox  = draw.textbbox((0, 0), label, font=font)
        tw, th = tbbox[2] - tbbox[0], tbbox[3] - tbbox[1]
        badge_top    = max(0, upper - th - bg_pad * 2)
        badge_bottom = badge_top + th + bg_pad * 2
        badge_right  = left + tw + bg_pad * 2
        draw.rectangle([left, badge_top, badge_right, badge_bottom], fill=color)
        draw.text((left + bg_pad, badge_top + bg_pad), label, fill=(255, 255, 255), font=font)

    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False, prefix="annotated_")
        output_path = Path(tmp.name)
        tmp.close()

    img.save(output_path, format="PNG")
    logger.debug("Saved annotated page → %s", output_path)
    return output_path


# ─────────────────────────────────────────────────────────────────────────────
# 6. _build_user_prompt  (private — only used by GridSegmentor)
# ─────────────────────────────────────────────────────────────────────────────

def _build_user_prompt(problem_id: int, grid_size: int) -> str:
    top_right    = col_to_letter(grid_size - 1) + "1"
    bottom_left  = "A" + str(grid_size)
    bottom_right = col_to_letter(grid_size - 1) + str(grid_size)

    return f"""\
Problem ID: {problem_id}

The image has a {grid_size}×{grid_size} grid overlay with spreadsheet-style labels.

LABEL FORMAT
  Each cell is labeled: <column letter(s)><row number>
    "A1"  = top-left cell
    "{top_right}"  = top-right cell
    "{bottom_left}"  = bottom-left cell
    "{bottom_right}" = bottom-right cell

  Columns run left to right: A, B, C, … Z, AA, AB, …
  Rows run top to bottom: 1, 2, 3, … {grid_size}

  Read the label printed in the centre of each cell directly from the image.
  Do NOT compute or infer labels — only report what you see.

HOW TO REPORT EACH REGION
  For each student-work region, report:
    top_left_label     : label of the cell at the TOP-LEFT  corner of the region
    bottom_right_label : label of the cell at the BOTTOM-RIGHT corner of the region

  Be generous — include 1–2 extra cells beyond the last visible ink in every
  direction. The downstream system adds precise pixel padding on top of this,
  so over-including is much better than under-including.
"""


# ─────────────────────────────────────────────────────────────────────────────
# NEW: GridSegmentor
# ─────────────────────────────────────────────────────────────────────────────
#
# WHY A CLASS?
#   client, grid_size, system_prompt, padding_override, and keep_grid_image
#   are configuration that does not change between pages in the same run.
#   Previously they were passed as arguments on every detect_and_crop_regions()
#   call, threading stable state through the call chain unnecessarily.
#
#   Holding them on self means:
#     • detect_and_crop() has a clean, minimal signature (just image_path
#       and output_dir — the only things that vary per call).
#     • PdfProcessor creates one GridSegmentor in __init__ and every page
#       thread reuses it — client is shared read-only (both SDKs are
#       thread-safe for concurrent calls).
#     • Tests can subclass GridSegmentor and override detect_and_crop()
#       to return fixed regions without touching LLM infrastructure.
#
# WHAT STAYS AS MODULE-LEVEL FUNCTIONS?
#   col_to_letter, parse_cell_label, draw_grid_overlay,
#   grid_cells_to_pixel_box, crop_regions_from_grid, _build_user_prompt
#   — all are pure / stateless and have no business being on a class.
# ─────────────────────────────────────────────────────────────────────────────

class GridSegmentor:
    """
    Detects student-work regions on a page image and returns cropped sub-images.

    Holds the LLM client and detection configuration so they are set once and
    reused across all pages in a run.  Thread-safe: multiple threads may call
    detect_and_crop() concurrently because the LLM client is shared read-only
    and every call operates on its own image / output directory.

    Typical usage
    -------------
    segmentor = GridSegmentor(client=client, grid_size=25)

    crops, detection = segmentor.detect_and_crop(
        image_path=page_path,
        output_dir=problem_dir,
    )

    Testing / subclassing
    ---------------------
    class FixedSegmentor(GridSegmentor):
        def detect_and_crop(self, image_path, output_dir=None):
            fixed_detection = GridDetection(regions=[...])
            return {}, fixed_detection

    processor = PdfProcessor(config, segmentor=FixedSegmentor(client=None))
    """

    def __init__(
        self,
        client,
        grid_size: int = 25,
        system_prompt: str = _DEFAULT_CROP_SYSTEM_PROMPT,
        padding_override: dict[RegionType, dict[str, int]] | None = None,
        keep_grid_image: bool = False,
    ) -> None:
        """
        Parameters
        ----------
        client           : LLM client (AzureOpenAI or AnthropicFoundry).
                           Shared across threads — must be thread-safe.
        grid_size        : grid dimensions for overlay (default 25 → 25×25).
        system_prompt    : system prompt for the region-detection LLM call.
                           Pass a custom string to A/B test prompts without
                           touching module state.
        padding_override : per-region-type pixel padding overrides.
                           Merged on top of _DEFAULT_PADDING; pass only the
                           types you want to change.
        keep_grid_image  : if True, the annotated grid image is saved to
                           output_dir instead of being deleted after the LLM
                           call.  Useful for debugging crop boundaries.
        """
        self.client           = client
        self.grid_size        = grid_size
        self.system_prompt    = system_prompt
        self.padding_override = padding_override
        self.keep_grid_image  = keep_grid_image

    # ── Main method ──────────────────────────────────────────────────────────

    def detect_and_crop(
        self,
        image_path: Path | str,
        output_dir: Path | str | None = None,
    ) -> tuple[dict[str, Image.Image], GridDetection]:
        """
        Run the full overlay → LLM → crop pipeline on one page image.

        Parameters
        ----------
        image_path : original full-page scan (not modified).
        output_dir : if given, crops (and optionally the grid image) are saved
                     here.  Pass the per-problem directory so crops land in
                     the right place.

        Returns
        -------
        (crops, detection)
          crops     : dict[region_id → PIL.Image], skipping crossed-out regions.
          detection : parsed LLM response with top_left_label / bottom_right_label.
        """
        image_path = Path(image_path)
        problem_id = get_problem_id_from_filename(image_path)

        if output_dir is not None:
            output_dir = Path(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)

        grid_image_path = self._draw_overlay(image_path, output_dir)

        try:
            detection = self._call_llm(problem_id, grid_image_path)
        finally:
            self._cleanup_overlay(grid_image_path)

        img = Image.open(image_path).convert("RGB")
        crops = crop_regions_from_grid(
            img=img,
            detection=detection,
            grid_size=self.grid_size,
            padding_override=self.padding_override,
            output_dir=output_dir,
        )

        return crops, detection

    # ── Private helpers ───────────────────────────────────────────────────────
    # NEW: detect_and_crop() was previously a single 30-line function.
    # Splitting into three private helpers makes each step independently
    # readable and lets subclasses override just the LLM call or just the
    # overlay drawing without duplicating the whole method.

    def _draw_overlay(
        self,
        image_path: Path,
        output_dir: Path | None,
    ) -> Path:
        """Draw the grid overlay; return its path (temp file or saved file)."""
        save_path = (
            output_dir / f"_grid_{image_path.stem}.png"
            if self.keep_grid_image and output_dir
            else None
        )
        return draw_grid_overlay(
            image_path=image_path,
            grid_size=self.grid_size,
            output_path=save_path,
        )

    def _call_llm(self, problem_id: int, grid_image_path: Path) -> GridDetection:
        """Send the annotated image to the LLM and return structured detection."""
        return llm_structured_with_image(
            user_prompt=_build_user_prompt(problem_id, self.grid_size),
            image_path=grid_image_path,
            system_prompt=self.system_prompt,
            pydantic_model=GridDetection,
            client=self.client,
            llm_effort="high", 
            budget_tokens = 20000 # region detection is the most important LLM call, so ask for best effort
        )

    def _cleanup_overlay(self, grid_image_path: Path) -> None:
        """Delete the temp grid image unless keep_grid_image is True."""
        if not self.keep_grid_image:
            try:
                grid_image_path.unlink()
            except OSError:
                logger.debug(
                    "Could not delete temp grid image: %s", grid_image_path
                )


# ─────────────────────────────────────────────────────────────────────────────
# Backwards-compatible module-level wrapper
# ─────────────────────────────────────────────────────────────────────────────

def detect_and_crop_regions(
    image_path: Path | str,
    client,
    system_prompt: str = _DEFAULT_CROP_SYSTEM_PROMPT,
    grid_size: int = 25,
    output_dir: Path | str | None = None,
    padding_override: dict[RegionType, dict[str, int]] | None = None,
    keep_grid_image: bool = False,
) -> tuple[dict[str, Image.Image], GridDetection]:
    """
    Convenience wrapper around GridSegmentor for one-off calls.

    Creates a GridSegmentor, calls detect_and_crop(), and returns.
    For repeated calls across many pages (i.e. in a pipeline run), prefer
    creating a GridSegmentor once and calling detect_and_crop() directly —
    this avoids re-constructing the object on every call.
    """
    segmentor = GridSegmentor(
        client=client,
        grid_size=grid_size,
        system_prompt=system_prompt,
        padding_override=padding_override,
        keep_grid_image=keep_grid_image,
    )
    return segmentor.detect_and_crop(image_path, output_dir=output_dir)
