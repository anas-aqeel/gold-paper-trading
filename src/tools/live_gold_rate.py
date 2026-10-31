#!/usr/bin/env python3
"""Gold market tool v3, Python 3.10+, no third-party dependencies.

    python readlatestgoldprice.py --pretty
    python readlatestgoldprice.py --tool-schema
    python readlatestgoldprice.py --output-schema
    from readlatestgoldprice import live_gold_rate
    data = live_gold_rate()

The agent tool name is live_gold_rate. readlatestgoldprice remains a Python
compatibility alias for existing integrations.

Reads THREE pages concurrently: international USD gold tables (including kg and
tola), international-spot-converted PKR tables, and PakGold's LOCAL Rawa/TT-Bar
buy/sell. Local gold is NEVER converted to USD and called international.
Published values remain separate from calculated valuations. Every requested
purity/unit has fixed keys, even when the provider does not publish that row.
23K and missing weight values are explicitly calculated, not fabricated quotes.
All amounts and percentages are fixed four-decimal strings or null. Use Decimal
for arithmetic. Round-half-up at the output boundary. Ages are integer seconds.

The tool reads current WEBSITE SNAPSHOTS, not a continuous streaming subscription.
Source timestamps are PAGE times, not authenticated exchange ticks. Old/unknown
times and source failures produce status=partial when any usable prices remain.
The latest LOCAL confirmation time is separate from the page timestamp, since
PakGold adjusts confirmed local prices as international gold changes. Direct
international market bid/ask are unavailable: retain null. LivePriceOfGold's
published bid/ask estimates are preserved under buy_estimate/sell_estimate.

Calculated rows use nominal karat/24; they do not establish actual assay purity
or a dealer's jewellery buyback quote. Making charges/taxes are excluded.
1 tola=11.664g; troy oz=31.1034768g; masha=tola/12; ratti=tola/96.
Published tables preserve each provider's OWN conversion/rounding conventions.
Sources are not synchronous; do not interpret their difference as arbitrage.

Contract v3 replaces v2. CLI exits: 0 success, 2 partial, 1 error. Normal stdout
contains JSON only. TOOL_DEFINITION and OUTPUT_SCHEMA are included for agents.
"""
from __future__ import annotations
import json
import re
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URLS = {
    "international_usd": "https://www.livepriceofgold.com/usa-gold-price.html",
    "converted_spot_pkr": "https://www.livepriceofgold.com/pakistan-gold-price.html",
    "local_pkr": "https://www.pakgold.net/",
}
KARATS = (24, 23, 22, 21, 20, 18, 16, 14, 12, 10, 9, 8, 6)
GRAMS = {"ratti": Decimal("0.1215"), "masha": Decimal("0.972"),
         "gram": Decimal(1), "10_grams": Decimal(10), "tola": Decimal("11.664"),
         "10_tola": Decimal("116.64"), "troy_ounce": Decimal("31.1034768"), "kilogram": Decimal(1000)}
MAX_AGE_SECONDS, TIMEOUT_SECONDS, MAX_BYTES = 300, 20, 3_000_000
PKT = timezone(timedelta(hours=5))
ERROR_MESSAGES = {"HTTP_ERROR": "Source returned an unsuccessful HTTP status.",
    "TIMEOUT": "Source request timed out.", "NETWORK_ERROR": "Source could not be reached.",
    "INVALID_RESPONSE": "Source did not return supported HTML.",
    "EXTRACTION_FAILED": "Required unambiguous gold quotes could not be extracted.",
    "INTERNAL_ERROR": "Source could not be processed."}
