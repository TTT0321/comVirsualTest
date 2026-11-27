# 远程串口调试工具

实验室电脑（**服务端**）把物理串口接到 TCP；本地电脑（**客户端**）连入 TCP，
把字节写进**虚拟串口对**的一端，另一端留给第三方程序以普通 COM 口接入。
术语以 [GLOSSARY.md](GLOSSARY.md) 为准，设计见 [docs/spec-v6.md](docs/spec-v6.md) 与 [docs/plan-v6.md](docs/plan-v6.md)。

## 开发

```bat
python -m uv sync
python -m uv run python -m remote_serial_tool
python -m uv run pytest
```

`uv` 以 Python 模块方式调用（`python -m uv`），不用裸 `uv`。Python 3.12，依赖版本锁在 `uv.lock`。

## 目录

```
remote_serial_tool/
├── __main__.py          入口
├── app.py               QApplication + 主窗口装配
├── config.py            配置持久化（JSON，放在程序旁边）
├── core/
│   └── observer.py      旁观：方向枚举与流量数据形状
└── ui/
    ├── main_window.py   QTabWidget（服务端 / 客户端）
    ├── server_tab.py    服务端 Tab
    ├── client_tab.py    客户端 Tab
    └── log_view.py      日志视图：LogBuffer（批量 + 环形截断）+ QPlainTextEdit
```

日志视图的非可视逻辑（50ms 批量合并、行数上限丢弃最旧行）放在 `LogBuffer` 里，
widget 只是它的外壳，因此可以脱离 UI 单测。UI 层不做自动化测试（见 spec「Testing Decisions」）。

## 驱动后端

两个后端拓扑同构（都是成对 COM 口），工具通过 `VirtualPortBackend` 统一调用：

| 后端 | 可执行文件 | 默认位置 | Secure Boot 安全 |
|---|---|---|---|
| **HHD**（交付后端） | `rspcli.exe` | `%ProgramFiles%\HHD Software\Virtual Serial Port Tools\` | 是（UMDF 2 用户态驱动） |
| com0com（开发期兜底） | `setupc.exe` | `C:\Program Files (x86)\com0com\` | 否（未签名内核驱动） |

路径探测顺序：配置里显式填的路径 → 环境变量（HHD 用 `HHD_RSPCLI`、com0com 用
`COM0COM_SETUPC`）→ 常见安装位置。两个后端都需要管理员权限——`rspcli.exe` 的
manifest 声明 `requireAdministrator`，非管理员启动会被 Windows 直接拒绝。

## 测试

```bat
python -m uv run pytest
```

`tests/fakes.py` 存放两个测试接缝（隧道用假 Transport、驱动后端用假 runner）共用的假对象。
