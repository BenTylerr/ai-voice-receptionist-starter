import json
import os
from pathlib import Path

import pytest

os.environ["ROUTER_DB_PATH"] = "test_router.db"
os.environ.pop("BLAND_WEBHOOK_SECRET", None)

import app as router  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SAMPLE = Path(__file__).resolve().parent.parent / "sample_webhook.json"


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(router, "DB_PATH", str(tmp_path / "test.db"))
    yield


@pytest.fixture
def client():
    return TestClient(router.app)


def load_sample() -> dict:
    return json.loads(SAMPLE.read_text())


def make_call(call_id: str, caller_lines: list[str], **extra) -> dict:
    payload = {
        "call_id": call_id,
        "from": "caller-demo-0142",
        "call_length": 1.5,
        "transcripts": [{"user": "user", "text": line} for line in caller_lines],
    }
    payload.update(extra)
    return payload


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_sample_leak_call_is_escalated(client):
    res = client.post("/webhooks/bland", json=load_sample())
    assert res.status_code == 200
    body = res.json()
    assert body["duplicate"] is False
    assert body["lead"]["intent"] == "emergency"
    assert body["route"] == "human_escalation"
    assert body["lead"]["name"] == "Dana"
    assert "escalation" in body["actions"]

    queue = client.get("/escalations").json()
    assert [q["call_id"] for q in queue] == ["demo-call-0001"]


def test_booking_call_routes_to_booking(client):
    payload = make_call(
        "call-booking",
        ["I'd like to book an appointment for a maintenance visit."],
        variables={"name": "Sam", "email": "sam@example.com"},
    )
    body = client.post("/webhooks/bland", json=payload).json()
    assert body["lead"]["intent"] == "booking"
    assert body["route"] == "booking_request"
    assert body["lead"]["score"] >= 60
    assert body["actions"]["booking"]["status"] == "pending_confirmation"


def test_quote_call_syncs_to_crm(client):
    payload = make_call(
        "call-quote",
        ["Can I get a quote for an installation?"],
        variables={"name": "Lee", "email": "lee@example.com"},
    )
    body = client.post("/webhooks/bland", json=payload).json()
    assert body["lead"]["intent"] == "quote"
    assert body["route"] == "crm_sync"
    assert body["actions"]["crm"]["idempotency_key"] == "bland-call-call-quote"


def test_vague_call_goes_to_nurture(client):
    payload = {"call_id": "call-vague", "call_length": 0.3,
               "transcripts": [{"user": "user", "text": "Just wondering what you guys do."}]}
    body = client.post("/webhooks/bland", json=payload).json()
    assert body["lead"]["intent"] == "general"
    assert body["route"] == "nurture"


def test_complaint_always_escalates(client):
    payload = make_call("call-complaint", ["I have a complaint about my last visit."])
    body = client.post("/webhooks/bland", json=payload).json()
    assert body["route"] == "human_escalation"


def test_retry_is_idempotent(client):
    payload = load_sample()
    first = client.post("/webhooks/bland", json=payload).json()
    second = client.post("/webhooks/bland", json=payload).json()
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert second["route"] == first["route"]
    assert len(client.get("/escalations").json()) == 1


def test_agent_speech_does_not_drive_intent(client):
    payload = {
        "call_id": "call-agent-words",
        "from": "caller-demo-0142",
        "call_length": 1.2,
        "transcripts": [
            {"user": "assistant", "text": "Is this an emergency?"},
            {"user": "user", "text": "No, I just want a quote for a cleaning."},
        ],
    }
    body = client.post("/webhooks/bland", json=payload).json()
    assert body["lead"]["intent"] == "quote"


def test_missing_call_id_rejected(client):
    res = client.post("/webhooks/bland", json={"transcripts": []})
    assert res.status_code == 422


def test_signature_required_when_secret_set(client, monkeypatch):
    import hashlib
    import hmac

    monkeypatch.setattr(router, "WEBHOOK_SECRET", "test-secret")
    raw = json.dumps(load_sample()).encode()
    bad = client.post("/webhooks/bland", content=raw,
                      headers={"content-type": "application/json", "x-webhook-signature": "nope"})
    assert bad.status_code == 401

    good_sig = hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
    ok = client.post("/webhooks/bland", content=raw,
                     headers={"content-type": "application/json", "x-webhook-signature": good_sig})
    assert ok.status_code == 200


def test_get_call_roundtrip(client):
    client.post("/webhooks/bland", json=load_sample())
    res = client.get("/calls/demo-call-0001")
    assert res.status_code == 200
    assert res.json()["call_id"] == "demo-call-0001"
    assert client.get("/calls/does-not-exist").status_code == 404
