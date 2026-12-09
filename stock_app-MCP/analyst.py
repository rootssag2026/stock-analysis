# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / analyst.py  —  分析師觀點
   目前追蹤：摩爾證券投顧 鐘崑禎「股市貴公子」、華冠投顧 投資長 何丞唐「唐哥」
================================================================================
這支程式做什麼？
  1. 讀分析師 YouTube 頻道的 RSS（官方公開資料），取最近 3 天的節目：
     標題、日期、連結、說明欄裡的「本集重點時間軸」與「點名關注個股」。
     （YouTube 不開放程式抓字幕，所以只用說明欄；盤前集的說明欄通常只有聯絡方式，會被略過。）
     何丞唐的說明欄都是公司資訊、沒有重點，所以改從「影片標題」比對全部上市櫃股名，
     找出點名的個股（例如「光鼎、聯一光、玉晶光 送分題又來囉？」）。
  2. 把節目點名的個股，加上你的自選股，逐檔用 K 線判斷「高低位階」：
       高檔（獲利了結區）  ：股價高於季線 15% 以上，或接近 52 週高點且高於季線 10% 以上
       跌破季線            ：收盤在季線（60 日線）之下、年線之上
       年線下超跌（撿便宜） ：收盤在年線（240 日線）之下
       季線之上整理        ：其他
     這是本程式依技術位置做的分類，用來對照分析師說的「高低位階換股」，不是分析師本人的名單。
  3. 影片轉文字（transcript.py）：依系統日期找當天節目，下載字幕轉成逐字稿
     （out\\transcripts\\*.txt）；逐字稿裡提到 2 次以上的個股也加入位階分析。
     雲端排程讀逐字稿 → 整理重點（key_points）→ 再寫分析摘要。
  4. 存成 out\\analyst_<id>.json，網頁「分析師觀點」分頁使用。
     「今日變數、科技巨頭與財報、買點、與自選股關聯」的文字摘要由每天 18:10 的雲端排程
     看完節目說明與相關新聞後寫入（save_analyst_summary 工具 → analyst_<id>_summary.json）。

要加別的分析師：在 ANALYSTS 加一筆（YouTube 頻道 ID 可從頻道網址或影片頁原始碼的 "channelId" 找到）。

