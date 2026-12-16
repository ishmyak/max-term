import asyncio
from collections import OrderedDict
import hashlib
import logging
import os
import re
from pathlib import Path
import shutil
import ssl
import struct
import sys
import tempfile
from urllib.parse import urlsplit

import socket

import aiohttp

from .logging_setup import get_log_path


# Отдельный логгер для скачивания вложений: диагностика прокси/CDN.
logger = logging.getLogger(__name__)


# Приватные/служебные/loopback диапазоны IP, загрузка URL с которых блокируется
# (защита от SSRF): любые подозрительные хосты, резолвящиеся во внутренние
# адреса, не должны опрашиваться с сетевого контекста пользователя.
_PRIVATE_NETWORKS = (
	("127.0.0.0", "127.255.255.255"),
	("0.0.0.0", "0.255.255.255"),
	("10.0.0.0", "10.255.255.255"),
	("100.64.0.0", "100.127.255.255"),
	("169.254.0.0", "169.254.255.255"),
	("172.16.0.0", "172.31.255.255"),
	("192.168.0.0", "192.168.255.255"),
	("::1", "::1"),
	("fc00::", "fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff"),
	("fe80::", "febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff"),
)
_IP_LITERALS = ("127.", "10.", "192.168.", "169.254.", "100.64.", "172.16.",
	"172.17.", "172.18.", "172.19.", "172.2", "172.3", "[::1]", "0.0.0.0",
	"localhost")


def _is_private_ip(sHost):
	"""Является ли hostname (или литерал) приватным/служебным адресом."""
	sHost = (sHost or "").strip("[]").lower()
	if not sHost:
		return True
	if sHost in _IP_LITERALS:
		return True
	if any(sHost.startswith(sPrefix) for sPrefix in _IP_LITERALS[:-3]):
		return True
	try:
		import ipaddress
		oAddr = ipaddress.ip_address(sHost)
		return oAddr.is_private or oAddr.is_loopback or oAddr.is_link_local or oAddr.is_reserved
	except ValueError:
		# Не литерал — hostname; оставим проверку его резолвов ниже.
		return False


def _assert_public_host(sHost):
	"""Отклонить hostname, резолвящийся только во внутренние/loopback IP.

	SSRF-защита для URL из недоверенного сообщения. Явные приватные литералы
	и локальные имена блокируются сразу. Для обычного hostname проверяем его
	резолвы: если хотя бы один публичный IP — пропускаем (CDN отдаёт смесь
	адресов), если все приватные — отклоняем. Нe-resolvable hostname не
	блокируем: запрос к нему всё равно не уйдёт в сеть.
	"""
	if _is_private_ip(sHost):
		raise ValueError("Загрузка со внутреннего адреса запрещена.")
	try:
		sAddrs = socket.getaddrinfo(sHost, None)
	except socket.gaierror:
		return
	if sAddrs and not any(not _is_private_ip(aInfo[4][0]) for aInfo in sAddrs):
		raise ValueError("Загрузка со внутреннего адреса запрещена.")


def _download_label(sUrl):
	"""Безопасная метка для логов: схема://хост + путь (без query-токенов)."""
	try:
		parts = urlsplit(str(sUrl))
		if not parts.hostname:
			# Не-URL/служебная строка: оставляем как есть без query (по обрезке на ?).
			return str(sUrl).split("?", 1)[0]
		sPort = (":" + str(parts.port)) if parts.port else ""
		return f"{parts.scheme}://{parts.hostname.lower()}{sPort}{parts.path}"
	except Exception:
		return str(sUrl).split("?", 1)[0]


