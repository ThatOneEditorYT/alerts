#!/usr/bin/env python3
"""Local incident alerts around Zaffelare. Free sources, no packages to install.

Usage:
  python3 alerts.py --test    send one test notification
  python3 alerts.py --dry     print matches, send nothing
  python3 alerts.py           check once and notify
  python3 alerts.py --loop    keep checking every 5 minutes
"""
import json, math, os, re, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

# ---------- settings ----------
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "dAn00XQml2zhORhU")          # your secret ntfy topic name
HOME = os.environ.get("HOME_LATLON") or "51.127,3.851"  # approximate Zaffelare centre
RADIUS_KM = float(os.environ.get("RADIUS_KM") or 7)     # bike distance, straight line
MAX_AGE_HOURS = 12
SEEN_FILE = "seen.json"

# Approximate village centres. Only those inside RADIUS_KM are used.
PLACES = {
    "Zaffelare": (51.127, 3.851), "Lochristi": (51.097, 3.832),
    "Zeveneken": (51.116, 3.886), "Beervelde": (51.083, 3.872),
    "Eksaarde": (51.147, 3.927), "Wachtebeke": (51.169, 3.872),
    "Mendonk": (51.147, 3.820), "Desteldonk": (51.125, 3.800),
    "Sint-Kruis-Winkel": (51.152, 3.828), "Oostakker": (51.101, 3.767),
    "Moerbeke": (51.174, 3.932), "Lokeren": (51.104, 3.993),
}
NEWS_WORDS = ["brand", "brandweer", "ongeval", "aanrijding", "ontploffing",
              "explosie", "gaslek", "ziekenwagen", "hulpdiensten", "ontsporing",
              "gewond", "evacuatie", "te water"]
RAIL_PLACES = ["Beervelde", "Lokeren", "Gent-Dampoort", "Gent-Lokeren"]
ROADWORK_TYPES = ["MaintenanceWorks", "ConstructionWorks", "RoadOrCarriagewayOrLaneManagement",
                  "SpeedManagement", "ReroutingManagement", "PublicEvent"]

NEWS_URL = "https://news.google.com/rss/search?hl=nl&gl=BE&ceid=BE:nl&q="
RAIL_URL = "https://api.irail.be/disturbances/?format=json&lang=nl"
ROAD_URL = "http://www.verkeerscentrum.be/uitwisseling/datex2full"


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "local-alerts/1.0 (personal use)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def home():
    return tuple(float(x) for x in HOME.split(","))


def nearby():
    return [p for p, c in PLACES.items() if km(home(), c) <= RADIUS_KM]


def has_word(words, text):
    # whole words only, plus common endings, so "brand" does not match "Brandstraat"
    pat = r"\b(" + "|".join(map(re.escape, words)) + r")(en|je|wond|wonden)?\b"
    return re.search(pat, text, re.I)


def parse_news(data, now):
    out = []
    for item in ET.fromstring(data).iter("item"):
        title = item.findtext("title") or ""
        link = item.findtext("link") or ""
        try:
            age = now - parsedate_to_datetime(item.findtext("pubDate")).timestamp()
        except (TypeError, ValueError):
            continue
        if age > MAX_AGE_HOURS * 3600:
            continue
        headline = title.rsplit(" - ", 1)[0]  # drop the newspaper name
        place = has_word(nearby(), headline)
        if place and has_word(NEWS_WORDS, headline):
            key = "news:" + re.sub(r"\W+", "", headline.lower())
            out.append((key, f"Nieuws: {place.group(1)}", title, link))
    return out


def parse_rail(data, now):
    out = []
    for d in json.loads(data).get("disturbance", []):
        if d.get("type") != "disturbance":  # skips planned works
            continue
        text = f"{d.get('title', '')}. {d.get('description', '')}"
        if now - int(d.get("timestamp", now)) > MAX_AGE_HOURS * 3600:
            continue
        if has_word(RAIL_PLACES, text):
            out.append((f"rail:{d.get('title')}", "Trein", text[:400], d.get("link", "")))
    return out


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_road(data, now):
    out = []
    for rec in ET.fromstring(data).iter():
        if local(rec.tag) != "situationRecord":
            continue
        kind = next((v for k, v in rec.attrib.items() if local(k) == "type"), "Incident")
        kind = kind.split(":")[-1]
        if kind in ROADWORK_TYPES:
            continue
        lat = lon = None
        texts = []
        for el in rec.iter():
            name, val = local(el.tag), (el.text or "").strip()
            if name == "latitude" and lat is None:
                lat = float(val)
            elif name == "longitude" and lon is None:
                lon = float(val)
            elif name == "value" and val:
                texts.append(val)
        if lat is None or lon is None:
            continue
        dist = km(home(), (lat, lon))
        if dist > RADIUS_KM:
            continue
        what = " / ".join(dict.fromkeys(texts))[:400] or kind
        link = f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=15/{lat}/{lon}"
        out.append((f"road:{rec.get('id') or what}", f"Verkeer: {kind} ({dist:.1f} km)", what, link))
    return out


def collect():
    now = time.time()
    query = "({}) ({}) when:1d".format(
        " OR ".join(nearby()), " OR ".join(f'"{w}"' for w in NEWS_WORDS))
    sources = [("news", NEWS_URL + urllib.parse.quote(query), parse_news),
               ("rail", RAIL_URL, parse_rail),
               ("road", ROAD_URL, parse_road)]
    found, failed = [], []
    for name, url, parser in sources:
        try:
            items = parser(fetch(url), now)
            print(f"{name}: {len(items)} match(es)")
            found += items
        except Exception as e:  # one broken source must not stop the others
            print(f"{name}: FAILED - {e}")
            failed.append(name)
    return found, failed


def notify(title, body, link=""):
    if not NTFY_TOPIC:
        sys.exit("Set NTFY_TOPIC first.")
    payload = {"topic": NTFY_TOPIC, "title": title, "message": body}
    if link:
        payload["click"] = link
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).close()


def run(dry=False):
    try:
        with open(SEEN_FILE) as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    found, failed = collect()
    now = time.time()
    for key, title, body, link in found:
        if key in seen:
            seen[key] = now  # still active, do not resend
            continue
        if dry:
            print(f"- {title}: {body}\n  {link}")
            continue
        notify(title, body, link)
        seen[key] = now
    if not dry:
        seen = {k: t for k, t in seen.items() if now - t < 3 * 86400}
        with open(SEEN_FILE, "w") as f:
            json.dump(seen, f)
    return failed


if __name__ == "__main__":
    if "--test" in sys.argv:
        notify("Test", "Your alerts work.")
    elif "--loop" in sys.argv:
        while True:
            try:
                run()
            except Exception as e:
                print("run failed:", e)
            time.sleep(300)
    else:
        failed = run(dry="--dry" in sys.argv)
        if len(failed) == 3:
            sys.exit(1)
