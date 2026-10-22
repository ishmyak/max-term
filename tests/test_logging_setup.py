import asyncio
from contextlib import redirect_stderr
from io import StringIO
import logging
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from max_term import cli
from max_term.logging_setup import configure_logging, configure_sdk_logging, close_logging, get_log_path, protect_secret


class CLoggingTests(unittest.TestCase):
	def setUp(self):
		self.directory = tempfile.TemporaryDirectory()
		self.addCleanup(self.directory.cleanup)
		self.addCleanup(close_logging)

	def test_full_api_error_traceback_redaction_and_private_file(self):
		path = configure_logging(self.directory.name)
		configure_sdk_logging()
		protect_secret("private-bot-value")
		logging.getLogger("pymax.app").error("api error opcode=%s seq=%s error=%s message=%s", 178, 16, "error.message.length", "Полная причина без обрезки")
		try:
			raise subprocess.CalledProcessError(2, ["kitten"], stderr=b"password=secret123 token=abc123")
		except subprocess.CalledProcessError:
			logging.getLogger("max_term.preview").exception("Ошибка private-bot-value https://user:pass@example.org Bearer auth123 \x1b[2J")
		text = path.read_text()
		for expected in ("opcode=178", "seq=16", "error.message.length", "Полная причина без обрезки", "Traceback", "CalledProcessError", "stderr:", "\\x1b[2J"):
			self.assertIn(expected, text)
		for secret in ("private-bot-value", "secret123", "abc123", "user:pass", "auth123", "\x1b"):
			self.assertNotIn(secret, text)
		self.assertEqual(path.stat().st_mode & 0o777, 0o600)
		self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
		self.assertEqual(get_log_path(), path)

	def test_rotation_is_bounded_and_new_files_remain_private(self):
		original = list(logging.getLogger().handlers)
		path = configure_logging(self.directory.name)
		handler = logging.getLogger("max_term").handlers[0]
		handler.maxBytes = 150
		for index in range(12):
			logging.getLogger("max_term.test").error("Ошибка %s %s", index, "x" * 100)
		files = sorted(path.parent.glob("max-term.log*"))
		self.assertEqual(len(files), 4)
		self.assertIn("Ошибка 11", path.read_text())
		self.assertTrue(all(file.stat().st_mode & 0o777 == 0o600 for file in files))
		close_logging()
		self.assertEqual(logging.getLogger().handlers, original)
		self.assertIsNone(get_log_path())

	def test_cli_failure_logs_traceback_and_prints_actual_path(self):
		stderr = StringIO()
		terminal = MagicMock()
		terminal.run = AsyncMock(side_effect=RuntimeError("полный код error.message.length"))
		with patch("max_term.cli.sys.argv", ["max-term", "--demo", "--state-dir", self.directory.name]), patch("max_term.cli.sys.stdin.isatty", return_value=True), patch("max_term.cli.CTerminal", return_value=terminal), redirect_stderr(stderr):
			with self.assertRaises(SystemExit) as error:
				cli.main()
		self.assertEqual(error.exception.code, 1)
		path = Path(self.directory.name) / "max-term.log"
		self.assertIn("Traceback", path.read_text())
		self.assertIn("error.message.length", path.read_text())
		self.assertIn(str(path.resolve()), stderr.getvalue())

	def test_asyncio_unhandled_error_is_logged_and_previous_handler_restored(self):
		path = configure_logging(self.directory.name)
		async def run():
			loop = asyncio.get_running_loop()
			previous = loop.get_exception_handler()
			async def fail_callback():
				loop.call_exception_handler({"message": "Task exception was never retrieved", "exception": ValueError("полная ошибка callback")})
			await cli.run_terminal(type("Terminal", (), {"run": staticmethod(fail_callback)})())
			self.assertIs(loop.get_exception_handler(), previous)
		asyncio.run(run())
		self.assertIn("Task exception was never retrieved", path.read_text())
		self.assertIn("ValueError: полная ошибка callback", path.read_text())

	def test_preview_process_logs_full_renderer_error_to_same_directory(self):
		from types import SimpleNamespace
		from max_term.image_preview import main
		with patch.dict("max_term.image_preview.os.environ", {"MAX_TERM_LOG_DIR": self.directory.name}), patch("max_term.image_preview.sys.argv", ["preview", "sample.png"]), patch("max_term.image_preview.subprocess.run", return_value=SimpleNamespace(returncode=2, stderr=b"decoder detail token=private")):
			self.assertEqual(main(), 2)
		text = (Path(self.directory.name) / "max-term.log").read_text()
		self.assertIn("decoder detail", text)
		self.assertNotIn("private", text)
		self.assertIn("код=2", text)

	def test_background_operation_records_traceback_and_log_location(self):
		from prompt_toolkit.input import DummyInput
		from prompt_toolkit.output import DummyOutput
		from max_term.model import CDemoBackend
		from max_term.tui import CTerminal
		path = configure_logging(self.directory.name)
		terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput())
		async def fail():
			raise RuntimeError("ошибка фоновой операции")
		async def run():
			await terminal.spawn(fail())
		asyncio.run(run())
		self.assertIn("Traceback", path.read_text())
		self.assertIn("ошибка фоновой операции", path.read_text())
		self.assertIn(str(path), terminal.sStatus)
