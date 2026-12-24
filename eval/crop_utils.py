"""Recover a wider, high-resolution view of a region for the consolidator.

The extractor crops are tight and can clip a digit at an edge (e.g. an answer
"4092" cropped to "92"). All models then read the clipped crop the same way and
the error is undetectable — unless the judge is shown MORE of the page.

`padded_crop` locates the tight region crop inside the full page by template
matching (no stored bbox needed — the crop is literally a sub-image of the page),
then re-crops the page with a generous margin. This keeps the region at full
source resolution (unlike sending the whole page, which the model downsamples)
while restoring anything the tight crop cut off.

All failures fall back to the original tight crop, so the judge always gets a
valid image.
"""
from __future__ import annotations
from pathlib import Path


def padded_crop(region_png: Path, page_png: Path, out_png: Path,
                margin: float = 0.6, min_match: float = 0.5) -> Path:
    """Return a path to a margin-padded crop of the region taken from the page.

    Falls back to `region_png` if OpenCV is unavailable, the images can't be read,
    or the region can't be confidently located on the page (so we never send a
    wrongly-cropped image).

    margin     : extra context on each side as a fraction of the region size.
    min_match  : minimum normalized-correlation score to trust the match.
    """
    region_png, page_png, out_png = Path(region_png), Path(page_png), Path(out_png)
    if out_png.exists():                       # cached
        return out_png
    try:
        import cv2
    except Exception:
        return region_png                      # OpenCV not installed -> tight crop
    if not region_png.exists() or not page_png.exists():
        return region_png

    tmpl = cv2.imread(str(region_png), cv2.IMREAD_GRAYSCALE)
    page = cv2.imread(str(page_png), cv2.IMREAD_GRAYSCALE)
    if tmpl is None or page is None:
        return region_png
    th, tw = tmpl.shape[:2]
    ph, pw = page.shape[:2]
    if th > ph or tw > pw:                      # crop bigger than page -> can't match
        return region_png

    res = cv2.matchTemplate(page, tmpl, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    if max_val < min_match:                     # not confidently located
        return region_png

    x, y = max_loc
    mx, my = int(tw * margin), int(th * margin)
    x0, y0 = max(0, x - mx), max(0, y - my)
    x1, y1 = min(pw, x + tw + mx), min(ph, y + th + my)

    page_color = cv2.imread(str(page_png))      # crop from the color page
    if page_color is None:
        return region_png
    crop = page_color[y0:y1, x0:x1]
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(out_png), crop):
        return region_png
    return out_png
