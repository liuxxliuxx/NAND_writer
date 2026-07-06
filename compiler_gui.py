#!/usr/bin/env python3
# -*- coding: utf-8 -*-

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
        self.title("LoongArch C 编译 + NAND Payload 工具")
        self.geometry("980x700")
        self.minsize(860, 620)
        self.worker: threading.Thread | None = None

        self.toolchain_var = tk.StringVar(value=DEFAULT_TOOLCHAIN_DIR)
        self.output_var = tk.StringVar(value=str(COMPILER_DIR / "build"))
        self.app_name_var = tk.StringVar(value="app")
        self.load_addr_var = tk.StringVar(value="0x80000000")
        self.entry_addr_var = tk.StringVar(value="0x80000000")
        self.stack_top_var = tk.StringVar(value="0x81000000")
        self.max_pages_var = tk.StringVar(value="64")
        self.opt_var = tk.StringVar(value="-O2")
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
        root.rowconfigure(7, weight=1)

        ttk.Label(root, text="工具链目录").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(root, textvariable=self.toolchain_var).grid(row=0, column=1, sticky=tk.EW, padx=8)
        ttk.Button(root, text="选择", command=self._browse_toolchain).grid(row=0, column=2, sticky=tk.EW)

        ttk.Label(root, text="输出目录").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(root, textvariable=self.output_var).grid(row=1, column=1, sticky=tk.EW, padx=8)
        ttk.Button(root, text="选择", command=self._browse_output).grid(row=1, column=2, sticky=tk.EW)

        ttk.Label(root, text="程序名").grid(row=2, column=0, sticky=tk.W, pady=4)
        name_row = ttk.Frame(root)
        name_row.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=8)
        for index in range(8):
            name_row.columnconfigure(index, weight=1)
        ttk.Entry(name_row, textvariable=self.app_name_var, width=16).grid(row=0, column=0, sticky=tk.EW)
        ttk.Label(name_row, text="优化").grid(row=0, column=1, sticky=tk.E, padx=(12, 4))
        ttk.Combobox(name_row, textvariable=self.opt_var, values=["-O0", "-O1", "-O2", "-Os"], width=8).grid(row=0, column=2, sticky=tk.W)
        ttk.Label(name_row, text="最大页数").grid(row=0, column=3, sticky=tk.E, padx=(12, 4))
        ttk.Entry(name_row, textvariable=self.max_pages_var, width=8).grid(row=0, column=4, sticky=tk.W)

        addr_row = ttk.Frame(root)
        addr_row.grid(row=3, column=1, columnspan=2, sticky=tk.EW, padx=8, pady=4)
        for index in range(6):
            addr_row.columnconfigure(index, weight=1)
        ttk.Label(root, text="地址").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Label(addr_row, text="load").grid(row=0, column=0, sticky=tk.E, padx=(0, 4))
        ttk.Entry(addr_row, textvariable=self.load_addr_var, width=14).grid(row=0, column=1, sticky=tk.W)
        ttk.Label(addr_row, text="entry").grid(row=0, column=2, sticky=tk.E, padx=(12, 4))
        ttk.Entry(addr_row, textvariable=self.entry_addr_var, width=14).grid(row=0, column=3, sticky=tk.W)
        ttk.Label(addr_row, text="stack").grid(row=0, column=4, sticky=tk.E, padx=(12, 4))
        ttk.Entry(addr_row, textvariable=self.stack_top_var, width=14).grid(row=0, column=5, sticky=tk.W)

        ttk.Label(root, text="源文件").grid(row=4, column=0, sticky=tk.NW, pady=4)
        source_frame = ttk.Frame(root)
        source_frame.grid(row=4, column=1, columnspan=2, sticky=tk.NSEW, padx=8)
        source_frame.columnconfigure(0, weight=1)
        self.sources_list = tk.Listbox(source_frame, height=5, selectmode=tk.EXTENDED)
        self.sources_list.grid(row=0, column=0, rowspan=4, sticky=tk.NSEW)
        source_scroll = ttk.Scrollbar(source_frame, orient=tk.VERTICAL, command=self.sources_list.yview)
        source_scroll.grid(row=0, column=1, rowspan=4, sticky=tk.NS)
        self.sources_list.configure(yscrollcommand=source_scroll.set)
        ttk.Button(source_frame, text="添加", command=self._add_sources).grid(row=0, column=2, sticky=tk.EW, padx=(8, 0), pady=(0, 4))
        ttk.Button(source_frame, text="删除", command=self._remove_sources).grid(row=1, column=2, sticky=tk.EW, padx=(8, 0), pady=4)
        ttk.Button(source_frame, text="清空", command=self._clear_sources).grid(row=2, column=2, sticky=tk.EW, padx=(8, 0), pady=4)

        actions = ttk.Frame(root)
        actions.grid(row=5, column=0, columnspan=3, sticky=tk.EW, pady=(12, 8))
        actions.columnconfigure(4, weight=1)
        self.buttons: list[ttk.Button] = []
        for text, action in [
            ("编译", "build"),
            ("生成 NAND Payload", "pack"),
            ("更新 payload_rom.v", "update-rom"),
            ("一键编译并更新 ROM", "all"),
        ]:
            button = ttk.Button(actions, text=text, command=lambda a=action: self._run_action(a))
            button.pack(side=tk.LEFT, padx=(0, 8))
            self.buttons.append(button)
        ttk.Label(actions, textvariable=self.status_var).pack(side=tk.RIGHT)

        ttk.Label(root, text="日志").grid(row=6, column=0, sticky=tk.W, pady=4)
        self.log = scrolledtext.ScrolledText(root, height=18, wrap=tk.WORD)
        self.log.grid(row=7, column=0, columnspan=3, sticky=tk.NSEW)

    def _load_settings(self) -> None:
        if not SETTINGS_FILE.exists():
            return
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self.toolchain_var.set(data.get("toolchain_dir", self.toolchain_var.get()))
        self.output_var.set(data.get("output_dir", self.output_var.get()))
        self.app_name_var.set(data.get("app_name", self.app_name_var.get()))
        self.load_addr_var.set(data.get("load_address", self.load_addr_var.get()))
        self.entry_addr_var.set(data.get("entry_address", self.entry_addr_var.get()))
        self.stack_top_var.set(data.get("stack_top", self.stack_top_var.get()))
        self.max_pages_var.set(str(data.get("max_pages", self.max_pages_var.get())))
        self.opt_var.set(data.get("opt", self.opt_var.get()))
        for src in data.get("sources", []):
            self.sources_list.insert(tk.END, src)

    def _save_settings(self) -> None:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "toolchain_dir": self.toolchain_var.get(),
            "output_dir": self.output_var.get(),
            "app_name": self.app_name_var.get(),
            "load_address": self.load_addr_var.get(),
            "entry_address": self.entry_addr_var.get(),
            "stack_top": self.stack_top_var.get(),
            "max_pages": self.max_pages_var.get(),
            "opt": self.opt_var.get(),
            "sources": self._sources(),
        }
        SETTINGS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def _browse_toolchain(self) -> None:
        path = filedialog.askdirectory(title="选择 LoongArch 工具链 bin 目录")
        if path:
            self.toolchain_var.set(path)

    def _browse_output(self) -> None:
        path = filedialog.askdirectory(title="选择输出目录")
        if path:
            self.output_var.set(path)

    def _add_sources(self) -> None:
        files = filedialog.askopenfilenames(
            title="选择 C/ASM 源文件",
            filetypes=[
                ("C/ASM sources", "*.c *.S *.s"),
                ("C sources", "*.c"),
                ("Assembly sources", "*.S *.s"),
                ("All files", "*.*"),
            ],
        )
        for file in files:
            if file not in self._sources():
                self.sources_list.insert(tk.END, file)

    def _remove_sources(self) -> None:
        for index in reversed(self.sources_list.curselection()):
            self.sources_list.delete(index)

    def _clear_sources(self) -> None:
        self.sources_list.delete(0, tk.END)

    def _sources(self) -> list[str]:
        return [self.sources_list.get(i) for i in range(self.sources_list.size())]

    def _append_log(self, text: str) -> None:
        self.log.insert(tk.END, text)
        self.log.see(tk.END)

    def _set_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        for button in self.buttons:
            button.configure(state=state)
        self.status_var.set("运行中..." if busy else "就绪")

    def _build_command(self, action: str) -> list[str]:
        cmd = [
            sys.executable,
            str(BACKEND),
            action,
            "--toolchain-dir",
            self.toolchain_var.get(),
            "--output-dir",
            self.output_var.get(),
            "--app-name",
            self.app_name_var.get(),
            "--load-address",
            self.load_addr_var.get(),
            "--entry-address",
            self.entry_addr_var.get(),
            "--stack-top",
            self.stack_top_var.get(),
            "--max-pages",
            self.max_pages_var.get(),
            f"--opt={self.opt_var.get()}",
        ]
        for src in self._sources():
            cmd.extend(["--source", src])
        return cmd

    def _run_action(self, action: str) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("正在运行", "已有任务在运行，请等它结束。")
            return
        if action in {"build", "all"} and not self._sources():
            messagebox.showerror("缺少源文件", "请先添加至少一个 .c 或 .S 源文件。")
            return
        try:
            int(self.max_pages_var.get(), 0)
            int(self.load_addr_var.get(), 0)
            int(self.entry_addr_var.get(), 0)
            int(self.stack_top_var.get(), 0)
        except ValueError as exc:
            messagebox.showerror("参数错误", f"地址或页数格式不正确：{exc}")
            return

        self._save_settings()
        cmd = self._build_command(action)
        self.log.delete("1.0", tk.END)
        self._append_log(" ".join(cmd) + "\n")
        self._set_busy(True)
        self.worker = threading.Thread(target=self._run_subprocess, args=(cmd,), daemon=True)
        self.worker.start()

    def _run_subprocess(self, cmd: list[str]) -> None:
        code = 1
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                self.after(0, self._append_log, line.replace("\x00", ""))
            code = proc.wait()
        except OSError as exc:
            self.after(0, self._append_log, f"ERROR: {exc}\n")
        finally:
            self.after(0, self._finish_run, code)

    def _finish_run(self, code: int) -> None:
        self._set_busy(False)
        if code == 0:
            self.status_var.set("完成")
            self._append_log("\nDONE\n")
        else:
            self.status_var.set("失败")
            self._append_log(f"\nFAILED exit_code={code}\n")


if __name__ == "__main__":
    app = CompilerGui()
    app.mainloop()
