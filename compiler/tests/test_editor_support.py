from pathlib import Path
import json
import sys
import tempfile
import time
import unittest


COMPILER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COMPILER_DIR))

import editor_support as es


def tokens(text, spans, kind):
    return [text[span.start:span.end] for span in spans if span.kind == kind]


class ModeTests(unittest.TestCase):
    def test_compiled_language_extensions(self):
        self.assertEqual(es.detect_source_mode("demo.c"), es.SourceMode("compile", "c"))
        self.assertEqual(es.detect_source_mode("demo.h").language, "c")
        for name in ("demo.cpp", "demo.cc", "demo.cxx", "demo.c++", "demo.hpp"):
            with self.subTest(name=name):
                self.assertEqual(es.detect_source_mode(name).language, "cpp")

    def test_assembly_extensions_are_case_insensitive(self):
        for name in ("demo.s", "demo.S", "demo.asm", "DEMO.ASM"):
            with self.subTest(name=name):
                mode = es.detect_source_mode(name)
                self.assertEqual((mode.editor_mode, mode.language), ("assembly", "asm"))

    def test_text_and_unknown_keep_current_mode(self):
        current = es.SourceMode("compile", "cpp")
        self.assertIs(es.detect_source_mode("notes.txt", current), current)
        self.assertIs(es.detect_source_mode("notes.xyz", current), current)
        self.assertEqual(es.detect_language("snippet.txt", "asm"), "asm")

    def test_language_aliases(self):
        self.assertEqual(es.normalize_language("C++"), "cpp")
        self.assertEqual(es.normalize_language("LoongArch-asm"), "asm")
        with self.assertRaises(ValueError):
            es.normalize_language("python")


