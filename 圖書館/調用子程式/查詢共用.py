"""館藏與網路書店檢測共用的瀏覽器及搜尋結果工具。"""

import json
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selenium import webdriver
from selenium.common.exceptions import (NoSuchElementException, StaleElementReferenceException,
                                        TimeoutException, WebDriverException)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

if __package__:
    from .網頁載入 import ConnectionTimeout, get_with_retries
else:
    from 網頁載入 import ConnectionTimeout, get_with_retries

TARGET_URL = "https://aulib.asia.edu.tw/webpac/search.cfm"
RESULT_TITLE_SELECTOR = "#list .list_box .title ul li:last-child a"
RESULT_BOX_SELECTOR = "#list .list_box"
REQUIRED_POSITIONS = (1, 5, 10)
PRINT_BOOK_TYPE = "書目-語言資料,印刷品:單行本"
BOOK_TYPE_SELECTOR = ".product_info .product_info_content img[alt]"
SEARCH_RETRY_DELAYS = (5, 10)
OPERATION_DELAY = 1.25


def pace_operation() -> None:
    """在可觸發平台查詢的操作前留出間隔。"""
    time.sleep(OPERATION_DELAY)


def remaining_time(deadline: float, limit: float = 45) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutException("已達本次查詢或詳情的總等待上限")
    return min(limit, remaining)


def navigation_budget(driver, deadline: float, limit: float = 45) -> None:
    driver.set_page_load_timeout(remaining_time(deadline, limit))


def recover_search(operation, recoveries: list, deadline=None) -> str:
    """只恢復暫時性查詢錯誤；最多重查兩次，保留原因供報告追查。"""
    for attempt in range(len(SEARCH_RETRY_DELAYS) + 1):
        if deadline is not None:
            remaining_time(deadline)
        try:
            return operation()
        except (TimeoutException, ConnectionTimeout, RuntimeError) as exc:
            reason = str(exc).splitlines()[0] or type(exc).__name__
            transient = isinstance(exc, (TimeoutException, ConnectionTimeout)) or any(
                text in reason for text in ("error.html", "Service Unavailable", "未跳轉", "載入逾時")
            )
            if not transient or attempt == len(SEARCH_RETRY_DELAYS):
                raise
            delay = SEARCH_RETRY_DELAYS[attempt]
            if deadline is not None and deadline - time.monotonic() <= delay:
                raise
            recoveries.append({"attempt": attempt + 1, "reason": reason, "delay_s": delay})
            print(f"[!] 查詢暫時失敗：{reason}；{delay} 秒後重新查詢（{attempt + 1}/2）", flush=True)
            time.sleep(delay)


def wait_after_action(driver, action, ready, timeout: float) -> None:
    """click 已送出時即使 load 逾時，也只觀察原請求，不重送點擊。"""
    deadline = time.monotonic() + timeout
    try:
        action()
    except TimeoutException:
        print("[!] 導覽尚未完成，繼續等待本次操作的結果", flush=True)
    # action 可能剛好用完區段預算，但已載入可用 DOM。先檢查一次，
    # 避免把已到達的結果當成逾時，也不必再次點擊。
    try:
        if ready(driver):
            return
    except (NoSuchElementException, StaleElementReferenceException):
        # presence_of_element_located 等條件在節點尚未建立時會拋例外；
        # 與 WebDriverWait 的輪詢相同，應繼續等待而非提前判定失敗。
        pass
    WebDriverWait(driver, remaining_time(deadline, timeout), poll_frequency=0.5,
                  ignored_exceptions=(StaleElementReferenceException,)).until(ready)


def raise_if_error_page(driver) -> None:
    if urlsplit(driver.current_url).path.endswith("/error.html"):
        raise RuntimeError("圖書館搜尋結果頁發生錯誤（error.html）")
    if is_service_unavailable(driver):
        raise RuntimeError("搜尋結果頁回傳 Service Unavailable")


def save_report(path, results: list[dict]) -> None:
    if path is not None:
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)


def show_more_results(driver: webdriver.Chrome, deadline=None) -> str:
    # 目前頁面已足以測第 1/5/10 筆時，避免再送一次百筆查詢。
    if len(print_book_indices(driver)) >= max(REQUIRED_POSITIONS):
        return driver.current_url
    url = urlsplit(driver.current_url)
    params = dict(parse_qsl(url.query, keep_blank_values=True))
    if params.get("list_num") == "100" and params.get("current_page", "1") == "1":
        return driver.current_url
    params.update(list_num="100", current_page="1")
    expanded_url = urlunsplit((url.scheme, url.netloc, url.path, urlencode(params), url.fragment))
    pace_operation()
    get_with_retries(driver, expanded_url, ready=lambda d: bool(d.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR)),
                     deadline=deadline)
    raise_if_error_page(driver)
    WebDriverWait(driver, remaining_time(deadline, 20) if deadline is not None else 20).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, RESULT_TITLE_SELECTOR) or False
    )
    return driver.current_url


def print_book_indices(driver: webdriver.Chrome) -> list[int]:
    indices = []
    for index, box in enumerate(driver.find_elements(By.CSS_SELECTOR, RESULT_BOX_SELECTOR)):
        icons = box.find_elements(By.CSS_SELECTOR, BOOK_TYPE_SELECTOR)
        book_type = (icons[0].get_attribute("alt") or "").strip() if icons else ""
        if book_type == PRINT_BOOK_TYPE:
            indices.append(index)
            if len(indices) == max(REQUIRED_POSITIONS):
                break
        else:
            print(f"      略過搜尋結果第 {index + 1} 筆：{book_type or '未標示書目類型'}")
    return indices


def open_page(headless: bool = False, target_url: str = TARGET_URL,
              capture_network: bool = False, page_load_strategy: str = "eager") -> webdriver.Chrome:
    options = Options()
    # 預設等待 DOM；電子資源使用 none，由各功能自行確認實際內容與連線狀態。
    options.page_load_strategy = page_load_strategy
    if capture_network:
        options.set_capability("goog:loggingPrefs", {"performance": "ALL", "browser": "ALL"})
    if headless:
        options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)
    # 使用 Chrome 原生識別，避免固定舊版 UA 與實際版本／Client Hints 不一致。
    # 由 Selenium Manager 管理驅動，避免 .wdm 殘留鎖阻塞後續檢測。
    driver = webdriver.Chrome(options=options)
    if capture_network:
        try:
            driver.execute_cdp_cmd("Network.enable", {})
        except Exception:
            driver.quit()
            raise
    driver.execute_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
    print(f"[+] 正在開啟頁面：{target_url}")
    driver.set_page_load_timeout(45)
    try:
        get_with_retries(driver, target_url)
    except ConnectionTimeout:
        driver.quit()
        raise
    except WebDriverException as exc:
        driver.quit()
        if capture_network:
            raise RuntimeError("無法開啟電子資源網站，瀏覽器連線錯誤") from exc
        raise RuntimeError("無法開啟圖書館網站，請稍後再試或檢查網路") from None
    try:
        WebDriverWait(driver, 15).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        print(f"[+] 頁面載入成功！標題：{driver.title}")
    except Exception as exc:
        print(f"[!] 等待逾時：{exc}")
    return driver


def is_service_unavailable(driver: webdriver.Chrome) -> bool:
    return "Service Unavailable" in driver.page_source
