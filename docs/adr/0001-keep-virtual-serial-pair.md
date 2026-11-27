# 保留虚拟串口对，不用 TCP 直连

本可让第三方程序以 `kind: "tcp"` 直连工具，从而彻底避开虚拟串口驱动。但第三方程序的接入方式是不可协商的硬约束：本地调用方只接受串口设备名（`COM3` 之类），因此虚拟串口对必须保留。

## Considered Options

- **TCP 直连**：`D:\ai\c++测试框架` 的 `ICommunication` 同时提供 `connectTcp` 与 `connectSerial`，`station1.json` 用的就是 `kind: "tcp"`。这条路径零驱动、零签名风险，但要求改第三方程序的配置或代码。
- **保留虚拟串口对**：工具占一端，第三方占另一端。需要安装虚拟串口驱动。

## Consequences

- 必须选一个能在 Secure Boot 开启、不按 F7 的前提下工作的虚拟串口驱动，这把选择范围压缩到用户态（UMDF）驱动或付费签名驱动。
- com0com 在本机可用是 `FLIGHTSIGNING` 启动标志的副产品，不能作为交付依据。
