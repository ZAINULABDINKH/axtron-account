from axtron_scanner.matcher import CatalogMatcher, parse_catalog_html

SAMPLE_HTML = """
<select id="acname">
  <option value="">Select Party Name</option>
  <option value="10451">Heera Bhai \xa0-\xa0 10451</option>
  <option value="10338">Sharjeel HYD \xa0-\xa0 10338</option>
</select>
<select id="pname_s">
  <option value="">Select Product Name</option>
  <option value="10*54">Vessel FRP 10*54 Blue - 10*54</option>
  <option value="V13*54BC">Vessel FRP 13*54 Blue Canature - V13*54BC</option>
  <option value="Ms1c">Male Socket 1 Inch Sch-80 China - Ms1c</option>
  <option value="Ms1.1/2">Male Socket 1.1/2 Sch-80 China - Ms1.1/2</option>
  <option value="Fs1.1/4">Female Socket 1.1/4 Sch-80 China - Fs1.1/4</option>
  <option value="32mm">Pipe 32mm Green - 32mm</option>
  <option value="P1c">Pipe 1 Inch Sch-80 - P1c</option>
  <option value="Bv1c">Ball Valve 1 Inch Sch-80 China - Bv1c</option>
  <option value="Bv1/2c">Ball Valve 1/2 Sch-80 China - Bv1/2c</option>
  <option value="E1c">Elbow 1 Inch Sch-80 China - E1c</option>
  <option value="Fme1c">Female Elbow 1 Inch Sch-80 China - Fme1c</option>
  <option value="T1c">Tee 1 Inch Sch-80 China - T1c</option>
</select>
"""


def test_parse_catalog_html_extracts_non_empty_parties_and_products():
    parsed = parse_catalog_html(SAMPLE_HTML)
    assert parsed["parties"] == [
        {"code": "10451", "label": "Heera Bhai - 10451"},
        {"code": "10338", "label": "Sharjeel HYD - 10338"},
    ]
    assert len(parsed["products"]) == 12
    assert all(p["code"] for p in parsed["products"])
    assert parsed["products"][0] == {"code": "10*54", "label": "Vessel FRP 10*54 Blue - 10*54"}


def test_matcher_resolves_axtron_shorthand_and_sizes(tmp_path):
    parsed = parse_catalog_html(SAMPLE_HTML)
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(parsed["parties"], parsed["products"])

    bill = {
        "party": "HYD شرجیل",
        "party_en": "Sharjeel HYD",
        "items": [
            {"name": 'M/S 1"', "english_name": "Male Socket 1 Inch Sch-80", "qty": 7, "rate": 78},
            {"name": "1¼ F/S", "english_name": "Female Socket 1.1/4 Sch-80", "qty": 2, "rate": 192},
            {"name": '1" B/V', "english_name": "Ball Valve 1 Inch Sch-80", "qty": 1, "rate": 396},
            {"name": '1" ایلبو', "english_name": "Elbow 1 Inch Sch-80", "qty": 2, "rate": 99},
            {"name": "10x54 ویسل", "english_name": "Vessel FRP 10*54", "qty": 1, "amount": 11000},
            {"name": "32m پائپ", "english_name": "Pipe 32mm", "qty": 2, "amount": 400},
        ],
    }

    enriched = matcher.enrich_bill(bill)
    assert enriched["party_match"]["code"] == "10338"
    codes = [item["match"]["code"] for item in enriched["items"]]
    assert codes == ["Ms1c", "Fs1.1/4", "Bv1c", "E1c", "10*54", "32mm"]
    assert enriched["items"][4]["effective_rate"] == 11000.0
    assert enriched["items"][5]["effective_rate"] == 200.0