class EncodingTests(unittest.TestCase):
    def test_utf8_and_utf8_bom_decode(self):
        self.assertEqual(es.decode_source_bytes("你好".encode("utf-8")), ("你好", "utf-8"))
        text, encoding = es.decode_source_bytes("你好".encode("utf-8-sig"))
        self.assertEqual(text, "你好")
        self.assertEqual(encoding, "utf-8-sig")

    def test_gb18030_fallback(self):
        text, encoding = es.decode_source_bytes("中文源文件".encode("gb18030"))
        self.assertEqual(text, "中文源文件")
        self.assertEqual(encoding, "gb18030")

    def test_invalid_encoding_name_is_rejected(self):
        with self.assertRaises(es.SourceEncodingError):
            es.encode_source_text("test", "utf-16")

    def test_atomic_read_write_preserves_selected_encoding(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "源.cpp"
            written = es.write_source(path, "// 中文\nint main() {}\n", "gb18030")
            self.assertEqual(written.path, path.resolve())
            loaded = es.read_source(path)
            self.assertEqual(loaded.text, "// 中文\nint main() {}\n")
            self.assertEqual(loaded.encoding, "gb18030")
            self.assertFalse(any(path.parent.glob(path.name + ".*.tmp")))

    def test_utf8_sig_write_contains_one_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bom.c"
            es.write_source_file(path, "int x;", "utf-8-sig")
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(es.read_source_file(path).text, "int x;")


class HighlightTests(unittest.TestCase):
    def assert_non_overlapping(self, spans):
        for left, right in zip(spans, spans[1:]):
            self.assertLessEqual(left.end, right.start, (left, right))

    def test_c_comments_strings_preprocessor_keywords_types_and_numbers(self):
        source = (
            "#include <stdint.h>\n"
            "// int fake = 9;\n"
            "const char *s = \"while 123\";\n"
            "uint32_t value = 0x12u; /* return 7; */\n"
            "if (value) return 3;\n"
        )
        spans = es.highlight_spans(source, "c")
        self.assert_non_overlapping(spans)
        self.assertEqual(tokens(source, spans, "preprocessor"), ["#include <stdint.h>\n"])
        self.assertEqual(len(tokens(source, spans, "comment")), 2)
        self.assertIn('"while 123"', tokens(source, spans, "string"))
        self.assertIn("const", tokens(source, spans, "keyword"))
        self.assertIn("if", tokens(source, spans, "keyword"))
        self.assertIn("return", tokens(source, spans, "keyword"))
        self.assertIn("char", tokens(source, spans, "type"))
        self.assertIn("uint32_t", tokens(source, spans, "type"))
        self.assertIn("0x12u", tokens(source, spans, "number"))
        # Tokens that only occur inside comments/strings must not leak through.
        self.assertEqual(tokens(source, spans, "keyword").count("while"), 0)

    def test_cpp17_and_raw_string_highlighting(self):
        source = 'template<class T> constexpr auto x = R"tag(class 99)tag";\n'
        spans = es.highlight_spans(source, "cpp")
        self.assertEqual(
            tokens(source, spans, "keyword"),
            ["template", "class", "constexpr", "auto"],
        )
        self.assertEqual(tokens(source, spans, "string"), ['R"tag(class 99)tag"'])
        self.assertEqual(tokens(source, spans, "number"), [])

    def test_large_assembly_highlight_is_fast_enough_for_live_editing(self):
        line = "loop: addi.w $r12, $r12, 1  // progress\n"
        source = line * 3300
        self.assertGreaterEqual(len(source), 129024)
        started = time.perf_counter()
        spans = es.highlight_spans(source, "asm")
        elapsed = time.perf_counter() - started
        self.assertTrue(spans)
        self.assertLess(elapsed, 2.0, f"129 KiB asm highlight took {elapsed:.3f}s")

    def test_multiline_c_comment_is_one_span(self):
        source = "int a; /* class\nreturn */ int b;"
        spans = es.highlight_spans(source, "c++")
        self.assertEqual(tokens(source, spans, "comment"), ["/* class\nreturn */"])
        self.assertEqual(tokens(source, spans, "type"), ["int", "int"])

    def test_assembly_lexical_classes(self):
        source = (
            '.section .text, "ax"\n'
            "main: addi.w $r4, $zero, 0x12 # addi.w $r8\n"
            "    b 1f\n"
            "1:  nop\n"
        )
        spans = es.highlight_spans(source, "asm")
        self.assert_non_overlapping(spans)
        self.assertIn(".section", tokens(source, spans, "directive"))
        self.assertIn(".text", tokens(source, spans, "directive"))
        self.assertIn("main:", tokens(source, spans, "label"))
        self.assertIn("1:", tokens(source, spans, "label"))
        self.assertEqual(tokens(source, spans, "instruction"), ["addi.w", "b", "nop"])
        self.assertEqual(tokens(source, spans, "register"), ["$r4", "$zero"])
        self.assertIn("0x12", tokens(source, spans, "number"))
        self.assertEqual(tokens(source, spans, "comment"), ["# addi.w $r8"])

    def test_assembly_string_does_not_create_comment(self):
        source = '.ascii "# not comment"\n; real comment\n'
        spans = es.highlight_spans(source, "s")
        self.assertEqual(tokens(source, spans, "string"), ['"# not comment"'])
        self.assertEqual(tokens(source, spans, "comment"), ["; real comment"])


class PairAndIndentTests(unittest.TestCase):
    def test_insert_pair_and_wrap_selection(self):
        result = es.apply_auto_pair("abc", 3, 3, "(")
        self.assertEqual((result.text, result.cursor), ("abc()", 4))
        result = es.apply_auto_pair("value", 0, 5, "[")
        self.assertEqual(result.text, "[value]")
        self.assertEqual((result.selection_start, result.selection_end), (1, 6))

    def test_skip_existing_closer_and_delete_pair(self):
        skipped = es.auto_pair_edit("call()", 5, 5, ")")
        self.assertEqual(skipped.text, "call()")
        self.assertEqual(skipped.cursor, 6)
        deleted = es.apply_pair_backspace("call()", 5)
        self.assertEqual((deleted.text, deleted.cursor), ("call", 4))

    def test_quote_pair_and_skip(self):
        result = es.apply_auto_pair("", 0, 0, '"')
        self.assertEqual((result.text, result.cursor), ('""', 1))
        skipped = es.apply_auto_pair(result.text, result.cursor, result.cursor, '"')
        self.assertEqual((skipped.text, skipped.cursor), ('""', 2))

    def test_c_newline_between_braces(self):
        result = es.apply_newline_indent("if (x) {}", 8, "c")
        self.assertEqual(result.text, "if (x) {\n    \n}")
        self.assertEqual(result.cursor, len("if (x) {\n    "))

    def test_language_specific_indent(self):
        self.assertEqual(es.indent_for_newline("    if (x) {", 12, "cpp"), "        ")
        self.assertEqual(es.indent_for_newline("main:", 5, "asm"), "    ")
        instruction = "    add.w $r4,$r5,$r6"
        self.assertEqual(es.indent_for_newline(instruction, len(instruction), "asm"), "    ")

    def test_indent_and_outdent_selected_lines(self):
        source = "one\n  two\nthree"
        indented = es.shift_indentation(source, 0, len(source), 1)
        self.assertEqual(indented.text, "    one\n      two\n    three")
        outdented = es.indent_lines(indented.text, 0, len(indented.text), -1)
        self.assertEqual(outdented.text, source)
        self.assertEqual((indented.selection_start, indented.selection_end), (0, len(indented.text)))


class AssemblyTemplateTests(unittest.TestCase):
    STARTUP_A = """\
.section .text.start, "ax"
.globl _start
_start:
    bl main
1:  b 1b
"""
    STARTUP_B = """\
.section .text.start, "ax"
.globl _start
_start:
    nop
    bl main
1:  b 1b
"""

    def make_crt0(self, root, content=None):
        path = Path(root) / "crt0.S"
        path.write_text(content or self.STARTUP_A, encoding="utf-8")
        return path

    def test_runtime_template_reads_canonical_crt0_each_time(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory)
            first = es.default_assembly_source(crt0)
            crt0.write_text(self.STARTUP_B, encoding="utf-8")
            second = es.default_assembly_source(crt0)
            self.assertNotIn("    nop\n    bl main", first)
            self.assertIn("    nop\n    bl main", second)

    def test_default_template_is_partitioned_and_startup_is_readonly(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory)
            source = es.default_assembly_source(crt0)
            parts = es.split_assembly_source(source)
            self.assertTrue(parts.protected)
            self.assertTrue(parts.has_start)
            self.assertTrue(parts.has_main)
            self.assertEqual(parts.startup, self.STARTUP_A.strip())
            self.assertIn("main:", parts.main)
            readonly = es.startup_readonly_range(source)
            self.assertEqual(readonly, parts.startup_range)
            self.assertEqual(readonly[0], 0)
            self.assertEqual(readonly[1], parts.main_range[0])
            self.assertEqual(
                es.assembly_readonly_ranges(source),
                ((0, parts.main_range[0]), (parts.main_range[1], len(source))),
            )

    def test_reset_restores_startup_but_preserves_main(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory)
            source = es.compose_assembly_source("_start:\n bl main", "main:\n addi.w $r4,$r4,1")
            reset = es.reset_standard_startup(source, crt0)
            parts = es.split_assembly_source(reset)
            self.assertEqual(parts.startup, self.STARTUP_A.strip())
            self.assertEqual(parts.main, "main:\n addi.w $r4,$r4,1")

    def test_import_with_start_is_advanced_and_untouched(self):
        full = "_start:\n bl main\nmain:\n nop\n"
        imported = es.prepare_imported_assembly(full)
        self.assertTrue(imported.advanced)
        self.assertEqual(imported.document, full)

    def test_reset_advanced_source_preserves_main_section_preamble(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory)
            full = (
                '.section .text.start, "ax"\n_start:\n bl main\n1: b 1b\n\n'
                '.section .text.main, "ax"\n.globl main\n.align 2\n'
                'main:\n addi.w $r4,$r4,1\n'
            )
            reset = es.reset_standard_startup(full, crt0)
            main = es.split_assembly_source(reset).main
            self.assertTrue(main.startswith('.section .text.main, "ax"'))
            self.assertIn(".globl main", main)
            self.assertIn("main:\n addi.w $r4,$r4,1", main)

    def test_import_without_start_wraps_body_with_canonical_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory)
            imported = es.prepare_imported_assembly("addi.w $r4,$r4,1", crt0)
            self.assertFalse(imported.advanced)
            parts = es.split_assembly_source(imported.document)
            self.assertEqual(parts.startup, self.STARTUP_A.strip())
            self.assertIn("main:", parts.main)
            self.assertIn("addi.w $r4,$r4,1", parts.main)

    def test_malformed_canonical_startup_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            crt0 = self.make_crt0(directory, "main:\n nop\n")
            with self.assertRaises(es.AssemblyTemplateError):
                es.default_assembly_source(crt0)

    def test_malformed_protection_markers_are_rejected(self):
        with self.assertRaises(es.AssemblyTemplateError):
            es.split_assembly_source(es.STARTUP_BEGIN_MARKER + "\n_start:\n")


