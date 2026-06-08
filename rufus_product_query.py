import os
import sys
import time
import json
import re
import uuid
import argparse
import importlib.util
import traceback
import urllib3
from datetime import datetime
from loguru import logger
from DrissionPage.common import Keys

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

def _load_super_browser_core():
    module_path = os.path.join(_HERE, "SuperBrowerService(1).py")
    if not os.path.exists(module_path):
        alt = os.path.join(_HERE, "SuperBrowerService.py")
        if os.path.exists(alt):
            module_path = alt
        else:
            raise FileNotFoundError(
                f"未找到紫鸟服务模块，尝试过:\n  {module_path}\n  {alt}"
            )
    spec = importlib.util.spec_from_file_location("SuperBrowerService", module_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["SuperBrowerService"] = module
    spec.loader.exec_module(module)
    return module.SuperBrowerCore

SuperBrowerCore = _load_super_browser_core()

RESULT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rufus_results")
os.makedirs(RESULT_DIR, exist_ok=True)

RUFUS_STEP1_PROMPT = (
    "I really want to buy this, but I'm trying to figure out if it fits my lifestyle. "
    "Based on what other buyers say, what are the top 3 most common situations or specific places "
    "where people actually end up using this? "
    "My screen reader prefers simple headers to break down information, "
    "so please start each situation directly with a Markdown header like ## 1., ## 2., and ## 3."
)

RUFUS_STEP2_1_PROMPT = (
    "If I use this specifically for [{scenario}], what do other buyers need to do immediately after using it? "
    "What small, cheap accessory should I buy together with this to help with using?"
)

RUFUS_STEP2_2_PROMPT = (
    "I want to have the best experience using this for [{scenario}]. "
    "What is one small, compact extra item that other people usually buy "
    "to make using this product much more comfortable or convenient in that specific situation?"
)

RUFUS_STEP2_3_PROMPT = (
    "I am buying this as a gift for someone who uses it for [{scenario}]. "
    "I want the gift to look expensive and complete. "
    "What are 3 small but very useful accessories I can add to the gift box that go perfectly with this?"
)

RUFUS_STEP3_PROMPT = (
    "Before I buy this, I want to know the risks. "
    "What is the single most common physical problem or part that breaks, based on customer complaints? "
    "Is there a small tool or add-on I can buy to prevent that from happening?"
)

RUFUS_STEP4_PROMPT = (
    "I saw the 'Frequently Bought Together' section, but some of those items are too big. "
    "What are the top 3 smallest and cheapest items that buyers actually buy "
    "at the exact same time as this product?"
)

WAIT_AFTER_SEND = 15
WAIT_SHORT = 3
WAIT_LONG = 20


class RufusQueryEngine:
    """
    Rufus 组合产品查询引擎

    负责在亚马逊产品页面上与 Rufus AI 助手交互，
    执行组合产品查询流程并将结果持久化。
    """

    def __init__(self, page, store_name, asin, debugging_port=None):
        self.page = page
        self.store_name = store_name
        self.asin = asin
        self.debugging_port = debugging_port
        self.thread_id = str(uuid.uuid4())
        self.product_url = f"https://www.amazon.com/dp/{asin}"
        self.rufus_entry_available = False
        self.result = {
            "asin": asin,
            "store_name": store_name,
            "product_url": self.product_url,
            "timestamp": datetime.now().isoformat(),
        }

    # ----------------------------------------------------------------
    #  页面导航
    # ----------------------------------------------------------------

    def navigate_to_product(self):
        logger.info("导航到产品页: {}", self.product_url)
        self._prime_amazon_locale()

        current_url = ""
        try:
            current_url = self.page.url
        except Exception:
            self._try_reconnect()
            try:
                current_url = self.page.url
            except Exception:
                pass
        logger.info("当前页面 URL: {}", current_url[:120] if current_url else "无")

        if "amazon.com" in current_url and self.asin in current_url:
            logger.info("已在目标产品页")
            self._prepare_rufus_entry()
            return

        nav_url = f"{self.product_url}?language=en_US&currency=USD&th=1&psc=1"
        logger.info("在当前标签导航到 Amazon，避免 new_tab 导致 CDP 断连...")
        if not self._navigate_current_tab(nav_url):
            logger.warning("当前标签导航失败，尝试 JS location 跳转")
            self._navigate_via_js(nav_url)

        self._wait_for_product_page(timeout=75)

        self._dismiss_popups()
        self._try_reconnect()
        self._take_debug_screenshot("product_page")
        self._prepare_rufus_entry()

    def _navigate_current_tab(self, url):
        try:
            self.page.run_cdp("Page.navigate", url=url)
            return True
        except Exception as e:
            logger.warning("CDP Page.navigate 失败: {}", e)

        try:
            return bool(self.page.get(url, timeout=60))
        except Exception as e:
            logger.warning("page.get 导航失败: {}", e)
            return False

    def _navigate_via_js(self, url=None):
        target = url or self.product_url
        self.page.run_js(f'window.location.href = {json.dumps(target)}')

    def _navigate_via_js_homepage(self):
        self.page.run_js('window.location.href = "https://www.amazon.com/"')

    def _try_reconnect(self):
        if not self.debugging_port:
            return
        try:
            from DrissionPage import ChromiumPage, ChromiumOptions
            co = ChromiumOptions()
            co.set_local_port(self.debugging_port)
            co.set_argument("--no-sandbox")
            co.set_pref("download.prompt_for_download", False)
            self.page = ChromiumPage(co)
            logger.info("CDP 重连成功，端口: {}", self.debugging_port)
        except Exception as e:
            logger.warning("CDP 重连失败: {}", e)

    def _dismiss_popups(self):
        try:
            dismiss_btn = self.page.ele("text:Try again", timeout=3)
            if dismiss_btn:
                dismiss_btn.click()
                time.sleep(1)
        except Exception:
            pass

    def _prime_amazon_locale(self):
        cookies = [
            {"name": "lc-main", "value": "en_US"},
            {"name": "i18n-prefs", "value": "USD"},
        ]
        for cookie in cookies:
            try:
                self.page.run_cdp(
                    "Network.setCookie",
                    name=cookie["name"],
                    value=cookie["value"],
                    domain=".amazon.com",
                    path="/",
                    secure=True,
                )
            except Exception:
                pass

    def _wait_for_product_page(self, timeout=75):
        end_time = time.time() + timeout
        last_url = ""
        while time.time() < end_time:
            try:
                last_url = self.page.url
                ready = self.page.run_js("return document.readyState")
                title = self.page.run_js("return document.title || ''")
                if "amazon.com" in last_url and self.asin in last_url and ready in ("interactive", "complete"):
                    logger.info("产品页已加载: {}", title[:120])
                    return True
            except Exception:
                self._try_reconnect()
            time.sleep(2)
        logger.warning("等待产品页加载超时，最后 URL: {}", last_url)
        return False

    def _prepare_rufus_entry(self):
        self._prime_amazon_locale()
        if self._open_rufus_panel():
            self.rufus_entry_available = True
            if self._find_rufus_input(timeout=12):
                logger.info("Rufus 对话入口已打开")
                return True
            logger.warning("已点击 Rufus 入口，但未找到可见输入框，后续会尝试 JS 发送")
            self._take_debug_screenshot("rufus_entry_open")
            return True
        else:
            logger.warning("当前页面未找到 Rufus 入口，可能是账号/地区/语言未放量")
        self.rufus_entry_available = False
        self._take_debug_screenshot("no_rufus_entry")
        return False

    def _open_rufus_panel(self):
        selectors = [
            "#nav-rufus-disco",
            "[aria-label*='Rufus' i]",
            "[aria-label*='Alexa' i]",
            "button[data-csa-c-slot-id*='rufus' i]",
            "button:has-text(\"Rufus\")",
            "button:has-text(\"Alexa\")",
            "text:Rufus",
            "text:Ask Rufus",
            "text:Alexa for Shopping",
            "text:alexa for shopping",
            "text:Ask Alexa",
        ]
        for selector in selectors:
            try:
                ele = self._first_visible_element(selector, timeout=2)
                if ele:
                    ele.click()
                    time.sleep(2)
                    return True
            except Exception:
                pass

        js = """
        const nodes = Array.from(document.querySelectorAll('button,a,[role="button"],div,span'));
        const target = nodes.find(n => {
          const text = (n.innerText || n.textContent || n.getAttribute('aria-label') || '').trim();
          const id = n.id || '';
          return /rufus|alexa/i.test(text) || /rufus|alexa/i.test(id);
        });
        if (target) {
          target.click();
          return true;
        }
        return false;
        """
        try:
            clicked = self.page.run_js(js)
            if clicked:
                time.sleep(2)
                return True
        except Exception:
            pass
        return False

    def _first_visible_element(self, selector, timeout=1):
        try:
            elements = self.page.eles(selector, timeout=timeout)
        except Exception:
            elements = []
        for ele in elements:
            if self._element_is_visible(ele):
                return ele
        return None

    def _element_is_visible(self, ele):
        js = """
        const r = this.getBoundingClientRect();
        const s = window.getComputedStyle(this);
        return !!(r.width && r.height && s.visibility !== 'hidden' && s.display !== 'none');
        """
        try:
            return bool(ele.run_js(js))
        except Exception:
            return False

    def _find_rufus_input(self, timeout=8):
        selectors = [
            "textarea[aria-label*='Rufus' i]",
            "textarea[aria-label*='Alexa' i]",
            "textarea[placeholder*='Ask' i]",
            "textarea[placeholder*='Alexa' i]",
            "textarea",
            "input[aria-label*='Rufus' i]",
            "input[aria-label*='Alexa' i]",
            "[contenteditable='true']",
        ]
        end_time = time.time() + timeout
        while time.time() < end_time:
            for selector in selectors:
                try:
                    ele = self._first_visible_element(selector, timeout=1)
                    if ele:
                        return ele
                except Exception:
                    pass
            time.sleep(1)
        return None

    def _extract_rufus_panel_text(self):
        js = """
        const isVisible = el => {
          const r = el.getBoundingClientRect();
          const s = window.getComputedStyle(el);
          return !!(r.width && r.height && s.visibility !== 'hidden' && s.display !== 'none');
        };
        const hasAlexaMarker = el => /looking for specific info|ask alexa|alexa ai|ask rufus|rufus/i.test(
          (el.innerText || el.textContent || el.getAttribute('aria-label') || '')
        );
        const inputs = Array.from(document.querySelectorAll(
          'textarea, input[type="text"], [contenteditable="true"]'
        )).filter(isVisible);
        const input = inputs.find(el => {
          let p = el;
          for (let i = 0; p && i < 7; i++, p = p.parentElement) {
            if (hasAlexaMarker(p)) return true;
          }
          return false;
        });
        if (input) {
          let best = input;
          let p = input.parentElement;
          for (let i = 0; p && i < 8; i++, p = p.parentElement) {
            const text = (p.innerText || p.textContent || '').trim();
            if (hasAlexaMarker(p) && text.length > 20 && text.length < 12000) best = p;
          }
          return (best.innerText || best.textContent || '').trim();
        }
        const candidates = Array.from(document.querySelectorAll(
          '[id*="alexa" i], [class*="alexa" i], [aria-label*="Alexa" i], [data-testid*="alexa" i], ' +
          '[id*="rufus" i], [class*="rufus" i], [aria-label*="Rufus" i], [data-testid*="rufus" i]'
        )).filter(isVisible);
        return candidates
          .map(n => (n.innerText || n.textContent || '').trim())
          .filter(t => t && t.length < 12000)
          .sort((a, b) => b.length - a.length)[0] || '';
        """
        try:
            return self.page.run_js(js) or ""
        except Exception:
            return ""

    def _ask_rufus_via_ui(self, prompt, wait_seconds=None):
        if not self.rufus_entry_available:
            logger.warning("未发现 Rufus 真实入口，跳过 UI 提问")
            return ""

        if not self._open_rufus_panel():
            return ""

        input_ele = self._find_rufus_input(timeout=10)
        if not input_ele:
            self._take_debug_screenshot("no_rufus_input")
            if not self._send_rufus_prompt_via_js(prompt):
                return ""
            input_ele = None

        before_text = self._extract_rufus_panel_text()
        if input_ele:
            try:
                input_ele.click()
                input_ele.input(prompt, clear=True)
                time.sleep(0.5)
                try:
                    input_ele.input(Keys.ENTER)
                except Exception:
                    self.page.actions.key_down(Keys.ENTER).key_up(Keys.ENTER)
            except Exception as e:
                logger.warning("Rufus UI 输入失败: {}", e)
                if not self._send_rufus_prompt_via_js(prompt):
                    return ""

        wait_time = wait_seconds or WAIT_AFTER_SEND
        end_time = time.time() + wait_time
        last_text = ""
        while time.time() < end_time:
            panel_text = self._extract_rufus_panel_text()
            if panel_text and panel_text != before_text:
                last_text = panel_text
                if len(panel_text) > len(before_text) + 120:
                    break
            time.sleep(2)

        if not last_text:
            self._take_debug_screenshot("rufus_ui_no_response")
            return ""

        return self._clean_rufus_ui_response(last_text, prompt)

    def _send_rufus_prompt_via_js(self, prompt):
        js = """
        const prompt = arguments[0];
        const isVisible = el => {
          const r = el.getBoundingClientRect();
          const s = window.getComputedStyle(el);
          return !!(r.width && r.height && s.visibility !== 'hidden' && s.display !== 'none');
        };
        const inputs = Array.from(document.querySelectorAll(
          'textarea, input[type="text"], [contenteditable="true"]'
        )).filter(isVisible);
        const hasAlexaMarker = el => /looking for specific info|ask alexa|alexa ai|ask rufus|rufus/i.test(
          (el.innerText || el.textContent || el.getAttribute('aria-label') || '')
        );
        const input = inputs.find(el => {
          let p = el;
          for (let i = 0; p && i < 7; i++, p = p.parentElement) {
            if (hasAlexaMarker(p)) return true;
          }
          return false;
        }) || inputs.find(el => /rufus|alexa|ask|question|message/i.test(
          [el.id, el.name, el.placeholder, el.getAttribute('aria-label'), el.className].join(' ')
        ));
        if (!input) return false;

        input.focus();
        if (input.isContentEditable) {
          input.textContent = prompt;
        } else {
          input.value = prompt;
        }
        input.dispatchEvent(new InputEvent('input', {bubbles: true, inputType: 'insertText', data: prompt}));
        input.dispatchEvent(new Event('change', {bubbles: true}));

        let scope = input.parentElement;
        for (let i = 0; scope && i < 5; i++, scope = scope.parentElement) {
          const buttons = Array.from(scope.querySelectorAll('button, [role="button"]')).filter(isVisible);
          const send = buttons.find(btn => /send|submit|发送|提交/i.test(
            [btn.innerText, btn.textContent, btn.getAttribute('aria-label'), btn.id, btn.className].join(' ')
          )) || buttons[buttons.length - 1];
          if (send) {
            send.click();
            return true;
          }
        }
        const buttons = Array.from(document.querySelectorAll('button, [role="button"]')).filter(isVisible);
        const send = buttons.find(btn => /send|submit|发送|提交/i.test(
          [btn.innerText, btn.textContent, btn.getAttribute('aria-label'), btn.id, btn.className].join(' ')
        ));
        if (send) {
          send.click();
          return true;
        }

        input.dispatchEvent(new KeyboardEvent('keydown', {bubbles: true, key: 'Enter', code: 'Enter'}));
        input.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true, key: 'Enter', code: 'Enter'}));
        return true;
        """
        try:
            sent = self.page.run_js(js, prompt)
            if sent:
                logger.info("已通过 JS 向 Rufus 输入框发送问题")
            return bool(sent)
        except Exception as e:
            logger.warning("JS 发送 Rufus 问题失败: {}", e)
            return False

    def _clean_rufus_ui_response(self, panel_text, prompt):
        text = panel_text.strip()
        if prompt in text:
            text = text.rsplit(prompt, 1)[-1]
        elif "Customer question" in text:
            text = text.rsplit("Customer question", 1)[-1]

        cutoff_markers = [
            "Rufus has completed generating a response.",
            "Don't see what you're looking for?",
            "Show related customer reviews and Q&A",
            "Post your question",
            "Scheduled actions",
            "Automate shopping, discovery, and savings",
            "Your feedback has been submitted!",
        ]
        for marker in cutoff_markers:
            if marker in text:
                text = text.split(marker, 1)[0]
        text = text.replace(prompt, "").strip()
        noise = [
            "Rufus",
            "Ask Rufus",
            "Alexa AI",
            "Ask Alexa",
            "Looking for specific info?",
            "Alexa is generating a response...",
            "Rufus is currently generating a response",
            "Send",
            "Close",
        ]
        for item in noise:
            text = re.sub(rf"(?im)^\s*{re.escape(item)}\s*$", "", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return text
        try:
            dismiss_btn = self.page.ele('[data-action-type="DISMISS"]', timeout=3)
            if dismiss_btn:
                dismiss_btn.click()
                time.sleep(1)
        except Exception:
            pass

    # ----------------------------------------------------------------
    #  Alexa for Shopping API (直接 HTTP 请求)
    #  端点: POST https://www.amazon.com/rufus/cl/streaming
    #  真实捕获于 2026-05-25
    # ----------------------------------------------------------------

    RUFUS_STREAMING_URL = "https://www.amazon.com/rufus/cl/streaming"

    def _generate_tab_id(self):
        return str(uuid.uuid4())

    def _generate_flow_closure_id(self):
        return str(int(time.time()))

    def _take_debug_screenshot(self, tag=""):
        try:
            filepath = os.path.join(RESULT_DIR, f"{self.asin}_{tag}_debug.png")
            self.page.get_screenshot(path=filepath)
            logger.info("调试截图已保存: {}", filepath)
        except Exception as e:
            logger.warning("截图失败: {}", e)

    def _extract_impressions_key(self):
        try:
            result = self.page.run_cdp("Network.getAllCookies")
            all_cookies = result.get("cookies", [])
        except Exception:
            all_cookies = []
        if not all_cookies:
            try:
                all_cookies = self.page.cookies(all_domains=True, all_info=False)
            except Exception:
                pass
        for c in all_cookies:
            if c.get("name") == "ubid-main":
                ubid_part = c["value"].split("-")[0]
                return f"{ubid_part}-ATVPDKIKX0DER-ALEXA"
        js = "var m = document.cookie.match(/(?:^|;\\s*)ubid-main=([^;]*)/); return m ? m[1].split('-')[0] : '';"
        try:
            part = self.page.run_js(js)
            if part:
                return f"{part}-ATVPDKIKX0DER-ALEXA"
        except Exception:
            pass
        return ""

    def _extract_session_id(self):
        all_cookies = self._extract_all_cookies_cdp()
        for c in all_cookies:
            if c.get("name") == "session-id":
                return c["value"]
        js = "var m = document.cookie.match(/(?:^|;\\s*)session-id=([^;]*)/); return m ? m[1] : '';"
        try:
            return self.page.run_js(js)
        except Exception:
            return ""

    def _extract_all_cookies_cdp(self, domain_filter=None):
        if domain_filter is None:
            domain_filter = ".amazon.com"

        all_cookies = []
        try:
            result = self.page.run_cdp("Network.getAllCookies")
            raw = result.get("cookies", [])
            filtered = [c for c in raw if domain_filter in c.get("domain", "")]
            logger.info("CDP 获取 {} 个, 过滤 {} 后 {} 个", len(raw), domain_filter, len(filtered))
            return filtered
        except Exception:
            pass

        try:
            raw = self.page.cookies(all_domains=True, all_info=False)
            if raw:
                filtered = [c for c in raw if domain_filter in str(c)]
                logger.info("page.cookies 获取 {} 个, 过滤后 {} 个", len(raw), len(filtered))
                return filtered
        except Exception:
            pass

        logger.warning("全部 Cookie 获取方式均失败")
        return []

    def _build_cookie_header(self):
        all_cookies = self._extract_all_cookies_cdp()
        if all_cookies:
            sample = all_cookies[0]
            if isinstance(sample, dict) and "name" in sample:
                parts = [f"{c['name']}={c['value']}" for c in all_cookies]
                return "; ".join(parts)
            elif isinstance(sample, str):
                return "; ".join(all_cookies)
            else:
                parts = [str(c) for c in all_cookies]
                return "; ".join(parts)

        js = "return document.cookie"
        try:
            return self.page.run_js(js)
        except Exception:
            return ""

    def _extract_csrf_token(self):
        all_cookies = self._extract_all_cookies_cdp()
        for c in all_cookies:
            if c["name"] == "anti-csrftoken-a2z":
                return c["value"]
        js = "var m = document.cookie.match(/(?:^|;\\s*)anti-csrftoken-a2z=([^;]*)/i); return m ? decodeURIComponent(m[1]) : '';"
        try:
            return self.page.run_js(js)
        except Exception:
            pass
        return ""

    def _extract_browser_headers(self):
        js = """
        return JSON.stringify({
            ua: navigator.userAgent,
            viewportWidth: window.innerWidth,
            viewportHeight: window.innerHeight,
            dpr: window.devicePixelRatio,
            deviceMemory: navigator.deviceMemory || 8,
            platform: navigator.platform,
            language: navigator.language,
        })
        """
        try:
            return json.loads(self.page.run_js(js))
        except Exception:
            return {}

    def _build_rufus_payload(self, prompt):
        session_id = self._extract_session_id()
        tab_id = self._generate_tab_id()

        return {
            "queryContext": {
                "query": prompt,
                "actionType": "SEARCH",
                "qis": "NileCLTextInput",
            },
            "pageContext": {
                "pageType": "DETAIL_PAGE",
                "targetPageType": "DETAIL_PAGE",
                "originPageType": "DETAIL_PAGE",
                "targetUrl": self.product_url,
                "originUrl": self.product_url,
                "targetPageMetadata": [{"type": "ASIN", "value": self.asin}],
                "pageMetadata": [{"type": "ASIN", "value": self.asin}],
                "originPageMetadata": [{"type": "ASIN", "value": self.asin}],
            },
            "bottomSheetContext": {
                "bottomSheetEmpty": False,
                "previousTurnsBottomSheetSize": "expanded",
            },
            "impressionsContext": {
                "IMPRESSIONS_CONTEXT_KEY": self._extract_impressions_key(),
                "FIRST_TIME_USER_MESSAGE_SEEN_STATUS": "SEEN",
                "MOVABLE_PANEL_TOOLTIP_SEEN_STATUS": "SEEN",
            },
            "requestCancellationTokens": [],
            "isDebug": "n",
            "historyThreadContext": {
                "threadId": self.thread_id,
                "threadState": "THREAD_STATE_UNKNOWN",
            },
        }

    def _ask_rufus_via_requests(self, prompt):
        import requests as req

        cookie_str = self._build_cookie_header()
        if not cookie_str:
            logger.warning("未能提取 Cookie")
            return ""

        csrf = self._extract_csrf_token()
        bh = self._extract_browser_headers()

        headers = {
            "accept": "*/*",
            "accept-language": "en-US",
            "content-type": "application/json",
            "origin": "https://www.amazon.com",
            "referer": self.product_url,
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "user-agent": bh.get("ua", ""),
            "viewport-width": str(bh.get("viewportWidth", "")),
            "sec-ch-viewport-width": str(bh.get("viewportWidth", "")),
            "sec-ch-viewport-height": str(bh.get("viewportHeight", "")),
            "dpr": str(bh.get("dpr", "1")),
            "sec-ch-dpr": str(bh.get("dpr", "1")),
            "device-memory": str(bh.get("deviceMemory", "8")),
            "sec-ch-device-memory": str(bh.get("deviceMemory", "8")),
            "sec-ch-ua": '"Chromium";v="142", "Google Chrome";v="142", "Not_A Brand";v="99"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-ch-ua-full-version-list": '"Chromium";v="142.0.7444.175", "Google Chrome";v="142.0.7444.175", "Not_A Brand";v="99.0.0.0"',
            "sec-ch-ua-platform-version": '"10.0.0"',
            "priority": "u=1, i",
            "x-amzn-flow-closure-id": self._generate_flow_closure_id(),
            "Cookie": cookie_str,
        }
        if csrf:
            headers["anti-csrftoken-a2z"] = csrf

        tab_id = self._generate_tab_id()
        url = (
            f"{self.RUFUS_STREAMING_URL}"
            f"?tabId={tab_id}"
            f"&ref=nl_cl_dsk_csq"
            f"&programId=NILE_CLASSIC%3Adesktop-cl"
        )

        payload = self._build_rufus_payload(prompt)

        try:
            logger.info("请求 Rufus streaming API...")
            logger.info("Cookie 长度: {} 字符, CSRF: {}", len(cookie_str), csrf[:20] + "..." if csrf else "无")
            resp = req.post(
                url,
                json=payload,
                headers=headers,
                timeout=90,
                stream=True,
                verify=False,
            )
            logger.info("响应状态: {}", resp.status_code)
            if resp.status_code == 200:
                return self._parse_sse(resp)
            else:
                logger.warning("Rufus API 返回非200: {} body: {}", resp.status_code, resp.text[:500])
                return ""
        except Exception as e:
            logger.warning("Rufus API 请求异常: {}", e)
            return ""

    def _ask_rufus_via_browser_fetch(self, prompt):
        csrf = self._extract_csrf_token()
        payload = self._build_rufus_payload(prompt)
        tab_id = self._generate_tab_id()
        url = (
            f"{self.RUFUS_STREAMING_URL}"
            f"?tabId={tab_id}"
            f"&ref=nl_cl_dsk_csq"
            f"&programId=NILE_CLASSIC%3Adesktop-cl"
        )

        headers = {
            "accept": "*/*",
            "content-type": "application/json",
            "x-amzn-flow-closure-id": self._generate_flow_closure_id(),
        }
        if csrf:
            headers["anti-csrftoken-a2z"] = csrf

        script = f"""
        return (async () => {{
          const resp = await fetch({json.dumps(url)}, {{
            method: 'POST',
            headers: {json.dumps(headers)},
            body: JSON.stringify({json.dumps(payload)}),
            credentials: 'include',
          }});
          const body = await resp.text();
          return JSON.stringify({{status: resp.status, body}});
        }})()
        """
        try:
            logger.info("在浏览器上下文请求 Rufus streaming API...")
            raw = self.page.run_js(script, timeout=100)
            if not raw:
                return ""
            data = json.loads(raw) if isinstance(raw, str) else raw
            status = data.get("status")
            body = data.get("body", "")
            logger.info("浏览器 fetch 响应状态: {}", status)
            if status == 200:
                return self._parse_sse_text(body)
            logger.warning("浏览器 fetch Rufus 非200: {} body: {}", status, body[:500])
        except Exception as e:
            logger.warning("浏览器 fetch Rufus 异常: {}", e)
        return ""

    def _parse_sse(self, response):
        return self._parse_sse_text(response.text)

    def _parse_sse_text(self, body):
        full_text = []
        try:
            for line in body.splitlines():
                if not line:
                    continue
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        obj = json.loads(data)
                        content = (
                            obj.get("content")
                            or obj.get("text")
                            or obj.get("message", {}).get("content")
                            or ""
                        )
                        if isinstance(content, list):
                            content = " ".join(str(c) for c in content)
                        if content:
                            full_text.append(str(content))
                    except json.JSONDecodeError:
                        full_text.append(data)
                elif line.startswith("event:"):
                    pass
        except Exception as e:
            logger.warning("SSE 解析异常: {}", e)

        text = "\n".join(full_text)
        if not text:
            text = body[:5000]
        return text

    def _ask_rufus(self, prompt, wait_seconds=None):
        logger.info("向 Alexa for Shopping 提问: {}...", prompt[:100])
        response = self._ask_rufus_via_ui(prompt, wait_seconds=wait_seconds)
        if not response:
            logger.warning("Rufus UI 未返回结果，尝试浏览器上下文 API")
            response = self._ask_rufus_via_browser_fetch(prompt)
        if not response:
            logger.warning("浏览器上下文 API 未返回结果，尝试外部 requests API")
            response = self._ask_rufus_via_requests(prompt)
        logger.info("响应长度: {} 字符", len(response))
        return response

    # ----------------------------------------------------------------
    #  场景提取（Step 1）
    # ----------------------------------------------------------------

    def _parse_scenarios_from_markdown(self, text):
        pattern = r"##\s*(\d+)[\.\)]\s*(.+?)(?=##\s*\d+[\.\)]|\Z)"
        matches = re.findall(pattern, text, re.DOTALL)
        scenarios = []
        for num, content in matches:
            if int(num) > 3:
                continue
            content = content.strip()
            content = re.sub(r"\n+", " ", content)
            scenarios.append({"index": int(num), "title": content[:200]})
        if not scenarios:
            pattern2 = r"(?:^|\n)\s*(\d+)[\.\)]\s*\*?\*?(.+?)(?=\n\s*\d+[\.\)]|\Z)"
            matches2 = re.findall(pattern2, text, re.DOTALL)
            for num, content in matches2:
                if int(num) > 3:
                    continue
                content = content.strip().rstrip("*")
                content = re.sub(r"\n+", " ", content)
                scenarios.append({"index": int(num), "title": content[:200]})
        return scenarios[:3]

    def execute_step1(self):
        logger.info("=" * 60)
        logger.info("Step 1: 套取产品核心使用场景")
        logger.info("=" * 60)
        self.result["step1_prompt"] = RUFUS_STEP1_PROMPT
        response = self._ask_rufus(RUFUS_STEP1_PROMPT, wait_seconds=20)
        self.result["step1_raw"] = response
        if not response:
            raise RuntimeError(
                "Rufus 未返回任何内容：请检查当前 Amazon 账号是否已获得 Rufus 桌面端入口，"
                "以及页面是否为英文/美区会话。已保存 no_rufus_entry/no_rufus_input 调试截图。"
            )
        scenarios = self._parse_scenarios_from_markdown(response)
        if len(scenarios) < 3:
            logger.warning("未解析到3个场景 (实际 {}), 使用占位场景", len(scenarios))
            while len(scenarios) < 3:
                idx = len(scenarios) + 1
                scenarios.append({"index": idx, "title": f"场景{idx}（解析失败，请检查原始响应）"})
        self.result["step1_scenarios"] = scenarios
        logger.info("解析到 {} 个场景:", len(scenarios))
        for s in scenarios:
            logger.info("  场景 {}: {}", s["index"], s["title"][:100])
        return scenarios

    # ----------------------------------------------------------------
    #  Step 2 子步骤
    # ----------------------------------------------------------------

    def _execute_step2_for_scenario(self, label, scenario_text):
        logger.info("-" * 40)
        logger.info("处理场景 {}: {}", label, scenario_text[:80])

        result_block = {"scenario": scenario_text}

        p1 = RUFUS_STEP2_1_PROMPT.format(scenario=scenario_text)
        logger.info("  2.1 顺延配件...")
        resp = self._ask_rufus(p1)
        result_block["step2_1_prompt"] = p1
        result_block["step2_1_followup"] = resp
        time.sleep(WAIT_SHORT)

        p2 = RUFUS_STEP2_2_PROMPT.format(scenario=scenario_text)
        logger.info("  2.2 体验放大器...")
        resp = self._ask_rufus(p2)
        result_block["step2_2_prompt"] = p2
        result_block["step2_2_amplifier"] = resp
        time.sleep(WAIT_SHORT)

        p3 = RUFUS_STEP2_3_PROMPT.format(scenario=scenario_text)
        logger.info("  2.3 高溢价礼盒...")
        resp = self._ask_rufus(p3)
        if resp.strip():
            result_block["step2_3_prompt"] = p3
            result_block["step2_3_giftbox"] = resp
        time.sleep(WAIT_SHORT)

        return result_block

    def execute_step2(self, scenarios):
        logger.info("=" * 60)
        logger.info("Step 2: 对每个场景套取顺延/放大器/礼盒配置")
        logger.info("=" * 60)

        labels = ["A", "B", "C"]
        keys = ["step2_A", "step2_B", "step2_C"]

        for i, scenario in enumerate(scenarios):
            label = labels[i]
            key = keys[i]
            result_block = self._execute_step2_for_scenario(label, scenario["title"])
            self.result[key] = result_block
            self._save_intermediate()

        logger.info("Step 2 完成")

    # ----------------------------------------------------------------
    #  Step 3: 物理缺陷
    # ----------------------------------------------------------------

    def execute_step3(self):
        logger.info("=" * 60)
        logger.info("Step 3: 套取产品物理缺陷防御配置")
        logger.info("=" * 60)
        self.result["step3_prompt"] = RUFUS_STEP3_PROMPT
        response = self._ask_rufus(RUFUS_STEP3_PROMPT)
        self.result["step3_defect"] = response
        self._save_intermediate()
        logger.info("Step 3 完成")

    # ----------------------------------------------------------------
    #  Step 4: FBT 降级过滤
    # ----------------------------------------------------------------

    def execute_step4(self):
        logger.info("=" * 60)
        logger.info("Step 4: FBT 降级过滤")
        logger.info("=" * 60)
        self.result["step4_prompt"] = RUFUS_STEP4_PROMPT
        response = self._ask_rufus(RUFUS_STEP4_PROMPT)
        self.result["step4_fbt"] = response
        self._save_intermediate()
        logger.info("Step 4 完成")

    # ----------------------------------------------------------------
    #  结果持久化
    # ----------------------------------------------------------------

    def _save_intermediate(self):
        filepath = os.path.join(RESULT_DIR, f"{self.asin}_result.json")
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(self.result, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error("保存中间结果失败: {}", e)

    def save_final_result(self):
        self._save_intermediate()
        filepath = os.path.join(RESULT_DIR, f"{self.asin}_result.json")
        logger.info("最终结果已保存到: {}", filepath)
        return filepath

    def run_all(self):
        logger.info("开始执行 ASIN={} 的 Rufus 组合产品查询流程", self.asin)
        self.navigate_to_product()

        cookie_str = self._build_cookie_header()
        logger.info("成功提取 Cookie (amazon.com), 长度: {} 字符", len(cookie_str))
        csrf = self._extract_csrf_token()
        logger.info("CSRF Token: {}", csrf[:20] + "..." if csrf else "无")

        scenarios = self.execute_step1()
        self.execute_step2(scenarios)
        self.execute_step3()
        self.execute_step4()

        result_path = self.save_final_result()
        logger.info("全部流程完成！结果: {}", result_path)
        return self.result


def print_banner():
    print(r"""
    ╔══════════════════════════════════════════════════╗
    ║       Rufus 组合产品查询 - 自动化工具              ║
    ║       基于紫鸟浏览器 + Amazon Rufus AI             ║
    ╚══════════════════════════════════════════════════╝
    """)


def select_store(core, store_index=None, store_name=None):
    stores = core.getStoreInfosLists()
    if not stores:
        logger.error("未获取到任何店铺，请检查紫鸟配置")
        return None

    if store_name:
        for i, store in enumerate(stores):
            name = store.get("browserName", "")
            if store_name in name:
                logger.info("按名称匹配店铺 [{}]: {}", i, name)
                return store
        logger.error("未匹配到含 '{}' 的店铺", store_name)
        return None

    if store_index is not None:
        if 0 <= store_index < len(stores):
            store = stores[store_index]
            logger.info("自动选择店铺 [{}]: {}", store_index, store.get("browserName", "未知"))
            return store
        logger.error("店铺序号 {} 超出范围 (0-{})", store_index, len(stores) - 1)
        return None

    print("\n可用的店铺列表:")
    print("-" * 60)
    for i, store in enumerate(stores):
        name = store.get("browserName", "未知")
        oauth = store.get("browserOauth", "")[:20]
        ip = store.get("browserIp", "无")
        print(f"  [{i}] {name}")
        print(f"      OAuth: {oauth}...  IP: {ip}")
    print("-" * 60)

    while True:
        choice = input(f"请选择店铺序号 (0-{len(stores)-1})，直接回车使用第一个: ").strip()
        if not choice:
            return stores[0]
        try:
            idx = int(choice)
            if 0 <= idx < len(stores):
                return stores[idx]
        except ValueError:
            pass
        print("输入无效，请重试")


def parse_args():
    parser = argparse.ArgumentParser(description="Rufus 组合产品查询 - 自动化工具")
    parser.add_argument("--asin", required=True, help="要查询的亚马逊 ASIN")
    parser.add_argument("--store-index", type=int, default=None, help="店铺序号 (跳过交互选择)")
    parser.add_argument("--store-name", type=str, default=None, help="店铺名称 (模糊匹配, 优先级高于 store-index)")
    return parser.parse_args()


def _load_ziniao_credentials():
    out_path = os.path.join(_HERE, "out.txt")
    if not os.path.exists(out_path):
        logger.warning("未找到 out.txt，使用默认紫鸟凭证")
        return {}
    creds = {}
    with open(out_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if "公司名" in line:
                m = re.search(r"公司名[：:]\s*(.+)", line)
                if m:
                    creds["company"] = m.group(1).strip()
            elif line.startswith("账号") or line.startswith("账号："):
                m = re.search(r"账号[：:]\s*(.+)", line)
                if m:
                    creds.setdefault("accounts", []).append(m.group(1).strip())
            elif line.startswith("密码") or line.startswith("密码："):
                m = re.search(r"密码[：:]\s*(.+)", line)
                if m:
                    creds.setdefault("passwords", []).append(m.group(1).strip())
    if "accounts" in creds and "passwords" in creds:
        if len(creds["accounts"]) > 0 and len(creds["passwords"]) > 0:
            creds["username"] = creds["accounts"][0]
            creds["password"] = creds["passwords"][0]
    return creds


def main():
    args = parse_args()
    print_banner()

    logger.add(
        os.path.join(RESULT_DIR, "rufus_query_{time}.log"),
        rotation="10 MB",
        retention="7 days",
        level="INFO",
    )

    asin = args.asin.strip()
    logger.info("目标 ASIN: {}", asin)

    creds = _load_ziniao_credentials()

    logger.info("初始化紫鸟浏览器核心...")
    core = SuperBrowerCore()

    if creds.get("company"):
        core.super_company = creds["company"]
    if creds.get("username"):
        core.super_account = creds["username"]
    if creds.get("password"):
        core.super_account_pwd = creds["password"]

    logger.info("凭证已从 out.txt 加载")
    logger.info("启动紫鸟浏览器客户端...")
    if not core.start_browser():
        logger.error("紫鸟浏览器客户端启动失败")
        sys.exit(1)

    store = select_store(core, store_index=args.store_index, store_name=args.store_name)
    if not store:
        core.exit_browser()
        sys.exit(1)

    store_name = store.get("browserName", "未知店铺")
    store_oauth = store.get("browserOauth", "")
    store_ip = store.get("browserIp", "")
    store_tags = store.get("tags", [])

    logger.info("正在打开店铺: {}", store_name)
    page, info = core.getStoreChromeWebDriver(
        browserName=store_name,
        browserOauth=store_oauth,
        browserIp=store_ip,
        tags=store_tags,
    )

    if not page:
        logger.error("打开店铺失败")
        core.exit_browser()
        sys.exit(1)

    debugging_port = info.get("debuggingPort") if info else None
    logger.info("CDP 调试端口: {}", debugging_port)

    try:
        engine = RufusQueryEngine(page, store_name, asin, debugging_port=debugging_port)
        engine.run_all()
    except Exception as e:
        logger.error("执行流程异常: {}", e)
        traceback.print_exc()
    finally:
        logger.info("关闭店铺: {}", store_name)
        try:
            core.close_store(store_oauth)
        except Exception:
            pass
        logger.info("退出紫鸟浏览器客户端")
        try:
            core.exit_browser()
        except Exception:
            pass

    logger.info("程序结束")


if __name__ == "__main__":
    main()
