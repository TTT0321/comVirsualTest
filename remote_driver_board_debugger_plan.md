# 远程驱动板串口调试工具 实施计划（v5）

> ⚠ **本文档已废弃（2026-11-27）。** 现行方案见 [docs/plan-v6.md](docs/plan-v6.md)。
> 废弃原因：com0com 在 Secure Boot 开启的机器上不可交付（微软 2026-04 Windows Driver Policy 撤销交叉签名信任），v6 改用 HHD 用户态驱动；GUI 栈由 tkinter 改为 PySide6。
> 本文保留作为历史记录——附录中的 com0com `remove` 语法兜底经验在 v6 中仍然沿用。

> 单 tkinter GUI 双 Tab 工具，PyInstaller 目录模式打包成 exe。客户端页面内置「虚拟串口对管理」面板——用户输入 com0com 路径后，可直接在界面上创建/列出/删除虚拟串口对。其他代码用 pyserial 打开虚拟串口对的另一端即可透明接入。服务端页面在实验室电脑配置物理串口并启动 TCP 服务器。

---

## 一、Summary（概要）

新建 `remote_serial_tool.py`，单文件 `tkinter.ttk.Notebook` 双页面。用 PyInstaller 目录模式（`--onedir`）打包，使实验室电脑无需装 Python 即可运行。

最终链路：

```
[本地电脑]                                                [实验室电脑]            [驱动板]
 remote_serial_tool.exe (客户端页面)                        remote_serial_tool.exe(服务端页面)
  ┌ 虚拟串口对管理面板 (调用 com0com setupc.exe)            ┌ 物理串口 COM1 (页面选)
  │   - 列出对 / 创建对 / 删除对                              │ 参数 115200/8/N/1 (页面选)
  ├ 调试界面：旁观/注入命令                                  ├ TCP 服务器 0.0.0.0:8888
  ├ 工具打开 COM3 (虚拟串口对一端)                          │
  │   ▲ 虚拟串口对内部直连                                    │
  │   │  com0com 驱动                                         │
  ├─ COM4 (其他代码用 pyserial 打开)                         │
  │                                                          │
  └── TCP ──────────────────────────────────────────────────▶│ 透明双向转发 TCP ↔ 物理串口
                                                                  ▼
                                                               驱动板
```

**核心思路**：用户预先安装 com0com，在工具客户端页面输入 `setupc.exe` 路径（路径持久化到配置文件）。工具通过 ShellExecuteW 提权调用 setupc 实现「列出对/创建对/删除对」，无需用户敲命令行。之后工具打开虚拟串口对的 A 端（如 COM3），其他代码打开 B 端（如 COM4）即可透明通信。

---

## 二、Current State Analysis（现状）

