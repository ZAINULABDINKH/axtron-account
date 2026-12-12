# Axtron Portal — Data Model, Business Logic & Risk Register

> **Evidence Standard:** Items marked **[Observed]** were directly seen in server responses, SQL debug output, JSON payloads, or HTML/JS source. Items marked **[Inferred]** are architectural deductions from those artifacts (the PHP backend source itself is server-side).

---

## 1. Database Structure & Relationships

Because `sales_invoice/address.php` and `purchase/address.php` return the live SQL query in a `"query"` JSON property, and report/list endpoints expose exact entity structures, the core schema maps as follows:

```mermaid
erDiagram
    BRANCH ||--o{ WAREHOUSE : "has (B_ID)"
    BRANCH ||--o{ GNRLLGR : "scopes (B_ID)"
    ACCOUNT_GROUP ||--o{ ACCOUNT : "categorizes"
    ACCOUNT ||--o{ GNRLLGR : "posts (ACode)"
    PARTY ||--o{ GNRLLGR : "shares ACode namespace"
    PARTY_GROUP ||--o{ PARTY : "classifies"

    PARTY ||--o{ VOUCHER_HEADER : "vcode"
    WAREHOUSE ||--o{ VOUCHER_LINE : "warehousecode / wcode"
    PRODUCT_GROUP ||--o{ PRODUCT : "grp"
    PRODUCT ||--o{ VOUCHER_LINE : "accode / pcode"
    VOUCHER_HEADER ||--|{ VOUCHER_LINE : "1..N rows (ref + VrType)"
    VOUCHER_HEADER ||--o{ GNRLLGR : "generates ledger entries"
    VOUCHER_LINE ||--o{ STOCK_LEDGER : "updates qty per (pcode, warehouse)"
    PRODUCT ||--o{ ASSEMBLY_BOM : "finished -> raw materials"
```

### 1.1 Directly Observed Table & Column Facts **[Observed]**
- **`Gnrllgr` (General Ledger):**
  - Observed exact SQL from `sales_invoice/address.php`:
    `SELECT SUM(Debit-Credit) AS TDB FROM Gnrllgr WHERE ACode='10242' AND VDATE <='2026-12-08' AND B_ID='1'`
  - Observed exact SQL from `purchase/address.php`:
    `SELECT SUM(Debit-Credit) AS TDB FROM Gnrllgr WHERE ACode='10474' AND VDATE <='2026-12-08'`
  - Observed ledger columns from `customer_lgr.php`:
    `Date`, `WareHouse name`, `Vr. Type`, `Vr. No.`, `Description`, `Debit`, `Credit`, `Balance`.
  - **Unified Account Namespace:** GL accounts (`1101`, `1201..1214`, `6001`, etc.), Customers (`102xx..106xx`), and Suppliers all share the `ACode` key space in `Gnrllgr`. Notice `1101 CASH IN HAND` appears simultaneously in Customer dropdowns, Cash Account dropdowns, and Bank dropdowns.
- **Voucher Type Codes (`Vr. Type`):**
  - Observed in `js/main.js` & `details/*`: `SL` (Sales Voucher), `SR` (Sales Return), `PU` (Purchase Voucher), `PR` (Purchase Return — referenced in `details/voucher_detail.php`, no active top menu page), `CV` (Cash Voucher), `JV` (Journal Voucher), `PD` (Production Voucher in `details/pd_voucher_detail.php`).

### 1.2 Inferred Entities & Keys **[Inferred]**
| Entity | Primary Key | Key Columns Observed in UI/JSON |
|---|---|---|
| Branch | `B_ID` (`1`, `2`, `3`) | `1 = Multan`, `2 = Hydro Gig`, `3 = Bahawalpur` |
| Warehouse / Showroom | `showroomcode` (`1..10`) | `B_ID`, name, address, mobile, ptcl |
| Party | `party_code` / `vcode` (`ACode`) | `atype` (`Customer`/`Supplier`), `acname`, `cperson`, `addr`, `city`, `telnum`, `mnumb`, `pgroup` (`1=LOCAL`, `2=OUT OF CITY`, `3=Service`) |
| Account | `acode` (`ACode`) | `aname`, `agroup` (`0..14`) |
| Product | `code` / `pcode` / `accode` | `name`, `unit`, `prate`, `srate`, `inv` (reorder threshold), `grp` (`21..37`), `ttype` (`0/1/2`), `packingweight` |
| Voucher Header | `(VrType, B_ID, ref)` | `ref`, `vdate`/`dte`, `vcode`/`account`, `bnkno` (`Bill Book#`), `remarks`, `grno`, `grndate`, `tqty`, `tamount`, `grandtotal`, `discount`, `freight`, `netamount`, `cashrec`/`cashpaidd`, `balance`, `biltyno`, `biltydate`, `transportercode` |
| Voucher Line | `(VrType, B_ID, ref, row_no)` | `accode` (`pcode`), `warehousecode`/`wcode`, `unit`, `qty`, `rate`, `amount`, `discountper`, `discountamount`, `total`, `taxper`, `taxamount`, `net` |

