"""
Mandi Mitra - "Where should I sell my crop today?"

A serverless AWS app that tells small farmers which mandi (APMC market) gives them the
most money AFTER transport cost, explains it in their own language (Kannada / Hindi /
English) using Amazon Bedrock, and emails price alerts every morning.

Routes (Amazon API Gateway HTTP API -> this AWS Lambda):
  GET  /               web app
  GET  /api/prices     live mandi prices ranked by net earnings (data.gov.in Agmarknet)
  POST /api/advise     AI selling advice in the farmer's language (Amazon Bedrock, Nova Lite)
  POST /api/subscribe  create a price alert (Amazon DynamoDB + Amazon SNS)
  POST /api/check      run the alert check now (demo)
Amazon EventBridge also triggers this function every morning at 9 AM IST to check alerts.
"""
import hashlib
import json
import math
import os
import re
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

ALERTS_TABLE = os.environ.get("ALERTS_TABLE", "")
TOPIC_ARN = os.environ.get("TOPIC_ARN", "")
API_KEY = os.environ.get("DATA_GOV_API_KEY", "")
MODEL_ID = os.environ.get("BEDROCK_MODEL_ID", "apac.amazon.nova-lite-v1:0")
RESOURCE_ID = "9ef84268-d588-465a-a308-a864a43d0070"  # Agmarknet daily mandi prices
IST = timezone(timedelta(hours=5, minutes=30))
ROAD_FACTOR = 1.3  # straight-line km -> approximate road km

_clients = {}


def client(name):
    if name not in _clients:
        import boto3
        if name == "dynamodb":
            _clients[name] = boto3.resource("dynamodb").Table(ALERTS_TABLE)
        elif name == "bedrock":
            from botocore.config import Config
            _clients[name] = boto3.client("bedrock-runtime", config=Config(
                read_timeout=15, connect_timeout=5, retries={"max_attempts": 1}))
        else:
            _clients[name] = boto3.client(name)
    return _clients[name]


def table():
    return client("dynamodb")


# ------------------------------------------------------------------ geography
# Approximate coordinates of district HQs / major APMC towns (lat, lon).
PLACES = {
    # Karnataka
    "hubli": (15.36, 75.12), "dharwad": (15.46, 75.01), "gadag": (15.43, 75.63),
    "haveri": (14.79, 75.40), "ranebennur": (14.62, 75.62), "belgaum": (15.85, 74.50),
    "bijapur": (16.83, 75.71), "bagalkot": (16.18, 75.70), "bangalore": (12.97, 77.59),
    "bellary": (15.14, 76.92), "bidar": (17.91, 77.52), "chamarajanagar": (11.92, 76.94),
    "chikkaballapur": (13.43, 77.73), "chikmagalur": (13.32, 75.77), "chitradurga": (14.23, 76.40),
    "mangalore": (12.91, 74.86), "davangere": (14.46, 75.92), "gulbarga": (17.33, 76.83),
    "hassan": (13.01, 76.10), "madikeri": (12.42, 75.74), "kolar": (13.14, 78.13),
    "koppal": (15.35, 76.15), "mandya": (12.52, 76.90), "mysore": (12.30, 76.64),
    "raichur": (16.20, 77.36), "ramanagara": (12.72, 77.28), "shimoga": (13.93, 75.57),
    "tumkur": (13.34, 77.10), "udupi": (13.34, 74.75), "karwar": (14.81, 74.13),
    "yadgir": (16.77, 77.14), "hospet": (15.27, 76.39),
    # Maharashtra
    "nashik": (20.00, 73.79), "lasalgaon": (20.15, 74.23), "pune": (18.52, 73.86),
    "solapur": (17.66, 75.91), "kolhapur": (16.70, 74.24), "sangli": (16.85, 74.58),
    "ahmednagar": (19.09, 74.74), "aurangabad": (19.88, 75.34), "nagpur": (21.15, 79.09),
    "mumbai": (19.08, 72.88), "jalgaon": (21.00, 75.56), "latur": (18.40, 76.56),
    "satara": (17.68, 74.02),
}
ALIASES = {
    "hubballi": "hubli", "bengaluru": "bangalore", "belagavi": "belgaum", "vijayapura": "bijapur",
    "kalaburagi": "gulbarga", "mysuru": "mysore", "shivamogga": "shimoga", "tumakuru": "tumkur",
    "ballari": "bellary", "chikkamagaluru": "chikmagalur", "dakshinkannad": "mangalore",
    "uttarkannad": "karwar", "uttarakannada": "karwar", "kodagu": "madikeri", "vijayanagara": "hospet",
    "hosapete": "hospet", "chamrajnagar": "chamarajanagar", "davanagere": "davangere",
    "chhatrapatisambhajinagar": "aurangabad",
}
_KEYS = sorted(list(PLACES) + list(ALIASES), key=len, reverse=True)

