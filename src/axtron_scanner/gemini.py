"""Gemini Flash-Lite bill extraction via REST (supports multi-page & structured footers)."""
from __future__ import annotations

import base64
import json
import logging
import os
from collections.abc import Sequence
from typing import Any

import httpx

DEFAULT_MODEL = "gemini-flash-lite-latest"
ACCURATE_MODEL = "gemini-flash-latest"
FALLBACK_MODELS = (
    "gemini-flash-lite-latest",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-2.5-flash",
)
ALLOWED_BILL_TYPES = frozenset(
    {"sales", "purchase", "sales_return", "cash_receipt", "cash_payment", "unknown"}
)
ALLOWED_ACCURACY = frozenset({"fast", "accurate"})
RETRYABLE_STATUS_CODES = frozenset({404, 429, 500, 502, 503, 504})
MODEL = DEFAULT_MODEL
LOGGER = logging.getLogger("axtron_scanner")


def endpoint_for(model: str) -> str:
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


ENDPOINT = endpoint_for(DEFAULT_MODEL)

PROMPT = """You read photos of a handwritten bill book of Axtron Water Technologies
(Multan, Pakistan; RO water purification parts and equipment; currency PKR).
Layout: top right book series (e.g. A) + S.No, Date, M/S (customer name), plus an optional
center C/O name and 03xx mobile number below "axtronpakistan@gmail.com". Then a table with
columns Detail, Qty, @ (rate), Amount (last line sometimes overflows into bottom-left margin).
Below the items table subtotal there may be freight/labor charges, discount, previous balance
("سابقہ"), cash received ("وصول"), and remaining balance ("بقایا").
Handwriting is rough Urdu mixed with English item codes (RB, F/S, M/S, B/V, PCF, LP, HP, UF).
Rules:
- Copy written values accurately; never invent missing numbers (use null + note if unreadable).
- Dates are DD/MM/YYYY. Plain numbers only (drop commas and trailing "/" marks on rates).
- Check BOTH left M/S line AND center area below email for party, contact_name (C/O or branch
  qualifier like "(فیکٹری)" or "منصور عباس صاحب"), and phone (03xx number). Record margin notes
  (e.g. "#555 67") in "margin_notes".
- NEVER drop a line's handwritten size, gauge, fraction, weight, color, or qualifier! Copy it
  verbatim into BOTH "name" AND "size_spec" (e.g. 1", 3/4, 1/2, 1¼, 1x3/4, 1x1/2, 7/29, 40/76,
  250ml, 500ml, 100g, 180g, 6m, 10m, 32m, N, B, کمرشل, بڑی, مکمل). Check left AND right of
  نالی, ایلبو, یونین, M/S, F/S, T, B/V, RB, سلوشن for tick marks and fractions!
- Put ONLY pure clean English Axtron catalog words + size_spec inside "english_name" — NEVER put
  Urdu script characters inside "english_name".
- Key shop terms: نالی/ہوزنگ=Filter Housing (NEVER Pipe!), پائپ/فٹ پائپ=Pipe, سلوشن=PVC Solvent,
  گز تار=Wire, ویسل=Vessel FRP, R.B/RB/چوڑی بش=Reducer Bush, B/V=Ball Valve, M/S=Male Socket,
  F/S=Female Socket, P/S=Plain Socket, ایلبو=Elbow, یونین=Union, T=Tee, ممبرین=Membrane,
  پی پی ایف/S/P=PPF, ٹیفلون ٹیپ=Teflon Tape, وال=Multiport Valve, فلینج=Flange.
- Normalize 1¼/1.25 -> 1.1/4, 1½/1.5 -> 1.1/2, 6m/10m/32m -> 6mm/10mm/32mm.
- Separate footer charges properly: "items_subtotal" is sum of product rows; put
  لیبر/پیٹرول/کرایہ/بلٹی expenses into "freight_charges"; put ڈسکاؤنٹ/لیس in "discount_amount";
  "total" is THIS invoice total (items_subtotal + freight - discount); put سابقہ in
  "previous_balance" (+ ref like A-2990 in "previous_ref"), وصول/کیش in "cash_received",
  and final balance بقایا in "closing_balance". Also keep short human summary in "footer_lines".
Return JSON only."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "bill_category": {
            "type": "STRING",
            "enum": [
                "sales", "purchase", "sales_return", "cash_receipt", "cash_payment", "unknown"
            ],
        },
        "book_series": {"type": "STRING", "nullable": True},
        "serial_no": {"type": "STRING", "nullable": True},
        "date": {"type": "STRING", "nullable": True},
        "party": {"type": "STRING", "nullable": True},
        "party_en": {"type": "STRING"},
        "contact_name": {"type": "STRING", "nullable": True},
        "phone": {"type": "STRING", "nullable": True},
        "margin_notes": {"type": "STRING", "nullable": True},
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "size_spec": {"type": "STRING", "nullable": True},
                    "english_name": {"type": "STRING"},
                    "qty": {"type": "NUMBER", "nullable": True},
                    "rate": {"type": "NUMBER", "nullable": True},
                    "amount": {"type": "NUMBER", "nullable": True},
                    "confidence": {"type": "STRING", "enum": ["high", "medium", "low"]},
                },
                "required": ["name", "english_name", "qty", "rate", "amount"],
            },
        },
        "items_subtotal": {"type": "NUMBER", "nullable": True},
        "freight_charges": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "label": {"type": "STRING"},
                    "amount": {"type": "NUMBER", "nullable": True},
                },
                "required": ["label"],
            },
        },
        "discount_amount": {"type": "NUMBER", "nullable": True},
        "total": {"type": "NUMBER", "nullable": True},
        "previous_balance": {"type": "NUMBER", "nullable": True},
        "previous_ref": {"type": "STRING", "nullable": True},
        "cash_received": {"type": "NUMBER", "nullable": True},
        "cash_date": {"type": "STRING", "nullable": True},
        "closing_balance": {"type": "NUMBER", "nullable": True},
        "footer_lines": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "label": {"type": "STRING"},
                    "amount": {"type": "NUMBER", "nullable": True},
                },
                "required": ["label"],
            },
        },
        "notes": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["items"],
}


def build_request(
    images: bytes | Sequence[bytes], glossary: str = "", bill_type: str = "sales"
) -> dict[str, Any]:
    """Build Gemini REST request payload supporting single or multi-page images."""
    img_list = [images] if isinstance(images, (bytes, bytearray)) else list(images)
    clean_bt = (bill_type or "sales").strip().lower()
    if clean_bt not in ALLOWED_BILL_TYPES:
        raise ValueError(f"Unsupported bill_type: {bill_type!r}")
    prompt_text = f"Bill type: {clean_bt.upper()}\n{PROMPT}"
    parts: list[dict[str, Any]] = [
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(img).decode()}}
        for img in img_list
    ]
    parts.append({"text": prompt_text})
    req: dict[str, Any] = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
        },
    }
    if glossary:
        req["systemInstruction"] = {"parts": [{"text": glossary}]}
    return req


def parse_response(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        text = payload["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"unexpected Gemini response: {str(payload)[:200]}") from exc
    return json.loads(text)


def _error_detail(response: httpx.Response) -> str:
    try:
        detail = str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        detail = response.text or "empty error body"
    return " ".join(detail.split())[:220]


def _is_valid_image_bytes(raw: bytes) -> bool:
    return raw.startswith((b"\xff\xd8", b"\x89PNG", b"RIFF"))


def extract_bill(
    image: bytes | Sequence[bytes],
    api_key: str | None = None,
    model: str | None = None,
    timeout: float = 60.0,
    glossary: str = "",
    bill_type: str = "sales",
    accuracy: str = "fast",
) -> dict[str, Any]:
    """Send 1 or more bill page photos to Gemini REST API and return parsed JSON dict."""
    img_list = [image] if isinstance(image, (bytes, bytearray)) else list(image)
    if not img_list or any(not img or not _is_valid_image_bytes(bytes(img)) for img in img_list):
        raise ValueError("Invalid image bytes (expected JPEG/PNG/WEBP)")
    if accuracy not in ALLOWED_ACCURACY:
        raise ValueError(f"Unsupported accuracy mode: {accuracy!r}")
    raw_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
    key = raw_key.strip().strip("\"'")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set in .env")
    env_model = os.environ.get("GEMINI_MODEL", "").strip().strip("\"'")
    if model:
        primary = model.strip().strip("\"'")
    elif accuracy == "accurate":
        primary = ACCURATE_MODEL
    else:
        primary = env_model or DEFAULT_MODEL
    candidates = [primary, *[m for m in FALLBACK_MODELS if m != primary]]
    payload = build_request(image, glossary=glossary, bill_type=bill_type)
    for idx, candidate in enumerate(candidates):
        has_fallback = idx + 1 < len(candidates)
        try:
            response = httpx.post(
                endpoint_for(candidate),
                json=payload,
                headers={"x-goog-api-key": key},
                timeout=min(timeout, 25.0) if has_fallback else timeout,
            )
        except httpx.HTTPError as exc:
            if has_fallback:
                LOGGER.warning(
                    "GEMINI  : Model %s network/timeout (%s) — trying %s",
                    candidate, exc, candidates[idx + 1],
                )
                continue
            raise RuntimeError(f"Gemini error ({candidate}): {exc}") from exc

        if response.status_code == 200:
            data = response.json()
            usage = data.get("usageMetadata") or {}
            if usage:
                LOGGER.info(
                    "GEMINI  : Model=%s | Tokens prompt=%s cached=%s out=%s total=%s",
                    candidate,
                    usage.get("promptTokenCount"),
                    usage.get("cachedContentTokenCount", 0),
                    usage.get("candidatesTokenCount"),
                    usage.get("totalTokenCount"),
                )
            return parse_response(data)
        detail = _error_detail(response)
        if response.status_code in RETRYABLE_STATUS_CODES and has_fallback:
            LOGGER.warning(
                "GEMINI  : Model %s returned HTTP %s (%s) — trying %s",
                candidate, response.status_code, detail, candidates[idx + 1],
            )
            continue
        raise RuntimeError(f"Gemini HTTP {response.status_code} ({candidate}): {detail}")
    raise RuntimeError("Gemini extraction failed across all candidate models")
