"""NCLTT (National Company Law Tribunal Tracker) - local backend.

Polls the NCLAT live display board every 30 seconds, tracks the items you are
waiting for, and raises an alarm (Windows notification + repeating sound +
in-app banner) when a court reaches your chosen item number.

Run with:  pythonw NCLTT.pyw   (or: python ncltt.py)
Packaged as a single Windows .exe with build_exe.bat (no Python needed to run it).
"""

import concurrent.futures
import hashlib
import html
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape as xml_escape

try:
    import winsound
except ImportError:  # not on Windows
    winsound = None

VERSION = "1.19"
FROZEN = getattr(sys, "frozen", False)
STARTED = time.time()  # the window shows its loading screen only just after the app starts
# A dev build (NCLTT-dev.exe, or run from source) gets its own name, data, port and notification identity,
# so it can run beside the real NCLTT without touching its reminders.
DEV = not FROZEN or "-dev" in os.path.basename(sys.executable).lower()
APP_NAME = "NCLTT-dev" if DEV else "NCLTT"
OLD_NAME = "NCLAT Item Watcher"  # the app's name before v1.13

# Files bundled inside the .exe (ui.html) live in a temp folder at run time.
RES_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
# Reminders/settings must survive restarts and upgrades of the .exe, so the
# packaged app keeps them in the user's AppData; the script keeps them beside it.
if FROZEN:
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP_NAME)
    _old = os.path.join(os.path.dirname(DATA_DIR), OLD_NAME)
    if not DEV and not os.path.exists(DATA_DIR) and os.path.isdir(_old):
        import shutil  # first run after the rename: bring the reminders and settings across
        shutil.copytree(_old, DATA_DIR, ignore=shutil.ignore_patterns("port.txt"))
else:
    DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
os.makedirs(DATA_DIR, exist_ok=True)

WATCHES_FILE = os.path.join(DATA_DIR, "watches.json")
COURTS_FILE = os.path.join(DATA_DIR, "courts_cache.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
PORT_FILE = os.path.join(DATA_DIR, "port.txt")
LOG_FILE = os.path.join(DATA_DIR, "log.txt")
TRACK_FILE = os.path.join(DATA_DIR, "timeline.json")
NCLT_COURTS_FILE = os.path.join(DATA_DIR, "nclt_courts.json")
NCLT_LISTS_FILE = os.path.join(DATA_DIR, "nclt_lists.json")  # today's NCLT cause-list results, so a restart has them at once
NCLT_SWEEP_EVERY = 300  # every NCLT bench's board and lists, so any bench can say which courts it can follow
IST = timezone(timedelta(hours=5, minutes=30))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

# Defaults. If NCLAT ever moves its board, these can be changed in
# %LOCALAPPDATA%\NCLTT\settings.json without rebuilding the app.
DEFAULT_SETTINGS = {
    "board_page_url": "https://nclat.nic.in/display-board/",
    "board_json_url": "https://nclat.nic.in/display-board/user-display-board/get-list",
    "court_details_url": "https://nclat.nic.in/display-board/details/{cid}",
    "check_every_seconds": 30,
    "court_list_every_seconds": 180,
    "court_starts_at": "10:30",
    "lunch_break": "13:00-14:00",
    "court_ends_at": "16:30",
    "port": 8775 if DEV else 8765,
    "settings_version": 3,
}


def load_settings():
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        user = {}
    if int(user.get("settings_version") or 1) < 2:
        # v1.1 wrote the old 60s default into the file; move it to the new 30s default.
        if user.get("check_every_seconds") == 60:
            user.pop("check_every_seconds")
        user["settings_version"] = 2
    if int(user.get("settings_version") or 1) < 3:
        # Older versions saved a 1:30-2:30 lunch into the file; the default is now 1-2 pm.
        if user.get("lunch_break") == "13:30-14:30":
            user.pop("lunch_break")
        user["settings_version"] = 3
    merged = {**DEFAULT_SETTINGS, **{k: v for k, v in user.items() if k in DEFAULT_SETTINGS and v}}
    if user != merged:  # write back so every key is visible and editable
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(merged, f, indent=2)
        except OSError:
            pass
    return merged


SETTINGS = load_settings()
PAGE_URL = SETTINGS["board_page_url"]
LIST_URL = SETTINGS["board_json_url"]
DETAILS_URL = SETTINGS["court_details_url"]
CHECK_EVERY = max(15, int(SETTINGS["check_every_seconds"]))
PORT = int(SETTINGS["port"])
LIST_EVERY = max(60, int(SETTINGS["court_list_every_seconds"]))


def _hm(text, default):
    try:
        h, m = str(text).strip().split(":")
        return int(h), int(m)
    except Exception:
        return default


COURT_START = _hm(SETTINGS["court_starts_at"], (10, 30))
COURT_END = _hm(SETTINGS["court_ends_at"], (16, 30))
try:
    _l1, _l2 = str(SETTINGS["lunch_break"]).split("-")
    LUNCH = (_hm(_l1, (13, 0)), _hm(_l2, (14, 0)))
except Exception:
    LUNCH = ((13, 0), (14, 0))


def _strict_hm(text, what):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError(f"Enter a valid time for {what}.")
    return int(m.group(1)), int(m.group(2))


def set_timings(data):
    """Change court hours / lunch from the app's Court timings tab, and save them."""
    global COURT_START, COURT_END, LUNCH
    if data.get("reset"):
        data = {"court_start": DEFAULT_SETTINGS["court_starts_at"], "court_end": DEFAULT_SETTINGS["court_ends_at"],
                "lunch_start": DEFAULT_SETTINGS["lunch_break"].split("-")[0],
                "lunch_end": DEFAULT_SETTINGS["lunch_break"].split("-")[1]}
    s = _strict_hm(data.get("court_start"), "when the court starts")
    e = _strict_hm(data.get("court_end"), "when the court rises")
    l0 = _strict_hm(data.get("lunch_start"), "the start of lunch")
    l1 = _strict_hm(data.get("lunch_end"), "the end of lunch")
    if not s < e:
        raise ValueError("The court must start before it rises.")
    if not l0 < l1:
        raise ValueError("Lunch must start before it ends.")
    if not (s <= l0 and l1 <= e):
        raise ValueError("Lunch must fall within court hours.")
    COURT_START, COURT_END, LUNCH = s, e, (l0, l1)
    SETTINGS["court_starts_at"] = "%02d:%02d" % s
    SETTINGS["court_ends_at"] = "%02d:%02d" % e
    SETTINGS["lunch_break"] = "%02d:%02d-%02d:%02d" % (l0 + l1)
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, indent=2)
    except OSError as err:
        log(f"saving settings failed: {err!r}")
    log(f"court timings set: {SETTINGS['court_starts_at']}-{SETTINGS['court_ends_at']}, lunch {SETTINGS['lunch_break']}")


def log(msg):
    line = f"[{datetime.now(IST):%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if sys.stdout:
        try:
            print(line, flush=True)
        except Exception:
            pass


def now_ist():
    return datetime.now(IST)


def today_ist():
    return now_ist().strftime("%Y-%m-%d")


def item_value(label):
    """Leading number of an item label: '06 to 06.1' -> 6, '09-9.2' -> 9, '01S' -> 1."""
    if label is None:
        return None
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(label))
    return float(m.group(1)) if m else None


def fmt_num(v):
    if v is None:
        return None
    return str(int(v)) if float(v).is_integer() else str(v)


def roman_fix(name):
    # 'COURT  III' -> 'Court III'; keep roman numerals upper-case
    words = re.sub(r"\s+", " ", (name or "").strip()).split(" ")
    out = []
    for w in words:
        if re.fullmatch(r"[IVXLC]+", w):
            out.append(w)
        else:
            out.append(w.capitalize())
    return " ".join(out)


def http_get(url, timeout=20, tries=2):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(2)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Board parsing
# --------------------------------------------------------------------------

def parse_board(payload, today):
    """Return {cid: court dict} from the get-list JSON."""
    courts = {}
    for row in payload.get("data", {}).get("cases", []) or []:
        cid = row.get("cid")
        if cid is None:
            continue
        cid = str(cid)
        c = courts.setdefault(cid, {
            "cid": cid,
            "name": roman_fix(row.get("court_name")),
            "bench": (row.get("bench_name") or "").strip(),
            "in_session": False,
            "current": None,
            "current_label": None,
            "case": None,
            "title": None,
            "category": None,
        })
        if not row.get("item_number") or str(row.get("status_id")) != "2":
            continue
        if row.get("created_date") and row.get("created_date") != today:
            continue  # stale row from an earlier day
        v = item_value(row["item_number"])
        if v is None:
            continue
        if c["current"] is None or v > c["current"]:
            c["in_session"] = True
            c["current"] = v
            c["current_label"] = str(row["item_number"]).strip()
            case = row.get("case_number")
            c["case"] = f"{case}/{row.get('case_year')}/{row.get('case_type')}" if case else None
            c["title"] = (row.get("case_title") or "").strip() or None
            c["category"] = row.get("category")
    return courts


def parse_board_page(page, today=None):
    """Backup source: the server-rendered table on the public display-board page.

    Used when the JSON feed fails or changes shape. Each row links to
    details/<cid>, and its cells are: SN, 'COURT II (Principal Bench)',
    item (or 'Not In Session'), case, cause title.
    """
    courts = {}
    for tr in ROW_RE.findall(page):
        m = re.search(r"details/(\d+)", tr)
        if not m:
            continue
        cid = m.group(1)
        tds = [html.unescape(re.sub(r"<[^>]+>", "", t)).strip() for t in TD_RE.findall(tr)]
        court_cell = next((t for t in tds if re.search(r"\(.*bench.*\)", t, re.I)), None)
        if not court_cell:
            continue
        cm = re.match(r"(.*?)\s*\(([^)]*)\)\s*$", court_cell)
        name, bench = (cm.group(1), cm.group(2)) if cm else (court_cell, "")
        idx = tds.index(court_cell)
        rest = tds[idx + 1:]
        label = rest[0] if rest else ""
        v = item_value(label)
        c = {"cid": cid, "name": roman_fix(name), "bench": bench.strip(), "in_session": v is not None,
             "current": v, "current_label": label if v is not None else None,
             "case": rest[1] if v is not None and len(rest) > 1 else None,
             "title": rest[2] if v is not None and len(rest) > 2 else None, "category": None}
        old = courts.get(cid)
        if not old or (v is not None and (old["current"] is None or v > old["current"])):
            courts[cid] = c
    return courts


def fetch_board(today):
    """Live board from the JSON feed, falling back to the HTML page. Returns (courts, source)."""
    errors = []
    try:
        board = parse_board(json.loads(http_get(LIST_URL)), today)
        if board:
            return board, "live feed"
        errors.append("feed returned no courts")
    except Exception as e:
        errors.append(f"feed: {type(e).__name__}")
    try:
        board = parse_board_page(http_get(PAGE_URL), today)
        if board:
            return board, "board page"
        errors.append("page returned no courts")
    except Exception as e:
        errors.append(f"page: {type(e).__name__}")
    raise RuntimeError("; ".join(errors))


ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
TD_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)


COURT_CASES_URL = "https://nclat.nic.in/display-board/user-display-board/get-court-cases/{cid}"
LIST_SITTING = 45 * 60  # a matter finished on the court's own list this recently = still sitting (one hearing can run long)


def is_supp(label):
    """'08s', '04S-07S': an item of the supplementary list, numbered apart from the main list's 08."""
    return bool(re.search(r"\d\s*s\b", str(label or ""), re.I))


