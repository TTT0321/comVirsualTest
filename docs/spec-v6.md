## Problem Statement

驱动板接在实验室电脑的物理串口上，而开发和调试在另一台电脑进行。现有的 `remote_serial_tool.py`（v5，1086 行 tkinter 单文件）虽然能做串口↔TCP 桥接，但有几个问题：

1. **虚拟串口驱动不可交付**。它依赖 com0com，而 com0com 是 2011 年的未签名内核驱动。微软 2026 年 4 月的 Windows Driver Policy 撤销了交叉签名信任，Secure Boot 开启时 `bcdedit /set testsigning on` 会被策略拒绝，F7 又只对单次启动有效。本机 com0com 能跑纯属 `FLIGHTSIGNING` 启动标志的副产品，系统更新后就会失效。

2. **第三方程序的接入方式不可协商**。`D:\ai\c++测试框架` 的 `ICommunication::connectSerial(portName, baudRate)` 只接受 `COM3` 这样的设备名，因此虚拟串口对必须保留，不能改成 TCP 直连。

3. **现有代码无法演进**。Python 3.8.5 已 EOL，tkinter 的日志层每行调用一次 `update()`，115200 波特率下会落后 2.3 倍。

4. **调试时看不到第三方程序的交互**。当第三方程序占用虚拟串口时，工具无法旁观它发了什么、设备回了什么。

## Solution

一个单 exe 双 Tab 的桌面工具。

**服务端 Tab**（实验室电脑）：选择物理串口、配置串口参数、监听 TCP，把物理串口与 TCP 双向中继，并旁观两个方向的流量。

**客户端 Tab**（本地电脑）：连接远程 TCP，创建并占用一个虚拟串口对的一端，把 TCP 与虚拟串口双向中继，旁观流量，并支持向隧道或虚拟串口注入命令。

**虚拟串口驱动后端可插拔**：默认 HHD（UMDF 2 用户态驱动，已实测在 Secure Boot 开启、不按 F7、未启用 testsigning 的条件下工作），com0com 作为开发期兜底。两个后端拓扑同构（都是成对 COM 口），抽象层统一。

用户拿到的结果：Secure Boot 保持开启，全程不按 F7，第三方程序以普通 COM 口接入，工具同时提供旁观与注入能力。

## User Stories

