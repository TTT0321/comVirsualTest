#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
远程驱动板串口调试工具 (remote_serial_tool.py)  —— 实施计划 v5
================================================================
单文件 tkinter 双 Tab 工具：
  · 服务端 Tab：实验室电脑选物理串口 + 启动 TCP 服务器（0.0.0.0:8888），
    透明双向转发 TCP <-> 物理串口（驱动板）。
  · 客户端 Tab：本地电脑 com0com 虚拟串口对管理（列出/创建/删除）+ 连远程 TCP
    + 调试旁观/注入（ASCII/HEX、定时发送、方向标记、日志保存）。

最终链路：
  本地电脑 remote_serial_tool.exe(客户端) --TCP--> 实验室电脑 remote_serial_tool.exe(服务端)
  --物理串口--> 驱动板；其他代码用 pyserial 打开虚拟串口对的另一端（如 COM4）即可透明接入。

打包：build_exe.bat（PyInstaller --onedir），拷贝整个 dist\\remote_serial_tool\\ 目录到
      实验室电脑即可运行（无需装 Python）。
运行依赖：pip install pyserial
================================================================
"""
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except ImportError:
    serial = None
    HAS_SERIAL = False

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
def _base_dir():
    """打包(frozen)后以 exe 所在目录为基准；脚本运行时以脚本目录为基准。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(_base_dir(), "config.json")

DEFAULT_CONFIG = {
    "setupc_path": "",                       # com0com setupc.exe 路径
    "last_remote_ip": "192.168.1.100",       # 客户端：远程 IP
    "last_remote_port": "8888",              # 客户端：远程端口
    "last_local_port": "",                   # 客户端：本地虚拟串口
    "server": {                              # 服务端：上次串口/TCP 参数
        "tcp_port": "8888",
        "com": "",
        "baud": "115200",
        "databits": "8",
        "parity": "None",
        "stopbits": "1",
        "timeout": "0.1",
    },
}

def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))   # 深拷贝
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, v in data.items():
                cfg[k] = v
            if not isinstance(cfg.get("server"), dict):
                cfg["server"] = dict(DEFAULT_CONFIG["server"])
    except Exception:
        pass
    return cfg

def save_config(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False

# --------------------------------------------------------------------------
# 串口辅助
# --------------------------------------------------------------------------
_PARITY_MAP = {"None": "N", "Even": "E", "Odd": "O", "Mark": "M", "Space": "S"}
_STOPBITS_MAP = {"1": 1, "1.5": 1.5, "2": 2}
_BAUD_LIST = ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]

def list_com_ports():
    if not HAS_SERIAL:
        return []
    return [(p.device, (p.description or "")) for p in serial.tools.list_ports.comports()]

def open_serial_port(port, baud, bytesize, parity, stopbits, timeout):
    """按参数打开串口；失败抛异常（含未装 pyserial 的提示）。"""
    if not HAS_SERIAL:
        raise RuntimeError("未安装 pyserial，请先执行: pip install pyserial")
    if port is None or str(port).strip() == "":
        raise RuntimeError("未选择串口号")
    return serial.Serial(port=str(port).strip(), baudrate=int(baud),
                         bytesize=int(bytesize), parity=parity,
                         stopbits=float(stopbits), timeout=float(timeout))

# --------------------------------------------------------------------------
# com0com 虚拟串口对管理
# --------------------------------------------------------------------------
class Com0comError(Exception):
    pass

