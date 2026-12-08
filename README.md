# 亞洲大學圖書館系統自動測試

這個專案使用 Chrome 執行五項正式檢測：1「關鍵字」（館藏查詢）、2「網路書店推薦」、3「我的書房」、4「新書輪播」、5「資源列表」（電子資源列表）。可以手動執行、傳送 LINE 結果，或在 Windows 設定自動排程。平台登入測試另作獨立診斷，不計入五項檢測。

## 新電腦安裝

適用 Windows 10／11。可將整個專案資料夾複製到隨身碟，再複製到新電腦的任意位置。安裝程式會辨識並重建從舊電腦或舊路徑帶來的 `.venv`，不需手動清理。

1. 在檔案總管雙擊 **`環境設置/開啟安裝精靈.cmd`**；若要直接用命令視窗安裝，可雙擊 **`環境設置/一鍵安裝.cmd`**。
2. 若使用安裝精靈，按 **「一鍵安裝／更新」**；命令視窗版會直接開始。兩種入口都會透過 Windows `winget` 安裝缺少的標準版 Python、Google Chrome 和 Tesseract，再建立專案環境。若電腦只有 Microsoft Store 版 Python，安裝程式會改安裝標準版。若 Windows 要求授權，請依畫面操作。
3. 按 **「編輯測試帳號」**，填入圖書館測試帳號與密碼。需要 LINE 回報時，再按 **「編輯 LINE 設定」**，填入 Channel access token 與 User ID。
4. 按 **「開啟檢測視窗」**。第一次可先取消「完成後傳送 LINE 結果」，選擇「館藏查詢」試跑。確認 LINE 設定後，可按「只測 LINE 連線」。

