# -*- coding: utf-8 -*-
"""
================================================================================
patterns.py — K 線型態偵測、策略回測、目前訊號（停損／停利參考）
================================================================================
給 daily.py 用：
  detect(rows, start)   → 型態標示（三角收斂、多頭／空頭旗形、跳空缺口、晨星、夜星、錘子線）
  backtest(rows)        → 近 3 年幾種規則的回測（年化報酬、勝率、最大回撤），跟買進持有比較
  plan(rows, marks)     → 最新一天的型態訊號、進場確認價、停損、停利、風險報酬比、部位試算
  enrich(doc, rows, full=True) → 把上面三項加到 stocks_<代號>.json 的 doc（patterns、bt、signal）

rows 格式跟 daily.yahoo() 一樣：[[日期, 開, 高, 低, 收, 成交股數], ...]（舊→新）
這裡全部是依固定規則的技術計算，不是買賣建議。

指令：
  python patterns.py --rebuild    重抓自選股 5 年日線（回測用近 3 年），把型態／回測／訊號寫進
                                  既有的 out\\stocks_<代號>.json 與 hot10.json（不動 K 線日期與其他欄位）
  python patterns.py 2330         印出單一股票的偵測結果（測試用）
"""
import json, math, os, sys

FEE = 0.001425      # 券商手續費（買、賣各一次，未打折）
TAX = 0.003         # 證交稅（賣出）
BT_DAYS = 750       # 回測期間：約 3 年交易日
GAP_MIN = 0.005     # 跳空缺口最小幅度 0.5%（太小的缺口不標）


# ------------------------------------------------------------------------------
# 小工具
# ------------------------------------------------------------------------------
def R(x, n=2):
    return None if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else round(x, n)


