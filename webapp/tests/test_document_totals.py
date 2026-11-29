"""Check the same source evidence through the matcher, uploads and SAAF skill."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.matcher import MAX_AMOUNT, three_way_match
from app.services.parsers import ParseError
from app.skills.three_way_match_skill import run


@pytest.fixture
def documents(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    common_header = {"po_number": "PO-1", "supplier": "Voorbeeld BV"}
    priced_rows = [
        {"line_number": 1, "sku": "A", "quantity": 50, "unit_price": 24.5, "line_total": 1225},
        {"line_number": 2, "sku": "B", "quantity": 20, "unit_price": 89, "line_total": 1780},
        {"line_number": 3, "sku": "C", "quantity": 100, "unit_price": 3.75, "line_total": 375},
    ]
    return (
        {**common_header, "document_number": "PO-1", "lines": [dict(row) for row in priced_rows]},
        {**common_header, "document_number": "GRN-1", "lines": [
            {key: row[key] for key in ("line_number", "sku", "quantity")}
            for row in priced_rows
        ]},
        {**common_header, "document_number": "INV-1", "lines": priced_rows},
    )


def _entry_points(documents):
    names = ("po.json", "grn.json", "invoice.json")
    contents = [json.dumps(doc).encode() for doc in documents]
    fields = ("po_file", "grn_file", "invoice_file")
    direct = three_way_match(*documents).to_dict()
    response = TestClient(app).post("/api/match", files={
        field: (name, content, "application/json")
        for field, name, content in zip(fields, names, contents)
    })
    assert [json.dumps(doc).encode() for doc in documents] == contents
    return direct, response, run(
        *contents, po_filename=names[0], grn_filename=names[1], invoice_filename=names[2],
    )


def _assert_result(documents, verdict, total):
    direct, response, skill = _entry_points(documents)
    skill_report = asyncio.run(skill)["match_report"]
    assert response.status_code == 200, response.text
    for report in (direct, response.json(), skill_report):
        assert report["result"] == verdict
        assert report["po_total"] == report["po"]["total"] == total
        assert report["grn_total"] is report["grn"]["total"] is None
        assert report["header_issues"] == direct["header_issues"]
    return direct


@pytest.mark.parametrize("metadata", [{}, {"total_stated": False, "lines_sum": 4000}])
def test_statement_is_checked_against_source_rows(documents, metadata):
    po, grn, inv = documents
    po.update(total=4000, **metadata)
    inv.update(total=4000, **metadata)
    report = _assert_result(documents, "FAIL", 4000)
    assert sum("som van de regels" in issue for issue in report["header_issues"]) == 2
    assert report["totals_discrepancy"] == 0


@pytest.mark.parametrize("value", [MAX_AMOUNT + 1, MAX_AMOUNT * 1.2])
def test_oversize_declared_total_is_rejected_even_if_matching_row_sum(documents, value):
    po, grn, inv = documents
    if value == MAX_AMOUNT * 1.2:
        _use_large_rows(po, grn, inv)
    po.update(total=value, total_stated=False, lines_sum=value)
    direct, response, skill = _entry_points(documents)
    with pytest.raises(ParseError, match="onrealistisch groot"):
        asyncio.run(skill)
    assert direct["result"] == "FAIL"
    assert direct["po_total"] is None
    assert any("geen geldig niet-negatief documenttotaal" in i for i in direct["header_issues"])
    assert response.status_code == 400
    assert "onrealistisch groot" in response.json()["error"]


def test_correct_statement_ignores_caller_sum_and_derives_blank_invoice_total(documents):
    po, grn, inv = documents
    po.update(total=3380, total_stated=True, lines_sum=4000)
    grn["total"] = None
    inv.update(total="", total_stated=True, lines_sum=88)
    report = _assert_result(documents, "MATCH", 3380)
    assert report["inv_total"] == report["inv"]["total"] == 3380


def _use_large_rows(po, grn, inv):
    for document in (po, grn, inv):
        del document["lines"][2:]
        for row in document["lines"]:
            row["quantity"] = 1
            if document is not grn:
                row.update(unit_price=600_000_000_000, line_total=600_000_000_000)


def test_large_unstated_total_is_derived_from_valid_rows(documents):
    _use_large_rows(*documents)
    report = _assert_result(documents, "MATCH", 1_200_000_000_000)
    assert report["inv_total"] == report["inv"]["total"] == 1_200_000_000_000


def test_missing_source_total_and_rows_cannot_be_supplied_by_metadata(documents):
    po, _, _ = documents
    for row in po["lines"]:
        del row["line_total"]
    po.update(total_stated=True, lines_sum=3380)
    report = _assert_result(documents, "FAIL", None)
    assert "Inkooporder bevat geen documenttotaal en geen regeltotalen." in report["header_issues"]