class Com0comManager:
    """封装 com0com setupc.exe 的 列出/创建/删除。
    - list 不需管理员：subprocess 直接运行，解析输出。
    - install / remove 需管理员：ShellExecuteExW(runas) 提权 + WaitForSingleObject 同步等待。
    """

    def __init__(self, setupc_path):
        self.setupc_path = (setupc_path or "").strip()

    # -- 基础执行 ----------------------------------------------------------
    @staticmethod
    def _is_admin():
        if sys.platform != "win32":
            return True
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _run_direct(self, args):
        try:
            p = subprocess.run([self.setupc_path] + args,
                               capture_output=True, timeout=30)
            out = (p.stdout or b"").decode("gbk", errors="replace")
            err = (p.stderr or b"").decode("gbk", errors="replace")
            text = (out + err).strip()
            return p.returncode == 0, "exit=%d\n%s" % (p.returncode, text)
        except Exception as e:
            return False, str(e)

    def _run_elevated(self, args):
        """ShellExecuteExW(runas) 提权运行 setupc，同步等待返回 (ok, text)。"""
        if sys.platform != "win32":
            return self._run_direct(args)          # 非 Windows 直接运行（开发调试用）
        if not self.setupc_path or not os.path.isfile(self.setupc_path):
            return False, "com0com 路径无效: %r" % self.setupc_path

        class _SHELLEXECUTEINFOW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("fMask", wintypes.ULONG),
                ("hwnd", wintypes.HWND),
                ("lpVerb", wintypes.LPCWSTR),
                ("lpFile", wintypes.LPCWSTR),
                ("lpParameters", wintypes.LPCWSTR),
                ("lpDirectory", wintypes.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wintypes.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", wintypes.LPCWSTR),
                ("hkeyClass", wintypes.HKEY),
                ("dwHotKey", wintypes.DWORD),
                ("hIcon", wintypes.HANDLE),
                ("hProcess", wintypes.HANDLE),
            ]

        SEE_MASK_NOCLOSEPROCESS = 0x00000040
        SEE_MASK_NO_CONSOLE = 0x00008000
        SW_HIDE = 0

        sei = _SHELLEXECUTEINFOW()
        sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NO_CONSOLE
        sei.lpVerb = "runas"
        sei.lpFile = self.setupc_path
        sei.lpParameters = " ".join(args)
        sei.lpDirectory = os.path.dirname(self.setupc_path) or None
        sei.nShow = SW_HIDE

        ok = ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei))
        if not ok:
            err = ctypes.windll.kernel32.GetLastError()
            return False, "提权启动失败 (error=%d)，可能取消了 UAC 或 setupc 路径无效" % err

        h = sei.hProcess
        try:
            WAIT_OBJECT_0, WAIT_TIMEOUT, INFINITE = 0x00000000, 0x00000102, 0xFFFFFFFF
            r = ctypes.windll.kernel32.WaitForSingleObject(h, 120000)  # 最多等 2 分钟
            if r == WAIT_TIMEOUT:
                return False, "setupc 执行超时（2 分钟）"
            code = wintypes.DWORD()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 0, "exit=%d" % code.value
        finally:
            ctypes.windll.kernel32.CloseHandle(h)

    # -- 业务命令 ----------------------------------------------------------
    def list_pairs(self):
        """setupc list（不需提权）→ 解析为 [(port_a, port_b, cnc_a, cnc_b), ...]。
        示例输出：
            CNCA0 PortName=COM3 EmuBR=yes
            CNCB0 PortName=COM4 EmuBR=yes
        """
        if not self.setupc_path or not os.path.isfile(self.setupc_path):
            raise Com0comError("请先在客户端页面填写并「保存」com0com 的 setupc.exe 路径")
        try:
            p = subprocess.run([self.setupc_path, "list"],
                               capture_output=True, timeout=15)
        except Exception as e:
            raise Com0comError("调用 setupc list 失败: %s" % e)
        text = (p.stdout or b"").decode("gbk", errors="replace")
        ports = {}   # CNCA0/CNCB0 -> 端口名（未分配为 None）
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if not parts:
                continue
            cnc = parts[0].upper()
            port = None
            for part in parts[1:]:
                if part.lower().startswith("portname="):
                    val = part.split("=", 1)[1]
                    port = val if val and val != "-" else None
            ports[cnc] = port
        pairs = []
        for a in sorted(k for k in ports if k.startswith("CNCA")):
            b = "CNCB" + a[4:]
            pairs.append((ports.get(a), ports.get(b), a, b))
        return pairs

    def create_pair(self, port_a, port_b):
        """提权运行: setupc install PortName=A PortName=B"""
        return self._run_elevated(["install", "PortName=%s" % port_a,
                                   "PortName=%s" % port_b])

    def delete_pair(self, port_a, cnc_a=None, cnc_b=None):
        """删除端口对（多语法兜底 + 真实报错诊断）。

        com0com setupc 的 remove 在不同版本/安装环境下对参数形式的接受度不一：
          1) remove PortName=COM3   —— 计划文档假设的写法
          2) remove CNCA0           —— 官方文档惯用写法（按设备名删除）
          3) remove CNCB0
        先做非提权诊断运行（能拿到 stderr 真实报错：语法/占用/权限），
        失败再逐个提权重试；全部失败后复查列表，确认对已消失也视为成功。
        返回 (ok, text)，text 汇总所有尝试与真实报错。
        """
        if not self.setupc_path or not os.path.isfile(self.setupc_path):
            return False, "com0com 路径无效: %r" % self.setupc_path
        candidates = []
        if port_a:
            candidates.append("PortName=%s" % port_a)
        if cnc_a:
            candidates.append(cnc_a)
        if cnc_b:
            candidates.append(cnc_b)
        if not candidates:
            return False, "该对没有可删除的端口/设备名"

        attempts = []
        # 1) 非提权诊断运行：直接捕获 stderr（语法错误 / 端口占用 / 权限拒绝一目了然）
        for name in candidates:
            ok, text = self._run_direct(["remove", name])
            if ok:
                return True, "已删除（remove %s）" % name
            attempts.append("remove %s -> %s" % (name, (text or "exit!=0").strip()))
        # 2) 逐个提权重试（每次会弹 UAC）
        for name in candidates:
            ok, text = self._run_elevated(["remove", name])
            if ok:
                return True, "已删除（提权 remove %s）" % name
            attempts.append("(提权) remove %s -> %s" % (name, (text or "exit!=0").strip()))
        # 3) 兜底复查：有时实际已删除但返回码异常
        try:
            if cnc_a:
                for p in self.list_pairs():
                    if p[2].upper() == cnc_a.upper():
                        break
                else:
                    return True, "端口对已不存在（%s）" % cnc_a
        except Exception:
            pass
        return False, "删除失败，已尝试：\n" + "\n".join(attempts)

