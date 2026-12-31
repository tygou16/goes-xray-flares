"""
Download GOES science-quality X-ray data and save small files for the web page.

    python scripts/update_data.py 2017-09 2024-05    chosen months (for a test, up to 6 give a preview)
    python scripts/update_data.py all                everything since December 2008
    python scripts/update_data.py update             the last three months

What it does for each month:
  1. gets the 1-minute flux of the primary GOES satellite from NOAA/NCEI
  2. fills missing or bad minutes with the secondary satellite
  3. gets the flares from NOAA's flare report
  4. asks HEK for the SolarSoft flare pages, the original classes before December 2019, and for locations and
     AR numbers that NOAA does not have
  5. saves two small files in docs/data: 2017-09.bin (flux) and 2017-09.json (flares)

The original files are deleted at the end. Months that did not change are skipped,
so you can run it again at any time, also after it stopped halfway.

Polite download: one file at a time with a pause, few tries, a limit for each run, and nothing is downloaded
again that has not changed.

Written on 2026-12-30. Last updated on 2026-12-31.
"""

import base64
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import netCDF4
import numpy as np

# ---------------------------------------------------------------- settings

FIRST_MONTH = "2008-12"      # start of Solar Cycle 24
MIN_FLUX = 1e-6              # flares below C class (1e-6 W/m2) are left out
PAUSE = 3                    # seconds between two downloads
RETRY_WAITS = [30, 120]      # seconds to wait before the 2nd and 3rd try
LONGEST_WAIT = 600           # if a server asks for a longer wait (in seconds), the run stops
MAX_FILES = 2500             # most files in one run. All data need about 1000

NOAA_8_15 = ("https://www.ncei.noaa.gov/data/goes-space-environment-monitor/access/"
             "science/xrs/goes{sat:02d}/xrsf-l2-avg1m_science/")
NOAA_16_ON = ("https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/"
              "goes/goes{sat}/l2/data/xrsf-l2-avg1m_science/")
FLARE_REPORT = ("https://data.ngdc.noaa.gov/platforms/solar-space-observing-satellites/"
                "goes/multi/l2/data/xrsf-l2-flrpt_science/csv/")
HEK = "https://www.lmsal.com/hek/her?"

# Primary and secondary satellite from each date on.
# Source: Table 5 of NOAA's GOES Flare Report ReadMe. If NOAA changes its primary
# satellite, add a line at the end.
SATELLITES = [
    ("2007-01-01 00:00", 10, 11), ("2009-12-01 00:00", 14, 11),
    ("2010-09-01 00:00", 14, 15), ("2010-10-28 00:00", 15, 14),  # see note
    ("2011-09-01 00:00", 15, 14), ("2012-10-23 16:00", 14, 15),
    ("2012-11-19 16:31", 15, 14), ("2015-01-26 16:01", 15, 13),
    ("2015-05-21 18:00", 14, 13), ("2015-06-09 16:25", 15, 13),
    ("2016-05-03 13:00", 13, 14), ("2016-05-12 17:30", 14, 13),
    ("2016-05-16 17:00", 14, 15), ("2016-06-09 17:30", 15, 13),
    ("2017-08-16 19:15", 13, 14), ("2017-08-23 21:20", 15, 13),
    ("2017-12-12 16:30", 15, 14), ("2019-12-09 17:30", 16, 15),
    ("2021-08-24 00:00", 16, 17), ("2023-01-04 00:00", 16, 18),
    ("2025-04-07 00:00", 18, 19),
]
# Note: from 2010-10-28 to 2011-09-01 NOAA names GOES-15 as primary and secondary.
# GOES-14 is tried here instead. If it has no data, the gaps stay.

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DATA = DOCS / "data"
PREVIEW = ROOT / "preview.html"
AGENT = "goes-sxr-viewer (small non-commercial science page; github.com/%s)" % (
    os.environ.get("GITHUB_REPOSITORY", "local test"))


