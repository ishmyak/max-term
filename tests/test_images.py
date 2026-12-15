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
		self.assertEqual(struct.unpack(">II", data[16:24]), (160, 160))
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
		# Квадратная миниатюра: левая половина — тёмная, правая — светлая.
		self.assertEqual(len(pixels), 160 * 160 * 3)
		self.assertEqual(pixels[:3], bytes.fromhex("4c4f69"))
		self.assertEqual(pixels[-3:], bytes.fromhex("eff1f5"))
		self.assertEqual(pSource.read_bytes(), original)

	@unittest.skipUnless(shutil.which("convert"), "ImageMagick not installed")
	async def test_video_thumbnail_centers_play_badge(self):
		pSource = Path(self.viewer.directory.name) / "source.png"
		nCode, _, _ = await self.viewer.run_process("convert", "-size", "640x320", "xc:skyblue", str(pSource))
		self.assertEqual(nCode, 0)
		self.viewer.prepare = AsyncMock(return_value=pSource)
		self.viewer.thumbnailColors = ("#000000", "#cccccc")
		pPhoto = Path(self.viewer.directory.name) / "photo.png"
		pPhoto.write_bytes(await self.viewer.thumbnail(CImage("https://cdn.example/photo.png")))
		pVideo = Path(self.viewer.directory.name) / "video.png"
		pVideo.write_bytes(await self.viewer.thumbnail(CImage("https://cdn.example/video.png", "Видео", kind="video")))
		self.assertEqual(image_format(pVideo.read_bytes()), "png")
		self.assertLessEqual(pVideo.stat().st_size, 128 * 1024)
		async def center(pPath):
			nCode, data, _ = await self.viewer.run_process("convert", str(pPath), "-crop", "1x1+80+80", "-depth", "8", "RGB:-")
			self.assertEqual(nCode, 0)
			return data
		nPhoto, nVideo = await center(pPhoto), await center(pVideo)
		# Фото в центре — серый кадр; видео — белый треугольник значка.
		self.assertLess(max(nPhoto), 200)
		self.assertGreaterEqual(min(nVideo), 220)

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
		process = SimpleNamespace(returncode=0)
		process.communicate = AsyncMock(return_value=(b"", b""))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as spawn, \
				patch("max_term.images.get_log_path", return_value=Path("/tmp/max-term-state-test") / "max-term.log"):
			self.assertEqual(await self.viewer.launch(pImage), 0)
			self.assertEqual(await self.viewer.launch(pImage, bEnlarged=True), 0)
		args = spawn.await_args_list[0].args
		self.assertEqual(args[:7], ("kitten", "@", "launch", "--wait-for-child-to-exit", "--type=overlay", "--cwd=current", sys.executable))
		self.assertNotIn("--keep-focus", args)
		self.assertEqual(args[7:], ("-m", "max_term.image_preview", "--log-dir", "/tmp/max-term-state-test", str(pImage.resolve())))
		self.assertEqual(spawn.await_args_list[1].args, args + ("--enlarged",))

	@unittest.skipUnless(shutil.which("convert"), "ImageMagick not installed")
	async def test_click_enlarges_small_photo_and_preserves_original_for_picker(self):
		pImage = Path(self.viewer.directory.name) / "small.png"
		nCode, _, _ = await self.viewer.run_process("convert", "-size", "20x10", "xc:skyblue", str(pImage))
		self.assertEqual(nCode, 0)
		data = pImage.read_bytes()
		image = CImage(self.image.url, localPath=str(pImage))
		previewPaths = []

		async def launch(path, *, bEnlarged=False):
			previewPaths.append(path)
			self.assertEqual(struct.unpack(">II", path.read_bytes()[16:24]), (24, 12) if bEnlarged else (20, 10))
			return 0

		with patch("max_term.images.shutil.which", return_value="/usr/bin/helper"), \
				patch.object(self.viewer, "launch", side_effect=launch):
			await self.viewer.open(image)
			await self.viewer.open(image, bEnlarged=True)
		self.assertEqual(previewPaths[0], pImage)
		self.assertNotEqual(previewPaths[1], pImage)
		self.assertFalse(previewPaths[1].parent.exists())
		self.assertEqual(pImage.read_bytes(), data)

	async def test_enlarged_preview_falls_back_when_convert_is_missing_or_fails(self):
		pImage = Path(self.viewer.directory.name) / "original.png"
		pImage.write_bytes(PNG)
		image = CImage(self.image.url, localPath=str(pImage))
		for bHasConvert in (False, True):
			with self.subTest(convert=bHasConvert), \
					patch("max_term.images.shutil.which", side_effect=lambda tool: "/bin/" + tool if tool == "kitten" or bHasConvert else None):
				self.viewer.run_process = AsyncMock(return_value=(1, b"", b"convert failed"))
				self.viewer.launch = AsyncMock(return_value=0)
				await self.viewer.open(image, bEnlarged=True)
				self.viewer.launch.assert_awaited_once_with(pImage, bEnlarged=True)
				self.assertEqual(self.viewer.run_process.await_count, int(bHasConvert))
				self.assertEqual(list(pImage.parent.iterdir()), [pImage])

	async def test_enlarged_preview_preserves_gif_animation(self):
		pImage = Path(self.viewer.directory.name) / "animation.gif"
		pImage.write_bytes(base64.b64decode("R0lGODlhAQABAPAAAP8AAAAAACH5BAAIAAAAIf8LTkVUU0NBUEUyLjADAQAAACwAAAAA"
			"AQABAAACAkQBACH5BAAIAAAALAAAAAABAAEAgAAA/wAAAAICRAEAOw=="))
		image = CImage(self.image.url, localPath=str(pImage))
		self.viewer.run_process = AsyncMock()
		self.viewer.launch = AsyncMock(return_value=0)
		with patch("max_term.images.shutil.which", return_value="/usr/bin/helper"):
			await self.viewer.open(image, bEnlarged=True)
		self.viewer.run_process.assert_not_awaited()
		self.viewer.launch.assert_awaited_once_with(pImage, bEnlarged=True)

	async def test_video_download_and_player_launch(self):
		context, session = self.session_mock([b"\x00\x00\x00\x18ftypmp42", b"video-data"], 20)
		process = SimpleNamespace(returncode=None, stderr=None)
		process.wait = AsyncMock(side_effect=asyncio.TimeoutError())
		with patch("max_term.images.aiohttp.ClientSession", return_value=context), \
				patch.dict("max_term.images.os.environ", {"KITTY_WINDOW_ID": "", "KITTY_LISTEN_ON": ""}), \
				patch("max_term.images.shutil.which", return_value="/usr/bin/mpv"), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as spawn:
			sWhere = await self.viewer.open_video("https://cdn.example/video.mp4", self.image)
		self.assertEqual(sWhere, "во внешнем окне (mpv)")
		pFile = list(Path(self.viewer.directory.name).glob("*.mp4"))
		self.assertEqual(len(pFile), 1)
		self.assertEqual(pFile[0].read_bytes(), b"\x00\x00\x00\x18ftypmp42video-data")
		self.assertEqual(pFile[0].stat().st_mode & 0o777, 0o600)
		self.assertEqual(session.get.call_args.kwargs["proxy"], "http://proxy:3128")
		self.assertIn("User-Agent", session.get.call_args.kwargs["headers"])
		self.assertIn("Chrome", session.get.call_args.kwargs["headers"]["User-Agent"])
		args = spawn.await_args.args
		self.assertEqual(args, ("mpv", "--force-window=yes", "--really-quiet", "--no-terminal", str(pFile[0].resolve())))
		self.assertIs(spawn.await_args.kwargs["stderr"], asyncio.subprocess.PIPE)

	async def test_file_download_saves_to_downloads_with_unique_name(self):
		self.viewer.downloads = Path(self.viewer.directory.name)
		self.viewer.downloads.joinpath("doc.txt").write_text("занято")
		context, session = self.session_mock([b"file-data-1", b"file-data-2"], 24)
		with patch("max_term.images.aiohttp.ClientSession", return_value=context):
			pSaved = await self.viewer.download_file("https://cdn.example/doc.txt", "doc.txt")
		self.assertEqual(pSaved.name, "doc (1).txt")
		self.assertEqual(pSaved.parent, self.viewer.downloads)
		self.assertEqual(pSaved.read_bytes(), b"file-data-1file-data-2")
		self.assertTrue(pSaved.is_absolute())
		# Файлы загрузок не принудительно приватные: обычные права umask.
		self.assertNotEqual(pSaved.stat().st_mode & 0o777, 0o600)
		self.assertEqual(session.get.call_args.kwargs["proxy"], "http://proxy:3128")
		self.assertIn("User-Agent", session.get.call_args.kwargs["headers"])
		self.assertIn("Chrome", session.get.call_args.kwargs["headers"]["User-Agent"])

	async def test_file_download_rejects_unsafe_urls_and_cleans_partial_files(self):
		self.viewer.downloads = Path(self.viewer.directory.name)
		for sUrl in ("http://cdn.example/doc.txt", "file:///etc/passwd"):
			with self.assertRaises(ValueError):
				await self.viewer.download_file(sUrl, "doc.txt")
		self.assertEqual(list(self.viewer.downloads.iterdir()), [])
		context, session = self.session_mock([b"1234", b"5678"])
		with patch("max_term.images.aiohttp.ClientSession", return_value=context), patch("max_term.images.MAX_FILE", 4):
			with self.assertRaises(ValueError):
				await self.viewer.download_file("https://cdn.example/doc.txt", "doc.txt")
		self.assertEqual(list(self.viewer.downloads.iterdir()), [])

	async def test_file_download_escapes_path_components_in_name(self):
		self.viewer.downloads = Path(self.viewer.directory.name)
		context, session = self.session_mock([b"data"], 4)
		with patch("max_term.images.aiohttp.ClientSession", return_value=context):
			pSaved = await self.viewer.download_file("https://cdn.example/file", "../../secret.txt")
		self.assertEqual(pSaved.parent, self.viewer.downloads)
		self.assertEqual(pSaved.name, "secret.txt")
		self.assertEqual(pSaved.read_bytes(), b"data")

	async def test_parallel_downloads_of_same_name_get_unique_files(self):
		self.viewer.downloads = Path(self.viewer.directory.name)
		async def fake_download(sUrl, pDestination, *args, **kwargs):
			await asyncio.sleep(0.02)
			pDestination.write_bytes(b"payload")
		self.viewer._download = AsyncMock(side_effect=fake_download)
		first, second = await asyncio.gather(
			self.viewer.download_file("https://cdn.example/doc.txt", "doc.txt"),
			self.viewer.download_file("https://cdn.example/doc.txt", "doc.txt"))
		self.assertEqual(sorted((first.name, second.name)), ["doc (1).txt", "doc.txt"])
		self.assertEqual(first.read_bytes(), b"payload")
		self.assertEqual(second.read_bytes(), b"payload")
		self.assertEqual(len(list(self.viewer.downloads.iterdir())), 2)

	async def test_video_plays_in_kitty_overlay_when_mpv_supports_kitty(self):
		pVideo = Path(self.viewer.directory.name) / "video.mp4"
		pVideo.write_bytes(b"data")
		self.viewer.run_process = AsyncMock(side_effect=[
			(0, b"kitty\n", b""),  # mpv --vo=help
			(0, b"", b""), (0, b"", b"")])  # kitten @ launch
		with patch.dict("max_term.images.os.environ", {"KITTY_WINDOW_ID": "7", "KITTY_LISTEN_ON": "unix:/tmp/kitty-test"}), \
				patch("max_term.images.shutil.which", side_effect=lambda tool: "/usr/bin/" + tool if tool in ("mpv", "kitten") else None), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock()) as spawn:
			sWhere = await self.viewer.play_video(pVideo)
			self.assertEqual(await self.viewer.play_video(pVideo, bEnlarged=True), sWhere)
		self.assertEqual(sWhere, "в kitty-оверлее (mpv)")
		self.assertEqual(self.viewer.run_process.await_count, 3)
		self.assertEqual(self.viewer.run_process.await_args_list[0].args, ("mpv", "--vo=help"))
		args = self.viewer.run_process.await_args_list[1].args
		self.assertEqual(args[0], "kitten")
		self.assertIn("--type=overlay", args)
		self.assertIn("--", args)
		self.assertIn("mpv", args)
		self.assertIn("--vo=kitty", args)
		enlarged = self.viewer.run_process.await_args_list[2].args
		for sAxis in ("x", "y"):
			self.assertIn(f"--video-scale-{sAxis}=0.5", args)
			self.assertIn(f"--video-scale-{sAxis}=0.6", enlarged)
		self.assertIn(str(pVideo.resolve()), args)
		spawn.assert_not_awaited()

	async def test_video_falls_back_to_window_without_kitty_environment(self):
		pVideo = Path(self.viewer.directory.name) / "video.mp4"
		pVideo.write_bytes(b"data")
		self.viewer.run_process = AsyncMock(return_value=(0, b"kitty\n", b""))
		process = SimpleNamespace(returncode=None, stderr=None)
		process.wait = AsyncMock(side_effect=asyncio.TimeoutError())
		with patch.dict("max_term.images.os.environ", {"KITTY_WINDOW_ID": "", "KITTY_LISTEN_ON": ""}), \
				patch("max_term.images.shutil.which", side_effect=lambda tool: "/usr/bin/" + tool if tool in ("mpv", "kitten") else None), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as spawn:
			sWhere = await self.viewer.play_video(pVideo)
		self.assertEqual(sWhere, "во внешнем окне (mpv)")
		self.assertEqual(spawn.await_args.args[0], "mpv")
		self.viewer.run_process.assert_not_awaited()

	async def test_video_download_failure_cleans_partial_file(self):
		context, session = self.session_mock([b"partial", b""])
		with patch("max_term.images.aiohttp.ClientSession", return_value=context), \
				patch("max_term.images.MAX_VIDEO", 4):
			with self.assertRaises(ValueError):
				await self.viewer.download_video("https://cdn.example/video.mp4", Path(self.viewer.directory.name) / "v.mp4")
		self.assertEqual(list(Path(self.viewer.directory.name).glob("v.mp4")), [])

	async def test_download_cancellation_cleans_partial_file(self):
		# Отмена скачивания (закрытие приложения/тайм-аут извне) не должна
		# оставлять частичный файл; _download чистит его и пробрасывает отмену.
		pDest = Path(self.viewer.directory.name) / "video.mp4"
		async def chunks(nSize):
			yield b"partial"
			raise asyncio.CancelledError()
		response = SimpleNamespace(status=200, url=SimpleNamespace(scheme="https"), content_length=None, content=SimpleNamespace(iter_chunked=chunks))
		request = MagicMock()
		request.__aenter__ = AsyncMock(return_value=response)
		session = MagicMock()
		session.get.return_value = request
		context = MagicMock()
		context.__aenter__ = AsyncMock(return_value=session)
		with patch("max_term.images.aiohttp.ClientSession", return_value=context):
			with self.assertRaises(asyncio.CancelledError):
				await self.viewer.download_video("https://cdn.example/video.mp4", pDest)
		self.assertFalse(pDest.exists())

	async def test_file_download_cancellation_cleans_reserved_file(self):
		# Отмена в download_file не должна оставлять зарезервированный пустой
		# файл в папке загрузок.
		self.viewer.downloads = Path(self.viewer.directory.name)
		async def cancelled(sUrl, pDestination, *args, **kwargs):
			raise asyncio.CancelledError()
		self.viewer._download = AsyncMock(side_effect=cancelled)
		with self.assertRaises(asyncio.CancelledError):
			await self.viewer.download_file("https://cdn.example/doc.txt", "doc.txt")
		self.assertEqual(list(Path(self.viewer.directory.name).glob("doc.txt")), [])

	async def test_video_player_missing_reports_actionable_error(self):
		pVideo = Path(self.viewer.directory.name) / "video.mp4"
		pVideo.write_bytes(b"data")
		with patch("max_term.images.shutil.which", return_value=None):
			with self.assertRaisesRegex(RuntimeError, "mpv.*xdg-open"):
				await self.viewer.play_video(pVideo)

	async def test_http_video_url_is_rejected(self):
		with self.assertRaises(ValueError):
			await self.viewer.download_video("http://cdn.example/video.mp4", Path(self.viewer.directory.name) / "v.mp4")
		pImage = Path(self.viewer.directory.name) / "image '; touch unwanted.png"
		pImage.write_bytes(PNG)
		process = SimpleNamespace(returncode=0)
		process.communicate = AsyncMock(return_value=(b"", b""))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as spawn, \
				patch("max_term.images.get_log_path", return_value=Path("/tmp/max-term-state-test") / "max-term.log"):
			await self.viewer.launch(pImage)
		args = spawn.await_args.args
		self.assertEqual(args[:7], ("kitten", "@", "launch", "--wait-for-child-to-exit", "--type=overlay", "--cwd=current", sys.executable))
		self.assertNotIn("--keep-focus", args)
		self.assertEqual(args[7:], ("-m", "max_term.image_preview", "--log-dir", "/tmp/max-term-state-test", str(pImage.resolve())))

	async def test_remote_control_failure_reports_settings_without_fallback(self):
		pImage = Path(self.viewer.directory.name) / "image.png"
		pImage.write_bytes(PNG)
		process = SimpleNamespace(returncode=1)
		process.communicate = AsyncMock(return_value=(b"", b"Remote control is disabled"))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)) as spawn:
			with self.assertRaisesRegex(RuntimeError, "allow_remote_control socket-only.*listen_on"):
				await self.viewer.launch(pImage)
		spawn.assert_awaited_once()

	async def test_launch_uses_printed_exit_code_even_when_kitten_exits_zero(self):
		# kitten печатает код выхода оверлея в stdout, а сам завершается с 0:
		# ориентируемся на напечатанный код, иначе листание ←/→ теряется.
		pImage = Path(self.viewer.directory.name) / "image.png"
		pImage.write_bytes(PNG)
		process = SimpleNamespace(returncode=0)
		process.communicate = AsyncMock(return_value=(b"2\n", b""))
		with patch("max_term.images.shutil.which", return_value="/usr/bin/kitten"), \
				patch("max_term.images.asyncio.create_subprocess_exec", new=AsyncMock(return_value=process)):
			self.assertEqual(await self.viewer.launch(pImage), 2)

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
			# convert для миниатюры пишет в "PNG:/путь" — префикс формата не файл.
			sOutput = args[-1]
			if sOutput.startswith("PNG:"):
				sOutput = sOutput[4:]
			Path(sOutput).write_bytes(PNG)
			return 0, b"", b""
		self.viewer.download = download
		self.viewer.run_process = AsyncMock(side_effect=convert)
		with patch("max_term.images.MAX_PREVIEW", len(PNG) + 1), patch("max_term.images.shutil.which", return_value="/usr/bin/convert"):
			pPreview = await self.viewer.prepare(self.image)
		self.assertEqual(pPreview.read_bytes(), PNG)
		self.assertIn("-resize", self.viewer.run_process.await_args.args)

	async def test_viewer_thumbnails_and_files_cache_are_bounded_lru(self):
		# Кэши миниатюр и скачанных файлов не должны расти без границы:
		# свыше лимита вытесняется давно не использованная запись.
		with patch("max_term.images.MAX_CACHED_IMAGES", 2):
			for n in range(3):
				self.viewer.thumbnails[f"https://cdn.example/t{n}.png"] = b"data"
				self.viewer._cache_touch(self.viewer.thumbnails, f"https://cdn.example/t{n}.png")
				self.viewer._cache_prune(self.viewer.thumbnails)
			self.assertEqual(list(self.viewer.thumbnails), ["https://cdn.example/t1.png", "https://cdn.example/t2.png"])
			for n in range(3):
				self.viewer.files[f"https://cdn.example/f{n}.png"] = f"/tmp/preview{n}.png"
				self.viewer._cache_touch(self.viewer.files, f"https://cdn.example/f{n}.png")
				self.viewer._cache_prune(self.viewer.files)
			self.assertEqual(list(self.viewer.files), ["https://cdn.example/f1.png", "https://cdn.example/f2.png"])

	async def test_convert_has_disk_limit_against_decompression_bombs(self):
		# ImageMagick без -limit disk при переполнении памяти пишет дисковый кэш
		# в /tmp и может заполнить диск гигабайтами (decompression bomb).
		# Проверяем, что convert в prepare и thumbnail ограничивают и диск.
		async def download(sUrl, pFile):
			pFile.write_bytes(PNG + b"\x00" * 100)
		async def convert(*args):
			# convert для миниатюры пишет в "PNG:/путь" — префикс формата не файл.
			sOutput = args[-1]
			if sOutput.startswith("PNG:"):
				sOutput = sOutput[4:]
			Path(sOutput).write_bytes(PNG)
			return 0, b"", b""
		self.viewer.download = download
		self.viewer.run_process = AsyncMock(side_effect=convert)
		# prepare: крупный PNG уходит в конвертацию (MAX_PREVIEW мал) — видим -limit disk.
		with patch("max_term.images.MAX_PREVIEW", len(PNG) + 1), patch("max_term.images.shutil.which", return_value="/usr/bin/convert"):
			await self.viewer.prepare(self.image)
		argsPrepare = self.viewer.run_process.await_args.args
		self.assertIn("-limit", argsPrepare)
		self.assertIn("disk", argsPrepare)
		self.assertIn("128MiB", argsPrepare)
		# thumbnail: независимо от формата всегда конвертит превью.
		self.viewer.thumbnails.clear()
		self.viewer.files.clear()
		async def thumb_colors():
			return ("#000000", "#ffffff")
		self.viewer.thumbnail_colors = AsyncMock(side_effect=thumb_colors)
		self.viewer.run_process = AsyncMock(side_effect=convert)
		with patch("max_term.images.shutil.which", return_value="/usr/bin/convert"):
			await self.viewer.thumbnail(self.image)
		argsThumb = self.viewer.run_process.await_args.args
		self.assertIn("-limit", argsThumb)
		self.assertIn("disk", argsThumb)