# --------------------------------------------------------------------------
# 公共 UI 基类
# --------------------------------------------------------------------------
class _TabBase(ttk.Frame):
    """线程安全地把回调投递到主线程（tkinter 只能在主线程更新 UI）。"""

    def _post(self, fn, *args):
        try:
            if self.winfo_exists():
                self.after(0, lambda: fn(*args))
        except tk.TclError:
            pass

    @staticmethod
    def _mk_text(parent, height=8, readonly=True):
        txt = tk.Text(parent, height=height, wrap="word", font=("Consolas", 10),
                      bg="#0d1117", fg="#c9d1d9", insertbackground="#c9d1d9",
                      relief="flat", borderwidth=1, highlightthickness=1,
                      highlightbackground="#262b36", highlightcolor="#262b36")
        if readonly:
            txt.configure(state="disabled")
        sb = ttk.Scrollbar(parent, command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        return txt

    @staticmethod
    def _append_text(txt, line, tag=None):
        try:
            txt.configure(state="normal")
            txt.insert("end", line, tag)
            txt.configure(state="disabled")
            txt.see("end")
            # 防止日志无限增长
            if int(txt.index("end-1c").split(".")[0]) > 2000:
                txt.delete("1.0", "500.0")
        except tk.TclError:
            pass

# --------------------------------------------------------------------------
# 服务端 Tab
# --------------------------------------------------------------------------
class ServerTab(_TabBase):
    """实验室电脑：选物理串口 + 启动 TCP 服务器，透明双向转发。"""

    DIR_ST = "串口→"   # 从串口读出 → 发往 TCP 客户端
    DIR_TS = "TCP→"    # 从 TCP 客户端收到 → 写入串口

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        srv = cfg.get("server", {})
        self._serial = None
        self._listener = None
        self._client = None
        self._running = False
        self._stop = threading.Event()
        self._serial_lock = threading.Lock()
        self._sock_lock = threading.Lock()
        self._stats = {"serial_rx": 0, "tcp_rx": 0}
        self._client_addr = None

        self._build_ui(srv)
        self._refresh_coms()

    # ---- UI --------------------------------------------------------------
    def _build_ui(self, srv):
        # 配置区
        cf = ttk.LabelFrame(self, text="服务端配置")
        cf.pack(fill="x", padx=8, pady=(8, 4))
        cf.columnconfigure(1, weight=1)

        self.var_port = tk.StringVar(value=srv.get("tcp_port", "8888"))
        self.var_com = tk.StringVar(value=srv.get("com", ""))
        self.var_baud = tk.StringVar(value=srv.get("baud", "115200"))
        self.var_databits = tk.StringVar(value=srv.get("databits", "8"))
        self.var_parity = tk.StringVar(value=srv.get("parity", "None"))
        self.var_stopbits = tk.StringVar(value=srv.get("stopbits", "1"))
        self.var_timeout = tk.StringVar(value=srv.get("timeout", "0.1"))

        r = 0
        ttk.Label(cf, text="TCP 监听端口:").grid(row=r, column=0, sticky="w", padx=6, pady=4)
        ttk.Entry(cf, textvariable=self.var_port, width=10).grid(row=r, column=1, sticky="w", padx=6, pady=4)

        r += 1
        ttk.Label(cf, text="物理串口号:").grid(row=r, column=0, sticky="w", padx=6, pady=4)
        self.cmb_com = ttk.Combobox(cf, textvariable=self.var_com, width=16)
        self.cmb_com.grid(row=r, column=1, sticky="w", padx=6, pady=4)
        ttk.Button(cf, text="刷新", command=self._refresh_coms, width=6).grid(row=r, column=2, sticky="w", padx=2)

        r += 1
        row = ttk.Frame(cf)
        row.grid(row=r, column=0, columnspan=3, sticky="w", padx=6, pady=4)
        ttk.Label(row, text="波特率:").pack(side="left")
        ttk.Combobox(row, textvariable=self.var_baud, values=_BAUD_LIST, width=7).pack(side="left", padx=(0, 10))
        ttk.Label(row, text="数据位:").pack(side="left")
        ttk.Combobox(row, textvariable=self.var_databits, values=["5", "6", "7", "8"], width=3).pack(side="left", padx=(0, 10))
        ttk.Label(row, text="校验:").pack(side="left")
        ttk.Combobox(row, textvariable=self.var_parity, values=list(_PARITY_MAP.keys()), width=5).pack(side="left", padx=(0, 10))
        ttk.Label(row, text="停止位:").pack(side="left")
        ttk.Combobox(row, textvariable=self.var_stopbits, values=list(_STOPBITS_MAP.keys()), width=4).pack(side="left", padx=(0, 10))
        ttk.Label(row, text="读取超时(秒):").pack(side="left")
        ttk.Entry(row, textvariable=self.var_timeout, width=6).pack(side="left")

        r += 1
        btns = ttk.Frame(cf)
        btns.grid(row=r, column=0, columnspan=3, sticky="w", padx=6, pady=(2, 6))
        self.btn_start = ttk.Button(btns, text="启动服务", command=self.start_server)
        self.btn_start.pack(side="left", padx=(0, 8))
        self.btn_stop = ttk.Button(btns, text="停止服务", command=self.stop_server, state="disabled")
        self.btn_stop.pack(side="left")

        r += 1
        self.lbl_status = ttk.Label(cf, text="状态: ●已停止", foreground="#9aa4b2")
        self.lbl_status.grid(row=r, column=0, columnspan=3, sticky="w", padx=6, pady=(0, 6))

        # 日志区
        lf = ttk.LabelFrame(self, text="日志")
        lf.pack(fill="both", expand=True, padx=8, pady=4)
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.txt_log = self._mk_text(lf, height=10)
        tb = ttk.Frame(lf)
        tb.grid(row=1, column=0, columnspan=2, sticky="e", pady=(4, 2))
        ttk.Button(tb, text="清空", command=self._clear_log).pack(side="right")

    def _clear_log(self):
        self._append_text(self.txt_log, "", None)
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _refresh_coms(self):
        self.cmb_com["values"] = [c for c, _ in list_com_ports()] or []

    def _log(self, msg):
        line = "[%s] %s\n" % (time.strftime("%H:%M:%S"), msg)
        self._post(self._append_text, self.txt_log, line, "log_sys")
        self.txt_log.tag_configure("log_sys", foreground="#9aa4b2")

    # ---- 启动 / 停止 -------------------------------------------------------
    def start_server(self):
        if self._running:
            return
        try:
            tcp_port = int(self.var_port.get().strip())
            ser = open_serial_port(self.var_com.get(), self.var_baud.get(),
                                   self.var_databits.get(),
                                   _PARITY_MAP.get(self.var_parity.get(), "N"),
                                   _STOPBITS_MAP.get(self.var_stopbits.get(), 1),
                                   self.var_timeout.get())
        except Exception as e:
            messagebox.showerror("启动失败", "打开物理串口失败：\n%s" % e, parent=self)
            return
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("0.0.0.0", tcp_port))
            listener.listen(1)
        except Exception as e:
            try:
                ser.close()
            except Exception:
                pass
            messagebox.showerror("启动失败", "TCP 服务器绑定失败：\n%s" % e, parent=self)
            return

        self._serial = ser
        self._listener = listener
        self._running = True
        self._stop.clear()
        self._stats = {"serial_rx": 0, "tcp_rx": 0}
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self._save_params()
        self._log("TCP 服务器已启动 0.0.0.0:%d，物理串口 %s @ %s/8/N/1" %
                  (tcp_port, self.var_com.get(), self.var_baud.get()))
        self._update_status()
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def stop_server(self):
        if not self._running:
            return
        self._running = False
        self._stop.set()
        try:
            if self._client:
                self._client.close()
        except Exception:
            pass
        try:
            if self._listener:
                self._listener.close()
        except Exception:
            pass
        with self._serial_lock:
            try:
                if self._serial:
                    self._serial.close()
            except Exception:
                pass
        self._client = None
        self._serial = None
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self._log("服务已停止")
        self._update_status()

    def _save_params(self):
        self.cfg.setdefault("server", {})
        self.cfg["server"] = {
            "tcp_port": self.var_port.get().strip(),
            "com": self.var_com.get().strip(),
            "baud": self.var_baud.get(),
            "databits": self.var_databits.get(),
            "parity": self.var_parity.get(),
            "stopbits": self.var_stopbits.get(),
            "timeout": self.var_timeout.get(),
        }
        save_config(self.cfg)

    # ---- 转发 -------------------------------------------------------------
    def _accept_loop(self):
        while self._running:
            try:
                conn, addr = self._listener.accept()
            except OSError:
                break
            conn.settimeout(1.0)
            self._client = conn
            self._client_addr = addr
            self._post(self._on_client_connected, addr)
            stop = threading.Event()
            t1 = threading.Thread(target=self._serial_to_tcp, args=(conn, stop), daemon=True)
            t2 = threading.Thread(target=self._tcp_to_serial, args=(conn, stop), daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            try:
                conn.close()
            except OSError:
                pass
            if self._client is conn:
                self._client = None
            self._client_addr = None
            self._post(self._on_client_disconnected, addr)

    def _on_client_connected(self, addr):
        self._log("客户端已连接 %s:%s" % (addr[0], addr[1]))
        self._update_status()

    def _on_client_disconnected(self, addr):
        self._log("客户端断开 %s:%s，继续监听..." % (addr[0], addr[1]))
        self._update_status()

    def _serial_to_tcp(self, conn, stop):
        while not stop.is_set() and self._running:
            try:
                with self._serial_lock:
                    if self._serial is None:
                        break
                    data = self._serial.read(4096)
            except Exception:
                break
            if not data:
                continue
            with self._sock_lock:
                try:
                    conn.sendall(data)
                except OSError:
                    break
            self._stats["serial_rx"] += len(data)
            self._post(self._update_status)
        stop.set()

    def _tcp_to_serial(self, conn, stop):
        while not stop.is_set() and self._running:
            try:
                data = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            with self._serial_lock:
                try:
                    if self._serial is None:
                        break
                    self._serial.write(data)
                except Exception:
                    break
            self._stats["tcp_rx"] += len(data)
            self._post(self._update_status)
        stop.set()

    def _update_status(self):
        if self._running:
            addr = self._client_addr
            client = "%s:%s" % (addr[0], addr[1]) if addr else "-"
            txt = "状态: ●运行中   客户端: %s   串口收:%d   TCP收:%d" % (
                client, self._stats["serial_rx"], self._stats["tcp_rx"])
            self.lbl_status.configure(text=txt, foreground="#3fb950")
        else:
            self.lbl_status.configure(text="状态: ●已停止", foreground="#9aa4b2")

# --------------------------------------------------------------------------
# 客户端 Tab
# --------------------------------------------------------------------------
class ClientTab(_TabBase):
    """本地电脑：虚拟串口对管理 + 连远程 TCP + 调试旁观/注入。"""

    DIR_ST = "串口→"    # 从 COM3 读到的数据（其他代码写入的）→ 发往 TCP
    DIR_TS = "TCP→"     # 从 TCP 收到的数据 → 写入 COM3
    DIR_IT = "注入→TCP"   # 调试框注入到 TCP（不经过 COM3）
    DIR_IS = "注入→串口"  # 调试框注入到 COM3（其他代码可见）

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.cfg = cfg
        self.manager = Com0comManager(cfg.get("setupc_path", ""))
        self._serial = None
        self._sock = None
        self._connected = False
        self._stop = threading.Event()
        self._serial_lock = threading.Lock()
        self._sock_lock = threading.Lock()
        self._stats = {"serial_rx": 0, "serial_tx": 0, "tcp_rx": 0, "tcp_tx": 0}
        self._pairs = []           # 与 Listbox 同步的 [(a, b, cnc_a, cnc_b), ...]
        self._timer_id = None
        self._build_ui()
        self._refresh_coms()

    # ---- UI --------------------------------------------------------------
    def _build_ui(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        # 1) 客户端配置
        cf = ttk.LabelFrame(self, text="客户端配置")
        cf.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        row0 = ttk.Frame(cf)
        row0.pack(fill="x", padx=6, pady=4)
        ttk.Label(row0, text="远程 IP:").pack(side="left")
        self.var_ip = tk.StringVar(value=self.cfg.get("last_remote_ip", "192.168.1.100"))
        ttk.Entry(row0, textvariable=self.var_ip, width=15).pack(side="left", padx=(0, 10))
        ttk.Label(row0, text="端口:").pack(side="left")
        self.var_port = tk.StringVar(value=self.cfg.get("last_remote_port", "8888"))
        ttk.Entry(row0, textvariable=self.var_port, width=7).pack(side="left", padx=(0, 10))
        ttk.Label(row0, text="本地虚拟串口(工具打开):").pack(side="left")
        self.var_com = tk.StringVar(value=self.cfg.get("last_local_port", ""))
        self.cmb_com = ttk.Combobox(row0, textvariable=self.var_com, width=9)
        self.cmb_com.pack(side="left", padx=(0, 6))
        ttk.Button(row0, text="刷新端口列表", command=self._refresh_coms).pack(side="left", padx=(0, 10))
        self.btn_connect = ttk.Button(row0, text="连接", command=self.connect)
        self.btn_connect.pack(side="left", padx=(0, 6))
        self.btn_disconnect = ttk.Button(row0, text="断开", command=self.disconnect, state="disabled")
        self.btn_disconnect.pack(side="left")
        row1 = ttk.Frame(cf)
        row1.pack(fill="x", padx=6, pady=(0, 6))
        self.lbl_status = ttk.Label(row1, text="状态: ●未连接", foreground="#9aa4b2")
        self.lbl_status.pack(side="left")

        # 2) 虚拟串口对管理
        vf = ttk.LabelFrame(self, text="虚拟串口对管理 (com0com)")
        vf.grid(row=1, column=0, sticky="ew", padx=8, pady=4)
        vf.columnconfigure(1, weight=1)
        ttk.Label(vf, text="com0com 路径:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.var_setupc = tk.StringVar(value=self.cfg.get("setupc_path", ""))
        ttk.Entry(vf, textvariable=self.var_setupc).grid(row=0, column=1, sticky="ew", padx=6, pady=4)
        ttk.Button(vf, text="保存", command=self._save_setupc, width=6).grid(row=0, column=2, padx=2, pady=4)
        ttk.Button(vf, text="列出对", command=self._refresh_pairs, width=8).grid(row=1, column=0, padx=6, pady=4, sticky="w")
        ttk.Button(vf, text="创建对...", command=self._open_create_dialog, width=9).grid(row=1, column=1, padx=6, pady=4, sticky="w")
        ttk.Button(vf, text="删除选中", command=self._delete_selected, width=8).grid(row=1, column=2, padx=2, pady=4)
        box = ttk.Frame(vf)
        box.grid(row=2, column=0, columnspan=3, sticky="ew", padx=6, pady=(0, 6))
        box.columnconfigure(0, weight=1)
        self.list_pairs = tk.Listbox(box, height=4, font=("Consolas", 10),
                                     selectmode="single", relief="flat",
                                     highlightthickness=1, highlightbackground="#262b36")
        self.list_pairs.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(box, command=self.list_pairs.yview)
        self.list_pairs.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns")

        # 3) 发送区（调试注入）
        sf = ttk.LabelFrame(self, text="发送区（调试注入）")
        sf.grid(row=2, column=0, sticky="ew", padx=8, pady=4)
        sf.columnconfigure(0, weight=1)
        top = ttk.Frame(sf)
        top.grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 2))
        ttk.Label(top, text="模式:").pack(side="left")
        self.var_mode = tk.StringVar(value="ASCII")
        ttk.Radiobutton(top, text="ASCII", variable=self.var_mode, value="ASCII").pack(side="left")
        ttk.Radiobutton(top, text="HEX", variable=self.var_mode, value="HEX").pack(side="left", padx=(0, 10))
        self.var_inj_tcp = tk.BooleanVar(value=True)
        self.var_inj_serial = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="注入到TCP", variable=self.var_inj_tcp).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(top, text="注入到串口", variable=self.var_inj_serial).pack(side="left")
        self.cmd_text = tk.Text(sf, height=3, font=("Consolas", 10),
                                bg="#0d1117", fg="#c9d1d9", insertbackground="#c9d1d9",
                                relief="flat", highlightthickness=1, highlightbackground="#262b36")
        self.cmd_text.grid(row=1, column=0, sticky="ew", padx=6, pady=2)
        bottom = ttk.Frame(sf)
        bottom.grid(row=2, column=0, sticky="ew", padx=6, pady=(2, 6))
        ttk.Button(bottom, text="发送", command=self.send_command).pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="清空", command=lambda: self.cmd_text.delete("1.0", "end")).pack(side="left", padx=(0, 12))
        self.var_timer = tk.BooleanVar(value=False)
        self.var_loop = tk.BooleanVar(value=False)
        ttk.Checkbutton(bottom, text="定时发送", variable=self.var_timer,
                        command=self._on_timer_toggle).pack(side="left")
        ttk.Label(bottom, text="间隔").pack(side="left", padx=(6, 2))
        self.var_interval = tk.StringVar(value="1000")
        ttk.Entry(bottom, textvariable=self.var_interval, width=7).pack(side="left")
        ttk.Label(bottom, text="ms").pack(side="left", padx=(2, 8))
        ttk.Checkbutton(bottom, text="循环", variable=self.var_loop).pack(side="left")

        # 4) 接收区（旁观）
        rf = ttk.LabelFrame(self, text="接收区（旁观）")
        rf.grid(row=3, column=0, sticky="nsew", padx=8, pady=4)
        rf.columnconfigure(0, weight=1)
        rf.rowconfigure(1, weight=1)
        top = ttk.Frame(rf)
        top.grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 2))
        ttk.Label(top, text="显示模式:").pack(side="left")
        self.var_disp = tk.StringVar(value="HEX+ASCII")
        for v, lab in (("ASCII", "ASCII"), ("HEX", "HEX"), ("HEX+ASCII", "HEX+ASCII")):
            ttk.Radiobutton(top, text=lab, variable=self.var_disp, value=v).pack(side="left")
        self.var_ts = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="时间戳", variable=self.var_ts).pack(side="left", padx=(10, 0))
        self.var_show_st = tk.BooleanVar(value=True)
        self.var_show_ts = tk.BooleanVar(value=True)
        ttk.Checkbutton(top, text="显示 串口→TCP 流量", variable=self.var_show_st).pack(side="left", padx=(10, 0))
        ttk.Checkbutton(top, text="显示 TCP→串口 流量", variable=self.var_show_ts).pack(side="left", padx=(6, 0))
        self.rx_text = self._mk_text(rf, height=10)
        self.rx_text.tag_configure(self.DIR_ST, foreground="#3fb950")
        self.rx_text.tag_configure(self.DIR_TS, foreground="#4f8ef7")
        self.rx_text.tag_configure("注入", foreground="#d29922")
        tbar = ttk.Frame(rf)
        tbar.grid(row=2, column=0, sticky="e", pady=(4, 6))
        ttk.Button(tbar, text="清空", command=self._clear_rx).pack(side="left", padx=(0, 6))
        ttk.Button(tbar, text="保存日志", command=self._save_log).pack(side="left")

    # ---- com0com 面板 ------------------------------------------------------
    def _save_setupc(self):
        path = self.var_setupc.get().strip()
        self.manager.setupc_path = path
        self.cfg["setupc_path"] = path
        save_config(self.cfg)
        messagebox.showinfo("已保存", "com0com 路径已保存到 config.json\n%s" % path, parent=self)

    def _refresh_coms(self):
        self.cmb_com["values"] = [c for c, _ in list_com_ports()] or []

    def _refresh_pairs(self):
        def work():
            try:
                pairs = self.manager.list_pairs()
            except Exception as e:
                self._post(lambda: messagebox.showerror("列出失败", str(e), parent=self))
                return
            self._post(self._fill_pair_list, pairs, None)
        threading.Thread(target=work, daemon=True).start()

    def _fill_pair_list(self, pairs, auto_select_port):
        self._pairs = pairs
        self.list_pairs.delete(0, "end")
        for i, (a, b, cnc_a, cnc_b) in enumerate(pairs):
            if a and b:
                self.list_pairs.insert("end", "%s <-> %s   (%s/%s)" % (a, b, cnc_a, cnc_b))
            else:
                self.list_pairs.insert("end", "%s <-> %s   (端口未分配)" % (cnc_a, cnc_b))
            if auto_select_port and a == auto_select_port:
                self.list_pairs.selection_set(i)
                self.list_pairs.see(i)
        if not pairs:
            self.list_pairs.insert("end", "（无虚拟串口对，点「创建对...」新建）")

    def _open_create_dialog(self):
        if not self.manager.setupc_path:
            messagebox.showwarning("缺少路径", "请先填写并「保存」com0com 的 setupc.exe 路径", parent=self)
            return
        CreatePairDialog(self, self.manager, self._on_pair_created)

    def _on_pair_created(self, ok, text, auto_select_port):
        if not ok:
            messagebox.showerror("创建失败", text, parent=self)
            return
        self._refresh_pairs()
        if auto_select_port:
            self.var_com.set(auto_select_port)
            self._post(lambda: messagebox.showinfo("创建成功",
                        "已创建虚拟串口对并自动选中：%s\n%s" % (auto_select_port, text), parent=self))
        else:
            self._post(lambda: messagebox.showinfo("创建成功", "虚拟串口对已创建\n%s" % text, parent=self))

    def _delete_selected(self):
        sel = self.list_pairs.curselection()
        if not sel:
            messagebox.showwarning("未选择", "请先在列表中选中要删除的虚拟串口对", parent=self)
            return
        idx = sel[0]
        if idx >= len(self._pairs):
            return  # 选中了占位提示行
        a, b, cnc_a, cnc_b = self._pairs[idx]
        desc = "%s <-> %s" % (a or "?", b or "?")
        # 工具自身正占用该端口时，先提示断开
        com = self.var_com.get().strip().upper()
        if self._connected and com and (com == (a or "").upper() or com == (b or "").upper()):
            if not messagebox.askyesno("端口被工具占用",
                                       "工具当前正打开 %s（已连接），删除前需要先断开。\n是否先断开再继续删除？" % com,
                                       parent=self):
                return
            self.disconnect()

        def work():
            ok, text = self.manager.delete_pair(a or b, cnc_a, cnc_b)
            self._post(self._on_deleted, ok, text, desc)
        threading.Thread(target=work, daemon=True).start()

    def _on_deleted(self, ok, text, desc):
        if ok:
            self._refresh_pairs()
            messagebox.showinfo("已删除", "已删除虚拟串口对：%s\n%s" % (desc, text), parent=self)
        else:
            messagebox.showerror(
                "删除失败",
                "%s\n\n提示：若报错含 占用 / in use / busy / 拒绝 等字样，说明端口仍被占用——"
                "请先点「断开」，并关闭任何打开该 COM 口的程序（其他代码、串口助手等）后再试。"
                "若再次失败，请把上面的完整报错发给我，我据此进一步调整。" % text,
                parent=self)

    # ---- 连接 / 断开 --------------------------------------------------------
    def connect(self):
        if self._connected:
            return
        ip = self.var_ip.get().strip()
        port = self.var_port.get().strip()
        com = self.var_com.get().strip()
        if not ip or not port or not com:
            messagebox.showwarning("参数不完整", "请填写远程 IP、端口并选择本地虚拟串口", parent=self)
            return
        try:
            ser = open_serial_port(com, 115200, 8, "N", 1, 0.1)
        except Exception as e:
            messagebox.showerror("打开串口失败",
                                 "%s\n\n提示：请先在「虚拟串口对管理」中用「创建对...」创建虚拟串口对（如 COM3<->COM4），再重试。" % e,
                                 parent=self)
            return
        try:
            sock = socket.create_connection((ip, int(port)), timeout=5)
        except Exception as e:
            try:
                ser.close()
            except Exception:
                pass
            messagebox.showerror("连接远程失败", str(e), parent=self)
            return
        sock.settimeout(1.0)
        self._serial = ser
        self._sock = sock
        self._connected = True
        self._stop.clear()
        self._stats = {"serial_rx": 0, "serial_tx": 0, "tcp_rx": 0, "tcp_tx": 0}
        self.btn_connect.configure(state="disabled")
        self.btn_disconnect.configure(state="normal")
        self.cfg["last_remote_ip"] = ip
        self.cfg["last_remote_port"] = port
        self.cfg["last_local_port"] = com
        save_config(self.cfg)
        self._show_rx("注入", ("已连接 %s:%s，本地串口 %s @ 115200/8/N/1\n" % (ip, port, com)).encode("utf-8"))
        self._update_status()
        threading.Thread(target=self._serial_to_tcp, args=(self._stop,), daemon=True).start()
        threading.Thread(target=self._tcp_to_serial, args=(self._stop,), daemon=True).start()

    def disconnect(self):
        if not self._connected and not self._serial:
            return
        self._connected = False
        self._stop.set()
        try:
            if self._sock:
                self._sock.close()
        except Exception:
            pass
        with self._serial_lock:
            try:
                if self._serial:
                    self._serial.close()
            except Exception:
                pass
        self._sock = None
        self._serial = None
        self.btn_connect.configure(state="normal")
        self.btn_disconnect.configure(state="disabled")
        self._show_rx("注入", "已断开\n".encode("utf-8"))
        self._update_status()

    # ---- 转发（客户端）------------------------------------------------------
    def _serial_to_tcp(self, stop):
        while not stop.is_set() and self._connected:
            try:
                with self._serial_lock:
                    if self._serial is None:
                        break
                    data = self._serial.read(4096)
            except Exception:
                break
            if not data:
                continue
            with self._sock_lock:
                try:
                    if self._sock is None:
                        break
                    self._sock.sendall(data)
                except OSError:
                    break
            self._stats["serial_rx"] += len(data)
            self._stats["tcp_tx"] += len(data)
            self._post(self._show_rx, self.DIR_ST, data)
            self._post(self._update_status)
        stop.set()

    def _tcp_to_serial(self, stop):
        while not stop.is_set() and self._connected:
            try:
                data = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            with self._serial_lock:
                try:
                    if self._serial is None:
                        break
                    self._serial.write(data)
                except Exception:
                    break
            self._stats["tcp_rx"] += len(data)
            self._stats["serial_tx"] += len(data)
            self._post(self._show_rx, self.DIR_TS, data)
            self._post(self._update_status)
        stop.set()

    # ---- 调试发送 -----------------------------------------------------------
    def _build_payload(self):
        text = self.cmd_text.get("1.0", "end-1c")
        if not text.strip():
            return None, "发送内容为空"
        if self.var_mode.get() == "HEX":
            try:
                return bytes.fromhex(re.sub(r"[\s,]+", "", text)), None
            except ValueError:
                return None, "HEX 格式错误（应为 16 进制字节，如 AA 55 01 02）"
        return text.encode("utf-8", errors="replace"), None

    def send_command(self):
        payload, err = self._build_payload()
        if err:
            messagebox.showwarning("无法发送", err, parent=self)
            return
        sent = False
        if self.var_inj_tcp.get():
            with self._sock_lock:
                if self._sock is not None:
                    try:
                        self._sock.sendall(payload)
                        self._stats["tcp_tx"] += len(payload)
                        self._post(self._show_rx, self.DIR_IT, payload)
                        sent = True
                    except OSError as e:
                        messagebox.showerror("发送失败", "TCP 发送失败：%s" % e, parent=self)
        if self.var_inj_serial.get():
            with self._serial_lock:
                if self._serial is not None:
                    try:
                        self._serial.write(payload)
                        self._stats["serial_tx"] += len(payload)
                        self._post(self._show_rx, self.DIR_IS, payload)
                        sent = True
                    except Exception as e:
                        messagebox.showerror("发送失败", "串口发送失败：%s" % e, parent=self)
        if not sent:
            messagebox.showwarning("未发送", "请先「连接」并勾选注入通道（注入到TCP / 注入到串口）", parent=self)
        self._post(self._update_status)

    def _on_timer_toggle(self):
        if self.var_timer.get():
            try:
                interval = max(50, int(self.var_interval.get().strip()))
            except ValueError:
                interval = 1000
            self._schedule_timer(interval)
        else:
            self._cancel_timer()

    def _schedule_timer(self, interval):
        self._cancel_timer()
        self._timer_id = self.after(interval, lambda: self._timer_tick(interval))

    def _timer_tick(self, interval):
        self._timer_id = None
        if not self.var_timer.get():
            return
        self.send_command()
        if self.var_loop.get():
            self._schedule_timer(interval)
        else:
            self.var_timer.set(False)

    def _cancel_timer(self):
        if self._timer_id is not None:
            try:
                self.after_cancel(self._timer_id)
            except Exception:
                pass
            self._timer_id = None

    # ---- 接收区 -------------------------------------------------------------
    def _clear_rx(self):
        self.rx_text.configure(state="normal")
        self.rx_text.delete("1.0", "end")
        self.rx_text.configure(state="disabled")

    def _save_log(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".log",
                                            initialfile="serial_log_%s.log" %
                                            time.strftime("%Y%m%d_%H%M%S"),
                                            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.rx_text.get("1.0", "end-1c"))
            messagebox.showinfo("已保存", "日志已保存到：\n%s" % path, parent=self)
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self)

    def _show_rx(self, marker, data):
        if not data:
            return
        if marker == self.DIR_ST and not self.var_show_st.get():
            return
        if marker == self.DIR_TS and not self.var_show_ts.get():
            return
        try:
            mode = self.var_disp.get()
        except Exception:
            mode = "HEX+ASCII"
        if mode == "ASCII":
            body = data.decode("utf-8", errors="replace")
        elif mode == "HEX":
            body = " ".join("%02X" % b for b in data)
        else:
            hexs = " ".join("%02X" % b for b in data)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
            body = "%s  %s" % (hexs, asc)
        if marker == "注入":
            tag = "注入"
        elif marker == self.DIR_ST:
            tag = self.DIR_ST
        else:
            tag = self.DIR_TS
        if self.var_ts.get():
            ts = time.strftime("%H:%M:%S") + ".%03d" % (int(time.time() * 1000) % 1000)
            line = "[%s] [%s] %s\n" % (ts, marker, body)
        else:
            line = "[%s] %s\n" % (marker, body)
        self._append_text(self.rx_text, line, tag)

    def _update_status(self):
        if self._connected:
            txt = "状态: ●已连接   串口收:%d 串口发:%d  TCP收:%d TCP发:%d" % (
                self._stats["serial_rx"], self._stats["serial_tx"],
                self._stats["tcp_rx"], self._stats["tcp_tx"])
            self.lbl_status.configure(text=txt, foreground="#3fb950")
        else:
            self.lbl_status.configure(text="状态: ●未连接", foreground="#9aa4b2")

