"""Match extracted Urdu/shorthand bill parties and items against Axtron portal catalogs."""
from __future__ import annotations

import re
import threading
from difflib import SequenceMatcher
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from axtron_scanner.store import (
    ScannerStore,
    canonicalize_size_sig,
    extract_phone_digits,
    is_family_stem,
    normalize_alias_key,
)

PARTY_THRESHOLD = 0.62
PRODUCT_THRESHOLD = 0.58
FILLER_WORDS = frozenset({"china", "sch", "80", "pvc", "inch", "frp", "pak", "gram"})
MODIFIER_WORDS = frozenset({"female", "male", "brass", "ss", "reducer", "elbow", "tee"})
URDU_WORD_RE = re.compile(r"^[\u0600-\u06ff]+$")
URDU_SCRIPT_RE = re.compile(r"[\u0600-\u06ff]+")

URDU_HINTS = (
    ("ویسل", " vessel "),
    ("پائپ", " pipe "),
    ("ایلبو", " elbow "),
    ("یونین", " union "),
    ("وال", " valve "),
    ("ملٹی", " multiport "),
    ("آرسینک", " arsenic "),
    ("میڈیا", " media "),
    ("کینیڈا", " canada "),
    ("ریموول", " removal "),
    ("رموول", " removal "),
    ("ممبرین", " membrane "),
    ("شیل", " membrane shell "),
    ("نالی", " housing "),
    ("ہوزنگ", " housing "),
    ("سلوشن", " solvent pvc "),
    ("ٹائی", " tie clip "),
    ("کلپ", " clip "),
    ("کیپ", " clip "),
    ("چوڑی", " reducer "),
    ("بش", " bush "),
    ("گز", " wire "),
    ("تار", " wire "),
    ("سولونائڈ", " solenoid "),
    ("گیٹ", " gate "),
    ("فلینج", " flange "),
    ("ڈوزنگ", " dosing pump "),
    ("ٹینک", " tank "),
    ("بیرل", " barrel "),
    ("نپل", " nipple "),
    ("فلیکسیبل", " flexible "),
    ("مکسنگ", " mixing "),
    ("کمرشل", " commercial "),
    ("مکمل", " complete "),
    ("گیج", " pressure gauge "),
    ("فلو", " flow meter "),
    ("ٹیفلون", " teflon "),
    ("ٹیپ", " tape "),
)
TYPO_FIXES = (
    ("presure", "pressure"),
    ("mambrane", "membrane"),
    ("berral", "barrel"),
    ("avilable", "available"),
    ("solonide", "solenoid"),
    ("solonid", "solenoid"),
    ("flang", "flange"),
    ("flim", "film"),
    ("pain middle", "plain middle"),
    ("pain tee", "plain tee"),
)
PARTY_ALIASES = (
    ("shaikh", "sheikh"),
    ("bwp", "bahawalpur"),
    ("hyd", "hyderabad"),
    ("dik", "d i khan"),
    ("ryk", "rahim yar khan"),
    ("lhr", "lahore"),
    ("khi", "karachi"),
    ("mlt", "multan"),
)
PLACEHOLDER_TERMS = ("new name", "not available", "testing item")
SIZE_RE = re.compile(
    r"(?<![a-z0-9])(?:\d+\*\d+(?:\.\d+/\d+|/\d+)?|"
    r"\d+\.\d+/\d+|\d+/\d+|\d+mm|\d+ml|\d+g(?:pm|pd)?|\d+)(?![a-z0-9])"
)


