"""Shared-cache Axtron Urdu/RO glossary & read-only portal rate/history sync."""
from __future__ import annotations

import json
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from axtron_scanner.matcher import parse_catalog_html
from axtron_scanner.store import ScannerStore

MAX_GLOSSARY_CHARS = 16000
META_TTL_SECONDS = 86400

URDU_DOMAIN_GLOSSARY = (
    "ویسل=Vessel FRP (keep size e.g. 10*54 N or 13*54 B)",
    "نالی/ہوزنگ/جمبو ہوزنگ=Filter Housing (NEVER Pipe! Keep size e.g. 1 inch, 3/4, 1/2, Jumbo)",
    "فٹ پائپ/پائپ=Pipe (keep size e.g. 1 inch Sch-80 or 6mm or 10mm or 32mm)",
    "سلوشن/پولیو/گم=Polo PVC Solvent (75g, 125g, 250g, 500g, Hydroplast 479ml)",
    "ملٹی پورٹ وال/وال ملٹی پورٹ=Multiport Sand Valve",
    "کلو آرسینک رموول کینیڈا/آرسینک میڈیا=Arsenic Media Canada",
    "ریزن/آئن ایکسچینج=Resin Media",
    "ممبرین=Membrane (keep brand/size e.g. 100 GPD, 8*40, 4*40, UF)",
    "ممبرین شیل/شیل=Membrane Shell",
    "پی پی ایف/PPF/S/P=PPF Sediment Cartridge",
    "سی ٹی او/گیک=CTO GAC Carbon Cartridge",
    "سولونائڈ وال=Solenoid Valve",
    "گیٹ وال=Gate Valve SS",
    "فلینج=Flange Sch-80",
    "فلو میٹر=Flow Meter GPM",
    "(2+1) گیج/پریشر گیج=Pressure Gauge",
    "آن لائن ٹی ڈی ایس میٹر=Online TDS Meter",
    "LP/ایل پی سوئچ=Low Pressure Switch",
    "HP/ایچ پی سوئچ=High Pressure Switch",
    "یو ایف/UF III=UF Membrane",
    "پمپ/بوسٹر پمپ/ڈوزنگ پمپ/LY=Pump Booster Dosing Feed CNP",
    "ٹینک=Storage Tank",
    "مکسنگ وال=Mixing Valve",
    'یونین=Union Sch-80 (handwritten 1" at rate ~200-240 is 1 Inch, not 1.1/4)',
    "ایلبو=Elbow Sch-80",
    "ٹی/T=Tee Sch-80",
    "10x6x10 T/پلین T=Plain Tee",
    "B/V=Ball Valve Sch-80",
    "M/S=Male Socket Sch-80",
    "F/S=Female Socket Sch-80",
    "P/S=Plain Socket Sch-80",
    "R.B/RB/چوڑی بش=Reducer Bush Sch-80",
    "بیرل نپل/پیرل نپل=Barrel Nipple",
    "ٹائی کلپ/ٹائی کیپ=Tie Clip",
    "فلیکسیبل پائپ=Flexible Pipe",
    "گز تار/تار=Wire (keep gauge e.g. 7/29, 40/76)",
    "ٹیفلون ٹیپ=Teflon Tape (~Rs.18-30 — never use for expensive items)",
    "Footer Words: لیبر/پیٹرول/کرایہ/بلٹی=freight_charges | ڈسکاؤنٹ/لیس=discount_amount | "
    "سابقہ=previous_balance | وصول/کیش=cash_received | بقایا=closing_balance",
    "Parties: ہیرا بھائی=Heera Bhai | شیخ ظفر=Shaikh Zafar | شرجیل HYD=Sharjeel HYD | "
    "حمزہ HYD=Hamza HYD | منیر خانپور=Munir Khanpur | صلاح الدین DIK=Salahuddin DIK | "
    "عمران خانی BWP=Imran BWP",
)

_AJAX_FIXED_RE = re.compile(r"""id=["']ajax_fixed["'][^>]*value=["'](\d+)["']""")


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_row = False
        self.in_cell = False
        self.cell: list[str] = []
        self.row: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self.in_row = True
            self.row = []
        elif tag in ("td", "th") and self.in_row:
            self.in_cell = True
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self.in_cell:
            self.row.append(" ".join("".join(self.cell).replace("\xa0", " ").split()))
            self.in_cell = False
        elif tag == "tr" and self.in_row:
            if self.row:
                self.rows.append(self.row)
            self.in_row = False


