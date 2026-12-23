import base64
from collections import OrderedDict
import fcntl
import logging
import math
import secrets
import struct
import termios
import time


THUMBNAIL_COLUMNS = 19
THUMBNAIL_INDENT = 6
# Бюджет кэша миниатюр по количеству: base64-данные каждой записи могут
# занимать до ~170 КБ (160x160), поэтому без лимита в медиа-насыщенном чате
# память растёт без границы. Свыше лимита вытесняются записи, которые не
# использовались дольше всех (LRU, см. CThumbnailRenderer._prune).
THUMBNAIL_MAX_IMAGES = 256
# Интервал ретрая после неудачной загрузки миниатюры. Упавшая из-за сбоя
# сети картинка не должна пропадать из чата навсегда (см. failed), но и не
# должна дёргать сеть на каждом кадре, пока пользователь находится у неё.
THUMBNAIL_RETRY_SECONDS = 30


class CThumbnailRenderer:
	def __init__(self, app, load):
		self.app = app
		self.load = load
		self.images = OrderedDict()
		self.pending = set()
		# URL → время (time.monotonic) последней неудачной попытки загрузки.
		# Позволяет повторять ретрай через интервал, а не навсегда помечать
		# миниатюру битой (задача 10).
		self.failed = {}
		self.uploaded = set()
		self.displayed = set()
		self.nLayoutVersion = 0
		self.nNextId = secrets.randbelow(1 << 30) + 1

	def _touch(self, sUrl):
		"""Пометить миниатюру недавно использованной (LRU-актуальность)."""
		self.images.move_to_end(sUrl)

	def _prune(self):
		"""Вытеснить из кэша самые давно не использованные миниатюры.

		Освобождает и графический слой в терминале для снятых с экрана
		миниатюр и держит set'ы uploaded/displayed согласованными с images.
		"""
		while len(self.images) > THUMBNAIL_MAX_IMAGES:
			sOldest, (nId, _, _, _) = self.images.popitem(last=False)
			if nId in self.displayed:
				self.command(f"a=d,d=i,i={nId},q=2")
				self.displayed.discard(nId)
			self.uploaded.discard(nId)

	def command(self, sControl, sPayload=""):
		self.app.output.write_raw("\x1b_G" + sControl + ";" + sPayload + "\x1b\\")

	def clear(self):
		for nId in self.displayed:
			self.command(f"a=d,d=i,i={nId},q=2")
		self.displayed.clear()

	async def prepare(self, image):
		try:
			data = await self.load(image)
			# PNG/APNG хранит размеры в байтах 16..23; усечённый загрузчик данных
			# не должен молча стрелять struct.error — явно помечаем как сбой.
			if len(data) < 24:
				raise ValueError("Слишком короткий файл изображения для чтения размеров")
			nWidth, nHeight = struct.unpack(">II", data[16:24])
			self.images[image.url] = (self.nNextId, base64.b64encode(data).decode("ascii"), nWidth, nHeight)
			self.nNextId += 1
			self.nLayoutVersion += 1
			# Присваивание существующему ключу в OrderedDict не двигает его в конец;
			# явно помечаем запись свежей, чтобы она не была вытеснена раньше времени.
			self._touch(image.url)
			self._prune()
			self.failed.pop(image.url, None)
		except Exception:
			# Превью молча пропадало из чата: при любой ошибке загрузки/генерации
			# миниатюры оставляем след в логе, чтобы такие случаи были diagnosable.
			# Запоминаем время попытки — render повторит загрузку не сразу, а по
			# истечении THUMBNAIL_RETRY_SECONDS (см. условие в render).
			# Словарь failed ограничен сверху (LRU по времени вставки): в чате, где
			# картинки стабильно падают, он не должен расти бесконечно.
			self.failed[image.url] = time.monotonic()
			if len(self.failed) > THUMBNAIL_MAX_IMAGES:
				for sOldest in sorted(self.failed, key=self.failed.get)[:len(self.failed) - THUMBNAIL_MAX_IMAGES]:
					del self.failed[sOldest]
			logging.getLogger(__name__).exception("Не удалось подготовить миниатюру %s", image.url)
		finally:
			self.pending.discard(image.url)
			self.app.invalidate()

	def cell_size(self):
		try:
			nRows, nColumns, nWidth, nHeight = struct.unpack("HHHH", fcntl.ioctl(self.app.output.fileno(), termios.TIOCGWINSZ, bytes(8)))
			if nRows and nColumns and nWidth and nHeight:
				return nWidth / nColumns, nHeight / nRows
		except (OSError, TypeError, ValueError, NotImplementedError):
			pass
		return 1, 2

	def columns(self, image, cell=None):
		if image.url not in self.images:
			return THUMBNAIL_COLUMNS
		self._touch(image.url)
		_, _, nWidth, nHeight = self.images[image.url]
		dCellWidth, dCellHeight = cell or self.cell_size()
		return max(1, min(THUMBNAIL_COLUMNS, math.ceil(nWidth * 2 * dCellHeight / (nHeight * dCellWidth))))

	def render(self, window, document, rows, bObscured=False, *, obscured_regions=()):
		info = window.render_info
		if bObscured or self.app.is_done or info is None or window not in self.app.layout.visible_windows:
			return
		dCellWidth, dCellHeight = self.cell_size()
		for nPlacement, (nStart, image) in enumerate(rows, 1):
			nRow, nColumn = document.translate_index_to_position(nStart)
			first = info._rowcol_to_yx.get((nRow, nColumn))
			second = info._rowcol_to_yx.get((nRow + 1, nColumn))
			nColumns = self.columns(image, (dCellWidth, dCellHeight))
			if first is None or second != (first[0] + 1, first[1]) or info.window_width - nColumn < nColumns:
				continue
			nY, nX = first
			if any(nX < right and nX + nColumns > left and nY < bottom and nY + 2 > top
					for left, top, right, bottom in obscured_regions):
				continue
			if image.url not in self.images:
				# Не грузим одновременно больше двух миниатюр и не запускаем загрузку
				# повторно, пока она выполняется. Упавшие миниатюры не помечаются
				# битыми навсегда: после THUMBNAIL_RETRY_SECONDS с прошлой попытки
				# снова разрешаем ретрай (сетевой сбой мог быть временным).
				dLastAttempt = self.failed.get(image.url)
				bRetry = dLastAttempt is None or time.monotonic() - dLastAttempt >= THUMBNAIL_RETRY_SECONDS
				if image.url not in self.pending and bRetry and len(self.pending) < 2:
					self.pending.add(image.url)
					self.app.create_background_task(self.prepare(image))
				continue
			self._touch(image.url)
			nId, sData, nWidth, nHeight = self.images[image.url]
			if nId not in self.uploaded:
				for nOffset in range(0, len(sData), 4096):
					sChunk = sData[nOffset:nOffset + 4096]
					sControl = f"a=t,f=100,i={nId},q=2," if nOffset == 0 else "q=2,"
					self.command(sControl + f"m={int(nOffset + 4096 < len(sData))}", sChunk)
				self.uploaded.add(nId)
			self.app.output.write_raw("\x1b7")
			self.app.output.cursor_goto(first[0] + 1, first[1] + 1)
			sSize = "r=2" if nWidth * 2 * dCellHeight <= nHeight * THUMBNAIL_COLUMNS * dCellWidth else f"c={THUMBNAIL_COLUMNS}"
			self.command(f"a=p,i={nId},p={nPlacement},{sSize},C=1,q=2")
			self.app.output.write_raw("\x1b8")
			self.displayed.add(nId)
		self.app.output.flush()

	def close(self):
		for nId, _, _, _ in self.images.values():
			self.command(f"a=d,d=I,i={nId},q=2")
		self.app.output.flush()
		self.displayed.clear()
		self.uploaded.clear()