TOOL_DEFINITION = {"type": "function", "name": "live_gold_rate", "strict": True,
    "description": "Read international USD gold tables and Pakistan local Rawa/TT-Bar PKR buy/sell separately. Includes published kg/tola/oz/gram prices, purity tables, high/low/change, source timestamps, FX context and distinctly calculated missing weights/karats including 23K. Never infer international USD gold from local PKR gold. Missing quotes are null. Check status and warnings.",
    "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}}

class ExtractionError(ValueError):
    pass

class Node:
    def __init__(self, tag="root", attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []
    def text(self):
        if self.tag in {"script", "style", "noscript", "template"}: return ""
        return " ".join(" ".join(c.text() if isinstance(c, Node) else c for c in self.children).split())
    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c, Node): yield from c.walk()
    def find(self, tag=None, **attrs):
        return [n for n in self.walk() if (tag is None or n.tag == tag) and all(n.attrs.get(k) == v for k,v in attrs.items())]
    def ancestor(self, tag):
        n=self
        while n is not None:
            if n.tag == tag: return n
            n=n.parent
        return None

class DOM(HTMLParser):
    VOID={"area","base","br","col","embed","hr","img","input","link","meta","param","source","track","wbr"}
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root=Node(); self.stack=[self.root]; self.feed(html)
    def handle_starttag(self, tag, attrs):
        n=Node(tag,attrs,self.stack[-1]); self.stack[-1].children.append(n)
        if tag not in self.VOID: self.stack.append(n)
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag,attrs)
        if tag not in self.VOID: self.handle_endtag(tag)
    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag: del self.stack[i:]; break
    def handle_data(self, data): self.stack[-1].children.append(data)
    def one(self, required=False, tag=None, **attrs):
        a=self.root.find(tag,**attrs)
        if len(a)>1 or (required and len(a)!=1): raise ExtractionError("Missing/duplicate selector")
        return a[0] if a else None

def number(text, positive=True):
    if not isinstance(text,str): raise ExtractionError("Missing amount")
    negative="▼" in text or "−" in text
    t=re.sub(r"Rs\.?|PKR|USD|\$|▲|▼|%", "",text.replace("−","-")).strip()
    if t.startswith("(") and t.endswith(")"): t=t[1:-1].strip()
    t=re.sub(r"(?<=\d)\s+(?=\d)","",t)
    if not re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",t): raise ExtractionError("Invalid amount")
    n=Decimal(t.replace(",","")); n=-abs(n) if negative else n
    if not n.is_finite() or (positive and n<=0): raise ExtractionError("Nonpositive amount")
    return n

def amount(n):
    if n is None: return None
    with localcontext() as c:
        c.prec=40; n=Decimal(n).quantize(Decimal("0.0001"),rounding=ROUND_HALF_UP)
    return format(abs(n) if n==0 else n,".4f")

def iso(t): return t.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")
def issue(source,code,field): return {"source":source,"code":code,"field":field}
def read(dom,warnings,source,id=None,price=None,required=False,signed=False):
    try:
        n=dom.one(required=required,**({"id":id} if id else {"data-price":price}))
        if n is None: raise ExtractionError("Missing optional field")
        return amount(number(n.text(),not signed))
    except ExtractionError:
        if required: raise
        warnings.append(issue(source,"MISSING_OR_INVALID_FIELD",id or price)); return None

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

def stats(): return {k:None for k in ("high","low","change","change_percent")}
def published_row(): return {k:None for k in ("reference","summary_reference","buy_estimate","sell_estimate","high","low","change","reported_change","spread_percent","labor_percent")}
def matrix(factory): return {str(k)+"K":{u:factory() for u in GRAMS} for k in KARATS}
def calculated_row(): return {k:None for k in ("spot","buy","sell","high","low","change")}
def source_template(s):
    return {"url":URLS[s],"status":"unavailable","http_status":None,"retrieved_at":None,
        "source_updated_at":None,"timestamp_kind":None,"age_seconds":None,"freshness":"unavailable","error":None}
def international_template():
    return {"status":"unavailable","source":None,"currency":"USD","unit":"troy_ounce",
        "classification":"direct_international_spot_not_converted_local_gold","spot":None,
        "buy":None,"sell":None,"statistics":stats(),"source_updated_at":None,
        "timestamp_kind":None,"exchange_tick_timestamp_verified":False,"age_seconds":None,"freshness":"unavailable"}
def product():
    return {"purity_karat":24,"unit":"tola","buy":None,"sell":None,"spread":None,
        "statistics_side":"sell","statistics":stats()}
