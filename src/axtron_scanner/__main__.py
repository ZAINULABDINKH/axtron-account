"""Run: python -m axtron_scanner

PC page: http://127.0.0.1:47616 | phone: https://<LAN-IP>:47615
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import uvicorn
from dotenv import load_dotenv

from axtron_scanner.app import State, create_app
from axtron_scanner.certs import ensure_cert, ensure_token
from axtron_scanner.gemini import DEFAULT_MODEL, extract_bill
from axtron_scanner.glossary import build_glossary_text, sync_portal_metadata
from axtron_scanner.matcher import CatalogMatcher, parse_catalog_html
from axtron_scanner.stream import FrameHub

PHONE_PORT, PC_PORT = 47615, 47616  # PC_PORT is also hard-coded in extension/


class _FlushingStreamHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        super().emit(record)
        self.flush()


def setup_logging(log_file: Path) -> logging.Logger:
    """Configure UTF-8 flushing console + file logging for live CMD visibility."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("axtron_scanner")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    fmt = logging.Formatter("[%(asctime)s] %(message)s", datefmt="%H:%M:%S")
    stream_handler = _FlushingStreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return logger


def lan_ip() -> str:
    """Detect local LAN IPv4 address for phone camera URL without sending packets."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


async def serve() -> None:
    """Boot portal catalog/glossary sync, SQLite store, hub, and isolated phone/PC ASGI servers."""
    load_dotenv()
    scanner_dir = Path(".scanner")
    log_file = scanner_dir / "scanner.log"
    logger = setup_logging(log_file)
    ip = lan_ip()
    token = os.environ.get("AXTRON_SCANNER_TOKEN", "").strip() or ensure_token(scanner_dir)
    cert, key = ensure_cert(scanner_dir, ip)
    phone_url = f"https://{ip}:{PHONE_PORT}/m?token={token}"
    matcher = CatalogMatcher(scanner_dir)
    hub = FrameHub()
    shared_state = State()

    try:
        synced = sync_portal_metadata(scanner_dir, store=matcher.store)
        cat = synced.get("catalog") or {}
        if cat.get("products"):
            matcher.set_catalog(cat.get("parties") or [], cat.get("products") or [])
        matcher._refresh_memory()
    except Exception as exc:
        logger.warning("Catalog    : Sync deferred (%s) — using SQLite cache/tab.", exc)

    if matcher.counts()["products"] == 0:
        try:
            from axtron_portal.config import load_config
            from axtron_portal.http_client import request_http

            cfg = load_config()
            resp = request_http(cfg, "GET", "/sales_invoice.php")
            parsed = parse_catalog_html(resp.body)
            if parsed["products"]:
                matcher.set_catalog(parsed["parties"], parsed["products"])
        except Exception as exc:
            logger.warning("Catalog    : Deferred (%s) — will load from Chrome tab.", exc)

    glossary_state: dict[str, Any] = {"key": None, "text": ""}

    def _current_glossary() -> str:
        c = matcher.counts()
        key_tuple = (c["parties"], c["products"], c["aliases"])
        if glossary_state["key"] != key_tuple:
            with matcher._lock:
                parties = list(matcher._parties)
                products = list(matcher._products)
                meta = dict(matcher._product_meta)
                stats = dict(matcher._history_stats)
            glossary_state["text"] = build_glossary_text(
                parties, products, meta, stats, matcher.aliases_copy()
            )
            glossary_state["key"] = key_tuple
        return str(glossary_state["text"])

    glossary_text = _current_glossary()

    def _extract(
        image: bytes | Sequence[bytes], *, accuracy: str = "fast", bill_type: str = "sales"
    ) -> dict[str, Any]:
        return extract_bill(
            image, glossary=_current_glossary(), bill_type=bill_type, accuracy=accuracy
        )

    capture_dir = Path("captures") / "bills"
    phone_app = create_app(
        token=token, extractor=_extract, phone_url=phone_url, matcher=matcher,
        capture_dir=capture_dir, hub=hub, role="phone", shared_state=shared_state,
    )
    pc_app = create_app(
        token=token, extractor=_extract, phone_url=phone_url, matcher=matcher,
        capture_dir=capture_dir, hub=hub, role="pc", shared_state=shared_state,
    )
    phone = uvicorn.Server(uvicorn.Config(
        phone_app, host="0.0.0.0", port=PHONE_PORT,
        ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="warning"))
    pc = uvicorn.Server(uvicorn.Config(pc_app, host="127.0.0.1", port=PC_PORT, log_level="warning"))

    raw_key = os.environ.get("GEMINI_API_KEY", "").strip().strip("\"'")
    active_model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    counts = matcher.counts()
    # Keep raw pairing token out of scanner.log; print live URL once to stdout only.
    sys.stdout.write(f"Phone link : {phone_url}\n")
    sys.stdout.flush()
    logger.info("Phone link : https://%s:%d/m?token=*** (shown above & in QR)", ip, PHONE_PORT)
    logger.info("Local API  : http://127.0.0.1:%d", PC_PORT)
    logger.info(
        "Catalog    : %d parties, %d products (%d aliases, %d bills in SQLite)",
        counts["parties"], counts["products"], counts["aliases"], matcher.store.bill_count(),
    )
    logger.info(
        "Glossary   : %d chars (~%d tokens, frequency-ranked cache prefix)",
        len(glossary_text), max(1, len(glossary_text) // 4),
    )
    if raw_key:
        logger.info("Gemini     : key loaded (%d chars) | model=%s", len(raw_key), active_model)
    else:
        logger.warning("Gemini     : GEMINI_API_KEY missing in .env — capture will fail.")
    logger.info("Logs       : live below + %s", log_file)
    logger.info("Captures   : %s (every scanned .jpg + .json saved)", capture_dir)
    logger.info("Ready      : Live MJPEG stream active. Press Alt+Enter on any Chrome tab.")
    await asyncio.gather(phone.serve(), pc.serve())


def main() -> None:
    """CLI entrypoint for `python -m axtron_scanner`."""
    asyncio.run(serve())


if __name__ == "__main__":
    main()
