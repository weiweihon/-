# SuperBrowerService.py 功能说明

> 对应文件: `SuperBrowerService(1).py` | 最后更新: 2026-05-16

---

## 一、模块概述

`SuperBrowerService.py` 是紫鸟浏览器（SuperBrowser）的 Python 自动化驱动核心。它封装了紫鸟客户端的本地 HTTP API，向上层业务代码提供店铺浏览器的完整生命周期管理能力——从客户端启动、店铺列表获取、店铺浏览器打开、CDP 连接到店铺关闭和客户端退出。

### 核心能力

```
┌─────────────────────────────────────────────┐
│              SuperBrowerCore                │
├─────────────────────────────────────────────┤
│  配置层   │  进程管理  │  HTTP 通信  │ CDP  │
│  多源合并  │  启动/重启  │  重试+诊断  │ 连接  │
│  类型转换  │  优雅退出  │  RPC 封装  │ 接管  │
├─────────────────────────────────────────────┤
│  对外：getStoreInfosLists / getStoreChromeWebDriver  │
│       close_store / restart_browser_client          │
└─────────────────────────────────────────────┘
```

### 依赖关系

```
SuperBrowerService.py
├── DrissionPage (ChromiumPage, ChromiumOptions)  ← 浏览器自动化
├── psutil                                         ← 进程诊断
├── tenacity (retry)                               ← 重试策略
├── loguru                                         ← 结构化日志
├── config_manager (ConfigManager)                 ← 外部配置读取
└── Utils                                          ← 工具函数
```

---

## 二、配置系统

### 2.1 默认配置

```python
DEFAULT_SUPER_BROWSER_CONFIG = {
    "super_browser_address": r"C:\Program Files\ziniao\ziniao.exe",
    "host": "127.0.0.1",
    "port": 16851,
    "company": "sunway",
    "username": "IT-Walmart机器人",
    "password": "Uit68-35",
    "is_headless": False,
    "http_timeout": 120,               # 秒
    "http_retry_times": 3,
    "http_retry_wait": 2,              # 秒
    "update_core_before_get_list": False,
    "store_list_retry_times": 3,
    "store_list_retry_wait": 3,        # 秒
    "restart_on_empty_store_list": True,
}
```

### 2.2 配置加载流程

```
load_super_browser_runtime_config()
        │
        ▼
┌──────────────────┐
│ 从默认值创建副本   │  runtime_config = dict(DEFAULT_SUPER_BROWSER_CONFIG)
└────────┬─────────┘
         ▼
┌──────────────────┐
│ 读取 config.json  │  ConfigManager().get_super_browser_config()
└────────┬─────────┘
         ▼
┌──────────────────┐     ┌──────────────────────────────┐
│  逐字段覆盖       │────▶│ _pick_first_non_empty()      │  支持多键名别名
│  类型转换         │     │ _as_int() / _as_bool()       │  容错类型转换
└──────────────────┘     └──────────────────────────────┘
```

### 2.3 类型安全辅助函数

| 函数 | 用途 | 示例 |
|------|------|------|
| `_pick_first_non_empty(config, *keys, default)` | 按优先级从多个候选键取值，跳过 None/空串 | `_pick_first_non_empty(c, "port", "super_port", default=16851)` |
| `_as_int(value, default)` | 安全转整数，失败回退默认值 | `_as_int("16851", 16851)` → `16851` |
| `_as_bool(value, default)` | 安全转布尔，支持 `"true"/"1"/"yes"/"on"/"false"/"0"/"no"/"off"` | `_as_bool("yes", False)` → `True` |

**设计意图**: 配置可能来自 JSON 文件（类型正确）或环境变量（字符串），类型安全函数保证无论输入类型如何，内部始终拿到正确类型。

### 2.4 别名字段支持

| 规范键名 | 支持的别名 |
|----------|-----------|
| `super_browser_address` | `address` |
| `host` | `super_host` |
| `port` | `super_port` |
| `company` | `super_company` |
| `username` | `account`, `super_account` |
| `password` | `pwd`, `super_account_pwd` |
| `is_headless` | `isHeadless`, `headless` |

---

## 三、核心类 SuperBrowerCore

### 3.1 类结构