def local_template():
    return {"status":"unavailable","source":"local_pkr","currency":"PKR","market":"Rawalpindi/Islamabad",
        "classification":"provider_published_local_bullion","pricing_method":"local_base_with_provider_international_adjustments",
        "source_updated_at":None,"timestamp_kind":"page_updated","exchange_tick_timestamp_verified":False,
        "age_seconds":None,"freshness":"unavailable","base_confirmed_at":None,"base_confirmation_age_seconds":None,
        "rawa":product(),"tt_bar":product(),
        "published_purity_table_side":"sell",
        "published_rates":{p:matrix(lambda:{"reference":None,"buy":None,"sell":None}) for p in ("rawa","tt_bar")},
        "board_rate":{"purity_karat":21,"unit":"tola","price":None,"source_updated_at":None},
        "provider_parity":{"unit":"tola","value":None,"local_difference":None,"local_difference_percent":None}}
def fxrow(): return {"reference":None,"buy":None,"sell":None}
def empty_result():
    return {"schema_version":"3.0","status":"error","retrieved_at":"",
        "amount_format":"decimal_string_4dp","read_mode":"website_snapshot_not_stream",
        "international":international_template(),"local":local_template(),
        "published_international_usd":{"classification":"provider_published_usd_gold_tables",
            "bid_ask_type":"adjustable_spread_labor_estimates_not_exchange_bid_ask","rates":matrix(published_row)},
        "published_converted_spot_pkr":{"classification":"international_spot_converted_to_pkr_not_local_market_quote",
            "bid_ask_type":"adjustable_spread_labor_estimates_not_local_dealer_quotes","rates":matrix(published_row)},
        "international_cross_check":{"source":"local_pkr","currency":"USD","unit":"troy_ounce","spot":None,
            "source_updated_at":None,"difference_from_primary":None,"same_instant_comparison":False},
        "fx":{"base_currency":"USD","quote_currency":"PKR","pakgold_open_market":fxrow(),"livepriceofgold":fxrow()},
        "calculated_rates":{"classification":"derived_valuations_not_independently_observed_quotes",
            "purity_basis":"nominal_karat_divided_by_24","local_buy_sell_basis":"scaled_24k_bullion_excludes_jewellery_charges",
            "unit_grams":{u:format(g,"f") for u,g in GRAMS.items()},
            "international_usd":matrix(calculated_row),"local_rawa_pkr":matrix(calculated_row),"local_tt_bar_pkr":matrix(calculated_row)},
        "sources":{s:source_template(s) for s in URLS},"warnings":[],"errors":[]}

def validate_statistics(row,reference,warnings,source,field):
    if row.get("high") and row.get("low") and Decimal(row["high"])<Decimal(row["low"]):
        row["high"]=row["low"]=None; warnings.append(issue(source,"INVALID_HIGH_LOW",field))
    if row.get("change") and reference and abs(Decimal(row["change"]))>Decimal(reference):
        row["change"]=None; warnings.append(issue(source,"IMPLAUSIBLE_CHANGE",field))
    if reference and ((row.get("high") and Decimal(reference)>Decimal(row["high"])) or
                      (row.get("low") and Decimal(reference)<Decimal(row["low"]))):
        warnings.append(issue(source,"PRICE_OUTSIDE_REPORTED_RANGE",field))

