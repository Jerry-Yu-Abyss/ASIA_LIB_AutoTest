# 測試成功標準：
# 1. 從 10 個中文詞和 10 個英文詞中，各隨機抽出 1 個並在搜尋框查詢。
# 2. 略過非印刷品單行本；每次搜尋都能開啟第 1、5、10 筆符合條件的書目詳情頁。
# 3. 六筆書目都能成功開啟詳情頁，整體才算成功。

"""亞洲大學圖書館中英文詞搜尋測試。"""

import argparse
from pathlib import Path
import random
import sys
import time

from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from 圖書館.調用子程式.查詢共用 import (
    REQUIRED_POSITIONS,
    RESULT_TITLE_SELECTOR,
    TARGET_URL,
    is_service_unavailable,
    open_page,
    print_book_indices,
    pace_operation,
    navigation_budget,
    raise_if_error_page,
    recover_search,
    remaining_time,
    save_report,
    show_more_results,
    wait_after_action,
)
from 圖書館.調用子程式.網頁載入 import get_with_retries

CHINESE_WORDS = (
    "心理", "設計", "管理", "科技", "藝術",
    "文學", "歷史", "教育", "健康", "社會",
)
ENGLISH_WORDS = (
    "computer", "food", "history", "science", "music",
    "business", "health", "education", "design", "language",
)


def check_search(driver, language: str, word: str) -> dict:
    """在輸入框查詢一個詞，確認指定書目可開啟詳情頁。"""
    result = {
        "language": language,
        "word": word,
        "url": "",
        "books": {},
        "errors": [],
        "recoveries": [],
    }
    print(f"\n[{language}] 搜尋：{word}")
    search_deadline = time.monotonic() + 90

    def prepare_search():
        get_with_retries(driver, TARGET_URL, ready=lambda d: bool(d.find_elements(By.ID, "ss_keyword")),
                         deadline=search_deadline)
        search_input = WebDriverWait(driver, remaining_time(search_deadline, 20)).until(
            lambda d: d.find_element(By.ID, "ss_keyword")
        )
        search_input.clear()
        search_input.send_keys(word)
        if search_input.get_attribute("value") != word:
            raise RuntimeError("搜尋框輸入內容不符")

        before_url = driver.current_url
        pace_operation()
        navigation_budget(driver, search_deadline, 30)
        try:
            wait_after_action(driver, lambda: driver.find_element(
                By.CSS_SELECTOR, "#singalSearch input[name='searchBtn']"
            ).click(), lambda d: d.current_url != before_url, remaining_time(search_deadline, 30))
        except TimeoutException as exc:
            raise RuntimeError("按下搜尋後未跳轉") from exc
        raise_if_error_page(driver)
        WebDriverWait(driver, remaining_time(search_deadline, 20)).until(
            lambda d: d.find_elements(By.ID, "list")
        )
        return show_more_results(driver, deadline=search_deadline)

    def restore_results(deadline):
        if driver.current_url == result["url"] and driver.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR):
            return
        try:
            navigation_budget(driver, deadline, 15)
            wait_after_action(driver, driver.back, lambda d: d.current_url == result["url"]
                              and bool(d.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR)), remaining_time(deadline, 15))
        except TimeoutException:
            # 不依賴瀏覽器歷史中的錯誤／中繼頁；只載入已成功的結果 URL。
            pace_operation()
            get_with_retries(driver, result["url"], ready=lambda d: bool(d.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR)),
                             deadline=deadline)
            WebDriverWait(driver, remaining_time(deadline, 20)).until(lambda d: bool(d.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR)))
        raise_if_error_page(driver)

    try:
        result["url"] = recover_search(prepare_search, result["recoveries"], deadline=search_deadline)
        result_count = len(driver.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR))
        print(f"  搜尋結果：{result_count} 筆；網址：{result['url']}")

        eligible_indices = print_book_indices(driver)
        print(f"  符合印刷品單行本：{len(eligible_indices)} 筆")
        for position in REQUIRED_POSITIONS:
            if len(eligible_indices) < position:
                result["errors"].append(f"第 {position} 筆符合條件的印刷品單行本不存在")
                continue

            # 詳情頁偶爾載入逾時；最多點開兩次再判定。
            expected_name = ""
            detail_deadline = time.monotonic() + 60
            for attempt in (1, 2):
                try:
                    anchor = driver.find_elements(
                        By.CSS_SELECTOR, RESULT_TITLE_SELECTOR
                    )[eligible_indices[position - 1]]
                    book_name = (
                        anchor.get_attribute("title") or anchor.text or ""
                    ).strip()
                    if not book_name:
                        raise RuntimeError("書名為空")
                    if expected_name and expected_name != book_name:
                        raise RuntimeError("重試時書目順序已變動，停止點擊避免測錯資源")
                    expected_name = book_name
                    result["books"][position] = {
                        "name": book_name,
                        "opened": False,
                        "url": "",
                    }

                    before_detail_url = driver.current_url
                    pace_operation()
                    navigation_budget(driver, detail_deadline, 20)
                    try:
                        wait_after_action(driver, anchor.click,
                                          lambda d: d.current_url != before_detail_url, remaining_time(detail_deadline, 20))
                    except TimeoutException as exc:
                        raise RuntimeError("點擊書目後未跳轉") from exc
                    if is_service_unavailable(driver):
                        raise RuntimeError("書目詳情頁回傳 Service Unavailable")
                    if not driver.current_url.split("?", 1)[0].endswith("/webpac/content.cfm"):
                        raise RuntimeError("未開啟書目詳情頁")
                    # eager 導覽下網址改變不代表詳情 DOM 已可用。
                    WebDriverWait(driver, remaining_time(detail_deadline, 15)).until(lambda d: d.execute_script(
                        "return document.readyState !== 'loading' && !!document.body && document.body.innerText.trim().length > 0"
                    ))

                    result["books"][position]["url"] = driver.current_url
                    result["books"][position]["opened"] = True
                    print(f"  第 {position:>2} 筆：{book_name}；書目詳情頁已開啟")
                    break
                except Exception as exc:
                    reason = (
                        "書目詳情頁載入逾時"
                        if isinstance(exc, TimeoutException)
                        else str(exc).strip() or type(exc).__name__
                    )
                    if attempt == 2:
                        result["errors"].append(f"第 {position} 筆：{reason}")
                    else:
                        print(f"  第 {position:>2} 筆重試：{reason}")
                        # 每次恢復前讓平台喘息，避免連續重送同一詳情請求。
                        time.sleep(remaining_time(detail_deadline, 5))
                finally:
                    # 最後一筆成功後，下個關鍵字會直接開搜尋頁，毋須再載入結果。
                    if position != REQUIRED_POSITIONS[-1] or not result["books"].get(position, {}).get("opened"):
                        restore_results(detail_deadline)
    except Exception as exc:
        result["errors"].append(str(exc).strip() or type(exc).__name__)

    return result