```python
class SuperBrowerCore(object):
    # ===== 类变量 =====
    startCommandLine = False              # 客户端 HTTP 服务是否就绪

    # ===== API 动作常量 =====
    __GET_BROWSER_LIST = "getBrowserList"  # 获取店铺列表
    __START_BROWSER     = "startBrowser"   # 启动店铺
    __STOP_BROWSER      = "stopBrowser"    # 关闭店铺窗口
    __UPDATE_CORE       = "updateCore"     # 更新内核
    __EXIT              = "exit"           # 正常退出

    # ===== 实例变量（从配置初始化）=====
    self.super_brower_address   # 紫鸟安装路径
    self.super_host             # HTTP API 监听地址
    self.super_port             # HTTP API 监听端口
    self.super_company          # 公司标识
    self.super_account          # 登录账号
    self.super_account_pwd      # 登录密码
    self.is_headless            # 是否无头模式
    self.http_timeout           # HTTP 超时
    self.http_retry_times       # HTTP 重试次数
    self.http_retry_wait        # HTTP 重试等待
    self.update_core_before_get_list   # 获取列表前更新内核
    self.store_list_retry_times        # 店铺列表重试
    self.store_list_retry_wait         # 店铺列表等待
    self.restart_on_empty_store_list   # 空列表重启
```

### 3.2 方法分类

```
SuperBrowerCore
├── [进程管理]
│   ├── startSuperBrowerByCommandLine()   启动客户端 (WebDriver 模式)
│   ├── restart_browser_client()          受控重启客户端
│   └── exit_browser()                    优雅退出客户端
│
├── [HTTP 通信]
│   ├── send_http(data)                   发送 HTTP 请求 (带重试)
│   ├── browser_api(action, args)         构建 RPC 请求数据
│   └── _ensure_http_ready()             确保 HTTP 端口就绪
│
├── [店铺管理]
│   ├── getStoreInfosLists()              获取店铺列表 (含重试+诊断)
│   ├── getStoreChromeWebDriver(...)      打开店铺并返回浏览器对象
│   └── close_store(browser_oauth)        关闭指定店铺
│
├── [内核管理]
│   └── update_core()                     下载/更新浏览器内核
│
├── [健康检查]
│   ├── _is_port_open(host, port)         TCP 端口连通性检查
│   ├── _is_debug_port_ready(port)        CDP 调试端口就绪检查
│   └── _wait_debug_port_ready(port)      等待 CDP 端口就绪
│
├── [诊断]
│   ├── _collect_browser_diagnostics()    收集进程级诊断信息
│   └── _log_browser_diagnostics(reason)  记录诊断日志
│
└── [内部辅助]
    ├── _user_info()                      构建认证信息字典
    ├── _safe_close_store(browser_oauth)  安全关闭店铺 (异常抑制)
    └── _request_store_list_once()        单次请求店铺列表
```

---

## 四、核心流程详解

### 4.1 启动流程

```
start_browser()
    └── startSuperBrowerByCommandLine()
            │
            ├── [快速检查] _is_port_open(host, port) → 已就绪则直接返回 True
            │
            ├── [构造命令]
            │   Windows: [ziniao.exe, --run_type=web_driver, --ipc_type=http, --port=16851]
            │   macOS:   [open, -a, ziniao.app, --args, --run_type=web_driver, --ipc_type=http, --port=16851]
            │
            ├── [启动进程] subprocess.Popen(cmd)  ← 非阻塞启动
            │
            ├── [等待就绪] time.sleep(5)  → _is_port_open()
            │
            └── [设置状态] self.startCommandLine = True/False
```

**设计要点**:
- 幂等性: 如果端口已处于监听状态，直接返回成功，避免重复启动
- 非阻塞启动: `subprocess.Popen` 不等待进程退出
- 固定等待 5 秒后验证端口连通性

### 4.2 HTTP 通信流程

```
send_http(data)
    │
    └── for attempt in 1..http_retry_times:
            │
            ├── POST http://{host}:{port}  (JSON body)
            │
            ├── 成功 → 返回 json.loads(response.text)
            │
            └── 失败:
                ├── 记录异常日志
                ├── _ensure_http_ready()   ← 尝试恢复客户端
                ├── sleep(http_retry_wait)
                └── 继续下一次重试
```

