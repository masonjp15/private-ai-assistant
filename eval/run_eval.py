"""Score the assistant against questions your "customer" wrote.

Usage: python eval/run_eval.py --key YOUR_API_KEY --label baseline
Writes eval/results-<label>.md (scores + every answer), so runs can be compared.
"""
import argparse
import csv
import time
from pathlib import Path

import httpx

HERE = Path(__file__).parent
REFUSALS = (
    "don't know", "do not know", "not contain", "not mention", "no information",
    "not specif", "not provided", "not available", "isn't in", "is not in", "not included",
)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--key", required=True)
    p.add_argument("--label", default="run", help="name for this run, e.g. baseline or v2-chunk-headers")
    args = p.parse_args()

    with open(HERE / "questions.csv", newline="") as f:
        questions = list(csv.DictReader(f))

    rows, total_kw, total_src, total_time = [], 0, 0, 0.0
    for q in questions:
        start = time.time()
        r = httpx.post(
            f"{args.url}/ask",
            json={"question": q["question"]},
            headers={"Authorization": f"Bearer {args.key}"},
            timeout=300,
        )
        r.raise_for_status()
        elapsed = time.time() - start
        data = r.json()
        answer = data["answer"].lower().replace("’", "'")
        if q["expected_source"]:
            keywords = [k.strip().lower() for k in q["expected_keywords"].split(";") if k.strip()]
            kw_hit = all(k in answer for k in keywords)
        else:
            # not in the docs: pass if the assistant declines instead of making something up
            kw_hit = any(m in answer for m in REFUSALS)
        # blank expected_source = a question the docs can't answer; skip the source check
        src_hit = (not q["expected_source"]) or q["expected_source"] in data["sources"]
        total_kw += kw_hit
        total_src += src_hit
        total_time += elapsed
        rows.append((q, data, kw_hit, src_hit, elapsed))
        print(f"{'PASS' if kw_hit else 'FAIL'}  {elapsed:5.1f}s  {q['question']}")

    n = len(rows)
    summary = [
        f"- Questions: {n}",
        f"- Answer accuracy (all expected keywords present): {total_kw}/{n} ({100*total_kw/n:.0f}%)",
        f"- Retrieval accuracy (right source document found): {total_src}/{n} ({100*total_src/n:.0f}%)",
        f"- Average latency: {total_time/n:.1f}s",
    ]
    lines = [f"# Evaluation results: {args.label}", ""] + summary + [
        "",
        "| Question | Answer correct | Right source | Seconds |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {q['question']} | {'yes' if k else 'no'} | {'yes' if s else 'no'} | {t:.1f} |"
        for q, _, k, s, t in rows
    ]
    lines += ["", "## Answers", ""]
    for q, data, k, s, _ in rows:
        flat = " ".join(data["answer"].split())
        lines += [
            f"### {'PASS' if k else 'FAIL'}: {q['question']}",
            f"- Expected keywords: `{q['expected_keywords']}` from `{q['expected_source'] or '(not in docs)'}`",
            f"- Sources returned: {', '.join(data['sources']) or '(none)'}",
            f"- Answer: {flat}",
            "",
        ]
    out = HERE / f"results-{args.label}.md"
    out.write_text("\n".join(lines) + "\n")
    print("\n" + "\n".join(summary))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