def _to_float(val: Any) -> float:
    try:
        return float(str(val).replace(",", "").strip() or 0)
    except (TypeError, ValueError):
        return 0.0


def parse_product_list_html(html: str) -> dict[str, dict[str, Any]]:
    """Parse `/product2/product_list.php` HTML table into `{code: {name, unit, prate, srate}}`."""
    parser = _TableParser()
    parser.feed(html)
    out: dict[str, dict[str, Any]] = {}
    for r in parser.rows:
        if len(r) < 6 or r[0].lower() == "sr.no":
            continue
        code = r[1].strip()
        if not code:
            continue
        out[code] = {
            "name": r[2].strip(),
            "unit": r[3].strip(),
            "prate": _to_float(r[4]),
            "srate": _to_float(r[5]),
        }
    return out


def parse_party_list_html(html: str) -> list[dict[str, str]]:
    """Parse `/party/party_list.php` HTML table including phone (`cperson`), address & city."""
    parser = _TableParser()
    parser.feed(html)
    out: list[dict[str, str]] = []
    for r in parser.rows:
        if len(r) < 7 or r[0].lower() == "sr.no":
            continue
        code = r[2].strip()
        name = r[3].strip()
        if not code or not name:
            continue
        out.append({
            "code": code,
            "atype": r[1].strip(),
            "name": name,
            "cperson": r[4].strip(),
            "address": r[5].strip(),
            "city": r[6].strip(),
            "group": r[7].strip() if len(r) > 7 else "",
        })
    return out


def parse_voucher_detail_html(html: str) -> dict[str, Any]:
    """Parse `/details/voucher_detail.php` into `{voucher_date, party_code, items}`."""
    parser = _TableParser()
    parser.feed(html)
    party_code = ""
    voucher_date = ""
    items: list[dict[str, Any]] = []
    in_items = False
    for r in parser.rows:
        for i, cell in enumerate(r[:-1]):
            low = cell.strip().lower()
            if low == "party code" and not party_code:
                party_code = r[i + 1].strip()
            elif low == "voucher date" and not voucher_date:
                voucher_date = r[i + 1].strip()
        head = [c.strip().lower() for c in r[:6]]
        if head == ["code", "name", "unit", "qty", "rate", "amount"]:
            in_items = True
            continue
        if in_items and len(r) >= 6:
            code = r[0].strip()
            if not code or code.lower() in ("total", "sub total", "grand total"):
                in_items = False
                continue
            items.append({"code": code, "qty": _to_float(r[3]), "rate": _to_float(r[4])})
    return {"voucher_date": voucher_date, "party_code": party_code, "items": items}


def _clean_party_name(label: str) -> str:
    return re.sub(r"\s*-\s*[A-Za-z0-9]+$", "", label).strip()


def _clean_product_name(label: str, code: str) -> str:
    name = re.sub(rf"\s*-\s*{re.escape(code)}$", "", label).strip()
    name = name.replace("Sch-80 China", "Sch-80").replace("China", "").strip()
    return " ".join(name.split())


def _join_bounded(prefix: str, entries: list[str], sep: str, budget: int) -> str:
    if not entries or budget <= len(prefix):
        return ""
    used = len(prefix)
    chosen: list[str] = []
    for entry in entries:
        extra = len(entry) + (len(sep) if chosen else 0)
        if used + extra > budget:
            break
        chosen.append(entry)
        used += extra
    return prefix + sep.join(chosen) if chosen else ""


CORE_CATALOG_KEYWORDS = (
    "sch-80", "housing", "solvent", "membrane", "mambrane", "ppf", "cto", "gac",
    "vessel", "multiport", "valve", "switch", "flow meter", "pressure gauge",
    "tds", "wire", "teflon", "reducer", "elbow", "union", "tee", "nipple", "flang",
)


