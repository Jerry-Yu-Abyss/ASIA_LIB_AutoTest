# 測試成功標準：
# 1. 使用本機 JSON 的測試帳號登入，並完成驗證碼。
# 2. 從中文、英文各 10 個常見詞中各抽 1 個，在網路書店推薦頁查詢。
# 3. 實際點開每次搜尋的第 1、5、10 筆書目，確認對應書名及「推薦」按鈕可見。
# 4. 六筆均符合才算成功；全程不點擊「推薦」按鈕、不送出推薦。

"""網路書店推薦載入測試；驗證碼可手動輸入或透過 Tesseract 辨識。"""

import argparse
import json
from pathlib import Path
import random
import sys
import time
from urllib.parse import urlsplit, urlunsplit

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from .館藏查詢 import CHINESE_WORDS, ENGLISH_WORDS
from 圖書館.調用子程式.查詢共用 import (
    REQUIRED_POSITIONS, open_page, pace_operation, raise_if_error_page,
    navigation_budget, recover_search, remaining_time, save_report, wait_after_action,
)
from 圖書館.調用子程式.網頁載入 import get_with_retries

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "config" / "測試帳號.local.json"
RECOMMEND_URL = "https://aulib.asia.edu.tw/webpac/recommend.cfm"
BOOKSTORE_URL = "https://aulib.asia.edu.tw/webpac/recommend_book.cfm"
BOOK_LINKS = "a.add-recommend[href='pop_recommend.cfm']"
DETAIL_FRAME = "#colorbox iframe.cboxIframe[src*='pop_recommend.cfm']"
SEARCH_ATTEMPT_SECONDS = 90


def result_signature(driver):
    return tuple((clean_text(link.text), link.get_attribute("href"))
                 for link in driver.find_elements(By.CSS_SELECTOR, BOOK_LINKS))


def query_failure_snapshot(driver, started: float) -> dict:
    """僅保留頁面狀態及查詢欄位；診斷失敗不覆蓋原本的查詢錯誤。"""
    snapshot = {"elapsed_s": round(time.monotonic() - started, 3)}
    try:
        # CDP 評估不等待 WebDriver 的整頁導覽完成，並以一秒限制診斷本身。
        expression = """(() => {
            const keyword = document.getElementById('keyword');
            return {current_url: location.origin + location.pathname,
                    title: document.title.slice(0,200), ready_state: document.readyState,
                    keyword_value: keyword ? keyword.value.slice(0,100) : null,
                    book_count: document.querySelectorAll(SELECTOR).length};
        })()""".replace("SELECTOR", json.dumps(BOOK_LINKS))
        response = driver.execute_cdp_cmd("Runtime.evaluate", {
            "expression": expression, "returnByValue": True, "timeout": 1000,
        })
        state = response.get("result", {}).get("value") if isinstance(response, dict) else None
        if isinstance(state, dict):
            # 再次去除 query/fragment；不保存帳號、Cookie、標頭或網頁本文。
            url = urlsplit(str(state.get("current_url", "")))
            host = url.hostname or ""
            if ":" in host:
                host = f"[{host}]"
            if url.port:
                host += f":{url.port}"
            snapshot["current_url"] = urlunsplit((url.scheme, host, url.path, "", ""))
            snapshot.update({key: state.get(key) for key in ("title", "ready_state", "keyword_value", "book_count")})
    except Exception as exc:
        snapshot["diagnostic_error"] = type(exc).__name__
    return snapshot


def wait_search_results(driver, keyword, word: str, before, timeout: float, previous_link=None) -> None:
    """等同次提交的新結果安定；不會拿仍留在畫面的舊書目通過測試。"""
    stable_since, last_signature = None, None

    def ready(current):
        nonlocal stable_since, last_signature
        raise_if_error_page(current)
        try:
            replaced = EC.staleness_of(keyword)(current)
            fields = current.find_elements(By.ID, "keyword")
            if not fields or fields[0].get_attribute("value") != word:
                return False
            signature = result_signature(current)
            replaced_result = previous_link is not None and EC.staleness_of(previous_link)(current)
            # 背景 AJAX 完成不代表本次查詢已更新。相同內容的 AJAX 重繪
            # 必須至少替換原書目節點，才可接受未變動的書名清單。
            updated = replaced or replaced_result or signature != before
            if not updated or not signature or current.execute_script("return document.readyState") == "loading":
                stable_since = None
                return False
            if signature != last_signature or stable_since is None:
                last_signature, stable_since = signature, time.monotonic()
                return False
            return time.monotonic() - stable_since >= 1
        except StaleElementReferenceException:
            stable_since = None
            return False

    WebDriverWait(driver, timeout, poll_frequency=0.5).until(ready)


