# axtron-portal

CLI access and network capture toolkit for the Axtron portal
(`https://awt.solexp4.com`).

## 1. Local Setup

Install the package and Playwright Chromium (if not already installed):

```powershell
pip install -e . --no-build-isolation
playwright install chromium
```

Or run directly from the repo root with `$env:PYTHONPATH = "src"`.

## 2. Local Credentials (Never Committed)

`.env`, `.auth/`, `captures/`, and `*.har` are excluded in `.gitignore`.
Copy `.env.example` to `.env` (or edit the existing `.env` locally — never
share credentials in chat or commit `.env` to Git):

```env
AXTRON_BASE_URL=https://awt.solexp4.com
AXTRON_USERNAME=your_username
AXTRON_PASSWORD=your_password
AXTRON_TIMEOUT=20
AXTRON_AUTH_DIR=.auth
AXTRON_CAPTURE_DIR=captures
```

## 3. CLI Usage

```powershell
# 1) Authenticate & save HTTP session cookies (.auth/)
python -m axtron_portal login

# 2) Check authenticated access to /home.php
python -m axtron_portal check

# 3) Lightweight HTTP request (auto-reauthenticates if session expired)
python -m axtron_portal fetch /home.php --save

# 4) Headless Playwright full network + HAR capture (XHR/Fetch/Document)
python -m axtron_portal capture --path /home.php --wait-ms 2500
```

Captured JSON and `.har` files are stored locally in `captures/` with
sensitive headers, cookies, URL query tokens, and password fields redacted.

## 4. Tests

```powershell
pytest
node --test tests/test_extension_logic.mjs
```

## 5. Bill Scanner (phone camera -> Gemini -> portal form)

One-time setup:
1. `pip install -e . --no-build-isolation`
2. Add `GEMINI_API_KEY=...` to `.env`.
3. Right-click `allow_phone_firewall.bat` -> Run as administrator (once). Wi-Fi must be a *Private* network.
4. Chrome -> `chrome://extensions` -> Developer mode -> Load unpacked -> choose the `extension` folder (if already loaded earlier, click Reload on **Axtron Bill Scanner** and press `F5` on portal tabs).

Every day:
1. Double-click `start_scanner.bat` (keep the window open).
2. Open any page in Chrome: a blue **Axtron Scanner** button sits bottom-right on every tab. Click it.
3. The panel shows a QR code. Scan it with the phone camera app, open the link, accept the
   certificate warning once (Advanced -> Continue), allow the camera, put the phone on the stand.
4. Live MJPEG camera video streams into the panel on any active tab.
5. Place the bill page, press **Alt+Enter** (or **Capture**; use **+ Page 2** for 2-page bills, or
   **Clearer** to re-read rough handwriting). Gemini extracts items, sizes, freight, and ledger balances.
6. Open `sales_invoice.php`: the panel enables **Fill form** (and `auto-fill`). Rows become editable
   inline with 1-click fixes (`Merge`, `Remove`, `Keep / Disc diff / Use` on lower rates).
   **You verify and click Save yourself.**

Alt+Enter does not work on Chrome internal pages (`chrome://`, Web Store) - use the button there.

## 6. Portal Blueprint & Automation Documentation

For full system architecture, module reference, database logic, and the bill book automation plan, see:
- [Portal Architecture Blueprint](docs/PORTAL_BLUEPRINT.md)
- [Module & Endpoint Reference](docs/PORTAL_MODULES.md)
- [Schema, Business Logic & Risk Register](docs/PORTAL_SCHEMA_AND_LOGIC.md)
- [Bill Book Automation Plan](docs/BILL_BOOK_AUTOMATION_PLAN.md)

