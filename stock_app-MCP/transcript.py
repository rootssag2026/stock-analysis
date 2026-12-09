# -*- coding: utf-8 -*-
"""
================================================================================
 stock_app-MCP / transcript.py  —  分析師節目「影片轉文字」
================================================================================
做什麼：
  依「系統日期」找到分析師當天（及最近幾天還沒轉過）的 YouTube 節目，下載字幕，
  轉成逐字稿文字檔，給分析師觀點做「文字重點整理 → 分析」。

  1. 字幕優先：用 yt-dlp 下載 YouTube 字幕（上傳字幕或自動字幕，繁中優先：zh-Hant → zh-TW → zh）。
     遇到 429（YouTube 限流）會等一下再試；仍失敗改抓簡中字幕再轉繁體。
  2. 沒有任何字幕時：下載音訊，用 faster-whisper 在本機做語音辨識（第一次會自動安裝，約 1GB）。
  3. 存成 out\\transcripts\\<分析師>_<日期>_<影片ID>.txt（每分鐘一段，段首有 [mm:ss] 時間）。
     已經轉過的影片不會重抓。

需要：yt-dlp（pip install yt-dlp；第一次執行會自動安裝）。
================================================================================
"""
import os, re, sys, json, time, glob, subprocess

import daily

OUT = daily.OUT
TDIR = os.path.join(OUT, "transcripts")
NOWIN = 0x08000000 if os.name == "nt" else 0          # 背景執行時不要跳出黑色視窗
LANGS = ["zh-Hant", "zh-TW", "zh"]                    # 字幕語言優先順序（繁中優先）
_installed = set()


def _pip(*pkgs):
    """缺套件時自動安裝（每個套件只試一次）。"""
    key = " ".join(pkgs)
    if key in _installed:
        return
    _installed.add(key)
    daily.say(f"  安裝 {key}…")
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-U", *pkgs],
                   creationflags=NOWIN, capture_output=True)