def clean_text(text: str) -> str:
    return " ".join(text.split())


def check_book(driver, position: int) -> dict:
    deadline = time.monotonic() + 35
    book = {"position": position, "name": "（未取得）", "loaded": False, "reason": "", "url": ""}
    links = driver.find_elements(By.CSS_SELECTOR, BOOK_LINKS)
    if len(links) < position:
        book["reason"] = "搜尋結果不足，該筆不存在"
        return book
    book["name"] = clean_text(links[position - 1].text)
    try:
        pace_operation()
        navigation_budget(driver, deadline, 15)
        # pop_recommend 是唯讀詳情；點擊逾時時沿用原有視窗等待，不重送。
        wait_after_action(driver, links[position - 1].click,
                          EC.presence_of_element_located((By.CSS_SELECTOR, DETAIL_FRAME)), remaining_time(deadline, 20))
        frame = driver.find_element(By.CSS_SELECTOR, DETAIL_FRAME)
        book["url"] = frame.get_attribute("src") or ""
        WebDriverWait(driver, remaining_time(deadline, 20)).until(EC.frame_to_be_available_and_switch_to_it((By.CSS_SELECTOR, DETAIL_FRAME)))
        WebDriverWait(driver, remaining_time(deadline, 20)).until(
            lambda d: clean_text(d.find_element(By.ID, "title").get_attribute("value") or "") == book["name"]
            and bool(book["name"])
        )
        # 僅讀取「推薦」按鈕的顯示狀態與文字，絕不可呼叫 click()。
        button = WebDriverWait(driver, remaining_time(deadline, 20)).until(EC.visibility_of_element_located((By.ID, "btn1")))
        if clean_text(button.text) != "推薦":
            raise RuntimeError("按鈕文字不是「推薦」")
        book["loaded"] = True
    except TimeoutException:
        book["reason"] = "書目視窗、對應書名或推薦按鈕未在時間內載入"
    except Exception as exc:
        book["reason"] = str(exc).splitlines()[0] or type(exc).__name__
    finally:
        driver.switch_to.default_content()
        dialogs = driver.find_elements(By.ID, "colorbox")
        if dialogs and dialogs[0].is_displayed():
            # 只按彈窗的關閉按鈕，回到原搜尋結果。
            try:
                cleanup_deadline = time.monotonic() + 10
                navigation_budget(driver, cleanup_deadline, 5)
                wait_after_action(driver, lambda: driver.find_element(By.ID, "cboxClose").click(),
                                  EC.invisibility_of_element_located((By.ID, "colorbox")),
                                  remaining_time(cleanup_deadline, 10))
            except TimeoutException:
                book["loaded"] = False
                book["reason"] = "書目視窗未能關閉，停止後續點擊以免操作重疊"
                book["cleanup_failed"] = True
    return book