def parse_liveprice(html,source):
    d,w=DOM(html),[]; usd=source=="international_usd"; suffix="" if usd else "_PKR"
    q=international_template(); q.update(status="available",source=source,timestamp_kind="page_live_update")
    q["spot"]=read(d,w,source,id="ozvalue",required=True)
    ticker=d.one(required=True,id="ozvalue").ancestor("li")
    m=re.search(r"High:\s*([\d,.]+)\s*\|\s*Low:\s*([\d,.]+)",ticker.text() if ticker else "")
    if m: q["statistics"].update(high=amount(number(m[1])),low=amount(number(m[2])))
    for k,i in (("change","XAUUSD_CHANGE"),("change_percent","XAUUSD_PERCENT")):
        found=ticker.find(id=i) if ticker else []
        if len(found)==1: q["statistics"][k]=amount(number(found[0].text(),False))
        else: w.append(issue(source,"MISSING_OR_AMBIGUOUS_TICKER_STAT",i))
    ts=re.findall(r"Live update:\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4}\s+\d{1,2}:\d{2})\s+UTC",d.root.text())
    q["source_updated_at"]=safe_time(lambda:parse_time(ts[0],True) if len(ts)==1 else None,w,source,"source_updated_at")
    rates=matrix(published_row)
    # Summary cells: distinct from detailed rows because providers sometimes disagree.
    codes={(24,"gram"):"GXAUUSD",(22,"gram"):"22GXAUUSD",(21,"gram"):"21GXAUUSD",
           (24,"troy_ounce"):"XAUUSD",(24,"tola"):"TXAUUSD",(24,"kilogram"):"KXAUUSD"}
    for (k,u),base in codes.items():
        code=base+suffix; matches=d.root.find("td",**{"data-price":code})
        if not matches: continue
        if len(matches)!=1: raise ExtractionError("Duplicate summary quote")
        n=matches[0]; row=rates[str(k)+"K"][u]
        row["summary_reference"]=amount(number(n.text()))
        row["reference"]=row["summary_reference"]
        row["buy_estimate"]=read(d,w,source,price=code+"_BID")
        row["sell_estimate"]=read(d,w,source,price=code+"_ASK")
        for key,attr in (("spread_percent","data-spread"),("labor_percent","data-labor")):
            if attr in n.attrs: row[key]=amount(number(n.attrs[attr],False))
    currency="USD" if usd else "PKR"; seen=set()
    for table in d.root.find("table"):
        # Identify actual table headers, not country lists or sidebar text.
        rows=table.find("tr")
        if not rows: continue
        header=rows[0].text()
        unit=next((u for label,u in (("Gram/","gram"),("Ounce/","troy_ounce"),("Kilo/","kilogram"),("Tola/","tola")) if label+currency in header),None)
        if unit is None: continue
        for tr in rows[1:]:
            cells=[n for n in tr.children if isinstance(n,Node) and n.tag in {"td","th"}]
            if len(cells)!=5: continue
            km=re.search(r"\b(24|23|22|21|20|18|16|14|12|10|9|8|6)\s*K\b",cells[0].text(),re.I)
            if not km: continue
            key=str(int(km[1]))+"K"; ident=(key,unit)
            if ident in seen: raise ExtractionError("Duplicate detailed quote")
            seen.add(ident); row=rates[key][unit]
            vals=[amount(number(c.text(),positive=i!=3)) for i,c in enumerate(cells[1:])]
            row.update(zip(("reference","high","low","change"),vals)); row["reported_change"]=row["change"]
            if row["summary_reference"] and row["reference"]!=row["summary_reference"]:
                delta=abs(Decimal(row["reference"])-Decimal(row["summary_reference"]))
                if delta>Decimal("1") and delta/Decimal(row["reference"])>Decimal("0.0001"):
                    w.append(issue(source,"SUMMARY_DETAIL_DISAGREEMENT",key+"."+unit))
            validate_statistics(row,row["reference"],w,source,key+"."+unit)
    if not seen: raise ExtractionError("No detailed weight/purity tables")
    # These two requested weights must actually be read on the USD page.
    if usd and any(rates["24K"][u]["reference"] is None for u in ("kilogram","tola","troy_ounce","gram")):
        raise ExtractionError("Incomplete international weight coverage")
    validate_statistics(q["statistics"],q["spot"],w,source,"spot")
    fx=fxrow()
    if not usd:
        for k,code in (("reference","USDPKR"),("buy","USDPKR_BID"),("sell","USDPKR_ASK")): fx[k]=read(d,w,source,price=code)
    return {"international":q,"rates":rates,"fx":fx,"updated_at":q["source_updated_at"],"warnings":w}

