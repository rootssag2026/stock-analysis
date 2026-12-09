# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / build_view.py  —  產生本機 K 線網頁
================================================================================
這支程式做什麼？
  把 out 資料夾裡的 JSON 資料「嵌入」到網頁範本（viewer_template.html），
  輸出成 out\\台股盤後K線.html。資料直接寫在網頁裡，所以用 Chrome 雙擊就能打開，
  不需要架網站，也不用連 Claude。

會合併哪些資料？
  stocks_<代號>.json    K 線與技術指標（daily.py 產生）
  analysis_<代號>.json  分析師價位、新聞、未來走勢（每天 18:10 雲端排程寫入）
  hot10.json            凱基-台北 買賣超前十與全部進出清單（daily.py 產生）
  market.json           大盤走勢：台灣指數、美股行情、焦點快訊（market.py 產生，每天 07:00）
  analyst_<id>.json     分析師觀點（analyst.py 產生，每天 18:00；文字摘要由 18:10 雲端排程寫入）

圖表元件 plotly.min.js：
  放在本程式資料夾，產生網頁時複製一份到 out 資料夾，網頁用相對路徑載入，
  所以離線也能畫圖；萬一不見了，網頁會自動改從 jsDelivr 下載。

用法：python build_view.py   （daily.py 每次跑完也會自動呼叫）
================================================================================
"""
import json, os, shutil, datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))
VIEW_NAME = "台股盤後K線.html"
KEEP = ("levels", "analysts", "news", "fund", "outlook", "week")   # 從 analysis_*.json 合併進來的欄位


def build():
    """產生本機網頁，回傳網頁的完整路徑。"""
    import daily                                              # 放在函式內匯入，避免與 daily.py 互相匯入
    out = daily.OUT

    # 1. 自選股：K 線 ＋ 分析
    stocks, order = {}, []
    for code in daily.load_watch():
        p = os.path.join(out, f"stocks_{code}.json")
        if not os.path.exists(p):
            continue
        d = json.load(open(p, encoding="utf-8"))
        a = os.path.join(out, f"analysis_{code}.json")
        if os.path.exists(a):
            try:
                an = json.load(open(a, encoding="utf-8"))
                d.update({k: an[k] for k in KEEP if k in an})
            except Exception:
                pass                                          # 分析檔壞掉時照樣出網頁，只是少了分析
        cp = os.path.join(out, f"chain_{code}.json")            # 上中下游產業鏈（supply_chain.py）
        if os.path.exists(cp):
            try:
                d["chain"] = json.load(open(cp, encoding="utf-8"))
            except Exception:
                pass
        stocks[code] = d
        order.append(code)

    # 2. 凱基-台北 買賣超前十
    hp = os.path.join(out, "hot10.json")
    hot = json.load(open(hp, encoding="utf-8")) if os.path.exists(hp) else None

    # 3. 大盤走勢
    mp = os.path.join(out, "market.json")
    market = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else None
    sp = os.path.join(out, "market_summary.json")              # 雲端排程寫入的「盤前重點」（可有可無）
    if market and os.path.exists(sp):
        try:
            market["summary"] = json.load(open(sp, encoding="utf-8")).get("summary")
        except Exception:
            pass

    # 3b. 分析師觀點（每位分析師一個檔案；_summary 是雲端排程寫的文字摘要，已由 analyst.py 合併）
    analysts = []
    for n in sorted(os.listdir(out)):
        if n.startswith("analyst_") and n.endswith(".json") and not n.endswith("_summary.json"):
            try:
                a = json.load(open(os.path.join(out, n), encoding="utf-8"))
                sp = os.path.join(out, n.replace(".json", "_summary.json"))
                if os.path.exists(sp):
                    a["summary"] = json.load(open(sp, encoding="utf-8"))
                analysts.append(a)
            except Exception:
                pass

    # 4. 嵌入網頁範本（把 /*__DATA__*/null 換成實際資料）
    # 自選股頁籤名稱（雲端網頁「編輯自選股」可改，同步排程寫入 view_settings.json）
    title = daily.load_settings()["title"]
    names = {c: v[0] for c, v in daily.load_watch().items()}           # 還沒有 K 線資料的新股票也要有名稱
    # 全部上市櫃股票清單（本機網頁「編輯自選股」搜尋用）
    dp = os.path.join(out, "stocklist.json")
    try:
        dirlist = json.load(open(dp, encoding="utf-8")) if os.path.exists(dp) else None
    except Exception:
        dirlist = None
    # 結算狀態（daily.py 寫的 status.json：系統日期、資料日期、是否已結算）
    stp = os.path.join(out, "status.json")
    try:
        status = json.load(open(stp, encoding="utf-8")) if os.path.exists(stp) else None
        if status:
            status.pop("log", None)
    except Exception:
        status = None
    # 產業鏈強弱（supply_chain.py --scan → chain_scan.json）、法人資金輪動（flows.py → flows.json）
    def _load(name):
        fp = os.path.join(out, name)
        try:
            return json.load(open(fp, encoding="utf-8")) if os.path.exists(fp) else None
        except Exception:
            return None
    chain_scan, flows = _load("chain_scan.json"), _load("flows.json")
    if flows:
        flows.pop("log", None)
        for I in flows.get("industries", []):
            (I.get("mainforce") or {}).pop("stocks", None)
    data = {"order": list(daily.load_watch().keys()), "names": names, "title": title, "holdings": daily.load_holdings(), "dir": dirlist, "status": status,
            "stocks": stocks, "hot": hot, "market": market, "analysts": analysts, "chain_scan": chain_scan, "flows": flows,
            "built": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")   # 避免資料裡的 "</" 提早結束 <script>
    tpl = open(os.path.join(BASE, "viewer_template.html"), encoding="utf-8").read()

    # 5. 圖表元件複製到 out 資料夾（大小不同才複製，避免每次重寫 4.5MB）
    lib = os.path.join(BASE, "plotly.min.js")
    dst = os.path.join(out, "plotly.min.js")
    if os.path.exists(lib) and (not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(lib)):
        shutil.copyfile(lib, dst)

    path = os.path.join(out, VIEW_NAME)
    open(path, "w", encoding="utf-8").write(tpl.replace("/*__DATA__*/null", blob))
    return path


if __name__ == "__main__":
    print(build())