### 2.1 已有资产
| 文件 | 角色 | 处置 |
|---|---|---|
| [serial_bridge_remote.py](file:///d:/0412/testcode/serial_bridge_remote.py) | 旧远程端 CLI | 保留不动；新工具服务端 Tab 是其 GUI 超集 |
| [serial_bridge_local.py](file:///d:/0412/testcode/serial_bridge_local.py) | 旧本地端 CLI | 保留不动；新工具客户端 Tab 是其 GUI 超集 |
| [设备通信框架/](file:///d:/0412/testcode/设备通信框架/docs/设计方案.md) | C++ 中间件 | 本次不集成 |

### 2.2 现有痛点
1. CLI 脚本参数硬编码、无可视化。
2. 实验室电脑无 Python，旧脚本无法直接运行。
3. 无内置调试界面。
4. 现有本地端硬依赖虚拟串口对，但无 GUI 管理工具，用户需手敲 setupc 命令。

### 2.3 不变约束
- 远程端能直接打开物理串口；本地与实验室间 TCP 可达。
- 其他代码用纯串口 API（pyserial 打开 COM 口）接入本地工具，**不改 TCP**。
- 实验室电脑无 Python，工具必须能以独立 exe 运行。
- com0com 驱动由用户预先安装；工具仅调用其 `setupc.exe`，不再依赖其他虚拟串口驱动。

---

## 三、Proposed Changes（变更）

### 变更 1：新建 `remote_serial_tool.py`

**文件**：d:\0412\testcode\remote_serial_tool.py（新建）

#### 3.1.1 整体结构

```python
class RemoteSerialTool(tk.Tk):
    def __init__(self):
        nb = ttk.Notebook(self)
        nb.add(ServerTab(nb), text="服务端")
        nb.add(ClientTab(nb), text="客户端")

class ServerTab(ttk.Frame):
    """实验室电脑：选物理串口 + 启动 TCP 服务器"""

class ClientTab(ttk.Frame):
    """本地电脑：虚拟串口对管理 + 连远程 TCP + 调试旁观/注入"""

class Com0comManager:
    """封装 com0com setupc.exe 的列出/创建/删除调用
    - 普通用户身份运行时用 ShellExecuteW(runas) 提权
    - 路径从 config.json 读取/保存
    - list 命令不提权（普通用户也能读）；install/remove 提权"""
```

#### 3.1.2 服务端页面布局

```
┌─ 服务端配置 ──────────────────────────────────┐
│ TCP 监听端口: [8888]                          │
│ 物理串口号:   [COM1 ▼] (下拉枚举可用 COM)      │
│ 波特率: [115200▼] 数据位:[8▼] 校验:[None▼]      │
│ 停止位:[1▼]  读取超时(秒):[0.1]                │
│ [启动服务]  [停止服务]                         │
│ 状态: ●运行中  客户端: -  串口收:0  TCP收:0     │
├─ 日志 ────────────────────────────────────────┤
│ [时间] ...                                    │
└────────────────────────────────────────────────┘
```

行为：
1. 启动时按页面参数打开物理串口（失败弹窗，不启 TCP）。
2. 开 TCP 服务器（`SO_REUSEADDR`，单客户端）。
3. 客户端连入后启动 `serial_to_tcp` / `tcp_to_serial` 两条线程。
4. 客户端断开继续监听；物理串口保持打开直到「停止服务」。
5. `threading.Lock` 保护句柄；`self.after(0, ...)` 投递日志。

#### 3.1.3 客户端页面布局

```
┌─ 客户端配置 ──────────────────────────────────┐
│ 远程 IP: [192.168.1.100]  端口: [8888]        │
│ 本地虚拟串口(工具打开): [COM3 ▼]               │
│ [刷新端口列表]  [连接]  [断开]                  │
│ 状态: ●已连接  串口收:0 串口发:0 TCP收:0 TCP发:0│
├─ 虚拟串口对管理 ───────────────────────────────┤
│ com0com 路径: [C:\com0com\setupc.exe] [保存]   │
│ [列出对]  [创建对...]  [删除选中]               │
│ ┌────────────────────────────────────────┐    │
│ │ 端口对列表 (Listbox, 单选)              │    │
│ │  COM3 <-> COM4   (CNCA0/CNCB0)         │    │
│ │  COM5 <-> COM6   (CNCA1/CNCB1)         │    │
│ └────────────────────────────────────────┘    │
├─ 发送区（调试注入）───────────────────────────┤
│ 模式: ○ASCII ○HEX  ☐ 注入到TCP  ☐ 注入到串口   │
│ ┌────────────────────────┐ [发送] [清空]       │
│ │ 命令输入框               │                   │
│ └────────────────────────┘                   │
│ ☐ 定时发送  间隔[1000]ms  ☐ 循环              │
├─ 接收区（旁观）────────────────────────────────┤
│ 显示模式: ○ASCII ○HEX ○HEX+ASCII  ☑ 时间戳    │
│ ☑ 显示 TCP→串口 流量  ☑ 显示 串口→TCP 流量     │
│ ┌──────────────────────────────────────────┐  │
│ │ 接收数据（只读，自动滚动）                  │  │
│ └──────────────────────────────────────────┘  │
│ [清空]  [保存日志]  → xxx.log                 │
└────────────────────────────────────────────────┘
```

行为：
1. com0com 路径首次输入后点「保存」→ 写入 `config.json`，下次启动自动填充。
2. 「列出对」：调用 `setupc.exe list`（不需提权，subprocess 直接运行）→ 解析输出填充 Listbox。
3. 「创建对...」：弹 `CreatePairDialog`，填端口 A/B（如 COM3/COM4）→ 用 `ShellExecuteW(runas)` 提权运行 `setupc.exe install PortName=COM3 PortName=COM4` → 自动刷新列表。
4. 「删除选中」：取 Listbox 当前选中的对 → `setupc.exe remove PortName=COMA`（提权）→ 刷新。
   > 实测补充（2026-08）：部分环境 `remove PortName=` 语法不被接受，工具已改为多语法兜底：
   > 依次尝试 `remove PortName=COMA` → `remove CNCAx` → `remove CNCBx`（设备名删除，
   > 官方文档惯用写法），失败时先做非提权诊断运行捕获 setupc 真实报错（语法/占用/权限），
   > 全部失败后复查 `list` 确认对已消失即视为成功。
5. 「连接」：先按页面参数打开本地虚拟串口 COM3（失败弹窗提示先创建对），再 TCP `connect((ip, port))`。
6. 启动两条转发线程：
   - `serial_to_tcp`：从 COM3 读 → `sendall` 到 TCP；同时投递接收区（标 `串口→`）。
   - `tcp_to_serial`：从 TCP `recv` → 写入 COM3；同时投递接收区（标 `TCP→`）。
7. 调试发送框（注入）：
   - 默认勾选「注入到TCP」：直接发到 TCP（不经过 COM3），其他代码不受影响。
   - 勾选「注入到串口」：写入 COM3（其他代码会看到）。
   - HEX 模式忽略空格/换行解析为字节。
8. 定时发送用 `self.after(ms, ...)` 周期触发。
9. 接收区只读 Text，跨线程用 `self.after(0, ...)` 更新；自动滚动。
10. 「断开」/关窗：关 socket、关 COM3、停线程、停定时器。

#### 3.1.4 「创建虚拟串口对」对话框

点「创建对...」弹出 `CreatePairDialog`（Toplevel）：

```
┌─ 创建虚拟串口对 ──────────────────────────────┐
│ 端口 A: [COM3]   端口 B: [COM4]               │
│ ☑ 创建后立即刷新列表                          │
│ ☑ 创建后自动选中此对（作为本地虚拟串口）       │
│ 即将执行（管理员）:                            │
│   "C:\com0com\setupc.exe" install PortName=COM3 PortName=COM4 │
│ [取消]  [创建]                                │
└────────────────────────────────────────────────┘
```

#### 3.1.5 Com0comManager 实现要点

```python
import subprocess, ctypes
from ctypes import wintypes

class Com0comManager:
    def __init__(self, setupc_path, config_file="config.json"):
        self.setupc_path = setupc_path  # 从配置文件加载
        self.config_file = config_file

    def _is_admin(self):
        try:
            return ctypes.windll.shell32.IsUserAnAdmin()
        except:
            return False

    def _run_elevated(self, args):
        """ShellExecuteW(runas) 提权运行 setupc，同步等待返回"""
        SEE_MASK_NOCLOSEPROCESS = 0x00000040
        SEE_MASK_NO_CONSOLE = 0x00008000
        # 调用 ShellExecuteExW 拿句柄等待，避免 UAC 弹窗后无返回码
        # 简化：直接 ShellExecuteW + 等待进程结束
        import time
        hwnd = None
        operation = "runas"
        params = args  # 如 'install PortName=COM3 PortName=COM4'
        # 用 ShellExecuteExW 拿 hProcess + WaitForSingleObject
        ...

    def list_pairs(self):
        """setupc list 不需提权，subprocess.run 捕获 stdout 解析
        解析示例输出：
          CNCA0 PortName=COM3 EmuBR=yes
          CNCB0 PortName=COM4 EmuBR=yes
          CNCA1 PortName=COM5 ...
          CNCB1 PortName=COM6 ...
        返回 [(COMA, COMB, cnc_a, cnc_b), ...]"""

    def create_pair(self, port_a, port_b):
        """提权运行 install PortName=A PortName=B"""

    def delete_pair(self, port_a, cnc_a=None, cnc_b=None):
        """多语法兜底删除：remove PortName=A → remove CNCAx → remove CNCBx
        （先非提权诊断拿真实报错，再提权重试；失败后复查 list 确认对已消失）"""
```

说明：
- `list` 不需管理员（com0com 允许普通用户读），subprocess 直接调用快。
- `install` / `remove` 需管理员，用 `ShellExecuteExW` + `WaitForSingleObject` 同步等待，避免弹窗后立即返回导致列表未更新。
- 配置文件 `config.json` 存 `{setupc_path, last_remote_ip, last_remote_port, last_local_port}`。

#### 3.1.6 线程与 tkinter 安全

- 所有 socket / pyserial / setupc 操作在 daemon 线程或后台调用；UI 更新一律 `self.after(0, ...)`。
- Text 写入前 `state=NORMAL`，写入后 `state=DISABLED`。
- 关窗 `protocol("WM_DELETE_WINDOW", ...)` 优雅关闭两侧资源。
- 共享 TCP socket / COM3 句柄用 `threading.Lock` 保护写操作。
- setupc 提权调用阻塞期间 UI 不卡死（用线程包裹 + `after` 回调刷新列表）。

---

### 变更 2：PyInstaller 目录模式打包配置

**文件**：d:\0412\testcode\build_exe.bat（新建，打包脚本）

内容：
```bat
@echo off
REM 安装依赖（如未装）
pip install pyserial pyinstaller -q

REM 目录模式打包
pyinstaller --noconfirm --onedir --name remote_serial_tool ^
  --hidden-import serial ^
  --hidden-import serial.tools.list_ports ^
  remote_serial_tool.py

echo.
echo 打包完成: dist\remote_serial_tool\remote_serial_tool.exe
echo 将整个 dist\remote_serial_tool\ 目录拷贝到实验室电脑即可运行。
pause
```

**打包注意事项**：
1. `--onedir` 生成 `dist\remote_serial_tool\` 目录，内含 `remote_serial_tool.exe` + `_internal\`（依赖项）。
2. 拷贝整个目录到实验室电脑任意位置，双击 exe 即运行。
3. tkinter 通常自动包含。
4. com0com 路径在客户端页面填，运行时通过 `ShellExecuteW` 调用——即使 setupc 在实验室电脑外，只要客户端在本机用即可。服务端 Tab 不需要 com0com。
5. 杀软可能误报 PyInstaller exe，必要时签名或加白名单。

---

## 四、Assumptions & Decisions

### 假设
1. 本地电脑已装 Python 3 + pyserial + PyInstaller；已安装 com0com 驱动。
2. 实验室电脑为 Windows x64，无 Python；通过拷贝打包目录运行。
3. 8888 端口防火墙放行。
4. com0com 的 setupc.exe 路径已由用户在客户端页面填入并保存到 config.json。
5. 单客户端 + 单其他代码连入模型足够。

### 决策
1. **虚拟串口对管理直接调用 com0com**：用户接受 com0com 依赖；工具通过 ShellExecuteW(runas) 提权调用 setupc，支持「列出/创建/删除」一键操作。不再支持其他驱动模板（HHD VSPD 等），保持简单。
2. **com0com 路径持久化**：写入 `config.json`，下次启动自动填充。
3. **串口参数在服务端页面配置**：服务端页面选 COM1 + 115200/8/N/1。
4. **调试注入默认走 TCP**：避免污染 COM3 流量；可选注入到串口。
5. **PyInstaller 目录模式**：启动快、便于增量更新；整个目录拷贝即用。
6. **保留旧 CLI 脚本**：不修改 `serial_bridge_local/remote.py`，作为备份。
7. **不集成 C++ 通信框架**：本次仅串口透传 + 调试。
8. **接收区旁观两个方向流量**：带方向标记 + 时间戳，便于排查。

---

## 五、Verification（验证）

### 5.1 打包
1. 本地 `build_exe.bat` 运行后生成 `dist\remote_serial_tool\remote_serial_tool.exe`。
2. 双击 exe 启动 GUI，两个 Tab 切换正常。

### 5.2 虚拟串口对管理
1. 客户端页面填 com0com 路径 `C:\com0com\setupc.exe`，点保存。
2. 点「列出对」→ Listbox 显示已有对。
3. 点「创建对...」→ 填 COM3/COM4 → 确认 → UAC 弹窗 → 通过后 Listbox 自动出现 `COM3 <-> COM4`。
4. 选中该对点「删除选中」→ UAC → 通过后从 Listbox 消失。
5. 重启工具，com0com 路径自动填充。

### 5.3 服务端
1. 拷贝整个目录到实验室电脑，双击 exe，切「服务端」Tab。
2. 选 COM1 + 115200/8/N/1，点「启动服务」，状态 ●运行中。
3. 物理串口被占用时弹窗报错。
4. 客户端连入后日志显示「客户端已连接 ...」。

### 5.4 客户端 + 虚拟串口桥
1. 用「创建对」按钮创建 COM3↔COM4。
2. 刷新端口列表，COM3 出现。
3. 选 COM3 + 填远程 IP/端口，点「连接」，状态 ●已连接。
4. 调试发送框输入 `*IDN?\n`（默认注入 TCP），接收区显示驱动板返回（带 `TCP→` 标记）。
5. HEX 模式发 `AA 55 01 02`，HEX+ASCII 显示返回。
6. 定时发送 1000ms 周期生效。

### 5.5 其他代码通过虚拟串口接入
1. 另开 Python 终端：
   ```python
   import serial
   s = serial.Serial("COM4", 115200, timeout=1)
   s.write(b"*IDN?\n")
   print(s.read(100))
   ```
2. 能正常收到驱动板响应。
3. 工具客户端接收区同步显示该透传数据（带方向标记），便于旁观。
4. 多次读写互不干扰。

### 5.6 回归
- 旧 `serial_bridge_local/remote.py` 不受影响。

---

## 六、交付物

1. `d:\0412\testcode\remote_serial_tool.py`（新建，单文件双 Tab GUI + com0com 管理）
2. `d:\0412\testcode\build_exe.bat`（新建，PyInstaller 目录模式打包脚本）
3. `d:\0412\testcode\config.json`（运行时生成，存 com0com 路径与上次配置）
