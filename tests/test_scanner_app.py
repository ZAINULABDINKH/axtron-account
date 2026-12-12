import logging

from fastapi.testclient import TestClient

from axtron_scanner.app import create_app
from axtron_scanner.certs import ensure_token
from axtron_scanner.matcher import CatalogMatcher

TOKEN = "t0ken"


def make_client(extractor=None):
    app = create_app(token=TOKEN, extractor=extractor or (lambda img: {"items": [], "total": None}))
    return TestClient(app)


def test_phone_endpoints_require_token():
    client = make_client()
    assert client.post("/api/frame", content=b"x").status_code == 403
    assert client.get("/api/poll").status_code == 403


def test_frame_roundtrip_to_pc():
    client = make_client()
    client.post(f"/api/frame?token={TOKEN}", content=b"\xff\xd8jpeg")
    assert client.get("/api/frame.jpg").content == b"\xff\xd8jpeg"


def test_trigger_then_poll_then_capture_extracts():
    seen = {}

    def extractor(img):
        seen["img"] = img
        return {"items": [{"name": "a", "qty": 1, "rate": 5, "amount": 5}], "total": 5,
                "date": "01/01/2026", "party": "x"}

    client = make_client(extractor)
    assert client.get(f"/api/poll?token={TOKEN}").json() == {"capture": False, "mode": "single"}
    client.post("/api/trigger")
    assert client.get(f"/api/poll?token={TOKEN}").json() == {"capture": True, "mode": "single"}
    # consumed once
    assert client.get(f"/api/poll?token={TOKEN}").json() == {"capture": False, "mode": "single"}
    client.post(f"/api/capture?token={TOKEN}", content=b"bigjpeg")
    assert seen["img"] == b"bigjpeg"
    latest = client.get("/api/latest").json()
    assert latest["bill"]["total"] == 5
    assert latest["warnings"] == []


def test_status_reports_phone_connection_and_qr_works():
    client = make_client()
    assert client.get("/api/status").json()["phone_connected"] is False
    client.post(f"/api/frame?token={TOKEN}", content=b"x")
    assert client.get("/api/status").json()["phone_connected"] is True
    qr = client.get("/api/qr.png")
    assert qr.status_code == 200 and qr.content.startswith(b"\x89PNG")


def test_extractor_failure_is_reported_not_raised():
    def boom(img):
        raise RuntimeError("gemini down")

    client = make_client(boom)
    client.post(f"/api/capture?token={TOKEN}", content=b"x")
    latest = client.get("/api/latest").json()
    assert latest["error"] == "gemini down"


def test_ensure_token_persists_across_calls(tmp_path):
    first = ensure_token(tmp_path)
    second = ensure_token(tmp_path)
    assert first and first == second
    assert (tmp_path / "token.txt").read_text(encoding="utf-8").strip() == first


def test_capture_logs_events_and_handles_urdu_output(caplog):
    def extractor(_img):
        return {
            "serial_no": "1836",
            "date": "05/09/2026",
            "party": "HYD",
            "items": [{"name": "N 10x54 رینل", "qty": 1, "rate": 10000, "amount": 10000}],
            "total": 10000,
        }

    client = make_client(extractor)
    with caplog.at_level(logging.INFO, logger="axtron_scanner"):
        assert client.post("/api/trigger").status_code == 200
        assert client.post(f"/api/capture?token={TOKEN}", content=b"imgdata").status_code == 200

    latest = client.get("/api/latest").json()
    assert latest["bill"]["items"][0]["name"] == "N 10x54 رینل"
    messages = "\n".join(caplog.messages)
    assert "CAPTURE : Triggered" in messages
    assert "CAPTURE : Received photo" in messages
    assert "GEMINI  : OK" in messages


def test_ensure_token_strips_utf8_bom(tmp_path):
    (tmp_path / "token.txt").write_bytes(b"\xef\xbb\xbfqZO3UgrEQOnYlxmV\r\n")
    assert ensure_token(tmp_path) == "qZO3UgrEQOnYlxmV"


def test_phone_auth_handles_non_ascii_token_and_query():
    client = make_client()
    assert client.get("/api/poll?token=اردو").status_code == 403

    bom_app = create_app(
        token="\ufeff" + TOKEN,
        extractor=lambda _img: {"items": [], "total": None},
    )
    bom_client = TestClient(bom_app)
    assert bom_client.get(f"/api/poll?token={TOKEN}").status_code == 200


