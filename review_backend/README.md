# MWP Extraction Review — Backend

FastAPI backend for the NIE reviewer to verify LLM extractions and produce a
provider-neutral **ground-truth** dataset (one correct answer per paper) that
multiple model outputs can later be evaluated against.

v1 = crop gallery (no clickable page overlay yet).

## Folder layout

```
OUTPUT_ROOT/
├── gpt-5.4/sample_01/…              ← model outputs (read-only sources)
├── claude-sonnet-4-6/sample_01/…
├── gemini-flash-3.5/sample_01/…
└── ground_truth/sample_01/          ← reviewed truth (written by this backend)
    ├── results.json                 (assembled on export)
    ├── metadata.json                (bare StudentMetadata)
    ├── _metadata_provenance.json
    └── problems/problem_001/
        ├── result.json              (bare ProblemResult — clean, evaluatable)
        └── _provenance.json         (reviewer, timestamp, seeded_from, edited_regions)
```

## Workflow ("source always wins")

- The reviewer picks a **provider**; the form is **always** seeded from that
  provider's output. Ground truth is a write-only target — never re-loaded into
  the form. Crops and `region_id`s come from the chosen provider.
- The **first save** to a problem copies that provider's whole source
  `ProblemResult` into ground truth as a baseline, then applies the edited region
  on top. Later saves modify the existing ground-truth file.
- `region_id`s are kept exactly as the source produced them — no cross-provider
  reconciliation. A region absent from the baseline (different source) is appended.
- Ground truth is stored as **bare models** (no envelope) for direct evaluation;
  provenance lives in `_provenance.json` sidecars.

## Prerequisites

1. Apply the **option-1 pipeline edit** (calculations stored per-crop as
   `CalculationExtraction`, `region_id` tagged on every extraction).
2. Python 3.11+.

## Setup & run

```bash
cd review_backend
pip install -r requirements.txt

PROJECT_ROOT=/path/to/project \   # folder containing the `pyd_models` package
OUTPUT_ROOT=/path/to/output \      # folder with <provider>/ subdirs + ground_truth/
uvicorn app:app --reload --port 8000
```

| Variable               | Default        | Meaning                              |
|------------------------|----------------|--------------------------------------|
| `CONFIDENCE_THRESHOLD` | `0.5`          | Below this is flagged                |
| `GROUND_TRUTH_DIRNAME` | `ground_truth` | Name of the truth tree in OUTPUT_ROOT|
| `REVIEWER_NAME`        | `nie_reviewer` | Stamped into provenance              |
| `ALLOWED_ORIGINS`      | localhost dev  | CORS origins                         |
| `ENABLE_PROCESS_PDF`   | `0`            | `1` exposes future process trigger   |

If your models are not under a package called `pyd_models`, fix the single
import block in `models_bridge.py`.

## Frontend

A single self-contained `static/index.html` (React via CDN, no build step) is
served by the backend at the root URL. Just open:

```
http://localhost:8000/
```

How it works:
- **Top bar**: pick the `model` (provider) and `paper`. The form is always seeded
  from the chosen model's output ("source always wins"). `export ground truth`
  assembles `ground_truth/<paper>/results.json`.
- **Left rail**: the cover `metadata` entry and the list of problems, each with a
  low-confidence count and a ✓ when ground truth has been saved.
- **Main panel**: each region shown as a card — crop on the left, a structured
  form on the right, a confidence meter, and badges (`ground truth ✓`,
  `positional match`). `save to ground truth` validates server-side; on failure
  the field-level errors appear under the card.
- **Forms**: structured editors for answer, calculation, metadata, and the four
  simple model types; a guided JSON editor (live syntax check + server
  validation) for `combination`, `unclear`, and a calculation's `partial_products`
  / `long_div`. The save button is disabled while any JSON pane is invalid.

Because the page is served from the backend's own origin, no CORS setup is needed
and there is nothing to install on the reviewer's machine beyond a browser.


### Ground-truth view, add & delete

`ground_truth` appears in the model picker as a selectable view:
- **Source model selected** → review that model's crops; edits seed the whole
  problem as a baseline on first save, then apply on top. You can also **add**
  regions (`+ model/calculation/answer` → id `model_added_N`) and **delete**
  any region that's in ground truth (with a confirm step).
- **`ground_truth` selected** → edit the gold set directly: the full page image
  (pulled from the first available model) plus the ground-truth regions as cards
  with no crop thumbnails. Empty problems offer **seed from model** or add
  buttons. Edits here write straight to ground truth (`seeded_from = ground_truth`).

Delete removes a region from ground truth only; the source model's output is never
touched, so a deleted region still shows (and is re-addable) when reviewing that
model. Added regions with no crop show a "no crop · ground-truth region" placeholder.

## Endpoints

Reads (provider-scoped):
- `GET /api/providers`
- `GET /api/providers/{provider}/papers`
- `GET /api/providers/{provider}/papers/{paper}` → header, source metadata
  (+flags), per-problem summaries (low-confidence + `ground_truth_saved`),
  `ground_truth_exists`.
- `GET /api/providers/{provider}/papers/{paper}/metadata`
- `GET /api/providers/{provider}/papers/{paper}/problems/{pid}` → `regions`
  (each with `crop_url`, `extraction`, `flags`, `verified`), `annotated_page_url`.
- `GET /api/providers/{provider}/papers/{paper}/problems/{pid}/crop/{filename}` → PNG.

Writes (provider-neutral ground truth; `source` names the provider being reviewed):
- `PUT /api/papers/{paper}/problems/{pid}/regions/{region_id}?source=<provider>`
  body = edited extraction JSON. 200 → refreshed problem; 422 → `{detail:[{loc,msg,type}]}`.
- `PUT /api/papers/{paper}/metadata?source=<provider>`
- `DELETE /api/papers/{paper}/problems/{pid}/regions/{region_id}?view=<provider>` → remove a region from ground truth.
- `POST /api/papers/{paper}/problems/{pid}/seed?source=<provider>` → copy a model baseline into ground truth.
- `POST /api/papers/{paper}/export` → assembles `ground_truth/<paper>/results.json`.
- `POST /api/process` → 501 (future pipeline trigger).

## Modules

| File               | Responsibility                                               |
|--------------------|--------------------------------------------------------------|
| `config.py`        | Env-driven settings                                          |
| `models_bridge.py` | The one place importing the project's Pydantic models        |
| `flags.py`         | Confidence flags (extraction + metadata levels)              |
| `store.py`         | Source reads, ground-truth writes (baseline+edits), matching |
| `app.py`           | Routes, validation→422, crop serving, export                 |