---

## 2. Critical Business Logic & How "Last Rate" Actually Works

### 2.1 Party-Specific Historical Rate Lookup **[Observed]**
Live endpoint testing proved exactly how the portal remembers previous rates per party & item:

1. **Sales (`POST sales_invoice/data.php` with `{pcode, warehousecode, pcode1}`):**
   - With `pcode1 = "1101"`, `pcode = "PPFSL180g"`, `warehousecode = "4"`: returned `{"unit": "Piece", "stock": 70, "rate": 300}` (matching Invoice `#59528`'s actual rate `300`).
   - With `pcode1 = ""` (no customer history match): returned `{"unit": "Piece", "stock": 70, "rate": 200}` (catalog `srate` fallback!).
   - With unknown history & zero catalog rate: returns `{"unit": "Piece", "stock": "0", "rate": "0"}`.
   - **Rule:** `sales_invoice/data.php` returns the **last sales rate billed to that specific `pcode1` customer**, falling back to the product's catalog `srate`.

2. **Purchase (`POST purchase/data.php` with `{pcode, vcode}`):**
   - With `vcode = "10210"`, `pcode = "P1.1/2"`: returned `{"unit": "Feet", "packingweight": "1", "rate": 113}` (matching Purchase `#1009`'s actual rate `113`).
   - With `vcode = ""` or a supplier who has **never** supplied that SKU: returned `{"unit": "0", "packingweight": "1", "rate": null}`!
   - **Rule:** `purchase/data.php` returns the **last purchase rate from that specific `vcode` supplier**, and returns **`rate: null` and `unit: "0"`** if no prior purchase exists for that `(vendor, product)` pair!

### 2.2 Accounting & Calculation Formulas **[Observed in JS]**
- **Sales Row (`sales_invoice/sale.js`):**
  - `amount = qty * rate`
  - `discountamount = (amount * discountper) / 100` *(or reverse `discountper = (discountamount / amount) * 100`)*
  - `total = amount - discountamount`
  - **Header Totals:** `grandtotal = sum(amount)` *(Note: `grandtotal` sums GROSS `amount`, NOT `total`!)*; `discount = sum(discountamount)`; `netamount = grandtotal + freight - discount`; `balance = netamount - cashrec`; `closingbalance = previousbalance + balance`.
- **Purchase Row (`purchase/sale.js`):**
  - `amount = qty * rate`
  - `discountamount = (amount * discountper) / 100`
  - `total = amount - discountamount`
  - `taxamount = (total * taxper) / 100`
  - **`net = total - taxamount`** *(Notice `net` SUBTRACTS `taxamount` in `purchase/sale.js:338` — e.g. withholding/deducted tax rather than adding GST! Verify with business owner whether `S.Tax` is used as deduction or not!)*
  - **Header Totals:** `tamount = sum(total)`; `grandtotal = sum(net)`; `netamount = grandtotal - cashpaidd`.
- **Walk-in Cash Party Rule (`sales_invoice.php`):**
  - If `pcode == "1101"` (`CASH IN HAND`), `cashrec` **MUST be `> 0`**; credit sales to `1101` are blocked by `checkgrandtotal()`.
- **Create vs. Update Multiplexing (`save_sale.php`):**
  - `edit.php` returns `name="submit" value="Save Voucher"` when `ref` does not exist yet, and `name="update" value="Update Voucher"` when `ref` already exists. Submitting with `update` overwrites that voucher; submitting with `submit` inserts a new one.

---

## 3. Portal Quirks, Bugs & Breaking Risks Register

| Severity | Finding | Where Observed | Impact on Automation / Existing Portal |
|---|---|---|---|
| **CRITICAL** | **SMS checkbox checked by default** | `sales_invoice.php` (`#sms` `checked="checked"`) | Saving a Sales Voucher sends a real SMS to `#mobile` unless explicitly unchecked. Never auto-submit without user control; preserve/expose `#sms` state clearly. |
| **CRITICAL** | **`sales_invoice/maxno.php` returns Purchase maxno (`1010`), not Sales (`59529`)!** | `POST /sales_invoice/maxno.php` returned `1010`; `purchase/sale.js:501` calls `sales_invoice/maxno.php` | Calling `getmaxno()` on `sales_invoice.php` would overwrite `ref=59529` with `1010` and potentially load/corrupt an ancient invoice! Always use `#ref` / `#ajax_fixed` rendered on `GET /sales_invoice.php`. |
| **HIGH** | **Async race condition on `pname_s` change** | `sales_invoice/sale.js:61`, `purchase/sale.js:59` | Selecting a product triggers `$.post("*/data.php", ...)` which asynchronously overwrites `#rate_s`. Automation MUST wait for `data.php` response BEFORE writing extracted `rate_s`, or it will be overwritten by the old rate! |
| **HIGH** | **Duplicate product rejection per voucher** | `sales_invoice/sale.js:76`, `purchase/sale.js:73` | Adding the same `accode` twice on one voucher triggers an `alert()` and aborts row insertion. Multi-line repeats on handwritten bills must be merged or explicitly handled. |
| **HIGH** | **Stock check wipes row on `sales_invoice`** | `sales_invoice/sale.js:319`, inline `L128` | If `qty > stock` in selected warehouse, portal triggers SweetAlert and clears `#qty_s` & `#pname_s`. Must pre-check stock across Multan warehouses (`1,2,3,4,9`) first. |
| **HIGH** | **Address balance query branch asymmetry** | `sales_invoice/address.php` (`AND B_ID='1'`) vs `purchase/address.php` (no `B_ID`) | Supplier balances shown on Purchase include all branches, whereas Customer balances on Sales are Multan-scoped (`B_ID=1`). |
| **HIGH** | **Heavy reports time out (>20s)** | `dashboard/stock_balance.php`, `dail_log.php`, `customer_lgr.php` (`1101`), `customer_balance2.php`, `customer_age.php` | Polling reports during interactive entry will stall/hang the UI. Cache `product_list`, `party_list`, `account_list` locally in SQLite and only call `*/data.php` & `*/address.php` live. |
| **MEDIUM** | **Hardcoded `.select2-chosen[index]` DOM coupling** | `sales_invoice/sale_new_enter.js:111`, `purchase/sale_new_enter.js:111`, `sale.js` | `create_table()` reads text from fixed DOM indices (`[2]` & `[1]`). Modifying page DOM layout or injecting extra Select2 widgets breaks row creation! Any Chrome extension UI MUST live in a **Shadow DOM** or side panel so `.select2-chosen` indices never shift! |
| **MEDIUM** | **`Confirm` button hides `Save Voucher`** | `purchase.php`, `cash.php`, `paymentvoucher.php`, `receiptvoucher.php`, `salesreturn.php`, etc. | `#submit` is hidden (`display:none`) until `#confirm` runs `compare_date(today, vdate)`. Focusing `#vdate`/`#dte` re-hides `#submit`. |
| **MEDIUM** | **Missing/broken JS & endpoints** | `tjournal/maxno.php` (404), `cashbook/cbook.js` (404), `purchase/sale.js:148` (`$pname`), `purchase/sale.js:382` (`taxamount_s`), `sales_invoice/sale.js:592` (undefined `rate`/`qty`), `backdrop: 'statuc'` typo | Do not trigger `editgetamount` tax/discount helpers via synthetic keystrokes where JS throws ReferenceError; set calculated values or trigger only working handlers (`getamount()`, `getamount_disamount()`, `freightchrg()`, `cashpaid()`). |
| **MEDIUM** | **Floating-point rounding & comma formatting** | `sale.js` (`parseFloat` without `.toFixed(2)`), `paymentvoucher/cash_payment.js:116` (`addCommas`) | JS produces `123.45000000000001` on float math, and Bank Payment/Receipt adds commas on row creation. Send clean numbers, round to 2 decimals where appropriate. |
| **LOW** | **Zero CSRF protection & `HTTP 200` login redirect** | Global | Always verify `/checksession.php` returns `"true"` before starting a fill sequence so unsaved multi-row vouchers are never lost to an expired session. |
