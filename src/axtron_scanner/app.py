"""FastAPI app: isolated phone WSS/HTTPS surface <-> PC extension WS/MJPEG surface."""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import hmac
import inspect
import io
import json
import logging
import os
import re
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from starlette.websockets import WebSocketDisconnect

from axtron_scanner.checks import analyze_bill
from axtron_scanner.gemini import ALLOWED_ACCURACY, ALLOWED_BILL_TYPES
from axtron_scanner.matcher import CatalogMatcher
from axtron_scanner.store import canonicalize_size_sig
from axtron_scanner.stream import FrameHub

STATIC = Path(__file__).parent / "static"
BASE_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
ALLOWED_LOCAL_HOST_HEADERS = {"127.0.0.1", "localhost", "testserver"}
ALLOWED_ORIGIN_RE = re.compile(
    r"^(?:https?://(?:127\.0\.0\.1|localhost)(?::\d+)?|chrome-extension://[a-p]{32})$"
)
MAX_UPLOAD = 8 * 1024 * 1024
PHONE_TIMEOUT = 4.0
AUTH_LOG_COOLDOWN = 5.0
PHONE_COOKIE = "axtron_phone"
logger = logging.getLogger("axtron_scanner")

Extractor = Callable[..., dict[str, Any]]


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.frame = b""
        self.last_frame_at = 0.0
        self.phone_was_connected = False
        self.last_auth_warn_at = -AUTH_LOG_COOLDOWN
        self.capture = b""
        self.capture_pages: list[bytes] = []
        self.capture_requested = False
        self.capture_mode = "single"
        self.raw_bill: dict[str, Any] | None = None
        self.last_bill_type = "sales"
        self.last_sha256 = ""
        self.latest: dict[str, Any] = {"seq": 0}
        self.phone_ws: WebSocket | None = None


def _is_allowed_origin(origin: str | None) -> bool:
    return bool(origin and ALLOWED_ORIGIN_RE.fullmatch(origin.strip()))


def _is_allowed_host_header(host_hdr: str | None) -> bool:
    if not host_hdr:
        return "PYTEST_CURRENT_TEST" in os.environ
    hostname = host_hdr.strip().lower().split(":")[0].strip("[]")
    return hostname in ALLOWED_LOCAL_HOST_HEADERS


def _local_clients() -> set[str]:
    if "PYTEST_CURRENT_TEST" in os.environ:
        return BASE_LOCAL_HOSTS | {"testclient"}
    return BASE_LOCAL_HOSTS


def _redact_phone_url(phone_url: str) -> str:
    if not phone_url:
        return ""
    parts = urlsplit(phone_url)
    clean_query = "token=***" if "token=" in parts.query else parts.query
    return urlunsplit((parts.scheme, parts.netloc, parts.path, clean_query, ""))


def _validate_bill_type(bill_type: str) -> str:
    clean = (bill_type or "sales").strip().lower()
    if clean not in ALLOWED_BILL_TYPES:
        raise HTTPException(status_code=400, detail="invalid bill_type")
    return clean


def _validate_accuracy(accuracy: str) -> str:
    clean = (accuracy or "fast").strip().lower()
    if clean not in ALLOWED_ACCURACY:
        raise HTTPException(status_code=400, detail="invalid accuracy")
    return clean


def _save_capture_files(
    directory: Path, image: bytes, record: dict[str, Any], serial_no: Any
) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    safe_serial = re.sub(r"[^A-Za-z0-9_-]+", "", str(serial_no or ""))[:20] or "noserial"
    digest = hashlib.sha256(image).hexdigest()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = f"{stamp}_s{safe_serial}_{digest[:8]}"
    jpg_path = directory / f"{stem}.jpg"
    json_path = directory / f"{stem}.json"
    jpg_path.write_bytes(image)
    meta = {**record, "sha256": digest, "bytes": len(image)}
    json_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(jpg_path)


