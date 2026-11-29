"""Exercise the real Gemini SDK response envelopes without network access."""

import json
from collections import deque

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types

from app.main import app
from conftest import SAMPLES

_ARGS = {"price_tolerance": 0.5, "qty_tolerance": 0, "total_tolerance": 1}


def _tool_call(**metadata):
    return {"functionCall": {"name": "three_way_match", "args": dict(_ARGS), **metadata}}


def _narrative():
    return {
        "summary": "Review the invoice price discrepancy.",
        "risk_level": "HIGH",
        "ai_tolerances": {**_ARGS, "rationale": "Synthetic review."},
        "findings": [],
        "patterns": [],
        "overall_recommendation": "Compare the invoice against the order.",
    }


def _answer(*parts, role="model"):
    return {"candidates": [{"content": {"role": role, "parts": list(parts)}, "finishReason": "STOP"}]}


@pytest.fixture
def native_review(monkeypatch):
    sdk_client = genai.Client
    responses = deque()
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=responses.popleft())

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport, TestClient(app) as client:
        monkeypatch.setenv("GEMINI_API_KEY", "synthetic-only")
        monkeypatch.setattr(genai, "Client", lambda **kwargs: sdk_client(
            **kwargs, http_options=types.HttpOptions(httpx_client=transport)))

        def run(*replies):
            responses.extend(replies)
            files = {
                field: (name, (SAMPLES / name).read_bytes(), "text/csv")
                for field, name in (("po_file", "po_sample.csv"), ("grn_file", "grn_sample.csv"),
                                    ("invoice_file", "invoice_mismatch.csv"))
            }
            response = client.post("/api/match/explain", files=files)
            assert response.status_code == 200, response.text
            log = response.json()
            assert log["match_report"]["result"] == "FAIL"
            return log, requests

        yield run


def test_native_completed_tool_and_visible_split_answer(native_review):
    signature = "dGhvdWdodC1zaWduYXR1cmU="
    call = {**_tool_call(id="audit-call"), "thoughtSignature": signature}
    text = json.dumps(_narrative())
    log, requests = native_review(
        _answer({"thought": True, "text": "Synthetic internal reasoning."}, call),
        _answer({"thought": True, "text": "A different internal note."},
                {"text": text[:43]}, {"text": text[43:]}),
    )
    assert log["ai"]["status"] == "ok"
    assert log["audit_narrative"] == _narrative()
    assert len(log["ai_tool_calls"]) == len(requests) == 2
    history = requests[1]["contents"]
    assert history[-2]["parts"][-1]["thoughtSignature"] == signature
    assert history[-1]["parts"][0]["functionResponse"]["id"] == "audit-call"


@pytest.mark.parametrize("parts,role", [
    ([{"thought": True, "text": json.dumps(_narrative())}], "model"),
    ([{"functionResponse": {"name": "three_way_match", "response": {}}},
      {"text": json.dumps(_narrative())}], "model"),
    ([{"toolCall": {"toolType": "GOOGLE_SEARCH_WEB", "args": {}}},
      {"text": json.dumps(_narrative())}], "model"),
    ([{"text": json.dumps(_narrative())}], "user"),
])
def test_native_final_requires_visible_model_text_only(native_review, parts, role):
    log, requests = native_review(_answer(_tool_call()), _answer(*parts, role=role))
    assert log["ai"]["status"] == "rejected"
    assert log["audit_narrative"] is None
    assert len(requests) == 2


@pytest.mark.parametrize("metadata", [
    {"willContinue": True},
    {"willContinue": False},
    {"partialArgs": [{"jsonPath": "$.qty_tolerance", "numberValue": 0, "willContinue": True}]},
])
def test_native_incomplete_tool_is_stopped_before_advisory_run(native_review, metadata):
    log, requests = native_review(_answer(_tool_call(**metadata)))
    assert log["ai"]["status"] == "rejected"
    assert log["ai"]["reason"] == "unsupported streaming metadata in three_way_match call"
    assert log["audit_narrative"] is None
    assert len(log["ai_tool_calls"]) == len(requests) == 1


@pytest.mark.parametrize("missing", ["findings", "patterns"])
def test_native_answer_requires_explicit_arrays(native_review, missing):
    narrative = _narrative()
    del narrative[missing]
    log, requests = native_review(_answer(_tool_call()), _answer({"text": json.dumps(narrative)}))
    assert log["ai"]["status"] == "rejected"
    assert missing in log["ai"]["reason"]
    assert log["audit_narrative"] is None
    assert len(requests) == 2


@pytest.mark.parametrize("value", ["0.5", False])
def test_native_answer_rejects_coerced_tolerances(native_review, value):
    narrative = _narrative()
    narrative["ai_tolerances"]["price_tolerance"] = value
    log, requests = native_review(_answer(_tool_call()), _answer({"text": json.dumps(narrative)}))
    assert log["ai"]["status"] == "rejected"
    assert "price_tolerance" in log["ai"]["reason"]
    assert log["audit_narrative"] is None
    assert len(requests) == 2