# Until GOES-16 became the primary satellite, the real-time classes were about 0.7 times the science-quality values.
OLD_CLASSES_UNTIL = "2019-12-09T17:30"
HEK_PARTS = 2           # raise this number when more is taken from HEK: saved months then ask HEK once more


# ---------------------------------------------------------------- polite download

class Stop(Exception):
    """A download failed. The run ends here; finished months are kept."""


downloads = {"files": 0, "bytes": 0}


def get(url, missing_ok=False):
    """Download one file: one at a time, with a pause, and at most three tries."""
    if downloads["files"] >= MAX_FILES:
        raise Stop(f"This run has reached its limit of {MAX_FILES} files.")
    problem = ""
    for wait in [PAUSE] + RETRY_WAITS:
        time.sleep(wait)
        try:
            with urlopen(Request(url, headers={"User-Agent": AGENT}), timeout=120) as r:
                data = r.read()
            downloads["files"] += 1
            downloads["bytes"] += len(data)
            return data
        except HTTPError as e:
            problem = f"error {e.code}"
            if e.code == 404 and missing_ok:
                return None
            if e.code in (401, 403, 404):
                break                                   # trying again would not help
            asked = e.headers.get("Retry-After", "")
            if asked.isdigit():                         # the server asks us to wait
                if int(asked) > LONGEST_WAIT:
                    break
                time.sleep(int(asked))
        except (URLError, IncompleteRead, OSError) as e:
            problem = str(e)
    raise Stop(f"Could not download {url.split('?')[0]} ({problem}).")


listings = {}


def listing(folder):
    """Names and dates of the files in a NOAA folder. {} if there is no such folder."""
    if folder not in listings:
        page = get(folder, missing_ok=True)
        html = page.decode("utf-8", "replace") if page else ""
        listings[folder] = dict(re.findall(
            r'href="([^"/?]+\.(?:nc|csv))"(?:(?!href=).)*?(\d{4}-\d\d-\d\d \d\d:\d\d)',
            html, re.S))
    return listings[folder]


def newest(files, pattern):
    """The file that fits the pattern and has the highest version number."""
    def version(name):
        v = re.search(r"_v([\d-]+)\.", name)
        return [int(n) for n in v.group(1).split("-")] if v else []
    fits = [n for n in files if re.search(pattern, n)]
    return max(fits, key=version) if fits else None


# ---------------------------------------------------------------- X-ray flux

def month_range(month):
    start = datetime.strptime(month, "%Y-%m")
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end


