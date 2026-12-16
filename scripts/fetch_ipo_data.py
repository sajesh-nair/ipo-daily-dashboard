import html as html_lib
import http.cookiejar
import json
import re
import statistics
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
    "foods", "agro", "pharma", "energy", "solutions", "systems",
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
            text = re.sub(r"\s+", " ", html_lib.unescape("".join(self.current_cell))).strip()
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
    s = re.sub(r"\b(limited|ltd|india|private|pvt|ipo|sme|mainboard|enterprises|corporation|corp)\b", "", s)
    return re.sub(r"\s+", " ", s).strip()


def find_matching_ipo(ipos, comp_name, sym=""):
    if sym:
        match = next((x for x in ipos if x.get("symbol") == sym), None)
        if match:
            return match
    norm = normalize_name(comp_name)
    if not norm:
        return None
    match = next((x for x in ipos if normalize_name(x.get("name")) == norm), None)
    if match:
        return match
    if len(norm) >= 6:
        match = next(
            (x for x in ipos if norm in normalize_name(x.get("name")) or normalize_name(x.get("name")) in norm),
            None,
        )
        if match:
            return match
    words = [w for w in norm.split() if len(w) >= 4 and w not in GENERIC_WORDS]
    if len(words) >= 2:
        for x in ipos:
            x_words = set(normalize_name(x.get("name")).split())
            if sum(1 for w in words if w in x_words) >= 2:
                return x
    elif len(words) == 1 and len(words[0]) >= 7:
        return next((x for x in ipos if words[0] in normalize_name(x.get("name")).split()), None)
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
    if not text or "announced" in text.lower():
        return None, None
    cleaned = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text, flags=re.I)
    m = re.search(r"(\d{1,2})\s*[–\-]\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", cleaned)
    if m:
        d1, d2, mon, yr = m.groups()
        return f"{int(d1):02d}-{mon.title()}-{yr}", f"{int(d2):02d}-{mon.title()}-{yr}"
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3})\s*[–\-]\s*(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})", cleaned)
    if m:
        d1, mon1, d2, mon2, yr = m.groups()
        yr1 = int(yr) - 1 if (mon1.title() == "Dec" and mon2.title() == "Jan") else int(yr)
        return f"{int(d1):02d}-{mon1.title()}-{yr1}", f"{int(d2):02d}-{mon2.title()}-{yr}"
    return None, None


def parse_float(text):
    if text is None:
        return None
    cleaned = str(text).split("(")[0].replace(",", "").replace("x", "").replace("X", "").replace("%", "").strip()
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


def strip_tags(html_fragment):
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", html_fragment or ""))).strip()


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


# --- LAYER 1: ZERODHA PRIMARY SYNC ---

def sync_zerodha_ipo_list(ipos):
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
            if default_status == "ALLOTMENT":
                rows = rows[:15]

            for row in rows:
                cells = [c.strip() for c in row["cells"] if c.strip()]
                if len(cells) < 3:
                    continue
                stock_cell = cells[0]
                date_cell = next((c for c in cells[1:] if "202" in c and ("–" in c or "-" in c)), "")
                if not date_cell:
                    continue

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
                        "businessSummary": "",
                        "verdict": "AWAITING DATA",
                        "verdictReason": "Awaiting DRHP financials and pre-IPO demand signals.",
                        "fundamentalStatus": "Pending",
                        "demandStatus": "Pending",
                        "priceBand": price_clean,
                        "upperPrice": parse_upper_price(price_clean),
                        "issueSize": None,
                        "issueType": None,
                        "lotSize": None,
                        "minLots": 2 if board == "SME" else 1,
                        "minInvest": None,
                        "opens": opens,
                        "closes": closes,
                        "listingDate": list_cell,
                        "preIpoPremium": None,
                        "preIpoPremiumPct": None,
                        "gmp": None,
                        "totalSub": None,
                        "qibSub": None,
                        "hniSub": None,
                        "retSub": None,
                        "financials": [],
                        "peers": [],
                        "strengths": [],
                        "risks": [],
                        "objects": [],
                        "promoters": None,
                        "promoterDetails": None,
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