1. 作为在实验室电脑上部署工具的人，我想要选择一个物理串口并启动 TCP 服务，以便驱动板的数据能被远程访问。
2. 作为在实验室电脑上部署工具的人，我想要配置波特率、数据位、校验位、停止位，以便匹配驱动板的串口参数。
3. 作为在实验室电脑上部署工具的人，我想要在物理串口被其他程序占用时看到明确的错误提示，以便知道是端口冲突而非工具故障。
4. 作为在实验室电脑上部署工具的人，我想要指定 TCP 监听端口，以便在 8888 被占用时换一个端口。
5. 作为在实验室电脑上部署工具的人，我想要看到当前连接的客户端 IP，以便确认是谁连进来了。
6. 作为在实验室电脑上部署工具的人，我想要停止服务时干净地关闭串口和 socket，以便重新启动服务不必重启工具。
7. 作为在本地电脑上调试的人，我想要输入远程 IP 和端口并连接，以便建立到实验室的隧道。
8. 作为在本地电脑上调试的人，我想要工具自动检测已安装的虚拟串口驱动后端（HHD / com0com），以便不用手动填路径。
9. 作为在本地电脑上调试的人，我想要一键创建虚拟串口对，以便不用去开驱动自带的图形界面。
10. 作为在本地电脑上调试的人，我想要看到已创建的虚拟串口对及其两个 COM 口名，以便知道该把哪个口交给第三方程序。
11. 作为在本地电脑上调试的人，我想要一键删除虚拟串口对，以便清理不再需要的端口。
12. 作为在本地电脑上调试的人，我想要在删除端口失败时看到驱动返回的真实错误，以便判断是权限问题还是端口被占用。
13. 作为在本地电脑上调试的人，我想要工具占用虚拟串口对的一端，以便另一端留给第三方程序。
14. 作为在本地电脑上调试的人，我想要网络中断后工具自动重连，以便不用手动点重连。
15. 作为在本地电脑上调试的人，我想要重连期间虚拟串口保持打开，以便第三方程序不会因端口消失而崩溃。
16. 作为在本地电脑上调试的人，我想要看到隧道当前状态（空闲 / 连接中 / 运行中 / 重连中），以便判断数据为何不动。
17. 作为在本地电脑上调试的人，我想要旁观隧道两个方向的原始字节，以便分析协议。
18. 作为在本地电脑上调试的人，我想要旁观数据带时间戳和方向标记，以便分辨谁发的。
19. 作为在本地电脑上调试的人，我想要在 ASCII / HEX / HEX+ASCII 三种显示模式间切换，以便查看二进制协议。
20. 作为在本地电脑上调试的人，我想要单独开关每个方向的流量显示，以便专注一个方向。
21. 作为在本地电脑上调试的人，我想要把流量日志保存到文件，以便事后分析。
22. 作为在本地电脑上调试的人，我想要限制流量区的行数上限，以便长时间运行不会耗尽内存。
23. 作为在本地电脑上调试的人，我想要在用户已经向上滚动查看历史时不自动跳到底部，以便不被打断。
24. 作为在本地电脑上调试的人，我想要向隧道注入命令，以便在不被第三方程序看到的情况下探测设备响应。
25. 作为在本地电脑上调试的人，我想要向虚拟串口注入命令，以便模拟第三方程序发出的数据。
26. 作为在本地电脑上调试的人，我想要以 ASCII 或 HEX 构造注入内容，以便发送二进制命令。
27. 作为在本地电脑上调试的人，我想要定时重复发送同一条命令，以便观察周期性响应。
28. 作为在本地电脑上调试的人，我想要看到收发字节计数器，以便确认数据确实在流动。
29. 作为在本地电脑上调试的人，我想要工具提示当前后端是否能安全交付（com0com 不能），以便不会误把开发环境当成交付环境。
30. 作为使用第三方测试框架的人，我想要用 `serial.Serial("COM11", 115200)` 直接打开虚拟串口，以便不改动现有代码。
31. 作为使用第三方测试框架的人，我想要第三方程序与工具同时访问虚拟串口对的两端而不冲突，以便一边跑测试一边旁观。
32. 作为维护这个工具的人，我想要驱动后端抽象成接口，以便将来换驱动（VSPE 等）不用改核心逻辑。
33. 作为维护这个工具的人，我想要隧道逻辑与 Qt 完全解耦，以便能用假传输做单元测试。
34. 作为维护这个工具的人，我想要驱动的命令行调用通过可注入的 runner，以便用预设输出测试解析逻辑。
35. 作为维护这个工具的人，我想要配置持久化，以便重启后不用重新填参数。
36. 作为维护这个工具的人，我想要工具在关闭时释放所有线程、socket、串口和定时器，以便不留孤儿进程。
37. 作为打包这个工具的人，我想要 PyInstaller 目录模式产物，以便实验室电脑无需安装 Python。
38. 作为打包这个工具的人，我想要排除未使用的 Qt 模块，以便产物体积控制在 100MB 以内。
39. 作为打包这个工具的人，我想要随包附带 LGPL-3.0 文本和 Qt 使用声明，以便满足 PySide6 的许可义务。
40. 作为使用这个工具的人，我想要工具以管理员权限启动，以便创建虚拟串口时不需要每次弹 UAC。

## Implementation Decisions

### 技术栈

- **Python 3.12 + uv**。现有 3.8.5 已 EOL，PySide6 要求 3.9+。
- **PySide6**（LGPL-3.0），日志用 `QPlainTextEdit` + `setMaximumBlockCount()` + `setCenterOnScroll(True)` + `setUndoRedoEnabled(False)`。这是 Qt 文档点名的日志查看器组合。
- **pyserial 3.5+**，用 `serial_for_url()` 而非直接 `Serial()`，以便获得 `spy://` 等调试能力。
- **PyInstaller `--onedir --windowed`**，配合 `--exclude-module` 裁剪。
- **threading，不用 asyncio**。115200 波特率约 11.5 KB/s，吞吐不是瓶颈；asyncio 与 Qt 事件循环融合需 `qasync`（官方声明 `Python >=3.8, <3.14`），是不必要的版本钉。

### 模块划分

