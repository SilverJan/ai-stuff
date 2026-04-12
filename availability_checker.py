#!/usr/bin/env python3
"""
Availability Checker for Yoridocoro (via TableCheck)
=====================================================
Polls the TableCheck reservation page and alerts when slots open.

Usage:
    python availability_checker.py [--headless] [--interval SECONDS] [--party GUESTS] [--dates DATE ...]

Examples:
    python availability_checker.py
    python availability_checker.py --party 4 --dates 2026-05-03 2026-05-10 --interval 300
    python availability_checker.py --headless false   # show browser window for debugging

Requirements:
    pip install playwright
    playwright install chromium
"""

import argparse
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta

from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

# ─────────────────────────────────────────────────────────────────────────────
# Default configuration — edit these or pass CLI flags
# ─────────────────────────────────────────────────────────────────────────────

RESTAURANT_URL = (
    "https://www.tablecheck.com/en/shops/yoridocoro/reserve"
    "?utm_source=google"
    "&rwg_token=AFd1xnEjGyyv57cDRCp0niomeSfruFLXcUxIJLZLunzckck3X9_v3fIH79uTj2ntxYI1NRAz2uXV5pTvgFbpGSvqJjNj6Zncht0Yo_g7s4JowtGmZNhMgTA%3D"
)

DEFAULT_PARTY_SIZE = 2
DEFAULT_INTERVAL = 300   # seconds between polling rounds
DEFAULT_HEADLESS = True

# Dates to check — format YYYY-MM-DD.
# Defaults to the next 14 days starting tomorrow.
DEFAULT_DATES: list[str] = [
    (datetime.today() + timedelta(days=d)).strftime("%Y-%m-%d")
    for d in range(1, 15)
]

# ─────────────────────────────────────────────────────────────────────────────
# Selectors (TableCheck booking widget, as of 2025)
# ─────────────────────────────────────────────────────────────────────────────

# The widget renders inside an iframe on some sites, but on tablecheck.com the
# form is embedded directly in the page.

