#!/usr/bin/env python3
"""Daily data fetcher for the Macro Terminal. Python stdlib only.
Env: FRED_API_KEY (free, fred.stlouisfed.org). Optional file: consensus.json (your expected values; actuals FRED does not carry: ISM PMIs).
Writes data.json (for GitHub Pages / http) and data.js (for opening the HTML straight from disk).
Optional: ANTHROPIC_API_KEY turns on the automatic consensus / ISM lookup (Claude API + web search, cached in auto_consensus.json).
Also writes history.json / history.js: the time series behind each Economic Surprise indicator (charts) and a permanent
release log of every actual + expected pair, so the history keeps growing in the repo."""
import json, os, re, time, math, urllib.request, urllib.parse, urllib.error, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = os.environ.get("FRED_API_KEY", "")
UA = {"User-Agent": "Mozilla/5.0 (compatible; macro-terminal/1.0)"}
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = NOW.date().isoformat()

YAHOO = {"US500": "^GSPC", "US100": "^NDX", "US30": "^DJI", "US2000": "^RUT",
         "GER40": "^GDAXI", "JP225": "^N225", "XAUUSD": "GC=F",
         "XAGUSD": "SI=F", "USOIL": "CL=F", "BTCUSD": "BTC-USD"}   # silver, WTI crude (use "BZ=F" for Brent), bitcoin
MACRO_Y = {"us10y": "^TNX", "vix": "^VIX", "dxy": "DX-Y.NYB",
           "vix3m": "^VIX3M", "usdjpy": "JPY=X", "eurusd": "EURUSD=X"}
# CFTC legacy futures-only (non-commercial). GER40 has no CFTC contract: keep manual.
COT = {"US500": "E-MINI S&P 500%", "US100": "NASDAQ%MINI%", "US30": "DJIA%", "US2000": "RUSSELL%E-MINI%",
       "JP225": "NIKKEI%", "XAUUSD": "GOLD - COMMODITY EXCHANGE%",
       "XAGUSD": "SILVER - COMMODITY EXCHANGE%", "USOIL": "CRUDE OIL, LIGHT SWEET%", "BTCUSD": "BITCOIN%"}

# Economic Surprise indicator history: id -> (FRED series, transform, observations to keep)
# yoy = % change vs 12 obs earlier, mom = % change vs previous obs, diff = change vs previous obs, k = persons -> thousands,
# steps = daily series reduced to the dates where the value changed. ISM PMIs are not on FRED: they only build up in the release log.
HIST = {"cpi": ("CPIAUCSL", "yoy", 60), "ppi": ("PPIFIS", "yoy", 60), "pce": ("PCEPILFE", "yoy", 60),
        "unemployment": ("UNRATE", "level", 60), "gdp": ("A191RL1Q225SBEA", "level", 24),
        "nfp": ("PAYEMS", "diff", 60), "retail": ("RSAFS", "mom", 60),
        "claims": ("ICSA", "k", 104), "rates": ("DFEDTARU", "steps", 1000)}
RELEASE_LOG_MAX = 300   # entries kept per indicator

def get(url, headers=None, timeout=25):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)