def build_glossary_text(
    parties: list[dict[str, str]],
    products: list[dict[str, str]],
    product_meta: dict[str, dict[str, Any]] | None = None,
    history_stats: dict[str, Any] | None = None,
    aliases: dict[str, dict[str, str]] | None = None,
) -> str:
    """Build deterministic, frequency-prioritized glossary within Gemini cache budget."""
    meta = product_meta or {}
    stats = history_stats or {}
    sold_counts: dict[str, int] = stats.get("sold_counts") or {}
    party_counts: dict[str, int] = stats.get("party_counts") or {}
    hist_rates: dict[str, float] = stats.get("hist_rates") or {}

    sorted_parties = sorted(
        parties,
        key=lambda p: (
            -int(party_counts.get(p.get("code", ""), 0)),
            _clean_party_name(p.get("label", "")).lower(),
            p.get("code", ""),
        ),
    )
    party_names = []
    seen_p: set[str] = set()
    for p in sorted_parties:
        name = _clean_party_name(p.get("label", ""))
        if name and name.lower() not in seen_p:
            seen_p.add(name.lower())
            party_names.append(name)
        if len(party_names) >= 130:
            break

    def _is_core(label: str) -> int:
        low = label.lower()
        return 0 if any(kw in low for kw in CORE_CATALOG_KEYWORDS) else 1

    sorted_prods = sorted(
        products,
        key=lambda p: (
            -int(sold_counts.get(p.get("code", ""), 0)),
            _is_core(p.get("label", "")),
            0 if (meta.get(p.get("code", ""), {}).get("prate", 0) or
                  meta.get(p.get("code", ""), {}).get("srate", 0)) > 0 else 1,
            _clean_product_name(p.get("label", ""), p.get("code", "")).lower(),
            p.get("code", ""),
        ),
    )
    prod_entries = []
    for p in sorted_prods:
        code = p.get("code", "")
        cname = _clean_product_name(p.get("label", ""), code)
        m = meta.get(code, {})
        ref = hist_rates.get(code) or m.get("srate") or m.get("prate") or 0
        prod_entries.append(f"{cname}={int(round(ref))}" if ref > 0 else cname)

    alias_parts = []
    for kind in ("party", "product"):
        for k, v in sorted((aliases or {}).get(kind, {}).items()):
            alias_parts.append(f"{k}->{v}")

    header = "SHARED AXTRON CATALOG & URDU GLOSSARY (use exact catalog names):"
    rules_sec = "URDU/SHORTHAND TERMS:\n" + "\n".join(URDU_DOMAIN_GLOSSARY)
    alias_sec = _join_bounded("LEARNED ALIASES: ", alias_parts[:50], " | ", 1600)
    party_sec = _join_bounded("ACTIVE PARTIES: ", party_names, ", ", 4200)
    used_chars = len(header) + len(rules_sec) + len(alias_sec) + len(party_sec) + 16
    prod_budget = max(2500, MAX_GLOSSARY_CHARS - used_chars)
    prod_sec = _join_bounded(
        "TOP ACTIVE PRODUCTS (Name=ApproxRs): ", prod_entries, " | ", prod_budget
    )

    sections = [s for s in (header, rules_sec, alias_sec, party_sec, prod_sec) if s]
    text = "\n\n".join(sections)
    if len(text) <= MAX_GLOSSARY_CHARS:
        return text
    cut = text[:MAX_GLOSSARY_CHARS]
    last_sep = max(cut.rfind(" | "), cut.rfind(", "), cut.rfind("\n"))
    return cut[:last_sep].rstrip() if last_sep > 0 else cut


def _sync_to_store(store: ScannerStore, payload: dict[str, Any]) -> None:
    cat = payload.get("catalog") or {}
    if cat.get("products"):
        store.upsert_catalog(cat.get("parties") or [], cat.get("products") or [])
    if payload.get("party_details"):
        store.upsert_party_details(payload["party_details"])
    if payload.get("product_meta"):
        store.upsert_product_meta(
            payload["product_meta"], payload.get("history_stats") or {}
        )
    if payload.get("party_item_stats"):
        store.upsert_party_item_stats(payload["party_item_stats"])