SEL = {
    # Party-size step
    "party_increase": "[data-test='guestIncrease'], button[aria-label*='increase'], button[aria-label*='add'], [class*='increase'], [class*='GuestIncrement']",
    "party_decrease": "[data-test='guestDecrease'], button[aria-label*='decrease'], button[aria-label*='remove'], [class*='decrease']",
    "party_value":    "[data-test='guestCount'], [class*='GuestCount'], [class*='guest-count'], input[name*='num_people']",
    "party_continue": "button[data-test='partyContinue'], button[class*='continue'], button[type='submit']",

    # Calendar
    "calendar":       "[class*='Calendar'], [class*='calendar'], [data-test='calendar']",
    "cal_next":       "button[aria-label*='next'], button[aria-label*='Next'], [class*='CalendarNext'], [class*='nextMonth']",
    "cal_prev":       "button[aria-label*='prev'], button[aria-label*='Prev'], [class*='CalendarPrev'], [class*='prevMonth']",
    "cal_day":        "[class*='CalendarDay'], [class*='calendarDay'], [data-date], td[data-day]",
    "cal_available":  "[class*='CalendarDay']:not([class*='disabled']):not([class*='unavailable']):not([class*='past']), [data-date]:not([class*='disabled'])",

    # Time slots
    "time_slot":      "[class*='TimeSlot'], [class*='timeslot'], [class*='time-slot'], [data-test*='slot']",
    "slot_available": "[class*='TimeSlot']:not([class*='disabled']):not([class*='unavailable']), [class*='timeslot']:not([class*='disabled'])",
}

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def log(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def alert(msg: str) -> None:
    """Print a prominent alert and optionally play a system sound."""
    border = "=" * 60
    print(f"\n{border}", flush=True)
    print(f"  *** AVAILABILITY FOUND ***", flush=True)
    print(f"  {msg}", flush=True)
    print(f"{border}\n", flush=True)

    # Platform sound alert
    if sys.platform == "darwin":
        os.system("afplay /System/Library/Sounds/Glass.aiff 2>/dev/null &")
    elif sys.platform.startswith("linux"):
        os.system("paplay /usr/share/sounds/freedesktop/stereo/complete.oga 2>/dev/null || "
                  "aplay /usr/share/sounds/alsa/Front_Center.wav 2>/dev/null &")
    # Windows: os.system("powershell -c (New-Object Media.SoundPlayer).PlaySync()")


# ─────────────────────────────────────────────────────────────────────────────
# Core browser logic
# ─────────────────────────────────────────────────────────────────────────────

async def set_party_size(page, target: int) -> bool:
    """Attempt to set the party/guest count. Returns True if successful."""
    log(f"  Setting party size to {target}...")

    # Strategy 1: direct input / select
    for sel in ["select[name*='num_people']", "select[name*='guest']", "input[name*='num_people']"]:
        el = page.locator(sel).first
        if await el.count() > 0:
            await el.select_option(str(target))
            log("  Set via select/input")
            return True

    # Strategy 2: +/- increment buttons
    inc_sel = "[data-test='guestIncrease'], button[aria-label*='ncrease'], button[aria-label*='dd'], [class*='increase' i], [class*='Increase']"
    val_sel = "[data-test='guestCount'], [class*='GuestCount' i], [class*='guest-count' i], [class*='guestCount']"

    inc_btn = page.locator(inc_sel).first
    if await inc_btn.count() == 0:
        log("  Warning: could not find party size control — skipping adjustment")
        return False

    # Read current value
    async def current_count() -> int:
        val_el = page.locator(val_sel).first
        if await val_el.count() > 0:
            txt = (await val_el.inner_text()).strip()
            try:
                return int("".join(c for c in txt if c.isdigit()))
            except ValueError:
                pass
        return 1  # assume default is 1

    current = await current_count()
    log(f"  Current guest count: {current}")

    if current < target:
        for _ in range(target - current):
            await inc_btn.click()
            await page.wait_for_timeout(300)
    elif current > target:
        dec_btn = page.locator(
            "[data-test='guestDecrease'], button[aria-label*='ecrease'], button[aria-label*='emove'], [class*='decrease' i]"
        ).first
        for _ in range(current - target):
            await dec_btn.click()
            await page.wait_for_timeout(300)

    final = await current_count()
    log(f"  Guest count set to: {final}")
    return final == target


async def navigate_to_month(page, year: int, month: int) -> None:
    """Advance/retreat the calendar until the target year-month is visible."""
    for _ in range(24):  # guard against infinite loop
        # Read current month label
        label_sel = "[class*='CalendarMonth' i], [class*='month-label' i], [class*='monthYear' i], header time"
        label_el = page.locator(label_sel).first
        if await label_el.count() > 0:
            txt = await label_el.inner_text()
        else:
            # Try to read from the page title/header text near calendar
            txt = await page.evaluate("""
                () => {
                    const cal = document.querySelector('[class*="calendar" i], [class*="Calendar"]');
                    if (!cal) return '';
                    const header = cal.querySelector('h1,h2,h3,h4,button,[class*="header"],[class*="month"]');
                    return header ? header.innerText : '';
                }
            """)

        # Parse month/year from text (handles "April 2026", "2026年4月", etc.)
        found_year = found_month = None
        import re
        m = re.search(r'(\d{4})', txt)
        if m:
            found_year = int(m.group(1))
        months_en = ["jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"]
        txt_lower = txt.lower()
        for i, mn in enumerate(months_en, 1):
            if mn in txt_lower:
                found_month = i
                break
        # Japanese months: 数字月
        mj = re.search(r'(\d{1,2})月', txt)
        if mj:
            found_month = int(mj.group(1))

        if found_year == year and found_month == month:
            return  # already on correct month

        # Decide direction
        if found_year is not None and found_month is not None:
            target_total = year * 12 + month
            current_total = found_year * 12 + found_month
            if target_total > current_total:
                btn = page.locator(
                    "button[aria-label*='next' i], [class*='CalendarNext' i], [class*='nextMonth' i], [class*='next-month' i]"
                ).first
            else:
                btn = page.locator(
                    "button[aria-label*='prev' i], [class*='CalendarPrev' i], [class*='prevMonth' i], [class*='prev-month' i]"
                ).first
            if await btn.count() > 0:
                await btn.click()
                await page.wait_for_timeout(600)
            else:
                log("  Warning: calendar navigation button not found")
                return
        else:
            # Can't determine current month, just try next
            btn = page.locator("button[aria-label*='next' i], [class*='next' i]").first
            if await btn.count() > 0:
                await btn.click()
                await page.wait_for_timeout(600)
            else:
                return


async def get_time_slots(page) -> list[str]:
    """After clicking a date, return all visible available time slot labels."""
    await page.wait_for_timeout(1000)

    slot_sel = (
        "[class*='TimeSlot' i]:not([class*='disabled' i]):not([class*='unavailable' i]),"
        "[class*='timeslot' i]:not([class*='disabled' i]):not([class*='unavailable' i]),"
        "[class*='time-slot' i]:not([class*='disabled' i]),"
        "[data-test*='slot']:not([disabled]),"
        "button[class*='slot' i]:not([disabled])"
    )
    slots = page.locator(slot_sel)
    count = await slots.count()
    if count == 0:
        return []

    times = []
    for i in range(count):
        try:
            txt = (await slots.nth(i).inner_text()).strip()
            if txt:
                times.append(txt)
        except Exception:
            pass
    return times


async def check_date_availability(page, date_str: str) -> list[str]:
    """Click the given date in the calendar and return available time slots."""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    year, month, day = dt.year, dt.month, dt.day

    await navigate_to_month(page, year, month)
    await page.wait_for_timeout(500)

    # Find the day cell — try data-date attribute first, then aria-label, then text
    day_candidates = [
        f"[data-date='{date_str}']",
        f"[data-date='{date_str}']:not([class*='disabled' i])",
        f"[aria-label*='{day}']:not([disabled]):not([class*='disabled' i])",
        f"td[data-day='{day}']",
    ]

    clicked = False
    for sel in day_candidates:
        el = page.locator(sel).first
        if await el.count() > 0:
            cls = await el.get_attribute("class") or ""
            if any(x in cls.lower() for x in ["disabled", "unavailable", "past", "closed"]):
                log(f"  {date_str}: date cell appears disabled")
                return []
            try:
                await el.click()
                clicked = True
                break
            except Exception:
                pass

    if not clicked:
        # Fallback: find by day number in calendar grid
        cal_cells = page.locator(
            "[class*='CalendarDay' i]:not([class*='disabled' i]):not([class*='unavailable' i])"
        )
        cell_count = await cal_cells.count()
        for i in range(cell_count):
            cell = cal_cells.nth(i)
            txt = (await cell.inner_text()).strip()
            if txt == str(day) or txt.startswith(str(day)):
                try:
                    await cell.click()
                    clicked = True
                    break
                except Exception:
                    pass

    if not clicked:
        log(f"  {date_str}: could not click date cell")
        return []

    slots = await get_time_slots(page)
    return slots


async def run_check(party_size: int, dates: list[str], headless: bool) -> dict[str, list[str]]:
    """
    Launch a browser, navigate to the reservation page, and return a dict of
    {date: [time_slot, ...]} for any dates that have available slots.
    """
    results: dict[str, list[str]] = {}

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            locale="en-US",
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()

        try:
            log(f"Loading {RESTAURANT_URL} ...")
            await page.goto(RESTAURANT_URL, wait_until="domcontentloaded", timeout=30_000)
            await page.wait_for_timeout(3000)

            # Dismiss any cookie/consent dialogs
            for dismiss_sel in [
                "button[id*='accept' i]", "button[class*='accept' i]",
                "button[aria-label*='accept' i]", "[class*='CookieConsent' i] button",
            ]:
                btn = page.locator(dismiss_sel).first
                if await btn.count() > 0:
                    try:
                        await btn.click()
                        await page.wait_for_timeout(500)
                    except Exception:
                        pass

            # Set party size
            await set_party_size(page, party_size)
            await page.wait_for_timeout(1000)

            # "Continue" past the party-size step if there's a separate button
            continue_btn = page.locator(
                "button[data-test='partyContinue'], "
                "button[class*='continue' i]:visible, "
                "button[type='submit']:visible"
            ).first
            if await continue_btn.count() > 0:
                try:
                    await continue_btn.click()
                    await page.wait_for_timeout(1500)
                except Exception:
                    pass

            # Wait for a calendar to appear
            cal_present = False
            for cal_sel in ["[class*='Calendar' i]", "[class*='calendar' i]", "[role='grid']", "table"]:
                if await page.locator(cal_sel).count() > 0:
                    cal_present = True
                    break
            if not cal_present:
                log("Warning: no calendar detected — page structure may have changed")

            # Check each requested date
            for date_str in dates:
                log(f"Checking {date_str}...")
                try:
                    slots = await check_date_availability(page, date_str)
                    if slots:
                        log(f"  {date_str}: AVAILABLE — {slots}")
                        results[date_str] = slots
                    else:
                        log(f"  {date_str}: no available slots")
                except PlaywrightTimeout:
                    log(f"  {date_str}: timeout while checking")
                except Exception as exc:
                    log(f"  {date_str}: error — {exc}")

        except PlaywrightTimeout:
            log("ERROR: Page load timed out")
        except Exception as exc:
            log(f"ERROR: {exc}")
        finally:
            await browser.close()

    return results


# ─────────────────────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check reservation availability for Yoridocoro on TableCheck."
    )
    parser.add_argument(
        "--party", "-p",
        type=int,
        default=DEFAULT_PARTY_SIZE,
        metavar="N",
        help=f"Number of guests (default: {DEFAULT_PARTY_SIZE})",
    )
    parser.add_argument(
        "--dates", "-d",
        nargs="+",
        metavar="YYYY-MM-DD",
        default=None,
        help="Specific dates to check (default: next 14 days)",
    )
    parser.add_argument(
        "--interval", "-i",
        type=int,
        default=DEFAULT_INTERVAL,
        metavar="SECONDS",
        help=f"Seconds between checks (default: {DEFAULT_INTERVAL}). Use 0 to run once.",
    )
    parser.add_argument(
        "--headless",
        type=lambda x: x.lower() not in ("false", "0", "no"),
        default=DEFAULT_HEADLESS,
        metavar="BOOL",
        help="Run browser headlessly — pass 'false' to show window (default: true)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    dates = args.dates or DEFAULT_DATES

    # Validate date format
    valid_dates = []
    for d in dates:
        try:
            datetime.strptime(d, "%Y-%m-%d")
            valid_dates.append(d)
        except ValueError:
            log(f"Skipping invalid date '{d}' — expected YYYY-MM-DD")
    if not valid_dates:
        log("No valid dates to check. Exiting.")
        sys.exit(1)

    log(f"Restaurant : Yoridocoro (TableCheck)")
    log(f"Party size : {args.party}")
    log(f"Dates      : {', '.join(valid_dates)}")
    log(f"Interval   : {'once' if args.interval == 0 else f'every {args.interval}s'}")
    log(f"Headless   : {args.headless}")
    print()

    round_num = 0
    while True:
        round_num += 1
        log(f"─── Round {round_num} ───────────────────────────────────")
        results = asyncio.run(run_check(args.party, valid_dates, args.headless))

        if results:
            lines = [f"{date}: {', '.join(times)}" for date, times in results.items()]
            alert("\n  ".join(lines))
        else:
            log("No availability found this round.")

        if args.interval == 0:
            break

        log(f"Next check in {args.interval}s. Press Ctrl+C to stop.\n")
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            log("Stopped by user.")
            break


if __name__ == "__main__":
    main()
