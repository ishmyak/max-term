import base64
import fcntl
import logging
import math
import secrets
import struct
import termios


THUMBNAIL_COLUMNS = 19
THUMBNAIL_INDENT = 6


class CThumbnailRenderer:
	def __init__(self, app, load):
		self.app = app
		self.load = load
		self.images = {}
		self.pending = set()
		self.failed = set()
		self.uploaded = set()
		self.displayed = set()
		self.nLayoutVersion = 0
		self.nNextId = secrets.randbelow(1 << 30) + 1

	def command(self, sControl, sPayload=""):
		self.app.output.write_raw("\x1b_G" + sControl + ";" + sPayload + "\x1b\\")

	def clear(self):
		for nId in self.displayed:
			self.command(f"a=d,d=i,i={nId},q=2")
		self.displayed.clear()

	async def prepare(self, image):
		try:
			data = await self.load(image)
			nWidth, nHeight = struct.unpack(">II", data[16:24])
			self.images[image.url] = (self.nNextId, base64.b64encode(data).decode("ascii"), nWidth, nHeight)
			self.nNextId += 1
			self.nLayoutVersion += 1
		except Exception:
			# Превью молча пропадало из чата: при любой ошибке загрузки/генерации
			# миниатюры оставляем след в логе, чтобы такие случаи были diagnosable.
			self.failed.add(image.url)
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
		_, _, nWidth, nHeight = self.images[image.url]
		dCellWidth, dCellHeight = cell or self.cell_size()
		return max(1, min(THUMBNAIL_COLUMNS, math.ceil(nWidth * 2 * dCellHeight / (nHeight * dCellWidth))))

	def render(self, window, document, rows, bObscured=False):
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
			if image.url not in self.images:
				if image.url not in self.pending and image.url not in self.failed and len(self.pending) < 2:
					self.pending.add(image.url)
					self.app.create_background_task(self.prepare(image))
				continue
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
