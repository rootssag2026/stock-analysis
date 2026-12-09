# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / daily.py  —  台股盤後資料產生器
================================================================================
這支程式做什麼？
  每個交易日收盤後，自動把「自選股的 K 線與技術指標」和「凱基-台北分點的買賣超」
  抓下來、算好，存成 JSON 檔，再產生一個可以用 Chrome 打開的本機 K 線網頁。

誰會呼叫它？
  1. Windows 排程「\\StockApp\\台股盤後K線」：平日 18:00 透過 StockApp.ps1 執行
  2. 桌面捷徑「台股盤後K線」→ 按「立即更新」
  3. stock_app-MCP（server.py）的 daily_run 工具（給 Claude 用）
  4. 也可以自己在命令列執行：  python daily.py

執行後會產生（預設在 C:\\Users\\<你>\\StockDaily\\out\\）：
  stocks_<代號>.json   自選股的 K 線（近 130 天）＋ 均線、布林、MACD、KD、RSI
  hot10.json           凱基-台北 買超前 10 ＋ 賣超前 10，以及全部進出清單（board）
  status.json          這次執行的時間與摘要
  chain_<代號>.json    上中下游產業鏈與位階連動（supply_chain.py）
  chain_scan.json      13 條產業鏈各環節強弱（supply_chain.py --scan）
  flows.json           法人、外資、投信、主力依產業統計的資金輪動（flows.py）
  analyst_<id>.json    分析師觀點（analyst.py：鐘崑禎、何丞唐節目重點、點名個股的高低位階）
  台股盤後K線.html     本機網頁（由 build_view.py 產生）

資料來源（都是公開免費資料）：
  Yahoo 股市 chart API        → 日 K 線（開高低收量）
  富邦 e-Broker（MoneyDJ）     → 券商分點買賣超、個股主力進出、三大法人
  證交所 MI_INDEX / 櫃買 OpenAPI → 當日全市場開高低收（用來顯示最高、最低）