class PreviewFormattingTests(unittest.TestCase):
    def success_payload(self):
        return {
            "schema_version": 1,
            "ok": True,
            "command": "preview",
            "language": "asm",
            "message": "预览成功",
            "diagnostics": [],
            "artifacts": {},
            "instructions": [{
                "address": "0x1c000000",
                "machine": "0x15039fe3",
                "bytes": "e3 9f 03 15",
                "mnemonic": "lu12i.w",
                "operands": "$r3,0x1cfff",
                "source": "main.S",
                "line": 8,
                "supported": True,
            }],
            "disassembly": {
                "current_source": "",
                "full_image": "raw objdump",
            },
        }

    def test_objdump_parser_and_display_columns(self):
        source = "1c000000: 15039fe3 lu12i.w $r3,0x1cfff\n"
        rows = es.parse_disassembly_rows(source)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].little_endian_bytes, "e3 9f 03 15")
        display = es.format_disassembly(source)
        self.assertIn("地址", display)
        self.assertIn(
            "0x1c000000 | 0x15039fe3 | e3 9f 03 15 | lu12i.w $r3,0x1cfff",
            display,
        )

    def test_backend_success_json_is_gui_ready(self):
        view = es.parse_preview_json(json.dumps(self.success_payload()), generation=12)
        self.assertTrue(view.ok)
        self.assertEqual(view.generation, 12)
        self.assertEqual(view.language, "asm")
        self.assertEqual(view.rows[0].word, 0x15039FE3)
        self.assertIn("e3 9f 03 15", view.current_source)
        self.assertEqual(view.full_image, "raw objdump")
        self.assertEqual(view.error_lines, ())

    def test_backend_failure_clears_machine_code_and_reports_error_line(self):
        payload = self.success_payload()
        payload.update({
            "ok": False,
            "message": "ISA 检查失败",
            "generation": 9,
            "diagnostics": [{
                "severity": "error",
                "stage": "isa",
                "address": "0x1c000004",
                "machine": "0x01c00000",
                "mnemonic": "bstrpick.w",
                "source": "main.S",
                "line": 12,
                "reason": "当前 CPU 未实现该机器码",
            }],
        })
        payload["instructions"][0]["supported"] = False
        payload["instructions"][0]["line"] = 8
        view = es.format_preview_json(payload, generation=3)
        self.assertFalse(view.ok)
        self.assertEqual(view.current_source, "")
        self.assertEqual(view.generation, 9)
        self.assertEqual(view.error_lines, (8, 12))
        self.assertEqual(view.diagnostics[0].address, 0x1C000004)
        self.assertEqual(view.diagnostics[0].word, 0x01C00000)

    def test_supplied_current_source_is_preserved_on_success(self):
        payload = self.success_payload()
        payload["disassembly"]["current_source"] = "backend formatted"
        self.assertEqual(es.parse_preview_json(payload).current_source, "backend formatted")

    def test_invalid_preview_json_and_schema_are_rejected(self):
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json("not-json")
        payload = self.success_payload()
        payload["schema_version"] = 2
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json(payload)

    def test_preview_contract_rejects_wrong_mode_and_inconsistent_fields(self):
        for key, value in (("command", "build"), ("language", "c")):
            payload = self.success_payload()
            payload[key] = value
            with self.subTest(key=key), self.assertRaises(es.PreviewFormatError):
                es.parse_preview_json(payload)

        payload = self.success_payload()
        payload["instructions"][0]["supported"] = "false"
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json(payload)

        payload = self.success_payload()
        payload["diagnostics"] = [{"severity": "error", "reason": "bad"}]
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json(payload)

        payload = self.success_payload()
        payload["ok"] = False
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json(payload)
        payload = self.success_payload()
        payload["ok"] = "true"
        with self.assertRaises(es.PreviewFormatError):
            es.parse_preview_json(payload)

    def test_generation_gate_rejects_stale_or_boolean_results(self):
        view = es.parse_preview_json(self.success_payload(), generation=7)
        self.assertTrue(es.should_apply_preview(view, 7))
        self.assertFalse(es.should_apply_preview(view, 8))
        self.assertFalse(es.is_current_generation(True, 1))
        self.assertTrue(es.is_current_generation(None, None))


if __name__ == "__main__":
    unittest.main()
