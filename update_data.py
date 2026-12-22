"""Read the tracking sheet, check it, and write site_data.json for the dashboard.

The sheet is downloaded through its share link, so it must be set to
"Anyone with the link: Viewer". SHEET_ID is the long code in its address.
Company names and report numbers are not written to the site.

Test with a local copy:  python update_data.py path/to/sheet.xlsx
"""
import io
import json
import os
import re
import sys
import urllib.request
from collections import defaultdict
from datetime import date, datetime

import openpyxl

COUNTIES = ["Beaver", "Box Elder", "Cache", "Carbon", "Daggett", "Davis", "Duchesne",
            "Emery", "Garfield", "Grand", "Iron", "Juab", "Kane", "Millard", "Morgan",
            "Piute", "Rich", "Salt Lake", "San Juan", "Sanpete", "Sevier", "Summit",
            "Tooele", "Uintah", "Utah", "Wasatch", "Washington", "Wayne", "Weber"]
STATUSES = ["Identified", "In Progress", "Implemented", "Not implementing"]
SITE_COLS = ["Report number", "County", "Assessment date"]
REC_COLS = ["Report number", "Recommendation", "Measure type", "Status", "Gas savings (MMBtu/yr)",
            "Electric savings (kWh/yr)", "Cost savings ($/yr)", "Implementation cost ($)"]
CO2, NOX = "CO2 savings (tons/yr)", "NOx savings (lb/yr)"


def download():
    sheet_id = os.environ.get("SHEET_ID", "").strip()
    if not sheet_id:
        sys.exit("The SHEET_ID secret is missing.")
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx"
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            body = r.read()
    except OSError as e:
        sys.exit(f"Could not download the sheet ({type(e).__name__}). Check SHEET_ID and the share setting.")
    if not body.startswith(b"PK"):
        sys.exit("Google asked for a sign-in. Set the sheet to 'Anyone with the link: Viewer'.")
    return io.BytesIO(body)


def table(wb, tab, required):
    """Return [(row number, {header: value})], skipping empty rows."""
    if tab not in wb.sheetnames:
        sys.exit(f"The '{tab}' tab is missing.")
    rows = wb[tab].iter_rows(values_only=True)
    head = [str(h or "").strip() for h in next(rows, [])]
    missing = [c for c in required if c not in head]
    if missing:
        sys.exit(f"{tab}: missing column(s) {', '.join(missing)}")
    return [(n, dict(zip(head, r))) for n, r in enumerate(rows, 2)
            if any(v is not None and str(v).strip() for v in r)]


def text(v):
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


def number(v):
    """None if blank, float if a number, ValueError otherwise."""
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[$,\s]", "", text(v))
    return float(s) if s else None


def year(v):
    if isinstance(v, (datetime, date)):
        return v.year
    for f in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text(v), f).year
        except ValueError:
            pass
    return None


def build(wb, cfg):
    fix, check, sites, recs = [], [], {}, []
    f = cfg["factors"]
    counties = {c.lower(): c for c in COUNTIES}
    statuses = {s.lower(): s for s in STATUSES}

    def num(where, r, col):
        try:
            return number(r.get(col))
        except ValueError:
            fix.append(f"{where}: '{col}' is not a number")
            return None

    for n, r in table(wb, "Assessments", SITE_COLS):
        w, rid = f"Assessments row {n}", text(r["Report number"]).upper()
        c = counties.get(re.sub(r" county$", "", text(r["County"]).lower()))
        y = year(r["Assessment date"])
        if not rid:
            fix.append(f"{w}: no report number")
        elif rid in sites:
            fix.append(f"{w}: this report number is already listed above")
        if not c:
            fix.append(f"{w}: County is not a Utah county")
        if not y or not 2000 <= y <= 2100:
            fix.append(f"{w}: Assessment date is not a date like 9/30/2026")
        sites[rid] = {"county": c, "year": y, "row": n, "id": len(sites),
                      "gas": num(w, r, "Annual gas use (MMBtu/yr)"),
                      "kwh": num(w, r, "Annual electricity use (kWh/yr)")}

    seen, saved = {}, defaultdict(lambda: {"gas": 0.0, "kwh": 0.0})
    for n, r in table(wb, "Recommendations", REC_COLS):
        w, rid = f"Recommendations row {n}", text(r["Report number"]).upper()
        st = statuses.get(text(r["Status"]).lower())
        site = sites.get(rid)
        if site is None:
            fix.append(f"{w}: this report number is not on the Assessments tab")
        if st is None:
            fix.append(f"{w}: Status must be one of {', '.join(STATUSES)}")
        name = text(r["Recommendation"])
        if not name:
            fix.append(f"{w}: Recommendation is empty")
        kind = text(r["Measure type"])
        if not kind:
            check.append(f"{w}: Measure type is empty, shown as Process and other")
        gas, kwh, cost, impl = (num(w, r, c) for c in REC_COLS[4:])
        if cost is None:
            check.append(f"{w}: Cost savings is empty, counted as 0")
        gas, kwh, cost = gas or 0, kwh or 0, cost or 0
        co2, nox = num(w, r, CO2), num(w, r, NOX)
        if co2 is None:
            co2 = (gas * f["gas_co2_lb_per_mmbtu"] + kwh * f["electric_co2_lb_per_kwh"]) / 2000
        if nox is None:
            nox = gas * f["gas_nox_lb_per_mmbtu"] + kwh * f["electric_nox_lb_per_kwh"]
        key = (gas, kwh, cost, impl)
        if cost and key in seen and seen[key][1] != rid:
            check.append(f"{w}: same numbers as row {seen[key][0]} at another site")
        seen.setdefault(key, (n, rid))
        if site is None:
            continue
        saved[rid]["gas"] += gas
        saved[rid]["kwh"] += kwh
        recs.append({"site": site["id"], "year": site["year"], "county": site["county"], "status": st,
                     "type": kind or "Process and other", "name": name[:1].upper() + name[1:],
                     "gas": round(gas), "kwh": round(kwh), "cost": round(cost),
                     "impl": None if impl is None else round(impl),
                     "co2": round(co2, 2), "nox": round(nox, 2)})
    for rid, s in sites.items():
        for k, label in (("gas", "gas"), ("kwh", "electric")):
            if s[k] and saved[rid][k] > s[k]:
                check.append(f"Assessments row {s['row']}: combined {label} savings exceed annual use")
        if rid not in saved:
            check.append(f"Assessments row {s['row']}: no recommendations listed")
    if not recs:
        fix.append("Recommendations: no rows found")
    return recs, fix, check


def main():
    with open("config.json", encoding="utf-8") as f:
        cfg = json.load(f)
    source = sys.argv[1] if len(sys.argv) > 1 else download()
    recs, fix, check = build(openpyxl.load_workbook(source, data_only=True), cfg)
    for m in check:
        print("CHECK ", m)
    for m in fix:
        print("FIX   ", m)
    if fix:
        sys.exit(f"{len(fix)} problem(s) to fix in the sheet. The site was not changed.")
    out = {"title": cfg["title"], "subtitle": cfg["subtitle"],
           "checked": date.today().isoformat(), "recs": recs}
    with open("site_data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, indent=0)
    print(f"site_data.json written: {len(recs)} recommendations.")


if __name__ == "__main__":
    main()
