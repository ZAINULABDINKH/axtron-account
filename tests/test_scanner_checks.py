from axtron_scanner.checks import check_bill


def test_clean_bill_has_no_warnings():
    bill = {
        "date": "01/01/2026",
        "party": "x",
        "items": [
            {"name": "a", "qty": 2, "rate": 200, "amount": 400},
            {"name": "b", "qty": 1, "rate": 100, "amount": 100},
        ],
        "total": 500,
    }
    assert check_bill(bill) == []


def test_line_mismatch_is_flagged():
    bill = {"items": [{"name": "a", "qty": 2, "rate": 200, "amount": 300}], "total": 300}
    warnings = check_bill(bill)
    assert any("line 1" in w for w in warnings)


def test_total_mismatch_is_flagged():
    bill = {"items": [{"name": "a", "qty": 1, "rate": 100, "amount": 100}], "total": 999}
    assert any("total" in w for w in check_bill(bill))


def test_missing_rate_is_flagged_but_not_computed():
    bill = {"items": [{"name": "a", "qty": 1, "rate": None, "amount": 100}], "total": 100}
    assert any("rate" in w for w in check_bill(bill))


def test_empty_date_and_party_flagged():
    bill = {"items": [], "total": None, "date": "", "party": ""}
    warnings = check_bill(bill)
    assert any("date" in w for w in warnings)
    assert any("party" in w for w in warnings)


def test_freight_charges_reconcile_bill_1853_total():
    bill = {
        "date": "09/12/2026",
        "party": "Afghani",
        "items": [
            {"name": "M/S 1\"", "qty": 30, "rate": 98, "amount": 2940},
            {"name": "Housing", "qty": 15, "rate": 4068, "amount": 61020},
        ],
        "freight_charges": [{"label": "لیبر + پیٹرول Exp", "amount": 9000}],
        "total": 72960,
    }
    warnings = check_bill(bill)
    assert not any("total" in w for w in warnings)


def test_ledger_balance_checks_prev_minus_cash():
    bill = {
        "date": "05/09/2026",
        "party": "Hamza HYD",
        "items": [{"name": "UF III", "qty": 5, "rate": 8300, "amount": 41500}],
        "total": 41500,
        "previous_balance": 285585,
        "cash_received": 52000,
        "closing_balance": 275085,
    }
    assert check_bill(bill) == []

    bad = {**bill, "closing_balance": 999999}
    assert any("ledger" in w for w in check_bill(bad))


def test_missing_qty_with_rate_and_amount_produces_warning():
    bill = {
        "date": "09/12/2026",
        "party": "Heera Bhai",
        "items": [{"name": "Pipe", "qty": None, "rate": 85, "amount": 595}],
        "total": 595,
    }
    warnings = check_bill(bill)
    assert any("line 1: qty missing" in w for w in warnings)
