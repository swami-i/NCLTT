"""Checks the cause-list readers against real lists saved on 17.12.2026.
Run from the project folder:  python tests\\test_causelists.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.argv = ["test"]
import ncltt as n  # noqa: E402


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


# What people type -> (number, year, is it an IA)
assert n.parse_case_query("2558/ND/2026") == (2558, 2026, False)
assert n.parse_case_query("CP(IB) 302/MB/2024") == (302, 2024, False)
assert n.parse_case_query("IA 3364 of 2025") == (3364, 2025, True)
assert n.parse_case_query("IA(IBC)/1096/(CHE)2026") == (1096, 2026, True)
assert n.parse_case_query("302") is None  # a bare number could be an item, so it isn't a case

# NCLAT Court II: item 1 is "IA No. 3364/ND/2025 In Company Appeal(AT) No. 383/ND/2024"
court2 = n.nclat_entries(fixture("nclat_court2.txt"))
assert n.nclat_court_of(fixture("nclat_court2.txt")) == ("Principal Bench", "Court II")
assert len(court2) == 39, len(court2)
first = court2[0]
assert first["item"] == 1 and (n.main_ref(first)["num"], n.main_ref(first)["year"]) == (383, 2024), first
assert [e["item"] for e in n.match_case(court2, (383, 2024, False))] == [1]
assert [e["item"] for e in n.match_case(court2, (3364, 2025, True))] == [1]

# NCLAT Chennai: numbered notes at the top must not become items; case numbers have no bench code
chennai = n.nclat_entries(fixture("nclat_chennai.txt"))
assert n.nclat_court_of(fixture("nclat_chennai.txt")) == ("Chennai Bench", "Court I")
assert chennai[0]["item"] == 1 and n.main_ref(chennai[0])["num"] == 652, chennai[0]
assert [e["item"] for e in chennai] == sorted(e["item"] for e in chennai)

# NCLT Chennai Court II (pypdf layout text): items run in series 1-5, 101-111, 201-207, 301-314, 401-403, 501-502
nclt = n.nclt_entries(fixture("nclt_chennai_court2.txt"))
items = [e["item"] for e in nclt]
assert items == [*range(1, 6), *range(101, 112), *range(201, 208), *range(301, 315), *range(401, 404), 501, 502], items
assert [e["item"] for e in n.match_case(nclt, (226, 2022, False))] == [2]
assert [e["item"] for e in n.match_case(nclt, (1096, 2026, True))] == [2]  # an IA listed under item 2
assert [e["item"] for e in n.match_case(nclt, (124, 2023, False))] == [3]  # serial printed on another line

assert n.list_ok(nclt)

# Delhi Court II hears in printed order, not numeric: 202, 301-307, then 203...
delhi = n.nclt_entries(fixture("nclt_delhi_court2.txt"))
assert [e["item"] for e in delhi][:10] == [202, 301, 302, 303, 304, 305, 306, 307, 308, 203], [e["item"] for e in delhi][:10]
assert n.main_ref(delhi[8])["num"] == 105, delhi[8]  # "CP-105/241-" / "242/ND/2017": 241-242 is the section
assert n.list_ok(delhi)

# Mumbai: "102." alone at the margin. Court IV puts the case number below it (sometimes wrapping the year),
# Court V centres the number in its row, below the case number
mum4 = [(e["item"], n.main_ref(e)["num"]) for e in n.nclt_entries(fixture("nclt_mumbai_court4.txt"))]
assert mum4[:14] == [(201, 489), (101, 13), (102, 197), (103, 1224), (104, 312), (105, 428), (106, 545), (107, 205),
                     (108, 206), (109, 61), (110, 128), (111, 143), (112, 151), (113, 166)], mum4
mum5 = [(e["item"], n.main_ref(e)["num"]) for e in n.nclt_entries(fixture("nclt_mumbai_court5.txt"))]
assert mum5[:4] == [(101, 917), (102, 556), (103, 372), (104, 1245)], mum5

def pairs(name):
    return [(e["item"], n.main_ref(e)["num"]) for e in n.nclt_entries(fixture(name))]


# Chandigarh: "251/Chd/Hry/2026", "No.148/..." with no space, "J&K" as a place code (a misread one shifted the next item)
assert pairs("nclt_chandigarh_court1.txt")[3:6] == [(101, 174), (102, 253), (103, 148)]
assert pairs("nclt_chandigarh_court1.txt")[-5:-2] == [(115, 263), (116, 160), (117, 161)]
# Hyderabad: "1  CP (IB)" without a dot; "46/230/ 2026" (230 is the section); "IB/96/10/202" / "6" wraps the year
assert pairs("nclt_hyderabad_court2.txt")[:4] == [(1, 46), (2, 232), (3, 234), (4, 198)]
assert (9, 96) in pairs("nclt_hyderabad_court2.txt")
# Jaipur: "CP No. 231/241-" / "242/JPR/2019" wraps in its own column, CA numbers just to the right
assert [p for p in pairs("nclt_jaipur_court1.txt") if p[0] in (1, 103, 204, 205, 213)] == \
    [(1, 726), (103, 195), (204, 30), (205, 231), (213, 3)]
# Delhi III numbers its applications at the margin too ("7   IA(Appeal)-", "14   CA(Appeal)-"): not matters
assert [i for i, _ in pairs("nclt_delhi_court3_part.txt")] == [327, 328, 329, 330, 331]

# Principal Bench's layout mixes IA sub-numbers into the serials: rejected, so the app falls back to item numbers
assert not n.list_ok(n.nclt_entries(fixture("nclt_principal_rejected.txt")))

# Court numbers as the NCLT site writes them
assert [n.court_no(t) for t in ("Mumbai Bench Court-IV", "Kolkata Bench Court II", "Court No. -II", "3")] == [4, 2, 2, 3]

print("cause list tests: all passed")
