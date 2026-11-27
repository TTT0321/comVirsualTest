# 远程串口调试工具 实施计划（v6）

> 单 exe 双 Tab 桌面工具。实验室电脑打开物理串口并监听 TCP；本地电脑连入 TCP，把字节流写进一个**虚拟串口对**，供第三方程序以普通 COM 口透明接入。核心变化：虚拟串口驱动后端可插拔，**默认 HHD（用户态驱动，免 F7）**，com0com 兜底。

> 术语以 [GLOSSARY.md](../GLOSSARY.md) 为准。已定的硬约束见 [ADR-0001](../docs/adr/0001-keep-virtual-serial-pair.md) 与 [ADR-0002](../docs/adr/0002-virtual-serial-driver-backend.md)。

---

## 一、Summary

### 1.1 与 v5 的差异

| 维度 | v5 | v6 | 原因 |
|---|---|---|---|
| 虚拟串口驱动 | 仅 com0com | **HHD 优先，com0com 兜底，接口抽象** | com0com 依赖 `FLIGHTSIGNING`，不可交付 |
| GUI 栈 | tkinter + ttk | **PySide6** | 用户指定 |
| Python | 3.8（已 EOL） | **3.12 + uv** | PySide6 要求 3.9+ |
| 隧道数量 | 单连接 | 单连接，但按 N 可扩展设计 | 当前只需 1 对 |
| 日志层 | `Text` + `after()` 逐条插入 | `QPlainTextEdit` + `maximumBlockCount` | 见 3.4 |
| 端口枚举 | `list_ports` 全量 | 同，但按驱动后端过滤 | — |

### 1.2 最终链路

```
[驱动板]──物理串口──▶[实验室电脑 · 服务端 Tab]
                          │ 打开 COM1，115200/8/N/1
                          │ TCP 监听 0.0.0.0:8888
                          ▼
                      ══ TCP ══
                          ▼
                    [本地电脑 · 客户端 Tab]
                          │ 连远程 TCP
                          │ 打开虚拟串口 COMx（工具侧）
                          ▼
                    [虚拟串口对 COMx ↔ COMy]   ← 驱动后端：HHD / com0com
                          ▲
                          │ 第三方程序打开 COMy
                    [D:\ai\c++测试框架 · SerialCommunication]
```

---

## 二、现状与约束

### 2.1 已确认的事实

| 项 | 值 | 来源 |
|---|---|---|
| 目标 OS | Windows 10 19045 x64 | 本机 |
| Secure Boot | **已开启** | `UEFISecureBootEnabled=1` |
| `bcdedit /set testsigning on` | **被 Secure Boot 策略拒绝** | 实测 |
| 启动标志 | `FLIGHTSIGNING NOEXECUTE=OPTIN NOVGA` | `SystemStartOptions` |
| com0com 状态 | 服务 Running，3 对端口（`CNCA0/1/2`），`COM5/6`、`COM7/8` 已命名 | 注册表 |
| com0com 数据通路 | **正常**：`CNCA0` 写 13 字节，`CNCB0` 收到 | 实测 pyserial |
| com0com 签名 | `NotSigned`，`DriverVer = 01/25/2011, 2.2.2.0` | `Get-AuthenticodeSignature` |
| **HHD 驱动** | `oem175.inf` → `vsptdrv.inf`，v7.35.0.1753，UMDF 2 | `pnputil /enum-drivers` |
| **HHD 虚拟串口对** | `COM8 ↔ COM9` 双向收发正常 | 实测 pyserial（2026-11-27） |
| **HHD 免 F7 验证** | Secure Boot 开启、未按 F7、未启用 testsigning，正常工作 | 实测 |
| 第三方接入 | `ICommunication::connectSerial(portName, baudRate)` | `D:\ai\c++测试框架` |
| 第三方也支持 TCP | `connectTcp(host, port)`，`station1.json` 用的就是 | 同上 |

