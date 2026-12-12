# Axtron Portal — Master Architecture Blueprint

> **Purpose:** Self-contained reference for any AI assistant or engineer onboarding onto **Axtron Water Technologies (Multan)** portal automation (`https://awt.solexp4.com`) inside `axtron-accounts`. Read this first, then consult the linked deep-dive docs as needed.

---

## 1. Quick Orientation for a New AI Session

### Local Toolkit Already Built in This Repo
This repository (`axtron-accounts`) already contains a tested, secret-safe CLI & Playwright toolkit (`axtron_portal`) for interacting with the live portal without exposing credentials:

- `src/axtron_portal/config.py` — Loads `.env` (`AXTRON_BASE_URL`, `AXTRON_USERNAME`, `AXTRON_PASSWORD`), enforces strict same-origin HTTPS (`https://awt.solexp4.com`).
- `src/axtron_portal/http_client.py` — Lightweight cookie-reusing HTTP client (`login_http`, `request_http`) with automatic re-login on `index.php` redirects.
- `src/axtron_portal/browser_capture.py` — Headless Playwright network/HAR capture (`capture_network`) with non-HAR login isolation and secret redaction.
- `src/axtron_portal/session_store.py` — Account-scoped cookie/state storage (`.auth/`) and HAR/JSON redaction.
- `src/axtron_portal/cli.py` — `python -m axtron_portal {login|check|fetch|capture}`.

```text
axtron-accounts/
├── .env.example                 # Template for AXTRON_BASE_URL / credentials
├── pyproject.toml               # Package dependencies & pytest/tool config
├── README.md                    # Setup, CLI commands, and docs index
├── src/axtron_portal/           # Safe CLI + Playwright network capture package
├── tests/                       # Unit tests (mocked HTTP / config / session)
└── docs/                        # Portal blueprints & automation plan
```

> **Safety Rule:** Never read or print `.env` directly, and **never** `POST` to any `save_*.php` or `del.php` endpoint on the live production portal during exploration or testing. Always use `GET` page fetches or read-only lookup endpoints (`data.php`, `address.php`, `edit.php`, `*_list.php`).

### Companion Documentation Set
1. [PORTAL_BLUEPRINT.md](PORTAL_BLUEPRINT.md) *(this file)* — System overview, tech stack, directory/endpoint tree, module connectivity.
2. [PORTAL_MODULES.md](PORTAL_MODULES.md) — Exact fields, DOM IDs, validation rules, shortcuts, and endpoints for all 32 portal screens.
3. [PORTAL_SCHEMA_AND_LOGIC.md](PORTAL_SCHEMA_AND_LOGIC.md) — Observed vs. inferred database schema, `Gnrllgr` accounting rules, historical rate behavior, and known portal bugs/risks.
4. [BILL_BOOK_AUTOMATION_PLAN.md](BILL_BOOK_AUTOMATION_PLAN.md) — End-to-end architecture for Mobile -> Gemini 2.5 Flash-Lite -> Anomaly Engine -> Chrome Extension form-filling.

---

## 2. System & Business Overview

**Axtron Water Technologies** is a water purification / RO equipment & components business operating across **3 branches** (`Axtron Water Technologies Multan` [`B_ID=1`], `Hydro Gig` [`B_ID=2`], `Axtron Water Technologies Bahawalpur` [`B_ID=3`]) and **10 warehouses/godowns**.

The web portal (`https://awt.solexp4.com`) is a custom PHP ERP/Accounting web app built on the **Neon Admin Template** (`Bootstrap 3` + `jQuery 1.10.2` + `Select2` + `DataTables` + `SweetAlert` + `Toastr` + `shortcut.js`) hosted on **Microsoft-IIS/10.0 (PleskWin, ASP.NET/PHP)**.