**设计要点**:
- 每次重试前都会调用 `_ensure_http_ready()` 尝试恢复 HTTP 服务
- 超出重试次数后返回 `None`（而非抛异常），由上层处理

### 4.3 获取店铺列表流程

```
getStoreInfosLists()
    │
    ├── [前置检查] _ensure_http_ready() → 失败则记录诊断并返回 None
    │
    ├── [可选] update_core()  ← if update_core_before_get_list
    │
    ├── [重试循环] for attempt in 1..store_list_retry_times:
    │       │
    │       ├── _request_store_list_once()
    │       │       ├── browserList 非空 → 成功返回
    │       │       ├── browserList == [] → 空列表处理
    │       │       └── browserList is None → HTTP 错误
    │       │
    │       └── [空列表处理]
    │           ├── 记录诊断日志
    │           ├── 未达重试上限 → sleep + 继续
    │           └── 达重试上限 + restart_on_empty_store_list:
    │               └── restart_browser_client() → 重试一次
    │
    └── 所有重试耗尽 → 返回 None
```

**返回值语义**:
| 返回值 | 含义 |
|--------|------|
| `[...]` (非空列表) | 成功获取店铺列表 |
| `[]` (空列表) | 账号无店铺权限或客户端状态异常 |
| `None` | HTTP 通信异常或登录失败 |

### 4.4 打开店铺并获取浏览器对象流程

```
getStoreChromeWebDriver(browserName, browserOauth, browserIp, tags)
    │   ↑ @retry(stop=2, wait=6, retry_if_result=lambda r: r == (None, None))
    │
    ├── [构建参数] args = {browserOauth, isHeadless, isWebDriverReadOnlyMode, ...}
    │
    ├── [发送 startBrowser] → 获取 openBrowserResultJSON
    │
    ├── [statusCode 分发]
    │   ├── == 0:
    │   │   ├── 获取 debuggingPort
    │   │   ├── _wait_debug_port_ready(debuggingPort, timeout=15s)
    │   │   ├── 构造 ChromiumOptions + 反检测参数
    │   │   ├── 创建 ChromiumPage(co)  ← 连接到紫鸟 CDP 端口
    │   │   └── 返回 (page, openBrowserResultJSON)
    │   │
    │   ├── == -10003:
    │   │   └── 返回 (False, "登录失败消息")
    │   │
    │   └── 其他错误:
    │       └── 返回 (False, "错误消息")
    │
    └── [异常处理]
        ├── debuggingPort 就绪超时 → _safe_close_store → 返回 (None, None)
        ├── ChromiumPage 连接失败 → _safe_close_store → 返回 (None, None)
        └── HTTP 无响应 → 返回 (None, None)
```

**返回值语义**:
| 返回值 | 含义 | 触发 tenacity 重试 |
|--------|------|:---:|
| `(ChromiumPage, dict)` | 成功 | 否 |
| `(None, None)` | 可重试错误（HTTP 超时、端口未就绪、连接异常） | **是** |
| `(False, str)` | 不可重试错误（登录失败、业务错误） | 否 |

**重试策略**:
- 使用 `tenacity.retry` 装饰器
- 最多重试 2 次，间隔 6 秒
- 仅当返回值为 `(None, None)` 时重试

### 4.5 客户端退出流程

```
exit_browser()
    │
    └── POST http://{host}:{port}  {"action": "exit", ...}
            │
            ├── 成功 → 返回响应 JSON
            └── 异常 → 记录警告日志，返回 None (不抛异常)

restart_browser_client()
    │
    ├── exit_browser()                              ← 优雅退出
    ├── _wait_http_port_closed(timeout=10s)         ← 等待端口释放
    ├── startCommandLine = False                    ← 重置状态
    ├── startSuperBrowerByCommandLine()             ← 重新启动
    └── 启动失败 → _log_browser_diagnostics("restart_failed")
```

**重要**: `__del__` 析构函数故意不杀进程。设计注释明确指出 "XXL job objects are short-lived, while the browser client is shared by later scheduled tasks"，意味着多个定时任务共享同一个紫鸟客户端实例。

---

## 五、诊断系统

### 5.1 进程级诊断

`_collect_browser_diagnostics()` 通过 `psutil` 收集三个维度的运行时信息：