def _ytdlp(args, timeout=180):
    """執行 yt-dlp，回傳 (成功與否, 輸出文字)。"""
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        _pip("yt-dlp")
    p = subprocess.run([sys.executable, "-m", "yt_dlp", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, creationflags=NOWIN)
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def vtt_to_lines(path):
    """把 .vtt 字幕轉成 [(秒數, 文字)]，去掉格式標籤與自動字幕常見的重複句。"""
    lines, last = [], None
    cur = None
    for raw in open(path, encoding="utf-8", errors="replace").read().splitlines():
        m = re.match(r"(\d+):(\d{2}):(\d{2})\.\d+\s+-->", raw) or re.match(r"(\d{2}):(\d{2})\.\d+\s+-->", raw)
        if m:
            g = [int(x) for x in m.groups()]
            cur = g[0] * 3600 + g[1] * 60 + g[2] if len(g) == 3 else g[0] * 60 + g[1]
            continue
        t = re.sub(r"<[^>]+>", "", raw).strip()
        if not t or cur is None or t.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")) or re.match(r"^\d+$", t):
            continue
        if t == last:                                   # 自動字幕會重複前一句
            continue
        lines.append((cur, t))
        last = t
    return lines


def to_traditional(text):
    """簡體轉繁體（台灣用語）。需要 opencc-python-reimplemented，沒有就自動安裝。"""
    try:
        from opencc import OpenCC
    except ImportError:
        _pip("opencc-python-reimplemented")
        try:
            from opencc import OpenCC
        except ImportError:
            return text
    return OpenCC("s2twp").convert(text)


def caption_plan(vid):
    """查這支影片有哪些字幕，決定要抓哪一條。回傳 (語言代號, 是否上傳字幕, 說明)；不可靠時語言代號為 None。
    規則：
      1. 上傳字幕（subtitles）有中文 → 最準，直接用。
      2. 自動字幕的「原始辨識語言」（xx-orig）是中文 → 用它。
      3. 原始辨識語言不是中文（例如 YouTube 把國語誤判成英文，中文字幕其實是英文再翻譯回來的）
         → 名稱、數字都會錯，不用，改走語音辨識。"""
    for attempt in range(3):
        ok, out = _ytdlp(["-J", "--skip-download", "--no-warnings", f"https://www.youtube.com/watch?v={vid}"])
        try:
            j = json.loads(out[out.index("{"):])
            break
        except Exception:
            if "429" in out:
                time.sleep(20 * (attempt + 1))
                continue
            return None, False, "讀不到影片資訊"
    else:
        return None, False, "YouTube 限流"
    manual = j.get("subtitles") or {}
    autos = j.get("automatic_captions") or {}
    for lang in ("zh-Hant", "zh-TW", "zh", "zh-HK", "zh-Hans", "zh-CN"):
        if lang in manual:
            return lang, True, "上傳字幕"
    orig = [k for k in autos if k.endswith("-orig")]
    if orig:
        if orig[0].startswith("zh"):
            return orig[0], False, "自動字幕"
        return None, False, f"YouTube 自動字幕的原始辨識語言是 {orig[0][:-5]}（中文字幕是翻譯的，不準）"
    if "zh" in autos:
        return "zh", False, "自動字幕"
    return None, False, "沒有中文字幕"


def fetch_subs(vid, tmp):
    """依 caption_plan 下載字幕，回傳 (lines, 來源說明)；不可靠或沒有字幕回傳 (None, 原因)。"""
    lang, manual, why = caption_plan(vid)
    if not lang:
        return None, why
    url = f"https://www.youtube.com/watch?v={vid}"
    for attempt in range(3):
        for f in glob.glob(os.path.join(tmp, f"{vid}.*.vtt")):
            os.remove(f)
        ok, log = _ytdlp(["--skip-download", "--write-subs" if manual else "--write-auto-subs", "--sub-langs", lang,
                          "--sub-format", "vtt", "--no-warnings", "-o", os.path.join(tmp, "%(id)s.%(ext)s"), url])
        files = glob.glob(os.path.join(tmp, f"{vid}.*.vtt"))
        if files:
            lines = vtt_to_lines(files[0])
            for f in files:
                os.remove(f)
            if lang.endswith(("Hans", "CN")) or lang.startswith("zh-orig"):
                lines = [(sec, to_traditional(t)) for sec, t in lines]
            if lines:
                return lines, f"YouTube {why}（{lang}）"
        if "429" in log:                                # 被限流：等一下再試
            time.sleep(20 * (attempt + 1))
            continue
        break
    return None, "字幕下載失敗"


WHISPER_MODEL = "large-v3-turbo"                      # 語音辨識模型：large-v3-turbo 準確又比 large 快（電腦上已有快取）；不行時退回 medium


def decode_audio(path):
    """用 PyAV 把音檔解碼成 16kHz 單聲道 float32（faster-whisper 需要的格式）。"""
    import av
    import numpy as np
    chunks = []
    res = av.AudioResampler(format="s16", layout="mono", rate=16000)
    with av.open(path) as c:
        for frame in c.decode(audio=0):
            for f in res.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
    for f in res.resample(None):                        # 把緩衝區剩下的也取出來
        chunks.append(f.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def speech_to_text(vid, tmp, hint=""):
    """沒有可靠字幕時：下載音訊並用 faster-whisper 在本機語音辨識。
    hint＝提示詞（例如節目標題、常提到的股名），能讓股名辨識更準。回傳 (lines, 來源說明)。"""
    ok, log = _ytdlp(["-f", "bestaudio[ext=m4a]/bestaudio", "--no-warnings", "-o", os.path.join(tmp, "%(id)s.audio.%(ext)s"),
                      f"https://www.youtube.com/watch?v={vid}"], timeout=900)
    files = glob.glob(os.path.join(tmp, f"{vid}.audio.*"))
    if not files:
        return None, "音訊下載失敗"
    try:
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            _pip("faster-whisper")
            from faster_whisper import WhisperModel
        try:
            model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
            used = WHISPER_MODEL
        except Exception:
            model, used = WhisperModel("medium", device="cpu", compute_type="int8"), "medium"
        audio = decode_audio(files[0])                  # 自己解碼成 16kHz 單聲道（避開 faster-whisper 與新版 PyAV 不相容）
        segs, _ = model.transcribe(audio, language="zh", vad_filter=True, beam_size=5,
                                   initial_prompt=("以下是台灣股市分析節目的繁體中文逐字稿，會提到台股個股名稱與代號。" + hint)[:400])
        lines = [(int(s.start), to_traditional(s.text.strip())) for s in segs if s.text.strip()]
        return (lines or None), f"本機語音辨識（faster-whisper {used}）"
    except Exception as e:
        return None, f"語音辨識失敗：{e}"
    finally:
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass


def fmt(sec):
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


def transcribe(aid, ep, hint=""):
    """把一集節目轉成逐字稿檔。已經有檔案就直接用。回傳 {file, source, chars, text} 或 {error}。"""
    os.makedirs(TDIR, exist_ok=True)
    name = f"{aid}_{ep['date']}_{ep['id']}.txt"
    path = os.path.join(TDIR, name)
    if os.path.exists(path):
        txt = open(path, encoding="utf-8").read()
        src = re.search(r"^來源：(.+)$", txt, re.M)
        body = txt.split("\n\n", 1)[-1]
        return {"file": "transcripts/" + name, "source": src.group(1) if src else "", "chars": len(re.sub(r"\s|\[[\d:]+\]", "", body)), "text": body}
    tmp = os.path.join(TDIR, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    lines, src = fetch_subs(ep["id"], tmp)
    why = src
    if not lines:
        daily.say(f"    {why} → 改用本機語音辨識（約需影片長度的 0.5~1 倍時間）")
        lines, src = speech_to_text(ep["id"], tmp, hint=ep.get("title", "") + "。" + hint)
        if lines:
            src = f"{src}；{why}"
    if not lines:
        return {"error": src}
    # 每 60 秒一段，段首標時間，方便對照影片
    paras, start, buf = [], lines[0][0], []
    for sec, t in lines:
        if buf and sec - start >= 60:
            paras.append(f"[{fmt(start)}] " + "，".join(buf))
            start, buf = sec, []
        buf.append(t)
    if buf:
        paras.append(f"[{fmt(start)}] " + "，".join(buf))
    body = "\n".join(paras)
    head = f"節目：{ep['title']}\n日期：{ep['date']} {ep.get('time', '')}\n網址：{ep['url']}\n來源：{src}"
    open(path, "w", encoding="utf-8").write(head + "\n\n" + body + "\n")
    return {"file": "transcripts/" + name, "source": src, "chars": len(re.sub(r"\s|\[[\d:]+\]", "", body)), "text": body}


def prune(days=30):
    """刪除 30 天以前的逐字稿，避免越積越多。"""
    cut = time.time() - days * 86400
    for f in glob.glob(os.path.join(TDIR, "*.txt")):
        if os.path.getmtime(f) < cut:
            os.remove(f)


if __name__ == "__main__":
    # 測試：python transcript.py <影片ID>
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    vid = sys.argv[1] if len(sys.argv) > 1 else "fxh1yXcjANo"
    r = transcribe("test", {"id": vid, "date": "test", "title": vid, "url": f"https://www.youtube.com/watch?v={vid}"})
    print(r.get("source") or r.get("error"), r.get("chars"))
    print((r.get("text") or "")[:600])