def stats(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    if len(xs) < 6: return None, None
    mu = sum(xs) / len(xs)
    return mu, math.sqrt(sum((x - mu) ** 2 for x in xs) / len(xs))

def yahoo(sym):
    d = get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=1y")["chart"]["result"][0]
    c = [x for x in d["indicators"]["quote"][0]["close"] if isinstance(x, (int, float))]
    price = d["meta"].get("regularMarketPrice") or c[-1]
    prev = c[-2]  # NOT meta.chartPreviousClose (that is the close before the 1y window)
    mu, sd = stats(c[-60:])
    return dict(price=price, prevClose=prev, changePct=(price - prev) / prev * 100,
                sma21=sum(c[-21:]) / len(c[-21:]), sma50=sum(c[-50:]) / len(c[-50:]), sma200=sum(c[-200:]) / len(c[-200:]), mu=mu, sd=sd)

def fred(series, n=1):
    """Latest n valid observations, newest first. Over-fetches because FRED returns '.' placeholders
    for days not yet published; with limit=n those placeholders were filtered out and left an empty list."""
    q = urllib.parse.urlencode(dict(series_id=series, api_key=KEY, file_type="json", sort_order="desc", limit=n + 15))
    obs = get("https://api.stlouisfed.org/fred/series/observations?" + q)["observations"]
    vals = [(o["date"], float(o["value"])) for o in obs if o["value"] not in (".", "", None)]
    if len(vals) < n:
        raise RuntimeError(f"{series}: only {len(vals)} valid obs, need {n}")
    return vals[:n]

def cot(pattern):
    q = urllib.parse.urlencode({
        "$select": "market_and_exchange_names,report_date_as_yyyy_mm_dd,open_interest_all,noncomm_positions_long_all,noncomm_positions_short_all",
        "$where": f"upper(market_and_exchange_names) like '{pattern.upper()}'",
        "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": "2500"})
    rows = get("https://publicreporting.cftc.gov/resource/6dca-aqww.json?" + q)
    latest = max(r["report_date_as_yyyy_mm_dd"] for r in rows)
    top = max((r for r in rows if r["report_date_as_yyyy_mm_dd"] == latest), key=lambda r: float(r.get("open_interest_all", 0)))
    mine = sorted((r for r in rows if r["market_and_exchange_names"] == top["market_and_exchange_names"]),
                  key=lambda r: r["report_date_as_yyyy_mm_dd"], reverse=True)
    pct = lambda r: float(r["noncomm_positions_long_all"]) / (float(r["noncomm_positions_long_all"]) + float(r["noncomm_positions_short_all"])) * 100
    hist = [pct(r) for r in mine[:156]]          # up to 3 years of weekly reports
    lo, hi = min(hist), max(hist)
    cot_index = round((hist[0] - lo) / (hi - lo) * 100, 1) if hi > lo else 50.0
    return dict(longPct=round(hist[0], 2), weeklyChangePct=round(hist[0] - pct(mine[1]), 2),
                cotIndex=cot_index, cotWeeks=len(hist),
                reportDate=latest[:10], market=top["market_and_exchange_names"])

def fear_greed(vix):
    try:
        d = get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata",
                {"Referer": "https://edition.cnn.com/", "Origin": "https://edition.cnn.com"})
        return dict(value=round(d["fear_and_greed"]["score"]), source="cnn", asOf=TODAY)
    except Exception:
        return dict(value=round(max(0, min(100, 100 - (vix - 12) / 23 * 100))), source="vix-proxy (CNN unavailable)", asOf=TODAY)

# ---- Automatic consensus / ISM lookup (Claude API + web search). Optional: needs ANTHROPIC_API_KEY, otherwise nothing changes. ----
CLAUDE_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
AI_MAX_SEARCHES = 4
# id: (what to look up, plausible range, max gap vs the FRED actual (None = not on FRED, the lookup supplies the actual), typical surprise size)
AI_SPEC = {
    "cpi": ("US CPI, all items, year-over-year %, headline, as published by the BLS", (-2, 15), 0.12, 0.2),
    "ppi": ("US PPI final demand, year-over-year %, headline, as published by the BLS", (-5, 25), 0.25, 0.35),
    "pce": ("US core PCE price index, year-over-year %, as published by the BEA", (-1, 10), 0.08, 0.12),
    "unemployment": ("US unemployment rate (U-3), %, as published by the BLS", (1, 15), 0.05, 0.2),
    "gdp": ("US real GDP growth, quarter-over-quarter annualised %, latest estimate from the BEA", (-15, 15), 0.3, 0.4),
    "nfp": ("US nonfarm payrolls, monthly change in thousands, headline, as published by the BLS", (-900, 900), 75, 80),
    "retail": ("US retail sales, month-over-month %, headline, as published by the Census Bureau", (-5, 5), 0.25, 0.45),
    "claims": ("US initial jobless claims, weekly, in thousands (US Department of Labor)", (100, 900), 6, 10),
    "rates": ("the upper bound of the FOMC federal funds target range, %, after the latest FOMC meeting (the forecast is the consensus expectation for that decision)", (0, 12), 0.02, 0.25),
    "pmi": ("ISM Manufacturing PMI (index level)", (25, 75), None, 1.5),
    "ismServices": ("ISM Services PMI (index level)", (25, 75), None, 1.8),
}

