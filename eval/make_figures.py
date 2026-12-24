"""
make_figures.py — generate result charts (PNG) from eval_results.csv.
Outputs to eval/figures/ . Run:  python3 make_figures.py
"""
import csv
from collections import defaultdict
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

FIG = Path("figures"); FIG.mkdir(exist_ok=True)
rows = list(csv.DictReader(open("eval_results.csv", encoding="utf-8")))
PROV = ["gemini-3.5-flash", "claude-sonnet-4-6", "gpt-5.4"]
COL = {"gemini-3.5-flash": "#1a9850", "claude-sonnet-4-6": "#4575b4", "gpt-5.4": "#d73027"}


def truthy(v):
    return str(v).strip().lower() in ("true", "1")


# ---------- 1. Accuracy by model (calc fully + answer value) ----------
acc = {p: {} for p in PROV}
for kind, flag in [("calc", "Calculation"), ("answer", "Answer")]:
    for p in PROV:
        sub = [r for r in rows if r["kind"] == kind and r["provider"] == p]
        acc[p][flag] = sum(truthy(r["correct"]) for r in sub) / len(sub) if sub else 0

cats = ["Calculation", "Answer"]
x = range(len(cats)); w = 0.25
fig, ax = plt.subplots(figsize=(7, 4.2))
for i, p in enumerate(PROV):
    vals = [acc[p][c] for c in cats]
    bars = ax.bar([xi + (i-1)*w for xi in x], vals, w, label=p, color=COL[p])
    for b, v in zip(bars, vals):
        ax.text(b.get_x()+b.get_width()/2, v+0.01, f"{v:.0%}", ha="center", fontsize=9)
ax.set_xticks(list(x)); ax.set_xticklabels(cats); ax.set_ylim(0, 1.05)
ax.set_ylabel("Accuracy (fully correct)"); ax.set_title("Extraction accuracy by model")
ax.legend(fontsize=8); plt.tight_layout(); plt.savefig(FIG/"accuracy.png", dpi=150); plt.close()
print("ACCURACY:", {p: {c: round(acc[p][c], 3) for c in cats} for p in PROV})

# ---------- 2. Accuracy by operator (calc) ----------
ops = ["+", "-", "*", "/"]
opacc = {p: {} for p in PROV}
for p in PROV:
    for op in ops:
        sub = [r for r in rows if r["kind"] == "calc" and r["provider"] == p and r["operator"] == op]
        opacc[p][op] = sum(truthy(r["correct"]) for r in sub) / len(sub) if sub else 0

x = range(len(ops))
fig, ax = plt.subplots(figsize=(7, 4.2))
for i, p in enumerate(PROV):
    vals = [opacc[p][o] for o in ops]
    ax.bar([xi + (i-1)*w for xi in x], vals, w, label=p, color=COL[p])
ax.set_xticks(list(x)); ax.set_xticklabels(["+", "−", "×", "÷"]); ax.set_ylim(0, 1.05)
ax.set_ylabel("Accuracy (fully correct)"); ax.set_title("Calculation accuracy by operator")
ax.legend(fontsize=8); plt.tight_layout(); plt.savefig(FIG/"per_operator.png", dpi=150); plt.close()
print("PER-OPERATOR:", {p: {o: round(opacc[p][o], 3) for o in ops} for p in PROV})

# ---------- 3. Error taxonomy (calc, excluding correct) ----------
types = ["missed", "extraction_failure", "operator_confusion",
         "operand_misread", "result_error", "operand+result_error"]
tax = {p: {t: 0 for t in types} for p in PROV}
for r in rows:
    if r["provider"] in tax and r["kind"] == "calc" and r["error_type"] in types:
        tax[r["provider"]][r["error_type"]] += 1

fig, ax = plt.subplots(figsize=(7.5, 4.2))
bottom = {p: 0 for p in PROV}
palette = ["#777777", "#d73027", "#fc8d59", "#fee090", "#91bfdb", "#4575b4"]
for t, c in zip(types, palette):
    vals = [tax[p][t] for p in PROV]
    ax.bar(PROV, vals, bottom=[bottom[p] for p in PROV], label=t, color=c)
    for p in PROV:
        bottom[p] += tax[p][t]
ax.set_ylabel("Error count"); ax.set_title("Calculation errors by type")
ax.legend(fontsize=7, ncol=2); plt.xticks(fontsize=8)
plt.tight_layout(); plt.savefig(FIG/"error_taxonomy.png", dpi=150); plt.close()
print("TAXONOMY:", {p: tax[p] for p in PROV})
print("\nSaved 3 figures to", FIG.resolve())
