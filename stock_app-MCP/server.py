# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / server.py  —  台股盤後分析平台的 MCP 伺服器
================================================================================
這支程式做什麼？
  讓 Claude（桌面版或雲端排程）可以直接呼叫「查股價、查指標、查分點、跑每日批次」
  這些功能。它本身不做計算，全部轉給 daily.py / build_view.py。

MCP 是什麼？
  Model Context Protocol：Claude 跟外部工具溝通的標準。Claude 桌面版啟動時會執行
  這支程式，透過「標準輸入／輸出」一行一行傳 JSON 訊息（JSON-RPC 2.0）。

怎麼註冊（已由安裝步驟寫好）：
  %APPDATA%\\Claude\\claude_desktop_config.json 裡的 mcpServers：
    "stock_app-MCP": {
      "command": "C:\\\\Users\\\\095002\\\\AppData\\\\Local\\\\Programs\\\\Python\\\\Python313\\\\python.exe",
      "args": ["C:\\\\mcp\\\\stock_app-MCP\\\\server.py"]
    }
  改完要重新啟動 Claude 桌面版才會生效。

工具清單（Claude 看得到的名稱）：
  daily_run           跑一次完整的每日批次（約 1~2 分鐘）
  stock_indicators    查單一股票最新技術指標
  broker_branch_buys  查某券商分點的買超排行
  kgi_board           凱基-台北 全部買賣超個股＋均價＋當日高低
  stock_main_force    個股主力進出（前 15 大買賣方）
  stock_institutions  個股三大法人買賣超
  hot10               凱基-台北 買超前十＋賣超前十
  market_run          更新大盤走勢（台灣指數、美股行情、焦點快訊）
  analyst_run         更新分析師觀點（鐘崑禎、何丞唐節目重點、點名個股高低位階）
  save_analyst_summary 寫入分析師觀點的文字摘要（今日變數、科技巨頭財報、買點、換股、自選股關聯）
  save_market_summary 寫入「盤前重點」文字（給本機網頁顯示）
  watchlist_get/set   讀取／修改自選股清單與頁籤名稱
  stock_directory     全部上市櫃個股代號＋名稱（選股搜尋用）
  build_view          重新產生本機 K 線網頁
  save_analysis       寫入分析師價位、新聞、走勢（給本機網頁顯示）
  output_files        列出輸出資料夾的檔案
  supply_chain        個股上中下游產業鏈：所在環節、上游／下游／同業代表股的位階與連動解讀
  supply_chain_watch  全部自選股做一次產業鏈分析（寫 chain_<代號>.json，本機網頁會顯示）
  chain_scan          13 條產業鏈各環節強弱（寫 chain_scan.json，網頁「產業鏈」分頁）
  flows_run           法人／外資／投信／主力依產業統計資金輪動（寫 flows.json，網頁「資金輪動」分頁）

