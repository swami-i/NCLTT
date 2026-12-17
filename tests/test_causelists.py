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
assert [e["item"] for e in delhi][:10] == [202, 301, 302, 303, 304, 305, 306, 307, 203, 204], [e["item"] for e in delhi][:10]
assert n.list_ok(delhi)

# Principal Bench's layout mixes IA sub-numbers into the serials: rejected, so the app falls back to item numbers
assert not n.list_ok(n.nclt_entries(fixture("nclt_principal_rejected.txt")))

# Court numbers as the NCLT site writes them
assert [n.court_no(t) for t in ("Mumbai Bench Court-IV", "Kolkata Bench Court II", "Court No. -II", "3")] == [4, 2, 2, 3]

print("cause list tests: all passed")