### Scale Observed (Multan Branch Context)
| Entity / Module | Observed Count / Latest Voucher # | Notes |
|---|---:|---|
| Products (`product2.php`) | 1,430 SKUs | Across 17 Product Groups (`Local`, `Imported`, `Production`) |
| Customers (`sales_invoice.php`) | 561 + `1101 CASH IN HAND` | 562 dropdown options |
| Suppliers (`purchase.php`) | 56 | Active vendor list |
| Chart of Accounts (`account.php`) | 698 selectable in Journal | Includes 84+ GL accounts across 15 account groups |
| Sales Vouchers (`SL`) | ~59,529 | Dominant daily transaction volume |
| Cash Vouchers (`CV`) | ~20,686 | High-volume daily cash receipts/payments |
| Stock Transfers (`stktrv.php`) | ~13,192 | Frequent inter-godown movement |
| Journal Vouchers (`JV`) | ~10,078 | Double-entry adjustments |
| Stock Adjustments (`adjustment_voucher.php`) | ~9,995 | Stock in/out adjustments |
| Bank Receipts (`receiptvoucher.php`) | ~6,240 | Bank credits |
| Production Vouchers (`productionvc.php`) | ~2,221 | Manufactured water-treatment units |
| Bank Payments (`paymentvoucher.php`) | ~1,804 | Bank debits |
| Purchase Vouchers (`PU`) | ~1,010 | Vendor bills |
| Sales Returns (`SR`) | ~412 | Customer returns |
| Pre-invoice Docs (`quotation` 23, `demand_order` 9, `delivery_challan` 12, `purchase_order` 35, `goodsreceipt` 6) | < 35 each | Lightly used optional staging flows |

---

## 3. Authentication & Session Mechanics

```mermaid
sequenceDiagram
    participant U as Browser / CLI
    participant I as index.php + neon-login.js
    participant L as login.php
    participant H as home.php / Module Pages
    participant S as checksession.php

    U->>I: GET /index.php
    I-->>U: Sets PHPSESSID cookie + Login UI
    U->>L: POST /login.php (uname, pword)
    alt Valid & Authorized IP
        L-->>U: "true" (Session authenticated)
        U->>H: GET /home.php
        H-->>U: HTTP 200 Dashboard HTML
    else Auth Failure
        L-->>U: "error-user" | "error-password" | "error-ip"
    end
    Note over H,S: Active pages poll checksession.php + user/notification.php
    opt Unauthenticated GET /home.php
        H-->>U: HTTP 200 starting with <script>location.href='index.php'</script>
    end
```

### Critical Auth Details
- **Login endpoint:** `POST /login.php` with form-urlencoded `uname` and `pword` (NOT `index.php` and NOT `username`/`password`).
- **Response tokens:** `"true"`, `"error-user"`, `"error-password"`, or `"error-ip"` (network IP whitelist exists on accounts!).
- **Unauthenticated behavior:** Server returns **`HTTP 200 OK`** with `<script>location.href='index.php'</script>` prepended before the HTML shell — **NOT HTTP 302 or 401**. Automation must always inspect body/URL for `location.href='index.php'`.
- **No CSRF tokens:** Forms post directly via `PHPSESSID` cookie authentication.

---

## 4. Portal Architecture & Logical Directory Tree

Every module follows a consistent folder-per-feature PHP pattern where a top-level `<module>.php` renders the UI and delegates CRUD/AJAX actions to `<module>/*.php` + `<module>/*.js`.

