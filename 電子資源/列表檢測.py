"""四個電子資源列表各測接續的五筆資源連線，並記錄下次起點。"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode, urlsplit

from selenium.common.exceptions import (ElementClickInterceptedException, ElementNotInteractableException,
                                        InvalidSessionIdException,
                                        NoSuchWindowException, StaleElementReferenceException,
                                        TimeoutException, WebDriverException)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait

from 圖書館.調用子程式.帳號登入 import DEFAULT_CONFIG, load_config, resolve_captcha_mode
from 圖書館.調用子程式.查詢共用 import open_page
from 電子資源.登入檢測 import HOST, TARGET_URL, authenticated, submit_login
from 電子資源 import 進度, 錯誤清單
from 電子資源.連線結果 import MANUAL_TEST, has_verification_message, manual_test_required, normalize_manual_result
from 電子資源.操作觀測 import ACTIVE, OperationTrace, clean_url, click_event, event, observed, operation


PER_RUN = 5
PER_PAGE = 100
SORT_VALUE = "-mti.sort,-category"
CONTROL_ROW = ".row.g-2.g-lg-3.align-items-center"
RESOURCE_SELECTOR = "#content-list .link-main"
NAV_ALIASES = {"資料庫": "Databases", "電子期刊": "E-Journals",
               "電子書": "E-Books", "網路資源": "Website"}
CATEGORY_PATHS = {"資料庫": "/er/browse/db/", "電子期刊": "/er/browse/ej/",
                  "電子書": "/er/browse/eb/", "網路資源": "/er/browse/ir/"}
ERROR_TITLES = ("無法連上", "無法存取", "找不到網頁", "This site can’t be reached",
                "This site can't be reached", "Access Denied", "Forbidden", "Not Found",
                "Service Unavailable", "Bad Gateway")

UI_QUIET_MS = 400
POLL_SECONDS = 0.2
AUTH_WAIT_SECONDS = 100
RESOURCE_STABLE_SECONDS = 3
SERVICE_RETRY_SECONDS = 5
CHECKPOINT_TITLE_SEARCH_MIN_PAGES = 10

RESOURCE_STATE_SCRIPT = """
const n=performance.getEntriesByType('navigation')[0];
const visible=e=>!!(e.getClientRects().length && getComputedStyle(e).visibility!=='hidden');
return {url:location.href,title:document.title,body:(document.body?.innerText||'').slice(0,12000),
  ready:document.readyState,status:n?.responseStatus||0,document_id:performance.timeOrigin,
  browser_error:document.documentURI.startsWith('chrome-error://'),
  password:[...document.querySelectorAll('input[type=password]')].some(visible),
  captcha:[...document.querySelectorAll('iframe[src*="challenges.cloudflare.com"],iframe[src*="recaptcha/api2/bframe"],iframe[src*="hcaptcha.com/captcha"]')].some(visible),
  refresh:!!document.querySelector('meta[http-equiv="refresh" i]')};
"""

# 只追蹤館內清單的更新，不等待外部廣告或分析請求。
UI_STATE_SCRIPT = """
if (!window.__resourceUI) {
  const s = window.__resourceUI = {pending:0, requests:0, last:performance.now()};
  const relevant = raw => {try {const u=new URL(raw,location.href);
    return u.origin===location.origin && u.pathname.startsWith('/er/');} catch {return false;}};
  const begin = () => {s.pending++; s.requests++; s.last=performance.now();};
  const end = () => {s.pending=Math.max(0,s.pending-1); s.last=performance.now();};
  const fetch = window.fetch;
  window.fetch = function(...args) {
    if (!relevant(args[0]?.url || args[0])) return fetch.apply(this,args);
    begin(); try {return fetch.apply(this,args).finally(end);} catch(e) {end(); throw e;}
  };
  const open=XMLHttpRequest.prototype.open, send=XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open=function(method,url,...args) {
    this.__resourceRequest=relevant(url); return open.call(this,method,url,...args);
  };
  XMLHttpRequest.prototype.send=function(...args) {
    if (this.__resourceRequest) {begin(); this.addEventListener('loadend',end,{once:true});}
    try {return send.apply(this,args);} catch(e) {if(this.__resourceRequest) end(); throw e;}
  };
  new MutationObserver(records => {
    if(records.some(r => {const e=r.target.nodeType===1?r.target:r.target.parentElement;
      return e && (e.matches('#content-list, #search-count, #page_footer, .row.g-2.g-lg-3.align-items-center') ||
       e.closest('#content-list, #search-count, #page_footer, .row.g-2.g-lg-3.align-items-center'));}))
      s.last=performance.now();
  }).observe(document.documentElement,{subtree:true,childList:true,characterData:true,attributes:true});
}
const s=window.__resourceUI, n=performance.getEntriesByType('navigation')[0];
return {ready:document.readyState,pending:s.pending,requests:s.requests,
  quiet_ms:Math.round(performance.now()-s.last),
  resources:document.querySelectorAll('#content-list .link-main').length,
  scroll_y:Math.round(scrollY),viewport:[innerWidth,innerHeight],
  navigation:n?{response_ms:Math.round(n.responseEnd),dom_ms:Math.round(n.domContentLoadedEventEnd),
    load_ms:Math.round(n.loadEventEnd),status:n.responseStatus || 0}:null};