def parse_pakgold(html):
    d,w=DOM(html),[]; source="local_pkr"; loc=local_template()
    for key,prefix in (("rawa","Rawa"),("tt_bar","Pcs")):
        p=loc[key]
        for side in ("buy","sell"): p[side]=read(d,w,source,id="v"+prefix+side.title(),required=True)
        if Decimal(p["buy"])>Decimal(p["sell"]): raise ExtractionError("Crossed buy/sell")
        p["spread"]=amount(Decimal(p["sell"])-Decimal(p["buy"]))
        for k,tag in (("high","High"),("low","Low"),("change","Diff")): p["statistics"][k]=read(d,w,source,id="v"+prefix+tag,signed=k=="change")
        validate_statistics(p["statistics"],p["sell"],w,source,key)
        loc["published_rates"][key]["24K"]["tola"].update(buy=p["buy"],sell=p["sell"])
    times=[n.attrs["datetime"] for n in d.root.find("time")
           if re.fullmatch(r"\d{4}-\d{2}-\d{2}T.*(?:[+-]\d{2}:\d{2}|Z)",n.attrs.get("datetime",""))]
    loc["source_updated_at"]=safe_time(lambda:datetime.fromisoformat(times[0]) if len(times)==1 else None,w,source,"source_updated_at")
    conf=d.one(id="vRateTime")
    loc["base_confirmed_at"]=safe_time(lambda:parse_time(conf.text()),w,source,"base_confirmed_at")
    for u,tag in (("gram","vG1"),("10_grams","vG10"),("tola","vGTola")):
        for side,end in (("buy","B"),("sell","S")):
            value=read(d,w,source,id=tag+end)
            if value is not None: loc["published_rates"]["rawa"]["24K"][u][side]=value
    seen=set()
    for table in d.root.find("table"):
        rows=table.find("tr")
        if not rows or not all(t in rows[0].text() for t in ("Karat","Purity","1 gram","1 tola","1 ounce")): continue
        for tr in rows[1:]:
            cells=[n for n in tr.children if isinstance(n,Node) and n.tag in {"td","th"}]
            if len(cells)!=6 or cells[0].text() not in loc["published_rates"]["rawa"]: continue
            k=cells[0].text()
            if k in seen: raise ExtractionError("Duplicate purity row")
            seen.add(k)
            for u,c in zip(("gram","10_grams","tola","troy_ounce"),cells[2:]):
                loc["published_rates"]["rawa"][k][u]["reference"]=amount(number(c.text()))
    board=d.one(id="vB21"); bt=d.one(id="vBoardTime")
    if board: loc["board_rate"]["price"]=amount(number(board.text()))
    loc["board_rate"]["source_updated_at"]=safe_time(lambda:parse_time(bt.text()),w,source,"board_rate.source_updated_at")
    for k,ident in (("value","vXauPkr"),("local_difference","vXauDiff"),("local_difference_percent","vXauDiffPct")):
        loc["provider_parity"][k]=read(d,w,source,id=ident,signed=k!="value")
    q=international_template(); q.update(source=source,timestamp_kind="page_updated",source_updated_at=loc["source_updated_at"])
    q["spot"]=read(d,w,source,id="vGoldOz"); q["status"]="available" if q["spot"] else "unavailable"
    for k,i in (("high","vGoldHigh"),("low","vGoldLow")): q["statistics"][k]=read(d,w,source,id=i)
    fx=fxrow(); cur=d.one(id="vCurList")
    if cur:
        usd=[n for n in cur.find("div") if "v2-cur-line" in n.attrs.get("class","").split() and n.text().startswith("USD ")]
        if len(usd)>1: raise ExtractionError("Duplicate currency row")
        vals=usd[0].find("b") if usd else []
        if len(vals)==2: fx.update(buy=amount(number(vals[0].text())),sell=amount(number(vals[1].text())))
    loc["status"]="available"
    w.append(issue(source,"LOCAL_VALUES_INCLUDE_PROVIDER_ADJUSTMENTS","local.pricing_method"))
    return {"local":loc,"international":q,"fx":fx,"updated_at":loc["source_updated_at"],"warnings":w}

def fetch_html(url):
    req=Request(url,headers={"User-Agent":"Mozilla/5.0 GoldMarketReader/3.0","Accept":"text/html","Accept-Language":"en","Accept-Encoding":"identity","Cache-Control":"no-cache","Pragma":"no-cache"})
    with urlopen(req,timeout=TIMEOUT_SECONDS) as r:
        if r.status!=200 or r.headers.get_content_type()!="text/html": raise ValueError("Unsupported response")
        b=r.read(MAX_BYTES+1)
        if len(b)>MAX_BYTES: raise ValueError("Oversize response")
        return b.decode(r.headers.get_content_charset() or "utf-8","strict")

