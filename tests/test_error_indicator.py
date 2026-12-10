import asyncio
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.input import create_pipe_input

from max_term.logging_setup import configure_logging, close_logging, get_error_revision
from max_term.model import CDemoBackend
from max_term.tui import CTerminal, ERROR_INDICATOR_SECONDS
from test_tui import CScreenOutput


class CErrorIndicatorTests(unittest.IsolatedAsyncioTestCase):
	async def wait_until(self, predicate):
		for attempt in range(400):
			if predicate():
				return
			await asyncio.sleep(0.005)
		self.fail("Error indicator did not update")

	async def test_logged_error_red_circle_refresh_child_process_expiry_and_cleanup(self):
		self.assertEqual(ERROR_INDICATOR_SECONDS, 5)
		with tempfile.TemporaryDirectory() as directory, create_pipe_input() as input, patch("max_term.tui.ERROR_INDICATOR_SECONDS", 0.6):
			configure_logging(directory)
			terminal = CTerminal(CDemoBackend(), "test", input=input, output=CScreenOutput())
			task = asyncio.create_task(terminal.run())
			def red_circle():
				screen = terminal.app.renderer._last_screen
				return screen and screen.data_buffer[0][0].char == "●"
			try:
				await self.wait_until(lambda: 1 in terminal.ready and terminal.history.window.render_info is not None)
				terminal.composer.text = "Черновик"
				terminal.nLayoutMode = 2
				terminal.bChromeVisible = False
				logging.getLogger("max_term.test").warning("Только предупреждение")
				self.assertIsNone(get_error_revision())
				self.assertFalse(terminal.bErrorVisible)
				await asyncio.to_thread(logging.getLogger("pymax.app").error, "api error opcode=178 seq=16")
				await self.wait_until(lambda: terminal.bErrorVisible and red_circle())
				style = terminal.app.renderer._last_screen.data_buffer[0][0].style
				self.assertEqual(terminal.app._merged_style.get_attrs_for_style_str(style).color, "e06c75")
				firstTimer = terminal.errorTimer
				self.assertEqual((Path(directory) / "max-term.error").stat().st_mode & 0o777, 0o600)
				# A different process, like the image preview, also signals errors.
				code = "import logging,sys; from max_term.logging_setup import configure_logging,close_logging; configure_logging(sys.argv[1]); logging.getLogger('max_term.preview').error('preview failure'); close_logging()"
				result = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", code, directory], cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=2)
				self.assertEqual(result.returncode, 0, result.stderr)
				await self.wait_until(lambda: terminal.errorTimer is not None and terminal.errorTimer is not firstTimer)
				self.assertTrue(firstTimer.cancelled())
				self.assertTrue(terminal.bErrorVisible)
				self.assertEqual(terminal.composer.text, "Черновик")
				self.assertTrue(terminal.app.layout.has_focus(terminal.composer))
				await self.wait_until(lambda: not terminal.bErrorVisible and not red_circle())
				self.assertIn("api error opcode=178 seq=16", (Path(directory) / "max-term.log").read_text())
			finally:
				input.send_text("\x11")
				try:
					await asyncio.wait_for(task, 2)
				finally:
					close_logging()
			self.assertIsNone(terminal.errorTask)
			self.assertIsNone(terminal.errorTimer)
