import asyncio
import base64
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from max_term.outgoing import CClipboard, COutgoingImages


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aF5sAAAAASUVORK5CYII=")


class COutgoingTests(unittest.TestCase):
	def setUp(self):
		self.store = COutgoingImages()
		self.addCleanup(self.store.close)

	def test_file_attachment_is_private_snapshot_with_correct_extension(self):
		with tempfile.TemporaryDirectory() as directory:
			pSource = Path(directory) / "фото без расширения"
			pSource.write_bytes(PNG)
			image = self.store.add_path(str(pSource))
			pSource.unlink()
		self.assertEqual(image.path.read_bytes(), PNG)
		self.assertEqual(image.name, "фото без расширения")
		self.assertEqual(image.path.suffix, ".png")
		self.assertEqual(image.path.stat().st_mode & 0o777, 0o600)
		self.assertEqual(image.path.parent.stat().st_mode & 0o777, 0o700)
		self.store.close()
		self.assertFalse(image.path.exists())

	def test_non_image_empty_and_oversized_data_are_rejected(self):
		for data in (b"", b"<html>not a photo</html>"):
			with self.assertRaises(ValueError):
				self.store.add_bytes(data)
		with patch("max_term.outgoing.MAX_DOWNLOAD", len(PNG) - 1):
			with self.assertRaises(ValueError):
				self.store.add_bytes(PNG)
		self.assertFalse(list(Path(self.store.directory.name).iterdir()))


class CClipboardTests(unittest.IsolatedAsyncioTestCase):
	async def test_x11_clipboard_prefers_image_to_text(self):
		clipboard = CClipboard()
		clipboard.read_process = AsyncMock(side_effect=[b"UTF8_STRING\nimage/png\n", PNG])
		with patch.dict("max_term.outgoing.os.environ", {"DISPLAY": ":test", "WAYLAND_DISPLAY": ""}), patch("max_term.outgoing.shutil.which", return_value="/usr/bin/xclip"):
			self.assertEqual(await clipboard.read(), (PNG, True))
		self.assertEqual(clipboard.read_process.await_args.args[0], ("xclip", "-selection", "clipboard", "-out", "-target", "image/png"))

	async def test_wayland_clipboard_and_text_fallback(self):
		clipboard = CClipboard()
		clipboard.read_process = AsyncMock(side_effect=[b"text/plain;charset=utf-8\n", "Подпись".encode()])
		with patch.dict("max_term.outgoing.os.environ", {"WAYLAND_DISPLAY": "wayland-test"}), patch("max_term.outgoing.shutil.which", return_value="/usr/bin/wl-paste"):
			self.assertEqual(await clipboard.read(), ("Подпись".encode(), False))
		self.assertEqual(clipboard.read_process.await_args.args[0], ("wl-paste", "--no-newline", "--type", "text/plain;charset=utf-8"))

	async def test_clipboard_process_output_is_bounded(self):
		clipboard = CClipboard()
		with self.assertRaises(ValueError):
			await clipboard.read_process((sys.executable, "-c", "import os; os.write(1, b'x' * 10000)"), 100)
		self.assertEqual(await clipboard.read_process((sys.executable, "-c", "print('text', end='')"), 100), b"text")
