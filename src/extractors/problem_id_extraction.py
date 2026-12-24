from pathlib import Path

def get_problem_id_from_filename(image_path: Path) -> int:
    stem = image_path.stem
    return int(stem.split("_")[-1])