def check_search(driver, language: str, word: str, timeout: int) -> dict:
    result = {"language": language, "word": word, "books": [], "error": "", "url": BOOKSTORE_URL,
              "recoveries": [], "query_diagnostics": []}
    print(f"\n[{language}] 搜尋：{word}（等待網路書店回應，最多 {timeout} 秒）", flush=True)
    started = time.monotonic()
    deadline = started + timeout
    def prepare_attempt():
        # 保留總預算給恢復：慢 POST 先觀察最多 90 秒，再退避後開新表單。
        # 重試不會延長整個詞的 deadline，也不重點仍在載入的原送出按鈕。
        attempt_deadline = min(deadline, time.monotonic() + min(SEARCH_ATTEMPT_SECONDS, timeout / 2))
        get_with_retries(driver, BOOKSTORE_URL, ready=lambda d: bool(d.find_elements(By.ID, "keyword")), deadline=attempt_deadline)
        keyword = WebDriverWait(driver, remaining_time(attempt_deadline, 20)).until(EC.visibility_of_element_located((By.ID, "keyword")))
        keyword.clear()
        keyword.send_keys(word)
        before = result_signature(driver)
        previous_links = driver.find_elements(By.CSS_SELECTOR, BOOK_LINKS)
        pace_operation()
        navigation_budget(driver, attempt_deadline, 45)
        try:
            driver.find_element(By.CSS_SELECTOR, "a[onclick='form1Submit();']").click()
        except TimeoutException:
            print("[!] 書店查詢仍在載入，繼續觀察同一次提交", flush=True)
        wait_search_results(driver, keyword, word, before, remaining_time(attempt_deadline, timeout),
                            previous_link=previous_links[0] if previous_links else None)
        return driver.current_url

    def prepare_search():
        try:
            return prepare_attempt()
        except Exception:
            snapshot = query_failure_snapshot(driver, started)
            snapshot["attempt"] = len(result["query_diagnostics"]) + 1
            result["query_diagnostics"].append(snapshot)
            raise

    try:
        result["url"] = recover_search(prepare_search, result["recoveries"], deadline=deadline)
        count = len(driver.find_elements(By.CSS_SELECTOR, BOOK_LINKS))
        print(f"  已載入 {count} 筆書目", flush=True)
        for position in REQUIRED_POSITIONS:
            book = check_book(driver, position)
            result["books"].append(book)
            status = "PASS" if book["loaded"] else "FAIL"
            print(f"  [{status}] 第 {position} 筆：{book['name']}；{book['reason'] or '推薦按鈕已載入（未點擊）'}", flush=True)
            if book.get("cleanup_failed"):
                result["error"] = book["reason"]
                break
    except TimeoutException:
        result["error"] = "網路書店查詢或頁面載入逾時"
    except Exception as exc:
        result["error"] = str(exc).splitlines()[0] or type(exc).__name__
    return result


def print_report(results: list[dict]) -> bool:
    passed = 0
    print("\n網路書店推薦簡易報告\n" + "=" * 55)
    for result in results:
        ok = not result["error"] and len(result["books"]) == 3 and all(b["loaded"] for b in result["books"])
        passed += int(ok)
        print(f"[{'PASS' if ok else 'FAIL'}] {result['language']}：{result['word']}")
        for book in result["books"]:
            print(f"  第 {book['position']} 筆：{book['name']}；{book['reason'] or '推薦按鈕已載入（未點擊）'}")
        if result["error"]:
            print(f"  原因：{result['error']}")
    print(f"查詢通過：{passed}/{len(results)}；推薦送出：0 筆")
    return len(results) == 2 and passed == 2


def main() -> int:
    parser = argparse.ArgumentParser(description="登入後抽取中英文詞，檢查書目推薦按鈕載入；不送出推薦")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--captcha-mode", choices=("manual", "tesseract", "paddleocr"))
    parser.add_argument("--seed", type=int)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--non-interactive", action="store_true", help="驗證碼失敗時直接回報，不等待人工輸入")
    parser.add_argument("--timeout", type=int, default=180, help="網路書店頁面載入上限秒數（預設 180）")
    parser.add_argument("--report-json", type=Path)
    args = parser.parse_args()
    if args.timeout < 30:
        parser.error("--timeout 至少為 30 秒")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    driver = None
    try:
        from 圖書館.調用子程式.帳號登入 import load_config, login, resolve_captcha_mode

        config = load_config(args.config)
        mode = resolve_captcha_mode(config, args.captcha_mode)
        rng = random.Random(args.seed)
        selected = (("中文", rng.choice(CHINESE_WORDS)), ("英文", rng.choice(ENGLISH_WORDS)))
        print("抽中的詞：" + "、".join(f"{language} {word}" for language, word in selected), flush=True)
        driver = open_page(headless=args.headless)
        # 外部書店回應由 wait_search_results 等待；單次導覽不占滿整個查詢預算。
        driver.set_page_load_timeout(45)
        login(driver, RECOMMEND_URL, config, mode, allow_manual_fallback=not args.non_interactive)
        results = []
        for language, word in selected:
            results.append(check_search(driver, language, word, args.timeout))
            save_report(args.report_json, results)
        return 0 if print_report(results) else 1
    except Exception as exc:
        print(f"[FAIL] {str(exc).splitlines()[0] or type(exc).__name__}")
        return 1
    finally:
        if driver is not None:
            driver.quit()


if __name__ == "__main__":
    raise SystemExit(main())
