#!/usr/bin/env python3
"""Tk editor and build front-end for the NAND boot application toolchain."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import json
import os
from pathlib import Path
import queue
import re
import signal
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any, Callable, Iterable


PROJECT_DIR = Path(__file__).resolve().parent
COMPILER_DIR = PROJECT_DIR / "compiler"
BACKEND = COMPILER_DIR / "build_app.py"
SETTINGS_FILE = COMPILER_DIR / "settings.json"
CRT0_FILE = COMPILER_DIR / "sdk" / "crt0.S"
DEFAULT_TOOLCHAIN_DIR = (
    r"C:\Users\liuxx\Downloads"
    r"\loongson-gnu-toolchain-8.3-x86_64-loongarch32r-linux-gnusf-v2.0\bin"
)
SOURCE_TYPES = (
    ("支持的源文件", "*.c *.h *.cpp *.cc *.cxx *.hpp *.s *.S *.asm *.txt"),
    ("C/C++", "*.c *.h *.cpp *.cc *.cxx *.hpp"),
    ("LoongArch 汇编", "*.s *.S *.asm"),
    ("文本", "*.txt"),
    ("所有文件", "*.*"),
)
ADDITIONAL_SOURCE_TYPES = (
    ("可编译源文件", "*.c *.cpp *.cc *.cxx *.s *.S *.asm"),
    ("所有文件", "*.*"),
)

if str(COMPILER_DIR) not in sys.path:
    sys.path.insert(0, str(COMPILER_DIR))

try:
    import editor_support
except ImportError:  # A clear import error is shown when the GUI is launched.
    editor_support = None  # type: ignore[assignment]


@dataclass
class DocumentState:
    text: str = ""
    path: Path | None = None
    encoding: str = "utf-8"
    dirty: bool = False
    language: str = "c"
    advanced: bool = False


def _normalize_legacy_assembly_markers(text: str) -> tuple[str, bool]:
    """Upgrade the short-lived ``#`` marker spelling without changing lines."""

    if editor_support is None:
        return text, False
    result = text.replace("\r\n", "\n").replace("\r", "\n")
    for name in (
        "STARTUP_BEGIN_MARKER", "STARTUP_END_MARKER",
        "MAIN_BEGIN_MARKER", "MAIN_END_MARKER",
    ):
        current = str(getattr(editor_support, name, ""))
        if current.startswith("//"):
            result = result.replace("#" + current[2:], current)
    return result, result != text


def _prepare_saved_assembly_document(
    text: str,
    path: Path,
    encoding: str,
    advanced_hint: bool | None,
) -> DocumentState:
    """Restore a saved assembly buffer without losing advanced startup edits."""

    if editor_support is None:
        raise RuntimeError("editor_support is unavailable")
    normalized, marker_migrated = _normalize_legacy_assembly_markers(text)
    resolved = path.resolve()

    if advanced_hint is True:
        return DocumentState(
            text=normalized, path=resolved, encoding=encoding,
            dirty=marker_migrated, language="asm", advanced=True,
        )

    parts = editor_support.split_assembly_source(normalized)
    if advanced_hint is False:
        standardized = editor_support.reset_standard_startup(normalized, CRT0_FILE)
        return DocumentState(
            text=str(standardized), path=resolved, encoding=encoding,
            dirty=(str(standardized) != text), language="asm", advanced=False,
        )

    # Legacy settings had no explicit mode bit.  A protected document is only
    # standard when its visible startup still equals the canonical crt0.S.
    if parts.protected:
        canonical = editor_support.load_canonical_startup(CRT0_FILE).strip()
        if parts.startup.strip() == canonical:
            return DocumentState(
                text=normalized, path=resolved, encoding=encoding,
                dirty=marker_migrated, language="asm", advanced=False,
            )
        return DocumentState(
            text=normalized, path=resolved, encoding=encoding,
            dirty=marker_migrated, language="asm", advanced=True,
        )

    imported = editor_support.prepare_imported_assembly(normalized, CRT0_FILE)
    return DocumentState(
        text=str(imported.document), path=resolved, encoding=encoding,
        dirty=(marker_migrated or not imported.advanced),
        language="asm", advanced=bool(imported.advanced),
    )


