import os
import subprocess
import traceback
import uuid
import time
import platform
import socket
from loguru import logger
from DrissionPage import Chromium, ChromiumPage, ChromiumOptions
import json
import requests
import psutil

from tenacity import retry, retry_if_exception_type, retry_if_result, stop_after_attempt, wait_fixed
from config_manager import ConfigManager
import Utils

DEFAULT_SUPER_BROWSER_ADDRESS = r"D:\ziniao\ziniao.exe"
DEFAULT_SUPER_BROWSER_CONFIG = {
    "super_browser_address": DEFAULT_SUPER_BROWSER_ADDRESS,
    "host": "127.0.0.1",
    "port": 16851,
    "company": "sunway",
    "username": "IT-Walmart机器人",
    "password": "Uit68-35",
    "is_headless": False,
    "http_timeout": 120,
    "http_retry_times": 3,
    "http_retry_wait": 2,
    "update_core_before_get_list": False,
    "store_list_retry_times": 3,
    "store_list_retry_wait": 3,
    "restart_on_empty_store_list": True,
}


def _pick_first_non_empty(config, *keys, default=None):
    for key in keys:
        value = config.get(key)
        if value not in (None, ""):
            return value
    return default


def _as_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return default


def load_super_browser_runtime_config():
    """
    读取超级浏览器运行时配置。

    优先使用 config.json 中 super_browser 配置，未配置时回退到当前默认值。
    """
    runtime_config = dict(DEFAULT_SUPER_BROWSER_CONFIG)

    try:
        super_browser_config = ConfigManager().get_super_browser_config()
        if not isinstance(super_browser_config, dict):
            logger.warning("super_browser 配置格式无效，已回退到默认配置")
            super_browser_config = {}
    except Exception as exc:
        logger.warning("未读取到 super_browser 配置，已回退到默认配置: {}", exc)
        super_browser_config = {}

    runtime_config["super_browser_address"] = _pick_first_non_empty(
        super_browser_config,
        "super_browser_address",
        "address",
        default=runtime_config["super_browser_address"],
    )
    runtime_config["host"] = _pick_first_non_empty(
        super_browser_config,
        "host",
        "super_host",
        default=runtime_config["host"],
    )
    runtime_config["port"] = _as_int(
        _pick_first_non_empty(
            super_browser_config,
            "port",
            "super_port",
            default=runtime_config["port"],
        ),
        runtime_config["port"],
    )
    runtime_config["company"] = _pick_first_non_empty(
        super_browser_config,
        "company",
        "super_company",
        default=runtime_config["company"],
    )
    runtime_config["username"] = _pick_first_non_empty(
        super_browser_config,
        "username",
        "account",
        "super_account",
        default=runtime_config["username"],
    )
    runtime_config["password"] = _pick_first_non_empty(
        super_browser_config,
        "password",
        "pwd",
        "super_account_pwd",
        default=runtime_config["password"],
    )
    runtime_config["is_headless"] = _as_bool(
        _pick_first_non_empty(
            super_browser_config,
            "is_headless",
            "isHeadless",
            "headless",
            default=runtime_config["is_headless"],
        ),
        runtime_config["is_headless"],
    )
    runtime_config["http_timeout"] = _as_int(
        super_browser_config.get("http_timeout"),
        runtime_config["http_timeout"],
    )
    runtime_config["http_retry_times"] = _as_int(
        super_browser_config.get("http_retry_times"),
        runtime_config["http_retry_times"],
    )
    runtime_config["http_retry_wait"] = _as_int(
        super_browser_config.get("http_retry_wait"),
        runtime_config["http_retry_wait"],
    )
    runtime_config["update_core_before_get_list"] = _as_bool(
        super_browser_config.get("update_core_before_get_list"),
        runtime_config["update_core_before_get_list"],
    )
    runtime_config["store_list_retry_times"] = _as_int(
        super_browser_config.get("store_list_retry_times"),
        runtime_config["store_list_retry_times"],
    )
    runtime_config["store_list_retry_wait"] = _as_int(
        super_browser_config.get("store_list_retry_wait"),
        runtime_config["store_list_retry_wait"],
    )
    runtime_config["restart_on_empty_store_list"] = _as_bool(
        super_browser_config.get("restart_on_empty_store_list"),
        runtime_config["restart_on_empty_store_list"],
    )

    return runtime_config
"""
  超级浏览器核心关键类
"""