def load_source(s):
    info,data,code=source_template(s),None,None
    try:
        html=fetch_html(URLS[s]); info["http_status"]=200
        data=parse_pakgold(html) if s=="local_pkr" else parse_liveprice(html,s)
        info.update(status="ok",source_updated_at=data["updated_at"],timestamp_kind="page_updated" if s=="local_pkr" else "page_live_update")
    except HTTPError as e: code="HTTP_ERROR"; info["http_status"]=e.code
    except (TimeoutError,socket.timeout): code="TIMEOUT"
    except URLError as e: code="TIMEOUT" if isinstance(e.reason,(TimeoutError,socket.timeout)) else "NETWORK_ERROR"
    except ExtractionError: code="EXTRACTION_FAILED"
    except (ValueError,UnicodeError): code="INVALID_RESPONSE"
    except OSError: code="NETWORK_ERROR"
    except Exception: code="INTERNAL_ERROR"
    info["retrieved_at"]=iso(datetime.now(timezone.utc))
    if code: info.update(status="error",error={"code":code,"message":ERROR_MESSAGES[code]})
    return info,data

def age(timestamp,now):
    return int((now-datetime.fromisoformat(timestamp.replace("Z","+00:00"))).total_seconds()) if timestamp else None
def freshness(timestamp,now):
    a=age(timestamp,now)
    if a is None: return "unknown",None
    if a < -90: return "clock_skew",a
    return ("stale" if a>MAX_AGE_SECONDS else "fresh"),max(a,0)

def derive(base,denominator):
    out=matrix(calculated_row)
    with localcontext() as ctx:
        ctx.prec=40
        for k in KARATS:
            for u,g in GRAMS.items():
                f=Decimal(k)/24*g/denominator
                out[str(k)+"K"][u]={key:amount(Decimal(base[key])*f) if base.get(key) is not None else None for key in calculated_row()}
    return out

def live_gold_rate():
    r=empty_result()
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures={s:pool.submit(load_source,s) for s in URLS}
        loaded={s:futures[s].result() for s in URLS}
    now=datetime.now(timezone.utc); r["retrieved_at"]=iso(now)
    for s,(info,data) in loaded.items():
        if info["status"]=="ok":
            info["freshness"],info["age_seconds"]=freshness(info["source_updated_at"],now)
            if info["freshness"]!="fresh": r["warnings"].append(issue(s,"SOURCE_TIME_"+info["freshness"].upper(),"source_updated_at"))
            r["warnings"].extend(data["warnings"])
        else: r["errors"].append({"source":s,**info["error"]})
        r["sources"][s]=info
    usd=loaded["international_usd"][1]; converted=loaded["converted_spot_pkr"][1]; pk=loaded["local_pkr"][1]
    if usd:
        r["international"]=usd["international"]; r["published_international_usd"]["rates"]=usd["rates"]
    elif converted:
        # This page's USD ticker IS an international quote, not its converted PKR table.
        r["international"]=converted["international"]
        r["warnings"].append(issue("converted_spot_pkr","DIRECT_USD_TICKER_FALLBACK","international.source"))
    elif pk and pk["international"]["spot"]:
        r["international"]=pk["international"]
        r["warnings"].append(issue("local_pkr","DIRECT_USD_CARD_FALLBACK","international.source"))
    if converted:
        r["published_converted_spot_pkr"]["rates"]=converted["rates"]; r["fx"]["livepriceofgold"]=converted["fx"]
    if pk:
        r["local"]=pk["local"]; r["fx"]["pakgold_open_market"]=pk["fx"]
        r["international_cross_check"].update(spot=pk["international"]["spot"],source_updated_at=pk["updated_at"])
        loc=r["local"]; loc["base_confirmation_age_seconds"]=age(loc["base_confirmed_at"],now)
        if loc["base_confirmation_age_seconds"] is None or loc["base_confirmation_age_seconds"]>MAX_AGE_SECONDS:
            r["warnings"].append(issue("local_pkr","LOCAL_CONFIRMATION_OLD_OR_UNKNOWN","local.base_confirmed_at"))
        for p,target in (("rawa","local_rawa_pkr"),("tt_bar","local_tt_bar_pkr")):
            x=loc[p]; base={"spot":None,"buy":x["buy"],"sell":x["sell"],**{k:x["statistics"][k] for k in ("high","low","change")}}
            r["calculated_rates"][target]=derive(base,GRAMS["tola"])
    q=r["international"]
    if q["spot"]:
        base={"spot":q["spot"],"buy":None,"sell":None,**{k:q["statistics"][k] for k in ("high","low","change")}}
        r["calculated_rates"]["international_usd"]=derive(base,GRAMS["troy_ounce"])
        r["warnings"].append(issue(q["source"],"GENUINE_INTERNATIONAL_BID_ASK_NOT_PUBLISHED","international.buy_sell"))
    for key in ("international","local"):
        block=r[key]
        if block["status"]=="available": block["freshness"],block["age_seconds"]=freshness(block["source_updated_at"],now)
    cross=r["international_cross_check"]
    if q["spot"] and cross["spot"] and q["source"]!="local_pkr": cross["difference_from_primary"]=amount(Decimal(cross["spot"])-Decimal(q["spot"]))
    usable=q["spot"] is not None or r["local"]["rawa"]["sell"] is not None
    complete=all(i[0]["status"]=="ok" and i[0]["freshness"]=="fresh" for i in loaded.values())
    r["status"]="success" if complete else "partial" if usable else "error"
    r["warnings"]=[dict(zip(("source","code","field"),x)) for x in sorted({(x["source"],x["code"],x["field"]) for x in r["warnings"]})]
    return r