1. **端口占用**: 16851 端口的监听进程 PID、进程名、可执行文件路径
2. **端口错误**: 如果 psutil.net_connections 抛出异常，记录异常信息
3. **关联进程**: 系统中所有 ziniao/superbrowser 相关进程列表（PID、名称、启动时间、路径）

```python
# 诊断输出格式
{
    "host": "127.0.0.1",
    "port": 16851,
    "listening_pid": 12345,
    "listening_process": {"pid": 12345, "name": "ziniao.exe", "exe": "C:\\..."},
    "processes": [
        {"pid": 12345, "name": "ziniao.exe", "start_time": "2026-05-16 10:30:00", "exe": "C:\\..."},
        {"pid": 12350, "name": "superbrowser.exe", "start_time": "2026-05-16 10:30:05", "exe": "C:\\..."}
    ]
}
```

### 5.2 诊断触发场景

| 触发场景 | reason 标签 |
|----------|------------|
| 店铺列表为空 | `empty_store_list` |
| HTTP 端口未就绪 | `http_not_ready` |
| 客户端重启失败 | `restart_failed` |

---

## 六、browser_api 数据构造逻辑

```python
def browser_api(self, action, args=None):
    data = {
        "action": action,
        "requestId": str(uuid.uuid4()),   # 每次请求唯一 ID
    }
    data.update(self._user_info())         # company + username + password

    if action == "startBrowser":
        data["isHeadless"] = 1 if is_headless else 0
        data["isWaitPluginUpdate"] = 0
        data["isWebDriverReadOnlyMode"] = args.get("isWebDriverReadOnlyMode", 0)
        data["cookieTypeLoad"] = 0
        data["cookieTypeSave"] = args.get("cookieTypeSave", 0)
        data["runMode"] = "1"
        data["isLoadUserPlugin"] = False
        data["pluginIdType"] = 1
        data["privacyMode"] = args.get("privacyMode", 0)
        # browserOauth 和 browserId 二选一
        data["browserOauth"] = args.get("browserOauth") or args.get("browserId")

    elif action == "stopBrowser":
        data["browserOauth"] = args["browserOauth"]
        data["duplicate"] = 0

    return data
```

---

## 七、安全设计要点

| 设计点 | 说明 |
|--------|------|
| 析构函数空操作 | `__del__` 不杀进程，避免影响共享客户端上的其他定时任务 |
| 优雅退出优先 | `restart_browser_client` 先调 `exit` API 再 wait 端口关闭，最后才重启 |
| 异常抑制关闭 | `_safe_close_store` 压制所有异常，确保关闭失败不阻断主流程 |
| 超时保护 | HTTP 请求、端口等待、CDP 就绪均有超时上限 |
| 诊断可观测 | 异常场景自动输出进程级诊断 JSON，方便排查 |
| 本地绑定 | HTTP API 仅绑定 127.0.0.1，不暴露到网络 |

---

## 八、使用示例

```python
from SuperBrowerService import SuperBrowerCore

# 1. 初始化（自动从 config.json 加载配置）
core = SuperBrowerCore()

# 2. 启动客户端
core.start_browser()

# 3. 获取店铺列表
stores = core.getStoreInfosLists()
print(f"共 {len(stores)} 个店铺")

# 4. 打开目标店铺并获取浏览器对象
page, info = core.getStoreChromeWebDriver(
    browserName="Walmart-US-01",
    browserOauth=stores[0]["browserOauth"],
)
if page:
    # 5. 执行业务操作
    page.get("https://seller.walmart.com")
    # ... 自动化操作 ...

    # 6. 关闭店铺
    core.close_store(stores[0]["browserOauth"])

# 7. 退出客户端（如果不再需要）
core.exit_browser()
```

---

## 九、已知限制与改进方向

| 限制 | 说明 | 改进方向 |
|------|------|---------|
| 客户端单例 | 多个 Core 实例共享同一 HTTP 端口 | 端口池或会话复用 |
| 固定等待 | `time.sleep(5)` 硬编码 | 改为指数退避轮询 |
| 密码硬编码 | 默认值中含明文密码 | 移除默认密码，强制配置文件提供 |
| 平台限制 | 仅支持 Windows/macOS | 考虑 Wine/虚拟机方案支持 Linux |
| 端口冲突 | 16851 端口可能被占用 | 支持端口自动探测或配置 |
