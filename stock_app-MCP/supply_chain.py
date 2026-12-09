# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / supply_chain.py  —  個股「上中下游」產業鏈邏輯連結
================================================================================
這支程式做什麼？
  輸入一檔股票代號，找出它在哪幾條產業鏈、位在上游／中游／下游哪一個環節，
  列出它的「上游環節」「同環節同業」「下游環節」代表公司（環節劃分依櫃買中心產業價值鏈平台），
  再用本系統的季線／年線位階比較整條鏈的強弱，寫出連動解讀。

資料來源（公開免費）：
  證券櫃檯買賣中心「產業價值鏈資訊平台」 https://ic.tpex.org.tw
    company_chain.php?stk_code=<代號>   → 這檔股票屬於哪些產業鏈、哪個子環節
    introduce.php?ic=<產業代碼>           → 該產業的上／中／下游環節與各環節公司名單
  位階：Yahoo 日線算季線、年線（分類規則與分析師觀點 analyst.position 相同）
  代表股：每個環節依最近交易日成交值（證交所／櫃買行情）由大到小挑選

快取：產業鏈頁面很少變動，存在 out\\chain_cache\\，預設 7 天內不重抓。
輸出：out\\chain_<代號>.json（本機網頁「產業鏈上中下游」區塊會讀它）

注意：連動解讀是本系統依技術位階做的「觀察提示」，不是分析師說法，也不構成投資建議。
只用 Python 標準函式庫。
命令列：python supply_chain.py 3234        （單檔）
        python supply_chain.py              （全部自選股）