def _path_key(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _source_path_key(value: str | Path) -> str:
    text = str(value).strip().strip('"').replace("\\", "/")
    match = re.match(r"^/mnt/([A-Za-z])/(.*)$", text)
    if match:
        text = f"{match.group(1)}:/{match.group(2)}"
    elif not re.match(r"^[A-Za-z]:/", text) and not text.startswith("/"):
        text = str(Path(text).resolve()).replace("\\", "/")
    return os.path.normcase(text).rstrip("/")


def _backend_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    return environment


def _process_group_options() -> dict[str, Any]:
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
        startupinfo.wShowWindow = getattr(subprocess, "SW_HIDE", 0)
        return {"creationflags": flags, "startupinfo": startupinfo}
    return {"start_new_session": True}


def _attach_windows_job(process: subprocess.Popen[Any]) -> bool:
    """Put a child in a kill-on-close Job Object when Windows permits it."""

    if os.name != "nt":
        return False
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class BASIC_LIMITS(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class EXTENDED_LIMITS(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC_LIMITS),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    limits = EXTENDED_LIMITS()
    limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
    configured = kernel32.SetInformationJobObject(
        job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
    )
    assigned = configured and kernel32.AssignProcessToJobObject(
        job, wintypes.HANDLE(int(process._handle))  # type: ignore[attr-defined]
    )
    if not assigned:
        kernel32.CloseHandle(job)
        return False
    setattr(process, "_nand_writer_job", job)
    return True


def _close_windows_job(process: subprocess.Popen[Any]) -> bool:
    job = getattr(process, "_nand_writer_job", None)
    if not job:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    setattr(process, "_nand_writer_job", None)
    return bool(kernel32.CloseHandle(job))


def _terminate_process_tree(
    process: subprocess.Popen[Any] | None, timeout: float = 3.0
) -> None:
    """Terminate and reap one backend process and every descendant it owns."""

    if process is None:
        return
    if process.poll() is not None:
        _close_windows_job(process)
        try:
            process.wait(timeout=0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return
    if os.name == "nt" and _close_windows_job(process):
        pass
    elif os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                startupinfo=_process_group_options().get("startupinfo"),
            )
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            try:
                process.terminate()
            except OSError:
                pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=timeout, check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    startupinfo=_process_group_options().get("startupinfo"),
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _read_text_document(path: Path) -> tuple[str, str]:
    if editor_support is not None and hasattr(editor_support, "read_source"):
        document = editor_support.read_source(path)
        return str(document.text), str(getattr(document, "encoding", "utf-8"))
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise UnicodeError(f"无法识别文件编码: {path}")


def _write_text_document(path: Path, text: str, encoding: str) -> str:
    if editor_support is not None and hasattr(editor_support, "write_source"):
        try:
            result = editor_support.write_source(path, text, encoding=encoding)
        except TypeError:
            result = editor_support.write_source(path, text)
        return str(getattr(result, "encoding", encoding))
    normalized = "utf-8" if encoding.lower() == "utf-8-sig" else encoding
    path.write_text(text, encoding=normalized, newline="\n")
    return normalized


def _detect_language(path: Path, current: str = "c") -> str:
    if editor_support is not None and hasattr(editor_support, "detect_language"):
        return str(editor_support.detect_language(path, current=current))
    suffix = path.suffix.lower()
    if suffix in (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"):
        return "cpp"
    if suffix in (".s", ".asm") or path.suffix == ".S":
        return "asm"
    if suffix in (".c", ".h"):
        return "c"
    return current


class CodeEditor(ttk.Frame):
    """A small dependency-free source editor built on top of ``tk.Text``."""

    SYNTAX_COLORS = {
        "keyword": "#7c3aed",
        "type": "#0369a1",
        "number": "#b45309",
        "string": "#15803d",
        "char": "#15803d",
        "comment": "#64748b",
        "preprocessor": "#a21caf",
        "directive": "#a21caf",
        "instruction": "#1d4ed8",
        "mnemonic": "#1d4ed8",
        "register": "#be123c",
        "label": "#0f766e",
        "operator": "#334155",
    }

    def __init__(
        self,
        master: tk.Misc,
        *,
        language: str = "c",
        on_change: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.language = language
        self.on_change = on_change
        self._highlight_job: str | None = None
        self._suppress_modified = False
        self._readonly_ranges: tuple[tuple[int, int], ...] = ()

        self.rowconfigure(0, weight=1)
        self.columnconfigure(1, weight=1)
        self.line_numbers = tk.Canvas(
            self, width=52, highlightthickness=0, background="#f3f4f6"
        )
        self.line_numbers.grid(row=0, column=0, sticky=tk.NS)
        self.text = tk.Text(
            self,
            wrap=tk.NONE,
            undo=True,
            maxundo=-1,
            autoseparators=True,
            tabs=(32,),
            borderwidth=0,
            padx=8,
            pady=6,
            font=("Consolas", 11),
            insertwidth=2,
            selectbackground="#bfdbfe",
            selectforeground="#111827",
        )
        self.text.grid(row=0, column=1, sticky=tk.NSEW)
        self.vscroll = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._yview)
        self.vscroll.grid(row=0, column=2, sticky=tk.NS)
        self.hscroll = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=self.text.xview)
        self.hscroll.grid(row=1, column=1, sticky=tk.EW)
        self.text.configure(
            yscrollcommand=self._on_yscroll, xscrollcommand=self.hscroll.set
        )

        self.text.tag_configure("current_line", background="#f8fafc")
        self.text.tag_configure("readonly", background="#f1f5f9")
        self.text.tag_configure("error_line", background="#fee2e2")
        for kind, color in self.SYNTAX_COLORS.items():
            self.text.tag_configure("syntax_" + kind, foreground=color)

        self.text.bind("<<Modified>>", self._on_modified, add=True)
        self.text.bind("<KeyPress>", self._on_keypress, add=True)
        self.text.bind("<<Paste>>", self._on_paste, add=True)
        self.text.bind("<<Cut>>", self._on_cut, add=True)
        self.text.bind("<ButtonRelease-1>", self._cursor_changed, add=True)
        self.text.bind("<KeyRelease>", self._cursor_changed, add=True)
        self.text.bind("<Configure>", lambda _event: self._redraw_line_numbers(), add=True)
        self.text.bind("<MouseWheel>", lambda _event: self.after_idle(self._redraw_line_numbers), add=True)
        self.text.bind("<FocusIn>", self._cursor_changed, add=True)
        self.text.edit_modified(False)
        self._update_current_line()

    def get_text(self) -> str:
        return self.text.get("1.0", "end-1c")

    def set_text(self, value: str) -> None:
        self._suppress_modified = True
        try:
            self.text.delete("1.0", tk.END)
            self.text.insert("1.0", value)
            self.text.edit_reset()
            self.text.edit_modified(False)
        finally:
            self._suppress_modified = False
        self.clear_error_lines()
        self._schedule_highlight(immediate=True)
        self.after_idle(self._redraw_line_numbers)
        self.after_idle(self._update_current_line)

    def set_language(self, language: str) -> None:
        self.language = language
        self._schedule_highlight(immediate=True)

    def focus_text(self) -> None:
        self.text.focus_set()

    def set_readonly_range(self, value: tuple[int, int] | None) -> None:
        self.set_readonly_ranges(() if value is None else (value,))

    def set_readonly_ranges(self, values: Iterable[tuple[int, int]]) -> None:
        ranges = tuple(
            (max(0, int(start)), max(0, int(end)))
            for start, end in values
            if int(end) > int(start)
        )
        self._readonly_ranges = ranges
        self.text.tag_remove("readonly", "1.0", tk.END)
        for start, end in ranges:
            self.text.tag_add(
                "readonly", self._offset_index(start), self._offset_index(end)
            )

    def set_error_lines(self, lines: Iterable[int]) -> None:
        self.clear_error_lines()
        total = int(self.text.index("end-1c").split(".")[0])
        for line in sorted({int(item) for item in lines if int(item) > 0}):
            if line <= total:
                self.text.tag_add("error_line", f"{line}.0", f"{line}.0 lineend+1c")
        self.text.tag_raise("error_line")

    def clear_error_lines(self) -> None:
        self.text.tag_remove("error_line", "1.0", tk.END)

    def goto_line(self, line: int) -> None:
        line = max(1, int(line))
        self.text.mark_set(tk.INSERT, f"{line}.0")
        self.text.see(f"{line}.0")
        self._update_current_line()

    def _offset_index(self, offset: int) -> str:
        return self.text.index(f"1.0+{max(0, int(offset))}c")

    def _index_offset(self, index: str) -> int:
        count = self.text.count("1.0", index, "chars")
        return int(count[0]) if count else 0

    def _selection_offsets(self) -> tuple[int, int] | None:
        try:
            return (
                self._index_offset(self.text.index(tk.SEL_FIRST)),
                self._index_offset(self.text.index(tk.SEL_LAST)),
            )
        except tk.TclError:
            return None

    def _replacement_allowed(self, start: int, end: int) -> bool:
        for protected_start, protected_end in self._readonly_ranges:
            if start == end:
                if protected_start <= start < protected_end:
                    return False
            elif start < protected_end and protected_start < end:
                return False
        return True

    def _insert_allowed(self) -> bool:
        selection = self._selection_offsets()
        if selection is not None:
            return self._replacement_allowed(*selection)
        offset = self._index_offset(tk.INSERT)
        return self._replacement_allowed(offset, offset)

    def _delete_allowed(self, backwards: bool) -> bool:
        selection = self._selection_offsets()
        if selection is not None:
            return self._replacement_allowed(*selection)
        offset = self._index_offset(tk.INSERT)
        start, end = (offset - 1, offset) if backwards else (offset, offset + 1)
        return start >= 0 and self._replacement_allowed(start, end)

    def _on_paste(self, _event: tk.Event[Any]) -> str | None:
        return None if self._insert_allowed() else "break"

    def _on_cut(self, _event: tk.Event[Any]) -> str | None:
        selection = self._selection_offsets()
        if selection is None:
            return "break"
        return None if self._replacement_allowed(*selection) else "break"

    def _on_keypress(self, event: tk.Event[Any]) -> str | None:
        control = bool(event.state & 0x4)
        alt = bool(event.state & 0x20000)
        if control or alt:
            if control and self._readonly_ranges and event.keysym in ("BackSpace", "Delete"):
                return "break"
            if control and event.keysym.lower() in ("v", "x"):
                return None
            return None

        if event.keysym == "Tab":
            return self._handle_tab(backwards=bool(event.state & 0x1))
        if event.keysym == "ISO_Left_Tab":
            return self._handle_tab(backwards=True)
        if event.keysym in ("Return", "KP_Enter"):
            if not self._insert_allowed():
                return "break"
            self._insert_newline()
            return "break"
        if event.keysym == "BackSpace":
            if not self._delete_allowed(backwards=True):
                return "break"
            if self._apply_pair_backspace():
                return "break"
            return None
        if event.keysym == "Delete":
            return None if self._delete_allowed(backwards=False) else "break"

        char = event.char
        if not char or ord(char) < 32:
            return None
        if not self._insert_allowed():
            return "break"
        pairs = {"(": ")", "[": "]", "{": "}", "'": "'", '"': '"'}
        if char in pairs or char in ")]}'\"":
            if self._apply_auto_pair(char):
                return "break"
        return None

    def _apply_auto_pair(self, typed: str) -> bool:
        if editor_support is None or not hasattr(editor_support, "apply_auto_pair"):
            return False
        selection = self._selection_offsets()
        cursor = self._index_offset(tk.INSERT)
        start, end = selection if selection is not None else (cursor, cursor)
        result = editor_support.apply_auto_pair(self.get_text(), start, end, typed)
        self._apply_core_edit(result)
        return bool(result.handled)

    def _apply_pair_backspace(self) -> bool:
        if self._selection_offsets() is not None:
            return False
        if editor_support is None or not hasattr(editor_support, "apply_pair_backspace"):
            return False
        cursor = self._index_offset(tk.INSERT)
        result = editor_support.apply_pair_backspace(self.get_text(), cursor)
        if not result.handled:
            return False
        self._apply_core_edit(result)
        return True

    def _apply_core_edit(self, result: Any) -> None:
        self._suppress_modified = True
        try:
            self.text.edit_separator()
            self.text.delete("1.0", tk.END)
            self.text.insert("1.0", str(result.text))
            self.text.mark_set(tk.INSERT, self._offset_index(int(result.cursor)))
            self.text.tag_remove(tk.SEL, "1.0", tk.END)
            if result.selection_start is not None and result.selection_end is not None:
                self.text.tag_add(
                    tk.SEL,
                    self._offset_index(int(result.selection_start)),
                    self._offset_index(int(result.selection_end)),
                )
            self.text.edit_separator()
            self.text.edit_modified(False)
        finally:
            self._suppress_modified = False
        if self._readonly_ranges:
            self.set_readonly_ranges(self._readonly_ranges)
        self._schedule_highlight()
        self._redraw_line_numbers()
        self._update_current_line()
        if self.on_change is not None:
            self.on_change()

    def _insert_newline(self) -> None:
        if editor_support is not None and hasattr(editor_support, "apply_newline_indent"):
            result = editor_support.apply_newline_indent(
                self.get_text(), self._index_offset(tk.INSERT), self.language
            )
            self._apply_core_edit(result)
            return
        line_start = self.text.index(f"{tk.INSERT} linestart")
        before = self.text.get(line_start, tk.INSERT)
        after = self.text.get(tk.INSERT, f"{tk.INSERT} lineend")
        leading = re.match(r"[ \t]*", before).group(0)  # type: ignore[union-attr]
        unit = " " * 4
        indent = leading
        if self.language in ("c", "cpp"):
            if before.rstrip().endswith("{"):
                indent += unit
            if before.rstrip().endswith("{") and after.lstrip().startswith("}"):
                self.text.insert(tk.INSERT, "\n" + indent + "\n" + leading)
                self.text.mark_set(tk.INSERT, f"{tk.INSERT}-{len(leading) + 1}c")
                return
        elif before.strip().endswith(":"):
            indent += unit
        self.text.insert(tk.INSERT, "\n" + indent)

    def _handle_tab(self, backwards: bool) -> str:
        selection = self._selection_offsets()
        if selection is None:
            if backwards:
                line_start = self.text.index(f"{tk.INSERT} linestart")
                prefix = self.text.get(line_start, tk.INSERT)
                remove = min(4, len(prefix) - len(prefix.rstrip(" ")))
                if remove and self._replacement_allowed(
                    self._index_offset(tk.INSERT) - remove,
                    self._index_offset(tk.INSERT),
                ):
                    self.text.delete(f"{tk.INSERT}-{remove}c", tk.INSERT)
            elif self._insert_allowed():
                column = int(self.text.index(tk.INSERT).split(".")[1])
                self.text.insert(tk.INSERT, " " * (4 - column % 4))
            return "break"

        if not self._replacement_allowed(*selection):
            return "break"
        if editor_support is not None and hasattr(editor_support, "shift_indentation"):
            result = editor_support.shift_indentation(
                self.get_text(), selection[0], selection[1],
                direction=-1 if backwards else 1,
            )
            self._apply_core_edit(result)
            return "break"
        first = int(self.text.index(tk.SEL_FIRST).split(".")[0])
        last_index = self.text.index(tk.SEL_LAST)
        last = int(last_index.split(".")[0])
        if last_index.endswith(".0") and last > first:
            last -= 1
        for line in range(first, last + 1):
            if backwards:
                prefix = self.text.get(f"{line}.0", f"{line}.4")
                remove = min(4, len(prefix) - len(prefix.lstrip(" ")))
                if remove:
                    self.text.delete(f"{line}.0", f"{line}.{remove}")
            else:
                self.text.insert(f"{line}.0", " " * 4)
        return "break"

    def _on_modified(self, _event: tk.Event[Any]) -> None:
        if not self.text.edit_modified():
            return
        self.text.edit_modified(False)
        if self._suppress_modified:
            return
        self._schedule_highlight()
        self._redraw_line_numbers()
        if self.on_change is not None:
            self.on_change()

    def _cursor_changed(self, _event: tk.Event[Any]) -> None:
        self._update_current_line()
        self.after_idle(self._redraw_line_numbers)

    def _update_current_line(self) -> None:
        self.text.tag_remove("current_line", "1.0", tk.END)
        self.text.tag_add(
            "current_line", f"{tk.INSERT} linestart", f"{tk.INSERT} lineend+1c"
        )
        self.text.tag_lower("current_line")

    def _schedule_highlight(self, immediate: bool = False) -> None:
        if self._highlight_job is not None:
            self.after_cancel(self._highlight_job)
        delay = 0 if immediate else 100
        self._highlight_job = self.after(delay, self._apply_highlight)

    def _apply_highlight(self) -> None:
        self._highlight_job = None
        for tag in self.text.tag_names():
            if tag.startswith("syntax_"):
                self.text.tag_remove(tag, "1.0", tk.END)
        if editor_support is None or not hasattr(editor_support, "highlight_spans"):
            return
        try:
            spans = editor_support.highlight_spans(self.get_text(), self.language)
        except Exception:
            return
        for span in spans:
            kind = str(getattr(span, "kind", ""))
            tag = "syntax_" + kind
            if tag not in self.text.tag_names():
                color = self.SYNTAX_COLORS.get(kind, "#334155")
                self.text.tag_configure(tag, foreground=color)
            start = int(getattr(span, "start", 0))
            end = int(getattr(span, "end", start))
            if end > start:
                self.text.tag_add(tag, self._offset_index(start), self._offset_index(end))
        self.text.tag_raise("readonly")
        self.text.tag_raise("error_line")

    def _on_yscroll(self, first: str, last: str) -> None:
        self.vscroll.set(first, last)
        self._redraw_line_numbers()

    def _yview(self, *args: Any) -> None:
        self.text.yview(*args)
        self._redraw_line_numbers()

    def _redraw_line_numbers(self) -> None:
        self.line_numbers.delete("all")
        index = self.text.index("@0,0")
        while True:
            info = self.text.dlineinfo(index)
            if info is None:
                break
            y = int(info[1])
            line = index.split(".")[0]
            self.line_numbers.create_text(
                45, y, anchor=tk.NE, text=line, fill="#64748b", font=("Consolas", 10)
            )
            next_index = self.text.index(f"{index}+1line")
            if next_index == index:
                break
            index = next_index


class CompilerGui(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        if editor_support is None:
            self.withdraw()
            messagebox.showerror("缺少模块", "找不到 compiler/editor_support.py，无法启动编辑器。")
            self.destroy()
            raise RuntimeError("compiler/editor_support.py is missing")

        self.title("LoongArch32 NAND 程序编辑器")
        self.geometry("1200x800")
        self.minsize(820, 600)

        self.toolchain_var = tk.StringVar(value=DEFAULT_TOOLCHAIN_DIR)
        self.output_var = tk.StringVar(value=str(COMPILER_DIR / "build"))
        self.app_name_var = tk.StringVar(value="app")
        self.opt_var = tk.StringVar(value="-O0")
        self.mode_var = tk.StringVar(value="compile")
        self.language_var = tk.StringVar(value="c")
        self.language_ui_var = tk.StringVar(value="C")
        self.advanced_var = tk.BooleanVar(value=False)
        self.output_view_var = tk.StringVar(value="当前源码")
        self.status_var = tk.StringVar(value="就绪")
        self.output_status_var = tk.StringVar(value="尚未编译")

        self._raw_settings: dict[str, Any] = {}
        self.additional_sources: list[Path] = []
        self.recent_files: list[Path] = []
        self.documents = {
            "compile": DocumentState(language="c"),
            "asm": DocumentState(text=self._default_assembly(), language="asm"),
        }
        self._active_mode = "compile"
        self._revision = 0
        self._result_revision = -1
        self._result_disassembly = {"current_source": "", "full_image": ""}
        self._preview_after: str | None = None
        self._preview_generation = 0
        self._preview_process: subprocess.Popen[str] | None = None
        self._build_process: subprocess.Popen[str] | None = None
        self._process_lock = threading.Lock()
        self._ui_queue: queue.Queue[tuple[Callable[..., None], tuple[Any, ...]]] = queue.Queue()
        self._build_in_progress = False
        self._build_generation = 0
        self._build_worker: threading.Thread | None = None
        self._preview_workers: set[threading.Thread] = set()
        self._closing = False

        self._load_settings()
        self._build_menu()
        self._build_layout()
        self._restore_active_document()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(30, self._drain_ui_queue)

    def _build_menu(self) -> None:
        menu = tk.Menu(self)

        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="新建", accelerator="Ctrl+N", command=self._new_file)
        file_menu.add_command(label="导入...", accelerator="Ctrl+O", command=self._import_file)
        file_menu.add_command(label="保存", accelerator="Ctrl+S", command=self._save_file)
        file_menu.add_command(label="另存为...", accelerator="Ctrl+Shift+S", command=self._save_file_as)
        self.recent_menu = tk.Menu(file_menu, tearoff=False)
        file_menu.add_cascade(label="最近文件", menu=self.recent_menu)
        file_menu.add_separator()
        file_menu.add_command(label="退出", command=self._on_close)
        self.file_menu = file_menu
        menu.add_cascade(label="文件", menu=file_menu)

        build_menu = tk.Menu(menu, tearoff=False)
        build_menu.add_command(label="编译并检查", accelerator="F7", command=lambda: self._run_action("build"))
        build_menu.add_command(label="编译、检查并更新 ROM", accelerator="F8", command=lambda: self._run_action("all"))
        self.build_menu = build_menu
        menu.add_cascade(label="构建", menu=build_menu)

        settings_menu = tk.Menu(menu, tearoff=False)
        settings_menu.add_command(label="编译与输出...", command=self._open_settings)
        self.settings_menu = settings_menu
        menu.add_cascade(label="设置", menu=settings_menu)

        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="使用说明", command=self._show_help)
        help_menu.add_command(label="关于", command=self._show_about)
        menu.add_cascade(label="帮助", menu=help_menu)
        self.configure(menu=menu)

        self.bind_all("<Control-n>", lambda _event: self._new_file())
        self.bind_all("<Control-o>", lambda _event: self._import_file())
        self.bind_all("<Control-s>", lambda _event: self._save_file())
        self.bind_all("<Control-Shift-S>", lambda _event: self._save_file_as())
        self.bind_all("<F7>", lambda _event: self._run_action("build"))
        self.bind_all("<F8>", lambda _event: self._run_action("all"))
        self._rebuild_recent_menu()

    def _build_layout(self) -> None:
        toolbar = ttk.Frame(self, padding=(8, 6))
        toolbar.pack(fill=tk.X)

        ttk.Label(toolbar, text="模式").pack(side=tk.LEFT, padx=(0, 4))
        self.compile_mode_button = ttk.Radiobutton(
            toolbar, text="编译", value="compile", variable=self.mode_var,
            command=self._mode_selected,
        )
        self.compile_mode_button.pack(side=tk.LEFT)
        self.asm_mode_button = ttk.Radiobutton(
            toolbar, text="汇编", value="asm", variable=self.mode_var,
            command=self._mode_selected,
        )
        self.asm_mode_button.pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(toolbar, text="语言").pack(side=tk.LEFT, padx=(0, 4))
        self.language_box = ttk.Combobox(
            toolbar, textvariable=self.language_ui_var, values=("C", "C++"),
            state="readonly", width=6,
        )
        self.language_box.pack(side=tk.LEFT)
        self.language_box.bind("<<ComboboxSelected>>", self._language_selected)
        self.advanced_check = ttk.Checkbutton(
            toolbar, text="高级修改", variable=self.advanced_var,
            command=self._advanced_changed,
        )
        self.advanced_check.pack(side=tk.LEFT, padx=(12, 8))

        self.build_button = ttk.Button(
            toolbar, text="编译检查", command=lambda: self._run_action("build")
        )
        self.build_button.pack(side=tk.LEFT, padx=(8, 4))
        self.update_button = ttk.Button(
            toolbar, text="更新 ROM", command=lambda: self._run_action("all")
        )
        self.update_button.pack(side=tk.LEFT, padx=4)
        ttk.Label(toolbar, textvariable=self.status_var).pack(side=tk.RIGHT, padx=4)

        vertical = ttk.PanedWindow(self, orient=tk.VERTICAL)
        vertical.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        top = ttk.PanedWindow(vertical, orient=tk.HORIZONTAL)

        source_panel = ttk.Frame(top)
        source_header = ttk.Frame(source_panel, padding=(4, 3))
        source_header.pack(fill=tk.X)
        ttk.Label(source_header, text="源码").pack(side=tk.LEFT)
        self.file_label_var = tk.StringVar(value="未命名")
        ttk.Label(source_header, textvariable=self.file_label_var).pack(side=tk.RIGHT)
        self.editor = CodeEditor(source_panel, language="c", on_change=self._editor_changed)
        self.editor.pack(fill=tk.BOTH, expand=True)

        output_panel = ttk.Frame(top)
        output_header = ttk.Frame(output_panel, padding=(4, 3))
        output_header.pack(fill=tk.X)
        ttk.Label(output_header, text="机器码 / 反汇编").pack(side=tk.LEFT)
        ttk.Label(output_header, textvariable=self.output_status_var).pack(side=tk.LEFT, padx=10)
        self.output_view_box = ttk.Combobox(
            output_header, textvariable=self.output_view_var,
            values=("当前源码", "完整镜像"), state="readonly", width=10,
        )
        self.output_view_box.pack(side=tk.RIGHT)
        self.output_view_box.bind("<<ComboboxSelected>>", lambda _event: self._render_output())
        self.output_text = scrolledtext.ScrolledText(
            output_panel, wrap=tk.NONE, font=("Consolas", 10), state=tk.DISABLED,
            padx=8, pady=6,
        )
        self.output_text.pack(fill=tk.BOTH, expand=True)

        top.add(source_panel, weight=1)
        top.add(output_panel, weight=1)

        log_panel = ttk.Frame(vertical)
        log_header = ttk.Frame(log_panel, padding=(4, 3))
        log_header.pack(fill=tk.X)
        ttk.Label(log_header, text="编译日志").pack(side=tk.LEFT)
        ttk.Button(log_header, text="清空", command=self._clear_log).pack(side=tk.RIGHT)
        self.log = scrolledtext.ScrolledText(
            log_panel, wrap=tk.WORD, height=8, font=("Consolas", 9),
            padx=8, pady=6,
        )
        self.log.pack(fill=tk.BOTH, expand=True)

        vertical.add(top, weight=3)
        vertical.add(log_panel, weight=1)
        self.after_idle(lambda: self._set_initial_sashes(vertical, top))

    def _set_initial_sashes(self, vertical: ttk.PanedWindow, top: ttk.PanedWindow) -> None:
        try:
            vertical.sashpos(0, max(300, int(vertical.winfo_height() * 0.75)))
            top.sashpos(0, max(300, int(top.winfo_width() * 0.5)))
        except tk.TclError:
            pass

    def _default_assembly(self, body: str | None = None) -> str:
        if editor_support is not None:
            try:
                if body is None and hasattr(editor_support, "default_assembly_source"):
                    return str(editor_support.default_assembly_source(CRT0_FILE))
                if body is not None and hasattr(editor_support, "compose_assembly_source"):
                    startup = editor_support.load_canonical_startup(CRT0_FILE)
                    return str(editor_support.compose_assembly_source(startup, body))
            except (OSError, RuntimeError, ValueError):
                pass
        try:
            startup = CRT0_FILE.read_text(encoding="utf-8").rstrip()
        except OSError:
            startup = (
                '    .section .text.start, "ax"\n'
                "    .globl _start\n_start:\n"
                "    lu12i.w $sp, 0x1cfff\n    bl main\n1:\n    b 1b"
            )
        if body is None:
            body = "    # 在这里输入 LoongArch 汇编指令\n1:\n    b       1b\n"
        return (
            startup
            + '\n\n    .section .text, "ax"\n    .globl main\n    .align 2\nmain:\n'
            + body.lstrip("\n")
        )

    def _assembly_main_body(self, text: str) -> str:
        match = re.search(r"(?m)^\s*main\s*:\s*(?:[#;].*)?$", text)
        if match is None:
            return text
        line_end = text.find("\n", match.end())
        return "" if line_end < 0 else text[line_end + 1 :]

    def _standardize_assembly(self, text: str) -> str:
        if editor_support is not None and hasattr(editor_support, "reset_standard_startup"):
            try:
                return str(editor_support.reset_standard_startup(text, CRT0_FILE))
            except (OSError, RuntimeError, ValueError):
                pass
        return self._default_assembly(self._assembly_main_body(text))

    def _startup_readonly_range(self, text: str) -> tuple[int, int] | None:
        if editor_support is not None and hasattr(editor_support, "startup_readonly_range"):
            try:
                value = editor_support.startup_readonly_range(text)
                if value is not None:
                    return int(value[0]), int(value[1])
            except (TypeError, ValueError):
                pass
        match = re.search(r"(?m)^\s*main\s*:\s*(?:[#;].*)?(?:\n|$)", text)
        return (0, match.end()) if match is not None else (0, len(text))

    def _assembly_readonly_ranges(self, text: str) -> tuple[tuple[int, int], ...]:
        if editor_support is not None and hasattr(editor_support, "split_assembly_source"):
            try:
                parts = editor_support.split_assembly_source(text)
                if parts.protected:
                    ranges: list[tuple[int, int]] = []
                    if parts.main_range[0] > 0:
                        ranges.append((0, int(parts.main_range[0])))
                    if parts.main_range[1] < len(text):
                        ranges.append((int(parts.main_range[1]), len(text)))
                    return tuple(ranges)
            except (RuntimeError, TypeError, ValueError):
                pass
        prefix = self._startup_readonly_range(text)
        return () if prefix is None else (prefix,)

    def _restore_active_document(self) -> None:
        mode = self.mode_var.get()
        if mode not in self.documents:
            mode = "compile"
            self.mode_var.set(mode)
        self._active_mode = mode
        document = self.documents[mode]
        if not document.text:
            if mode == "asm":
                document.text = self._default_assembly()
            else:
                document.text = "#include \"board.h\"\n\nint main(void)\n{\n    LEDWrite(0x1234);\n    for (;;) { }\n}\n"
        self.language_var.set(document.language if mode == "compile" else "asm")
        self.language_ui_var.set(
            "LoongArch ASM" if mode == "asm" else ("C++" if document.language == "cpp" else "C")
        )
        self.advanced_var.set(document.advanced if mode == "asm" else False)
        self.editor.set_language(document.language)
        self.editor.set_text(document.text)
        self._apply_mode_controls()
        self._update_document_label()
        self.editor.focus_text()
        if mode == "asm":
            self._schedule_preview()

    def _mode_selected(self) -> None:
        if self._reject_during_build("切换模式"):
            self.mode_var.set(self._active_mode)
            return
        requested = self.mode_var.get()
        if requested == self._active_mode:
            return
        self._capture_active_document()
        self._active_mode = requested
        document = self.documents[requested]
        self.language_var.set(document.language if requested == "compile" else "asm")
        self.language_ui_var.set(
            "LoongArch ASM" if requested == "asm" else ("C++" if document.language == "cpp" else "C")
        )
        self.advanced_var.set(document.advanced if requested == "asm" else False)
        self.editor.set_language(document.language)
        self.editor.set_text(document.text or (self._default_assembly() if requested == "asm" else ""))
        self._revision += 1
        self._result_disassembly = {"current_source": "", "full_image": ""}
        self._result_revision = -1
        self._render_output()
        self._apply_mode_controls()
        self._update_document_label()
        self.output_status_var.set("等待汇编预览" if requested == "asm" else "尚未编译")
        if requested == "asm":
            self._schedule_preview()
        else:
            self._cancel_preview(invalidate=True)
            self.editor.clear_error_lines()
        self._save_settings(silent=True)

    def _language_selected(self, _event: tk.Event[Any] | None = None) -> None:
        if self._reject_during_build("切换语言"):
            document = self.documents["compile"]
            self.language_var.set(document.language)
            self.language_ui_var.set("C++" if document.language == "cpp" else "C")
            return
        if self._active_mode != "compile":
            return
        language = "cpp" if self.language_ui_var.get() == "C++" else "c"
        self.language_var.set(language)
        document = self.documents["compile"]
        if document.language != language:
            document.language = language
            document.dirty = True
            self._revision += 1
            self._mark_result_stale()
        self.editor.set_language(language)
        self._update_document_label()

    def _advanced_changed(self) -> None:
        if self._reject_during_build("修改启动代码模式"):
            self.advanced_var.set(self.documents["asm"].advanced)
            return
        if self._active_mode != "asm":
            self.advanced_var.set(False)
            return
        document = self.documents["asm"]
        enabled = bool(self.advanced_var.get())
        if enabled:
            document.advanced = True
            self.editor.set_readonly_ranges(())
            return
        was_advanced = document.advanced
        old_text = self.editor.get_text()
        new_text = self._standardize_assembly(old_text)
        document.advanced = False
        if new_text != old_text:
            document.text = new_text
            document.dirty = True
            self._revision += 1
            self._mark_result_stale()
        if was_advanced:
            # Reset Tk's undo/redo history even when the visible text already
            # matches crt0.S, so redo cannot reapply an old startup edit after
            # the protected mode has been restored.
            self.editor.set_text(new_text)
        self.editor.set_readonly_ranges(self._assembly_readonly_ranges(new_text))
        self._update_document_label()
        self._schedule_preview()

    def _apply_mode_controls(self) -> None:
        if self._active_mode == "asm":
            self.language_box.configure(state=tk.DISABLED)
            self.advanced_check.configure(state=tk.NORMAL)
            if self.advanced_var.get():
                self.editor.set_readonly_ranges(())
            else:
                self.editor.set_readonly_ranges(
                    self._assembly_readonly_ranges(self.editor.get_text())
                )
        else:
            self.language_box.configure(state="readonly")
            self.advanced_check.configure(state=tk.DISABLED)
            self.editor.set_readonly_ranges(())

    def _capture_active_document(self) -> None:
        document = self.documents[self._active_mode]
        document.text = self.editor.get_text()
        if self._active_mode == "compile":
            document.language = self.language_var.get()
        else:
            document.advanced = bool(self.advanced_var.get())

    def _editor_changed(self) -> None:
        document = self.documents[self._active_mode]
        document.text = self.editor.get_text()
        document.dirty = True
        self._revision += 1
        if self._active_mode == "asm" and not document.advanced:
            self.editor.set_readonly_ranges(
                self._assembly_readonly_ranges(document.text)
            )
        self._update_document_label()
        self._mark_result_stale()
        self.editor.clear_error_lines()
        if self._active_mode == "asm":
            self._schedule_preview()

    def _mark_result_stale(self) -> None:
        if self._result_revision >= 0:
            self.output_status_var.set("结果已过期")

    def _reject_during_build(self, action: str) -> bool:
        if not self._build_in_progress:
            return False
        self.status_var.set(f"构建期间不能{action}；可以继续编辑当前文本")
        try:
            self.bell()
        except tk.TclError:
            pass
        return True

    def _update_document_label(self) -> None:
        document = self.documents[self._active_mode]
        name = document.path.name if document.path is not None else "未命名"
        marker = " *" if document.dirty else ""
        suffix = " [启动代码已解锁]" if self._active_mode == "asm" and document.advanced else ""
        self.file_label_var.set(name + marker + suffix)
        self.title(f"{name}{marker} - LoongArch32 NAND 程序编辑器")

    def _new_file(self) -> str | None:
        if self._reject_during_build("新建文件"):
            return "break"
        if not self._confirm_replace_active():
            return "break"
        if self._active_mode == "asm":
            self.documents["asm"] = DocumentState(
                text=self._default_assembly(), language="asm", advanced=False
            )
        else:
            self.documents["compile"] = DocumentState(
                text="", language=self.language_var.get()
            )
        self._restore_active_document()
        self._revision += 1
        self._result_disassembly = {"current_source": "", "full_image": ""}
        self._result_revision = -1
        self._render_output()
        return "break"

    def _import_file(self) -> str | None:
        if self._reject_during_build("导入文件"):
            return "break"
        value = filedialog.askopenfilename(filetypes=SOURCE_TYPES)
        if not value:
            return "break"
        self._open_path(Path(value))
        return "break"

    def _open_path(self, path: Path) -> bool:
        if self._reject_during_build("打开文件"):
            return False
        path = path.resolve()
        language = _detect_language(path, current=self.documents[self._active_mode].language)
        target_mode = "asm" if language == "asm" else "compile"
        if self.documents[target_mode].dirty:
            if target_mode != self._active_mode:
                self._activate_mode(target_mode)
            if not self._confirm_replace_active():
                return False
        try:
            text, encoding = _read_text_document(path)
        except (OSError, UnicodeError, RuntimeError) as exc:
            messagebox.showerror("无法导入", str(exc), parent=self)
            return False

        if language == "asm":
            try:
                text, marker_migrated = _normalize_legacy_assembly_markers(text)
                imported = editor_support.prepare_imported_assembly(text, CRT0_FILE)
                document = DocumentState(
                    text=str(imported.document), path=path,
                    encoding=encoding,
                    dirty=(marker_migrated or not imported.advanced), language="asm",
                    advanced=bool(imported.advanced),
                )
            except (OSError, RuntimeError, ValueError) as exc:
                messagebox.showerror("无法导入汇编", str(exc), parent=self)
                return False
            self.documents["asm"] = document
        else:
            self.documents["compile"] = DocumentState(
                text=text, path=path, encoding=encoding, language=language
            )

        self._activate_mode(target_mode, restore=False)
        self._add_recent(path)
        self._restore_active_document()
        self._revision += 1
        self._result_disassembly = {"current_source": "", "full_image": ""}
        self._result_revision = -1
        self._render_output()
        self._save_settings(silent=True)
        return True

    def _activate_mode(self, mode: str, *, restore: bool = True) -> None:
        if mode != self._active_mode:
            self._capture_active_document()
            self._active_mode = mode
            self.mode_var.set(mode)
        if restore:
            self._restore_active_document()

    def _save_file(self) -> str | bool:
        document = self.documents[self._active_mode]
        if document.path is None:
            return self._save_file_as()
        self._capture_active_document()
        try:
            document.encoding = _write_text_document(
                document.path, document.text, document.encoding
            )
        except (OSError, UnicodeError, RuntimeError) as exc:
            messagebox.showerror("无法保存", str(exc), parent=self)
            return False
        document.dirty = False
        self._add_recent(document.path)
        self._update_document_label()
        self._save_settings(silent=True)
        self.status_var.set("已保存")
        return "break"

    def _save_file_as(self) -> str | bool:
        if self._reject_during_build("另存为"):
            return False
        document = self.documents[self._active_mode]
        if self._active_mode == "asm":
            extension, types = ".S", (("LoongArch 汇编", "*.S"), ("所有文件", "*.*"))
        elif document.language == "cpp":
            extension, types = ".cpp", (("C++", "*.cpp"), ("所有文件", "*.*"))
        else:
            extension, types = ".c", (("C", "*.c"), ("所有文件", "*.*"))
        value = filedialog.asksaveasfilename(
            defaultextension=extension,
            filetypes=types,
            initialdir=str(document.path.parent) if document.path else None,
            initialfile=document.path.name if document.path else None,
        )
        if not value:
            return False
        document.path = Path(value).resolve()
        document.encoding = "utf-8"
        if self._active_mode == "compile":
            detected = _detect_language(document.path, current=document.language)
            if detected in ("c", "cpp") and detected != document.language:
                document.language = detected
                self.language_var.set(detected)
                self.language_ui_var.set("C++" if detected == "cpp" else "C")
                self.editor.set_language(detected)
                self._revision += 1
                self._mark_result_stale()
        return self._save_file()

    def _confirm_replace_active(self) -> bool:
        document = self.documents[self._active_mode]
        if not document.dirty:
            return True
        answer = messagebox.askyesnocancel(
            "未保存的修改", "当前文件有未保存的修改。是否先保存？", parent=self
        )
        if answer is None:
            return False
        if answer:
            return bool(self._save_file())
        return True

    def _add_recent(self, path: Path) -> None:
        key = _path_key(path)
        self.recent_files = [item for item in self.recent_files if _path_key(item) != key]
        self.recent_files.insert(0, path)
        self.recent_files = self.recent_files[:8]
        if hasattr(self, "recent_menu"):
            self._rebuild_recent_menu()

    def _rebuild_recent_menu(self) -> None:
        self.recent_menu.delete(0, tk.END)
        available = [path for path in self.recent_files if path.is_file()]
        if not available:
            self.recent_menu.add_command(label="（无）", state=tk.DISABLED)
            return
        for path in available:
            self.recent_menu.add_command(
                label=str(path), command=lambda selected=path: self._open_path(selected)
            )

    def _open_settings(self) -> None:
        if self._reject_during_build("修改设置"):
            return
        dialog = tk.Toplevel(self)
        dialog.title("编译与输出设置")
        dialog.geometry("760x560")
        dialog.minsize(640, 480)
        dialog.transient(self)
        dialog.grab_set()

        toolchain = tk.StringVar(value=self.toolchain_var.get())
        output = tk.StringVar(value=self.output_var.get())
        app_name = tk.StringVar(value=self.app_name_var.get())
        opt = tk.StringVar(value=self.opt_var.get())
        sources = list(self.additional_sources)

        body = ttk.Frame(dialog, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(5, weight=1)

        ttk.Label(body, text="工具链目录").grid(row=0, column=0, sticky=tk.W, pady=5)
        ttk.Entry(body, textvariable=toolchain).grid(row=0, column=1, sticky=tk.EW, padx=8)
        ttk.Button(
            body, text="选择...",
            command=lambda: self._choose_directory(toolchain),
        ).grid(row=0, column=2)

        ttk.Label(body, text="输出目录").grid(row=1, column=0, sticky=tk.W, pady=5)
        ttk.Entry(body, textvariable=output).grid(row=1, column=1, sticky=tk.EW, padx=8)
        ttk.Button(
            body, text="选择...",
            command=lambda: self._choose_directory(output),
        ).grid(row=1, column=2)

        ttk.Label(body, text="程序名称").grid(row=2, column=0, sticky=tk.W, pady=5)
        ttk.Entry(body, textvariable=app_name).grid(row=2, column=1, sticky=tk.EW, padx=8)

        ttk.Label(body, text="优化级别").grid(row=3, column=0, sticky=tk.W, pady=5)
        ttk.Combobox(
            body, textvariable=opt, values=("-O0", "-O1", "-O2", "-Os"),
            state="readonly", width=8,
        ).grid(row=3, column=1, sticky=tk.W, padx=8)

        ttk.Label(body, text="附加源文件").grid(row=4, column=0, sticky=tk.NW, pady=5)
        source_frame = ttk.Frame(body)
        source_frame.grid(row=4, column=1, columnspan=2, rowspan=2, sticky=tk.NSEW, padx=8)
        source_frame.columnconfigure(0, weight=1)
        source_frame.rowconfigure(0, weight=1)
        source_list = tk.Listbox(source_frame, selectmode=tk.EXTENDED, height=9)
        source_list.grid(row=0, column=0, rowspan=3, sticky=tk.NSEW)
        for source in sources:
            source_list.insert(tk.END, str(source))

        def add_sources() -> None:
            selected = filedialog.askopenfilenames(parent=dialog, filetypes=ADDITIONAL_SOURCE_TYPES)
            existing = {_path_key(Path(item)) for item in source_list.get(0, tk.END)}
            for item in selected:
                path = Path(item).resolve()
                if _path_key(path) not in existing:
                    source_list.insert(tk.END, str(path))
                    existing.add(_path_key(path))

        def remove_sources() -> None:
            for index in reversed(source_list.curselection()):
                source_list.delete(index)

        ttk.Button(source_frame, text="添加...", command=add_sources).grid(
            row=0, column=1, padx=(8, 0), sticky=tk.EW
        )
        ttk.Button(source_frame, text="删除", command=remove_sources).grid(
            row=1, column=1, padx=(8, 0), sticky=tk.EW
        )
        ttk.Button(source_frame, text="清空", command=lambda: source_list.delete(0, tk.END)).grid(
            row=2, column=1, padx=(8, 0), sticky=tk.EW
        )

        layout = ttk.LabelFrame(body, text="固定内存布局", padding=8)
        layout.grid(row=6, column=0, columnspan=3, sticky=tk.EW, pady=(12, 4))
        ttk.Label(
            layout,
            text=(
                "加载地址 / 入口：0x1c000000    栈顶：0x1cfff000\n"
                "NAND：64 页（第 0 页为 Boot 头，payload 最大 63 页 / 129024 字节）"
            ),
        ).pack(anchor=tk.W)

        buttons = ttk.Frame(body)
        buttons.grid(row=7, column=0, columnspan=3, sticky=tk.E, pady=(12, 0))

        def accept() -> None:
            name = app_name.get().strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                messagebox.showerror(
                    "设置无效", "程序名称只能包含字母、数字、点、下划线和短横线。",
                    parent=dialog,
                )
                return
            if not toolchain.get().strip() or not output.get().strip():
                messagebox.showerror("设置无效", "工具链目录和输出目录不能为空。", parent=dialog)
                return
            self.toolchain_var.set(toolchain.get().strip())
            self.output_var.set(output.get().strip())
            self.app_name_var.set(name)
            self.opt_var.set(opt.get())
            self.additional_sources = [Path(item).resolve() for item in source_list.get(0, tk.END)]
            self._save_settings(silent=False)
            dialog.destroy()

        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="确定", command=accept).pack(side=tk.RIGHT, padx=(0, 8))
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.wait_visibility()
        dialog.focus_set()

    def _choose_directory(self, variable: tk.StringVar) -> None:
        value = filedialog.askdirectory(initialdir=variable.get() or None, parent=self)
        if value:
            variable.set(value)

    def _settings_data(self) -> dict[str, Any]:
        self._capture_active_document()
        data = dict(self._raw_settings)
        active_document = self.documents[self._active_mode]
        active_path = str(active_document.path) if active_document.path else ""
        extras = [str(path) for path in self.additional_sources]
        data.update(
            {
                "schema_version": 2,
                "toolchain_dir": self.toolchain_var.get(),
                "output_dir": self.output_var.get(),
                "app_name": self.app_name_var.get(),
                "opt": self.opt_var.get(),
                "mode": self._active_mode,
                "language": self.documents["compile"].language,
                "main_file": active_path,
                "compile_main_file": str(self.documents["compile"].path or ""),
                "asm_main_file": str(self.documents["asm"].path or ""),
                "asm_advanced": bool(self.documents["asm"].advanced),
                "additional_sources": extras,
                "recent_files": [str(path) for path in self.recent_files],
                # Keep the old field readable by older copies of the GUI.
                "sources": ([active_path] if active_path else []) + extras,
            }
        )
        return data

    def _load_settings(self) -> None:
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        self._raw_settings = dict(data)

        def text_value(key: str, default: str, *, allow_empty: bool = False) -> str:
            value = data.get(key)
            if not isinstance(value, str):
                return default
            if not allow_empty and not value.strip():
                return default
            return value

        self.toolchain_var.set(text_value("toolchain_dir", self.toolchain_var.get()))
        self.output_var.set(text_value("output_dir", self.output_var.get()))
        self.app_name_var.set(text_value("app_name", self.app_name_var.get()))
        opt = text_value("opt", self.opt_var.get())
        self.opt_var.set(opt if opt in ("-O0", "-O1", "-O2", "-Os") else "-O0")

        raw_legacy_sources = data.get("sources", [])
        if not isinstance(raw_legacy_sources, list):
            raw_legacy_sources = []
        legacy_sources = [
            Path(item) for item in raw_legacy_sources
            if isinstance(item, str) and item.strip()
        ]
        extras_data = data.get("additional_sources")
        if isinstance(extras_data, list):
            extra_candidates = [
                Path(item) for item in extras_data
                if isinstance(item, str) and item.strip()
            ]
        else:
            extra_candidates = legacy_sources[1:]
        seen: set[str] = set()
        for path in extra_candidates:
            try:
                resolved = path.resolve()
            except OSError:
                continue
            key = _path_key(resolved)
            if resolved.is_file() and key not in seen:
                self.additional_sources.append(resolved)
                seen.add(key)

        recent_data = data.get("recent_files", [])
        for item in recent_data if isinstance(recent_data, list) else []:
            if not isinstance(item, str) or not item.strip():
                continue
            path = Path(item)
            if path.is_file() and _path_key(path) not in {_path_key(p) for p in self.recent_files}:
                self.recent_files.append(path.resolve())

        preferred_mode = text_value("mode", "compile").lower()
        if preferred_mode == "assembly":
            preferred_mode = "asm"
        if preferred_mode not in ("compile", "asm"):
            preferred_mode = "compile"
        language = text_value("language", "c").lower()
        if language in ("c++", "cc", "cxx"):
            language = "cpp"
        self.documents["compile"].language = language if language in ("c", "cpp") else "c"

        compile_path = text_value("compile_main_file", "", allow_empty=True)
        asm_path = text_value("asm_main_file", "", allow_empty=True)
        main_path = text_value("main_file", "", allow_empty=True)
        if not main_path and legacy_sources:
            main_path = str(legacy_sources[0])
        if main_path:
            detected = _detect_language(Path(main_path), current=self.documents["compile"].language)
            if detected == "asm" and not asm_path:
                asm_path = main_path
            elif detected != "asm" and not compile_path:
                compile_path = main_path

        self._load_saved_document(compile_path, "compile")
        advanced_value = data.get("asm_advanced")
        advanced_hint = advanced_value if isinstance(advanced_value, bool) else None
        self._load_saved_document(asm_path, "asm", advanced_hint=advanced_hint)
        if not self.documents["compile"].text:
            example = COMPILER_DIR / "examples" / "hello.c"
            self._load_saved_document(str(example) if example.is_file() else "", "compile")
        self.mode_var.set(preferred_mode)
        self._active_mode = preferred_mode

    def _load_saved_document(
        self, value: str, mode: str, *, advanced_hint: bool | None = None
    ) -> None:
        if not value:
            return
        path = Path(value)
        if not path.is_file():
            return
        try:
            text, encoding = _read_text_document(path)
        except (OSError, UnicodeError, RuntimeError):
            return
        language = "asm" if mode == "asm" else _detect_language(path, "c")
        if mode == "asm":
            try:
                self.documents[mode] = _prepare_saved_assembly_document(
                    text, path, encoding, advanced_hint
                )
            except (OSError, RuntimeError, ValueError):
                return
        else:
            self.documents[mode] = DocumentState(
                text=text, path=path.resolve(), encoding=encoding,
                dirty=False, language=language, advanced=False,
            )
        self._add_recent(path.resolve())

    def _save_settings(self, silent: bool) -> None:
        try:
            data = self._settings_data()
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            fd, temporary = tempfile.mkstemp(
                prefix=SETTINGS_FILE.name + ".", suffix=".tmp",
                dir=SETTINGS_FILE.parent,
            )
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, SETTINGS_FILE)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            self._raw_settings = data
            if not silent:
                self.status_var.set("设置已保存")
        except OSError as exc:
            if not silent:
                messagebox.showerror("无法保存设置", str(exc), parent=self)

    def _snapshot(self) -> dict[str, Any]:
        self._capture_active_document()
        document = self.documents[self._active_mode]
        text = document.text
        if not text.strip():
            raise ValueError("源码为空。")
        extras: list[Path] = []
        primary_key = _path_key(document.path) if document.path is not None else None
        for path in self.additional_sources:
            resolved = path.resolve()
            if not resolved.is_file():
                raise ValueError(f"附加源文件不存在: {resolved}")
            if primary_key is not None and _path_key(resolved) == primary_key:
                continue
            extras.append(resolved)
        language = "asm" if self._active_mode == "asm" else document.language
        if language == "asm" and editor_support is not None:
            # Protected editor markers are metadata, not assembler directives.
            # Keep their lines (and therefore diagnostic line numbers), but make
            # old ``# >>>`` marker spellings safe for assembler-with-cpp.
            for name in (
                "STARTUP_BEGIN_MARKER", "STARTUP_END_MARKER",
                "MAIN_BEGIN_MARKER", "MAIN_END_MARKER",
            ):
                marker = str(getattr(editor_support, name, ""))
                if marker.startswith("#"):
                    text = text.replace(marker, "//" + marker[1:])
        include_dirs: list[Path] = []
        if document.path is not None:
            include_dirs.append(document.path.parent.resolve())
        include_dirs.extend(path.parent.resolve() for path in extras)
        unique_dirs: list[Path] = []
        seen: set[str] = set()
        for path in include_dirs:
            key = _path_key(path)
            if key not in seen:
                unique_dirs.append(path)
                seen.add(key)
        return {
            "text": text,
            "mode": self._active_mode,
            "language": language,
            "original_path": document.path,
            "display_path": str(document.path) if document.path else "未命名源码",
            "extras": extras,
            "include_dirs": unique_dirs,
            "revision": self._revision,
            "toolchain": self.toolchain_var.get().strip(),
            "output": self.output_var.get().strip(),
            "app_name": self.app_name_var.get().strip(),
            "opt": self.opt_var.get(),
        }

    def _command(
        self,
        action: str,
        snapshot: dict[str, Any],
        main_source: Path,
        result_json: Path,
        output_dir: Path,
    ) -> list[str]:
        cmd = [
            sys.executable,
            str(BACKEND),
            action,
            "--toolchain-dir",
            snapshot["toolchain"],
            "--output-dir",
            str(output_dir),
            "--app-name",
            snapshot["app_name"],
            f"--opt={snapshot['opt']}",
            "--language",
            snapshot["language"],
            "--result-json",
            str(result_json),
            "--source",
            str(main_source),
        ]
        for source in snapshot["extras"]:
            cmd.extend(("--source", str(source)))
        for include_dir in snapshot["include_dirs"]:
            cmd.extend(("--include-dir", str(include_dir)))
        return cmd

    def _run_action(self, action: str) -> str | None:
        if action not in ("build", "all"):
            return "break"
        if self._build_in_progress:
            self.status_var.set("已有构建正在运行")
            return "break"
        try:
            snapshot = self._snapshot()
            if not snapshot["toolchain"] or not snapshot["output"]:
                raise ValueError("请先在“设置 -> 编译与输出”中配置工具链和输出目录。")
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", snapshot["app_name"]):
                raise ValueError("程序名称只能包含字母、数字、点、下划线和短横线。")
            self._save_settings(silent=True)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法开始构建", str(exc), parent=self)
            return "break"

        self._cancel_preview(invalidate=True)
        self.editor.clear_error_lines()
        self._clear_log()
        self.status_var.set("正在编译并检查..." if action == "build" else "正在更新 ROM...")
        with self._process_lock:
            self._build_generation += 1
            snapshot["build_generation"] = self._build_generation
        self._build_in_progress = True
        self._set_build_controls(False)
        worker = threading.Thread(
            target=self._build_worker_main,
            args=(action, snapshot),
            daemon=True,
            name="nand-build",
        )
        self._build_worker = worker
        try:
            worker.start()
        except RuntimeError as exc:
            self._build_in_progress = False
            self._set_build_controls(True)
            self.status_var.set("无法启动构建线程")
            messagebox.showerror("无法开始构建", str(exc), parent=self)
        return "break"

    def _build_worker_main(self, action: str, snapshot: dict[str, Any]) -> None:
        result: dict[str, Any]
        code = -1
        try:
            with tempfile.TemporaryDirectory(prefix="nand_writer_gui_build_") as temp_value:
                temp = Path(temp_value)
                extension = {"c": ".c", "cpp": ".cpp", "asm": ".S"}[snapshot["language"]]
                main_source = temp / ("editor_main" + extension)
                main_source.write_text(snapshot["text"], encoding="utf-8", newline="\n")
                result_path = temp / "result.json"
                command = self._command(
                    action,
                    snapshot,
                    main_source,
                    result_path,
                    Path(snapshot["output"]).resolve(),
                )
                code = self._run_process(
                    command, kind="build", stream_log=True,
                    build_generation=int(snapshot["build_generation"]),
                )
                result = self._read_result(result_path, code, action, snapshot["language"])
                result["_gui_primary_source"] = str(main_source.resolve())
        except (OSError, ValueError) as exc:
            result = self._failure_result(action, snapshot["language"], str(exc))
            self._post(self._append_log, f"ERROR: {exc}\n")
        self._post(self._finish_build, action, snapshot, code, result)

    def _schedule_preview(self) -> None:
        if self._active_mode != "asm" or self._closing:
            return
        if self._preview_after is not None:
            try:
                self.after_cancel(self._preview_after)
            except tk.TclError:
                pass
        self._preview_generation += 1
        generation = self._preview_generation
        self.output_status_var.set("等待预览...")
        self._preview_after = self.after(600, lambda: self._start_preview(generation))

    def _start_preview(self, generation: int) -> None:
        self._preview_after = None
        if generation != self._preview_generation or self._active_mode != "asm":
            return
        if self._build_worker is not None and self._build_worker.is_alive():
            self.output_status_var.set("构建完成后刷新预览")
            return
        try:
            snapshot = self._snapshot()
            if not snapshot["toolchain"]:
                raise ValueError("尚未设置工具链目录。")
        except (OSError, ValueError) as exc:
            self._show_preview_error(generation, self._failure_result("preview", "asm", str(exc)))
            return
        self.output_status_var.set("正在生成汇编预览...")
        worker = threading.Thread(
            target=self._preview_worker_main,
            args=(generation, snapshot),
            daemon=True,
            name=f"asm-preview-{generation}",
        )
        self._preview_workers.add(worker)
        worker.start()

    def _preview_worker_main(self, generation: int, snapshot: dict[str, Any]) -> None:
        result: dict[str, Any]
        code = -1
        try:
            with tempfile.TemporaryDirectory(prefix="nand_writer_gui_preview_") as temp_value:
                temp = Path(temp_value)
                main_source = temp / "editor_main.S"
                main_source.write_text(snapshot["text"], encoding="utf-8", newline="\n")
                result_path = temp / "result.json"
                command = self._command("preview", snapshot, main_source, result_path, temp / "out")
                code = self._run_process(
                    command, kind="preview", stream_log=False,
                    preview_generation=generation,
                )
                result = self._read_result(result_path, code, "preview", "asm")
                result["_gui_primary_source"] = str(main_source.resolve())
        except (OSError, ValueError) as exc:
            result = self._failure_result("preview", "asm", str(exc))
        self._post(self._finish_preview, generation, snapshot, code, result, threading.current_thread())

    def _run_process(
        self,
        command: list[str],
        *,
        kind: str,
        stream_log: bool,
        build_generation: int | None = None,
        preview_generation: int | None = None,
    ) -> int:
        previous: subprocess.Popen[str] | None = None
        with self._process_lock:
            if self._closing:
                raise OSError("GUI 正在退出，已取消后端进程")
            if kind == "build" and build_generation != self._build_generation:
                raise OSError("构建请求已取消")
            if kind == "preview" and (
                preview_generation != self._preview_generation
                or self._active_mode != "asm"
                or self._build_in_progress
            ):
                raise OSError("汇编预览请求已取消")
            process = subprocess.Popen(
                command,
                cwd=str(COMPILER_DIR),
                env=_backend_environment(),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **_process_group_options(),
            )
            _attach_windows_job(process)
            if kind == "build":
                self._build_process = process
            else:
                previous = self._preview_process
                self._preview_process = process
        if previous is not None and previous is not process:
            _terminate_process_tree(previous)
        assert process.stdout is not None
        captured: list[str] = []
        for line in process.stdout:
            captured.append(line)
            if stream_log:
                self._post(self._append_log, line)
        code = process.wait()
        _close_windows_job(process)
        if not stream_log and code != 0 and captured:
            self._post(self._append_log, "[汇编预览]\n" + "".join(captured))
        with self._process_lock:
            if kind == "build" and self._build_process is process:
                self._build_process = None
            elif kind == "preview" and self._preview_process is process:
                self._preview_process = None
        return code

    def _read_result(
        self, path: Path, code: int, command: str, language: str
    ) -> dict[str, Any]:
        if not path.is_file():
            return self._failure_result(
                command, language, f"后端退出码 {code}，但未生成 result JSON。"
            )
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            return self._failure_result(command, language, f"无法读取后端结果: {exc}")
        return data if isinstance(data, dict) else self._failure_result(
            command, language, "后端结果不是 JSON 对象。"
        )

    @staticmethod
    def _failure_result(command: str, language: str, message: str) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "ok": False,
            "command": command,
            "language": language,
            "message": message,
            "diagnostics": [
                {
                    "severity": "error", "stage": "gui", "address": None,
                    "machine": None, "mnemonic": None, "source": None,
                    "line": None, "reason": message,
                }
            ],
            "artifacts": {},
            "primary_source": None,
            "disassembly": {"current_source": "", "full_image": ""},
            "instructions": [],
        }

    def _finish_build(
        self,
        action: str,
        snapshot: dict[str, Any],
        code: int,
        result: dict[str, Any],
    ) -> None:
        if snapshot.get("build_generation") != self._build_generation:
            return
        self._build_in_progress = False
        self._set_build_controls(True)
        ok = bool(result.get("ok")) and code == 0
        same_document = self._snapshot_matches_active_document(snapshot)
        if same_document:
            self._apply_result(result, snapshot["revision"])
        else:
            self.editor.clear_error_lines()
        if ok:
            changed = snapshot["revision"] != self._revision or not same_document
            if action == "all" and changed:
                self.status_var.set("ROM 已更新（使用构建开始时快照，当前内容已变化）")
            elif action == "build" and changed:
                self.status_var.set("编译通过（使用构建开始时快照，当前内容已变化）")
            else:
                self.status_var.set("编译检查通过" if action == "build" else "ROM 已安全更新")
        else:
            self.status_var.set(f"构建失败（快照：{snapshot['display_path']}）")
            message = str(result.get("message") or "请查看下方日志和标红的源码行。")
            messagebox.showerror(
                "构建失败",
                message + "\n\n失败时不会覆盖 payload_rom.v。",
                parent=self,
            )
        if self._active_mode == "asm":
            self._schedule_preview()

    def _snapshot_matches_active_document(self, snapshot: dict[str, Any]) -> bool:
        if self._active_mode != snapshot.get("mode"):
            return False
        current = self.documents[self._active_mode].path
        original = snapshot.get("original_path")
        if current is None or original is None:
            return current is None and original is None
        return _path_key(current) == _path_key(Path(original))

    def _finish_preview(
        self,
        generation: int,
        snapshot: dict[str, Any],
        code: int,
        result: dict[str, Any],
        worker: threading.Thread,
    ) -> None:
        self._preview_workers.discard(worker)
        if generation != self._preview_generation or self._active_mode != "asm":
            return
        try:
            view = editor_support.parse_preview_json(result, generation=generation)
        except (RuntimeError, TypeError, ValueError) as exc:
            result = self._failure_result("preview", "asm", f"预览结果格式错误: {exc}")
            view = editor_support.parse_preview_json(result, generation=generation)
        if not editor_support.is_current_generation(
            view.generation, self._preview_generation
        ):
            return
        if view.ok and code == 0:
            result = dict(result)
            result["disassembly"] = {
                "current_source": view.current_source,
                "full_image": view.full_image,
            }
            self._apply_result(result, snapshot["revision"])
            self.status_var.set("汇编预览通过")
        else:
            self._show_preview_error(generation, result)

    def _show_preview_error(self, generation: int, result: dict[str, Any]) -> None:
        if generation != self._preview_generation or self._active_mode != "asm":
            return
        diagnostics = result.get("diagnostics") or []
        text = self._format_diagnostics(diagnostics)
        if not text:
            text = str(result.get("message") or "汇编预览失败。")
        # Never leave stale machine code visible after a syntax or ISA failure.
        self._result_disassembly = {"current_source": text, "full_image": text}
        self._result_revision = self._revision
        self._render_output()
        primary_source = result.get("primary_source") or result.get("_gui_primary_source")
        self._apply_diagnostic_lines(diagnostics, primary_source)
        self.output_status_var.set("预览失败")
        self.status_var.set("汇编有错误")

    def _apply_result(self, result: dict[str, Any], revision: int) -> None:
        disassembly = result.get("disassembly") or {}
        if isinstance(disassembly, str):
            current = full = disassembly
        elif isinstance(disassembly, dict):
            current = str(disassembly.get("current_source") or "")
            full = str(disassembly.get("full_image") or "")
        else:
            current = full = ""
        if not current:
            instructions = result.get("instructions") or []
            current = self._format_instructions(instructions)
        if not current and not bool(result.get("ok")):
            current = self._format_diagnostics(result.get("diagnostics") or [])
            if not current:
                current = str(result.get("message") or "构建失败。")
        if not full:
            full = current
        self._result_disassembly = {"current_source": current, "full_image": full}
        self._result_revision = revision
        self._render_output()
        if revision == self._revision:
            primary_source = result.get("primary_source") or result.get("_gui_primary_source")
            self._apply_diagnostic_lines(
                result.get("diagnostics") or [], primary_source
            )
            self.output_status_var.set("预览已更新" if self._active_mode == "asm" else "编译完成")
        else:
            self.editor.clear_error_lines()
            self.output_status_var.set("结果已过期")

    def _apply_diagnostic_lines(
        self,
        diagnostics: Iterable[dict[str, Any]],
        primary_source: str | Path | None,
    ) -> None:
        lines: list[int] = []
        primary_key = _source_path_key(primary_source) if primary_source else ""
        for item in diagnostics:
            line = item.get("line") if isinstance(item, dict) else None
            severity = str(item.get("severity") or "error") if isinstance(item, dict) else "error"
            source = str(item.get("source") or "") if isinstance(item, dict) else ""
            if not primary_key or not source or _source_path_key(source) != primary_key:
                continue
            if severity.lower() == "error" and isinstance(line, int) and line > 0:
                lines.append(line)
        self.editor.set_error_lines(lines)
        if lines:
            self.editor.goto_line(lines[0])

    @staticmethod
    def _format_diagnostics(diagnostics: Iterable[dict[str, Any]]) -> str:
        lines: list[str] = []
        for item in diagnostics:
            if not isinstance(item, dict):
                continue
            location = ""
            if item.get("source"):
                location = str(item["source"])
                if item.get("line"):
                    location += f":{item['line']}"
                location += ": "
            machine = f" {item['machine']}" if item.get("machine") else ""
            mnemonic = f" {item['mnemonic']}" if item.get("mnemonic") else ""
            reason = str(item.get("reason") or "未知错误")
            lines.append(f"{location}{str(item.get('severity') or 'error').upper()}:{machine}{mnemonic} {reason}".rstrip())
        return "\n".join(lines)

    @staticmethod
    def _format_instructions(instructions: Iterable[dict[str, Any]]) -> str:
        rows: list[str] = []
        for item in instructions:
            if not isinstance(item, dict):
                continue
            address = str(item.get("address") or "")
            machine = str(item.get("machine") or "")
            byte_text = str(item.get("bytes") or "")
            mnemonic = str(item.get("mnemonic") or "")
            operands = str(item.get("operands") or "")
            marker = "" if item.get("supported", True) else "  [不支持]"
            rows.append(
                f"{address:<12} | {machine:<10} | {byte_text:<11} | {mnemonic} {operands}{marker}".rstrip()
            )
        return "\n".join(rows)

    def _render_output(self) -> None:
        key = "current_source" if self.output_view_var.get() == "当前源码" else "full_image"
        text = self._result_disassembly.get(key, "")
        if not text:
            text = "汇编模式会在停止输入约 600 ms 后显示机器码；编译模式请点击“编译检查”。"
        self.output_text.configure(state=tk.NORMAL)
        self.output_text.delete("1.0", tk.END)
        self.output_text.insert("1.0", text)
        self.output_text.configure(state=tk.DISABLED)

    def _cancel_preview(self, invalidate: bool) -> None:
        if self._preview_after is not None:
            try:
                self.after_cancel(self._preview_after)
            except tk.TclError:
                pass
            self._preview_after = None
        if invalidate:
            self._preview_generation += 1
        with self._process_lock:
            process = self._preview_process
        _terminate_process_tree(process)

    def _cancel_build(self) -> None:
        with self._process_lock:
            self._build_generation += 1
            process = self._build_process
        _terminate_process_tree(process)
        with self._process_lock:
            if self._build_process is process:
                self._build_process = None
        self._build_in_progress = False
        self._set_build_controls(True)
        self.status_var.set("构建已取消")

    def _set_build_controls(self, enabled: bool) -> None:
        state = tk.NORMAL if enabled else tk.DISABLED
        self.build_button.configure(state=state)
        self.update_button.configure(state=state)
        self.compile_mode_button.configure(state=state)
        self.asm_mode_button.configure(state=state)
        for index in (0, 1, 3, 4):
            self.file_menu.entryconfigure(index, state=state)
        self.build_menu.entryconfigure(0, state=state)
        self.build_menu.entryconfigure(1, state=state)
        self.settings_menu.entryconfigure(0, state=state)
        if enabled:
            self._apply_mode_controls()
        else:
            self.language_box.configure(state=tk.DISABLED)
            self.advanced_check.configure(state=tk.DISABLED)

    def _clear_log(self) -> None:
        self.log.delete("1.0", tk.END)

    def _append_log(self, value: str) -> None:
        self.log.insert(tk.END, value)
        self.log.see(tk.END)

    def _post(self, callback: Callable[..., None], *args: Any) -> None:
        if self._closing:
            return
        self._ui_queue.put((callback, args))

    def _drain_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                callback, args = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback(*args)
            except tk.TclError:
                if not self._closing:
                    raise
        self.after(30, self._drain_ui_queue)

    def _show_help(self) -> None:
        messagebox.showinfo(
            "使用说明",
            (
                "编译模式支持裸机 C11 和 C++17；C++ 不支持异常、RTTI、动态内存和完整 STL。\n\n"
                "汇编模式会实时链接到 0x1c000000 后显示机器码。默认启动区为只读；勾选“高级修改启动代码”可解锁。\n\n"
                "正式构建始终重新执行 CPU 指令白名单检查，检查失败不会覆盖 payload_rom.v。"
            ),
            parent=self,
        )

    def _show_about(self) -> None:
        messagebox.showinfo(
            "关于",
            "LoongArch32 NAND 程序编辑器\n固定入口 0x1c000000，栈顶 0x1cfff000",
            parent=self,
        )

    def _on_close(self) -> None:
        if self._closing:
            return
        if self._build_in_progress:
            if not messagebox.askyesno(
                "构建仍在运行",
                "构建仍在运行。确定终止整个编译进程树并继续退出吗？",
                parent=self,
            ):
                return
            self._cancel_build()
        original_mode = self._active_mode
        for mode in ("compile", "asm"):
            if not self.documents[mode].dirty:
                continue
            if mode != self._active_mode:
                self._capture_active_document()
                self.mode_var.set(mode)
                self._active_mode = mode
                self._restore_active_document()
            if not self._confirm_replace_active():
                if original_mode != self._active_mode:
                    self.mode_var.set(original_mode)
                    self._active_mode = original_mode
                    self._restore_active_document()
                return
        self._save_settings(silent=True)
        self._closing = True
        self._cancel_preview(invalidate=True)
        with self._process_lock:
            processes = [self._build_process, self._preview_process]
        for process in processes:
            _terminate_process_tree(process)
        self.destroy()


def main() -> int:
    try:
        app = CompilerGui()
    except (RuntimeError, tk.TclError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