```
remote_serial_tool/
├── __main__.py          入口，含管理员权限检查
├── app.py               QApplication + 主窗口
├── config.py            配置持久化
├── core/
│   ├── transport.py     Transport 抽象 + SerialTransport + TcpTransport + 测试用假传输
│   ├── tunnel.py        隧道：双向中继 + 状态机 + 自动重连
│   ├── observer.py      流量扇出（UI / 文件）
│   └── stats.py         计数器
├── drivers/
│   ├── base.py          VirtualPortBackend 抽象 + VirtualPort 数据类
│   ├── hhd.py           HHD 实现
│   ├── com0com.py       com0com 实现
│   └── detect.py        探测已安装后端
└── ui/
    ├── main_window.py   QTabWidget
    ├── server_tab.py
    ├── client_tab.py
    ├── log_view.py
    ├── inject_panel.py
    └── widgets.py
```

### 接缝一：传输边界（主测试接缝）

隧道通过 `Transport` 抽象与外界交互，`Transport` 只有三个操作：`read() -> bytes`、`write(data: bytes)`、`close()`。

```python
class Transport(ABC):
    def read(self) -> bytes: ...        # 阻塞，返回空 bytes 表示对端关闭
    def write(self, data: bytes) -> None: ...
    def close(self) -> None: ...
```

`Tunnel` 接受两个 `Transport`，不依赖 Qt、不依赖真实 I/O。测试注入内存管道即可覆盖全部核心逻辑。

`Tunnel` 对外暴露：
- 状态查询（`Idle` / `Connecting` / `Running` / `Retrying`）
- 状态变更回调（由 UI 层桥接到 Qt 信号）
- 流量回调 `(direction, timestamp, data)`
- `start()` / `stop()`

状态机：

```
Idle ──start()──▶ Connecting ──ok──▶ Running ──对端断开──▶ Retrying
  ▲                    │                  │                    │
  └────── stop() ──────┴──────────────────┴────────────────────┘
                                    每 3s 重试，无限次
```

**关键约束**：进入 `Retrying` 时虚拟串口必须保持打开，只有 TCP 侧重建。

### 接缝二：后端命令边界（次测试接缝）

两个后端都通过可注入的 `runner` 执行外部命令：

```python
Runner = Callable[[list[str]], tuple[int, str]]   # (exit_code, stdout+stderr)
```

`HhdBackend(runner)` 和 `Com0comBackend(runner)` 用假 runner 返回预设输出，即可测试命令行构造、输出解析、错误映射。

`VirtualPortBackend` 接口：

```python
class VirtualPortBackend(ABC):
    name: str
    requires_elevation: bool

    def probe(self) -> bool: ...
    def list_ports(self) -> list[VirtualPort]: ...
    def create(self, com_number: int | None = None) -> VirtualPort: ...
    def delete(self, port: VirtualPort) -> None: ...
    def is_secure_boot_safe(self) -> bool: ...
```

`VirtualPort` 是纯数据：`com_name`、`peer`、`backend_name`、`device_ids`。

### 驱动命令行

