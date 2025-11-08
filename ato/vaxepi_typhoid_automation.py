# -*- coding: utf-8 -*-
"""
VaxEPI Typhoid Manual Registration Automation (Playwright)
- First-run: Login + OTP → auth_state.json
- Flow: Group=School Going → Paurasava=NO PAURASAVA → Union → Ward=Educational Institute
        → Institution (react-select) → Class → Personal → Save → Update(today) → Download
- Merge all PDFs into downloads/Combined.pdf
"""

import os, re, csv, time
from pathlib import Path
from datetime import datetime
import zoneinfo
from typing import List

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError
from pypdf import PdfWriter

# ---------------- CONFIG ----------------
USERNAME = os.environ.get("SITE_USER", "narayanganj_araihazar_uhc")
PASSWORD = os.environ.get("SITE_PASS", "Dghs@1234")
EMAIL    = os.environ.get("SITE_EMAIL", "araihazar@uhfpo.dghs.gov.bd")
OTP_CODE = os.environ.get("SITE_OTP", "8954")

LOGIN_URL        = "https://admin.vaxepi.gov.bd/login"
HOME_URL         = "https://admin.vaxepi.gov.bd/home"
MANUAL_PAGE_URL  = "https://admin.vaxepi.gov.bd/manual-tcv-registration"

CSV_PATH     = Path("students.csv")
DOWNLOAD_DIR = Path("downloads")
AUTH_STATE   = Path("auth_state.json")
COMBINED_PDF = DOWNLOAD_DIR / "Combined.pdf"

HEADLESS = False  # ডিবাগ শেষ হলে True করতে পারো

# ---------------- UTILS ----------------
def today_dhaka() -> str:
    tz = zoneinfo.ZoneInfo("Asia/Dhaka")
    return datetime.now(tz).strftime("%Y-%m-%d")

def merge_pdfs(paths: List[Path], out_path: Path):
    writer = PdfWriter()
    for fp in paths:
        writer.append(fp)
    writer.write(str(out_path))
    writer.close()

def normalize_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_\-]+", "_", name) or "student"

def debug_dump(page, tag: str):
    page.screenshot(path=f"debug_{tag}.png", full_page=True)
    Path(f"debug_{tag}.html").write_text(page.content(), encoding="utf-8")

def safe_select_label(page, name_attr: str, label_text: str, timeout=12000):
    sel = page.locator(f'select[name="{name_attr}"]').first
    sel.wait_for(state="visible", timeout=timeout)
    sel.select_option(label=label_text)

def set_institution(page, text: str):
    """Institution (react-select) enable হওয়ার পর টাইপ→এন্টার।"""
    page.wait_for_selector(".select__control:not(.select__control--is-disabled)", timeout=15000)
    ctrl = page.locator(".select__control:not(.select__control--is-disabled)").first
    ctrl.click()
    inp = page.locator("#react-select-2-input")
    inp.fill(text)
    page.keyboard.press("Enter")

def fill_dob(page, dob: str):
    """
    DOB ড্রপডাউনের লেবেল বাংলা অঙ্কে থাকে, তাই value দিয়ে select করি।
    dob: YYYY-MM-DD
    """
    y, m, d = dob.strip().split("-")
    d = f"{int(d):02d}"
    m = f"{int(m):02d}"
    y = str(int(y))

    day_sel   = page.locator("(//p[contains(.,'DOB')]/following::select)[1]")
    month_sel = page.locator("(//p[contains(.,'DOB')]/following::select)[2]")
    year_sel  = page.locator("(//p[contains(.,'DOB')]/following::select)[3]")

    day_sel.select_option(value=d)
    month_sel.select_option(value=m)
    year_sel.select_option(value=y)

    # Rare fallback (value সেট না হলে)
    for sel, val in [(day_sel, d), (month_sel, m), (year_sel, y)]:
        try:
            curr = sel.input_value()
            if not curr:
                raise Exception("empty")
        except Exception:
            sel.evaluate("(el, v) => { el.value=v; el.dispatchEvent(new Event('change', {bubbles:true})); }", val)

def otp_fill_robust(page, otp_text: str):
    otp = otp_text.strip()
    # A) single input
    try:
        single = page.locator('input[autocomplete="one-time-code"], input[name*="otp" i]').first
        single.wait_for(state="visible", timeout=4000)
        single.click()
        page.keyboard.type(otp, delay=80)
        return
    except Exception:
        pass
    # B) 4 boxes
    boxes = page.locator('input[maxlength="1"]').filter(has_not=page.locator('[type="hidden"]'))
    boxes.nth(0).wait_for(state="visible", timeout=6000)
    for i, ch in enumerate(otp[:4]):
        boxes.nth(i).fill(ch)

def fill_optional_email_disabled(page, email_value: str):
    """
    Login পেইজে email ফিল্ড আসলে name='mobile' এবং disabled থাকে — enable করে fill করি।
    """
    try:
        email_input = page.locator('input[name="mobile"]').first
        email_input.wait_for(state="visible", timeout=6000)
        email_input.evaluate("el => { el.removeAttribute('disabled'); el.disabled=false; }")
        try:
            email_input.fill(email_value)
        except Exception:
            email_input.evaluate(
                "(el, v) => { el.value=v; el.dispatchEvent(new Event('input', {bubbles:true})); }",
                email_value,
            )
        print("✅ Email filled in disabled field (name=mobile).")
        return True
    except Exception as e:
        print(f"⚠️ Email fill skipped: {e}")
        return False