def _invoke_extractor(
    extractor: Extractor,
    images: Sequence[bytes],
    *,
    accuracy: str = "fast",
    bill_type: str = "sales",
) -> dict[str, Any]:
    arg: Any = images[0] if len(images) == 1 else list(images)
    try:
        params = inspect.signature(extractor).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs: dict[str, Any] = {}
    if "accuracy" in params:
        kwargs["accuracy"] = accuracy
    if "bill_type" in params:
        kwargs["bill_type"] = bill_type
    return extractor(arg, **kwargs)


def create_app(
    token: str,
    extractor: Extractor,
    phone_url: str = "",
    matcher: CatalogMatcher | None = None,
    capture_dir: Path | None = None,
    hub: FrameHub | None = None,
    *,
    role: str = "all",
    shared_state: State | None = None,
) -> FastAPI:
    """Create FastAPI app (`role`: `'all'` for tests, `'phone'` on LAN, `'pc'` on 127.0.0.1)."""
    app = FastAPI(title="Axtron Scanner", docs_url=None, redoc_url=None, openapi_url=None)
    state = shared_state or State()
    active_matcher = matcher or CatalogMatcher()
    active_hub = hub or FrameHub()
    expected_bytes = token.strip().lstrip("\ufeff").encode("utf-8")
    phone_hint = _redact_phone_url(phone_url)
    mount_phone = role in ("all", "phone")
    mount_pc = role in ("all", "pc")

    if mount_pc:
        @app.middleware("http")
        async def local_cors_middleware(
            request: Request, call_next: Callable[..., Any]
        ) -> Response:
            origin = request.headers.get("origin")
            host = request.client.host if request.client else ""
            if request.method == "OPTIONS":
                if host not in _local_clients() or not _is_allowed_origin(origin):
                    return Response(status_code=403)
                assert origin is not None
                return Response(
                    status_code=204,
                    headers={
                        "Access-Control-Allow-Origin": origin,
                        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
                        "Access-Control-Allow-Headers":
                            "Content-Type, X-Axtron-Ext, X-Requested-With",
                        "Vary": "Origin",
                    },
                )
            response: Response = await call_next(request)
            if host in _local_clients() and _is_allowed_origin(origin):
                assert origin is not None
                response.headers["Access-Control-Allow-Origin"] = origin
                response.headers["Vary"] = "Origin"
            return response

    def _valid_token(raw_token: str) -> bool:
        if not raw_token:
            return False
        provided = raw_token.encode("utf-8", errors="surrogatepass")
        return hmac.compare_digest(provided, expected_bytes)

    def _log_auth_reject(path: str, host: str) -> None:
        now = time.monotonic()
        should_log = False
        with state.lock:
            if now - state.last_auth_warn_at >= AUTH_LOG_COOLDOWN:
                state.last_auth_warn_at = now
                should_log = True
        if should_log:
            logger.warning(
                "AUTH    : Rejected %s from %s (bad/old token — rescan QR)",
                path, host,
            )

    def phone_auth(
        request: Request,
        token_q: str = Query("", alias="token"),
        token_h: str = Header("", alias="X-Axtron-Token"),
    ) -> None:
        candidate = token_q or token_h or request.cookies.get(PHONE_COOKIE, "")
        if not _valid_token(candidate):
            host = request.client.host if request.client else "?"
            _log_auth_reject(request.url.path, host)
            raise HTTPException(status_code=403, detail="bad token")

    def local_only(request: Request) -> None:
        host = request.client.host if request.client else ""
        if host not in _local_clients():
            raise HTTPException(status_code=403, detail="PC only")
        if not _is_allowed_host_header(request.headers.get("host")):
            raise HTTPException(status_code=403, detail="invalid Host")
        origin = request.headers.get("origin")
        if origin is not None and not _is_allowed_origin(origin):
            raise HTTPException(status_code=403, detail="disallowed Origin")
        if request.method in ("POST", "DELETE", "PUT", "PATCH"):
            fetch_site = (request.headers.get("sec-fetch-site") or "").lower()
            if fetch_site == "cross-site" and not _is_allowed_origin(origin):
                raise HTTPException(status_code=403, detail="cross-site blocked")

    async def read_body(request: Request) -> bytes:
        body = await request.body()
        if len(body) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="too large")
        return body

    def _record_frame(body: bytes, host: str) -> int:
        now = time.monotonic()
        with state.lock:
            prev_at = state.last_frame_at
            was_connected = state.phone_was_connected
            state.frame = body
            state.last_frame_at = now
            reconnected = (not was_connected) or (now - prev_at >= PHONE_TIMEOUT)
            if reconnected:
                state.phone_was_connected = True
        fid = active_hub.publish_frame(body)
        if reconnected:
            logger.info(
                "PHONE   : Live camera stream connected (%s, %.1f KB frame)",
                host, len(body) / 1024,
            )
            active_hub.publish_event({"type": "status", "phone_connected": True})
        return fid

    async def _run_extraction(
        pages: list[bytes],
        *,
        bill_type: str = "sales",
        accuracy: str = "fast",
        save_disk: bool = True,
    ) -> dict[str, Any]:
        primary_img = pages[-1]
        digest = hashlib.sha256(primary_img).hexdigest()
        active_hub.publish_event({"type": "stage", "stage": "extracting", "accuracy": accuracy})
        t0 = time.monotonic()
        try:
            bill = await asyncio.to_thread(
                _invoke_extractor, extractor, pages, accuracy=accuracy, bill_type=bill_type
            )
            error = None
        except Exception as exc:
            bill, error = None, str(exc)
        elapsed = time.monotonic() - t0
        serial_no = bill.get("serial_no") if bill else None
        dup_info = None
        if not error:
            dup_info = active_matcher.store.find_duplicate_bill(
                digest, bill_type, str(serial_no or "")
            )

        analysis: dict[str, Any] = {}
        warnings: list[str] = []
        if error:
            record: dict[str, Any] = {"error": error}
        else:
            assert bill is not None
            enriched = active_matcher.enrich_bill(bill, bill_type=bill_type)
            analysis = analyze_bill(enriched, duplicate_info=dup_info)
            warnings = analysis["warnings"]
            record = {
                "bill": enriched,
                "warnings": warnings,
                "analysis": analysis,
                "pages": len(pages),
                "accuracy": accuracy,
            }
            active_matcher.store.record_bill(
                sha256=digest,
                bill_type=bill_type,
                serial_no=str(serial_no or ""),
                bill_date=str(bill.get("date") or ""),
                party_code=str((enriched.get("party_match") or {}).get("code") or ""),
                raw_party=str(bill.get("party") or ""),
                items_subtotal=analysis.get("items_subtotal"),
                freight=analysis.get("freight_total"),
                discount=analysis.get("discount_amount"),
                bill_total=bill.get("total"),
                status="scanned",
                payload=enriched,
            )

        if save_disk and capture_dir is not None:
            saved_path = await asyncio.to_thread(
                _save_capture_files, capture_dir, primary_img, record, serial_no
            )
            record["saved_image"] = saved_path
            logger.info("CAPTURE : Saved -> %s", saved_path)

        with state.lock:
            state.capture = primary_img
            state.capture_pages = list(pages)
            state.last_bill_type = bill_type
            state.last_sha256 = digest
            seq = state.latest["seq"] + 1
            state.raw_bill = None if error else bill
            state.latest = {"seq": seq, **record}
            latest_copy = dict(state.latest)

        if error:
            logger.error("GEMINI  : FAILED in %.1fs -> %s", elapsed, error)
        else:
            assert bill is not None
            logger.info(
                "GEMINI  : OK in %.1fs | S.No=%s | Date=%s | Party=%s | "
                "Items=%d | Total=%s | Warnings=%d",
                elapsed, bill.get("serial_no"), bill.get("date"), bill.get("party"),
                len(bill.get("items") or []), bill.get("total"), len(warnings),
            )
        active_hub.publish_event({"type": "latest", "data": latest_copy})
        return latest_copy

    def _is_phone_connected(cur_state: State) -> bool:
        if cur_state.phone_ws is not None:
            return True
        now = time.monotonic()
        age = now - cur_state.last_frame_at
        return cur_state.last_frame_at > 0 and age < PHONE_TIMEOUT

    if mount_phone:
        @app.get("/m", response_class=HTMLResponse, dependencies=[Depends(phone_auth)])
        def phone_page(request: Request) -> Response:
            host = request.client.host if request.client else "?"
            logger.info("PHONE   : Camera page opened from %s", host)
            resp = HTMLResponse((STATIC / "phone.html").read_text(encoding="utf-8"))
            resp.set_cookie(
                PHONE_COOKIE,
                expected_bytes.decode("utf-8"),
                httponly=True,
                secure=request.url.scheme == "https",
                samesite="strict",
                path="/",
            )
            return resp

        @app.websocket("/ws/camera")
        async def ws_camera(websocket: WebSocket, token_q: str = Query("", alias="token")) -> None:
            host = websocket.client.host if websocket.client else "?"
            candidate = token_q or websocket.cookies.get(PHONE_COOKIE, "")
            if not _valid_token(candidate):
                _log_auth_reject("/ws/camera", host)
                await websocket.close(code=1008)
                return
            await websocket.accept()
            with state.lock:
                state.phone_ws = websocket
            logger.info("PHONE   : WebSocket stream connected (%s)", host)
            active_hub.publish_event({"type": "status", "phone_connected": True})
            try:
                while True:
                    msg = await websocket.receive()
                    if msg.get("type") == "websocket.disconnect":
                        break
                    data = msg.get("bytes")
                    if data is not None:
                        if len(data) <= MAX_UPLOAD:
                            fid = _record_frame(data, host)
                            await websocket.send_json({"ack": fid})
                        continue
                    text = msg.get("text")
                    if text:
                        try:
                            parsed = json.loads(text)
                        except ValueError:
                            parsed = {}
                        if parsed.get("type") == "ping":
                            await websocket.send_json({"pong": True})
            except WebSocketDisconnect:
                pass
            finally:
                emit_disconnect = False
                with state.lock:
                    if state.phone_ws is websocket:
                        state.phone_ws = None
                        state.phone_was_connected = False
                        emit_disconnect = True
                if emit_disconnect:
                    active_hub.publish_event({"type": "status", "phone_connected": False})

        @app.post("/api/frame", dependencies=[Depends(phone_auth)])
        async def post_frame(request: Request) -> dict[str, bool]:
            body = await read_body(request)
            host = request.client.host if request.client else "?"
            _record_frame(body, host)
            return {"ok": True}

        @app.get("/api/poll", dependencies=[Depends(phone_auth)])
        def poll() -> dict[str, Any]:
            with state.lock:
                requested, state.capture_requested = state.capture_requested, False
                mode = state.capture_mode
            return {"capture": requested, "mode": mode}

        @app.post("/api/capture", dependencies=[Depends(phone_auth)])
        async def post_capture(
            request: Request,
            mode: str = Query("single"),
            bill_type: str = Query("sales"),
        ) -> dict[str, Any]:
            clean_bt = _validate_bill_type(bill_type)
            body = await read_body(request)
            if not body:
                raise HTTPException(status_code=400, detail="empty body")
            logger.info(
                "CAPTURE : Received photo (%.1f KB, mode=%s) — extracting with Gemini...",
                len(body) / 1024, mode,
            )
            with state.lock:
                if mode == "append" and state.capture_pages:
                    pages = [*state.capture_pages, body]
                else:
                    pages = [body]
            res = await _run_extraction(pages, bill_type=clean_bt, accuracy="fast")
            return {"ok": "error" not in res, "pages": len(pages)}

    if mount_pc:
        @app.get("/", response_class=HTMLResponse, dependencies=[Depends(local_only)])
        def pc_page() -> str:
            return (STATIC / "pc.html").read_text(encoding="utf-8")

        @app.websocket("/ws/events")
        async def ws_events(websocket: WebSocket) -> None:
            host = websocket.client.host if websocket.client else ""
            origin = websocket.headers.get("origin")
            host_hdr = websocket.headers.get("host")
            if (
                host not in _local_clients()
                or not _is_allowed_host_header(host_hdr)
                or (origin is not None and not _is_allowed_origin(origin))
            ):
                await websocket.close(code=1008)
                return
            await websocket.accept()
            q = active_hub.subscribe_events()
            try:
                with state.lock:
                    latest_copy = dict(state.latest)
                    phone_ok = _is_phone_connected(state)
                await websocket.send_json({
                    "type": "hello",
                    "phone_connected": phone_ok,
                    "phone_hint": phone_hint,
                    "catalog_counts": active_matcher.counts(),
                    "latest": latest_copy,
                })
                while True:
                    event = await q.get()
                    await websocket.send_json(event)
            except WebSocketDisconnect:
                pass
            finally:
                active_hub.unsubscribe_events(q)

        @app.post("/api/reextract", dependencies=[Depends(local_only)])
        async def post_reextract(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
            with state.lock:
                pages = list(state.capture_pages)
                default_bt = state.last_bill_type
            if not pages:
                raise HTTPException(status_code=400, detail="No captured bill photo yet")
            accuracy = _validate_accuracy(str(payload.get("accuracy") or "accurate"))
            bill_type = _validate_bill_type(str(payload.get("bill_type") or default_bt or "sales"))
            return await _run_extraction(
                pages, bill_type=bill_type, accuracy=accuracy, save_disk=False
            )

        @app.get("/api/frame.jpg", dependencies=[Depends(local_only)])
        def frame_jpg() -> Response:
            _, frame = active_hub.snapshot()
            return Response(frame or state.frame, media_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

        @app.get("/api/stream.mjpg", dependencies=[Depends(local_only)])
        def stream_mjpg(max_frames: int | None = Query(None)) -> StreamingResponse:
            return StreamingResponse(
                active_hub.iter_mjpeg(max_frames=max_frames),
                media_type="multipart/x-mixed-replace; boundary=axtronframe",
                headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
            )

        @app.get("/api/capture.jpg", dependencies=[Depends(local_only)])
        def capture_jpg() -> Response:
            with state.lock:
                return Response(state.capture, media_type="image/jpeg",
                                headers={"Cache-Control": "no-store"})

        @app.post("/api/trigger", dependencies=[Depends(local_only)])
        async def trigger(mode: str = Query("single")) -> dict[str, bool]:
            clean_mode = "append" if mode == "append" else "single"
            with state.lock:
                ws = state.phone_ws
                state.capture_mode = clean_mode
                if ws is None:
                    state.capture_requested = True
            if ws is not None:
                try:
                    await ws.send_json({"cmd": "capture", "mode": clean_mode})
                except Exception:
                    with state.lock:
                        state.capture_requested = True
            active_hub.publish_event({"type": "stage", "stage": "capturing"})
            logger.info(
                "CAPTURE : Triggered (mode=%s) — waiting for phone photo...", clean_mode
            )
            return {"ok": True}

        @app.get("/api/latest", dependencies=[Depends(local_only)])
        def latest() -> dict[str, Any]:
            with state.lock:
                return dict(state.latest)

        @app.get("/api/info", dependencies=[Depends(local_only)])
        def info() -> dict[str, str]:
            return {"phone_hint": phone_hint}

        @app.get("/api/status", dependencies=[Depends(local_only)])
        def status() -> dict[str, Any]:
            now = time.monotonic()
            became_idle = False
            with state.lock:
                connected = _is_phone_connected(state)
                if not connected and state.phone_was_connected and state.last_frame_at > 0:
                    age = now - state.last_frame_at
                    if age >= PHONE_TIMEOUT:
                        state.phone_was_connected = False
                        became_idle = True
            if became_idle:
                logger.info(
                    "PHONE   : Camera stream idle/disconnected (>%.0fs without frame)",
                    PHONE_TIMEOUT,
                )
                active_hub.publish_event({"type": "status", "phone_connected": False})
            return {
                "phone_connected": connected,
                "phone_hint": phone_hint,
                "catalog_counts": active_matcher.counts(),
                "bills_count": active_matcher.store.bill_count(),
            }

        @app.post("/api/catalog", dependencies=[Depends(local_only)])
        def post_catalog(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
            counts = active_matcher.set_catalog(
                list(payload.get("parties") or []),
                list(payload.get("products") or []),
            )
            with state.lock:
                if state.raw_bill is not None:
                    enriched = active_matcher.enrich_bill(
                        state.raw_bill, bill_type=state.last_bill_type
                    )
                    state.latest = {**state.latest, "bill": enriched}
            logger.info(
                "CATALOG : Loaded %d parties and %d products",
                counts["parties"], counts["products"],
            )
            return {"ok": True, "counts": counts}

        @app.post("/api/alias", dependencies=[Depends(local_only)])
        def post_alias(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
            kind = str(payload.get("kind") or "")
            raw = str(payload.get("raw") or "")
            code = str(payload.get("code") or "")
            size_sig = canonicalize_size_sig(
                kind, str(payload.get("size_sig") or ""), raw
            )
            try:
                saved, reason = active_matcher.save_alias(
                    kind, raw, code, size_sig=size_sig,
                    bill_type=str(payload.get("bill_type") or "*"),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if saved:
                logger.info("ALIAS   : Saved %s '%s' [%s] -> %s", kind, raw, size_sig or "-", code)
            else:
                logger.info("ALIAS   : Skipped %s '%s' (%s)", kind, raw, reason)
            with state.lock:
                if state.raw_bill is not None:
                    enriched = active_matcher.enrich_bill(
                        state.raw_bill, bill_type=state.last_bill_type
                    )
                    state.latest = {**state.latest, "bill": enriched}
                return {**state.latest, "alias_saved": saved, "alias_reason": reason}

        @app.get("/api/aliases", dependencies=[Depends(local_only)])
        def get_aliases() -> dict[str, Any]:
            return {"aliases": active_matcher.store.list_aliases()}

        @app.delete("/api/aliases", dependencies=[Depends(local_only)])
        def delete_alias(
            kind: str = Query(...),
            norm_key: str = Query(...),
            size_sig: str = Query(""),
            bill_type: str = Query("*"),
        ) -> dict[str, bool]:
            deleted = active_matcher.store.delete_alias(kind, norm_key, size_sig, bill_type)
            return {"deleted": deleted}

        @app.post("/api/fill_report", dependencies=[Depends(local_only)])
        def fill_report(payload: dict[str, Any] = Body(...)) -> dict[str, bool]:
            logger.info(
                "FILL    : Bill %s | Party=%s | Added=%s/%s rows | StockBlocked=%s | Unmatched=%s"
                " | BillTotal=%s | FormTotal=%s",
                payload.get("serial_no") or "-",
                "OK" if payload.get("party_filled") else "MANUAL",
                payload.get("added", 0),
                payload.get("total_items", 0),
                payload.get("stock_blocked", 0),
                payload.get("unmatched", 0),
                payload.get("bill_total", "?"),
                payload.get("form_total", "?"),
            )
            return {"ok": True}

        @app.get("/api/qr.png", dependencies=[Depends(local_only)])
        def qr_png() -> Response:
            import qrcode

            buffer = io.BytesIO()
            qrcode.make(phone_url).save(buffer, format="PNG")
            return Response(buffer.getvalue(), media_type="image/png")

    return app