# --- LAYER 2: ZERODHA DETAIL PAGE ENRICHMENT ---

def extract_section_list(html, heading_pattern):
    m = re.search(rf"{heading_pattern}\s*</h[234]>.*?<ul[^>]*>(.*?)</ul>", html, re.S | re.I)
    if not m:
        return []
    items = [strip_tags(li) for li in re.findall(r"<li[^>]*>(.*?)</li>", m.group(1), re.S)]
    return [i for i in items if len(i) > 10][:6]


def is_placeholder_summary(text):
    if not text:
        return True
    low = text.lower()
    return any(p in low for p in ("synced from zerodha", "synced from nse", "verify drhp", "review rhp"))


def init_fin_record(fin_by_period, period):
    return fin_by_period.setdefault(period, {
        "period": period,
        "revenue": None,
        "ebitda": None,
        "pat": None,
        "assets": None,
        "netWorth": None,
        "borrowings": None,
        "ocf": None,
        "fcf": None,
        "closingCash": None,
    })


def enrich_from_zerodha_detail(item, detail_url):
    try:
        html = fetch_text(detail_url)
    except Exception:
        return False

    enriched = False
    plain_line = strip_tags(html)

    # 1. Lot size & Min Invest (apply SEBI 2-lot rule for SME)
    m_lot = re.search(r"Lot size\s*([\d,]+)\s*[–—\-]?\s*₹\s*([\d,]+)", plain_line, re.I)
    if m_lot:
        lot = int(m_lot.group(1).replace(",", ""))
        base_invest = int(m_lot.group(2).replace(",", ""))
        item["lotSize"] = lot
        if item.get("board") == "SME" and base_invest < 200000:
            item["minLots"] = 2
            item["minInvest"] = base_invest * 2
        else:
            item["minLots"] = 1
            item["minInvest"] = base_invest
        enriched = True
    else:
        m_qty = re.search(r"Lot size\s*([\d,]+)", plain_line, re.I)
        if m_qty:
            lot = int(m_qty.group(1).replace(",", ""))
            item["lotSize"] = lot
            if item.get("upperPrice"):
                mult = 2 if (item.get("board") == "SME" and lot * item["upperPrice"] < 200000) else 1
                item["minLots"] = mult
                item["minInvest"] = int(lot * mult * item["upperPrice"])
            enriched = True

    # 2. Issue Size & Fresh Issue / OFS breakdown
    m_issue = re.search(r"Issue size\s*</h[234]>\s*<p[^>]*>(.*?)</p>", html, re.S | re.I)
    if m_issue:
        issue_text = strip_tags(m_issue.group(1))
        item["issueType"] = issue_text
        m_cr = re.search(r"₹\s*([\d,\.]+)\s*cr", issue_text, re.I)
        if m_cr:
            item["issueSize"] = f"₹{m_cr.group(1)} Cr"
        enriched = True
    else:
        m_cr = re.search(r"\b(\d+(?:\.\d+)?)\s*cr\b", plain_line, re.I)
        if m_cr and not item.get("issueSize"):
            item["issueSize"] = f"₹{m_cr.group(1)} Cr"

    # 3. Company Brief & Promoter Bio (decoded cleanly, no duplication)
    paragraphs = [strip_tags(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", html, re.S)]
    good_paras = [
        p for p in paragraphs
        if len(p) > 70
        and not any(skip in p.lower() for skip in (
            "schedule is tentative", "anchor lock-in", "zerodha broking",
            "investors should refer", "subscription numbers as of", "allotment status can be checked",
        ))
    ]
    if good_paras:
        if is_placeholder_summary(item.get("businessSummary")):
            item["businessSummary"] = good_paras[0]
            enriched = True

        # Prefer a separate promoter paragraph; otherwise extract promoter sentences from overview
        sep_promo = next((p for p in good_paras[1:] if re.search(r"\bpromoter[s]?\b", p, re.I)), None)
        if sep_promo:
            item["promoterDetails"] = sep_promo
            enriched = True
        else:
            sents = re.split(r"(?<=[.!?])\s+", good_paras[0])
            promo_sents = [s for s in sents if re.search(r"\b(promoter|founded|backed by|institutional)\b", s, re.I)]
            if promo_sents:
                item["promoterDetails"] = " ".join(promo_sents)
                enriched = True

    # 4. Strengths & Risks
    strengths = extract_section_list(html, r"Strengths")
    if strengths:
        item["strengths"] = strengths
        enriched = True
    risks = extract_section_list(html, r"Risks")
    if risks:
        item["risks"] = risks
        enriched = True

    # 5. Tables: Schedule, Subscription, Financials (both row & column orientations), Peers, Objects, Shareholding
    parser = RichTableParser(base_url="https://zerodha.com")
    parser.feed(html)

    fin_by_period = {}

    for table in parser.tables:
        if len(table) < 2:
            continue
        hdr = [h.lower() for h in table[0]["cells"]]
        hdr_str = " ".join(hdr)

        # Schedule
        if "issue open date" in hdr_str or any("allotment finalization" in " ".join(r["cells"]).lower() for r in table):
            for r in table:
                if len(r["cells"]) >= 2:
                    k, v = r["cells"][0].lower(), r["cells"][1].strip()
                    if "allotment finalization" in k and v:
                        item["allotmentDate"] = re.sub(r"\s+\d{4}$", "", v)
                    elif "listing date" in k and v:
                        item["listingDate"] = v

        # Subscription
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

        # Peer Comparison & Valuation Metrics (check BEFORE row-oriented financials)
        elif "company" in hdr_str and any(k in hdr_str for k in ("p/e", "ronw", "eps", "nav")):
            peers = []
            pe_i = next((i for i, h in enumerate(hdr) if "p/e" in h), None)
            ronw_i = next((i for i, h in enumerate(hdr) if "ronw" in h), None)
            rev_i = next((i for i, h in enumerate(hdr) if "revenue" in h), None)
            eps_i = next((i for i, h in enumerate(hdr) if "eps" in h), None)
            nav_i = next((i for i, h in enumerate(hdr) if "nav" in h), None)

            peer_pes = []
            for idx, r in enumerate(table[1:7]):
                c = r["cells"]
                if len(c) < 2:
                    continue
                pe_val = c[pe_i] if pe_i is not None and pe_i < len(c) else "-"
                ronw_val = c[ronw_i] if ronw_i is not None and ronw_i < len(c) else "-"
                eps_val = c[eps_i] if eps_i is not None and eps_i < len(c) else "-"
                nav_val = c[nav_i] if nav_i is not None and nav_i < len(c) else "-"
                rev_val = c[rev_i] if rev_i is not None and rev_i < len(c) else "-"

                if idx == 0:
                    pe_num = parse_float(pe_val)
                    eps_num = parse_float(eps_val)
                    nav_num = parse_float(nav_val)
                    ronw_num = parse_float(ronw_val)
                    upper = item.get("upperPrice")

                    if pe_num is not None:
                        item["pe"] = f"{pe_num:.2f}x"
                    elif upper and eps_num and eps_num > 0:
                        item["pe"] = f"{upper / eps_num:.2f}x"
                    if ronw_num is not None:
                        item["ronw"] = f"{ronw_num:.2f}%"
                    if eps_num is not None:
                        item["eps"] = round(eps_num, 2)
                    if nav_num is not None:
                        item["nav"] = round(nav_num, 2)
                        if upper and nav_num > 0:
                            item["pb"] = f"{upper / nav_num:.2f}x"
                    enriched = True
                else:
                    p_pe = parse_float(pe_val)
                    if p_pe is not None and p_pe > 0:
                        peer_pes.append(p_pe)
                    peers.append({
                        "name": c[0],
                        "revenue": rev_val,
                        "eps": eps_val,
                        "nav": nav_val,
                        "pe": pe_val,
                        "ronw": ronw_val,
                    })
            if peers:
                item["peers"] = peers
                if peer_pes:
                    item["peerMedianPe"] = round(statistics.median(peer_pes), 2)
                enriched = True

        # Financials (Case A: Periods in rows, e.g. Period | Revenue | EBITDA | Profit)
        elif any(k in hdr_str for k in ("revenue", "income")) and any(k in hdr_str for k in ("profit", "pat", "ebitda")):
            rev_i = next((i for i, h in enumerate(hdr) if "revenue" in h or "income" in h), None)
            ebitda_i = next((i for i, h in enumerate(hdr) if "ebitda" in h), None)
            pat_i = next((i for i, h in enumerate(hdr) if "profit" in h or "pat" in h), None)
            assets_i = next((i for i, h in enumerate(hdr) if "asset" in h), None)
            for r in table[1:]:
                c = r["cells"]
                if len(c) < 2 or not c[0].strip():
                    continue
                rec = init_fin_record(fin_by_period, c[0].strip())
                if rev_i is not None and rev_i < len(c):
                    v = parse_float(c[rev_i])
                    if v is not None:
                        rec["revenue"] = round(v, 2)
                if ebitda_i is not None and ebitda_i < len(c):
                    v = parse_float(c[ebitda_i])
                    if v is not None:
                        rec["ebitda"] = round(v, 2)
                if pat_i is not None and pat_i < len(c):
                    v = parse_float(c[pat_i])
                    if v is not None:
                        rec["pat"] = round(v, 2)
                if assets_i is not None and assets_i < len(c):
                    v = parse_float(c[assets_i])
                    if v is not None:
                        rec["assets"] = round(v, 2)

        # Financials (Case B: Periods in columns, e.g. Particulars | June 2026 | March 2026 | March 2025)
        elif "particulars" in hdr_str or any(
            re.search(r"\b(202[2-7]|fy\s*\d{2}|mar|jun|sep|dec)\b", h) for h in hdr[1:]
        ):
            periods = [p.strip() for p in table[0]["cells"][1:] if p.strip()]
            for p in periods:
                init_fin_record(fin_by_period, p)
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
                    rec = fin_by_period[p]
                    if any(k in label for k in ("total revenue", "revenue from operations", "total income", "revenue", "sales")):
                        if rec["revenue"] is None:
                            rec["revenue"] = round(num, 2)
                    elif "ebitda" in label or "operating profit" in label:
                        if rec["ebitda"] is None:
                            rec["ebitda"] = round(num, 2)
                    elif any(k in label for k in ("profit after tax", "net profit", "profit for the", "pat", "profit")):
                        if rec["pat"] is None and "before" not in label:
                            rec["pat"] = round(num, 2)
                    elif "total assets" in label or label == "assets":
                        if rec["assets"] is None:
                            rec["assets"] = round(num, 2)
                    elif any(k in label for k in ("net worth", "total equity")):
                        if rec["netWorth"] is None:
                            rec["netWorth"] = round(num, 2)
                    elif "borrowing" in label or "total debt" in label:
                        if rec["borrowings"] is None:
                            rec["borrowings"] = round(num, 2)
                    elif "operating activities" in label or "operating cash" in label:
                        if rec["ocf"] is None:
                            rec["ocf"] = round(num, 2)
                    elif "free cash flow" in label:
                        if rec["fcf"] is None:
                            rec["fcf"] = round(num, 2)
                    elif "closing cash" in label:
                        if rec["closingCash"] is None:
                            rec["closingCash"] = round(num, 2)

        # Utilisation of proceeds
        elif "purpose" in hdr_str:
            objs = [f"{r['cells'][0]} ({r['cells'][1]})" for r in table[1:6] if len(r["cells"]) >= 2 and r["cells"][0]]
            if objs:
                item["objects"] = objs
                enriched = True

        # Who Owns It (Promoter Shareholding)
        elif "shareholder category" in hdr_str:
            for r in table[1:]:
                if len(r["cells"]) >= 3 and "promoter" in r["cells"][0].lower():
                    item["promoters"] = f"Pre-IPO: {r['cells'][1]} -> Post-IPO: {r['cells'][2]}"
                    enriched = True

    # 6. Extract Revenue (Total Income) & PAT from Zerodha's inline Chart.js JSON
    m_chart = re.search(
        r'["\']?labels["\']?\s*:\s*(\[[^\]]+\])\s*,\s*["\']?datasets["\']?\s*:\s*(\[.*?\])\s*\}',
        html,
        re.S,
    )
    if m_chart:
        try:
            chart_labels = json.loads(m_chart.group(1))
            chart_datasets = json.loads(m_chart.group(2))

            def match_period_key(lbl):
                low = lbl.strip().lower()
                for existing in fin_by_period:
                    ex_low = existing.lower()
                    if ex_low == low or ex_low[:3] == low[:3] and existing[-4:] == lbl[-4:]:
                        return existing
                return lbl.strip()

            for ds in chart_datasets:
                ds_lbl = (ds.get("label") or "").lower()
                ds_data = ds.get("data") or []
                field = None
                if any(k in ds_lbl for k in ("total income", "revenue", "sales")):
                    field = "revenue"
                elif any(k in ds_lbl for k in ("profit after tax", "pat", "net profit")):
                    field = "pat"
                elif "ebitda" in ds_lbl:
                    field = "ebitda"
                if not field:
                    continue
                for lbl, val in zip(chart_labels, ds_data):
                    if val is None:
                        continue
                    try:
                        num = round(float(val), 2)
                    except (TypeError, ValueError):
                        continue
                    pkey = match_period_key(str(lbl))
                    rec = init_fin_record(fin_by_period, pkey)
                    if rec[field] is None:
                        rec[field] = num
        except Exception:
            pass

    valid_fins = [
        f for f in fin_by_period.values()
        if any(f[k] is not None for k in ("revenue", "pat", "netWorth", "ocf", "assets"))
    ]
    if valid_fins:
        item["financials"] = valid_fins
        enriched = True

    sources = item.setdefault("sources", [])
    if not any(s.get("url") == detail_url for s in sources):
        sources.append({"label": "Zerodha IPO", "url": detail_url})

    return enriched


# --- LAYER 3: LIVE INTRADAY NSE + PRE-IPO PREMIUM + LTP ---

def fetch_nse_current_ipos(opener):
    try:
        data = fetch_json("https://www.nseindia.com/api/ipo-current-issue", opener=opener)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def fetch_ipowatch_premium():
    """Parse only the explicit GMP column from IPOWatch tables (never Issue Price)."""
    url = "https://ipowatch.in/ipo-grey-market-premium-latest-ipo-gmp/"
    results = []
    try:
        parser = RichTableParser()
        parser.feed(fetch_text(url))
        for table in parser.tables:
            if len(table) < 2:
                continue
            hdr = [h.lower() for h in table[0]["cells"]]
            gmp_col = next((i for i, h in enumerate(hdr) if "gmp" in h), None)
            if gmp_col is None:
                continue
            for row in table[1:]:
                cells = row["cells"]
                if len(cells) <= gmp_col:
                    continue
                name = cells[0].strip()
                val = parse_float(cells[gmp_col])
                if name and val is not None:
                    results.append({"name": name, "premium": val})
        print(f"IPOWatch Pre-IPO Premium rows parsed: {len(results)}")
    except Exception as exc:
        print(f"IPOWatch Pre-IPO Premium skipped: {exc}")
    return results


def fetch_gmptoday_json():
    try:
        data = fetch_json("https://gmptoday.in/api/gmp.json")
        return [
            {"name": i.get("name") or i.get("company") or "", "premium": float(i["gmp_median"])}
            for i in (data.get("ipos") or [])
            if (i.get("name") or i.get("company")) and i.get("gmp_median") is not None
        ]
    except Exception:
        return []


def fetch_listed_ltp(symbol, issue_price=None, opener=None):
    for suffix in ("NS", "BO"):
        try:
            data = fetch_json(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.{suffix}?interval=1d&range=1d"
            )
            price = data["chart"]["result"][0]["meta"].get("regularMarketPrice")
            if price and float(price) > 0:
                val = round(float(price), 2)
                # Guard against wrong BSE ticker collisions (e.g. MILESTONE.BO)
                if issue_price and issue_price > 0 and (val < issue_price * 0.25 or val > issue_price * 4.0):
                    continue
                return val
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


# --- LAYER 4: 2x2 FUNDAMENTALS x PRE-IPO DEMAND RATING ENGINE ---

def evaluate_fundamentals(item):
    fins = item.get("financials") or []
    notes = []
    score = 0
    checks = 0

    fy_fins = [f for f in fins if re.search(r"(mar|fy)", f.get("period", ""), re.I)]
    series = fy_fins if len(fy_fins) >= 2 else fins

    revs = [f["revenue"] for f in series if f.get("revenue") is not None]
    if len(revs) >= 2:
        checks += 1
        if revs[0] > revs[1]:
            score += 1
            notes.append("growing revenue")
        else:
            notes.append("flat/declining revenue")

    pats = [f["pat"] for f in series if f.get("pat") is not None]
    if len(pats) >= 2:
        checks += 1
        if pats[0] > 0 and pats[0] >= pats[1]:
            score += 1
            notes.append("growing PAT")
        elif pats[0] <= 0:
            notes.append("loss-making")
        else:
            notes.append("declining PAT")
    elif len(pats) == 1:
        checks += 1
        if pats[0] > 0:
            score += 1

    ocfs = [f["ocf"] for f in series if f.get("ocf") is not None]
    if ocfs:
        checks += 1
        if ocfs[0] > 0:
            score += 1
            notes.append("positive OCF")
        else:
            notes.append("negative OCF")

    pe_num = parse_float(item.get("pe"))
    peer_med = item.get("peerMedianPe")
    if pe_num is not None and pe_num > 0:
        checks += 1
        if peer_med and pe_num <= peer_med * 1.15:
            score += 1
            notes.append(f"reasonable P/E ({pe_num:.1f}x vs peers {peer_med:.1f}x)")
        elif not peer_med and pe_num <= 25:
            score += 1
            notes.append(f"reasonable P/E ({pe_num:.1f}x)")
        else:
            notes.append(f"rich P/E ({pe_num:.1f}x)")

    ronw_num = parse_float(item.get("ronw"))
    issue_type = (item.get("issueType") or "").lower()
    if ronw_num is not None:
        checks += 1
        if ronw_num >= 15:
            score += 1
            notes.append(f"strong RoNW ({ronw_num:.1f}%)")
    elif "fresh issue" in issue_type and "ofs" not in issue_type:
        checks += 1
        score += 1
        notes.append("100% fresh issue")

    if checks < 2:
        return "Pending", score, notes
    status = "Strong" if (score >= 3 or (checks == 2 and score == 2)) else "Weak"
    return status, score, notes


def evaluate_pre_ipo_demand(item):
    prem = item.get("preIpoPremium")
    upper = item.get("upperPrice") or 0
    prem_pct = (prem / upper * 100) if (prem is not None and upper > 0) else None
    if prem_pct is not None:
        item["preIpoPremiumPct"] = round(prem_pct, 1)

    qib = item.get("qibSub")
    total = item.get("totalSub")
    is_sme = item.get("board") == "SME"
    notes = []

    if prem_pct is not None:
        notes.append(f"Pre-IPO premium {prem_pct:+.1f}%")
    if total is not None:
        notes.append(f"Total sub {total:.2f}x")
    if qib is not None:
        notes.append(f"QIB {qib:.2f}x")

    if prem_pct is None and total is None:
        return "Pending", notes

    if is_sme:
        is_strong = (prem_pct is not None and prem_pct >= 20) or (total is not None and total >= 20)
    else:
        is_strong = (
            (prem_pct is not None and prem_pct >= 15)
            or (total is not None and total >= 10)
            or (qib is not None and qib >= 5 and (prem_pct is None or prem_pct >= 8))
        )
    return ("Strong" if is_strong else "Weak"), notes


def recompute_verdict(item):
    if item.get("status") == "LISTED":
        return

    fund_status, fund_score, fund_notes = evaluate_fundamentals(item)
    demand_status, demand_notes = evaluate_pre_ipo_demand(item)

    item["fundamentalStatus"] = fund_status
    item["fundamentalScore"] = fund_score
    item["demandStatus"] = demand_status

    if fund_status == "Pending" and demand_status == "Pending":
        item["verdict"] = "AWAITING DATA"
        item["verdictReason"] = "Awaiting DRHP financials, subscription, and pre-IPO premium data."
        return

    if fund_status == "Strong" and demand_status == "Strong":
        item["verdict"] = "STRONG"
    elif demand_status == "Strong":
        item["verdict"] = "AVERAGE (LISTING GAIN)"
    elif fund_status == "Strong":
        item["verdict"] = "AVERAGE (LONG TERM)"
    elif item.get("status") == "UPCOMING" and demand_status == "Pending":
        item["verdict"] = "AWAITING DATA"
    else:
        item["verdict"] = "WEAK"

    reason_parts = []
    if fund_notes:
        reason_parts.append(f"Fundamentals ({fund_status}): {', '.join(fund_notes[:3])}")
    if demand_notes:
        reason_parts.append(f"Demand ({demand_status}): {', '.join(demand_notes[:2])}")
    item["verdictReason"] = " | ".join(reason_parts) or "Rated using available DRHP & demand data."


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

    ipos = [x for x in ipos if not (x.get("name") == "Adani Enterprises Limited" and x.get("upperPrice") == 1000)]

    # 1. Sync Live, Upcoming & Closed IPOs from Zerodha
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

    # 4. Apply live Pre-IPO Premium (IPOWatch + gmptoday.in)
    matched_prem = 0
    for row in fetch_ipowatch_premium() + fetch_gmptoday_json():
        target = find_matching_ipo(ipos, row["name"])
        if target and target.get("status") != "LISTED":
            target["preIpoPremium"] = row["premium"]
            target["gmp"] = row["premium"]
            matched_prem += 1
    print(f"Total IPOs matched with live Pre-IPO Premium: {matched_prem}")

    # 5. Reconcile statuses & T+1/T+3 dates
    reconcile_statuses_by_date(ipos, now_ist)

    # 6. Refresh real LTPs
    for item in ipos:
        if item.get("status") in ("LISTED", "ALLOTMENT") and item.get("symbol"):
            ltp = fetch_listed_ltp(item["symbol"], issue_price=item.get("issuePrice") or item.get("upperPrice"), opener=opener)
            if ltp is not None:
                item["status"] = "LISTED"
                item["priceNow"] = ltp
                if not item.get("issuePrice") and item.get("upperPrice"):
                    item["issuePrice"] = item["upperPrice"]

    # 7. Recompute 2x2 ratings
    for item in ipos:
        recompute_verdict(item)

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(ipos, f, indent=2, ensure_ascii=False)
    print("Updated", DATA_FILE, "at", now_ist.strftime("%Y-%m-%d %H:%M:%S IST"))


if __name__ == "__main__":
    main()