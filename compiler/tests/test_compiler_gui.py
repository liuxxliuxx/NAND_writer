from pathlib import Path
import sys
import threading
import unittest
from unittest import mock


PROJECT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_DIR))

import compiler_gui


class PreviewCancellationTests(unittest.TestCase):
    def test_cancel_before_popen_never_starts_stale_preview(self):
        gui = object.__new__(compiler_gui.CompilerGui)
        gui._process_lock = threading.Lock()
        gui._closing = False
        gui._preview_generation = 10
        gui._active_mode = "asm"
        gui._build_in_progress = False
        gui._build_generation = 0
        gui._preview_process = None
        gui._build_process = None

        started = threading.Event()
        errors = []

        def delayed_worker():
            started.set()
            try:
                gui._run_process(
                    ["must-not-run"], kind="preview", stream_log=False,
                    preview_generation=10,
                )
            except OSError as exc:
                errors.append(str(exc))

        with mock.patch.object(compiler_gui.subprocess, "Popen") as popen:
            gui._process_lock.acquire()
            try:
                worker = threading.Thread(target=delayed_worker)
                worker.start()
                self.assertTrue(started.wait(1.0))
                # This is the cancel-before-Popen window: the worker exists,
                # but cannot pass the final generation check until unlock.
                gui._preview_generation += 1
            finally:
                gui._process_lock.release()
            worker.join(2.0)
        self.assertFalse(worker.is_alive())
        self.assertFalse(popen.called)
        self.assertEqual(errors, ["汇编预览请求已取消"])


if __name__ == "__main__":
    unittest.main()