# Preserve existing Python integrations while exposing the clearer agent name.
readlatestgoldprice = live_gold_rate

def canonical_json(value): return json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":"))

def schema_of(v,key=""):
    if isinstance(v,bool): return {"type":"boolean"}
    if isinstance(v,str): return {"type":"string"}
    if v is None:
        if key in {"age_seconds","base_confirmation_age_seconds","http_status"}: return {"type":["integer","null"]}
        if key=="error": return {"oneOf":[{"type":"null"},schema_of({"code":"","message":""})]}
        out={"type":["string","null"]}
        if key in {"reference","summary_reference","buy_estimate","sell_estimate","spot","buy","sell","high","low","change","reported_change","spread_percent","labor_percent","change_percent","spread","price","value","local_difference","local_difference_percent","difference_from_primary"}:
            out["pattern"]=r"^-?\d+\.\d{4}$"
        if key in {"source_updated_at","base_confirmed_at","retrieved_at"}: out["format"]="date-time"
        return out
    if isinstance(v,int): return {"type":"integer"}
    if isinstance(v,list): return {"type":"array","items":schema_of({"source":"","code":"","field":""} if key=="warnings" else {"source":"","code":"","message":""})}
    return {"type":"object","properties":{k:schema_of(x,k) for k,x in v.items()},"required":list(v),"additionalProperties":False}
OUTPUT_SCHEMA={"$schema":"https://json-schema.org/draft/2020-12/schema",**schema_of(empty_result())}
OUTPUT_SCHEMA["properties"]["schema_version"]={"const":"3.0"}
OUTPUT_SCHEMA["properties"]["status"]={"enum":["success","partial","error"]}

if __name__=="__main__":
    args=sys.argv[1:]
    if args==["--tool-schema"]: print(canonical_json(TOOL_DEFINITION))
    elif args==["--output-schema"]: print(canonical_json(OUTPUT_SCHEMA))
    elif args in ([],["--pretty"]):
        result=live_gold_rate()
        print(json.dumps(result,indent=2,sort_keys=True,allow_nan=False) if args else canonical_json(result))
        raise SystemExit({"success":0,"partial":2,"error":1}[result["status"]])
    else:
        print("Usage: python readlatestgoldprice.py [--pretty|--tool-schema|--output-schema]",file=sys.stderr); raise SystemExit(64)