### 2.2 为什么必须免 F7

微软 2026-04 的 [Windows Driver Policy](https://support.microsoft.com/en-us/windows/hardware/drivers/the-windows-driver-policy) 原文：

> "Windows previously trusted drivers signed by the now-expired cross-signed program. However, with the April 2026 security update, these drivers are no longer trusted by default."

> "This feature applies to **kernel-mode drivers only**. User-mode applications are not affected by this policy."

因此：**内核态虚拟串口驱动（含 com0com 全部版本）不可交付**；用户态（UMDF）驱动不受影响。

### 2.3 驱动后端候选

| 方案 | 免费 | 签名方式 | 免 F7 | 成对 | 结论 |
|---|---|---|---|---|---|
| **HHD Free Virtual Serial Ports** | ✅ | UMDF 2 + GlobalSign | ✅ | ✅ | **首选** |
| `vcns/virtual-com` | ✅ MS-PL | UMDF 2 | ✅ | 单口 | 备选（v1.0，未签名） |
| com0com | ✅ | 未签名 | ❌ 需 `FLIGHTSIGNING`/F7 | ✅ | **兜底（仅本机开发）** |
| Eterlogic VSPE | ❌ $49.95 | 签名内核驱动 | ✅ | ✅ | 退路 |
| ELTIMA VSPD | ❌ $89.95 起 | WHQL | ✅ | ✅ | 贵 |
| 双 USB 转串口 + 交叉线 | 硬件 ~¥30 | 无驱动 | ✅ | ✅ | 物理退路 |

**HHD 免费版的限制（官方原文）**：

| 限制 | 确切含义 |
|---|---|
| No permanent devices | 端口**易失**：重启后消失，不自动重建。工具每次启动都要重新创建 |
| No multiple devices of the same type | 每**种类型**一个设备，不是总共一个。一对桥算一个类型 |
| No custom device names | 只限制设备管理器里的**显示名**，不限制 COM 号。`--local-port 3` 仍可用 |
| No use for commercial, government or military purposes | 见 2.4 |
| **Grace Period: 4 days** | ⚠ **语义不明**，见 2.5 |

**版本下限**：HHD 7.01（2025-06-25）把驱动从 UMDF 1.x 重写为 UMDF 2.x，因为微软停止为 UMDF 1.x 签名。**低于 7.01 的版本装不上。** 当前版本 7.35.01.1760（2026-10-01）。

### 2.4 商用许可

用户已确认为个人自用（Q20=a），免费版合规。若日后转商用，需购 Virtual Serial Ports（官方标价 ¥599.99 起）。

### 2.5 未验证项：Grace Period

`Grace Period: 4 days` 出现在产品规格栏，但**没有任何官方文档、KB、changelog 或社区帖解释其含义**。

最可能的读法（推断）：安装后 4 天内享有完整功能，之后永久降级为受限免费功能集，但**继续可用**。依据是：同值出现在 HHD 三个免费产品上；且免费与付费安装包仅差 696 字节，说明是同一二进制靠内嵌许可切换。

**这是交付前必须实测的头号风险。** 若第 5 天功能失效，退路是 VSPE（$49.95）或 `vcns/virtual-com`。

---

## 三、架构

### 3.1 模块划分

```
remote_serial_tool/
├── __main__.py            入口
├── app.py                 QApplication + 主窗口
├── config.py              配置读写（QSettings 或 JSON）
├── core/
│   ├── tunnel.py          隧道：双向中继 + 状态机 + 自动重连
│   ├── transport.py       抽象：TcpTransport / SerialTransport
│   ├── observer.py        旁观：字节流扇出给多个消费者（UI / 文件）
│   └── stats.py           计数器（收发字节、连接时长）
├── drivers/
│   ├── base.py            VirtualPortBackend 抽象基类
│   ├── hhd.py             HHD 实现
│   ├── com0com.py         com0com 实现
│   └── detect.py          探测已安装后端
├── ui/
│   ├── main_window.py     QTabWidget
│   ├── server_tab.py      服务端
│   ├── client_tab.py      客户端
│   ├── log_view.py        日志视图（封装 QPlainTextEdit）
│   ├── inject_panel.py    注入面板
│   └── widgets.py         复用控件
└── resources/
```

### 3.2 驱动后端抽象

这是 v6 的核心抽象。工具**不绑定**任何具体驱动的命令行细节。

```python
class VirtualPortBackend(ABC):
    """虚拟串口后端。所有实现都必须能在 Secure Boot 开启、不按 F7 的机器上工作。"""

    name: str                    # "hhd" / "com0com"
    requires_elevation: bool     # com0com install/remove 需提权；HHD 不需要

    @abstractmethod
    def probe(self) -> bool:
        """检测后端是否已安装可用。"""

    @abstractmethod
    def list_ports(self) -> list[VirtualPort]:
        """列出已有的虚拟串口（及其对端）。"""

    @abstractmethod
    def create(self, com_number: int | None = None) -> VirtualPort:
        """创建虚拟串口。com_number 为 None 时由后端分配。"""

    @abstractmethod
    def delete(self, port: VirtualPort) -> None:
        """删除。"""

    @abstractmethod
    def is_secure_boot_safe(self) -> bool:
        """该后端能否在 Secure Boot 开启且不按 F7 的前提下工作。"""
```

`VirtualPort` 是纯数据：`com_name`（`"COM10"`）、`peer`（对端 COM 名，管道模式下为 `None`）、`backend_name`、`device_ids`。

**`is_secure_boot_safe()` 的意义**：UI 用它决定是否显示警告横幅。com0com 返回 `False` 时，客户端 Tab 顶部显示：

> ⚠ 当前使用 com0com，该驱动未签名，需要系统处于 `FLIGHTSIGNING` 或每次开机按 F7。交付环境请改用 HHD。

### 3.2.1 两个后端的拓扑一致（成对模式）

HHD 和 com0com 都采用**成对**拓扑，抽象层可以完全统一：

| | com0com | HHD |
|---|---|---|
| 拓扑 | 成对：`COMx ↔ COMy` | 成对：`COMx ↔ COMy`（Local Bridge） |
| 工具占哪端 | 一端 | 一端 |
| 第三方占哪端 | 另一端 | 另一端 |
| 创建命令 | `setupc install PortName=COM5 PortName=COM6` | `rspcli -create bridge --bridge-ports 5,6` |
| 删除命令 | `setupc remove PortName=COM5` | `rspcli -delete 5` |
| 需要提权 | 是 | **是** |

**为什么不用管道模式**：HHD 也支持 `-create pipe`（单口接命名管道），但有两个问题——免费版配额下无优势；且 HHD 文档明确「管道只在客户端打开 COM 口时才真正创建」，工具必须先 `CreateNamedPipe` 再让 HHD 连入，时序复杂。成对模式与 com0com 完全同构，抽象层不需要分叉。

**已实测**（2026-11-27，本机）：HHD 7.35 建的 `COM8 ↔ COM9`，双向收发正常，Secure Boot 开启、未按 F7、未启用 testsigning。

### 3.2.2 HHD 命令行

`rspcli.exe`，位于 `%ProgramFiles%\HHD Software\Virtual Serial Port Tools\`。

**必须提权运行**——实测非管理员执行直接报 `The requested operation requires elevation`。

| 操作 | 命令 |
|---|---|
| 列出 | `rspcli.exe -list bridge` |
| 创建成对 | `rspcli.exe -create bridge --bridge-ports 5,6` |
| 删除 | `rspcli.exe -delete 5`（按端口号，不是设备名） |
| 帮助 | `rspcli.exe --help` |

返回值 `0` 为成功，否则为 `HRESULT`；错误写 STDOUT。

**没有 `-status` 动词**，只有 `-list`。要确认端口是否真的可用，需回退到枚举 `HKLM\HARDWARE\DEVICEMAP\SERIALCOMM` 或 WMI。

### 3.2.3 com0com 命令行

`setupc.exe`。v5 的踩坑记录仍然有效（见附录）。

| 操作 | 命令 |
|---|---|
| 列出 | `setupc list` |
| 创建对 | `setupc install PortName=COM5 PortName=COM6` |
| 删除 | `setupc remove PortName=COM5` → `remove CNCA0` → `remove CNCB0` 兜底 |

**需要提权**，移植 v5 的 `ShellExecuteExW` + `WaitForSingleObject` 实现。

### 3.3 隧道状态机

```
        ┌──────────┐
        │  Idle    │◀────────────┐
        └────┬─────┘             │
             │ start()           │ stop()
             ▼                   │
        ┌──────────┐             │
        │Connecting│─────────────┤
        └────┬─────┘  失败/超时   │
             │ ok                │
             ▼                   │
        ┌──────────┐             │
        │ Running  │─────────────┤
        └────┬─────┘             │
             │ 对端断开           │
             ▼                   │
        ┌──────────┐             │
        │Retrying  │─────────────┘
        └──────────┘
        每 3s 重试，无限次
```

**关键约束（Q26 的答案）**：进入 `Retrying` 时，**虚拟串口保持打开**。第三方程序看到的端口始终存在，只是暂时没有数据。否则第三方程序会因端口消失而崩溃或退出。

### 3.4 日志视图

Q28 定的是「可配置，默认 50000 行」。

```python
class LogView(QPlainTextEdit):
    def __init__(self, max_lines=50000):
        super().__init__()
        self.setReadOnly(True)
        self.setMaximumBlockCount(max_lines)   # Qt 自动丢弃头部，无需手写环形缓冲
        self.setCenterOnScroll(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setUndoRedoEnabled(False)         # 关键：禁用 undo 历史
        self._fmt = QTextCharFormat()          # 预建格式对象，避免热路径构造
```

`maximumBlockCount` 与 `centerOnScroll` 是 Qt 官方文档点名的日志查看器组合：布局按段落滚动而非像素精确高度计算，能处理明显更大的文档。

**跨线程**：worker 线程**绝不**碰 widget。统一走 Qt 信号：

```python
class LogBridge(QObject):
    line = Signal(str, str)   # (direction, text) —— 自动 QueuedConnection
```

Qt 的 `AutoConnection` 在跨线程时自动变成 `QueuedConnection`，槽函数在接收者线程的事件循环里执行，天然安全。这是 PySide6 相对 tkinter 的真实优势（不是性能，是**正确性**）。

**批量刷新**：即使有 `maximumBlockCount`，逐条 `appendPlainText()` 在高频下仍会产生大量重绘。用 50ms 定时器把队列里的行合并成一次 `appendPlainText("\n".join(lines))`。

### 3.5 线程模型

| 线程 | 职责 | 退出方式 |
|---|---|---|
| GUI 线程 | 所有 widget 操作 | — |
| 服务端接受线程 | `accept()` 循环 | `Event` + 关闭监听 socket |
| 服务端串口读线程 | `serial.read()` → 队列 | `cancel_read()` |
| 服务端 TCP 读线程 | `socket.recv()` → 队列 | `shutdown(SHUT_RDWR)` |
| 客户端 TCP 读线程 | 同上 | 同上 |
| 客户端串口读线程 | 同上 | `cancel_read()` |
| 重连调度 | `threading.Timer` | 取消定时器 |

**不用 asyncio**。理由是 115200 波特率下约 11.5 KB/s，吞吐不是瓶颈；而 asyncio 与 Qt 事件循环的融合需要 `qasync` 这类第三方 shim，且 `qasync` 官方声明 `Python >=3.8, <3.14`，是个需要跟踪的版本钉。threading 在这个规模下更简单、栈更可读。

---

## 四、界面

### 4.1 服务端 Tab（实验室电脑）

```
┌─ 服务端配置 ───────────────────────────────────────┐
│ 物理串口: [COM1 ▼] [刷新]                           │
│ 波特率: [115200▼] 数据位:[8▼] 校验:[None▼] 停止位:[1▼]│
│ TCP 监听端口: [8888]                                │
│ [启动服务]  [停止服务]                              │
│ 状态: ●运行中   客户端: 192.168.1.5   串口收:0 TCP收:0│
├─ 流量 ─────────────────────────────────────────────┤
│ 显示: ○ASCII ○HEX ○HEX+ASCII   ☑时间戳              │
│ ☑串口→TCP  ☑TCP→串口                                │
│ ┌───────────────────────────────────────────────┐  │
│ │ [12:00:01.234] 串口→TCP   AA 55 01 02         │  │
│ │ [12:00:01.301] TCP→串口   AA 55 01 02 0F 3C   │  │
│ └───────────────────────────────────────────────┘  │
│ 行数上限:[50000]  [清空] [保存日志]                 │
└────────────────────────────────────────────────────┘
```

### 4.2 客户端 Tab（本地电脑）

```
┌─ 虚拟串口驱动 ─────────────────────────────────────┐
│ 后端: (●)HHD  ( )com0com   [检测]                   │
│ [创建虚拟串口对]  [删除]                            │
│ 端口对: COM10 ↔ COM11                               │
│ ⚠ 或：当前后端 com0com 未签名，需 FLIGHTSIGNING/F7  │
├─ 远程连接 ─────────────────────────────────────────┤
│ 远程 IP:[192.168.1.100]  端口:[8888]                │
│ 工具占用:[COM10 ▼]  [连接] [断开]                   │
│ 状态: ●已连接（自动重连中…） 串口收:0 串口发:0      │
├─ 注入 ─────────────────────────────────────────────┤
│ 模式:○ASCII ○HEX   目标:☑隧道 ☐虚拟串口             │
│ ┌──────────────────────────┐  [发送] [清空]         │
│ │ *IDN?                    │                       │
│ └──────────────────────────┘                       │
│ ☐定时发送 间隔[1000]ms  ☐循环                       │
├─ 流量 ─────────────────────────────────────────────┤
│ （同服务端，含方向标记与时间戳）                     │
└────────────────────────────────────────────────────┘
```

**注入的两种目标**：

- **隧道**：直接写进 TCP，不经过虚拟串口。第三方程序看不到，适合探测设备响应
- **虚拟串口**：写进工具占用的那一端，第三方程序会读到

---

## 五、技术栈

| 项 | 选择 | 版本 |
|---|---|---|
| Python | 3.12 | `uv python install 3.12` |
| GUI | PySide6 | 6.8+ |
| 串口 | pyserial | 3.5+ |
| 依赖管理 | uv | `uv.lock` |
| 打包 | PyInstaller `--onedir --windowed` | 6.x |

### 5.1 LGPL 合规（PySide6 必做）

Qt 以 LGPL-3.0 分发。`--onedir` 模式下 Qt DLL 是独立文件，满足动态链接前提。仍需：

1. 随包附 `LICENSES/LGPL-3.0.txt`
2. 关于对话框显示显著声明：本程序使用 Qt（LGPL-3.0），用户有权替换 Qt 库
3. 提供 Qt 源码获取方式（链接到 download.qt.io 或书面承诺）

### 5.2 打包

```bat
uv sync --frozen
uv run pyinstaller --noconfirm --onedir --windowed ^
  --name remote_serial_tool ^
  --hidden-import serial.tools.list_ports_windows ^
  --exclude-module tkinter ^
  --exclude-module PySide6.QtWebEngineCore ^
  --exclude-module PySide6.Qt3DCore ^
  --exclude-module PySide6.QtMultimedia ^
  --exclude-module PySide6.QtCharts ^
  remote_serial_tool/__main__.py
```

`--exclude-module` 列表是体积关键：未裁剪的 PySide6 可达 200–800MB，裁剪后约 60–100MB。`opengl32sw.dll`（约 20MB）是软件 OpenGL 回退，纯 widgets 应用通常可删。

---

## 六、验证

### 6.1 驱动后端

1. `probe()` 能正确识别 HHD / com0com 是否安装
2. HHD 创建端口对后，`list_ports` 能看到两个新 COM 口
3. 向工具侧写字节，另一侧能读到（用 pyserial 脚本验证）
4. 删除端口对后，COM 口消失
5. com0com 后端在 Secure Boot 关闭的机器上同样通过

### 6.2 隧道

1. 服务端启动，串口被占用时给出明确错误
2. 客户端连入，双向数据通
3. **拔掉网线**：客户端进入 `Retrying`，**虚拟串口保持打开**（用另一进程打开对端验证不报错）
4. 恢复网络：自动重连成功，数据继续流动
5. 服务端主动停止：客户端进入 `Retrying`，不崩溃

### 6.3 第三方接入

```python
import serial
s = serial.Serial("COM11", 115200, timeout=1)
s.write(b"*IDN?\n")
print(s.read(100))
```

工具客户端流量区应同步显示该交互（`虚拟串口→` 与 `隧道→` 两个方向）。

### 6.4 日志压力

115200 波特率满速灌数据 5 分钟，UI 不卡顿、内存不增长、行数稳定在上限。

### 6.5 交付环境

1. 在一台**未装 com0com**、Secure Boot 开启的机器上安装 HHD，确认工具能驱动它
2. 确认全程**无需按 F7**
3. 确认 `Grace Period: 4 days` 的实际行为

---

## 七、风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| **HHD 免费版 4 天宽限期语义不明** | 可能交付后失效 | **交付前必须实测**；退路是 VSPE $49.95 |
| HHD「不能多对」限制 | 若将来需 2 对则不够 | 当前只需 1 对，符合 |
| com0com 依赖 `FLIGHTSIGNING` | 系统更新后失效 | 仅作开发期兜底，不进交付 |
| PySide6 体积 ~94MB | 分发不便 | `--exclude-module` 裁剪；可接受 |
| LGPL 合规遗漏 | 法律风险 | 见 5.1 三条 |
| 网络不稳定（GitHub 曾 16KB/s） | 依赖拉取慢 | uv 缓存 + 离线 wheel |

---

## 八、待办

- [x] 验证 HHD 在 Secure Boot 下免 F7 工作（2026-11-27，`COM8 ↔ COM9` 双向收发通过）
- [ ] **确认当前 HHD 是试用版还是免费版**，以及试用期后行为
- [ ] 确认 HHD 端口重启后是否保留（付费版会，免费版不会）
- [ ] 确认免费版 `Grace Period: 4 days` 的实际语义
- [ ] 迁移 `Com0comManager._run_elevated`（`ShellExecuteExW` + `WaitForSingleObject`）
- [ ] 搭建 uv 项目骨架
- [ ] 实现 `VirtualPortBackend` 抽象 + com0com 实现（本机已验证可用）
- [ ] 实现 HHD 后端（`rspcli -create bridge` / `-delete N`）
- [ ] 实现隧道与状态机
- [ ] 实现 UI 三个面板
- [ ] 打包并实测体积

---

## 附：v5 中仍然有效的踩坑记录

com0com 的 `remove` 语法在不同版本上接受度不一，实测过的兜底顺序：

1. `remove PortName=COM3`
2. `remove CNCA0`（按设备名，官方文档惯用）
3. `remove CNCB0`

全部失败后复查 `list`，端口对已消失也视为成功。这段逻辑在 v6 的 `drivers/com0com.py` 中保留。