def parse_court_cases(text):
    """Rows of a court's own feed (what its details page shows), with 'at': when the row last changed."""
    d = json.loads(text)["data"]
    rows = []
    for r in (d.get("cases") or []) if isinstance(d, dict) else d:
        v = item_value(r.get("item_number"))
        if v is None:
            continue
        try:
            at = datetime.strptime(str(r.get("updated_at"))[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            at = None
        rows.append({"item": str(r["item_number"]).strip(), "value": v, "case": str(r.get("case_number") or ""),
                     "title": r.get("case_title") or "", "status": r.get("status") or "", "at": at})
    return rows


def court_list(cid):
    """A court's own list: its JSON feed (has times), else the details page."""
    try:
        rows = parse_court_cases(http_get(COURT_CASES_URL.format(cid=cid)))
        if rows:
            return rows
    except Exception as e:
        log(f"court feed {cid} failed, reading its page instead: {e!r}")
    return parse_details(http_get(DETAILS_URL.format(cid=cid)))


def list_heard_secs(rows, r):
    """How long a matter the list marks done was before the bench: since the matter finished before it.
    For courts that never show their item on the board (Chennai), this is the only evidence it was heard."""
    if not r or not r.get("at") or is_pending(r["status"]):
        return 0
    prev = max((x["at"] for x in rows if x is not r and x.get("at") and x["at"] <= r["at"] and not is_pending(x["status"])),
               default=None)
    return r["at"] - prev if prev is not None else 0


def parse_details(page):
    """Rows of the court's consolidated list: [{item, value, case, title, status}]."""
    rows = []
    for tr in ROW_RE.findall(page):
        tds = [html.unescape(re.sub(r"<[^>]+>", "", t)).strip() for t in TD_RE.findall(tr)]
        if len(tds) < 6:
            continue
        item, case, title, status = tds[2], tds[3], tds[4], tds[5]
        v = item_value(item)
        if v is None:
            continue
        rows.append({"item": item, "value": v, "case": case, "title": title, "status": status})
    return rows


NCLT_BOARD_URL = "https://nclt.gov.in/dBWeb/?locationCode={code}"


def nclt_court(code, no, b=None, order=None, entries=None):
    """One NCLT court as the app shows it. b: its board row if sitting; order: item -> place in its cause list."""
    v = item_value(b["label"]) if b else None
    return {"cid": f"nclt{code}-{no}", "forum": "nclt", "code": code, "no": no, "bench": f"NCLT {NCLT_BENCHES[code][0]}",
            "name": f"Court {ROMAN_OF.get(no, no)}", "in_session": bool(b and b["label"]),
            "current": (order.get(fmt_num(v)) if order else v) if v is not None else None,
            "current_label": b["label"] if b else None, "case": b["case"] if b else None,
            "title": b["title"] if b else None, "category": None,
            "mode": "list" if order else "board", "order": order, "entries": entries}


def nclt_listed(code, no):
    """Matters on a court's cause list today (True if its PDF can't be read; False if not listed or not known yet)."""
    got = CauseLists.nclt.get(code) or {}
    return len((got.get("lists") or {}).get(str(no)) or []) or no in (got.get("courts") or [])


def parse_nclt_board(page):
    """Courts sitting now on an NCLT bench's board: {court no: {label, case, title}}. Idle courts aren't listed."""
    out = {}
    for tr in ROW_RE.findall(page):
        tds = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<!--.*?-->", "", t)))).strip()
               for t in TD_RE.findall(tr)]
        if len(tds) >= 4 and tds[0]:
            no = court_no(tds[0].split()[0])
            if no:
                out[no] = {"label": tds[1], "case": tds[2], "title": tds[3]}
    return out


def find_item_status(rows, my_item):
    """Status of the row whose item range contains my_item (e.g. 42 in '42-43')."""
    best = None
    for r in rows:
        if is_supp(r["item"]):
            continue
        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", r["item"])]
        if not nums:
            continue
        lo, hi = nums[0], max(nums)
        if lo == my_item or (lo <= my_item <= hi and hi - lo < 50):
            best = r
            if lo == my_item:
                break
    return best


# --------------------------------------------------------------------------
# Cause lists (PDF): which case is which item
#
# Boards and court lists work in item numbers, and NCLAT's court list shows only
# the bare case number ("383", no year), so case 302 and item 302 get mixed up.
# The daily cause-list PDFs have the full case numbers in order.
# --------------------------------------------------------------------------

NCLAT_CAUSELIST_URL = "https://nclat.nic.in/cause-list"
CL_DIR = os.path.join(DATA_DIR, "causelists")
# 2558/ND/2026, 226/CHE/2022, 1096/(CHE)2026, 170(CHE)2024, 652/2026
# "2558/ND/2026", "489(MB)2024", "251/Chd/Hry/2026" (Chandigarh), "153/7/HDB/2021", "46/230/ 2026" (Hyderabad)
# and "105/241-242/ND/2017" (section between)
CASE_REF = re.compile(r"(?<!\d)(?<!\d\.)(\d{1,6})\s*(?:/\s*\d{1,3}(?:\(\d{1,2}\))?(?:\s*-\s*\d{1,3})?\s*(?=/\s*(?:[A-Z]|(?:19|20)\d{2}(?!\d))))?(?:(?:/\s*\(?[A-Z][A-Z&]{1,3}\)?\s*){1,2}/?|/?\s*\([A-Z]{2,4}\)\s*/?|/)"
                      r"\s*((?:19|20)\d{2})(?!\d)", re.I)
IA_RE = re.compile(r"\bI\.?\s?A\b", re.I)
APP_RE = re.compile(r"(?:I\.?\s?A|C\.?\s?A|M\.?\s?A)\b(?!\.?\s?\(\s?CAA)", re.I)  # an application, not "CA (CAA)"


def case_refs(text):
    """Case numbers in text, in order: [{num, year, ia, text}]. 'ia' marks an application number."""
    out, prev = [], 0
    for m in CASE_REF.finditer(text):
        lead = text[prev:m.start()]
        label = re.sub(r"\s+", " ", lead[-45:] + m.group(0)).strip()
        out.append({"num": int(m.group(1)), "year": int(m.group(2)), "ia": bool(IA_RE.search(lead)),
                    "text": re.sub(r"^(?:\d{1,4}\.?\s+)?(?:In|in)?\s*", "", label)})
        prev = m.end()
    return out


def parse_case_query(text):
    """What the user typed as a case number -> (num, year, is_ia), or None."""
    text = str(text or "")
    refs = case_refs(text)
    if refs:
        return refs[0]["num"], refs[0]["year"], bool(IA_RE.search(text))
    nums = re.findall(r"\d+", text)  # e.g. "302 of 2024"
    years = [x for x in nums if re.fullmatch(r"(?:19|20)\d{2}", x)]
    rest = [x for x in nums if x != (years[-1] if years else None)]
    if years and rest:
        return int(rest[0]), int(years[-1]), bool(IA_RE.search(text))
    return None


def nclat_entries(text):
    """Items of an NCLAT cause list: [{item, refs}] from '1. COMPANY APPEAL(AT) No. 2558/ND/2026 ...'."""
    starts = list(re.finditer(r"(?m)^\s*(\d{1,3})\.\s", text))
    out = []
    for i, m in enumerate(starts):
        block = text[m.end(): starts[i + 1].start() if i + 1 < len(starts) else len(text)]
        refs = case_refs(block)
        if refs:  # numbered notes at the top have no case number
            out.append({"item": int(m.group(1)), "refs": refs})
    return out


def nclat_court_of(text):
    """(bench, court name as on the board) from a cause list's header."""
    head = re.sub(r"\s+", " ", text[:700]).upper()
    if "CHENNAI" in head:
        return "Chennai Bench", "Court I"
    if "COURT OF CHAIRPERSON" in head:
        return "Principal Bench", "Chairperson Court"
    if "COURT OF REGISTRAR" in head:
        return "Principal Bench", "Registrar Court"
    m = re.search(r"\bCOURT[- ]?(?:NO\.?\s*)?([IVX]{1,4})\b", head)
    return ("Principal Bench", "Court " + m.group(1)) if m else (None, None)


# An item number at the margin: "102." (Mumbai), or "1  CP (IB)" / "3 CP (CAA)" (Hyderabad: no dot, a case type after)
SERIAL = re.compile(r"\s{0,6}(\d{1,4})(?:\.(?:\s{2,}|\s*$)|\s+(?=C\.?\s?P\b|C\.?\s?P\s?\(|C\.?\s?A\s?\(\s?CAA|Company\b|Cont\b|Appeal\b))")
# (not "12   IA-857" or "14   CA(Appeal)-": Delhi III numbers its applications at the margin too)


def case_col(line, start=0):
    """The case-number column: a line's first text from start, up to a wide gap, if it begins near the margin."""
    m = re.compile(r"\s*(\S+(?:\s{1,2}\S+)*)").match(line, start)
    return m.group(1) if m and m.start(1) < 24 else ""


def others(refs, main):
    """refs other than the main case numbers, marked as applications under the matter."""
    seen = {(r["num"], r["year"]) for r in main}
    return [dict(r, ia=True) for r in refs if (r["num"], r["year"]) not in seen]


def nclt_entries(text):
    """Matters of an NCLT cause list (pypdf layout text), in hearing order: [{item, refs}].
    NCLT numbers items in series (1, 2, 101, 201, 301...), so the order, not the number, says how far away a matter is.
    A case number near the left margin starts a matter; indented ones and IA-only lines are listed under it.
    Lists don't always run in numeric order (Delhi Court II: 202, 301-307, 203...), so keep the order as printed."""
    out, own_line, above, app_above = [], False, "", False
    for i, line in enumerate(text.splitlines()):
        refs = case_refs(line)
        was_app, app_above = app_above, False
        s = SERIAL.match(line)
        if s:  # an item number at the margin
            num, head = int(s.group(1)), case_refs(case_col(line, s.end()))
            if not head and out and out[-1]["item"] is None and i - out[-1]["line"] <= 6:
                out[-1]["item"] = num  # Mumbai Court V centres the number in its row, below the case number
                out[-1]["refs"] += [dict(r, ia=True) for r in refs]
            elif head:
                out.append({"item": num, "refs": head + others(refs, head), "line": i})
            else:  # case number on the next lines, maybe wrapped: "C.P." / "(IB)/197(MB)2018", "CP No. 231/241-" / "242/JPR/2019"
                out.append({"item": num, "refs": [dict(r, ia=True) for r in refs], "line": i, "buf": case_col(line, s.end())})
            continue
        e = out[-1] if out else None
        if e and "buf" in e:
            # stop at the next numbered row (not a wrapped year's last digit: "IB/96/10/202" / "6")
            if i - e["line"] <= 6 and not re.match(r"\s{0,6}\d{1,4}\.?\s{1,20}\S", line):
                e["buf"] += case_col(line)
                got = case_refs(e["buf"])
                if got:
                    del e["buf"]
                    e["refs"] = got + e["refs"] + others(refs, got)
                    own_line = True  # this list numbers matters that way, so unnumbered case lines are IAs
                else:
                    e["refs"] += [dict(r, ia=True) for r in refs]  # other columns: applications under it
                continue
            del e["buf"]  # no case number turned up (numbered notes at the top, or an IA-only row)
        mid = re.match(r"\s{0,6}(\d{1,4})\s{2,}", line)
        if mid and not case_refs(case_col(line, mid.end())) and not APP_RE.match(line[mid.end():].lstrip()) \
                and out and out[-1]["item"] is None and i - out[-1]["line"] <= 3:  # "7   IA(Appeal)-": an application's number
            # Kolkata II, Ahmedabad II: the number on the line below its case number ("C.P. (IB)/46(KB)2025" / "207  IBC...")
            out[-1]["item"] = int(mid.group(1))
            out[-1]["refs"] += [dict(r, ia=True) for r in refs]
            continue
        if mid and not refs and case_refs(above + case_col(line, mid.end())):
            # Ahmedabad: the number sits mid-row, inside a wrapped case number: "C.P.(CAA)/46(A" / "301   HM)2026"
            got = case_refs(above + case_col(line, mid.end()))
            out.append({"item": int(mid.group(1)), "refs": got + others(case_refs(line[mid.end():]), got), "line": i})
            above = ""
            continue
        app_above = not refs and bool(APP_RE.match(line[mid.end() if mid else 0:].lstrip()))
        above = case_col(line) if not refs else ""
        if not refs:
            continue
        if was_app:  # "6   IA (Appeal) -" / "16/2026": an application's number, under the matter above
            refs = [dict(r, ia=True) for r in refs]
        col = CASE_REF.search(line).start()
        m = re.match(r"\s*(\d{1,4})\.?\s{2,}", line)  # serial number in the S.No column, if on this line
        same = int(m.group(1)) if m and m.end() <= col else None
        if own_line and same is not None and m.start(1) <= 6 and col <= 40:  # indented "1." is an IA under the matter
            out.append({"item": same, "refs": refs, "line": i})
        elif col <= 40 and not own_line and not (out and all(r["ia"] for r in refs)):  # numbered IA lines belong to the matter above
            out.append({"item": same, "refs": refs, "line": i})
        elif out:
            out[-1]["refs"] += [dict(r, ia=True) for r in refs]
    # A serial printed on another line (pypdf layout) is the one just before the next matter's.
    # Series start at x01, so x00 means it's not a matter (e.g. a stray diary number).
    for i, e in enumerate(out[:-1]):
        nxt, prev = out[i + 1]["item"], out[i - 1]["item"] if i else 0
        if e["item"] is None and nxt and nxt - 1 > (prev or 0) and (nxt - 1) % 100:
            e["item"] = nxt - 1
    merged = []
    for e in out:
        if e["item"] is None or not e["refs"]:
            continue
        if merged and merged[-1]["item"] == e["item"]:  # Kolkata repeats a row per application: one matter
            merged[-1]["refs"] += others(e["refs"], merged[-1]["refs"])
        else:
            merged.append({"item": e["item"], "refs": e["refs"]})
    return merged


def list_ok(entries):
    """NCLT PDFs vary by bench; trust a parsed list only if it looks sane. A wrong item-to-case link is worse than none."""
    items = [e["item"] for e in entries]
    # Items missing inside a series (101..109 without 104) get reminders refused, so only a few may be missing
    series = {}
    for it in items:
        series.setdefault(it // 100, []).append(it)
    missing = sum(max(v) - min(v) + 1 - len(set(v)) for v in series.values())
    return len(items) >= 3 and len(set(items)) == len(items) and sum(b < a for a, b in zip(items, items[1:])) <= 2 \
        and missing <= max(2, len(items) // 10)


def case_name(title, limit=45):
    """'DALHOUSIE HOLDINGS LTD    VS DCM SHRIRAM LIMITED' -> 'DALHOUSIE HOLDINGS LTD v. DCM SHRIRAM LIMITED'.
    Pop-ups name matters by parties, not case number."""
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    parts = re.split(r"\s+(?:vs?\.?|v/s\.?|versus)\s+", t, maxsplit=1, flags=re.I)
    cut = [x if len(x) <= limit else x[:limit - 1].rstrip(" ,&") + "\u2026" for x in (p.strip() for p in parts) if x]
    return " v. ".join(cut)


def main_ref(entry):
    return next((r for r in entry["refs"] if not r["ia"]), entry["refs"][0])


def match_case(entries, query):
    """Entries whose case numbers include the query. A main-case match beats an IA match."""
    num, year, ia = query
    hits = [e for e in entries if any(r["num"] == num and r["year"] == year for r in e["refs"])]
    if len(hits) > 1:
        same = [e for e in hits if any(r["num"] == num and r["year"] == year and r["ia"] == ia for r in e["refs"])]
        hits = same or hits
    return hits


def pdf_text(data, layout=False):
    import io
    import pypdf  # bundled into the exe by build_exe.bat
    mode = {"extraction_mode": "layout"} if layout else {}
    return "\n".join((p.extract_text(**mode) or "") for p in pypdf.PdfReader(io.BytesIO(data)).pages)


NCLT_BENCHES = {  # board location code -> (name as the NCLT site writes it, site slug)
    "1": ("New Delhi", "new-delhi-bench"), "2": ("Amaravati", "amaravati-bench"), "3": ("Allahabad", "allahabad-bench"),
    "4": ("Ahmedabad", "ahmedabad-bench"), "5": ("Chennai", "chennai-bench"), "6": ("Mumbai", "mumbai-benchs"),
    "7": ("Chandigarh", "chandigarh-bench"), "8": ("Bengaluru", "bengaluru-bench"), "9": ("Jaipur", "jaipur-bench"),
    "10": ("Hyderabad", "hyderabad-bench"), "13": ("Cuttack", "cuttack-bench"), "14": ("Guwahati", "guwahati-bench"),
    "15": ("Kochi", "kochi-bench"), "16": ("Kolkata", "kolkata-bench"), "17": ("Indore", "indore-bench")}
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}
ROMAN_OF = {v: k for k, v in ROMAN.items()}


def court_no(text):
    """'Mumbai Bench Court-IV', 'Court No. -II', 'Court Hall No-2', '3' -> 4, 2, 2, 3 (None if no court number)."""
    m = re.search(r"(?:court|hall)[\s.\-:]*(?:hall)?[\s.\-:]*(?:no)?[\s.\-:]*([IVX]{1,4}|\d{1,2})\b", str(text), re.I) \
        or re.fullmatch(r"\s*([IVX]{1,4}|\d{1,2})\s*", str(text), re.I)
    if not m:
        return None
    v = m.group(1).upper()
    return ROMAN.get(v) or (int(v) if v.isdigit() else None)


class CauseLists:
    """Today's cause lists, fetched in the background and cached on disk per day."""
    lock = threading.Lock()
    save_lock = threading.Lock()
    day = None
    nclat = {}  # "bench|court" -> [entries], sorted by item
    fetched = 0.0

    @classmethod
    def _parsed(cls, url, day, parse, layout=False):
        """Parse result for one PDF, cached as JSON so each PDF is downloaded once."""
        folder = os.path.join(CL_DIR, day)
        os.makedirs(folder, exist_ok=True)
        # NCLAT and NCLT Bengaluru both publish "18.12.2026.pdf": the URL hash keeps their caches apart
        tag = hashlib.sha1(url.encode()).hexdigest()[:8]
        path = os.path.join(folder, re.sub(r"[^\w.-]", "_", url.split("/")[-1]) + f".{tag}.v3.json")  # bump when parsing changes
        cached = load_json(path, None)
        if cached is not None:
            return cached
        raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60).read()
        result = parse(pdf_text(raw, layout))
        save_json(path, result)
        return result

    @classmethod
    def refresh(cls, day, force=False):
        """Fetch today's NCLAT cause lists (every 30 min: supplementary lists appear later)."""
        if not force and cls.day == day and time.time() - cls.fetched < 1800:
            return
        if not cls.lock.acquire(blocking=False):
            return  # another thread is already fetching
        try:
            d = datetime.strptime(day, "%Y-%m-%d")
            stamp = d.strftime("%d.%m.%Y")
            page = http_get(NCLAT_CAUSELIST_URL)
            links = sorted(set(re.findall(r'href="([^"]*%s[^"]*\.pdf)"' % re.escape(stamp), page, re.I)),
                           key=lambda u: ("supp" in u.lower(), u))  # main lists before supplementary ones
            lists = {}
            for link in links:
                url = urllib.parse.urljoin(NCLAT_CAUSELIST_URL, link)
                try:
                    got = cls._parsed(url, day, lambda t: {"court": nclat_court_of(t), "entries": nclat_entries(t)})
                except Exception as e:
                    log(f"cause list {url} failed: {e!r}")
                    continue
                bench, court = got["court"]
                if not court or not got["entries"]:
                    continue
                supp = "supp" in url.lower()  # supplementary lists restart at 1; the board shows them as 01S
                have = lists.setdefault(f"{bench}|{court}", {})
                for e in got["entries"]:
                    have.setdefault((supp, e["item"]), {**e, "supp": supp})
            cls.nclat = {k: [v[i] for i in sorted(v)] for k, v in lists.items()}
            cls.day, cls.fetched = day, time.time()
            log(f"cause lists for {stamp}: " + ", ".join(f"{k.split('|')[1]} ({len(v)})" for k, v in cls.nclat.items()))
        except Exception as e:
            log(f"cause lists failed: {e!r}")
            cls.day, cls.fetched = day, time.time() - 1500  # try again in 5 minutes
        finally:
            cls.lock.release()

    @classmethod
    def for_court(cls, court):
        """Entries for a court dict, or None if its list isn't available."""
        if court.get("forum") == "nclt":
            return (cls.nclt.get(court.get("code")) or {}).get("lists", {}).get(str(court.get("no")))
        return cls.nclat.get(f"{court.get('bench')}|{court.get('name')}")

    nclt = {}  # bench code -> {"day", "fetched", "lists": {court no: entries}}
    misread = set()  # (day, bench code, court no) whose list disagreed with the board
    on_update = None  # called after a bench's lists arrive

    known = {}  # bench code -> court numbers seen on its cause-list page (any day; courts rarely change)
    prefetched = None  # day every bench's courts were last looked up

    @classmethod
    def bench_rows(cls, code, day):
        """[(court no, PDF url)] from a bench's cause-list page for the day. Network; no PDFs downloaded."""
        name, slug = NCLT_BENCHES[code]
        out = []
        for page in range(10):  # the New Delhi page lists every bench, 10 rows a page
            html_ = http_get(f"https://nclt.gov.in/{slug}/cause-list?field_cause_date_value={day}"
                             f"&field_cause_date_value_1={day}&page={page}")
            rows = re.findall(r"(?s)<tr[^>]*>(.*?)</tr>", html_)[1:]
            for r in rows:
                cells = [html.unescape(re.sub(r"<[^>]+>", " ", c)) for c in re.findall(r"(?s)<td[^>]*>(.*?)</td>", r)]
                link = re.search(r'href="([^"]+\.pdf)"', r, re.I)
                no = court_no(cells[0] if cells else "")
                where = cells[0].strip().lower() if cells else ""
                if link and no and (where.startswith(name.lower()) or (code == "1" and where.startswith("principal"))):
                    out.append((no, urllib.parse.urljoin("https://nclt.gov.in/", link.group(1))))
            if len(rows) < 10:
                return out
        return out

    @classmethod
    def note_courts(cls, code, nos):
        if nos and sorted(set(nos) | set(cls.known.get(code, []))) != cls.known.get(code):
            cls.known[code] = sorted(set(nos) | set(cls.known.get(code, [])))
            save_json(NCLT_COURTS_FILE, cls.known)

    @classmethod
    def prefetch_courts(cls, day):
        """Once a day, learn every bench's courts (one cause-list page each), so any bench shows at once."""
        if cls.prefetched == day:
            return
        cls.prefetched = day
        for code in NCLT_BENCHES:
            try:
                cls.note_courts(code, [no for no, _ in cls.bench_rows(code, day)])
            except Exception as e:
                log(f"NCLT {NCLT_BENCHES[code][0]} courts lookup failed: {e!r}")
        log("NCLT courts cached: " + ", ".join(f"{NCLT_BENCHES[c][0]} {len(v)}" for c, v in sorted(cls.known.items(), key=lambda x: int(x[0]))))

    @classmethod
    def refresh_nclt(cls, code, day):
        """Fetch one NCLT bench's cause lists for the day (every 30 min). Safe to call from any thread."""
        have = cls.nclt.get(code) or {}
        if have.get("day") == day and time.time() - have.get("fetched", 0) < 1800:
            return
        if have.get("day") != day:
            have = {}  # yesterday's lists don't apply
        cls.nclt[code] = {**have, "day": day, "fetched": time.time()}  # claim it so other threads skip
        name = NCLT_BENCHES[code][0]
        lists = {}
        try:
            rows = cls.bench_rows(code, day)
            seen = {no for no, _ in rows}  # a court sits today even if its PDF can't be read
            cls.nclt[code]["courts"] = sorted(seen)
            cls.note_courts(code, seen)
            if cls.on_update:
                cls.on_update()  # courts can show now; their order follows once the PDFs are read
            for no, url in rows:
                if re.search(r"supp", url, re.I):
                    continue  # shortcut: supplementary lists skipped; add them if boards show their items
                try:
                    got = cls._parsed(url, day, lambda t: nclt_entries(t), layout=True)
                except Exception as e:
                    log(f"NCLT cause list {url} failed: {e!r}")
                    continue
                if list_ok(got):
                    lists.setdefault(str(no), []).extend(got)  # a court's second list (e.g. Special Bench) follows
                else:
                    log(f"NCLT cause list not readable reliably, using item numbers: {url}")
            cls.nclt[code] = {"day": day, "fetched": time.time(), "courts": sorted(seen),
                              "lists": {k: v for k, v in lists.items() if list_ok(v) and (day, code, k) not in cls.misread}}
            log(f"NCLT {name} cause lists: " + (", ".join(f"Court {k} ({len(v)})" for k, v in lists.items()) or "none"))
            with cls.save_lock:  # benches are read in parallel; one writer at a time for the shared file
                save_json(NCLT_LISTS_FILE, {k: v for k, v in dict(cls.nclt).items() if v.get("day") == day and v.get("lists") is not None})
            if cls.on_update:
                cls.on_update()  # re-check now so the courts and their order show without waiting
        except Exception as e:
            log(f"NCLT {name} cause lists failed: {e!r}")
            cls.nclt[code] = {**have, "day": day, "fetched": time.time() - 1500}  # try again in 5 minutes


# --------------------------------------------------------------------------
# Case status (for matters that weren't reached). Both sites answer without a
# CAPTCHA; if either ever adds one, these return None and the user gets the link.
# --------------------------------------------------------------------------

NCLAT_STATUS_URL = "https://nclat.nic.in/display-board/"
NCLT_STATUS_URL = "https://efiling.nclt.gov.in/"
NCLAT_CASE_TYPES = [  # (words in the cause list, NCLAT case-status type id)
    ("COMPETITION", "34"), ("CONTEMPT", "37"), ("REVIEW", "38"), ("RESTORATION", "39"), ("COMPENSATION", "36"),
    ("TRANSFER ORIGINAL", "61"), ("TRANSFER APPEAL", "40"), ("INS", "33"), ("IA", "35"), ("APP", "32")]
NCLT_BENCH_IDS = {"new delhi": "10", "mumbai": "9", "cuttack": "13", "ahmedabad": "1", "amaravati": "12",
                  "chandigarh": "4", "kolkata": "8", "jaipur": "11", "bengaluru": "3", "chennai": "5",
                  "guwahati": "6", "hyderabad": "7", "kochi": "14", "indore": "15", "allahabad": "2"}


def _iso(d):
    """'17-12-2026' or '2026-12-17' -> '2026-12-17'; anything else -> None."""
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(str(d or "").strip()[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _session():
    import http.cookiejar
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("User-Agent", UA)]
    return op


def nclat_case_status(case_text, num, year, chennai=False):
    """{status, next_date, stage, case} from NCLAT's case-status search, or None if not found."""
    op = _session()
    page = op.open(NCLAT_STATUS_URL + "cases", timeout=30).read().decode("utf-8", "replace")
    tok = re.search(r'name="csrf-token" content="([^"]+)"', page).group(1)
    loc = "chennai" if chennai else "delhi"

    def post(path, data):
        req = urllib.request.Request(NCLAT_STATUS_URL + path, data=urllib.parse.urlencode(data).encode(),
                                     headers={"X-Requested-With": "XMLHttpRequest"})
        return json.loads(op.open(req, timeout=30).read().decode("utf-8", "replace"))

    words = re.sub(r"[^A-Z ]", " ", str(case_text or "").upper())
    guess = [t for w, t in NCLAT_CASE_TYPES if re.search(r"\b" + w, words)][:1]
    hits = []
    for ctype in guess or [t for _, t in NCLAT_CASE_TYPES]:  # a different type with the same number is a different case
        found = post("cases_details", {
            "_token": tok, "search_by": "case_no_wise", "location": loc, "case_type": ctype, "exact_search_word": "1",
            "text_name": "", "from_date": "", "to_date": "", "case_status": "", "select_party": "", "party_name": "",
            "diary_no": "", "case_number": str(num), "advocate_name": "", "case_year": str(year)}).get("data") or []
        hits += found[:1]
    if len(hits) == 1:
        row = hits[0]  # [n, filing_no, case no, title, registered, status, button]
        d = post("view_details", {"_token": tok, "search_type": "view_details", "filing_no": row[1], "bench_name": loc})["data"]
        nxt = d.get("next_hearing_details") or {}
        return {"status": row[5], "next_date": _iso(nxt.get("hearing_date")), "stage": nxt.get("stage_of_case") or "",
                "case": row[2].replace("\\/", "/"), "title": re.sub(r"\s+", " ", row[3]).strip()}
    return None


def case_kind(text):
    """Case type letters before the number: 'C.P. (IB)/226/CHE/2022' -> 'CPIB', 'IA(I.B.C)/1096...' -> 'IAIBC'."""
    m = list(CASE_REF.finditer(str(text or "")))
    if not m:
        return ""
    tail = re.search(r"[A-Za-z][A-Za-z.()\s/\-]*$", text[:m[-1].start()])
    return re.sub(r"[^A-Z]", "", tail.group(0).upper()) if tail else ""


def nclt_case_status(bench, case_text, num, year):
    """{status, next_date, stage, case} from NCLT's e-filing case history, or None if not found."""
    bid = next((v for k, v in NCLT_BENCH_IDS.items() if k in str(bench).lower()), None)
    if not bid:
        return None
    op = _session()
    op.open(NCLT_STATUS_URL + "casehistorybeforeloginmenutrue.drt", timeout=30).read()
    body = {"wayofselection": "casenumber", "i_bench_id_case_no": bid, "i_case_type_caseno": "0",
            "i_case_year_caseno": str(year), "case_no": str(num)}
    req = urllib.request.Request(NCLT_STATUS_URL + "caseHistoryoptional.drt", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"})
    rows = json.loads(op.open(req, timeout=30).read().decode("utf-8", "replace")).get("mainpanellist") or []
    rows = [r for r in rows if any(x["num"] == num and x["year"] == year for x in case_refs(r.get("case_no") or ""))]
    # One number/year can be 7 different matters at a bench (CP, CP(IB), Appeal, IA(IBC)...): the type must match too.
    want = case_kind(case_text)
    rows = [r for r in rows if case_kind(r.get("case_no")) == want] if want else rows
    if len(rows) != 1:
        return None  # can't tell which matter: the card links to case status instead
    r = rows[0]
    return {"status": "Disposed" if str(r.get("status")).lower().startswith("dispos") else (r.get("status") or ""),
            "next_date": _iso(r.get("next_list_date")), "stage": r.get("next_listing_purpose") or r.get("purpose") or "",
            "case": r.get("case_no") or "", "title": " vs ".join(x for x in (r.get("case_title1"), r.get("case_title2")) if x)}


# --------------------------------------------------------------------------
# Combining the two sources
#
# The display board says what is being heard *right now* (immediacy), but courts
# skip, pass over and recall matters, so it jumps around (1, 2, 3, 12, 11 ...).
# The court's consolidated list marks every item Completed / In Session /
# Pass Over / Yet to be Taken (context). We keep a per-court "position": the
# item the court has genuinely worked up to. Small forward steps on the board
# move it at once; big jumps and backward moves are logged as out-of-turn or
# recalled matters and checked against the list instead of being trusted.
# --------------------------------------------------------------------------

JUMP_LIMIT = 5  # board steps larger than this are treated as out of turn


def item_span(label):
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", str(label or ""))]
    if not nums:
        return None
    lo, hi = nums[0], max(nums)
    return (lo, hi if hi - lo < 50 else lo)


def label_covers(label, item):
    sp = item_span(label)
    return bool(sp) and sp[0] <= item <= sp[1]


def is_pending(status):
    return "yet to be taken" in (status or "").lower()


HEARD_SECS = 15  # on the board this long = really heard; boards sometimes mark unheard items "Completed" at day's end


def unheard(w):
    """Own item never heard: never on the board for HEARD_SECS, and either the court list still has it pending or
    passed over (or lacks it), or the app watched the court come up to it. A 'Completed' mark alone doesn't count
    as heard, but if the app wasn't watching before the item it can't tell, so it isn't called unheard.
    NCLT has no court list: there, 'never heard while the app watched the court get to it' is the test."""
    if w.get("heard_secs", 0) >= HEARD_SECS:
        return False
    st = (w.get("my_status") or "").lower()
    if w.get("forum") == "nclt":
        return bool(w.get("watched_before"))
    return not st or is_pending(st) or "pass over" in st or bool(w.get("watched_before"))


def is_session(status):
    return "in session" in (status or "").lower()


def list_frontier(rows):
    """Item the court has really worked up to, according to its consolidated list.

    The highest item that is done or in session, ignoring out-of-turn ones: an
    item only counts if few items numbered below it are still waiting (a couple
    of skipped matters are normal; a big block means it was taken out of turn).
    """
    best = None
    vals = [r["value"] for r in rows]
    pend = sorted(r["value"] for r in rows if is_pending(r["status"]))
    for r in sorted(rows, key=lambda r: r["value"]):
        if is_pending(r["status"]) or not r["status"]:
            continue
        v = r["value"]
        below = sum(1 for x in vals if x < v)
        pend_below = sum(1 for x in pend if x < v)
        if pend_below <= max(2, 0.2 * below):
            best = v if best is None else max(best, v)
    return best


# --------------------------------------------------------------------------
# Time estimates
#
# Pace (minutes per matter) comes from the court list, so it is right even if
# the app was opened mid-morning: matters done today / sitting time since the
# court started (10:30, minus lunch). Once the app has watched the court for
# 20+ minutes, the recent pace takes over, since it reflects how this court is
# moving right now.
# --------------------------------------------------------------------------

def _at(day_dt, hm):
    return day_dt.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def sitting_minutes(a, b):
    """Minutes of court sitting time between datetimes a and b (IST), skipping lunch."""
    if b <= a:
        return 0.0
    start = max(a, _at(a, COURT_START))
    if b <= start:
        return 0.0
    total = (b - start).total_seconds() / 60
    l0, l1 = _at(a, LUNCH[0]), _at(a, LUNCH[1])
    overlap = (min(b, l1) - max(start, l0)).total_seconds() / 60
    return total - max(0.0, overlap)


def add_sitting(a, minutes):
    """Datetime after `minutes` of sitting time from a, jumping over lunch."""
    a = max(a, _at(a, COURT_START))
    l0, l1 = _at(a, LUNCH[0]), _at(a, LUNCH[1])
    if l0 <= a < l1:
        a = l1
    end = a + timedelta(minutes=minutes)
    if a < l0 < end:
        end += (l1 - l0)
    return end


def court_pace(rows, hist, now=None):
    """(minutes per matter, how it was worked out) or (None, reason)."""
    now = now or now_ist()
    # Recent pace from what the app has watched (needs 20+ min and 3+ matters).
    if hist:
        last_t, last_done = hist[-1]
        window = [h for h in hist if last_t - h[0] <= 90 * 60]
        first_t, first_done = window[0]
        a = datetime.fromtimestamp(first_t, IST)
        b = datetime.fromtimestamp(last_t, IST)
        mins = sitting_minutes(a, b)
        if last_done - first_done >= 3 and mins >= 20:
            return max(1.0, min(60.0, mins / (last_done - first_done))), f"last {int(mins)} min"
    done = sum(1 for r in rows if not is_pending(r["status"])) if rows else 0
    mins = sitting_minutes(_at(now, COURT_START), now)
    if done >= 2 and mins >= 10:
        return max(1.0, min(60.0, mins / done)), "today so far"
    return None, ("court hasn't started" if mins <= 0 else "not enough matters done yet")


def eta(rows, pos, target, pace, in_session, now=None):
    """Estimated datetime when `target` comes up, or None if unknown/already reached."""
    if pace is None or not rows or target is None:
        return None
    if pos is not None and pos >= target:
        return None
    ahead = sum(1 for r in rows if is_pending(r["status"])
                and (pos is None or r["value"] > pos) and r["value"] < target)
    minutes = ahead * pace + (pace / 2 if in_session else 0)
    return add_sitting(now or now_ist(), minutes)


def list_max(rows):
    """Highest item number on a court's list (end of a range like '98-100' counts)."""
    best = None
    for r in rows or []:
        sp = item_span(r["item"])
        if sp:
            best = sp[1] if best is None else max(best, sp[1])
    return best


def after_close(dt):
    """True if the datetime is after the court usually rises for the day."""
    return dt is not None and dt > _at(dt, COURT_END)


def list_counts(rows, pos, my_item=None):
    """(pending ahead of my item, skipped earlier and still pending) from the list."""
    if my_item is None:
        return None, None
    ahead = skipped = 0
    for r in rows:
        if not is_pending(r["status"]) or r["value"] >= my_item:
            continue
        if pos is not None and r["value"] <= pos:
            skipped += 1
        else:
            ahead += 1
    return ahead, skipped


# --------------------------------------------------------------------------
# Alerts
# --------------------------------------------------------------------------

CREATE_NO_WINDOW = 0x08000000
TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$d = New-Object Windows.Data.Xml.Dom.XmlDocument
$d.LoadXml($env:NCLAT_TOAST_XML)
$n = New-Object Windows.UI.Notifications.ToastNotification $d
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:NCLAT_AUMID).Show($n)
"""

# Notifications are shown under our own app identity, so Windows labels them
# our name with our logo instead of "Windows PowerShell".
AUMID = "NCLTT.Dev" if DEV else "NCLTT.Tracker"
PS_AUMID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
LOGO_PNG = os.path.join(DATA_DIR, "court_tracker.png")
TOAST_APP_ID = PS_AUMID  # replaced by AUMID once registered


START_MENU_LNK = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                              "Microsoft", "Windows", "Start Menu", "Programs", APP_NAME + ".lnk")


def register_app_identity():
    """Give the app its own identity for Windows notifications (no admin needed).

    Windows only pops up notifications for an app it knows: a Start menu shortcut
    tagged with our AppUserModelID. We (re)create it on every start, so it follows
    the .exe if it's moved. Until that succeeds - or if it ever fails - notifications
    still go out under PowerShell's identity, so an alert is never lost.
    """
    global TOAST_APP_ID
    if os.name != "nt":
        return
    try:
        import shutil
        import winreg
        src = os.path.join(RES_DIR, "court_tracker.png")
        if os.path.exists(src):
            shutil.copyfile(src, LOGO_PNG)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Software\\Classes\\AppUserModelId\\" + AUMID) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            if os.path.exists(LOGO_PNG):
                winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, LOGO_PNG)
            winreg.SetValueEx(k, "IconBackgroundColor", 0, winreg.REG_SZ, "FF14213D")
        script = os.path.join(RES_DIR, "make_shortcut.ps1")
        target, args = sys.executable, ""
        if not FROZEN:  # from source: the shortcut starts pythonw with this script
            target = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            args = f'"{os.path.abspath(__file__)}"'
        env = dict(os.environ, NCLAT_LNK=START_MENU_LNK, NCLAT_TARGET=target, NCLAT_ARGS=args, NCLAT_AUMID=AUMID,
                   NCLAT_DESC=f"{APP_NAME} - National Company Law Tribunal Tracker")
        r = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", script], env=env, creationflags=CREATE_NO_WINDOW,
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and "shortcut ok" in r.stdout and os.path.exists(START_MENU_LNK):
            TOAST_APP_ID = AUMID
            log("notification identity ready (Start menu shortcut)")
        else:
            log(f"shortcut setup failed, using fallback notifications: {(r.stderr or r.stdout).strip()[:300]}")
    except Exception as e:
        log(f"couldn't register app identity, using fallback: {e!r}")


POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                          "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
if not os.path.exists(POWERSHELL):
    POWERSHELL = "powershell.exe"


def show_toast(title, body, quiet=False):
    if os.name != "nt":
        return
    xml = (
        ('<toast><visual><binding template="ToastGeneric">' if quiet else  # an ordinary notice, not a court alert
         '<toast scenario="reminder" duration="long"><visual><binding template="ToastGeneric">')
        + f"<text>{xml_escape(title)}</text><text>{xml_escape(body)}</text>"
        + (f'<image placement="appLogoOverride" src="{xml_escape(LOGO_PNG)}"/>' if os.path.exists(LOGO_PNG) else "")
        + ("</binding></visual></toast>" if quiet else
           "</binding></visual><actions><action content=\"Got it\" arguments=\"dismiss\" activationType=\"system\"/></actions>"
           '<audio src="ms-winsoundevent:Notification.Looping.Alarm2" loop="false"/></toast>')
    )
    env = dict(os.environ, NCLAT_TOAST_XML=xml, NCLAT_AUMID=TOAST_APP_ID)
    try:
        subprocess.Popen(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", TOAST_PS],
            env=env, creationflags=CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except Exception as e:
        log(f"toast failed: {e}")


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

class Watcher:
    def __init__(self):
        self.lock = threading.RLock()
        cache = load_json(COURTS_FILE, {})
        self.courts = {}
        self.nclt_views = {}  # bench code a window is showing -> when it last asked (several windows can be open)
        CauseLists.on_update = lambda: self.wake.set()
        CauseLists.known = load_json(NCLT_COURTS_FILE, {})
        CauseLists.nclt = {k: v for k, v in load_json(NCLT_LISTS_FILE, {}).items() if v.get("day") == today_ist()}
        for cid, c in (cache.get("courts") or {}).items():
            self.courts[cid] = {**c, "in_session": False, "current": None, "current_label": None,
                                "case": None, "title": None, "category": None}
        self.day_max = {}  # cid -> court position (kept for the UI)
        self.day = today_ist()
        saved = load_json(TRACK_FILE, {})
        self.track = saved.get("track", {}) if saved.get("day") == self.day else {}
        self.track_dirty = False
        self.lists = {}  # cid -> latest consolidated list rows
        self.watches = load_json(WATCHES_FILE, [])
        self.alarms = []  # unacknowledged alarms
        self.followups_busy = False
        self.soon = False  # own item just appeared on a board: check again sooner to time how long it stays
        self.last_check = None
        self.last_ok = None
        self.error = None
        self.next_check = time.time()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.checking = False
        self.fails = 0
        self.source = None
        self.last_ui = 0.0  # last time an app window asked for state

    def ensure_window(self):
        """If the window was closed, bring it back so the alarm can be seen and stopped."""
        if time.time() - self.last_ui > 10:
            log("no window open; reopening it for the alarm")
            self.last_ui = time.time()  # don't open several windows for several alarms
            try:
                open_window(PORT)
            except Exception as e:
                log(f"reopen window failed: {e!r}")

    # --- persistence
    def save_watches(self):
        save_json(WATCHES_FILE, self.watches)

    # --- court tracking (position + timeline)
    def tr(self, cid):
        return self.track.setdefault(cid, {
            "pos": None, "pos_label": None, "board_label": None, "in_session": None,
            "odd": None, "list_frontier": None, "list_at": None, "list_counts": None,
            "statuses": {}, "events": [], "urgent": False})

    def event(self, cid, kind, text):
        t = self.tr(cid)
        t["events"].append({"t": time.time(), "kind": kind, "text": text})
        del t["events"][:-150]
        self.track_dirty = True

    def save_track(self):
        if self.track_dirty:
            save_json(TRACK_FILE, {"day": self.day, "track": self.track})
            self.track_dirty = False

    def on_board(self, cid, c):
        """Apply one board reading for a court (immediacy)."""
        t = self.tr(cid)
        if t["in_session"] is not None and c["in_session"] != t["in_session"]:
            self.event(cid, "session", "Court is sitting again" if c["in_session"] else "Court not in session")
        t["in_session"] = c["in_session"]
        if t.get("mode") != c.get("mode"):
            t.update(mode=c.get("mode"), pos=None, pos_label=None, board_label=None)
        label, cur = c.get("current_label"), c.get("current")
        if c["in_session"] and not c.get("via_list"):
            t["board_at"] = time.time()
        self.mark_untracked(c, t)  # now, not later: the courts go live before finish_court runs
        if not c["in_session"] or cur is None or label == t["board_label"]:
            return
        t["board_label"] = label
        if c.get("mode") is None and is_supp(label):
            self.event(cid, "move", f"Now at supplementary item {label}")
            return
        pos = t["pos"]
        if c.get("mode") == "board":  # NCLT, no usable cause list: series numbers (5 -> 101) aren't jumps
            t["pos"], t["pos_label"], t["odd"] = cur, label, None
            self.event(cid, "move", f"Now at item {label}")
        elif pos is None or 0 < cur - pos <= JUMP_LIMIT or (cur == pos):
            if pos is None:
                t["unverified"] = True  # first reading: the court list will confirm or correct it
            if pos is None or cur > pos:
                t["pos"], t["pos_label"] = cur, label
            t["odd"] = None
            self.event(cid, "move", f"Board shows item {label} (first reading - checking the court list)"
                       if pos is None else f"Now at item {label}")
        elif cur > pos:
            t["odd"] = {"kind": "jump", "label": label}
            t["urgent"] = True
            self.event(cid, "jump", f"Jumped ahead to item {label} - likely out of turn (pass-over / mention). Checking the court list.")
        else:
            t["odd"] = {"kind": "back", "label": label}
            self.event(cid, "back", f"Went back to item {label} - an earlier matter recalled")

    def on_list(self, cid, rows):
        """Apply a fresh consolidated list for a court (context)."""
        t = self.tr(cid)
        t["list_at"] = time.time()
        t["urgent"] = False
        f = list_frontier([r for r in rows if not is_supp(r["item"])])  # 08s isn't item 8
        t["list_frontier"] = f
        done_at = [r for r in rows if r.get("at") and not is_pending(r["status"]) and r["status"]]
        if done_at:  # an "In Session" row beats the last one finished
            last = max(done_at, key=lambda r: (is_session(r["status"]), r["at"]))
            t["last_done"] = {"label": last["item"], "at": last["at"], "now": is_session(last["status"])}
        t["list_counts"] = {
            "done": sum(1 for r in rows if not is_pending(r["status"])),
            "pending": sum(1 for r in rows if is_pending(r["status"])),
            "total": len(rows)}
        old = t["statuses"]
        new = {r["item"]: r["status"] for r in rows}
        if old:
            done = [k for k, s in new.items() if "completed" in s.lower() and "completed" not in (old.get(k) or "").lower()]
            passed = [k for k, s in new.items() if "pass over" in s.lower() and "pass over" not in (old.get(k) or "").lower()]
            parts = []
            if done:
                parts.append("completed " + ", ".join(done[:8]) + ("…" if len(done) > 8 else ""))
            if passed:
                parts.append("passed over " + ", ".join(passed[:8]))
            if parts:
                self.event(cid, "list", "Court list: " + "; ".join(parts))
        t["statuses"] = new
        hist = t.setdefault("done_hist", [])
        hist.append([time.time(), t["list_counts"]["done"]])
        del hist[:-80]
        if t.get("unverified") and f is not None and t["pos"] is not None and t["pos"] - f > JUMP_LIMIT:
            # The first board reading was an out-of-turn matter: the list knows better.
            t["odd"] = {"kind": "jump", "label": t["board_label"]}
            self.event(cid, "jump", f"Item {t['board_label']} is being heard out of turn; "
                                    f"the court list shows the court is up to item {fmt_num(f)}")
            t["pos"], t["pos_label"] = f, fmt_num(f)
        t["unverified"] = False
        # never on the board today (Chennai): the list is all there is; a supplementary pos (08s) isn't main-list progress
        if (not t.get("board_at") or is_supp(t["pos_label"])) and t["pos"] != f:
            t["pos"], t["pos_label"] = f, fmt_num(f)
        if f is not None and (t["pos"] is None or f > t["pos"]):
            if t["pos"] is not None:
                self.event(cid, "list", f"Court list confirms the court is up to item {fmt_num(f)}")
            t["pos"] = f
            t["pos_label"] = fmt_num(f)
        if t["odd"] and t["odd"]["kind"] == "jump" and t["pos"] is not None \
                and item_value(t["odd"]["label"]) is not None and item_value(t["odd"]["label"]) <= t["pos"]:
            t["odd"] = None  # the jump turned out to be real progress

    def lists_due(self, today):
        """Courts whose consolidated list should be fetched now."""
        now = time.time()
        watched = {w["cid"] for w in self.watches if w.get("active") and w.get("date") == today}
        due = []
        now_dt = datetime.now(IST)
        hours = _at(now_dt, COURT_START) <= now_dt <= _at(now_dt, COURT_END)
        for cid, c in self.courts.items():
            if c.get("forum") or not (c.get("in_session") or cid in watched or hours):  # Chennai never shows on the board
                continue
            t = self.tr(cid)
            age = now - (t["list_at"] or 0)
            # No list in memory yet (e.g. just opened) -> fetch now, whatever the saved timeline says.
            if cid not in self.lists or age >= LIST_EVERY or (t["urgent"] and age >= 45):
                due.append(cid)
        return due

    # --- polling
    def loop(self):
        while not self.stop.is_set():
            threading.Thread(target=CauseLists.prefetch_courts, args=(today_ist(),), daemon=True).start()  # no-op after the first each day
            try:
                self.check()
            except Exception:
                log("check crashed:\n" + traceback.format_exc())
            if not self.followups_busy:
                threading.Thread(target=self._followups, daemon=True).start()
            wait, self.soon = (15 if self.soon else CHECK_EVERY), False
            self.next_check = time.time() + wait
            self.wake.wait(wait)
            self.wake.clear()

    def check(self):
        with self.lock:
            self.checking = True
        today = today_ist()
        nclat_ok = True
        try:
            board, source = fetch_board(today)
        except Exception as e:
            nclat_ok = False
            with self.lock:
                self.last_check = time.time()
                self.fails += 1
                hint = (" If this keeps happening, check the internet connection or open nclat.nic.in to see if the site is down."
                        if self.fails >= 3 else "")
                self.error = f"Couldn't read the NCLAT board. Retrying every {CHECK_EVERY} seconds.{hint}"
                board = {k: v for k, v in self.courts.items() if not v.get("forum")}  # last reading; NCLT carries on
                source = self.source
            log(f"board fetch failed: {e}")
            if not self.nclt_wanted(today):
                with self.lock:
                    self.checking = False
                return

        codes = self.nclt_wanted(today)
        board.update(self.fetch_nclt(today, codes))
        with self.lock:
            if today != self.day:
                # New day: drop yesterday's court lists too, or their size and pace leak into today.
                self.day, self.track, self.track_dirty, self.lists = today, {}, True, {}
            started = time.time()
            before = {cid: self.tr(cid)["board_label"] for cid in board}
            late = set(self.nclt_wanted(today)) - set(codes)  # benches picked while this check ran: keep show_bench's reading
            board.update({k: v for k, v in self.courts.items() if v.get("forum") and v["code"] in late})
            for cid, c in board.items():
                ld = (self.track.get(cid) or {}).get("last_done")
                if not c.get("forum") and not c["in_session"] and ld and time.time() - ld["at"] < LIST_SITTING * (2 if ld.get("now") else 1) \
                        and ld["at"] > (self.track[cid].get("board_at") or 0):
                    c.update(in_session=True, via_list=ld)  # the board shows nothing (Chennai), but its own list is moving
                    if ld.get("now"):  # the list names the matter in court: treat it like the board showing it
                        c.update(current_label=ld["label"], current=item_value(ld["label"]))
                self.on_board(cid, c)
            self.courts = board
            self.source = source
            if nclat_ok:
                self.fails = 0
            save_json(COURTS_FILE, {"saved": today, "courts": {  # NCLT courts are rebuilt per check
                k: {"cid": v["cid"], "name": v["name"], "bench": v["bench"]} for k, v in board.items() if not v.get("forum")}})
            due = self.lists_due(today)

        threading.Thread(target=CauseLists.refresh, args=(today,), daemon=True).start()  # no-op unless due
        lists = {}
        for cid in due:  # network calls outside the lock
            try:
                rows = court_list(cid)
                if rows:
                    lists[cid] = rows
            except Exception as e:
                log(f"court list {cid} failed: {e!r}")

        with self.lock:
            for cid, rows in lists.items():
                self.on_list(cid, rows)
                self.lists[cid] = rows
            for cid, c in self.courts.items():
                self.finish_court(cid, c)
            self.last_check = time.time()
            if nclat_ok:  # a stale NCLAT reading must not look fresh (the "court has risen" check relies on it)
                self.last_ok, self.error = time.time(), None
            self.checking = False
            self.evaluate(today)
            self.notify_moves(before, today, started)
            self.save_track()
        Tray.refresh()

    def finish_court(self, cid, c):
        """Lock held. One court's list rows, position and pace, from its board reading."""
        t = self.tr(cid)
        if c.get("entries"):  # NCLT: list rows in hearing order, numbered by position, so ETAs work as for NCLAT
            self.lists[cid] = [{"item": str(e["item"]), "value": i + 1, "case": main_ref(e)["text"], "title": "",
                                "status": "Yet to be taken" if t["pos"] is None or i + 1 > t["pos"] else "Passed on board"}
                               for i, e in enumerate(c.pop("entries"))]
        elif c.get("forum"):
            c.pop("entries", None)
            if c.get("mode") == "board":
                self.lists.pop(cid, None)
        c["pos"] = t["pos"]
        p, how = court_pace(self.lists.get(cid), t.get("done_hist"))
        c["pace"], c["pace_how"] = (round(p, 1) if p else None), how
        c["max_item"] = self.list_top(cid)
        self.day_max[cid] = item_value(t["pos_label"]) if c.get("forum") else t["pos"]
        self.mark_untracked(c, t)

    @staticmethod
    def mark_untracked(c, t):
        """NCLT: listed today, court hours, yet never on the bench's live board today. Many NCLT boards show nothing
        at all, so "not in session" would be a guess: say it can't be followed instead."""
        if c.get("forum") == "nclt":
            now = datetime.now(IST)
            c["untracked"] = bool(c.get("listed") and not c.get("in_session") and not t.get("board_at")
                                  and _at(now, COURT_START) <= now <= _at(now, COURT_END))

    def notify_moves(self, before, today, started):
        """Silent pop-up when the board item changes on a court whose reminder asks for it."""
        for cid, old in before.items():
            t = self.tr(cid)
            new = t["board_label"]
            if old is None or new == old:  # first reading after start/new day is not a change
                continue
            ws = [w for w in self.watches if w["cid"] == cid and w.get("active")
                  and w.get("notify_moves") and w.get("date") == today]
            if not ws:
                continue
            if any(a["at"] >= started and a["watch"] in {w["id"] for w in ws} for a in self.alarms):
                continue  # the alarm pop-up for this court already went out
            odd = t["odd"] if t["odd"] and t["odd"]["label"] == new else None
            tag = {"jump": " (out of turn)", "back": " (earlier matter recalled)"}.get(odd["kind"]) if odd else ""
            w, pos = ws[0], t["pos"]
            body = f"Court is up to item {t['pos_label'] or fmt_num(pos)}." if pos is not None else ""
            ap = self.to_pos(cid, w["alert_at"])
            if pos is not None and ap is not None and not w.get("fired_alert") and ap > pos:
                n = math.ceil(ap - pos)
                body += f" {n} item{'s' if n != 1 else ''} until your alert at {fmt_num(w['alert_at'])}."
            if w.get("my_item") and w.get("ahead") is not None:
                body += f" {w['ahead']} matter{'s' if w['ahead'] != 1 else ''} before your item {fmt_num(w['my_item'])}."
            log(f"item change {w['court']}: {old} -> {new}{tag}")
            show_toast(f"{w['court']}: now item {new}{tag}", body.strip() or "The board has moved.")

    def evaluate(self, today):
        changed = False
        for w in self.watches:
            if not w.get("active"):
                continue
            if w.get("date") != today:
                if w.get("my_item") and unheard(w):  # app was closed (or ran overnight) before the day ended
                    rose = _at(datetime.strptime(w["date"], "%Y-%m-%d").replace(tzinfo=IST), COURT_END).timestamp()
                    self.not_reached(w, sure=w.get("checked_at", 0) >= rose)
                elif w.get("my_item"):
                    self.start_followup(w)
                w["active"] = False
                w["ended"] = "expired"
                changed = True
                continue
            cid = w["cid"]
            t = self.tr(cid)
            c = self.courts.get(cid) or {}
            if w.get("my_item") and not w.get("case_ref"):
                changed |= self.fill_case(w, c)
            if w.get("my_item") and not w.get("case_title"):  # parties, for naming the matter in pop-ups
                r = find_item_status(self.lists.get(cid) or [], w["my_item"])
                b = c.get("title") if c.get("in_session") and label_covers(c.get("current_label"), w["my_item"]) else None
                if (r and r.get("title")) or b:
                    w["case_title"] = case_name((r or {}).get("title") or b)
                    changed = True
            if c.get("in_session"):
                t["seen_sitting"] = time.time()
            pos = t["pos"]
            board_label = c.get("current_label") if c.get("in_session") else None
            rows = self.lists.get(cid)
            mine = w.get("my_item")
            ap, mp = self.to_pos(cid, w["alert_at"]), self.to_pos(cid, mine)
            if c.get("in_session") and pos is not None and (mp if mine else None) is not None and pos < mp:
                w["watched_before"] = True  # the app saw the court before this item, so it would have seen it called
            w["checked_at"] = time.time()
            status = None
            if rows and mine:
                r = find_item_status(rows, mine)
                status = r["status"] if r else None
                if r and "completed" in status.lower():
                    w["heard_secs"] = max(w.get("heard_secs", 0), list_heard_secs(rows, r))
                ahead, skipped = list_counts(rows, pos, mp)
                if (status, ahead, skipped) != (w.get("my_status"), w.get("ahead"), w.get("skipped")):
                    w["my_status"], w["ahead"], w["skipped"] = status, ahead, skipped
                    changed = True
                w["list_at"] = t["list_at"]
            pace, how = court_pace(rows, t.get("done_hist"))
            in_s = bool(c.get("in_session"))
            e1 = eta(rows, pos, ap, pace, in_s)
            e2 = eta(rows, pos, mp, pace, in_s) if mine else None
            w["pace"], w["pace_how"] = (round(pace, 1) if pace else None), how
            w["eta_alert"] = e1.timestamp() if e1 else None
            w["eta_mine"] = e2.timestamp() if e2 else None
            w["late_alert"], w["late_mine"] = after_close(e1), after_close(e2)
            if (w["late_mine"] if mine else w["late_alert"]) and not w.get("fired_late"):
                # Tell them once. If they've just set/edited it, the form already showed this.
                w["fired_late"] = True
                changed = True
                late_item = mine if mine else w["alert_at"]
                late_at = e2 if mine else e1
                log(f"watch {w['id']}: item {fmt_num(late_item)} estimated {late_at:%H:%M}, after court rises")
                if time.time() - w.get("edited", w.get("created", 0)) > 90:
                    show_toast(f"Item {fmt_num(late_item)} may not be reached today · {w['court']}",
                               f"At the current pace it would come up around {late_at:%I:%M %p}, "
                               f"after the court usually rises ({COURT_END[0] % 12 or 12}:{COURT_END[1]:02d} "
                               f"{'PM' if COURT_END[0] >= 12 else 'AM'}). Rough estimate only - I'll keep watching.")
            togo = ""
            if mine and w.get("ahead") is not None:
                togo = f" {w['ahead']} matter{'s' if w['ahead'] != 1 else ''} still to go before yours."

            # 1. Your own item is being called: board shows it (even out of turn) or list says In Session.
            on = mine and ((board_label and label_covers(board_label, mine)) or is_session(status))
            if on:  # time it on the board, so a bare "Completed" mark isn't taken as a hearing
                if not w.get("on_since"):
                    w["on_since"] = time.time()
                    self.soon = True  # look again in 15 s rather than the usual 30
                w["heard_secs"] = max(w.get("heard_secs", 0), time.time() - w["on_since"])
            else:
                w.pop("on_since", None)
            if on and not w.get("fired_now"):
                w["fired_now"] = w["fired_alert"] = True
                changed = True
                self.raise_alarm(w, "now", f"Your item {fmt_num(mine)} is up NOW",
                                 (f"{w['case_title']}. " if w.get("case_title") else "") +
                                 f"The court has called item {board_label or fmt_num(mine)}. Time to log in / head in.")
            # 2. Court has genuinely reached the alert item (position ignores out-of-turn jumps).
            if not w.get("fired_alert") and ((pos is not None and ap is not None and pos >= ap) or (
                    ap is None and board_label and label_covers(board_label, w["alert_at"]))):  # NCLT item not on its list
                w["fired_alert"] = True
                changed = True
                self.raise_alarm(w, "alert", f"Court has reached item {t['pos_label'] or fmt_num(pos)}",
                                 f"You asked to be alerted at item {fmt_num(w['alert_at'])}." + togo)
            # 3. Passed over.
            if status and "pass over" in status.lower() and not is_session(status) and not w.get("fired_pass"):
                w["fired_pass"] = True
                changed = True
                self.raise_alarm(w, "pass", f"Item {fmt_num(mine)} was PASSED OVER",
                                 "Your item was passed over. It may be called again later - I'll keep watching.")
            # 4. Finished.
            if mine and status and "completed" in status.lower():
                if unheard(w):  # marked completed, but the app never saw it on the board long enough to be heard
                    self.not_reached(w, marked=True)
                    w["active"], w["ended"] = False, "not_reached"
                else:
                    if not w.get("fired_now"):
                        w["fired_now"] = w["fired_alert"] = True
                        self.raise_alarm(w, "done", f"Item {fmt_num(mine)} is marked COMPLETED",
                                         "The court list shows your item as completed.")
                    w["active"], w["ended"] = False, "done"
                    self.start_followup(w)
                changed = True
            elif not mine and w.get("fired_alert"):
                w["active"], w["ended"] = False, "done"
                changed = True
            # 5. Court has risen for the day and my item was never completed.
            risen = c and not c.get("in_session") and time.time() - t.get("seen_sitting", 0) > 1800 \
                and now_ist() >= _at(now_ist(), COURT_END) + timedelta(minutes=30) and self.last_ok \
                and time.time() - self.last_ok < 120  # board read just now, not stale after a failed fetch
            if w["active"] and mine and risen and unheard(w):
                self.not_reached(w)
                w["active"], w["ended"] = False, "not_reached"
                changed = True
            elif w["active"] and mine and risen and not w.get("followup"):
                self.start_followup(w)  # heard (or can't tell): still look up the next date
                changed = True
        if changed:
            self.save_watches()

    def to_pos(self, cid, item):
        """Where an item number sits in the court's running order. Same number for NCLAT; for an NCLT court
        with a readable cause list, its place in that list (None if the item isn't on it)."""
        order = (self.courts.get(cid) or {}).get("order")
        if order is None or item is None:
            return item
        return order.get(fmt_num(item))

    def sweep_once(self, today):
        """Every NCLT bench: today's cause lists (each PDF read once a day, kept on disk) and which courts its live
        board shows now, remembered for the day, so a bench nobody is watching still knows which courts were seen."""
        now = datetime.now(IST)
        hours = _at(now, COURT_START) - timedelta(minutes=30) <= now <= _at(now, COURT_END) + timedelta(minutes=30)

        def bench(code):
            if self.stop.is_set():
                return
            CauseLists.refresh_nclt(code, today)  # no-op if read in the last 30 min
            if not hours:
                return
            try:
                sitting = parse_nclt_board(http_get(NCLT_BOARD_URL.format(code=code)))
            except Exception as e:
                log(f"NCLT {NCLT_BENCHES[code][0]} board sweep failed: {e!r}")
                return
            with self.lock:
                if today != self.day:
                    return
                for no, b in sitting.items():
                    if b.get("label"):
                        self.tr(f"nclt{code}-{no}")["board_at"] = time.time()
                        self.track_dirty = True

        # All benches at once: the first check of the day is done while the loading screen shows, not minutes later.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(bench, NCLT_BENCHES))
        with self.lock:
            self.save_track()

    def nclt_sweep(self):
        while not self.stop.is_set():
            try:
                self.sweep_once(today_ist())
            except Exception:
                log("NCLT sweep crashed:\n" + traceback.format_exc())
            self.stop.wait(NCLT_SWEEP_EVERY)

    def nclt_wanted(self, today):
        want = {w["cid"].split("-")[0][4:] for w in self.watches
                if w.get("active") and w.get("date") == today and w["cid"].startswith("nclt")}
        want |= {code for code, at in self.nclt_views.items() if time.time() - at < 120}
        return sorted(c for c in want if c in NCLT_BENCHES)

    def show_bench(self, code):
        """A window picked a bench nobody was following: show its known courts now, then read its board
        without waiting for the regular check (which reads NCLAT and every other bench first)."""
        today = today_ist()
        with self.lock:
            for no in CauseLists.known.get(code, []):
                cid = f"nclt{code}-{no}"
                if cid not in self.courts:
                    self.courts[cid] = c = nclt_court(code, no)
                    c["listed"] = nclt_listed(code, no)  # from the sweep or the day's cache: shows at once
                    self.finish_court(cid, c)
        def read():
            got = self.fetch_nclt(today, [code])
            with self.lock:
                if today != self.day:
                    return
                for cid, c in got.items():
                    self.on_board(cid, c)
                    self.courts[cid] = c
                    self.finish_court(cid, c)
        threading.Thread(target=read, daemon=True).start()

    def fetch_nclt(self, today, codes=None):
        """Courts of the NCLT benches in use: sitting ones from the board, the rest from today's cause lists (no lock)."""
        courts = {}
        for code in codes or self.nclt_wanted(today):
            name = NCLT_BENCHES[code][0]
            threading.Thread(target=CauseLists.refresh_nclt, args=(code, today), daemon=True).start()  # no-op unless due
            try:
                sitting = parse_nclt_board(http_get(NCLT_BOARD_URL.format(code=code)))
            except Exception as e:
                log(f"NCLT {name} board failed: {e!r}")
                with self.lock:  # keep the last reading rather than show every court as idle
                    courts.update({k: v for k, v in self.courts.items() if v.get("code") == code})
                continue
            got = CauseLists.nclt.get(code) or {}
            lists = got.get("lists") or {}
            with self.lock:
                watched = {int(w["cid"].split("-")[1]) for w in self.watches if w["cid"].startswith(f"nclt{code}-")}
            for no in sorted(set(sitting) | set(got.get("courts") or CauseLists.known.get(code) or []) | watched):
                cid, b = f"nclt{code}-{no}", sitting.get(no)
                entries = lists.get(str(no))
                if entries and b and b["label"]:
                    # The board names the case being heard; if the list disagrees, it was misread: don't trust it today.
                    hit = next((e for e in entries if fmt_num(item_value(b["label"])) == str(e["item"])), None)
                    # all of them: Mumbai's board names the IAs first, "IA(I.B.C)/2927 (MB)2026 ... in C.P. (IB)/197(MB)2018"
                    q = {(r["num"], r["year"]) for r in case_refs(b["case"])}
                    if hit and q and not any((r["num"], r["year"]) in q for r in hit["refs"]):
                        log(f"NCLT {name} Court {no}: cause list says item {b['label']} is {main_ref(hit)['text']}, "
                            f"board says {b['case']}; using item numbers")
                        CauseLists.nclt[code]["lists"].pop(str(no), None)
                        CauseLists.misread.add((today, code, str(no)))  # for the rest of the day
                        entries = None
                order = {str(e["item"]): i + 1 for i, e in enumerate(entries)} if entries else None
                v = item_value(b["label"]) if b else None
                if order and v is not None and fmt_num(v) not in order:
                    order = entries = None  # board item isn't on the list (e.g. a supplementary matter): follow the board
                courts[cid] = nclt_court(code, no, b, order, entries)
                courts[cid]["listed"] = nclt_listed(code, no)
        return courts

    # --- matters that weren't reached: find the case number, then its next date
    def fill_case(self, w, c):
        """Remember the case numbers of the reminder's item from today's cause list. True if it changed."""
        entries = CauseLists.for_court(c) or []
        e = next((e for e in entries if not e.get("supp") and e["item"] == w["my_item"]), None)
        if not e:
            return False
        m = main_ref(e)
        w["case_ref"] = {"refs": [m] + [r for r in e["refs"] if r is not m][:3], "text": m["text"]}
        w["case_no"] = w.get("case_no") or w["case_ref"]["text"]
        return True

    def start_followup(self, w):
        """Look up the next date for a matter whose day is over, heard or not (lock held)."""
        if w.get("case_ref") and not w.get("followup"):
            w["followup"] = {"next_try": time.time(), "tries": 0, "done": False}

    def not_reached(self, w, sure=True, marked=False):
        """Call when the day ends with the reminder's own item not heard (lock held).
        sure=False: the app was closed before the court rose, so it may have been heard after all.
        marked=True: the board marked it completed without it ever being heard."""
        if w.get("not_reached"):
            return
        w["not_reached"], w["unsure"], w["marked_done"] = w["date"], not sure, marked
        what = w.get("case_title") or f"Item {fmt_num(w['my_item'])}"
        day = datetime.strptime(w["date"], "%Y-%m-%d").strftime("%d %b")
        if w.get("case_ref"):
            w["followup"] = {"next_try": time.time(), "tries": 0, "done": False}
            body = "I'll check its case status and tell you the next hearing date once it's published."
        else:
            w["followup"] = {"done": True, "result": None}
            body = "Its case number wasn't on a cause list I could read, so please check the case status yourself."
        log(f"not reached: {w['court']} {what} on {w['date']}")
        show_toast(f"{what} wasn't reached on {day} · {w['court']}" if sure else
                   f"Was {what if w.get('case_title') else what[0].lower() + what[1:]} reached on {day}? · {w['court']}",
                   ("The board marked it completed, but it was never called. " if marked else "") + body if sure
                   else "The app was closed before the court rose, so I can't tell. " + body)

    def _followups(self):
        self.followups_busy = True
        try:
            self.run_followups()
        except Exception:
            log("follow-ups crashed:\n" + traceback.format_exc())
        finally:
            self.followups_busy = False

    def run_followups(self):
        """Look up case status for matters whose day is over, until a new date shows up (network; no lock)."""
        with self.lock:
            jobs = [(w["id"], w["case_ref"], w["court"], w["date"], w.get("forum")) for w in self.watches
                    if w.get("case_ref") and not (w.get("followup") or {"done": True}).get("done")
                    and w["followup"].get("next_try", 0) <= time.time()]
        for wid, ref, court, listed, forum in jobs:
            results = []
            refs = [r for r in ref["refs"] if not r["ia"]] + [r for r in ref["refs"] if r["ia"]]
            for r in refs[:3]:
                try:
                    if forum == "nclt":
                        res = nclt_case_status(court, r["text"], r["num"], r["year"])
                    else:
                        res = nclat_case_status(r["text"], r["num"], r["year"], chennai="Chennai" in court)
                except Exception as e:
                    log(f"case status {r['text']} failed: {e!r}")
                    res = None
                if res:
                    results.append(res)
                    if (res["next_date"] or "") > listed:
                        break
            fresh = next((x for x in results if (x["next_date"] or "") > listed), None)
            best = fresh or next((x for x in results if x["status"].lower().startswith("dispos")), None) \
                or (results[0] if results else None)
            with self.lock:
                w = next((x for x in self.watches if x["id"] == wid), None)
                if not w:
                    continue
                f = w["followup"]
                f["tries"] = f.get("tries", 0) + 1
                f["checked"] = time.time()
                f["result"] = best or f.get("result")
                what = case_name((best or {}).get("title")) or w.get("case_title") or f"item {fmt_num(w['my_item'])}"
                if fresh:
                    f["done"] = True
                    when = datetime.strptime(fresh["next_date"], "%Y-%m-%d").strftime("%a %d %b %Y")
                    show_toast(f"Next date for {what}: {when}", (fresh["stage"] or "Listed") + f" · {w['court']}")
                elif best and best["status"].lower().startswith("dispos"):
                    f["done"] = True
                    show_toast(f"{what} is marked disposed", f"Case status shows it as disposed · {w['court']}")
                elif f["tries"] >= 12:  # about three days of checking
                    f["done"] = True
                    show_toast(f"No new date yet for {what}", "Case status still hasn't been updated. Please check it yourself.")
                else:
                    f["next_try"] = time.time() + (6 * 3600 if f["tries"] > 2 else 3600)
                log(f"case status for {what}: {best} (try {f['tries']}, done={f['done']})")
                self.save_watches()

    def raise_alarm(self, w, kind, title, body):
        a = {"id": uuid.uuid4().hex[:8], "watch": w["id"], "kind": kind, "title": title,
             "body": body, "court": w["court"], "at": time.time()}
        self.alarms.append(a)
        log(f"ALARM {title} | {body}")
        show_toast(f"{title} · {w['court']}", body)
        Sounder.start()
        threading.Thread(target=Tray.refresh, daemon=True).start()
        self.ensure_window()

    # --- API helpers
    def snapshot(self):
        with self.lock:
            return {
                "app": APP_NAME,
                "version": VERSION,
                "started": STARTED,
                "source": self.source,
                "now": time.time(),
                "today": self.day,
                "check_every": CHECK_EVERY,
                "list_every": LIST_EVERY,
                "court_start": "%02d:%02d" % COURT_START,
                "lunch": "%d:%02d-%d:%02d" % (LUNCH[0] + LUNCH[1]),
                "court_end": "%02d:%02d" % COURT_END,
                "track": {k: {kk: vv for kk, vv in v.items() if kk not in ("statuses", "done_hist")} for k, v in self.track.items()},
                "last_check": self.last_check,
                "last_ok": self.last_ok,
                "next_check": self.next_check,
                "checking": self.checking,
                "error": self.error,
                "courts": sorted(self.courts.values(), key=lambda c: (bool(c.get("forum")), c["bench"] != "Principal Bench", c["bench"], c.get("no") or int(c["cid"]))),
                "day_max": {k: v for k, v in self.day_max.items()},
                "watches": self.watches,
                "alarms": self.alarms,
                "sounding": Sounder.active(),
                "update": Updater.info,
                "update_status": Updater.status,
            }

    def ensure_list(self, cid):
        """Make sure we have a reasonably fresh consolidated list for this court."""
        with self.lock:
            if cid not in self.courts or self.courts[cid].get("forum"):
                return
            t = self.tr(cid)
            if cid in self.lists and time.time() - (t["list_at"] or 0) < LIST_EVERY:
                return
        try:
            rows = court_list(cid)
        except Exception as e:
            log(f"court list {cid} failed: {e!r}")
            return
        if rows:
            with self.lock:
                self.on_list(cid, rows)
                self.lists[cid] = rows
                if cid in self.courts:
                    self.courts[cid]["max_item"] = self.list_top(cid)

    def check_order(self, cid, alert_at, my_item):
        """Alert item must come no later than my item, in the court's running order (lock held).
        NCLT lists aren't always in numeric order (Delhi II hears 307 before 203)."""
        c = self.courts.get(cid) or {}
        if c.get("mode") == "list":
            for v in (alert_at, my_item):
                if v is not None and self.to_pos(cid, v) is None:
                    raise ValueError(f"Item {fmt_num(v)} isn't on {c['name']}'s cause list today. "
                                     f"Use an item number from the list (e.g. the one the board shows).")
        a, m = self.to_pos(cid, alert_at), self.to_pos(cid, my_item)
        if m is not None and a is not None and m < a:
            raise ValueError("Your item comes before the alert item." if c.get("mode") == "list"
                             else "Your item number can't be before the alert item.")

    def list_top(self, cid):
        """Last item on a court's list today. NCLAT's own court list on the board fills in during the day
        (Chennai's showed items up to 31 of 82), so the day's PDF cause list counts too."""
        tops = [list_max(self.lists.get(cid))]
        c = self.courts.get(cid) or {}
        if c and not c.get("forum"):
            tops.append(max((e["item"] for e in CauseLists.for_court(c) or [] if not e.get("supp")), default=None))
        return max((x for x in tops if x is not None), default=None)

    def check_limit(self, cid, *items):
        """Refuse item numbers beyond the end of the court's list today (call with the lock held)."""
        top = self.list_top(cid)
        if top is None:
            return
        c = self.courts.get(cid) or {}
        for v in items:
            if v is not None and v > top:
                raise ValueError(f"{c.get('name', 'This court')}'s list today only goes up to item "
                                 f"{fmt_num(top)}. Check the item number.")

    def estimate(self, data):
        """Preview for the New reminder form: list size, and when each item should come up."""
        cid = str(data.get("cid") or "")
        alert_at = item_value(data.get("alert_at")) if str(data.get("alert_at") or "").strip() else None
        my_item = item_value(data.get("my_item")) if str(data.get("my_item") or "").strip() else None
        self.ensure_list(cid)
        with self.lock:
            c = self.courts.get(cid)
            if not c:
                raise ValueError("Pick a court first.")
            rows = self.lists.get(cid)
            t = self.tr(cid)
            pos = t["pos"]
            pace, how = court_pace(rows, t.get("done_hist"))
            in_s = bool(c.get("in_session"))
            top = self.list_top(cid)

            def one(item):
                if item is None:
                    return None
                p = self.to_pos(cid, item)
                e = eta(rows, pos, p, pace, in_s)
                ahead, _ = list_counts(rows or [], pos, p)
                return {"item": item, "too_big": top is not None and item > top,
                        "reached": pos is not None and p is not None and pos >= p,
                        "eta": e.timestamp() if e else None, "late": after_close(e), "ahead": ahead}

            return {"cid": cid, "max_item": top, "have_list": bool(rows), "pos": pos,
                    "pace": round(pace, 1) if pace else None, "pace_how": how,
                    "alert": one(alert_at), "mine": one(my_item)}

    def find_case(self, data):
        """Which item a case number is on today's cause list for this court."""
        cid = str(data.get("cid") or "")
        q = parse_case_query(data.get("case"))
        if q is None:
            raise ValueError("Type the case number with its year, e.g. 2558/ND/2026 or 302 of 2024.")
        with self.lock:
            c = self.courts.get(cid)
        if c and c.get("forum") == "nclt":
            CauseLists.refresh_nclt(c["code"], today_ist())
        else:
            CauseLists.refresh(today_ist())
            self.ensure_list(cid)  # for the case title
        with self.lock:
            c = self.courts.get(cid)
            rows ={int(r["value"]): r for r in self.lists.get(cid) or [] if float(r["value"]).is_integer()}
        if not c:
            raise ValueError("Pick a court first.")
        entries = CauseLists.for_court(c)
        if not entries:
            raise ValueError(f"Couldn't read today's cause list for {c['name']} (it may still be downloading: try again "
                             f"in a minute). You can enter the item number instead.")
        hits = match_case(entries, q)
        if not hits:
            raise ValueError(f"Case {q[0]}/{q[1]} isn't on {c['name']}'s cause list for today.")
        return {"matches": [{
            "item": h["item"], "supp": h.get("supp", False), "case": main_ref(h)["text"],
            "title": "" if h.get("supp") else (rows.get(h["item"]) or {}).get("title", "")} for h in hits]}

    def add_watch(self, data):
        cid = str(data.get("cid") or "")
        alert_at = item_value(data.get("alert_at"))
        my_item = item_value(data.get("my_item")) if str(data.get("my_item") or "").strip() else None
        self.ensure_list(cid)
        with self.lock:
            c = self.courts.get(cid)
            if not c:
                raise ValueError("Pick a court first.")
            if alert_at is None or alert_at < 1:
                raise ValueError("Enter the item number you want to be alerted at.")
            self.check_order(cid, alert_at, my_item)
            self.check_limit(cid, alert_at, my_item)
            w = {
                "id": uuid.uuid4().hex[:8],
                "cid": cid,
                "court": f"{c['name']} · {c['bench']}",
                "forum": c.get("forum"),
                "alert_at": alert_at,
                "my_item": my_item,
                "note": (data.get("note") or "").strip()[:80],
                "notify_moves": bool(data.get("notify_moves")),
                "case_no": (str(data.get("case_no") or "")).strip()[:120] or None,
                "case_title": case_name(data.get("case_title")) or None,
                "date": today_ist(),
                "created": time.time(),
                "active": True,
            }
            self.watches.insert(0, w)
            self.tr(cid)["urgent"] = True  # fetch this court's list on the immediate check
            log(f"add watch {w['id']} {w['court']} alert_at={fmt_num(alert_at)} my_item={fmt_num(my_item)}")
            self.save_watches()
        self.wake.set()  # check right away so an already-passed item alerts at once
        return w

    def update_watch(self, data):
        """Change a reminder's alert item and/or own item. Re-arms its alerts."""
        wid = data.get("id")
        alert_at = item_value(data.get("alert_at"))
        my_item = item_value(data.get("my_item")) if str(data.get("my_item") or "").strip() else None
        if alert_at is None or alert_at < 1:
            raise ValueError("Enter the item number you want to be alerted at.")
        with self.lock:
            w = next((x for x in self.watches if x["id"] == wid), None)
            if not w:
                raise ValueError("That reminder no longer exists.")
        self.ensure_list(w["cid"])
        with self.lock:
            self.check_order(w["cid"], alert_at, my_item)
            self.check_limit(w["cid"], alert_at, my_item)
            w["edited"] = time.time()
            if my_item != w.get("my_item"):
                w.pop("watched_before", None)
            w.pop("fired_late", None)
            if alert_at != w["alert_at"]:
                w["fired_alert"] = False
            if my_item != w.get("my_item"):
                for k in ("fired_now", "fired_pass", "my_status", "ahead", "skipped", "eta_mine", "on_since", "heard_secs"):
                    w.pop(k, None)
            if my_item != w.get("my_item"):
                w["case_no"] = None  # the case found for the old item no longer applies
                for k in ("case_ref", "followup", "not_reached", "case_title", "marked_done"):
                    w.pop(k, None)
            w["alert_at"], w["my_item"] = alert_at, my_item
            if "notify_moves" in data:
                w["notify_moves"] = bool(data["notify_moves"])
            w["date"], w["active"] = today_ist(), True
            w.pop("ended", None)
            self.alarms = [a for a in self.alarms if a["watch"] != wid]
            if not self.alarms:
                Sounder.stop()
            log(f"edit watch {wid} alert_at={fmt_num(alert_at)} my_item={fmt_num(my_item)}")
            self.save_watches()
        self.wake.set()  # re-check now: alerts fire at once if the new item is already reached
        return w

    def remove_watch(self, wid):
        log(f"remove watch {wid}")
        with self.lock:
            self.watches = [w for w in self.watches if w["id"] != wid]
            self.alarms = [a for a in self.alarms if a["watch"] != wid]
            if not self.alarms:
                Sounder.stop()
            self.save_watches()

    def clear_finished(self):
        log("clear finished watches")
        with self.lock:
            # keep ones still waiting on a case-status update for the next date
            self.watches = [w for w in self.watches if w.get("active") or not (w.get("followup") or {"done": True})["done"]]
            self.save_watches()

    def ack(self, aid=None):
        with self.lock:
            self.alarms = [a for a in self.alarms if aid and a["id"] != aid]
            if not self.alarms:
                Sounder.stop()
        threading.Thread(target=Tray.refresh, daemon=True).start()

    def test_alarm(self):
        with self.lock:
            a = {"id": uuid.uuid4().hex[:8], "watch": "test", "kind": "test",
                 "title": "Test alert", "body": "This is what an alert looks and sounds like.",
                 "court": "Test", "at": time.time()}
            self.alarms.append(a)
        show_toast(a["title"], a["body"])
        Sounder.start()
        self.ensure_window()


class Sounder:
    """Repeats an alarm chime until acknowledged (max 3 minutes)."""
    _stop = threading.Event()
    _thread = None

    @classmethod
    def active(cls):
        return bool(cls._thread and cls._thread.is_alive())

    @classmethod
    def start(cls):
        if winsound is None or cls.active():
            return
        cls._stop.clear()
        cls._thread = threading.Thread(target=cls._run, daemon=True)
        cls._thread.start()

    @classmethod
    def stop(cls):
        cls._stop.set()

    @classmethod
    def _run(cls):
        end = time.time() + 180
        while not cls._stop.is_set() and time.time() < end:
            try:
                for f, d in ((880, 180), (1175, 180), (1568, 320)):
                    if cls._stop.is_set():
                        break
                    winsound.Beep(f, d)
            except Exception:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            cls._stop.wait(1.6)


# --------------------------------------------------------------------------
# HTTP server
# --------------------------------------------------------------------------

W = Watcher()
SERVER = None


class Handler(BaseHTTPRequestHandler):
    server_version = "NCLATWatcher/1.0"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def _local_only(self):
        # refuse requests from other web pages (basic CSRF guard)
        origin = self.headers.get("Origin")
        return origin in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(RES_DIR, "ui.html"), "rb") as f:
                return self._send(200, f.read(), "text/html")
        if self.path == "/api/ping":
            return self._json({"app": APP_NAME})
        if self.path.startswith("/api/state"):
            W.last_ui = time.time()
            m = re.search(r"[?&]nclt=(\d+)", self.path)
            if m and m.group(1) in NCLT_BENCHES:
                code = m.group(1)
                if code not in W.nclt_wanted(today_ist()):
                    log(f"window shows NCLT bench {code}")
                    W.show_bench(code)
                W.nclt_views[code] = time.time()
            return self._json(W.snapshot())
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._local_only():
            return self._json({"error": "forbidden"}, 403)
        data = self._body()
        try:
            if self.path == "/api/watch":
                return self._json({"ok": True, "watch": W.add_watch(data)})
            if self.path == "/api/find_case":
                return self._json(W.find_case(data))
            if self.path == "/api/estimate":
                return self._json(W.estimate(data))
            if self.path == "/api/watch/update":
                return self._json({"ok": True, "watch": W.update_watch(data)})
            if self.path == "/api/watch/delete":
                W.remove_watch(data.get("id"))
            elif self.path == "/api/watches/clear":
                W.clear_finished()
            elif self.path == "/api/ack":
                W.ack(data.get("id"))
            elif self.path == "/api/check":
                W.wake.set()
            elif self.path == "/api/settings/timings":
                set_timings(data)
                with W.lock:
                    for w in W.watches:
                        w.pop("fired_late", None)  # re-judge "after court rises" with the new hours
                W.wake.set()  # recompute estimates now
            elif self.path == "/api/test":
                W.test_alarm()
            elif self.path == "/api/update":
                threading.Thread(target=Updater.apply, daemon=True).start()
            elif self.path == "/api/quit":
                self._json({"ok": True})
                threading.Thread(target=shutdown, daemon=True).start()
                return
            else:
                return self._json({"error": "not found"}, 404)
            return self._json({"ok": True})
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception:
            # Without this the connection just drops and the window shows "Failed to fetch".
            log(f"POST {self.path} crashed:\n" + traceback.format_exc())
            return self._json({"error": "Something went wrong inside the app. Please try again."}, 500)


CLOSE_WINDOWS_PS = r"""
$p = '--user-data-dir="?' + [regex]::Escape($env:NCLTT_PROFILE) + '("|\s|$)'
Get-CimInstance Win32_Process -Filter "Name='msedge.exe' or Name='chrome.exe'" |
  Where-Object { $_.CommandLine -match $p } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
"""


def close_windows():
    """Close this app's own windows (its private browser profile; the user's own Edge is untouched).
    Left open once the app has stopped, they only show "can't reach this page"."""
    if os.name != "nt":
        return
    try:
        subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", CLOSE_WINDOWS_PS],
                       env=dict(os.environ, NCLTT_PROFILE=os.path.join(DATA_DIR, "window")), timeout=20,
                       creationflags=CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log(f"closing windows failed: {e!r}")


def shutdown():
    time.sleep(0.3)
    log("quitting")
    close_windows()
    Sounder.stop()
    W.stop.set()
    W.wake.set()
    Tray.stop()
    if SERVER:
        SERVER.shutdown()


# --------------------------------------------------------------------------
# Updates from GitHub Releases
#
# Every hour the app asks GitHub for the latest release of swami-i/NCLTT. Each
# release is tagged vX.Y, carries NCLTT.zip (NCLTT.exe + How to use.txt) and
# NCLTT.zip.sha256, and its notes are the changelog shown to the user. Nothing
# installs on its own: the user clicks "Update now", the zip is downloaded and
# checked against its SHA-256, the running .exe is swapped for the new one (a
# running .exe can be renamed, not overwritten) and the app restarts.
# --------------------------------------------------------------------------

UPDATE_API = "https://api.github.com/repos/swami-i/NCLTT/releases/latest"
if DEV:  # a dev build must not turn itself into the public release: it only checks a test URL, if one is set
    try:
        with open(os.path.join(DATA_DIR, "update_url.txt")) as f:
            UPDATE_API = f.read().strip()
    except OSError:
        UPDATE_API = None
UPDATE_EVERY = 3600


def version_key(v):
    """'v1.14' -> (1, 14), so 1.9 < 1.10."""
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "")))