def test_catalog_alias_and_fill_report_endpoints(tmp_path, caplog):
    matcher = CatalogMatcher(tmp_path)

    def extractor(_img):
        return {
            "serial_no": "1801",
            "date": "03/09/2026",
            "party": "بہرا بھائی (فیکٹری)",
            "party_en": "Behra Bhai Factory",
            "items": [
                {
                    "name": '1" B/V',
                    "english_name": "Ball Valve 1 Inch Sch-80",
                    "qty": 1,
                    "rate": 396,
                    "amount": 396,
                }
            ],
            "total": 396,
        }

    app = create_app(token=TOKEN, extractor=extractor, matcher=matcher)
    client = TestClient(app)

    cat_res = client.post(
        "/api/catalog",
        json={
            "parties": [{"code": "10451", "label": "Heera Bhai - 10451"}],
            "products": [{"code": "Bv1c", "label": "Ball Valve 1 Inch Sch-80 China - Bv1c"}],
        },
    )
    assert cat_res.status_code == 200
    assert client.get("/api/status").json()["catalog_counts"] == {
        "parties": 1,
        "products": 1,
        "aliases": 0,
    }

    assert client.post(f"/api/capture?token={TOKEN}", content=b"img").status_code == 200
    latest = client.get("/api/latest").json()
    assert latest["bill"]["items"][0]["match"]["code"] == "Bv1c"

    alias_res = client.post(
        "/api/alias",
        json={"kind": "party", "raw": "بہرا بھائی (فیکٹری)", "code": "10451"},
    )
    assert alias_res.status_code == 200
    assert alias_res.json()["bill"]["party_match"]["code"] == "10451"

    with caplog.at_level(logging.INFO, logger="axtron_scanner"):
        fill_res = client.post(
            "/api/fill_report",
            json={
                "serial_no": "1801",
                "party_filled": True,
                "added": 1,
                "total_items": 1,
                "stock_blocked": 0,
                "unmatched": 0,
            },
        )
    assert fill_res.status_code == 200
    assert "FILL    :" in "\n".join(caplog.messages)


def test_capture_saves_image_and_json_to_disk(tmp_path):
    bills_dir = tmp_path / "bills"
    app = create_app(
        token=TOKEN,
        extractor=lambda _img: {
            "serial_no": "1801",
            "date": "03/09/2026",
            "party": "x",
            "items": [],
            "total": 100,
        },
        capture_dir=bills_dir,
    )
    client = TestClient(app)
    res = client.post(f"/api/capture?token={TOKEN}", content=b"\xff\xd8testjpeg")
    assert res.status_code == 200

    jpgs = list(bills_dir.glob("*_s1801_*.jpg"))
    jsons = list(bills_dir.glob("*_s1801_*.json"))
    assert len(jpgs) == 1 and len(jsons) == 1
    assert jpgs[0].read_bytes() == b"\xff\xd8testjpeg"

    saved_meta = jsons[0].read_text(encoding="utf-8")
    assert '"sha256"' in saved_meta
    assert '"bill"' in saved_meta
    assert '"warnings"' in saved_meta

    latest = client.get("/api/latest").json()
    assert latest["saved_image"].endswith(".jpg")


def test_failed_capture_still_saves_image_for_debugging(tmp_path):
    bills_dir = tmp_path / "bills"

    def boom(_img):
        raise RuntimeError("boom")

    app = create_app(token=TOKEN, extractor=boom, capture_dir=bills_dir)
    client = TestClient(app)
    res = client.post(f"/api/capture?token={TOKEN}", content=b"\xff\xd8bad")
    assert res.status_code == 200

    jpgs = list(bills_dir.glob("*.jpg"))
    jsons = list(bills_dir.glob("*.json"))
    assert len(jpgs) == 1 and len(jsons) == 1
    assert jpgs[0].read_bytes() == b"\xff\xd8bad"
    assert '"error": "boom"' in jsons[0].read_text(encoding="utf-8")


def test_ws_camera_streams_mjpeg_and_triggers_capture(tmp_path):
    from axtron_scanner.stream import FrameHub

    hub = FrameHub()
    seen = {}

    def extractor(img, accuracy="fast", bill_type="sales"):
        seen["img"] = img
        seen["accuracy"] = accuracy
        seen["bill_type"] = bill_type
        return {
            "serial_no": "1853",
            "date": "09/12/2026",
            "party": "Heera",
            "items": [{"name": "a", "qty": 1, "rate": 100, "amount": 100}],
            "freight_charges": [{"label": "Petrol", "amount": 50}],
            "total": 150,
        }

    matcher = CatalogMatcher(tmp_path)
    app = create_app(
        token=TOKEN,
        extractor=extractor,
        matcher=matcher,
        hub=hub,
    )
    client = TestClient(app)

    # Bad WS token must reject disconnect cleanly
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/camera?token=wrong"):
            pass

    with client.websocket_connect("/ws/events") as ev_ws:
        hello = ev_ws.receive_json()
        assert hello["type"] == "hello"

        with client.websocket_connect(f"/ws/camera?token={TOKEN}") as ws:
            ws.send_bytes(b"\xff\xd8frame1")
            ack = ws.receive_json()
            assert ack["ack"] >= 1
            assert client.get("/api/frame.jpg").content == b"\xff\xd8frame1"
            assert client.get("/api/status").json()["phone_connected"] is True

            # Trigger pushes capture command immediately over WS
            assert client.post("/api/trigger").status_code == 200
            cmd = ws.receive_json()
            assert cmd["cmd"] == "capture"

    # MJPEG stream returns live multipart JPEG frame
    with client.stream("GET", "/api/stream.mjpg?max_frames=1") as stream_res:
        assert stream_res.status_code == 200
        assert "multipart/x-mixed-replace" in stream_res.headers["content-type"]
        body = b"".join(stream_res.iter_bytes())
        assert b"frame1" in body

    # Capture + duplicate check + reextract accurate mode
    assert client.post(f"/api/capture?token={TOKEN}", content=b"jpg1853").status_code == 200
    latest = client.get("/api/latest").json()
    assert latest["warnings"] == []
    assert latest["analysis"]["freight_total"] == 50.0

    # Same photo captured again triggers duplicate warning
    assert client.post(f"/api/capture?token={TOKEN}", content=b"jpg1853").status_code == 200
    dup_latest = client.get("/api/latest").json()
    assert any("duplicate" in w for w in dup_latest["warnings"])

    re_res = client.post("/api/reextract", json={"accuracy": "accurate", "bill_type": "sales"})
    assert re_res.status_code == 200
    assert seen["accuracy"] == "accurate"

    # Multi-page append passes list of pages
    assert client.post(
        f"/api/capture?token={TOKEN}&mode=append", content=b"jpg1853_p2"
    ).status_code == 200
    assert isinstance(seen["img"], list) and len(seen["img"]) == 2

    # Alias list + delete routes
    assert client.post(
        "/api/alias", json={"kind": "party", "raw": "Heera", "code": "10451"}
    ).json()["alias_saved"] is True
    assert len(client.get("/api/aliases").json()["aliases"]) == 1
    assert client.delete(
        "/api/aliases?kind=party&norm_key=heera&size_sig=&bill_type=*"
    ).json()["deleted"] is True