def print_report(results: list[dict]) -> bool:
    def passed(result: dict) -> bool:
        return not result["errors"] and all(
            result["books"].get(position, {}).get("opened") for position in REQUIRED_POSITIONS
        )

    print("\n" + "=" * 55)
    print("  館藏查詢測試報告")
    print("=" * 55)
    for result in results:
        status = "PASS" if passed(result) else "FAIL"
        print(f"\n[{status}] {result['language']}：{result['word']}")
        for position in REQUIRED_POSITIONS:
            book = result["books"].get(position)
            if book:
                print(f"  第 {position:>2} 筆：{book['name']}")
                print(f"          詳情頁：{'已開啟' if book['opened'] else '未開啟'}")
            else:
                print(f"  第 {position:>2} 筆：未取得")
        for error in result["errors"]:
            print(f"  原因：{error}")
    all_passed = len(results) == 2 and all(passed(result) for result in results)
    print("\n" + ("[PASS] 中、英文查詢均通過" if all_passed else "[FAIL] 中、英文查詢未全部通過"))
    return all_passed


def main() -> int:
    parser = argparse.ArgumentParser(description="隨機抽取中英文詞搜尋並檢查書目詳情頁")
    parser.add_argument("--seed", type=int, help="固定隨機抽詞結果，方便重複測試")
    parser.add_argument("--headless", action="store_true", help="背景執行 Chrome")
    parser.add_argument("--non-interactive", action="store_true", help="完成後直接關閉瀏覽器")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    rng = random.Random(args.seed)
    selected = (
        ("中文", rng.choice(CHINESE_WORDS)),
        ("英文", rng.choice(ENGLISH_WORDS)),
    )
    print("本次抽中的詞：" + "、".join(f"{language} {word}" for language, word in selected))

    try:
        driver = open_page(headless=args.headless)
    except RuntimeError as exc:
        print(f"[FAIL] {exc}")
        return 1
    try:
        results = []
        for language, word in selected:
            results.append(check_search(driver, language, word))
            save_report(args.report_json, results)
        return 0 if print_report(results) else 1
    finally:
        if not args.headless and not args.non_interactive and sys.stdin.isatty():
            input("\n按 Enter 關閉瀏覽器...")
        driver.quit()


if __name__ == "__main__":
    raise SystemExit(main())
