#!/usr/bin/env python3
"""Pink Elephant -> monomarket.

Reads the Horoshop YML feed (price, availability, stock, photos)
and products.json (monomarket content), writes:
  docs/products.xml  - content feed (XML <Market>)
  docs/offers.json   - offers / price list (JSON)
Only products listed in products.json go to the feeds; the XML keeps only goods in stock.
Stock: config fixed_stock (or per-product "stock"), else the site's quantity.
If the site feed is broken, the old files stay online.
"""
import json, os, re, sys, time, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "docs")
CFG = json.load(open(os.path.join(HERE, "config.json"), encoding="utf-8"))
CONTENT = {k: v for k, v in json.load(open(os.path.join(HERE, "products.json"), encoding="utf-8")).items()
           if not k.startswith("_")}

ALLOWED_DESC_TAGS = {"h5", "p", "ul", "li", "br", "img"}
BANNED_TITLE_WORDS = ["акція", "знижка", "розпродаж", "уцінка", "copy", "original"]
STOCK_TAGS = ("stock_quantity", "quantity_in_stock", "quantity", "stock", "count")


def load_feed():
    local = os.environ.get("LOCAL_FEED_PATH")
    if local:
        return open(local, "rb").read()
    url = os.environ.get("HOROSHOP_FEED_URL")
    if not url:
        sys.exit("HOROSHOP_FEED_URL is not set")
    req = urllib.request.Request(url, headers={"User-Agent": "pe-monomarket-feed/1.0"})
    last = None
    for attempt in range(4):              # the site sometimes hiccups: retry before failing
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            ET.fromstring(data)           # make sure the whole feed arrived
            return data
        except Exception as e:
            last = e
            print("feed attempt %d failed: %s" % (attempt + 1, e))
            time.sleep(20 * (attempt + 1))
    sys.exit("site feed unavailable after 4 attempts: %s" % last)


def txt(el):
    return (el.text or "").strip() if el is not None else ""


