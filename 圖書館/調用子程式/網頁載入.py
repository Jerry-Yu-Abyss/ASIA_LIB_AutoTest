"""圖書館頁面連線逾時時，短暫等待後只重載一次。"""

import time
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


MAX_RELOADS = 1
RETRY_DELAY = 3


class ConnectionTimeout(RuntimeError):
    """重新載入後仍無法連上圖書館網站。"""


def get_with_retries(driver, url: str, max_reloads: int = MAX_RELOADS,
                     ready=None, settle_timeout: float = 20, deadline=None) -> None:
    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise ConnectionTimeout("圖書館網站連線逾時，已達本次查詢總等待上限")
        return seconds

    for reload_count in range(max_reloads + 1):
        if deadline is not None:
            driver.set_page_load_timeout(min(45, remaining()))
        old_document = None
        if ready is not None:
            documents = driver.find_elements(By.TAG_NAME, "html")
            old_document = documents[0] if documents else None
        try:
            driver.get(url)
            return
        except (TimeoutException, WebDriverException) as exc:
            message = str(exc).upper()
            timed_out = isinstance(exc, TimeoutException) or "ERR_CONNECTION_TIMED_OUT" in message or "ERR_TIMED_OUT" in message
            if not timed_out:
                raise
            # load 事件可能被圖片或第三方服務拖住。先等待已送出的同一請求，
            # 確認呼叫端需要的內容可用後即可繼續，避免重送昂貴的查詢。
            if ready is not None:
                try:
                    wait = min(settle_timeout, remaining()) if deadline is not None else settle_timeout
                    WebDriverWait(driver, wait, poll_frequency=0.5).until(
                        lambda d: (old_document is None or EC.staleness_of(old_document)(d)) and ready(d)
                    )
                    return
                except TimeoutException:
                    pass
            if reload_count == max_reloads:
                raise ConnectionTimeout(
                    f"圖書館網站連線逾時，已重新載入 {max_reloads} 次仍無法連線"
                ) from None
            print(f"[!] 圖書館網站連線逾時，重新載入 {reload_count + 1}/{max_reloads}...", flush=True)
            time.sleep(min(RETRY_DELAY, remaining()) if deadline is not None else RETRY_DELAY)