DISTRICTS = {
    "Karnataka": ["Bagalkot", "Ballari", "Belagavi", "Bengaluru", "Bidar", "Chamarajanagar",
                  "Chikkaballapur", "Chikkamagaluru", "Chitradurga", "Dakshina Kannada", "Davanagere",
                  "Dharwad", "Gadag", "Hassan", "Haveri", "Hubballi", "Kalaburagi", "Kodagu", "Kolar",
                  "Koppal", "Mandya", "Mysuru", "Raichur", "Ramanagara", "Shivamogga", "Tumakuru",
                  "Udupi", "Uttara Kannada", "Vijayanagara", "Vijayapura", "Yadgir"],
    "Maharashtra": ["Ahmednagar", "Aurangabad", "Jalgaon", "Kolhapur", "Latur", "Mumbai", "Nagpur",
                    "Nashik", "Pune", "Sangli", "Satara", "Solapur"],
}


def _key(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


def locate(*names):
    """Coordinates for the first name that matches a known place."""
    for n in names:
        k = _key(n)
        if not k:
            continue
        for cand in _KEYS:
            if cand in k:
                return PLACES[ALIASES.get(cand, cand)]
    return None


def road_km(a, b):
    if not a or not b:
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return round(2 * 6371 * math.asin(math.sqrt(h)) * ROAD_FACTOR)


# ------------------------------------------------------------------ price data
BASE = {"Onion": 1900, "Tomato": 1100, "Potato": 1800, "Maize": 2100, "Cotton": 7200,
        "Groundnut": 5800, "Green Chilli": 2600, "Jowar(Sorghum)": 3000, "Soyabean": 4300}
SAMPLE_MARKETS = [
    ("Karnataka", "Dharwad", "Hubli (Amaragol)"), ("Karnataka", "Dharwad", "Dharwad"),
    ("Karnataka", "Gadag", "Gadag"), ("Karnataka", "Haveri", "Ranebennur"),
    ("Karnataka", "Belgaum", "Belgaum"), ("Karnataka", "Bijapur", "Bijapur"),
    ("Karnataka", "Bagalkot", "Bagalkot"), ("Karnataka", "Davangere", "Davangere"),
    ("Karnataka", "Bellary", "Bellary"), ("Karnataka", "Raichur", "Raichur"),
    ("Karnataka", "Koppal", "Koppal"), ("Karnataka", "Bangalore", "Bangalore"),
    ("Karnataka", "Kolar", "Kolar"), ("Karnataka", "Mysore", "Mysore"),
    ("Maharashtra", "Nashik", "Lasalgaon"), ("Maharashtra", "Pune", "Pune"),
    ("Maharashtra", "Solapur", "Solapur"), ("Maharashtra", "Kolhapur", "Kolhapur"),
]


def _today():
    return datetime.now(IST).strftime("%d/%m/%Y")


def sample_records(commodity):
    """Deterministic demo data (Rs/quintal), used only when the live API is unavailable."""
    base = next((v for k, v in BASE.items() if k.lower() == commodity.lower()), None)
    if not base:
        return []
    out, d = [], _today()
    for state, district, market in SAMPLE_MARKETS:
        h = int(hashlib.md5(f"{market}|{commodity}|{d}".encode()).hexdigest(), 16)
        factor = 0.82 + (h % 3600) / 10000  # 0.82 .. 1.18
        modal = round(base * factor / 10) * 10
        out.append({"state": state, "district": district, "market": market, "commodity": commodity,
                    "variety": "Local", "arrival_date": d, "min_price": round(modal * 0.8),
                    "max_price": round(modal * 1.15), "modal_price": modal})
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _filter(records, commodity, state):
    c, s = commodity.strip().lower(), state.strip().lower()
    return [r for r in records
            if (not c or (r.get("commodity") or "").strip().lower() == c)
            and (not s or (r.get("state") or "").strip().lower() == s)]


_price_cache = {}
CACHE_SECONDS = 900  # everyone sees the same prices for 15 minutes


def fetch_prices(commodity, state):
    """Returns (records, source). Cached so every user sees identical prices."""
    key = (commodity.strip().lower(), state.strip().lower())
    hit = _price_cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return hit[1], hit[2]
    recs, source = _fetch_prices_uncached(commodity, state)
    _price_cache[key] = (time.time(), recs, source)
    return recs, source


def _date_key(s):
    """'30/11/2026' or '2026-11-30' -> (2026, 11, 30) so dates compare correctly."""
    nums = [int(x) for x in re.findall(r"\d+", s or "")]
    if len(nums) >= 3:
        return (nums[0], nums[1], nums[2]) if nums[0] > 31 else (nums[2], nums[1], nums[0])
    return (0, 0, 0)


def _fetch_prices_uncached(commodity, state):
    if API_KEY:
        try:
            params = {"api-key": API_KEY, "format": "json", "limit": "1000", "filters[commodity]": commodity}
            if state:
                params["filters[state]"] = state
            url = f"https://api.data.gov.in/resource/{RESOURCE_ID}?" + urllib.parse.urlencode(params)
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            recs = _filter(data.get("records", []), commodity, state)
            recs = [r for r in recs if _num(r.get("modal_price"))]
            if recs:
                return recs, "live"
        except Exception as e:
            print("data.gov.in fetch failed:", repr(e))
    return _filter(sample_records(commodity), commodity, state), "sample"


def rank_mandis(commodity, state, origin, qty, rate):
    """Rank mandis by what the farmer actually takes home after transport."""
    recs, source = fetch_prices(commodity, state)
    # One price per mandi, independent of who is asking or the API's row order:
    # take the latest arrival date, then average the modal price across all varieties.
    groups = {}
    for r in recs:
        if not _num(r.get("modal_price")):
            continue
        groups.setdefault((r.get("market") or "").strip().lower(), []).append(r)
    rows = []
    for _, grp in sorted(groups.items()):
        latest = max(_date_key(r.get("arrival_date")) for r in grp)
        grp = [r for r in grp if _date_key(r.get("arrival_date")) == latest]
        modals = [_num(r.get("modal_price")) for r in grp]
        mins = [_num(r.get("min_price")) for r in grp if _num(r.get("min_price"))]
        maxs = [_num(r.get("max_price")) for r in grp if _num(r.get("max_price"))]
        first = grp[0]
        modal = round(sum(modals) / len(modals))
        place = locate(first.get("market"), first.get("district"))
        km = road_km(origin, place)
        transport = round(km * rate) if km is not None else None
        net_q = modal - (transport or 0)
        rows.append({
            "market": (first.get("market") or "").strip(), "district": first.get("district", ""),
            "state": first.get("state", ""), "arrival_date": first.get("arrival_date", ""),
            "varieties": sorted({(r.get("variety") or "").strip() for r in grp if r.get("variety")}),
            "min_price": min(mins) if mins else None, "max_price": max(maxs) if maxs else None,
            "modal_price": modal, "distance_km": km, "transport_per_qtl": transport,
            "net_per_qtl": net_q, "net_total": round(net_q * qty),
            "lat": place[0] if place else None, "lon": place[1] if place else None,
        })
    has_origin = origin is not None
    rows.sort(key=lambda x: (x["distance_km"] is None if has_origin else False, -x["net_total"], x["market"]))
    best = rows[0] if rows else None
    known = [r for r in rows if r["distance_km"] is not None]
    nearest = min(known, key=lambda r: r["distance_km"]) if known else None
    extra = (best["net_total"] - nearest["net_total"]) if best and nearest else 0
    return {"source": source, "count": len(rows), "records": rows[:25], "best": best,
            "nearest": nearest, "extra_vs_nearest": max(0, extra), "quantity": qty, "rate": rate,
            "origin": {"lat": origin[0], "lon": origin[1]} if origin else None}


def _origin(params):
    lat, lon = _num(params.get("lat")), _num(params.get("lon"))
    if lat is not None and lon is not None:
        return (lat, lon)
    return locate(params.get("district", ""))


def _qty_rate(params):
    qty = _num(params.get("qty")) or 10
    rate = _num(params.get("rate"))
    return max(0.1, min(qty, 100000)), (1.5 if rate is None else max(0.0, min(rate, 100)))


# ------------------------------------------------------------------ AI advice
LANG_NAME = {"en": "simple English", "kn": "Kannada (ಕನ್ನಡ script)", "hi": "Hindi (Devanagari script)"}


def _fallback_advice(res, lang):
    b, n, x = res["best"], res["nearest"], res["extra_vs_nearest"]
    rs = lambda v: f"₹{int(v):,}"
    if lang == "kn":
        if n and x > 0:
            s = f"{b['market']} ಮಂಡಿಯಲ್ಲಿ ಮಾರಾಟ ಮಾಡಿ. ಸಾಗಣೆ ವೆಚ್ಚದ ನಂತರ ಸುಮಾರು {rs(b['net_total'])} ಸಿಗುತ್ತದೆ — {n['market']} ಗಿಂತ {rs(x)} ಹೆಚ್ಚು."
        else:
            s = f"ಇಂದು {b['market']} ಮಂಡಿ ಉತ್ತಮ ಆಯ್ಕೆ. ನಿಮಗೆ ಸುಮಾರು {rs(b['net_total'])} ಸಿಗುತ್ತದೆ."
        return s + " ಸಲಹೆ: ಉತ್ತಮ ಬೆಲೆಗಾಗಿ ಬೆಳೆಯನ್ನು ವಿಂಗಡಿಸಿ, ಬೆಳಿಗ್ಗೆ ಬೇಗ ಮಂಡಿಗೆ ತಲುಪಿ."
    if lang == "hi":
        if n and x > 0:
            s = f"{b['market']} मंडी में बेचें। ढुलाई खर्च के बाद लगभग {rs(b['net_total'])} मिलेंगे — {n['market']} से {rs(x)} ज़्यादा।"
        else:
            s = f"आज {b['market']} मंडी सबसे अच्छा विकल्प है। आपको लगभग {rs(b['net_total'])} मिलेंगे।"
        return s + " सुझाव: अच्छे दाम के लिए उपज की छंटाई करें और सुबह जल्दी मंडी पहुँचें।"
    if n and x > 0:
        s = f"Sell at {b['market']}. After transport you take home about {rs(b['net_total'])}, which is {rs(x)} more than at {n['market']}."
    else:
        s = f"{b['market']} is your best option today. You take home about {rs(b['net_total'])}."
    return s + " Tip: sort and grade your produce and reach the mandi early in the morning for a better price."


def advise(params):
    commodity = (params.get("commodity") or "").strip()
    state = (params.get("state") or "").strip()
    lang = params.get("lang") if params.get("lang") in LANG_NAME else "en"
    if not commodity:
        return 400, {"error": "commodity is required"}
    qty, rate = _qty_rate(params)
    res = rank_mandis(commodity, state, _origin(params), qty, rate)
    if not res["best"]:
        return 200, {"advice": "", "engine": "none"}
    top = [{k: r[k] for k in ("market", "district", "modal_price", "distance_km", "transport_per_qtl", "net_total")}
           for r in res["records"][:5]]
    facts = {"crop": commodity, "quantity_quintals": qty, "transport_rate_rs_per_qtl_per_km": rate,
             "top_mandis_by_take_home": top, "nearest_mandi": res["nearest"]["market"] if res["nearest"] else None,
             "extra_vs_nearest_rs": res["extra_vs_nearest"]}
    prompt = (
        "You are Mandi Mitra, a trusted market advisor for small farmers in India. "
        f"Using ONLY these facts, advise the farmer where to sell today. Facts: {json.dumps(facts, ensure_ascii=False)}. "
        f"Reply in {LANG_NAME[lang]} only, in 3 to 4 short, warm, simple sentences a farmer can understand when read aloud. "
        "Say which mandi to choose, how much money they take home after transport, and how much more that is than the "
        "nearest mandi (if more). Add one practical tip (grading produce, reaching early, or perishability). "
        "Use the ₹ symbol. No markdown, no lists, no invented numbers."
    )
    try:
        out = client("bedrock").converse(
            modelId=MODEL_ID,
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 350, "temperature": 0.3},
        )
        text = out["output"]["message"]["content"][0]["text"].strip()
        if text:
            return 200, {"advice": text, "engine": "Amazon Bedrock (Nova)"}
    except Exception as e:
        print("bedrock failed, using rule-based advice:", repr(e))
    return 200, {"advice": _fallback_advice(res, lang), "engine": "rules"}