```text
https://awt.solexp4.com/
├── index.php, login.php, logout.php, checksession.php, home.php
├── branch_name.php
├── js/
│   ├── main.js                      # Shared AJAX modal, print, delete, compare_date, round helpers
│   └── shortcut.js                  # Global hotkeys (Ctrl+S, Ctrl+P, F1..F4, Del, Esc)
├── assets/                          # Neon Admin CSS/JS, jQuery 1.10.2, Select2, DataTables, SweetAlert
├── user/                            # change_password.php, request_password.php, notification.php
├── dashboard/ & godown/ & sale/ & notification_panel/
│   ├── notification_panel/notification_panel.php
│   ├── sale/admin_sales.php         # Daily/monthly sales summary panel
│   ├── godown/saleitem.php          # Top/Least 10 Sales & Purchase items, low-stock alerts
│   └── dashboard/{payable,receivable,saleitem,stock_balance}.php
│
├── [Master Setup]
│   ├── showroom_information.php     -> showroom_information/{bank_list,bank_reload,edit,save_bank}.js/.php
│   ├── account.php                  -> account/{account_list,account_reload,checkcode,edit,save_account}.js/.php
│   ├── party.php                    -> party/{party_list,customer_reload,party_code,code,group,save_party}.js/.php
│   └── product2.php                 -> product2/{product_list,product_reload,edit,save_product}.js/.php (+ product/checkpcode.php)
│
├── [Sales Cycle]
│   ├── quotation.php                -> quotation/{sale,sale_new_enter}.js + {data,address,maxno,edit,save_sale,print}.php
│   ├── demand_order.php             -> demand_order/{sale,sale_new_enter}.js + {data,address,maxno,get_list,edit,edit2,save_sale,print}.php
│   ├── delivery_challan.php         -> delivery_challan/{sale,sale_new_enter}.js + {data,address,maxno,get_list,edit,edit2,save_sale,print}.php
│   ├── sales_invoice.php            -> sales_invoice/{sale,sale_new_enter}.js + {data,address,maxno,get_list,edit,edit2,save_sale,del,print}.php
│   └── salesreturn.php              -> salesreturn/{sale,sale_new_enter}.js + {data,address,maxno,get_list,edit,edit2,save_sale,print}.php
│
├── [Purchase Cycle]
│   ├── purchase_order.php           -> purchase_order/{sale,sale_new_enter}.js + {data,address,maxno,edit,save_sale,print}.php
│   ├── goodsreceipt.php             -> goodsreceipt/{sale,sale_new_enter}.js + {data,address,maxno,get_list,edit,edit2,save_sale,print}.php
│   └── purchase.php                 -> purchase/{sale,sale_new_enter}.js + {data,address,get_list,edit,edit2,save_sale,print}.php
│
├── [Inventory & Production]
│   ├── op_stock.php                 -> op_stock/{op_stock,op_stock_new_enter}.js + {data,address,edit,save_op_stock,print}.php
│   ├── stktrv.php                   -> stktrv/{sale,sale_new_enter}.js + {data,address,maxno,edit,save_sale,del,print}.php
│   ├── adjustment_voucher.php       -> adjustment_voucher/{sale,sale_new_enter}.js + {data,data2,address,edit,save_sale,del,print}.php
│   ├── assemblyvc.php               -> assembly/{assembly_addrow.js, assemblyrow.php, assemblyvoucherdet.php, getpqty.php, getunit.php}
│   └── productionvc.php             -> production/{pagescall.js, act_production.php, edit.php, del.php, ...} + functions/*.php
│
├── [Financial Vouchers]
│   ├── cash.php                     -> cash/{cash,cash_new_enter}.js + {data,edit,maxno,save_cash,del,print}.php
│   ├── paymentvoucher.php           -> paymentvoucher/{cash_payment,cash_payment_new_enter}.js + {data,edit,maxno,save_cash_payment,del,print}.php
│   ├── receiptvoucher.php           -> receiptvoucher/{cash_payment,cash_payment_new_enter}.js + {data,edit,maxno,save_cash_payment,del,print}.php
│   ├── journal.php                  -> journal/{journal,journal_new_enter}.js + {edit,maxno,save_journal,del,print}.php
│   └── tjournal.php                 -> tjournal/{journal,journal_new_enter}.js + {edit,save_journal,del,print}.php
│
└── [Reporting & Drilldown]
    ├── customer_reports/{customer_lgr,customer_balance2,customer_age,get_branch_wise_showroom,party_name}.php
    ├── csagingall/customer_aging_all.php
    ├── financial_reports/{cashbook,account_activity,dail_log,chequesearch,chequeondate,custledger}.php
    ├── inventory_reports/{stock_balance,get_branch_wise_showroom,get_product_group}.php
    └── details/{voucher_detail,cash_details,jv_details,pd_voucher_detail}.php
```

---

## 5. Cross-Module Connected Workflows

