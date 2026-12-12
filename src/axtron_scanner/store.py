"""Thread-safe SQLite (WAL) brain for Axtron catalog, scoped aliases, stats, and bill ledger."""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

SIZE_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:\d+\*\d+(?:\.\d+/\d+|/\d+)?(?:\*\d+(?:\.\d+/\d+|/\d+)?)?|"
    r"\d+\.\d+/\d+|\d+/\d+|\d+\s*mm|\d+\s*ml|\d+\s*(?:g(?:pm|pd|ram)?)|"
    r"\d+(?:\.\d+/\d+|/\d+)?\s*(?:\"|inch)|"
    r"\b(?:7/29|40/76)\b|\d+)(?![a-z0-9])",
    re.IGNORECASE,
)

GENERIC_FAMILY_STEMS = frozenset({
    "نالی", "ہوزنگ", "housing", "filter housing", "جیمبو ہوزنگ", "جمبو ہوزنگ",
    "rb", "r.b", "r b", "reducer bush", "reducer bush sch 80", "چوڑی بش",
    "ms", "m/s", "m s", "male socket", "male socket sch 80",
    "fs", "f/s", "f s", "female socket", "female socket sch 80",
    "ps", "p/s", "p s", "plain socket", "plain socket sch 80",
    "bv", "b/v", "b v", "ball valve", "ball valve sch 80",
    "ایلبو", "elbow", "elbow sch 80",
    "یونین", "union", "union sch 80",
    "t", "ٹی", "tee", "tee sch 80",
    "سلوشن", "solution", "solvent", "pvc solvent", "solution antiscalant chemical",
    "پائپ", "فٹ پائپ", "pipe", "pipe sch 80",
    "شیل", "ممبرین شیل", "membrane shell",
    "ممبرین", "membrane",
    "ویسل", "vessel", "vessel frp",
    "وال", "valve", "ملٹی پورٹ وال", "multiport valve", "multiport sand valve",
    "گیٹ وال", "gate valve", "سولونائڈ وال", "solenoid valve",
    "گیج", "پریشر گیج", "pressure gauge", "فلو میٹر", "flow meter",
    "ٹینک", "tank", "نپل", "بیرل نپل", "barrel nipple", "فلینج", "flange", "پمپ", "pump",
    "پٹرول", "پٹرول پمپ",
})

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS parties (
    code TEXT PRIMARY KEY,
    atype TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL,
    clean_name TEXT NOT NULL DEFAULT '',
    cperson TEXT NOT NULL DEFAULT '',
    phone_digits TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    tx_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS products (
    code TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    clean_name TEXT NOT NULL DEFAULT '',
    unit TEXT NOT NULL DEFAULT '',
    prate REAL NOT NULL DEFAULT 0,
    srate REAL NOT NULL DEFAULT 0,
    hist_median_rate REAL NOT NULL DEFAULT 0,
    sold_count INTEGER NOT NULL DEFAULT 0,
    size_sig TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS party_item_stats (
    vr_type TEXT NOT NULL,
    party_code TEXT NOT NULL,
    product_code TEXT NOT NULL,
    last_rate REAL NOT NULL DEFAULT 0,
    min_rate REAL NOT NULL DEFAULT 0,
    max_rate REAL NOT NULL DEFAULT 0,
    tx_count INTEGER NOT NULL DEFAULT 0,
    last_date TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (vr_type, party_code, product_code)
);

CREATE TABLE IF NOT EXISTS aliases (
    kind TEXT NOT NULL,
    bill_type TEXT NOT NULL DEFAULT '*',
    norm_key TEXT NOT NULL,
    size_sig TEXT NOT NULL DEFAULT '',
    target_code TEXT NOT NULL,
    hit_count INTEGER NOT NULL DEFAULT 1,
    min_rate_seen REAL NOT NULL DEFAULT 0,
    max_rate_seen REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (kind, bill_type, norm_key, size_sig)
);

CREATE TABLE IF NOT EXISTS scanned_bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sha256 TEXT NOT NULL DEFAULT '',
    bill_type TEXT NOT NULL DEFAULT 'sales',
    serial_no TEXT NOT NULL DEFAULT '',
    bill_date TEXT NOT NULL DEFAULT '',
    party_code TEXT NOT NULL DEFAULT '',
    raw_party TEXT NOT NULL DEFAULT '',
    items_subtotal REAL,
    freight REAL,
    discount REAL,
    bill_total REAL,
    status TEXT NOT NULL DEFAULT 'scanned',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scanned_sha ON scanned_bills(sha256);
CREATE INDEX IF NOT EXISTS idx_scanned_serial ON scanned_bills(bill_type, serial_no);
CREATE INDEX IF NOT EXISTS idx_party_phone ON parties(phone_digits);
"""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def normalize_alias_key(text: str) -> str:
    return " ".join(str(text or "").replace("\xa0", " ").lower().split())


def extract_phone_digits(text: str) -> str:
    digits = re.sub(r"\D+", "", str(text or ""))
    if digits.startswith("0092") and len(digits) > 10:
        digits = digits[4:]
    elif digits.startswith("92") and len(digits) > 10:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) >= 10:
        digits = digits[1:]
    return digits[-10:] if len(digits) >= 10 else digits


def _normalize_size_text(text: str) -> str:
    s = " " + str(text or "").replace("\xa0", " ").lower() + " "
    for sym, rep in (
        ("1¼", " 1.1/4 "), ("1½", " 1.1/2 "), ("1¾", " 1.3/4 "),
        ("¼", " 1/4 "), ("½", " 1/2 "), ("¾", " 3/4 "),
    ):
        s = s.replace(sym, rep)
    s = re.sub(r"\b1\.25\b", "1.1/4", s)
    s = re.sub(r"\b1\.5\b", "1.1/2", s)
    s = re.sub(r"(\d(?:\.\d+/\d+|/\d+)?)\s*[x×]\s*(\d(?:\.\d+/\d+|/\d+)?)", r"\1*\2", s)
    s = re.sub(r'(\d(?:\.\d+/\d+|/\d+)?)\s*"', r"\1 inch ", s)
    s = re.sub(r"\b(6|8|10|12|16|20|32)\s*m\b", r"\1mm", s)
    return re.sub(r"\bsch[- ]*80\b", " ", s)


def extract_size_sig(text: str) -> str:
    """Return canonical sorted size signature string ('' if no size tokens found)."""
    norm = _normalize_size_text(text)
    tokens: list[str] = []
    seen: set[str] = set()
    for match in SIZE_PATTERN.finditer(norm):
        tok = " ".join(match.group(0).strip().split()).lower()
        if tok == "80" and "sch" in str(text or "").lower():
            continue
        tok = re.sub(r"\b(\d+)\s*gram\b", r"\1g", tok)
        tok = re.sub(r"^(\d+)\s+(mm|ml|g|gpm|gpd)$", r"\1\2", tok)
        tok = re.sub(r"\s*inch\b", " inch", tok).strip()
        if tok and tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    tokens.sort()
    return "|".join(tokens)


def canonicalize_size_sig(kind: str, size_sig: str, raw_text: str = "") -> str:
    """Canonicalize explicit or inferred size_sig cleanly so '1\"' and '1 inch' match."""
    if kind != "product":
        return ""
    raw_sig = str(size_sig or "").strip()
    if raw_sig:
        return extract_size_sig(raw_sig) or normalize_alias_key(raw_sig)
    return extract_size_sig(raw_text)


def is_family_stem(raw_or_norm: str) -> bool:
    """Return True when phrase is a multi-size family stem without an explicit size spec."""
    if extract_size_sig(raw_or_norm):
        return False
    norm = normalize_alias_key(raw_or_norm)
    plain = re.sub(r"[-_()]+", " ", norm).strip()
    plain_nosp = " ".join(plain.split())
    return norm in GENERIC_FAMILY_STEMS or plain_nosp in GENERIC_FAMILY_STEMS


def _strip_code(label: str, code: str) -> str:
    suffix = f"- {code}".lower()
    if label.lower().endswith(suffix):
        return label[: len(label) - len(suffix)].strip()
    return re.sub(r"\s+-\s+[a-z0-9.*\/]+$", "", label, flags=re.IGNORECASE).strip()


class ScannerStore:
    """Persistent WAL SQLite store for catalog, stats, safe aliases, and scanned bill ledger."""

    def __init__(self, storage_dir: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._dir = storage_dir
        db_target = str(storage_dir / "axtron.db") if storage_dir is not None else ":memory:"
        if storage_dir is not None:
            storage_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA_SQL)
        if storage_dir is not None:
            self._migrate_legacy_json(storage_dir)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate_legacy_json(self, storage_dir: Path) -> None:
        cat_count = self._conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
        cat_path = storage_dir / "catalog.json"
        if cat_count == 0 and cat_path.exists():
            try:
                data = json.loads(cat_path.read_text(encoding="utf-8"))
                self.upsert_catalog(data.get("parties") or [], data.get("products") or [])
            except (ValueError, OSError):
                pass
        meta_path = storage_dir / "product_meta.json"
        meta_count = self._conn.execute(
            "SELECT COUNT(*) FROM products WHERE prate > 0 OR srate > 0"
        ).fetchone()[0]
        if meta_count == 0 and meta_path.exists():
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                self.upsert_product_meta(
                    dict(data.get("product_meta") or {}),
                    dict(data.get("history_stats") or {}),
                )
            except (ValueError, OSError):
                pass
        alias_count = self._conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
        alias_path = storage_dir / "aliases.json"
        if alias_count == 0 and alias_path.exists():
            try:
                data = json.loads(alias_path.read_text(encoding="utf-8"))
                for kind in ("party", "product"):
                    for k, code in (data.get(kind) or {}).items():
                        self.save_alias(kind, str(k), str(code))
            except (ValueError, OSError):
                pass

    def counts(self) -> dict[str, int]:
        """Return catalog party/product/alias counts."""
        with self._lock:
            parties = self._conn.execute("SELECT COUNT(*) FROM parties").fetchone()[0]
            products = self._conn.execute("SELECT COUNT(*) FROM products").fetchone()[0]
            aliases = self._conn.execute("SELECT COUNT(*) FROM aliases").fetchone()[0]
            return {"parties": parties, "products": products, "aliases": aliases}

    def bill_count(self) -> int:
        """Return total recorded scanned bills in SQLite."""
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM scanned_bills").fetchone()[0])

    def upsert_catalog(
        self, parties: list[dict[str, str]], products: list[dict[str, str]]
    ) -> dict[str, int]:
        clean_parties = [
            (
                str(p["code"]).strip(),
                str(p.get("atype") or "").strip(),
                str(p["label"]).strip(),
                _strip_code(str(p["label"]).strip(), str(p["code"]).strip()),
            )
            for p in parties if p.get("code") and p.get("label")
        ]
        clean_products = [
            (
                str(p["code"]).strip(),
                str(p["label"]).strip(),
                _strip_code(str(p["label"]).strip(), str(p["code"]).strip()),
                extract_size_sig(str(p["label"]).strip()),
            )
            for p in products if p.get("code") and p.get("label")
        ]
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO parties(code, atype, label, clean_name)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    label = excluded.label,
                    clean_name = excluded.clean_name,
                    atype = CASE
                        WHEN excluded.atype != '' THEN excluded.atype ELSE parties.atype
                    END
                """,
                clean_parties,
            )
            self._conn.executemany(
                """
                INSERT INTO products(code, label, clean_name, size_sig)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    label = excluded.label,
                    clean_name = excluded.clean_name,
                    size_sig = CASE
                        WHEN excluded.size_sig != '' THEN excluded.size_sig ELSE products.size_sig
                    END
                """,
                clean_products,
            )
            self._conn.commit()
            return {"parties": len(clean_parties), "products": len(clean_products)}

    def upsert_party_details(self, rows: list[dict[str, Any]]) -> int:
        updates = []
        for row in rows:
            code = str(row.get("code") or "").strip()
            if not code:
                continue
            name = str(row.get("name") or "").strip()
            label = str(row.get("label") or (f"{name} - {code}" if name else code)).strip()
            cperson = str(row.get("cperson") or "").strip()
            phone_digits = extract_phone_digits(cperson or str(row.get("mobile") or ""))
            updates.append((
                code,
                str(row.get("atype") or "").strip(),
                label,
                name or _strip_code(label, code),
                cperson,
                phone_digits,
                str(row.get("city") or "").strip(),
                str(row.get("address") or "").strip(),
            ))
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO parties(
                    code, atype, label, clean_name, cperson, phone_digits, city, address
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    atype = CASE
                        WHEN excluded.atype != '' THEN excluded.atype ELSE parties.atype
                    END,
                    cperson = excluded.cperson,
                    phone_digits = CASE
                        WHEN excluded.phone_digits != ''
                        THEN excluded.phone_digits ELSE parties.phone_digits
                    END,
                    city = CASE
                        WHEN excluded.city != '' THEN excluded.city ELSE parties.city
                    END,
                    address = CASE
                        WHEN excluded.address != '' THEN excluded.address ELSE parties.address
                    END,
                    clean_name = CASE
                        WHEN excluded.clean_name != ''
                        THEN excluded.clean_name ELSE parties.clean_name
                    END
                """,
                updates,
            )
            self._conn.commit()
        return len(updates)

    def upsert_product_meta(
        self,
        product_meta: dict[str, dict[str, Any]],
        history_stats: dict[str, Any] | None = None,
    ) -> None:
        stats = history_stats or {}
        sold_counts: dict[str, int] = stats.get("sold_counts") or {}
        party_counts: dict[str, int] = stats.get("party_counts") or {}
        hist_rates: dict[str, float] = stats.get("hist_rates") or {}
        prod_rows = []
        for code, m in product_meta.items():
            c = str(code).strip()
            name = str(m.get("name") or "").strip()
            label = f"{name} - {c}" if name else c
            prod_rows.append((
                c,
                label,
                name or c,
                str(m.get("unit") or "").strip(),
                float(m.get("prate") or 0.0),
                float(m.get("srate") or 0.0),
                float(hist_rates.get(c) or 0.0),
                int(sold_counts.get(c) or 0),
                extract_size_sig(name),
            ))
        with self._lock:
            if prod_rows:
                self._conn.executemany(
                    """
                    INSERT INTO products(
                        code, label, clean_name, unit, prate, srate,
                        hist_median_rate, sold_count, size_sig
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(code) DO UPDATE SET
                        unit = excluded.unit,
                        prate = excluded.prate,
                        srate = excluded.srate,
                        hist_median_rate = CASE
                            WHEN excluded.hist_median_rate > 0 THEN excluded.hist_median_rate
                            ELSE products.hist_median_rate
                        END,
                        sold_count = MAX(products.sold_count, excluded.sold_count),
                        clean_name = CASE
                            WHEN products.clean_name = '' THEN excluded.clean_name
                            ELSE products.clean_name
                        END
                    """,
                    prod_rows,
                )
            for code, cnt in sold_counts.items():
                self._conn.execute(
                    """
                    UPDATE products SET sold_count = ?,
                        hist_median_rate = COALESCE(?, hist_median_rate)
                    WHERE code = ?
                    """,
                    (int(cnt), hist_rates.get(code), code),
                )
            for pcode, cnt in party_counts.items():
                self._conn.execute(
                    "UPDATE parties SET tx_count = ? WHERE code = ?",
                    (int(cnt), pcode),
                )
            self._conn.commit()

    def upsert_party_item_stats(self, rows: list[dict[str, Any]]) -> None:
        entries = [
            (
                str(r.get("vr_type") or "SL"),
                str(r.get("party_code") or "").strip(),
                str(r.get("product_code") or "").strip(),
                float(r.get("last_rate") or 0.0),
                float(r.get("min_rate") or 0.0),
                float(r.get("max_rate") or 0.0),
                int(r.get("tx_count") or 1),
                str(r.get("last_date") or ""),
            )
            for r in rows if r.get("party_code") and r.get("product_code")
        ]
        if not entries:
            return
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO party_item_stats(
                    vr_type, party_code, product_code, last_rate,
                    min_rate, max_rate, tx_count, last_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(vr_type, party_code, product_code) DO UPDATE SET
                    last_rate = excluded.last_rate,
                    min_rate = MIN(party_item_stats.min_rate, excluded.min_rate),
                    max_rate = MAX(party_item_stats.max_rate, excluded.max_rate),
                    tx_count = excluded.tx_count,
                    last_date = excluded.last_date
                """,
                entries,
            )
            self._conn.commit()

    def load_parties(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT code, atype, label, clean_name, cperson,
                       phone_digits, city, address, tx_count
                FROM parties ORDER BY label
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def find_party_by_phone(self, phone: str) -> dict[str, Any] | None:
        digits = extract_phone_digits(phone)
        if len(digits) < 9:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT code, label FROM parties WHERE phone_digits LIKE ? LIMIT 1",
                (f"%{digits[-9:]}",),
            ).fetchone()
            return dict(row) if row else None

    def load_products(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT code, label, clean_name, unit, prate, srate,
                       hist_median_rate, sold_count, size_sig
                FROM products ORDER BY label
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def load_product_meta(self) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
        with self._lock:
            prods = self._conn.execute(
                """
                SELECT code, clean_name, unit, prate, srate, hist_median_rate, sold_count
                FROM products
                """
            ).fetchall()
            parties = self._conn.execute(
                "SELECT code, tx_count FROM parties WHERE tx_count > 0"
            ).fetchall()
        meta: dict[str, dict[str, Any]] = {}
        sold_counts: dict[str, int] = {}
        hist_rates: dict[str, float] = {}
        for r in prods:
            meta[r["code"]] = {
                "name": r["clean_name"],
                "unit": r["unit"],
                "prate": r["prate"],
                "srate": r["srate"],
            }
            if r["sold_count"] > 0:
                sold_counts[r["code"]] = r["sold_count"]
            if r["hist_median_rate"] > 0:
                hist_rates[r["code"]] = r["hist_median_rate"]
        party_counts = {r["code"]: r["tx_count"] for r in parties}
        return meta, {
            "sold_counts": sold_counts,
            "party_counts": party_counts,
            "hist_rates": hist_rates,
        }

    def get_party_item_stats_map(
        self, party_code: str, vr_type: str = "SL"
    ) -> dict[str, dict[str, Any]]:
        if not party_code:
            return {}
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT product_code, last_rate, min_rate, max_rate, tx_count
                FROM party_item_stats WHERE vr_type = ? AND party_code = ?
                """,
                (vr_type, party_code),
            ).fetchall()
        return {r["product_code"]: dict(r) for r in rows}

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
        if kind not in ("party", "product"):
            raise ValueError(f"Unsupported alias kind: {kind}")
        key = normalize_alias_key(raw_text)
        target = code.strip()
        if not key or not target:
            return False, "empty key or code"
        effective_size = canonicalize_size_sig(kind, size_sig, raw_text)
        if kind == "product" and not effective_size and is_family_stem(key):
            return False, "Generic family name requires size spec — not saved as global alias"
        rval = float(rate) if rate and rate > 0 else 0.0
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO aliases(
                    kind, bill_type, norm_key, size_sig, target_code,
                    hit_count, min_rate_seen, max_rate_seen, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                ON CONFLICT(kind, bill_type, norm_key, size_sig) DO UPDATE SET
                    target_code = excluded.target_code,
                    hit_count = aliases.hit_count + 1,
                    min_rate_seen = CASE
                        WHEN excluded.min_rate_seen > 0
                             AND (aliases.min_rate_seen = 0
                                  OR excluded.min_rate_seen < aliases.min_rate_seen)
                        THEN excluded.min_rate_seen ELSE aliases.min_rate_seen
                    END,
                    max_rate_seen = MAX(aliases.max_rate_seen, excluded.max_rate_seen),
                    updated_at = excluded.updated_at
                """,
                (kind, bill_type or "*", key, effective_size, target, rval, rval, _now_iso()),
            )
            self._conn.commit()
        return True, "saved"

    def lookup_alias(
        self, kind: str, texts: list[str], *, size_sig: str = "", bill_type: str = "sales"
    ) -> str | None:
        eff_size = canonicalize_size_sig(kind, size_sig)
        keys = [normalize_alias_key(t) for t in texts if t and normalize_alias_key(t)]
        if not keys:
            return None
        btypes = (bill_type, "*") if bill_type != "*" else ("*",)
        with self._lock:
            for key in keys:
                key_size = eff_size or (extract_size_sig(key) if kind == "product" else "")
                if kind == "product" and not key_size and is_family_stem(key):
                    continue
                for bt in btypes:
                    if key_size:
                        row = self._conn.execute(
                            """
                            SELECT target_code FROM aliases
                            WHERE kind = ? AND bill_type = ? AND norm_key = ? AND size_sig = ?
                            """,
                            (kind, bt, key, key_size),
                        ).fetchone()
                        if row:
                            return str(row["target_code"])
                    row = self._conn.execute(
                        """
                        SELECT target_code, size_sig FROM aliases
                        WHERE kind = ? AND bill_type = ? AND norm_key = ? AND size_sig = ''
                        """,
                        (kind, bt, key),
                    ).fetchone()
                    if row and (not key_size or kind == "party"):
                        return str(row["target_code"])
        return None

    def list_aliases(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT kind, bill_type, norm_key, size_sig, target_code, hit_count
                FROM aliases ORDER BY kind, norm_key, size_sig
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def aliases_copy(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {"party": {}, "product": {}}
        for row in self.list_aliases():
            sig = row["size_sig"]
            key = f"{row['norm_key']} [{sig}]" if sig else row["norm_key"]
            out[row["kind"]][key] = row["target_code"]
        return out

    def delete_alias(
        self, kind: str, norm_key: str, size_sig: str = "", bill_type: str = "*"
    ) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                DELETE FROM aliases
                WHERE kind = ? AND bill_type = ? AND norm_key = ? AND size_sig = ?
                """,
                (
                    kind,
                    bill_type,
                    normalize_alias_key(norm_key),
                    canonicalize_size_sig(kind, size_sig),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def find_duplicate_bill(
        self, sha256: str, bill_type: str, serial_no: str
    ) -> dict[str, Any] | None:
        with self._lock:
            if sha256:
                row = self._conn.execute(
                    """
                    SELECT serial_no, party_code, created_at, status FROM scanned_bills
                    WHERE sha256 = ? ORDER BY id DESC LIMIT 1
                    """,
                    (sha256,),
                ).fetchone()
                if row:
                    return {"reason": "same_photo", **dict(row)}
            clean_serial = str(serial_no or "").strip()
            if clean_serial:
                row = self._conn.execute(
                    """
                    SELECT serial_no, party_code, created_at, status FROM scanned_bills
                    WHERE bill_type = ? AND serial_no = ? ORDER BY id DESC LIMIT 1
                    """,
                    (bill_type, clean_serial),
                ).fetchone()
                if row:
                    return {"reason": "same_serial", **dict(row)}
        return None

    def record_bill(
        self,
        *,
        sha256: str,
        bill_type: str,
        serial_no: str | None,
        bill_date: str | None,
        party_code: str | None,
        raw_party: str | None,
        items_subtotal: float | None,
        freight: float | None,
        discount: float | None,
        bill_total: float | None,
        status: str,
        payload: dict[str, Any],
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO scanned_bills(
                    sha256, bill_type, serial_no, bill_date, party_code, raw_party,
                    items_subtotal, freight, discount, bill_total, status, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sha256 or "",
                    bill_type or "sales",
                    str(serial_no or "").strip(),
                    str(bill_date or "").strip(),
                    str(party_code or "").strip(),
                    str(raw_party or "").strip(),
                    items_subtotal,
                    freight,
                    discount,
                    bill_total,
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    _now_iso(),
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)
