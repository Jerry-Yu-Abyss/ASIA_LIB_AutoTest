"""需人工確認結果的共用回報規則，供檢測、通知及錯誤清單使用。"""
from __future__ import annotations


MANUAL_TEST = "需要人工測試"
VERIFICATION_MARKERS = (
    MANUAL_TEST, "安全驗證未完成", "認證跳轉未完成", "驗證未通過", "验证未通过",
    "機器人驗證", "机器人验证", "抵禦惡意機器人", "抵御恶意机器人",
    "安全驗證程序無法完成", "安全验证程序无法完成", "正在執行安全驗證",
    "安全驗證失敗", "安全验证失败", "人機驗證", "人机验证",
    "正在驗證您是否為真人", "正在验证您是否为真人",
    "please complete the security check", "please confirm you are a human",
    "enter the characters seen in the image", "verify you are human",
    "checking your browser", "performing security verification", "are you a robot",
    "human verification", "robot verification", "security verification failed",
)
INCOMPLETE_MARKERS = (
    "未檢查", "操作未完成", "檢測未完成", "連線失敗", "認證未完成",
    "資源登入未完成", "重新導向至登入頁", "找不到資源入口", "尚未完成連線檢查",
    "平台連線逾時", "瀏覽器連線錯誤", "點擊平台連結後未開啟頁面",
    "連線後仍停留館內網站", "目的頁尚未完成載入", "目的頁未穩定",
    "目的頁沒有可讀內容", "HTTP 408", "ERR_", "連線逾時", "執行超過",
    "HTTP 429", "請求受限", "請求過於頻繁",
)


def has_verification_message(value: str) -> bool:
    return any(marker in value.casefold() for marker in VERIFICATION_MARKERS)


def manual_test_required(item: dict) -> bool:
    values = [str(item.get(field) or "") for field in (
        "status", "page_condition", "connection_state", "connection_note", "reason")]
    if any(has_verification_message(value) for value in values):
        return True
    return item.get("success") is not True and any(
        marker in value for value in values for marker in INCOMPLETE_MARKERS)


def normalize_manual_result(item: dict) -> dict:
    """統一顯示人工測試，同時保留原始狀態與未完成原因。"""
    if not manual_test_required(item):
        return item
    result = dict(item)
    for field in ("status", "reason", "connection_note"):
        if result.get(field) and result[field] != MANUAL_TEST:
            result.setdefault(f"original_{field}", result[field])
    if result.get("status") != MANUAL_TEST and has_verification_message(
            str(result.get("status", "")) + str(result.get("page_condition", ""))):
        result.setdefault("verification_status", result.get("status", ""))
    result.update(success=False, status=MANUAL_TEST, reason=MANUAL_TEST,
                  connection_state=MANUAL_TEST, connection_note=MANUAL_TEST)
    return result
