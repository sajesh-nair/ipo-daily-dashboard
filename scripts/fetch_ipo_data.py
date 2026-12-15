import http.cookiejar
import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
DATA_FILE = "ipo-data.json"

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

GENERIC_WORDS = {
    "india", "indian", "bharat", "national", "global",
    "shree", "shri", "digital", "capital", "finance",
}


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:48] or "ipo-item"


def normalize_name(name):
    s = re.sub(r"[^a-z0-9\s]+", " ", (name or "").lower())
    s = re.sub(r"\b(limited|ltd|india|private|pvt)\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


def find_matching_ipo(ipos, comp_name, sym=""):
    if sym:
        match = next((x for x in ipos if x.get("symbol") == sym), None)
        if match:
            return match
    norm = normalize_name(comp_name)
    if norm:
        match = next((x for x in ipos if normalize_name(x.get("name")) == norm), None)
        if match:
            return match
        words = [w for w in norm.split() if len(w) >= 5 and w not in GENERIC_WORDS]
        if words:
            return next((x for x in ipos if words[0] in normalize_name(x.get("name"))), None)
    return None


def parse_ipo_date(s, today_ist):
    if not s or not isinstance(s, str):
        return None
    # Matches both "08 Dec 2026" and "08-Dec-2026"
    m = re.match(r"^(\d{1,2})[\s\-]+([A-Za-z]{3})(?:[\s\-]+(\d{4}))?$", s.strip())
    if not m:
        return None
    day = int(m.group(1))
    mon = MONTHS.get(m.group(2).title())
    if not mon:
        return None
    if m.group(3):
        yr = int(m.group(3))
    else:
        yr = today_ist.year
        # Handle Dec -> Jan and Jan -> Dec year rollover
        if today_ist.month == 12 and mon <= 2:
            yr += 1
        elif today_ist.month == 1 and mon == 12:
            yr -= 1
    try:
        return datetime(yr, mon, day, tzinfo=IST).date()
    except ValueError:
        return None


def make_nse_opener():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [
        ("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        ("Accept", "application/json, text/plain, */*"),
        ("Accept-Language", "en-US,en;q=0.9"),
        ("Referer", "https://www.nseindia.com/market-data/all-upcoming-issues-ipo"),
    ]
    try:
        opener.open("https://www.nseindia.com/market-data/all-upcoming-issues-ipo", timeout=15).read()
    except Exception as exc:
        print(f"NSE cookie warmup warning: {exc}")
    return opener


def fetch_json(url, opener=None, headers=None):
    req = urllib.request.Request(url, headers=headers or {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    })
    if opener:
        with opener.open(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_nse_current_ipos(opener):
    try:
        data = fetch_json("https://www.nseindia.com/api/ipo-current-issue", opener=opener)
        return data if isinstance(data, list) else []
    except Exception as exc:
        print(f"NSE current IPOs skipped: {exc}")
        return []


def fetch_nse_category_sub(symbol, opener):
    """Fetch QIB, HNI (NII), and Retail subscription multiples from NSE."""
    if not symbol:
        return {}
    url = f"https://www.nseindia.com/api/ipo-active-category?symbol={symbol}"
    try:
        data = fetch_json(url, opener=opener)
        rows = data.get("dataList") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        result = {}
        for r in rows or []:
            cat = str(r.get("category") or r.get("srNo") or "").upper()
            val = r.get("noOfTime")
            if val is None or val == "-":
                continue
            try:
                num = float(str(val).replace(",", "").strip())
            except ValueError:
                continue
            if "QIB" in cat or "QUALIFIED" in cat:
                result["qibSub"] = num
            elif "NII" in cat or "NON INSTITUTIONAL" in cat or "HNI" in cat:
                result.setdefault("hniSub", num)
            elif "RETAIL" in cat or "RII" in cat:
                result["retSub"] = num
        return result
    except Exception as exc:
        print(f"NSE category sub skipped for {symbol}: {exc}")
        return {}


def fetch_investorgain_gmp(now_ist):
    """Fetch live GMP & subscription table from InvestorGain public JSON feed."""
    fy_start = now_ist.year if now_ist.month >= 4 else now_ist.year - 1
    fy_str = f"{fy_start}-{str(fy_start + 1)[-2:]}"
    url = f"https://webnodejs.investorgain.com/cloud/report/data-read/331/1/{now_ist.month}/{now_ist.year}/{fy_str}/0/all"
    try:
        data = fetch_json(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://www.investorgain.com",
            "Referer": "https://www.investorgain.com/",
        })
        rows = data.get("reportTableData") or []
        if not rows:
            print(f"InvestorGain rows fetched: 0 (msg: {data.get('msg')})")
        else:
            print(f"InvestorGain rows fetched: {len(rows)}")
        return rows
    except Exception as exc:
        print(f"InvestorGain fetch skipped: {exc}")
        return []


def fetch_listed_ltp(symbol, opener=None):
    for suffix in ("NS", "BO"):
        try:
            data = fetch_json(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.{suffix}?interval=1d&range=1d"
            )
            price = data["chart"]["result"][0]["meta"].get("regularMarketPrice")
            if price and float(price) > 0:
                return round(float(price), 2)
        except Exception:
            pass
    if opener:
        try:
            q = fetch_json(f"https://www.nseindia.com/api/quote-equity?symbol={symbol}", opener=opener)
            ltp = q.get("priceInfo", {}).get("lastPrice")
            if ltp and float(ltp) > 0:
                return round(float(ltp), 2)
        except Exception:
            pass
    return None


def parse_upper_price(price_band_str):
    nums = re.findall(r"\d+(?:\.\d+)?", str(price_band_str or ""))
    return float(nums[-1]) if nums else None


def recompute_verdict(item):
    if item.get("status") == "LISTED":
        return
    gmp = item.get("gmp")
    upper = item.get("upperPrice") or 0
    gmp_pct = (gmp / upper * 100) if (gmp is not None and upper > 0) else None
    qib = item.get("qibSub")
    total = item.get("totalSub")
    is_closed = item.get("status") == "ALLOTMENT"

    if item.get("board") == "SME":
        if total is not None and total >= 20 and (gmp_pct is None or gmp_pct >= 10):
            item["verdict"] = "MUST APPLY"
        elif total is not None and total < 1 and is_closed:
            item["verdict"] = "AVOID"
        elif total is not None and total < 20 and gmp_pct is not None and gmp_pct < 5:
            item["verdict"] = "AVOID"
    else:
        if (qib is not None and qib >= 5 and gmp_pct is not None and gmp_pct >= 15) or (
            qib is None and total is not None and total >= 20
        ):
            item["verdict"] = "MUST APPLY"
        elif (qib is not None and qib >= 5 and (gmp_pct is None or gmp_pct >= 5)) or (
            qib is None and total is not None and total >= 5
        ):
            item["verdict"] = "CAN APPLY"
        elif total is not None and total < 1 and (is_closed or (gmp_pct is not None and gmp_pct < 3)):
            item["verdict"] = "AVOID"


def reconcile_statuses_by_date(ipos, now_ist):
    today_ist = now_ist.date()
    after_bidding_close = now_ist.hour >= 17

    for item in ipos:
        if item.get("status") == "LISTED":
            continue
        open_d = parse_ipo_date(item.get("opens"), today_ist)
        close_d = parse_ipo_date(item.get("closes"), today_ist)
        list_d = parse_ipo_date(item.get("listingDate"), today_ist)

        if list_d and today_ist >= list_d:
            item["status"] = "LISTED"
            if not item.get("issuePrice") and item.get("upperPrice"):
                item["issuePrice"] = item["upperPrice"]
            if not item.get("priceNow") and item.get("issuePrice"):
                item["priceNow"] = item["issuePrice"]
            if not item.get("listedDate") and item.get("listingDate"):
                item["listedDate"] = re.sub(r"[\s\-]+\d{4}$", "", item["listingDate"])
        elif close_d and (today_ist > close_d or (today_ist == close_d and after_bidding_close)):
            item["status"] = "ALLOTMENT"
            if not item.get("issuePrice") and item.get("upperPrice"):
                item["issuePrice"] = item["upperPrice"]
        elif open_d and close_d and open_d <= today_ist <= close_d:
            item["status"] = "OPEN"


def upsert_nse_issue(ipos, nse_row, opener):
    comp = (nse_row.get("companyName") or "").strip()
    if not comp:
        return
    series = (nse_row.get("series") or "").upper()
    issue_type = (nse_row.get("issueType") or "").upper()

    # Skip non-equity issues (NCDs, Debt, Bonds)
    if any(tag in series or tag in issue_type for tag in ("DEBT", "NCD", "BOND")):
        return

    sym = (nse_row.get("symbol") or "").strip().upper()
    board = "SME" if ("SME" in series or series == "SM" or "EMERGE" in issue_type) else "MAINBOARD"

    target = find_matching_ipo(ipos, comp, sym)
    if not target:
        target = {
            "id": slugify(comp),
            "name": comp,
            "symbol": sym,
            "board": board,
            "status": "OPEN" if "active" in (nse_row.get("status") or "active").lower() else "UPCOMING",
            "sector": nse_row.get("industry") or "Primary Issue",
            "industryTag": "Growth",
            "businessSummary": f"New {board} IPO synced from NSE ({comp}). Review RHP before bidding.",
            "verdict": "WAIT & WATCH",
            "verdictReason": "Newly synced from NSE. Verify RHP financials, GMP & Day 3 QIB hurdle.",
            "priceBand": nse_row.get("issuePrice") or "TBA",
            "upperPrice": parse_upper_price(nse_row.get("issuePrice")),
            "lotSize": int(nse_row.get("lotSize") or 0) or None,
            "minInvest": None,
            "opens": (nse_row.get("issueStartDate") or "TBA")[:11],
            "closes": (nse_row.get("issueEndDate") or "TBA")[:11],
            "gmp": None,
            "totalSub": None,
            "qibSub": None,
            "hniSub": None,
            "retSub": None,
            "financials": [],
            "peers": [],
            "sources": [{"label": "NSE IPO", "url": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo"}],
        }
        if target["upperPrice"] and target["lotSize"]:
            target["minInvest"] = target["upperPrice"] * target["lotSize"]
        ipos.insert(0, target)

    if sym and not target.get("symbol"):
        target["symbol"] = sym
    if nse_row.get("issueStartDate"):
        target["opens"] = nse_row["issueStartDate"][:11]
    if nse_row.get("issueEndDate"):
        target["closes"] = nse_row["issueEndDate"][:11]
    if nse_row.get("issuePrice") and target.get("priceBand") in (None, "", "TBA"):
        target["priceBand"] = nse_row["issuePrice"]
        target["upperPrice"] = parse_upper_price(nse_row["issuePrice"])

    sub = nse_row.get("noOfTime")
    if sub is not None:
        try:
            target["totalSub"] = float(sub)
        except (TypeError, ValueError):
            pass

    cat_subs = fetch_nse_category_sub(sym, opener)
    for k, v in cat_subs.items():
        target[k] = v


def apply_investorgain_gmp(ipos, ig_rows):
    for row in ig_rows:
        if not isinstance(row, dict):
            continue
        raw_name = re.sub(r"<[^>]+>", "", str(row.get("Name") or "")).strip()
        if not raw_name:
            continue
        target = find_matching_ipo(ipos, raw_name)
        if not target:
            continue
        gmp_raw = re.sub(r"[^\d.\-]", "", str(row.get("GMP") or "").split("(")[0])
        if gmp_raw:
            try:
                target["gmp"] = float(gmp_raw)
            except ValueError:
                pass


def main():
    now_ist = datetime.now(IST)
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        ipos = json.load(f)

    # Purge previously synced NCD/Debt entry
    ipos = [
        x for x in ipos
        if not (x.get("name") == "Adani Enterprises Limited" and x.get("upperPrice") == 1000)
    ]

    opener = make_nse_opener()
    current_nse = fetch_nse_current_ipos(opener)
    for nse_row in current_nse:
        if isinstance(nse_row, dict):
            upsert_nse_issue(ipos, nse_row, opener)

    ig_rows = fetch_investorgain_gmp(now_ist)
    if ig_rows:
        apply_investorgain_gmp(ipos, ig_rows)

    # 1. Transition OPEN -> ALLOTMENT -> LISTED by date
    reconcile_statuses_by_date(ipos, now_ist)

    # 2. Promote already-trading ALLOTMENT IPOs to LISTED and refresh LTPs
    for item in ipos:
        if item.get("status") in ("LISTED", "ALLOTMENT") and item.get("symbol"):
            ltp = fetch_listed_ltp(item["symbol"], opener=opener)
            if ltp is not None:
                item["status"] = "LISTED"
                item["priceNow"] = ltp
                if not item.get("issuePrice") and item.get("upperPrice"):
                    item["issuePrice"] = item["upperPrice"]

    # 3. Recompute verdicts across all non-LISTED IPOs after status + data updates
    for item in ipos:
        recompute_verdict(item)

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(ipos, f, indent=2, ensure_ascii=False)
    print("Updated", DATA_FILE, "at", now_ist.strftime("%Y-%m-%d %H:%M:%S IST"))


if __name__ == "__main__":
    main()