"""Measure extraction accuracy on the synthetic invoices and write docs/ACCURACY.md.

Calls the real AI model, so run it by hand: python scripts/evaluate.py
Answers are saved in data/eval_results.json, so a run stopped by a rate limit carries on
where it left off. Use --fresh to ask the model again for every invoice.
"""

from __future__ import annotations

import argparse
import json
import time
import unicodedata
from datetime import date
from pathlib import Path

from app.core.llm_client import llm_client
from app.services.extractor import InvalidExtractionError, extract_invoice_data
from app.services.preprocessor import convert_to_images

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "tests" / "eval"
RESULTS = ROOT / "data" / "eval_results.json"
REPORT = ROOT / "docs" / "ACCURACY.md"

FIELDS = [
    "invoice_number", "invoice_type", "issue_date", "due_date", "currency", "po_number",
    "vendor_name", "vendor_tax_id", "vendor_bank_iban", "customer_name",
    "subtotal", "tax_total", "grand_total",
]  # fmt: skip
LINE_FIELDS = ["description", "quantity", "unit_price", "net_amount"]
IDENTIFIERS = {"invoice_number", "po_number", "vendor_tax_id", "vendor_bank_iban"}


def same(field: str, expected: object, got: object) -> bool:
    if isinstance(expected, (int, float)):
        return isinstance(got, (int, float)) and abs(expected - got) < 0.005
    a, b = (unicodedata.normalize("NFKC", str(v)).casefold() for v in (expected, got))
    if field in IDENTIFIERS:
        return [c for c in a if c.isalnum()] == [c for c in b if c.isalnum()]
    return " ".join(a.split()) == " ".join(b.split())


def score(truths: dict, results: dict) -> dict[str, list[int]]:
    """Count [correct, predicted, expected] per field. A failed invoice predicts nothing."""
    counts = {f: [0, 0, 0] for f in FIELDS + [f"line {f}" for f in LINE_FIELDS]}

    def count(key: str, field: str, expected: object, got: object) -> None:
        counts[key][2] += expected is not None
        counts[key][1] += got is not None
        counts[key][0] += expected is not None and got is not None and same(field, expected, got)

    for name, truth in truths.items():
        if name not in results:
            continue
        data = results[name].get("extracted_data") or {}
        for field in FIELDS:
            count(field, field, truth[field], data.get(field))
        # ponytail: lines are paired by position, so one missed row also marks the rows after it
        got_lines = results[name].get("line_items") or []
        want_lines = truth["line_items"]
        for i in range(max(len(got_lines), len(want_lines))):
            want = want_lines[i] if i < len(want_lines) else {}
            got = got_lines[i] if i < len(got_lines) else {}
            for field in LINE_FIELDS:
                count(f"line {field}", field, want.get(field), got.get(field))
    return counts


def percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "-"


def report(truths: dict, results: dict, model: str) -> str:
    done = [results[n] for n in truths if n in results]
    failed = [n for n in truths if n in results and results[n].get("error")]
    counts = score(truths, results)
    totals = [sum(c[i] for c in counts.values()) for i in range(3)]
    with_tokens = [r["tokens"] for r in done if r.get("tokens")]
    lines = [
        "# Extraction accuracy",
        "",
        f"Measured {date.today().isoformat()} with `{model}` on {len(done)} of {len(truths)} "
        "synthetic invoices (English, German, French, Spanish; PDF, PNG and simulated scans).",
        "Synthetic invoices are cleaner than real ones, so expect lower numbers in real use.",
        "",
        "- **Precision:** of the values the model returned, how many are correct.",
        "- **Recall:** of the values on the invoice, how many the model returned correctly.",
        "- Invoices with no usable answer count against recall.",
        "",
        f"**Overall:** precision {percent(totals[0], totals[1])}, "
        f"recall {percent(totals[0], totals[2])}.",
        f"**Invoices with no usable answer:** {len(failed)}.",
        f"**Average time:** {sum(r['seconds'] for r in done) / max(len(done), 1):.1f} s per invoice.",
        "**Average tokens:** "
        + (f"{sum(with_tokens) // len(with_tokens)}" if with_tokens else "not reported")
        + " per invoice.",
        "",
        "| Field | Correct | Precision | Recall |",
        "|-------|---------|-----------|--------|",
    ]
    lines += [
        f"| {field} | {c} of {expected} | {percent(c, predicted)} | {percent(c, expected)} |"
        for field, (c, predicted, expected) in counts.items()
    ]
    lines += ["", "Run again with `python scripts/evaluate.py --fresh`.", ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true", help="ignore saved answers")
    args = parser.parse_args()

    truths = json.loads((EVAL / "truth.json").read_text(encoding="utf-8"))
    saved = {}
    if RESULTS.exists() and not args.fresh:
        saved = json.loads(RESULTS.read_text(encoding="utf-8"))
    # Answers from another model must not be mixed into this report.
    results = saved.get("results", {}) if saved.get("model") == llm_client.model else {}
    RESULTS.parent.mkdir(exist_ok=True)

    for name in truths:
        if name in results:
            continue
        images = convert_to_images((EVAL / "invoices" / name).read_bytes(), name.rsplit(".", 1)[-1])
        tokens, started = llm_client.tokens_used, time.perf_counter()
        try:
            answer = extract_invoice_data(images)
            answer = {key: answer[key] for key in ("extracted_data", "line_items")}
        except InvalidExtractionError as exc:
            answer = {"error": str(exc)}
        except RuntimeError as exc:  # API unreachable or rate limited: keep what we have
            print(f"{name}: stopped, {exc}")
            break
        answer["seconds"] = round(time.perf_counter() - started, 1)
        answer["tokens"] = llm_client.tokens_used - tokens
        results[name] = answer
        RESULTS.write_text(
            json.dumps({"model": llm_client.model, "results": results}, default=str), "utf-8"
        )
        print(f"{name}: {answer.get('error', 'ok')} ({answer['seconds']} s)", flush=True)

    if results:
        REPORT.write_text(report(truths, results, llm_client.model), encoding="utf-8")
        print(f"{len(results)} of {len(truths)} scored. Report: {REPORT}")


if __name__ == "__main__":
    main()
