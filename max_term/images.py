import asyncio
import hashlib
import logging
import os
import re
from pathlib import Path
import shutil
import ssl
import sys
import tempfile
from urllib.parse import urlsplit

import aiohttp

from .logging_setup import get_log_path


MAX_DOWNLOAD = 32 * 1024 * 1024
MAX_PREVIEW = 10 * 1024 * 1024
REMOTE_CONTROL_HINT = "kitty: в kitty.conf включите allow_remote_control socket-only и listen_on unix:/tmp/kitty-{kitty_pid}. Затем перезапустите kitty."


def image_format(data):
	if data.startswith(b"\x89PNG\r\n\x1a\n"):
		return "png"
	if data.startswith(b"\xff\xd8\xff"):
		return "jpeg"
	if data.startswith((b"GIF87a", b"GIF89a")):
		return "gif"
	if data.startswith(b"BM"):
		return "bmp"
	if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
		return "webp"
	if data.startswith((b"II\x2a\x00", b"MM\x00\x2a")):
		return "tiff"
	if data[4:8] == b"ftyp":
		if data[8:12] in (b"avif", b"avis"):
			return "avif"
		if data[8:12] in (b"heic", b"heix", b"mif1"):
			return "heic"
	return None


class CImageViewer:
	def __init__(self, sProxy=None, sCaFile=None):
		self.sProxy = sProxy
		self.context = ssl.create_default_context(cafile=sCaFile)
		self.directory = tempfile.TemporaryDirectory(prefix="max-term-images-")
		self.files = {}
		self.thumbnails = {}
		self.thumbnailColors = None
		self.lock = asyncio.Lock()

	async def run_process(self, *args):
		process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
		try:
			stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
		except (asyncio.CancelledError, asyncio.TimeoutError):
			if process.returncode is None:
				process.kill()
			await process.communicate()
			raise
		return process.returncode, stdout, stderr

	async def download(self, sUrl, pDestination):
		if urlsplit(sUrl).scheme != "https" or not urlsplit(sUrl).hostname:
			raise ValueError("Для изображения требуется HTTPS-ссылка MAX.")
		try:
			async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45), trust_env=True) as session:
				async with session.get(sUrl, proxy=self.sProxy, ssl=self.context) as response:
					if response.url.scheme != "https":
						raise ValueError("Загрузка картинки перенаправлена на незащищённый адрес.")
					if response.status != 200:
						raise RuntimeError(f"Не удалось скачать картинку: HTTP {response.status}. Обновите историю чата.")
					if response.content_length is not None and response.content_length > MAX_DOWNLOAD:
						raise ValueError("Картинка больше 32 МиБ; просмотр не загружает такие файлы.")
					nSize = 0
					with pDestination.open("wb") as stream:
						pDestination.chmod(0o600)
						async for chunk in response.content.iter_chunked(64 * 1024):
							nSize += len(chunk)
							if nSize > MAX_DOWNLOAD:
								raise ValueError("Картинка больше 32 МиБ; загрузка остановлена.")
							stream.write(chunk)
		except (aiohttp.ClientError, asyncio.TimeoutError) as error:
			raise RuntimeError("Не удалось скачать картинку. Проверьте сеть и обновите историю чата.") from error

	async def prepare(self, image):
		if image.localPath:
			return Path(image.localPath).resolve(strict=True)
		async with self.lock:
			pCached = self.files.get(image.url)
			if pCached and pCached.is_file():
				return pCached
			sKey = hashlib.sha256(image.url.encode()).hexdigest()
			pSource = Path(self.directory.name) / (sKey + ".download")
			pPreview = Path(self.directory.name) / (sKey + ".png")
			try:
				await self.download(image.url, pSource)
				with pSource.open("rb") as stream:
					sFormat = image_format(stream.read(32))
				if not sFormat:
					raise ValueError("Вложение не является поддерживаемым растровым изображением.")
				if pSource.stat().st_size > MAX_PREVIEW or sFormat in ("tiff", "heic", "avif"):
					if not shutil.which("convert"):
						raise RuntimeError("Для большой картинки или этого формата требуется ImageMagick (convert).")
					nCode, _, _ = await self.run_process("convert", "-limit", "memory", "128MiB", "-limit", "map", "256MiB",
						f"{sFormat}:{pSource}[0]", "-resize", "1600x1600>", "-strip", str(pPreview))
					if nCode or not pPreview.is_file() or not pPreview.stat().st_size or pPreview.stat().st_size > MAX_PREVIEW:
						raise RuntimeError("Не удалось подготовить уменьшенное изображение для kitty.")
					pPreview.chmod(0o600)
				else:
					pPreview = pSource.with_suffix("." + sFormat)
					pSource.replace(pPreview)
				self.files[image.url] = pPreview
				return pPreview
			finally:
				pSource.unlink(missing_ok=True)

	async def thumbnail_colors(self):
		if self.thumbnailColors is not None:
			return self.thumbnailColors
		colors = {"foreground": "#cccccc", "background": "#000000"}
		sWindowId = os.environ.get("KITTY_WINDOW_ID", "")
		if sWindowId.isdigit() and os.environ.get("KITTY_LISTEN_ON"):
			try:
				nCode, stdout, _ = await self.run_process("kitten", "@", "get-colors", "--match", "id:" + sWindowId)
				if not nCode:
					for sLine in stdout.decode(errors="replace").splitlines():
						parts = sLine.split()
						if len(parts) == 2 and parts[0] in colors and re.fullmatch(r"#[0-9a-fA-F]{6}", parts[1]):
							colors[parts[0]] = parts[1]
			except (OSError, asyncio.TimeoutError):
				pass
		sForeground, sBackground = colors["foreground"], colors["background"]
		def luminance(sColor):
			return sum(nWeight * int(sColor[nOffset:nOffset + 2], 16) for nWeight, nOffset in ((299, 1), (587, 3), (114, 5)))
		self.thumbnailColors = (sForeground, sBackground) if luminance(sForeground) < luminance(sBackground) else (sBackground, sForeground)
		return self.thumbnailColors

	async def thumbnail(self, image):
		pSource = await self.prepare(image)
		async with self.lock:
			if image.url in self.thumbnails:
				return self.thumbnails[image.url]
			if not shutil.which("convert"):
				raise RuntimeError("Для миниатюр требуется ImageMagick (convert).")
			sDark, sLight = await self.thumbnail_colors()
			pThumbnail = Path(self.directory.name) / (hashlib.sha256(image.url.encode()).hexdigest() + "-thumb.png")
			try:
				nCode, _, _ = await self.run_process("convert", "-limit", "memory", "128MiB", "-limit", "map", "256MiB",
					str(pSource) + "[0]", "-auto-orient", "-thumbnail", "160x80>", "-colorspace", "Gray", "-colorspace", "sRGB",
					"+level-colors", sDark + "," + sLight, "-strip", "PNG:" + str(pThumbnail))
				if nCode or not pThumbnail.is_file() or not 0 < pThumbnail.stat().st_size <= 128 * 1024:
					raise RuntimeError("Не удалось подготовить миниатюру.")
				data = pThumbnail.read_bytes()
				if image_format(data) != "png":
					raise RuntimeError("Не удалось подготовить PNG-миниатюру.")
				self.thumbnails[image.url] = data
				return data
			finally:
				pThumbnail.unlink(missing_ok=True)

	async def launch(self, pImage):
		pImage = Path(pImage).resolve(strict=True)
		if not pImage.is_file():
			raise ValueError("Файл изображения не найден.")
		if not shutil.which("kitten"):
			raise RuntimeError("Не найден kitten. Просмотр картинок требует терминал kitty.")
		args = ["kitten", "@", "launch", "--type=overlay", "--cwd=current"]
		if get_log_path():
			args.extend(["--env", "MAX_TERM_LOG_DIR=" + str(get_log_path().parent)])
		args.extend([sys.executable, "-m", "max_term.image_preview", str(pImage)])
		try:
			nCode, _, stderr = await self.run_process(*args)
		except asyncio.TimeoutError as error:
			raise RuntimeError("kitty не ответил. " + REMOTE_CONTROL_HINT) from error
		if nCode:
			logging.getLogger(__name__).error("Не удалось открыть оверлей kitty: код=%s stderr=%s", nCode, stderr.decode("utf-8", errors="replace"))
			sError = stderr.decode(errors="replace").lower()
			if any(sTerm in sError for sTerm in ("remote control", "socket", "connect", "tty")):
				raise RuntimeError(REMOTE_CONTROL_HINT)
			raise RuntimeError("kitty не смог открыть изображение поверх чата.")

	async def open(self, image):
		if not shutil.which("kitten"):
			raise RuntimeError("Не найден kitten. Просмотр картинок требует терминал kitty.")
		await self.launch(await self.prepare(image))

	def close(self):
		self.directory.cleanup()