class _SelectParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.select_id: str | None = None
        self.in_option = False
        self.option_code = ""
        self.parts: list[str] = []
        self.result: dict[str, list[dict[str, str]]] = {"parties": [], "products": []}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "select" and attr_map.get("id") in ("acname", "pname_s"):
            self.select_id = attr_map["id"]
        elif tag == "option" and self.select_id:
            self.in_option = True
            self.option_code = (attr_map.get("value") or "").strip()
            self.parts = []

    def handle_data(self, data: str) -> None:
        if self.in_option:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "select":
            self.select_id = None
        elif tag == "option" and self.in_option:
            label = " ".join("".join(self.parts).replace("\xa0", " ").split())
            if self.option_code and label:
                key = "parties" if self.select_id == "acname" else "products"
                self.result[key].append({"code": self.option_code, "label": label})
            self.in_option = False


def parse_catalog_html(html: str) -> dict[str, list[dict[str, str]]]:
    """Extract non-empty `#acname` parties and `#pname_s` products from portal HTML."""
    parser = _SelectParser()
    parser.feed(html)
    return parser.result


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _alias_key(text: str) -> str:
    return normalize_alias_key(text)


def _normalize(text: str, *, is_party: bool = False) -> str:
    s = " " + text.replace("\xa0", " ").lower() + " "
    if is_party:
        s = re.sub(r"\s+-\s+[a-z0-9]+$", "", s)
        for src, dst in PARTY_ALIASES:
            s = re.sub(rf"\b{re.escape(src)}\b", dst, s)
        return re.sub(r"[^\w]+", " ", s, flags=re.UNICODE).strip()

    s = re.sub(r"\(\s*\d+\s*\+\s*\d+\s*\)", " ", s)
    s = re.sub(r"\b0+([1-9])", r"\1", s)
    for bad, good in TYPO_FIXES:
        s = s.replace(bad, good)
    for sym, rep in (
        ("1¼", " 1.1/4 "), ("1½", " 1.1/2 "), ("1¾", " 1.3/4 "),
        ("¼", " 1/4 "), ("½", " 1/2 "), ("¾", " 3/4 "),
    ):
        s = s.replace(sym, rep)
    s = re.sub(r"\b1\.25\b", "1.1/4", s)
    s = re.sub(r"\b1\.5\b", "1.1/2", s)
    s = re.sub(r"(\d(?:\.\d+/\d+|/\d+)?)\s*[x×]\s*(\d(?:\.\d+/\d+|/\d+)?)", r"\1*\2", s)
    s = re.sub(r'(\d(?:\.\d+/\d+|/\d+)?)"', r"\1 inch ", s)
    s = re.sub(r"\b(6|8|10|12|16|20|32)\s*m\b", r"\1mm", s)
    s = re.sub(r"\bs\s*/\s*p\b", " ppf ", s)
    for urdu, eng in URDU_HINTS:
        s = s.replace(urdu, eng)
    if "solvent" in s:
        s = re.sub(r"\bsolution\b", " solvent pvc ", s)
    elif "solution" in s and "antiscalant" not in s:
        s = re.sub(r"\bsolution\b", " solvent pvc ", s)
    if "flow" in s:
        s = re.sub(r"\b(\d+)\s*g(?:pm)?\b", r"\1 gpm", s)
    else:
        s = re.sub(r"\b(\d+)\s*(?:gm|gram)\b", r"\1g", s)
        if "solvent" in s:
            s = re.sub(r"\b(\d+)\s*ml\b", r"\1g", s)
    for pat, rep in (
        (r"\bm\s*/\s*s\b", " male socket "),
        (r"\bf\s*/\s*s\b", " female socket "),
        (r"\bp\s*/\s*s\b", " plain socket "),
        (r"\bb\s*/\s*v\b", " ball valve "),
        (r"\br\s*\.?\s*b\b", " reducer bush "),
        (r"\blp\b", " low pressure switch "),
        (r"\bhp\b", " high pressure switch "),
    ):
        s = re.sub(pat, rep, s)
    s = re.sub(r"\bsch[- ]*80\b", " ", s)
    return " ".join(re.findall(r"[a-z0-9.*\/]+|[\u0600-\u06ff]+", s))


