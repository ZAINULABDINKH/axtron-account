from axtron_scanner.glossary import (
    MAX_GLOSSARY_CHARS,
    URDU_DOMAIN_GLOSSARY,
    build_glossary_text,
    parse_party_list_html,
    parse_product_list_html,
    parse_voucher_detail_html,
)

PRODUCT_LIST_HTML = """
<table>
  <tr>
    <th>Sr.No</th><th>Code</th><th>Product Name</th><th>Unit</th>
    <th>Purchase Rate</th><th>Sale Rate</th><th>Inventory Level</th>
    <th>Product Group</th><th>Product Type</th><th>Actions</th>
  </tr>
  <tr>
    <td>1</td><td>T-Tape</td><td>Teflon Tape</td><td>Piece</td>
    <td>18</td><td>0</td><td>0</td><td>Commercial Items33</td>
    <td>Imported</td><td>Action</td>
  </tr>
  <tr>
    <td>2</td><td>U1c</td><td>Union 1 Inch Sch-80 China</td><td>Piece</td>
    <td>192.4</td><td>227</td><td>0</td><td>UPVC Fitting34</td>
    <td>Imported</td><td>Action</td>
  </tr>
</table>
"""

VOUCHER_DETAIL_HTML = """
<table>
  <tr><td colspan="6"><h2>SALE VOUCHER</h2></td></tr>
  <tr><td>Voucher Date</td><td>05/12/2026</td><td>Party Code</td><td>10451</td></tr>
  <tr><td>Code</td><td>Name</td><td>Unit</td><td>Qty</td><td>Rate</td><td>Amount</td></tr>
  <tr><td>U1c</td><td>Union 1 Inch</td><td>Piece</td><td>4</td><td>222</td><td>888</td></tr>
  <tr><td>E1c</td><td>Elbow 1 Inch</td><td>Piece</td><td>2</td><td>99</td><td>198</td></tr>
</table>
"""


def test_parse_product_list_html_extracts_rates_and_units():
    meta = parse_product_list_html(PRODUCT_LIST_HTML)
    assert meta["T-Tape"] == {
        "name": "Teflon Tape",
        "unit": "Piece",
        "prate": 18.0,
        "srate": 0.0,
    }
    assert meta["U1c"] == {
        "name": "Union 1 Inch Sch-80 China",
        "unit": "Piece",
        "prate": 192.4,
        "srate": 227.0,
    }


def test_parse_voucher_detail_html_extracts_party_and_item_rates():
    parsed = parse_voucher_detail_html(VOUCHER_DETAIL_HTML)
    assert parsed["party_code"] == "10451"
    assert parsed["items"] == [
        {"code": "U1c", "qty": 4.0, "rate": 222.0},
        {"code": "E1c", "qty": 2.0, "rate": 99.0},
    ]


def test_build_glossary_text_is_byte_deterministic_and_bounded():
    parties_a = [
        {"code": "10451", "label": "Heera Bhai - 10451"},
        {"code": "10338", "label": "Sharjeel HYD - 10338"},
    ]
    parties_b = list(reversed(parties_a))
    products_a = [
        {"code": "T-Tape", "label": "Teflon Tape - T-Tape"},
        {"code": "U1c", "label": "Union 1 Inch Sch-80 China - U1c"},
        {"code": "Amc", "label": "Arsenic Media Canada - Amc"},
    ]
    products_b = list(reversed(products_a))
    meta = {
        "U1c": {"unit": "Piece", "prate": 192.4, "srate": 227.0},
        "Amc": {"unit": "KG", "prate": 1800.0, "srate": 0.0},
    }
    stats = {"sold_counts": {"U1c": 5}, "party_counts": {"10451": 3}, "hist_rates": {"U1c": 222.0}}

    text_a = build_glossary_text(parties_a, products_a, meta, stats)
    text_b = build_glossary_text(parties_b, products_b, meta, stats)
    assert text_a == text_b
    assert len(text_a) <= MAX_GLOSSARY_CHARS
    assert "Heera Bhai" in text_a
    assert "Arsenic Media Canada" in text_a


def test_urdu_glossary_contains_no_parenthetical_size_slash_lists():
    import re

    bad_pattern = re.compile(r"\([^)]*\*[^)]*/[^)]*\)")
    for line in URDU_DOMAIN_GLOSSARY:
        rhs = line.split("=", 1)[1] if "=" in line else line
        assert not bad_pattern.search(rhs), f"Avoid size slash-list in RHS: {line}"


def test_build_glossary_prioritizes_top_sold_items_across_alphabet():
    parties = [{"code": str(i), "label": f"Party {i:03d} - {i}"} for i in range(180)]
    filler = [
        {"code": f"A{i:03d}", "label": f"AAA Slow Item {i:03d} - A{i:03d}"}
        for i in range(250)
    ]
    top_sellers = [
        {"code": "T1c", "label": "Tee 1 Inch Sch-80 China - T1c"},
        {"code": "U1c", "label": "Union 1 Inch Sch-80 China - U1c"},
        {"code": "Polo250g", "label": "Polo PVC Solvent 250 Gram - Polo250g"},
    ]
    stats = {
        "sold_counts": {"T1c": 25, "U1c": 20, "Polo250g": 15},
        "party_counts": {"1": 5},
        "hist_rates": {"T1c": 183.0},
    }
    text = build_glossary_text(parties, filler + top_sellers, {}, stats)
    assert len(text) <= MAX_GLOSSARY_CHARS
    assert "Tee 1 Inch" in text
    assert "Union 1 Inch" in text
    assert "Polo PVC Solvent 250 Gram" in text


def test_parse_party_list_html_extracts_phone_city_and_type():
    html = """
    <table>
      <tr><th>Sr.No</th><th>Type</th><th>Code</th><th>Name</th>
          <th>Contact Person</th><th>Address</th><th>City</th><th>Group Name</th></tr>
      <tr><td>1</td><td>Customer</td><td>10451</td><td>Heera Bhai</td>
          <td>03008306262</td><td>Multan</td><td>Multan</td><td>LOCAL</td></tr>
    </table>
    """
    rows = parse_party_list_html(html)
    assert rows == [{
        "code": "10451",
        "atype": "Customer",
        "name": "Heera Bhai",
        "cperson": "03008306262",
        "address": "Multan",
        "city": "Multan",
        "group": "LOCAL",
    }]
