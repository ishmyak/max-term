import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import tempfile
import uuid

from .images import image_format, MAX_DOWNLOAD


@dataclass
class COutgoingImage:
	path: Path
	name: str
	kind: str = "image"


@dataclass
class COutgoingFile:
	"""Произвольный файл для отправки (не изображение): позже грузится как pymax File."""
	path: Path
	name: str
	kind: str = "file"


class COutgoingImages:
	def __init__(self):
		self.directory = tempfile.TemporaryDirectory(prefix="max-term-outgoing-")

	def add_bytes(self, data, sName="Изображение из буфера"):
		if not data or len(data) > MAX_DOWNLOAD:
			raise ValueError("Изображение должно быть не больше 32 МиБ.")
		sFormat = image_format(data[:32])
		if sFormat not in ("png", "jpeg", "gif", "bmp", "webp"):
			raise ValueError("Для отправки выберите PNG, JPEG, GIF, BMP или WebP.")
		pFile = Path(self.directory.name) / (uuid.uuid4().hex + "." + sFormat)
		with pFile.open("xb") as stream:
			pFile.chmod(0o600)
			stream.write(data)
		return COutgoingImage(pFile, sName)

	def add_path(self, sPath):
		pSource = Path(sPath).expanduser().resolve(strict=True)
		if not pSource.is_file():
			raise ValueError("Выберите файл изображения.")
		with pSource.open("rb") as stream:
			data = stream.read(MAX_DOWNLOAD + 1)
		return self.add_bytes(data, pSource.name)

	def close(self):
		self.directory.cleanup()


class CClipboard:
	async def read_process(self, args, nLimit):
		process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
		async def read():
			chunks = []
			nSize = 0
			while True:
				chunk = await process.stdout.read(min(65536, nLimit + 1 - nSize))
				if not chunk:
					break
				chunks.append(chunk)
				nSize += len(chunk)
				if nSize > nLimit:
					raise ValueError("Содержимое буфера больше допустимого размера.")
			if await process.wait():
				raise RuntimeError("Не удалось прочитать буфер обмена.")
			return b"".join(chunks)
		try:
			return await asyncio.wait_for(read(), 5)
		finally:
			if process.returncode is None:
				process.kill()
				await process.wait()

	async def read(self):
		if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
			types = await self.read_process(("wl-paste", "--list-types"), 65536)
			def command(sType):
				return ("wl-paste", "--no-newline", "--type", sType)
		elif shutil.which("xclip") and os.environ.get("DISPLAY"):
			def command(sType):
				return ("xclip", "-selection", "clipboard", "-out", "-target", sType)
			types = await self.read_process(command("TARGETS"), 65536)
		else:
			raise RuntimeError("Для буфера обмена нужен xclip (X11) или wl-paste (Wayland).")
		types = types.decode(errors="replace").splitlines()
		for sType in ("image/png", "image/jpeg", "image/webp", "image/bmp", "image/gif"):
			if sType in types:
				return await self.read_process(command(sType), MAX_DOWNLOAD), True
		for sType in ("UTF8_STRING", "text/plain;charset=utf-8", "text/plain"):
			if sType in types:
				return await self.read_process(command(sType), 1024 * 1024), False
		raise ValueError("В буфере обмена нет изображения или текста.")