def _strip_code_suffix(label: str, code: str) -> str:
    suffix = f"- {code}".lower()
    low = label.lower()
    if low.endswith(suffix):
        return label[: len(label) - len(suffix)].strip()
    return re.sub(r"\s+-\s+[a-z0-9.*\/]+$", "", label, flags=re.IGNORECASE).strip()


def _words(norm_text: str) -> set[str]:
    all_toks = [
        tok for tok in norm_text.split()
        if tok not in FILLER_WORDS and not SIZE_RE.fullmatch(tok) and len(tok) > 0
    ]
    ascii_toks = {t for t in all_toks if not URDU_WORD_RE.fullmatch(t)}
    return ascii_toks if ascii_toks else set(all_toks)


def _extract_sizes(norm_text: str) -> set[str]:
    return set(SIZE_RE.findall(norm_text))


def score_option(
    raw: str, en: str, opt_code: str, opt_label: str, *, is_party: bool = False
) -> float:
    """Compute similarity score in [0, 1] between extracted text and a portal option."""
    clean_label = _strip_code_suffix(opt_label, opt_code)
    en_clean = URDU_SCRIPT_RE.sub(" ", en or "").strip() if not is_party else (en or "")
    q_norm = _normalize(f"{en_clean} {raw}".strip(), is_party=is_party)
    if not q_norm:
        return 0.0
    o_norm = _normalize(clean_label, is_party=is_party)
    if not o_norm:
        return 0.0
    q_words, o_words = _words(q_norm), _words(o_norm)
    q_en_norm = _normalize(en_clean or raw, is_party=is_party)
    if not q_en_norm:
        q_en_norm = q_norm

    if opt_code.lower() in q_norm.split() and not any(
        p in o_norm for p in PLACEHOLDER_TERMS
    ):
        is_size_code = bool(SIZE_RE.fullmatch(opt_code.lower()))
        if not is_size_code or bool(q_words & o_words):
            return 0.98

    seq = SequenceMatcher(None, q_en_norm, o_norm).ratio()

    if q_words and o_words:
        hits = len(q_words & o_words)
        recall = hits / len(q_words)
        precision = hits / len(o_words)
        token_score = 0.65 * recall + 0.35 * precision
    else:
        token_score = 0.0

    score = 0.65 * token_score + 0.35 * seq
    if is_party:
        return max(0.0, min(1.0, score))

    q_sizes, o_sizes = _extract_sizes(q_norm), _extract_sizes(o_norm)
    if q_sizes:
        if q_sizes.issubset(o_sizes):
            score += 0.25
        elif q_sizes & o_sizes:
            score += 0.08
        else:
            score -= 0.40
    elif o_sizes:
        score -= 0.15

    extra_mods = (o_words & MODIFIER_WORDS) - q_words
    if extra_mods:
        score -= 0.12 * len(extra_mods)
    if any(p in o_norm for p in PLACEHOLDER_TERMS):
        score -= 0.35
    return max(0.0, min(1.0, score))


