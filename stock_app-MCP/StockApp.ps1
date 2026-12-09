<#
================================================================================
 台股盤後K線 — 桌面程式 / 排程啟動器（stock_app-MCP）
================================================================================
這支程式做什麼？
  1. 桌面捷徑「台股盤後K線」：開一個小視窗，可以按
       立即更新     → 執行 daily.py，抓今天的盤後資料（約 1~2 分鐘），完成後用 Chrome 開本機K線
       開啟本機K線  → 啟動本機服務後開 http://127.0.0.1:8765/（可編輯自選股；不用網路）
       開啟雲端網頁 → 開 Claude 上的雲端版
  2. Windows 排程「\StockApp\台股早盤大盤」（每天 07:00）：-Mode Morning，在背景更新大盤走勢
     （台灣指數、美股行情、焦點快訊），不跳視窗。沒跑到的話，打開桌面程式時會問你要不要現在更新。
  3. Windows 排程「\StockApp\台股盤後K線」（平日 18:00）與開機時的「啟動」資料夾捷徑：
       資料已是最新 → 什麼都不做
       剛好 18:00   → 直接開始更新
       錯過了（例如 18:00 沒開機）→ 先跳視窗問「要現在執行嗎？」

參數：
  -Mode Gui      桌面捷徑用（預設）
  -Mode Auto     18:00 排程／開機用（盤後 K 線）
  -Mode Morning  07:00 排程用（大盤走勢，背景執行）

注意：本檔必須存成「UTF-8 with BOM」，Windows PowerShell 5.1 才看得懂中文。
================================================================================
#>
param([ValidateSet('Gui','Auto','Morning')][string]$Mode = 'Gui')

# ---------- 路徑設定（換電腦或換 Python 版本時改這裡） ----------
$App   = 'C:\mcp\stock_app-MCP'                                         # 程式所在資料夾
$Out   = Join-Path $env:USERPROFILE 'StockDaily\out'                    # 資料與本機網頁輸出位置
$Py    = 'C:\Users\095002\AppData\Local\Programs\Python\Python313\python.exe'
$View  = Join-Path $Out '台股盤後K線.html'                              # 本機網頁
$Cloud = $env:STOCK_APP_CLOUD_URL            # 雲端網頁
$Logs  = Join-Path $App 'logs'                                          # 每次執行的紀錄 run_YYYYMMDD_HHmm.log
New-Item -ItemType Directory -Force $Out, $Logs | Out-Null

Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

# ---------- Morning 模式：07:00 在背景更新大盤，不開視窗 ----------
if ($Mode -eq 'Morning') {
    $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONWARNINGS = 'ignore'
    $log = Join-Path $Logs ("market_" + (Get-Date -Format 'yyyyMMdd_HHmm') + '.log')
    Start-Process -FilePath $Py -ArgumentList "-W ignore `"$App\market.py`"" -WorkingDirectory $App `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err" -WindowStyle Hidden -Wait
    exit
}

# ---------- 防止重複執行 ----------
# 同一時間只允許一個執行個體（排程、開機檢查、手動按鈕不會重複跑）
$mutex = New-Object System.Threading.Mutex($false, 'Local\StockAppDaily')
if (-not $mutex.WaitOne(0)) {
    if ($Mode -eq 'Gui') { [System.Windows.Forms.MessageBox]::Show('台股盤後K線正在更新中，請稍候。', '台股盤後K線') | Out-Null }
    exit
}

