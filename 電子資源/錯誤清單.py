"""以單一 CSV 累計各類報錯資源，保留歷史次數及恢復狀態。"""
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
FILENAME = "錯誤資源清單.csv"
FIELDS = ("資源識別碼", "資源類型", "資源名稱", "清單筆次", "追蹤狀態", "錯誤狀態",
          "HTTP狀態", "失敗原因", "連線註解", "目的網址", "首次報錯時間", "最近報錯時間",
          "報錯次數", "最近檢測時間", "最近檢測結果", "最近檢測批次", "來源報告")
MANUAL_FIELDS = ("人工測試", "簽名")
TAIPEI = timezone(timedelta(hours=8))


def read_csv(path: Path) -> tuple[list[str], list[dict]]:
    """依欄名驗證自動欄位，保留人工欄位、額外欄位及原始順序。"""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if (not set(FIELDS).issubset(fields) or len(fields) != len(set(fields))
                or any(not field.strip() for field in fields)):
            raise ValueError(f"錯誤資源清單欄位不正確：{path}")
        rows = list(reader)
        if any(None in row or any(value is None for value in row.values()) for row in rows):
            raise ValueError(f"錯誤資源清單資料欄數不正確：{path}")
        return fields, rows


def find_row(rows: list[dict], category: str, key: str, name: str) -> dict | None:
    candidates = [row for row in rows if row["資源類型"] == category]
    matches = [row for row in candidates if key and row["資源識別碼"] == key]
    if not matches:
        matches = [row for row in candidates if row["資源名稱"] == name
                   and (not key or not row["資源識別碼"])]
    return matches[0] if len(matches) == 1 else None


def merge_legacy_rows(rows: list[dict], legacy: list[dict]) -> None:
    """清理中斷後可再次匯入，不重複累計已存在的歷史紀錄。"""
    for item in legacy:
        row = find_row(rows, item["資源類型"], item["資源識別碼"], item["資源名稱"])
        if row is None:
            rows.append(item.copy())
            continue
        latest = max((row, item), key=lambda value: value["最近檢測時間"])
        failure = max((row, item), key=lambda value: value["最近報錯時間"])
        merged = latest.copy()
        merged["資源識別碼"] = row["資源識別碼"] or item["資源識別碼"]
        merged["首次報錯時間"] = min(value for value in (row["首次報錯時間"], item["首次報錯時間"]) if value)
        merged["報錯次數"] = str(max(int(row["報錯次數"]), int(item["報錯次數"])))
        for field in ("錯誤狀態", "HTTP狀態", "失敗原因", "連線註解", "目的網址", "最近報錯時間"):
            merged[field] = failure[field]
        # 自動檢測時間不能決定人工註記；優先保留主清單已填的內容。
        for field in (row.keys() | item.keys()) - set(FIELDS):
            merged[field] = row.get(field) or item.get(field, "")
        row.update(merged)


def update(results: list[dict], batch: str, *, directory: Path | None = None,
           checked_at: str | None = None, source: str = "") -> None:
    """同批次重讀不重複計數；未測到的資源保留，純清單／登入錯誤不列入。"""
    directory = directory if directory is not None else DIRECTORY
    checked_at = checked_at or datetime.now(TAIPEI).isoformat(timespec="seconds")
    directory.mkdir(parents=True, exist_ok=True)
    # 所有分類共用同一份檔案與鎖；舊檔成功保存後才移除。
    with exclusive(ROOT / ".local" / "錯誤資源清單.lock"):
        path = directory / FILENAME
        original_fields, rows = read_csv(path) if path.exists() else ([], [])
        fields = list(original_fields or FIELDS)
        for field in MANUAL_FIELDS:
            if field not in fields:
                fields.append(field)
        before = [row.copy() for row in rows]
        legacy_paths = [directory / f"{category}.csv" for category in CATEGORIES
                        if (directory / f"{category}.csv").exists()]
        for legacy_path in legacy_paths:
            legacy_fields, legacy_rows = read_csv(legacy_path)
            fields.extend(field for field in legacy_fields if field not in fields)
            merge_legacy_rows(rows, legacy_rows)
        for raw_item in results:
            item = normalize_manual_result(raw_item)
            category = item.get("category")
            name = str(item.get("name") or "").strip()
            if (category not in CATEGORIES or not name
                    or name in ("清單或進度檢查", "檢測準備")
                    or type(item.get("success")) is not bool):
                continue
            key = item.get("resource_key") or ""
            row = find_row(rows, category, key, name)
            if row is None:
                if item["success"]:
                    continue
                row = dict.fromkeys(fields, "")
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
        if fields != original_fields or rows != before:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                                 dir=directory, suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    writer = csv.DictWriter(stream, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(rows)
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        for legacy_path in legacy_paths:
            legacy_path.unlink()