# --------------------------------------------------------------------------
# 「创建虚拟串口对」对话框
# --------------------------------------------------------------------------
class CreatePairDialog(tk.Toplevel):
    def __init__(self, parent, manager, on_done):
        super().__init__(parent)
        self.manager = manager
        self.on_done = on_done
        self.title("创建虚拟串口对")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        frm = ttk.Frame(self, padding=12)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)

        ttk.Label(frm, text="端口 A:").grid(row=0, column=0, sticky="w", pady=4)
        self.var_a = tk.StringVar(value="COM3")
        ttk.Entry(frm, textvariable=self.var_a, width=14).grid(row=0, column=1, sticky="w", pady=4)
        ttk.Label(frm, text="端口 B:").grid(row=1, column=0, sticky="w", pady=4)
        self.var_b = tk.StringVar(value="COM4")
        ttk.Entry(frm, textvariable=self.var_b, width=14).grid(row=1, column=1, sticky="w", pady=4)

        self.var_refresh = tk.BooleanVar(value=True)
        self.var_autoselect = tk.BooleanVar(value=True)
        ttk.Checkbutton(frm, text="创建后立即刷新列表", variable=self.var_refresh).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Checkbutton(frm, text="创建后自动选中此对（作为本地虚拟串口）", variable=self.var_autoselect).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=2)

        ttk.Label(frm, text="即将执行（管理员）:").grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 2))
        self.lbl_cmd = tk.Label(frm, text="", font=("Consolas", 9), fg="#9aa4b2",
                                justify="left", anchor="w", wraplength=420)
        self.lbl_cmd.grid(row=5, column=0, columnspan=2, sticky="we")
        self._update_preview()
        self.var_a.trace_add("write", lambda *_: self._update_preview())
        self.var_b.trace_add("write", lambda *_: self._update_preview())

        btns = ttk.Frame(frm)
        btns.grid(row=6, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="left", padx=(0, 8))
        self.btn_create = ttk.Button(btns, text="创建", command=self._create)
        self.btn_create.pack(side="left")

    def _update_preview(self):
        cmd = '"%s" install PortName=%s PortName=%s' % (
            self.manager.setupc_path, self.var_a.get().strip(), self.var_b.get().strip())
        self.lbl_cmd.configure(text=cmd)

    @staticmethod
    def _valid_port(name):
        name = name.strip().upper()
        if re.fullmatch(r"COM\d{1,3}", name):
            return name
        if re.fullmatch(r"\d{1,3}", name):
            return "COM" + name
        return None

    def _create(self):
        a = self._valid_port(self.var_a.get())
        b = self._valid_port(self.var_b.get())
        if not a or not b:
            messagebox.showwarning("端口无效", "端口名格式应为 COM3 / COM4（或纯数字 3/4）", parent=self)
            return
        if a == b:
            messagebox.showwarning("端口无效", "端口 A 与端口 B 不能相同", parent=self)
            return
        self.btn_create.configure(state="disabled", text="请求管理员权限中...")
        auto = self.var_autoselect.get()
        refresh = self.var_refresh.get()

        def work():
            ok, text = self.manager.create_pair(a, b)
            self.after(0, lambda: self._done(ok, text, a, auto, refresh))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, ok, text, port_a, auto, refresh):
        self.btn_create.configure(state="normal", text="创建")
        if ok and refresh:
            try:
                pairs = self.manager.list_pairs()
                self.on_done(True, text, port_a if auto else None)
                self._pairs_refresh(pairs, port_a if auto else None)
            except Exception:
                self.on_done(True, text, port_a if auto else None)
        else:
            self.on_done(ok, text, None)
        self.destroy()

    def _pairs_refresh(self, pairs, select):
        # 若父窗口是 ClientTab，直接填充列表
        parent = self.master
        if hasattr(parent, "_fill_pair_list"):
            parent._fill_pair_list(pairs, select)

# --------------------------------------------------------------------------
# 主窗口
# --------------------------------------------------------------------------
class RemoteSerialTool(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("远程驱动板串口调试工具")
        self.geometry("920x840")
        self.minsize(760, 620)
        self.cfg = load_config()

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True)
        self.server_tab = ServerTab(nb, self.cfg)
        self.client_tab = ClientTab(nb, self.cfg)
        nb.add(self.server_tab, text="服务端")
        nb.add(self.client_tab, text="客户端")

        self.protocol("WM_DELETE_WINDOW", self._on_close)

        if not HAS_SERIAL:
            self.after(300, lambda: messagebox.showwarning(
                "缺少依赖", "未检测到 pyserial。\n请先执行: pip install pyserial\n"
                            "否则串口相关功能不可用。", parent=self))

    def _on_close(self):
        try:
            self.server_tab.stop_server()
        except Exception:
            pass
        try:
            self.client_tab.disconnect()
        except Exception:
            pass
        try:
            self.client_tab._cancel_timer()
        except Exception:
            pass
        self.destroy()

if __name__ == "__main__":
    app = RemoteSerialTool()
    app.mainloop()
