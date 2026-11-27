# 虚拟串口驱动后端：HHD 优先，com0com 兜底

要求是 Secure Boot 开启、不按 F7、不启用测试签名。2026 年 4 月的 Windows Driver Policy 已撤销交叉签名驱动的信任，com0com 的任何版本都落在被禁范围内；且 Secure Boot 开启时 `bcdedit /set testsigning on` 会被策略拒绝，F7 又只是单次启动有效。因此内核态虚拟串口驱动在本机不可交付。

HHD Software 的 Free Virtual Serial Ports 使用用户态（UMDF 2）驱动，GlobalSign 签名，而上述策略原文限定「This feature applies to kernel-mode drivers only」。这是唯一同时满足「免费」「已签名」「单 COM 口」的成熟候选。

com0com 保留为兜底：本机因 `FLIGHTSIGNING` 启动标志目前可正常收发（已实测 `CNCA0` ↔ `CNCB0` 数据通路），开发期用它最快。

## Considered Options

- **成对虚拟串口**（`COMx ↔ COMy`，工具占一端、第三方占另一端）：com0com 的原生形态，HHD 用 `-create bridge` 同样支持。**采用此形态。**
- **单口接命名管道**（`COMx ↔ \\.\pipe\name`）：HHD 支持，但 HHD 文档明确「管道只在客户端打开 COM 口时才真正创建」，工具必须先 `CreateNamedPipe` 再让 HHD 连入，时序复杂且让两个后端的抽象分叉。已否决。

## Consequences

- 驱动后端必须抽象成接口，不能让工具绑定任一实现的命令行细节。两个后端拓扑同构（都是成对），抽象层可完全统一。
- **两个后端都需要提权**：com0com 的 `install`/`remove`，HHD 的 `rspcli.exe`（实测非管理员直接报 `The requested operation requires elevation`）。工具整体以管理员运行（manifest `requireAdministrator`），启动时弹一次 UAC。
- HHD 免费版的端口是**易失**的：重启后消失，工具每次启动都要重新创建。付费版会持久化。
- HHD 免费版限制「Grace Period: 4 days」语义不明，是交付前必须验证的头号风险。
- 若 HHD 不可用，退路是 Eterlogic VSPE（x64 需 $49.95）或两片 USB 转串口 + 交叉线。