```mermaid
flowchart LR
    subgraph Master["Master Data"]
        WH["WareHouse / Branch<br/>(showroom_information.php)"]
        COA["Chart of Accounts<br/>(account.php)"]
        PARTY["Parties: Customers & Suppliers<br/>(party.php)"]
        PROD["Products: 1,430 SKUs<br/>(product2.php)"]
    end

    subgraph SalesFlow["Sales & Receivables Pipeline"]
        QUO["Quotation"] -->|edit2| DO["Demand Order"]
        DO -->|edit2| DC["Delivery Challan"]
        DC -->|edit2| SL["Sales Voucher (SL)<br/>sales_invoice.php"]
        SL -->|get_list/edit2| SR["Sales Return (SR)<br/>salesreturn.php"]
    end

    subgraph PurchaseFlow["Purchase & Payables Pipeline"]
        PO["Purchase Order"] -->|edit2| GRN["Goods Receipt Note"]
        GRN -->|edit2| PU["Purchase Voucher (PU)<br/>purchase.php"]
    end

    subgraph Inventory["Inventory & Production"]
        OP["Opening Stock"]
        ST["Stock Transfer (stktrv)"]
        ASM["Assembly BOM"] --> PRD["Production Voucher"]
        ADJ["Stock Adjustment"]
    end

    subgraph Ledger["Unified Accounting & Stock Engine"]
        GL["Gnrllgr (General Ledger)<br/>ACode, Debit, Credit, VDATE, B_ID"]
        STK["Warehouse Stock Ledger<br/>Per (Product, Warehouse)"]
        FIN["Cash (CV), Bank Receipt/Pay (BRV/BPV), Journal (JV)"]
    end

    Master --> SalesFlow
    Master --> PurchaseFlow
    Master --> Inventory
    SL --> GL
    SL --> STK
    SR --> GL
    SR --> STK
    PU --> GL
    PU --> STK
    Inventory --> STK
    FIN --> GL
```

### How Modules Communicate at Runtime
1. **Inline Catalog Embedding:** Nearly every voucher HTML page (`sales_invoice.php`, `purchase.php`, etc.) embeds the full `<option>` lists (`1,430` products and `562` customers / `56` suppliers / `698` accounts) directly in server-rendered HTML (~230–276 KB per page load).
2. **Row-Add & Calculation Lifecycle (Client-Side):**
   - Selecting a Party fires `get_address(vcode)` -> populates `#address`, `#mobile`, and `#previousbalance` from `Gnrllgr`.
   - Selecting a Warehouse (`#warehose_s` / `#wname_s`) sets hidden `#warehousecode_s` / `#wcode_s`.
   - Selecting a Product (`#pname_s`) sets `#accode_s` and fires `get_data(pcode)` (`*/data.php`), which returns JSON with `unit`, `stock` (sales/DC/transfer), and **`rate` (last party-specific transaction rate or catalog fallback)**.
   - Pressing `Enter` through `.focus_1`..`.focus_N` triggers `get_new_call()` -> `making_div(row_no)` -> `create_table(row_no)`, appending dynamic inputs named `<field>1`, `<field>2`, ... `<field>N` inside `<div id="rows">` and incrementing hidden `#addto`.
3. **Create vs. Update Multiplexing:**
   - Opening a fresh page sets `#ref` to the next voucher number (`#ajax_fixed`) and renders `<input type="submit" name="submit" value="Save Voucher">`.
   - Clicking `Load` / `Previous` / `Next` calls `POST <module>/edit.php` (`no`, `vdte`), which replaces `<div id="data_edit">` with pre-populated rows and swaps the submit button to `<input type="submit" name="update" value="Update Voucher">`.
4. **Heavy Reports Warning:**
   - Ledger/stock reports (`dail_log.php`, `customer_lgr.php`, `customer_balance2.php`, `customer_age.php`, `dashboard/stock_balance.php`) frequently exceed **20 seconds** on large datasets/high-volume accounts (`1101`). Never invoke them inline during interactive form-filling; rely on `*/data.php` and `*/address.php` (sub-second responses) plus locally cached master lists.
