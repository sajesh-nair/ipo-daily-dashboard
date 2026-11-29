import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))
DATA_FILE = "ipo-data.json"

LISTED_SYMBOLS = {
    "watrana-rentals": ("WATRANA", "NS"),
    "mahanadi-coalfields": ("MAHACOAL", "NS"),
    "crystal-crop": ("CRYSTALCP", "NS"),
    "hgs-india": ("HGSINDIALT", "NS"),
    "bls-polymers": ("BLSPOLY", "NS"),
    "bombay-coated": ("BCSSL", "NS"),
    "maxwell-eng": ("MAXWELL", "NS"),
    "vedant-poly": ("VPFL", "NS"),
    "antala-ind": ("ANTALA", "BO"),
}


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:48] or "ipo-item"


def fetch_json(url, headers=None):
    req = urllib.request.Request(
        url,
        headers=headers or {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_nse_active_ipos():
    try:
        return fetch_json(
            "https://www.nseindia.com/api/ipo-current-issue",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json",
                "Referer": "https://www.nseindia.com/market-data/all-upcoming-issues-ipo",
            },
        )
    except Exception as exc:
        print(f"NSE IPO fetch skipped: {exc}")
        return []


def fetch_listed_ltp(symbol, suffix):
    try:
        data = fetch_json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.{suffix}?interval=1d&range=1d"
        )
        meta = data["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        if price and float(price) > 0:
            return round(float(price), 2)
    except Exception:
        pass

    if suffix == "NS":
        try:
            q = fetch_json(
                f"https://www.nseindia.com/api/quote-equity?symbol={symbol}",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Accept": "application/json",
                    "Referer": f"https://www.nseindia.com/get-quotes/equity?symbol={symbol}",
                },
            )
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

    if item.get("board") == "SME":
        if total is not None and total >= 20 and (gmp_pct is None or gmp_pct >= 10):
            item["verdict"] = "MUST APPLY"
        elif total is not None and total < 20 and gmp_pct is not None and gmp_pct < 5:
            item["verdict"] = "AVOID"
    else:
        if qib is not None and qib >= 5 and gmp_pct is not None and gmp_pct >= 15:
            item["verdict"] = "MUST APPLY"
        elif qib is not None and qib >= 5 and (gmp_pct is None or gmp_pct >= 5):
            item["verdict"] = "CAN APPLY"


def upsert_nse_issue(ipos, nse_row):
    comp = (nse_row.get("companyName") or "").strip()
    if not comp:
        return
    sym = (nse_row.get("symbol") or "").strip().upper()
    series = (nse_row.get("series") or "").upper()
    board = "SME" if ("SME" in series or "EMERGE" in (nse_row.get("issueType") or "").upper()) else "MAINBOARD"

    # Match existing IPO by first significant word or symbol
    first_word = comp.split()[0].lower()
    target = next((x for x in ipos if x.get("symbol") == sym or first_word in x["name"].lower()), None)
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
    sub = nse_row.get("noOfTime")
    if sub is not None:
        try:
            target["totalSub"] = float(sub)
        except (TypeError, ValueError):
            pass
    recompute_verdict(target)


def main():
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        ipos = json.load(f)

    nse_issues = fetch_nse_active_ipos()
    if isinstance(nse_issues, list):
        for nse_row in nse_issues:
            if isinstance(nse_row, dict):
                upsert_nse_issue(ipos, nse_row)

    for item in ipos:
        if item.get("status") == "LISTED":
            sym_info = LISTED_SYMBOLS.get(item.get("id"))
            if not sym_info and item.get("symbol"):
                sym_info = (item["symbol"], "BO" if item.get("board") == "SME" else "NS")
            if sym_info:
                ltp = fetch_listed_ltp(sym_info[0], sym_info[1])
                if ltp is not None:
                    item["priceNow"] = ltp

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(ipos, f, indent=2, ensure_ascii=False)
    print("Updated", DATA_FILE, "at", datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"))


if __name__ == "__main__":
    main()
