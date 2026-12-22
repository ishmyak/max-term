import asyncio
from io import StringIO
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import MagicMock, patch

from prompt_toolkit.input import create_pipe_input

from max_term.image_preview import image_place, main, navigation_code, scroll_image, terminal_size, wait_for_close


class CImagePreviewTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		environment = patch.dict(os.environ, {"XDG_STATE_HOME": directory.name, "MAX_TERM_LOG_DIR": ""})
		environment.start()
		self.addCleanup(environment.stop)

	async def test_left_release_closes_but_wheel_motion_and_other_buttons_do_not(self):
		with create_pipe_input() as input:
			output = StringIO()
			onScroll = MagicMock()
			task = asyncio.create_task(asyncio.to_thread(wait_for_close, input, output, onScroll))
			try:
				for attempt in range(100):
					if "\x1b[?1006h" in output.getvalue():
						break
					await asyncio.sleep(0.005)
				self.assertIn("\x1b[?1006h", output.getvalue())
				input.send_text("\x1b[I\x1b[O\x1b[<0;5;5m")
				await asyncio.sleep(0.05)
				self.assertFalse(task.done(), "Focus reports or opening-click release closed the preview")
				input.send_text("\x1b[<64;5;5M\x1b[<65;5;5M\x1b[<32;5;5M\x1b[<2;5;5m\x1b[<0;5;5M")
				await asyncio.sleep(0.05)
				self.assertFalse(task.done())
				self.assertEqual([call.args[0] for call in onScroll.call_args_list], ["3-", "3+"])
				input.send_text("\x1b[<0;5;5m")
				await asyncio.wait_for(asyncio.shield(task), 1)
				self.assertTrue(output.getvalue().endswith("\x1b[?1000l\x1b[?1006l"))
			finally:
				input.send_text("q")
				await asyncio.wait_for(asyncio.shield(task), 1)

	async def test_keyboard_including_escape_closes_and_restores_mouse_modes(self):
		for key in ("q", "\x1b"):
			with self.subTest(key=key), create_pipe_input() as input:
				output = StringIO()
				input.send_text(key)
				await asyncio.wait_for(asyncio.to_thread(wait_for_close, input, output), 1)
				self.assertTrue(output.getvalue().endswith("\x1b[?1000l\x1b[?1006l"))

	def test_failed_image_render_does_not_wait_and_path_is_separate_argument(self):
		with patch("max_term.image_preview.sys.argv", ["preview", "image '; touch unwanted.png"]), \
				patch("max_term.image_preview.os.get_terminal_size", return_value=os.terminal_size((120, 30))), \
				patch("max_term.image_preview.subprocess.run") as run, \
				patch("max_term.image_preview.create_input") as create:
			run.return_value.returncode = 2
			run.return_value.stderr = b"invalid image"
			self.assertEqual(main(), 2)
			run.assert_called_once_with(
				["kitten", "icat", "--stdin=no", "--place", "72x18@24x6", "image '; touch unwanted.png"],
				stderr=subprocess.PIPE, timeout=60)
			create.assert_not_called()

	def test_image_place_is_60_percent_screen_proportional_and_centered(self):
		self.assertEqual(image_place(120, 30), "72x18@24x6")
		self.assertEqual(image_place(80, 24), "48x14@16x5")
		self.assertEqual(image_place(79, 25), "47x15@16x5")
		# Минимальный попап: не бывает нулевых размеров.
		self.assertEqual(image_place(3, 2), "2x1@0x0")
		self.assertEqual(image_place(1, 1), "1x1@0x0")

	def test_enlarged_preview_argument_increases_both_axes_by_20_percent(self):
		with patch("max_term.image_preview.sys.argv", ["preview", "sample.png", "--enlarged"]), \
				patch("max_term.image_preview.os.get_terminal_size", return_value=os.terminal_size((100, 50))), \
				patch("max_term.image_preview.subprocess.run") as run:
			run.return_value.returncode = 2
			run.return_value.stderr = b""
			self.assertEqual(main(), 2)
			run.assert_called_once_with(
				["kitten", "icat", "--stdin=no", "--place", "72x36@14x7", "sample.png"],
				stderr=subprocess.PIPE, timeout=60)

	def test_navigation_code_maps_directions_to_overlay_exit_codes(self):
		self.assertEqual(navigation_code(None), 0)
		self.assertEqual(navigation_code("left"), 1)
		self.assertEqual(navigation_code("right"), 2)

	def test_terminal_size_falls_back_when_terminal_does_not_report(self):
		with patch("max_term.image_preview.os.get_terminal_size", side_effect=OSError):
			self.assertEqual(terminal_size(), (80, 24))
		with patch("max_term.image_preview.os.get_terminal_size", return_value=os.terminal_size((0, 0))):
			self.assertEqual(terminal_size(), (80, 24))

	def test_real_preview_process_keeps_tty_open_until_a_new_click(self):
		with tempfile.TemporaryDirectory() as directory:
			# Only image rendering is replaced; launch the actual preview entry point.
			pKitten = Path(directory) / "kitten"
			pKitten.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$MAX_TERM_PREVIEW_LOG"\nprintf \'preview-rendered\\n\'\n')
			pKitten.chmod(0o700)
			master, slave = os.openpty()
			originalMode = termios.tcgetattr(slave)
			process = None
			try:
				pLog = Path(directory) / "commands.log"
				environment = dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""), PYTHONDONTWRITEBYTECODE="1", KITTY_WINDOW_ID="17", MAX_TERM_PREVIEW_LOG=str(pLog))
				process = subprocess.Popen([sys.executable, "-m", "max_term.image_preview", "sample.png"], stdin=slave, stdout=slave, stderr=slave, cwd=Path(__file__).resolve().parents[1], env=environment)
				data = b""
				deadline = time.monotonic() + 3
				while b"\x1b[?1006h" not in data and time.monotonic() < deadline:
					if select.select([master], [], [], 0.05)[0]:
						data += os.read(master, 65536)
					if process.poll() is not None:
						break
				self.assertIn(b"preview-rendered", data)
				self.assertIn(b"\x1b[?1006h", data, data.decode(errors="replace"))
				os.write(master, b"\x1b[I\x1b[<0;5;5m")
				with self.assertRaises(subprocess.TimeoutExpired):
					process.wait(timeout=0.15)
				self.assertIn("@ scroll-window --no-response --match id:17 start", pLog.read_text())
				os.write(master, b"\x1b[<65;5;5M\x1b[<64;5;5M")
				deadline = time.monotonic() + 2
				while "id:17 3-" not in pLog.read_text() and time.monotonic() < deadline:
					time.sleep(0.01)
				self.assertIn("@ scroll-window --no-response --match id:17 3+", pLog.read_text())
				self.assertIn("@ scroll-window --no-response --match id:17 3-", pLog.read_text())
				self.assertIsNone(process.poll())
				os.write(master, b"\x1b[<0;5;5M\x1b[<0;5;5m")
				self.assertEqual(process.wait(timeout=2), 0)
				self.assertEqual(termios.tcgetattr(slave), originalMode)
			finally:
				if process is not None and process.poll() is None:
					process.kill()
					process.wait()
				os.close(master)
				os.close(slave)

	def test_arrow_keys_exit_preview_with_navigation_codes(self):
		with tempfile.TemporaryDirectory() as directory:
			pKitten = Path(directory) / "kitten"
			pKitten.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$MAX_TERM_PREVIEW_LOG"\nprintf \'preview-rendered\\n\'\n')
			pKitten.chmod(0o700)
			for sKey, nCode in (("\x1b[C", 2), ("\x1b[D", 1)):
				with self.subTest(key=sKey.encode()):
					pLog = Path(directory) / "commands.log"
					pLog.write_text("")
					master, slave = os.openpty()
					process = None
					try:
						environment = dict(os.environ, PATH=directory + os.pathsep + os.environ.get("PATH", ""),
							PYTHONDONTWRITEBYTECODE="1", KITTY_WINDOW_ID="17", MAX_TERM_PREVIEW_LOG=str(pLog))
						process = subprocess.Popen([sys.executable, "-m", "max_term.image_preview", "sample.png"],
							stdin=slave, stdout=slave, stderr=slave, cwd=Path(__file__).resolve().parents[1], env=environment)
						data = b""
						deadline = time.monotonic() + 3
						while b"\x1b[?1006h" not in data and time.monotonic() < deadline:
							if select.select([master], [], [], 0.05)[0]:
								data += os.read(master, 65536)
							if process.poll() is not None:
								break
						self.assertIn(b"\x1b[?1006h", data, data.decode(errors="replace"))
						os.write(master, sKey.encode())
						# Стрелки листания не закрывают просмотр молча: процесс
						# сообщает направление кодом выхода (1 — влево, 2 — вправо).
						self.assertEqual(process.wait(timeout=2), nCode)
					finally:
						if process is not None and process.poll() is None:
							process.kill()
							process.wait()
						os.close(master)
						os.close(slave)

	def test_scroll_is_addressed_to_preview_window_without_reading_keyboard(self):
		with patch.dict("max_term.image_preview.os.environ", {"KITTY_WINDOW_ID": "17"}), patch("max_term.image_preview.subprocess.run") as run:
			scroll_image("3+")
			run.assert_called_once_with(["kitten", "@", "scroll-window", "--no-response", "--match", "id:17", "3+"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=5)