class Updater:
    info = None  # the newer release on offer: {version, notes, zip, sha, page}
    status = ""  # "", "updating", or what went wrong
    checked = None
    told = None  # version the user was last told about by a pop-up

    @classmethod
    def check(cls):
        req = urllib.request.Request(UPDATE_API, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"})
        rel = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
        cls.checked = time.time()
        ver = str(rel.get("tag_name") or "").lstrip("vV")
        assets = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets") or []}
        if rel.get("draft") or rel.get("prerelease") or version_key(ver) <= version_key(VERSION) \
                or not assets.get("NCLTT.zip") or not assets.get("NCLTT.zip.sha256"):
            cls.info = None
            return
        cls.info = {"version": ver, "notes": (rel.get("body") or "").strip()[:4000], "page": rel.get("html_url"),
                    "zip": assets["NCLTT.zip"], "sha": assets["NCLTT.zip.sha256"]}
        log(f"update available: v{ver}")
        if cls.told != ver:
            cls.told = ver
            first = next((l.strip("-*• ").strip() for l in cls.info["notes"].splitlines() if l.strip("-*•# ").strip()), "")
            show_toast(f"{APP_NAME} {ver} is available", (first[:120] + " · " if first else "") + "Open the app and click Update now.", quiet=True)
        Tray.refresh()

    @classmethod
    def loop(cls):
        if not FROZEN or not UPDATE_API:
            return  # running from source (update with git), or a dev build with no test URL
        cls.cleanup()
        W.stop.wait(60)  # let the first board check go first
        while not W.stop.is_set():
            try:
                cls.check()
            except Exception as e:
                log(f"update check failed: {e!r}")
            W.stop.wait(UPDATE_EVERY)

    @staticmethod
    def cleanup():
        """Delete the .exe an update replaced (it was still running then)."""
        for _ in range(10):
            try:
                os.remove(sys.executable + ".old")
                log("removed the previous version's .exe")
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(1)

    @classmethod
    def apply(cls):
        """Download, verify and install the release on offer, then restart. Runs in a thread."""
        import hashlib
        import io
        import zipfile
        info, exe = cls.info, sys.executable
        if not info or not FROZEN or cls.status == "updating":
            return
        cls.status = "updating"
        old, new = exe + ".old", exe + ".new"
        try:
            get = lambda url: urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=120).read()
            data = get(info["zip"])
            want = get(info["sha"]).decode("ascii", "replace").split()[0].lower()
            if hashlib.sha256(data).hexdigest() != want:
                raise ValueError("the download didn't match its checksum")
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".exe")]
                if len(names) != 1:
                    raise ValueError("the download has no app in it")
                with open(new, "wb") as f:
                    f.write(z.read(names[0]))
                guide = next((n for n in z.namelist() if n.lower().endswith("how to use.txt")), None)
                if guide:
                    with open(os.path.join(os.path.dirname(exe), "How to use.txt"), "wb") as f:
                        f.write(z.read(guide))
            if os.path.exists(old):
                os.remove(old)
            os.rename(exe, old)  # allowed while it runs; overwriting it isn't
            try:
                os.rename(new, exe)
            except OSError:
                os.rename(old, exe)  # put the working version back
                raise
        except Exception as e:
            cls.status = f"Update failed: {e}. Try again later, or download it from GitHub."
            log(f"update to v{info['version']} failed: {e!r}")
            try:
                os.remove(new)
            except OSError:
                pass
            return
        log(f"updated to v{info['version']}; restarting")
        show_toast(f"{APP_NAME} updated to {info['version']}", "Restarting now. Your reminders are kept.", quiet=True)
        # Start the new .exe once this one has let go of its port. The reset flag makes it a fresh app,
        # not a child of this one (which would look for this copy's temp folder, gone by then).
        # Its window comes back only if one was open (shutdown closes it).
        flag = "" if time.time() - W.last_ui < 90 else " --no-window"
        subprocess.Popen(f'cmd /c ping 127.0.0.1 -n 4 >nul & start "" "{exe}"{flag}',
                         env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
                         creationflags=CREATE_NO_WINDOW | 0x00000008,  # DETACHED_PROCESS
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        shutdown()


# --------------------------------------------------------------------------
# System tray icon (the "hidden icons" area by the clock)
#
# Shows while the app runs, including with its window closed. Left-click opens
# the window; right-click gives a menu. If the tray library is missing (running
# from source without it) the app simply runs without the icon.
# --------------------------------------------------------------------------

class Tray:
    icon = None

    @classmethod
    def status_lines(cls):
        with W.lock:
            active = [w for w in W.watches if w.get("active")]
            alarms = len(W.alarms)
            err = W.error
            lines = []
            for w in active[:4]:
                t = W.track.get(w["cid"], {})
                pos = t.get("pos")
                eta_ts = w.get("eta_mine") or w.get("eta_alert")
                eta = (" · ~" + datetime.fromtimestamp(eta_ts, IST).strftime("%I:%M %p").lstrip("0")) if eta_ts else ""
                name = w["court"].split(" · ")[0]
                target = fmt_num(w.get("my_item") or w["alert_at"])
                lines.append(f"{name}: at {fmt_num(pos) if pos is not None else '-'}, item {target}{eta}")
        head = ("🔔 ALERT - open the app" if alarms else
                ("⚠ Can't reach the board" if err else
                 (f"Watching {len(active)} reminder{'s' if len(active) != 1 else ''}" if active else "No reminders set")))
        return head, lines

    @classmethod
    def tooltip(cls):
        head, lines = cls.status_lines()
        return (APP_NAME + "\n" + head + ("\n" + "\n".join(lines[:2]) if lines else ""))[:127]

    @classmethod
    def build_menu(cls):
        import pystray
        head, lines = cls.status_lines()
        items = [
            pystray.MenuItem(f"Open {APP_NAME}", lambda: open_window(PORT), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(head, None, enabled=False),
        ]
        items += [pystray.MenuItem(l, None, enabled=False) for l in lines]
        items += [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Check the board now", lambda: W.wake.set()),
            pystray.MenuItem("Stop alarm sound", lambda: W.ack(None), visible=lambda item: bool(W.alarms)),
            pystray.MenuItem("Play a test alert", lambda: W.test_alarm()),
            pystray.MenuItem(f"Update to {(Updater.info or {}).get('version')}",
                             lambda: threading.Thread(target=Updater.apply, daemon=True).start(),
                             visible=lambda item: bool(Updater.info)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit (stop watching)", lambda: threading.Thread(target=shutdown, daemon=True).start()),
        ]
        return pystray.Menu(*items)

    @classmethod
    def refresh(cls):
        """Update tooltip + menu text after each board check / alarm."""
        if not cls.icon:
            return
        try:
            cls.icon.title = cls.tooltip()
            cls.icon.menu = cls.build_menu()
            cls.icon.update_menu()
        except Exception as e:
            log(f"tray refresh failed: {e!r}")

    @classmethod
    def start(cls):
        try:
            import pystray
            from PIL import Image
            img = Image.open(os.path.join(RES_DIR, "court_tracker.png"))
            cls.icon = pystray.Icon(APP_NAME, img, cls.tooltip(), cls.build_menu())
            threading.Thread(target=cls.icon.run, daemon=True).start()
            log("tray icon ready")
        except Exception as e:
            cls.icon = None
            log(f"tray icon not available: {e!r}")

    @classmethod
    def stop(cls):
        try:
            if cls.icon:
                cls.icon.stop()
        except Exception:
            pass


def ping(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=2) as r:
            return json.loads(r.read().decode()).get("app") == APP_NAME  # NCLTT must not mistake NCLTT-dev for itself
    except Exception:
        return False


def running_port():
    """Port of an already-running copy of this app, if any."""
    candidates = []
    try:
        with open(PORT_FILE) as f:
            candidates.append(int(f.read().strip()))
    except (OSError, ValueError):
        pass
    candidates.append(PORT)
    for p in candidates:
        if ping(p):
            return p
    return None


def open_window(port):
    url = f"http://127.0.0.1:{port}/"
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"):
        if os.path.exists(p):
            # Own profile: the user's Edge never restores this window (as a dead "can't reach" page) on its next start.
            subprocess.Popen([p, f"--app={url}", "--window-size=1240,860", "--no-first-run", "--no-default-browser-check",
                              f"--user-data-dir={os.path.join(DATA_DIR, 'window')}"],
                             creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            return
    webbrowser.open(url)


def main(open_ui=True):
    global SERVER, PORT
    existing = running_port()
    if existing:
        if open_ui:
            open_window(existing)
        return
    # If another program already uses our port, take the next free one.
    for p in range(PORT, PORT + 20):
        try:
            SERVER = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            PORT = p
            break
        except OSError:
            continue
    else:
        log("no free port")
        return
    try:
        with open(PORT_FILE, "w") as f:
            f.write(str(PORT))
    except OSError:
        pass
    # Runs in the background (takes a couple of seconds); alerts use the fallback until it's done.
    threading.Thread(target=register_app_identity, daemon=True).start()
    threading.Thread(target=register_uninstall, daemon=True).start()
    threading.Thread(target=W.loop, daemon=True).start()
    threading.Thread(target=Updater.loop, daemon=True).start()
    threading.Thread(target=W.nclt_sweep, daemon=True).start()
    Tray.start()
    log(f"v{VERSION} started on http://127.0.0.1:{PORT} (data: {DATA_DIR})")
    close_windows()  # dead ones from a crash or power cut, before opening a fresh one
    if open_ui:
        threading.Timer(0.4, open_window, args=(PORT,)).start()
    try:
        SERVER.serve_forever()
    except KeyboardInterrupt:
        pass


# --------------------------------------------------------------------------
# Windows "Installed apps" entry + uninstall
# --------------------------------------------------------------------------

UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall" + "\\" + APP_NAME
OLD_UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\NCLATItemWatcher"


def register_uninstall():
    """List the app under Settings > Apps > Installed apps (per user, no admin).

    Rewritten on every start so the entry follows the .exe if it's moved.
    """
    if os.name != "nt" or not FROZEN:
        return
    try:
        import winreg
        exe = sys.executable
        try:
            size_kb = max(1, os.path.getsize(exe) // 1024)
        except OSError:
            size_kb = 9000
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            for name, val in (
                    ("DisplayName", APP_NAME),
                    ("DisplayVersion", VERSION),
                    ("DisplayIcon", f'"{exe}",0'),
                    ("InstallLocation", os.path.dirname(exe)),
                    ("UninstallString", f'"{exe}" --uninstall'),
                    ("QuietUninstallString", f'"{exe}" --uninstall --quiet'),
                    ("Publisher", "National Company Law Tribunal Tracker"),
                    ("Comments", "Alerts when an NCLAT or NCLT court reaches your item number")):
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
            for name, val in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", int(size_kb))):
                winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, val)
            try:
                winreg.QueryValueEx(k, "InstallDate")
            except OSError:
                winreg.SetValueEx(k, "InstallDate", 0, winreg.REG_SZ, now_ist().strftime("%Y%m%d"))
        if not DEV:  # renamed from NCLAT Item Watcher: drop its old Installed-apps entry and Start menu shortcut
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, OLD_UNINSTALL_KEY)
                os.remove(os.path.join(os.path.dirname(START_MENU_LNK), OLD_NAME + ".lnk"))
                log("removed the old NCLAT Item Watcher entries")
            except OSError:
                pass
    except Exception as e:
        log(f"couldn't add to Installed apps: {e!r}")


def _msgbox(text, flags):
    try:
        import ctypes
        return ctypes.windll.user32.MessageBoxW(0, text, APP_NAME, flags | 0x00010000)  # MB_SETFOREGROUND
    except Exception:
        return 6


def uninstall(quiet=False):
    """Remove everything the app added: running copy, reminders/settings,
    Start menu shortcut, notification identity, Installed-apps entry, and the .exe itself."""
    import shutil
    import winreg
    if not quiet and _msgbox(
            f"Uninstall {APP_NAME}?\n\n"
            "This stops the app and removes it, along with your reminders and settings, "
            "the Start menu entry and its notifications setup.\n\n"
            "Other files in the app's folder are left alone.", 0x04 | 0x20) != 6:  # Yes/No, question
        return
    # 1. Stop a running copy.
    p = running_port()
    if p:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{p}/api/quit", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=5).read()
        except Exception:
            pass
        for _ in range(20):
            if not ping(p):
                break
            time.sleep(0.5)
        time.sleep(1.5)  # let it exit and release its files
    # 2. Registry entries and Start menu shortcut.
    for key in (UNINSTALL_KEY,
                r"Software\Classes\AppUserModelId" + "\\" + AUMID,
                r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings" + "\\" + AUMID):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except OSError:
            pass
    try:
        os.remove(START_MENU_LNK)
    except OSError:
        pass
    # 3. Reminders, settings, logs.
    # Files can stay locked for a moment while the app that just quit shuts down.
    for _ in range(10):
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        if not os.path.exists(DATA_DIR):
            break
        time.sleep(1)
    # 4. The .exe itself: it can't delete itself while running, so a hidden
    #    command deletes it a few seconds after we exit (and its folder, only if empty).
    if FROZEN:
        exe = sys.executable
        folder = os.path.dirname(exe)
        subprocess.Popen(
            f'cmd /c ping 127.0.0.1 -n 5 >nul & del /f /q "{exe}" & rmdir "{folder}" 2>nul'
            f' & rmdir /s /q "{DATA_DIR}" 2>nul',
            creationflags=CREATE_NO_WINDOW | 0x00000008,  # DETACHED_PROCESS
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if not quiet:
        _msgbox(f"{APP_NAME} has been uninstalled.", 0x40)  # information


if __name__ == "__main__":
    if "--uninstall" in sys.argv:
        uninstall(quiet="--quiet" in sys.argv)
    else:
        main(open_ui="--no-window" not in sys.argv)
