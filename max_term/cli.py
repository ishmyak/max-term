import argparse
import asyncio
import getpass
import logging
import os
from pathlib import Path
import sys

from .model import CDemoBackend, safe_text
from .tui import CTerminal
from .logging_setup import configure_logging, close_logging, protect_secret, get_log_path


async def run_terminal(terminal):
	loop = asyncio.get_running_loop()
	previous = loop.get_exception_handler()
	def on_error(loop, context):
		error = context.get("exception")
		logging.getLogger(__name__).error("Необработанная ошибка asyncio: %s", context.get("message", ""), exc_info=(type(error), error, error.__traceback__) if error else None)
	loop.set_exception_handler(on_error)
	try:
		await terminal.run()
	finally:
		loop.set_exception_handler(previous)


def main():
	parser = argparse.ArgumentParser(description="MAX в терминале")
	modes = parser.add_mutually_exclusive_group()
	modes.add_argument("--demo", action="store_true", help="автономный режим без подключения к MAX")
	modes.add_argument("--bot", action="store_true", help="официальный Bot API: токен из MAX_BOT_TOKEN или скрытого ввода")
	parser.add_argument("--phone", help="вход в личный аккаунт по телефону вместо QR (+79991234567)")
	parser.add_argument("--proxy", default=os.environ.get("MAX_PROXY") or os.environ.get("https_proxy"), help="HTTP/SOCKS-прокси для личного аккаунта (либо MAX_PROXY)")
	parser.add_argument("--state-dir", default=str(Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "max-term"), help="закрытый каталог сессий и диагностического лога")
	parser.add_argument("--chat", action="append", type=int, default=[], help="ID доступного боту чата; можно повторить")
	parser.add_argument("--ca-file", default=os.environ.get("SSL_CERT_FILE"), help="доверенный CA bundle для Bot API")
	args = parser.parse_args()
	if args.phone and (args.demo or args.bot):
		parser.error("--phone предназначен для личного аккаунта.")
	if not sys.stdin.isatty():
		parser.error("Нужен интерактивный терминал (TTY).")
	try:
		configure_logging(args.state_dir)
		logging.getLogger(__name__).info("Запуск MAX Term; Python %s", sys.version.split()[0])
		if args.demo:
			backend, sMode = CDemoBackend(), "ДЕМО · без сети"
		elif args.bot:
			from .bot import CBotBackend
			sToken = os.environ.get("MAX_BOT_TOKEN") or getpass.getpass("Токен MAX Bot API: ")
			if not sToken.strip():
				parser.error("Токен не задан.")
			protect_secret(sToken.strip())
			backend, sMode = CBotBackend(sToken.strip(), args.chat, args.ca_file), "бот · официальный API"
		else:
			from .account import CAccountBackend
			backend, sMode = CAccountBackend(args.state_dir, args.phone, args.proxy), "личный аккаунт · PyMax (неофициальный протокол)"
		asyncio.run(run_terminal(CTerminal(backend, sMode, sImageProxy=args.proxy, sImageCaFile=args.ca_file, sStateDir=args.state_dir)))
	except KeyboardInterrupt:
		pass
	except ImportError:
		logging.getLogger(__name__).exception("Не удалось импортировать зависимости")
		print("Установите зависимости: .venv/bin/pip install -e '.[account]'", file=sys.stderr)
		sys.exit(1)
	except Exception as error:
		logging.getLogger(__name__).exception("Ошибка запуска или завершения MAX Term")
		print(f"Не удалось запустить MAX Term: {safe_text(error)}", file=sys.stderr)
		sys.exit(1)
	finally:
		if get_log_path():
			print(f"Диагностический лог: {get_log_path()}", file=sys.stderr)
		close_logging()


if __name__ == "__main__":
	main()