# -------------- LOGIN (first run) --------------
def do_login_and_save_state(pw):
    browser = pw.chromium.launch(
        headless=HEADLESS,
        args=["--disable-blink-features=AutomationControlled"],
        slow_mo=60,
    )
    context = browser.new_context(
        locale="bn-BD",
        timezone_id="Asia/Dhaka",
        accept_downloads=True,
        viewport={"width": 1280, "height": 860},
        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
    )
    page = context.new_page()
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    try: page.wait_for_load_state("networkidle", timeout=12000)
    except: pass

    # username & password
    page.locator('input[name="username"], #username').first.fill(USERNAME)
    page.locator('input[name="password"], #password, input[type="password"]').first.fill(PASSWORD)

    # email (disabled name=mobile)
    page.wait_for_timeout(500)
    fill_optional_email_disabled(page, EMAIL)

    # Login
    try:
        page.locator('button[type="submit"], button:has-text("Login"), button:has-text("লগইন")').first.click(timeout=5000)
    except PWTimeoutError:
        debug_dump(page, "login_btn_timeout")
        raise

    # OTP
    page.wait_for_timeout(500)
    otp_fill_robust(page, OTP_CODE)

    # Submit OTP
    try:
        page.get_by_role("button", name=re.compile("Submit|Verify|সাবমিট", re.I)).click(timeout=6000)
    except Exception:
        page.locator('button:has-text("Submit"), button:has-text("Verify"), button:has-text("সাবমিট")').first.click()

    try:
        page.wait_for_url(re.compile(r"/home|/manual-tcv-registration"), timeout=15000)
    except:
        pass

    context.storage_state(path=str(AUTH_STATE))
    print(f"✅ Auth saved → {AUTH_STATE}")
    browser.close()

# -------------- OPEN MANUAL PAGE --------------
def open_manual_tcv(page):
    # Direct
    try:
        page.goto(MANUAL_PAGE_URL, wait_until="domcontentloaded")
        page.wait_for_selector('text=/manual Typhoid Registration/i', timeout=6000)
        return
    except Exception:
        pass
    # Menu fallback
    page.goto(HOME_URL, wait_until="domcontentloaded")
    try:
        page.get_by_role("button", name=re.compile("Typhoid Campaign", re.I)).click(timeout=2500)
    except: pass
    try:
        page.get_by_role("link", name=re.compile("Manual Typhoid Registration", re.I)).click(timeout=4000)
    except:
        page.locator('a[href="/manual-tcv-registration"]').first.click()
    page.wait_for_load_state("domcontentloaded")

# -------------- BULK FLOW --------------
def run_bulk_flow(pw):
    browser = pw.chromium.launch(headless=HEADLESS)
    context = browser.new_context(storage_state=str(AUTH_STATE),
                                  accept_downloads=True,
                                  locale="bn-BD",
                                  timezone_id="Asia/Dhaka")
    page = context.new_page()
    open_manual_tcv(page)

    # Group = School Going
    page.locator('input[name="educationType"][value="SCHOOL"]').check()

    # Paurasava = NO PAURASAVA
    safe_select_label(page, "paurasava", "NO PAURASAVA")

    # CSV
    with open(CSV_PATH, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise RuntimeError("CSV ফাইলে কোনো ডেটা নেই।")

    DOWNLOAD_DIR.mkdir(exist_ok=True)
    all_pdfs: List[Path] = []
    gmap = {"পুরুষ": "M", "নারী": "F", "অন্যান্য": "O"}

    for idx, r in enumerate(rows, start=1):
        union        = (r["union"] or "").strip()
        institution  = (r["institution"] or "").strip()
        klass        = (r["class"] or "").strip()
        name         = (r["name"] or "").strip()
        father_name  = (r["father_name"] or "").strip()
        dob          = (r["dob"] or "").strip()
        gender_txt   = (r["gender"] or "").strip()
        phone        = (r["phone"] or "").strip()

        # ----- Location (ORDER IS IMPORTANT) -----
        safe_select_label(page, "union_name", union)
        safe_select_label(page, "ward", "Educational Institute")   # Institution enable
        set_institution(page, institution)
        safe_select_label(page, "education", klass)

        # ----- Personal -----
        page.locator('input[name="firstNameBN"]').fill(name)
        page.locator('input[name="motherName"]').fill(father_name)  # Parent’s Name field-এ Father বসাই
        fill_dob(page, dob)
        page.locator('input[name="residentType"][value="bangladeshi"]').check()
        page.locator(f'input[name="gender"][value="{gmap.get(gender_txt, "M")}"]').check()
        page.locator('input[name="mobile"]').fill(phone)

        # Save
        page.get_by_role("button", name=re.compile("^Save$", re.I)).click()
        page.wait_for_load_state("networkidle")

        # Update (today)
        page.locator('input[name="date"]').fill(today_dhaka())
        page.get_by_role("button", name=re.compile("^Update$", re.I)).click()
        page.wait_for_load_state("networkidle")

        # Download
        fname = f"{idx:03d}_{normalize_filename(name)}.pdf"
        out_path = DOWNLOAD_DIR / fname
        with page.expect_download() as dl:
            page.get_by_text("Download Card", exact=False).click()
        dl.value.save_as(str(out_path))
        print(f"✅ Saved: {out_path}")
        all_pdfs.append(out_path)

        time.sleep(0.3)

    if all_pdfs:
        merge_pdfs(all_pdfs, COMBINED_PDF)
        print(f"📚 Combined {len(all_pdfs)} files → {COMBINED_PDF}")

    browser.close()

# -------------- MAIN --------------
def main():
    DOWNLOAD_DIR.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        if not AUTH_STATE.exists():
            do_login_and_save_state(pw)
        run_bulk_flow(pw)

if __name__ == "__main__":
    main()