def num(s):
    try:
        return float(str(s).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def check_title(code, title):
    problems = []
    if len(title) > 100:
        problems.append("довша за 100 символів (%d)" % len(title))
    body = re.sub(r"\([^)]*\)\s*$", "", title)          # vendor code in brackets is allowed
    if re.search(r"[.,:;|!?«»\"]|\s[-–—]\s", body):
        problems.append("розділові знаки")
    if any(w in title.lower() for w in BANNED_TITLE_WORDS):
        problems.append("заборонене слово")
    if re.search(r"\b[А-ЯІЇЄҐA-Z]{5,}\b", title) and title.upper() == title:
        problems.append("CAPS")
    return problems


def check_description(code, html):
    bad = {t.lower() for t in re.findall(r"</?([a-zA-Z0-9]+)", html)} - ALLOWED_DESC_TAGS
    return ["недозволені теги: " + ", ".join(sorted(bad))] if bad else []


def days_to_dispatch(now_utc):
    """0 = today, 1 = tomorrow... Counts to the next shipping day.
    ship_weekdays: 1 = Monday ... 7 = Sunday. Before same_day_until on a
    shipping day -> 0 (the feed switches early to cover sync delays)."""
    if CFG.get("fixed_days_to_dispatch") is not None:
        return int(CFG["fixed_days_to_dispatch"])
    local = now_utc.astimezone(ZoneInfo(CFG.get("timezone", "Europe/Kyiv")))
    days = set(CFG.get("ship_weekdays", [1, 2, 3, 4, 5]))
    h, m = map(int, CFG.get("same_day_until", "13:00").split(":"))
    if local.isoweekday() in days and (local.hour, local.minute) < (h, m):
        return 0
    for n in range(1, 8):
        if (local + timedelta(days=n)).isoweekday() in days:
            return n
    return 1


def main():
    raw = load_feed()
    root = ET.fromstring(raw)
    site = {}
    for o in root.iter("offer"):
        vc = txt(o.find("vendorCode"))
        if vc:
            site[vc] = o

    now_dt = datetime.now(timezone.utc)
    now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    dispatch = days_to_dispatch(now_dt)
    pkg = CFG["package"]
    xml = ['<?xml version="1.0" encoding="UTF-8"?>', "<Market>", "<offers>"]
    rows, warnings = [], []

    seen = {}
    for code, c in CONTENT.items():
        if c["barcode"] in seen:
            warnings.append("%s: штрихкод %s уже в %s" % (code, c["barcode"], seen[c["barcode"]]))
        seen[c["barcode"]] = code
        if not re.fullmatch(r"\d{13}", c["barcode"]):
            warnings.append("%s: штрихкод не з 13 цифр" % code)
        o = site.get(code)
        if o is None:
            warnings.append("%s: немає на сайті (артикул не знайдено у фіді Хорошопу)" % code)
            continue
        for p in check_title(code, c["title"]) + check_description(code, c["description"]):
            warnings.append("%s: %s" % (code, p))

        price = num(txt(o.find("price")))
        old = num(txt(o.find("oldprice")))
        available = o.get("available", "true").lower() == "true"
        stock = c.get("stock", CFG.get("fixed_stock"))
        for t in (STOCK_TAGS if stock is None else ()):
            v = num(txt(o.find(t)))
            if v is not None:
                stock = int(v)
                break
        if stock is None:
            stock = 3 if available else 0
        if not available:
            stock = 0
        in_stock = available and stock > 0 and price

        row = {
            "code": code,
            "price": int(round(price or 0)),
            "old_price": int(round(old)) if old and price and old > price else None,
            "availability": bool(in_stock),
            "stock": stock if in_stock else 0,
            "warehouses": [{"id": CFG["warehouse_id"], "stock": stock}] if in_stock else None,
            "warranty_type": CFG["warranty_type"],
            "warranty_period": CFG["warranty_period"],
            "days_to_dispatch": c.get("days_to_dispatch", dispatch),
            "manufacture": {"country_code": CFG["country_code"]} if CFG.get("country_code") else None,
        }
        if CFG.get("max_pay_in_parts"):
            row["max_pay_in_parts"] = CFG["max_pay_in_parts"]
        rows.append(row)

        if not in_stock:          # content feed: only goods in stock
            continue
        pics = c.get("pictures") or [txt(p) for p in o.findall("picture") if txt(p)]
        pics = pics[: CFG["max_pictures"]]
        p_ = dict(pkg, **c.get("package", {}))
        x = ["<offer>",
             "<id>%s</id>" % escape(o.get("id", code)),
             "<code>%s</code>" % escape(code),
             "<vendor_code>%s</vendor_code>" % escape(code),
             "<title><![CDATA[%s]]></title>" % c["title"],
             "<barcode>%s</barcode>" % escape(c["barcode"]),
             "<category>%s</category>" % escape(c["category"]),
             "<brand>%s</brand>" % escape(CFG["brand"]),
             "<availability>Є в наявності</availability>",
             "<weight>%s</weight>" % p_["weight"],
             "<height>%s</height>" % p_["height"],
             "<width>%s</width>" % p_["width"],
             "<length>%s</length>" % p_["length"],
             "<description><![CDATA[%s]]></description>" % c["description"].replace("]]>", "]] >"),
             "<image_link>"] + ["<picture>%s</picture>" % escape(u) for u in pics] + ["</image_link>"]
        for v in c.get("videos", []):
            x.append("<video_link>%s</video_link>" % escape(v))
        x.append("<tags>")
        for name, val in c.get("params", {}).items():
            vals = val if isinstance(val, list) else [val]
            for v in vals:
                x.append('<param name="%s">%s</param>' % (escape(name, {'"': "&quot;"}), escape(str(v))))
        x += ["</tags>", "</offer>"]
        xml.append("\n".join(x))

    xml += ["</offers>", "</Market>"]
    if len(rows) < CFG["min_offers"]:
        sys.exit("only %d offers matched, keeping previous files" % len(rows))
    xml_text = "\n".join(xml)
    ET.fromstring(xml_text.encode("utf-8"))   # must be valid XML before we publish it

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "products.xml"), "w", encoding="utf-8") as f:
        f.write(xml_text)
    with open(os.path.join(OUT, "offers.json"), "w", encoding="utf-8") as f:
        json.dump({"updatedAt": now, "total": len(rows), "data": rows}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "warnings.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(warnings) + ("\n" if warnings else ""))
    open(os.path.join(OUT, ".nojekyll"), "w").close()

    print("ok: %d offers, %d in stock, %d warnings, days_to_dispatch %d, updatedAt %s"
          % (len(rows), sum(r["availability"] for r in rows), len(warnings), dispatch, now))
    for w in warnings:
        print("  ! " + w)


if __name__ == "__main__":
    main()
