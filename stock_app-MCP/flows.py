# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / flows.py  —  法人／主力（大戶）／外資 買賣超 依產業統計（資金輪動）
================================================================================
這支程式做什麼？
  把最近 N 個交易日（預設 20 天）每一檔上市櫃股票的三大法人買賣超，換算成金額（億元），
  依產業加總，看資金「從哪個產業轉到哪個產業」。另外加上：
    主力（大戶）：富邦 e-Broker 個股「主力進出」前 15 大券商分點的買超－賣超（近 5 日、近 20 日），
                  每個產業取成交值前幾大的股票統計
    千張大戶持股：集保結算所「集保戶股權分散表」（每週更新），持有 1,000 張以上的股東持股比例
    產業鏈環節：用 supply_chain.py 的產業鏈（上中下游）名單再統計一次

資料來源（公開免費）：
  證交所 T86 三大法人買賣超日報（上市，單位：股）、MI_INDEX 每日收盤
  櫃買中心 三大法人買賣明細、上櫃股票行情（上櫃）
  證交所／櫃買 OpenAPI 公司基本資料（產業別）
  集保結算所 opendata 1-5 集保戶股權分散表
  富邦 e-Broker（MoneyDJ）主力進出

快取：每天的原始資料存在 out\\flows_cache\\，已抓過的日期不重抓（第一次建 20 天約 10~25 分鐘，之後每天只抓 1 天）。
輸出：out\\flows.json
金額：買賣超股數 × 當天收盤價 ÷ 1 億（億元）。

命令列：python flows.py            （預設 20 個交易日、主力每產業 6 檔）
        python flows.py 20 0       （不抓主力，較快）
