"""依資源類型累計報錯資源；成功複測保留紀錄並標示恢復。"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile

from 電子資源.操作觀測 import clean_url
from 電子資源.進度 import CATEGORIES, ROOT, exclusive
from 電子資源.連線結果 import MANUAL_TEST, normalize_manual_result


DIRECTORY = ROOT / "錯誤資源清單"
FIELDS = ("資源識別碼", "資源類型", "資源名稱", "清單筆次", "追蹤狀態", "錯誤狀態",
          "HTTP狀態", "失敗原因", "連線註解", "目的網址", "首次報錯時間", "最近報錯時間",
          "報錯次數", "最近檢測時間", "最近檢測結果", "最近檢測批次", "來源報告")
TAIPEI = timezone(timedelta(hours=8))


def update(results: list[dict], batch: str, *, directory: Path | None = None,
           checked_at: str | None = None, source: str = "") -> None:
    """同批次重讀不重複計數；未測到的資源保留，純清單／登入錯誤不列入。"""
    directory = directory if directory is not None else DIRECTORY
    checked_at = checked_at or datetime.now(TAIPEI).isoformat(timespec="seconds")
    directory.mkdir(parents=True, exist_ok=True)
    # 鎖與暫存檔不進入可追蹤的 CSV 目錄。
    with exclusive(ROOT / ".local" / "錯誤資源清單.lock"):
        for category in CATEGORIES:
            path = directory / f"{category}.csv"
            rows = []
            if path.exists():
                with path.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    if tuple(reader.fieldnames or ()) != FIELDS:
                        raise ValueError(f"錯誤資源清單欄位不正確：{path}")
                    rows = list(reader)
            before = [row.copy() for row in rows]
            for item in results:
                item = normalize_manual_result(item)
                name = str(item.get("name") or "").strip()
                if (item.get("category") != category or not name
                        or name in ("清單或進度檢查", "檢測準備")
                        or type(item.get("success")) is not bool):
                    continue
                key = item.get("resource_key") or ""
                matches = [row for row in rows if key and row["資源識別碼"] == key]
                if not matches:
                    matches = [row for row in rows if row["資源名稱"] == name
                               and (not key or not row["資源識別碼"])]
                row = matches[0] if len(matches) == 1 else None
                if row is None:
                    if item["success"]:
                        continue
                    row = dict.fromkeys(FIELDS, "")
                    row.update({"資源識別碼": key, "資源類型": category, "資源名稱": name,
                                "首次報錯時間": checked_at, "報錯次數": "0"})
                    rows.append(row)
                if row["最近檢測時間"] > checked_at:
                    continue
                same_batch = row["最近檢測批次"] == batch
                row.update({"資源識別碼": key or row["資源識別碼"], "資源名稱": name,
                            "清單筆次": str(item.get("position", "")),
                            "追蹤狀態": "已恢復" if item["success"] else "待確認",
                            "最近檢測結果": ("通過" if item["success"] else
                                         MANUAL_TEST if item.get("status") == MANUAL_TEST else "未通過"),
                            "最近檢測時間": checked_at, "最近檢測批次": batch,
                            "來源報告": source})
                if not item["success"]:
                    row.update({"錯誤狀態": item.get("status", "未檢查"),
                                "HTTP狀態": str(item.get("http_status") or ""),
                                "失敗原因": item.get("reason", ""),
                                "連線註解": item.get("connection_note", ""),
                                "目的網址": clean_url(item.get("connection_url") or ""),
                                "最近報錯時間": checked_at,
                                "報錯次數": str(int(row["報錯次數"]) + (not same_batch))})
            if path.exists() and rows == before:
                continue
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                                 dir=directory, suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    writer = csv.DictWriter(stream, fieldnames=FIELDS)
                    writer.writeheader()
                    writer.writerows(rows)
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