def post_json(url, body, timeout=240):
    data = json.dumps(body).encode()
    hdr = {**UA, "content-type": "application/json", "x-api-key": CLAUDE_KEY, "anthropic-version": "2023-06-01"}
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdr), timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if attempt == 1 and e.code in (429, 500, 529): time.sleep(25); continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200].decode('utf-8', 'replace')}")

def claude_lookup(k):
    """One web-search lookup. Returns (parsed dict, set of URLs the search tool actually returned)."""
    desc = AI_SPEC[k][0]
    system = (f"Today is {TODAY}. You look up US macro data releases on the web and answer with ONE JSON object and nothing else. "
              "Use only figures you read on web pages during this session, never memory or estimates. If a figure is not published, use null.")
    user = (f"Find the most recent release of: {desc}. Return JSON with exactly these keys: "
            '"release_date" (YYYY-MM-DD, the day it was published), "actual" (number), '
            '"forecast" (the market consensus forecast for that same release, number or null), '
            '"previous" (the prior-period value shown in coverage of that release, number or null), '
            '"source_url" (the page where you read the forecast; if there is no forecast, the page for the actual). '
            "Plain numbers only: no units, no % sign, no text.")
    messages, urls, text = [{"role": "user", "content": user}], set(), ""
    for _ in range(4):                                   # pause_turn = the API paused a long turn; resend to continue it
        resp = post_json("https://api.anthropic.com/v1/messages", {
            "model": CLAUDE_MODEL, "max_tokens": 1500, "system": system, "messages": messages,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": AI_MAX_SEARCHES}]})
        for b in resp.get("content", []):
            if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
                urls |= {r["url"] for r in b["content"] if isinstance(r, dict) and r.get("url")}
            elif b.get("type") == "text": text += b.get("text", "")
        if resp.get("stop_reason") != "pause_turn": break
        messages.append({"role": "assistant", "content": resp["content"]})
    objs = [o for o in re.findall(r"\{[^{}]*\}", text) if '"release_date"' in o]
    if not objs: raise ValueError("no JSON answer")
    return json.loads(objs[-1]), urls

def ai_validate(k, d, urls, fred_actual):
    """Reject anything that is not clearly the right release, in range and backed by a page the search really returned."""
    _, rng, tol, std = AI_SPEC[k]
    num = lambda x: float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None
    rel = dt.date.fromisoformat(str(d.get("release_date")))
    if not (NOW.date() - dt.timedelta(days=110) <= rel <= NOW.date()): raise ValueError(f"release date {rel} out of window")
    a, f, pv = num(d.get("actual")), num(d.get("forecast")), num(d.get("previous"))
    if a is None or not rng[0] <= a <= rng[1]: raise ValueError(f"actual {d.get('actual')} out of range")
    if f is not None and (not rng[0] <= f <= rng[1] or abs(f - a) > 6 * std): f = None           # wrong series / measure: drop the forecast
    if pv is not None and not rng[0] <= pv <= rng[1]: pv = None
    norm = lambda u: str(u).split("#")[0].rstrip("/")
    src = norm(d.get("source_url", ""))
    if not src or src not in {norm(u) for u in urls}: raise ValueError("source_url was not returned by the search")
    if tol is not None:
        if fred_actual is None or abs(a - fred_actual) > tol: raise ValueError(f"actual {a} does not match FRED {fred_actual}: a different release")
    return dict(release=rel.isoformat(), actual=a, expected=f, previous=pv, source=src, fetched=TODAY, lastTry=TODAY)

def ai_needed(k, e, ind):
    if os.environ.get("FORCE_AI"): return True
    if e is None: return True
    if e.get("actual") is None: return e.get("lastTry") != TODAY                  # earlier attempt was rejected: retry once a day
    if e.get("lastTry") == TODAY: return False
    tol = AI_SPEC[k][2]
    if tol is None:                                                               # ISM: published in the first days of the month
        return NOW.day <= 7 and e.get("release", "") < TODAY[:8] + "01"
    fa = ind.get("actual")
    if fa is not None and abs(fa - e["actual"]) > tol: return True               # FRED shows a newer release than the cached one
    return e.get("expected") is None and e.get("tries", 0) < 3                    # no forecast found yet: retry for a few days

def ai_lookups(out, cache, st):
    n_ok = n_bad = 0
    for k in AI_SPEC:
        ind, e = out["indicators"].get(k, {}), cache.get(k)
        if not ai_needed(k, e, ind): continue
        try:
            d, urls = claude_lookup(k)
            new = ai_validate(k, d, urls, ind.get("actual"))
            new["tries"] = (e.get("tries", 0) + 1) if e and e.get("release") == new["release"] else 1
            cache[k] = new; n_ok += 1
        except Exception as ex:
            n_bad += 1; st[f"ai_{k}"] = f"REJECTED: {ex}"
            stub = e or {"actual": None, "release": ""}
            stub["lastTry"] = TODAY; stub["tries"] = stub.get("tries", 0) + 1; cache[k] = stub
    if n_ok + n_bad == 0: return
    if n_bad and not n_ok: raise RuntimeError(f"all {n_bad} lookups rejected")

def ai_apply(out, cache):
    """Put cached lookups into the indicators. Returns {id: release date} for those that belong to the CURRENT release."""
    ok = {}
    for k, e in cache.items():
        if k not in AI_SPEC or e.get("actual") is None: continue
        ind, tol = out["indicators"].setdefault(k, {}), AI_SPEC[k][2]
        if tol is None:                                   # ISM: actual and previous come from the lookup
            ind["actual"] = e["actual"]
            if e.get("previous") is not None: ind["previous"] = e["previous"]
        else:                                             # FRED-backed: only use the forecast if it is for the release FRED shows
            fa = ind.get("actual")
            if fa is None or abs(fa - e["actual"]) > tol: continue
        ind["expected"] = e.get("expected")               # None clears a stale forecast from the previous release
        if e.get("expected") is not None: ind["expectedSource"] = e.get("source")
        else: ind.pop("expectedSource", None)
        ok[k] = e["release"]
    return ok

def main():
    path = os.path.join(HERE, "data.json")
    prev = json.load(open(path)) if os.path.exists(path) else {}
    out = {**prev, "updated": NOW.isoformat(), "status": {}, "macro": dict(prev.get("macro", {})),
           "prices": dict(prev.get("prices", {})), "cot": dict(prev.get("cot", {})),
           "indicators": dict(prev.get("indicators", {}))}
    st = out["status"]

    def run(name, fn):
        try: fn(); st[name] = "ok"
        except Exception as e: st[name] = f"FAILED (kept previous): {e}"

    def prices():
        for k, s in YAHOO.items(): out["prices"][k] = yahoo(s)
        for k, s in MACRO_Y.items():
            try: out["macro"][k] = yahoo(s) | {"val": None, "asOf": TODAY}
            except Exception as e: st[f"yahoo_{k}"] = f"FAILED (kept previous): {e}"
        for k in MACRO_Y:
            if "price" in out["macro"].get(k, {}): out["macro"][k]["val"] = out["macro"][k].pop("price")
    run("yahoo", prices)

    def fred_block():
        if not KEY: raise RuntimeError("FRED_API_KEY not set")
        m, failed = out["macro"], []

        def part(name, fn):
            try: fn()
            except Exception as e: failed.append(f"{name}: {e}")

        def level(key, series):
            d, v = fred(series)[0]; m[key] = {"val": v, "asOf": d}
        def level_z(key, series, n):
            obs = fred(series, n); mu, sd = stats([v for _, v in obs]); m[key] = {"val": obs[0][1], "mu": mu, "sd": sd, "asOf": obs[0][0]}
        def ind(key, fn):
            v = fn(); out["indicators"].setdefault(key, {})["actual"] = round(v, 2)

        part("us2y", lambda: level("us2y", "DGS2"))
        part("be10", lambda: level("be10", "T10YIE"))
        part("real10y", lambda: level_z("real10y", "DFII10", 60))
        part("hyOAS", lambda: level_z("hyOAS", "BAMLH0A0HYM2", 250))      # high-yield credit spread (%)
        part("rates", lambda: ind("rates", lambda: fred("DFEDTARU")[0][1]))
        part("unemployment", lambda: ind("unemployment", lambda: fred("UNRATE")[0][1]))
        part("gdp", lambda: ind("gdp", lambda: fred("A191RL1Q225SBEA")[0][1]))
        part("nfp", lambda: ind("nfp", lambda: (lambda o: o[0][1] - o[1][1])(fred("PAYEMS", 2))))              # monthly change, thousands
        part("retail", lambda: ind("retail", lambda: (lambda o: (o[0][1] / o[1][1] - 1) * 100)(fred("RSAFS", 2))))  # headline retail sales, MoM %
        part("ppi", lambda: ind("ppi", lambda: (lambda c: (c[0][1] / c[12][1] - 1) * 100)(fred("PPIFIS", 13))))      # PPI final demand, YoY %
        part("pce", lambda: ind("pce", lambda: (lambda c: (c[0][1] / c[12][1] - 1) * 100)(fred("PCEPILFE", 13))))   # CORE PCE price index, YoY %

        def claims():
            o = fred("ICSA", 5)                                              # weekly initial claims (persons) -> thousands
            c = out["indicators"].setdefault("claims", {})
            c["actual"] = round(o[0][1] / 1000, 1)
            c["expectedProxy"] = round(sum(v for _, v in o[1:5]) / 4 / 1000, 1)   # prior 4-week average: stand-in when no consensus is given
        part("claims", claims)
        part("cpi", lambda: ind("cpi", lambda: (lambda c: (c[0][1] / c[12][1] - 1) * 100)(fred("CPIAUCSL", 13))))
        if failed: raise RuntimeError(" | ".join(failed))
    run("fred", fred_block)

    # Automatic consensus / ISM (Claude API + web search). Cached, so most days make no API call at all.
    acp = os.path.join(HERE, "auto_consensus.json")
    ai_cache = json.load(open(acp)) if os.path.exists(acp) else {}
    if CLAUDE_KEY: run("consensus_ai", lambda: ai_lookups(out, ai_cache, st))
    ai_ok = ai_apply(out, ai_cache)
    json.dump(ai_cache, open(acp, "w"), indent=1)

    def cot_block():
        for k, p in COT.items():
            try: out["cot"][k] = cot(p)
            except Exception as e: st[f"cot_{k}"] = f"FAILED (kept previous): {e}"
    run("cftc", cot_block)

    vix = out["macro"].get("vix", {}).get("val") or 20
    out["fearGreed"] = fear_greed(vix)

    # Crypto Fear & Greed (separate from CNN's equity index): feeds Bitcoin only
    def crypto_fng():
        d = get("https://api.alternative.me/fng/?limit=1")["data"][0]
        out["cryptoFearGreed"] = dict(value=int(d["value"]), label=d.get("value_classification", ""), source="alternative.me", asOf=TODAY)
    run("cryptoFG", crypto_fng)

    # Consensus / PMI overrides you (or a Claude scheduled task) maintain
    cons = {}
    cp = os.path.join(HERE, "consensus.json")
    if os.path.exists(cp): cons = json.load(open(cp))
    as_of = cons.get("asOf", "1970-01-01")
    for fld in ("actual", "expected"):
        for k, v in cons.get(fld, {}).items():
            if v is None or (k in ai_ok and as_of < ai_ok[k]): continue      # null = no opinion; the automatic value is for a newer release
            out["indicators"].setdefault(k, {})[fld] = v
    for k, v in out["indicators"].items():
        old = prev.get("indicators", {}).get(k, {})
        if v.get("actual") != old.get("actual") or "releaseISO" not in v:
            v["releaseISO"] = TODAY
        else:
            v["releaseISO"] = old.get("releaseISO", TODAY)
        rel_manual = cons.get("releaseISO", {}).get(k)
        if k in ai_ok and not (rel_manual and as_of >= ai_ok[k]): v["releaseISO"] = ai_ok[k]    # the lookup found the real release date
        elif rel_manual: v["releaseISO"] = rel_manual                          # your real release dates win
        v["releaseDate"] = dt.date.fromisoformat(v["releaseISO"]).strftime("%b %d")
        v["needsConsensus"] = v["releaseISO"] > as_of
        if k in ai_ok and v.get("expected") is not None and v["releaseISO"] == ai_ok[k]: v["needsConsensus"] = False   # forecast verified for this release
        if k == "claims" and v.get("expected") is None: v["needsConsensus"] = False   # weekly: the 4-week-average proxy applies, so no weekly nag


    # ---- History: chart series (re-fetched from FRED each run) + permanent release log (grows, never rewritten) ----
    hp = os.path.join(HERE, "history.json")
    hprev = json.load(open(hp)) if os.path.exists(hp) else {}
    hist = {"updated": NOW.isoformat(), "series": dict(hprev.get("series", {})), "releases": hprev.get("releases", {})}

    def history_block():
        if not KEY: raise RuntimeError("FRED_API_KEY not set")
        failed = []
        for k, (series, kind, keep) in HIST.items():
            try:
                lag = 12 if kind == "yoy" else 1 if kind in ("mom", "diff") else 0
                obs = fred(series, keep + lag)[::-1]            # oldest -> newest
                v = [x for _, x in obs]
                if kind == "level": pts = list(zip([d for d, _ in obs], v))
                elif kind == "k": pts = [(d, x / 1000) for d, x in obs]
                elif kind == "diff": pts = [(obs[i][0], v[i] - v[i - 1]) for i in range(1, len(obs))]
                elif kind == "mom": pts = [(obs[i][0], (v[i] / v[i - 1] - 1) * 100) for i in range(1, len(obs))]
                elif kind == "yoy": pts = [(obs[i][0], (v[i] / v[i - 12] - 1) * 100) for i in range(12, len(obs))]
                else:   # steps
                    pts = [obs[i] for i in range(len(obs)) if i == 0 or i == len(obs) - 1 or obs[i][1] != obs[i - 1][1]]
                hist["series"][k] = [[d, round(x, 3)] for d, x in pts]
            except Exception as e: failed.append(f"{k}: {e}")
        if failed: raise RuntimeError(" | ".join(failed))
    run("history", history_block)

    # "Previous" release value for the Economic Engine's vs-previous score. FRED series are revised, so this is the revised prior value.
    # For the daily Fed-rate series (steps) it is the level before the last change.
    for k, pts in hist["series"].items():
        if k not in out["indicators"] or len(pts) < 2: continue
        last = pts[-1][1]
        prevpt = next((q for q in reversed(pts[:-1]) if q[1] != last), None) if k == "rates" else pts[-2]
        if prevpt: out["indicators"][k]["previous"] = round(prevpt[1], 3); out["indicators"][k]["previousDate"] = prevpt[0]
    for k, v in cons.get("previous", {}).items():          # ISM PMIs are not on FRED: type the prior reading in consensus.json
        if v is not None and not (k in ai_ok and out["indicators"].get(k, {}).get("previous") is not None):
            out["indicators"].setdefault(k, {})["previous"] = v

    # Release log: one entry per indicator per release. An Expected value is only logged when it is current
    # (needsConsensus False), otherwise it may still belong to the previous release.
    for k, v in out["indicators"].items():
        if v.get("actual") is None: continue
        log = hist["releases"].setdefault(k, [])
        e = next((x for x in log if x["releaseISO"] == v["releaseISO"]), None)
        if e is None: e = {"releaseISO": v["releaseISO"]}; log.append(e)
        e["actual"] = v["actual"]
        if v.get("expected") is not None and not v.get("needsConsensus"):
            e["expected"] = v["expected"]; e.pop("proxy", None)
        elif v.get("expectedProxy") is not None and "expected" not in e:
            e["expected"] = v["expectedProxy"]; e["proxy"] = True        # 4-week average stand-in (claims)
        log.sort(key=lambda x: x["releaseISO"])
        del log[:-RELEASE_LOG_MAX]
    for k in ("pmi", "ismServices"):
        v = out["indicators"].get(k, {})
        if v.get("previous") is None:
            older = [x for x in hist["releases"].get(k, []) if x["releaseISO"] < v.get("releaseISO", "") and x.get("actual") is not None]
            if older: v["previous"] = older[-1]["actual"]
    json.dump(hist, open(hp, "w"), indent=1)
    open(os.path.join(HERE, "history.js"), "w").write("window.AUTO_HISTORY = " + json.dumps(hist) + ";\n")

    json.dump(out, open(path, "w"), indent=1)
    open(os.path.join(HERE, "data.js"), "w").write("window.AUTO_DATA = " + json.dumps(out) + ";\n")
    print(json.dumps(st, indent=1))

if __name__ == "__main__":
    main()