只用 Python 標準函式庫。執行紀錄寫在 logs\\<日期>.log。
================================================================================
"""
import sys, os, json, traceback, datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import daily  # noqa: E402   （放在 sys.path 設定之後，確保匯入的是同資料夾的 daily.py）

SERVER = {"name": "stock_app-MCP", "version": "1.3.0"}
PROTO = "2025-06-18"                                           # 支援的 MCP 協定版本
LOG = os.path.join(BASE, "logs")
os.makedirs(LOG, exist_ok=True)


def log(msg):
    """寫一行執行紀錄到 logs\\YYYY-MM-DD.log（出錯時方便追查）。"""
    try:
        with open(os.path.join(LOG, dt.date.today().isoformat() + ".log"), "a", encoding="utf-8") as f:
            f.write(dt.datetime.now().strftime("%H:%M:%S ") + msg + "\n")
    except Exception:
        pass


# ==============================================================================
# 工具本體：每個 t_xxx 函式對應一個 MCP 工具，回傳的 dict 會變成 JSON 給 Claude
# ==============================================================================
def t_daily_run(top=10, scan=35, mode="after"):
    """跑每日批次。mode：after＝盤後（預設）、intraday＝盤中即時、auto＝依現在時間自動決定、closed＝只更新分析師觀點。"""
    if mode == "auto":
        mode = daily.update_mode()["mode"]
    if mode == "closed":
        import analyst, build_view
        log = analyst.main()
        return {"mode": "closed", "log": log, "view": build_view.build()}
    r = daily.main(int(top), int(scan), mode=mode)
    r["mode"] = mode
    return r


def t_update_mode():
    """依現在時間判斷「立即更新」該做什麼：closed（休市，不用更新）／intraday（09:01~14:00 盤中即時）／after（盤後）。"""
    return daily.update_mode()


def t_stock_indicators(code, rows=0):
    """單一股票最新技術指標；rows > 0 時另外附上最近 rows 根 K 棒。"""
    sym, data = daily.yahoo(str(code))
    if not data:
        raise ValueError(f"查不到 {code} 的日線（.TW / .TWO 都試過）")
    doc = daily.chart_doc(str(code), "", "", sym, data, keep=max(int(rows), 1))
    out = {"code": code, "sym": sym, "date": doc["d"][-1], "ind": doc["ind"], "auto_levels": doc["auto_levels"]}
    if int(rows) > 0:
        out["bars"] = [{"d": doc["d"][i], "o": doc["o"][i], "h": doc["h"][i], "l": doc["l"][i], "c": doc["c"][i], "v": doc["v"][i]}
                       for i in range(len(doc["d"]))]
    return out


def t_broker_branch_buys(broker="9200", branch="9268", days=1, limit=30):
    """任一券商分點的買超排行。broker/branch 是富邦 DJ 的代號（凱基=9200、凱基-台北=9268）。"""
    date, rows = daily.kgi_buys(str(broker), str(branch), int(days))
    return {"date": date, "broker": broker, "branch": branch, "days": days, "stocks_only": True, "rows": rows[:int(limit)]}


def t_kgi_board(days=1, limit=50):
    """凱基-台北 全部買超／賣超個股，含均價與當日高低。"""
    b = daily.kgi_board(int(days))
    b["buys"] = b["buys"][:int(limit)]
    b["sells"] = b["sells"][:int(limit)]
    return b


def t_stock_main_force(code):
    """個股主力進出：前 15 大買方與賣方券商分點。"""
    b, s, tb, ts = daily.main_force(str(code))
    return {"code": code, "top_buy": [{"broker": n, "net": v} for n, v in b], "top_sell": [{"broker": n, "net": v} for n, v in s],
            "total_buy": tb, "total_sell": ts, "net": (tb - ts) if tb is not None and ts is not None else None}


def t_stock_institutions(code):
    """個股三大法人最新一天買賣超。"""
    r = daily.institutions(str(code))
    if r is None:
        raise ValueError(f"查不到 {code} 的三大法人資料")
    return {"code": code, **r}


def t_hot10(top=10, scan=35, save=True):
    """凱基-台北 買超前 top＋賣超前 top。save=True 時同時寫入 hot10.json。
    回傳精簡版（不含 K 線陣列），避免訊息太長。"""
    h = daily.hot10(int(top), int(scan))
    h["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    if save:
        json.dump(h, open(os.path.join(daily.OUT, "hot10.json"), "w", encoding="utf-8"), ensure_ascii=False)
    slim = [{k: x.get(k) for k in ("side", "code", "name", "kgi_buy", "kgi_sell", "kgi_net", "kgi_buy_avg", "kgi_sell_avg", "kgi_avg_est",
                                  "day_high", "day_low", "inst", "top3_buy", "top3_sell", "mf_net")}
            | {"close": x["ind"]["close"], "chgp": x["ind"]["chgp"]}
            for x in h["items"]]
    return {"date": h["date"], "rule": h["rule"], "scanned": h["scanned"], "items": slim, "rejected": h["rejected"],
            "file": os.path.join(daily.OUT, "hot10.json") if save else None}


def t_market_run():
    """更新大盤走勢（同每天 07:00 的排程）。"""
    import market
    r = market.main()
    r["data"] = json.load(open(os.path.join(daily.OUT, "market.json"), encoding="utf-8"))
    return r


def t_save_market_summary(summary):
    """寫入盤前重點（3~5 點文字陣列）到 market_summary.json，並重產本機網頁。"""
    p = os.path.join(daily.OUT, "market_summary.json")
    json.dump({"summary": summary, "updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M")},
              open(p, "w", encoding="utf-8"), ensure_ascii=False)
    import build_view
    return {"file": p, "view": build_view.build()}


def t_analyst_run():
    """更新分析師觀點，回傳每位分析師的完整資料（含節目重點與個股位階）。"""
    import analyst
    log = analyst.main()
    import build_view
    build_view.build()
    docs = [json.load(open(os.path.join(daily.OUT, f"analyst_{a['id']}.json"), encoding="utf-8")) for a in analyst.ANALYSTS
            if os.path.exists(os.path.join(daily.OUT, f"analyst_{a['id']}.json"))]
    return {"log": log, "analysts": docs}


def t_save_analyst_summary(id, summary):
    """寫入分析師觀點的文字摘要到 analyst_<id>_summary.json，並重產本機網頁。
    summary 欄位：date、variables[]、giants[]、buy_points[]、rotation{high[],below_ma60[],oversold[]}、
    watch_notes[{code,note}]、takeaway（一句話）。"""
    p = os.path.join(daily.OUT, f"analyst_{id}_summary.json")
    json.dump(summary, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    import build_view
    return {"file": p, "view": build_view.build()}


def t_watchlist_get():
    """讀取自選股清單與頁籤名稱。updated＝最後修改時間（本機網頁儲存時寫入），
    雲端排程用它和雲端網頁的清單比較，哪邊比較新就用哪邊。"""
    st = daily.load_settings()
    return {"title": st["title"], "updated": st.get("updated"), "updated_by": st.get("updated_by"),
            "stocks": [dict({"code": c, "name": v[0], "market": v[1]}, **{k: x for k, x in (daily.load_holdings().get(c) or {}).items() if x is not None})
                       for c, v in daily.load_watch().items()]}


def t_watchlist_set(stocks, title=None, updated=None):
    """覆寫自選股清單（順序就是網頁上的頁籤順序）；title 有給就一併改頁籤名稱。
    stocks 例如 [{"code":"2330","name":"台積電","market":"上市"}]。
    改完要跑 daily_run，新股票的 K 線才會出現。"""
    w = {}
    for s in stocks:
        w[str(s["code"])] = [s.get("name", ""), s.get("market", "")]
    daily.save_watch(w)
    hold = daily.save_holdings_from(stocks, keep_missing=True)   # 有帶 cost/qty 就更新持股成本；沒帶就保留原本的
    st = daily.load_settings()
    if title:
        st["title"] = str(title)[:20]
    st["updated"] = updated or dt.datetime.now().astimezone().isoformat(timespec="seconds")
    st["updated_by"] = "cloud" if updated else "claude"
    daily.save_settings(st)
    return {"title": st["title"], "stocks": w, "holdings": hold, "updated": st["updated"]}


def t_stock_directory():
    """全部上市櫃個股代號＋名稱（約 1,900 檔），同時寫 stocklist.json。"""
    lst = daily.stock_directory()
    return {"count": len(lst), "file": os.path.join(daily.OUT, "stocklist.json")}


def t_build_view():
    """重新產生本機網頁 台股盤後K線.html。"""
    import build_view
    return {"file": build_view.build()}


def t_save_analysis(code, analysis):
    """寫入某檔自選股的研究結果到 analysis_<代號>.json。
    只接受這 6 個欄位：levels（價位線）、analysts（分析師重點）、news（新聞）、
    fund（基本面）、outlook（未來走勢文字）、week（本週預估區間）。"""
    keep = {k: analysis[k] for k in ("levels", "analysts", "news", "fund", "outlook", "week") if k in analysis}
    p = os.path.join(daily.OUT, f"analysis_{code}.json")
    json.dump(keep, open(p, "w", encoding="utf-8"), ensure_ascii=False)
    return {"file": p, "fields": list(keep)}


def t_supply_chain(code, per_node=4, peers=6, prices=True, save=True, full=False):
    """個股上中下游產業鏈分析（櫃買中心產業價值鏈平台＋本系統季線／年線位階）。
    full=True 回傳完整資料（含同階段其他環節、外國企業）；預設回傳精簡版。"""
    import supply_chain
    r = supply_chain.analyze(str(code), per_node=int(per_node), peers_n=int(peers), prices=bool(prices), save=bool(save))
    if save:
        import build_view
        build_view.build()
    out = r if full else supply_chain.slim(r)
    if save:
        out["file"] = os.path.join(daily.OUT, f"chain_{code}.json")
    return out


def t_supply_chain_watch(per_node=3, peers=6):
    """全部自選股做一次產業鏈分析，寫 chain_<代號>.json 並重產本機網頁。"""
    import supply_chain, build_view
    log = supply_chain.run_watch(int(per_node), int(peers))
    return {"log": log, "view": build_view.build()}


def t_chain_scan(per_node=5):
    """13 條產業鏈各環節強弱（成交值前幾大公司的平均距季線、5／20 日漲跌），寫 chain_scan.json 並重產本機網頁。"""
    import supply_chain, build_view
    r = supply_chain.scan(per_node=int(per_node))
    return {"file": os.path.join(daily.OUT, "chain_scan.json"), "data": supply_chain.slim_scan(r), "view": build_view.build()}


def t_flows_run(days=20, mainforce=6):
    """法人資金輪動：最近 days 個交易日三大法人（外資、投信、自營）買賣超依產業加總（億元），
    加上主力（前 15 大券商分點，每產業取成交值前 mainforce 檔）與千張大戶持股，寫 flows.json 並重產本機網頁。"""
    import flows, build_view
    r = flows.main(int(days), int(mainforce))
    view = build_view.build()
    slim = {k: r[k] for k in ("updated", "days", "recent", "totals", "tdcc", "watch", "note")}
    slim["industries"] = [{k: I.get(k) for k in ("name", "value", "recent", "prev", "mainforce", "big1000", "top_buy", "top_sell")} for I in r["industries"]]
    for I in slim["industries"]:
        if I.get("mainforce"):
            I["mainforce"] = {k: v for k, v in I["mainforce"].items() if k != "stocks"}
    return {"file": os.path.join(daily.OUT, "flows.json"), "data": slim, "view": view}


def t_output_files():
    """列出輸出資料夾裡的檔案、大小、修改時間（用來確認今天有沒有更新）。"""
    out = []
    for n in sorted(os.listdir(daily.OUT)):
        p = os.path.join(daily.OUT, n)
        out.append({"name": n, "path": p, "bytes": os.path.getsize(p),
                    "modified": dt.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%Y-%m-%d %H:%M:%S")})
    return {"out_dir": daily.OUT, "files": out}


# ==============================================================================
# 工具登記表：名稱 → (函式, 說明, 參數格式)
# 說明文字會顯示給 Claude，決定它什麼時候用哪個工具，所以要寫清楚。
# ==============================================================================
S = lambda props, req=(): {"type": "object", "properties": props, "required": list(req)}   # 產生參數格式的小幫手
CODE = {"type": "string", "description": "股票代號，例如 2484"}

TOOLS = {
    "daily_run": (t_daily_run,
                  "每日盤後批次：自選股 K 線＋指標、凱基-台北買超前十與賣超前十，寫入輸出資料夾（stocks_<code>.json、hot10.json、status.json）並產生本機網頁。約需 1~2 分鐘。",
                  S({"top": {"type": "integer", "default": 10, "description": "買超、賣超各取幾檔"},
                     "scan": {"type": "integer", "default": 35, "description": "已不使用，保留相容"},
                     "mode": {"type": "string", "default": "after", "description": "after 盤後／intraday 盤中即時／auto 依時間自動／closed 只更新分析師"}})),
    "update_mode": (t_update_mode, "依現在時間判斷立即更新該做什麼：closed＝週末或連假休市不用更新；intraday＝交易日 09:01~14:00 更新即時資訊；after＝14:00 後更新盤後（09:01 前補前一交易日盤後）。", S({})),
    "stock_indicators": (t_stock_indicators,
                         "單一股票最新技術指標：均線 5/20/60/120/240、布林、MACD、KD、RSI、量、52 週高低；rows>0 時附最近 N 根 K 棒。",
                         S({"code": CODE, "rows": {"type": "integer", "default": 0}}, ["code"])),
    "broker_branch_buys": (t_broker_branch_buys,
                           "券商分點買超排行（只列個股，排除 ETF）。預設 凱基(9200)-台北(9268) 近 1 日。",
                           S({"broker": {"type": "string", "default": "9200"}, "branch": {"type": "string", "default": "9268"},
                              "days": {"type": "integer", "enum": [1, 5, 10, 20, 40], "default": 1}, "limit": {"type": "integer", "default": 30}})),
    "kgi_board": (t_kgi_board,
                  "凱基-台北 當日（或近 N 日）買超／賣超個股，含買進均價、賣出均價（成交金額÷張數）與當日開高低收。",
                  S({"days": {"type": "integer", "enum": [1, 5, 10, 20, 40], "default": 1}, "limit": {"type": "integer", "default": 50}})),
    "stock_main_force": (t_stock_main_force, "個股主力進出（近一日前 15 大買方 / 賣方券商分點與淨張數）。", S({"code": CODE}, ["code"])),
    "stock_institutions": (t_stock_institutions, "個股三大法人當日買賣超（外資、投信、自營商、合計，單位張）。", S({"code": CODE}, ["code"])),
    "hot10": (t_hot10,
              "凱基-台北 當日買超前 N 檔＋賣超前 N 檔（只依凱基-台北本身買賣超挑選），每檔附三大法人、主力前三大買賣方、凱基-台北均價與當日高低。",
              S({"top": {"type": "integer", "default": 10}, "scan": {"type": "integer", "default": 35}, "save": {"type": "boolean", "default": True}})),
    "market_run": (t_market_run, "更新大盤走勢：台灣指數（加權、台積電、美元台幣）、美股行情（道瓊、S&P500、那斯達克、費半、台積電ADR、VIX、美股期貨）、焦點快訊（鉅亨網頭條／台股／美股），寫入 market.json 並重產本機網頁。", S({})),
    "save_market_summary": (t_save_market_summary, "寫入「盤前重點」（字串陣列，3~5 點），顯示在本機網頁的大盤走勢分頁。",
                            S({"summary": {"type": "array", "items": {"type": "string"}}}, ["summary"])),
    "analyst_run": (t_analyst_run, "更新分析師觀點：讀鐘崑禎（摩爾投顧、股市貴公子，最近 3 天）與何丞唐（華冠投顧投資長、唐哥，最近 7 天，從影片標題比對個股）的 YouTube 節目（重點時間軸、點名個股），並把點名個股與自選股依季線／年線分成高檔獲利了結、跌破季線、年線下超跌三類。", S({})),
    "save_analyst_summary": (t_save_analyst_summary, "寫入分析師觀點文字摘要（id：zhong＝鐘崑禎、he＝何丞唐；summary 含 date、variables、giants、buy_points、rotation、watch_notes、takeaway），並重產本機網頁。",
                             S({"id": {"type": "string", "default": "zhong"}, "summary": {"type": "object"}}, ["id", "summary"])),
    "watchlist_get": (t_watchlist_get, "讀取自選股清單（每日批次會畫這些股票的 K 線）；有設定持股成本的股票會帶 cost（每股成本）、qty（股數）。", S({})),
    "watchlist_set": (t_watchlist_set, "覆寫自選股清單（順序＝網頁頁籤順序），可同時修改自選股頁籤名稱 title；每檔可帶 cost（每股成本）、qty（股數），會寫進 holdings.json。改完要再跑 daily_run 才會有新股票的 K 線。",
                      S({"stocks": {"type": "array", "items": S({"code": {"type": "string"}, "name": {"type": "string"}, "market": {"type": "string"},
                                                            "cost": {"type": ["number", "null"], "description": "每股買進成本（元）；null＝清除"},
                                                            "qty": {"type": ["integer", "null"], "description": "持有股數（1 張＝1000 股）"}}, ["code"])},
                         "title": {"type": "string", "description": "自選股頁籤名稱，例如「我的觀察股」"},
                         "updated": {"type": "string", "description": "從雲端網頁同步時，帶雲端清單的 updated 時間（ISO）"}}, ["stocks"])),
    "stock_directory": (t_stock_directory, "產生全部上市櫃個股的代號與中文名稱清單（stocklist.json），給網頁選股搜尋用。", S({})),
    "build_view": (t_build_view, "重新產生本機離線 K 線網頁（out/台股盤後K線.html），合併 analysis_<code>.json 的分析師價位與走勢。", S({})),
    "save_analysis": (t_save_analysis, "寫入某檔自選股的分析（levels / analysts / news / fund / outlook / week），供本機網頁使用。",
                      S({"code": CODE, "analysis": {"type": "object"}}, ["code", "analysis"])),
    "output_files": (t_output_files, "列出輸出資料夾內的檔案與更新時間。", S({})),
    "supply_chain": (t_supply_chain,
                     "個股上中下游產業鏈邏輯連結：依櫃買中心產業價值鏈平台找出這檔股票所屬產業鏈與環節（上游／中游／下游），列出上游環節、同環節同業、下游環節的代表上市櫃公司，"
                     "每檔附收盤與季線／年線位階，並比較本股與同業、上下游的強弱，寫出連動解讀（本系統技術分類，非分析師說法）。結果寫入 chain_<代號>.json，本機網頁會顯示。約 20~90 秒。",
                     S({"code": CODE,
                        "per_node": {"type": "integer", "default": 4, "description": "上下游每個環節取幾檔代表股"},
                        "peers": {"type": "integer", "default": 6, "description": "同環節同業取幾檔"},
                        "prices": {"type": "boolean", "default": True, "description": "false＝只列產業鏈名單、不算位階（較快）"},
                        "save": {"type": "boolean", "default": True},
                        "full": {"type": "boolean", "default": False, "description": "true＝回傳完整資料"}}, ["code"])),
    "chain_scan": (t_chain_scan, "13 條產業鏈（半導體、PCB、被動元件、通信網路、連接器、電腦週邊、AI、雲端、資安、自動化、製藥、電動車、能源元件）各上中下游環節強弱：成交值前幾大公司的平均距季線、站上季線比例、5／20 日漲跌。寫 chain_scan.json，網頁「產業鏈」分頁顯示。約 1~2 分鐘。",
                   S({"per_node": {"type": "integer", "default": 5}})),
    "flows_run": (t_flows_run, "法人資金輪動：最近 N 個交易日（預設 20）每檔上市櫃普通股的外資、投信、自營商買賣超換算金額後依產業加總，另算主力（前 15 大券商分點）與集保千張大戶持股，判斷資金由哪些產業轉到哪些產業。寫 flows.json，網頁「資金輪動」分頁顯示。第一次約 5~10 分鐘，之後每天只抓新的一天。",
                  S({"days": {"type": "integer", "default": 20}, "mainforce": {"type": "integer", "default": 6, "description": "每個產業取幾檔算主力，0＝不算"}})),
    "supply_chain_watch": (t_supply_chain_watch, "全部自選股各做一次上中下游產業鏈分析（寫 chain_<代號>.json）並重產本機網頁。每日盤後批次也會自動做。",
                           S({"per_node": {"type": "integer", "default": 3}, "peers": {"type": "integer", "default": 6}})),
}


# ==============================================================================
# MCP 通訊（JSON-RPC 2.0，透過標準輸入／輸出，一行一則訊息）
# 一般維護不需要改這一段；新增工具只要在上面寫 t_xxx 並加進 TOOLS。
# ==============================================================================
def send(obj):
    """回傳一則訊息給 Claude（UTF-8、一行一則）。"""
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def handle(msg):
    """依訊息種類處理：initialize（握手）、tools/list（列工具）、tools/call（執行工具）。"""
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion") or PROTO,
                "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER,
                "instructions": "台股盤後分析平台工具。資料來源：Yahoo 日線、富邦 DJ 券商分點／主力／法人、證交所／櫃買中心行情。輸出資料夾：" + daily.OUT}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": sch} for n, (_, d, sch) in TOOLS.items()]}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in TOOLS:
            raise LookupError(f"未知工具 {name}")
        log(f"call {name} {json.dumps(args, ensure_ascii=False)}")
        try:
            res = TOOLS[name][0](**args)
            return {"content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "structuredContent": res if isinstance(res, dict) else {"result": res}}
        except Exception as e:
            # 工具執行失敗：把錯誤訊息回給 Claude（isError），詳細堆疊寫進 log
            log(f"error {name}: {traceback.format_exc()}")
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    if mid is None:
        return None                                            # 沒有 id 的是通知（例如 notifications/initialized），不用回
    raise LookupError(f"Method not found: {method}")


def main():
    """主迴圈：一直讀標準輸入，每讀到一行就處理並回覆，直到 Claude 關閉連線。"""
    log("start")
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            continue
        try:
            res = handle(msg)
            if msg.get("id") is not None and res is not None:
                send({"jsonrpc": "2.0", "id": msg["id"], "result": res})
        except LookupError as e:
            if msg.get("id") is not None:
                send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": str(e)}})
        except Exception as e:
            log(traceback.format_exc())
            if msg.get("id") is not None:
                send({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": str(e)}})


if __name__ == "__main__":
    main()
