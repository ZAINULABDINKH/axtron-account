# Bill Book Automation — Architecture, Edge-Case Engine & Build Plan

## 1. Design Goals & Constraints
- **Target Users:** Non-technical billing/accounts staff (1 Mobile Phone + 1 PC). Setup must feel like a 1-click desktop app + phone camera page.
- **Vision AI Model:** **`gemini-2.5-flash-lite`** via the official `google-genai` Python SDK using multimodal vision + Pydantic **`response_schema`** (`response_mime_type="application/json"`, `temperature=0.1`).
- **Portal Safety:** **Human-in-the-loop (Never auto-save).** Automation extracts, validates against live portal history, resolves anomalies with the operator, and **fills** the live portal form in Chrome cleanly — the operator reviews and clicks `Save Voucher`.

---

## 2. End-to-End Architecture

```mermaid
flowchart LR
    subgraph Mobile["1. Mobile Phone (Non-Tech User)"]
        CAM["Mobile Camera Web PWA<br/>(QR Code over Office Wi-Fi)"]
        TG["Optional: Private Telegram Bot<br/>(When outside office Wi-Fi)"]
    end

    subgraph PC["2. Local PC Companion Service (Python + FastAPI + SQLite)"]
        ING["Image Ingestion &<br/>Duplicate Hash Check"]
        GEM["Gemini 2.5 Flash-Lite<br/>(Domain Prompt + Top SKUs/Parties)"]
        MATCH["Fuzzy Matcher (rapidfuzz) +<br/>Portal History Affinity"]
        VAL["Portal Grounding & Anomaly Engine<br/>(*/data.php, */address.php, Stock, Cost)"]
        DB[("Local SQLite:<br/>Catalog Cache, History,<br/>Bill Queue, Audit Log")]
    end

    subgraph Browser["3. Operator Chrome Browser"]
        EXT["Chrome Extension (MV3)<br/>Side Panel / Shadow DOM"]
        PORTAL["Axtron Portal Tab<br/>(sales_invoice.php / purchase.php / cash.php)"]
    end

    CAM -->|HTTP POST over LAN| ING
    TG -.->|Long-polling| ING
    ING --> GEM --> MATCH --> VAL
    VAL <-->|Authenticated Session| PORTAL
    DB <--> MATCH
    DB <--> VAL
    VAL <-->|http://127.0.0.1:8765 + CORS| EXT
    EXT -->|Review UI -> Safe DOM/Select2 Fill| PORTAL
```

### Why Chrome Extension + Local Python Service (Instead of Pure Headless Direct-POST)?
1. **Visual Verification & Trust:** The operator watches the real Axtron page fill cleanly, sees anomalies highlighted in a **Shadow DOM** side panel (which never breaks `.select2-chosen[index]` DOM indices!), checks the `SMS` checkbox (`sales_invoice.php`), and clicks `Save Voucher` themselves.
2. **Handles Dynamic Portal Quirks Safely:** Avoids `sales_invoice/maxno.php` bug (`1010`), checks `/checksession.php` before filling, waits for `*/data.php` AJAX callbacks before writing rates, and handles `#confirm` date-gating automatically.
3. **Zero Cloud Relay Required:** All photos, `.env` secrets (`GEMINI_API_KEY`, portal credentials), SQLite history, and customer records stay strictly on the shop PC.

---

## 3. Mobile-to-PC Connection (Simple for Non-Developers)

### Primary Mode: Local Camera Web PWA (Zero App Install)
1. Double-clicking **"Start Axtron Scanner"** on the PC runs `uvicorn` on `0.0.0.0:8765` (with a system tray icon) and opens a browser dashboard showing a **QR Code** (`http://<PC-LAN-IP>:8765/m`).
2. User scans the QR code once on the phone and taps **"Add to Home Screen"**.
3. Phone UI has just **3 big buttons**:
   - **Sales Bill** (or Auto-Detect)
   - **Purchase Bill**
   - **Cash / Payment Slip**
   Plus `<input type="file" accept="image/*" capture="environment">` -> snaps photo -> instant upload feedback (`"Sent to PC #14 — Processing..."`).
4. Protected by a one-time pairing token embedded in the QR URL so unauthorized devices on Wi-Fi cannot upload.

### Optional Fallback Mode: Private Telegram Bot
- If staff take bill photos away from office Wi-Fi, they send the photo to a private Telegram Bot locked to approved `chat_id`s. The PC service polls Telegram (no port-forwarding needed) and pushes the extracted draft into the exact same PC review queue.

---

## 4. Gemini 2.5 Flash-Lite Context & Two-Stage Extraction