資料來源：YouTube 頻道 RSS、Yahoo 股市日線。只用 Python 標準函式庫。
================================================================================
"""
import json, os, re, sys, time, html, datetime as dt
import daily
import transcript                                   # 影片轉文字（字幕／語音辨識）

OUT = daily.OUT

# 每位分析師一筆：
#   days        讀最近幾天的節目（何丞唐不是每天都有節目，所以讀 7 天）
#   kind        節目沒標盤前／盤後時的預設類別
#   title_names True＝從影片標題比對股名找點名個股（說明欄沒有重點的頻道用）
ANALYSTS = [
    {"id": "zhong", "name": "鐘崑禎", "alias": "股市貴公子", "role": "分析師", "firm": "摩爾證券投顧",
     "channel": "UCZn9BeImRq3SDLC8WVrVmUw", "channel_name": "鐘崑禎分析師_摩爾證券投顧",
     "days": 3, "kind": "盤後", "title_names": False},
    {"id": "he", "name": "何丞唐", "alias": "唐哥", "role": "投資長", "firm": "華冠投顧",
     "channel": "UCJHyyiO78chNkQgT41tHtkQ", "channel_name": "丞唐財知道",
     "days": 7, "kind": "盤後", "title_names": True},
]

# 說明欄裡這些字出現的行是聯絡／廣告資訊，不列入重點
SKIP_WORDS = ("LINE", "Line", "LIne", "line", "lin.ee", "諮詢專線", "諮詢電話", "0800", "免費加入", "訂閱", "↓", "唯一正版", "#",
              "CC字幕", "投資顧問股份有限公司", "金管投顧", "台北市", "本公司與所推介", "supr.link")


def fetch_rss(channel):
    """讀頻道 RSS。YouTube 偶爾會回 404／500（10/30 早上發生過），所以多試幾次、每次等久一點。"""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}"
    last = None
    for wait in (0, 5, 15, 30):
        time.sleep(wait)
        try:
            return daily.get(url, tries=1)
        except Exception as e:
            last = e
    raise last


def fetch_episodes_ytdlp(channel, days=3, default_kind="盤後"):
    """RSS 一直失敗時的備援：用 yt-dlp 讀頻道影片清單（只有影片 ID 與標題）。
    日期從標題取（例如「2026.10.29」或「10月29日」），取不到日期的略過；沒有說明欄，所以沒有時間軸。"""
    out = []
    ok, log = transcript._ytdlp(["--flat-playlist", "--playlist-end", "15", "--print", "%(id)s\t%(title)s", "--no-warnings",
                                 f"https://www.youtube.com/channel/{channel}/videos"])
    now = dt.datetime.utcnow() + dt.timedelta(hours=8)
    for line in log.splitlines():
        if "\t" not in line:
            continue
        vid, title = line.split("\t", 1)
        m = re.search(r"(20\d{2})[./-](\d{1,2})[./-](\d{1,2})", title)
        m2 = re.search(r"(\d{1,2})月(\d{1,2})日", title)
        try:
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else dt.date(now.year, int(m2.group(1)), int(m2.group(2)))
        except Exception:
            continue
        if (now.date() - d).days > days or d > now.date():
            continue
        kind = "盤前" if "盤前" in title else ("盤後" if "盤後" in title else default_kind)
        out.append({"id": vid, "title": title, "date": d.isoformat(), "time": "", "url": f"https://www.youtube.com/watch?v={vid}",
                    "kind": kind, "desc": ""})
    if not out:
        raise RuntimeError("yt-dlp 也讀不到節目清單")
    return out


def fetch_episodes(channel, days=3, default_kind="盤後"):
    """讀頻道 RSS，回傳最近 days 天的節目 [{id, title, date, time, url, kind, desc}]，新的在前。
    RSS 失敗時改用 yt-dlp 讀頻道清單；兩個都失敗就丟出錯誤（由 build 改用上一次的節目資料）。"""
    try:
        x = fetch_rss(channel)
    except Exception as e:
        daily.say(f"  RSS 讀取失敗（{e}），改用 yt-dlp 讀頻道清單…")
        return fetch_episodes_ytdlp(channel, days, default_kind)
    out = []
    now = dt.datetime.utcnow() + dt.timedelta(hours=8)
    for e in re.findall(r"<entry>([\s\S]*?)</entry>", x):
        vid = re.search(r"<yt:videoId>(.*?)</yt:videoId>", e).group(1)
        title = html.unescape(re.search(r"<title>(.*?)</title>", e).group(1))
        pub = dt.datetime.strptime(re.search(r"<published>(.*?)</published>", e).group(1)[:19], "%Y-%m-%dT%H:%M:%S") + dt.timedelta(hours=8)
        d = re.search(r"<media:description>([\s\S]*?)</media:description>", e)
        desc = html.unescape(d.group(1)) if d else ""
        if (now - pub).days > days:
            continue
        short = "/shorts/" in e or ("#" in title and len(desc) < 50)
        kind = "盤前" if "盤前" in title else ("盤後" if "盤後" in title else ("短影音" if short else default_kind))
        out.append({"id": vid, "title": title, "date": pub.strftime("%Y-%m-%d"), "time": pub.strftime("%H:%M"),
                    "url": f"https://www.youtube.com/watch?v={vid}", "kind": kind, "desc": desc})
    return out


def parse_desc(desc):
    """從說明欄整理出：chapters（時間軸重點）、points（其他重點句）、stocks（點名個股與所屬族群）。"""
    chapters, points, stocks = [], [], []
    seen = set()
    for raw in desc.splitlines():
        line = raw.strip()
        if not line or any(w in line for w in SKIP_WORDS):
            continue
        # 時間軸：「05:34 總經三大變數…」或「[00:08:12] …」
        m = re.match(r"^\[?(\d{1,2}:\d{2}(?::\d{2})?)\]?\s*(.+)$", line)
        if m:
            chapters.append({"t": m.group(1), "text": m.group(2).strip()})
            continue
        # 點名個股：「記憶體族群：華邦電 (2344)、南亞科 (2408)…」
        found = re.findall(r"([一-鿿A-Za-z\-]{1,12}?)\s*[（(](\d{4})[)）]", line)
        if found:
            group = line.split("：")[0].strip("📌🔥💡📉💻📈⚠️ ") if "：" in line else ""
            for name, code in found:
                if code not in seen:
                    seen.add(code)
                    stocks.append({"code": code, "name": name.strip("、，, "), "group": group})
            continue
        # 其他重點句（例如「🔹 科技股超級財報週：…」）；略過分隔線與「本集重點時間軸」這類標題
        line = line.strip("🔥📌💡📉💻📈⚠️🎯🔹⏱️📊 \ufe0f")
        if (len(line) >= 8 and re.search(r"[\u4e00-\u9fff]", line) and not line.startswith("【") and not line.endswith("】")
                and not re.search(r"(時間軸|重點摘要|關注個股|聯絡)$", line) and "━" not in line):
            points.append(line)
    return chapters, points[:12], stocks


_NAMES = None
_BYCODE = None


def official_name(code, fallback=""):
    """用全部上市櫃清單（stocklist.json）查正式股名，例如 6415 → 矽力*-KY。
    說明欄有時寫「矽力*-KY (6415)」，正規式只抓到「-KY」，用這個把名稱補正。"""
    global _BYCODE
    if _BYCODE is None:
        p = os.path.join(OUT, "stocklist.json")
        try:
            _BYCODE = {x["c"]: x["n"] for x in json.load(open(p, encoding="utf-8"))}
        except Exception:
            _BYCODE = {}
    return _BYCODE.get(code) or fallback


def title_stocks(title):
    """從影片標題找出點名的個股：拿全部上市櫃股名（stocklist.json）逐一比對，長的名字先比，
    避免「聯一光」被當成「聯一」。只比 2 個字以上的名稱。回傳 [{code, name, group:"標題點名"}]。"""
    global _NAMES
    if _NAMES is None:
        p = os.path.join(OUT, "stocklist.json")
        lst = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else daily.stock_directory()
        _NAMES = sorted(((x["n"], x["c"]) for x in lst if len(x["n"]) >= 2), key=lambda t: -len(t[0]))
    found, rest = [], title
    for name, code in _NAMES:
        if name in rest:
            found.append({"code": code, "name": name, "group": "標題點名"})
            rest = rest.replace(name, "　")          # 已比對到的字拿掉，避免短名稱重複命中
    # 依標題中出現的順序排列
    return sorted(found, key=lambda s: title.find(s["name"]))


# 這些股名同時是常用詞，逐字稿裡出現不代表在講這檔股票，比對時略過
AMBIG = {"大量", "全新", "大成", "統一", "大同", "中華", "台灣", "世界", "上海", "聯合", "互動", "正道", "大眾", "中國",
         "全國", "萬國", "第一", "新產", "精華", "信義", "華義", "遠東", "美時", "和平", "永信", "合一", "宏遠", "高力",
         "力成", "南亞", "台新", "國泰", "富邦", "元大", "新光", "兆豐", "中信", "永豐", "華南", "群益", "東森", "佳能",
         "智原", "新普", "力士", "神達", "大亞", "中工", "東元", "華通", "亞力", "大聯大", "國產", "中保", "欣興", "長興", "台達"}


def transcript_stocks(text, min_count=2):
    """從逐字稿找出被提到的個股：股名出現至少 2 次才算（避免順口帶過或同音詞）。
    只比股名、不比口述代號（自動字幕常把數字聽錯）。回傳 [{code, name, group, count}]，依次數多到少。"""
    title_stocks("")                                  # 確保股名清單已載入
    hits, rest = [], text
    for name, code in _NAMES:
        if name in AMBIG or len(name) < 2:
            continue
        n = rest.count(name)
        if n:
            rest = rest.replace(name, "　")          # 長名字先比，避免「聯一光」又被算成「聯一」
            if n >= min_count:
                hits.append({"code": code, "name": name, "group": f"節目口述（{n} 次）", "count": n})
    return sorted(hits, key=lambda x: -x["count"])


def position(code):
    """抓日線算季線、年線位置，回傳分類與數字；查不到回傳 None。"""
    sym, rows = daily.yahoo(code)
    if not rows or len(rows) < 61:
        return None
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
            "rsi": daily.R(I["rsi"][L], 1), "position": cls, "pos_key": key, "date": I["d"][L]}


def build(a):
    """整理一位分析師的資料，存成 out\\analyst_<id>.json 並回傳。"""
    today = daily.settle_info()["system_date"]                # 以系統日期為準
    prev_path = os.path.join(OUT, f"analyst_{a['id']}.json")
    fallback = None                                            # 下載不了今天的節目時，記錄沿用哪一次的資料
    try:
        eps = fetch_episodes(a["channel"], a.get("days", 3), a.get("kind", "盤後"))
    except Exception as e:
        # 下載不了今天的節目清單 → 沿用上一次（通常是昨天）的分析師觀點：節目、逐字稿、重點都不變，只用最新收盤重算位階
        if not os.path.exists(prev_path):
            raise
        prev = json.load(open(prev_path, encoding="utf-8"))
        eps = None
        fallback = {"error": str(e)[:120], "from": prev.get("fetched") or prev.get("updated", "")}
        daily.say(f"  下載不了今天的節目（{e}），沿用 {fallback['from']} 的分析師觀點，只更新位階")
    latest_long = next((e["id"] for e in (eps or []) if e["kind"] != "短影音"), None)
    episodes, named = [], {}
    if eps is None:                                            # 沿用上一次：節目與點名個股照舊
        episodes = prev.get("episodes", [])
        for x in prev.get("stocks", []):
            named.setdefault(x["code"], {k: x.get(k) for k in ("code", "name", "group", "episode")})
    for e in (eps or []):
        # 影片轉文字：系統日期當天的節目一定轉；其他天只轉最新一集（已轉過的直接讀檔，不重抓）
        if e["kind"] != "短影音" and (e["date"] == today or e["id"] == latest_long
                                       or os.path.exists(os.path.join(transcript.TDIR, f"{a['id']}_{e['date']}_{e['id']}.txt"))):
            daily.say(f"  逐字稿 {e['date']} {e['title'][:24]}…")
            # 提示詞：自選股與最近點名過的股名（幫語音辨識認得股名）
            hint = "、".join(list(dict.fromkeys([v[0] for v in daily.load_watch().values()] + [x["name"] for x in title_stocks(e["title"])])))
            tr = transcript.transcribe(a["id"], e, hint=hint)
            if tr.get("text"):
                e["transcript"] = {"file": tr["file"], "source": tr["source"], "chars": tr["chars"]}
                e["spoken"] = [x for x in transcript_stocks(tr["text"])][:15]
            else:
                e["transcript"] = {"error": tr.get("error", "失敗")}
            time.sleep(3)                                   # 避免 YouTube 限流
        ch, pts, st = parse_desc(e.pop("desc"))
        for s_ in st:                                   # 股名一律以正式名稱為準
            s_["name"] = official_name(s_["code"], s_["name"])
        if a.get("title_names"):                       # 說明欄沒重點的頻道：從標題找個股
            seen = {s["code"] for s in st}
            st += [s for s in title_stocks(e["title"]) if s["code"] not in seen]
        e.update({"chapters": ch, "points": pts, "stocks": st})
        episodes.append(e)
        for s in st:
            named.setdefault(s["code"], {**s, "episode": e["date"]})
        for s in e.get("spoken", []):                          # 逐字稿口述的個股（說明欄沒列的也補進來）
            named.setdefault(s["code"], {"code": s["code"], "name": s["name"], "group": s["group"], "episode": e["date"]})
    # 最新一集有內容的節目
    latest = next((e for e in episodes if (e.get("transcript") or {}).get("file") or e["chapters"] or e["stocks"]),
                  episodes[0] if episodes else None)
    latest = latest or {}

    stocks = []
    for code, s in list(named.items())[:50]:
        daily.say(f"  位階 {code} {s['name']}")
        p = position(code); time.sleep(0.3)
        if p:
            stocks.append({**s, **p})

    watch = []
    for code, (name, mkt) in daily.load_watch().items():
        p = position(code); time.sleep(0.3)
        watch.append({"code": code, "name": name, "mentioned": code in named,
                      "mentioned_in": named.get(code, {}).get("group", ""), **(p or {})})

    now = (dt.datetime.utcnow() + dt.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
    # 結算日期：系統日期與這次位階實際用到的收盤日（週末／休市／15:00 前會是前一個交易日）
    used = [x.get("date") for x in stocks + watch if x.get("date")]
    settle = {"system_date": today, "data_date": max(used) if used else None,
              "episodes_today": [e["id"] for e in episodes if e["date"] == today],
              "transcribed": sum(1 for e in episodes if (e.get("transcript") or {}).get("file"))}
    doc = {"id": a["id"], "name": a["name"], **settle, "alias": a["alias"], "role": a.get("role", "分析師"), "firm": a["firm"],
           "channel_name": a["channel_name"], "days": a.get("days", 3),
           "channel_url": f"https://www.youtube.com/channel/{a['channel']}", "updated": now,
           "latest": latest.get("id"), "episodes": episodes, "stocks": stocks, "watch": watch,
           "fetched": now if fallback is None else fallback["from"],       # 節目清單實際下載的時間
           "fallback": fallback,                                          # 不是 None＝今天下載失敗，沿用上一次
           "rule": "位階依本程式技術分類：季線上 15% 以上或近 52 週高＝高檔；收盤 < 季線＝跌破季線；收盤 < 年線＝年線下超跌"}
    sp = os.path.join(OUT, f"analyst_{a['id']}_summary.json")           # 雲端排程寫入的文字摘要
    if os.path.exists(sp):
        try:
            doc["summary"] = json.load(open(sp, encoding="utf-8"))
        except Exception:
            pass
    json.dump(doc, open(os.path.join(OUT, f"analyst_{a['id']}.json"), "w", encoding="utf-8"), ensure_ascii=False)
    return doc


def main():
    log = []
    try:
        transcript.prune()
    except Exception:
        pass
    for a in ANALYSTS:
        daily.say(f"分析師 {a['firm']} {a['name']}：讀取節目…")
        try:
            d = build(a)
            if d.get("fallback"):
                log.append(f"分析師 {a['name']}：今天節目下載失敗，沿用 {d['fallback']['from']} 的分析師觀點（位階已用最新收盤更新）")
                continue
            log.append(f"分析師 {a['name']}：系統日期 {d['system_date']} 當天節目 {len(d['episodes_today'])} 集、"
                       f"逐字稿 {d['transcribed']} 集、點名／口述個股 {len(d['stocks'])} 檔")
        except Exception as e:
            log.append(f"分析師 {a['name']} 讀取失敗：{e}")
    return log


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for line in main():
        daily.say(line)
    try:
        import build_view
        daily.say("本機網頁 " + build_view.build())
    except Exception as e:
        daily.say(f"本機網頁產生失敗：{e}")