def sync_portal_metadata(
    storage_dir: Path, max_vouchers: int = 150, store: ScannerStore | None = None
) -> dict[str, Any]:
    """Load cached portal rates/history/parties or fetch read-only from live portal."""
    storage_dir.mkdir(parents=True, exist_ok=True)
    cache_path = storage_dir / "portal_meta.json"
    if cache_path.exists() and (time.time() - cache_path.stat().st_mtime) < META_TTL_SECONDS:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("product_meta"):
                if store is not None:
                    _sync_to_store(store, cached)
                return cached
        except (ValueError, OSError):
            pass

    from axtron_portal.config import load_config, resolve_url
    from axtron_portal.http_client import login_http, request_http
    import requests

    cfg = load_config()
    with requests.Session() as main_sess:
        sales_resp = request_http(cfg, "GET", "/sales_invoice.php", session=main_sess)
        if sales_resp.redirected_to_login:
            login_http(cfg, session=main_sess)
            sales_resp = request_http(cfg, "GET", "/sales_invoice.php", session=main_sess)
        catalog = parse_catalog_html(sales_resp.body)
        m_no = _AJAX_FIXED_RE.search(sales_resp.body)
        max_no = int(m_no.group(1)) if m_no else 0

        prod_resp = request_http(cfg, "POST", "/product2/product_list.php", session=main_sess)
        product_meta = parse_product_list_html(prod_resp.body)

        party_resp = request_http(cfg, "POST", "/party/party_list.php", session=main_sess)
        party_details = parse_party_list_html(party_resp.body)
        cookies = main_sess.cookies.copy()

    sold_counts: Counter[str] = Counter()
    party_counts: Counter[str] = Counter()
    rate_lists: dict[str, list[float]] = defaultdict(list)
    pair_rates: dict[tuple[str, str], dict[str, Any]] = {}

    if max_no > 0 and max_vouchers > 0:
        detail_url = resolve_url(cfg.base_url, "/details/voucher_detail.php")
        tls = threading.local()
        sessions: list[requests.Session] = []
        sess_lock = threading.Lock()

        def fetch_one(vno: int) -> dict[str, Any] | None:
            sess = getattr(tls, "sess", None)
            if sess is None:
                sess = requests.Session()
                sess.cookies.update(cookies)
                tls.sess = sess
                with sess_lock:
                    sessions.append(sess)
            try:
                resp = sess.post(
                    detail_url,
                    data={"type": "SL", "B_ID": "1", "no": str(vno)},
                    allow_redirects=False,
                    timeout=cfg.timeout_seconds,
                )
                return parse_voucher_detail_html(resp.text)
            except requests.RequestException:
                return None

        vr_nos = [max_no - i for i in range(max_vouchers) if max_no - i > 0]
        try:
            with ThreadPoolExecutor(max_workers=6) as pool:
                for det in pool.map(fetch_one, vr_nos):
                    if not det:
                        continue
                    pcode = det.get("party_code") or ""
                    vdate = det.get("voucher_date") or ""
                    if pcode:
                        party_counts[pcode] += 1
                    for it in det["items"]:
                        sold_counts[it["code"]] += 1
                        rate = float(it["rate"] or 0)
                        if rate > 0:
                            rate_lists[it["code"]].append(rate)
                        if pcode and rate > 0:
                            key = (pcode, it["code"])
                            cur = pair_rates.get(key)
                            if cur is None:
                                pair_rates[key] = {
                                    "vr_type": "SL",
                                    "party_code": pcode,
                                    "product_code": it["code"],
                                    "last_rate": rate,
                                    "min_rate": rate,
                                    "max_rate": rate,
                                    "tx_count": 1,
                                    "last_date": vdate,
                                }
                            else:
                                cur["min_rate"] = min(cur["min_rate"], rate)
                                cur["max_rate"] = max(cur["max_rate"], rate)
                                cur["tx_count"] += 1
        finally:
            for sess in sessions:
                sess.close()

    hist_rates = {c: round(statistics.median(rs), 2) for c, rs in rate_lists.items() if rs}
    history_stats = {
        "sold_counts": dict(sold_counts),
        "party_counts": dict(party_counts),
        "hist_rates": hist_rates,
    }
    payload = {
        "synced_at": int(time.time()),
        "catalog": catalog,
        "party_details": party_details,
        "product_meta": product_meta,
        "history_stats": history_stats,
        "party_item_stats": list(pair_rates.values()),
    }
    if store is not None:
        _sync_to_store(store, payload)
    tmp_path = cache_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp_path.replace(cache_path)
    return payload
