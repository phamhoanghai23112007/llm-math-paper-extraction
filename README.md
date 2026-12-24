# LLM Extraction & Consolidation of Student Math Papers

Research internship project at A\*STAR, in collaboration with NIE (Singapore).
The project benchmarks and improves the automatic extraction of structured data
(calculations, answers, bar models) from scanned primary-school math papers
using several vision LLMs, and adds a **consolidator** that reconciles their
outputs into a single result that is more accurate than any one model.

## The three pillars

1. **Extraction pipeline** — `src/`
   Runs the vision LLMs over each paper, crops question regions, and extracts
   structured fields into pydantic schemas. Providers: `claude-sonnet-4-6`,
   `gemini-3.5-flash`, `gpt-5.4`.

2. **Ground-truth review tool** — `review_backend/`
   FastAPI + HTML interface for a human reviewer to turn model outputs into a
   provider-neutral gold standard (one correct answer per paper). See
   `review_backend/README.md`.

3. **Evaluation & consolidator** — `eval/`
   A tiered, column-aware evaluation framework (scored against GT, faithful to
   what the pupil wrote), plus the consolidator: `consolidate → judge → assemble`.
   The consolidator runs all three models, an image-grounded judge resolves
   disputed fields, and a deterministic assembler emits a full `result.json`.

## Headline result (14 papers)

The consolidated output is the **best or tied-best on every sub-task**, ahead of
each single model:

| sub-task | Claude | Gemini | GPT | **Consolidated** |
|---|---|---|---|---|
| Calc (full) | 0.85 | 0.90 | 0.71 | **0.96** |
| Operator | 0.97 | 0.97 | 0.86 | **0.99** |
| Operands | 0.89 | 0.95 | 0.76 | **0.97** |
| Result | 0.92 | 0.91 | 0.79 | **0.97** |
| Answer value | 0.84 | 0.93 | 0.69 | **0.95** |
| Answer label | 0.92 | 0.96 | 0.75 | **0.96** |
| Layout | 0.91 | 0.88 | 0.76 | **0.94** |
| Rename | 0.78 | 0.93 | 0.72 | **0.93** |
| Long division | 0.92 | 0.82 | 0.86 | **0.97** |

Key lesson: the image-grounded judge helps on **scalar** fields but hurts on
**structured 2-D** fields (the long-division grid, the vertical/horizontal
layout pair) — those are reconciled deterministically (whole-grid plurality vote,
de-duplication, twin-splitting) instead.

## Repository layout

```
src/              extraction pipeline (extractors/, prompts/, pyd_models/, pipeline.py)
review_backend/   ground-truth review tool (FastAPI + static/index.html)
eval/             evaluation framework and consolidator
eval/figures/     result charts
```

### eval/ files

Core (needed to reproduce results):
`consolidate.py`, `judge.py`, `assemble.py`, `eval_calc.py`, `eval_answer.py`,
`eval_consolidated.py`, `calibration.py`, `crop_utils.py`, `analysis.ipynb`.

Utilities: `debias_gt.py`, `make_silver_gt.py`, `make_figures.py`, `sc_merge.py`,
`bench_2d.py`.

## Data

The scanned student papers, the reviewed ground truth and all model outputs are
**not included** in this repository. They are research data collected from
primary-school pupils and cannot be redistributed.

To run the pipeline on your own material, place PDFs in `data/`; outputs are
written to `output/<model>/` and ground truth to `output/ground_truth/`, which is
the layout the evaluation scripts expect. The image examples used for few-shot
prompting are not included either; without them the prompts fall back to the
text part of each example.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in the API keys
```

## Running

A `Makefile` wraps every step (`make help` lists the targets):

```bash
make extract PROVIDER=gemini MODEL=gemini-3.5-flash   # [LLM] extraction -> output/<MODEL>/
make judge          # [LLM] image-grounded judge -> decision.json
make assemble       # judge decisions -> result.json
make eval           # headline consolidated-vs-models table
make csv figures    # CSV for the notebook + result charts
```

Targets marked `[LLM]` call the model APIs and need `.env`; the others are
deterministic and run offline.

Single paper from the command line:
`python src/main.py data/paper.pdf --output-dir output/gemini-3.5-flash --provider gemini`.

Ground-truth review tool: `cd review_backend && uvicorn app:app --reload`
(see `review_backend/README.md`).

## Notes

- Ground truth follows a faithfulness principle: it records *what the pupil
  wrote*, not what is mathematically correct.
- Never commit `.env`; only `.env.example` is tracked.

## Contributors

- Pham Hoang Hai ([@phamhoanghai23112007](https://github.com/phamhoanghai23112007))
- [@pgphuc0408](https://github.com/pgphuc0408)