只用 Python 標準函式庫，不需要 pip 安裝任何套件。
================================================================================
"""
import json, os, re, sys, time, math, datetime as dt, urllib.request, ssl

# ------------------------------------------------------------------------------
# 基本設定
# ------------------------------------------------------------------------------
BASE = os.path.dirname(os.path.abspath(__file__))           # 本程式所在資料夾（C:\mcp\stock_app-MCP）

# 輸出資料夾：可用環境變數 STOCK_OUT 改位置，預設是 使用者資料夾\StockDaily\out
OUT = os.environ.get("STOCK_OUT") or os.path.join(os.path.expanduser("~"), "StockDaily", "out")
os.makedirs(OUT, exist_ok=True)

# 自選股清單檔；不存在時用 DEFAULT_WATCH。可以用 MCP 工具 watchlist_set 修改。
WATCH_FILE = os.path.join(BASE, "watchlist.json")
DEFAULT_WATCH = {"3234": ["光環", "上櫃 通信網路"], "8103": ["瀚荃", "上市 電子零組件"], "2484": ["希華", "上市 電子零組件"]}

# 抓網頁時假裝成一般 Chrome 瀏覽器，否則部分網站會拒絕（例如 Yahoo 會回 429）
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
DJ = "https://fubon-ebrokerdj.fbs.com.tw"                      # 富邦 e-Broker 的網址開頭
KGI_BRANCH = ("9200", "9268")                                  # 券商代號 9200 = 凱基；分點代號 9268 = 凱基-台北
CTX = ssl.create_default_context()


def load_watch():
    """讀取自選股清單，回傳 {代號: [名稱, 市場別]}。"""
    try:
        return json.load(open(WATCH_FILE, encoding="utf-8"))
    except Exception:
        return dict(DEFAULT_WATCH)


def save_watch(w):
    """寫入自選股清單（watchlist.json）。"""
    json.dump(w, open(WATCH_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# 我的持股成本：{代號: {"cost": 每股成本, "qty": 股數}}。雲端網頁「編輯自選股」或本機網頁輸入，同步排程寫進來。
HOLD_FILE = os.path.join(BASE, "holdings.json")


def load_holdings():
    """讀取持股成本，回傳 {代號: {"cost": 每股成本, "qty": 股數或 None}}。"""
    try:
        d = json.load(open(HOLD_FILE, encoding="utf-8"))
        return {str(k): v for k, v in d.items() if isinstance(v, dict) and (v.get("cost") or 0) > 0}
    except Exception:
        return {}


def save_holdings_from(stocks, keep_missing=True):
    """依自選股清單（每檔可帶 cost、qty）更新 holdings.json。
    有帶 cost 欄位的股票：cost>0 就記、空值就刪；沒帶 cost 欄位而 keep_missing=True：保留原本的成本。
    已不在自選股清單裡的股票一律刪掉。"""
    old = load_holdings(); new = {}
    for s in stocks:
        c = str(s.get("code", ""))
        if not c: continue
        if "cost" in s:
            try:
                cost = float(s.get("cost") or 0)
            except Exception:
                cost = 0
            if cost > 0:
                qty = s.get("qty")
                try:
                    qty = int(float(qty)) if qty not in (None, "") and float(qty) > 0 else None
                except Exception:
                    qty = None
                new[c] = {"cost": round(cost, 4), "qty": qty}
        elif keep_missing and c in old:
            new[c] = old[c]
    json.dump(new, open(HOLD_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return new


# 網頁顯示設定（目前只有自選股頁籤名稱）。可在雲端網頁「編輯自選股」修改，由同步排程寫進來。
SETTINGS_FILE = os.path.join(BASE, "view_settings.json")
DEFAULT_TITLE = "自選三檔"


def load_settings():
    """讀取網頁設定，回傳 {"title": 頁籤名稱}。"""
    try:
        d = json.load(open(SETTINGS_FILE, encoding="utf-8"))
    except Exception:
        d = {}
    d.setdefault("title", DEFAULT_TITLE)
    return d


def save_settings(d):
    """寫入網頁設定（view_settings.json）。"""
    json.dump(d, open(SETTINGS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# ------------------------------------------------------------------------------
# 小工具
# ------------------------------------------------------------------------------
def get(url, enc="utf-8", tries=3):
    """下載網頁文字。失敗會自動重試（最多 3 次，每次多等幾秒）。
    富邦 DJ 的網頁是 Big5 編碼，呼叫時要傳 enc="cp950"。"""
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
                return r.read().decode(enc, errors="replace")
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(2 + i * 3)


def strip(html):
    """把網頁裡的 <script> 區塊拿掉，避免裡面的文字干擾表格解析。"""
    return re.sub(r"<script[\s\S]*?</script>", " ", html, flags=re.I)


def say(msg):
    """印出進度訊息。桌面程式會即時顯示這些文字。"""
    try:
        print(msg, flush=True)
    except Exception:
        pass


def num(s):
    """把 "1,234" 或 "4.5%" 這類文字轉成數字；轉不了回傳 None。"""
    s = s.replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except Exception:
        return None


def R(x, n=2):
    """四捨五入到 n 位小數；None 或 NaN 一律回傳 None（存成 JSON 的 null）。"""
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), n)


# ------------------------------------------------------------------------------
# 1. 日 K 線（Yahoo）
# ------------------------------------------------------------------------------
def yahoo(code, rng="2y", sufs=(".TW", ".TWO")):
    """抓日 K 線（預設兩年，年線 240 日才算得出來）。上市股票代號加 .TW、上櫃加 .TWO，這裡兩種都試。
    已知市場時可傳 sufs=(".TWO",) 只試一種（產業鏈分析用，避免上櫃股先試 .TW 失敗重試浪費時間）。
    回傳 (Yahoo 代號, [[日期, 開, 高, 低, 收, 成交股數], ...])；查不到回傳 (None, [])。"""
    for suf in sufs:
        try:
            j = json.loads(get(f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suf}?range={rng}&interval=1d"))
            r = j["chart"]["result"][0]
            q = r["indicators"]["quote"][0]
            meta = r.get("meta", {})
            # Yahoo 有時最新一天的日 K 只有成交量、收盤是空的（10/28 實際發生），
            # 這時用即時報價（meta）補上當天的收盤、最高、最低，避免整天被略過。
            mday = None
            if meta.get("regularMarketTime"):
                mday = (dt.datetime.utcfromtimestamp(meta["regularMarketTime"]) + dt.timedelta(hours=8)).strftime("%Y-%m-%d")
            rows = []
            last = len(r["timestamp"]) - 1
            for i, ts in enumerate(r["timestamp"]):
                c = q["close"][i]
                d = (dt.datetime.utcfromtimestamp(ts) + dt.timedelta(hours=8)).strftime("%Y-%m-%d")   # 轉台灣時間
                o, h, l = q["open"][i], q["high"][i], q["low"][i]
                if c is None and i == last and q["volume"][i] and d == mday and meta.get("regularMarketPrice"):
                    c = meta["regularMarketPrice"]
                    h = h if h is not None else meta.get("regularMarketDayHigh", c)
                    l = l if l is not None else meta.get("regularMarketDayLow", c)
                    o = o if o is not None else (rows[-1][4] if rows else c)
                if c is None or not q["volume"][i]:          # 沒成交的日子（含盤中未收盤的空資料）略過
                    continue
                row = [d, o, h, l, c, q["volume"][i]]
                if rows and rows[-1][0] == d:                # 同一天出現兩筆時，保留最後一筆
                    rows[-1] = row
                else:
                    rows.append(row)
            if len(rows) > 30:
                rows, _ = settle_rows(code, rows)        # 以系統日期當天的官方收盤補上／校正
                return code + suf, rows
        except Exception:
            pass
        time.sleep(0.6)
    return None, []


# ------------------------------------------------------------------------------
# 2. 技術指標計算
# ------------------------------------------------------------------------------
def sma(a, n):
    """簡單移動平均（例如 5 日線、20 日月線、60 日季線）。前 n-1 天資料不足時為 None。"""
    out, s = [], 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n:
            s -= a[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(a, n):
    """指數移動平均（MACD 用）。越近的價格權重越大。"""
    k = 2 / (n + 1)
    out = []
    for i, x in enumerate(a):
        out.append(x if i == 0 else out[-1] + k * (x - out[-1]))
    return out


def indicators(rows):
    """由日 K 線算出所有技術指標。算法與 Win 投資、Yahoo 股市一致（已對過 K 值）。
      均線   ：5 / 20（月線）/ 60（季線）/ 120（半年線）/ 240（年線）
      布林通道：20 日均線 ± 2 倍標準差
      MACD   ：DIF = EMA12 − EMA26；MACD = DIF 的 9 日 EMA；OSC 柱 = DIF − MACD
      KD     ：9 日 RSV，K、D 各用 1/3 平滑（台股慣用）
      RSI    ：14 日（Wilder 平滑）
    """
    d = [r[0] for r in rows]; o = [r[1] for r in rows]; h = [r[2] for r in rows]
    l = [r[3] for r in rows]; c = [r[4] for r in rows]; v = [r[5] for r in rows]

    ma5, ma20, ma60, ma120, ma240 = sma(c, 5), sma(c, 20), sma(c, 60), sma(c, 120), sma(c, 240)

    # 布林通道
    bbu, bbl = [], []
    for i in range(len(c)):
        if i < 19:
            bbu.append(None); bbl.append(None); continue
        w = c[i - 19:i + 1]
        m = sum(w) / 20
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / 20)
        bbu.append(m + 2 * sd); bbl.append(m - 2 * sd)

    # MACD
    e12, e26 = ema(c, 12), ema(c, 26)
    dif = [a - b for a, b in zip(e12, e26)]
    macd = ema(dif, 9)
    osc = [a - b for a, b in zip(dif, macd)]

    # KD（初始值 50）
    K, D = [], []
    pk = pd_ = 50.0
    for i in range(len(c)):
        lo = min(l[max(0, i - 8):i + 1]); hi = max(h[max(0, i - 8):i + 1])
        rsv = 50.0 if hi == lo else (c[i] - lo) / (hi - lo) * 100
        pk = pk * 2 / 3 + rsv / 3
        pd_ = pd_ * 2 / 3 + pk / 3
        K.append(pk); D.append(pd_)

    # RSI 14
    up = dn = None
    rsi = []
    for i in range(len(c)):
        if i == 0:
            rsi.append(None); continue
        ch = c[i] - c[i - 1]
        u, w = max(ch, 0), max(-ch, 0)
        up = u if up is None else up + (u - up) / 14
        dn = w if dn is None else dn + (w - dn) / 14
        rsi.append(100.0 if dn == 0 else 100 - 100 / (1 + up / dn))

    v20 = sma(v, 20)                                         # 20 日均量
    return dict(d=d, o=o, h=h, l=l, c=c, v=v, ma5=ma5, ma20=ma20, ma60=ma60, ma120=ma120, ma240=ma240,
                bbu=bbu, bbl=bbl, dif=dif, macd=macd, osc=osc, k=K, kd=D, rsi=rsi, v20=v20)


def chart_doc(code, name, market, sym, rows, keep=130):
    """把 K 線與指標整理成網頁要用的格式。
    keep = 圖上顯示最近幾根 K 棒（自選股 130 根約半年，買賣超股 80 根）。
    ind = 最新一天的各項指標數值；auto_levels = 自動畫在圖上的價位線（季線、布林上下軌、52 週高）。"""
    I = indicators(rows)
    n = len(rows); s = max(0, n - keep); L = n - 1           # s = 顯示起點，L = 最後一天
    sl = lambda k, nd=2: [R(x, nd) for x in I[k][s:]]
    hi52 = max(I["h"][-250:]); lo52 = min(I["l"][-250:])     # 約 250 個交易日 = 52 週
    hs = I["h"][s:]; hi_i = hs.index(max(hs))                # 圖上區間的最高點（畫箭頭用）

    ind = {"close": R(I["c"][L]), "chg": R(I["c"][L] - I["c"][L - 1]), "chgp": R((I["c"][L] / I["c"][L - 1] - 1) * 100),
           "ma5": R(I["ma5"][L]), "ma20": R(I["ma20"][L]), "ma60": R(I["ma60"][L]), "ma120": R(I["ma120"][L]), "ma240": R(I["ma240"][L]),
           "k": R(I["k"][L]), "d": R(I["kd"][L]), "rsi": R(I["rsi"][L]), "dif": R(I["dif"][L]), "macd": R(I["macd"][L]), "osc": R(I["osc"][L]),
           "bbu": R(I["bbu"][L]), "bbl": R(I["bbl"][L]), "vol": int(I["v"][L] / 1000), "v20": int((I["v20"][L] or 0) / 1000),
           "hi52": R(hi52), "lo52": R(lo52), "hi6m": R(max(hs)), "hi6m_date": I["d"][s + hi_i],
           "above_ma60": bool(I["ma60"][L] and I["c"][L] > I["ma60"][L])}

    # kind 決定網頁上的線條顏色：ma60=藍、support=橘、resist=灰、high=紫（分析師的 sell 賣點=桃紅）
    auto = []
    if ind["ma60"]: auto.append({"price": ind["ma60"], "label": f"季線 60日 {ind['ma60']:.1f}", "kind": "ma60"})
    if ind["bbl"]:  auto.append({"price": ind["bbl"], "label": f"布林下軌 {ind['bbl']:.1f}", "kind": "support"})
    if ind["bbu"]:  auto.append({"price": ind["bbu"], "label": f"布林上軌 {ind['bbu']:.1f}", "kind": "resist"})
    auto.append({"price": ind["hi52"], "label": f"52週最高 {ind['hi52']:g}", "kind": "high"})

    return {"code": code, "sym": sym, "name": name, "market": market,
            "d": I["d"][s:], "o": sl("o"), "h": sl("h"), "l": sl("l"), "c": sl("c"),
            "v": [int(x / 1000) for x in I["v"][s:]],                       # 成交量換算成「張」
            "ma5": sl("ma5"), "ma20": sl("ma20"), "ma60": sl("ma60"),
            "dif": sl("dif", 3), "macd": sl("macd", 3), "osc": sl("osc", 3),
            "ind": ind, "auto_levels": auto}


def add_patterns(doc, rows, full=True):
    """加上 K 線型態（三角收斂、旗形、跳空缺口、晨星、夜星、錘子線）；full=True 另加策略回測與目前訊號。
    patterns.py 有問題時只記錄錯誤，不影響 K 線本身。"""
    try:
        import patterns
        patterns.enrich(doc, rows, full=full)
    except Exception as e:
        doc["patterns_error"] = str(e)
    return doc


# ------------------------------------------------------------------------------
# 3. 券商分點 / 主力進出 / 三大法人（富邦 e-Broker）
# ------------------------------------------------------------------------------
# 分點買賣超排行頁的每一列長這樣：GenLink2stk('AS2303','聯電') ... <td>買進</td><td>賣出</td><td>差額</td>
BRANCH_PAT = (r"GenLink2stk\('AS(\w+)','([^']+)'\);[\s\S]*?<td[^>]*>([\d,]+)</td>\s*"
              r"<td[^>]*>([\d,]+)</td>\s*<td[^>]*>(-?[\d,]+)</td>")


def kgi_buys(broker=None, branch=None, days=1):
    """某券商分點的「買超」個股清單（依張數排序）。預設凱基-台北、近 1 日。
    給 MCP 工具 broker_branch_buys 用；每日批次改用下面的 kgi_board()。"""
    broker = broker or KGI_BRANCH[0]; branch = branch or KGI_BRANCH[1]
    html = get(f"{DJ}/z/zg/zgb/zgb0.djhtm?a={broker}&b={branch}&c=E&d={days}", "cp950")
    date = (re.search(r"資料日期：(\d{8})", html) or [None, ""])[1]
    buy_part = html.split("賣超</td>")[0]                    # 頁面左半是買超表、右半是賣超表
    out = []
    for code, name, b, s, net in re.findall(BRANCH_PAT, buy_part):
        if not code.isdigit() or len(code) != 4:
            continue
        out.append({"code": code, "name": name.rstrip("*"), "kgi_buy": int(num(b)), "kgi_sell": int(num(s)), "kgi_net": int(num(net))})
    return date, out


def main_force(code):
    """個股「主力進出」頁（近 1 日）：前 15 大買超券商分點、前 15 大賣超券商分點。
    回傳 (買方 [(分點, 淨買張)], 賣方 [(分點, 淨賣張)], 合計買超張數, 合計賣超張數)。
    注意：這個網站的表格標籤是大寫 <TR><TD>，所以比對時要忽略大小寫（re.I）。"""
    html = strip(get(f"{DJ}/z/zc/zco/zco_{code}.djhtm", "cp950"))
    buys, sells = [], []
    for r in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html, flags=re.I):
        cells = [re.sub(r"<[^>]+>", "", x).replace("&nbsp;", " ").strip()
                 for x in re.findall(r"<td[^>]*>([\s\S]*?)</td>", r, flags=re.I)]
        # 每列 10 格：買方(名稱,買進,賣出,買超,比重) + 賣方(名稱,買進,賣出,賣超,比重)
        if len(cells) == 10 and num(cells[3]) is not None and num(cells[8]) is not None:
            if cells[0]: buys.append((cells[0], int(num(cells[3]))))
            if cells[5]: sells.append((cells[5], int(num(cells[8]))))
    tb = re.search(r"合計買超張數</td>\s*<td[^>]*>([\d,]+)", html, flags=re.I)
    ts = re.search(r"合計賣超張數</td>\s*<td[^>]*>([\d,]+)", html, flags=re.I)
    return buys, sells, int(num(tb.group(1))) if tb else None, int(num(ts.group(1))) if ts else None


def institutions(code):
    """個股三大法人「最新一天」的買賣超（單位：張）。回傳 {date, foreign, trust, dealer, total}。"""
    html = strip(get(f"{DJ}/z/zc/zcl/zcl.djhtm?a={code}&b=2", "cp950"))
    for r in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html, flags=re.I):
        cells = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>([\s\S]*?)</td>", r, flags=re.I)]
        if cells and re.match(r"\d{3}/\d{2}/\d{2}", cells[0]) and len(cells) >= 5:    # 第一列日期（民國年）就是最新一天
            return {"date": cells[0], "foreign": int(num(cells[1]) or 0), "trust": int(num(cells[2]) or 0),
                    "dealer": int(num(cells[3]) or 0), "total": int(num(cells[4]) or 0)}
    return None


# ------------------------------------------------------------------------------
# 4. 凱基-台北 進出均價、全市場高低
# ------------------------------------------------------------------------------
def _branch_side(html):
    """把分點排行頁拆成 (買超列, 賣超列)，每列 (代號, 名稱, 買進, 賣出, 差額)。
    只留 4 碼數字的個股，排除 00 開頭的 ETF。"""
    def rows(part):
        out = []
        for code, name, b, s, net in re.findall(BRANCH_PAT, part):
            if code.isdigit() and len(code) == 4 and not code.startswith("00"):
                out.append((code, name.rstrip("*"), int(num(b)), int(num(s)), int(num(net))))
        return out
    parts = html.split("賣超</td>")
    return rows(parts[0]), rows(parts[1]) if len(parts) > 1 else []


# ------------------------------------------------------------------------------
# 以「系統日期當天」的官方收盤結算
# ------------------------------------------------------------------------------
# 規則：每次更新都以電腦的系統日期（台灣時間）為準。
#   交易日 14:00 之後：用證交所／櫃買中心「當天」的官方開高低收，補上或校正 K 線的最後一天，
#                       確保資料是今天的收盤（Yahoo 有時晚到、或收盤是空的）。
#   週末、休市日、14:00 以前：今天沒有結算，沿用最近一個交易日，網頁會標示。
_SETTLE = {}


def tw_now():
    """電腦系統時間換成台灣時間。"""
    return dt.datetime.utcnow() + dt.timedelta(hours=8)


def settle_quotes(date8):
    """當天官方收盤（每天只抓一次，存在記憶體）。上市家數 > 500 才算當天有開市、有結算。"""
    if date8 not in _SETTLE:
        q = market_quotes(date8)
        ok = sum(1 for v in q.values() if v.get("mkt") == "上市" and v.get("close")) > 500
        _SETTLE[date8] = q if ok else {}
    return _SETTLE[date8]


# ------------------------------------------------------------------------------
# 開休市日與「立即更新」要做什麼
# ------------------------------------------------------------------------------
SETTLE_AT = 14 * 60          # 14:00 之後算收盤後（盤後資料）
OPEN_AT = 9 * 60 + 1         # 09:01 之後算盤中（即時資訊）
INTRADAY = False             # True＝盤中即時模式：保留今天進行中的 K 棒（daily.py --mode intraday 會打開）


def holidays(year=None):
    """證交所公布的「市場開休市日期」→ {日期: 名稱}，只留不交易的日子（排除「開始交易日」「最後交易日」）。
    存在 out\\holidays_<年>.json，30 天內不重抓；抓不到就用舊檔，都沒有就回傳空（只看週末）。"""
    year = year or tw_now().year
    p = os.path.join(OUT, f"holidays_{year}.json")
    if os.path.exists(p) and time.time() - os.path.getmtime(p) < 30 * 86400:
        try:
            return json.load(open(p, encoding="utf-8"))
        except Exception:
            pass
    try:
        j = json.loads(get(f"https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json&queryYear={year}"))
        h = {r[0]: r[1] for r in j.get("data", []) if "交易日" not in r[1]}
        if h:
            json.dump(h, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            return h
    except Exception:
        pass
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return {}


def market_day(day=None):
    """這天台股有沒有開市。回傳 (True/False, 原因)。"""
    day = day or tw_now().date()
    if day.weekday() >= 5:
        return False, "週" + "一二三四五六日"[day.weekday()]
    name = holidays(day.year).get(day.isoformat())
    if name:
        return False, name
    return True, ""


def update_mode(now=None):
    """按「立即更新」時依系統時間決定要做什麼：
      closed   ：週六、週日、連假等休市日 → 不用更新（可選只更新分析師觀點）
      intraday ：交易日 09:01～14:00 → 更新即時資訊（自選股即時價、大盤）
      after    ：交易日 14:00 之後 → 更新今天盤後資料；09:01 以前 → 補前一個交易日的盤後資料
    回傳 {mode, label, date, weekday}。"""
    now = now or tw_now()
    wk = "一二三四五六日"[now.weekday()]
    md = f"{now.month}/{now.day}（週{wk}）"
    ok, why = market_day(now.date())
    if not ok:
        return {"mode": "closed", "date": now.strftime("%Y-%m-%d"), "weekday": wk,
                "label": f"今天 {md}{'' if why.startswith('週') else why}，台股休市，不用更新盤後資料"}
    m = now.hour * 60 + now.minute
    if m >= SETTLE_AT:
        return {"mode": "after", "date": now.strftime("%Y-%m-%d"), "weekday": wk, "label": f"收盤後：更新今天 {md}盤後資料"}
    if m >= OPEN_AT:
        return {"mode": "intraday", "date": now.strftime("%Y-%m-%d"), "weekday": wk,
                "label": f"盤中 {now:%H:%M}：更新即時資訊（自選股即時價、大盤），14:00 後再更新盤後資料"}
    return {"mode": "after", "date": now.strftime("%Y-%m-%d"), "weekday": wk, "label": f"開盤前：補前一個交易日的盤後資料"}


def settle_info():
    """回傳今天的結算狀態：{system_date, trading_day}。
    trading_day：True＝今天有開市且已過 14:00（應有今天收盤）；False＝週末或休市日；None＝今天有開市但還沒到 14:00。"""
    now = tw_now()
    d = now.strftime("%Y-%m-%d")
    if not market_day(now.date())[0]:
        return {"system_date": d, "trading_day": False}
    if now.hour * 60 + now.minute < SETTLE_AT:
        return {"system_date": d, "trading_day": None}
    return {"system_date": d, "trading_day": True}


def settle_rows(code, rows):
    """用系統日期當天的官方收盤補上／校正最後一天。回傳 (rows, 是否用了官方收盤)。"""
    info = settle_info()
    d = info["system_date"]
    if info["trading_day"] is None and not INTRADAY:
        # 平日 14:00 前還沒結算（盤中即時模式除外）：Yahoo 盤中會先給今天「進行中」的 K 棒，不算數，拿掉，維持前一個交易日收盤
        if rows and rows[-1][0] == d:
            rows.pop()
        return rows, False
    if not info["trading_day"]:
        return rows, False
    q = settle_quotes(d.replace("-", "")).get(code)
    if not q or not q.get("close"):
        return rows, False
    vol = q.get("volume")
    if rows and rows[-1][0] == d:
        old = rows[-1]
        rows[-1] = [d, q["open"] or old[1], q["high"] or old[2], q["low"] or old[3], q["close"], vol or old[5]]
    elif not rows or rows[-1][0] < d:
        rows.append([d, q["open"] or q["close"], q["high"] or q["close"], q["low"] or q["close"], q["close"], vol or 0])
    return rows, True


def market_quotes(date8):
    """當日全市場每檔股票的開、高、低、收與成交均價。
      上市：證交所 MI_INDEX（當天的資料；證交所 OpenAPI 會落後好幾天，所以不用它）
      上櫃：櫃買中心 OpenAPI
    date8 例如 "20261027"。回傳 {代號: {open, high, low, close, avg, mkt}}。"""
    q = {}
    try:
        j = json.loads(get(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={date8}&type=ALLBUT0999&response=json"))
        for t in j.get("tables", []):
            f = t.get("fields") or []
            if "證券代號" in f and "最高價" in f:
                ic, inm, io, ih, il, ix, iv, ish = (f.index(k) for k in ("證券代號", "證券名稱", "開盤價", "最高價", "最低價", "收盤價", "成交金額", "成交股數"))
                for r in t["data"]:
                    v, sh = num(r[iv]), num(r[ish])
                    q[r[ic].strip()] = {"name": r[inm].strip(), "open": num(r[io]), "high": num(r[ih]), "low": num(r[il]), "close": num(r[ix]),
                                        "avg": round(v / sh, 2) if v and sh else None, "volume": sh, "mkt": "上市"}
    except Exception as e:
        say(f"  上市行情讀取失敗：{e}")
    try:
        roc = f"{int(date8[:4]) - 1911}{date8[4:]}"           # 櫃買中心用民國年，例如 1151027
        for r in json.loads(get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")):
            if r.get("Date") != roc:
                continue
            q[r["SecuritiesCompanyCode"].strip()] = {"name": r.get("CompanyName", "").strip(), "open": num(r["Open"]), "high": num(r["High"]), "low": num(r["Low"]),
                                                     "close": num(r["Close"]), "avg": num(r.get("Average", "")),
                                                     "volume": num(r.get("TradingShares", "")), "mkt": "上櫃"}
    except Exception as e:
        say(f"  上櫃行情讀取失敗：{e}")
    return q


def stock_directory(date8=None):
    """全部上市、上櫃「個股」的代號與中文名稱（排除 ETF、權證、債券），給網頁的選股搜尋用。
    回傳 [{"c": 代號, "n": 名稱, "m": "上市"/"上櫃"}]，依代號排序；同時存成 out\\stocklist.json。
    date8 不給時用今天；遇到假日抓不到就往前找最多 7 天。"""
    day = dt.datetime.utcnow() + dt.timedelta(hours=8)
    if date8:
        day = dt.datetime.strptime(date8, "%Y%m%d")
    q = {}
    for _ in range(7):
        q = market_quotes(day.strftime("%Y%m%d"))
        if sum(1 for v in q.values() if v.get("mkt") == "上市") > 500:     # 上市資料到齊才算成功
            break
        day -= dt.timedelta(days=1)
    out = [{"c": c, "n": v.get("name", ""), "m": v.get("mkt", "")}
           for c, v in q.items() if c.isdigit() and len(c) == 4 and not c.startswith("00") and v.get("name")]
    out.sort(key=lambda x: x["c"])
    json.dump(out, open(os.path.join(OUT, "stocklist.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return out


def kgi_board(days=1):
    """凱基-台北 當日全部買超／賣超個股，含：
      買進張數、賣出張數、買賣超
      買進均價 = 凱基-台北買進金額 ÷ 買進張數（賣出均價同理）
      當日開高低收
    均價怎麼來：同一頁面有「張數」(c=E) 與「金額」(c=B) 兩種排行，依股票代號合併後相除。
      金額單位是千元、1 張 = 1000 股，所以 千元 ÷ 張 剛好等於 元／股。
    限制：金額排行只列前 50 名，低價股常排不進去。這時改用「該股當日全市場成交均價」
      代替，並標記 avg_est=True，網頁上會在數字前加「≈」。"""
    he = get(f"{DJ}/z/zg/zgb/zgb0.djhtm?a={KGI_BRANCH[0]}&b={KGI_BRANCH[1]}&c=E&d={days}", "cp950")   # 張數
    hb = get(f"{DJ}/z/zg/zgb/zgb0.djhtm?a={KGI_BRANCH[0]}&b={KGI_BRANCH[1]}&c=B&d={days}", "cp950")   # 金額（千元）
    date8 = (re.search(r"資料日期：(\d{8})", he) or [None, ""])[1]
    eb, es = _branch_side(he)
    bb, bs = _branch_side(hb)
    amt = {c: (b, s) for c, _, b, s, _ in bb + bs}           # {代號: (買進金額, 賣出金額)}
    q = market_quotes(date8) if date8 else {}

    def enrich(rows):
        out = []
        for code, name, b, s, net in rows:
            a = amt.get(code); m = q.get(code, {})
            ba = round(a[0] / b, 2) if a and b else None       # 準確的買進均價
            sa = round(a[1] / s, 2) if a and s else None       # 準確的賣出均價
            est = False
            if a is None and m.get("avg"):                     # 不在金額排行內 → 用當日成交均價估計
                ba = m["avg"] if b else None
                sa = m["avg"] if s else None
                est = True
            out.append({"code": code, "name": name, "buy": b, "sell": s, "net": net,
                        "buy_amt": a[0] if a else None, "sell_amt": a[1] if a else None,
                        "buy_avg": ba, "sell_avg": sa, "avg_est": est, "day_avg": m.get("avg"),
                        "open": m.get("open"), "high": m.get("high"), "low": m.get("low"), "close": m.get("close"), "mkt": m.get("mkt")})
        return out

    return {"date": date8, "branch": "凱基-台北",
            "unit": "張；均價 = 凱基-台北成交金額 ÷ 張數（元）；avg_est=true 表示該股不在金額排行內，以當日成交均價估計",
            "buys": enrich(eb), "sells": enrich(es)}


# ------------------------------------------------------------------------------
# 5. 凱基-台北 買賣超前十（網頁「凱基-台北 買賣超前十」分頁的資料）
# ------------------------------------------------------------------------------
def hot10(top=10, scan=35):
    """挑股規則（2026-10-27 使用者指定）：只看凱基-台北本身的買賣超，
      買超張數前 top 檔（網頁紅色）＋ 賣超張數前 top 檔（網頁綠色）。
    三大法人、主力前三大買賣方只「列出參考」，不拿來篩選。
    scan 參數已不使用，保留只是為了相容舊的呼叫方式。"""
    board = kgi_board()
    say(f"凱基-台北 {board['date']} 買超個股 {len(board['buys'])} 檔、賣超個股 {len(board['sells'])} 檔")
    picks = [("buy", r) for r in board["buys"][:top]] + [("sell", r) for r in board["sells"][:top]]

    items, failed = [], []
    for side, r in picks:
        say(f"  {'買超' if side == 'buy' else '賣超'} {r['code']} {r['name']}（凱基-台北 {r['net']:+d}）")
        try:
            inst = institutions(r["code"]); time.sleep(0.4)    # 每次查詢間隔一下，避免被網站擋
            mb, ms, tb, ts = main_force(r["code"]); time.sleep(0.4)
            sym, rows = yahoo(r["code"]); time.sleep(0.4)
        except Exception as e:
            failed.append({"code": r["code"], "name": r["name"], "why": f"讀取失敗 {e}"}); continue
        if not rows:
            failed.append({"code": r["code"], "name": r["name"], "why": "查無日線"}); continue

        doc = chart_doc(r["code"], r["name"], r.get("mkt") or "", sym, rows, keep=80)
        add_patterns(doc, rows, full=False)                 # K 線型態標示（patterns.py）
        key = "凱基-台北"
        rank_b = next((i + 1 for i, x in enumerate(mb) if x[0].startswith(key)), None)   # 凱基-台北在主力買方第幾名
        rank_s = next((i + 1 for i, x in enumerate(ms) if x[0].startswith(key)), None)   # 在主力賣方第幾名
        doc.update({
            "side": side,                                      # buy=買超（紅）、sell=賣超（綠）
            "kgi_buy": r["buy"], "kgi_sell": r["sell"], "kgi_net": r["net"],
            "kgi_buy_avg": r["buy_avg"], "kgi_sell_avg": r["sell_avg"], "kgi_avg_est": r["avg_est"],
            "day_high": r["high"] or doc["h"][-1], "day_low": r["low"] or doc["l"][-1],
            "inst": inst,
            "top3_buy": [{"broker": n, "net": v} for n, v in mb[:3]],
            "top3_sell": [{"broker": n, "net": v} for n, v in ms[:3]],
            "top3_buy_sum": sum(x[1] for x in mb[:3]), "top3_sell_sum": sum(abs(x[1]) for x in ms[:3]),
            "mf_net": (tb - ts) if tb is not None and ts is not None else None,          # 主力 15 家淨買賣
            "kgi_rank_in_main": rank_b if side == "buy" else rank_s})
        items.append(doc)

    return {"date": board["date"], "branch": "凱基-台北",
            "rule": f"只依凱基-台北當日買賣超挑選：買超前 {top} 檔（紅）＋ 賣超前 {top} 檔（綠），只計個股；法人、主力分點僅列出參考",
            "scanned": len(picks), "items": items, "board": board, "rejected": failed}


# ------------------------------------------------------------------------------
# 6. 主程式：每日批次
# ------------------------------------------------------------------------------
def main(top=10, scan=35, mode="after"):
    """每日批次的完整流程。回傳 {updated, out_dir, log}。
    mode="after"   ：盤後（K 線結算、凱基-台北、分析師逐字稿與位階）
    mode="intraday"：盤中即時（只更新自選股即時 K 線與大盤；凱基-台北、分析師不動）"""
    global INTRADAY
    INTRADAY = (mode == "intraday")
    now = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")   # 台灣時間
    log = []

    # (1) 自選股 K 線與指標 → stocks_<代號>.json
    dates = {}                                                  # 每檔最後一天（用來檢查是否已是系統日期當天的收盤）
    for code, (name, mkt) in load_watch().items():
        say(f"下載 {code} {name} 日線…")
        sym, rows = yahoo(code, rng="5y")                     # 5 年日線：圖上顯示近半年，回測用近 3 年
        if not rows:
            log.append(f"{code} 無資料"); continue
        doc = chart_doc(code, name, mkt, sym, rows)
        add_patterns(doc, rows, full=True)                  # 型態標示＋策略回測＋目前訊號（patterns.py）
        doc["updated"] = now
        json.dump(doc, open(os.path.join(OUT, f"stocks_{code}.json"), "w", encoding="utf-8"), ensure_ascii=False)
        dates[code] = doc["d"][-1]
        log.append(f"{code} {name} {doc['d'][-1]} 收 {doc['ind']['close']} 季線 {doc['ind']['ma60']} OSC {doc['ind']['osc']} K {doc['ind']['k']}")
        time.sleep(0.6)

    if INTRADAY:
        return intraday_finish(now, dates, log)

    # (2) 凱基-台北 買賣超前十 → hot10.json
    try:
        h = hot10(top, scan)
        h["updated"] = now
        json.dump(h, open(os.path.join(OUT, "hot10.json"), "w", encoding="utf-8"), ensure_ascii=False)
        log.append(f"凱基-台北 {h['date']} 買超：" + "、".join(f"{x['code']}{x['name']}" for x in h["items"] if x["side"] == "buy")
                   + "｜賣超：" + "、".join(f"{x['code']}{x['name']}" for x in h["items"] if x["side"] == "sell"))
    except Exception as e:
        log.append(f"hot10 失敗：{e}")

    # (3) 分析師觀點（鐘崑禎、何丞唐）→ analyst_<id>.json
    try:
        import analyst
        log += analyst.main()
    except Exception as e:
        log.append(f"分析師觀點失敗：{e}")

    # (3b) 自選股上中下游產業鏈 → chain_<代號>.json；13 條產業鏈強弱 → chain_scan.json（supply_chain.py；失敗不影響其他步驟）
    try:
        import supply_chain
        log += supply_chain.run_watch()
        sc = supply_chain.scan()
        log.append(f"產業鏈強弱：{len(sc['industries'])} 條產業鏈")
    except Exception as e:
        log.append(f"產業鏈分析失敗：{e}")

    # (3c) 法人／外資／投信／主力 依產業統計（資金輪動）→ flows.json（flows.py；已抓過的日期用快取）
    try:
        import flows
        fr = flows.main(20, 6)
        log.append(f"資金輪動：{fr['days'][0]}～{fr['days'][-1]}，{len(fr['industries'])} 個產業")
    except Exception as e:
        log.append(f"資金輪動失敗：{e}")

    # (4) 結算檢查：資料是不是系統日期當天的收盤
    st = settle_status(dates)
    log.insert(0, st["note"])
    status = {"updated": now, **st, "log": log}
    json.dump(status, open(os.path.join(OUT, "status.json"), "w", encoding="utf-8"), ensure_ascii=False)

    # (5) 產生本機網頁 → 台股盤後K線.html（網頁上方會顯示結算狀態）
    try:
        import build_view
        log.append("本機網頁 " + build_view.build())
    except Exception as e:
        log.append(f"本機網頁產生失敗：{e}")

    # (6) 執行紀錄 → status.json（桌面程式用它判斷「是否已是最新」）
    json.dump(status, open(os.path.join(OUT, "status.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return {"updated": now, "out_dir": OUT, "log": log, "settled": st["settled"], "note": st["note"]}


def intraday_finish(now, dates, log):
    """盤中即時模式的收尾：更新大盤（台灣指數、美股、快訊）→ 寫狀態 → 重產本機網頁。"""
    try:
        import market
        log += market.main()["log"][:1]
    except Exception as e:
        log.append(f"大盤更新失敗：{e}")
    sd = tw_now().strftime("%Y-%m-%d")
    note = f"盤中即時 {now[-5:]}（{sd} 尚未收盤，14:00 後請再按「立即更新」取得盤後資料）"
    log.insert(0, note)
    status = {"updated": now, "system_date": sd, "trading_day": None, "data_date": sd, "settled": False,
              "intraday": True, "stale_codes": [], "note": note, "holidays": sorted(holidays().keys()), "log": log}
    json.dump(status, open(os.path.join(OUT, "status.json"), "w", encoding="utf-8"), ensure_ascii=False)
    try:
        import build_view
        log.append("本機網頁 " + build_view.build())
    except Exception as e:
        log.append(f"本機網頁產生失敗：{e}")
    return {"updated": now, "out_dir": OUT, "log": log, "settled": False, "note": note}


def settle_status(dates):
    """依系統日期判斷這次資料是否為「當天的結算」。dates＝{代號: 最後一天}。
    回傳 {system_date, trading_day, data_date, settled, stale_codes, note}。"""
    info = settle_info()
    sd = info["system_date"]
    data_date = min(dates.values()) if dates else None
    stale = sorted(c for c, d in dates.items() if d != sd)
    wk = "一二三四五六日"[tw_now().weekday()]
    if info["trading_day"] is True:
        settled = not stale
        note = (f"已結算：系統日期 {sd}（週{wk}）收盤" if settled
                else f"系統日期 {sd}（週{wk}）有開市，但 {'、'.join(stale)} 還沒有今天的收盤，請稍後再按「立即更新」")
    elif info["trading_day"] is None:
        settled = False
        note = f"系統日期 {sd}（週{wk}）尚未收盤結算（14:00 後才有），目前顯示 {data_date} 收盤"
    else:
        settled = True                                      # 休市日：最近交易日就是最新結算
        why = market_day(tw_now().date())[1]
        note = f"系統日期 {sd}（週{wk}）{'' if why.startswith('週') else why + '，'}休市，顯示最近交易日 {data_date} 收盤"
    return {"system_date": sd, "trading_day": info["trading_day"], "data_date": data_date, "intraday": False,
            "settled": settled, "stale_codes": stale, "note": note, "holidays": sorted(holidays().keys())}


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")             # 讓中文進度訊息正常輸出
    except Exception:
        pass
    # python daily.py                 → 盤後（排程 18:00 用）
    # python daily.py --mode auto     → 依現在時間自動決定（盤中＝即時、14:00 後＝盤後、休市＝只更新分析師）
    # python daily.py --mode intraday → 盤中即時
    # python daily.py --which         → 只印出現在該做什麼（給桌面程式判斷用），不更新
    args = sys.argv[1:]
    if "--which" in args:
        print(json.dumps(update_mode(), ensure_ascii=False))
        sys.exit(0)
    mode = args[args.index("--mode") + 1] if "--mode" in args else "after"
    if mode == "auto":
        um = update_mode()
        say(um["label"])
        mode = um["mode"]
    if mode == "closed":
        import analyst                                        # 休市日：只更新分析師觀點
        for line in analyst.main():
            say("  " + line)
        try:
            import build_view
            say("本機網頁 " + build_view.build())
        except Exception as e:
            say(f"本機網頁產生失敗：{e}")
        say("完成：")
        sys.exit(0)
    r = main(mode=mode)
    say("完成：")
    for line in r["log"]:
        say("  " + line)