# ------------------------------------------------------------------ alerts
def create_alert(body):
    email = (body.get("email") or "").strip()
    commodity = (body.get("commodity") or "").strip()
    state = (body.get("state") or "").strip()
    district = (body.get("district") or "").strip()
    direction = body.get("direction") or "above"
    target = _num(body.get("target_price"))
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return 400, {"error": "Please enter a valid email address."}
    if not commodity or not state:
        return 400, {"error": "Crop and state are required."}
    if target is None or target <= 0:
        return 400, {"error": "Target price must be a positive number (₹ per quintal)."}
    if direction not in ("above", "below"):
        return 400, {"error": "Invalid direction."}
    alert_id = uuid.uuid4().hex[:12]
    sub = client("sns").subscribe(
        TopicArn=TOPIC_ARN, Protocol="email", Endpoint=email,
        Attributes={"FilterPolicy": json.dumps({"alert_id": [alert_id]})}, ReturnSubscriptionArn=True)
    table().put_item(Item={
        "alert_id": alert_id, "email": email, "commodity": commodity, "state": state, "district": district,
        "direction": direction, "target_price": str(int(target)), "created_at": int(time.time()),
        "last_alert_date": "", "subscription_arn": sub.get("SubscriptionArn", "")})
    return 200, {"ok": True, "alert_id": alert_id}


