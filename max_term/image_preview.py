import os
import logging
import re
import select
import shutil
import subprocess
import sys
from pathlib import Path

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


def image_place(nColumns, nRows, *, bEnlarged=False):
	"""Прямоугольник попапа по центру, 60% экрана или 72% при увеличении.

	Kitten icat масштабирует большую картинку пропорционально под этот
	прямоугольник, маленькие оставляет
	в натуральном размере (scale-up не включён). Возвращает строку
	WxH@leftxTop для --place.
	"""
	dScale = 0.72 if bEnlarged else 0.6
	nW = max(1, round(nColumns * dScale))
	nH = max(1, round(nRows * dScale))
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


def sImageLabel(sPath):
	"""Короткая метка файла для диагностических логов: имя без каталога."""
	try:
		return Path(sPath).name
	except Exception:
		return str(sPath)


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
	# Диагностика выводится в stderr оверлея: его перехватывает и логирует
	# родитель (launch в images.py), поэтому она видна даже без настроенного
	# логирования внутри оверлея. Логгер берём с явным именем max_term.*:
	# при запуске `python -m` __name__ == "__main__", а для root-категории
	# configure_logging ставит WARNING, и INFO-строки терялись бы.
	sLog = logging.getLogger("max_term.image_preview")
	sPlace = image_place(*terminal_size(), bEnlarged="--enlarged" in sys.argv[2:])
	try:
		pImage = Path(sys.argv[1])
		nSize = pImage.stat().st_size if pImage.is_file() else -1
		with open(pImage, "rb") as stream:
			sHead = stream.read(16).hex()
	except Exception:
		nSize, sHead = -1, "?"
	def diag(sMsg):
		sLog.info(sMsg)
		print(sMsg, file=sys.stderr, flush=True)
	diag(f"Открываю изображение файл={sImageLabel(sys.argv[1])} байт={nSize} header={sHead} place={sPlace} "
		f"TERM={os.environ.get('TERM')} KITTY_WINDOW_ID={os.environ.get('KITTY_WINDOW_ID','')} "
		f"KITTY_LISTEN_ON={'да' if os.environ.get('KITTY_LISTEN_ON') else 'нет'}")
	result = subprocess.run(
		["kitten", "icat", "--stdin=no", "--place", sPlace, sys.argv[1]],
		stderr=subprocess.PIPE, timeout=60)
	sErr = result.stderr.decode("utf-8", errors="replace") if result.stderr else ""
	diag(f"kitten icat возврат: код={result.returncode} stderr={'{' + sErr[:200] + '}' if sErr else ''}")
	if result.returncode:
		sLog.error("kitten icat: код=%s stderr=%s", result.returncode, sErr)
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
		# Каталог лога передаёт родитель аргументом --log-dir (env в оверлее
		# kitty может не дойти). Для совместимости и тестов учитываем и env.
		sLogDir = None
		if "--log-dir" in sys.argv[1:]:
			nIdx = sys.argv.index("--log-dir")
			if nIdx + 1 < len(sys.argv):
				sLogDir = sys.argv[nIdx + 1]
				# Убираем из argv, чтобы show_image по-прежнему видел файл
				# в sys.argv[1], а --enlarged — в sys.argv[2:].
				del sys.argv[nIdx:nIdx + 2]
		if not sLogDir:
			sLogDir = os.environ.get("MAX_TERM_LOG_DIR")
		if not sLogDir:
			# Родитель мог не передать каталог (kitten-оверлей не всегда
			# пробрасывает аргументы/env). Падаем на стандартный каталог
			# состояния, чтобы диагностику оверлея было где увидеть.
			sLogDir = str(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "max-term")
		if sLogDir:
			configure_logging(sLogDir)
			bLogging = True
		return show_image()
	except Exception:
		logging.getLogger("max_term.image_preview").exception("Ошибка просмотра изображения")
		return 1
	finally:
		if bLogging:
			close_logging()


if __name__ == "__main__":
	sys.exit(main())