MAX_DOWNLOAD = 32 * 1024 * 1024
MAX_PREVIEW = 10 * 1024 * 1024
MAX_VIDEO = 2 * 1024 * 1024 * 1024
MAX_FILE = 4 * 1024 * 1024 * 1024
# Бюджет кэшей вложений (по количеству записей). Без лимита self.files и
# self.thumbnails, заполняемые на каждый уникальный URL, в медиа-насыщенных
# чатах растут без границы (PNG-миниатюра занимает до 128 КБ). Свыше лимита
# вытесняются записи, которые не использовались дольше всех (LRU).
MAX_CACHED_IMAGES = 256
# Дополнительный бюджет кэшей вложений по суммарному размеру: файлы на диске и
# миниатюры в памяти. 256 записей × 128 КБ миниатюры ≈ 32 МиБ основной запас;
# для «тяжёлых» больших файлов бюджет по байтам предотвращает разрастание диска.
MAX_CACHE_BYTES = 256 * 1024 * 1024
# CDN MAX выдаёт видеоссылку с подписью под srcAg=CHROME и отвечает 400
# на не-браузерный User-Agent (aiohttp/по умолчанию "Python/3.11 aiohttp/…").
CHROME_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
# Бюджет кэша скачанных видео (self.videoFiles): суммарный объём файлов на диске.
# Видео крупные (до MAX_VIDEO = 2 ГиБ), поэтому общий бюджет — 2 ГиБ и ведение
# в отдельном LRU с удалением файла с диска при вытеснении (иначе диск заполняется
# до закрытия приложения — дефект review_defects.md: видео вне LRU-бюджета).
MAX_VIDEO_CACHE_BYTES = 2 * 1024 * 1024 * 1024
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
		self.files = OrderedDict()
		self.thumbnails = OrderedDict()
		self.videoFiles = OrderedDict()
		self.thumbnailColors = None
		self._videoKittyVo = None
		self.downloads = Path.home() / "Downloads"
		self.lock = asyncio.Lock()
		self._downloadLock = asyncio.Lock()
		# Lock'и на отдельный URL вложения: скачивание одной картинки не должно
		# блокировать превью/конвертацию всех остальных (per-URL, а не один общий self.lock).
		self.urlLocks = {}
		# Ограничиваем число одновременно запускаемых внешних процессов
		# (convert/mpv/kitten): при быстром листании медиа не должно пикировать
		# нагрузки на CPU/память (каждый convert берёт до 128 МиБ).
		self._processSemaphore = asyncio.Semaphore(3)

	@staticmethod
	def _cache_touch(cache, key):
		"""Пометить запись в LRU-кэше недавно использованной."""
		cache.move_to_end(key)

	def _url_lock(self, sUrl):
		"""Per-URL asyncio.Lock: параллельные вложения качаются независимо."""
		entry = self.urlLocks.get(sUrl)
		if entry is None:
			entry = [asyncio.Lock(), 0]
			self.urlLocks[sUrl] = entry
		entry[1] += 1
		return entry

	def _url_lock_done(self, sUrl):
		"""Освободить ссылку на per-URL lock; когда клиентов не осталось — убрать из словаря."""
		entry = self.urlLocks.get(sUrl)
		if entry is not None:
			entry[1] -= 1
			if entry[1] <= 0:
				del self.urlLocks[sUrl]

	@staticmethod
	def _cache_prune(cache, bBytes=False):
		"""Ограничить LRU-кэш сверху бюджетом, вытесняя давние записи.

		Помимо числа записей (MAX_CACHED_IMAGES) учитываем суммарный объём:
		для thumbnails — память в байтах, для files — размер на диске. Это
		дополняет лимит количества для «тяжёлых» чатов.
		"""
		if bBytes:
			nTotal = 0
			for value in cache.values():
				if isinstance(value, (bytes, bytearray)):
					nTotal += len(value)
				elif isinstance(value, (str, os.PathLike)):
					try:
						nTotal += os.path.getsize(value)
					except OSError:
						pass
			while nTotal > MAX_CACHE_BYTES and cache:
				key, value = cache.popitem(last=False)
				if isinstance(value, (bytes, bytearray)):
					nTotal -= len(value)
				elif isinstance(value, (str, os.PathLike)):
					try:
						nTotal -= os.path.getsize(value)
					except OSError:
						pass
			return
		while len(cache) > MAX_CACHED_IMAGES:
			cache.popitem(last=False)

	@staticmethod
	def _cache_prune_videos(cache):
		"""Вытеснить кэш скачанных видео по суммарному объёму, удаляя файл с диска.

		Видео крупные и не должны копиться до закрытия приложения (дефект review):
		при превышении MAX_VIDEO_CACHE_BYTES самую давнюю запись вытесняем и
		удаляем соответствующий файл с диска. Значения — пути к .mp4 на диске.
		"""
		nTotal = 0
		for value in cache.values():
			try:
				nTotal += os.path.getsize(value)
			except OSError:
				pass
		while nTotal > MAX_VIDEO_CACHE_BYTES and cache:
			key, value = cache.popitem(last=False)
			try:
				nTotal -= os.path.getsize(value)
			except OSError:
				pass
			try:
				Path(value).unlink(missing_ok=True)
			except OSError:
				pass

	async def run_process(self, *args):
		async with self._processSemaphore:
			process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
			try:
				stdout, stderr = await asyncio.wait_for(process.communicate(), 30)
			except (asyncio.CancelledError, asyncio.TimeoutError):
				if process.returncode is None:
					process.kill()
				await process.communicate()
				raise
			return process.returncode, stdout, stderr

	async def _download(self, sUrl, pDestination, sItem, nMaxBytes, sLimitText, nTimeout, bChromeAgent=False, bPrivate=True):
		"""Единый скачиватель вложений (картинка/видео/файл).

		Все варианты используют одинаковую защиту: только HTTPS, контроль
		редиректов, лимит размера, очистка частичного файла и одинаковые
		сообщения об ошибках. Браузерный User-Agent передаётся для ссылок
		CDN, требующих подписи srcAg=CHROME.
		"""
		if urlsplit(sUrl).scheme != "https" or not urlsplit(sUrl).hostname:
			raise ValueError(f"Для {sItem} требуется HTTPS-ссылка MAX.")
		# SSRF-защита: URL приходит из недоверенного сообщения (бот/чат), поэтому
		# отклоняем хосты, резолвящиеся во внутренние/loopback адреса и явные
		# приватные литералы — нельзя опрашивать локальные службы с контекста
		# пользователя. Проверяем и начальный хост, и финальный (после редиректа).
		_assert_public_host(urlsplit(sUrl).hostname)
		kwargs = {"proxy": self.sProxy, "ssl": self.context}
		if bChromeAgent:
			kwargs["headers"] = {"User-Agent": CHROME_USER_AGENT}
		logger.info("Скачиваю %s: %s прокси=%s", sItem, _download_label(sUrl), self.sProxy or "(env)")
		try:
			async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=nTimeout), trust_env=True) as session:
				async with session.get(sUrl, **kwargs) as response:
					if response.url.scheme != "https":
						raise ValueError(f"Скачивание {sItem} перенаправлено на незащищённый адрес.")
					# Редирект мог привести на внутренний хост: повторяем SSRF-проверку.
					sFinalHost = getattr(response.url, "host", None)
					if sFinalHost:
						_assert_public_host(sFinalHost)
					logger.info("Скачивание %s: HTTP %s по %s (лимит %s байт)", sItem, response.status, _download_label(str(response.url)), nMaxBytes)
					if response.status != 200:
						raise RuntimeError(f"Не удалось скачать {sItem}: HTTP {response.status}. Обновите историю чата.")
					if response.content_length is not None and response.content_length > nMaxBytes:
						raise ValueError(sLimitText)
					nSize = 0
					if bPrivate:
						# Кэш картинок/видео — личные данные: создаём приватный файл
						# сразу с закрытыми правами (без окна между созданием и chmod).
						nFd = os.open(pDestination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
						try:
							async for chunk in response.content.iter_chunked(256 * 1024):
								nSize += len(chunk)
								if nSize > nMaxBytes:
									raise ValueError(sLimitText)
								os.write(nFd, chunk)
						finally:
							os.close(nFd)
					else:
						# Скачанные файлы (Downloads) получают обычные права umask.
						with pDestination.open("wb") as stream:
							async for chunk in response.content.iter_chunked(256 * 1024):
								nSize += len(chunk)
								if nSize > nMaxBytes:
									raise ValueError(sLimitText)
								stream.write(chunk)
					logger.info("Скачивание %s завершено: %s байт в %s", sItem, nSize, pDestination)
		except (aiohttp.ClientError, asyncio.TimeoutError) as error:
			pDestination.unlink(missing_ok=True)
			# Диагностика разрыва сети/прокси: класс исключения, HTTP-статус
			# (для 407/4xx) и целевой хост (запрос, на который ответил прокси/CDN).
			nStatus = getattr(error, "status", None)
			sErrUrl = getattr(error, "request_info", None)
			sErrReal = getattr(sErrUrl, "real_url", None) if sErrUrl is not None else None
			logger.warning("Не удалось скачать %s: %s (статус=%s, реальный url=%s), метка=%s",
				sItem, type(error).__name__, nStatus,
				_download_label(str(sErrReal)) if sErrReal else None, _download_label(sUrl))
			raise RuntimeError(f"Не удалось скачать {sItem}. Проверьте сеть и обновите историю чата.") from error
		except asyncio.CancelledError:
			# Отмена скачивания (закрытие приложения/тайм-аут извне) не должна
			# оставлять частичный файл: чистим и пробрасываем отмену.
			pDestination.unlink(missing_ok=True)
			raise
		except Exception:
			pDestination.unlink(missing_ok=True)
			logger.warning("Ошибка скачивания %s: %s", sItem, _download_label(sUrl), exc_info=True)
			raise

	async def download(self, sUrl, pDestination):
		await self._download(sUrl, pDestination, "картинку", MAX_DOWNLOAD,
			"Картинка больше 32 МиБ; просмотр не загружает такие файлы.", 45)

	async def prepare(self, image):
		if image.localPath:
			return Path(image.localPath).resolve(strict=True)
		sUrl = image.url
		# Per-URL lock: параллельные вложения (разные URL) качаются независимо,
		# не блокируя превью друг друга (был один общий self.lock).
		entry = self._url_lock(sUrl)
		try:
			await entry[0].acquire()
			pCached = self.files.get(sUrl)
			if pCached and pCached.is_file():
				self._cache_touch(self.files, sUrl)
				return pCached
			sKey = hashlib.sha256(sUrl.encode()).hexdigest()
			pSource = Path(self.directory.name) / (sKey + ".download")
			pPreview = Path(self.directory.name) / (sKey + ".png")
			try:
				await self.download(sUrl, pSource)
				with pSource.open("rb") as stream:
					sFormat = image_format(stream.read(32))
				if not sFormat:
					raise ValueError("Вложение не является поддерживаемым растровым изображением.")
				if pSource.stat().st_size > MAX_PREVIEW or sFormat in ("tiff", "heic", "avif"):
					if not shutil.which("convert"):
						raise RuntimeError("Для большой картинки или этого формата требуется ImageMagick (convert).")
					nCode, _, _ = await self.run_process("convert", "-limit", "memory", "128MiB", "-limit", "map", "256MiB", "-limit", "disk", "128MiB",
						f"{sFormat}:{pSource}[0]", "-resize", "1600x1600>", "-strip", str(pPreview))
					if nCode or not pPreview.is_file() or not pPreview.stat().st_size or pPreview.stat().st_size > MAX_PREVIEW:
						raise RuntimeError("Не удалось подготовить уменьшенное изображение для kitty.")
					pPreview.chmod(0o600)
				else:
					pPreview = pSource.with_suffix("." + sFormat)
					pSource.replace(pPreview)
				self.files[sUrl] = pPreview
				self._cache_touch(self.files, sUrl)
				self._cache_prune(self.files, bBytes=True)
				return pPreview
			finally:
				pSource.unlink(missing_ok=True)
		finally:
			entry[0].release()
			self._url_lock_done(sUrl)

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
		sUrl = image.url
		entry = self._url_lock(sUrl)
		try:
			await entry[0].acquire()
			if sUrl in self.thumbnails:
				self._cache_touch(self.thumbnails, sUrl)
				return self.thumbnails[sUrl]
			if not shutil.which("convert"):
				raise RuntimeError("Для миниатюр требуется ImageMagick (convert).")
			sDark, sLight = await self.thumbnail_colors()
			pThumbnail = Path(self.directory.name) / (hashlib.sha256(sUrl.encode()).hexdigest() + "-thumb.png")
			try:
				nCode, _, _ = await self.run_process("convert", "-limit", "memory", "128MiB", "-limit", "map", "256MiB", "-limit", "disk", "128MiB",
					str(pSource) + "[0]", "-auto-orient", "-thumbnail", "160x160!", "-colorspace", "Gray", "-colorspace", "sRGB",
					"+level-colors", sDark + "," + sLight, "-strip", "PNG:" + str(pThumbnail))
				if nCode or not pThumbnail.is_file() or not 0 < pThumbnail.stat().st_size <= 128 * 1024:
					raise RuntimeError("Не удалось подготовить миниатюру.")
				if image.kind == "video":
					# Значок видео по центру превью: тёмный скруглённый бейдж
					# с белым треугольником "воспроизведение". ImageMagick не
					# рисует -draw с отрицательными координатами, поэтому центр
					# и размер бейджа считаем от фактического размера миниатюры.
					with pThumbnail.open("rb") as stream:
						sHeader = stream.read(24)
						if len(sHeader) < 24:
							raise RuntimeError("Слишком короткий PNG-заголовок миниатюры видео")
						nWidth, nHeight = struct.unpack(">II", sHeader[16:24])
					dScale = min(1.0, nWidth / 52, nHeight / 28)
					nBw, nBh = max(1, round(52 * dScale)), max(1, round(28 * dScale))
					nX1, nY1 = nWidth // 2 - nBw // 2, nHeight // 2 - nBh // 2
					nX2, nY2 = nX1 + nBw, nY1 + nBh
					nLeft, nRight = nWidth // 2 - max(1, round(11 * dScale)), nWidth // 2 + max(1, round(13 * dScale))
					nTop, nBottom = nHeight // 2 - max(1, round(11 * dScale)), nHeight // 2 + max(1, round(11 * dScale))
					nCode, _, _ = await self.run_process("convert", str(pThumbnail),
						"-fill", "rgba(0,0,0,0.55)", "-draw", f"roundrectangle {nX1},{nY1} {nX2},{nY2} {max(1, round(9 * dScale))},{max(1, round(9 * dScale))}",
						"-fill", "white", "-draw", f"polygon {nLeft},{nTop} {nLeft},{nBottom} {nRight},{nHeight // 2}",
						"-strip", "PNG:" + str(pThumbnail))
					if nCode or not pThumbnail.is_file() or not 0 < pThumbnail.stat().st_size <= 128 * 1024:
						raise RuntimeError("Не удалось нанести значок видео на миниатюру.")
				data = pThumbnail.read_bytes()
				if image_format(data) != "png":
					raise RuntimeError("Не удалось подготовить PNG-миниатюру.")
				self.thumbnails[sUrl] = data
				self._cache_touch(self.thumbnails, sUrl)
				self._cache_prune(self.thumbnails, bBytes=True)
				return data
			finally:
				pThumbnail.unlink(missing_ok=True)
		finally:
			entry[0].release()
			self._url_lock_done(sUrl)

	async def download_video(self, sUrl, pDestination):
		await self._download(sUrl, pDestination, "видео", MAX_VIDEO,
			"Видео больше 2 ГиБ; просмотр не загружает такие файлы.", 600, bChromeAgent=True)

	async def download_file(self, sUrl, sName):
		"""Скачать файл в папку загрузок; возвращает путь к сохранённому файлу."""
		# Имя приходит из недоверенного сообщения. Берём только последний компонент
		# пути (обрезая разделители), убираем "."/".."-токены и управляющие символы.
		sRaw = str(sName or "файл").replace("\\", "/")
		sName = sRaw.split("/")[-1] if sRaw else ""
		sName = "файл" if not sName or sName in (".", "..") else sName
		sName = re.sub(r"[\x00-\x1f]+", "_", sName) or "файл"
		pDirectory = self.downloads
		try:
			pDirectory.mkdir(parents=True, exist_ok=True)
		except OSError:
			pDirectory = Path.home()
		# Имя резервируется под блокировкой: параллельные скачивания файлов
		# с одинаковым именем не должны писать в один и тот же путь.
		async with self._downloadLock:
			pDestination = pDirectory / sName
			nCopy = 1
			while pDestination.exists():
				pSource = Path(sName)
				pDestination = pDirectory / f"{pSource.stem} ({nCopy}){pSource.suffix}"
				nCopy += 1
			pDestination.touch()
		try:
			await self._download(sUrl, pDestination, "файл", MAX_FILE,
				"Файл больше 4 ГиБ; скачивание остановлено.", 600, bChromeAgent=True, bPrivate=False)
		except asyncio.CancelledError:
			# Отмена не должна оставлять зарезервированный пустой файл в Downloads.
			pDestination.unlink(missing_ok=True)
			raise
		except Exception:
			pDestination.unlink(missing_ok=True)
			raise
		return pDestination

	async def _mpv_supports_kitty(self):
		"""Поддерживает ли установленный mpv вывод --vo=kitty (кэшируется)."""
		if self._videoKittyVo is None:
			if not shutil.which("mpv"):
				self._videoKittyVo = False
			else:
				nCode, stdout, _ = await self.run_process("mpv", "--vo=help")
				self._videoKittyVo = not nCode and b"kitty" in stdout
		return self._videoKittyVo

	async def play_video(self, pVideo, *, bEnlarged=False):
		pVideo = Path(pVideo).resolve(strict=True)
		if not pVideo.is_file():
			raise ValueError("Файл видео не найден.")
		# Видео прямо в kitty: mpv --vo=kitty в оверлейном окне (как картинки).
		# Оверлей даёт mpv собственный терминал: клавиши (q, стрелки) работают,
		# а сам чат не перекрывается.
		if (shutil.which("kitten") and os.environ.get("KITTY_WINDOW_ID", "").isdigit()
				and os.environ.get("KITTY_LISTEN_ON") and await self._mpv_supports_kitty()):
			# Ограничиваем размер видео относительно окна терминала.
			sScale = "0.6" if bEnlarged else "0.5"
			args = ["kitten", "@", "launch", "--type=overlay", "--cwd=current", "--",
				"mpv", "--vo=kitty", "--video-scale-x=" + sScale, "--video-scale-y=" + sScale,
				"--really-quiet", str(pVideo)]
			try:
				nCode, _, stderr = await self.run_process(*args)
			except asyncio.TimeoutError as error:
				raise RuntimeError("kitty не ответил. " + REMOTE_CONTROL_HINT) from error
			if nCode:
				sError = stderr.decode("utf-8", errors="replace").lower()
				if any(sTerm in sError for sTerm in ("remote control", "socket", "connect", "tty")):
					raise RuntimeError(REMOTE_CONTROL_HINT)
				raise RuntimeError(f"kitty не смог открыть видео поверх чата (код {nCode}).")
			return "в kitty-оверлее (mpv)"
		if shutil.which("mpv"):
			args = ["mpv", "--force-window=yes", "--really-quiet", "--no-terminal", str(pVideo)]
			sWhere = "во внешнем окне (mpv)"
		elif shutil.which("xdg-open"):
			args = ["xdg-open", str(pVideo)]
			sWhere = "системным обработчиком (xdg-open)"
		else:
			raise RuntimeError("Не найден видеоплеер: установите mpv (для вывода видео в kitty) или xdg-open.")
		process = await asyncio.create_subprocess_exec(*args,
			stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, start_new_session=True)
		try:
			await asyncio.wait_for(process.wait(), 2)
		except asyncio.TimeoutError:
			return sWhere  # Плеер работает: процесс жив.
		sError = ""
		try:
			if process.stderr:
				sError = (await asyncio.wait_for(process.stderr.read(), 2)).decode("utf-8", errors="replace")[-300:].strip()
		except Exception:
			pass
		raise RuntimeError(f"Видеоплеер завершился сразу после запуска (код {process.returncode}).{(' ' + sError) if sError else ''}")

	async def open_video(self, sUrl, image, *, bEnlarged=False):
		vId = hashlib.sha256(sUrl.encode()).hexdigest()
		pVideo = Path(self.directory.name) / (vId + ".mp4")
		# Видео держим в LRU-кэше: повторный просмотр того же ролика не должен
		# перекачиваться заново, а при переполнении бюджета старые файлы
		# удаляются с диска (не копятся до закрытия приложения).
		pCached = self.videoFiles.get(sUrl)
		if pCached and Path(pCached).is_file():
			self._cache_touch(self.videoFiles, sUrl)
		else:
			await self.download_video(sUrl, pVideo)
			self.videoFiles[sUrl] = pVideo
			self._cache_prune_videos(self.videoFiles)
		return await self.play_video(pVideo, bEnlarged=bEnlarged)

	async def launch(self, pImage, *, bEnlarged=False):
		pImage = Path(pImage).resolve(strict=True)
		if not pImage.is_file():
			raise ValueError("Файл изображения не найден.")
		if not shutil.which("kitten"):
			raise RuntimeError("Не найден kitten. Просмотр картинок требует терминал kitty.")
		# --wait-for-child-to-exit: kitten печатает код выхода оверлея вместо
		# id окна и завершается вместе с ним. Кодом 0 закрытие, 1 — листание
		# влево, 2 — вправо (см. image_preview.navigation_code), поэтому
		# ожидание не ограничено таймаутом: картинку можно смотреть сколько угодно.
		args = ["kitten", "@", "launch", "--wait-for-child-to-exit", "--type=overlay", "--cwd=current"]
		# Каталог диагностического лога передаётся аргументом (не env): kitten
		# с --type=overlay н влjгуа не пробрасывает --env вложенному процессу,
		# а аргументы после "--" доходят гарантированно (как --enlarged).
		sLogDir = str(get_log_path().parent) if get_log_path() else os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")) + "/max-term"
		args.extend([sys.executable, "-m", "max_term.image_preview", "--log-dir", sLogDir, str(pImage)])
		if bEnlarged:
			args.append("--enlarged")
		logger.info("Открываю оверлей изображения %s (байт=%s, enlarged=%s, log_dir=%s)",
			pImage.name, pImage.stat().st_size if pImage.is_file() else -1, bEnlarged, sLogDir)
		process = await asyncio.create_subprocess_exec(*args,
			stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
		try:
			stdout, stderr = await process.communicate()
		except asyncio.CancelledError:
			if process.returncode is None:
				process.kill()
			await process.communicate()
			raise
		# kitten печатает код выхода оверлея в stdout, но сам завершается
		# с кодом 0, поэтому ориентируемся на напечатанный код (а не на
		# returncode процесса kitten). При сигнале печатается имя сигнала
		# или отрицательное число; непарсимое — считаем кодом 0.
		sFirst = stdout.decode("utf-8", errors="replace").strip().splitlines()[0] if stdout.strip() else ""
		try:
			nCode = int(sFirst)
		except ValueError:
			nCode = process.returncode
		# Диагностика запуска оверлея: код выхода image_preview и первые
		# строки его stdout — так видно, реально ли запустился процесс или
		# упал на старте (тогда код 1 маскируется под листание влево).
		logger.info("Оверлей завершился: nCode=%s process.returncode=%s stdout_first=%r",
			nCode, process.returncode, sFirst[:80])
		# Коды 1/2 оверлей использует для листания (см. navigation_code),
		# поэтому код выхода сам по себе не признак ошибки: kitten-клиент
		# при сбое управления пишет диагноз в stderr, при штатном
		# завершении оверлея stderr пуст.
		sStderr = stderr.decode("utf-8", errors="replace") if stderr else ""
		# Диагностика оверлея (image_preview пишет свои строки в stderr) всегда
		# попадает в главный лог — даже при штатном листании, чтобы отследить
		# пустую отрисовку.
		if sStderr.strip():
			logger.info("Диагностика оверлея stderr: %s", sStderr[:2000])
		if nCode not in (0, 1, 2) or (nCode != 0 and stderr.strip()):
			logger.error("Не удалось открыть оверлей kitty: код=%s stderr=%s", nCode, sStderr)
			sError = sStderr.lower()
			if any(sTerm in sError for sTerm in ("remote control", "socket", "connect", "tty")):
				raise RuntimeError(REMOTE_CONTROL_HINT)
			raise RuntimeError("kitty не смог открыть изображение поверх чата.")
		return nCode

	async def open(self, image, *, bEnlarged=False):
		if not shutil.which("kitten"):
			if not shutil.which("xdg-open"):
				raise RuntimeError("Не найден kitten. Просмотр картинок требует терминал kitty.")
			# Kit kitty недоступен — открываем системным обработчиком (xdg-open),
			# чтобы просмотр вложений работал и вне kitty-терминала.
			pImage = await self.prepare(image)
			logger.info("kitten недоступен — открываю изображение системным обработчиком xdg-open: %s", pImage)
			await self.run_process("xdg-open", str(pImage))
			return 0
		pImage = await self.prepare(image)
		if bEnlarged and shutil.which("convert"):
			with tempfile.TemporaryDirectory(dir=self.directory.name) as directory:
				pEnlarged = Path(directory) / "preview.png"
				if await self.enlarge_image(pImage, pEnlarged):
					return await self.launch(pEnlarged, bEnlarged=True)
		# Код выхода оверлея: 0 — закрыто, 1 — листать влево, 2 — вправо.
		return await self.launch(pImage, bEnlarged=bEnlarged)

	async def enlarge_image(self, pImage, pEnlarged):
		try:
			with pImage.open("rb") as stream:
				header = stream.read(32)
				sFormat = image_format(header)
				# APNG и анимированный WebP передаём Kitty без перекодирования.
				if sFormat == "png":
					rest = stream.read(MAX_PREVIEW + 1)
					if len(rest) > MAX_PREVIEW or b"acTL" in header + rest:
						return False
				elif sFormat == "webp":
					if len(header) < 21 or (header[12:16] == b"VP8X" and header[20] & 2):
						return False
				elif sFormat not in ("jpeg", "bmp"):
					return False
			nCode, _, _ = await self.run_process("convert", "-limit", "memory", "128MiB",
				"-limit", "map", "256MiB", "-limit", "disk", "128MiB",
				f"{sFormat}:{pImage}", "-auto-orient", "-resize", "120%", "-strip", str(pEnlarged))
			return nCode == 0 and 0 < pEnlarged.stat().st_size <= MAX_PREVIEW
		except (OSError, asyncio.TimeoutError):
			return False

	def close(self):
		self.directory.cleanup()
