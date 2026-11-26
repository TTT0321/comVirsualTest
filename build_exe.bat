@echo off
REM ============================================================
REM  远程驱动板串口调试工具 - PyInstaller 目录模式打包脚本
REM  产物: dist\remote_serial_tool\remote_serial_tool.exe
REM  将整个 dist\remote_serial_tool\ 目录拷贝到实验室电脑即可运行
REM  （实验室电脑无需安装 Python）
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0"

REM 安装依赖（如未装）
pip install pyserial pyinstaller -q

REM 目录模式打包
pyinstaller --noconfirm --onedir --name remote_serial_tool ^
  --hidden-import serial ^
  --hidden-import serial.tools.list_ports ^
  --hidden-import serial.serialwin32 ^
  --hidden-import serial.tools.list_ports_windows ^
  remote_serial_tool.py

echo.
echo 打包完成: dist\remote_serial_tool\remote_serial_tool.exe
echo 将整个 dist\remote_serial_tool\ 目录拷贝到实验室电脑即可运行。
echo 提示：config.json 会在运行时自动生成于 exe 同目录。
pause
