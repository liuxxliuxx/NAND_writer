#!/usr/bin/env python3
"""UTF-8 GUI for the fixed-address NAND boot application builder."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk


PROJECT_DIR = Path(__file__).resolve().parent
COMPILER_DIR = PROJECT_DIR / "compiler"
BACKEND = COMPILER_DIR / "build_app.py"
SETTINGS_FILE = COMPILER_DIR / "settings.json"
DEFAULT_TOOLCHAIN_DIR = (
    r"C:\Users\liuxx\Downloads"
    r"\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin"
)


class CompilerGui(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("LoongArch32 NAND 启动程序编译器")
        self.geometry("980x720")
        self.minsize(840, 620)
        self.worker: threading.Thread | None = None
        self.toolchain_var = tk.StringVar(value=DEFAULT_TOOLCHAIN_DIR)
        self.output_var = tk.StringVar(value=str(COMPILER_DIR / "build"))
        self.app_name_var = tk.StringVar(value="app")
        self.opt_var = tk.StringVar(value="-O0")
        self.status_var = tk.StringVar(value="就绪")
        self._build_layout()
        self._load_settings()
        if self.sources_list.size() == 0:
            example = COMPILER_DIR / "examples" / "hello.c"
            if example.exists():
                self.sources_list.insert(tk.END, str(example))

    def _build_layout(self) -> None:
        root = ttk.Frame(self, padding=12)
        root.pack(fill=tk.BOTH, expand=True)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(6, weight=1)

        ttk.Label(root, text="工具链目录").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(root, textvariable=self.toolchain_var).grid(row=0, column=1, sticky=tk.EW, padx=8)
        ttk.Button(root, text="选择", command=self._browse_toolchain).grid(row=0, column=2)

        ttk.Label(root, text="输出目录").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(root, textvariable=self.output_var).grid(row=1, column=1, sticky=tk.EW, padx=8)
        ttk.Button(root, text="选择", command=self._browse_output).grid(row=1, column=2)

        ttk.Label(root, text="程序设置").grid(row=2, column=0, sticky=tk.W, pady=4)
        settings = ttk.Frame(root)
        settings.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=8)
        ttk.Label(settings, text="名称").pack(side=tk.LEFT)
        ttk.Entry(settings, textvariable=self.app_name_var, width=20).pack(side=tk.LEFT, padx=(4, 18))
        ttk.Label(settings, text="优化").pack(side=tk.LEFT)
        ttk.Combobox(settings, textvariable=self.opt_var, values=["-O0", "-O1", "-O2", "-Os"], state="readonly", width=7).pack(side=tk.LEFT, padx=4)

        ttk.Label(root, text="固定内存布局").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Label(
            root,
            text="加载地址/入口 0x1c000000    栈顶 0x1cfff000    NAND 64 页（1 页头部 + 最多 63 页程序）",
        ).grid(row=3, column=1, columnspan=2, sticky=tk.W, padx=8)

        ttk.Label(root, text="源文件").grid(row=4, column=0, sticky=tk.NW, pady=4)
        source_frame = ttk.Frame(root)
        source_frame.grid(row=4, column=1, columnspan=2, sticky=tk.NSEW, padx=8)
        source_frame.columnconfigure(0, weight=1)
        self.sources_list = tk.Listbox(source_frame, height=6, selectmode=tk.EXTENDED)
        self.sources_list.grid(row=0, column=0, rowspan=3, sticky=tk.NSEW)
        ttk.Button(source_frame, text="添加", command=self._add_sources).grid(row=0, column=1, padx=(8, 0), sticky=tk.EW)
        ttk.Button(source_frame, text="删除", command=self._remove_sources).grid(row=1, column=1, padx=(8, 0), sticky=tk.EW)
        ttk.Button(source_frame, text="清空", command=lambda: self.sources_list.delete(0, tk.END)).grid(row=2, column=1, padx=(8, 0), sticky=tk.EW)

        actions = ttk.Frame(root)
        actions.grid(row=5, column=0, columnspan=3, sticky=tk.EW, pady=(12, 8))
        self.buttons: list[ttk.Button] = []
        for label, action in [
            ("仅编译和检查", "build"),
            ("一键编译、检查并更新 ROM", "all"),
        ]:
            button = ttk.Button(actions, text=label, command=lambda item=action: self._run_action(item))
            button.pack(side=tk.LEFT, padx=(0, 8))
            self.buttons.append(button)
        ttk.Label(actions, textvariable=self.status_var).pack(side=tk.RIGHT)

        self.log = scrolledtext.ScrolledText(root, wrap=tk.WORD, height=18, font=("Consolas", 10))
        self.log.grid(row=6, column=0, columnspan=3, sticky=tk.NSEW)

    def _browse_toolchain(self) -> None:
        value = filedialog.askdirectory(initialdir=self.toolchain_var.get() or None)
        if value: self.toolchain_var.set(value)

    def _browse_output(self) -> None:
        value = filedialog.askdirectory(initialdir=self.output_var.get() or None)
        if value: self.output_var.set(value)

    def _add_sources(self) -> None:
        for value in filedialog.askopenfilenames(filetypes=[("C source", "*.c"), ("All files", "*.*")]):
            if value not in self.sources_list.get(0, tk.END): self.sources_list.insert(tk.END, value)

    def _remove_sources(self) -> None:
        for index in reversed(self.sources_list.curselection()): self.sources_list.delete(index)

    def _settings(self) -> dict[str, object]:
        return {
            "toolchain_dir": self.toolchain_var.get(), "output_dir": self.output_var.get(),
            "app_name": self.app_name_var.get(), "opt": self.opt_var.get(),
            "sources": list(self.sources_list.get(0, tk.END)),
        }

    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.toolchain_var.set(str(data.get("toolchain_dir", self.toolchain_var.get())))
        self.output_var.set(str(data.get("output_dir", self.output_var.get())))
        self.app_name_var.set(str(data.get("app_name", self.app_name_var.get())))
        self.opt_var.set(str(data.get("opt", self.opt_var.get())))
        for source in data.get("sources", []):
            if Path(source).exists(): self.sources_list.insert(tk.END, source)

    def _save_settings(self) -> None:
        SETTINGS_FILE.write_text(json.dumps(self._settings(), ensure_ascii=False, indent=2), encoding="utf-8")

    def _command(self, action: str) -> list[str]:
        cmd = [sys.executable, str(BACKEND), action, "--toolchain-dir", self.toolchain_var.get(),
               "--output-dir", self.output_var.get(), "--app-name", self.app_name_var.get(),
               "--opt", self.opt_var.get()]
        if action in ("build", "all"):
            sources = list(self.sources_list.get(0, tk.END))
            if not sources: raise ValueError("请至少选择一个 C 源文件")
            for source in sources: cmd.extend(["--source", source])
        return cmd

    def _run_action(self, action: str) -> None:
        if self.worker and self.worker.is_alive(): return
        try:
            cmd = self._command(action)
            self._save_settings()
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法开始", str(exc)); return
        self.log.delete("1.0", tk.END)
        self.status_var.set("运行中")
        for button in self.buttons: button.configure(state=tk.DISABLED)
        self.worker = threading.Thread(target=self._worker, args=(cmd,), daemon=True)
        self.worker.start()

    def _worker(self, cmd: list[str]) -> None:
        try:
            process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, encoding="utf-8", errors="replace")
            assert process.stdout is not None
            for line in process.stdout: self.after(0, self._append_log, line)
            code = process.wait()
        except OSError as exc:
            self.after(0, self._append_log, f"ERROR: {exc}\n"); code = -1
        self.after(0, self._finish, code)

    def _append_log(self, text: str) -> None:
        self.log.insert(tk.END, text); self.log.see(tk.END)

    def _finish(self, code: int) -> None:
        for button in self.buttons: button.configure(state=tk.NORMAL)
        self.status_var.set("成功" if code == 0 else "失败")
        if code: messagebox.showerror("构建失败", "请查看下方日志；失败时不会更新 payload_rom.v。")


if __name__ == "__main__":
    CompilerGui().mainloop()