def _all_alerts():
    items, kw = [], {}
    while True:
        resp = table().scan(**kw)
        items.extend(resp.get("Items", []))
        if "LastEvaluatedKey" not in resp:
            return items
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def check_alerts(force=False):
    today = datetime.now(IST).strftime("%Y-%m-%d")
    alerts, cache, sent = _all_alerts(), {}, 0
    for a in alerts:
        if not force and a.get("last_alert_date") == today:
            continue
        origin = locate(a.get("district", ""))
        key = (a["commodity"].lower(), a["state"].lower(), origin)
        if key not in cache:
            cache[key] = rank_mandis(a["commodity"], a["state"], origin, 1, 1.5)
        res = cache[key]
        recs = res["records"]
        if not recs:
            continue
        target = float(a["target_price"])
        if a["direction"] == "above":
            best = max(recs, key=lambda r: r["modal_price"])
            hit = best["modal_price"] >= target
        else:
            best = min(recs, key=lambda r: r["modal_price"])
            hit = best["modal_price"] <= target
        if not hit:
            continue
        word = "reached" if a["direction"] == "above" else "dropped to"
        dist = f" ({best['distance_km']} km from {a.get('district')})" if best.get("distance_km") and a.get("district") else ""
        msg = (f"Namaskara! ನಮಸ್ಕಾರ!\n\n{a['commodity']} has {word} your target of ₹{int(target)}/quintal.\n\n"
               f"Mandi: {best['market']}, {best['district']}{dist}\n"
               f"Modal price: ₹{int(best['modal_price'])}/quintal "
               f"(range ₹{int(best['min_price'] or 0)} – ₹{int(best['max_price'] or 0)})\n"
               f"Date: {best['arrival_date']}\n"
               f"Data: {'Government of India, Agmarknet (data.gov.in)' if res['source'] == 'live' else 'demo data'}\n\n"
               f"Open Mandi Mitra to compare net earnings after transport.\n— Mandi Mitra")
        client("sns").publish(
            TopicArn=TOPIC_ARN, Message=msg,
            Subject=f"Mandi Mitra: {a['commodity']} ₹{int(best['modal_price'])}/qtl at {best['market']}"[:99],
            MessageAttributes={"alert_id": {"DataType": "String", "StringValue": a["alert_id"]}})
        table().update_item(Key={"alert_id": a["alert_id"]}, UpdateExpression="SET last_alert_date = :d",
                            ExpressionAttributeValues={":d": today})
        sent += 1
    return {"alerts_checked": len(alerts), "emails_sent": sent}