**HHD**（`rspcli.exe`，位于 `%ProgramFiles%\HHD Software\Virtual Serial Port Tools\`）：

- 列出：`rspcli -list bridge`
- 创建：`rspcli -create bridge --bridge-ports 5,6`
- 删除：`rspcli -delete 5`（按端口号）
- 返回 `0` 成功，非零为 `HRESULT`；错误写 STDOUT
- **无 `-status` 动词**，只能 `-list`；确认端口可用需回退到枚举 `HKLM\HARDWARE\DEVICEMAP\SERIALCOMM`

**com0com**（`setupc.exe`）：

- 列出：`setupc list`
- 创建：`setupc install PortName=COM5 PortName=COM6`
- 删除兜底顺序：`remove PortName=COM5` → `remove CNCA0` → `remove CNCB0`；全部失败后复查 `list`，端口对已消失也视为成功

**两个后端都需要提权**（HHD 实测非管理员直接报 `The requested operation requires elevation`）。工具以 manifest `requireAdministrator` 整体提权，启动时弹一次 UAC。

提权调用移植 v5 的 `ShellExecuteExW(runas)` + `WaitForSingleObject` 实现。

### 线程模型

| 线程 | 职责 | 退出方式 |
|---|---|---|
| GUI 线程 | 所有 widget 操作 | — |
| 服务端 accept 线程 | `accept()` 循环 | `Event` + 关闭监听 socket |
| 服务端串口读线程 | `serial.read()` | `cancel_read()` |
| 服务端 TCP 读线程 | `socket.recv()` | `shutdown(SHUT_RDWR)` |
| 客户端 TCP 读线程 | 同上 | 同上 |
| 客户端串口读线程 | 同上 | 同上 |
| 重连调度 | `threading.Timer` | 取消定时器 |

worker 线程**绝不**碰 widget。跨线程一律走 Qt 信号（`AutoConnection` 跨线程时自动变 `QueuedConnection`）。

### 日志视图

- 行数上限默认 50000，可配置
- 50ms 定时器把队列里的行合并成一次 `appendPlainText("\n".join(lines))`，不逐条追加
- 只在用户已贴底时自动滚动（`verticalScrollBar().value() == maximum()`）
- 方向用颜色区分，`QTextCharFormat` 预建，不在热路径构造

### 注入

两种目标：
- **隧道**：直接写进 TCP，不经过虚拟串口，第三方程序看不到
- **虚拟串口**：写进工具占用的那一端，第三方程序会读到

定时发送用 `QTimer`，不用线程。

### 配置

持久化到 JSON（与 v5 一致），存：串口参数、远程 IP/端口、TCP 监听端口、日志行数上限、驱动后端选择、驱动可执行文件路径。

### 打包与许可

PyInstaller `--onedir --windowed`，`--exclude-module` 排除 `tkinter`、`QtWebEngineCore`、`Qt3DCore`、`QtMultimedia`、`QtCharts`。产物目标 60–100MB。

LGPL 合规三件事：随包附 `LICENSES/LGPL-3.0.txt`；关于对话框显示 Qt 使用声明与用户替换权利；提供 Qt 源码获取方式。

## Testing Decisions

### 什么算好测试

只测外部可观察的行为，不测实现细节。具体来说：

- 测「写入 A 端的字节出现在 B 端」，不测「内部用了哪个队列」
- 测「对端断开后状态变成 Retrying」，不测「重连定时器的间隔变量是 3.0」
- 测「给 `rspcli -list bridge` 的输出能解析出 COM8/COM9」，不测「正则用了哪个分组」

### 接缝一：Tunnel（用假 Transport）

覆盖：
- 双向字节透传，包括空写入与分片写入
- 一侧关闭时另一侧收到关闭信号
- 状态迁移：`Idle → Connecting → Running → Retrying → Running`
- `stop()` 从任意状态都能回到 `Idle`，且不泄漏线程
- 重连在虚拟时钟下按 3s 间隔触发，且是无限的
- **`Retrying` 期间 Transport A（虚拟串口侧）保持打开**——这是最关键的行为断言
- 流量回调收到正确的 `(direction, timestamp, data)`
- 计数器累加正确
- 异常路径：`read()` 抛异常时进入 `Retrying` 而不是崩溃

### 接缝二：驱动后端（用假 runner）

覆盖：
- `probe()` 在可执行文件存在/不存在时返回正确结果
- `list_ports()` 能解析真实格式的 `rspcli -list bridge` 与 `setupc list` 输出
- `list_ports()` 在输出为空时返回空列表而非抛异常
- `create()` 构造出正确的命令行参数
- `delete()` 在 com0com 上按兜底顺序尝试，全部失败时报告所有尝试的真实错误
- 非零退出码映射成有意义的异常，携带驱动的原始 stderr
- `is_secure_boot_safe()`：HHD 为 `True`，com0com 为 `False`

### 不测的部分

UI 层不做自动化测试。PySide6 widget 测试投入产出比低，界面通过手工验收（见下方验证清单）。

### 测试的先行经验

仓库当前**没有任何测试基础设施**——无 `pyproject.toml`、无 `tests/`、无 pytest 配置。这是从零建立，没有可参照的先行经验。

建议结构：

```
tests/
├── core/
│   └── test_tunnel.py
└── drivers/
    ├── test_hhd.py
    └── test_com0com.py
