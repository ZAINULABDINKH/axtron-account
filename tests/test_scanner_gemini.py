import json

import httpx
import pytest

from axtron_scanner import gemini


class FakeResponse:
    def __init__(self, status_code: int, payload: dict, text: str = "") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text or json.dumps(payload)

    def json(self) -> dict:
        return self._payload


def test_default_model_is_flash_lite_latest():
    assert gemini.DEFAULT_MODEL == "gemini-flash-lite-latest"


def test_extract_bill_strips_key_and_uses_env_model(monkeypatch):
    seen: dict = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers
        body = '{"items": [{"name": "LP"}], "total": 10}'
        return FakeResponse(
            200,
            {"candidates": [{"content": {"parts": [{"text": body}]}}]},
        )

    monkeypatch.setenv("GEMINI_API_KEY", ' "test-key" ')
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(httpx, "post", fake_post)

    result = gemini.extract_bill(b"\xff\xd8jpeg")
    assert seen["headers"]["x-goog-api-key"] == "test-key"
    assert "gemini-3.5-flash-lite:generateContent" in seen["url"]
    assert result == {"items": [{"name": "LP"}], "total": 10}


def test_extract_bill_falls_back_on_404(monkeypatch):
    urls: list[str] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        urls.append(url)
        if len(urls) == 1:
            return FakeResponse(404, {"error": {"message": "no longer available"}})
        return FakeResponse(
            200,
            {"candidates": [{"content": {"parts": [{"text": '{"items": [{"name": "UF"}]}'}]}}]},
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(httpx, "post", fake_post)

    result = gemini.extract_bill(b"\xff\xd8jpeg")
    assert len(urls) == 2
    assert "gemini-flash-lite-latest" in urls[0]
    assert "gemini-3.1-flash-lite" in urls[1]
    assert result == {"items": [{"name": "UF"}]}


def test_extract_bill_includes_api_error_detail_without_key(monkeypatch):
    secret_key = "super-secret-gemini-key"

    def fake_post(url, json=None, headers=None, timeout=None):
        return FakeResponse(400, {"error": {"message": "bad model"}})

    monkeypatch.setenv("GEMINI_API_KEY", secret_key)
    monkeypatch.setattr(httpx, "post", fake_post)

    with pytest.raises(RuntimeError) as exc_info:
        gemini.extract_bill(b"\xff\xd8jpeg")

    message = str(exc_info.value)
    assert "400" in message
    assert "bad model" in message
    assert secret_key not in message


def test_build_request_places_glossary_in_system_instruction_and_type_in_contents():
    req = gemini.build_request(b"\xff\xd8img", glossary="STATIC_GLOSSARY", bill_type="purchase")
    assert req["systemInstruction"]["parts"][0]["text"] == "STATIC_GLOSSARY"
    prompt_text = req["contents"][0]["parts"][1]["text"]
    assert "PURCHASE" in prompt_text
    assert "STATIC_GLOSSARY" not in prompt_text


def test_extract_bill_falls_back_on_503_429_and_timeout(monkeypatch):
    urls: list[str] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        urls.append(url)
        if len(urls) == 1:
            return FakeResponse(503, {"error": {"message": "high demand"}})
        if len(urls) == 2:
            return FakeResponse(429, {"error": {"message": "rate limit"}})
        if len(urls) == 3:
            raise httpx.ReadTimeout("timed out")
        return FakeResponse(
            200,
            {"candidates": [{"content": {"parts": [{"text": '{"items": [{"name": "LP"}]}'}]}}]},
        )

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setattr(httpx, "post", fake_post)

    result = gemini.extract_bill(b"\xff\xd8jpeg")
    assert len(urls) == 4
    assert result == {"items": [{"name": "LP"}]}


def test_build_request_supports_multi_page_and_structured_schema():
    req = gemini.build_request([b"page1", b"page2"], glossary="G", bill_type="sales")
    parts = req["contents"][0]["parts"]
    img_parts = [p for p in parts if "inline_data" in p]
    assert len(img_parts) == 2
    props = req["generationConfig"]["responseSchema"]["properties"]
    assert "contact_name" in props
    assert "phone" in props
    assert "freight_charges" in props
    assert "previous_balance" in props
    item_props = props["items"]["items"]["properties"]
    assert "size_spec" in item_props
    assert "confidence" in item_props


def test_extract_bill_rejects_invalid_image_bytes_and_bad_bill_type(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    with pytest.raises(ValueError):
        gemini.extract_bill(b"notanimage")
    with pytest.raises(ValueError):
        gemini.build_request(b"\xff\xd8img", bill_type="invalid_type")