def test_alias_learning_overrides_and_persists(tmp_path):
    parsed = parse_catalog_html(SAMPLE_HTML)
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(parsed["parties"], parsed["products"])

    matcher.save_alias("party", "بہرا بھائی (فیکٹری)", "10451")
    matcher.save_alias("product", "میکرو پیپ", "P1c")

    reloaded = CatalogMatcher(tmp_path)
    enriched = reloaded.enrich_bill(
        {
            "party": "بہرا بھائی (فیکٹری)",
            "party_en": "Behra Bhai Factory",
            "items": [{"name": "میکرو پیپ", "english_name": "Micro Pipe", "qty": 3, "rate": 85}],
        }
    )
    assert enriched["party_match"]["code"] == "10451"
    assert enriched["party_match"]["score"] == 1.0
    assert enriched["items"][0]["match"]["code"] == "P1c"
    assert enriched["items"][0]["match"]["score"] == 1.0


def test_price_guard_rejects_100x_rate_mismatch(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [],
        [
            {"code": "T-Tape", "label": "Teflon Tape - T-Tape"},
            {"code": "Amc", "label": "Arsenic Media Canada - Amc"},
        ],
    )
    matcher.set_product_meta(
        {
            "T-Tape": {"unit": "Piece", "prate": 18.0, "srate": 0.0},
            "Amc": {"unit": "KG", "prate": 1800.0, "srate": 0.0},
        }
    )

    bad = matcher.enrich_bill(
        {
            "items": [
                {
                    "name": "کلو آرسینک",
                    "english_name": "Teflon Tape",
                    "qty": 10,
                    "rate": None,
                    "amount": 21000,
                }
            ]
        }
    )
    assert bad["items"][0]["match"]["code"] is None
    assert "Blocked" in (bad["items"][0]["match"].get("price_warning") or "")

    good = matcher.enrich_bill(
        {
            "items": [
                {
                    "name": "کلو آرسینک رموول کینیڈا",
                    "english_name": "Arsenic Media Canada",
                    "qty": 10,
                    "rate": None,
                    "amount": 21000,
                }
            ]
        }
    )
    assert good["items"][0]["match"]["code"] == "Amc"


def test_rate_affinity_disambiguates_union_sizes_by_price(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [],
        [
            {"code": "U1c", "label": "Union 1 Inch Sch-80 China - U1c"},
            {"code": "u1.1/4c", "label": "Union 1.1/4 Sch-80 China - u1.1/4c"},
        ],
    )
    matcher.set_product_meta(
        {
            "U1c": {"unit": "Piece", "prate": 192.4, "srate": 227.0},
            "u1.1/4c": {"unit": "Piece", "prate": 312.7, "srate": 0.0},
        }
    )

    enriched = matcher.enrich_bill(
        {
            "items": [
                {
                    "name": "یونین",
                    "english_name": "Union Sch-80",
                    "qty": 4,
                    "rate": 222,
                    "amount": 888,
                }
            ]
        }
    )
    assert enriched["items"][0]["match"]["candidates"][0]["code"] == "U1c"