class SuperBrowerCore(object):
    startCommandLine = False
    # ----------------------------------------->> 请求紫鸟超级浏览器API方法
    __GET_BROWSER_LIST = "getBrowserList"  # 获取店铺列表
    __START_BROWSER = "startBrowser"  # 启动店铺
    __STOP_BROWSER = "stopBrowser"  # 关闭店铺窗口
    __UPDATE_CORE = "updateCore"  # 更新内核
    __EXIT = "exit"  # 正常退出超级浏览器主进程

    def __init__(self):
        runtime_config = load_super_browser_runtime_config()
        self.super_brower_address = runtime_config["super_browser_address"]
        self.super_host = runtime_config["host"]
        self.super_port = runtime_config["port"]
        self.super_company = runtime_config["company"]
        self.super_account = runtime_config["username"]
        self.super_account_pwd = runtime_config["password"]
        self.is_headless = runtime_config["is_headless"]
        self.http_timeout = runtime_config["http_timeout"]
        self.http_retry_times = runtime_config["http_retry_times"]
        self.http_retry_wait = runtime_config["http_retry_wait"]
        self.update_core_before_get_list = runtime_config["update_core_before_get_list"]
        self.store_list_retry_times = max(1, runtime_config["store_list_retry_times"])
        self.store_list_retry_wait = max(0, runtime_config["store_list_retry_wait"])
        self.restart_on_empty_store_list = runtime_config["restart_on_empty_store_list"]

        if not os.path.exists(self.super_brower_address):
            logger.error(f"未找到超级浏览器安装目录： {self.super_brower_address}，请检查配置文件！")

        self.is_windows = platform.system() == 'Windows'
        self.is_mac = platform.system() == 'Darwin'
        logger.info(
            "SuperBrowser runtime config loaded: host={}, port={}, company={}, address={}",
            self.super_host,
            self.super_port,
            self.super_company,
            self.super_brower_address,
        )

    def __del__(self):
        # Do not kill the shared SuperBrowser client from object finalization.
        # XXL job objects are short-lived, while the browser client is shared by
        # later scheduled tasks.
        return

    def _user_info(self):
        return {
            "company": self.super_company,
            "username": self.super_account,
            "password": self.super_account_pwd,
        }

    def _is_port_open(self, host, port, timeout=1):
        try:
            with socket.create_connection((host, int(port)), timeout=timeout):
                return True
        except Exception:
            return False

    def _ensure_http_ready(self):
        if self._is_port_open(self.super_host, self.super_port):
            self.startCommandLine = True
            return True
        logger.warning("HTTP端口未就绪，尝试启动超级浏览器客户端...")
        # 强制允许重新启动
        self.startCommandLine = False
        self.startSuperBrowerByCommandLine()
        return self._is_port_open(self.super_host, self.super_port)

    def _safe_close_store(self, browser_oauth):
        try:
            self.close_store(browser_oauth)
        except Exception as e:
            logger.warning("关闭店铺异常：{}", e)

    def _is_debug_port_ready(self, port):
        url_version = f"http://127.0.0.1:{port}/json/version"
        try:
            resp = requests.get(url_version, timeout=2)
            if resp.ok:
                data = resp.json()
                if data.get("webSocketDebuggerUrl"):
                    return True
        except Exception:
            pass

        url_list = f"http://127.0.0.1:{port}/json"
        try:
            resp = requests.get(url_list, timeout=2)
            if resp.ok:
                data = resp.json()
                if isinstance(data, list):
                    for item in data:
                        if item.get("type") in ("page", "webview"):
                            return True
        except Exception:
            pass
        return False

    def _wait_debug_port_ready(self, port, timeout=15, interval=0.5):
        end_time = time.time() + timeout
        while time.time() < end_time:
            if self._is_debug_port_ready(port):
                return True
            time.sleep(interval)
        return False

    def startSuperBrowerByCommandLine(self):
        """
        使用HTTP通信方式启动超级浏览器
        """
        try:
            if self._is_port_open(self.super_host, self.super_port):
                self.startCommandLine = True
                logger.warning("超级浏览器HTTP方式已启动，监听端口：{}", self.super_port)
                return True

            logger.info("尝试启动超级浏览器，HTTP端口：{}", self.super_port)

            if self.is_windows:
                cmd = [self.super_brower_address, '--run_type=web_driver', '--ipc_type=http', '--port=' + str(self.super_port)]
            elif self.is_mac:
                cmd = ['open', '-a', self.super_brower_address, '--args', '--run_type=web_driver', '--ipc_type=http', '--port=' + str(self.super_port)]
            else:
                logger.error("不支持的操作系统")
                return False

            subprocess.Popen(cmd)
            end_time = time.time() + 35
            while time.time() < end_time:
                self.startCommandLine = self._is_port_open(self.super_host, self.super_port)
                if self.startCommandLine:
                    break
                time.sleep(1)
            if self.startCommandLine:
                logger.info("超级浏览器HTTP方式启动成功，监听端口：{}", self.super_port)
                return True

            logger.error("超级浏览器HTTP端口启动后仍未就绪：{}", self.super_port)
            return False
        except Exception as e:
            self.startCommandLine = False
            traceback.print_exc()
            logger.error("超级浏览器HTTP方式启动出现异常：{}", e)
            return False

    def send_http(self, data):
        """
        HTTP通信方式
        :param data: 请求数据
        :return: 响应结果
        """
        last_err = None
        for attempt in range(1, self.http_retry_times + 1):
            try:
                url = 'http://{}:{}'.format(self.super_host, self.super_port)
                response = requests.post(url, json.dumps(data).encode('utf-8'), timeout=self.http_timeout)
                return json.loads(response.text)
            except Exception as err:
                last_err = err
                logger.error("HTTP请求异常：{}", err)
                if attempt < self.http_retry_times:
                    self._ensure_http_ready()
                    logger.warning("HTTP请求失败({}/{}), {}秒后重试", attempt, self.http_retry_times, self.http_retry_wait)
                    time.sleep(self.http_retry_wait)
        logger.error("HTTP请求连续失败，放弃请求：{}", last_err)
        return None

    def start_browser(self):
        """
        启动客户端
        :return:
        """
        return self.startSuperBrowerByCommandLine()

    def browser_api(self, action, args=None):
        """
        紫鸟·超级浏览器API
        :param action: 方法
        :param args: 可选参数
        :return:
        """
        # 基础请求数据
        data = {
            "action": action,
            "requestId": str(uuid.uuid4()),
        }
        data.update(self._user_info())

        # 根据不同的action添加特定参数
        if action == self.__START_BROWSER:
            if args:
                data["isHeadless"] = args.get('isHeadless', 1 if self.is_headless else 0)
                data["isWaitPluginUpdate"] = 0
                data["isWebDriverReadOnlyMode"] = args.get('isWebDriverReadOnlyMode', 0)
                data["cookieTypeLoad"] = args.get('cookieTypeLoad', 1)
                data["cookieTypeSave"] = args.get('cookieTypeSave', 1)
                data["runMode"] = "1"
                data["isLoadUserPlugin"] = args.get('isLoadUserPlugin', False)
                data["pluginIdType"] = 1
                data["privacyMode"] = args.get('privacyMode', 0)

                if 'browserOauth' in args:
                    data["browserOauth"] = args['browserOauth']
                elif 'browserId' in args:
                    data["browserId"] = args['browserId']

        elif action == self.__STOP_BROWSER:
            if args and 'browserOauth' in args:
                data["browserOauth"] = args['browserOauth']
                data["duplicate"] = 0

        return data

    def update_core(self):
        """
        下载所有内核，打开店铺前调用，需客户端版本5.285.7以上
        因为http有超时时间，所以这个action适合循环调用，直到返回成功
        """
        data = {
            "action": "updateCore",
            "requestId": str(uuid.uuid4()),
        }
        data.update(self._user_info())
        while True:
            result = self.send_http(data)
            logger.debug("updateCore response: {}", json.dumps(result, ensure_ascii=False))
            if result is None:
                logger.info("等待客户端启动...")
                time.sleep(2)
                continue
            if result.get("statusCode") is None or result.get("statusCode") == -10003:
                logger.warning("当前版本不支持此接口，请升级客户端")
                return
            elif result.get("statusCode") == 0:
                logger.info("更新内核完成")
                return
            else:
                logger.info("等待更新内核: {}", json.dumps(result, ensure_ascii=False))
                time.sleep(2)

    def _collect_browser_diagnostics(self):
        diagnostics = {
            "host": self.super_host,
            "port": self.super_port,
            "listening_pid": None,
            "listening_process": None,
            "processes": [],
        }

        try:
            for conn in psutil.net_connections(kind="inet"):
                if not conn.laddr:
                    continue
                if conn.status == psutil.CONN_LISTEN and conn.laddr.port == self.super_port:
                    diagnostics["listening_pid"] = conn.pid
                    if conn.pid:
                        proc = psutil.Process(conn.pid)
                        try:
                            exe = proc.exe()
                        except Exception:
                            exe = ""
                        diagnostics["listening_process"] = {
                            "pid": proc.pid,
                            "name": proc.name(),
                            "exe": exe,
                        }
                    break
        except Exception as exc:
            diagnostics["port_error"] = str(exc)

        process_keywords = ("ziniao", "ziniaobrowser", "superbrowser", "starter")
        try:
            for proc in psutil.process_iter(["pid", "name", "create_time", "exe"]):
                info = proc.info
                name = (info.get("name") or "").lower()
                exe = (info.get("exe") or "").lower()
                if not any(keyword in name or keyword in exe for keyword in process_keywords):
                    continue

                create_time = info.get("create_time")
                diagnostics["processes"].append({
                    "pid": info.get("pid"),
                    "name": info.get("name"),
                    "start_time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(create_time)) if create_time else "",
                    "exe": info.get("exe") or "",
                })
        except Exception as exc:
            diagnostics["process_error"] = str(exc)

        return diagnostics

    def _log_browser_diagnostics(self, reason):
        try:
            logger.warning(
                "超级浏览器诊断({}): {}",
                reason,
                json.dumps(self._collect_browser_diagnostics(), ensure_ascii=False),
            )
        except Exception as exc:
            logger.warning("超级浏览器诊断失败({}): {}", reason, exc)

    def _wait_http_port_closed(self, timeout=10, interval=0.5):
        end_time = time.time() + timeout
        while time.time() < end_time:
            if not self._is_port_open(self.super_host, self.super_port):
                return True
            time.sleep(interval)
        return not self._is_port_open(self.super_host, self.super_port)

    def restart_browser_client(self):
        """
        受控重启紫鸟HTTP客户端。优先走官方 exit 接口，不做析构式杀进程。
        """
        logger.warning("准备重启超级浏览器HTTP客户端，端口：{}", self.super_port)
        try:
            self.exit_browser()
        except Exception as exc:
            logger.warning("调用超级浏览器exit接口异常：{}", exc)

        if not self._wait_http_port_closed():
            logger.warning("超级浏览器HTTP端口未在预期时间内关闭，将尝试复用当前端口状态")

        self.startCommandLine = False
        started = self.startSuperBrowerByCommandLine()
        if not started:
            self._log_browser_diagnostics("restart_failed")
        return started

    def _request_store_list_once(self):
        params = self.browser_api(action=self.__GET_BROWSER_LIST)
        resultJSON = self.send_http(params)

        if resultJSON is None:
            logger.error("获取店铺列表失败，HTTP请求无响应")
            return None, None

        statusCode = resultJSON.get('statusCode')
        if statusCode == 0:
            return resultJSON.get('browserList', []), resultJSON
        if statusCode == -10003:
            logger.error("登录失败，请检查账号密码：{}", json.dumps(resultJSON, ensure_ascii=False))
        else:
            logger.error("请求的店铺列表信息是错误，请求返回：{}", json.dumps(resultJSON, ensure_ascii=False))
        return None, resultJSON

    def getStoreInfosLists(self):
        """
        拿到当前账号权限内所有店铺信息
        """
        if not self._ensure_http_ready():
            logger.error("超级浏览器HTTP端口未就绪，无法获取店铺列表")
            self._log_browser_diagnostics("http_not_ready")
            return None

        if self.update_core_before_get_list:
            self.update_core()

        for attempt in range(1, self.store_list_retry_times + 1):
            browserList, resultJSON = self._request_store_list_once()
            if browserList:
                logger.info("请求数据目前是成功的！当前账号拿到店铺有：{}个", len(browserList))
                return browserList

            if browserList == []:
                logger.warning(
                    "超级浏览器接口返回空店铺列表({}/{}), company={}",
                    attempt,
                    self.store_list_retry_times,
                    self.super_company,
                )
                self._log_browser_diagnostics("empty_store_list")

                if attempt < self.store_list_retry_times:
                    time.sleep(self.store_list_retry_wait)
                    continue

                if self.restart_on_empty_store_list:
                    logger.warning("店铺列表连续为空，执行一次受控重启后重试")
                    if self.restart_browser_client():
                        browserList, resultJSON = self._request_store_list_once()
                        if browserList:
                            logger.info("重启后获取店铺列表成功，当前账号拿到店铺有：{}个", len(browserList))
                            return browserList
                        logger.error(
                            "重启后店铺列表仍为空或失败：{}",
                            json.dumps(resultJSON, ensure_ascii=False) if resultJSON else "无响应",
                        )
                return []

            return None

        return None

    def close_store(self, browser_oauth):
        """
        关闭店铺
        :param browser_oauth: 店铺授权码
        """
        action = self.__STOP_BROWSER
        args = {"browserOauth": browser_oauth}
        params = self.browser_api(action=action, args=args)

        resultJSON = self.send_http(params)

        if resultJSON is None:
            logger.error("关闭店铺失败，HTTP请求无响应")
            return False

        statusCode = resultJSON.get('statusCode')

        if statusCode == 0:
            logger.info("店铺关闭成功")
            return True
        elif statusCode == -10003:
            logger.error("登录失败：{}", json.dumps(resultJSON, ensure_ascii=False))
        else:
            logger.error("关闭店铺失败：{}", json.dumps(resultJSON, ensure_ascii=False))
        return False

    def exit_browser(self):
        """
        关闭超级浏览器客户端
        """
        data = {
            "action": self.__EXIT,
            "requestId": str(uuid.uuid4()),
        }
        data.update(self._user_info())

        logger.info("正在关闭超级浏览器客户端...")
        try:
            url = 'http://{}:{}'.format(self.super_host, self.super_port)
            response = requests.post(url, json.dumps(data).encode('utf-8'), timeout=10)
            return json.loads(response.text) if response.text else None
        except Exception as err:
            logger.warning("关闭超级浏览器客户端请求异常：{}", err)
            return None

    @retry(stop=stop_after_attempt(2), wait=wait_fixed(6), retry=retry_if_result(lambda r: r == (None, None)))
    def getStoreChromeWebDriver(self, browserName, browserOauth, browserIp=None, tags=None):
        """
        根据传入的店铺信息，打开店铺并返回浏览器对象
        :param browserName: 店铺名称
        :param browserOauth: 店铺授权码
        :param browserIp: 店铺IP（可选）
        :param tags: 店铺标签（可选）
        :return: (browser对象, 店铺信息字典) 或 (None, None) 或 (False, 错误信息)
        """
        logger.info("请求打开店铺：{}，授权码：{}，IP：{}，标签：{}", browserName, browserOauth, browserIp, tags)

        # 拼接打开店铺的参数
        args = {
            "browserOauth": browserOauth,
            "isHeadless": 1 if self.is_headless else 0,
            "isWebDriverReadOnlyMode": 0,
            "cookieTypeLoad": 1,
            "cookieTypeSave": 1,
            "privacyMode": 0
        }

        # 打开店铺
        action = self.__START_BROWSER
        params = self.browser_api(action=action, args=args)
        openBrowserResultJSON = self.send_http(params)

        if not openBrowserResultJSON:
            logger.error("浏览器启动失败，HTTP请求无响应")
            return None, None

        openStatusCode = openBrowserResultJSON.get('statusCode')

        if openStatusCode == 0:
            # 获取调试端口
            debuggingPort = openBrowserResultJSON.get('debuggingPort')
            if not debuggingPort:
                logger.error("未获取到debuggingPort")
                self._safe_close_store(browserOauth)
                return None, None

            try:
                if not self._wait_debug_port_ready(debuggingPort):
                    logger.error("debuggingPort就绪超时，端口：{}，店铺：{}", debuggingPort, browserName)
                    self._safe_close_store(browserOauth)
                    return None, None

                co = ChromiumOptions()#.auto_port()
                co.set_local_port(debuggingPort)
                co.set_argument('--no-sandbox')
                if self.is_headless:
                    co.set_argument('--headless=new')
                co.set_pref('download.prompt_for_download', False)
                page = ChromiumPage(co)

                # 使用Chromium连接到浏览器
                # browser = Chromium(debuggingPort)
                logger.info("成功连接到店铺浏览器，端口：{}", debuggingPort)

                # 获取IP检测页地址（新版本支持）
                ip_check_url = openBrowserResultJSON.get("ipDetectionPage")
                if ip_check_url:
                    logger.info("IP检测页地址：{}", ip_check_url)

                # 获取启动页地址
                launcher_page = openBrowserResultJSON.get("launcherPage")
                if launcher_page:
                    logger.info("启动页地址：{}", launcher_page)

                return page, openBrowserResultJSON

            except Exception as ex:
                logger.error(
                    "连接店铺浏览器失败 - 店铺：{}，授权码：{}，错误：{}",
                    browserName, browserOauth, ex)
                self._safe_close_store(browserOauth)
                traceback.print_exc()
                return None, None

        elif openStatusCode == -10003:
            logger.error("登录失败：{}", json.dumps(openBrowserResultJSON, ensure_ascii=False))
            return False, openBrowserResultJSON.get("msg", str(openBrowserResultJSON))
        else:
            logger.error(
                "打开店铺失败 - 店铺：{}，授权码：{}，响应：{}",
                browserName, browserOauth, json.dumps(openBrowserResultJSON, ensure_ascii=False))
            return False, openBrowserResultJSON.get("msg", str(openBrowserResultJSON))

        return None, None
