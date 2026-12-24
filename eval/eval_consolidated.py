"""Definitive evaluation of the CONSOLIDATED system as a provider, against each
single LLM and a plain majority-vote baseline, on all sub-tasks.

Column-aware, GT-scored, pooled where appropriate. Prints one table with the
best cell per row starred, plus a verdict (does consolidated beat the best single
model, and does it beat majority — the judge's own value).

Run from eval/:   python eval_consolidated.py
"""
import eval_calc as ec, eval_answer as ea, consolidate as co
from pathlib import Path
from collections import Counter

ROOT = Path("../output").resolve(); GT = "ground_truth"
COMMITTEE = ["claude-sonnet-4-6", "gemini-3.5-flash", "gpt-5.4"]
PRETTY = {"claude-sonnet-4-6": "Claude", "gemini-3.5-flash": "Gemini3.5", "gemini-3.6-flash": "Gemini3.6",
          "gpt-5.4": "GPT", "MAJORITY": "Majority",
          "consolidated": "CON_gemini", "consolidated_gpt56": "CON_gpt", "consolidated_gm36": "CON_gm36"}
PAPERS = sorted(n.name for n in (ROOT / GT).iterdir()
                if n.is_dir() and (n / "problems").is_dir())


def f1(tp, g, p):
    pr = tp / p if p else 1.0; rc = tp / g if g else 1.0
    return 2 * pr * rc / (pr + rc) if (pr + rc) else 0.0
def mi(a, b): return sum((Counter(a) & Counter(b)).values())


def _majority_calc(paper, pid):
    case = co.consolidate_problem(paper, pid, COMMITTEE); out = []
    for sl in case["calc"]:
        if len(sl["providers_present"]) < 2:
            continue
        s = {}
        for f in ("operator", "operand_1", "operand_2", "result", "rename",
                  "has_vertical", "has_horizontal", "long_div"):
            vals = list(sl["fields"][f]["by_provider"].values())
            key = Counter(co._key(v) for v in vals).most_common(1)[0][0]
            s[f] = next(v for v in vals if co._key(v) == key)
        out.append(s)
    return out


def _majority_ans(paper, pid):
    case = co.consolidate_problem(paper, pid, COMMITTEE); out = []
    for sl in case["answer"]:
        if len(sl["providers_present"]) < 2:
            continue
        d = {}
        for f in ("value", "label"):
            vals = list(sl["fields"][f]["by_provider"].values())
            key = Counter(co._key(v) for v in vals).most_common(1)[0][0]
            d[f] = next(v for v in vals if co._key(v) == key)
        out.append({"value": d["value"], "label": d["label"], "is_final": True, "crossed": False})
    return out


def _load(pv, paper, pid):
    if pv == "MAJORITY":
        return _majority_calc(paper, pid), _majority_ans(paper, pid)
    calc = ec.flatten_calc_steps(ec.load_problem(ROOT/pv/paper/"problems"/f"problem_{pid:03d}"/"result.json") or {})
    af = ea.load_problem(ROOT/pv/paper/"problems"/f"problem_{pid:03d}"/"result.json")
    ans = ea.flatten_final_answers(af) if af else []
    return calc, ans


def evaluate(pv):
    n = cf = opok = opdok = resok = vok = hok = 0
    rg = rp = rtp = 0; lg = lp = ltp = 0
    an = avok = alok = 0
    for paper in PAPERS:
        gd = ROOT / GT / paper
        for pid in ec.gt_problem_ids(gd):
            gcalc = ec.flatten_calc_steps(ec.load_problem(gd/"problems"/f"problem_{pid:03d}"/"result.json") or {})
            gans = ea.flatten_final_answers(ea.load_problem(gd/"problems"/f"problem_{pid:03d}"/"result.json") or {})
            pcalc, pans = _load(pv, paper, pid)
            for i, j, _ in ec.greedy_match(gcalc, pcalc):
                g, p = gcalc[i], pcalc[j]; n += 1
                opok += g.get("operator") == p.get("operator")
                opdok += (g.get("operand_1") == p.get("operand_1") and g.get("operand_2") == p.get("operand_2"))
                resok += g.get("result") == p.get("result")
                vok += g.get("has_vertical") == p.get("has_vertical")
                hok += g.get("has_horizontal") == p.get("has_horizontal")
                cf += (g.get("operator") == p.get("operator")
                       and g.get("operand_1") == p.get("operand_1") and g.get("operand_2") == p.get("operand_2")
                       and g.get("result") == p.get("result"))
            gm = [m for s in gcalc for m in ec._rename_marks(s.get("rename"))]
            pm = [m for s in pcalc for m in ec._rename_marks(s.get("rename"))]
            rg += len(gm); rp += len(pm); rtp += mi(gm, pm)
            gc = [x for s in gcalc for x in ec._ld_cells(s.get("long_div") or [])]
            pc = [x for s in pcalc for x in ec._ld_cells(s.get("long_div") or [])]
            lg += len(gc); lp += len(pc); ltp += mi(gc, pc)
            for i, j, _ in ea.greedy_match(gans, pans):
                an += 1
                avok += ea.norm_value(gans[i].get("value")) == ea.norm_value(pans[j].get("value"))
                alok += ea.norm_label(gans[i].get("label")) == ea.norm_label(pans[j].get("label"))
    return {
        "Calc-full": cf/n, "Operator": opok/n, "Operands": opdok/n, "Result": resok/n,
        "Layout": (vok+hok)/(2*n), "Rename": f1(rtp, rg, rp), "LongDiv": f1(ltp, lg, lp),
        "AnswerVal": avok/an if an else 0, "AnswerLbl": alok/an if an else 0,
    }


def main():
    provs = COMMITTEE + ["MAJORITY", "consolidated"]
    res = {pv: evaluate(pv) for pv in provs}
    metrics = list(next(iter(res.values())).keys())

    hdr = f"{'metric':11}" + "".join(f"{PRETTY[p]:>13}" for p in provs)
    print(f"Consolidated vs single LLMs vs majority — {len(PAPERS)} papers\n")
    print(hdr); print("-" * len(hdr))
    for m in metrics:
        best = max(res[p][m] for p in provs)
        row = f"{m:11}"
        for p in provs:
            v = res[p][m]
            row += f"{(f'{v:.2f}' + ('*' if abs(v-best) < 1e-9 else '')):>13}"
        print(row)

    # verdict
    print("\nVerdict (consolidated vs best SINGLE model, and vs majority):")
    for m in metrics:
        con = res["consolidated"][m]
        best_single = max(res[p][m] for p in COMMITTEE)
        maj = res["MAJORITY"][m]
        d1 = con - best_single; d2 = con - maj
        tag = "WIN" if d1 > 0.005 else ("tie" if abs(d1) <= 0.005 else "below")
        print(f"  {m:11} CON {con:.2f} | best-single {best_single:.2f} ({tag} {d1:+.2f}) | majority {maj:.2f} ({d2:+.2f})")


if __name__ == "__main__":
    main()