def satellites_by_minute(start, minutes):
    """Number of the primary and of the secondary satellite for each minute."""
    primary = np.zeros(minutes, np.uint8)
    secondary = np.zeros(minutes, np.uint8)
    for date, first, second in SATELLITES:
        since = datetime.strptime(date, "%Y-%m-%d %H:%M")
        i = int((since - start).total_seconds() // 60)
        if i < minutes:
            primary[max(i, 0):] = first
            secondary[max(i, 0):] = second
    return primary, secondary


def top_folder(sat):
    return (NOAA_8_15 if sat <= 15 else NOAA_16_ON).format(sat=sat)


def flux_files(sat, month, whole_years):
    """{day: (address, date of the file)}. Day 0 stands for one file for the whole year."""
    top = top_folder(sat)
    year, mm = month.split("-")
    if whole_years:                      # far fewer downloads for the full archive
        files = listing(top)
        name = newest(files, rf"_y{year}_")
        if name:
            return {0: (top + name, files[name])}
    folder = f"{top}{year}/{mm}/"
    files = listing(folder)
    found = {}
    for day in range(1, 32):
        name = newest(files, rf"_d{year}{mm}{day:02d}_")
        if name:
            found[day] = (folder + name, files[name])
    return found


def variable(d, *names):
    for name in names:
        if name in d.variables:
            return d[name]
    raise KeyError(f"{names[0]} is missing. The file has: {', '.join(d.variables)}")


def bad_bits(flag):
    """The bits of the quality flag that mark minutes to leave out. They differ between the satellites."""
    names = re.split(r"[\s,]+", str(getattr(flag, "flag_meanings", "")).strip())
    masks = getattr(flag, "flag_masks", None)
    if masks is None:
        return ~0                        # no explanation in the file: only 0 is good
    masks = re.findall(r"\d+", masks) if isinstance(masks, str) else np.atleast_1d(masks)
    bits = dict(zip(names, (int(m) for m in masks)))
    if "good_data" in bits:              # the file itself says which bits have to be 0
        return bits["good_data"]
    bad = [m for n, m in bits.items() if re.search("bad|missing|eclips|recover", n.lower())]
    return sum(set(bad)) if bad else ~0


def read_flux(path, start, minutes):
    """Short and long channel on a 1-minute grid. Missing or bad minutes are NaN."""
    grid = np.full((2, minutes), np.nan)
    with netCDF4.Dataset(path) as d:
        d.set_auto_mask(False)
        t = d["time"]
        epoch = datetime.strptime(re.search(r"since (.{10}[ T].{8})", t.units).group(1)
                                  .replace("T", " "), "%Y-%m-%d %H:%M:%S")
        minute = np.round((t[:] + (epoch - start).total_seconds()) / 60)
        inside = (minute >= 0) & (minute < minutes)
        for k, channel in enumerate(("xrsa", "xrsb")):
            flux = variable(d, channel + "_flux", channel[-1] + "_flux")[:].astype(float)
            flag = variable(d, channel + "_flag", channel + "_flags", channel[-1] + "_flags")
            good = np.isfinite(flux) & (flux > 0) & ((flag[:].astype(np.int64) & bad_bits(flag)) == 0)
            use = inside & good
            grid[k, minute[use].astype(int)] = flux[use]
    return grid


kept = {}                                # yearly files stay on disk until the year is done


def load(sat, files, days, start, minutes, tmp):
    grid = np.full((2, minutes), np.nan)
    for day, (url, _) in files.items():
        if day and day not in days:
            continue
        path = kept.get(url)
        if path is None:
            path = Path(tmp) / url.rsplit("/", 1)[1]
            path.write_bytes(get(url))
        if day == 0:
            for old in [u for u in kept if u != url and f"goes{sat:02d}/" in u]:
                kept.pop(old).unlink(missing_ok=True)
            kept[url] = path
        part = read_flux(path, start, minutes)
        grid = np.where(np.isfinite(part), part, grid)
        if day:
            path.unlink()
    return grid


def month_flux(month, primary_files, whole_years, tmp):
    """Flux of the primary satellite, with gaps filled by the secondary one."""
    start, end = month_range(month)
    minutes = int((end - start).total_seconds() // 60)
    primary, secondary = satellites_by_minute(start, minutes)
    day_of = np.arange(minutes) // 1440 + 1

    flux = np.full((2, minutes), np.nan)
    source = np.zeros(minutes, np.uint8)

    def add(sat, wanted, files):
        days = set(day_of[wanted].tolist())
        new = load(int(sat), files, days, start, minutes, tmp)
        use = wanted & np.isfinite(new[1])          # the long channel decides
        flux[:, use] = new[:, use]                  # both channels from one satellite
        source[use] = sat

    for sat in np.unique(primary):
        add(sat, primary == sat, primary_files[int(sat)])
    now = int((datetime.now(timezone.utc).replace(tzinfo=None) - start).total_seconds() // 60)
    past = np.arange(minutes) < now
    for sat in np.unique(secondary):
        gaps = (source == 0) & (secondary == sat) & past
        if gaps.any():
            add(sat, gaps, flux_files(int(sat), month, whole_years))
    return flux, source, primary


def pack(flux, source):
    """Two bytes per value on a log scale (exact to 0.02%), 0 = no data; one byte for the satellite."""
    parts = []
    for channel in (flux[1], flux[0]):              # long first, then short
        with np.errstate(invalid="ignore"):
            code = np.round((np.log10(np.clip(channel, 1e-9, 1e-2)) + 9) / 7 * 65534) + 1
        parts.append(np.where(np.isfinite(channel), code, 0).astype("<u2").tobytes())
    return b"".join(parts) + source.tobytes()


# ---------------------------------------------------------------- flares

def number(text):
    try:
        value = float(text)
        return value if np.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def region(value):
    """NOAA reports write four digits; the full number is 10000 higher."""
    n = int(number(value) or 0)
    return None if n <= 0 else n + 10000 if n < 10000 else n


def flare_file(month):
    """NOAA's flare report for the year. None at the start of a new year, when there is no report yet."""
    files = listing(FLARE_REPORT)
    name = newest(files, rf"_y{month[:4]}_.*\.csv$")
    if not name:                         # the report for all years, if it reaches this month
        first_day = month.replace("-", "") + "01"
        ends = {m[1]: n for n in files if (m := re.search(r"_s\d+_e(\d{8})_.*\.csv$", n)) and m[1] >= first_day}
        name = ends[max(ends)] if ends else None
    if name:
        return name, files[name]
    if int(month[:4]) >= datetime.now(timezone.utc).year:
        return None
    raise Stop("The flare report was not found in NOAA's folder.")


reports = {}


def read_flares(month):
    name, _ = flare_file(month)
    if name not in reports:
        reports.clear()
        reports[name] = get(FLARE_REPORT + name).decode("utf-8")
    rows = csv.DictReader(reports[name].splitlines())
    missing = {"time", "flare_class", "xrsb_irrad", "active_region",
               "flare_loc_swpc_hgs_lat"} - set(rows.fieldnames or [])
    if missing:
        raise Stop(f"The columns of the flare report have changed. Missing: {', '.join(sorted(missing))}.")
    flares = []
    for row in rows:
        if not row["time"].startswith(month) or (number(row["xrsb_irrad"]) or 0) < MIN_FLUX:
            continue
        clean = lambda key: row[key][:16].replace(" ", "T")
        flare = {
            "id": row["flare_id"].split(".")[0],
            "start": clean("start_time"), "peak": clean("time"), "end": clean("end_time"),
            "class": row["flare_class"], "flux": number(row["xrsb_irrad"]),
            "sat": row["xrsb_irrad_source"], "bg": number(row["background_irrad"]),
            "to_peak": number(row["integrated_irrad_peak"]),
            "to_end": number(row["integrated_irrad_end"]),
            "seq": int(number(row["sequential_flare_num"]) or 1),
            "ar": region(row["active_region"]), "loc": [],
        }
        for source, column in (("SWPC", "flare_loc_swpc_hgs"), ("GOES XRS", "flare_loc_xrs_hgs")):
            lat, lon = number(row[column + "_lat"]), number(row[column + "_lon"])
            if lat is not None and lon is not None:
                flare["loc"].append([source, round(lat), round(lon)])
        flares.append(flare)
    flares.sort(key=lambda f: f["peak"])
    # Two satellites can report the same flare with different values.
    for a, b in zip(flares, flares[1:]):
        if a["sat"] != b["sat"] and minutes_between(a["peak"], b["peak"]) <= 10:
            a["double"] = b["double"] = True
    return flares


def minutes_between(a, b):
    a, b = (datetime.strptime(x[:16], "%Y-%m-%dT%H:%M") for x in (a, b))
    return abs((a - b).total_seconds()) / 60


hek_works = True


def ask_hek(month, source):
    start, end = month_range(month)
    events, page = [], 1
    while True:
        answer = json.loads(get(HEK + urlencode({
            "cosec": 2, "cmd": "search", "type": "column", "event_type": "fl",
            "event_starttime": (start - timedelta(days=1)).isoformat(),
            "event_endtime": (end + timedelta(days=1)).isoformat(),
            "event_coordsys": "helioprojective",
            "x1": -1200, "x2": 1200, "y1": -1200, "y2": 1200,
            "result_limit": 500, "page": page,
            "param0": "FRM_Name", "op0": "=", "value0": source,
            "return": "event_starttime,event_peaktime,ar_noaanum,hgs_x,hgs_y,fl_goescls"})).decode("utf-8", "replace"))
        events += [e for e in answer["result"] if e.get("event_peaktime")]
        if answer.get("overmax") not in (True, "true") or page >= 20:
            return events
        page += 1


def add_hek(month, flares):
    """Add the link to the SolarSoft flare page and the original class. Fill in missing locations and AR numbers."""
    global hek_works
    if not hek_works:
        return False
    try:
        events = ask_hek(month, "SSW Latest Events")
    except (Stop, ValueError, KeyError) as e:
        print(f"   HEK did not answer ({e}). Continuing without it.")
        hek_works = False
        return False
    for flare in flares:
        near = [(minutes_between(flare["peak"], e["event_peaktime"]), i) for i, e in enumerate(events)]
        if not near or min(near)[0] > 5:
            continue
        event = events[min(near)[1]]
        flare["ssw"] = re.sub(r"\D", "", event["event_starttime"][:16])
        old = re.fullmatch(r"([ABCMX])(\d+(?:\.\d+)?)", str(event.get("fl_goescls") or "").strip().upper())
        if old and flare["peak"] < OLD_CLASSES_UNTIL:
            old = f"{old[1]}{float(old[2]):.1f}"
            if old != flare["class"]:
                flare["old"] = old
        if not flare["ar"]:
            flare["ar"] = region(event.get("ar_noaanum"))
        lat, lon = number(event.get("hgs_y")), number(event.get("hgs_x"))
        if lat is not None and lon is not None and (lat or lon):
            at = 1 if flare["loc"] and flare["loc"][0][0] == "SWPC" else 0
            flare["loc"].insert(at, ["SolarSoft", round(lat), round(lon)])
    return True


# ---------------------------------------------------------------- one month

def build_month(month, index, whole_years, tmp):
    start, end = month_range(month)
    primary, _ = satellites_by_minute(start, int((end - start).total_seconds() // 60))
    files = {int(s): flux_files(int(s), month, whole_years) for s in np.unique(primary)}
    if not any(files.values()):
        print(f"{month}: no flux files at NOAA yet")
        return
    names = sorted((url.rsplit("/", 1)[1], date) for f in files.values() for url, date in f.values())
    report = flare_file(month)
    if not report:                       # wait, so that the page does not say "No flares"
        print(f"{month}: no flare report at NOAA yet")
        return
    check, report = short_hash(names), short_hash(report)
    old = index["months"].get(month)
    same_flux = old and old["check"] == check and (DATA / f"{month}.bin").exists()
    if same_flux and old["report"] == report and old["hek"] == HEK_PARTS:
        print(f"{month}: no change")
        return
    if same_flux:                        # only the flare report is newer, or HEK is missing: keep the flux
        flares = read_flares(month)
        hek_ok = add_hek(month, flares)
        if not hek_ok and old["hek"]:
            return                       # keep the saved list with its links, and try again next time
        text = flare_text(flares)
        news = short_hash(text) != old["list"]
        if news:
            save(DATA / f"{month}.json", text.encode())
        old.update(report=report, hek=HEK_PARTS if hek_ok else 0, list=short_hash(text), flares=len(flares))
        save_index(index, news)
        print(f"{month}: " + (f"flare list updated, {len(flares)} flares" if news else "no change"))
        if news:
            compare_classes(flares)
        return

    flux, source, primary = month_flux(month, files, whole_years, tmp)
    have = source > 0
    if not have.any():
        print(f"{month}: no usable data at NOAA yet")
        return
    flares = read_flares(month)
    hek_ok = add_hek(month, flares)
    text = flare_text(flares)

    # Everything is checked and complete: only now replace the old files.
    DATA.mkdir(parents=True, exist_ok=True)
    save(DATA / f"{month}.bin", pack(flux, source))
    save(DATA / f"{month}.json", text.encode())
    last = start + timedelta(minutes=int(np.flatnonzero(have)[-1]))
    versions = sorted({f"g{m[1]} v{m[2]}" for n, _ in names if (m := re.search(r"_g(\d+)_.*_v([\d-]+)\.nc", n))})
    index["months"][month] = {"check": check, "report": report, "list": short_hash(text),
                              "hek": HEK_PARTS if hek_ok else 0, "flares": len(flares),
                              "last": last.strftime("%Y-%m-%dT%H:%M"),
                              "noaa": ", ".join(versions)}
    save_index(index)

    upto = int(np.flatnonzero(have)[-1]) + 1
    filled = (have & (source != primary)).sum() / upto * 100
    empty = (~have[:upto]).sum() / upto * 100
    print(f"{month}: {len(flares)} flares, {filled:.2f}% filled from the secondary satellite, "
          f"{empty:.2f}% without data")
    for f in sorted(flares, key=lambda f: -(f["flux"] or 0))[:3]:
        print(f"   {f['peak']}  {f['class']:6} AR {f['ar'] or '-'}  "
              + "  ".join(f"{s}: {place(lat, lon)}" for s, lat, lon in f["loc"]))
    compare_locations(flares)
    compare_classes(flares)


def short_hash(value):
    return hashlib.sha1(json.dumps(value).encode()).hexdigest()[:12]


def flare_text(flares):
    return json.dumps(flares, separators=(",", ":"))


def place(lat, lon):
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'W' if lon >= 0 else 'E'}{abs(lon):02d}"


def compare_locations(flares):
    """NOAA and SolarSoft should agree. If not, the signs of the angles may differ."""
    both = [f["loc"] for f in flares if len(f["loc"]) > 1
            and f["loc"][0][0] == "SWPC" and f["loc"][1][0] == "SolarSoft"]
    if both:
        same = sum(abs(a[1] - b[1]) <= 15 and abs(a[2] - b[2]) <= 15 for a, b, *_ in both)
        print(f"   Locations: SWPC and SolarSoft agree within 15 degrees for {same} of {len(both)} flares")
        if same < len(both) / 2:
            print("   WARNING: most locations disagree. Please check the signs (N/S, E/W).")


def compare_classes(flares):
    """The original classes should be about 0.7 times the new ones."""
    flux = lambda c: float(c[1:]) * 10.0 ** ("ABCMX".index(c[0]) - 8)
    ratios = sorted(flux(f["old"]) / f["flux"] for f in flares if f.get("old"))
    if ratios:
        print(f"   Original classes: found for {len(ratios)} of {len(flares)} flares, "
              f"typically {ratios[len(ratios) // 2]:.2f} times the new value")


def save(path, data):
    part = path.with_suffix(".part")
    part.write_bytes(data)
    part.replace(path)


def save_index(index, news=True):
    if news:                             # this date is shown on the page as "Last updated on ..."
        index["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    index["primary"] = [[date.replace(" ", "T"), first] for date, first, _ in SATELLITES]
    index["months"] = dict(sorted(index["months"].items()))
    save(DATA / "index.json", json.dumps(index).encode())


# ---------------------------------------------------------------- preview

def make_preview(months, index):
    """One file with the page and the data inside, to open with a double click."""
    months = [m for m in months if (DATA / f"{m}.bin").exists()]
    data = {"index": {"updated": index["updated"], "primary": index["primary"],
                      "weekly": index.get("weekly", False), "months": {m: index["months"][m] for m in months}}}
    for m in months:
        data[m] = {"flux": base64.b64encode((DATA / f"{m}.bin").read_bytes()).decode(),
                   "flares": json.loads((DATA / f"{m}.json").read_text())}
    page = (DOCS / "index.html").read_text(encoding="utf-8")
    picture = base64.b64encode((DOCS / "title.jpg").read_bytes()).decode()
    page = page.replace("url(title.jpg)", f"url(data:image/jpeg;base64,{picture})")
    icon = base64.b64encode((DOCS / "icon.png").read_bytes()).decode()
    page = page.replace('href="icon.png"', f'href="data:image/png;base64,{icon}"')
    page = re.sub(r"<!-- visitor counter -->\n<script.*?</script>\n", "", page, flags=re.S)     # do not count the preview
    inside = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    for link, text in (
        ('<link rel="stylesheet" href="lib/uPlot.min.css">', "<style>" + (DOCS / "lib/uPlot.min.css").read_text() + "</style>"),
        ('<script src="lib/uPlot.iife.min.js"></script>',
         "<script>" + (DOCS / "lib/uPlot.iife.min.js").read_text() + "</script>\n"
         "<script>window.GOES_DATA = " + inside + ";</script>"),
    ):
        if link not in page:
            print(f"No preview: this line is missing in docs/index.html: {link}")
            return
        page = page.replace(link, text)
    PREVIEW.write_text(page, encoding="utf-8")
    print(f"Preview: {PREVIEW.name} ({PREVIEW.stat().st_size / 1e6:.1f} MB). Open it with a double click.")


# ---------------------------------------------------------------- start

def months_between(first, last):
    out, m = [], first
    while m <= last:
        out.append(m)
        m = month_range(m)[1].strftime("%Y-%m")
    return out


def main(words):
    today = datetime.now(timezone.utc).strftime("%Y-%m")
    whole_years = words == ["all"]
    if whole_years:
        months = months_between(FIRST_MONTH, today)
    elif words == ["update"]:
        months = months_between(FIRST_MONTH, today)[-3:]
    elif words and all(re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", w) for w in words):
        months = sorted(set(words))
        if months[0] < FIRST_MONTH or months[-1] > today:
            sys.exit(f"Please choose months from {FIRST_MONTH} to {today}.")
    else:
        sys.exit("Please give months such as 2017-09, or the word all, or the word update.")

    index = {"months": {}}
    if (DATA / "index.json").exists():
        index = json.loads((DATA / "index.json").read_text())

    automatic = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    if automatic and not index.get("full"):
        print("The weekly update starts by itself after the first complete run with the word all. Nothing to do yet.")
        return

    problem, not_done, in_a_row = None, [], 0
    with tempfile.TemporaryDirectory() as tmp:       # the originals are deleted at the end
        try:
            for month in months:
                try:
                    build_month(month, index, whole_years, tmp)
                    in_a_row = 0
                except Stop:
                    raise
                except Exception as e:           # something unusual in this month: go on with the others
                    not_done.append(month)
                    in_a_row += 1
                    print(f"{month}: NOT DONE, {type(e).__name__}: {e}")
                    if in_a_row == 1:
                        traceback.print_exc(file=sys.stdout)
                    if in_a_row > 12:
                        raise Stop("More than 12 months in a row could not be read. Please send the lines above to Claude.")
        except Stop as e:
            problem = e
    if not problem and not not_done and whole_years and not index.get("full"):
        index["full"] = True             # from now on the weekly update works
        save_index(index, news=False)
    if not problem and automatic and not index.get("weekly"):
        index["weekly"] = True           # the page then says "Data updated weekly"
        save_index(index, news=False)
    if len(months) <= 6 and words != ["update"] and any(m in index["months"] for m in months):
        make_preview(months, index)
    print(f"Downloaded {downloads['files']} files, {downloads['bytes'] / 1e6:.1f} MB.")
    if problem:
        sys.exit(f"STOPPED: {problem}\nFinished months are saved. Run it again later to continue.")
    if not_done:
        sys.exit(f"NOT DONE: {', '.join(not_done)}\nAll other months are saved. Please send the lines about these months to Claude.")


if __name__ == "__main__":
    main(sys.argv[1:])
