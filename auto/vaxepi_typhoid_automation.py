# -*- coding: utf-8 -*-
"""
VaxEPI Typhoid Manual Registration Automation (Playwright) - IMPROVED VERSION
- First-run: Login + OTP → auth_state.json
- Flow: Group=School Going → Paurasava=NO PAURASAVA → Union → Ward=Educational Institute
        → Institution (react-select) → Class → Personal → Save → Update(today) → Download
- Merge all PDFs into downloads/Combined.pdf
- Added: Random delays, retry logic, better error handling
"""

import os, re, csv, time, random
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
PROGRESS_LOG = DOWNLOAD_DIR / "progress.txt"

HEADLESS = False  # ডিবাগ শেষ হলে True করতে পারো

# Delay settings (human-like behavior)
MIN_DELAY = 3.0   # প্রতি entry-র পর minimum delay (seconds)
MAX_DELAY = 7.0   # প্রতি entry-র পর maximum delay (seconds)
BREAK_AFTER = 10  # কতগুলো entry পর বড় break
BREAK_MIN = 15    # বড় break-এর minimum (seconds)
BREAK_MAX = 30    # বড় break-এর maximum (seconds)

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
    """Institution (react-select) enable হওয়ার পর টাইপ→এন্টার।"""
    page.wait_for_selector(".select__control:not(.select__control--is-disabled)", timeout=15000)
    ctrl = page.locator(".select__control:not(.select__control--is-disabled)").first
    ctrl.click()
    inp = page.locator("#react-select-2-input")
    inp.fill(text)
    page.keyboard.press("Enter")

