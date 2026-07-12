#!/usr/bin/env python3
"""Pure editor helpers used by the Tk NAND_writer frontend.

The module intentionally contains no Tk objects.  Offsets are Python string
offsets, so a widget can convert a span with ``"1.0+%dc" % offset`` without
having to duplicate any lexer or editing rules.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tempfile
import os
from typing import Any, Iterable, Mapping, Sequence


COMPILER_DIR = Path(__file__).resolve().parent
SDK_CRT0 = COMPILER_DIR / "sdk" / "crt0.S"

MODE_COMPILE = "compile"
MODE_ASSEMBLY = "assembly"
LANG_C = "c"
LANG_CPP = "cpp"
LANG_ASM = "asm"

STARTUP_BEGIN_MARKER = (
    "// >>> NAND_WRITER_STARTUP_BEGIN (protected; generated from sdk/crt0.S) >>>"
)
STARTUP_END_MARKER = "// <<< NAND_WRITER_STARTUP_END <<<"
MAIN_BEGIN_MARKER = "// >>> NAND_WRITER_USER_MAIN_BEGIN >>>"
MAIN_END_MARKER = "// <<< NAND_WRITER_USER_MAIN_END <<<"

DEFAULT_ASM_MAIN = """\
    .section .text.main, \"ax\"
    .globl main
    .align 2
main:
    nop
1:
    b       1b
