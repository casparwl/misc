# -*- coding: utf-8 -*-
"""
LiteLLM 托盘管理器
==================
驻留系统托盘，管理 LiteLLM Proxy 的启动 / 停止。
提供：托盘右键菜单、控制面板窗口、API Key 设置、模型配置编辑、开机自启动。

源码运行：python app.py [--autostart]
打包运行：LiteLLMTray.exe [--autostart]
"""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import urllib.error
import urllib.request
import tkinter.messagebox as messagebox
import tkinter.ttk as ttk
import winreg
from datetime import datetime
from pathlib import Path
from typing import Callable

import pystray
from PIL import Image, ImageDraw

from config_store import MASTER_KEY_ENV, ConfigError, ConfigStore

# --------------------------------------------------------------------------- #
# 常量 / 路径
# --------------------------------------------------------------------------- #
APP_TITLE = "LiteLLM 托盘管理器"
RUN_KEY_NAME = "LiteLLMTrayManager"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
SINGLE_INSTANCE_PORT = 47621
CREATE_NO_WINDOW = 0x08000000
FROZEN = getattr(sys, "frozen", False)


def get_work_dir() -> Path:
    """配置文件所在目录。打包后 exe 所在目录即工作目录；源码运行可用 LITELLM_DIR 覆盖。"""
    if FROZEN:
        return Path(sys.executable).resolve().parent
    env_dir = os.environ.get("LITELLM_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir).resolve()
    default = Path(r"C:\Users\admin\litellm")
    if default.is_dir():
        return default
    return Path(__file__).resolve().parent


WORK_DIR = get_work_dir()
CONFIG_PATH = WORK_DIR / "litellm_config.yaml"
PS1_PATH = WORK_DIR / "start_litellm.ps1"
LOG_PATH = WORK_DIR / "litellm_tray.log"
BACKUP_PATH = WORK_DIR / "start_litellm.ps1.bak"

# --------------------------------------------------------------------------- #
# 图标
# --------------------------------------------------------------------------- #
COLOR_STOP = "#94a3b8"   # 灰蓝：未运行
COLOR_RUN = "#22c55e"    # 绿：运行中
COLOR_EXT = "#f59e0b"    # 橙：端口被外部程序占用


def make_icon_image(color: str = COLOR_STOP, size: int = 64) -> Image.Image:
    """生成托盘图标（深靛蓝圆角底 + 闪电 + 状态色描边）。"""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(1, size // 16)
    d.rounded_rectangle(
        [pad, pad, size - pad - 1, size - pad - 1],
        radius=max(4, size // 5),
        fill="#1e1b4b",
        outline=color,
        width=max(2, size // 14),
    )
    cx, cy, s = size / 2, size / 2, size / 64
    bolt = [
        (cx + 8 * s, cy - 22 * s),
        (cx - 12 * s, cy + 2 * s),
        (cx - 1 * s, cy + 2 * s),
        (cx - 8 * s, cy + 22 * s),
        (cx + 12 * s, cy - 4 * s),
        (cx + 1 * s, cy - 4 * s),
    ]
    d.polygon(bolt, fill="#f8fafc")
    return img


def save_ico(img: Image.Image, path: Path) -> None:
    img.save(
        path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)],
    )


def get_window_icon_path() -> Path:
    """窗口图标：优先随包资源，其次源码目录，最后临时生成。"""
    if FROZEN:
        candidate = Path(getattr(sys, "_MEIPASS", WORK_DIR)) / "icon.ico"
        if candidate.exists():
            return candidate
    local = Path(__file__).resolve().parent / "icon.ico"
    if local.exists():
        return local
    tmp = Path(tempfile.gettempdir()) / "litellm_tray_icon.ico"
    save_ico(make_icon_image(COLOR_RUN), tmp)
    return tmp


# --------------------------------------------------------------------------- #
# 配置读写（统一走 ConfigStore，支持模型 / Fallback / Key 增删改）
# --------------------------------------------------------------------------- #
STORE = ConfigStore(CONFIG_PATH, PS1_PATH)


def read_api_keys() -> dict[str, str]:
    try:
        return STORE.keys()
    except Exception:
        return {}


def read_port() -> int:
    return STORE.get_port()


def keys_look_placeholder() -> bool:
    """检测是否仍有未填写的占位 Key。"""
    keys = read_api_keys()
    return any((not v.strip()) or ("替换为" in v) for v in keys.values())


def read_models() -> list[str]:
    try:
        return [str(m.get("model_name") or "") for m in STORE.models(STORE.load())]
    except Exception:
        return []


def port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def open_in_notepad(path: Path) -> tuple[bool, str]:
    if not path.exists():
        return False, f"文件不存在：{path}"
    try:
        subprocess.Popen(["notepad.exe", str(path)], creationflags=CREATE_NO_WINDOW)
        return True, f"已打开：{path.name}"
    except Exception as exc:
        return False, f"打开失败：{exc}"


# --------------------------------------------------------------------------- #
# 开机自启动
# --------------------------------------------------------------------------- #
def autostart_command() -> str:
    if FROZEN:
        return f'"{Path(sys.executable).resolve()}" --autostart'
    return f'"{sys.executable}" "{Path(__file__).resolve()}" --autostart'


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, RUN_KEY_NAME)
            return bool(value)
    except OSError:
        return False


def set_autostart(enabled: bool) -> tuple[bool, str]:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                winreg.SetValueEx(key, RUN_KEY_NAME, 0, winreg.REG_SZ, autostart_command())
                return True, "已开启开机自启动（随系统启动并自动运行 LiteLLM）"
            try:
                winreg.DeleteValue(key, RUN_KEY_NAME)
            except FileNotFoundError:
                pass
            return True, "已关闭开机自启动"
    except Exception as exc:
        return False, f"注册表操作失败：{exc}"


# --------------------------------------------------------------------------- #
# 日志
# --------------------------------------------------------------------------- #
def append_log(text: str) -> None:
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\r\n")
    except Exception:
        pass


def tail_log(n: int = 60) -> str:
    if not LOG_PATH.exists():
        return "（暂无日志）"
    lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:])


