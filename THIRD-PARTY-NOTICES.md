# 第三方组件声明（Third-Party Notices）

本程序（远程串口调试工具）随包分发下列第三方组件。各组件的许可全文见
`LICENSES/` 目录。

## Qt / PySide6 — LGPL-3.0

- 组件：Qt 6（`Qt6Core.dll`、`Qt6Gui.dll`、`Qt6Widgets.dll` 等）
- 绑定：PySide6（Qt for Python）
- 版本：Qt 6.12.0 / PySide6 6.12.0
- 许可证：GNU Lesser General Public License v3.0（LGPL-3.0）
- 项目主页：<https://www.qt.io/>
- 源码获取：<https://download.qt.io/official_releases/QtForPython/>

Qt 以 LGPL-3.0 分发。本程序以**动态链接**方式使用 Qt：Qt 的库文件与本程序的
可执行文件分开放置在同一目录下，未做静态链接，也未修改 Qt 本身。

**您有权替换本程序附带的 Qt 库**：

1. 从上述地址获取与 Qt 6.12.0 兼容的 Qt / PySide6 库；
2. 用新库文件覆盖本程序目录下同名的 `Qt6*.dll` 与 PySide6 的 `.pyd` 文件；
3. 重新启动本程序。本程序不校验这些文件的签名或哈希。

LGPL-3.0 全文见 `LICENSES/LGPL-3.0.txt`；LGPL-3.0 第 4(b) 条要求同时附上的
GPL-3.0 全文见 `LICENSES/GPL-3.0.txt`。

## pyserial — BSD-3-Clause

- 组件：pyserial
- 版本：3.5
- 许可证：BSD 3-Clause License
- 项目主页：<https://github.com/pyserial/pyserial>
- 版权：Copyright (c) 2001-2020 Chris Liechti <cliechti@gmx.net>

保留所有权利。在满足以下条件的前提下，允许以源代码和二进制形式再分发与使用，
无论是否修改：

1. 源代码的再分发必须保留上述版权声明、本条件列表与下述免责声明。
2. 二进制形式的再分发必须在随附的文档和/或其他材料中复制上述版权声明、
   本条件列表与下述免责声明。
3. 未经事先书面许可，不得使用版权持有人或贡献者的名称为本软件背书或
   推广基于本软件的产品。

本软件由版权持有人与贡献者「按现状」提供，不提供任何明示或暗示的担保，
包括但不限于对适销性与特定用途适用性的暗示担保。在任何情况下，版权持有人
或贡献者均不对任何直接的、间接的、偶然的、特殊的、惩罚性的或后果性的损害
（包括但不限于采购替代商品或服务、使用损失、数据损失或利润损失，或业务中断）
承担责任，无论其如何引起、基于何种责任理论，也无论是否在合同、严格责任或
侵权（包括过失或其他）中产生，即使已被告知发生此类损害的可能性。

## Python 运行时 — PSF License

本程序内含 Python 解释器（由 PyInstaller 打包）。Python 由 Python Software
Foundation 以 PSF License Agreement 分发，见 <https://docs.python.org/3/license.html>。

## PyInstaller — GPL-2.0-or-later with bootloader exception

打包工具 PyInstaller 以 GPL 许可分发，但其 **bootloader exception** 明确允许
将打包后的可执行文件以任意许可分发。本程序的产物因此不受 GPL 约束。
见 <https://pyinstaller.org/en/stable/license.html>。