def test_missing_qty_attaches_qty_hint_from_reference_rate(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog([], [{"code": "32mm", "label": "Pipe 32mm Green - 32mm"}])
    matcher.set_product_meta(
        {"32mm": {"unit": "Feet", "prate": 37.0, "srate": 0.0}},
        {"hist_rates": {"32mm": 40.0}},
    )

    enriched = matcher.enrich_bill(
        {
            "items": [
                {
                    "name": "32m پائپ",
                    "english_name": "Pipe 32mm",
                    "qty": None,
                    "rate": None,
                    "amount": 400,
                }
            ]
        }
    )
    item = enriched["items"][0]
    assert item["qty"] is None
    assert item["qty_hint"] == {"suggested_qty": 10.0, "ref_rate": 40.0, "unit": "Feet"}


def test_matcher_handles_portal_typos_placeholders_gpm_and_gauge_counts(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [],
        [
            {"code": "Lowps", "label": "Low Pressure Switch 6mm ST031A - Lowps"},
            {"code": "HpsRo", "label": "High Presure Switch 6mm ST030A - HpsRo"},
            {"code": "Ms8*40c", "label": "Membrane Shell 8*40 China - Ms8*40c"},
            {"code": "MSULP840", "label": "Mambrane Suro ULP 8*40 - MSULP840"},
            {"code": "180g", "label": "NEW NAME - 180g"},
            {"code": "PPFL180g", "label": "PPF 0.3 180g L - PPFL180g"},
            {"code": "Fm5Gpm", "label": "Flow Meter 5 GPM - Fm5Gpm"},
            {"code": "Fm10c", "label": "Flow Meter 10 GPM China - Fm10c"},
            {"code": "150psi", "label": "Pressure Gauge 150 PSI China - 150psi"},
        ],
    )
    matcher.set_product_meta(
        {
            "Ms8*40c": {"unit": "Piece", "prate": 38000.0, "srate": 0.0},
            "180g": {"unit": "Piece", "prate": 178.0, "srate": 0.0},
            "PPFL180g": {"unit": "Piece", "prate": 144.0, "srate": 0.0},
            "Fm5Gpm": {"unit": "Piece", "prate": 1500.0, "srate": 0.0},
            "Fm10c": {"unit": "Piece", "prate": 2000.0, "srate": 0.0},
            "150psi": {"unit": "Piece", "prate": 600.0, "srate": 0.0},
        }
    )

    enriched = matcher.enrich_bill(
        {
            "items": [
                {"name": "LP", "english_name": "Low Pressure Switch", "qty": 5, "rate": 200},
                {"name": "HP", "english_name": "High Pressure Switch", "qty": 5, "rate": 200},
                {
                    "name": "08*40 شیل",
                    "english_name": "Membrane Shell 8*40",
                    "qty": 1,
                    "rate": 36000,
                },
                {"name": "Ax 180 gm", "english_name": "PPF 180g", "qty": 10, "rate": 260},
                {"name": "10G فلو میٹر", "english_name": "Flow Meter 10G", "qty": 2, "rate": 2200},
                {"name": "(2+1) گیج", "english_name": "Pressure Gauge", "qty": 3, "rate": 750},
            ]
        }
    )
    codes = [it["match"]["code"] for it in enriched["items"]]
    assert codes == ["Lowps", "HpsRo", "Ms8*40c", "PPFL180g", "Fm10c", "150psi"]


def test_matcher_fixes_bill_1803_and_1853_bugs(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [{"code": "10451", "label": "Heera Bhai - 10451"}],
        [
            {"code": "Lowps", "label": "Low Pressure Switch 6mm ST031A - Lowps"},
            {"code": "Roll6mm", "label": "Pipe Roll 6mm 330f China - 330f"},
            {"code": "PL6", "label": "Pipe Lock 6mm - PL6"},
            {"code": "Ms1c", "label": "Male Socket 1 Inch Sch-80 China - Ms1c"},
            {"code": "MS10*6", "label": "Male Socket 10*6 - MS10*6"},
            {"code": "Ms3/4", "label": "Male Socket 3/4 Sch-80 China - Ms3/4"},
            {"code": "Rb1*1/2", "label": "Rb 1*1/2 Sch-80 China - Rb1*1/2"},
            {"code": "Rb1*3/4", "label": "Rb 1*3/4 Sch-80 China - Rb1*3/4"},
            {"code": "Polo250g", "label": "Polo PVC Solvent 250 Gram - Polo250g"},
            {"code": "Houj1t", "label": "Housing Jumbo 1 Inch Taiwan - Houj1t"},
            {"code": "P1c", "label": "Pipe 1 Inch Sch-80 - P1c"},
            {"code": "Tm10*6*10", "label": "Pain Middle Tee Middle 10*6*10 ST003C - Tm10*6*10"},
        ],
    )
    matcher.set_product_meta({
        "Roll6mm": {"unit": "Feet", "prate": 5.0, "srate": 6.1},
        "PL6": {"unit": "Piece", "prate": 80.0, "srate": 100.0},
        "Ms1c": {"unit": "Piece", "prate": 61.1, "srate": 82.0},
        "MS10*6": {"unit": "Piece", "prate": 15.0, "srate": 19.5},
        "Polo250g": {"unit": "Piece", "prate": 280.0, "srate": 0.0},
    })
    matcher.store.upsert_party_details([{
        "code": "10451", "atype": "Customer", "name": "Heera Bhai",
        "cperson": "0300-8306262", "city": "Multan", "address": "Multan",
    }])

    enriched = matcher.enrich_bill({
        "party": "نامعلوم",
        "phone": "03008306262",
        "items": [
            {"name": "LP", "english_name": "LP/ایل پی سوئچ", "qty": 5, "rate": 200},
            {"name": "6m پائپ MR", "english_name": "Pipe Roll 6mm", "qty": 5, "rate": 100},
            {
                "name": '1" M/S', "size_spec": '1"', "english_name": 'Male Socket 1"',
                "qty": 30, "rate": 98,
            },
            {
                "name": "3/4 M/S", "size_spec": "3/4", "english_name": "Male Socket 3/4",
                "qty": 5, "rate": 112,
            },
            {
                "name": "1x3/4 RB", "size_spec": "1x3/4", "english_name": "Reducer Bush 1x3/4",
                "qty": 5, "rate": 63,
            },
            {
                "name": "سلوشن 250ml", "size_spec": "250ml", "english_name": "Solvent 250ml",
                "qty": 5, "rate": 500,
            },
            {
                "name": '1" نالی', "size_spec": '1"', "english_name": 'Housing 1"',
                "qty": 15, "rate": 1100,
            },
            {
                "name": "10x6x10 T", "size_spec": "10*6*10", "english_name": "Plain Tee 10*6*10",
                "qty": 10, "rate": 50,
            },
            {"name": "نالی", "english_name": "Housing", "qty": 5, "rate": 800},
        ],
    })

    # Phone match finds Heera Bhai
    assert enriched["party_match"]["code"] == "10451"
    # Urdu suffix stripped from english_name lets LP match Lowps
    assert enriched["items"][0]["match"]["code"] == "Lowps"
    # Rate-blocked Pipe Roll must NOT silently pick wrong Pipe Lock 6mm
    assert enriched["items"][1]["match"]["code"] is None
    assert enriched["items"][1]["match"]["candidates"][0]["code"] == "330f" or (
        enriched["items"][1]["match"]["candidates"][0]["code"] == "Roll6mm"
    )
    # Ms1c matched cleanly must NOT show irrelevant MS10*6 price warning
    assert enriched["items"][2]["match"]["code"] == "Ms1c"
    assert not enriched["items"][2]["match"].get("price_warning")
    # Distinct sizes resolve cleanly instead of false DUP
    assert enriched["items"][3]["match"]["code"] == "Ms3/4"
    assert enriched["items"][4]["match"]["code"] == "Rb1*3/4"
    # Solvent 250ml matches Polo250g and Housing never matches Pipe
    assert enriched["items"][5]["match"]["code"] == "Polo250g"
    assert enriched["items"][6]["match"]["code"] == "Houj1t"
    # Portal typo Pain Middle Tee -> Tm10*6*10
    assert enriched["items"][7]["match"]["code"] == "Tm10*6*10"
    # Size-less bare generic Housing stays ambiguous rather than silently locking wrong size
    assert enriched["items"][8]["match"]["code"] is None
    assert enriched["items"][8]["match"].get("ambiguous_size") is True


def test_matcher_opt_code_size_collision_and_written_rate_qty_hint(tmp_path):
    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [],
        [
            {"code": "32mm", "label": "Pipe 32mm Green - 32mm"},
            {"code": "E32mm", "label": "Elbow 32mm PPRC - E32mm"},
            {"code": "E1c", "label": "Elbow 1 Inch Sch-80 China - E1c"},
        ],
    )
    matcher.set_product_meta({"E32mm": {"unit": "Piece", "prate": 40.0, "srate": 70.0}})

    enriched = matcher.enrich_bill(
        {
            "party": "",
            "items": [
                {
                    "name": "ایلبو 32mm",
                    "size_spec": "32mm",
                    "english_name": "Elbow 32mm",
                    "qty": None,
                    "rate": 65,
                    "amount": 650,
                }
            ],
        }
    )
    item = enriched["items"][0]
    assert item["match"]["code"] == "E32mm"
    assert item["qty_hint"]["suggested_qty"] == 10.0
    assert item["qty_hint"]["ref_rate"] == 65.0