# --------------------------------------------------------------------------- #
# 服务管理
# --------------------------------------------------------------------------- #
class LiteLLMService:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.log_fh = None
        self._lock = threading.Lock()
        # 显式停止标志：taskkill 是异步的，poll() 可能短暂仍为 None，
        # 导致按钮要再点一次才更新。用标志让停止立即生效。
        self._stopped = True

    @property
    def running(self) -> bool:
        if self._stopped:
            return False
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> int:
        return self.proc.pid if self.proc else 0

    def _close_log(self) -> None:
        if self.log_fh is not None:
            try:
                self.log_fh.flush()
                self.log_fh.close()
            except Exception:
                pass
            self.log_fh = None

    def start(self) -> tuple[bool, str]:
        with self._lock:
            if self.running:
                return False, "LiteLLM 已在运行"
            if not PS1_PATH.exists():
                return False, f"找不到启动脚本：{PS1_PATH}"
            port = read_port()
            if port_busy(port):
                return False, f"端口 {port} 已被占用，请检查是否有其他 LiteLLM 实例"

            # 直接把脚本文本交给 PowerShell（-Command 走 UTF-16 参数），
            # 同时注入 $PSScriptRoot，避免依赖 ps1 文件的物理编码。
            ps_text = PS1_PATH.read_text(encoding="utf-8-sig", errors="replace")
            ps_command = (
                "$env:PYTHONIOENCODING='utf-8'; "
                "$env:PYTHONUNBUFFERED='1'; "
                # 关键：中文 Windows 默认 GBK 会让 litellm 读 YAML 时 UnicodeDecodeError
                "$env:PYTHONUTF8='1'; "
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                f"$PSScriptRoot='{WORK_DIR}'; "
                f"{ps_text}"
            )
            cmd = [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-Command", ps_command,
            ]
            try:
                self.log_fh = LOG_PATH.open("a", encoding="utf-8", buffering=1)
                self.log_fh.write(
                    f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 启动（端口 {port}） =====\n"
                )
                self.proc = subprocess.Popen(
                    cmd,
                    cwd=str(WORK_DIR),
                    stdout=self.log_fh,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW,
                )
                self._stopped = False
                msg = f"LiteLLM 已启动（PID {self.proc.pid}，端口 {port}）"
                append_log(msg)
                return True, msg
            except Exception as exc:
                self._close_log()
                return False, f"启动失败：{exc}"

    def stop(self, force: bool = False) -> tuple[bool, str]:
        """force=True 用于退出兜底：即使状态标志异常也强制杀进程。"""
        with self._lock:
            if not force and not self.running:
                self._close_log()
                self._stopped = True
                return False, "LiteLLM 未在运行"
            if self.proc is None:
                self._close_log()
                self._stopped = True
                return False, "LiteLLM 未在运行"
            pid = self.proc.pid
            port = read_port()
            # 连同 PowerShell 进程树一起杀，避免残留导致"停不干净"。
            killed = set()

            def kill_tree(target_pid: int) -> None:
                if target_pid in killed or target_pid <= 0:
                    return
                killed.add(target_pid)
                subprocess.run(
                    ["taskkill", "/PID", str(target_pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=10,
                )

            kill_tree(pid)
            # netstat 兜底：抓监听该端口的进程 PID 一并杀掉
            try:
                raw = subprocess.run(
                    ["netstat", "-ano", "-p", "TCP"],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=10,
                ).stdout
                out = raw.decode("utf-8", errors="replace")
                for line in out.splitlines():
                    if f":{port}" in line and "LISTENING" in line.upper():
                        parts = line.split()
                        if parts and parts[-1].isdigit():
                            kill_tree(int(parts[-1]))
            except Exception:
                pass

            try:
                self.proc.wait(timeout=6)
            except Exception:
                pass
            self._stopped = True
            self._close_log()
            msg = f"已停止 LiteLLM（PID {pid}，端口 {port}）"
            append_log(msg)
            return True, msg


# --------------------------------------------------------------------------- #
# 主程序
# --------------------------------------------------------------------------- #
class TrayApp:
    def __init__(self, start_hidden: bool = False) -> None:
        self.service = LiteLLMService()
        self.icon: pystray.Icon | None = None
        self._last_color: str | None = None
        self._ico_path = get_window_icon_path()

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry("560x470")
        self.root.minsize(520, 440)
        self.root.iconbitmap(str(self._ico_path))
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)

        self.status_var = tk.StringVar(value="未运行")
        self.detail_var = tk.StringVar(value="")
        self.msg_var = tk.StringVar(value=f"工作目录：{WORK_DIR}")
        self.auto_var = tk.BooleanVar(value=is_autostart_enabled())

        self._file_state = STORE.file_state()
        self._open_dialogs: list[tuple[tk.Toplevel, Callable[[], None]]] = []
        self._querying = False
        self._query_queue: queue.Queue = queue.Queue()

        self._build_ui()
        self._build_tray()

        if start_hidden:
            # Tk 在 withdrawn 状态下会忽略 geometry()，先短暂映射再隐藏
            self.root.deiconify()
            self.root.update()
            self._fit_window()
            self.root.withdraw()
            self.root.after(900, self._auto_start_if_needed)
        else:
            self.root.deiconify()
            self.root.update()
            self._fit_window()

        self._refresh(schedule=True)

    def _fit_window(self) -> None:
        """按内容所需高度调整窗口，避免下方控件被截断。"""
        self.root.update()
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()
        width = max(req_w, 560)
        height = max(req_h + 12, 470)
        self.root.geometry(f"{width}x{height}")
        self.root.minsize(520, min(440, height))

    # ---------------- UI 构建 ---------------- #
    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)

        title = ttk.Label(
            main, text="LiteLLM Proxy · 托盘管理器",
            font=("Microsoft YaHei UI", 13, "bold"),
        )
        title.pack(anchor="w")

        status_box = ttk.LabelFrame(main, text="服务状态", padding=12)
        status_box.pack(fill="x", **pad)
        status_box.columnconfigure(1, weight=1)

        self.dot = tk.Canvas(status_box, width=22, height=22, highlightthickness=0)
        self.dot_oval = self.dot.create_oval(3, 3, 19, 19, fill=COLOR_STOP, outline="")
        self.dot.grid(row=0, column=0, sticky="w")

        info = ttk.Frame(status_box)
        info.grid(row=0, column=1, sticky="w", padx=10)
        ttk.Label(info, textvariable=self.status_var,
                  font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        ttk.Label(info, textvariable=self.detail_var,
                  foreground="#555555").pack(anchor="w")

        # 端口控制并入服务状态框右侧，避免独占一行把窗口撑高
        self.port_var = tk.StringVar(value=str(read_port()))
        port_area = ttk.Frame(status_box)
        port_area.grid(row=0, column=2, sticky="e")
        ttk.Label(port_area, text="端口：").pack(side="left")
        self.port_entry = ttk.Entry(port_area, textvariable=self.port_var, width=8)
        self.port_entry.pack(side="left", padx=(2, 4))
        ttk.Button(port_area, text="应用", command=self.apply_port,
                   width=7).pack(side="left")
        ttk.Label(port_area, text="默认 4000，被占用时可改",
                  foreground="#888888").pack(anchor="e", pady=(4, 0))

        btn_row = ttk.Frame(main)
        btn_row.pack(fill="x", **pad)
        self.start_btn = ttk.Button(btn_row, text="启动 LiteLLM", command=self.toggle_service)
        self.start_btn.pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="查看日志", command=self.view_log).pack(side="left")
        ttk.Button(btn_row, text="重新加载配置", command=self.reload_config).pack(side="left")
        self.query_btn = ttk.Button(btn_row, text="查询模型", command=self.query_models)
        self.query_btn.pack(side="left", padx=(6, 0))

        cfg_box = ttk.LabelFrame(main, text="配置管理（可增删改）", padding=12)
        cfg_box.pack(fill="x", **pad)
        ttk.Button(cfg_box, text="API Key 管理", command=self.open_keys_dialog,
                   width=18).grid(row=0, column=0, padx=4, pady=4, sticky="w")
        ttk.Button(cfg_box, text="模型管理", command=self.open_models_dialog,
                   width=18).grid(row=0, column=1, padx=4, pady=4, sticky="w")
        ttk.Button(cfg_box, text="Fallback 管理", command=self.open_fallbacks_dialog,
                   width=18).grid(row=0, column=2, padx=4, pady=4, sticky="w")
        ttk.Button(cfg_box, text="编辑 YAML", command=self.edit_config,
                   width=18).grid(row=1, column=0, padx=4, pady=4, sticky="w")
        ttk.Button(cfg_box, text="编辑启动脚本", command=self.edit_script,
                   width=18).grid(row=1, column=1, padx=4, pady=4, sticky="w")

        auto_box = ttk.LabelFrame(main, text="开机", padding=12)
        auto_box.pack(fill="x", **pad)
        ttk.Checkbutton(
            auto_box,
            text="开机自启动（随系统启动并自动运行 LiteLLM）",
            variable=self.auto_var,
            command=self.toggle_autostart,
        ).pack(anchor="w")
        ttk.Label(auto_box, textvariable=self.msg_var,
                  foreground="#555555", wraplength=500, justify="left").pack(
            anchor="w", pady=(6, 0)
        )

        log_box = ttk.LabelFrame(main, text="日志（最近 60 行）", padding=6)
        log_box.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_box, height=6, wrap="none", font=("Consolas", 9),
                                bg="#1e1e1e", fg="#d4d4d4", insertbackground="#d4d4d4")
        scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.log_text.configure(state="disabled")

    # ---------------- 托盘 ---------------- #
    def _tray_menu(self) -> pystray.Menu:
        running = self.service.running
        return pystray.Menu(
            pystray.MenuItem("显示 / 隐藏面板", self._tray_toggle),
            pystray.MenuItem("停止 LiteLLM" if running else "启动 LiteLLM",
                             self._tray_start_stop),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("API Key 管理...", self._tray_keys),
            pystray.MenuItem("模型管理...", self._tray_models),
            pystray.MenuItem("Fallback 管理...", self._tray_fallbacks),
            pystray.MenuItem(f"设置端口（当前 {read_port()}）...", self._tray_port),
            pystray.MenuItem("编辑 YAML", self._tray_edit_config),
            pystray.MenuItem("编辑启动脚本", self._tray_edit_script),
            pystray.MenuItem("查看运行日志", self._tray_view_log),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("开机自启动", self._tray_autostart,
                             checked=lambda _item: is_autostart_enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._tray_quit),
        )

    def _build_tray(self) -> None:
        self.icon = pystray.Icon(
            "LiteLLMTray",
            make_icon_image(COLOR_STOP),
            APP_TITLE,
            menu=self._tray_menu(),
        )
        self.icon.on_activate = self._tray_activate
        self.icon.run_detached()

    # 托盘回调（均切回 Tk 主线程执行） #
    def _ui(self, fn: Callable, *args) -> None:
        try:
            self.root.after(0, lambda: fn(*args))
        except tk.TclError:
            pass

    def _tray_activate(self, icon=None, item=None) -> None:
        self._ui(self.show_window)

    def _tray_toggle(self, icon=None, item=None) -> None:
        self._ui(self.toggle_window)

    def _tray_start_stop(self, icon=None, item=None) -> None:
        self._ui(self.toggle_service)

    def _tray_keys(self, icon=None, item=None) -> None:
        self._ui(self.open_keys_dialog)

    def _tray_models(self, icon=None, item=None) -> None:
        self._ui(self.open_models_dialog)

    def _tray_fallbacks(self, icon=None, item=None) -> None:
        self._ui(self.open_fallbacks_dialog)

    def _tray_port(self, icon=None, item=None) -> None:
        self._ui(self.open_port_dialog)

    def _tray_edit_config(self, icon=None, item=None) -> None:
        self._ui(self.edit_config)

    def _tray_edit_script(self, icon=None, item=None) -> None:
        self._ui(self.edit_script)

    def _tray_view_log(self, icon=None, item=None) -> None:
        self._ui(self.view_log)

    def _tray_autostart(self, icon=None, item=None) -> None:
        self._ui(self.toggle_autostart_from_tray)

    def _tray_quit(self, icon=None, item=None) -> None:
        self._ui(self.quit_app)

    # ---------------- 外部文件变更检测 ---------------- #
    @staticmethod
    def _guard_external_change(open_state: tuple, parent) -> bool:
        """对话框保存前检查：编辑期间文件被外部改过则警告，避免覆盖。"""
        if STORE.file_state() == open_state:
            return True
        return messagebox.askyesno(
            "配置已被外部修改",
            "检测到配置文件在您编辑期间被外部程序修改。\n"
            "继续保存可能覆盖外部改动，建议取消后重新打开窗口。\n\n"
            "仍要继续保存吗？",
            parent=parent,
        )

    def _refresh_all_dialogs(self) -> int:
        count = 0
        remaining = []
        for win, fill in list(self._open_dialogs):
            try:
                if win.winfo_exists():
                    fill()
                    count += 1
                    remaining.append((win, fill))
            except Exception:
                pass
        self._open_dialogs[:] = remaining
        return count

    def sync_file_state(self) -> None:
        """程序自身保存配置后调用，避免把自家写入误判为外部修改。"""
        self._file_state = STORE.file_state()

    def _check_external_changes(self) -> None:
        state = STORE.file_state()
        if state == self._file_state:
            return
        old = self._file_state
        self._file_state = state
        labels = ("litellm_config.yaml", "start_litellm.ps1")
        changed = [label for label, a, b in zip(labels, old, state) if a != b]
        refreshed = self._refresh_all_dialogs()
        suffix = f"（已自动刷新 {refreshed} 个配置窗口）" if refreshed else ""
        if "start_litellm.ps1" in changed and hasattr(self, "port_var"):
            self.port_var.set(str(read_port()))
        self.msg_var.set(f"检测到配置文件被外部修改：{', '.join(changed)}{suffix}")
        append_log(f"检测到配置文件被外部修改：{', '.join(changed)}")
        if self.service.running:
            self._notify("配置已被外部修改，重启 LiteLLM 后生效")

    # ---------------- 状态刷新 ---------------- #
    def _refresh(self, schedule: bool = False) -> None:
        self._check_external_changes()
        running = self.service.running
        port = read_port()
        external = (not running) and port_busy(port)

        if running:
            status, color = "运行中", COLOR_RUN
            detail = f"PID {self.service.pid} · 监听 127.0.0.1:{port}"
        elif external:
            status, color = "外部服务占用端口", COLOR_EXT
            detail = f"端口 {port} 已被其他程序占用（非本管理器启动）"
        else:
            status, color = "未运行", COLOR_STOP
            detail = f"端口 {port} 空闲"

        self.status_var.set(status)
        self.detail_var.set(detail)
        self.dot.itemconfig(self.dot_oval, fill=color)
        self.start_btn.configure(text="停止 LiteLLM" if running else "启动 LiteLLM")

        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", tail_log())
        self.log_text.configure(state="disabled")

        if self.icon is not None and color != self._last_color:
            self._last_color = color
            self.icon.icon = make_icon_image(color)
            self.icon.title = f"{APP_TITLE} - {status}"
            self.icon.menu = self._tray_menu()
            self.icon.update_menu()

        if schedule:
            self.root.after(1500, self._refresh)

    def reload_config(self) -> None:
        # 外部可能改了端口，同步输入框
        if hasattr(self, "port_var"):
            self.port_var.set(str(read_port()))
        self._refresh()
        self.msg_var.set("配置已重新读取")

    # ---------------- 模型可用性查询 ---------------- #
    def query_models(self) -> None:
        """查询 /v1/models 验证服务是否真正就绪（异步，避免阻塞界面）。"""
        if getattr(self, "_querying", False):
            return
        key = STORE.get_master_key().strip()
        port = read_port()
        if not key:
            messagebox.showwarning(
                "查询模型", "未配置 Master Key，请先在“API Key 管理”中设置。",
                parent=self.root,
            )
            return
        self._querying = True
        self.query_btn.configure(state="disabled")
        self.msg_var.set(f"正在查询 127.0.0.1:{port}/v1/models ...")
        self.root.after(120, self._poll_query_result)
        threading.Thread(
            target=self._query_models_worker, args=(port, key), daemon=True,
        ).start()

    def _poll_query_result(self) -> None:
        """主线程轮询查询结果队列（Tkinter 只允许主线程操作控件）。"""
        try:
            status, detail, port = self._query_queue.get_nowait()
        except queue.Empty:
            if self._querying:
                self.root.after(120, self._poll_query_result)
            return
        self._query_models_done(status, detail, port)

    def _query_models_worker(self, port: int, key: str) -> None:
        status, detail = "error", ""
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/models",
                headers={"Authorization": f"Bearer {key}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
            ids = [
                m.get("id", "") for m in payload.get("data", []) if isinstance(m, dict)
            ]
            status, detail = "ok", ids
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")[:200]
            except Exception:
                body = ""
            detail = (
                "认证失败（401）：Master Key 与服务不一致，请检查“API Key 管理”。"
                if exc.code == 401 else f"HTTP {exc.code}：{body}"
            )
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            detail = (
                f"无法连接 127.0.0.1:{port}——服务尚未就绪或已停止。"
                "litellm 启动通常需要 40 秒左右，请稍后再查询。"
                if isinstance(reason, (ConnectionRefusedError, OSError))
                else f"连接失败：{reason}"
            )
        except Exception as exc:
            detail = f"查询失败：{exc}"
        self._query_queue.put((status, detail, port))

    def _query_models_done(self, status: str, detail, port: int) -> None:
        self._querying = False
        try:
            self.query_btn.configure(state="normal")
        except tk.TclError:
            pass
        if status == "ok":
            ids = detail
            self.msg_var.set(f"服务就绪：端口 {port} 返回 {len(ids)} 个模型")
            self._show_query_result(ids, port)
        else:
            self.msg_var.set(f"查询失败：{detail}")
            append_log(f"查询模型失败：{detail}")
            messagebox.showwarning("查询模型", detail, parent=self.root)

    def _show_query_result(self, ids: list[str], port: int) -> None:
        win = tk.Toplevel(self.root)
        win.title("模型可用性查询结果")
        win.geometry("620x420")
        win.transient(self.root)
        ttk.Label(
            win, text=f"服务已就绪 · 127.0.0.1:{port} · 共 {len(ids)} 个模型",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(anchor="w", padx=14, pady=(12, 6))
        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=14, pady=6)
        listbox = tk.Listbox(frame, font=("Consolas", 10))
        sb = ttk.Scrollbar(frame, orient="vertical", command=listbox.yview)
        listbox.configure(yscrollcommand=sb.set)
        for mid in ids:
            listbox.insert("end", mid or "（空 ID）")
        listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=14, pady=10)
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

    # ---------------- 端口设置 ---------------- #
    def apply_port(self) -> None:
        raw = self.port_var.get().strip()
        if not raw.isdigit():
            messagebox.showerror("端口无效", "端口必须是 1-65535 之间的整数。", parent=self.root)
            self.port_var.set(str(read_port()))
            return
        port = int(raw)
        if not (1 <= port <= 65535):
            messagebox.showerror("端口无效", "端口必须在 1 到 65535 之间。", parent=self.root)
            self.port_var.set(str(read_port()))
            return

        old_port = read_port()
        if port != old_port and port_busy(port):
            if not messagebox.askyesno(
                "端口已被占用",
                f"端口 {port} 当前已被其他程序占用。\n仍要设置为该端口吗？",
                parent=self.root,
            ):
                self.port_var.set(str(old_port))
                return

        if self.service.running:
            if not messagebox.askyesno(
                "修改端口",
                f"LiteLLM 正在监听端口 {old_port}。\n"
                f"端口改为 {port} 后需停止并重新启动服务才能生效。\n\n"
                "是否立即停止服务并继续修改？",
                parent=self.root,
            ):
                self.port_var.set(str(old_port))
                return
            self.service.stop(force=True)

        try:
            STORE.set_port(port)
        except Exception as exc:
            messagebox.showerror("保存失败", f"无法写入端口：{exc}", parent=self.root)
            self.port_var.set(str(old_port))
            return

        self._after_config_change(f"监听端口已设置为 {port}（重启服务后生效）", self.root)
        self.port_var.set(str(read_port()))
        if self.icon is not None:
            self.icon.menu = self._tray_menu()
            self.icon.update_menu()

    def open_port_dialog(self) -> None:
        """托盘入口：聚焦窗口并高亮端口输入框。"""
        self.show_window()
        self.port_entry.focus_set()
        self.port_entry.selection_range(0, "end")
        self.msg_var.set(f"当前端口 {read_port()}，修改后点“应用端口”")

    def _notify(self, msg: str) -> None:
        self.msg_var.set(msg)
        append_log(msg)
        if self.icon is not None:
            try:
                self.icon.notify(msg, APP_TITLE)
            except Exception:
                pass

    # ---------------- 窗口显隐 / 退出 ---------------- #
    def show_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(250, lambda: self.root.attributes("-topmost", False))
        except tk.TclError:
            pass

    def hide_window(self) -> None:
        self.root.withdraw()
        if self.icon is not None:
            try:
                self.icon.notify("已最小化到系统托盘，右键图标可操作。", APP_TITLE)
            except Exception:
                pass

    def toggle_window(self) -> None:
        if self.root.state() == "withdrawn":
            self.show_window()
        else:
            self.hide_window()

    def quit_app(self) -> None:
        if self.service.running and not messagebox.askyesno(
            "退出", "LiteLLM 正在运行，退出将同时停止服务。确定退出吗？", parent=self.root
        ):
            return
        self.shutdown_service()
        if self.icon is not None:
            self.icon.stop()
        self.root.quit()
        self.root.destroy()

    def shutdown_service(self) -> None:
        """退出兜底：无论 running 标志如何，只要进程对象存在就尝试停止。"""
        svc = self.service
        if svc.proc is not None:
            try:
                svc.stop(force=True)
            except Exception:
                pass
        svc._stopped = True
        svc._close_log()

    # ---------------- 功能 ---------------- #
    def _auto_start_if_needed(self) -> None:
        if is_autostart_enabled():
            ok, msg = self.service.start()
            self._notify(msg if not ok else f"开机自启：{msg}")
            self._refresh()

    def toggle_service(self) -> None:
        if self.service.running:
            ok, msg = self.service.stop()
        else:
            if keys_look_placeholder() and not messagebox.askyesno(
                "启动确认",
                "检测到启动脚本中仍有未填写的 API Key（占位符）。\n"
                "LiteLLM 可能无法正常路由请求。仍要启动吗？",
                parent=self.root,
            ):
                return
            ok, msg = self.service.start()
        self._notify(msg)
        self._refresh()

    def toggle_autostart(self) -> None:
        ok, msg = set_autostart(self.auto_var.get())
        self.msg_var.set(msg)
        if self.icon is not None:
            self.icon.menu = self._tray_menu()
            self.icon.update_menu()
        if not ok:
            messagebox.showerror("开机自启动", msg, parent=self.root)

    def toggle_autostart_from_tray(self) -> None:
        target = not is_autostart_enabled()
        ok, msg = set_autostart(target)
        self.auto_var.set(is_autostart_enabled())
        self.msg_var.set(msg)
        if self.icon is not None:
            self.icon.menu = self._tray_menu()
            self.icon.update_menu()
        self._notify(msg)

    def edit_config(self) -> None:
        ok, msg = open_in_notepad(CONFIG_PATH)
        self.msg_var.set(msg)

    def edit_script(self) -> None:
        ok, msg = open_in_notepad(PS1_PATH)
        self.msg_var.set(msg)

    def view_log(self) -> None:
        ok, msg = open_in_notepad(LOG_PATH)
        self.msg_var.set(msg)

    # ---------------- 配置变更通用 ---------------- #
    def _after_config_change(self, msg: str, parent) -> None:
        self.sync_file_state()
        self._refresh_all_dialogs()
        self.msg_var.set(msg)
        self._refresh()
        if self.service.running:
            messagebox.showinfo(
                "配置已更新",
                msg + "\n\nLiteLLM 正在运行，配置改动需重启服务后生效。",
                parent=parent,
            )
        else:
            self._notify(msg)

    @staticmethod
    def _selected_index(tree: ttk.Treeview) -> int | None:
        sel = tree.selection()
        return int(tree.index(sel[0])) if sel else None

    # ---------------- API Key 增删改 ---------------- #
    def open_keys_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("API Key 管理")
        win.geometry("760x480")
        win.transient(self.root)
        win.grab_set()
        dialog_state = STORE.file_state()

        ttk.Label(
            win,
            text="可添加 / 修改 / 删除 Key。改动立即写入 start_litellm.ps1（首次改动自动备份 .bak）。",
            foreground="#a00", wraplength=720, justify="left",
        ).pack(anchor="w", padx=14, pady=(12, 6))

        # master key 独立区（litellm 新版本强制要求，客户端用它鉴权）
        mk_box = ttk.LabelFrame(win, text=f"Master Key（客户端访问 127.0.0.1:{read_port()} 的鉴权 key，不能为空）",
                                padding=8)
        mk_box.pack(fill="x", padx=14, pady=(0, 6))
        mk_var = tk.StringVar(value=STORE.get_master_key())
        mk_entry = ttk.Entry(mk_box, textvariable=mk_var, width=60, show="•")
        mk_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        def save_master() -> None:
            value = mk_var.get().strip()
            if not value:
                messagebox.showwarning("Master Key", "不能为空；留空会自动恢复为 sk-local-litellm。",
                                       parent=win)
            STORE.set_master_key(value)
            self.sync_file_state()
            self._refresh_all_dialogs()
            self._after_config_change(f"Master Key 已设置为：{value or 'sk-local-litellm'}", win)

        ttk.Button(mk_box, text="保存 Master Key", command=save_master).pack(side="right")

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=14, pady=6)
        tree = ttk.Treeview(frame, columns=("name", "value"), show="headings", height=11)
        tree.heading("name", text="环境变量名")
        tree.heading("value", text="Key（首尾可见）")
        tree.column("name", width=280, anchor="w")
        tree.column("value", width=420, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        hidden = {MASTER_KEY_ENV, "PYTHONUTF8"}
        all_keys: list[str] = []

        def fill() -> None:
            nonlocal all_keys
            tree.delete(*tree.get_children())
            all_keys = [n for n in STORE.keys() if n not in hidden]
            for name in all_keys:
                value = STORE.keys()[name]
                masked = value[:6] + "…" + value[-4:] if len(value) > 12 else value
                tree.insert("", "end", values=(name, masked))
            mk_var.set(STORE.get_master_key())

        self._open_dialogs.append((win, fill))
        win.protocol("WM_DELETE_WINDOW", lambda: win.destroy())

        def edit_one(existing: bool) -> None:
            idx = self._selected_index(tree)
            if existing and idx is None:
                messagebox.showwarning("编辑 Key", "请先选中一行。", parent=win)
                return
            keys = STORE.keys()
            names = list(all_keys)
            old_name = names[idx] if existing else ""
            dlg = tk.Toplevel(win)
            dlg.title("编辑 Key" if existing else "添加 Key")
            dlg.geometry("540x210")
            dlg.transient(win)
            dlg.grab_set()
            ttk.Label(dlg, text="变量名：").grid(row=0, column=0, sticky="w", padx=14, pady=10)
            name_e = ttk.Entry(dlg, width=38)
            name_e.grid(row=0, column=1, sticky="ew", padx=8, pady=10)
            name_e.insert(0, old_name)
            if existing:
                name_e.configure(state="disabled")
            ttk.Label(dlg, text="Key 值：").grid(row=1, column=0, sticky="w", padx=14, pady=10)
            val_e = ttk.Entry(dlg, width=38, show="•")
            val_e.grid(row=1, column=1, sticky="ew", padx=8, pady=10)
            val_e.insert(0, keys.get(old_name, ""))
            dlg.columnconfigure(1, weight=1)

            def save_one() -> None:
                if not self._guard_external_change(dialog_state, dlg):
                    return
                new_name = name_e.get().strip()
                new_value = val_e.get().strip()
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", new_name):
                    messagebox.showerror("无效变量名", "变量名只能含字母、数字、下划线，且不以数字开头。",
                                         parent=dlg)
                    return
                new_keys = dict(keys)
                if existing:
                    new_keys[old_name] = new_value
                else:
                    if new_name in new_keys:
                        messagebox.showerror("重复", f"变量名已存在：{new_name}", parent=dlg)
                        return
                    new_keys[new_name] = new_value
                try:
                    STORE.set_keys(new_keys)
                except ConfigError as exc:
                    messagebox.showerror("保存失败", str(exc), parent=dlg)
                    return
                dlg.destroy()
                fill()
                self._after_config_change(f"Key 已保存：{new_name}", win)

            ttk.Button(dlg, text="保存", command=save_one).grid(row=2, column=1, sticky="e", padx=8, pady=14)
            ttk.Button(dlg, text="取消", command=dlg.destroy).grid(row=2, column=0, sticky="e", padx=14, pady=14)

        def delete_one() -> None:
            if not self._guard_external_change(dialog_state, win):
                return
            idx = self._selected_index(tree)
            if idx is None:
                messagebox.showwarning("删除 Key", "请先选中一行。", parent=win)
                return
            name = list(all_keys)[idx]
            try:
                data = STORE.load()
            except ConfigError as exc:
                messagebox.showerror("读取失败", str(exc), parent=win)
                return
            refs = STORE.key_ref_count(data, name)
            tip = f"确定删除 Key：{name}？"
            if refs:
                tip += f"\n\n该 Key 被 {refs} 处模型引用，删除后将同时移除引用它的模型配置。"
            if not messagebox.askyesno("删除 Key", tip, parent=win):
                return
            new_keys = STORE.keys()
            new_keys.pop(name, None)
            try:
                STORE.set_keys(new_keys)
                if refs:
                    STORE.remove_key_refs(data, name)
                    STORE.save(data)
            except ConfigError as exc:
                messagebox.showerror("删除失败", str(exc), parent=win)
                return
            fill()
            self._after_config_change(f"已删除 Key：{name}", win)

        fill()
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=14, pady=10)
        ttk.Button(bar, text="添加", command=lambda: edit_one(False)).pack(side="left")
        ttk.Button(bar, text="修改", command=lambda: edit_one(True)).pack(side="left", padx=6)
        ttk.Button(bar, text="删除", command=delete_one).pack(side="left")
        ttk.Button(bar, text="刷新", command=fill).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

    # ---------------- 模型增删改 ---------------- #
    def open_models_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("模型管理")
        win.geometry("900x480")
        win.transient(self.root)
        win.grab_set()
        dialog_state = STORE.file_state()

        ttk.Label(win, text=f"配置文件：{CONFIG_PATH}　（注释会保留，改动自动备份 .bak）",
                  foreground="#555555").pack(anchor="w", padx=14, pady=(12, 4))

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=14, pady=6)
        cols = ("name", "model", "base", "key")
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=13)
        for col, text, width in zip(cols, ("模型名称", "后端 Model", "API Base", "API Key 引用"),
                                    (250, 250, 250, 200)):
            tree.heading(col, text=text)
            tree.column(col, width=width, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def fill() -> None:
            tree.delete(*tree.get_children())
            try:
                data = STORE.load()
            except ConfigError:
                return
            for m in STORE.models(data):
                info = STORE.model_info(m)
                tree.insert("", "end", values=(info["model_name"], info["model"],
                                               info["api_base"], info["api_key"]))

        self._open_dialogs.append((win, fill))
        win.protocol("WM_DELETE_WINDOW", lambda: win.destroy())

        def edit_one(existing: bool) -> None:
            idx = self._selected_index(tree)
            if existing and idx is None:
                messagebox.showwarning("编辑模型", "请先选中一行。", parent=win)
                return
            try:
                data = STORE.load()
            except ConfigError as exc:
                messagebox.showerror("读取失败", str(exc), parent=win)
                return
            models = STORE.models(data)
            info = STORE.model_info(models[idx]) if existing else {
                "model_name": "", "model": "openai/", "api_base": "", "api_key": ""
            }
            dlg = tk.Toplevel(win)
            dlg.title("编辑模型" if existing else "添加模型")
            dlg.geometry("620x350")
            dlg.transient(win)
            dlg.grab_set()
            labels = ("模型名称 (model_name)", "后端 Model (如 openai/xxx)", "API Base", "API Key (os.environ/XXX)")
            fields: list[tk.Entry] = []
            for r, (label, key) in enumerate(zip(labels, ("model_name", "model", "api_base", "api_key"))):
                ttk.Label(dlg, text=label).grid(row=r, column=0, sticky="w", padx=14, pady=9)
                e = ttk.Entry(dlg, width=52)
                e.grid(row=r, column=1, sticky="ew", padx=8, pady=9)
                e.insert(0, info[key])
                fields.append(e)
            dlg.columnconfigure(1, weight=1)

            def pick_key() -> None:
                names = list(STORE.keys())
                if not names:
                    messagebox.showwarning("选择 Key", "当前没有可用的 Key。", parent=dlg)
                    return
                pick = tk.Toplevel(dlg)
                pick.title("选择 Key")
                pick.geometry("300x300")
                pick.transient(dlg)
                lb = tk.Listbox(pick)
                lb.pack(fill="both", expand=True, padx=10, pady=10)
                for n in names:
                    lb.insert("end", n)
                def choose():
                    sel = lb.curselection()
                    if sel:
                        fields[3].delete(0, "end")
                        fields[3].insert(0, f"os.environ/{lb.get(sel[0])}")
                    pick.destroy()
                ttk.Button(pick, text="使用选中项", command=choose).pack(pady=(0, 10))

            ttk.Button(dlg, text="从 Key 列表选择", command=pick_key).grid(
                row=4, column=1, sticky="w", padx=8, pady=4
            )

            def save_one() -> None:
                if not self._guard_external_change(dialog_state, dlg):
                    return
                new_info = {
                    "model_name": fields[0].get().strip(),
                    "model": fields[1].get().strip(),
                    "api_base": fields[2].get().strip(),
                    "api_key": fields[3].get().strip(),
                }
                try:
                    if existing:
                        STORE.update_model(data, idx, new_info)
                    else:
                        STORE.add_model(data, new_info)
                    STORE.save(data)
                except ConfigError as exc:
                    messagebox.showerror("保存失败", str(exc), parent=dlg)
                    return
                dlg.destroy()
                fill()
                self._after_config_change(f"模型已保存：{new_info['model_name']}", win)

            ttk.Button(dlg, text="保存", command=save_one).grid(row=5, column=1, sticky="e", padx=8, pady=14)
            ttk.Button(dlg, text="取消", command=dlg.destroy).grid(row=5, column=0, sticky="e", padx=14, pady=14)

        def delete_one() -> None:
            if not self._guard_external_change(dialog_state, win):
                return
            idx = self._selected_index(tree)
            if idx is None:
                messagebox.showwarning("删除模型", "请先选中一行。", parent=win)
                return
            try:
                data = STORE.load()
            except ConfigError as exc:
                messagebox.showerror("读取失败", str(exc), parent=win)
                return
            name = STORE.model_info(STORE.models(data)[idx])["model_name"]
            if not messagebox.askyesno(
                "删除模型",
                f"确定删除模型：{name}？\n\n该模型在 Fallbacks 中的引用也会一并清理。",
                parent=win,
            ):
                return
            try:
                STORE.delete_model(data, idx)
                STORE.save(data)
            except ConfigError as exc:
                messagebox.showerror("删除失败", str(exc), parent=win)
                return
            fill()
            self._after_config_change(f"已删除模型：{name}", win)

        fill()
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=14, pady=10)
        ttk.Button(bar, text="添加", command=lambda: edit_one(False)).pack(side="left")
        ttk.Button(bar, text="编辑", command=lambda: edit_one(True)).pack(side="left", padx=6)
        ttk.Button(bar, text="删除", command=delete_one).pack(side="left")
        ttk.Button(bar, text="刷新", command=fill).pack(side="left", padx=6)
        ttk.Button(bar, text="编辑 YAML", command=self.edit_config).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

    # ---------------- Fallback 增删改 ---------------- #
    def open_fallbacks_dialog(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("Fallback 管理")
        win.geometry("820x460")
        win.transient(self.root)
        win.grab_set()
        dialog_state = STORE.file_state()

        ttk.Label(win, text="设置主模型失败时的备选链路顺序；改动立即写回 YAML（自动备份 .bak）。",
                  foreground="#555555", wraplength=780, justify="left").pack(
            anchor="w", padx=14, pady=(12, 4)
        )

        frame = ttk.Frame(win)
        frame.pack(fill="both", expand=True, padx=14, pady=6)
        tree = ttk.Treeview(frame, columns=("primary", "alts"), show="headings", height=12)
        tree.heading("primary", text="主模型")
        tree.heading("alts", text="备选模型（按优先级）")
        tree.column("primary", width=300, anchor="w")
        tree.column("alts", width=460, anchor="w")
        sb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def entries_now():
            try:
                return STORE.fallback_entries(STORE.load())
            except ConfigError:
                return []

        def fill() -> None:
            tree.delete(*tree.get_children())
            for primary, alts in entries_now():
                tree.insert("", "end", values=(primary, " → ".join(alts) if alts else "（无）"))

        self._open_dialogs.append((win, fill))
        win.protocol("WM_DELETE_WINDOW", lambda: win.destroy())

        def edit_one(existing: bool) -> None:
            idx = self._selected_index(tree)
            if existing and idx is None:
                messagebox.showwarning("编辑 Fallback", "请先选中一行。", parent=win)
                return
            entries = entries_now()
            try:
                model_names = [STORE.model_info(m)["model_name"]
                               for m in STORE.models(STORE.load())]
            except ConfigError as exc:
                messagebox.showerror("读取失败", str(exc), parent=win)
                return
            old_primary = entries[idx][0] if existing else ""
            old_alts = entries[idx][1] if existing else []

            dlg = tk.Toplevel(win)
            dlg.title("编辑 Fallback" if existing else "添加 Fallback")
            dlg.geometry("520x460")
            dlg.transient(win)
            dlg.grab_set()
            ttk.Label(dlg, text="主模型：").pack(anchor="w", padx=14, pady=(14, 4))
            primary_cb = ttk.Combobox(dlg, values=model_names, state="readonly", width=48)
            primary_cb.set(old_primary if old_primary in model_names else (model_names[0] if model_names else ""))
            primary_cb.pack(padx=14, fill="x")
            ttk.Label(dlg, text="备选模型（可多选，顺序按上方列表）：").pack(
                anchor="w", padx=14, pady=(14, 4))
            lb = tk.Listbox(dlg, selectmode="multiple", height=13)
            for name in model_names:
                lb.insert("end", name)
            for i, name in enumerate(model_names):
                if name in old_alts:
                    lb.selection_set(i)
            lb.pack(fill="both", expand=True, padx=14, pady=6)

            def save_one() -> None:
                if not self._guard_external_change(dialog_state, dlg):
                    return
                primary = primary_cb.get().strip()
                if not primary:
                    messagebox.showerror("缺少主模型", "请先在模型管理中创建模型。", parent=dlg)
                    return
                alts = [lb.get(i) for i in lb.curselection() if lb.get(i) != primary]
                if existing:
                    entries[idx] = (primary, alts)
                else:
                    if any(p == primary for p, _ in entries):
                        messagebox.showerror("重复", f"已存在主模型 {primary} 的 Fallback 规则。",
                                             parent=dlg)
                        return
                    entries.append((primary, alts))
                try:
                    data = STORE.load()
                    STORE.set_fallbacks(data, entries)
                    STORE.save(data)
                except ConfigError as exc:
                    messagebox.showerror("保存失败", str(exc), parent=dlg)
                    return
                dlg.destroy()
                fill()
                self._after_config_change(f"Fallback 已保存：{primary}", win)

            bar = ttk.Frame(dlg)
            bar.pack(fill="x", padx=14, pady=12)
            ttk.Button(bar, text="保存", command=save_one).pack(side="right")
            ttk.Button(bar, text="取消", command=dlg.destroy).pack(side="right", padx=6)

        def delete_one() -> None:
            if not self._guard_external_change(dialog_state, win):
                return
            idx = self._selected_index(tree)
            if idx is None:
                messagebox.showwarning("删除 Fallback", "请先选中一行。", parent=win)
                return
            entries = entries_now()
            primary = entries[idx][0]
            if not messagebox.askyesno("删除 Fallback", f"确定删除 {primary} 的备选链路？", parent=win):
                return
            entries.pop(idx)
            try:
                data = STORE.load()
                STORE.set_fallbacks(data, entries)
                STORE.save(data)
            except ConfigError as exc:
                messagebox.showerror("删除失败", str(exc), parent=win)
                return
            fill()
            self._after_config_change(f"已删除 Fallback：{primary}", win)

        fill()
        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=14, pady=10)
        ttk.Button(bar, text="添加", command=lambda: edit_one(False)).pack(side="left")
        ttk.Button(bar, text="编辑", command=lambda: edit_one(True)).pack(side="left", padx=6)
        ttk.Button(bar, text="删除", command=delete_one).pack(side="left")
        ttk.Button(bar, text="刷新", command=fill).pack(side="left", padx=6)
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")

    def run(self) -> None:
        try:
            self.root.mainloop()
        finally:
            if self.icon is not None:
                self.icon.stop()


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def acquire_single_instance() -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", SINGLE_INSTANCE_PORT))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def main() -> None:
    lock = acquire_single_instance()
    if lock is None:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            0, f"{APP_TITLE} 已在运行，请查看系统托盘。", APP_TITLE, 0x40
        )
        return

    start_hidden = "--autostart" in sys.argv
    app = TrayApp(start_hidden=start_hidden)
    import atexit

    atexit.register(app.shutdown_service)
    app.run()


if __name__ == "__main__":
    main()
