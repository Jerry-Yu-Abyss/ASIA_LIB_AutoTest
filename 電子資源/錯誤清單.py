"""每次資源報錯各存一列，以批次及原始結果序號避免重讀重複寫入。"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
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
EVENT_FIELDS = ("報錯批次", "批次內序號")
TAIPEI = timezone(timedelta(hours=8))


def is_date_separator(row: dict) -> bool:
    values = [value for value in row.values() if value]
    return len(values) == 1 and re.fullmatch(r"以下為\d{1,2}/\d{1,2} 測試內容", values[0]) is not None


def dated_rows(rows: list[dict], fields: list[str]) -> list[dict]:
    """依原報錯日期插入分隔列，保留資源列的內容與先後順序。"""
    output = []
    previous_date = None
    for row in rows:
        value = row["首次報錯時間"] or row["最近報錯時間"]
        try:
            checked = datetime.fromisoformat(value)
            checked = checked.replace(tzinfo=TAIPEI) if checked.tzinfo is None else checked.astimezone(TAIPEI)
            date = checked.date()
        except ValueError:
            date = None
        if date is not None and date != previous_date:
            separator = dict.fromkeys(fields, "")
            separator[fields[0]] = f"以下為{date.month}/{date.day} 測試內容"
            output.append(separator)
        output.append(row)
        previous_date = date
    return output


def read_csv(path: Path, *, include_separators: bool = False) -> tuple[list[str], list[dict]]:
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
        return fields, rows if include_separators else [row for row in rows if not is_date_separator(row)]


def find_row(rows: list[dict], category: str, key: str, name: str) -> dict | None:
    candidates = [row for row in rows if row["資源類型"] == category]
    matches = [row for row in candidates if key and row["資源識別碼"] == key]
    if not matches:
        matches = [row for row in candidates if row["資源名稱"] == name
                   and (not key or not row["資源識別碼"])]
    return matches[0] if len(matches) == 1 else None


def is_resource_result(item: object) -> bool:
    """CSV 與 LINE 共用的資源篩選；流程異常不算資源報錯。"""
    return (isinstance(item, dict) and item.get("category") in CATEGORIES
            and bool(str(item.get("name") or "").strip())
            and str(item.get("name") or "").strip() not in ("清單或進度檢查", "檢測準備")
            and type(item.get("success")) is bool)


def matching_rows(rows: list[dict], category: str, key: str, name: str) -> list[dict]:
    """同一資源可有多次報錯；無識別碼時僅接受不歧義的同名資源。"""
    candidates = [row for row in rows if row["資源類型"] == category]
    same_name = [row for row in candidates if row["資源名稱"] == name]
    keys = {row["資源識別碼"] for row in same_name if row["資源識別碼"]}
    if key:
        return [row for row in candidates if row["資源識別碼"] == key
                or (row["資源名稱"] == name and not row["資源識別碼"] and not (keys - {key}))]
    return same_name if len(keys) <= 1 else []


def event_id(row: dict) -> tuple[str, str] | None:
    batch, sequence = row.get("報錯批次"), row.get("批次內序號")
    return (batch, sequence) if batch and sequence else None


def merge_legacy_rows(rows: list[dict], legacy: list[dict]) -> None:
    """清理中斷後可再次匯入，不重複累計已存在的歷史紀錄。"""
    for item in legacy:
        identity = event_id(item)
        row = (next((row for row in rows if event_id(row) == identity), None) if identity
               else find_row([row for row in rows if not event_id(row)],
                             item["資源類型"], item["資源識別碼"], item["資源名稱"]))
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
           checked_at: str | None = None, source: str = "") -> dict:
    """每筆失敗新增一列；歷史列保留，成功只更新恢復狀態與最近檢測欄位。"""
    directory = directory if directory is not None else DIRECTORY
    checked_at = checked_at or datetime.now(TAIPEI).isoformat(timespec="seconds")
    directory.mkdir(parents=True, exist_ok=True)
    # 所有分類共用同一份檔案與鎖；舊檔成功保存後才移除。
    with exclusive(ROOT / ".local" / "錯誤資源清單.lock"):
        path = directory / FILENAME
        original_fields, stored_rows = read_csv(path, include_separators=True) if path.exists() else ([], [])
        rows = [row.copy() for row in stored_rows if not is_date_separator(row)]
        fields = list(original_fields or FIELDS)
        for field in (*MANUAL_FIELDS, *EVENT_FIELDS):
            if field not in fields:
                fields.append(field)
        legacy_paths = [directory / f"{category}.csv" for category in CATEGORIES
                        if (directory / f"{category}.csv").exists()]
        for legacy_path in legacy_paths:
            legacy_fields, legacy_rows = read_csv(legacy_path)
            fields.extend(field for field in legacy_fields if field not in fields)
            merge_legacy_rows(rows, legacy_rows)
        # 舊版彙總列沒有事件序號，完整保留，不推測已被合併的過往報錯。
        for row in rows:
            for field in fields:
                row.setdefault(field, "")
        recorded = {event_id(row) for row in rows if event_id(row)}
        failure_count = 0
        for sequence, raw_item in enumerate(results, 1):
            if not isinstance(raw_item, dict):
                continue
            item = normalize_manual_result(raw_item)
            if not is_resource_result(item):
                continue
            category = item.get("category")
            name = str(item.get("name") or "").strip()
            key = item.get("resource_key") or ""
            previous = matching_rows(rows, category, key, name)
            if item["success"]:
                for row in previous:
                    if row["最近檢測時間"] > checked_at:
                        continue
                    if (row.get("報錯批次") == batch
                            and int(row["批次內序號"]) >= sequence):
                        # 重讀報告時，較早的成功不能恢復同批較晚的失敗。
                        continue
                    row.update({"資源識別碼": key or row["資源識別碼"], "追蹤狀態": "已恢復",
                                "最近檢測結果": "通過", "最近檢測時間": checked_at,
                                "最近檢測批次": batch})
                continue
            failure_count += 1
            identity = (batch, str(sequence))
            if identity in recorded:
                continue
            row = dict.fromkeys(fields, "")
            row.update({"資源識別碼": key, "資源類型": category, "資源名稱": name,
                        "清單筆次": str(item.get("position", "")),
                        "追蹤狀態": "待確認",
                        "最近檢測結果": MANUAL_TEST if item.get("status") == MANUAL_TEST else "未通過",
                        "最近檢測時間": checked_at, "最近檢測批次": batch,
                        "來源報告": source, "報錯批次": batch, "批次內序號": str(sequence),
                        "錯誤狀態": item.get("status", "未檢查"),
                        "HTTP狀態": str(item.get("http_status") or ""),
                        "失敗原因": item.get("reason", ""),
                        "連線註解": item.get("connection_note", ""),
                        "目的網址": clean_url(item.get("connection_url") or ""),
                        "首次報錯時間": checked_at, "最近報錯時間": checked_at,
                        "報錯次數": str(max((int(old["報錯次數"]) for old in previous), default=0) + 1)})
            # 較舊報告補存時，沿用已知的較新恢復狀態，不回退追蹤結果。
            latest = max(reversed(previous), key=lambda old: old["最近檢測時間"], default=None)
            if latest and latest["最近檢測時間"] > checked_at:
                for field in ("追蹤狀態", "最近檢測結果", "最近檢測時間", "最近檢測批次"):
                    row[field] = latest[field]
            rows.append(row)
            recorded.add(identity)
        output_rows = dated_rows(rows, fields)
        if fields != original_fields or output_rows != stored_rows:
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="",
                                                 dir=directory, suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    writer = csv.DictWriter(stream, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(output_rows)
                os.replace(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        for legacy_path in legacy_paths:
            legacy_path.unlink()
        return {"batch": batch, "failure_count": failure_count,
                "batch_rows": sum(row.get("報錯批次") == batch for row in rows),
                "total_rows": len(rows)}
