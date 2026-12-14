import json

from scripts.evaluate import EVAL, report, score


def _truths() -> dict:
    return json.loads((EVAL / "truth.json").read_text(encoding="utf-8"))


def test_sample_set_is_complete():
    truths = _truths()
    assert len(truths) >= 20
    assert all((EVAL / "invoices" / name).is_file() for name in truths)


def test_perfect_answers_score_fully():
    truths = _truths()
    results = {
        name: {"extracted_data": t, "line_items": t["line_items"], "seconds": 1.0}
        for name, t in truths.items()
    }
    assert all(c == p == e for c, p, e in score(truths, results).values())
    assert "precision 100.0%, recall 100.0%" in report(truths, results, "fake")


def test_wrong_missing_and_extra_values():
    name, truth = next(iter(_truths().items()))
    data = {**truth, "invoice_number": truth["invoice_number"].replace("-", " ").lower()}
    data.update(grand_total=truth["grand_total"] + 1, currency=None)
    extra = [*truth["line_items"], {"description": "made up", "quantity": 1}]
    counts = score({name: truth}, {name: {"extracted_data": data, "line_items": extra}})

    assert counts["invoice_number"] == [1, 1, 1]  # punctuation and case do not matter
    assert counts["grand_total"] == [0, 1, 1]
    assert counts["currency"] == [0, 0, 1]
    lines = len(truth["line_items"])
    assert counts["line quantity"] == [lines, lines + 1, lines]


def test_failed_invoice_counts_against_recall():
    name, truth = next(iter(_truths().items()))
    counts = score({name: truth}, {name: {"error": "bad reply"}})
    assert counts["grand_total"] == [0, 0, 1]