class CatalogMatcher:
    """Thread-safe SQLite-backed party/product catalog & scoped alias matcher."""

    def __init__(self, storage_dir: Path | None = None) -> None:
        self._dir = storage_dir
        self._lock = threading.Lock()
        self.store = ScannerStore(storage_dir)
        self._parties: list[dict[str, str]] = []
        self._products: list[dict[str, str]] = []
        self._product_meta: dict[str, dict[str, Any]] = {}
        self._history_stats: dict[str, Any] = {}
        self._refresh_memory()

    def _refresh_memory(self) -> None:
        parties = [
            {
                "code": p["code"],
                "label": p["label"],
                "phone_digits": p.get("phone_digits") or "",
                "atype": p.get("atype") or "",
                "city": p.get("city") or "",
            }
            for p in self.store.load_parties()
        ]
        products = [
            {"code": p["code"], "label": p["label"]}
            for p in self.store.load_products()
        ]
        product_meta, history_stats = self.store.load_product_meta()
        with self._lock:
            self._parties = parties
            self._products = products
            self._product_meta = product_meta
            self._history_stats = history_stats

    def counts(self) -> dict[str, int]:
        return self.store.counts()

    def set_catalog(
        self, parties: list[dict[str, str]], products: list[dict[str, str]]
    ) -> dict[str, int]:
        res = self.store.upsert_catalog(parties, products)
        self._refresh_memory()
        return res

    def save_alias(
        self,
        kind: str,
        raw_text: str,
        code: str,
        *,
        size_sig: str = "",
        bill_type: str = "*",
        rate: float | None = None,
    ) -> tuple[bool, str]:
        return self.store.save_alias(
            kind, raw_text, code, size_sig=size_sig, bill_type=bill_type, rate=rate
        )

    def aliases_copy(self) -> dict[str, dict[str, str]]:
        return self.store.aliases_copy()

    def set_party_details(self, rows: list[dict[str, Any]]) -> int:
        count = self.store.upsert_party_details(rows)
        self._refresh_memory()
        return count

    def set_product_meta(
        self,
        product_meta: dict[str, dict[str, Any]],
        history_stats: dict[str, Any] | None = None,
    ) -> None:
        self.store.upsert_product_meta(product_meta, history_stats)
        self._refresh_memory()

    def _ref_and_cost(
        self,
        code: str,
        product_meta: dict[str, dict[str, Any]],
        history_stats: dict[str, Any],
        party_stats: dict[str, dict[str, Any]],
    ) -> tuple[float, float, float, str, int]:
        m = product_meta.get(code) or {}
        hist_rates: dict[str, float] = history_stats.get("hist_rates") or {}
        sold_counts: dict[str, int] = history_stats.get("sold_counts") or {}
        prate = float(m.get("prate") or 0.0)
        srate = float(m.get("srate") or 0.0)
        party_last = float((party_stats.get(code) or {}).get("last_rate") or 0.0)
        hist = float(hist_rates.get(code) or 0.0)
        ref = party_last or hist or srate or (prate * 1.22 if prate > 0 else 0.0)
        return ref, party_last, prate, str(m.get("unit") or ""), int(sold_counts.get(code) or 0)

    def _match_party_phone(
        self, phone: str, parties: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        digits = extract_phone_digits(phone)
        if len(digits) < 9:
            return None
        for p in parties:
            if p.get("phone_digits") and p["phone_digits"].endswith(digits[-9:]):
                return {"code": p["code"], "label": p["label"], "score": 0.99, "by": "phone"}
        hit = self.store.find_party_by_phone(phone)
        if hit:
            return {"code": hit["code"], "label": hit["label"], "score": 0.99, "by": "phone"}
        return None

    def _match(
        self,
        kind: str,
        raw: str,
        en: str,
        options: list[dict[str, Any]],
        threshold: float,
        *,
        size_spec: str = "",
        eff_rate: float | None = None,
        product_meta: dict[str, dict[str, Any]] | None = None,
        history_stats: dict[str, Any] | None = None,
        party_stats: dict[str, dict[str, Any]] | None = None,
        bill_type: str = "sales",
        phone: str = "",
    ) -> dict[str, Any]:
        is_party = kind == "party"
        if is_party and phone:
            phone_hit = self._match_party_phone(phone, options)
            if phone_hit:
                return {**phone_hit, "candidates": [phone_hit]}

        item_size = canonicalize_size_sig(kind, size_spec, f"{raw} {en}")
        alias_code = self.store.lookup_alias(
            kind, [raw, en], size_sig=item_size, bill_type=bill_type
        )
        meta = product_meta or {}
        stats = history_stats or {}
        pstats = party_stats or {}

        if alias_code:
            label = next((o["label"] for o in options if o["code"] == alias_code), alias_code)
            res: dict[str, Any] = {
                "code": alias_code, "label": label, "score": 1.0,
                "candidates": [{"code": alias_code, "label": label, "score": 1.0}],
            }
            if not is_party:
                ref_rate, party_last, cost_rate, _u, _sc = self._ref_and_cost(
                    alias_code, meta, stats, pstats
                )
                if cost_rate > 0:
                    res["prate"] = cost_rate
                if party_last > 0:
                    res["party_last_rate"] = party_last
                if (
                    eff_rate
                    and ref_rate > 0
                    and (eff_rate / ref_rate > 3.5 or eff_rate / ref_rate < 0.28)
                ):
                    res["price_warning"] = (
                        f"Verify alias {alias_code}: bill rate {eff_rate:g} vs ~{ref_rate:g}"
                    )
            return res

        scored: list[tuple[float, float, dict[str, Any], bool, float, float, float]] = []
        for opt in options:
            base = score_option(raw, en, opt["code"], opt["label"], is_party=is_party)
            if base <= 0:
                continue
            raw_sem = base
            price_blocked = False
            ref_rate = 0.0
            party_last = 0.0
            cost_rate = 0.0
            if not is_party:
                ref_rate, party_last, cost_rate, _unit, sold_count = self._ref_and_cost(
                    opt["code"], meta, stats, pstats
                )
                if eff_rate is not None and eff_rate > 0:
                    if ref_rate > 0 and (eff_rate / ref_rate > 3.5 or eff_rate / ref_rate < 0.28):
                        base -= 0.55
                        price_blocked = True
                    elif party_last > 0 and 0.85 <= eff_rate / party_last <= 1.15:
                        base += 0.24
                    elif ref_rate > 0 and 0.78 <= eff_rate / ref_rate <= 1.28:
                        base += 0.18
                    if cost_rate > 0 and eff_rate < cost_rate * 0.85:
                        base -= 0.18
                if party_last > 0:
                    base += 0.06
                elif sold_count > 0 or cost_rate > 0 or ref_rate > 0:
                    base += 0.03
            adj = max(0.0, min(1.0, base))
            scored.append((adj, raw_sem, opt, price_blocked, ref_rate, party_last, cost_rate))

        scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
        sem_sorted = sorted(scored, key=lambda row: row[1], reverse=True)
        top_sem = sem_sorted[0] if sem_sorted else None

        ambiguous_family = (
            not is_party
            and not item_size
            and (is_family_stem(raw) or is_family_stem(en))
        )

        # Prevent wrong runner-up from taking over when top semantic match failed rate sanity gate.
        runner_up_blocked = (
            not is_party
            and top_sem is not None
            and top_sem[3]
            and top_sem[1] >= threshold
            and (not scored or scored[0][1] < top_sem[1] - 0.08)
        )

        if runner_up_blocked and top_sem is not None:
            ordered = [top_sem] + [r for r in scored if r[2]["code"] != top_sem[2]["code"]]
        else:
            ordered = scored

        candidates = [
            {
                "code": opt["code"],
                "label": opt["label"],
                "score": round(rsem if r[3] and runner_up_blocked else s, 3),
            }
            for r in ordered[:5]
            for s, rsem, opt in [(r[0], r[1], r[2])]
            if (rsem if r[3] and runner_up_blocked else s) > 0
        ]

        if ambiguous_family:
            return {
                "code": None,
                "label": "",
                "score": candidates[0]["score"] if candidates else 0.0,
                "ambiguous_size": True,
                "candidates": candidates,
            }

        if runner_up_blocked and top_sem is not None:
            ratio = (eff_rate / top_sem[4]) if (eff_rate and top_sem[4] > 0) else 0.0
            unit_hint = " (check dozen/roll vs feet?)" if ratio > 8 or 0 < ratio < 0.15 else ""
            return {
                "code": None,
                "label": "",
                "score": round(top_sem[1], 3),
                "candidates": candidates,
                "price_warning": (
                    f"Blocked {top_sem[2]['label']}: bill rate {eff_rate:g} "
                    f"vs catalog ~{top_sem[4]:g}{unit_hint}"
                ),
            }

        if scored and scored[0][0] >= threshold and not scored[0][3]:
            adj, _sem, top_opt, _pb, _rr, party_last, cost_rate = scored[0]
            result: dict[str, Any] = {
                "code": top_opt["code"],
                "label": top_opt["label"],
                "score": round(adj, 3),
                "candidates": candidates,
            }
            if cost_rate > 0:
                result["prate"] = cost_rate
            if party_last > 0:
                result["party_last_rate"] = party_last
            return result

        result = {
            "code": None,
            "label": "",
            "score": candidates[0]["score"] if candidates else 0.0,
            "candidates": candidates,
        }
        if scored and scored[0][3]:
            result["price_warning"] = (
                f"Blocked {scored[0][2]['label']}: bill rate {eff_rate:g} "
                f"vs catalog ~{scored[0][4]:g}"
            )
        return result

    def enrich_bill(self, bill: dict[str, Any], bill_type: str = "sales") -> dict[str, Any]:
        """Return new bill dict enriched with matched codes, rate/cost hints & qty suggestions."""
        with self._lock:
            parties = list(self._parties)
            products = list(self._products)
            product_meta = dict(self._product_meta)
            history_stats = dict(self._history_stats)

        party_raw = str(bill.get("party") or "")
        party_en = str(bill.get("party_en") or "")
        phone = str(bill.get("phone") or "")
        party_match = self._match(
            "party", party_raw, party_en, parties, PARTY_THRESHOLD,
            bill_type=bill_type, phone=phone,
        )
        pcode = str(party_match.get("code") or "")
        vr_type = {"purchase": "PU", "sales_return": "SR"}.get(bill_type, "SL")
        party_stats = self.store.get_party_item_stats_map(pcode, vr_type=vr_type)

        new_items: list[dict[str, Any]] = []
        for item in bill.get("items") or []:
            qty = _num(item.get("qty"))
            rate = _num(item.get("rate"))
            amount = _num(item.get("amount"))
            eff_rate = round(rate, 2) if rate is not None else (
                round(amount / qty, 2) if qty and qty > 0 and amount and amount > 0 else None
            )
            size_spec = str(item.get("size_spec") or "")
            raw_name = str(item.get("name") or "")
            en_name = str(item.get("english_name") or "")
            combined_en = (
                f"{en_name} {size_spec}".strip()
                if size_spec and size_spec not in en_name
                else en_name
            )
            match = self._match(
                "product", raw_name, combined_en, products, PRODUCT_THRESHOLD,
                size_spec=size_spec, eff_rate=eff_rate,
                product_meta=product_meta, history_stats=history_stats,
                party_stats=party_stats, bill_type=bill_type,
            )
            qty_hint = None
            if qty is None and amount and amount > 0:
                hint_code = match["code"] or (
                    match["candidates"][0]["code"] if match["candidates"] else None
                )
                unit_hint = "Piece"
                if hint_code:
                    ref_rate, _pl, _cost, unit, _sc = self._ref_and_cost(
                        hint_code, product_meta, history_stats, party_stats
                    )
                    unit_hint = unit or "Piece"
                else:
                    ref_rate = 0.0
                chosen_rate = (rate if rate and rate > 0 else ref_rate)
                if chosen_rate > 0:
                    qty_hint = {
                        "suggested_qty": round(amount / chosen_rate, 2),
                        "ref_rate": round(chosen_rate, 2),
                        "unit": unit_hint,
                    }
            enriched_item = {**item, "effective_rate": eff_rate, "match": match}
            if qty_hint is not None:
                enriched_item["qty_hint"] = qty_hint
            new_items.append(enriched_item)

        return {**bill, "party_match": party_match, "items": new_items}