# ------------------------------------------------------------------ HTTP
def _resp(status, body, ctype="application/json; charset=utf-8"):
    return {"statusCode": status, "headers": {"Content-Type": ctype, "Cache-Control": "no-store"},
            "body": body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)}


def handler(event, context=None):
    if event.get("source") == "aws.events" or "detail-type" in event:
        result = check_alerts()
        print("scheduled check:", result)
        return result
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")
    qs = event.get("queryStringParameters") or {}
    try:
        if method == "GET" and path in ("/", ""):
            return _resp(200, PAGE, "text/html; charset=utf-8")
        if method == "GET" and path == "/api/meta":
            return _resp(200, {"districts": DISTRICTS, "crops": list(BASE)})
        if method == "GET" and path == "/api/prices":
            if not qs.get("commodity"):
                return _resp(400, {"error": "commodity is required"})
            qty, rate = _qty_rate(qs)
            return _resp(200, rank_mandis(qs["commodity"].strip(), qs.get("state", "").strip(), _origin(qs), qty, rate))
        if method == "POST" and path.startswith("/api/"):
            raw = event.get("body") or "{}"
            if event.get("isBase64Encoded"):
                import base64
                raw = base64.b64decode(raw).decode("utf-8")
            body = json.loads(raw)
            if path == "/api/advise":
                return _resp(*advise(body))
            if path == "/api/subscribe":
                return _resp(*create_alert(body))
            if path == "/api/check":
                return _resp(200, check_alerts(force=True))
        return _resp(404, {"error": "not found"})
    except json.JSONDecodeError:
        return _resp(400, {"error": "invalid JSON"})
    except Exception as e:
        print("error:", repr(e))
        return _resp(500, {"error": "Something went wrong. Please try again."})


with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), encoding="utf-8") as _f:
    PAGE = _f.read()
