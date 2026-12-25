import asyncio
import logging
import os
import shutil

from prompt_toolkit.output.vt100 import Vt100_Output
from prompt_toolkit.patch_stdout import patch_stdout

from .logging_setup import get_error_revision, get_error_text, get_log_path
from .model import single_line


logger = logging.getLogger(__name__)


# Частота фонового опроса присутствия контактов (страховка к push-событиям).
PRESENCE_POLL_SECONDS = 120


# Период опроса маркера ошибок (.error-файла). Раньше был жёсткий 0.25 с — избыточный
# I/O (stat файла) в критичной по энергии и событийной задаче; 1 с достаточно для
# индикатора ошибок.
ERROR_POLL_SECONDS = 1.0


class CTerminalTasks:
	"""Жизненный цикл, фоновые операции и уведомления CTerminal."""

	def spawn(self, coroutine):
		async def guarded():
			try:
				await coroutine
			except Exception as error:
				logging.getLogger(__name__).exception("Ошибка фоновой операции %s", getattr(coroutine, "__qualname__", type(coroutine).__name__))
				sLog = f" · Лог: {get_log_path()}" if get_log_path() else ""
				self.set_status(f"Ошибка: {single_line(error)}{sLog}")
		return self.app.create_background_task(guarded())

	async def watch_errors(self, revision):
		while True:
			current = get_error_revision()
			if current != revision and current is not None:
				self.show_error(get_error_text())
			revision = current
			await asyncio.sleep(ERROR_POLL_SECONDS)

	async def watch_presence(self):
		"""Периодический опрос присутствия контактов в фоне (не блокирует UI).

		Основное обновление — push-события NOTIF_PRESENCE; опрос страхует
		пропущенные события (например, после переподключения).
		Первое срабатывание — сразу, чтобы список обновился без F5.
		"""
		while True:
			# Разовый сбой опроса (обрыв/глюк сети, временный сбой внутреннего
			# API и т.п.) не должен глушить фоновую задачу навсегда: логируем
			# с трассировкой и продолжаем следующий цикл. Сон вынесен из try,
			# чтобы штатная отмена задачи (CancelledError) всегда пробрасывалась
			# и задача завершалась корректно в finally.
			try:
				userIds = [chat.nContactId for chat in self.chats.values()
					if chat.nContactId is not None and not self.backend.is_bot(chat.nContactId)]
				if userIds:
					await self.backend.refresh_presence(userIds)
					self.app.invalidate()
			except Exception:
				logger.exception("Неожиданная ошибка опроса присутствия контактов")
			await asyncio.sleep(PRESENCE_POLL_SECONDS)

	def terminal_sequence(self, sSequence):
		self.app.output.write_raw(sSequence)
		self.app.output.flush()

	async def blink_composer_cursor(self):
		while True:
			await asyncio.sleep(0.5)
			if (self.app.renderer.last_rendered_screen is not None and self.bWindowFocused
					and self.app.layout.has_focus(self.composer)):
				self.bComposerCursorHidden = not self.bComposerCursorHidden
				# prompt_toolkit отключает аппаратное мигание при показе курсора.
				# Меняем видимость напрямую, чтобы не перерисовывать историю и превью.
				output = self.app.output
				if self.bComposerCursorHidden:
					output.hide_cursor()
				else:
					output.show_cursor()
				output.flush()

	def start_notifications(self):
		if self.app.is_running:
			self.app.create_background_task(self.animate_sidebar_titles())
			if isinstance(self.app.output, Vt100_Output):
				self.app.create_background_task(self.blink_composer_cursor())
		if os.environ.get("KITTY_WINDOW_ID") and isinstance(self.app.output, Vt100_Output):
			self.bKittyMapping = True
			self.terminal_sequence("\x1b]1337;SetUserVar=max_term=MQ==\x07")
		if isinstance(self.app.output, Vt100_Output) and os.environ.get("TERM") != "dumb":
			self.bWindowFocused = True
			self.bFocusReporting = True
			self.terminal_sequence("\x1b[?1004s\x1b[?1004h")
		self.spawn(self.initialize())

	def stop_notification(self):
		if self.notificationTask is not None:
			self.notificationTask.cancel()
			self.notificationTask = None
		# Инвалидируем все незавершённые поколения мигания: устаревшие задачи в finally
		# не должны писать \x1b[?5r (сброс) после того, как мы вернули обычный экран.
		self.nFlashGeneration += 1
		if self.bWindowFlashing:
			self.bWindowFlashing = False
			self.terminal_sequence("\x1b[?5r")

	def toggle_reduce_motion(self):
		"""Переключить режим «меньше движения» (F11): уменьшение миганий/анимаций."""
		self.bReduceMotion = not self.bReduceMotion
		self.save_theme_config()
		self.set_status("Режим «меньше движения» включён (мигание окна отключено)" if self.bReduceMotion
			else "Режим «меньше движения» выключен (мигание окна включено)")

	async def system_notify(self, sTitle, sBody):
		"""Десктоп-уведомление через notify-send (в фоне, не блокирует UI)."""
		if not shutil.which("notify-send"):
			return
		try:
			proc = await asyncio.create_subprocess_exec(
				"notify-send", "--app-name", "max-term", sTitle, sBody,
				stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
				stderr=asyncio.subprocess.DEVNULL)
			await asyncio.wait_for(proc.wait(), 5)
		except (asyncio.TimeoutError, OSError):
			# Нехватка notify-send/демона не должна ломать приём сообщений.
			pass

	async def flash_window(self):
		# Версия-счётчик запуска: при каждом старте мигания увеличиваем и запоминаем
		# свой номер. Устаревшие задачи (отменённые/перезапущенные) в finally не пишут
		# сброс реверс-видео \x1b[?5r после старта нового мигания — иначе может
		# залипнуть реверс-видео (гонка при быстрой смене фокуса).
		self.nFlashGeneration += 1
		nGen = self.nFlashGeneration
		try:
			self.bWindowFlashing = True
			if not self.bReduceMotion:
				# Save DECSCNM so a pre-existing reverse-video mode is restored.
				self.terminal_sequence("\x1b[?5s")
			self.app.output.bell()
			if self.bReduceMotion:
				# Режим «меньше движения»: только звонок, без мигания экрана.
				return
			loop = asyncio.get_running_loop()
			dStart = loop.time()
			for nStep in range(8):
				if nGen != self.nFlashGeneration:
					return   # запущено более новое мигание — не пишем управляющие коды
				self.terminal_sequence("\x1b[?5h" if nStep % 2 == 0 else "\x1b[?5l")
				await asyncio.sleep(max(0, dStart + (nStep + 1) / 8 - loop.time()))
		finally:
			# Сбрасываем реверс-видео, только если это последнее запущенное мигание:
			# устаревшая (отменённая) задача не должна перебивать новое мигание.
			if nGen == self.nFlashGeneration:
				if self.notificationTask is asyncio.current_task():
					self.notificationTask = None
				if self.bWindowFlashing:
					self.bWindowFlashing = False
					if not self.bReduceMotion:
						self.terminal_sequence("\x1b[?5r")

	async def initialize(self):
		await self.refresh_chats()
		if self.chats:
			await self.open_chat(next(iter(self.chats)))

	def connection_changed(self, bConnected, sText):
		self.set_status(sText)
		if not bConnected:
			self.ready.clear()
		elif self.app.is_running:
			self.spawn(self.restore_chat())

	async def restore_chat(self):
		await self.refresh_chats()
		# После переподключения история перезагружается заново с сервера —
		# это фактически новое открытие чата (self.ready сброшен в
		# connection_changed), поэтому корректно начать чтение со свежих
		# сообщений: явно указываем автопрокрутку вниз.
		if self.chatId in self.chats:
			await self.open_chat(self.chatId, bScrollToEnd=True)
		elif self.chats:
			await self.open_chat(next(iter(self.chats)), bScrollToEnd=True)

	async def run(self):
		self.errorTask = asyncio.create_task(self.watch_errors(get_error_revision()))
		self.presenceTask = asyncio.create_task(self.watch_presence())
		try:
			if hasattr(self.backend, "presenceCallback"):
				self.backend.presenceCallback = lambda userId: self.app.invalidate()
			if hasattr(self.backend, "typingCallback"):
				self.backend.typingCallback = self.on_peer_typing
			if hasattr(self.backend, "readCallback"):
				self.backend.readCallback = self.on_peer_read
			if hasattr(self.backend, "editCallback"):
				self.backend.editCallback = self.on_peer_edit
			if hasattr(self.backend, "deleteCallback"):
				self.backend.deleteCallback = self.on_peer_delete
			if hasattr(self.backend, "set_connection_handler"):
				self.backend.set_connection_handler(self.connection_changed)
			await self.backend.connect(self.receive)
			self.myUserId = getattr(self.backend, "myUserId", None)
			with patch_stdout():
				await self.app.run_async(pre_run=self.start_notifications)
		finally:
			if self.errorTask:
				self.errorTask.cancel()
				try:
					await self.errorTask
				except asyncio.CancelledError:
					pass
				self.errorTask = None
			if self.presenceTask:
				self.presenceTask.cancel()
				try:
					await self.presenceTask
				except asyncio.CancelledError:
					pass
				self.presenceTask = None
			if self.errorTimer:
				self.errorTimer.cancel()
			self.hide_error()
			if self.transientTimer:
				self.transientTimer.cancel()
				self.transientTimer = None
			self.sTransient = ""
			self.stop_notification()
			if self.bKittyMapping:
				self.bKittyMapping = False
				self.terminal_sequence("\x1b]1337;SetUserVar=max_term\x07")
			if self.bFocusReporting:
				self.bFocusReporting = False
				self.terminal_sequence("\x1b[?1004r")
			try:
				await self.backend.close()
			finally:
				if self.thumbnails:
					self.thumbnails.close()
				if self.imageViewer:
					self.imageViewer.close()
				if self.outgoing:
					self.outgoing.close()
