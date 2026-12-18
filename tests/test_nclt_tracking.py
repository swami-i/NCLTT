"""NCLT courts: position follows the cause list's printed order, and alerts fire on the right matter.
Run from the project folder:  python tests\\test_nclt_tracking.py   (no network: the board and lists are faked)
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.argv = ["test"]
import ncltt as n  # noqa: E402

toasts = []
n.show_toast = lambda title, body, quiet=False: toasts.append(title)
n.Sounder.start = classmethod(lambda cls: None)
W = n.W
W.save_watches = W.save_track = lambda *a: None
today = n.today_ist()

delhi2 = n.nclt_entries(open(os.path.join(HERE, "fixtures", "nclt_delhi_court2.txt"), encoding="utf-8").read())
n.CauseLists.nclt = {"1": {"day": today, "fetched": time.time(), "lists": {"2": delhi2}}}
n.CauseLists.refresh_nclt = classmethod(lambda cls, code, day: None)
board = {"item": None}


def fake_get(url, *a, **k):
    if not board["item"]:
        return "<table><tr><th>Court No</th></tr></table>"
    item, case = board["item"]
    return (f"<table><tr><td><span>2</span> ( <span>New Delhi Bench 2</span> )</td><td>{item}</td>"
            f"<td>{case}</td><td>A vs B</td></tr><tr><td><span>4</span></td><td>101</td><td>X</td><td>Y</td></tr></table>")


n.http_get = fake_get
W.nclt_views = {"1": time.time()}


def step(item, case="?"):
    board["item"] = (item, case)
    courts = W.fetch_nclt(today)
    with W.lock:
        for cid, c in courts.items():
            W.on_board(cid, c)
        W.courts = courts
        for cid, c in W.courts.items():  # what check() does after the board
            if c.get("entries"):
                W.lists[cid] = [{"item": str(e["item"]), "value": i + 1, "case": "", "title": "",
                                 "status": "Yet to be taken" if W.tr(cid)["pos"] is None or i + 1 > W.tr(cid)["pos"] else ""}
                                for i, e in enumerate(c.pop("entries"))]
        W.last_ok = time.time()
        W.evaluate(today)
    return W.tr("nclt1-2"), W.tr("nclt1-4")


W.watches = [{"id": "a", "cid": "nclt1-2", "court": "Court II · NCLT New Delhi", "alert_at": 205.0, "my_item": 207.0,
              "date": today, "active": True, "created": time.time() - 999, "forum": "nclt",
              "fired_late": True}]  # the "may not be reached today" warning depends on the clock; not tested here
t2, t4 = step("202", "IB-702/ND/2018")
assert (t2["pos"], t2["pos_label"]) == (1, "202"), t2
assert W.courts["nclt1-2"]["mode"] == "list" and W.courts["nclt1-4"]["mode"] == "board"
for i, item in enumerate(["301", "302", "303", "304", "305", "306", "307", "308", "203", "204"], start=2):
    t2, _ = step(item)
    assert t2["pos"] == i and t2["odd"] is None, (item, t2)  # 202 -> 301 and 307 -> 203 are normal moves here
assert not toasts, toasts  # alert at 205 must not fire at 301 just because 301 > 205
assert W.watches[0]["ahead"] == 2, W.watches[0]["ahead"]  # 205 and 206 before 207
step("205")
assert any("reached item 205" in x for x in toasts), toasts
step("207")
assert any("207 is up NOW" in x for x in toasts), toasts

# Reminders on a list-ordered court: 307 is heard before 203 here; off-list items are refused
W.save_watches = lambda *a: None
W.add_watch({"cid": "nclt1-2", "alert_at": "307", "my_item": "203"})
for bad, why in ((("203", "307"), "comes before"), (("196", "203"), "isn't on")):
    try:
        W.add_watch({"cid": "nclt1-2", "alert_at": bad[0], "my_item": bad[1]})
        raise AssertionError(f"{bad} accepted")
    except ValueError as e:
        assert why in str(e), e
W.watches = W.watches[1:]  # drop the one just added

# Not reached on NCLT only counts if the app watched the court come up to the item without it being called
assert W.watches[0]["fired_now"] and n.unheard(W.watches[0])  # seen once: not on long enough to count as heard
W.watches[0]["on_since"] -= 20
step("207")
assert W.watches[0]["heard_secs"] >= 20 and not n.unheard(W.watches[0])
assert n.unheard({"forum": "nclt", "watched_before": True}) and not n.unheard({"forum": "nclt"})

# Case types, so a status lookup can tell CP/32 from CP(IB)/32 and Appeal/32 at the same bench
assert [n.case_kind(t) for t in ("C.P. (IB)/226/CHE/2022", "IA(IBC)/1096/(CHE)2026", "IA(I.B.C)/1096/CHE/2026",
                                 "CP/32(AHM)2022", "Appeal/32/AHM/2022")] == ["CPIB", "IAIBC", "IAIBC", "CP", "APPEAL"]

# The board names a different case than the list for that item: the list was misread, so drop it
step("208", "IB-1/ND/1999")
assert W.courts["nclt1-2"]["mode"] == "board", W.courts["nclt1-2"]

# No list: follow the board, series jumps (5 -> 101) aren't treated as out of turn
W.tr("nclt1-4").update(pos=5.0, pos_label="5", board_label="5", mode="board")
_, t4 = step("209")
assert t4["pos"] == 101 and t4["odd"] is None, t4

# App closed at noon, reopened next day: it can't know whether the item was heard in the afternoon
noon = n.datetime(2026, 12, 16, 12, 0, tzinfo=n.IST).timestamp()
for checked, unsure, title in ((noon, True, "Was item 1 reached"), (noon + 8 * 3600, False, "Item 1 wasn't reached")):
    w = {"id": "z", "cid": "24", "court": "Court II · Principal Bench", "alert_at": 1, "my_item": 1.0, "date": "2026-12-16",
         "active": True, "my_status": "Yet to be taken", "checked_at": checked, "created": noon}
    W.watches = [w]
    W.evaluate(today)
    assert w["unsure"] is unsure and toasts[-1].startswith(title), (w, toasts[-1])

# Pop-ups name the matter by its parties, not its case number
assert n.case_name("Canara Bank\n VS\nCleena Industries Pvt Ltd") == "Canara Bank v. Cleena Industries Pvt Ltd"
assert n.case_name("Omshri Devprocon Ltd V/s Devdip Arcade Pvt Ltd") == "Omshri Devprocon Ltd v. Devdip Arcade Pvt Ltd"
w = {"id": "t", "cid": "24", "court": "Court II · Principal Bench", "alert_at": 1, "my_item": 1.0, "date": "2026-12-16",
     "active": True, "my_status": "Yet to be taken", "checked_at": noon + 8 * 3600, "created": noon,
     "case_title": "Dalhousie Holdings Ltd v. DCM Shriram Ltd", "case_no": "Company Appeal(AT) No. 383/ND/2024"}
W.watches = [w]
W.evaluate(today)
assert toasts[-1].startswith("Dalhousie Holdings Ltd v. DCM Shriram Ltd wasn't reached") and "383" not in toasts[-1], toasts[-1]

# NCLAT list says Completed: only a hearing the app saw on the board for 15 s+ counts; either way, look up the next date
ref = {"refs": [{"text": "Company Appeal(AT) No. 383/ND/2024", "num": 383, "year": 2024, "ia": False}], "text": "x"}
W.lists["24"] = [{"item": "1", "value": 1, "case": "", "title": "", "status": "Completed"}]
for secs, ended in ((0, "not_reached"), (20, "done")):
    w = {"id": "c", "cid": "24", "court": "Court II · Principal Bench", "alert_at": 1, "my_item": 1.0, "date": today,
         "active": True, "watched_before": True, "heard_secs": secs, "case_ref": ref, "fired_late": True, "created": noon}
    W.watches, before = [w], len(toasts)
    W.evaluate(today)
    assert w["ended"] == ended and w["followup"]["done"] is False, w
    assert bool(w.get("marked_done")) == (secs == 0), w
    assert any(x.startswith("Item 1 wasn't reached") for x in toasts[before:]) == (secs == 0), toasts[before:]

# NCLAT Chennai: the board's own court list had only reached item 40 (it fills in during the day); the PDF
# cause list has 82 (+ a supplementary list numbered 01s..). The limit must come from the longer one.
W.courts["T27"] = {"cid": "T27", "name": "Court I", "bench": "Chennai Bench"}
W.lists["T27"] = [{"item": str(i), "value": float(i), "status": "Yet to be Taken"} for i in range(21, 41)]
saved = n.CauseLists.nclat
n.CauseLists.nclat = {"Chennai Bench|Court I": [{"item": i, "refs": [], "supp": False} for i in range(1, 83)]
                      + [{"item": i, "refs": [], "supp": True} for i in range(1, 27)]}
with W.lock:
    assert W.list_top("T27") == 82
    W.check_limit("T27", 36, 70)
    try:
        W.check_limit("T27", 90); raise AssertionError("item 90 should be refused")
    except ValueError as e:
        assert "up to item 82" in str(e), e
n.CauseLists.nclat = {}
with W.lock:
    assert W.list_top("T27") == 40  # no PDF list: the board's list is all there is
n.CauseLists.nclat = saved
del W.courts["T27"], W.lists["T27"]

# NCLAT Chennai (18 Dec): the main board showed Chennai "Not In Session" all morning, but its own feed had
# matters being finished (01s-17s, with times). The court is sitting; supplementary 17s must not move main-list
# reminders; a matter finished 17 s after the one before was heard.
rows = n.parse_court_cases(open(os.path.join(HERE, "fixtures", "nclat_chennai_cases.json"), encoding="utf-8").read())
assert len(rows) == 47 and all(r["at"] for r in rows)
assert n.is_supp("17s") and n.is_supp("04s-07s") and n.is_supp("01S") and not n.is_supp("17") and not n.is_supp("32-33")
with W.lock:
    W.track.pop("T27", None)
    W.tr("T27").update(pos=3.0, pos_label="3")  # left over from before supplementary items were kept apart
    W.on_list("T27", rows)
    t = W.tr("T27")
    assert t["last_done"]["label"] == "17s", t["last_done"]
    assert not t["last_done"]["now"]
    rows2 = [dict(r) for r in rows]
    next(r for r in rows2 if r["item"] == "18s")["status"] = "In Session"  # a list that names the matter in court
    W.on_list("T27", rows2)
    assert W.tr("T27")["last_done"]["label"] == "18s" and W.tr("T27")["last_done"]["now"]
    W.track.pop("T27", None); W.tr("T27").update(pos=3.0, pos_label="3")
    W.on_list("T27", rows)
    assert t["pos"] is None, t["pos"]  # main list not started; 15 and 16 are out of turn
    W.track.pop("T27", None); W.tr("T27").update(pos=8.0, pos_label="08s", board_at=1.0)  # seen on the board, old 08s
    W.on_list("T27", rows)
    assert W.tr("T27")["pos"] is None and W.tr("T27")["pos_label"] is None, W.tr("T27")["pos_label"]
    assert n.find_item_status(rows, 26)["item"] == "26" and n.find_item_status(rows, 8)["item"] == "08-09"
    r16 = next(r for r in rows if r["item"] == "16" and not n.is_pending(r["status"]))
    assert 60 <= n.list_heard_secs(rows, r16) <= 70  # 15 done at 10:38:21, 16 at 10:39:25
    W.track.pop("T27", None)

# NCLT bench whose live board shows nothing (New Delhi, 18 Dec): a court on today's cause list must say it can't be
# followed, not "not in session"; once the board has shown it today, plain "not in session" is right again.
hours = n.COURT_START, n.COURT_END
n.COURT_START, n.COURT_END = (0, 0), (23, 59)
with W.lock:
    for listed, seen, want in ((42, False, True), (True, False, True), (False, False, False), (42, True, False)):
        W.track.pop("nclt99-3", None)
        if seen:
            W.tr("nclt99-3")["board_at"] = time.time() - 600
        c = {"cid": "nclt99-3", "forum": "nclt", "in_session": False, "listed": listed, "mode": "board"}
        W.finish_court("nclt99-3", c)
        assert c["untracked"] is want, (listed, seen, c)
    W.track.pop("nclt99-3", None)
n.COURT_START, n.COURT_END = hours

# The sweep reads every bench's board, sitting or not being looked at, and remembers which courts it showed today.
real = n.http_get, n.parse_nclt_board, n.NCLT_BENCHES
n.NCLT_BENCHES = {"98": ("Testbench", "test-bench"), "99": ("Otherbench", "other-bench")}
n.http_get = lambda url, *a, **k: url
n.parse_nclt_board = lambda page: {3: {"label": "12", "case": "", "title": ""}, 4: {"label": "", "case": "", "title": ""}} \
    if "=98" in page else {}
n.COURT_START, n.COURT_END = (0, 0), (23, 59)
for k in ("nclt98-3", "nclt98-4", "nclt99-3"):
    W.track.pop(k, None)
W.sweep_once(W.day)
assert W.tr("nclt98-3").get("board_at") and not W.tr("nclt98-4").get("board_at") and not W.tr("nclt99-3").get("board_at")
n.http_get, n.parse_nclt_board, n.NCLT_BENCHES = real
n.COURT_START, n.COURT_END = hours
for k in ("nclt98-3", "nclt98-4", "nclt99-3"):
    W.track.pop(k, None)
saved_nclt = n.CauseLists.nclt
n.CauseLists.nclt = {"1": {"day": W.day, "courts": [2, 5], "lists": {"2": [{"item": 1}, {"item": 2}]}}}
assert n.nclt_listed("1", 2) == 2 and n.nclt_listed("1", 5) is True and n.nclt_listed("1", 7) is False
n.CauseLists.nclt = saved_nclt

# Update check: offer only a newer, complete release, and pop up about it once.
import io, json, urllib.request  # noqa: E401,E402
real_urlopen, n.UPDATE_API = urllib.request.urlopen, "http://fake/releases/latest"
def release(tag, names):
    rel = {"tag_name": tag, "body": "- Faster lists\n- Fixes", "html_url": "x",
           "assets": [{"name": a, "browser_download_url": "http://fake/" + a} for a in names]}
    urllib.request.urlopen = lambda *a, **k: io.BytesIO(json.dumps(rel).encode())
full = ["NCLTT.zip", "NCLTT.zip.sha256"]
for tag, names, offered in (("v" + n.VERSION, full, False), ("v0.9", full, False), ("v99.1", ["NCLTT.zip"], False),
                            ("v99.1", full, True), ("v99.1", full, True)):
    release(tag, names); n.Updater.check()
    assert bool(n.Updater.info) == offered, (tag, names, n.Updater.info)
assert toasts.count(f"{n.APP_NAME} 99.1 is available") == 1, toasts  # told once, not every hour
assert n.Updater.info["notes"].startswith("- Faster lists")
urllib.request.urlopen = real_urlopen

# NCLAT and NCLT Bengaluru both publish "18.12.2026.pdf" (18 Dec): each must get its own cached parse.
import tempfile  # noqa: E402
saved_dir, saved_pdf = n.CL_DIR, n.pdf_text
n.CL_DIR, n.pdf_text = tempfile.mkdtemp(), lambda raw, layout=False: raw.decode()
urllib.request.urlopen = lambda req, timeout=0: io.BytesIO(req.full_url.encode())
a = n.CauseLists._parsed("https://nclat.nic.in/x/18.12.2026.pdf", "2026-12-18", lambda t: {"from": t})
b = n.CauseLists._parsed("https://nclt.gov.in/y/18.12.2026.pdf", "2026-12-18", lambda t: [t])
assert a == {"from": "https://nclat.nic.in/x/18.12.2026.pdf"} and b == ["https://nclt.gov.in/y/18.12.2026.pdf"], (a, b)
assert n.CauseLists._parsed("https://nclat.nic.in/x/18.12.2026.pdf", "2026-12-18", None) == a  # read back from cache
n.CL_DIR, n.pdf_text = saved_dir, saved_pdf
urllib.request.urlopen = real_urlopen

print("NCLT tracking tests: all passed")
