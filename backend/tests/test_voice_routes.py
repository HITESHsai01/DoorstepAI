import base64
import io
import wave

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent import orchestrator
from app.api import chat_routes
from app.config import settings
from app.db import Base, get_db
from app.main import app
from app.models import Shipment
from app.services import voice as voice_svc
from app.tms.client import TmsClient


def _make_shared_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)


def _mock_tms():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR-V-1",
                            "awb": "DLV-VOICE-1",
                            "brand": "boAt",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "cod_amount": 699,
                            "customer": {"name": "Aarav", "phone": "9876543210", "preferred_language": "en"},
                            "address": {"line1": "12 MG Road", "city": "Mumbai", "pincode": "400013"},
                        }
                    ]
                },
            )
        if request.method == "POST":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    return TmsClient(api_key="voice_eval_key", base_url="https://mock.tms", transport=httpx.MockTransport(handler))


def _patch_voice_http(monkeypatch, handler):
    real_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def fake_async_client(*args, **kwargs):
        if kwargs.get("transport") is None:
            kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(voice_svc.httpx, "AsyncClient", fake_async_client)


def test_voice_turn_transcribes_runs_turn_and_wraps_pcm_to_wav(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(settings, "groq_api_key", "test-groq-key")
    monkeypatch.setattr(settings, "gemini_api_key", "test-gemini-key")

    Session = _make_shared_db()
    mock_tms = _mock_tms()
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    pcm_samples = b"\x00\x00\x10\x00" * 120
    captured = {}

    def voice_handler(request: httpx.Request) -> httpx.Response:
        if "api.groq.com" in str(request.url):
            captured["groq_auth"] = request.headers.get("Authorization")
            return httpx.Response(200, json={"text": "deliver tomorrow morning"})
        if "generativelanguage.googleapis.com" in str(request.url):
            captured["gemini_key"] = request.headers.get("x-goog-api-key")
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/L16;codec=pcm;rate=24000",
                                            "data": base64.b64encode(pcm_samples).decode("ascii"),
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    _patch_voice_http(monkeypatch, voice_handler)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        started = client.post("/api/chat/start", json={"awb": "DLV-VOICE-1"}).json()
        cid, token = started["conversation_id"], started["chat_token"]

        res = client.post(
            f"/api/voice/chat/{cid}/turn",
            headers={"X-Chat-Token": token},
            files={"audio": ("clip.webm", b"fake-webm-bytes", "audio/webm")},
            data={"language": "en-IN"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["transcript"] == "deliver tomorrow morning"
        assert len(body["messages"]) == 1
        assert "morning" in body["messages"][0]["text"].lower() or "confirm" in body["messages"][0]["text"].lower()

        audio = body["audio"]
        assert audio is not None
        assert audio["mime_type"] == "audio/wav"
        assert audio["provider"] == "gemini_tts"

        wav_bytes = base64.b64decode(audio["audio_base64"])
        assert wav_bytes[:4] == b"RIFF"
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 24000
            assert wf.readframes(wf.getnframes()) == pcm_samples

        assert captured["groq_auth"] == "Bearer test-groq-key"
        assert captured["gemini_key"] == "test-gemini-key"
    finally:
        app.dependency_overrides.clear()


def test_voice_turn_degrades_cleanly_on_gemini_503(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(settings, "groq_api_key", "test-groq-key")
    monkeypatch.setattr(settings, "gemini_api_key", "test-gemini-key")

    Session = _make_shared_db()
    mock_tms = _mock_tms()
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    def voice_handler(request: httpx.Request) -> httpx.Response:
        if "api.groq.com" in str(request.url):
            return httpx.Response(200, json={"text": "switch to prepaid"})
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(503, json={"error": "TTS unavailable"})
        return httpx.Response(404)

    _patch_voice_http(monkeypatch, voice_handler)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        started = client.post("/api/chat/start", json={"awb": "DLV-VOICE-1"}).json()
        cid, token = started["conversation_id"], started["chat_token"]

        res = client.post(
            f"/api/voice/chat/{cid}/turn",
            headers={"X-Chat-Token": token},
            files={"audio": ("clip.webm", b"fake-webm-bytes", "audio/webm")},
            data={"language": "en-IN"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["transcript"] == "switch to prepaid"
        assert len(body["messages"]) == 1
        assert body["audio"] is None
    finally:
        app.dependency_overrides.clear()


def test_voice_routes_reject_opted_out_shipment_and_invalid_tokens(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(settings, "ops_api_key", "ops-secret-1")

    Session = _make_shared_db()
    mock_tms = _mock_tms()
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        started = client.post("/api/chat/start", json={"awb": "DLV-VOICE-1"}).json()
        cid, token = started["conversation_id"], started["chat_token"]

        # Missing or invalid chat token must be rejected
        assert (
            client.post(
                f"/api/voice/chat/{cid}/turn",
                files={"audio": ("clip.webm", b"abc", "audio/webm")},
            ).status_code
            == 401
        )
        assert (
            client.post(
                f"/api/voice/chat/{cid}/turn",
                headers={"X-Chat-Token": "wrong-token"},
                files={"audio": ("clip.webm", b"abc", "audio/webm")},
            ).status_code
            == 403
        )
        assert client.post(f"/api/voice/chat/{cid}/speak", json={"text": "Hi"}).status_code == 401
        assert (
            client.post(
                f"/api/voice/chat/{cid}/speak",
                headers={"X-Chat-Token": "wrong-token"},
                json={"text": "Hi"},
            ).status_code
            == 403
        )

        # Ops speak enforces require_ops_auth
        assert (
            client.post("/api/voice/ops/DLV-VOICE-1/speak", json={"text": "Hello", "language": "en"}).status_code
            == 401
        )

        # Mark shipment opted-out -> all voice routes must return 403
        db = Session()
        try:
            ship = db.query(Shipment).filter_by(awb="DLV-VOICE-1").first()
            ship.opt_out = True
            db.commit()
        finally:
            db.close()

        assert (
            client.post(
                f"/api/voice/chat/{cid}/turn",
                headers={"X-Chat-Token": token},
                files={"audio": ("clip.webm", b"abc", "audio/webm")},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/voice/chat/{cid}/speak",
                headers={"X-Chat-Token": token},
                json={"text": "Hi"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/voice/ops/DLV-VOICE-1/speak",
                headers={"X-Ops-Key": "ops-secret-1"},
                json={"text": "Hello", "language": "en"},
            ).status_code
            == 403
        )
    finally:
        app.dependency_overrides.clear()


def test_ops_voice_turn_works_and_enforces_auth_takeover_and_opt_out(monkeypatch):
    monkeypatch.setenv("EVAL_OFFLINE", "1")
    monkeypatch.setattr(settings, "ops_api_key", "ops-voice-key")
    monkeypatch.setattr(settings, "groq_api_key", "test-groq-key")
    monkeypatch.setattr(settings, "gemini_api_key", "test-gemini-key")

    Session = _make_shared_db()
    mock_tms = _mock_tms()
    monkeypatch.setattr(chat_routes, "get_tms_client", lambda *_a, **_kw: mock_tms)
    monkeypatch.setattr(orchestrator, "get_tms_client", lambda *_a, **_kw: mock_tms)

    pcm_samples = b"\x00\x00\x20\x00" * 60

    def voice_handler(request: httpx.Request) -> httpx.Response:
        if "api.groq.com" in str(request.url):
            return httpx.Response(200, json={"text": "deliver day after morning"})
        if "generativelanguage.googleapis.com" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "inlineData": {
                                            "mimeType": "audio/L16;codec=pcm;rate=24000",
                                            "data": base64.b64encode(pcm_samples).decode("ascii"),
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        return httpx.Response(404)

    _patch_voice_http(monkeypatch, voice_handler)

    def override_get_db():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        started = client.post("/api/chat/start", json={"awb": "DLV-VOICE-1"}).json()
        cid = started["conversation_id"]

        # 1. Requires valid X-Ops-Key
        assert (
            client.post(
                f"/api/voice/ops/{cid}/turn",
                files={"audio": ("clip.webm", b"fake-audio", "audio/webm")},
            ).status_code
            == 401
        )

        # 2. Multipart audio upload -> Whisper + orchestrator + Gemini TTS WAV
        res = client.post(
            f"/api/voice/ops/{cid}/turn",
            headers={"X-Ops-Key": "ops-voice-key"},
            files={"audio": ("clip.webm", b"fake-audio", "audio/webm")},
            data={"language": "en-IN"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["transcript"] == "deliver day after morning"
        assert len(body["messages"]) == 1
        assert body["state"] == "AWAITING_CONFIRMATION"
        assert body["mode"] == "bot"
        assert body["audio"]["mime_type"] == "audio/wav"

        # 3. JSON transcript fallback works (e.g. SpeechRecognition fallback)
        res_json = client.post(
            f"/api/voice/ops/{cid}/turn",
            headers={"X-Ops-Key": "ops-voice-key"},
            json={"transcript": "Yes, confirm", "language": "en-IN"},
        )
        assert res_json.status_code == 200
        assert res_json.json()["state"] == "RESOLVED"

        # 4. Human takeover -> 409 Conflict
        assert (
            client.post(
                f"/api/ops/conversations/{cid}/takeover",
                headers={"X-Ops-Key": "ops-voice-key"},
                json={"agent_name": "OpsAgent"},
            ).status_code
            == 200
        )
        takeover_res = client.post(
            f"/api/voice/ops/{cid}/turn",
            headers={"X-Ops-Key": "ops-voice-key"},
            json={"transcript": "hello", "language": "en-IN"},
        )
        assert takeover_res.status_code == 409
        assert "human takeover" in takeover_res.json()["detail"].lower()

        # 5. Opted-out shipment -> 403 Forbidden
        db = Session()
        try:
            ship = db.query(Shipment).filter_by(awb="DLV-VOICE-1").first()
            ship.opt_out = True
            db.commit()
        finally:
            db.close()

        opt_out_res = client.post(
            f"/api/voice/ops/{cid}/turn",
            headers={"X-Ops-Key": "ops-voice-key"},
            files={"audio": ("clip.webm", b"fake-audio", "audio/webm")},
        )
        assert opt_out_res.status_code == 403
    finally:
        app.dependency_overrides.clear()