### 4.1 Why Two Stages Beat Raw OCR Alone
Generic OCR fails on messy Urdu/English shorthand (e.g., `"10 pc 180g ppf"` -> `PPFSL180g`, `"4w 10mm ch"` -> `4w10c`, `"Sample Trd"` -> full catalog party name).
1. **Stage 1 — Gemini 2.5 Flash-Lite Multimodal Extraction:**
   - System prompt explains Axtron Water Technologies' RO water purification domain, PKR currency, Pakistani `DD/MM/YYYY` dates, common handwritten abbreviations (`pc`/`dz`/`ft`/`nos`/`bty`/`bilty`), and bill layouts (header: bill book #, date, party, phone; table: qty, item, rate, discount, amount; footer: freight, previous/cash received, transporter, bilty #).
   - Enforces a strict Pydantic `BillExtraction` JSON schema (`bill_category`: `sales | purchase | cash_receipt | cash_payment | sales_return | stock_transfer | unknown`, `bill_no`, `date`, `party_name_raw`, `phone_raw`, `items[]`, `discount_total`, `freight`, `cash_amount`, `bilty_no`, `transporter_raw`, `field_confidences`, `unclear_warnings`).
   - Passes a compact top-frequency SKU/party glossary (~10–25K tokens, easily fitting in Flash-Lite's 1M context window) so Gemini biases ambiguous handwriting toward real Axtron terminology.
2. **Stage 2 — Local Python Grounding & Historical Affinity:**
   - **Entity Resolution:** Matches `party_name_raw` + `phone_raw` using `rapidfuzz` + SQLite alias memory (`"<Party Nickname>"` -> `<party_code>`). Once learned from one operator correction, future bills remember that alias forever!
   - **Historical Affinity Scoring:** Indexes recent portal vouchers (via read-only `edit.php` seeding into local SQLite) so if Party X has bought `PPFSL180g` 20 times, ambiguous `"ppf 180"` ranks `PPFSL180g` #1.

---

## 5. Comprehensive Edge-Case & Anomaly Handling Matrix

### 5.1 The Owner's Scenario: Bill Rate Lower Than Previous Transaction Rate
When a bill line has `bill_rate < last_party_rate` (fetched live via `sales_invoice/data.php` or `purchase/data.php`):

```mermaid
flowchart TD
    A["Extracted Item Row<br/>(bill_qty, bill_rate, bill_disc, bill_total)"] --> B{"1. Arithmetic Check:<br/>qty * rate - disc == total?"}
    B -->|No| C["FLAG: Possible OCR/Handwriting Misread<br/>Compute implied rate = (total + disc) / qty"]
    B -->|Yes| D["Fetch Live Portal Reference<br/>(*/data.php -> last_rate, stock)<br/>+ Catalog prate/srate"]
    C --> D
    D --> E{"Compare bill_rate vs last_rate"}
    E -->|bill_rate == last_rate| F["GREEN: Exact Match"]
    E -->|bill_rate > last_rate| G["YELLOW: Higher Rate (+% delta)"]
    E -->|bill_rate < last_rate| H{"Check Cost & Severity"}
    H -->|"Sales: bill_rate < catalog prate"| I["RED CRITICAL: Selling Below Cost!<br/>Supervisor Confirmation Required"]
    H -->|"bill_rate < last_rate (above cost)"| J["AMBER WARNING: Lower Than Last Rate<br/>Show Side-by-Side Comparison"]
    J --> K["Operator Chooses One:<br/>[1] Accept Bill Rate (as Rate)<br/>[2] Keep Last Rate & Move Diff to Discount<br/>[3] Override with Last Rate<br/>[4] Edit Manually"]
```

**Why Option `[2]` ("Keep Last Rate & Move Difference to Discount") Matters So Much:**
Because `sales_invoice/data.php` and `purchase/data.php` remember **the last `rate` stored**, saving a one-time discounted sale at `rate = 250` instead of `rate = 300, discount = 50` permanently lowers that party's default rate to `250` on all future bills! Giving the operator a 1-click **"Put 50 in Discount & Keep Rate 300"** button protects future billing margins!

### 5.2 All Other Critical Business & Technical Edge Cases
| # | Edge Case / Scenario | Detection Mechanism | Handling Rule |
|---|---|---|---|
| 1 | **Wrong Bill Book Type / Ambiguous Slip** | Gemini classifies category (`sales` / `purchase` / `cash_receipt` / `cash_payment` / `sales_return` / `stock_transfer`) + checks whether party exists in `Suppliers` (56) vs `Customers` (561) | If confidence < threshold or wrong portal tab is open, Extension alerts: *"This looks like a Purchase Bill — open Purchase Voucher?"* with a 1-click tab redirect. |
| 2 | **Walk-In Cash Sales (`1101 CASH IN HAND`)** | Party resolves to `1101` or cash memo with no named account | Portal blocks `cashrec <= 0` for `1101`. Auto-populate `cashrec = netamount` unless bill explicitly states partial cash, and warn if `cashrec == 0`. |
| 3 | **Purchase `rate: null` & `unit: "0"`** | `purchase/data.php` returns `rate: null` for first-time `(vendor, product)` | Fall back to catalog `prate` and `unit` from local SQLite `product_list` cache; flag as *"First purchase of this item from this vendor"*. |
| 4 | **Purchase `S.Tax` Subtraction Quirk** | `purchase/sale.js:338` computes `net = total - taxamount` | Check whether vendor bill adds GST (`total + tax`) vs deducts withholding (`total - tax`). Flag any mismatch against `bill_grand_total` before filling! |
| 5 | **Zero Stock in Default Warehouse (`sales_invoice`)** | Live `sales_invoice/data.php` checks stock per warehouse (`1,2,3,4,9`) | If selected warehouse has `stock < qty`, auto-check the other 4 Multan warehouses; suggest the warehouse with sufficient stock instead of letting portal SweetAlert wipe the row! |
| 6 | **Duplicate SKU on Same Handwritten Bill** | Two lines resolve to the same `accode` | Portal blocks duplicate `accode` rows (`Warning! This Product Is Already Entered`). Offer 1-click **Merge Quantities** (if same rate) or **Keep Separate Warning** (split into separate voucher / remark). |
| 7 | **Unit / Packing Mismatch (`Piece` vs `Dozen`/`Box`)** | `bill_rate` is ~12x or 1/12x of `last_rate`, or `unit` says `dz`/`box` while portal `unit` is `Piece` | Flag potential unit mismatch and display `packingweight` / `× 12` conversion helper. |
| 8 | **Duplicate Photo / Already-Entered Bill Book #** | SHA-256 image hash + `(bill_type, bnkno, party_code, date, total)` in SQLite | Block/warn *"Bill #XYZ for this party was already processed on DD/MM/YYYY"* before filling. |
| 9 | **Date Validation & Future Date Trap** | `#confirm` rejects `vdate > today` (`compare_date`), and portal masks require `DD/MM/YYYY` | Normalize dates to `DD/MM/YYYY`; warn if handwritten year/month is ambiguous (e.g., `8/12` vs `12/8`) or in the future. |
| 10 | **Multi-Page Handwritten Bills** | Phone UI allows **"Add Page 2"** to group multiple photos into one extraction session | Concatenate Gemini multi-image `contents=[img1, img2, prompt]` in a single API call so multi-page bills produce one unified voucher. |
| 11 | **Unknown Party or New Product SKU** | Fuzzy score < threshold | Do NOT guess blindly — show closest 3 candidates in Extension review drawer, or 1-click shortcut link to `party.php` / `product2.php`. |
| 12 | **Expired Session Mid-Fill / Race Condition** | Extension calls `GET /checksession.php` before filling; awaits `*/data.php` before setting `#rate_s` | Prevents losing a 15-row form to `index.php` redirect or having `get_data()` overwrite `#rate_s`. |
| 13 | **Unwanted Customer SMS on Sales Save** | `sales_invoice.php` defaults `#sms` to `checked` | Extension displays a bright `SMS ON / OFF` reminder toggle in the review bar. |

---

## 6. Chrome Extension Safe Form-Filling Strategy (No DOM Breakage)

- **UI Isolation:** Inject only a **Shadow DOM** floating drawer (or Chrome `sidePanel` API) — NEVER insert extra `<select class="select2">` elements into the page DOM, because `sale_new_enter.js` indexes `.select2-chosen[N]` positionally!
- **Row Filling Sequence (Sales / Purchase):**
  1. Verify `/checksession.php` returns `"true"`.
  2. Set `#vdate` (`DD/MM/YYYY`). If on a Confirm-gated page (`purchase.php`, `cash.php`, etc.), note that `#confirm` must be clicked after date review.
  3. Set `#bnkno` (`Bill Book#`), `#remarks`, and select `#acname` (`$('#acname').val(vcode).trigger('change')` -> wait for `address.php` callback).
  4. For each approved row:
     - Select warehouse (`$('#warehose_s').val(wh).trigger('change')` or `#wname_s`).
     - Select product (`$('#pname_s').val(pcode).trigger('change')`), **await `*/data.php` completion** (intercepting/waiting briefly until `#unit_s` / `#rate_s` updates).
     - Populate `#qty_s`, `#rate_s`, `#discountper_s` / `#discountamount_s`, call `getamount()` (or `getamount_disamount()`), verify calculated `#total_s`.
     - Call `get_new_call()` to append the row into `#rows`.
  5. Set footer fields (`#freight`, `#cashrec` / `#cashpaidd`, `#biltyno`, `#transportername`), trigger `freightchrg()` / `cashpaid()`.
  6. Stop and hand control to the human operator to inspect & click `Save Voucher`.

---

## 7. High-Value Ideas to Make Staff Work Faster & Safer
1. **Alias Learning Loop ("Correction Memory"):** Whenever an operator corrects a fuzzy match (`"<Party Shorthand>"` -> Party `<code_id>`) or item shorthand (`"180 ppf"` -> `PPFSL180g`), save that mapping in SQLite and inject top learned aliases into Gemini's prompt — accuracy climbs toward 98%+ within 2 weeks.
2. **Annotated Bill Image Overlay in Review UI:** Ask Gemini for approximate line-item bounding/ordering + display the **original bill photo side-by-side** in the Chrome Side Panel while reviewing numbers, so the operator verifies `Qty` and `Rate` in 3 seconds without looking back down at the paper/phone.
3. **One-Click "Preserve Base Rate via Discount" Toggle:** Solves the owner's lower-rate dilemma cleanly without corrupting future `data.php` rate memory.
4. **Daily Reconciliation Summary:** End-of-day view in the PC dashboard showing all snapped bills (`Processed`, `Pending Review`, `Skipped/Duplicate`, `Rate Anomalies Flagged`) so zero paper slips get missed.
5. **Voice Note + Photo Option (Optional Phase 2):** If handwriting on a tough bill is illegible, the phone PWA can let staff record a 5-second Urdu/English voice note alongside the photo (`gemini-2.5-flash-lite` natively handles audio + image together in one call!).

---

## 8. Phased Implementation Plan

- **Phase 1 — Historical & Catalog Indexer (Read-Only):**
  - Cache `product_list` (`1,430` SKUs), `party_list` (`399+` parties), `account_list`, and recent historical `edit.php` vouchers (`SL` & `PU`) into local SQLite to build party-item affinity & alias tables.
- **Phase 2 — Core PC Extraction & Anomaly Service (`FastAPI` + `gemini-2.5-flash-lite`):**
  - Implement `BillExtraction` Pydantic schema, Gemini vision pipeline, `rapidfuzz` entity matcher, arithmetic checker, and live `*/data.php` + `*/address.php` rate/stock/cost validator.
  - Full `pytest` suite using sample bill images & mocked portal responses.
- **Phase 3 — Mobile Camera PWA + Queue UI:**
  - Single-page mobile web app on LAN with QR pairing + optional Telegram Bot fallback + multi-page capture.
- **Phase 4 — Chrome Extension (MV3) Form Filler:**
  - `sidePanel` / Shadow DOM review drawer on `sales_invoice.php`, `purchase.php`, `cash.php`, `paymentvoucher.php`, `receiptvoucher.php` with rate-anomaly resolution buttons, warehouse stock auto-picker, and safe Select2/AJAX row injection.
- **Phase 5 — Live Pilot & Prompt Tuning:**
  - Run 20–30 real historical bill book photos in shadow mode (fill only, compare against already-entered portal vouchers!), measure field accuracy, tune prompts/aliases, then go live with staff.

---

## 9. Decisions & Samples Needed Before Phase 1

1. **Sample Bill Book Photos (5–10 per book type):** Clear + typical messy photos for Sales, Purchase, and any Cash/Return/Transfer books in use.
2. **Bill Book Type & Branch Scope:** Confirm exact list of handwritten books to automate and whether only **Multan (`B_ID=1`)** uses this station initially or Hydro Gig / Bahawalpur as well.
3. **Lower-Rate Business Policy:** Confirm default action when `bill_rate < last_rate` (e.g., flag + offer 1-click "Keep Last Rate & Move Diff to Discount", and require PIN/supervisor approval if `bill_rate < catalog prate`).
4. **Sales SMS & Purchase Tax Policies:**
   - Should Chrome Extension uncheck `#sms` (`sales_invoice.php`) by default or leave it checked unless unticked?
   - Is Purchase `S.Tax` (`purchase/sale.js` deducts `taxamount` from `net`) ever entered on handwritten purchase bills?
5. **Infrastructure Inputs:** Gemini API key (`GEMINI_API_KEY` in `.env` — Google AI Studio free tier vs billed), whether Mobile & PC always share the same office Wi-Fi (or need Telegram bot fallback), and whether operator approvals allow direct Chrome form filling only or a staging PC screen first.
