import asyncio
import base64
from pathlib import Path
import shutil
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from max_term.images import CImageViewer, image_format
from max_term.model import CImage


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aF5sAAAAASUVORK5CYII=")


class CImageTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.viewer = CImageViewer("http://proxy:3128")
		self.image = CImage("https://cdn.example/image?token=private")

	def tearDown(self):
		self.viewer.close()

	def session_mock(self, data, nLength=None):
		async def chunks(nSize):
			for chunk in data:
				yield chunk
		response = SimpleNamespace(status=200, url=SimpleNamespace(scheme="https"), content_length=nLength, content=SimpleNamespace(iter_chunked=chunks))
		request = MagicMock()
		request.__aenter__ = AsyncMock(return_value=response)
		session = MagicMock()
		session.get.return_value = request
		context = MagicMock()
		context.__aenter__ = AsyncMock(return_value=session)
		return context, session

	async def test_download_uses_proxy_without_authorization_headers(self):
		context, session = self.session_mock([PNG], len(PNG))
		with patch("max_term.images.aiohttp.ClientSession", return_value=context):
			pImage = await self.viewer.prepare(self.image)
		self.assertEqual(pImage.read_bytes(), PNG)
		self.assertTrue(pImage.is_absolute())
		self.assertEqual(pImage.stat().st_mode & 0o777, 0o600)
		self.assertEqual(session.get.call_args.kwargs["proxy"], "http://proxy:3128")
		self.assertNotIn("headers", session.get.call_args.kwargs)

	async def test_file_is_cached_after_first_download(self):
		async def download(sUrl, pFile):
			pFile.write_bytes(PNG)
		self.viewer.download = AsyncMock(side_effect=download)
		first = await self.viewer.prepare(self.image)
		second = await self.viewer.prepare(self.image)
		self.assertEqual(first, second)
		self.viewer.download.assert_awaited_once()

	async def test_streamed_size_limit_cleans_partial_file(self):
		context, session = self.session_mock([b"1234", b"5678"])
		with patch("max_term.images.aiohttp.ClientSession", return_value=context), patch("max_term.images.MAX_DOWNLOAD", 4):
			with self.assertRaises(ValueError):
				await self.viewer.prepare(self.image)
		self.assertEqual(list(Path(self.viewer.directory.name).iterdir()), [])

	async def test_http_and_local_urls_are_rejected(self):
		for sUrl in ("http://cdn.example/image", "file:///etc/passwd"):
			with self.assertRaises(ValueError):
				await self.viewer.prepare(CImage(sUrl))

	@unittest.skipUnless(shutil.which("convert"), "ImageMagick not installed")
	async def test_thumbnail_is_small_png_and_conversion_is_cached(self):
		pSource = Path(self.viewer.directory.name) / "source.png"
		nCode, _, _ = await self.viewer.run_process("convert", "-size", "640x320", "xc:skyblue", str(pSource))
		self.assertEqual(nCode, 0)
		self.viewer.prepare = AsyncMock(return_value=pSource)
		data = await self.viewer.thumbnail(self.image)
		self.assertEqual(image_format(data), "png")
		self.assertEqual(struct.unpack(">II", data[16:24]), (160, 80))
		self.viewer.run_process = AsyncMock(side_effect=AssertionError("Cached thumbnail must not be converted again"))
		self.assertEqual(await self.viewer.thumbnail(self.image), data)
		self.assertFalse(list(Path(self.viewer.directory.name).glob("*-thumb.png")))

	@unittest.skipUnless(shutil.which("convert"), "ImageMagick not installed")
	async def test_monochrome_thumbnail_uses_text_and_background_colors(self):
		pSource = Path(self.viewer.directory.name) / "source.png"
		nCode, _, _ = await self.viewer.run_process("convert", "xc:black", "xc:white", "+append", str(pSource))
		self.assertEqual(nCode, 0)
		original = pSource.read_bytes()
		self.viewer.prepare = AsyncMock(return_value=pSource)
		self.viewer.thumbnailColors = ("#4c4f69", "#eff1f5")
		data = await self.viewer.thumbnail(self.image)
		pResult = Path(self.viewer.directory.name) / "result.png"
		pResult.write_bytes(data)
		nCode, pixels, _ = await self.viewer.run_process("convert", str(pResult), "-depth", "8", "RGB:-")
		self.assertEqual(nCode, 0)
		self.assertEqual(pixels, bytes.fromhex("4c4f69eff1f5"))
		self.assertEqual(pSource.read_bytes(), original)

	async def test_thumbnail_colors_are_loaded_once_for_current_kitty_window(self):
		self.viewer.run_process = AsyncMock(return_value=(0, b"foreground #4c4f69\nbackground #eff1f5\ncolor1 #ff0000\n", b""))
		with patch.dict("max_term.images.os.environ", {"KITTY_WINDOW_ID": "7", "KITTY_LISTEN_ON": "unix:/tmp/kitty-test"}):
			self.assertEqual(await self.viewer.thumbnail_colors(), ("#4c4f69", "#eff1f5"))
			self.assertEqual(await self.viewer.thumbnail_colors(), ("#4c4f69", "#eff1f5"))
		self.viewer.run_process.assert_awaited_once_with("kitten", "@", "get-colors", "--match", "id:7")

	async def test_failed_thumbnail_conversion_is_not_cached(self):
		pSource = Path(self.viewer.directory.name) / "source.png"
		pSource.write_bytes(PNG)
		self.viewer.prepare = AsyncMock(return_value=pSource)
		self.viewer.run_process = AsyncMock(return_value=(1, b"", b"invalid image"))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/convert"):
			with self.assertRaisesRegex(RuntimeError, "миниатюру"):
				await self.viewer.thumbnail(self.image)
		self.assertFalse(self.viewer.thumbnails)

	async def test_remote_control_opens_overlay_without_resizing_chat_and_uses_safe_argument(self):
		pImage = Path(self.viewer.directory.name) / "image '; touch unwanted.png"
		pImage.write_bytes(PNG)
		self.viewer.run_process = AsyncMock(return_value=(0, b"7", b""))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"):
			await self.viewer.launch(pImage)
		args = self.viewer.run_process.await_args.args
		self.assertEqual(args[:6], ("kitten", "@", "launch", "--type=overlay", "--cwd=current", sys.executable))
		self.assertNotIn("--keep-focus", args)
		self.assertEqual(args[6:], ("-m", "max_term.image_preview", str(pImage.resolve())))

	async def test_remote_control_failure_reports_settings_without_fallback(self):
		pImage = Path(self.viewer.directory.name) / "image.png"
		pImage.write_bytes(PNG)
		self.viewer.run_process = AsyncMock(return_value=(1, b"", b"Remote control is disabled"))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"):
			with self.assertRaisesRegex(RuntimeError, "allow_remote_control socket-only.*listen_on"):
				await self.viewer.launch(pImage)
		self.viewer.run_process.assert_awaited_once()

	async def test_missing_file_does_not_launch_kitty(self):
		self.viewer.run_process = AsyncMock()
		with self.assertRaises(FileNotFoundError):
			await self.viewer.launch(Path(self.viewer.directory.name) / "missing.png")
		self.viewer.run_process.assert_not_awaited()

	async def test_html_response_is_not_opened_as_image(self):
		async def download(sUrl, pFile):
			pFile.write_bytes(b"<html>Not an image</html>")
		self.viewer.download = download
		with self.assertRaisesRegex(ValueError, "растровым"):
			await self.viewer.prepare(self.image)

	@unittest.skipUnless(shutil.which("convert"), "ImageMagick not installed")
	async def test_nonstandard_raster_is_converted_to_small_png(self):
		pTiff = Path(self.viewer.directory.name) / "fixture.tiff"
		nCode, _, _ = await self.viewer.run_process("convert", "-size", "1700x10", "xc:skyblue", str(pTiff))
		self.assertEqual(nCode, 0)
		async def download(sUrl, pFile):
			pFile.write_bytes(pTiff.read_bytes())
		self.viewer.download = download
		pPreview = await self.viewer.prepare(self.image)
		self.assertEqual(image_format(pPreview.read_bytes()[:32]), "png")
		nCode, stdout, _ = await self.viewer.run_process("identify", "-format", "%w", str(pPreview))
		self.assertEqual(nCode, 0)
		self.assertEqual(int(stdout), 1600)

	async def test_large_standard_image_is_resized_before_launch(self):
		async def download(sUrl, pFile):
			pFile.write_bytes(PNG + b"\x00" * 100)
		async def convert(*args):
			Path(args[-1]).write_bytes(PNG)
			return 0, b"", b""
		self.viewer.download = download
		self.viewer.run_process = AsyncMock(side_effect=convert)
		with patch("max_term.images.MAX_PREVIEW", len(PNG) + 1), patch("max_term.images.shutil.which", return_value="/usr/bin/convert"):
			pPreview = await self.viewer.prepare(self.image)
		self.assertEqual(pPreview.read_bytes(), PNG)
		self.assertIn("-resize", self.viewer.run_process.await_args.args)
