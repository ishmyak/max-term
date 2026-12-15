import asyncio
import sys

from pymax.auth.models import AuthResult
from pymax.auth.providers import ConsolePasswordProvider, ConsoleQrHandler
from pymax.exceptions import ApiError
from pydantic import ValidationError

from .logging_setup import protect_secret


class CQRAuthFlow:
	def __init__(self, qrProvider=None, passwordProvider=None, nMaxQRCodes=3, dRequestTimeout=20):
		self.qrProvider = qrProvider or ConsoleQrHandler()
		self.passwordProvider = passwordProvider or ConsolePasswordProvider()
		self.nMaxQRCodes = nMaxQRCodes
		self.dRequestTimeout = dRequestTimeout

	async def request(self, operation, sStage, dTimeout=None):
		# dTimeout позволяет уполномочить конкретный запрос таймаутом, отличным
		# от значения по умолчанию (например, не превышающим жизнь QR-кода).
		dTimeout = self.dRequestTimeout if dTimeout is None else dTimeout
		try:
			return await asyncio.wait_for(operation, dTimeout)
		except asyncio.TimeoutError as error:
			raise TimeoutError(f"MAX не ответил: {sStage}. Проверьте прокси и повторите запуск.") from error
		except ValidationError as error:
			raise RuntimeError(f"Не удалось разобрать ответ MAX: {sStage}. Возможно, изменился протокол авторизации.") from error

	async def authenticate(self, app):
		for nAttempt in range(self.nMaxQRCodes):
			print("Запрашиваю QR-код MAX…", flush=True)
			qr = await self.request(app.api.auth.request_qr(), "получение QR-кода")
			await self.qrProvider.show_qr(qr.qr_link)
			print("Отсканируйте QR в приложении MAX и подтвердите вход на телефоне.", flush=True)
			if not await self.poll(app, qr):
				print("Срок действия QR истёк.", flush=True)
				if nAttempt + 1 < self.nMaxQRCodes:
					print("Создаю новый QR-код — отсканируйте его заново.", flush=True)
				continue
			if sys.stdout.isatty():
				print("\x1b[2J\x1b[H", end="", flush=True)
			print("MAX подтвердил QR-вход. Получаю авторизацию…", flush=True)
			result = await self.request(app.api.auth.confirm_qr(qr.track_id), "подтверждение QR-входа")
			sToken = result.login_token
			if not sToken and result.password_challenge:
				print("Для завершения входа требуется пароль двухфакторной защиты MAX.", flush=True)
				sToken = await self.check_password(app, result.password_challenge)
			if not sToken:
				raise RuntimeError("MAX подтвердил QR, но не выдал токен входа. Перезапустите клиент и повторите вход.")
			# Маскируем токен в логах (аналогично токену бота в cli.py), чтобы он
			# не утёк случайно в диагностический лог или трейсбек.
			protect_secret(sToken)
			print("Авторизация получена. Сохраняю сессию и загружаю профиль…", flush=True)
			return AuthResult(token=sToken)
		raise RuntimeError(f"Вход не подтверждён после {self.nMaxQRCodes} QR-кодов. Запустите клиент заново и подтвердите вход в приложении MAX.")

	async def poll(self, app, qr):
		loop = asyncio.get_running_loop()
		dDeadline = loop.time() + max(0, qr.ttl / 1000)
		dInterval = max(0.1, qr.polling_interval / 1000)
		dNextStatus = 0
		while loop.time() < dDeadline:
			dRemaining = dDeadline - loop.time()
			if loop.time() >= dNextStatus:
				print(f"Ожидаю подтверждения на телефоне · QR действителен ещё {max(1, int(dRemaining))} с.", flush=True)
				dNextStatus = loop.time() + 15
			# Таймаут отдельного запроса не должен превышать время жизни QR: иначе
			# медленный запрос на границе жизни QR аварийно обрывал бы вход (ранее
			# здесь был безусловный raise). Если лимит обрезан остатком жизни QR
			# (dRequestTimeout < self.dRequestTimeout), таймаут означал «запрос не
			# успел до истечения QR» — продолжаем опрос. Полный таймаут запроса
			# (лимит не усекался) — это сбой сети, прерываем с понятным текстом.
			dRequestTimeout = min(self.dRequestTimeout, dRemaining)
			if dRequestTimeout <= 0:
				return False
			try:
				response = await self.request(app.api.auth.check_qr(qr.track_id), "проверка подтверждения QR", dRequestTimeout)
			except TimeoutError:
				if dRequestTimeout < self.dRequestTimeout:
					continue
				raise
			if response.status.login_available:
				return True
			await asyncio.sleep(min(dInterval, max(0, dDeadline - loop.time())))
		return False

	async def check_password(self, app, challenge):
		for nAttempt in range(3):
			sPassword = await self.passwordProvider.get_password()
			if not sPassword:
				print("Пароль не введён.", flush=True)
				continue
			try:
				result = await self.request(app.api.auth.check_password(challenge.track_id, sPassword), "проверка пароля MAX")
			except ApiError as error:
				if not {error.error, error.message}.intersection({"password2fa.wrong", "password.wrong", "FAIL_WRONG_PASSWORD"}):
					raise
				print("MAX отклонил пароль. Повторите ввод.", flush=True)
				continue
			if result.login_token:
				return result.login_token
			print("MAX не подтвердил пароль. Повторите ввод.", flush=True)
		raise RuntimeError("Не удалось подтвердить пароль MAX за три попытки.")