安裝精靈會呼叫 [`環境設置/install_all.ps1`](環境設置/install_all.ps1)，再由 [`setup.ps1`](環境設置/setup.ps1) 建立專案環境。想知道安裝命令與套件清單，可閱讀腳本及 [`requirements.txt`](requirements.txt)。若要用命令列執行相同的一鍵安裝，在專案根目錄執行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\環境設置\install_all.ps1
```

安裝腳本會為目前電腦與專案位置建立 `.venv`，並在缺少時建立本機設定檔；不會覆寫已存在的帳號與 LINE 設定。ChromeDriver 由 Selenium 內建的 Selenium Manager 自動管理，首次測試需要連網下載相容版本，後續使用 `%USERPROFILE%\.cache\selenium` 快取。

若安裝後又把專案移到其他磁碟或資料夾，請在新位置重跑「一鍵安裝」。自動排程會記錄執行檔的絕對路徑；移轉電腦或更改資料夾位置後，請在檢測視窗重新按「儲存／更新排程」。

## 日常使用

- **檢測視窗**：雙擊 [`開啟檢測.cmd`](開啟檢測.cmd)，固定使用專案的 `.venv` 環境。取消「全部」勾選後，從「功能選單」選圖書館或電子資源，再選測試項目；勾選「全部」會執行兩類所有項目。若啟動失敗，命令視窗會保留錯誤訊息。直接雙擊 `啟動檢測.pyw` 需要 Windows 已設定 `.pyw` 的 Python 開啟程式。
- **單獨測試登入**：按「圖書館登入測試」或「電子資源登入測試」，使用 `config/測試帳號.local.json`，只執行完整檢測所用的登入流程，確認登入後結束。電子資源快捷測試支援驗證碼輸入視窗；兩種快捷測試皆沿用目前的驗證碼模型與「顯示瀏覽器操作」選項，不會傳送 LINE。若要產生完整報告與 LINE 回報，請選擇檢測項目並按「開始檢測」。
- **自動排程**：在檢測視窗設定每日或每週的時間後，按「儲存／更新排程」。換電腦需重新儲存排程；操作說明見 [`排程設置/README.md`](排程設置/README.md)。
- **LINE 回報**：勾選「完成後傳送 LINE 結果」後，傳送「一 圖書館 | 測試摘要」、「二 未通過明細」、「三 通過明細」三則訊息。摘要列出台北時間、整體通過比例，各項以 ✅／❌ 顯示結果；依平台分組編號，`1-1`～`1-4` 對應四項 `iNspire` 檢測，`2-1` 對應 `ERM資源列表`。全檢分母為 5，單項只列實際執行項目。明細依檢測項目分組為 1、2、3，逐筆標示 1-1、1-2、2-1；通過與未通過各自編號。新書輪播的通過封面數彙總於最後，完整逐筆資料保存在本機報告。連線註解使用 `HTTP 200 (連線成功)` 等「狀態 (簡短說明)」格式；HTTP、逾時、DNS、憑證及其他錯誤的對照見 [LINE 回報格式](LINE通知/README.md#line-回報格式)。
- **報告**：透過「開始檢測」或 `run_and_notify.py` 執行時，各項日誌、逐筆 JSON 與彙整的 `*_完整報告.json` 存於 `.local/reports/`，可按「開啟報告資料夾」查看。
- **電子資源登入診斷**：按「電子資源登入測試」快捷按鈕，或以 `python -m 電子資源.登入檢測` 單獨執行，不列入正式檢測選單、全檢或 LINE 統計。沿用 `config/測試帳號.local.json`；若頁面出現驗證碼欄位，會依設定以 Tesseract 或 PaddleOCR 辨識。正式的電子資源列表檢測會自行先登入。
- **切換驗證碼模型**：主視窗按「切換模型」可選 Tesseract／PaddleOCR，選擇會儲存在 `config/captcha.local.json`，供後續登入、完整檢測與排程使用。支援此參數的獨立檢測程式可加 `--captcha-mode paddleocr` 指定單次執行的模型，帳號設定的 `manual` 模式仍使用人工輸入。PaddleOCR 使用 `en_PP-OCRv5_mobile_rec` 英文模型與 CPU，首次使用會下載官方權重，後續使用本機快取。圖書館登入採用三種倍率至少兩次一致的辨識結果；電子資源登入優先採用出現最多次的非空結果，不以四位數字或辨識一致性攔截送出。電子資源以網站實際登入狀態判定成功，確認登入後即執行資源列表檢測；網站拒絕時沿用原有五次上限。
- **電子資源列表**：選「電子資源列表」，或執行 `python -m 電子資源.列表檢測`。登入後依序瀏覽資料庫、電子期刊、電子書、網路資源，選擇排序 `-mti.sort,-category`、每頁 100 筆與列表檢視；每類依序點擊接續 5 筆的列表 `.link-main`，確認系統平台是否開啟。到清單末尾會從第一筆繼續，直到測滿 5 筆；例如網路資源只有 3 筆時，首輪順序是 1、2、3、1、2，下次從第 3 筆開始。日誌與 JSON 報告逐筆記錄連線狀態、註解、HTTP 狀態（瀏覽器可取得時）及目的網址；LINE 明細也顯示註解。已測筆數記於 `.local/電子資源進度.json`，可由 GUI 的「查看／調整進度」讀取、修改或開啟 JSON。例：已測至 60，下次從 61～65；取得明確的連線成功或失敗結果後都會記錄並接續下一筆，找不到入口或無法完成操作則保留該筆供下次重試。清單順序變動時停止該類，避免跳筆。LINE 回報在檢測通過時顯示 `HTTP 200 (連線成功)`，失敗時依狀況附上簡短原因。
- **指定題名診斷**：雙擊 [`電子資源/開啟資源診斷.cmd`](電子資源/開啟資源診斷.cmd)，選資料庫／電子期刊／電子書／網路資源，輸入題名的完整文字或片段，設定最多搜尋頁數（預設 3 頁），按「登入並搜尋」。找到後選擇結果並按「分析選取資源」；驗證碼可選自動辨識（失敗時手動輸入）、PaddleOCR、Tesseract 或手動輸入。GUI 會顯示連線回應，JSON 報告記在 `.local/reports/電子資源診斷_*.json`，包含搜尋頁面、候選題名、實際連結、文件請求與回應、跳轉、瀏覽器網路錯誤和最終狀態。目的平台 HTTP 200 視為連線成功，安全驗證、登入或空白內容另保留註記。為保護帳號，報告不記錄 Cookie、帳密、請求標頭及 URL 查詢參數。本工具不會修改電子資源列表的五筆進度。
- **分類號抓取工具**：參閱 [`個人化書單分類號抓取/README.md`](個人化書單分類號抓取/README.md)。

帳號與 LINE 設定只保存在本機的 `config/*.local.json`，請勿公開分享。LINE 群發會傳給官方帳號的所有可接收訊息好友，請在檢測視窗明確勾選後使用。

## 命令列執行

以下 PowerShell 指令均在專案根目錄執行，使用安裝程式建立的 Python 環境。

```powershell
# 開啟檢測視窗（固定使用專案環境）
.\開啟檢測.cmd

# 也可直接呼叫專案 Python，錯誤會顯示在 PowerShell
& ".\.venv\Scripts\python.exe" ".\啟動檢測.pyw"

# 執行全部檢測並傳送 LINE 結果
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py

# 執行全部檢測，不傳 LINE，背景執行 Chrome
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py --no-line --headless

# 只執行電子資源列表，不傳 LINE
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py --only 電子資源列表 --no-line

# 單獨測試登入，不傳 LINE
.\.venv\Scripts\python.exe -m 平台登入測試 圖書館
.\.venv\Scripts\python.exe -m 平台登入測試 電子資源 --captcha-dialog

# 單獨檢查電子資源登入，指定本次使用 PaddleOCR
.\.venv\Scripts\python.exe -m 電子資源.登入檢測 --captcha-mode paddleocr
```

`--only` 可選館藏查詢、網路書店推薦、我的書房、新書輪播、電子資源列表；省略時執行全部五項。LINE 中的「關鍵字」對應 `--only 館藏查詢`，「資源列表」對應 `--only 電子資源列表`。`run_and_notify.py` 預設傳送 LINE，僅需檢測時請加 `--no-line`。其結束代碼為 `0`（全部通過）、`1`（有檢測未通過）或 `2`（執行錯誤）；參數用法可加 `--help` 查看。

## 暫時失敗與恢復

館藏與網路書店查詢遇到 `error.html`、Service Unavailable 或暫時逾時時，最多重查兩次，分別等待 5、10 秒，並在查詢及書目點擊前保留 1.25 秒間隔。重試共用同一詞的期限：館藏查詢 90 秒、書店查詢預設 180 秒（可用 `--timeout` 調整），不會每次重試重新取得完整等待時間。Chrome 採 DOM 就緒後檢查實際內容，減少第三方圖片等附屬資源拖住導覽；點擊導覽逾時會先觀察原請求的結果。書店確認新文件或書目更新，避免把舊搜尋結果當成本次成功。館藏目前頁面已包含十筆合格印刷書目時，不額外查詢 100 筆。

書店每次嘗試最多使用 `min(90, timeout / 2)` 秒，逾時後先退避再開新表單，讓剩餘預算可用於恢復。預設首輪 90 秒、退避 5 秒後，第二輪最多剩餘 85 秒。每輪失敗的 `query_diagnostics` 記錄耗時、去除參數的網址、標題、載入狀態、查詢詞與書目數；診斷本身以一秒限制的 CDP 讀取，避免正在導覽的頁面再次拖住檢測。

館藏每筆詳情及返回結果共用 60 秒、書店每筆詳情共用 35 秒並另留最多 10 秒關閉彈窗。整項上限預設館藏 720 秒、書店 1080 秒；書店會隨 `--timeout` 增加，亦可用 `--max-runtime` 明確覆寫。這些是停止卡住流程的上限，正常成功會立即接續。

檢測視窗的正式檢測、`run_and_notify.py` 與排程共用執行鎖；第二個執行程序會在連線網站前停止。程序意外退出後，作業系統會釋放鎖，不需刪除鎖檔。直接執行個別模組、登入快捷及診斷工具不在此鎖範圍，請避免與正式檢測同時操作平台。

館藏與書店每個詞完成即原子保存報告，電子資源每筆先保存結果再更新進度，整體彙整則每項完成即保存。超過外層上限仍保留已完成結果並另列「檢測未完成」。偵測到電子資源 Chrome 工作階段失效時，會停止後續操作並保留未完成進度，供下次續測。

## 電子資源操作逾時觀察

列表檢測會另存操作時間軸：指定 `--report-json results.json` 時，產生 `results.operations.jsonl` 與 `results.operations.summary.json`；未指定報告時存於 `.local/reports/`。也可用 `--operation-log` 指定時間軸路徑。終端顯示各階段耗時及最後的事件次數。

資源點擊後會保留同一分頁與 Cookie，最多觀察 45 秒，不重送點擊。離開館內入口、DOI 與明確轉址中介後，以目的文件的 HTTP 回應判定：HTTP 200 視為連線成功，即使仍有安全驗證、登入欄位或空白內容，也保留 `page_condition` 註記並計為通過。網址、文件及 HTTP 狀態仍需持續穩定至少 3 秒，以免將跳轉前的舊回應當成結果；HTTP 200 驗證頁的動態文字不影響此計時。HTTP 403 仍為失敗，但保留等待時間讓暫時驗證有機會完成。HTTP 狀態無法取得時，須確認文件載入完成且有可讀內容，另行標示狀態未取得；此標準只確認平台頁面可達，不驗證安全驗證完成或全文下載授權。報告保留 `http_status`、`authentication_wait_s` 及去除網址參數的 `connection_observations`。LINE 成功明細例如 `HTTP 200 (連線成功；仍需安全驗證)`。完整列表檢測的執行上限為 1800 秒，以容納認證等待。

| 觀察點 | 紀錄與判讀 |
| --- | --- |
| 點擊間隔及耗時 | `click.interval_s` 是相鄰操作的開始時間差；`operation_end` 中「點擊」的 `duration_s` 是該次點擊耗時。`description` 區分導覽、排序、每頁筆數、列表檢視及資源平台。 |
| 頁面載入 | `wait_ready.state.navigation` 的 `response_ms`、`dom_ms`、`load_ms` 是從該頁導覽開始算起的回應結束、DOM 就緒及載入完成時間，單位毫秒。它們屬於目前的清單頁；資源平台結果另記於逐筆報告。 |
| 非同步清單更新 | `wait_ready.duration_s` 是本次等待時間；`state.pending` 是尚未完成的館內清單請求，`requests` 是該頁累計請求數，`quiet_ms` 是最近更新至今的安定時間，`resources` 是目前清單入口數。設定值已改變但清單請求未完成時，會繼續等候。 |
| 捲動與遮擋 | 記錄視窗大小、捲動位置；`click_target_ready`／`click_blocked` 記錄元素矩形、點擊中心是否可用及遮擋元素的標籤與 class。先立即捲動，再確認位置連續兩次穩定。 |
| 重試與發生次數 | `recovery` 記錄展開收合選單或點擊攔截後恢復；`retry` 記錄重定位；`wait_timeout`、`control_failure`、`category_failure` 分別計算等待逾時、逐筆操作未完成及分類未完成。巢狀的 `operation_error` 可能記錄同一錯誤經過的多個階段，不能直接當成失敗筆數。 |

等待每 0.2 秒檢查一次，清單請求歸零且相關 DOM 安定至少 0.4 秒後才接續操作。一般清單更新上限 20 秒，點擊位置安定檢查上限 5 秒；不以一律延長等待掩蓋隱藏選單或舊元素問題。窄視窗會先展開包含分類的選單；點擊前元素失效可重定位同一資源，最多嘗試三次，識別不同立即停止，點擊後的例外不自動重送。

可複製進度做重現測試；以下直接執行列表檢測，不發送 LINE，測試進度寫入副本：

```powershell
Copy-Item .local/電子資源進度.json .local/debug-progress.json
.\.venv\Scripts\python.exe -m 電子資源.列表檢測 --non-interactive --progress-file .local/debug-progress.json --report-json .local/reports/debug-results.json
```

清單準備失敗回報「操作未完成」，代表尚未取得資源平台的連線結果。時間軸不保存帳密、Cookie、網頁本文或網址查詢參數。

## 啟動錯誤排除

2026-12-01 本機排查與修正紀錄：

| 現象 | 原因與確認結果 | 處理方式 |
| --- | --- | --- |
| 雙擊 `啟動檢測.pyw` 無法開啟 | Windows 未設定 `.pyw` 的開啟程式；`cmd /c assoc .pyw` 回報找不到副檔名關聯。使用專案 Python 可正常建立 GUI。 | 改用 `開啟檢測.cmd`，或依上方 PowerShell 指令直接呼叫 `.venv\Scripts\python.exe`。 |
| 從 PowerShell 執行 `開啟檢測.cmd` 出現 `is not recognized as an internal or external command` | 本次實測中，啟動檔使用 LF 換行時，Windows 命令處理器將部分內容解析成截斷的指令，例如 `'CHER_PYTHON" ('`。 | 將 `開啟檢測.cmd` 改為 CRLF 換行，並在 `.gitattributes` 設定 `/開啟檢測.cmd text eol=crlf`，確保 Git checkout 時維持 Windows 換行格式。 |
| `Timed out waiting for webdriver-manager lock`，路徑含 `.wdm-lock-chromedriver-win64` | 舊版驅動管理器無法取得使用者 `.wdm` 目錄的鎖，可能是其他程序占用或先前強制結束後殘留。 | 更新至此修正後，所有 Chrome 入口改用 Selenium Manager，不再讀取 `.wdm` 的鎖；不需刪除舊鎖或整個快取。 |

已部署主機遇到上述鎖定逾時時，先停止本次檢測並關閉舊檢測視窗，在主機的專案根目錄執行以下指令，再重新開啟檢測。若使用工作排程，更新期間先暫停排程，完成後恢復。

```powershell
git pull --ff-only
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\開啟檢測.cmd
```

上述更新不會刪除本機帳號、LINE 設定或報告。主機仍需能連線至 ChromeDriver 下載服務；若更新後的 traceback 仍出現 `ChromeDriverManager`，請確認已關閉舊程序，並檢查排程是否指向已更新的專案路徑。

GUI 啟動入口修正已透過 Windows PowerShell 實測 `開啟檢測.cmd` 與直接呼叫專案 Python 兩種方式，皆成功建立視窗、進入 GUI 事件迴圈，並以結束代碼 `0` 正常結束。該次驗證時視窗會自動關閉，未執行網站檢測或傳送 LINE。

ChromeDriver 修正已通過 102 項程式測試，其中包含在無法匯入 `webdriver-manager` 時驗證三個 Chrome 入口。另已實際使用 Chrome 158，在背景模式驗證共用查詢入口（含網路擷取）及新書輪播入口均可啟動並載入測試頁。2026-12-01 以 `run_and_notify.py --only 館藏查詢 --no-line --headless --seed 20261201` 實測正式網站，中文「管理」與英文「science」的第 1、5、10 筆書目詳情頁皆通過，結束代碼為 `0`。

## 資料夾分級

```text
圖書館系統自動測試/
├─ README.md                   專案入口與使用說明
├─ 開啟檢測.cmd                雙擊啟動，固定使用專案環境
├─ 啟動檢測.pyw                日常檢測 GUI
├─ 平台登入測試.py             雙平台登入快捷測試入口
├─ requirements.txt            Python 套件清單
├─ 環境設置/                   新電腦安裝入口
│  ├─ 開啟安裝精靈.cmd         雙擊開啟
│  ├─ 一鍵安裝.cmd             直接在命令視窗安裝
│  ├─ installer_gui.ps1        安裝與設定視窗
│  ├─ install_all.ps1          一鍵安裝系統程式及專案環境
│  └─ setup.ps1                實際環境建置腳本
├─ LINE通知/                   測試執行與 LINE 回報
│  ├─ run_and_notify.py        執行各項測試、整理及發送結果
│  └─ README.md                LINE 設定與使用方式
├─ 排程設置/                   Windows 自動排程
│  ├─ schedule_tasks.py        建立、讀取與移除工作排程
│  └─ README.md                排程操作與執行條件
├─ config/                     設定範例與本機設定
│  ├─ 測試帳號.example.json
│  ├─ line.example.json
│  ├─ captcha.local.json        GUI 儲存的驗證碼模型選擇
│  └─ *.local.json             安裝後建立；不納入版本庫
├─ 圖書館/                     網站檢測程式
│  ├─ 環境檢查.py              判斷環境是否屬於目前電腦與位置
│  ├─ 檢測功能/                各項獨立檢測
│  └─ 調用子程式/              登入、驗證碼與網頁共用功能
├─ 電子資源/                   登入、列表、進度與指定題名診斷
├─ 個人化書單分類號抓取/     獨立的書單工具及說明
├─ tests/                      程式測試
├─ .venv/                      每台電腦各自建立；不納入版本庫
└─ .local/                     本機報告與排錯資料；不納入版本庫
```

`config/排程.local.json` 也屬本機設定，會在儲存排程後建立。轉移電腦時可安全地轉移必要的 `.local.json`，但排程仍須在新電腦重新建立。