================================================================================
"""
import os, re, sys, json, time, html, datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import daily  # noqa: E402

SITE = "https://ic.tpex.org.tw/"
CACHE = os.path.join(daily.OUT, "chain_cache")
CACHE_DAYS = 7
STAGE_ORDER = {"上游": 0, "中游": 1, "下游": 2}
POS_LABEL = {"high": "高檔", "neutral": "季線上整理", "below_ma60": "跌破季線", "oversold": "年線下超跌"}


# ------------------------------------------------------------------------------
# 1. 下載＋快取
# ------------------------------------------------------------------------------
def fetch(path, max_age_days=CACHE_DAYS):
    """抓產業價值鏈平台的頁面；out\\chain_cache 有 max_age_days 天內的檔案就直接用。"""
    os.makedirs(CACHE, exist_ok=True)
    fn = os.path.join(CACHE, re.sub(r"[^\w.=-]", "_", path) + ".html")
    if os.path.exists(fn) and time.time() - os.path.getmtime(fn) < max_age_days * 86400:
        return open(fn, encoding="utf-8").read()
    try:
        s = daily.get(SITE + path)
    except Exception:
        if os.path.exists(fn):                                   # 網路失敗時用舊快取
            return open(fn, encoding="utf-8").read()
        raise
    open(fn, "w", encoding="utf-8").write(s)
    return s


def short(name):
    """環節名稱去掉括號裡的舉例，例如「光通訊設備(如光纖電纜、光傳輸設備)」→「光通訊設備」。"""
    return re.sub(r"[(（]如[^)）]*[)）]", "", name).strip() or name


def _clean(s):
    return html.unescape(re.sub(r"\s+", "", re.sub(r"<[^>]+>", "", s or "")))


# ------------------------------------------------------------------------------
# 2. 解析
# ------------------------------------------------------------------------------
def company_chains(code):
    """這檔股票屬於哪些產業鏈 → [{"ic":"I000","industry":"通信網路","sub":"主/被動元件"}]"""
    s = fetch(f"company_chain.php?stk_code={code}")
    name = None
    m = re.search(r"<h4><b>\s*\w+&nbsp;([^<]+)</b>\s*所屬產業鏈", s)
    if m:
        name = html.unescape(m.group(1)).strip()
    out = []
    for m in re.finditer(r'introduce\.php\?ic=(\w+)">([^<]+)</a>&nbsp;&gt;&nbsp;([^<]+)</h4>', s):
        out.append({"ic": m.group(1), "industry": html.unescape(m.group(2)).strip(), "sub": html.unescape(m.group(3)).strip()})
    return name, out


def _companies(block):
    """從公司名單 HTML 取出台股（有 stk_code 的）[(代號, 名稱, 類別)]；外國企業沒有代號，另外回傳名稱。"""
    rows, foreign, cat = [], [], ""
    for m in re.finditer(r"<b>([^<(]+)\(\d+家\)</b>|stk_code=(\w+)\" class=\"company-text-over\" title=\"([^\"]+)\""
                         r"|icon-globe\"></span>&nbsp;<a [^>]*title=\"([^\"]+)\"", block):
        if m.group(1):
            cat = m.group(1).strip()
        elif m.group(2):
            rows.append((m.group(2), html.unescape(m.group(3)), cat))
        elif m.group(4):
            foreign.append(html.unescape(m.group(4)))
    seen, uniq = set(), []
    for r in rows:
        if r[0] not in seen:
            seen.add(r[0]); uniq.append(r)
    return uniq, foreign


def industry(ic):
    """產業鏈結構 → {"ic","name","nodes":[{stage,id,name,companies,foreign,subs:[{id,name,companies}]}]}"""
    s = fetch(f"introduce.php?ic={ic}")
    t = re.search(r'<h3>([^<]+?)產業鏈簡介</h3>', s)
    name = html.unescape(t.group(1)).strip() if t else ic
    i, j = s.find('id="main_ic_panel"'), s.find('<div id="companyList_')
    panel = s[i:j if j > i else len(s)]
    nodes, stage = [], None
    for m in re.finditer(r'chain-title-(?:panel|down)">\s*(?:<center><div class="chain-title-down">)?\s*([^<]+?)\s*<'
                         r'|id="ic_link_(\w+)"[^>]*>(.*?)</div>'
                         r'|class="company-chain-panel-blank"[^>]*>(.*?)</div>', panel, re.S):
        if m.group(1):
            stage = m.group(1).strip()
        elif m.group(2):
            nodes.append({"stage": stage, "id": m.group(2), "name": _clean(m.group(3))})
        elif m.group(4) and _clean(m.group(4)):
            nodes.append({"stage": stage, "id": None, "name": _clean(m.group(4)), "companies": [], "foreign": [], "subs": []})
    lists = {}
    for m in re.finditer(r'<div id="companyList_(\w+)" title="[^"]*"(.*?)<span class="company-number">', s, re.S):
        lists.setdefault(m.group(1), m.group(2))                 # 頁面後段有一份列印版重複名單，只取第一份
    for n in nodes:
        if not n["id"]:
            continue
        blk = lists.get(n["id"], "")
        n["companies"], n["foreign"] = _companies(blk)
        n["subs"] = []
        names = {mm.group(1): _clean(re.sub(r"\(\d+家\)\s*$", "", _clean(mm.group(2)).replace("►", "")))
                 for mm in re.finditer(r'id="sc_link_(\w+)"[^>]*>(.*?)</div>', blk, re.S)}
        for mm in re.finditer(r'<table id="sc_company_(\w+)"(.*?)</table>', blk, re.S):
            cs, fg = _companies(mm.group(2))
            n["subs"].append({"id": mm.group(1), "name": names.get(mm.group(1), mm.group(1)), "companies": cs, "foreign": fg})
    return {"ic": ic, "name": name, "nodes": nodes}


# ------------------------------------------------------------------------------
# 3. 位階（季線／年線）
# ------------------------------------------------------------------------------
_POS = {}


def pos(code):
    """季線／年線位階（分類規則與 analyst.position 相同）。已知上市／上櫃時只試對應的 Yahoo 代號，速度快很多。"""
    if code not in _POS:
        try:
            liquidity()
            m = _MKT.get(code)
            sufs = (".TW",) if m == "上市" else (".TWO",) if m == "上櫃" else (".TW", ".TWO")
            sym, rows = daily.yahoo(code, sufs=sufs)
            _POS[code] = _classify(rows) if rows and len(rows) >= 61 else None
        except Exception:
            _POS[code] = None
    return _POS[code]


def _classify(rows):
    I = daily.indicators(rows)
    L = len(rows) - 1
    c, ma60, ma240 = I["c"][L], I["ma60"][L], I["ma240"][L]
    hi52 = max(I["h"][-250:])
    b60 = (c / ma60 - 1) * 100 if ma60 else None
    b240 = (c / ma240 - 1) * 100 if ma240 else None
    if ma240 and c < ma240:
        cls, key = "年線下超跌（撿便宜觀察）", "oversold"
    elif ma60 and c < ma60:
        cls, key = "跌破季線", "below_ma60"
    elif b60 is not None and (b60 >= 15 or (c >= hi52 * 0.95 and b60 >= 10)):
        cls, key = "高檔（獲利了結區）", "high"
    else:
        cls, key = "季線之上整理", "neutral"
    return {"close": daily.R(c), "chgp": daily.R((c / I["c"][L - 1] - 1) * 100), "ma60": daily.R(ma60), "ma240": daily.R(ma240),
            "bias60": daily.R(b60, 1), "bias240": daily.R(b240, 1), "hi52": daily.R(hi52), "k": daily.R(I["k"][L], 1),
            "rsi": daily.R(I["rsi"][L], 1), "position": cls, "pos_key": key, "date": I["d"][L],
            "ret5": daily.R((c / I["c"][L - 5] - 1) * 100, 1) if L >= 5 else None,
            "ret20": daily.R((c / I["c"][L - 20] - 1) * 100, 1) if L >= 20 else None}


def prefetch(codes, workers=6):
    """同時抓多檔日線算位階（6 條執行緒），比一檔一檔抓快很多。"""
    todo = [c for c in dict.fromkeys(codes) if c not in _POS]
    if not todo:
        return
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(pos, todo))


_LIQ = None
_MKT = {}


def liquidity():
    """最近交易日全市場成交值（億元＝張數×均價），用來挑每個環節的代表股（成交值大＝市場關注度高），
    同時記下每檔是上市或上櫃。存在 chain_cache/quotes_<日期>.json，同一天只抓一次；抓不到回傳 {}（改用名單原順序）。"""
    global _LIQ
    if _LIQ is not None:
        return _LIQ
    _LIQ = {}
    day = dt.datetime.utcnow() + dt.timedelta(hours=8)
    if day.hour < 15:
        day -= dt.timedelta(days=1)
    for _ in range(8):
        d8 = day.strftime("%Y%m%d")
        fn = os.path.join(CACHE, f"quotes_{d8}.json")
        if os.path.exists(fn):
            j = json.load(open(fn, encoding="utf-8"))
            if isinstance(j, dict) and "v" in j:
                _LIQ.update(j["v"]); _MKT.update(j["m"]); return _LIQ
        if day.weekday() < 5:
            try:
                q = daily.market_quotes(d8)
                if sum(1 for v in q.values() if v.get("mkt") == "上市") > 500:
                    _LIQ.update({c: round((v.get("volume") or 0) * (v.get("avg") or v.get("close") or 0) / 1e8, 2) for c, v in q.items()})
                    _MKT.update({c: v.get("mkt") for c, v in q.items()})
                    os.makedirs(CACHE, exist_ok=True)
                    json.dump({"date": d8, "v": _LIQ, "m": _MKT}, open(fn, "w", encoding="utf-8"), ensure_ascii=False)
                    return _LIQ
            except Exception:
                pass
        day -= dt.timedelta(days=1)
    return _LIQ


def pick(companies, n, exclude=(), prices=True):
    """取 n 檔代表股：依最近交易日成交值由大到小（查不到成交值的興櫃、外國企業排除）；每檔附位階。"""
    liq = liquidity()
    if liq:
        companies = sorted((c for c in companies if c[0] in liq), key=lambda c: -liq[c[0]])
    companies = [c for c in companies if c[0] not in exclude and re.fullmatch(r"\d{4}", c[0])]
    if prices:
        prefetch([c[0] for c in companies[:n + 3]])
    out = []
    for code, name, cat in companies:
        row = {"code": code, "name": name, "cat": cat, "value_e8": liq.get(code) if liq else None}
        if prices:
            p = pos(code)
            if not p:
                continue                                          # 興櫃或查不到日線
            row.update({k: p.get(k) for k in ("close", "chgp", "bias60", "bias240", "position", "pos_key", "date", "ret5", "ret20", "k", "rsi")})
        out.append(row)
        if len(out) >= n:
            break
    return out


def stats(rows):
    """一群股票的位階統計：檔數、站上季線比例、平均季線乖離、各位階檔數。"""
    rows = [r for r in rows if r.get("bias60") is not None]
    if not rows:
        return None
    cnt = {}
    for r in rows:
        cnt[r["pos_key"]] = cnt.get(r["pos_key"], 0) + 1
    above = sum(1 for r in rows if r["bias60"] >= 0)
    return {"n": len(rows), "above_ma60_pct": round(above * 100 / len(rows)), "avg_bias60": round(sum(r["bias60"] for r in rows) / len(rows), 1),
            "avg_chgp": round(sum((r.get("chgp") or 0) for r in rows) / len(rows), 2),
            "positions": {POS_LABEL.get(k, k): v for k, v in cnt.items()}}


def _desc(st):
    if not st:
        return "無資料"
    return f"{st['n']} 檔平均距季線 {st['avg_bias60']:+.1f}%、{st['above_ma60_pct']}% 站上季線"


# ------------------------------------------------------------------------------
# 4. 連動解讀（規則式，標明是本系統技術分類）
# ------------------------------------------------------------------------------
def link_notes(me, stage, up, peers, down, up_names, down_names):
    notes = []
    b = me.get("bias60") if me else None
    if b is None:
        return ["本股查不到日線，無法比較位階。"]
    if stage == "上游":
        notes.append("本股位在上游（材料／設計／設備端）：景氣通常要等中下游拉貨才會反映，下游轉強是領先訊號。")
    elif stage == "下游":
        notes.append("本股位在下游（成品／應用端）：上游報價或供給變化會影響成本，終端需求則直接反映在營收。")
    else:
        notes.append("本股位在中游（製造／組裝端）：同時受上游成本與下游拉貨影響，毛利率要看能否轉嫁。")
    if peers:
        d = b - peers["avg_bias60"]
        if d >= 5:
            notes.append(f"相對同業偏強：本股距季線 {b:+.1f}%，同業平均 {peers['avg_bias60']:+.1f}%，資金較集中在本股。")
        elif d <= -5:
            notes.append(f"相對同業偏弱：本股距季線 {b:+.1f}%，同業平均 {peers['avg_bias60']:+.1f}%，本股跌得比同業深，留意是個別利空還是落後、可能補漲。")
        else:
            notes.append(f"與同業同步：本股距季線 {b:+.1f}%，同業平均 {peers['avg_bias60']:+.1f}%，走勢主要跟族群一起動。")
    if down:
        if down["above_ma60_pct"] >= 50 and down["avg_bias60"] > b:
            notes.append(f"下游環節（{down_names}）位階比本股強（{_desc(down)}）：若下游持續轉強，可能帶動本股拉貨，觀察月營收是否跟上。")
        elif down["above_ma60_pct"] < 50 and down["avg_bias60"] < 0:
            notes.append(f"下游環節（{down_names}）多數仍在季線下（{_desc(down)}）：本股反彈要看下游是否先止跌。")
        else:
            notes.append(f"下游環節（{down_names}）：{_desc(down)}，與本股差距不大。")
    if up:
        if up["above_ma60_pct"] >= 50 and up["avg_bias60"] > 0:
            notes.append(f"上游環節（{up_names}）走強（{_desc(up)}）：可能代表整條鏈景氣回升；若上游是原料端，也可能是報價上漲帶來的成本壓力，要搭配毛利率看。")
        elif up["avg_bias60"] < 0:
            notes.append(f"上游環節（{up_names}）偏弱（{_desc(up)}）：上游尚未回溫；若是原料端，對本股成本有利，但整條鏈景氣訊號偏保守。")
        else:
            notes.append(f"上游環節（{up_names}）：{_desc(up)}。")
    return notes


# ------------------------------------------------------------------------------
# 5. 主功能
# ------------------------------------------------------------------------------
def _find_node(ind, code, sub):
    """找出本股所在的環節：先比對子環節／環節名稱，再用公司名單找代號。回傳 (node, subnode)。"""
    for n in ind["nodes"]:
        for s in n.get("subs", []):
            if s["name"] == sub:
                return n, s
        if n["name"] == sub:
            return n, None
    for n in ind["nodes"]:
        for s in n.get("subs", []):
            if any(c[0] == code for c in s["companies"]):
                return n, s
        if any(c[0] == code for c in n.get("companies", [])):
            return n, None
    return None, None


def analyze(code, per_node=4, peers_n=6, prices=True, save=True):
    """分析一檔股票的上中下游。回傳並寫入 out\\chain_<代號>.json。"""
    code = str(code).strip()
    name, belongs = company_chains(code)
    try:
        import analyst
        name = analyst.official_name(code, name or "")
    except Exception:
        pass
    me = pos(code) if prices else None
    res = {"code": code, "name": name or "", "updated": (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"),
           "self": me, "chains": [], "summary": [],
           "source": {"title": "櫃買中心 產業價值鏈資訊平台", "url": f"{SITE}company_chain.php?stk_code={code}"},
           "note": "上中下游分類來自櫃買中心產業價值鏈平台（公司自行申報）；位階與連動解讀是本系統技術分類，不是分析師說法，也不構成投資建議。"}
    if not belongs:
        res["summary"].append(f"產業價值鏈平台查不到 {code} 所屬產業鏈（可能是金融、傳產或尚未登錄）。")
    inds = {}
    for b in belongs:
        if b["ic"] not in inds:
            try:
                inds[b["ic"]] = industry(b["ic"])
            except Exception as e:
                res["summary"].append(f"{b['industry']} 產業鏈讀取失敗：{e}")
                continue
        ind = inds[b["ic"]]
        node, subnode = _find_node(ind, code, b["sub"])
        if not node:
            res["chains"].append({"industry": b["industry"], "ic": b["ic"], "sub": b["sub"], "stage": None, "error": "找不到所在環節"})
            continue
        stage = node["stage"]
        si = STAGE_ORDER.get(stage, 1)

        def group(cmp):
            gs = []
            for n in ind["nodes"]:
                if n is node or not cmp(STAGE_ORDER.get(n["stage"], 1)):
                    continue
                gs.append({"stage": n["stage"], "id": n["id"], "name": short(n["name"]), "full_name": n["name"],
                           "count": len(n.get("companies", [])), "foreign": n.get("foreign", [])[:4],
                           "stocks": pick(n.get("companies", []), per_node, exclude={code}, prices=prices)})
            return gs

        up, down = group(lambda x: x < si), group(lambda x: x > si)
        same = group(lambda x: x == si)
        base = subnode["companies"] if subnode else node.get("companies", [])
        peers = pick(base, peers_n, exclude={code}, prices=prices)
        flat = lambda gs: [s for g in gs for s in g["stocks"]]
        st = {"self": me, "peers": stats(peers), "up": stats(flat(up)), "down": stats(flat(down)), "same_stage": stats(flat(same))}
        names = lambda gs: "、".join(dict.fromkeys(short(g["name"]) for g in gs)) or "無"
        links = link_notes(me, stage, st["up"], st["peers"], st["down"], names(up), names(down)) if prices else []
        flow = f"{names(up) if up else '（最上游）'} → 【{short(node['name'])}{('／' + short(subnode['name'])) if subnode else ''}】 → {names(down) if down else '（最下游）'}"
        res["chains"].append({"industry": ind["name"], "ic": b["ic"], "sub": b["sub"], "stage": stage,
                              "node": {"id": node["id"], "name": node["name"]},
                              "subnode": {"id": subnode["id"], "name": subnode["name"]} if subnode else None,
                              "flow": flow, "upstream": up, "same_stage": same, "downstream": down,
                              "peers": peers, "peer_count": len(base), "stats": st, "links": links,
                              "url": f"{SITE}introduce.php?ic={b['ic']}"})
        res["summary"].append(f"{ind['name']}｜{stage}・{b['sub']}：{flow}")
    if save:
        json.dump(res, open(os.path.join(daily.OUT, f"chain_{code}.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return res


def slim(res):
    """給 MCP 回傳用的精簡版（不含外國企業與同階段其他環節的完整名單）。"""
    out = {k: res[k] for k in ("code", "name", "updated", "self", "summary", "source", "note")}
    out["chains"] = []
    for c in res["chains"]:
        if c.get("error"):
            out["chains"].append(c); continue
        g = lambda gs: [{"name": x["name"], "stage": x["stage"], "stocks": [f"{s['code']}{s['name']}" + (f" {s['close']}（{POS_LABEL.get(s['pos_key'], '')} {s['bias60']:+.1f}%）" if s.get("bias60") is not None else "") for s in x["stocks"]]} for x in gs]
        out["chains"].append({"industry": c["industry"], "stage": c["stage"], "sub": c["sub"], "flow": c["flow"],
                              "upstream": g(c["upstream"]), "downstream": g(c["downstream"]),
                              "peers": [f"{s['code']}{s['name']}" + (f" {s['close']}（{POS_LABEL.get(s['pos_key'], '')} {s['bias60']:+.1f}%）" if s.get("bias60") is not None else "") for s in c["peers"]],
                              "stats": c["stats"], "links": c["links"], "url": c["url"]})
    return out


SCAN_DEFAULT = ("D000", "L000", "J000", "I000", "K000", "F000", "5300", "5400", "5500", "6000", "C100", "A300", "E000")


def scan(ics=SCAN_DEFAULT, per_node=5, save=True):
    """掃描多條產業鏈：每個環節取成交值前 per_node 檔，算平均季線乖離、站上季線比例、5 日／20 日漲跌，
    用來比較「哪個產業、哪一段供應鏈」目前相對強或弱。寫入 out\\chain_scan.json。"""
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    res = {"updated": (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"), "industries": [],
           "note": "每個環節取最近交易日成交值前幾大的上市櫃公司；強弱是本系統技術統計，不構成投資建議。"}
    for ic in ics:
        try:
            ind = industry(ic)
        except Exception as e:
            res["industries"].append({"ic": ic, "error": str(e)}); continue
        nodes, allrows = [], {}
        for n in ind["nodes"]:
            if not n.get("id") or not n.get("companies"):
                continue
            rows = pick(n["companies"], per_node)
            for r in rows:
                allrows[r["code"]] = r
            st = stats(rows) or {}
            nodes.append({"stage": n["stage"], "id": n["id"], "name": short(n["name"]), "count": len(n["companies"]),
                          "stocks": rows, "stats": st,
                          "ret5": avg([r["ret5"] for r in rows if r.get("ret5") is not None]),
                          "ret20": avg([r["ret20"] for r in rows if r.get("ret20") is not None])})
        rows = list(allrows.values())
        st = stats(rows) or {}
        res["industries"].append({"ic": ic, "name": ind["name"], "nodes": nodes, "stats": st,
                                  "ret5": avg([r["ret5"] for r in rows if r.get("ret5") is not None]),
                                  "ret20": avg([r["ret20"] for r in rows if r.get("ret20") is not None])})
    if save:
        json.dump(slim_scan(res), open(os.path.join(daily.OUT, "chain_scan.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return res


def slim_scan(res):
    """網頁用的精簡格式：產業 {name,b60,up,r5,r20,nodes:[{s 階段,n 環節,c 家數,b60,up,r5,r20,st 代表股名}]}。"""
    out = {"updated": res["updated"], "note": res["note"], "industries": []}
    for i in res["industries"]:
        if "nodes" not in i:
            continue
        st = i.get("stats") or {}
        out["industries"].append({"name": i["name"], "b60": st.get("avg_bias60"), "up": st.get("above_ma60_pct"), "r5": i.get("ret5"), "r20": i.get("ret20"),
            "nodes": [{"s": n["stage"], "n": n["name"], "c": n["count"], "b60": (n["stats"] or {}).get("avg_bias60"), "up": (n["stats"] or {}).get("above_ma60_pct"),
                       "r5": n.get("ret5"), "r20": n.get("ret20"), "st": [x["name"] for x in n["stocks"]][:4]} for n in i["nodes"]]})
    return out


def run_watch(per_node=3, peers_n=6):
    """全部自選股都做一次（每日批次用）。回傳每檔一行的紀錄。"""
    log = []
    for code, (name, _) in daily.load_watch().items():
        try:
            r = analyze(code, per_node=per_node, peers_n=peers_n)
            log.append(f"產業鏈 {code} {name}：" + ("；".join(r["summary"]) or "無資料"))
        except Exception as e:
            log.append(f"產業鏈 {code} {name} 失敗：{e}")
    return log


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--scan":
        r = scan(tuple(sys.argv[2].split(",")) if len(sys.argv) > 2 else SCAN_DEFAULT)
        for i in r["industries"]:
            print(i.get("name", i["ic"]), i.get("stats", {}).get("avg_bias60"), i.get("ret20"), i.get("error", ""))
    elif len(sys.argv) > 1:
        for c in sys.argv[1:]:
            print(json.dumps(slim(analyze(c)), ensure_ascii=False, indent=1))
    else:
        print("\n".join(run_watch()))
