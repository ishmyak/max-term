import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re


_handler = None
_logPath = None
_previous = {}
_secrets = set()

logging.getLogger("max_term").addHandler(logging.NullHandler())


def scrub(sText):
	"""Маскирует секреты и управляющие символы (общий для formatter и .error-файла)."""
	for sSecret in sorted(_secrets, key=len, reverse=True):
		sText = sText.replace(sSecret, "<скрыто>")
	sText = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*", "Bearer <скрыто>", sText)
	sText = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@", r"\1<скрыто>@", sText)
	sText = re.sub(r"(?i)((?:access_token|refresh_token|login_token|auth_token|token|password|authorization|secret)[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)", r"\1<скрыто>", sText)
	return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", lambda match: "\\x%02x" % ord(match.group()), sText)


class CLogFormatter(logging.Formatter):
	def format(self, record):
		sText = super().format(record)
		error = record.exc_info[1] if record.exc_info else None
		while error:
			stderr = getattr(error, "stderr", None)
			if stderr:
				sText += "\nstderr: " + (stderr.decode("utf-8", errors="replace") if isinstance(stderr, bytes) else str(stderr))
			error = error.__cause__
		return scrub(sText)


class CPrivateRotatingHandler(RotatingFileHandler):
	def emit(self, record):
		super().emit(record)
		if record.levelno >= logging.ERROR:
			# Маркер ошибки, общий с отдельным процессом просмотра изображений.
			# Записываем и санитизированный текст причины — индикатор в TUI показывает
			# его вместо голой точки; содержимое соответствует ПОСЛЕДНЕЙ ошибке любого
			# процесса (охранный touch + текст на каждый ERROR-record).
			path = Path(self.baseFilename).with_suffix(".error")
			try:
				path.touch(mode=0o600, exist_ok=True)
				path.chmod(0o600)
				sText = scrub(record.getMessage()).splitlines()[0]
				path.write_text(sText[: 400], encoding="utf-8", errors="replace")
			except OSError:
				pass

	def _open(self):
		stream = super()._open()
		os.fchmod(stream.fileno(), 0o600)
		return stream


def protect_secret(sValue):
	if sValue:
		_secrets.add(sValue)


def configure_sdk_logging():
	logger = logging.getLogger("pymax")
	logger.handlers = [_handler] if _handler else [logging.NullHandler()]
	logger.setLevel(logging.WARNING)
	logger.propagate = False


def configure_logging(pStateDir):
	global _handler, _logPath
	close_logging()
	directory = Path(pStateDir).expanduser()
	directory.mkdir(mode=0o700, parents=True, exist_ok=True)
	directory.chmod(0o700)
	path = directory / "max-term.log"
	path.touch(mode=0o600, exist_ok=True)
	path.chmod(0o600)
	handler = CPrivateRotatingHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8", errors="backslashreplace")
	handler.setFormatter(CLogFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
	_handler, _logPath = handler, path.resolve()
	for sName in ("", "max_term", "pymax"):
		logger = logging.getLogger(sName)
		_previous[sName] = (list(logger.handlers), logger.level, logger.propagate)
		logger.handlers = [handler]
		logger.setLevel(logging.INFO if sName == "max_term" else logging.WARNING)
		logger.propagate = False
	return _logPath


def get_log_path():
	return _logPath


def get_error_revision():
	if _logPath:
		try:
			return _logPath.with_suffix(".error").stat().st_mtime_ns
		except OSError:
			pass
	return None


def get_error_text():
	"""Текст причины последней ошибки (одна строка) для индикатора в TUI."""
	if _logPath:
		try:
			sText = _logPath.with_suffix(".error").read_text(encoding="utf-8", errors="replace").strip()
			return sText[: 400]
		except OSError:
			pass
	return ""


def close_logging():
	global _handler, _logPath
	for sName, (handlers, level, propagate) in _previous.items():
		logger = logging.getLogger(sName)
		logger.handlers, logger.propagate = handlers, propagate
		logger.setLevel(level)
	_previous.clear()
	if _handler:
		_handler.close()
	_handler, _logPath = None, None
	_secrets.clear()