def fill_dob(page, dob: str):
    """
    DOB ড্রপডাউনের লেবেল বাংলা অঙ্কে থাকে, তাই value দিয়ে select করি।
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

def human_delay(message="Waiting"):
    """Human-like random delay"""
    delay = random.uniform(MIN_DELAY, MAX_DELAY)
    print(f"⏳ {message} {delay:.1f}s...")
    time.sleep(delay)

def long_break():
    """Longer break after batch processing"""
    delay = random.uniform(BREAK_MIN, BREAK_MAX)
    print(f"☕ Taking a break for {delay:.0f}s...")
    time.sleep(delay)

def save_progress(idx: int):
    """Save progress to file"""
    PROGRESS_LOG.write_text(str(idx), encoding="utf-8")

def load_progress() -> int:
    """Load last processed index"""
    if PROGRESS_LOG.exists():
        try:
            return int(PROGRESS_LOG.read_text().strip())
        except:
            pass
    return 0

# -------------- LOGIN (first run) --------------
def do_login_and_save_state(pw):
    print("\n🔐 First time login...")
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

# -------------- PROCESS SINGLE ENTRY --------------
def process_single_entry(page, row_data: dict, idx: int) -> Path:
    """Process a single student entry with retry logic"""
    union        = (row_data["union"] or "").strip()
    institution  = (row_data["institution"] or "").strip()
    klass        = (row_data["class"] or "").strip()
    name         = (row_data["name"] or "").strip()
    father_name  = (row_data["father_name"] or "").strip()
    dob          = (row_data["dob"] or "").strip()
    gender_txt   = (row_data["gender"] or "").strip()
    phone        = (row_data["phone"] or "").strip()

    gmap = {"পুরুষ": "M", "নারী": "F", "অন্যান্য": "O"}

    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            print(f"\n📝 [{idx}] Processing: {name} (Attempt {attempt}/{max_retries})")
            
            # ----- Location (ORDER IS IMPORTANT) -----
            safe_select_label(page, "union_name", union)
            safe_select_label(page, "ward", "Educational Institute")
            set_institution(page, institution)
            safe_select_label(page, "education", klass)

            # ----- Personal -----
            page.locator('input[name="firstNameBN"]').fill(name)
            page.locator('input[name="motherName"]').fill(father_name)
            fill_dob(page, dob)
            page.locator('input[name="residentType"][value="bangladeshi"]').check()
            page.locator(f'input[name="gender"][value="{gmap.get(gender_txt, "M")}"]').check()
            page.locator('input[name="mobile"]').fill(phone)

            # Save
            page.get_by_role("button", name=re.compile("^Save$", re.I)).click()
            
            # Wait for "Are you sure?" modal and click "Yes, do it!"
            try:
                page.get_by_role("button", name=re.compile("Yes, do it!", re.I)).click(timeout=5000)
                print("   ✓ Confirmed 'Yes, do it!'")
            except:
                # Fallback - SweetAlert button
                try:
                    page.locator('button.swal2-confirm').click(timeout=3000)
                    print("   ✓ Confirmed via swal2-confirm")
                except:
                    pass
            
            # Wait for "Registration Done Successfully!" and click OK
            try:
                page.wait_for_selector('text=/Registration Done Successfully/i', timeout=8000)
                page.get_by_role("button", name=re.compile("^OK$", re.I)).click(timeout=3000)
                print("   ✓ Registration successful, clicked OK")
            except:
                # Fallback - any visible OK button
                try:
                    page.locator('button:has-text("OK"), button.swal2-confirm').first.click(timeout=3000)
                    print("   ✓ Clicked OK (fallback)")
                except:
                    pass
            
            page.wait_for_load_state("networkidle", timeout=15000)

            # Update (today)
            page.locator('input[name="date"]').fill(today_dhaka())
            page.get_by_role("button", name=re.compile("^Update$", re.I)).click()
            page.wait_for_load_state("networkidle", timeout=15000)
            
            # Final OK after update (if any)
            try:
                page.get_by_role("button", name=re.compile("^OK$", re.I)).click(timeout=3000)
                print("   ✓ Update confirmed")
            except:
                pass

            # Download with System ID
            with page.expect_download(timeout=20000) as dl:
                page.get_by_text("Download Card", exact=False).click()
            download = dl.value
            
            # Try to get System ID from different sources
            system_id = None
            
            # Method 1: From download filename
            original_filename = download.suggested_filename
            if original_filename:
                # Extract ID from filename (e.g., "card_123456.pdf" or "123456.pdf")
                id_match = re.search(r'(\d{6,})', original_filename)
                if id_match:
                    system_id = id_match.group(1)
            
            # Method 2: From page content (if visible)
            if not system_id:
                try:
                    # Try to find System ID text on page
                    id_elem = page.locator('text=/System ID|NID|Registration ID/i').locator('xpath=following-sibling::*[1]')
                    system_id = id_elem.inner_text(timeout=2000).strip()
                except:
                    pass
            
            # Method 3: From any visible ID number
            if not system_id:
                try:
                    # Look for any element containing "ID:" followed by numbers
                    id_text = page.locator('text=/ID:\s*\d+/i').first.inner_text(timeout=2000)
                    id_match = re.search(r'\d{6,}', id_text)
                    if id_match:
                        system_id = id_match.group()
                except:
                    pass
            
            # Fallback to index if no System ID found
            if not system_id:
                system_id = f"{idx:03d}"
                print(f"⚠️ System ID not found, using index: {system_id}")
            
            # Save with System ID
            fname = f"{system_id}.pdf"
            out_path = DOWNLOAD_DIR / fname
            download.save_as(str(out_path))
            
            print(f"✅ Saved: {out_path} (System ID: {system_id})")
            save_progress(idx)
            return out_path

        except Exception as e:
            print(f"❌ Error on attempt {attempt}: {e}")
            if attempt < max_retries:
                print(f"🔄 Retrying in 5 seconds...")
                time.sleep(5)
                # Reload page for fresh start
                open_manual_tcv(page)
                page.locator('input[name="educationType"][value="SCHOOL"]').check()
                safe_select_label(page, "paurasava", "NO PAURASAVA")
            else:
                print(f"💀 Failed after {max_retries} attempts. Skipping entry.")
                raise

# -------------- BULK FLOW --------------
def run_bulk_flow(pw):
    print("\n🚀 Starting bulk processing...\n")
    browser = pw.chromium.launch(headless=HEADLESS)
    context = browser.new_context(
        storage_state=str(AUTH_STATE),
        accept_downloads=True,
        locale="bn-BD",
        timezone_id="Asia/Dhaka"
    )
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
    
    # Resume from last position
    start_idx = load_progress()
    total = len(rows)
    
    # Reset progress if it's beyond total entries
    if start_idx >= total:
        print(f"⚠️ Progress file shows {start_idx} but CSV has only {total} entries. Resetting...")
        start_idx = 0
        save_progress(0)
    elif start_idx > 0:
        print(f"📍 Resuming from entry {start_idx + 1}...")
    
    print(f"📊 Total entries: {total}")
    if total > 0:
        print(f"⏰ Estimated time: {(total * 5) / 60:.0f}-{(total * 8) / 60:.0f} minutes\n")

    for idx, row in enumerate(rows, start=1):
        # Skip already processed
        if idx <= start_idx:
            print(f"⏭️ Skipping entry {idx} (already processed)")
            continue
            
        try:
            pdf_path = process_single_entry(page, row, idx)
            all_pdfs.append(pdf_path)
            
            # Human-like delay
            human_delay(f"Entry {idx}/{total} done.")
            
            # Long break after every N entries
            if idx % BREAK_AFTER == 0 and idx < total:
                long_break()
                
        except Exception as e:
            print(f"⚠️ Skipped entry {idx} due to error: {e}")
            continue

    # Merge PDFs
    if all_pdfs:
        print(f"\n📚 Merging {len(all_pdfs)} PDFs...")
        merge_pdfs(all_pdfs, COMBINED_PDF)
        print(f"✅ Combined PDF saved: {COMBINED_PDF}")
    
    print(f"\n🎉 Processing complete! Total successful: {len(all_pdfs)}/{total}")
    browser.close()

# -------------- MAIN --------------
def main():
    DOWNLOAD_DIR.mkdir(exist_ok=True)
    
    print("=" * 60)
    print("VaxEPI Typhoid Manual Registration Automation".center(60))
    print("=" * 60)
    
    with sync_playwright() as pw:
        if not AUTH_STATE.exists():
            do_login_and_save_state(pw)
        run_bulk_flow(pw)

if __name__ == "__main__":
    main()