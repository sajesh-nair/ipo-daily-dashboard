import http.cookiejar
import json
import re
import urllib.request
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser

IST = timezone(timedelta(hours=5, minutes=30))
DATA_FILE = "ipo-data.json"

MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

GENERIC_WORDS = {
    "india", "indian", "bharat", "national", "global",
    "shree", "shri", "digital", "capital", "finance",
    "tech", "technologies", "industries", "infra", "power",
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


class RichTableParser(HTMLParser):
    """Extracts HTML tables and the first relevant href link in each row."""
    def __init__(self, base_url=""):
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.in_table = False
        self.in_td = False
        self.tables = []
        self.current_table = []
        self.current_row = []
        self.current_cell = []
        self.row_link = None

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag == "table":
            self.in_table = True
            self.current_table = []
        elif tag == "tr" and self.in_table:
            self.current_row = []
            self.row_link = None
        elif tag in ("td", "th") and self.in_table:
            self.in_td = True
            self.current_cell = []
        elif tag == "a" and self.in_td and not self.row_link:
            href = (attrs_dict.get("href") or "").strip()
            if href.startswith("http"):
                self.row_link = href
            elif href.startswith("/") and self.base_url:
                self.row_link = self.base_url + href

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.in_td:
            self.in_td = False
            text = re.sub(r"\s+", " ", "".join(self.current_cell)).strip()
            self.current_row.append(text)
        elif tag == "tr" and self.in_table and self.current_row:
            self.current_table.append({"cells": self.current_row, "link": self.row_link})
        elif tag == "table" and self.in_table:
            self.in_table = False
            if self.current_table:
                self.tables.append(self.current_table)

    def handle_data(self, data):
        if self.in_td:
            self.current_cell.append(data)


def slugify(name):
    s = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return s[:48] or "ipo-item"


def normalize_name(name):
    s = re.sub(r"[^a-z0-9\s]+", " ", (name or "").lower())
    s = re.sub(r"\b(limited|ltd|india|private|pvt|ipo|sme|mainboard)\b", "", s)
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


def add_business_days(start_date, num_days):
    cur = start_date
    added = 0
    while added < num_days:
        cur += timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    return cur


def parse_ipo_date(s, today_ist):
    if not s or not isinstance(s, str):
        return None
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s.strip(), flags=re.I)
    m = re.match(r"^(\d{1,2})[\s\-]+([A-Za-z]{3})(?:[\s\-]+(\d{4}))?$", cleaned)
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
        if today_ist.month == 12 and mon <= 2:
            yr += 1
        elif today_ist.month == 1 and mon == 12:
            yr -= 1
    try:
        return datetime(yr, mon, day, tzinfo=IST).date()
    except ValueError:
        return None


def parse_zerodha_date_range(text):
    """Parse '15th – 17th Dec 2026' or '30th Nov – 2nd Dec 2026' into (opens, closes)."""
    if not text or "announced" in text.lower():
        return None, None
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.I)
    # Pattern 1: "15 – 17 Dec 2026"
    m = re.search(r"(\d{1,2})\s*[–\-]\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", cleaned)
    if m:
        d1, d2, mon, yr = m.groups()
        return f"{int(d1):02d}-{mon.title()}-{yr}", f"{int(d2):02d}-{mon.title()}-{yr}"
    # Pattern 2: "30 Nov – 2 Dec 2026"
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s*[–\-]\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", cleaned)
    if m:
        d1, mon1, d2, mon2, yr = m.groups()
        yr1 = int(yr) - 1 if (mon1.title() == "Dec" and mon2.title() == "Jan") else int(yr)
        return f"{int(d1):02d}-{mon1.title()}-{yr1}", f"{int(d2):02d}-{mon2.title()}-{yr}"
    return None, None


