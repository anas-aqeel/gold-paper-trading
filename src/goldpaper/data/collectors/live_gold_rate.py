"""PakGold's local Rawa/TT-bar buy/sell, dollar and world spot card, and LivePriceOfGold's world spot ticker: three
pages read concurrently into one v3 dict; pakgold's silver page on its own (silver_rate). Local gold is never converted
to USD. Amounts are 4-dp Decimal strings (round half up) or null with a warning; times are the pages' own (UTC), never
guessed. Status: success (every page ok and fresh), partial (usable prices left), error."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from html.parser import HTMLParser
from urllib.error import HTTPError

from goldpaper.data.http import ExtractionError, fetch_html, page_error_code

URLS = {
    "international_usd": "https://www.livepriceofgold.com/usa-gold-price.html",
    "converted_spot_pkr": "https://www.livepriceofgold.com/pakistan-gold-price.html",
    "local_pkr": "https://www.pakgold.net/",
}
SILVER_URL = "https://www.pakgold.net/silver-rate-pakistan"
PAGES = {**URLS, "silver_pkr": SILVER_URL}
SILVER_BOARDS = {"tt_bar": "Silver TT Bar", "999": "Local Silver"}   # each board's label, as the page writes it
MAX_AGE_SECONDS, MAX_BYTES = 300, 3_000_000
PKT = timezone(timedelta(hours=5))
ERROR_MESSAGES = {"HTTP_ERROR": "Source returned an unsuccessful HTTP status.",
    "TIMEOUT": "Source request timed out.", "NETWORK_ERROR": "Source could not be reached.",
    "INVALID_RESPONSE": "Source did not return supported HTML.",
    "EXTRACTION_FAILED": "Required unambiguous {metal} quotes could not be extracted.",
    "INTERNAL_ERROR": "Source could not be processed."}

class Node:
    def __init__(self, tag="root", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []
    def text(self):
        if self.tag in {"script", "style", "noscript", "template"}: return ""
        return " ".join(" ".join(c.text() if isinstance(c, Node) else c for c in self.children).split())
    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c, Node): yield from c.walk()
    def find(self, tag=None, **attrs):
        return [n for n in self.walk() if (tag is None or n.tag == tag) and all(n.attrs.get(k) == v for k,v in attrs.items())]

class DOM(HTMLParser):
    VOID={"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root=Node(); self.stack=[self.root]; self.feed(html)
    def handle_starttag(self, tag, attrs):
        n=Node(tag,attrs); self.stack[-1].children.append(n)
        if tag not in self.VOID: self.stack.append(n)
    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag: del self.stack[i:]; break
    def handle_data(self, data): self.stack[-1].children.append(data)
    def one(self, required=False, tag=None, **attrs):
        a=self.root.find(tag,**attrs)
        if len(a)>1 or (required and len(a)!=1): raise ExtractionError("Missing/duplicate selector")
        return a[0] if a else None

def number(text):
    if not isinstance(text,str): raise ExtractionError("Missing amount")
    t=re.sub(r"Rs\.?|PKR|USD|\$|▲", "",text).strip()
    if t.startswith("(") and t.endswith(")"): t=t[1:-1].strip()
    t=re.sub(r"(?<=\d)\s+(?=\d)","",t)
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",t): raise ExtractionError("Invalid amount")
    n=Decimal(t.replace(",",""))
    if n<=0: raise ExtractionError("Nonpositive amount")
    return n

def amount(n):
    if n is None: return None
    with localcontext() as c:
        c.prec=40; n=Decimal(n).quantize(Decimal("0.0001"),rounding=ROUND_HALF_UP)
    return format(abs(n) if n==0 else n,".4f")

def iso(t): return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")
def issue(source,code,field): return {"source":source,"code":code,"field":field}
def read(dom,warnings,source,id,required=False):
    try:
        n=dom.one(required=required,id=id)
        if n is None: raise ExtractionError("Missing optional field")
        return amount(number(n.text()))
    except ExtractionError:
        if required: raise
        warnings.append(issue(source,"MISSING_OR_INVALID_FIELD",id)); return None

def parse_time(text, month=False):
    if month:
        m=re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s+(\d{1,2}):(\d{2})",text.strip())
        if not m: raise ValueError("Invalid UTC time")
        d,mo,y,h,mi=m.groups(); months={v:i for i,v in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(),1)}
        return datetime(int(y),months[mo[:3].lower()],int(d),int(h),int(mi),tzinfo=timezone.utc)
    m=re.fullmatch(r"(\d{2})-(\d{2})-(\d{4})\s+(\d{1,2}):(\d{2})(?:\s*([AP]M))?",text.strip(),re.I)
    if not m: raise ValueError("Invalid PKT time")
    d,mo,y,h,mi,p=m.groups(); h=int(h)
    if p:
        if not 1<=h<=12: raise ValueError("Invalid hour")
        h=h%12+(12 if p.upper()=="PM" else 0)
    return datetime(int(y),int(mo),int(d),h,int(mi),tzinfo=PKT)

def safe_time(fn,warnings,source,field):
    try:
        t=fn()
        if not t or t.tzinfo is None: raise ValueError("Unknown timezone")
        return iso(t)
    except (ValueError,KeyError,TypeError,AttributeError,IndexError):
        warnings.append(issue(source,"UNKNOWN_TIMESTAMP",field)); return None

def source_template(s):
    return {"url":PAGES[s],"status":"unavailable","http_status":None,"retrieved_at":None,
        "source_updated_at":None,"timestamp_kind":None,"age_seconds":None,"freshness":"unavailable","error":None}
def international_template():
    return {"status":"unavailable","source":None,"currency":"USD","unit":"troy_ounce",
        "classification":"direct_international_spot_not_converted_local_gold","spot":None,
        "buy":None,"sell":None,"source_updated_at":None,
        "timestamp_kind":None,"exchange_tick_timestamp_verified":False}
def product(): return {"purity_karat":24,"unit":"tola","buy":None,"sell":None}
def local_template():
    return {"status":"unavailable","source":"local_pkr","currency":"PKR","market":"Rawalpindi/Islamabad",
        "classification":"provider_published_local_bullion","pricing_method":"local_base_with_provider_international_adjustments",
        "source_updated_at":None,"timestamp_kind":"page_updated","exchange_tick_timestamp_verified":False,
        "base_confirmed_at":None,"rawa":product(),"tt_bar":product()}
def empty_result():
    return {"schema_version":"3.0","status":"error","retrieved_at":"",
        "amount_format":"decimal_string_4dp","read_mode":"website_snapshot_not_stream",
        "international":international_template(),"local":local_template(),
        "international_cross_check":{"source":"local_pkr","currency":"USD","unit":"troy_ounce","spot":None,
            "source_updated_at":None},
        "fx":{"base_currency":"USD","quote_currency":"PKR","pakgold_open_market":{"buy":None,"sell":None}},
        "sources":{s:source_template(s) for s in URLS},"warnings":[],"errors":[]}

def parse_liveprice(html,source):
    d,w=DOM(html),[]
    q=international_template(); q.update(status="available",source=source,timestamp_kind="page_live_update")
    q["spot"]=read(d,w,source,"ozvalue",required=True)
    ts=re.findall(r"Live update:\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4}\s+\d{1,2}:\d{2})\s+UTC",d.root.text())
    q["source_updated_at"]=safe_time(lambda:parse_time(ts[0],True) if len(ts)==1 else None,w,source,"source_updated_at")
    return {"international":q,"updated_at":q["source_updated_at"],"warnings":w}

def page_time(d,w,source):
    """The page's one zoned <time datetime> in UTC, else None with a warning."""
    times=[n.attrs["datetime"] for n in d.root.find("time")
           if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*(?:[+-]\d{2}:\d{2}|Z)",n.attrs.get("datetime",""))]
    return safe_time(lambda:datetime.fromisoformat(times[0]) if len(times)==1 else None,w,source,"source_updated_at")

def parse_pakgold(html):
    d,w=DOM(html),[]; source="local_pkr"; loc=local_template()
    for key,prefix in (("rawa","Rawa"),("tt_bar","Pcs")):
        p=loc[key]
        for side in ("buy","sell"): p[side]=read(d,w,source,"v"+prefix+side.title(),required=True)
        if Decimal(p["buy"])>Decimal(p["sell"]): raise ExtractionError("Crossed buy/sell")
    loc["source_updated_at"]=page_time(d,w,source)
    conf=d.one(id="vRateTime")
    loc["base_confirmed_at"]=safe_time(lambda:parse_time(conf.text()),w,source,"base_confirmed_at")
    q=international_template(); q.update(source=source,timestamp_kind="page_updated",source_updated_at=loc["source_updated_at"])
    q["spot"]=read(d,w,source,"vGoldOz"); q["status"]="available" if q["spot"] else "unavailable"
    fx={"buy":None,"sell":None}; cur=d.one(id="vCurList")
    if cur:
        usd=[n for n in cur.find("div") if "v2-cur-line" in n.attrs.get("class","").split() and n.text().startswith("USD ")]
        if len(usd)>1: raise ExtractionError("Duplicate currency row")
        vals=usd[0].find("b") if usd else []
        if len(vals)==2: fx.update(buy=amount(number(vals[0].text())),sell=amount(number(vals[1].text())))
    loc["status"]="available"
    w.append(issue(source,"LOCAL_VALUES_INCLUDE_PROVIDER_ADJUSTMENTS","local.pricing_method"))
    return {"local":loc,"international":q,"fx":fx,"updated_at":loc["source_updated_at"],"warnings":w}

def parse_pakgold_silver(html):
    """Each board by its text, exactly once: 'Silver TT Bar (per tola) Sell 5,180 PKR Buy 5,120 PKR Updated 30-11-2026
    05:42 PM PKT' (its Updated: when the rate was set); the page's own time (<time datetime>) as for gold."""
    d,w=DOM(html),[]; text=d.root.text(); boards={}
    for key,label in SILVER_BOARDS.items():
        m=re.findall(re.escape(label)+r" \(per tola\) Sell ([\d,]+) PKR Buy ([\d,]+) PKR Updated "
                     r"(\d{2}-\d{2}-\d{4} \d{1,2}:\d{2} [AP]M) PKT",text)
        if len(m)!=1: raise ExtractionError("Missing/duplicate silver board")
        sell,buy=amount(number(m[0][0])),amount(number(m[0][1]))
        if Decimal(buy)>Decimal(sell): raise ExtractionError("Crossed buy/sell")
        boards[key]={"sell":sell,"buy":buy,"confirmed_at":safe_time(lambda:parse_time(m[0][2]),w,"silver_pkr",key)}
    return {"boards":boards,"updated_at":page_time(d,w,"silver_pkr"),"warnings":w}

def load_source(s,clock,user_agent):
    info,data,code=source_template(s),None,None
    try:
        html=fetch_html(info["url"],user_agent,MAX_BYTES); info["http_status"]=200
        own={"local_pkr":parse_pakgold,"silver_pkr":parse_pakgold_silver}.get(s)   # pakgold's pages
        data=own(html) if own else parse_liveprice(html,s)
        info.update(status="ok",source_updated_at=data["updated_at"],
                    timestamp_kind="page_updated" if own else "page_live_update")
    except Exception as e:
        code=page_error_code(e)
        if isinstance(e,HTTPError): info["http_status"]=e.code
    info["retrieved_at"]=iso(clock.now())
    if code: info.update(status="error",error={"code":code,"message":ERROR_MESSAGES[code].format(
        metal="silver" if s=="silver_pkr" else "gold")})
    return info,data

def age(timestamp,now):
    return int((now-datetime.fromisoformat(timestamp.replace("Z","+00:00"))).total_seconds()) if timestamp else None
def freshness(timestamp,now):
    a=age(timestamp,now)
    if a is None: return "unknown",None
    if a < -90: return "clock_skew",a
    return ("stale" if a>MAX_AGE_SECONDS else "fresh"),max(a,0)

def silver_rate(clock,keys,user_agent):
    """pakgold's silver page: both boards a tola, the page's time and its freshness (as the gold page's); status
    success, partial (stale or no page time) or error."""
    info,data=load_source("silver_pkr",clock,user_agent); now=getattr(clock,"precise_now",clock.now)()
    r={"schema_version":"1.0","status":"error","retrieved_at":iso(now),"boards":None,"source_updated_at":None,
       "sources":{"silver_pkr":info},"warnings":[],"errors":[]}
    if info["status"]!="ok": r["errors"].append({"source":"silver_pkr",**info["error"]}); return r
    info["freshness"],info["age_seconds"]=freshness(info["source_updated_at"],now)
    fresh=info["freshness"]=="fresh"
    r.update(status="success" if fresh else "partial",boards=data["boards"],source_updated_at=data["updated_at"],
             warnings=[issue("silver_pkr","SOURCE_TIME_"+info["freshness"].upper(),"source_updated_at")]*(not fresh)
             +data["warnings"])
    return r

def live_gold_rate(clock,keys,user_agent):
    """Reads only the pages in keys (a paused site's pages are left out and stay unavailable), as user_agent."""
    r=empty_result()
    with ThreadPoolExecutor(max_workers=3) as pool: loaded=dict(zip(keys,pool.map(lambda s:load_source(s,clock,user_agent),keys)))
    now=getattr(clock,"precise_now",clock.now)(); r["retrieved_at"]=iso(now)   # ages truncate toward zero
    for s,(info,data) in loaded.items():
        if info["status"]=="ok":
            info["freshness"],info["age_seconds"]=freshness(info["source_updated_at"],now)
            if info["freshness"]!="fresh": r["warnings"].append(issue(s,"SOURCE_TIME_"+info["freshness"].upper(),"source_updated_at"))
            r["warnings"].extend(data["warnings"])
        else: r["errors"].append({"source":s,**info["error"]})
        r["sources"][s]=info
    usd,converted,pk=(loaded.get(s,(None,None))[1] for s in URLS)
    if usd:
        r["international"]=usd["international"]
    elif converted:
        # This page's USD ticker IS an international quote, not its converted PKR table.
        r["international"]=converted["international"]
        r["warnings"].append(issue("converted_spot_pkr","DIRECT_USD_TICKER_FALLBACK","international.source"))
    elif pk and pk["international"]["spot"]:
        r["international"]=pk["international"]
        r["warnings"].append(issue("local_pkr","DIRECT_USD_CARD_FALLBACK","international.source"))
    if pk:
        r["local"]=pk["local"]; r["fx"]["pakgold_open_market"]=pk["fx"]
        r["international_cross_check"].update(spot=pk["international"]["spot"],source_updated_at=pk["updated_at"])
        if (a:=age(r["local"]["base_confirmed_at"],now)) is None or a>MAX_AGE_SECONDS:
            r["warnings"].append(issue("local_pkr","LOCAL_CONFIRMATION_OLD_OR_UNKNOWN","local.base_confirmed_at"))
    q=r["international"]
    if q["spot"]:
        r["warnings"].append(issue(q["source"],"GENUINE_INTERNATIONAL_BID_ASK_NOT_PUBLISHED","international.buy_sell"))
    usable=q["spot"] is not None or r["local"]["rawa"]["sell"] is not None
    complete=all(i["status"]=="ok" and i["freshness"]=="fresh" for i in r["sources"].values())
    r["status"]="success" if complete else "partial" if usable else "error"
    r["warnings"]=[dict(zip(("source","code","field"),x)) for x in sorted({(x["source"],x["code"],x["field"]) for x in r["warnings"]})]
    return r
