import os
import logging
import re
import select
import shutil
import subprocess
import sys

from prompt_toolkit.input import create_input
from prompt_toolkit.input.vt100_parser import Vt100Parser
from prompt_toolkit.keys import Keys

from .logging_setup import configure_logging, close_logging


class CPreviewInputParser(Vt100Parser):
	def _get_match(self, prefix):
		if prefix in ("\x1b[I", "\x1b[O"):
			return Keys.Ignore
		return super()._get_match(prefix)


def terminal_size():
	"""Размер окна попапа в клетках; 80×24, если терминал не отвечает."""
	try:
		size = os.get_terminal_size()
	except OSError:
		size = shutil.get_terminal_size((80, 24))
	if size.columns < 10 or size.lines < 4:
		return shutil.get_terminal_size((80, 24))
	return size.columns, size.lines


def image_place(nColumns, nRows):
	"""Прямоугольник попапа: 60% экрана, по центру.

	Высота и ширина не превышают 60% соответствующих размеров окна
	(прежние 50% + 20% по просьбе); kitten icat масштабирует большую
	картинку пропорционально под этот прямоугольник, маленькие — оставляет
	в натуральном размере (scale-up не включён). Возвращает строку
	WxH@leftxTop для --place.
	"""
	nW = max(1, round(nColumns * 0.6))
	nH = max(1, round(nRows * 0.6))
	nLeft = max(0, (nColumns - nW) // 2)
	nTop = max(0, (nRows - nH) // 2)
	return f"{nW}x{nH}@{nLeft}x{nTop}"


def scroll_image(sAmount):
	args = ["kitten", "@", "scroll-window", "--no-response"]
	sWindowId = os.environ.get("KITTY_WINDOW_ID", "")
	if sWindowId.isdigit():
		args.extend(["--match", "id:" + sWindowId])
	args.append(sAmount)
	subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
		stderr=subprocess.PIPE, check=True, timeout=5)


def navigation_code(sNav):
	"""Код выхода оверлея: 0 — закрыть, 1 — листать влево, 2 — листать вправо."""
	if sNav == "left":
		return 1
	if sNav == "right":
		return 2
	return 0


def wait_for_close(input, output, onScroll=None):
	# An overlay can inherit focus reports from the parent terminal window.
	input.vt100_parser = CPreviewInputParser(input.vt100_parser.feed_key_callback)
	bLeftPressed = False
	with input.raw_mode():
		try:
			output.write("\x1b[?1000h\x1b[?1006h")
			output.flush()
			while not input.closed:
				bReady = select.select([input.fileno()], [], [], 0.1)[0]
				keys = input.read_keys() if bReady else input.flush_keys()
				for key in keys:
					if key.key == Keys.Vt100MouseEvent:
						wheel = re.fullmatch(r"\x1b\[<(64|65);[0-9]+;[0-9]+M", key.data)
						if wheel and onScroll:
							onScroll("3-" if wheel.group(1) == "64" else "3+")
						match = re.fullmatch(r"\x1b\[<0;[0-9]+;[0-9]+([Mm])", key.data)
						if match:
							if match.group(1) == "M":
								bLeftPressed = True
							elif bLeftPressed:
								return None
					elif key.key == Keys.Left:
						# Листание открытых медиа влево/вправо (родитель
						# открывает соседнее вложение по коду выхода).
						return "left"
					elif key.key == Keys.Right:
						return "right"
					elif key.key not in (Keys.CPRResponse, Keys.Ignore):
						return None
		finally:
			output.write("\x1b[?1000l\x1b[?1006l")
			output.flush()
	return None


def show_image():
	# Попап не должен превышать половину экрана: картинка масштабируется
	# пропорционально под прямоугольник --place (по умолчанию icat тянет
	# её на всю ширину окна).
	result = subprocess.run(
		["kitten", "icat", "--stdin=no", "--place", image_place(*terminal_size()), sys.argv[1]],
		stderr=subprocess.PIPE)
	if result.returncode:
		logging.getLogger(__name__).error("kitten icat: код=%s stderr=%s", result.returncode, result.stderr.decode("utf-8", errors="replace"))
		return result.returncode
	scroll_image("start")
	input = create_input()
	try:
		bNav = wait_for_close(input, sys.stdout, scroll_image)
	finally:
		input.close()
	return navigation_code(bNav)


def main():
	bLogging = False
	try:
		if os.environ.get("MAX_TERM_LOG_DIR"):
			configure_logging(os.environ["MAX_TERM_LOG_DIR"])
			bLogging = True
		return show_image()
	except Exception:
		logging.getLogger(__name__).exception("Ошибка просмотра изображения")
		return 1
	finally:
		if bLogging:
			close_logging()


if __name__ == "__main__":
	sys.exit(main())