只用 Python 標準函式庫。
================================================================================
"""
import os, re, sys, json, time, csv, io, datetime as dt
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import daily  # noqa: E402

CACHE = os.path.join(daily.OUT, "flows_cache")
os.makedirs(CACHE, exist_ok=True)
num = daily.num

# 證交所／櫃買「產業別」代碼（公司基本資料的產業別欄位）
IND = {"01": "水泥", "02": "食品", "03": "塑膠", "04": "紡織纖維", "05": "電機機械", "06": "電器電纜", "08": "玻璃陶瓷",
       "09": "造紙", "10": "鋼鐵", "11": "橡膠", "12": "汽車", "14": "建材營造", "15": "航運", "16": "觀光餐旅",
       "17": "金融保險", "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學", "22": "生技醫療", "23": "油電燃氣",
       "24": "半導體", "25": "電腦及週邊設備", "26": "光電", "27": "通信網路", "28": "電子零組件", "29": "電子通路",
       "30": "資訊服務", "31": "其他電子", "32": "文化創意", "33": "農業科技", "34": "電子商務", "35": "綠能環保",
       "36": "數位雲端", "37": "運動休閒", "38": "居家生活"}


def _cached(name, fetch, ok=lambda s: True):
    """原始資料快取：檔案存在就讀檔，否則下載並存檔（下載結果要通過 ok 檢查才存）。"""
    fn = os.path.join(CACHE, name)
    if os.path.exists(fn):
        return open(fn, encoding="utf-8").read()
    s = fetch()
    if ok(s):
        open(fn, "w", encoding="utf-8").write(s)
    return s


def roc(d8):
    return f"{int(d8[:4]) - 1911}/{d8[4:6]}/{d8[6:]}"


# ------------------------------------------------------------------------------
# 1. 每日資料
# ------------------------------------------------------------------------------
def twse_insti(d8):
    """上市 三大法人（股）→ {代號: [外資, 投信, 自營, 合計]}；當天沒開市回傳 None。"""
    s = _cached(f"t86_{d8}.json", lambda: daily.get(f"https://www.twse.com.tw/rwd/zh/fund/T86?date={d8}&selectType=ALLBUT0999&response=json"),
                lambda s: '"stat":"OK"' in s)
    j = json.loads(s)
    if j.get("stat") != "OK":
        return None
    f = j["fields"]
    ix = {k: f.index(k) for k in ("證券代號", "外陸資買賣超股數(不含外資自營商)", "外資自營商買賣超股數", "投信買賣超股數", "自營商買賣超股數", "三大法人買賣超股數")}
    out = {}
    for r in j["data"]:
        c = r[ix["證券代號"]].strip()
        fo = (num(r[ix["外陸資買賣超股數(不含外資自營商)"]]) or 0) + (num(r[ix["外資自營商買賣超股數"]]) or 0)
        out[c] = [fo, num(r[ix["投信買賣超股數"]]) or 0, num(r[ix["自營商買賣超股數"]]) or 0, num(r[ix["三大法人買賣超股數"]]) or 0]
    return out


def tpex_insti(d8):
    """上櫃 三大法人（股）→ {代號: [外資, 投信, 自營, 合計]}。
    欄位順序：代號,名稱, 外資(不含自營)買/賣/超, 外資自營商買/賣/超, 外資合計買/賣/超, 投信買/賣/超,
             自營(自行)買/賣/超, 自營(避險)買/賣/超, 自營合計買/賣/超, 三大法人合計"""
    s = _cached(f"tpex3i_{d8}.json", lambda: daily.get(f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&se=EW&t=D&d={roc(d8)}&o=json"),
                lambda s: '"data":[[' in s)
    j = json.loads(s)
    rows = (j.get("tables") or [{}])[0].get("data") or j.get("aaData") or []
    out = {}
    for r in rows:
        if len(r) < 24:
            continue
        out[r[0].strip()] = [num(r[10]) or 0, num(r[13]) or 0, num(r[22]) or 0, num(r[23]) or 0]
    return out or None


def twse_close(d8):
    """上市 收盤價與成交金額 → {代號: (收盤, 成交金額元)}"""
    s = _cached(f"mi_{d8}.json", lambda: daily.get(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d8}&type=ALLBUT0999&response=json"),
                lambda s: '"stat":"OK"' in s)
    j = json.loads(s)
    out = {}
    for t in j.get("tables", []):
        f = t.get("fields") or []
        if "證券代號" in f and "收盤價" in f:
            ic, ix, iv = f.index("證券代號"), f.index("收盤價"), f.index("成交金額")
            for r in t["data"]:
                out[r[ic].strip()] = (num(re.sub(r"<[^>]+>", "", r[ix])), num(r[iv]))
    return out


def tpex_close(d8):
    """上櫃 收盤價與成交金額 → {代號: (收盤, 成交金額元)}"""
    s = _cached(f"tpexq_{d8}.json", lambda: daily.get(f"https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&d={roc(d8)}&o=json"),
                lambda s: '"data":[[' in s)
    j = json.loads(s)
    t = (j.get("tables") or [{}])[0]
    f = t.get("fields") or []
    out = {}
    try:
        ic, ix = f.index("代號"), f.index("收盤")
        iv = next(i for i, k in enumerate(f) if k.startswith("成交金額"))
    except Exception:
        ic, ix, iv = 0, 2, 9
    for r in t.get("data", []):
        out[r[ic].strip()] = (num(r[ix]), num(r[iv]))
    return out


def industries():
    """全部上市櫃公司 → {代號: (產業名稱, 簡稱, 市場)}，每月重抓一次。"""
    fn = os.path.join(CACHE, "industry_map.json")
    if os.path.exists(fn) and time.time() - os.path.getmtime(fn) < 30 * 86400:
        return json.load(open(fn, encoding="utf-8"))
    m = {}
    for r in json.loads(daily.get("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")):
        m[r["公司代號"].strip()] = (IND.get(r["產業別"].strip(), "其他"), r["公司簡稱"].strip(), "上市")
    for r in json.loads(daily.get("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O")):
        m[r["SecuritiesCompanyCode"].strip()] = (IND.get(r["SecuritiesIndustryCode"].strip(), "其他"), r["CompanyAbbreviation"].strip(), "上櫃")
    json.dump(m, open(fn, "w", encoding="utf-8"), ensure_ascii=False)
    return m


def trading_days(n):
    """往回找 n 個有開市的交易日（今天 15:00 前不含今天），由舊到新。"""
    day = dt.datetime.utcnow() + dt.timedelta(hours=8)
    if day.hour < 15:
        day -= dt.timedelta(days=1)
    out = []
    while len(out) < n:
        ok, _ = daily.market_day(day.date())
        if ok:
            out.append(day.strftime("%Y%m%d"))
        day -= dt.timedelta(days=1)
    return out[::-1]


# ------------------------------------------------------------------------------
# 2. 主力（大戶）與千張大戶
# ------------------------------------------------------------------------------
def main_force_range(code, opt):
    """富邦 e-Broker 主力進出：opt 2＝近五日、4＝近 20 日。回傳 前 15 大買超合計－賣超合計（張）。"""
    s = daily.strip(daily.get(f"{daily.DJ}/z/zc/zco/zco_{code}_{opt}.djhtm", "cp950"))
    tb = re.search(r"合計買超張數</td>\s*<td[^>]*>([\d,]+)", s, re.I)
    ts = re.search(r"合計賣超張數</td>\s*<td[^>]*>([\d,]+)", s, re.I)
    return (num(tb.group(1)) - num(ts.group(1))) if tb and ts else None


def tdcc_big():
    """集保戶股權分散表（最新一週）：每檔 1,000 張以上（分級 15）與 400 張以上（分級 12~15）股東持股比例。
    每週存一份 tdcc_<日期>.json，下週就能算週變化。"""
    raw = daily.get("https://opendata.tdcc.com.tw/getOD.ashx?id=1-5").lstrip("﻿")
    big = {}
    date = None
    for r in csv.reader(io.StringIO(raw)):
        if len(r) < 6 or not r[0].isdigit():
            continue
        date = r[0]
        c, lv, pct = r[1].strip(), int(r[2]), num(r[5]) or 0
        if not re.fullmatch(r"\d{4}", c):
            continue
        b = big.setdefault(c, [0.0, 0.0])
        if lv == 15:
            b[0] += pct
        if 12 <= lv <= 15:
            b[1] += pct
    json.dump({"date": date, "big": big}, open(os.path.join(CACHE, f"tdcc_{date}.json"), "w"), ensure_ascii=False)
    prev = sorted(f for f in os.listdir(CACHE) if f.startswith("tdcc_") and f != f"tdcc_{date}.json")
    pv = json.load(open(os.path.join(CACHE, prev[-1]))) if prev else None
    return date, big, pv


# ------------------------------------------------------------------------------
# 3. 主程式
# ------------------------------------------------------------------------------
def main(ndays=20, mf_per_ind=6, recent=5):
    log = []
    days = trading_days(ndays)
    imap = industries()
    # 每天：法人（股）× 收盤 → 億元
    per = {}                         # 代號 → [[外資,投信,自營,合計] 每天(億)]，與 days 對齊
    value = {}                       # 代號 → 期間成交金額（億）
    closes = {}
    for k, d8 in enumerate(days):
        try:
            ins = twse_insti(d8) or {}
            ins.update(tpex_insti(d8) or {})
            px = twse_close(d8)
            px.update(tpex_close(d8))
        except Exception as e:
            log.append(f"{d8} 讀取失敗：{e}")
            continue
        daily.say(f"{d8} 法人 {len(ins)} 檔、收盤 {len(px)} 檔")
        for c, (cl, amt) in px.items():
            if c in imap and amt:
                value[c] = value.get(c, 0) + amt / 1e8
                closes[c] = cl
        for c, v in ins.items():
            if c not in imap:
                continue                                     # 只算普通股（ETF、權證等不在公司清單裡）
            cl = (px.get(c) or (None,))[0]
            if not cl:
                continue
            row = per.setdefault(c, [[0, 0, 0, 0] for _ in days])
            row[k] = [round(x * cl / 1e8, 4) for x in v]
        time.sleep(0.3)

    # 依產業加總
    inds = {}
    for c, rows in per.items():
        name = imap[c][0]
        I = inds.setdefault(name, {"name": name, "daily": [[0, 0, 0, 0] for _ in days], "stocks": {}})
        for k, r in enumerate(rows):
            for j in range(4):
                I["daily"][k][j] += r[j]
        I["stocks"][c] = rows
    tot_val = {}
    for c, v in value.items():
        tot_val[imap[c][0]] = tot_val.get(imap[c][0], 0) + v
    out = []
    R = lambda x: round(x, 2)
    for name, I in inds.items():
        dd = I["daily"]
        s_recent = [R(sum(r[j] for r in dd[-recent:])) for j in range(4)]
        s_prev = [R(sum(r[j] for r in dd[:-recent])) for j in range(4)]
        s_all = [R(sum(r[j] for r in dd)) for j in range(4)]
        # 個股：近 5 日法人合計買超前 5、賣超前 5
        st = sorted(((c, sum(r[3] for r in rows[-recent:])) for c, rows in I["stocks"].items()), key=lambda x: -x[1])
        out.append({"name": name, "daily": [[R(x) for x in r] for r in dd], "recent": s_recent, "prev": s_prev, "all": s_all,
                    "value": R(tot_val.get(name, 0)), "n": len(I["stocks"]),
                    "top_buy": [[c, imap[c][1], R(v)] for c, v in st[:5] if v > 0],
                    "top_sell": [[c, imap[c][1], R(v)] for c, v in st[::-1][:5] if v < 0]})
    out.sort(key=lambda x: -x["value"])

    # 主力（大戶）：每個產業取期間成交值前 mf_per_ind 檔
    mf = {}
    if mf_per_ind:
        jobs = []
        for I in out:
            if I["value"] < 50:                              # 成交值太小的產業略過
                continue
            cs = sorted((c for c in inds[I["name"]]["stocks"]), key=lambda c: -value.get(c, 0))[:mf_per_ind]
            jobs += [(I["name"], c) for c in cs]

        def one(job):
            name, c = job
            try:
                a5, a20 = main_force_range(c, 2), main_force_range(c, 4)
            except Exception:
                a5 = a20 = None
            return name, c, a5, a20
        with ThreadPoolExecutor(max_workers=4) as ex:
            for name, c, a5, a20 in ex.map(one, jobs):
                cl = closes.get(c) or 0
                M = mf.setdefault(name, {"mf5": 0.0, "mf20": 0.0, "n": 0, "stocks": []})
                if a5 is not None and a20 is not None:
                    M["mf5"] += a5 * 1000 * cl / 1e8
                    M["mf20"] += a20 * 1000 * cl / 1e8
                    M["n"] += 1
                    M["stocks"].append([c, imap[c][1], R(a5 * 1000 * cl / 1e8), R(a20 * 1000 * cl / 1e8)])
        for I in out:
            M = mf.get(I["name"])
            if M:
                I["mainforce"] = {"mf5": R(M["mf5"]), "mf20": R(M["mf20"]), "n": M["n"], "stocks": M["stocks"]}

    # 千張大戶（市值加權：持股比例 × 收盤 × 成交值權重的近似，用成交值當權重）
    try:
        tdate, big, pv = tdcc_big()
        for I in out:
            ws = [(big[c], value.get(c, 0), (pv or {}).get("big", {}).get(c)) for c in inds[I["name"]]["stocks"] if c in big]
            W = sum(w for _, w, _ in ws)
            if W:
                I["big1000"] = R(sum(b[0] * w for b, w, _ in ws) / W)
                I["big400"] = R(sum(b[1] * w for b, w, _ in ws) / W)
                pw = [(b, w, p) for b, w, p in ws if p]
                PW = sum(w for _, w, _ in pw)
                if PW:
                    I["big1000_chg"] = R(sum((b[0] - p[0]) * w for b, w, p in pw) / PW)
        tdcc = {"date": tdate, "prev": pv["date"] if pv else None}
    except Exception as e:
        tdcc = {"error": str(e)}
        log.append(f"集保大戶失敗：{e}")

    # 總計
    totals = {"recent": [R(sum(I["recent"][j] for I in out)) for j in range(4)],
              "all": [R(sum(I["all"][j] for I in out)) for j in range(4)],
              "daily": [[R(sum(I["daily"][k][j] for I in out)) for j in range(4)] for k in range(len(days))]}
    res = {"updated": (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M"), "days": days, "recent": recent,
           "unit": "億元", "cols": ["外資", "投信", "自營商", "三大法人"], "industries": out, "totals": totals, "tdcc": tdcc, "log": log,
           "watch": [{"code": c, "name": imap[c][1], "ind": imap[c][0]} for c in daily.load_watch() if c in imap],
           "note": "金額＝買賣超股數×當天收盤÷1億；主力＝富邦 e-Broker 前 15 大券商分點買超－賣超，每產業取成交值前幾大個股；千張大戶＝集保 1,000 張以上股東持股比例（成交值加權）。"}
    json.dump(res, open(os.path.join(daily.OUT, "flows.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return res


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    m = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    r = main(n, m)
    for I in r["industries"][:40]:
        print(I["name"], I["recent"], I["prev"], I.get("mainforce", {}).get("mf5"), I.get("big1000"))
