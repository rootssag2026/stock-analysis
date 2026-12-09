# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / market.py  —  每天早上的大盤走勢（台灣指數、美股行情、焦點快訊）
================================================================================
這支程式做什麼？
  每天早上 07:00（美股收盤後、台股開盤前）抓：
    1. 台灣指數：加權指數、台積電（現股）、美元／台幣
    2. 美股行情：道瓊、S&P 500、那斯達克、費城半導體、台積電 ADR、VIX 恐慌指數、
                 S&P 500 期貨、那斯達克 100 期貨
    3. 焦點快訊：鉅亨網 頭條、台股、美股 各取最新幾則
  存成 out\\market.json，再重新產生本機網頁（網頁上的「大盤走勢」分頁）。

誰會呼叫它？
  1. Windows 排程「\\StockApp\\台股早盤大盤」：每天 07:00（StockApp.ps1 -Mode Morning）
  2. 桌面程式：打開時若今天 07:00 的更新沒跑到，會問你要不要現在更新；也可以按「更新大盤」
  3. stock_app-MCP 的 market_run 工具
  4. 命令列：python market.py

資料來源：Yahoo 股市 chart API（指數、ADR、期貨、匯率）、鉅亨網新聞 API。
只用 Python 標準函式庫。
================================================================================
"""
import json, os, sys, time, datetime as dt
import daily                                                   # 共用 daily.py 的下載工具與輸出資料夾

OUT = daily.OUT

# (Yahoo 代號, 顯示名稱, 分類, 小數位數)
# 分類：tw = 台灣指數、us = 美股行情、fut = 美股期貨（盤前參考）、fx = 匯率
SYMBOLS = [
    ("^TWII", "加權指數", "tw", 2),
    ("2330.TW", "台積電", "tw", 1),
    ("TWD=X", "美元／台幣", "tw", 3),
    ("^DJI", "道瓊工業", "us", 2),
    ("^GSPC", "S&P 500", "us", 2),
    ("^IXIC", "那斯達克", "us", 2),
    ("^SOX", "費城半導體", "us", 2),
    ("TSM", "台積電 ADR", "us", 2),
    ("^VIX", "VIX 恐慌指數", "us", 2),
    ("ES=F", "S&P 500 期貨", "fut", 2),
    ("NQ=F", "那斯達克100 期貨", "fut", 2),
]

# 交易所時區 → 顯示文字（美股時間是美東時間，跟台灣差 12~13 小時）
TZ_LABEL = {"America/New_York": "美東", "America/Chicago": "美中", "Asia/Taipei": "台北", "Europe/London": "倫敦"}

# 鉅亨網新聞分類 → 顯示名稱
NEWS_CATS = [("headline", "頭條"), ("tw_stock", "台股"), ("us_stock", "美股")]


def quote(sym, nd):
    """抓一個代號近 3 個月的日線，回傳最新價、漲跌、漲跌幅、最近收盤日、迷你走勢（收盤價陣列）。"""
    j = json.loads(daily.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=3mo&interval=1d"))
    r = j["chart"]["result"][0]
    m = r["meta"]
    closes = r["indicators"]["quote"][0]["close"]
    ts = r["timestamp"]
    pts = [(t, c) for t, c in zip(ts, closes) if c is not None]
    last = m.get("regularMarketPrice") or pts[-1][1]
    tz = dt.timedelta(seconds=m.get("gmtoffset", 0))
    t_last = dt.datetime.utcfromtimestamp(m.get("regularMarketTime") or pts[-1][0]) + tz
    day = lambda t: (dt.datetime.utcfromtimestamp(t) + tz).date()
    # 最新交易日（即時報價那天）的日 K 有收盤 → 前一日收盤＝倒數第二根；
    # 最新那天的日 K 收盤是空的（Yahoo 偶爾會這樣）→ 前一日收盤＝最後一根有收盤的，並把即時價補進走勢圖
    if pts and day(pts[-1][0]) == t_last.date():
        prev = pts[-2][1] if len(pts) >= 2 else None
    else:
        prev = pts[-1][1] if pts else None
        pts.append((int((t_last - tz - dt.datetime(1970, 1, 1)).total_seconds()), last))
    chg = last - prev if prev else None
    return {"price": round(last, nd), "chg": round(chg, nd) if chg is not None else None,
            "chgp": round(chg / prev * 100, 2) if chg is not None and prev else None,
            "time": t_last.strftime("%m/%d %H:%M") + " " + TZ_LABEL.get(m.get("exchangeTimezoneName", ""), ""),
            "spark": [round(c, nd) for _, c in pts[-60:]],     # 近 60 個交易日收盤，畫迷你走勢圖
            "spark_d": [(dt.datetime.utcfromtimestamp(t) + tz).strftime("%m/%d") for t, _ in pts[-60:]]}


def news(cat, limit=8, seen=None):
    """鉅亨網某分類最新新聞：[{title, time, url, summary}]。
    seen = 已經在其他分類出現過的新聞 id，用來避免三欄重複（頭條常和美股重複）。"""
    seen = seen if seen is not None else set()
    j = json.loads(daily.get(f"https://api.cnyes.com/media/api/v1/newslist/category/{cat}?limit={limit * 3}"))
    out = []
    for x in j.get("items", {}).get("data", []):
        if x.get("newsId") in seen or len(out) >= limit:
            continue
        seen.add(x.get("newsId"))
        t = dt.datetime.utcfromtimestamp(x.get("publishAt", 0)) + dt.timedelta(hours=8)
        out.append({"title": x.get("title", "").strip(), "time": t.strftime("%m/%d %H:%M"),
                    "url": f"https://news.cnyes.com/news/id/{x.get('newsId')}",
                    "summary": (x.get("summary") or "").strip()[:120]})
    return out


def main():
    """抓全部資料 → out\\market.json → 重新產生本機網頁。回傳 {updated, log}。"""
    now = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    data = {"updated": now, "tw": [], "us": [], "fut": [], "news": {}, "errors": []}

    for sym, name, cat, nd in SYMBOLS:
        daily.say(f"抓取 {name}（{sym}）…")
        try:
            q = quote(sym, nd)
            q.update({"sym": sym, "name": name})
            data[cat if cat in ("tw", "us", "fut") else "tw"].append(q)
        except Exception as e:
            data["errors"].append(f"{name} 讀取失敗：{e}")
        time.sleep(0.4)

    seen = set()
    for cat, label in NEWS_CATS:
        daily.say(f"抓取焦點快訊：{label}…")
        try:
            data["news"][label] = news(cat, seen=seen)
        except Exception as e:
            data["errors"].append(f"新聞 {label} 讀取失敗：{e}")
        time.sleep(0.4)

    json.dump(data, open(os.path.join(OUT, "market.json"), "w", encoding="utf-8"), ensure_ascii=False)
    log = [f"大盤更新 {now}：" + "、".join(f"{x['name']} {x['price']}（{x['chgp']:+.2f}%）" for x in data["tw"][:1] + data["us"][:4] if x.get("chgp") is not None)]
    log += data["errors"]

    try:
        import build_view
        log.append("本機網頁 " + build_view.build())
    except Exception as e:
        log.append(f"本機網頁產生失敗：{e}")

    # market_status.json：桌面程式用它判斷「今天早上 07:00 有沒有更新過」
    json.dump({"updated": now, "log": log}, open(os.path.join(OUT, "market_status.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return {"updated": now, "log": log}


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    r = main()
    daily.say("完成：")
    for line in r["log"]:
        daily.say("  " + line)
