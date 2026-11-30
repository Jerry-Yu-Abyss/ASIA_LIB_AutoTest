# LINE 通知

安裝環境後，開啟專案根目錄的 `啟動檢測.pyw`。勾選「完成後傳送 LINE 結果」即可在檢測後傳送摘要與明細；按「只測 LINE 連線」可先發送一則測試訊息，不會執行網站測試。

第一次使用時，在 `config/line.local.json` 填入 `channel_access_token` 與 `user_id`。安裝精靈提供「編輯 LINE 設定」按鈕。預設只傳給設定的 User ID；勾選群發才會傳給官方帳號所有可接收訊息的好友，並使用訊息額度。帳密與 token 請勿公開分享。本機設定檔不納入版本庫。

命令列可在專案根目錄執行：

```powershell
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py --send-test
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py
.\.venv\Scripts\python.exe .\LINE通知\run_and_notify.py --no-line
```

三個指令分別為測試 LINE 連線、執行全部檢測並傳送結果、只檢測不傳 LINE。完整日誌與逐筆 JSON 報告保存在 `.local/reports/`。LINE 發送程式與訊息格式實作見 [`run_and_notify.py`](run_and_notify.py)。

回報固定分為 `1️⃣ 圖書館｜測試摘要`、`2️⃣ 未通過明細｜N 項`、`3️⃣ 通過明細｜N 項` 三則訊息。明細標題的「項」為包含結果的檢測項目數；各項以 `A ❌【項目】N 筆` 或 `A ✅【項目】N 筆` 分組，依序編為 A、B、C，各組資料標示 A-1、A-2、B-1、B-2。通過與未通過明細各自從 A 開始編號。同一項目若有通過及未通過資料，會分別列在兩則明細中。

書目顯示搜尋語言、關鍵字、筆次與書名；未通過明細只列未通過的書目及原因。電子資源分行顯示類別、筆次、名稱與連線註解，成功時顯示如 `HTTP 200` 的狀態。新書輪播的通過資料放在最後，彙總為一筆「N 筆封面正常」。超過單則訊息字數限制時，會提示省略筆數，完整資料仍保存在本機 JSON 報告。