def test_app_security_boundaries_redaction_roles_and_size_alias(tmp_path):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    matcher = CatalogMatcher(tmp_path)
    matcher.set_catalog(
        [{"code": "10451", "label": "Heera Bhai - 10451"}],
        [{"code": "Houj1t", "label": "Housing Jumbo 1 Inch Taiwan - Houj1t"}],
    )
    app = create_app(
        token=TOKEN,
        extractor=lambda img: {
            "serial_no": "1860",
            "date": "09/12/2026",
            "party": "Heera",
            "items": [
                {
                    "name": '1" نالی',
                    "size_spec": '1"',
                    "english_name": "",
                    "qty": 2,
                    "rate": 1100,
                    "amount": 2200,
                }
            ],
            "total": 2200,
        },
        phone_url=f"https://192.168.1.11:47615/m?token={TOKEN}",
        matcher=matcher,
    )
    client = TestClient(app)

    # Disallowed Origin & invalid Host & cross-site POST rejected (403)
    assert client.get(
        "/api/status", headers={"Origin": "https://evil.example"}
    ).status_code == 403
    assert client.options(
        "/api/status", headers={"Origin": "https://evil.example"}
    ).status_code == 403
    assert client.get(
        "/api/status", headers={"Host": "evil.example:47616"}
    ).status_code == 403
    assert client.post(
        "/api/trigger", headers={"Sec-Fetch-Site": "cross-site"}
    ).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/ws/events", headers={"Origin": "https://evil.example"}
        ):
            pass

    # Token must NOT leak in /api/info, /api/status, or /ws/events hello
    info_json = client.get("/api/info").json()
    status_json = client.get("/api/status").json()
    assert TOKEN not in str(info_json) and "token=***" in info_json["phone_hint"]
    assert TOKEN not in str(status_json) and "token=***" in status_json["phone_hint"]
    with client.websocket_connect("/ws/events") as ev_ws:
        hello = ev_ws.receive_json()
        assert TOKEN not in str(hello) and "token=***" in hello["phone_hint"]

    # Invalid bill_type & accuracy rejected cleanly with 400
    assert client.post(
        f"/api/capture?token={TOKEN}&bill_type=bad", content=b"\xff\xd8abc"
    ).status_code == 400
    assert client.post(
        "/api/reextract", json={"accuracy": "bogus"}
    ).status_code == 400

    # Size alias saved as '1"' via /api/alias matches subsequent capture via enrich_bill
    alias_res = client.post(
        "/api/alias",
        json={"kind": "product", "raw": "نالی", "size_sig": '1"', "code": "Houj1t"},
    )
    assert alias_res.json()["alias_saved"] is True
    assert client.post(f"/api/capture?token={TOKEN}", content=b"\xff\xd8p1").status_code == 200
    latest = client.get("/api/latest").json()
    assert latest["bill"]["items"][0]["match"]["code"] == "Houj1t"

    # Role isolation: phone listener only serves phone routes, pc listener only pc routes
    phone_app = create_app(token=TOKEN, extractor=lambda img: {}, role="phone")
    pc_app = create_app(token=TOKEN, extractor=lambda img: {}, role="pc")
    phone_client = TestClient(phone_app)
    pc_client = TestClient(pc_app)
    assert phone_client.get("/api/latest").status_code == 404
    assert phone_client.get(f"/m?token={TOKEN}").status_code == 200
    assert pc_client.get(f"/m?token={TOKEN}").status_code == 404
    assert pc_client.get("/api/status").status_code == 200