"""


class EditorSupportError(RuntimeError):
    """Base exception for editor file/template/preview errors."""


class SourceEncodingError(EditorSupportError):
    """Raised when source bytes are neither UTF-8 nor GB18030."""


class AssemblyTemplateError(EditorSupportError):
    """Raised for a missing or malformed canonical startup file."""


class PreviewFormatError(EditorSupportError):
    """Raised when a preview JSON result does not follow the public schema."""


@dataclass(frozen=True)
class SourceMode:
    editor_mode: str
    language: str

    def __post_init__(self) -> None:
        if self.editor_mode not in (MODE_COMPILE, MODE_ASSEMBLY):
            raise ValueError(f"unknown editor mode: {self.editor_mode}")
        if self.language not in (LANG_C, LANG_CPP, LANG_ASM):
            raise ValueError(f"unknown source language: {self.language}")
        if self.editor_mode == MODE_ASSEMBLY and self.language != LANG_ASM:
            raise ValueError("assembly mode requires language='asm'")
        if self.editor_mode == MODE_COMPILE and self.language == LANG_ASM:
            raise ValueError("compile mode requires C or C++")


@dataclass(frozen=True)
class SourceDocument:
    text: str
    encoding: str
    path: Path


@dataclass(frozen=True, order=True)
class HighlightSpan:
    start: int
    end: int
    kind: str

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ValueError("highlight span must have a non-empty positive range")


@dataclass(frozen=True)
class EditResult:
    text: str
    cursor: int
    selection_start: int | None = None
    selection_end: int | None = None
    handled: bool = True


@dataclass(frozen=True)
class AssemblyParts:
    startup: str
    main: str
    startup_range: tuple[int, int] | None
    main_range: tuple[int, int]
    protected: bool
    has_start: bool
    has_main: bool


@dataclass(frozen=True)
class AssemblyImport:
    document: str
    advanced: bool


@dataclass(frozen=True)
class DisassemblyRow:
    address: int
    word: int
    mnemonic: str
    operands: str = ""
    source: str = ""
    line: int | None = None
    supported: bool = True
    reason: str = ""

    @property
    def little_endian_bytes(self) -> str:
        return self.word.to_bytes(4, byteorder="little", signed=False).hex(" ")


@dataclass(frozen=True)
class PreviewDiagnostic:
    message: str
    severity: str = "error"
    stage: str = ""
    source: str = ""
    line: int | None = None
    address: int | None = None
    word: int | None = None
    mnemonic: str = ""
    reason: str = ""


@dataclass(frozen=True)
class PreviewView:
    ok: bool
    generation: int | None
    language: str
    message: str
    current_source: str
    full_image: str
    rows: tuple[DisassemblyRow, ...]
    diagnostics: tuple[PreviewDiagnostic, ...]
    error_lines: tuple[int, ...]


_EXTENSION_MODES = {
    ".c": SourceMode(MODE_COMPILE, LANG_C),
    ".h": SourceMode(MODE_COMPILE, LANG_C),
    ".cpp": SourceMode(MODE_COMPILE, LANG_CPP),
    ".cc": SourceMode(MODE_COMPILE, LANG_CPP),
    ".cxx": SourceMode(MODE_COMPILE, LANG_CPP),
    ".c++": SourceMode(MODE_COMPILE, LANG_CPP),
    ".hpp": SourceMode(MODE_COMPILE, LANG_CPP),
    ".hh": SourceMode(MODE_COMPILE, LANG_CPP),
    ".hxx": SourceMode(MODE_COMPILE, LANG_CPP),
    ".s": SourceMode(MODE_ASSEMBLY, LANG_ASM),
    ".asm": SourceMode(MODE_ASSEMBLY, LANG_ASM),
}


def _coerce_mode(value: SourceMode | str | None) -> SourceMode:
    if isinstance(value, SourceMode):
        return value
    normalized = (value or LANG_C).strip().lower()
    if normalized in (LANG_ASM, MODE_ASSEMBLY, "assembly mode", "汇编"):
        return SourceMode(MODE_ASSEMBLY, LANG_ASM)
    if normalized in (LANG_CPP, "c++", "cc", "cxx"):
        return SourceMode(MODE_COMPILE, LANG_CPP)
    return SourceMode(MODE_COMPILE, LANG_C)


def detect_source_mode(
    path: str | Path, current: SourceMode | str | None = None,
) -> SourceMode:
    """Return the mode implied by *path*; .txt/unknown keep *current*.

    ``Path.suffix.lower()`` deliberately treats both ``.s`` and GNU ``.S``
    as assembly sources.
    """

    fallback = _coerce_mode(current)
    suffix = Path(path).suffix.lower()
    if suffix == ".txt" or not suffix:
        return fallback
    return _EXTENSION_MODES.get(suffix, fallback)


def detect_language(path: str | Path, current: str = LANG_C) -> str:
    """Convenience wrapper returning only ``c``, ``cpp`` or ``asm``."""

    return detect_source_mode(path, current).language


mode_for_path = detect_source_mode


def decode_source_bytes(data: bytes) -> tuple[str, str]:
    """Decode UTF-8 (with optional BOM), then fall back to GB18030."""

    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise SourceEncodingError(f"invalid UTF-8 BOM source: {exc}") from exc
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030"), "gb18030"
        except UnicodeDecodeError as exc:
            raise SourceEncodingError(
                "source is neither valid UTF-8 nor valid GB18030"
            ) from exc


def encode_source_text(text: str, encoding: str = "utf-8") -> bytes:
    normalized = encoding.lower().replace("_", "-")
    aliases = {
        "utf8": "utf-8", "utf-8": "utf-8",
        "utf8-sig": "utf-8-sig", "utf-8-sig": "utf-8-sig",
        "gb-18030": "gb18030", "gb18030": "gb18030",
    }
    codec = aliases.get(normalized)
    if codec is None:
        raise SourceEncodingError(
            "source encoding must be utf-8, utf-8-sig, or gb18030"
        )
    try:
        return text.encode(codec)
    except UnicodeEncodeError as exc:
        raise SourceEncodingError(f"text cannot be encoded as {codec}: {exc}") from exc


def read_source(path: str | Path) -> SourceDocument:
    source_path = Path(path)
    try:
        data = source_path.read_bytes()
    except OSError as exc:
        raise EditorSupportError(f"cannot read source file {source_path}: {exc}") from exc
    text, encoding = decode_source_bytes(data)
    return SourceDocument(text=text, encoding=encoding, path=source_path.resolve())


def write_source(
    path: str | Path, text: str, encoding: str = "utf-8",
) -> SourceDocument:
    """Atomically write a source document and return its normalized metadata."""

    destination = Path(path).resolve()
    data = encode_source_text(text, encoding)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=destination.name + ".", suffix=".tmp", dir=destination.parent,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, destination)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return SourceDocument(text=text, encoding=encoding, path=destination)


read_source_file = read_source
write_source_file = write_source


_C_KEYWORDS = frozenset(
    "alignas alignof asm auto break case catch class concept const consteval "
    "constexpr constinit const_cast continue co_await co_return co_yield decltype "
    "default delete do dynamic_cast else enum explicit export extern false for friend "
    "goto if inline mutable namespace new noexcept nullptr operator private protected "
    "public register reinterpret_cast requires return sizeof static static_assert "
    "static_cast struct switch template this thread_local throw true try typedef "
    "typeid typename union using virtual volatile while _Alignas _Alignof _Atomic "
    "_Generic _Noreturn _Static_assert _Thread_local".split()
)
_C_TYPES = frozenset(
    "bool char char8_t char16_t char32_t double float int long short signed unsigned "
    "void wchar_t size_t int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t "
    "uint64_t intptr_t uintptr_t".split()
)
_IDENT_RE = re.compile(r"\b[A-Za-z_]\w*\b")
_NUMBER_RE = re.compile(
    r"(?<![\w.])(?:0[xX][0-9a-fA-F](?:'?[0-9a-fA-F])*|"
    r"0[bB][01](?:'?[01])*|(?:\d(?:'?\d)*)?(?:\.\d(?:'?\d)*)"
    r"(?:[eE][+-]?\d+)?|\d(?:'?\d)*(?:[eE][+-]?\d+)?)"
    r"(?:[uUlLfF]|ll|LL|ull|ULL|llu|LLU)*(?![\w.])"
)


def _line_prefix_is_space(text: str, index: int) -> bool:
    line_start = text.rfind("\n", 0, index) + 1
    return not text[line_start:index].strip()


def _scan_quoted(text: str, quote_index: int, quote: str) -> int:
    index = quote_index + 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == quote:
            return index + 1
        if text[index] == "\n" and quote in ("'", '"'):
            return index
        index += 1
    return len(text)


def _scan_c_protected(text: str) -> list[HighlightSpan]:
    spans: list[HighlightSpan] = []
    index = 0
    while index < len(text):
        if text.startswith("//", index):
            end = text.find("\n", index)
            end = len(text) if end < 0 else end
            spans.append(HighlightSpan(index, end, "comment"))
            index = end
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            end = len(text) if end < 0 else end + 2
            spans.append(HighlightSpan(index, end, "comment"))
            index = end
            continue
        if text[index] == "#" and _line_prefix_is_space(text, index):
            end = index
            while True:
                newline = text.find("\n", end)
                if newline < 0:
                    end = len(text)
                    break
                stripped = text[end:newline].rstrip()
                end = newline + 1
                if not stripped.endswith("\\"):
                    break
            spans.append(HighlightSpan(index, end, "preprocessor"))
            index = end
            continue

        raw_match = re.match(r'(?:u8|u|U|L)?R"([^\s\\()]*)\(', text[index:])
        if raw_match and len(raw_match.group(1)) <= 16:
            delimiter = raw_match.group(1)
            terminator = ")" + delimiter + '"'
            content_start = index + raw_match.end()
            found = text.find(terminator, content_start)
            end = len(text) if found < 0 else found + len(terminator)
            spans.append(HighlightSpan(index, end, "string"))
            index = end
            continue

        literal_match = re.match(r"(?:u8|u|U|L)?(['\"])", text[index:])
        if literal_match:
            quote_index = index + literal_match.end() - 1
            end = _scan_quoted(text, quote_index, literal_match.group(1))
            spans.append(HighlightSpan(
                index, end, "char" if literal_match.group(1) == "'" else "string",
            ))
            index = end
            continue
        index += 1
    return spans


def _unprotected_ranges(length: int, protected: Sequence[HighlightSpan]):
    cursor = 0
    for span in sorted(protected):
        if cursor < span.start:
            yield cursor, span.start
        cursor = max(cursor, span.end)
    if cursor < length:
        yield cursor, length


def _highlight_c(text: str) -> list[HighlightSpan]:
    spans = _scan_c_protected(text)
    for start, end in _unprotected_ranges(len(text), spans):
        chunk = text[start:end]
        for match in _IDENT_RE.finditer(chunk):
            token = match.group(0)
            if token in _C_KEYWORDS:
                kind = "keyword"
            elif token in _C_TYPES:
                kind = "type"
            else:
                continue
            spans.append(HighlightSpan(start + match.start(), start + match.end(), kind))
        for match in _NUMBER_RE.finditer(chunk):
            spans.append(HighlightSpan(
                start + match.start(), start + match.end(), "number",
            ))
    return sorted(spans)


_ASM_REGISTER_RE = re.compile(
    r"\$(?:r(?:[12]?\d|3[01])|f(?:[12]?\d|3[01])|fcc[0-7]|"
    r"zero|ra|tp|sp|fp|a[0-7]|t[0-8]|s[0-9])\b",
    re.IGNORECASE,
)
_ASM_NUMBER_RE = re.compile(
    r"(?<![\w.])(?:[-+]?0[xX][0-9a-fA-F]+|[-+]?0[bB][01]+|[-+]?\d+)(?![\w.])"
)
_ASM_DIRECTIVE_RE = re.compile(r"(?<![\w.])\.[A-Za-z_][\w.]*")
_ASM_LABEL_RE = re.compile(r"^[ \t]*([A-Za-z_.$][\w.$]*|\d+):", re.MULTILINE)


def _scan_asm_protected(text: str) -> list[HighlightSpan]:
    spans: list[HighlightSpan] = []
    line_start = 0
    while line_start < len(text):
        newline = text.find("\n", line_start)
        line_end = len(text) if newline < 0 else newline
        index = line_start
        while index < line_end:
            if text.startswith("//", index) or text[index] == "#":
                spans.append(HighlightSpan(index, line_end, "comment"))
                break
            if text[index] == ";" and not text[line_start:index].strip():
                spans.append(HighlightSpan(index, line_end, "comment"))
                break
            if text[index] in ("'", '"'):
                end = min(_scan_quoted(text, index, text[index]), line_end)
                if end <= index:
                    end = line_end
                spans.append(HighlightSpan(
                    index, end, "char" if text[index] == "'" else "string",
                ))
                index = end
                continue
            index += 1
        if newline < 0:
            break
        line_start = newline + 1
    return spans


def _highlight_asm(text: str) -> list[HighlightSpan]:
    spans = _scan_asm_protected(text)
    protected = tuple(spans)
    occupied = bytearray(len(text))

    def reserve(start: int, end: int) -> bool:
        if any(occupied[start:end]):
            return False
        occupied[start:end] = b"\x01" * (end - start)
        return True

    for span in protected:
        occupied[span.start:span.end] = b"\x01" * (span.end - span.start)

    for regex, kind in (
        (_ASM_LABEL_RE, "label"),
        (_ASM_DIRECTIVE_RE, "directive"),
        (_ASM_REGISTER_RE, "register"),
        (_ASM_NUMBER_RE, "number"),
    ):
        for match in regex.finditer(text):
            if kind == "label":
                candidate = (match.start(1), match.end(0))
            else:
                candidate = match.span()
            if reserve(*candidate):
                spans.append(HighlightSpan(candidate[0], candidate[1], kind))

    # The first non-directive token after an optional label is the mnemonic.
    comment_spans = [span for span in protected if span.kind == "comment"]
    comment_index = 0
    line_start = 0
    while line_start < len(text):
        newline = text.find("\n", line_start)
        line_end = len(text) if newline < 0 else newline
        visible_end = line_end
        while (
            comment_index < len(comment_spans)
            and comment_spans[comment_index].end <= line_start
        ):
            comment_index += 1
        if comment_index < len(comment_spans):
            comment = comment_spans[comment_index]
            if line_start <= comment.start < line_end:
                visible_end = comment.start
        line = text[line_start:visible_end]
        match = re.match(
            r"[ \t]*(?:(?:[A-Za-z_.$][\w.$]*|\d+):[ \t]*)?"
            r"([A-Za-z_][\w.]*)",
            line,
        )
        if match:
            candidate = (line_start + match.start(1), line_start + match.end(1))
            if reserve(*candidate):
                spans.append(HighlightSpan(candidate[0], candidate[1], "instruction"))
        if newline < 0:
            break
        line_start = newline + 1
    return sorted(spans)


def normalize_language(language: str) -> str:
    value = language.strip().lower()
    if value in ("c++", "cc", "cxx", "hpp"):
        return LANG_CPP
    if value in ("s", "assembly", "loongarch", "loongarch-asm"):
        return LANG_ASM
    if value in (LANG_C, LANG_CPP, LANG_ASM):
        return value
    raise ValueError(f"unknown source language: {language}")


def highlight_spans(text: str, language: str) -> list[HighlightSpan]:
    """Return non-overlapping lexical spans for C/C++ or GNU assembly."""

    normalized = normalize_language(language)
    return _highlight_asm(text) if normalized == LANG_ASM else _highlight_c(text)


PAIR_MAP = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'"}
CLOSING_CHARS = frozenset(PAIR_MAP.values())


def matching_pair(character: str) -> str | None:
    return PAIR_MAP.get(character)


def apply_auto_pair(
    text: str, start: int, end: int, typed: str,
) -> EditResult:
    """Apply one typed character to a buffer with editor-style pairing."""

    if not 0 <= start <= end <= len(text):
        raise ValueError("selection is outside the source buffer")
    if len(typed) != 1:
        replacement = text[:start] + typed + text[end:]
        return EditResult(replacement, start + len(typed))

    if start == end and typed in CLOSING_CHARS and text[start:start + 1] == typed:
        return EditResult(text, start + 1)

    closing = matching_pair(typed)
    if closing is not None:
        selected = text[start:end]
        replacement = text[:start] + typed + selected + closing + text[end:]
        if selected:
            return EditResult(
                replacement, start + 1, start + 1, end + 1,
            )
        return EditResult(replacement, start + 1)

    replacement = text[:start] + typed + text[end:]
    return EditResult(replacement, start + 1)


auto_pair_edit = apply_auto_pair


def apply_pair_backspace(text: str, cursor: int) -> EditResult:
    if not 0 <= cursor <= len(text):
        raise ValueError("cursor is outside the source buffer")
    if cursor == 0:
        return EditResult(text, cursor, handled=False)
    previous = text[cursor - 1]
    if matching_pair(previous) == text[cursor:cursor + 1]:
        return EditResult(text[:cursor - 1] + text[cursor + 1:], cursor - 1)
    return EditResult(text[:cursor - 1] + text[cursor:], cursor - 1)


def _leading_whitespace(line: str) -> str:
    match = re.match(r"[ \t]*", line)
    return match.group(0) if match else ""


def indent_for_newline(
    text: str, cursor: int, language: str = LANG_C, indent_unit: str = "    ",
) -> str:
    if not 0 <= cursor <= len(text):
        raise ValueError("cursor is outside the source buffer")
    normalized = normalize_language(language)
    line_start = text.rfind("\n", 0, cursor) + 1
    before = text[line_start:cursor]
    base = _leading_whitespace(before)
    stripped = before.rstrip()
    if normalized in (LANG_C, LANG_CPP):
        if stripped.endswith("{"):
            return base + indent_unit
        if stripped.lstrip().startswith("}"):
            return base[:-len(indent_unit)] if base.endswith(indent_unit) else ""
        return base
    if stripped.endswith(":"):
        return base + indent_unit
    return base


def apply_newline_indent(
    text: str, cursor: int, language: str = LANG_C, indent_unit: str = "    ",
) -> EditResult:
    normalized = normalize_language(language)
    line_start = text.rfind("\n", 0, cursor) + 1
    before = text[line_start:cursor]
    line_end = text.find("\n", cursor)
    line_end = len(text) if line_end < 0 else line_end
    after = text[cursor:line_end]
    indentation = indent_for_newline(text, cursor, normalized, indent_unit)
    base = _leading_whitespace(before)
    if (
        normalized in (LANG_C, LANG_CPP)
        and before.rstrip().endswith("{")
        and after.lstrip().startswith("}")
    ):
        insertion = "\n" + indentation + "\n" + base
        return EditResult(
            text[:cursor] + insertion + text[cursor:],
            cursor + 1 + len(indentation),
        )
    insertion = "\n" + indentation
    return EditResult(text[:cursor] + insertion + text[cursor:], cursor + len(insertion))


def shift_indentation(
    text: str, start: int, end: int, direction: int = 1,
    indent_unit: str = "    ",
) -> EditResult:
    """Indent or outdent every selected line and select the resulting block."""

    if direction not in (-1, 1):
        raise ValueError("indent direction must be -1 or 1")
    if not 0 <= start <= end <= len(text):
        raise ValueError("selection is outside the source buffer")
    block_start = text.rfind("\n", 0, start) + 1
    if end > block_start and text[end - 1:end] == "\n":
        block_end = end - 1
    else:
        newline = text.find("\n", end)
        block_end = len(text) if newline < 0 else newline
    block = text[block_start:block_end]
    lines = block.split("\n")
    transformed: list[str] = []
    for line in lines:
        if direction > 0:
            transformed.append(indent_unit + line)
        elif line.startswith("\t"):
            transformed.append(line[1:])
        else:
            remove = min(len(line) - len(line.lstrip(" ")), len(indent_unit))
            transformed.append(line[remove:])
    replacement = "\n".join(transformed)
    result = text[:block_start] + replacement + text[block_end:]
    return EditResult(
        result, block_start + len(replacement), block_start,
        block_start + len(replacement),
    )


indent_lines = shift_indentation


_START_LABEL_RE = re.compile(r"(?m)^[ \t]*_start[ \t]*:")
_MAIN_LABEL_RE = re.compile(r"(?m)^[ \t]*main[ \t]*:")


def has_assembly_label(source: str, label: str) -> bool:
    if not re.fullmatch(r"[A-Za-z_.$][\w.$]*", label):
        raise ValueError(f"invalid assembly label: {label}")
    return re.search(rf"(?m)^[ \t]*{re.escape(label)}[ \t]*:", source) is not None


def load_canonical_startup(crt0_path: str | Path | None = None) -> str:
    """Read sdk/crt0.S at call time; it is the single startup source of truth."""

    path = SDK_CRT0 if crt0_path is None else Path(crt0_path)
    try:
        # Source files commonly have CRLF on Windows.  The template itself is
        # assembled in memory and uses LF consistently so offsets and Tk line
        # numbers remain deterministic on every host.
        startup = read_source(path).text.replace("\r\n", "\n").replace("\r", "\n").strip()
    except EditorSupportError as exc:
        raise AssemblyTemplateError(str(exc)) from exc
    if not _START_LABEL_RE.search(startup):
        raise AssemblyTemplateError(f"canonical startup has no _start label: {path}")
    if not re.search(r"(?m)^[ \t]*(?:bl|jirl)[ \t]+main(?:\s|$)", startup):
        raise AssemblyTemplateError(f"canonical startup does not call main: {path}")
    return startup


def _ensure_main_region(user_main: str) -> str:
    body = user_main.strip()
    if not body:
        return DEFAULT_ASM_MAIN.strip()
    if _MAIN_LABEL_RE.search(body):
        return body
    indented = "\n".join(
        line if not line.strip() else "    " + line.lstrip()
        for line in body.splitlines()
    )
    return (
        '    .section .text.main, "ax"\n'
        "    .globl main\n"
        "    .align 2\n"
        "main:\n" + indented
    ).strip()


def compose_assembly_source(startup: str, user_main: str) -> str:
    canonical = startup.strip()
    if not _START_LABEL_RE.search(canonical):
        raise AssemblyTemplateError("assembly startup has no _start label")
    main = _ensure_main_region(user_main)
    return (
        f"{STARTUP_BEGIN_MARKER}\n{canonical}\n{STARTUP_END_MARKER}\n\n"
        f"{MAIN_BEGIN_MARKER}\n{main}\n{MAIN_END_MARKER}\n"
    )


def default_assembly_source(crt0_path: str | Path | None = None) -> str:
    return compose_assembly_source(load_canonical_startup(crt0_path), DEFAULT_ASM_MAIN)


def _content_bounds(source: str, begin_marker: str, end_marker: str) -> tuple[int, int]:
    begin = source.find(begin_marker)
    end = source.find(end_marker)
    if begin < 0 or end < 0 or end <= begin:
        raise AssemblyTemplateError(f"missing or misordered assembly marker: {begin_marker}")
    content_start = source.find("\n", begin + len(begin_marker))
    if content_start < 0:
        raise AssemblyTemplateError(f"marker has no content: {begin_marker}")
    return content_start + 1, end


def split_assembly_source(source: str) -> AssemblyParts:
    """Split a protected editor document or an imported advanced source."""

    marked = STARTUP_BEGIN_MARKER in source or STARTUP_END_MARKER in source
    if marked:
        startup_start, startup_end = _content_bounds(
            source, STARTUP_BEGIN_MARKER, STARTUP_END_MARKER,
        )
        main_start, main_end = _content_bounds(source, MAIN_BEGIN_MARKER, MAIN_END_MARKER)
        startup = source[startup_start:startup_end].strip()
        main = source[main_start:main_end].strip()
        return AssemblyParts(
            startup=startup,
            main=main,
            # The protected prefix includes both startup delimiters and the
            # user-main begin marker.  The only editable bytes in standard
            # mode are therefore exactly main_range.
            startup_range=(0, main_start),
            main_range=(main_start, main_end),
            protected=True,
            has_start=bool(_START_LABEL_RE.search(startup)),
            has_main=bool(_MAIN_LABEL_RE.search(main)),
        )

    start_match = _START_LABEL_RE.search(source)
    main_match = _MAIN_LABEL_RE.search(source)
    if start_match and main_match:
        main_line_start = source.rfind("\n", 0, main_match.start()) + 1
        # Keep a user main section declaration/global/alignment with main when
        # leaving advanced mode.  Only declarations after _start can qualify,
        # otherwise crt0's own .text.start directive would be copied into the
        # user region and duplicate the canonical startup.
        prefix_after_start = source[start_match.end():main_line_start]
        section_matches = list(re.finditer(
            r"(?m)^[ \t]*\.section\b[^\n]*(?:\n|$)", prefix_after_start,
        ))
        global_matches = list(re.finditer(
            r"(?m)^[ \t]*\.(?:globl|global)[ \t]+main\b[^\n]*(?:\n|$)",
            prefix_after_start,
        ))
        candidates = section_matches or global_matches
        if candidates:
            # Use the last section (or main global declaration when there is
            # no section) before main; earlier text may still belong to crt0.
            main_line_start = start_match.end() + candidates[-1].start()
        return AssemblyParts(
            startup=source[:main_line_start].rstrip(),
            main=source[main_line_start:].strip(),
            startup_range=None,
            main_range=(main_line_start, len(source)),
            protected=False,
            has_start=True,
            has_main=True,
        )
    if main_match:
        return AssemblyParts(
            startup="", main=source.strip(), startup_range=None,
            main_range=(0, len(source)), protected=False,
            has_start=False, has_main=True,
        )
    if start_match:
        return AssemblyParts(
            startup=source.strip(), main=DEFAULT_ASM_MAIN.strip(), startup_range=None,
            main_range=(len(source), len(source)), protected=False,
            has_start=True, has_main=False,
        )
    return AssemblyParts(
        startup="", main=_ensure_main_region(source), startup_range=None,
        main_range=(0, len(source)), protected=False,
        has_start=False, has_main=False,
    )


def startup_readonly_range(source: str) -> tuple[int, int] | None:
    return split_assembly_source(source).startup_range


def assembly_readonly_ranges(source: str) -> tuple[tuple[int, int], ...]:
    """Return every non-editable range in a protected assembly document."""

    parts = split_assembly_source(source)
    if not parts.protected or parts.startup_range is None:
        return ()
    ranges = [parts.startup_range]
    if parts.main_range[1] < len(source):
        ranges.append((parts.main_range[1], len(source)))
    return tuple(ranges)


def reset_standard_startup(
    source: str, crt0_path: str | Path | None = None,
) -> str:
    """Restore canonical startup while preserving the current main region."""

    parts = split_assembly_source(source)
    return compose_assembly_source(load_canonical_startup(crt0_path), parts.main)


def prepare_imported_assembly(
    source: str, crt0_path: str | Path | None = None,
) -> AssemblyImport:
    """Import full sources as advanced; otherwise wrap code with canonical crt0."""

    if _START_LABEL_RE.search(source):
        return AssemblyImport(document=source, advanced=True)
    return AssemblyImport(
        document=compose_assembly_source(load_canonical_startup(crt0_path), source),
        advanced=False,
    )


# This convenience constant is generated from sdk/crt0.S at import time.  GUI
# reset/new operations should call default_assembly_source(), which reads crt0.S
# again and therefore cannot drift from an updated SDK startup.
DEFAULT_ASM_TEMPLATE = default_assembly_source()


_OBJDUMP_ROW_RE = re.compile(
    r"^\s*([0-9a-fA-F]+):\s+([0-9a-fA-F]{8})\s+"
    r"([^\s#]+)(?:\s+(.*?))?\s*$"
)


def parse_disassembly_rows(text: str) -> list[DisassemblyRow]:
    rows: list[DisassemblyRow] = []
    for line in text.splitlines():
        match = _OBJDUMP_ROW_RE.match(line)
        if not match:
            continue
        rows.append(DisassemblyRow(
            address=int(match.group(1), 16),
            word=int(match.group(2), 16),
            mnemonic=match.group(3),
            operands=(match.group(4) or "").strip(),
        ))
    return rows


def format_instruction_rows(
    rows: Iterable[DisassemblyRow], include_header: bool = True,
) -> str:
    lines = []
    if include_header:
        lines.extend([
            "地址       | 机器码   | 小端字节    | 助记符",
            "-----------+----------+-------------+------------------------------",
        ])
    for row in rows:
        instruction = row.mnemonic
        if row.operands:
            instruction += " " + row.operands
        lines.append(
            f"0x{row.address:08x} | 0x{row.word:08x} | "
            f"{row.little_endian_bytes} | {instruction}"
        )
    return "\n".join(lines)


def format_disassembly(text: str, include_header: bool = True) -> str:
    return format_instruction_rows(parse_disassembly_rows(text), include_header)


def _integer(value: Any, field: str, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool):
        raise PreviewFormatError(f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError as exc:
            raise PreviewFormatError(f"invalid integer in {field}: {value}") from exc
    raise PreviewFormatError(f"{field} must be an integer")


def _preview_row(item: Mapping[str, Any]) -> DisassemblyRow:
    address = _integer(item.get("address"), "instructions.address")
    word_value = item.get("machine", item.get("word"))
    word = _integer(word_value, "instructions.machine")
    assert address is not None and word is not None
    if not 0 <= address <= 0xFFFFFFFF or not 0 <= word <= 0xFFFFFFFF:
        raise PreviewFormatError("instruction address and machine word must be 32-bit")
    supported = item.get("supported")
    if not isinstance(supported, bool):
        raise PreviewFormatError("instructions.supported must be a boolean")
    line = _integer(item.get("line"), "instructions.line", allow_none=True)
    return DisassemblyRow(
        address=address,
        word=word,
        mnemonic=str(item.get("mnemonic", "")).strip() or "<unknown>",
        operands=str(item.get("operands", "")).strip(),
        source=str(item.get("source", "")),
        line=line,
        supported=supported,
        reason=str(item.get("reason", "")),
    )


def _preview_diagnostic(item: Any) -> PreviewDiagnostic:
    if isinstance(item, str):
        return PreviewDiagnostic(message=item, reason=item)
    if not isinstance(item, Mapping):
        raise PreviewFormatError("each preview diagnostic must be an object or string")
    severity_value = item.get("severity", "error")
    if not isinstance(severity_value, str) or not severity_value.strip():
        raise PreviewFormatError("diagnostics.severity must be a non-empty string")
    severity = severity_value.strip().lower()
    if severity not in ("error", "warning", "info"):
        raise PreviewFormatError(f"unsupported diagnostics.severity: {severity_value}")
    reason = str(item.get("reason", "")).strip()
    message = str(item.get("message", "")).strip() or reason or "unknown error"
    return PreviewDiagnostic(
        message=message,
        severity=severity,
        stage=str(item.get("stage", "")),
        source=str(item.get("source", "")),
        line=_integer(item.get("line"), "diagnostics.line", allow_none=True),
        address=_integer(item.get("address"), "diagnostics.address", allow_none=True),
        word=_integer(
            item.get("machine", item.get("word")),
            "diagnostics.machine", allow_none=True,
        ),
        mnemonic=str(item.get("mnemonic", "")),
        reason=reason,
    )


def parse_preview_json(
    payload: str | bytes | Mapping[str, Any], generation: int | None = None,
) -> PreviewView:
    """Parse backend ``schema_version=1`` JSON into GUI-ready immutable data.

    Failed results intentionally return an empty ``current_source`` so the GUI
    cannot accidentally leave stale valid machine code visible.
    """

    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise PreviewFormatError(f"preview JSON is not UTF-8: {exc}") from exc
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise PreviewFormatError(f"invalid preview JSON: {exc}") from exc
    else:
        data = payload
    if not isinstance(data, Mapping):
        raise PreviewFormatError("preview result must be a JSON object")
    schema = data.get("schema_version")
    if isinstance(schema, bool) or schema != 1:
        raise PreviewFormatError(f"unsupported preview schema_version: {schema}")
    if not isinstance(data.get("ok"), bool):
        raise PreviewFormatError("preview result is missing boolean field 'ok'")
    if data.get("command") != "preview":
        raise PreviewFormatError("preview result command must be 'preview'")
    if data.get("language") != LANG_ASM:
        raise PreviewFormatError("preview result language must be 'asm'")

    raw_rows = data.get("instructions", [])
    raw_diagnostics = data.get("diagnostics", [])
    if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes)):
        raise PreviewFormatError("preview instructions must be an array")
    if not isinstance(raw_diagnostics, Sequence) or isinstance(
        raw_diagnostics, (str, bytes)
    ):
        raise PreviewFormatError("preview diagnostics must be an array")
    rows = tuple(
        _preview_row(item) if isinstance(item, Mapping) else
        (_ for _ in ()).throw(PreviewFormatError("each instruction must be an object"))
        for item in raw_rows
    )
    diagnostics = tuple(_preview_diagnostic(item) for item in raw_diagnostics)
    error_diagnostics = tuple(
        item for item in diagnostics if item.severity == "error"
    )

    disassembly = data.get("disassembly", {})
    if isinstance(disassembly, str):
        disassembly = {"full_image": disassembly}
    if not isinstance(disassembly, Mapping):
        raise PreviewFormatError("preview disassembly must be an object")
    formatted_rows = format_instruction_rows(rows) if rows else ""
    supplied_current = str(disassembly.get("current_source", ""))
    current = supplied_current or formatted_rows
    ok = data["ok"]
    if ok and error_diagnostics:
        raise PreviewFormatError("successful preview cannot contain error diagnostics")
    if ok and any(not row.supported for row in rows):
        raise PreviewFormatError("successful preview cannot contain unsupported instructions")
    if not ok and not error_diagnostics:
        raise PreviewFormatError("failed preview must contain an error diagnostic")
    if not ok:
        current = ""
    full_image = str(disassembly.get("full_image", ""))

    result_generation = generation
    if "generation" in data:
        parsed_generation = _integer(data["generation"], "generation")
        assert parsed_generation is not None
        result_generation = parsed_generation
    error_lines = {
        item.line for item in diagnostics
        if item.severity.lower() == "error" and item.line is not None and item.line > 0
    }
    error_lines.update(
        row.line for row in rows
        if not row.supported and row.line is not None and row.line > 0
    )
    return PreviewView(
        ok=ok,
        generation=result_generation,
        language=str(data.get("language", "")),
        message=str(data.get("message", "")),
        current_source=current,
        full_image=full_image,
        rows=rows,
        diagnostics=diagnostics,
        error_lines=tuple(sorted(error_lines)),
    )


format_preview_json = parse_preview_json


def is_current_generation(
    result_generation: int | None, current_generation: int | None,
) -> bool:
    """True only when an asynchronous result belongs to the current request."""

    if isinstance(result_generation, bool) or isinstance(current_generation, bool):
        return False
    return result_generation == current_generation


def should_apply_preview(result: PreviewView, current_generation: int | None) -> bool:
    return is_current_generation(result.generation, current_generation)


__all__ = [
    "AssemblyImport", "AssemblyParts", "AssemblyTemplateError",
    "DEFAULT_ASM_MAIN", "DEFAULT_ASM_TEMPLATE", "DisassemblyRow", "EditResult",
    "EditorSupportError", "HighlightSpan", "LANG_ASM", "LANG_C", "LANG_CPP",
    "MAIN_BEGIN_MARKER", "MAIN_END_MARKER", "MODE_ASSEMBLY", "MODE_COMPILE",
    "PreviewDiagnostic", "PreviewFormatError", "PreviewView", "SDK_CRT0",
    "STARTUP_BEGIN_MARKER", "STARTUP_END_MARKER", "SourceDocument",
    "SourceEncodingError", "SourceMode", "apply_auto_pair", "apply_newline_indent",
    "apply_pair_backspace", "auto_pair_edit", "compose_assembly_source",
    "assembly_readonly_ranges",
    "decode_source_bytes", "default_assembly_source", "detect_language",
    "detect_source_mode", "encode_source_text", "format_disassembly",
    "format_instruction_rows", "format_preview_json", "has_assembly_label",
    "highlight_spans", "indent_for_newline", "indent_lines",
    "is_current_generation", "load_canonical_startup", "matching_pair",
    "mode_for_path", "normalize_language", "parse_disassembly_rows",
    "parse_preview_json", "prepare_imported_assembly", "read_source",
    "read_source_file", "reset_standard_startup", "shift_indentation",
    "should_apply_preview", "split_assembly_source", "startup_readonly_range",
    "write_source", "write_source_file",
]