# ---------- 小工具 ----------
# 讀 status.json 的 updated 欄位，得到上次成功更新的時間
function Get-LastUpdate {
    $s = Join-Path $Out 'status.json'
    if (-not (Test-Path $s)) { return $null }
    try { [datetime]::ParseExact((Get-Content $s -Raw -Encoding UTF8 | ConvertFrom-Json).updated, 'yyyy-MM-dd HH:mm', $null) } catch { $null }
}
# 證交所休市日（daily.py 會存成 out\holidays_<年>.json）→ 判斷某天台股有沒有開市
function Test-MarketDay([datetime]$d) {
    if ($d.DayOfWeek -eq 'Saturday' -or $d.DayOfWeek -eq 'Sunday') { return $false }
    $hp = Join-Path $Out "holidays_$($d.Year).json"
    if (Test-Path $hp) { try { $h = Get-Content $hp -Raw -Encoding UTF8 | ConvertFrom-Json; if ($h.PSObject.Properties.Name -contains $d.ToString('yyyy-MM-dd')) { return $false } } catch {} }
    $true
}
# 最近一個「應該更新的時間」= 最近一個交易日 18:00（週末、連假往前推）
function Get-DueTime {
    $t = (Get-Date).Date.AddHours(18)
    if ((Get-Date) -lt $t) { $t = $t.AddDays(-1) }
    for ($i = 0; $i -lt 15 -and -not (Test-MarketDay $t); $i++) { $t = $t.AddDays(-1) }
    $t
}
# 按「立即更新」時該做什麼（daily.py --which 依證交所休市日與現在時間判斷）：
#   closed＝週末／連假休市不用更新；intraday＝09:01~14:00 盤中即時；after＝14:00 後盤後（09:01 前補前一交易日）
function Get-UpdateMode {
    $f = Join-Path $env:TEMP 'stockapp_mode.json'
    try {
        $env:PYTHONIOENCODING = 'utf-8'
        Start-Process -FilePath $Py -ArgumentList "-W ignore `"$App\daily.py`" --which" -WorkingDirectory $App -WindowStyle Hidden `
            -RedirectStandardOutput $f -Wait | Out-Null
        return (Get-Content $f -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        # 判斷失敗時：只看週末與時間
        $n = Get-Date; $m = $n.Hour * 60 + $n.Minute
        if (-not (Test-MarketDay $n)) { return [pscustomobject]@{ mode = 'closed'; label = "今天 $($n.ToString('M/d'))台股休市，不用更新盤後資料" } }
        if ($m -ge 840) { return [pscustomobject]@{ mode = 'after'; label = '收盤後：更新今天盤後資料' } }
        if ($m -ge 541) { return [pscustomobject]@{ mode = 'intraday'; label = "盤中 $($n.ToString('HH:mm'))：更新即時資訊" } }
        return [pscustomobject]@{ mode = 'after'; label = '開盤前：補前一個交易日的盤後資料' }
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
}
# 資料是否過期：從沒更新過，或上次更新早於最近一個平日 18:00
function Test-Stale { $u = Get-LastUpdate; (-not $u) -or ($u -lt (Get-DueTime)) }
# 大盤走勢是否過期：今天 07:00 之後還沒更新過（現在還不到 07:00 就看昨天 07:00）
function Get-MarketUpdate {
    $s = Join-Path $Out 'market_status.json'
    if (-not (Test-Path $s)) { return $null }
    try { [datetime]::ParseExact((Get-Content $s -Raw -Encoding UTF8 | ConvertFrom-Json).updated, 'yyyy-MM-dd HH:mm', $null) } catch { $null }
}
function Test-MarketStale {
    $due = (Get-Date).Date.AddHours(7); if ((Get-Date) -lt $due) { $due = $due.AddDays(-1) }
    $u = Get-MarketUpdate; (-not $u) -or ($u -lt $due)
}
# 分析師觀點有沒有更新到當天最新（每位分析師各判斷一次）
#   讀 out\analyst_<id>.json（本機抓到的節目與逐字稿）與 analyst_<id>_summary.json（雲端整理好的重點）：
#   1. 本機今天還沒抓過節目            → 要在這裡按「立即更新」（Need = 'local'）
#   2. 最新一集還沒有逐字稿            → 要在這裡按「立即更新」（Need = 'local'）
#   3. 最新一集還沒整理重點（摘要日期較舊）→ 要到雲端網頁按「↻ 立即更新」（Need = 'cloud'）
#   4. 都有 → 已是最新（今天有節目就寫「今天」，今天還沒有新節目就寫最新一集日期）
$Analysts = @(@('zhong', '鐘崑禎'), @('he', '何丞唐'))
function Get-AnalystState {
    $today = (Get-Date).ToString('yyyy-MM-dd')
    foreach ($a in $Analysts) {
        $p = Join-Path $Out "analyst_$($a[0]).json"
        if (-not (Test-Path $p)) { [pscustomobject]@{ Name = $a[1]; Need = 'local'; Text = '尚無資料' }; continue }
        try { $j = Get-Content $p -Raw -Encoding UTF8 | ConvertFrom-Json } catch { [pscustomobject]@{ Name = $a[1]; Need = 'local'; Text = '資料讀取失敗' }; continue }
        $latest = @($j.episodes | Where-Object { $_.kind -ne '短影音' } | Sort-Object { "$($_.date) $($_.time)" } -Descending)[0]
        $sp = Join-Path $Out "analyst_$($a[0])_summary.json"
        $sdate = ''; if (Test-Path $sp) { try { $sdate = [string](Get-Content $sp -Raw -Encoding UTF8 | ConvertFrom-Json).date } catch {} }
        $upd = [string]$j.updated
        $md = { param($d) if ($d) { $d.Substring(5).Replace('-', '/') } else { '—' } }
        $md2 = $md
        $fb = if ($j.fallback) { " （今天節目下載失敗，沿用 $(& $md ([string]$j.fallback.from).Split(' ')[0])）" } else { '' }
        if (-not $upd.StartsWith($today)) {
            [pscustomobject]@{ Name = $a[1]; Need = 'local'; Text = "今天還沒抓節目（上次 $(& $md $upd.Split(' ')[0]) $($upd.Split(' ')[-1])）" }
        } elseif (-not $latest) {
            [pscustomobject]@{ Name = $a[1]; Need = ''; Text = '最近沒有節目' }
        } elseif (-not $latest.transcript -or -not $latest.transcript.file) {
            [pscustomobject]@{ Name = $a[1]; Need = 'local'; Text = "$(& $md $latest.date) 節目逐字稿未完成" }
        } elseif ($sdate -lt $latest.date) {
            [pscustomobject]@{ Name = $a[1]; Need = 'cloud'; Text = "$(& $md $latest.date) 節目還沒整理重點（目前是 $(& $md $sdate)）$fb" }
        } elseif ($latest.date -eq $today) {
            [pscustomobject]@{ Name = $a[1]; Need = ''; Text = "已整理今天 $(& $md $today) 節目$fb" }
        } else {
            [pscustomobject]@{ Name = $a[1]; Need = ''; Text = "已是最新（今天還沒有新節目，最新 $(& $md $latest.date)）$fb" }
        }
    }
}

# 用 Chrome 開網址或檔案；找不到 Chrome 就用預設瀏覽器
# 開本機K線：先啟動本機服務（local_server.py，只有本機連得到），用 http://127.0.0.1:8765/ 開，
# 這樣網頁上的「編輯自選股」才能儲存與更新。服務啟動失敗時退回直接開檔案（只能看、不能存）。
$LocalUrl = 'http://127.0.0.1:8765/'
function Test-LocalServer {
    try { $r = Invoke-WebRequest "$($LocalUrl)api/ping" -UseBasicParsing -TimeoutSec 2; return $r.StatusCode -eq 200 } catch { return $false }
}
function Open-LocalView {
    if (-not (Test-LocalServer)) {
        $env:PYTHONIOENCODING = 'utf-8'
        Start-Process -FilePath $Py -ArgumentList "-W ignore `"$App\local_server.py`"" -WorkingDirectory $App -WindowStyle Hidden | Out-Null
        for ($i = 0; $i -lt 20 -and -not (Test-LocalServer); $i++) { Start-Sleep -Milliseconds 300 }
    }
    if (Test-LocalServer) { Open-Chrome $LocalUrl } else { Open-Chrome $View }
}

function Open-Chrome($target) {
    $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
                "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($chrome) { Start-Process $chrome "`"$target`"" } else { Start-Process $target }
}

# ---------- Auto 模式：排程 / 開機時決定要不要跑 ----------
if ($Mode -eq 'Auto') {
    if (-not (Test-Stale)) { $mutex.ReleaseMutex(); exit }          # 已是最新 → 結束，不打擾
    $due = Get-DueTime
    if ((Get-Date) -gt $due.AddMinutes(30)) {                       # 晚了超過 30 分鐘 = 錯過了 → 先問
        $last = Get-LastUpdate; $lastTxt = if ($last) { $last.ToString('MM/dd HH:mm') } else { '從未' }
        $owner = New-Object System.Windows.Forms.Form; $owner.TopMost = $true; $owner.ShowInTaskbar = $false
        $ans = [System.Windows.Forms.MessageBox]::Show($owner,
            "錯過 $($due.ToString('MM/dd（ddd）HH:mm')) 的台股盤後更新。`n上次更新：$lastTxt`n`n要現在執行嗎？",
            '台股盤後K線', 'YesNo', 'Question')
        $owner.Dispose()
        if ($ans -ne 'Yes') { $mutex.ReleaseMutex(); exit }
    }
}

# ---------- 視窗外觀 ----------
# 上：標題、上次更新時間；中：執行過程文字；下：四個按鈕
$form = New-Object System.Windows.Forms.Form
$form.Text = '台股盤後K線'; $form.StartPosition = 'CenterScreen'; $form.Size = New-Object System.Drawing.Size(680, 530)
$form.MinimumSize = $form.Size; $form.Font = New-Object System.Drawing.Font('Microsoft JhengHei UI', 10)
$ico = Join-Path $App 'stockapp.ico'; if (Test-Path $ico) { $form.Icon = New-Object System.Drawing.Icon($ico) }
if ($Mode -eq 'Auto') { $form.TopMost = $true }

$title = New-Object System.Windows.Forms.Label
$title.Text = '台股盤後K線'; $title.Font = New-Object System.Drawing.Font('Microsoft JhengHei UI', 15, [System.Drawing.FontStyle]::Bold)
$title.AutoSize = $true; $title.Location = New-Object System.Drawing.Point(16, 12)

$status = New-Object System.Windows.Forms.Label
$status.AutoSize = $true; $status.Location = New-Object System.Drawing.Point(18, 50)

$log = New-Object System.Windows.Forms.TextBox
$log.Multiline = $true; $log.ReadOnly = $true; $log.ScrollBars = 'Vertical'; $log.WordWrap = $true
$log.Font = New-Object System.Drawing.Font('Consolas', 9.5); $log.Location = New-Object System.Drawing.Point(16, 140)
$log.Size = New-Object System.Drawing.Size(632, 268); $log.Anchor = 'Top,Left,Right,Bottom'

$bar = New-Object System.Windows.Forms.FlowLayoutPanel
$bar.Location = New-Object System.Drawing.Point(12, 420); $bar.Size = New-Object System.Drawing.Size(640, 50); $bar.Anchor = 'Left,Right,Bottom'
function New-Btn($text, $w) { $b = New-Object System.Windows.Forms.Button; $b.Text = $text; $b.Width = $w; $b.Height = 36; $bar.Controls.Add($b); $b }
$btnRun   = New-Btn '立即更新' 110
$btnMkt   = New-Btn '更新大盤' 100
$btnView  = New-Btn '開啟本機K線' 130
$btnCloud = New-Btn '開啟雲端網頁' 130
$btnClose = New-Btn '關閉' 80
# 分析師觀點狀態（綠＝已是最新、紅＝還沒更新；紅字時可點一下看要怎麼做）
$anaStatus = New-Object System.Windows.Forms.Label
$anaStatus.AutoSize = $false; $anaStatus.Location = New-Object System.Drawing.Point(18, 94)
$anaStatus.Size = New-Object System.Drawing.Size(630, 42); $anaStatus.Anchor = 'Top,Left,Right'
$form.Controls.AddRange(@($title, $status, $anaStatus, $log, $bar))
$script:anaNeed = ''
$anaStatus.Add_Click({
    if ($script:anaNeed -eq 'cloud') {
        $r = [System.Windows.Forms.MessageBox]::Show($form, "分析師的逐字稿已經在電腦上，但重點整理與分析還沒做（這一步要由雲端完成）。`n`n要開啟雲端網頁嗎？開啟後按右上角「↻ 立即更新」，約 10~30 分鐘完成，手機會收到通知。", '分析師觀點', 'YesNo', 'Question')
        if ($r -eq 'Yes') { if ($Cloud) { Open-Chrome $Cloud } }
    } elseif ($script:anaNeed -eq 'local') {
        $r = [System.Windows.Forms.MessageBox]::Show($form, "電腦上還沒抓到最新的分析師節目或逐字稿。`n`n要現在按「立即更新」嗎？（約 5~20 分鐘，含語音辨識）完成後再到雲端網頁按「↻ 立即更新」整理重點。", '分析師觀點', 'YesNo', 'Question')
        if ($r -eq 'Yes' -and $btnRun.Enabled) { Invoke-SmartUpdate }
    }
})

function Refresh-Status {
    $u = Get-LastUpdate
    $txt = if ($u) { "上次更新：$($u.ToString('yyyy/MM/dd HH:mm'))" } else { '尚未更新過' }
    $txt += if (Test-Stale) { "　｜　需要更新（排程：平日 18:00）" } else { "　｜　已是最新" }
    $mu = Get-MarketUpdate
    $txt += "`n大盤走勢：" + $(if ($mu) { $mu.ToString('MM/dd HH:mm') } else { '尚未更新' }) + $(if (Test-MarketStale) { '　｜　今天 07:00 尚未更新' } else { '　｜　已是最新' })
    $status.Text = $txt
    $btnView.Enabled = Test-Path $View
    # 分析師觀點：每位一段，全部最新＝綠色，有任何一位沒更新＝紅色並提示怎麼做
    try {
        $st = @(Get-AnalystState)
        $parts = $st | ForEach-Object { "$($_.Name) " + $(if ($_.Need) { '⚠ ' } else { '✔ ' }) + $_.Text }
        $need = if ($st | Where-Object { $_.Need -eq 'local' }) { 'local' } elseif ($st | Where-Object { $_.Need -eq 'cloud' }) { 'cloud' } else { '' }
        $script:anaNeed = $need
        $hint = switch ($need) { 'local' { "`n→ 點這裡：按「立即更新」抓節目與逐字稿" } 'cloud' { "`n→ 點這裡：開雲端網頁按「↻ 立即更新」整理重點" } default { '' } }
        $anaStatus.Text = '分析師觀點：' + ($parts -join '　｜　') + $hint
        $anaStatus.ForeColor = if ($need) { [System.Drawing.Color]::FromArgb(192, 0, 0) } else { [System.Drawing.Color]::FromArgb(0, 128, 64) }
        $anaStatus.Cursor = if ($need) { [System.Windows.Forms.Cursors]::Hand } else { [System.Windows.Forms.Cursors]::Default }
    } catch { $anaStatus.Text = '分析師觀點：狀態讀取失敗'; $anaStatus.ForeColor = [System.Drawing.Color]::Gray; $script:anaNeed = '' }
}
# 每分鐘重新檢查一次（雲端整理完會寫回電腦，狀態會自動變綠）
$anaTimer = New-Object System.Windows.Forms.Timer; $anaTimer.Interval = 60000
$anaTimer.Add_Tick({ if (-not ($script:proc -and -not $script:proc.HasExited)) { Refresh-Status } })
$anaTimer.Start()
function Add-Log($t) { $log.AppendText($t + "`r`n") }

# ---------- 執行 daily.py 並即時顯示進度 ----------
# 做法：python 在背景跑，輸出寫進暫存檔；計時器每 0.5 秒讀一次新內容貼到視窗上。
# 這樣視窗不會卡住，可以一邊跑一邊看進度。
$script:proc = $null; $script:outFile = $null; $script:read = 0
$timer = New-Object System.Windows.Forms.Timer; $timer.Interval = 500
$timer.Add_Tick({
    if ($script:outFile -and (Test-Path $script:outFile)) {
        try {
            $fs = [System.IO.File]::Open($script:outFile, 'Open', 'Read', 'ReadWrite')
            $fs.Seek($script:read, 'Begin') | Out-Null
            $sr = New-Object System.IO.StreamReader($fs, [System.Text.Encoding]::UTF8)
            $chunk = $sr.ReadToEnd(); $script:read = $fs.Position; $sr.Close()
            if ($chunk) { $log.AppendText(($chunk -replace "(?<!`r)`n", "`r`n")) }
        } catch {}
    }
    # python 跑完了：顯示錯誤（如果有）、保存紀錄到 logs、成功就開 Chrome
    if ($script:proc -and $script:proc.HasExited) {
        $timer.Stop()
        $code = $script:proc.ExitCode
        if ($null -eq $code) { try { $script:proc.WaitForExit(); $code = $script:proc.ExitCode } catch {} }
        if ($null -eq $code) {
            # 還是拿不到代碼：看結果檔有沒有在這次執行之後寫入（盤後看 status.json、大盤看 market_status.json）
            $chk = Join-Path $Out $(if ($script:running -eq 'market.py') { 'market_status.json' } elseif ($script:umode -eq 'closed') { 'analyst_zhong.json' } else { 'status.json' })
            $code = if ((Test-Path $chk) -and (Get-Item $chk).LastWriteTime -ge $script:startedAt) { 0 } else { -1 }
        }
        $err = Get-Content "$script:outFile.err" -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($err -and $err.Trim()) { Add-Log ''; Add-Log '錯誤訊息：'; Add-Log $err.Trim() }
        $prefix = if ($script:running -eq 'market.py') { 'market_' } else { 'run_' }
        Copy-Item $script:outFile (Join-Path $Logs ($prefix + (Get-Date -Format 'yyyyMMdd_HHmm') + '.log')) -ErrorAction SilentlyContinue
        Remove-Item $script:outFile, "$script:outFile.err" -ErrorAction SilentlyContinue
        $script:proc = $null; $btnRun.Enabled = $true; $btnMkt.Enabled = $true
        Refresh-Status
        if ($code -eq 0 -and (Test-Path $View)) {
            Add-Log ''; Add-Log '更新完成，已在 Chrome 開啟本機K線。'; Open-LocalView
            # 盤後批次（不是大盤）完成後：問要不要開雲端網頁，按「↻ 立即更新」讓雲端整理分析師逐字稿重點
            if ($script:running -ne 'market.py' -and $script:umode -ne 'intraday') {
                $ans = [System.Windows.Forms.MessageBox]::Show($form, "本機盤後資料與分析師逐字稿已更新。`n`n要開啟雲端網頁嗎？在右上角按「↻ 立即更新」，雲端會整理分析師逐字稿重點、分析，並更新雲端網頁（約 10~30 分鐘，手機會收到通知）。", '台股盤後K線', 'YesNo', 'Question')
                if ($ans -eq 'Yes') { if ($Cloud) { Open-Chrome $Cloud } }
            }
        }
        else { Add-Log ''; Add-Log "更新失敗（代碼 $code），請確認網路後再按「立即更新」。詳細紀錄在 $Logs 最新的 run_*.log。" }
    }
})

# 開始一次更新：清空畫面、在背景啟動 python daily.py、啟動計時器
function Start-Update([string]$Script = 'daily.py', [string]$UMode = 'after', [string]$Label = '') {
    $script:running = $Script; $script:umode = $UMode
    $btnRun.Enabled = $false; $btnMkt.Enabled = $false; $log.Clear()
    $head = if ($Script -eq 'market.py') { '開始更新大盤走勢' } elseif ($Label) { $Label } else { '開始更新盤後資料' }
    Add-Log ($head + '　' + (Get-Date -Format 'yyyy/MM/dd HH:mm:ss')); Add-Log ''
    $script:outFile = Join-Path $env:TEMP ("stockapp_" + [guid]::NewGuid().ToString('N') + '.log'); $script:read = 0
    $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONWARNINGS = 'ignore'
    $modeArg = if ($Script -eq 'daily.py') { " --mode $UMode" } else { '' }
    $script:proc = Start-Process -FilePath $Py -ArgumentList "-W ignore `"$App\$Script`"$modeArg" -WorkingDirectory $App `
        -RedirectStandardOutput $script:outFile -RedirectStandardError "$script:outFile.err" -WindowStyle Hidden -PassThru
    # 先取一次 Handle：Windows PowerShell 的已知問題，不這樣做程式結束後 ExitCode 會是空的（10/30 出現「更新失敗（代碼 ）」）
    $null = $script:proc.Handle
    $script:startedAt = Get-Date
    $timer.Start()
}

# ---------- 按鈕動作 ----------
# 「立即更新」：先依時間判斷要做什麼
$btnRun.Add_Click({ Invoke-SmartUpdate })
function Invoke-SmartUpdate {
    $um = Get-UpdateMode
    switch ($um.mode) {
        'closed' {
            $r = [System.Windows.Forms.MessageBox]::Show($form, "$($um.label)。`n`n要只更新分析師觀點嗎？（分析師週末、連假也可能有節目）", '台股盤後K線', 'YesNo', 'Information')
            if ($r -eq 'Yes') { Start-Update 'daily.py' 'closed' '休市日：只更新分析師觀點' }
            else { $log.Clear(); Add-Log "$($um.label)。" }
        }
        'intraday' { Start-Update 'daily.py' 'intraday' $um.label }
        default    { Start-Update 'daily.py' 'after' $um.label }
    }
}
$btnMkt.Add_Click({ Start-Update 'market.py' })
$btnView.Add_Click({ Open-LocalView })
$btnCloud.Add_Click({ if ($Cloud) { Open-Chrome $Cloud } })
$btnClose.Add_Click({ $form.Close() })
# 更新途中按關閉 → 先確認，避免不小心中斷
$form.Add_FormClosing({ param($s, $e)
    if ($script:proc -and -not $script:proc.HasExited) {
        $r = [System.Windows.Forms.MessageBox]::Show('更新還在進行，確定要關閉嗎？（會中斷這次更新）', '台股盤後K線', 'YesNo', 'Warning')
        if ($r -ne 'Yes') { $e.Cancel = $true } else { try { $script:proc.Kill() } catch {} }
    }
})
# 視窗打開時：Auto 模式直接開始更新；Gui 模式顯示說明，等使用者按按鈕
$form.Add_Shown({
    Refresh-Status
    if ($Mode -eq 'Auto') {
        $form.Activate()
        if (Test-MarketDay (Get-Date)) { Start-Update 'daily.py' 'after' '排程：更新盤後資料' }
        else { Start-Update 'daily.py' 'closed' '今天休市：只更新分析師觀點' }
        return
    }
    # 打開程式時：今天 07:00 的大盤走勢沒跑到 → 問要不要現在更新
    if (Test-MarketStale) {
        $ans = [System.Windows.Forms.MessageBox]::Show($form, "今天早上 07:00 的大盤走勢（台灣指數、美股行情、焦點快訊）還沒更新。`n`n要現在更新嗎？（約 20 秒）", '台股盤後K線', 'YesNo', 'Question')
        if ($ans -eq 'Yes') { Start-Update 'market.py'; return }
    }
    Add-Log '按「立即更新」會依時間判斷：09:01~14:00 更新盤中即時資訊；14:00 後更新盤後資料＋分析師逐字稿與觀點（約 5~20 分鐘）；週末、連假會提示不用更新。'
    Add-Log '按「更新大盤」抓台灣指數、美股行情、焦點快訊（約 20 秒）。'
    Add-Log '完成後會自動在 Chrome 開啟本機K線。雲端網頁的盤後與分析師重點由每天 18:10、盤前重點由每天 07:10 的雲端排程更新。'
})

[void]$form.ShowDialog()
$mutex.ReleaseMutex()
