import json

from axtron_scanner.store import (
    ScannerStore,
    canonicalize_size_sig,
    extract_phone_digits,
    extract_size_sig,
    is_family_stem,
)


def test_store_migrates_legacy_json_and_persists(tmp_path):
    (tmp_path / "catalog.json").write_text(
        json.dumps(
            {
                "parties": [{"code": "10451", "label": "Heera Bhai - 10451"}],
                "products": [{"code": "Ms1c", "label": "Male Socket 1 Inch Sch-80 China - Ms1c"}],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "product_meta.json").write_text(
        json.dumps(
            {
                "product_meta": {
                    "Ms1c": {
                        "name": "Male Socket 1 Inch Sch-80 China",
                        "unit": "Piece",
                        "prate": 61.1,
                        "srate": 82.0,
                    }
                },
                "history_stats": {
                    "sold_counts": {"Ms1c": 9},
                    "party_counts": {"10451": 4},
                    "hist_rates": {"Ms1c": 78.0},
                },
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "aliases.json").write_text(
        json.dumps({"party": {"بہرا بھائی": "10451"}, "product": {"1\" m/s": "Ms1c"}}),
        encoding="utf-8",
    )

    store = ScannerStore(tmp_path)
    counts = store.counts()
    assert counts["parties"] == 1
    assert counts["products"] == 1
    assert store.lookup_alias("party", ["بہرا بھائی"]) == "10451"
    assert store.lookup_alias("product", ['1" m/s'], size_sig="1 inch") == "Ms1c"
    meta, stats = store.load_product_meta()
    assert meta["Ms1c"]["prate"] == 61.1
    assert stats["hist_rates"]["Ms1c"] == 78.0


def test_store_blocks_sizeless_family_alias_poisoning(tmp_path):
    store = ScannerStore(tmp_path)
    assert is_family_stem("نالی")
    assert is_family_stem("rb")
    assert is_family_stem("m/s")
    assert not is_family_stem("میکرو پیپ")

    saved, reason = store.save_alias("product", "نالی", "Houj1t", size_sig="")
    assert saved is False
    assert "size" in reason.lower()
    assert store.lookup_alias("product", ["نالی"]) is None

    saved_1, _ = store.save_alias("product", "نالی", "Houj1t", size_sig="1 inch")
    saved_34, _ = store.save_alias("product", "نالی", "HouOPKv", size_sig="3/4")
    assert saved_1 is True and saved_34 is True
    assert store.lookup_alias("product", ["نالی"], size_sig="1 inch") == "Houj1t"
    assert store.lookup_alias("product", ["نالی"], size_sig="3/4") == "HouOPKv"
    assert store.lookup_alias("product", ["نالی"], size_sig="") is None


def test_store_party_details_phone_and_duplicate_bills(tmp_path):
    store = ScannerStore(tmp_path)
    store.upsert_catalog(
        [{"code": "10451", "label": "Heera Bhai - 10451"}],
        [{"code": "U1c", "label": "Union 1 Inch Sch-80 China - U1c"}],
    )
    store.upsert_party_details(
        [
            {
                "code": "10451",
                "atype": "Customer",
                "name": "Heera Bhai",
                "cperson": "0300-8306262",
                "address": "Multan",
                "city": "Multan",
            }
        ]
    )
    assert extract_phone_digits("+92 300-8306262") == "3008306262"
    parties = store.load_parties()
    assert parties[0]["phone_digits"] == "3008306262"
    assert parties[0]["atype"] == "Customer"

    store.record_bill(
        sha256="abc123",
        bill_type="sales",
        serial_no="1853",
        bill_date="09/12/2026",
        party_code="10451",
        raw_party="Heera Bhai",
        items_subtotal=63960.0,
        freight=9000.0,
        discount=0.0,
        bill_total=72960.0,
        status="scanned",
        payload={"serial_no": "1853"},
    )
    dup_img = store.find_duplicate_bill("abc123", "sales", "9999")
    dup_ser = store.find_duplicate_bill("other", "sales", "1853")
    assert dup_img["reason"] == "same_photo"
    assert dup_ser["reason"] == "same_serial"
    assert store.find_duplicate_bill("other", "sales", "1854") is None


def test_store_size_sig_edge_cases_stats_and_delete(tmp_path):
    assert extract_size_sig("250 gram") == "250g"
    assert extract_size_sig("10*6*10 T") == "10*6*10"
    assert canonicalize_size_sig("product", '1"') == "1 inch"

    store = ScannerStore(tmp_path)
    store.upsert_party_item_stats(
        [
            {
                "vr_type": "SL",
                "party_code": "10451",
                "product_code": "Ms1c",
                "last_rate": 98.0,
                "min_rate": 85.0,
                "max_rate": 105.0,
                "tx_count": 4,
                "last_date": "09/12/2026",
            }
        ]
    )
    stats = store.get_party_item_stats_map("10451", vr_type="SL")
    assert stats["Ms1c"]["last_rate"] == 98.0
    assert stats["Ms1c"]["tx_count"] == 4

    saved, _ = store.save_alias("product", "نالی", "Houj1t", size_sig='1"')
    assert saved is True
    assert store.lookup_alias("product", ["نالی"], size_sig="1 inch") == "Houj1t"
    assert store.delete_alias("product", "نالی", size_sig='1"', bill_type="*") is True
    assert store.lookup_alias("product", ["نالی"], size_sig="1 inch") is None