def parse_float(text):
    if text is None:
        return None
    cleaned = str(text).split("(")[0].replace(",", "").replace("x", "").replace("X", "").strip()
    if cleaned in ("", "-", "--", "–", "N/A", "NA", "TBA"):
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)", cleaned)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def parse_upper_price(price_band_str):
    nums = re.findall(r"\d+(?:\.\d+)?", str(price_band_str or ""))
    return float(nums[-1]) if nums else None


def make_nse_opener():
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [
        ("User-Agent", HEADERS["User-Agent"]),
        ("Accept", "application/json, text/plain, */*"),
        ("Accept-Language", "en-US,en;q=0.9"),
        ("Referer", "https://www.nseindia.com/market-data/all-upcoming-issues-ipo"),
    ]
    try:
        opener.open("https://www.nseindia.com/market-data/all-upcoming-issues-ipo", timeout=15).read()
    except Exception as exc:
        print(f"NSE cookie warmup warning: {exc}")
    return opener


def fetch_text(url, opener=None, headers=None):
    req = urllib.request.Request(url, headers=headers or HEADERS)
    if opener:
        with opener.open(req, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def fetch_json(url, opener=None, headers=None):
    return json.loads(fetch_text(url, opener=opener, headers=headers))


# --- LAYER 1: ZERODHA PRIMARY SYNC (ALL EXCHANGES + UPCOMING + BSE SME) ---

def sync_zerodha_ipo_list(ipos):
    """Fetch Live, Upcoming (scheduled), and recent Closed IPOs from zerodha.com/ipo/."""
    url = "https://zerodha.com/ipo/"
    detail_links = {}
    synced = 0
    try:
        html = fetch_text(url)
        parser = RichTableParser(base_url="https://zerodha.com")
        parser.feed(html)
        status_map = ["OPEN", "UPCOMING", "ALLOTMENT"]

        for idx, table in enumerate(parser.tables[:3]):
            default_status = status_map[idx]
            rows = table[1:]
            # Limit closed table to the 15 most recent issues to keep runtime fast
            if default_status == "ALLOTMENT":
                rows = rows[:15]

            for row in rows:
                cells = [c.strip() for c in row["cells"] if c.strip()]
                if len(cells) < 3:
                    continue
                stock_cell = cells[0]
                date_cell = next((c for c in cells[1:] if "202" in c and ("–" in c or "-" in c)), "")
                if not date_cell:
                    # Skip "To be announced" pipeline rumors without dates
                    continue

                # Parse "ATOMBERG Mainboard Atomberg Technologies" or "ADD SME Alps Digital Devices"
                m = re.match(r"^([A-Z0-9&\-]+)\s+(Mainboard|SME)\s+(.+)$", stock_cell, re.I)
                if not m:
                    continue
                sym, board_raw, name = m.group(1).upper(), m.group(2).upper(), m.group(3).strip()
                board = "SME" if board_raw == "SME" else "MAINBOARD"
                opens, closes = parse_zerodha_date_range(date_cell)
                if not opens or not closes:
                    continue

                price_cell = next((c for c in cells[1:] if "₹" in c), "TBA")
                price_clean = re.sub(r"Listing gain.*", "", price_cell, flags=re.I).strip()
                list_cell = next((c for c in cells[1:] if re.match(r"^\d{1,2}\s+[A-Za-z]{3}\s+\d{4}$", c)), None)

                target = find_matching_ipo(ipos, name, sym)
                if not target:
                    target = {
                        "id": slugify(name),
                        "name": name,
                        "symbol": sym,
                        "board": board,
                        "status": default_status,
                        "sector": "Primary Issue",
                        "industryTag": "Growth",
                        "businessSummary": f"{board} IPO ({name}). Synced from Zerodha & NSE.",
                        "verdict": "WAIT & WATCH",
                        "verdictReason": "Synced from Zerodha. Awaiting subscription & GMP signals.",
                        "priceBand": price_clean,
                        "upperPrice": parse_upper_price(price_clean),
                        "lotSize": None,
                        "minInvest": None,
                        "opens": opens,
                        "closes": closes,
                        "listingDate": list_cell,
                        "gmp": None,
                        "totalSub": None,
                        "qibSub": None,
                        "hniSub": None,
                        "retSub": None,
                        "financials": [],
                        "peers": [],
                        "sources": [],
                    }
                    ipos.insert(0, target)
                else:
                    if sym and not target.get("symbol"):
                        target["symbol"] = sym
                    target["opens"] = opens
                    target["closes"] = closes
                    if list_cell:
                        target["listingDate"] = list_cell
                    if price_clean and price_clean != "TBA":
                        target["priceBand"] = price_clean
                        target["upperPrice"] = parse_upper_price(price_clean)

                if row["link"] and "/ipo/" in row["link"]:
                    detail_links[target["id"]] = row["link"]
                synced += 1
        print(f"Zerodha IPO rows synced: {synced} (detail links: {len(detail_links)})")
    except Exception as exc:
        print(f"Zerodha list sync skipped: {exc}")
    return detail_links


# --- LAYER 2: ZERODHA DETAIL PAGE ENRICHMENT (SUBS + DRHP + PEERS + RISKS) ---

def enrich_from_zerodha_detail(item, detail_url):
    """Fetch exact Lot Size, Subscription, Financials (numeric), Peers, Promoters, Objects & Risks."""
    try:
        html = fetch_text(detail_url)
    except Exception:
        return False

    enriched = False
    plain_line = re.sub(r"<[^>]+>", " ", html)
    plain_line = re.sub(r"\s+", " ", plain_line)

    # 1. Lot size & Min Invest from tag-stripped text
    m_lot = re.search(r"Lot size\s*([\d,]+)\s*[–—\-]?\s*₹\s*([\d,]+)", plain_line, re.I)
    if m_lot:
        item["lotSize"] = int(m_lot.group(1).replace(",", ""))
        item["minInvest"] = int(m_lot.group(2).replace(",", ""))
        enriched = True
    else:
        m_qty = re.search(r"Lot size\s*([\d,]+)", plain_line, re.I)
        if m_qty:
            lot = int(m_qty.group(1).replace(",", ""))
            item["lotSize"] = lot
            if item.get("upperPrice"):
                item["minInvest"] = int(lot * item["upperPrice"])
            enriched = True

    parser = RichTableParser(base_url="https://zerodha.com")
    parser.feed(html)

    fin_by_period = {}

    for table in parser.tables:
        if len(table) < 2:
            continue
        hdr = [h.lower() for h in table[0]["cells"]]
        hdr_str = " ".join(hdr)

        # 2. Schedule table (Allotment & Listing dates)
        if "issue open date" in hdr_str or any("allotment finalization" in " ".join(r["cells"]).lower() for r in table):
            for r in table:
                if len(r["cells"]) >= 2:
                    k, v = r["cells"][0].lower(), r["cells"][1].strip()
                    if "allotment finalization" in k and v:
                        item["allotmentDate"] = re.sub(r"\s+\d{4}$", "", v)
                    elif "listing date" in k and v:
                        item["listingDate"] = v

        # 3. Subscription Figures (QIB / NII / Retail / Total)
        elif "category" in hdr_str and "subscription" in hdr_str:
            for r in table[1:]:
                if len(r["cells"]) < 2:
                    continue
                cat = r["cells"][0].lower()
                val = parse_float(r["cells"][-1])
                if val is None:
                    continue
                if "institutional" in cat or "qib" in cat:
                    item["qibSub"] = val
                elif "nii" in cat or "hni" in cat:
                    item["hniSub"] = val
                elif "retail" in cat:
                    item["retSub"] = val
                elif "total" in cat:
                    item["totalSub"] = val
                enriched = True

        # 4. Merge Income Statement + Balance Sheet tables into numeric financials
        elif "particulars" in hdr_str or any(
            re.search(r"\b(202[2-7]|fy\s*\d{2})\b", h) for h in hdr[1:4]
        ):
            periods = [p.strip() for p in table[0]["cells"][1:4] if p.strip()]
            for p in periods:
                fin_by_period.setdefault(p, {"period": p, "revenue": None, "pat": None, "assets": None})
            for r in table[1:]:
                c = r["cells"]
                if len(c) < 2:
                    continue
                label = c[0].lower()
                for idx, p in enumerate(periods):
                    if idx + 1 >= len(c):
                        continue
                    num = parse_float(c[idx + 1])
                    if num is None:
                        continue
                    if any(k in label for k in ("total revenue", "revenue from operations", "total income", "revenue")):
                        if fin_by_period[p]["revenue"] is None:
                            fin_by_period[p]["revenue"] = round(num, 2)
                    elif any(k in label for k in ("profit after tax", "net profit", "profit for the", "pat")):
                        if fin_by_period[p]["pat"] is None:
                            fin_by_period[p]["pat"] = round(num, 2)
                    elif any(k in label for k in ("total assets", "net worth", "total equity")):
                        if fin_by_period[p]["assets"] is None:
                            fin_by_period[p]["assets"] = round(num, 2)

        # 5. Peer Comparison (Valuation & Peers)
        elif "company" in hdr_str and ("p/e" in hdr_str or "ronw" in hdr_str):
            peers = []
            pe_i = next((i for i, h in enumerate(hdr) if "p/e" in h), None)
            ronw_i = next((i for i, h in enumerate(hdr) if "ronw" in h), None)
            rev_i = next((i for i, h in enumerate(hdr) if "revenue" in h), None)
            for idx, r in enumerate(table[1:6]):
                c = r["cells"]
                if len(c) < 3:
                    continue
                pe_val = c[pe_i] if pe_i is not None and pe_i < len(c) else "-"
                ronw_val = c[ronw_i] if ronw_i is not None and ronw_i < len(c) else "-"
                if idx == 0:
                    if pe_val not in ("-", "NA", "N/A"):
                        item["pe"] = pe_val
                    if ronw_val not in ("-", "NA", "N/A"):
                        item["ronw"] = f"{ronw_val}%"
                else:
                    peers.append({
                        "name": c[0],
                        "pe": pe_val,
                        "ronw": ronw_val,
                        "revenue": c[rev_i] if rev_i is not None and rev_i < len(c) else "-",
                    })
            if peers:
                item["peers"] = peers
                enriched = True

        # 6. Utilisation of proceeds (Objects of the Issue)
        elif "purpose" in hdr_str and not item.get("objects"):
            objs = [f"{r['cells'][0]} ({r['cells'][1]})" for r in table[1:5] if len(r["cells"]) >= 2 and r["cells"][0]]
            if objs:
                item["objects"] = objs
                enriched = True

        # 7. Who Owns It (Promoter Shareholding)
        elif "shareholder category" in hdr_str:
            for r in table[1:]:
                if len(r["cells"]) >= 3 and "promoter" in r["cells"][0].lower():
                    item["promoters"] = f"Pre-IPO: {r['cells'][1]} -> Post-IPO: {r['cells'][2]}"
                    enriched = True

    # Save merged numeric financials (overwrites any previous "-" string placeholders)
    valid_fins = [
        f for f in fin_by_period.values()
        if f["revenue"] is not None or f["pat"] is not None
    ]
    if valid_fins:
        item["financials"] = valid_fins
        enriched = True

    # 8. Extract Risks bullet list if present
    if not item.get("risks"):
        m_risk = re.search(r"Risks</h[234]>.*?<ul[^>]*>(.*?)</ul>", html, re.S | re.I)
        if m_risk:
            risks = [re.sub(r"<[^>]+>", "", li).strip() for li in re.findall(r"<li[^>]*>(.*?)</li>", m_risk.group(1), re.S)]
            risks = [r for r in risks if len(r) > 10][:4]
            if risks:
                item["risks"] = risks
                enriched = True

    sources = item.setdefault("sources", [])
    if not any(s.get("url") == detail_url for s in sources):
        sources.append({"label": "Zerodha IPO", "url": detail_url})

    return enriched


# --- LAYER 3: LIVE INTRADAY NSE + GMP + LTP ---

def fetch_nse_current_ipos(opener):
    try:
        data = fetch_json("https://www.nseindia.com/api/ipo-current-issue", opener=opener)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def fetch_ipowatch_gmp():
    url = "https://ipowatch.in/ipo-grey-market-premium-latest-ipo-gmp/"
    results = []
    try:
        parser = RichTableParser()
        parser.feed(fetch_text(url))
        for table in parser.tables:
            for row in table:
                cells = row["cells"]
                if len(cells) < 3 or ("ipo" in cells[0].lower() and "gmp" in " ".join(cells).lower()):
                    continue
                name = cells[0].strip()
                for cell in cells[1:4]:
                    if "-" in cell.strip() and not cell.strip().startswith("-"):
                        continue
                    if "₹" in cell or "%" in cell or re.match(r"^[+-]?\d+(\.\d+)?$", cell.strip()):
                        val = parse_float(cell)
                        if val is not None:
                            results.append({"name": name, "gmp": val})
                            break
        print(f"IPOWatch GMP rows parsed: {len(results)}")
    except Exception as exc:
        print(f"IPOWatch GMP skipped: {exc}")
    return results


def fetch_gmptoday_json():
    try:
        data = fetch_json("https://gmptoday.in/api/gmp.json")
        return [
            {"name": i.get("name") or i.get("company") or "", "gmp": float(i["gmp_median"])}
            for i in (data.get("ipos") or [])
            if (i.get("name") or i.get("company")) and i.get("gmp_median") is not None
        ]
    except Exception:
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


def recompute_verdict(item):
    if item.get("status") == "LISTED":
        return
    gmp = item.get("gmp")
    upper = item.get("upperPrice") or 0
    gmp_pct = (gmp / upper * 100) if (gmp is not None and upper > 0) else None
    qib = item.get("qibSub")
    total = item.get("totalSub")
    is_closed = item.get("status") == "ALLOTMENT"

    if not is_closed and total is None and gmp_pct is None:
        item["verdict"] = "WAIT & WATCH"
        item["verdictReason"] = "Awaiting live subscription & GMP data."
        return

    if item.get("board") == "SME":
        if (total is not None and total >= 20 and (gmp_pct is None or gmp_pct >= 10)) or (
            gmp_pct is not None and gmp_pct >= 25
        ):
            item["verdict"] = "MUST APPLY"
        elif (is_closed and total is not None and total >= 5) or (gmp_pct is not None and gmp_pct >= 10):
            item["verdict"] = "CAN APPLY"
        elif is_closed or (total is not None and total < 20 and gmp_pct is not None and gmp_pct < 5):
            item["verdict"] = "AVOID"
        else:
            item["verdict"] = "WAIT & WATCH"
    else:
        if (
            (qib is not None and qib >= 5 and gmp_pct is not None and gmp_pct >= 15)
            or (total is not None and total >= 20)
            or (gmp_pct is not None and gmp_pct >= 20 and (total is None or total >= 1))
        ):
            item["verdict"] = "MUST APPLY"
        elif (
            (qib is not None and qib >= 5 and (gmp_pct is None or gmp_pct >= 5))
            or (total is not None and total >= 3)
            or (gmp_pct is not None and gmp_pct >= 10 and (total is None or total >= 1))
            or (is_closed and total is not None and total >= 1.5 and (gmp_pct is None or gmp_pct >= 5))
        ):
            item["verdict"] = "CAN APPLY"
        elif is_closed or (total is not None and total < 1 and gmp_pct is not None and gmp_pct < 3):
            item["verdict"] = "AVOID"
        else:
            item["verdict"] = "WAIT & WATCH"


def reconcile_statuses_by_date(ipos, now_ist):
    today_ist = now_ist.date()
    after_bidding_close = now_ist.hour >= 17

    for item in ipos:
        if item.get("status") == "LISTED":
            continue
        open_d = parse_ipo_date(item.get("opens"), today_ist)
        close_d = parse_ipo_date(item.get("closes"), today_ist)

        if close_d:
            if not item.get("allotmentDate") or item.get("allotmentDate") == "TBA":
                item["allotmentDate"] = add_business_days(close_d, 1).strftime("%d %b")
            if not item.get("listingDate") or item.get("listingDate") == "TBA":
                item["listingDate"] = add_business_days(close_d, 3).strftime("%d %b %Y")

        list_d = parse_ipo_date(item.get("listingDate"), today_ist)

        if list_d and today_ist >= list_d:
            item["status"] = "LISTED"
            if not item.get("issuePrice") and item.get("upperPrice"):
                item["issuePrice"] = item["upperPrice"]
            if not item.get("listedDate") and item.get("listingDate"):
                item["listedDate"] = re.sub(r"[\s\-]+\d{4}$", "", item["listingDate"])
        elif close_d and (today_ist > close_d or (today_ist == close_d and after_bidding_close)):
            item["status"] = "ALLOTMENT"
            if not item.get("issuePrice") and item.get("upperPrice"):
                item["issuePrice"] = item["upperPrice"]
        elif open_d and close_d and open_d <= today_ist <= close_d:
            item["status"] = "OPEN"
        elif open_d and today_ist < open_d:
            item["status"] = "UPCOMING"


def main():
    now_ist = datetime.now(IST)
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        ipos = json.load(f)

    # Remove previously synced Adani NCD
    ipos = [x for x in ipos if not (x.get("name") == "Adani Enterprises Limited" and x.get("upperPrice") == 1000)]

    # 1. Sync Live, Upcoming & Closed IPOs from Zerodha (NSE + BSE SME)
    detail_links = sync_zerodha_ipo_list(ipos)

    # 2. Enrich active, upcoming & allotment IPOs from Zerodha detail pages
    enriched_count = 0
    for item in ipos:
        if item.get("status") != "LISTED" and item.get("id") in detail_links:
            if enrich_from_zerodha_detail(item, detail_links[item["id"]]):
                enriched_count += 1
    print(f"IPOs enriched from Zerodha detail pages: {enriched_count}")

    # 3. Overlay intraday NSE subscription for currently open issues
    opener = make_nse_opener()
    for row in fetch_nse_current_ipos(opener):
        if not isinstance(row, dict):
            continue
        target = find_matching_ipo(ipos, row.get("companyName", ""), (row.get("symbol") or "").upper())
        sub = parse_float(row.get("noOfTime"))
        if target and sub is not None and (target.get("totalSub") is None or sub > target["totalSub"]):
            target["totalSub"] = sub

    # 4. Apply live GMP (IPOWatch + gmptoday.in)
    matched_gmp = 0
    for row in fetch_ipowatch_gmp() + fetch_gmptoday_json():
        target = find_matching_ipo(ipos, row["name"])
        if target:
            target["gmp"] = row["gmp"]
            matched_gmp += 1
    print(f"Total IPOs matched with live GMP: {matched_gmp}")

    # 5. Reconcile statuses & T+1/T+3 dates
    reconcile_statuses_by_date(ipos, now_ist)

    # 6. Refresh real LTPs (never fabricate priceNow = issuePrice)
    for item in ipos:
        if item.get("status") in ("LISTED", "ALLOTMENT") and item.get("symbol"):
            ltp = fetch_listed_ltp(item["symbol"], opener=opener)
            if ltp is not None:
                item["status"] = "LISTED"
                item["priceNow"] = ltp
                if not item.get("issuePrice") and item.get("upperPrice"):
                    item["issuePrice"] = item["upperPrice"]

    # 7. Recompute verdicts
    for item in ipos:
        recompute_verdict(item)

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(ipos, f, indent=2, ensure_ascii=False)
    print("Updated", DATA_FILE, "at", now_ist.strftime("%Y-%m-%d %H:%M:%S IST"))


if __name__ == "__main__":
    main()