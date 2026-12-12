"""Pure 3-level arithmetic & ledger validation for an extracted bill (no I/O)."""
from __future__ import annotations

from typing import Any

TOLERANCE = 1.0
FREIGHT_KEYWORDS = (
    "پیٹرول", "پرزل", "لیبر", "کرایہ", "بلٹی", "مزدوری",
    "freight", "petrol", "labour", "labor", "exp", "delivery", "cartage",
)


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def extract_freight_total(bill: dict[str, Any]) -> float:
    """Return total freight/expense charges from typed freight_charges or legacy footer_lines."""
    typed = bill.get("freight_charges") or []
    total = 0.0
    if typed:
        for entry in typed:
            amt = _num((entry or {}).get("amount"))
            if amt is not None and amt > 0:
                total += amt
        return round(total, 2)
    for entry in bill.get("footer_lines") or []:
        label = str((entry or {}).get("label") or "").lower()
        amt = _num((entry or {}).get("amount"))
        if amt is not None and amt > 0 and any(kw in label for kw in FREIGHT_KEYWORDS):
            total += amt
    return round(total, 2)


def analyze_bill(
    bill: dict[str, Any], duplicate_info: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Return immutable validation summary with warnings, subtotal, freight, and ledger math."""
    warnings: list[str] = []
    if not bill.get("date"):
        warnings.append("date missing - enter manually or click Today")
    if not bill.get("party"):
        warnings.append("party (M/S) missing - choose party before saving")

    if duplicate_info:
        reason = duplicate_info.get("reason")
        if reason == "same_photo":
            warnings.append(
                f"duplicate photo: already scanned (S.No {duplicate_info.get('serial_no') or '-'})"
            )
        else:
            warnings.append(
                f"duplicate Bill #{duplicate_info.get('serial_no')}: already scanned in DB"
            )

    amounts: list[float] = []
    for idx, item in enumerate(bill.get("items") or [], start=1):
        qty, rate, amount = _num(item.get("qty")), _num(item.get("rate")), _num(item.get("amount"))
        if amount is not None:
            amounts.append(amount)
        if qty is None and amount and amount > 0:
            if rate and rate > 0:
                est_q = round(amount / rate, 2)
                warnings.append(f"line {idx}: qty missing on paper (est {est_q:g})")
            else:
                warnings.append(f"line {idx}: qty & rate missing (amount-only {amount:g})")
        elif rate is None:
            if qty and qty > 0 and amount and amount > 0:
                derived = round(amount / qty, 2)
                warnings.append(f"line {idx}: rate missing on paper (derived ~{derived:g})")
            else:
                warnings.append(f"line {idx}: rate missing")
        if None not in (qty, rate, amount) and abs(qty * rate - amount) > TOLERANCE:
            warnings.append(f"line {idx}: qty x rate = {qty * rate:g} but amount = {amount:g}")

    items_subtotal = round(sum(amounts), 2)
    freight_total = extract_freight_total(bill)
    discount_amount = _num(bill.get("discount_amount")) or 0.0
    expected_total = round(items_subtotal + freight_total - discount_amount, 2)

    raw_total = _num(bill.get("total"))
    if raw_total is not None and amounts and abs(expected_total - raw_total) > TOLERANCE:
        if freight_total > 0 or discount_amount > 0:
            warnings.append(
                f"total: lines ({items_subtotal:g}) + freight ({freight_total:g})"
                f" - disc ({discount_amount:g}) = {expected_total:g} vs bill {raw_total:g}"
            )
        else:
            warnings.append(
                f"total: lines add up to {items_subtotal:g} but bill total = {raw_total:g}"
            )

    prev = _num(bill.get("previous_balance"))
    cash = _num(bill.get("cash_received")) or 0.0
    closing = _num(bill.get("closing_balance"))
    base_total = raw_total if raw_total is not None else expected_total
    if closing is not None and prev is not None:
        ledger_expected = round(base_total + prev - cash, 2)
        if abs(ledger_expected - closing) > TOLERANCE:
            warnings.append(
                f"ledger: bill {base_total:g} + prev {prev:g} - cash {cash:g}"
                f" = {ledger_expected:g} vs closing {closing:g}"
            )

    return {
        "warnings": warnings,
        "items_subtotal": items_subtotal,
        "freight_total": freight_total,
        "discount_amount": discount_amount,
        "expected_total": expected_total,
    }


def check_bill(
    bill: dict[str, Any], duplicate_info: dict[str, Any] | None = None
) -> list[str]:
    """Return human-readable warnings; empty list means arithmetic and header are consistent."""
    return analyze_bill(bill, duplicate_info=duplicate_info)["warnings"]
