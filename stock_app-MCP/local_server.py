# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / local_server.py  —  本機網頁的小型服務（讓本機網頁也能編輯自選股）
================================================================================
為什麼需要它？
  直接雙擊 out\\台股盤後K線.html 開的是「檔案」，瀏覽器不允許網頁改電腦上的檔案，
  所以本機網頁原本只能看、不能存。桌面程式按「開啟本機K線」時會先啟動這支程式，
  改用 http://127.0.0.1:8765/ 開網頁，網頁就能透過它：
    GET  /                 → 本機K線網頁（out\\台股盤後K線.html）
    GET  /<檔名>           → out 資料夾裡的檔案（例如 plotly.min.js）
    GET  /api/ping         → 確認服務在跑
    GET  /api/status       → 上次更新時間、是否正在更新
    POST /api/watchlist    → 儲存自選股清單與頁籤名稱（watchlist.json、view_settings.json），並重產網頁
    POST /api/update       → 依時間在背景執行 daily.py（盤中＝即時、14:00 後＝盤後；休市日先回覆「不用更新」）
    POST /api/mode         → 現在按「立即更新」該做什麼（closed／intraday／after）

安全：只聽 127.0.0.1（本機），別台電腦連不進來；只開放 out 資料夾的檔案。
沒人使用 3 小時會自動結束；已經在跑時再啟動會直接結束（不會重複開）。
只用 Python 標準函式庫。
================================================================================
"""
import json, os, sys, time, threading, subprocess, datetime as dt
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
import daily  # noqa: E402

PORT = 8765
OUT = daily.OUT
VIEW = "台股盤後K線.html"
IDLE_LIMIT = 3 * 3600            # 閒置 3 小時自動結束
_last = time.time()               # 最後一次有人連線的時間
_job = {"proc": None, "started": None, "log": None}   # 背景更新的執行狀態

TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
         ".json": "application/json; charset=utf-8", ".png": "image/png", ".ico": "image/x-icon", ".css": "text/css"}


def now_iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def status():
    """上次更新時間（status.json）＋是否正在更新。"""
    st = {}
    p = os.path.join(OUT, "status.json")
    if os.path.exists(p):
        try:
            st = json.load(open(p, encoding="utf-8"))
        except Exception:
            pass
    pr = _job["proc"]
    running = bool(pr and pr.poll() is None)
    return {"updated": st.get("updated"), "running": running, "started": _job["started"],
            "exit": None if (running or not pr) else pr.returncode}


def save_watchlist(body):
    """網頁送來 {title, stocks:[{code,name,market,cost?,qty?}]} → 寫 watchlist.json、view_settings.json 與 holdings.json（持股成本）。"""
    stocks = [s for s in body.get("stocks", []) if str(s.get("code", "")).isdigit()][:10]
    if not stocks:
        raise ValueError("至少要有 1 檔股票")
    daily.save_watch({str(s["code"]): [s.get("name", ""), s.get("market", "")] for s in stocks})
    # 本機網頁一定會送每檔的成本欄位（空白就是不記），所以沒帶 cost 的股票視為清除成本
    daily.save_holdings_from([{**x, "cost": x.get("cost")} for x in stocks], keep_missing=False)
    st = daily.load_settings()
    st["title"] = (str(body.get("title") or "").strip() or st["title"])[:20]
    st["updated"] = now_iso()          # 雲端排程用這個時間判斷「本機還是雲端」的清單比較新
    st["updated_by"] = "local"
    daily.save_settings(st)
    import build_view
    build_view.build()                 # 重產網頁：頁籤名稱與新股票立刻出現
    return {"ok": True, "title": st["title"], "count": len(stocks), "updated": st["updated"]}


def start_update(body=None):
    """依現在時間決定要做什麼，再在背景跑 daily.py；已經在跑就不重複啟動。
    body.mode 沒給：依時間自動判斷；休市日回傳 closed（網頁提示不用更新），
    使用者再按一次（force＝True）就只更新分析師觀點。"""
    body = body or {}
    pr = _job["proc"]
    if pr and pr.poll() is None:
        return {"ok": True, "already": True}
    um = daily.update_mode()
    mode = body.get("mode") or um["mode"]
    if mode == "closed" and not body.get("force"):
        return {"ok": True, "closed": True, "label": um["label"]}
    logs = os.path.join(BASE, "logs")
    os.makedirs(logs, exist_ok=True)
    lp = os.path.join(logs, "run_" + dt.datetime.now().strftime("%Y%m%d_%H%M") + "_web.log")
    f = open(lp, "w", encoding="utf-8")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONWARNINGS="ignore")
    flags = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW：不跳黑色視窗
    _job["proc"] = subprocess.Popen([sys.executable, "-W", "ignore", os.path.join(BASE, "daily.py"), "--mode", mode], cwd=BASE,
                                    stdout=f, stderr=subprocess.STDOUT, env=env, creationflags=flags)
    _job["started"] = now_iso()
    _job["log"] = lp
    _job["mode"] = mode
    labels = {"intraday": um["label"] if um["mode"] == "intraday" else "盤中即時", "closed": "休市日：只更新分析師觀點"}
    return {"ok": True, "started": _job["started"], "mode": mode, "label": labels.get(mode, um["label"])}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):          # 不在主控台印每個請求
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        global _last
        _last = time.time()
        path = unquote(urlparse(self.path).path)
        if path == "/api/ping":
            return self._send(200, {"ok": True, "app": "stock_app-MCP"})
        if path == "/api/status":
            return self._send(200, status())
        name = VIEW if path in ("/", "") else path.lstrip("/")
        full = os.path.abspath(os.path.join(OUT, name))
        if not full.startswith(os.path.abspath(OUT) + os.sep) or not os.path.isfile(full):
            return self._send(404, {"error": "找不到檔案"})
        with open(full, "rb") as fh:
            data = fh.read()
        self._send(200, data, TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream"))

    def do_POST(self):
        global _last
        _last = time.time()
        # 只接受本機網頁送來的請求（擋掉其他網站偷送表單）
        origin = self.headers.get("Origin", "")
        if origin and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
            return self._send(403, {"error": "不允許的來源"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            path = urlparse(self.path).path
            if path == "/api/watchlist":
                return self._send(200, save_watchlist(body))
            if path == "/api/update":
                return self._send(200, start_update(body))
            if path == "/api/mode":
                return self._send(200, daily.update_mode())
            return self._send(404, {"error": "沒有這個功能"})
        except Exception as e:
            return self._send(400, {"error": str(e)})


def watchdog(srv):
    """閒置超過 IDLE_LIMIT 且沒有在更新 → 關閉服務。"""
    while True:
        time.sleep(60)
        if time.time() - _last > IDLE_LIMIT and not status()["running"]:
            srv.shutdown()
            return


def main():
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    except OSError:
        print("本機服務已經在執行")       # 埠已被占用＝已經開著，直接結束
        return
    threading.Thread(target=watchdog, args=(srv,), daemon=True).start()
    print(f"本機服務啟動：http://127.0.0.1:{PORT}/")
    srv.serve_forever()


if __name__ == "__main__":
    main()
