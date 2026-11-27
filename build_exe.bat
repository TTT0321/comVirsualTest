@echo off
REM ============================================================
REM  remote_serial_tool - build entry point (thin wrapper)
REM
REM  All build logic lives in scripts\build.py: it invokes PyInstaller,
REM  prunes unused Qt modules, copies LICENSES into the dist directory,
REM  and self-checks size / manifest / license files.
REM  This batch file only changes to the repo root and hands over,
REM  so it can be double-clicked or run from cmd.
REM
REM  Output: dist\remote_serial_tool\remote_serial_tool.exe
REM  Copy the whole dist\remote_serial_tool\ directory to the target
REM  machine; no Python installation is required there.
REM
REM  Equivalent command (non-interactive, CI friendly):
REM      python -m uv run python scripts\build.py
REM
REM  NOTE: keep this file ASCII-only. cmd.exe parses .bat with the
REM  OEM codepage, so UTF-8 Chinese comments break command parsing.
REM ============================================================
setlocal
cd /d "%~dp0"

REM uv is installed as a Python module on this machine, not as a standalone exe
python -m uv run python scripts\build.py %*
set "CODE=%ERRORLEVEL%"

echo.
if not "%CODE%"=="0" (
  echo [build_exe] BUILD FAILED, exit code %CODE%
) else (
  echo [build_exe] Build OK: dist\remote_serial_tool\remote_serial_tool.exe
  echo [build_exe] Copy the whole dist\remote_serial_tool\ directory to the target machine.
)
exit /b %CODE%