def sma(a, n):
    out, s = [], 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n:
            s -= a[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(a, n):
    k = 2 / (n + 1); out = []
    for i, x in enumerate(a):
        out.append(x if i == 0 else out[-1] + k * (x - out[-1]))
    return out


def linfit(xs, ys):
    """最小平方法直線 y = a + b x；回傳 (a, b)。"""
    n = len(xs)
    mx = sum(xs) / n; my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


class S:
    """把 rows 拆成各欄序列，並預先算好常用值。"""
    def __init__(self, rows):
        self.d = [r[0] for r in rows]; self.o = [float(r[1]) for r in rows]; self.h = [float(r[2]) for r in rows]
        self.l = [float(r[3]) for r in rows]; self.c = [float(r[4]) for r in rows]; self.v = [float(r[5] or 0) for r in rows]
        self.n = len(rows)
        self.ma20 = sma(self.c, 20); self.ma60 = sma(self.c, 60); self.v20 = sma(self.v, 20)
        self.body = [abs(c - o) for o, c in zip(self.o, self.c)]
        self.rng = [h - l for h, l in zip(self.h, self.l)]
        self.abody = sma(self.body, 10); self.arng = sma(self.rng, 10)

    def down(self, i):
        """i 之前是否處於下跌：前 5 日跌 3% 以上，或收在月線下且前 5 日走低。"""
        if i < 6: return False
        p, q = self.c[i - 1], self.c[i - 6]
        return p < q * 0.97 or (self.ma20[i - 1] is not None and p < self.ma20[i - 1] and p < q)

    def up(self, i):
        if i < 6: return False
        p, q = self.c[i - 1], self.c[i - 6]
        return p > q * 1.03 or (self.ma20[i - 1] is not None and p > self.ma20[i - 1] and p > q)


# ------------------------------------------------------------------------------
# 1. 單根／三根 K 棒型態：錘子線、晨星、夜星
# ------------------------------------------------------------------------------
def hammer_at(s, i):
    """錘子線：下跌後出現，實體小且在上端，下影線 ≥ 實體 2 倍，上影線很短。"""
    rg = s.rng[i]
    if i < 11 or rg <= 0 or not s.down(i): return False
    body = s.body[i]; lo_sh = min(s.o[i], s.c[i]) - s.l[i]; up_sh = s.h[i] - max(s.o[i], s.c[i])
    return (lo_sh >= 2 * max(body, rg * 0.08) and up_sh <= max(body * 0.5, rg * 0.1)
            and min(s.o[i], s.c[i]) >= s.l[i] + rg * 0.6 and rg >= (s.arng[i - 1] or 0) * 0.8)


def mstar_at(s, i):
    """晨星（第 3 根的位置 i）：下跌後一根長黑 → 一根小實體（星）→ 一根紅 K 收過長黑實體一半。"""
    if i < 12: return False
    a, b = i - 2, i - 1
    ba = s.body[a]
    if not (s.c[a] < s.o[a] and ba >= max(s.rng[a] * 0.55, (s.abody[a - 1] or 0) * 1.0) and s.down(a)): return False
    if s.body[b] > ba * 0.35 or max(s.o[b], s.c[b]) > s.c[a] + ba * 0.1: return False
    return s.c[i] > s.o[i] and s.c[i] >= (s.o[a] + s.c[a]) / 2 and s.body[i] >= ba * 0.4


def estar_at(s, i):
    """夜星：上漲後一根長紅 → 一根小實體（星）→ 一根黑 K 收進長紅實體一半以下。"""
    if i < 12: return False
    a, b = i - 2, i - 1
    ba = s.body[a]
    if not (s.c[a] > s.o[a] and ba >= max(s.rng[a] * 0.55, (s.abody[a - 1] or 0) * 1.0) and s.up(a)): return False
    if s.body[b] > ba * 0.35 or min(s.o[b], s.c[b]) < s.c[a] - ba * 0.1: return False
    return s.c[i] < s.o[i] and s.c[i] <= (s.o[a] + s.c[a]) / 2 and s.body[i] >= ba * 0.4


# ------------------------------------------------------------------------------
# 2. 跳空缺口
# ------------------------------------------------------------------------------
def gaps(s, start):
    """向上缺口：今日最低 > 昨日最高；向下缺口：今日最高 < 昨日最低（差距至少 GAP_MIN）。
    回補：之後的 K 棒碰到缺口另一端（向上缺口＝最低價 ≤ 昨日最高）。"""
    out = []
    for i in range(max(1, start), s.n):
        up = s.l[i] > s.h[i - 1] * (1 + GAP_MIN); dn = s.h[i] < s.l[i - 1] * (1 - GAP_MIN)
        if not (up or dn): continue
        y0, y1 = (s.h[i - 1], s.l[i]) if up else (s.h[i], s.l[i - 1])   # y0 < y1
        fill = None
        for j in range(i + 1, s.n):
            if (up and s.l[j] <= y0) or (dn and s.h[j] >= y1):
                fill = j; break
        vr = s.v[i] / s.v20[i - 1] if s.v20[i - 1] else None
        out.append({"i": i, "dir": "up" if up else "down", "y0": y0, "y1": y1, "fill": fill, "vr": vr})
    return out


# ------------------------------------------------------------------------------
# 3. 三角收斂、旗形（用轉折高低點畫趨勢線）
# ------------------------------------------------------------------------------
def pivots(s, k=2):
    ph, pl = [], []
    for j in range(k, s.n - k):
        if s.h[j] == max(s.h[j - k:j + k + 1]): ph.append(j)
        if s.l[j] == min(s.l[j - k:j + k + 1]): pl.append(j)
    return ph, pl


def tri_window(s, a, e, ph, pl):
    """檢查 [a, e] 是否是三角收斂；是的話回傳 dict（上緣、下緣直線與種類）。"""
    H = [j for j in ph if a <= j <= e - 2]; L = [j for j in pl if a <= j <= e - 2]
    if len(H) < 2 or len(L) < 2 or len(H) + len(L) < 5: return None
    ua, ub = linfit(H, [s.h[j] for j in H]); la, lb = linfit(L, [s.l[j] for j in L])
    U = lambda t: ua + ub * t; Lo = lambda t: la + lb * t
    p = sum(s.c[a:e + 1]) / (e - a + 1)
    w0, w1 = U(a) - Lo(a), U(e) - Lo(e)
    if w0 <= 0 or w1 <= 0 or w0 / p < 0.06 or w1 > w0 * 0.6: return None
    flat = 0.0008 * p
    if ub < -flat and lb > flat: kind = "對稱三角"
    elif abs(ub) <= flat and lb > flat: kind = "上升三角"
    elif ub < -flat and abs(lb) <= flat: kind = "下降三角"
    else: return None
    inside = sum(1 for t in range(a, e + 1) if Lo(t) * 0.985 <= s.c[t] <= U(t) * 1.015)
    if inside < (e - a + 1) * 0.9: return None
    # 趨勢線要真的被碰到：至少 2 個高點、2 個低點離線 2% 以內
    if sum(1 for j in H if abs(s.h[j] - U(j)) <= U(j) * 0.02) < 2: return None
    if sum(1 for j in L if abs(s.l[j] - Lo(j)) <= Lo(j) * 0.02) < 2: return None
    return {"a": a, "e": e, "U": (ua, ub), "L": (la, lb), "kind": kind}


def breakout(s, e, U, Lo, limit=20, tol=0.01):
    """e 之後第一根收盤突破上緣（up）或跌破下緣（down）的位置；沒有回傳 (None, None)。"""
    for t in range(e + 1, min(s.n, e + 1 + limit)):
        if s.c[t] > U(t) * (1 + tol): return t, "up"
        if s.c[t] < Lo(t) * (1 - tol): return t, "down"
    return None, None


def triangles(s, start, ph, pl):
    out = []; e = s.n - 1
    while e >= start + 15:
        hit = None
        for ln in range(45, 14, -5):
            a = e - ln + 1
            if a < 0: continue
            hit = tri_window(s, a, e, ph, pl)
            if hit: break
        if not hit:
            e -= 1; continue
        ua, ub = hit["U"]; la, lb = hit["L"]
        U = lambda t, ua=ua, ub=ub: ua + ub * t; Lo = lambda t, la=la, lb=lb: la + lb * t
        bt, bd = breakout(s, e, U, Lo)
        end = bt if bt is not None else min(s.n - 1, e + 20)
        if ub != lb:                                       # 不要畫過兩線交會點
            apex = (la - ua) / (ub - lb)
            if apex > e: end = min(end, int(apex))
        hit.update(bt=bt, bdir=bd, end=end)
        out.append(hit)
        e = hit["a"] - 1
    return out


def flags(s, start):
    """旗形：先有一段急漲（旗竿，≤8 根漲 10% 以上），接著 4~15 根小幅向下或橫向的平行整理，
    回檔不超過旗竿一半。空頭旗形相反。"""
    out = []; p = s.n - 5
    while p >= max(start, 8):
        found = None
        for bull in (True, False):
            best = None
            for q in range(p - 8, p - 2):
                if q < 0: continue
                r = s.c[p] / s.c[q] - 1
                if (bull and r >= 0.10) or (not bull and r <= -0.10):
                    if best is None or abs(r) > abs(best[1]): best = (q, r)
            if not best: continue
            q = best[0]
            if bull and s.h[p] < max(s.h[q:p + 3]) * 0.995: continue      # 旗竿頂要是局部高點
            if not bull and s.l[p] > min(s.l[q:p + 3]) * 1.005: continue
            pole = (s.h[p] - s.l[q]) if bull else (s.h[q] - s.l[p])
            if pole <= 0: continue
            fl = None
            for m in range(15, 3, -1):                                       # 由長到短找最長的整理段
                f0, f1 = p + 1, p + m
                if f1 > s.n - 1: continue
                xs = list(range(f0, f1 + 1))
                ua, ub = linfit(xs, [s.h[t] for t in xs]); la, lb = linfit(xs, [s.l[t] for t in xs])
                px = s.c[p]; flat = 0.004 * px
                if bull and (ub > flat * 0.5 or lb > flat * 0.5): continue   # 多頭旗：向下或橫向
                if not bull and (ub < -flat * 0.5 or lb < -flat * 0.5): continue
                if abs(ub - lb) > max(abs(ub), abs(lb), flat) * 1.2 + flat: continue   # 大致平行
                wid = sum((ua + ub * t) - (la + lb * t) for t in xs) / len(xs)
                if wid <= 0 or wid > pole * 0.5: continue
                if bull and (min(s.l[f0:f1 + 1]) < s.h[p] - pole * 0.5 or max(s.h[f0:f1 + 1]) > s.h[p] * 1.01): continue
                if not bull and (max(s.h[f0:f1 + 1]) > s.l[p] + pole * 0.5 or min(s.l[f0:f1 + 1]) < s.l[p] * 0.99): continue
                U = lambda t, ua=ua, ub=ub: ua + ub * t; Lo = lambda t, la=la, lb=lb: la + lb * t
                if any(not (Lo(t) * 0.98 <= s.c[t] <= U(t) * 1.02) for t in xs): continue
                bt, bd = breakout(s, f1, U, Lo, limit=10, tol=0.005)
                fl = {"bull": bull, "q": q, "p": p, "f0": f0, "f1": f1, "U": (ua, ub), "L": (la, lb), "pole": pole,
                      "bt": bt, "bdir": bd, "end": bt if bt is not None else min(s.n - 1, f1 + 10)}
                break
            if fl: found = fl; break
        if found:
            out.append(found); p = found["q"] - 1
        else:
            p -= 1
    return out


# ------------------------------------------------------------------------------
# 4. 全部型態 → 網頁標示格式
# ------------------------------------------------------------------------------
def detect_raw(s, start=0):
    """回傳內部格式事件清單（含索引），回測與網頁都用這份。"""
    ev = []
    for i in range(max(start, 12), s.n):
        if hammer_at(s, i):
            conf = i + 1 < s.n and s.c[i + 1] > s.h[i]
            ev.append({"t": "hammer", "i": i, "dir": "bull", "low": s.l[i], "high": s.h[i], "conf": conf,
                       "sig": i + 1 if conf else None})
        if mstar_at(s, i):
            ev.append({"t": "mstar", "i": i, "i0": i - 2, "dir": "bull", "low": min(s.l[i - 2:i + 1]), "high": s.h[i], "sig": i})
        if estar_at(s, i):
            ev.append({"t": "estar", "i": i, "i0": i - 2, "dir": "bear", "low": s.l[i], "high": max(s.h[i - 2:i + 1]), "sig": i})
    for g in gaps(s, start):
        ev.append({"t": "gap", "i": g["i"], "dir": "bull" if g["dir"] == "up" else "bear", "y0": g["y0"], "y1": g["y1"],
                   "fill": g["fill"], "vr": g["vr"], "sig": g["i"], "low": s.l[g["i"]], "high": s.h[g["i"]]})
    ph, pl = pivots(s)
    for t in triangles(s, start, ph, pl):
        ev.append({"t": "tri", **t, "i": t["e"], "dir": {"up": "bull", "down": "bear"}.get(t["bdir"], "neu"), "sig": t["bt"]})
    for f in flags(s, start):
        ev.append({"t": "flag", **f, "i": f["f1"], "dir": "bull" if f["bull"] else "bear",
                   "sig": f["bt"] if f["bdir"] == ("up" if f["bull"] else "down") else None})
    return ev


LABEL = {"hammer": "錘子線", "mstar": "晨星", "estar": "夜星"}


def to_marks(s, ev, start):
    """轉成網頁用的格式（用日期，不用索引）；只留圖上顯示範圍內的。"""
    D = s.d; out = []
    for e in ev:
        t = e["t"]
        if t in ("hammer", "mstar", "estar"):
            if e["i"] < start: continue
            m = {"t": t, "d": D[e["i"]], "dir": e["dir"], "label": LABEL[t],
                 "y": R(e["low"] if e["dir"] == "bull" else e["high"])}
            if t != "hammer": m["d0"] = D[e["i0"]]
            if t == "hammer": m["note"] = "隔日收盤站上錘子線高點，已確認" if e["conf"] else ("等隔日收盤站上 %s 確認" % R(e["high"]) if e["i"] == s.n - 1 else "隔日沒有站上高點，未確認")
            elif t == "mstar": m["note"] = "下跌後長黑→星線→紅 K 收過長黑一半，止跌訊號"
            else: m["note"] = "上漲後長紅→星線→黑 K 跌破長紅一半，轉弱訊號"
            out.append(m)
        elif t == "gap":
            if e["i"] < start: continue
            up = e["dir"] == "bull"; fi = e["fill"]
            out.append({"t": "gap", "dir": e["dir"], "label": "向上跳空缺口" if up else "向下跳空缺口",
                        "d0": D[e["i"] - 1], "d": D[e["i"]], "d1": D[fi] if fi is not None else D[-1],
                        "y0": R(e["y0"]), "y1": R(e["y1"]), "filled": fi is not None,
                        "note": ("已回補（%s）" % D[fi][5:].replace("-", "/") if fi is not None else
                                 ("未回補，缺口 %s~%s 是%s" % (R(e["y0"]), R(e["y1"]), "支撐" if up else "壓力")))
                                + ("，跳空當天量 %.1f 倍均量" % e["vr"] if e["vr"] else "")})
        elif t in ("tri", "flag"):
            a = e["a"] if t == "tri" else e["f0"]; end = e["end"]
            if end < start: continue
            ua, ub = e["U"]; la, lb = e["L"]
            if t == "tri":
                st = {"up": "向上突破", "down": "向下跌破"}.get(e["bdir"], "收斂中" if end >= s.n - 1 else "未表態")
                m = {"t": "tri", "kind": e["kind"], "label": e["kind"] + "收斂", "dir": e["dir"]}
            else:
                good = e["bdir"] == ("up" if e["bull"] else "down")
                st = ("突破" if e["bull"] else "跌破") if good else ("失敗" if e["bdir"] else ("整理中" if end >= s.n - 1 else "未表態"))
                m = {"t": "flag", "label": "多頭旗形" if e["bull"] else "空頭旗形", "dir": e["dir"],
                     "pole": [D[e["q"]], R(s.l[e["q"]] if e["bull"] else s.h[e["q"]]), D[e["p"]], R(s.h[e["p"]] if e["bull"] else s.l[e["p"]])]}
            a2 = max(a, start)
            m.update({"d0": D[a2], "d1": D[end], "u": [R(ua + ub * a2), R(ua + ub * end)], "l": [R(la + lb * a2), R(la + lb * end)],
                      "status": st, "bd": D[e["bt"]] if e["bt"] is not None else None, "d": D[e["bt"] if e["bt"] is not None else end],
                      "y": R(s.c[e["bt"]]) if e["bt"] is not None else None})
            if t == "tri":
                w0 = (ua + ub * a) - (la + lb * a)
                m["note"] = "%s，%s%s" % (e["kind"], st, "（%s）" % m["bd"][5:].replace("-", "/") if m["bd"] else "") + \
                            "；%s上緣 %s、下緣 %s；量幅目標約 ±%s" % ("突破當天" if e["bt"] is not None else "最後", R(ua + ub * end), R(la + lb * end), R(w0))
            else:
                m["note"] = "旗竿 %s→%s（%s%%），%s%s" % (m["pole"][1], m["pole"][3], R((m["pole"][3] / m["pole"][1] - 1) * 100, 1), st,
                                                    "（%s）" % m["bd"][5:].replace("-", "/") if m["bd"] else "") + \
                            "；旗竿等幅目標約 %s" % R((s.c[e["bt"]] if e["bt"] is not None else s.c[-1]) + (e["pole"] if e["bull"] else -e["pole"]))
            out.append(m)
    out.sort(key=lambda m: m["d"])
    return out


# ------------------------------------------------------------------------------
# 5. 回測
# ------------------------------------------------------------------------------
def entry_events(s, ev, vol_gap=1.5):
    """多方進場事件（訊號日索引 → 停損價）與空方出場事件（索引集合）。訊號都在收盤後才確認，隔天開盤進出。"""
    bull, bear = {}, set()
    for e in ev:
        sig = e.get("sig")
        if sig is None: continue
        if e["t"] == "gap":
            if e["vr"] is None or e["vr"] < vol_gap: continue                 # 只算放量跳空
            if e["dir"] == "bull": bull.setdefault(sig, e["y0"])               # 停損＝缺口下緣（回補缺口）
            else: bear.add(sig)
        elif e["t"] in ("hammer", "mstar"):
            bull.setdefault(sig, e["low"])
        elif e["t"] == "estar":
            bear.add(sig)
        elif e["t"] == "tri":
            la, lb = e["L"]; ua, ub = e["U"]
            if e["bdir"] == "up": bull.setdefault(sig, ua + ub * sig)          # 停損＝跌回三角內（突破當天的上緣）
            elif e["bdir"] == "down": bear.add(sig)
        elif e["t"] == "flag":
            la, lb = e["L"]
            if e["bull"]: bull.setdefault(sig, la + lb * sig)               # 停損＝跌回旗面下緣
            else: bear.add(sig)
    return bull, bear


def run(s, a, b, want):
    """通用回測引擎：want(i, pos, state) 回傳 'buy'/'sell'/None（在 i 收盤判斷，i+1 開盤成交）。"""
    eq, cash, sh = [], 1.0, 0.0
    trades = []; pos = False; state = {}
    for i in range(a, b + 1):
        if i > a and state.get("act"):                     # 前一天的訊號，今天開盤成交
            act = state.pop("act"); px = s.o[i]
            if act == "buy" and not pos:
                sh = cash * (1 - FEE) / px; cash = 0.0; pos = True; state["entry"] = px; state["ei"] = i
            elif act == "sell" and pos:
                cash = sh * px * (1 - FEE - TAX); sh = 0.0; pos = False
                trades.append(px / state["entry"] * (1 - FEE) * (1 - FEE - TAX) - 1)
        eq.append(cash + sh * s.c[i])
        if i < b:
            act = want(i, pos, state)
            if act: state["act"] = act
    if pos:                                                # 期末仍持有：以最後收盤計（含賣出成本）
        trades.append(s.c[b] / state["entry"] * (1 - FEE) * (1 - FEE - TAX) - 1)
        eq[-1] = sh * s.c[b] * (1 - FEE - TAX)
    return eq, trades


def stats(name, desc, eq, trades, days, held):
    yrs = days / 245
    tot = eq[-1] - 1
    cagr = (eq[-1] ** (1 / yrs) - 1) if eq[-1] > 0 and yrs > 0 else None
    peak, mdd = eq[0], 0.0
    for x in eq:
        peak = max(peak, x); mdd = min(mdd, x / peak - 1)
    wins = [t for t in trades if t > 0]
    return {"name": name, "desc": desc, "cagr": R(cagr * 100 if cagr is not None else None, 1), "total": R(tot * 100, 1),
            "mdd": R(mdd * 100, 1), "trades": len(trades), "win": R(len(wins) / len(trades) * 100, 0) if trades else None,
            "avg": R(sum(trades) / len(trades) * 100, 1) if trades else None, "expo": R(held / days * 100, 0)}


def backtest(rows):
    s = S(rows)
    if s.n < 300: return None
    b = s.n - 1; a = max(61, s.n - BT_DAYS)
    days = b - a + 1
    dif = [x - y for x, y in zip(ema(s.c, 12), ema(s.c, 26))]; mac = ema(dif, 9)
    ev = detect_raw(s, 0)
    bull, bear = entry_events(s, ev)
    ma60 = s.ma60; ma20 = s.ma20
    up60 = lambda i: ma60[i] is not None and ma60[i - 5] is not None and s.c[i] > ma60[i] and ma60[i] >= ma60[i - 5]
    out = []; held = {}

    def go(key, name, desc, want):
        cnt = {"h": 0}
        def w(i, pos, st):
            if pos: cnt["h"] += 1
            return want(i, pos, st)
        eq, tr = run(s, a, b, w)
        r = stats(name, desc, eq, tr, days, cnt["h"]); r["key"] = key; out.append(r)

    go("hold", "買進持有", "期初買進一直抱到最後（比較基準）", lambda i, pos, st: None if pos else "buy")
    go("ma60", "站上季線才持有", "收盤站上季線買進、跌破季線賣出",
       lambda i, pos, st: ("buy" if (not pos and ma60[i] and s.c[i] > ma60[i]) else "sell" if (pos and ma60[i] and s.c[i] < ma60[i]) else None))
    go("macd", "MACD 交叉", "DIF 上穿 MACD 買進、下穿賣出",
       lambda i, pos, st: ("buy" if (not pos and dif[i] > mac[i] and dif[i - 1] <= mac[i - 1]) else "sell" if (pos and dif[i] < mac[i] and dif[i - 1] >= mac[i - 1]) else None))

    def pat(filt, trail):
        def want(i, pos, st):
            if not pos:
                if i in bull and (not filt or up60(i)):
                    stop = bull[i]
                    if stop >= s.c[i]: stop = min(s.l[max(0, i - 2):i + 1])
                    st["stop"] = stop; st["risk"] = s.c[i] - stop; st["si"] = i; st["hi"] = s.c[i]
                    return "buy"
                return None
            st["hi"] = max(st.get("hi", 0), s.c[i])
            if s.c[i] < st["stop"] or i in bear: return "sell"
            if trail:                                      # 讓獲利奔跑：漲過 1R 後，收盤跌破月線才出場
                if st["hi"] >= st.get("entry", s.c[i]) + st["risk"] and ma20[i] and s.c[i] < ma20[i]: return "sell"
                if i - st["si"] >= 60 and ma20[i] and s.c[i] < ma20[i]: return "sell"
            else:
                if s.c[i] >= st.get("entry", s.c[i]) + 2 * st["risk"]: return "sell"   # 停利 2R
                if i - st["si"] >= 20: return "sell"                                  # 20 天沒表現就出場
            return None
        return want

    go("pat", "型態做多", "錘子線（確認）、晨星、放量向上缺口、三角／旗形向上突破進場；停損＝型態低點，停利 2 倍風險或 20 天出場；夜星、放量向下缺口、跌破出場",
       pat(False, False))
    go("pat60", "型態＋季線濾網", "同上，但只在收盤站上「上揚的季線」時才進場",
       pat(True, False))
    go("pat60t", "型態＋季線＋移動停利", "季線濾網進場；停損＝型態低點；漲過 1 倍風險後改成收盤跌破月線才出場（讓獲利奔跑）",
       pat(True, True))
    go("ma60macd", "季線上的 MACD 交叉", "收盤在季線上且 DIF 上穿 MACD 買進；DIF 下穿或跌破季線賣出",
       lambda i, pos, st: ("buy" if (not pos and ma60[i] and s.c[i] > ma60[i] and dif[i] > mac[i] and dif[i - 1] <= mac[i - 1])
                           else "sell" if (pos and ((dif[i] < mac[i] and dif[i - 1] >= mac[i - 1]) or (ma60[i] and s.c[i] < ma60[i]))) else None))

    base = out[0]
    rules = [r for r in out if r["cagr"] is not None]   # 含買進持有：規則都輸給買進持有時，★ 就標在買進持有
    best = max(rules, key=lambda r: (r["cagr"], -abs(r["mdd"] or 0))) if rules else None
    tips = []
    by = {r["key"]: r for r in out}
    if by["pat"]["cagr"] is not None and by["pat60"]["cagr"] is not None:
        d1 = by["pat60"]["cagr"] - by["pat"]["cagr"]
        tips.append("加季線濾網：型態策略年化 %s%% → %s%%（%s），最大回撤 %s%% → %s%%" % (
            by["pat"]["cagr"], by["pat60"]["cagr"], "提高 %.1f 個百分點" % d1 if d1 > 0 else "降低 %.1f 個百分點" % -d1,
            by["pat"]["mdd"], by["pat60"]["mdd"]))
    if by["pat60"]["cagr"] is not None and by["pat60t"]["cagr"] is not None:
        d2 = by["pat60t"]["cagr"] - by["pat60"]["cagr"]
        tips.append("固定 2R 停利改成移動停利（跌破月線才出場）：年化 %s%% → %s%%（%s）" % (
            by["pat60"]["cagr"], by["pat60t"]["cagr"], "提高 %.1f 個百分點" % d2 if d2 > 0 else "降低 %.1f 個百分點" % -d2))
    if best:
        if best["key"] == "hold":
            tips.append("近 3 年這檔沒有規則贏過買進持有（年化 %s%%，最大回撤 %s%%）；規則的好處主要在降低回撤" % (base["cagr"], base["mdd"]))
        else:
            tips.append("近 3 年這檔年化最高的規則是「%s」%s%%，買進持有 %s%%；最大回撤 %s%% vs %s%%" % (
                best["name"], best["cagr"], base["cagr"], best["mdd"], base["mdd"]))
    few = [r["name"] for r in out[1:] if r["trades"] < 5]
    if few: tips.append("交易次數少於 5 次的規則（%s）樣本太少，數字參考性低" % "、".join(few))
    return {"from": s.d[a], "to": s.d[b], "days": days, "cost": "手續費 0.1425%×2＋證交稅 0.3%，訊號收盤確認、隔日開盤成交",
            "rows": out, "best": best["key"] if best else None, "tips": tips}


# ------------------------------------------------------------------------------
# 6. 目前訊號、停損停利參考
# ------------------------------------------------------------------------------
def plan(s, ev, levels=None):
    n = s.n; L = n - 1; c = s.c[L]
    recent = [e for e in ev if (e.get("sig") is not None and e["sig"] >= L - 2) or
              (e["t"] in ("hammer", "mstar", "estar", "gap") and e["i"] >= L - 2) or
              (e["t"] in ("tri", "flag") and e["end"] >= L and e.get("bt") is None)]
    trend_up = s.ma60[L] is not None and c > s.ma60[L] and s.ma60[L] >= (s.ma60[L - 5] or s.ma60[L])
    basis, bull, bear = [], [], []
    for e in recent:
        t = e["t"]; nm = {"hammer": "錘子線", "mstar": "晨星", "estar": "夜星", "gap": "跳空缺口", "tri": "三角收斂", "flag": "旗形"}[t]
        if t == "hammer":
            if e["conf"]: bull.append((e, "錘子線已確認（%s）" % s.d[e["sig"]][5:].replace("-", "/"), e["low"], None))
            elif e["i"] == L: basis.append("錘子線（%s）待確認：明天收盤站上 %s 才算數" % (s.d[e["i"]][5:].replace("-", "/"), R(e["high"])))
        elif t == "mstar": bull.append((e, "晨星（%s）" % s.d[e["i"]][5:].replace("-", "/"), e["low"], None))
        elif t == "estar": bear.append("夜星（%s）" % s.d[e["i"]][5:].replace("-", "/"))
        elif t == "gap":
            if e["dir"] == "bull" and e["fill"] is None and (e["vr"] or 0) < 1.5:
                basis.append("向上跳空（%s）但量只有 %.1f 倍均量，回測規則不算進場訊號；缺口 %s~%s 為支撐" % (s.d[e["i"]][5:].replace("-", "/"), e["vr"] or 0, R(e["y0"]), R(e["y1"])))
            elif e["dir"] == "bull" and e["fill"] is None:
                bull.append((e, "向上跳空（%s，量 %.1f 倍）" % (s.d[e["i"]][5:].replace("-", "/"), e["vr"] or 0), e["y0"], None))
            elif e["dir"] == "bear" and e["fill"] is None: bear.append("向下跳空（%s）未回補" % s.d[e["i"]][5:].replace("-", "/"))
        elif t == "tri":
            ua, ub = e["U"]; la, lb = e["L"]; w0 = (ua + ub * e["a"]) - (la + lb * e["a"])
            if e.get("bt") is None:
                basis.append("%s收斂中：上緣 %s、下緣 %s，等收盤突破或跌破再表態" % (e["kind"], R(ua + ub * L), R(la + lb * L)))
            elif e["bdir"] == "up": bull.append((e, "%s向上突破（%s）" % (e["kind"], s.d[e["bt"]][5:].replace("-", "/")), ua + ub * e["bt"], s.c[e["bt"]] + w0))
            else: bear.append("%s向下跌破（%s）" % (e["kind"], s.d[e["bt"]][5:].replace("-", "/")))
        elif t == "flag":
            la, lb = e["L"]; ua, ub = e["U"]
            if e.get("bt") is None:
                basis.append("%s整理中：上緣 %s、下緣 %s" % ("多頭旗形" if e["bull"] else "空頭旗形", R(ua + ub * L), R(la + lb * L)))
            elif e["bull"] and e["bdir"] == "up": bull.append((e, "多頭旗形突破（%s）" % s.d[e["bt"]][5:].replace("-", "/"), la + lb * e["bt"], s.c[e["bt"]] + e["pole"]))
            elif (not e["bull"]) and e["bdir"] == "down": bear.append("空頭旗形跌破（%s）" % s.d[e["bt"]][5:].replace("-", "/"))
    lo10 = min(s.l[L - 9:L + 1]); ma20 = s.ma20[L]
    hold_stop = max(lo10, ma20) if ma20 and ma20 < c else lo10
    res = {"date": s.d[L], "close": R(c), "trend": "季線上且季線上揚" if trend_up else ("季線上但季線下彎" if s.ma60[L] and c > s.ma60[L] else "季線下"),
           "bull": [b[1] for b in bull], "bear": bear, "watch": basis,
           "hold_stop": R(hold_stop), "hold_note": "持有者防守參考：近 10 日最低 %s、月線 %s，取兩者中較高且低於收盤者" % (R(lo10), R(ma20))}
    if bull:
        e, txt, stop, tgt = bull[-1]
        if stop is None or stop >= c: stop = min(s.l[L - 2:L + 1])
        risk = c - stop
        hi60 = max(s.h[max(0, L - 60):L + 1])
        t1 = c + 2 * risk
        t2 = tgt if tgt and tgt > c else (hi60 if hi60 > c else None)
        res.update({"signal": "多方型態", "stop": R(stop), "risk_pct": R(risk / c * 100, 1), "t1": R(t1), "t2": R(t2),
                    "rr2": R((t2 - c) / risk, 1) if t2 and risk > 0 else None,
                    "shares": min(int(10000 / risk), int(1000000 / c)) if risk > 0 else None,   # 100 萬資金、單筆風險 1%，最多全部資金
                    "note": "以 %s 收盤計：停損 %s（風險 %.1f%%），第一目標 2 倍風險 %s%s" % (
                        R(c), R(stop), risk / c * 100, R(t1), "，第二目標 %s" % R(t2) if t2 else "")})
        if not trend_up: res["warn"] = "目前在季線下或季線下彎，回測顯示這種位置的型態訊號勝率通常較低"
        ng = sum(1 for e in ev if e["t"] == "gap" and e["dir"] == "bull" and e["i"] >= L - 4)
        if ng >= 3:
            res["warn"] = (res.get("warn", "") + "；" if res.get("warn") else "") + \
                          "近 5 天已連續 %d 個向上缺口，急漲後的缺口可能是竭盡缺口，停損貼近、容易被洗出場" % ng
    elif bear:
        res.update({"signal": "空方型態", "note": "近 3 天出現轉弱型態；持有者可參考防守價 %s" % R(hold_stop)})
    else:
        res.update({"signal": "無明確型態", "note": "近 3 天沒有新的進場型態；持有者防守參考 %s" % R(hold_stop)})
    return res


# ------------------------------------------------------------------------------
# 7. 給 daily.py 用
# ------------------------------------------------------------------------------
def enrich(doc, rows, full=True):
    """doc = chart_doc() 的結果；rows = 同一檔的全部日 K（含圖上顯示之前的歷史）。
    full=True 時也做回測與目前訊號（自選股用）；買賣超個股只做型態標示。"""
    try:
        s = S(rows)
        start = s.d.index(doc["d"][0]) if doc.get("d") and doc["d"][0] in s.d else max(0, s.n - len(doc.get("d", [])))
        ev = detect_raw(s, max(0, start - 60))          # 往前多看 60 根，避免圖上第一段的型態被切掉
        doc["patterns"] = to_marks(s, ev, start)
        if full:
            doc["signal"] = plan(s, ev)
            doc["bt"] = backtest(rows)
    except Exception as e:                               # 型態偵測失敗不影響 K 線本身
        doc["patterns_error"] = str(e)
    return doc


def _cut(rows, last):
    return [r for r in rows if r[0] <= last]


def rebuild():
    """重抓自選股與買賣超個股的日線，把 patterns／bt／signal 補進現有輸出檔（不改 K 線日期）。"""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import daily
    log = []
    for code, (name, mkt) in daily.load_watch().items():
        p = os.path.join(daily.OUT, f"stocks_{code}.json")
        if not os.path.exists(p): continue
        doc = json.load(open(p, encoding="utf-8"))
        sym, rows = daily.yahoo(code, rng="5y")
        rows = _cut(rows, doc["d"][-1])
        if not rows: log.append(f"{code} 抓不到日線"); continue
        enrich(doc, rows)
        json.dump(doc, open(p, "w", encoding="utf-8"), ensure_ascii=False)
        bt = doc.get("bt") or {}
        log.append(f"{code} {name}：型態 {len(doc.get('patterns', []))} 個，訊號 {doc.get('signal', {}).get('signal')}，回測 {bt.get('from')}~{bt.get('to')}")
    hp = os.path.join(daily.OUT, "hot10.json")
    if os.path.exists(hp):
        h = json.load(open(hp, encoding="utf-8"))
        for it in h.get("items", []):
            sym, rows = daily.yahoo(it["code"])
            rows = _cut(rows, it["d"][-1]) if rows else rows
            if rows: enrich(it, rows, full=False)
        json.dump(h, open(hp, "w", encoding="utf-8"), ensure_ascii=False)
        log.append(f"hot10：{len(h.get('items', []))} 檔加上型態標示")
    return log


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--rebuild":
        for x in rebuild(): print(x)
    elif len(sys.argv) > 1:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import daily
        sym, rows = daily.yahoo(sys.argv[1], rng="5y")
        s = S(rows); ev = detect_raw(s, 0)
        print(json.dumps(to_marks(s, ev, max(0, s.n - 130)), ensure_ascii=False, indent=1))
        print(json.dumps(plan(s, ev), ensure_ascii=False, indent=1))
        print(json.dumps(backtest(rows), ensure_ascii=False, indent=1))
