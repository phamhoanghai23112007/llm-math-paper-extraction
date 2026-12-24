"""
image_enhance.py
────────────────
Preprocessing for faint pencil scans before LLM image calls.

The core problem: pencil strokes are low-contrast grey-on-white.
Vision LLMs compress/downsample images internally, so faint marks
can drop below the noise floor and be ignored entirely.

Strategy: stretch contrast, sharpen edges, then optionally binarise.
PIL/Pillow is already a dependency (used in grid_region_utils.py).

Public API
──────────
  enhance_for_ocr(image_path, …) → Path   process a file → temp PNG
  enhance_pil(img, …)            → Image  process a PIL Image in-memory
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps


def enhance_pil(
    img: Image.Image,
    *,
    autocontrast_cutoff: float = 1.0,
    contrast_factor: float = 2.5,
    sharpness_factor: float = 2.0,
    binarise: bool = False,
    binarise_threshold: int = 180,
) -> Image.Image:
    """
    Enhance a PIL image for faint pencil recognition.

    Steps
    -----
    1. Greyscale      — drops colour noise, makes contrast stretch more effective.
    2. Autocontrast   — stretches the histogram so the faintest marks become
                        visible; cutoff trims the top/bottom 1% of pixels to
                        avoid a single white border or dark speck dominating.
    3. Contrast boost — multiplies perceived contrast by contrast_factor.
    4. Sharpen        — recovers edge crispness lost to scan blur.
    5. (Optional) Binarise — hard threshold; good for clean scans, risky for
                        very faint marks that sit close to the threshold.
    6. RGB restore    — LLMs expect 3-channel input.

    Parameters
    ----------
    autocontrast_cutoff : % of pixels to clip at each end (0 = no clipping).
    contrast_factor     : >1 increases contrast; 2–3 is usually optimal.
    sharpness_factor    : >1 sharpens; 2 is a good default.
    binarise            : convert to pure black-and-white after enhancing.
    binarise_threshold  : pixels above this → white; below → black (0–255).
    """
    img = img.convert("L")                                 # greyscale
    img = ImageOps.autocontrast(img, cutoff=autocontrast_cutoff)
    img = ImageEnhance.Contrast(img).enhance(contrast_factor)
    img = img.filter(ImageFilter.SHARPEN)

    if binarise:
        img = img.point(lambda p: 255 if p > binarise_threshold else 0)

    return img.convert("RGB")


def enhance_for_ocr(
    image_path: str | Path,
    output_path: str | Path | None = None,
    **kwargs,
) -> Path:
    """
    Enhance a PNG/JPEG file and return the path to the processed copy.

    The original file is never modified.  If output_path is None a
    temporary file is created (caller is responsible for deleting it).
    """
    image_path = Path(image_path)
    img = Image.open(image_path).convert("RGB")
    enhanced = enhance_pil(img, **kwargs)

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmp = tempfile.NamedTemporaryFile(
            suffix=".png", delete=False, prefix="enhanced_"
        )
        out = Path(tmp.name)
        tmp.close()

    enhanced.save(out, format="PNG")
    return out