```

用 pytest。假对象（假 Transport、假 runner）放在 `tests/fakes.py`，因为两个接缝的测试都要用。

## Out of Scope

- **多隧道并发**。当前只需一对虚拟串口。架构上按可扩展设计（`Tunnel` 不假设全局单例），但不实现多路复用 UI。
- **虚拟串口驱动本身的实现**。工具只调用已安装的驱动，不开发驱动。
- **管道模式（`-create pipe`）**。已否决，见 ADR-0002。
- **com0com 在交付环境的使用**。它只是开发期兜底，交付环境必须用 HHD 或等效的已签名驱动。
- **跨平台**。仅 Windows。
- **第三方程序（`D:\ai\c++测试框架`）的任何改动**。它的接入方式是不可协商的约束。
- **驱动自动安装**。工具假设驱动已由用户安装。
- **RFC 2217 协议支持**。第三方只认 COM 口，不需要串口语义的隧道传输。
- **UI 自动化测试**。

## Further Notes

### 交付前的头号风险

**HHD 免费版的 `Grace Period: 4 days` 语义不明。** 官方规格栏有这一项，但没有任何文档、KB、changelog 或社区帖解释它。

最可能的读法是「安装后 4 天内享完整功能，之后永久降级为受限免费功能集但继续可用」，但这是推断，不是事实。

当前机器上装的是 **Virtual Serial Port Tools（付费版试用）**，不是免费的 Free Virtual Serial Ports。需要确认：

1. 试用期（14 天）结束后是否停止工作
2. 免费版的 4 天宽限期到底限制什么
3. 端口在重启后是否保留（付费版会，免费版不会）

若 HHD 路线不可行，退路依次是：Eterlogic VSPE（x64 $49.95）、`vcns/virtual-com`（MS-PL 开源 UMDF 2，但 v1.0 未生产就绪）、两片 USB 转串口 + 交叉线（约 ¥30 硬件）。

### 已实测的事实（2026-11-27）

| 项 | 结果 |
|---|---|
| HHD 驱动 | `oem175.inf` → `vsptdrv.inf`，v7.35.0.1753，UMDF 2 |
| HHD 虚拟串口对 | `COM8 ↔ COM9` 双向收发正常 |
| Secure Boot | 开启 |
| 是否按 F7 | 否 |
| testsigning | 未启用 |
| com0com 数据通路 | `CNCA0` ↔ `CNCB0` 正常 |

### 为什么保留虚拟串口而不是 TCP 直连

`D:\ai\c++测试框架` 的 `ICommunication` 同时支持 `connectTcp` 和 `connectSerial`，`station1.json` 用的就是 TCP。理论上改成 TCP 直连可以完全绕开驱动问题。

但第三方程序的接入方式是不可协商的硬约束——本地调用方只接受串口设备名。详见 ADR-0001。

### 现有代码的处置

`remote_serial_tool.py`（v5）**重写**，不增量改造。架构变了（单后端→多后端抽象、串口桥→隧道中继、tkinter→PySide6），改造复杂度高于重写。

但有两段逻辑值得移植：
1. `Com0comManager._run_elevated` 的 `ShellExecuteExW` + `WaitForSingleObject`（踩过坑）
2. `delete_pair` 的多语法兜底顺序（附录记录）

`remote_driver_board_debugger_plan.md`（v5）已标注废弃，保留作历史记录。

### 手工验收清单

驱动后端：
1. `probe()` 正确识别 HHD / com0com 是否安装
2. HHD 创建端口对后，端口列表能看到两个新 COM 口
3. 向工具侧写字节，另一端能读到
4. 删除端口对后，COM 口消失

隧道：
5. 服务端启动，串口被占用时给出明确错误
6. 客户端连入，双向数据通
7. **拔掉网线**：进入 Retrying，虚拟串口保持打开（用另一进程打开对端验证不报错）
8. 恢复网络：自动重连成功，数据继续流动
9. 服务端主动停止：客户端进入 Retrying，不崩溃

第三方接入：
10. `serial.Serial("COM11", 115200)` 能打开并收发
11. 工具流量区同步显示该交互

压力：
12. 115200 满速灌数据 5 分钟，UI 不卡顿、内存不增长、行数稳定在上限

交付环境：
13. 在未装 com0com、Secure Boot 开启的机器上安装 HHD，工具能驱动它
14. 全程无需按 F7