"""


def wait_ui_ready(driver, description: str, timeout: float = 20) -> None:
    """等待清單請求完成且 DOM 安定，避免只看到 select.value 就接續點擊。"""
    started = time.perf_counter()
    polls = 0
    state = {}
    def ready(current):
        nonlocal polls, state
        polls += 1
        try:
            state = current.execute_script(UI_STATE_SCRIPT)
            return (isinstance(state, dict) and state.get("ready") in ("interactive", "complete")
                    and state.get("pending") == 0 and state.get("quiet_ms", 0) >= UI_QUIET_MS)
        except StaleElementReferenceException:
            return False
    try:
        WebDriverWait(driver, timeout, poll_frequency=POLL_SECONDS).until(ready)
    except TimeoutException:
        event("wait_timeout", description=description, duration_s=round(time.perf_counter()-started, 3),
              polls=polls, state=state, url=clean_url(driver.current_url))
        raise RuntimeError(f"{description}等待頁面更新逾時") from None
    event("wait_ready", description=description, duration_s=round(time.perf_counter()-started, 3),
          polls=polls, state=state, url=clean_url(driver.current_url))


def reveal_navigation(driver, xpath: str) -> None:
    """捲回頁首並展開包含目標的收合選單，不點擊隱藏的連結。"""
    driver.execute_script("window.scrollTo({top:0,left:0,behavior:'instant'});")
    for toggle in driver.find_elements(By.CSS_SELECTOR, "[data-bs-toggle='collapse'], [data-toggle='collapse']"):
        try:
            selector = toggle.get_attribute("data-bs-target") or toggle.get_attribute("data-target")
            if not selector or not selector.startswith("#") or not toggle.is_displayed():
                continue
            panels = driver.find_elements(By.CSS_SELECTOR, selector)
            if panels and panels[0].find_elements(By.XPATH, "." + xpath) and not panels[0].is_displayed():
                with click_event("展開分類導覽列"):
                    toggle.click()
                event("recovery", description="已展開收合的分類導覽列")
        except StaleElementReferenceException:
            continue


def same_site(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == HOST and not parts.username


def controls(driver):
    try:
        for row in driver.find_elements(By.CSS_SELECTOR, CONTROL_ROW):
            selects = row.find_elements(By.TAG_NAME, "select")
            sort = next((element for element in selects if element.find_elements(
                By.CSS_SELECTOR, f"option[value='{SORT_VALUE}']")), None)
            size = next((element for element in selects if element.find_elements(
                By.CSS_SELECTOR, f"option[value='{PER_PAGE}']")), None)
            if sort is not None and size is not None:
                return row, sort, size
    except StaleElementReferenceException:
        pass
    return None


def click_fresh(driver, xpath: str, description: str) -> None:
    """重新取得選單元素；固定選單擋住點擊時在該連結上觸發 click。"""
    wait_ui_ready(driver, description)
    if description.endswith(("導覽列", "題名瀏覽")):
        reveal_navigation(driver, xpath)
    attempts = 0
    def attempt(current):
        nonlocal attempts
        attempts += 1
        try:
            links = current.find_elements(By.XPATH, xpath)
            link = next((element for element in links if element.is_displayed()), None)
            if link is None:
                return False
            prepare_click(current, link, description)
            try:
                with click_event(description):
                    link.click()
            except ElementClickInterceptedException:
                # 捲動後固定導覽列仍可能把 Selenium 的點擊座標推到畫面外。
                link = current.find_element(By.XPATH, xpath)
                prepare_click(current, link, description)
                with click_event(description, "javascript"):
                    current.execute_script("arguments[0].click();", link)
                event("recovery", description=description, cause="ElementClickInterceptedException")
            return True
        except (StaleElementReferenceException, ElementNotInteractableException):
            event("retry", description=description, attempt=attempts)
            return False
    try:
        WebDriverWait(driver, 15, poll_frequency=POLL_SECONDS).until(attempt)
    except TimeoutException:
        event("wait_timeout", description=description, attempts=attempts,
              url=clean_url(driver.current_url), navigation=driver.execute_script("""
                const found=document.evaluate(arguments[0],document,null,XPathResult.ORDERED_NODE_SNAPSHOT_TYPE,null);
                const links=Array.from({length:found.snapshotLength},(_,i)=>found.snapshotItem(i));
                return {matched:links.length,visible:links.filter(e=>!!e.getClientRects().length).length,
                  viewport:[innerWidth,innerHeight],scroll_y:Math.round(scrollY),
                  collapsed:[...document.querySelectorAll('.navbar-collapse')].map(e=>({
                    id:e.id,display:getComputedStyle(e).display,classes:e.className}))};
              """, xpath))
        raise RuntimeError(f"無法點擊{description}") from None


def prepare_click(driver, link, description: str) -> None:
    """停用 smooth 捲動，等元素位置穩定且點擊中心未被遮住。"""
    driver.execute_script(
        "arguments[0].scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});", link)
    previous = None
    last = {}
    def stable(current):
        nonlocal previous, last
        last = current.execute_script("""
          const e=arguments[0],r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;
          const hit=document.elementFromPoint(x,y);
          return {rect:[r.x,r.y,r.width,r.height].map(Math.round),
            clear:!!hit && (e===hit || e.contains(hit)),
            blocker:hit?hit.tagName+'.'+String(hit.className).slice(0,120):'outside viewport'};
        """, link)
        rect = last.get("rect")
        result = last.get("clear") and rect == previous and rect is not None
        previous = rect
        return result
    try:
        WebDriverWait(driver, 5, poll_frequency=POLL_SECONDS).until(stable)
    except TimeoutException:
        event("click_blocked", description=description, state=last)
        raise ElementNotInteractableException(f"{description}位置不穩定或被遮擋") from None
    event("click_target_ready", description=description, state=last)


def category_ready(driver, name: str) -> bool:
    """分類連結是獨立網址；先確認網址，再讀取當頁的控件。"""
    return (urlsplit(driver.current_url).path.rstrip("/") == CATEGORY_PATHS[name].rstrip("/")
            and bool(controls(driver)))


@observed("進入分類")
def open_category(driver, name: str) -> None:
    event("category_start", category=name)
    wait_ui_ready(driver, f"{name}分類切換前")
    if category_ready(driver, name):
        return
    nav_item = ("//*[contains(concat(' ', normalize-space(@class), ' '), ' nav-item ') and "
                f".//a[normalize-space()='{name}' or normalize-space()='{NAV_ALIASES[name]}']]")
    nav = nav_item + f"//a[normalize-space()='{name}' or normalize-space()='{NAV_ALIASES[name]}']"
    click_fresh(driver, nav, f"{name}導覽列")
    try:
        WebDriverWait(driver, 12).until(lambda d: category_ready(d, name))
    except TimeoutException:
        # 有些主選單先展開子選單，題名瀏覽才會進入完整清單。
        submenu = (nav_item + "//a[normalize-space()='題名瀏覽' or normalize-space()='瀏覽題名' "
                   "or normalize-space()='Browse Title']")
        if not driver.find_elements(By.XPATH, submenu):
            raise RuntimeError(f"{name} 選單沒有進入結果列表") from None
        click_fresh(driver, submenu, f"{name}題名瀏覽")
        try:
            WebDriverWait(driver, 20).until(lambda d: category_ready(d, name))
        except TimeoutException:
            raise RuntimeError(f"{name} 清單未完成更新") from None
    if not same_site(driver.current_url):
        raise RuntimeError(f"{name} 清單跳至非預期網站")
    wait_ui_ready(driver, f"{name}分類載入")


@observed("設定下拉選單")
def set_dropdown(driver, index: int, value: str, description: str) -> None:
    wait_ui_ready(driver, f"{description}設定前")
    def apply(current):
        try:
            found = controls(current)
            if not found:
                return False
            element = found[index]
            if element.get_attribute("value") == value:
                return True
            with click_event(description):
                Select(element).select_by_value(value)
        except StaleElementReferenceException:
            pass
        return False
    try:
        WebDriverWait(driver, 20).until(apply)
    except TimeoutException:
        raise RuntimeError(f"{description}設定未成功更新") from None
    wait_ui_ready(driver, f"{description}設定後")


def control_values(driver) -> bool:
    try:
        found = controls(driver)
        return bool(found and found[1].get_attribute("value") == SORT_VALUE
                    and found[2].get_attribute("value") == str(PER_PAGE))
    except StaleElementReferenceException:
        return False


@observed("設定列表")
def select_controls(driver, *, allow_duplicate_keys: bool = False, allow_empty: bool = False) -> int:
    set_dropdown(driver, 1, SORT_VALUE, "排序")
    set_dropdown(driver, 2, str(PER_PAGE), "每頁筆數")
    choose_list_view(driver)
    if allow_empty and read_total(driver) == 0:
        return 0
    total = result_total(driver)
    if total > PER_PAGE:
        go_to_page(driver, 1, allow_duplicate_keys=allow_duplicate_keys)
    try:
        WebDriverWait(driver, 20).until(
            lambda d: len(visible_resources(d)) == min(read_total(d) or total, PER_PAGE))
    except TimeoutException:
        raise RuntimeError(f"列表連線入口未更新至預期筆數（目前 {len(visible_resources(driver))} 筆）") from None
    try:
        WebDriverWait(driver, 20).until(control_values)
    except TimeoutException:
        raise RuntimeError("切換列表後排序或每頁顯示設定未保留")
    if not allow_duplicate_keys:
        validate_page(driver)
    return total


@observed("設定列表檢視")
def choose_list_view(driver) -> None:
    """網站用 label[for=bookInfo-list] 切換列表，對應的 radio 表示選取狀態。"""
    selector = 'label.btn.btn-outline-accessory.btn-sm[for="bookInfo-list"]'
    wait_ui_ready(driver, "切換列表檢視前")
    def attempt(current):
        try:
            found = controls(current)
            if not found:
                return False
            labels = [element for element in found[0].find_elements(By.CSS_SELECTOR, selector)
                      if element.is_displayed()]
            if not labels:
                labels = [element for element in current.find_elements(By.CSS_SELECTOR, selector)
                          if element.is_displayed()]
            if len(labels) != 1:
                return False
            if current.find_element(By.ID, "bookInfo-list").is_selected():
                return True
            prepare_click(current, labels[0], "列表檢視")
            with click_event("列表檢視"):
                labels[0].click()
        except StaleElementReferenceException:
            return False
        return False
    try:
        WebDriverWait(driver, 10).until(attempt)
    except TimeoutException:
        raise RuntimeError("找不到列表檢視標籤或列表檢視未成功啟用") from None
    wait_ui_ready(driver, "切換列表檢視後")


def visible_resources(driver) -> list:
    try:
        return [element for element in driver.find_elements(By.CSS_SELECTOR, RESOURCE_SELECTOR)
                if element.is_displayed()]
    except StaleElementReferenceException:
        return []


def read_total(driver) -> int | None:
    try:
        counts = driver.find_elements(By.ID, "search-count")
        if counts:
            count = counts[0].text.strip().replace(",", "")
            if count.isdigit():
                return int(count)
        content = driver.find_element(By.TAG_NAME, "body").text
    except StaleElementReferenceException:
        return None
    match = re.search(r"(?:查詢結果|Search Results|Results?)\s*[:：]?\s*([\d,]+)\s*(?:筆|records?)",
                      content, flags=re.IGNORECASE)
    return int(match[1].replace(",", "")) if match else None


def result_total(driver) -> int:
    try:
        return WebDriverWait(driver, 20).until(lambda current: read_total(current))
    except TimeoutException:
        if read_total(driver) == 0:
            raise RuntimeError("清單沒有資源可供測試") from None
        raise RuntimeError("無法讀取清單總筆數，已停止以免使用過期結果")


def identity(link, *, prefer_full_title: bool = False) -> tuple[str, str]:
    """用每筆 .link-main 的名稱與識別資料保護下一次的接續位置。"""
    full_title = link.get_attribute("title") if prefer_full_title else None
    title = (full_title or link.text.strip() or link.get_attribute("title") or link.get_attribute("aria-label") or "").strip()
    stable = (link.get_attribute("data-id") or link.get_attribute("data-article-id")
              or link.get_attribute("href") or "").strip()
    if not title or not stable:
        raise RuntimeError("資源連線入口缺少名稱或識別資料，進度未前進")
    raw = f"{title}\n{stable}"
    return title, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def item_at(driver, position: int) -> tuple[object, str, str]:
    index = (position - 1) % PER_PAGE
    def locate(current):
        try:
            resources = visible_resources(current)
            if index >= len(resources):
                return False
            item = resources[index]
            title, key = identity(item)
            return item, title, key
        except StaleElementReferenceException:
            return False
    try:
        return WebDriverWait(driver, 20).until(locate)
    except TimeoutException:
        raise RuntimeError(f"清單找不到穩定的第 {position} 筆") from None


def validate_page(driver) -> None:
    def read_keys(current):
        try:
            resources = visible_resources(current)
            return [identity(element)[1] for element in resources] if resources else False
        except StaleElementReferenceException:
            return False
    try:
        keys = WebDriverWait(driver, 30).until(read_keys)
    except TimeoutException:
        raise RuntimeError("清單持續更新，無法確認項目順序") from None
    if len(set(keys)) != len(keys):
        raise RuntimeError("清單存在無法區分的重複項目，已停止以免跳筆")


def page_input(driver):
    footer = [element for element in driver.find_elements(
        By.CSS_SELECTOR, "#page_footer .change-page input[type='number']") if element.is_displayed()]
    if len(footer) == 1:
        return footer[0]
    inputs = [e for e in driver.find_elements(By.XPATH,
        "//input[@type='number' or @type='text' or @inputmode='numeric' or contains(@aria-label,'頁數')]")
        if e.is_displayed() and (e.get_attribute("value") or "").isdigit()]
    matches = [e for e in inputs if any(token in " ".join((e.get_attribute("aria-label") or "",
               e.get_attribute("title") or "", e.find_element(By.XPATH, "./..").text))
               for token in ("頁", "Page", "page"))]
    if len(matches) == 1:
        return matches[0]
    if len(inputs) == 1:
        return inputs[0]
    raise RuntimeError("找不到唯一的頁數輸入欄位")


@observed("切換頁碼")
def go_to_page(driver, page: int, *, allow_duplicate_keys: bool = False) -> None:
    wait_ui_ready(driver, f"第{page}頁切換前")
    if page == 1 and result_total(driver) <= PER_PAGE:
        return
    field = page_input(driver)
    if field.get_attribute("value") == str(page):
        return
    before = identity(visible_resources(driver)[0])[1]
    # 網站以 change 事件查詢；clear() 會先送出空白頁碼，造成兩次查詢競態。
    # 全選後直接覆寫，讓 Enter 失焦時只提交一次完整頁碼。
    with click_event("送出頁碼", "keyboard"):
        field.send_keys(Keys.CONTROL, "a", Keys.NULL, str(page), Keys.ENTER)
    wait_ui_ready(driver, f"第{page}頁載入")
    def page_loaded(current):
        try:
            resources = visible_resources(current)
            total = read_total(current)
            return (resources and total is not None
                    and page_input(current).get_attribute("value") == str(page)
                    and identity(resources[0])[1] != before
                    and len(resources) == min(max(total - (page - 1) * PER_PAGE, 0), PER_PAGE))
        except StaleElementReferenceException:
            return False
    try:
        WebDriverWait(driver, 20, poll_frequency=POLL_SECONDS).until(page_loaded)
    except TimeoutException:
        raise RuntimeError(f"無法確認已切換到第 {page} 頁") from None
    if not allow_duplicate_keys:
        validate_page(driver)


@observed("準備分類列表")
def prepare(driver, category: str, position: int, *, has_checkpoint: bool = False) -> int:
    stage = "進入分類"
    try:
        open_category(driver, category)
        stage = "設定列表"
        total = select_controls(driver, allow_duplicate_keys=has_checkpoint, allow_empty=has_checkpoint)
        if not total:
            raise CheckpointError(f"{category}目前沒有資源，找不到原第 {position} 筆檢查點的資源識別碼")
        if position > total:
            if not has_checkpoint:
                raise RuntimeError(f"第 {position} 筆超出目前 {total} 筆，請檢查進度")
            position = total
        if position > PER_PAGE:
            stage = "切換頁碼"
            go_to_page(driver, (position - 1) // PER_PAGE + 1, allow_duplicate_keys=has_checkpoint)
        return total
    except CheckpointError:
        raise
    except Exception as exc:
        detail = (str(exc).splitlines() or [type(exc).__name__])[0]
        event("preparation_failure", category=category, stage=stage,
              error_type=type(exc).__name__, url=clean_url(driver.current_url))
        raise RuntimeError(f"{category}{stage}失敗：{detail}") from exc


def configured(driver, page: int) -> bool:
    try:
        if not control_values(driver):
            return False
        if page > 1 and page_input(driver).get_attribute("value") != str(page):
            return False
        return bool(visible_resources(driver))
    except StaleElementReferenceException:
        return False


class CheckpointError(RuntimeError):
    """目前清單無法確認唯一的已測資源。"""


def checkpoint_matches(driver, page: int, total: int, key: str, *, search_results: bool = False) -> list[tuple[int, str]]:
    wait_ui_ready(driver, f"第{page}頁檢查點比對")
    offset = (page - 1) * PER_PAGE
    expected = min(total - offset, PER_PAGE)

    def read_page(current):
        try:
            if not control_values(current) or read_total(current) != total:
                return None
            if total > PER_PAGE and page_input(current).get_attribute("value") != str(page):
                return None
            links = visible_resources(current)
            if len(links) != expected:
                return None
            if not search_results:
                return tuple(identity(link) for link in links)
            # 題名搜尋可能截短可見名稱，保留完整題名與原識別資料來核對。
            rows = []
            for link in links:
                full_identity = identity(link, prefer_full_title=True)
                rows.append(full_identity if full_identity[1] == key else identity(link))
            return tuple(rows)
        except StaleElementReferenceException:
            return None

    try:
        rows = WebDriverWait(driver, 20, poll_frequency=POLL_SECONDS).until(read_page)
    except TimeoutException:
        raise CheckpointError(f"清單更新或載入未完成，無法核對第 {page} 頁的檢查點") from None
    return [(offset + index, title) for index, (title, found_key) in enumerate(rows, 1) if found_key == key]


def title_checkpoint_count(driver, category: str, title: str, key: str) -> int:
    """用網站的題名查詢縮小範圍，每筆仍以原資源識別碼比對。"""
    code = CATEGORY_PATHS[category].rstrip("/").rsplit("/", 1)[1]
    search_path = f"/er/search/{code}/"
    params = urlencode({"query_term": title, "query_field": "ti", "query_op": "", "match_type": "phrase",
                        "order_by": SORT_VALUE})
    origin = driver.current_window_handle
    driver.switch_to.new_window("tab")
    try:
        driver.get(f"https://{HOST}{search_path}?{params}")
        WebDriverWait(driver, 20).until(lambda d: same_site(d.current_url)
                                        and urlsplit(d.current_url).path == search_path
                                        and read_total(d) is not None)
        wait_ui_ready(driver, "檢查點題名查詢")
        if read_total(driver) == 0:
            return 0
        total = select_controls(driver, allow_duplicate_keys=True, allow_empty=True)
        count = 0
        for page in range(1, (total + PER_PAGE - 1) // PER_PAGE + 1):
            if page > 1:
                go_to_page(driver, page, allow_duplicate_keys=True)
            count += len(checkpoint_matches(driver, page, total, key, search_results=True))
            if count > 1:
                break
        return count
    except TimeoutException as exc:
        raise CheckpointError(f"{category}題名查詢逾時，無法確認檢查點是否唯一") from exc
    finally:
        driver.close()
        driver.switch_to.window(origin)


def recover_checkpoint(driver, category: str, record: dict, page: int, total: int) -> tuple[int, str]:
    last, key = record["last_completed"], record["last_key"]
    pages = (total - 1) // PER_PAGE + 1
    by_distance = sorted(range(1, pages + 1), key=lambda candidate: abs(candidate - page))
    matches = []
    title_count = None
    for candidate in by_distance:
        if candidate != page:
            go_to_page(driver, candidate, allow_duplicate_keys=True)
        matches.extend(checkpoint_matches(driver, candidate, total, key))
        if len(matches) > 1:
            break
        if pages >= CHECKPOINT_TITLE_SEARCH_MIN_PAGES and title_count is None:
            title = matches[0][1] if matches else record.get("last_title")
            if title:
                title_count = title_checkpoint_count(driver, category, title, key)
                if title_count > 1 or (title_count == 0 and not matches):
                    break
        if matches and title_count == 1:
            break

    if len(matches) > 1 or (title_count or 0) > 1:
        raise CheckpointError(f"{category}原第 {last} 筆檢查點找到多筆相同資源識別碼，請檢查清單")
    if not matches:
        raise CheckpointError(f"{category}找不到原第 {last} 筆檢查點的資源識別碼，請檢查清單")
    position, title = matches[0]
    found_page = (position - 1) // PER_PAGE + 1
    go_to_page(driver, found_page, allow_duplicate_keys=True)
    if checkpoint_matches(driver, found_page, total, key) != [(position, title)]:
        raise CheckpointError(f"{category}清單在核對檢查點期間變動，請重新檢測")
    return position, title


def opened_page(driver, origin: str, handles: set[str]) -> bool:
    """只確認導覽已開始；內容與認證跳轉由 wait_resource_result 持續觀察。"""
    WebDriverWait(driver, 25).until(lambda d: len(d.window_handles) > len(handles) or d.current_url != origin)
    extra = set(driver.window_handles) - handles
    if extra:
        driver.switch_to.window(next(iter(extra)))
    return bool(extra)


def classify_connection_page(page: dict) -> dict:
    """驗證受阻優先回報人工測試，其餘頁面依 HTTP 回應判斷連線。"""
    url = page.get("url", "")
    title = page.get("title", "").strip()
    body = page.get("body", "").strip()
    raw_status = page.get("status", 0)
    http = int(raw_status) if isinstance(raw_status, (int, float)) else 0
    result = {"success": False, "status": "目的頁尚未完成載入",
              "connection_url": clean_url(url), "http_status": http}
    def outcome(status, success=False):
        value = {**result, "status": status, "success": success}
        if status in ("安全驗證未完成", "認證跳轉未完成"):
            value["page_condition"] = status
        return normalize_manual_result(value)
    if page.get("browser_error") or url.startswith("chrome-error://"):
        return outcome("瀏覽器連線錯誤")
    if not url or url.startswith("about:"):
        return outcome("目的頁尚未完成載入")
    parts = urlsplit(url)
    path = parts.path.rstrip("/").casefold()
    challenge_titles = ("client challenge", "just a moment", "請稍候", "are you a robot",
                        "verify you are human", "attention required!")
    challenge = (page.get("captcha") or any(x in title.casefold() for x in challenge_titles)
                 or has_verification_message(title + "\n" + body))
    if challenge:
        return outcome("安全驗證未完成")
    if same_site(url):
        return outcome("認證跳轉未完成" if path in ("/login", "/user/login") or
                       path.startswith("/er/geter/") else "連線後仍停留館內網站")
    login = (page.get("password") or path in ("/login", "/user/login", "/signin", "/sign-in", "/account/login")
             or path.startswith(("/shibboleth.sso/", "/saml/", "/oauth/authorize")))
    # 等待中介頁繼續轉址，避免在抵達安全驗證頁前就提前通過。
    host = (parts.hostname or "").casefold()
    if (host in ("doi.org", "dx.doi.org") or host.startswith(("doi-org.erm.", "dx-doi-org.erm."))
            or page.get("refresh") or title.casefold().startswith(("redirecting", "正在轉址"))):
        return outcome("認證跳轉未完成")
    if http == 200:
        # 連線檢測以目前目的文件的 HTTP 回應為準；保留驗證狀況供報告說明。
        condition = ("資源登入未完成" if login else "目的頁沒有可讀內容" if not body else "")
        return {**outcome("HTTP 200", True), **({"page_condition": condition} if condition else {})}
    if login:
        return outcome("資源登入未完成")
    if http >= 400:
        return outcome(f"HTTP {http}")
    if any(error.casefold() in title.casefold() for error in ERROR_TITLES):
        return outcome(title[:80])
    if page.get("ready") != "complete" or (http != 0 and not 200 <= http < 300):
        return outcome("目的頁尚未完成載入")
    if not body:
        return outcome("目的頁沒有可讀內容")
    return outcome(f"HTTP {http}" if http else "頁面已載入（HTTP 狀態不可得）", True)


def connection_result(driver) -> dict:
    return classify_connection_page(driver.execute_script(RESOURCE_STATE_SCRIPT))


def wait_resource_result(driver, timeout: float = AUTH_WAIT_SECONDS,
                         stable_seconds: float = RESOURCE_STABLE_SECONDS) -> dict:
    """保留同一分頁等待跳轉；驗證期限內未解除時回報需要人工測試。"""
    print(f"{timeout:g}秒內等待網頁回應...", flush=True)
    started = time.monotonic()
    stable_since = None
    previous = None
    history = []
    last_signature = None
    service_error_since = None
    retry_count = 0
    outcome = {"success": False, "status": "目的頁尚未完成載入", "connection_url": ""}
    while True:
        try:
            page = driver.execute_script(RESOURCE_STATE_SCRIPT)
            now = time.monotonic()
            outcome = classify_connection_page(page)
            # 觀察紀錄保留內容變化；HTTP 200 連線判定只要求目前文件與回應安定。
            signature = (outcome["connection_url"], outcome["status"], outcome.get("http_status"),
                         page.get("title", ""), page.get("document_id"),
                         " ".join(page.get("body", "").split())[:500])
            stable_signature = ((outcome["connection_url"], outcome.get("http_status"), page.get("document_id"))
                                if outcome["success"] and outcome.get("http_status") == 200 else signature)
            if signature != last_signature:
                record = {"elapsed_s": round(now-started, 3),
                          **outcome}
                if len(history) < 50:
                    history.append(record)
                event("resource_observation", **record)
                last_signature = signature
            if outcome["success"]:
                if stable_signature != previous:
                    stable_since = now
                if (stable_since is not None and now-stable_since >= stable_seconds
                        and now-started <= timeout):
                    return {**outcome, "authentication_wait_s": round(time.monotonic()-started, 3),
                            "connection_observations": history}
            else:
                stable_since = None
            if outcome["status"] == "HTTP 503":
                if service_error_since is None:
                    service_error_since = now
                if (retry_count == 0 and now-service_error_since >= SERVICE_RETRY_SECONDS
                        and timeout-(now-started) > stable_seconds + SERVICE_RETRY_SECONDS):
                    # 暫時服務錯誤只重載同一目的頁一次，不重點館內入口。
                    retry_count += 1
                    event("resource_retry", status="HTTP 503", attempt=retry_count,
                          url=outcome["connection_url"])
                    driver.execute_cdp_cmd("Page.reload", {"ignoreCache": True})
                    stable_since = previous = None
                    continue
            else:
                service_error_since = None
            previous = stable_signature
        except (StaleElementReferenceException, WebDriverException) as exc:
            if isinstance(exc, NoSuchWindowException) or browser_session_lost(exc):
                raise
            # 導覽切換時 execution context 可能短暫消失，不能沿用先前的成功候選。
            stable_since = previous = None
            if outcome.get("status") != MANUAL_TEST:
                outcome = {"success": False, "status": "目的頁尚未完成載入",
                           "connection_url": outcome["connection_url"]}
        remaining = timeout - (time.monotonic()-started)
        if remaining <= 0:
            if outcome["success"]:
                outcome = {**outcome, "success": False, "status": "目的頁未穩定"}
            event("resource_wait_timeout", status=outcome["status"],
                  url=outcome["connection_url"], duration_s=round(time.monotonic()-started, 3))
            return {**normalize_manual_result(outcome), "authentication_wait_s": round(time.monotonic()-started, 3),
                    "connection_observations": history}
        time.sleep(min(POLL_SECONDS, remaining))


class BeforeClickStale(RuntimeError):
    """尚未點擊平台，可安全重新定位同一筆；點擊後的例外不重送。"""


@observed("資源連線")
def check_connection(driver, link, title: str) -> dict:
    """僅點擊當筆列表的 .link-main，檢查實際開啟的系統平台。"""
    origin = driver.current_url
    original_handle = driver.current_window_handle
    handles = set(driver.window_handles)
    try:
        href = link.get_attribute("href") or ""
        prepare_click(driver, link, "資源平台")
    except StaleElementReferenceException as exc:
        raise BeforeClickStale("清單在點擊前更新") from exc
    target = urlsplit(href)._replace(query="", fragment="").geturl()
    try:
        try:
            try:
                with click_event("資源平台"):
                    link.click()
            except ElementClickInterceptedException:
                prepare_click(driver, link, "資源平台")
                with click_event("資源平台", "javascript"):
                    driver.execute_script("arguments[0].click();", link)
                event("recovery", description="資源平台", cause="ElementClickInterceptedException")
        except TimeoutException:
            # 點擊後等待 load 逾時仍可能正處理認證，繼續觀察已開啟的分頁。
            event("resource_navigation_timeout", url=target)
        except WebDriverException as exc:
            error = re.search(r"net::(ERR_[A-Z0-9_]+)", str(exc))
            if error:
                return normalize_manual_result({"success": False, "status": f"瀏覽器連線錯誤：{error[1]}",
                                                "connection_url": target})
            raise
        try:
            opened_page(driver, origin, handles)
        except TimeoutException:
            return normalize_manual_result({"success": False, "status": "點擊平台連結後未開啟頁面",
                                            "connection_url": target})
        outcome = wait_resource_result(driver)
        if outcome["connection_url"].startswith("chrome-error://") and target:
            outcome["connection_url"] = target
        return outcome
    finally:
        for handle in set(driver.window_handles) - handles:
            try:
                driver.switch_to.window(handle)
                driver.close()
            except NoSuchWindowException:
                pass
        driver.switch_to.window(original_handle)
        if driver.current_url != origin:
            driver.get(origin)
            WebDriverWait(driver, 20).until(lambda d: controls(d))
        wait_ui_ready(driver, "返回資源清單")


def connection_state(status: str, success: bool) -> str:
    if manual_test_required({"status": status, "success": success}):
        return MANUAL_TEST
    if success:
        return "可連線"
    if status in ("HTTP 401", "HTTP 403"):
        return "拒絕存取"
    if status == "HTTP 404":
        return "資源不存在"
    match = re.fullmatch(r"HTTP (\d{3})", status)
    if match and int(match[1]) >= 500:
        return "平台錯誤"
    return MANUAL_TEST


def connection_note(status: str, success: bool, page_condition: str = "") -> str:
    """只說明平台連線結果。"""
    if manual_test_required({"status": status, "success": success, "page_condition": page_condition}):
        return MANUAL_TEST
    if success:
        if page_condition:
            detail = {"資源登入未完成": "仍需資源登入"}.get(
                page_condition, page_condition)
            return f"連線成功；{detail}。"
        return "連線成功。" if status.startswith("HTTP ") else "頁面可連線；HTTP 狀態未取得。"
    if status in ("HTTP 401", "HTTP 403"):
        return "平台已回應但拒絕存取；可能需要登入、授權或受到安全機制限制。"
    if status == "HTTP 404":
        return "平台已回應，但目的頁不存在。"
    match = re.fullmatch(r"HTTP (\d{3})", status)
    if match and int(match[1]) >= 500:
        return "平台伺服器回應錯誤。"
    return MANUAL_TEST


def save_results(output: list[dict], path: Path | None) -> None:
    """先原子保存逐筆結果，再允許進度前進；程序中斷時保留已完成資料。"""
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class BrowserSessionLost(RuntimeError):
    """Chrome 已崩潰或連線中斷，禁止沿用失效工作階段操作後續分類。"""


def browser_session_lost(exc: Exception) -> bool:
    for _ in range(10):
        if (isinstance(exc, (BrowserSessionLost, InvalidSessionIdException))
                or isinstance(exc, WebDriverException) and any(token in str(exc).casefold() for token in (
                    "disconnected", "chrome not reachable", "invalid session id", "tab crashed",
                    "session deleted", "not connected to devtools"))):
            return True
        cause = exc.__cause__ or exc.__context__
        if cause is None:
            break
        exc = cause
    return False


@observed("分類批次")
def check_category(driver, category: str, data: dict, output: list[dict], path: Path,
                   report_path: Path | None = None) -> None:
    record = data["categories"][category]
    last = record["last_completed"]
    stored_key = record["last_key"]
    total = prepare(driver, category, last or 1, has_checkpoint=bool(stored_key))
    current_page = (max(1, min(last, total)) - 1) // PER_PAGE + 1
    if stored_key:
        matches = checkpoint_matches(driver, current_page, total, stored_key)
        if len(matches) > 1 or not matches or matches[0][0] != last:
            print(f"{category}第 {last} 筆檢查點不符，正在用資源識別碼重新定位。", flush=True)
            previous = last
            last, title = recover_checkpoint(driver, category, record, current_page, total)
            進度.relocate(data, category, last, stored_key, path, total=total, title=title)
            current_page = (last - 1) // PER_PAGE + 1
            event("recovery", description="檢查點已重新定位", category=category, previous=previous, position=last)
            print(f"{category}檢查點已從第 {previous} 筆移至第 {last} 筆。", flush=True)
    start = last % total + 1
    print(f"{category}：本次從第 {start} 筆開始，最多測試 {PER_RUN} 筆。", flush=True)
    for offset in range(PER_RUN):
        position = (last + offset) % total + 1
        page = (position - 1) // PER_PAGE + 1
        if not configured(driver, current_page):
            prepare(driver, category, position)
            current_page = page
        elif page != current_page:
            go_to_page(driver, page)
            current_page = page
        wait_ui_ready(driver, f"{category}第{position}筆定位前")
        link, title, key = item_at(driver, position)
        case = {"category": category, "position": position, "name": title, "resource_key": key,
                "success": False, "reason": "", "status": "未檢查", "connection_state": "未檢查",
                "connection_note": "", "connection_url": "",
                "url": driver.current_url}
        session_error = None
        try:
            for attempt in range(1, 4):
                try:
                    outcome = check_connection(driver, link, title)
                    break
                except BeforeClickStale:
                    event("retry", description="點擊前清單更新", category=category,
                          position=position, attempt=attempt)
                    if attempt == 3:
                        raise
                    wait_ui_ready(driver, "重新定位資源")
                    link, fresh_title, fresh_key = item_at(driver, position)
                    if fresh_key != key:
                        raise RuntimeError("清單更新後資源識別不同，停止以免點錯項目")
                    title = fresh_title
            case.update(normalize_manual_result(outcome))
            case["connection_state"] = connection_state(case["status"], case["success"])
            case["connection_note"] = connection_note(case["status"], case["success"], case.get("page_condition", ""))
            case["reason"] = "" if case["success"] else case["status"]
        except Exception as exc:
            case["reason"] = (str(exc).splitlines() or [type(exc).__name__])[0]
            case["connection_note"] = f"尚未完成連線檢查：{case['reason']}"
            event("control_failure", category=category, position=position,
                  error_type=type(exc).__name__)
            if browser_session_lost(exc):
                session_error = exc
        uninspected = case.get("original_status", case["status"]) == "未檢查"
        case = normalize_manual_result(case)
        output.append(case)
        save_results(output, report_path)
        event("resource_result", category=category, position=position,
              success=case["success"], status=case["status"])
        label = "MANUAL" if case["status"] == MANUAL_TEST else "PASS" if case["success"] else "FAIL"
        print(f"[{label}] {category} 第 {position} 筆｜{title}："
              f"狀態：{case['connection_state']}（{case['status']}）｜註解：{case['connection_note']}"
              f"｜{case['connection_url'] or '未取得目的網址'}", flush=True)
        if session_error is not None:
            raise BrowserSessionLost("瀏覽器工作階段已中斷，停止後續操作並保留目前進度") from session_error
        if uninspected:
            # 找不到連線入口或無法完成操作時保留該筆；已取得連線失敗狀態則記錄並接續。
            break
        進度.advance(data, category, position, key, path, total=total, title=title)


def main() -> int:
    parser = argparse.ArgumentParser(description="依序檢測四類電子資源各五筆對外連線")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--captcha-mode", choices=("manual", "tesseract", "paddleocr"))
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--report-json", type=Path)
    parser.add_argument("--error-batch", help=argparse.SUPPRESS)
    parser.add_argument("--operation-log", type=Path, help="操作時間軸 JSONL；預設隨報告另存")
    parser.add_argument("--progress-file", type=Path, help="使用獨立進度檔進行重現測試")
    args = parser.parse_args()
    if args.timeout < 30:
        parser.error("--timeout 至少為 30 秒")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    results = []
    driver = None
    operation_path = args.operation_log or (args.report_json.with_suffix(".operations.jsonl")
        if args.report_json else Path(__file__).resolve().parents[1] / ".local" / "reports" /
        f"{datetime.now():%Y%m%d_%H%M%S_%f}_列表操作.jsonl")
    trace = OperationTrace(operation_path)
    # 正式執行器指定父子程序共用的批次；獨立執行即使重用報告檔名也屬新批次。
    error_batch = args.error_batch or f"{(args.report_json or operation_path).stem}_{datetime.now():%Y%m%d_%H%M%S_%f}"
    checked_at = datetime.now(錯誤清單.TAIPEI).isoformat(timespec="seconds")
    token = ACTIVE.set(trace)
    progress_path = args.progress_file or 進度.PROGRESS_FILE
    lock_path = progress_path.with_suffix(".lock")
    print(f"[OBS] 操作時間軸：{operation_path}", flush=True)
    try:
        with 進度.exclusive(lock_path):
            data = 進度.load(progress_path)
            config = load_config(args.config)
            mode = resolve_captcha_mode(config, args.captcha_mode)
            with operation("瀏覽器啟動及登入頁載入"):
                driver = open_page(headless=args.headless, target_url=TARGET_URL,
                                   page_load_strategy="none")
            driver.set_page_load_timeout(args.timeout)
            with operation("登入"):
                submit_login(driver, config, mode, not args.non_interactive)
            if not authenticated(driver):
                raise RuntimeError("登入狀態未確認，停止列表檢測")
            driver.set_page_load_timeout(min(args.timeout, 30))
            driver.set_script_timeout(2)
            for category in 進度.CATEGORIES:
                try:
                    check_category(driver, category, data, results, progress_path, args.report_json)
                except Exception as exc:
                    reason = (str(exc).splitlines() or [type(exc).__name__])[0]
                    event("category_failure", category=category, error_type=type(exc).__name__)
                    failure = {"category": category, "position": 進度.next_position(data["categories"][category]),
                               "name": "清單或進度檢查", "success": False, "status": "操作未完成",
                               "reason": reason, "url": TARGET_URL}
                    if isinstance(exc, CheckpointError):
                        failure["checkpoint_issue"] = reason
                    results.append(normalize_manual_result(failure))
                    save_results(results, args.report_json)
                    detail = f"（{reason}）" if isinstance(exc, CheckpointError) else ""
                    print(f"[MANUAL] {category}：{MANUAL_TEST}{detail}", flush=True)
                    if browser_session_lost(exc):
                        break
    except Exception as exc:
        reason = (str(exc).splitlines() or [type(exc).__name__])[0]
        results.append(normalize_manual_result({"category": "登入或進度", "position": 0, "name": "檢測準備",
                        "success": False, "status": "操作未完成", "reason": reason, "url": TARGET_URL}))
        print(f"[MANUAL] {MANUAL_TEST}", flush=True)
    finally:
        try:
            save_results(results, args.report_json)
            try:
                錯誤清單.update(results, error_batch, checked_at=checked_at,
                              source=str(args.report_json.relative_to(進度.ROOT))
                              if args.report_json and args.report_json.is_relative_to(進度.ROOT)
                              else (args.report_json.name if args.report_json else ""))
            except Exception as exc:
                # CSV 是附加輸出；失敗時保留 JSON 與原始檢測結果，讓主程式繼續回報。
                print(f"[WARN] 錯誤資源清單 CSV 更新失敗（{type(exc).__name__}）：{exc}；"
                      "繼續使用原始檢測結果。", flush=True)
        finally:
            try:
                if driver is not None:
                    try:
                        driver.quit()
                    except WebDriverException:
                        event("browser_cleanup_error")
            finally:
                try:
                    summary = trace.save_summary()
                    print(f"[OBS] 操作統計：{json.dumps(summary['counts'], ensure_ascii=False)}", flush=True)
                finally:
                    ACTIVE.reset(token)
    return 0 if len(results) == len(進度.CATEGORIES) * PER_RUN and all(r["success"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
