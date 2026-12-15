import asyncio
import contextlib
import io
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from pymax.types.domain.auth import CheckCodeResponse, CheckPasswordResponse, CheckQrResponse, RequestQrResponse
from pymax.exceptions import ApiError
from pymax import ExtraConfig, WebClient

from max_term.auth import CQRAuthFlow


class CQRAuthTests(unittest.IsolatedAsyncioTestCase):
	def setUp(self):
		self.output = io.StringIO()
		self.capture = contextlib.redirect_stdout(self.output)
		self.capture.__enter__()
		self.qrProvider = SimpleNamespace(show_qr=AsyncMock())
		self.passwordProvider = SimpleNamespace(get_password=AsyncMock(return_value="private-password"))
		self.flow = CQRAuthFlow(self.qrProvider, self.passwordProvider, dRequestTimeout=0.05)
		self.qr = RequestQrResponse(expires_at=1, polling_interval=1, qr_link="private-qr-link", track_id="private-track", ttl=10000)
		self.auth = SimpleNamespace(
			request_qr=AsyncMock(return_value=self.qr),
			check_qr=AsyncMock(return_value=CheckQrResponse.model_validate({"status": {"expiresAt": 1, "loginAvailable": True}})),
			confirm_qr=AsyncMock(return_value=CheckCodeResponse.model_validate({"tokenAttrs": {"LOGIN": {"token": "private-login-token"}}})),
			check_password=AsyncMock(),
		)
		self.app = SimpleNamespace(api=SimpleNamespace(auth=self.auth))

	def tearDown(self):
		self.capture.__exit__(None, None, None)
		for sSecret in ("private-password", "private-login-token", "private-qr-link", "private-track"):
			self.assertNotIn(sSecret, self.output.getvalue())

	async def test_confirmation_returns_token_and_shows_login_stage(self):
		result = await self.flow.authenticate(self.app)
		self.assertEqual(result.token, "private-login-token")
		self.auth.confirm_qr.assert_awaited_once_with("private-track")
		self.assertIn("MAX подтвердил QR-вход", self.output.getvalue())
		self.assertIn("загружаю профиль", self.output.getvalue())

	async def test_lifetime_uses_ttl_instead_of_local_wall_clock(self):
		self.assertTrue(await self.flow.poll(self.app, self.qr))
		self.auth.check_qr.assert_awaited_once()

	async def test_pending_status_is_polled_until_confirmation(self):
		pending = CheckQrResponse.model_validate({"status": {"expiresAt": 1}})
		self.auth.check_qr.side_effect = [pending, self.auth.check_qr.return_value]
		result = await self.flow.authenticate(self.app)
		self.assertEqual(result.token, "private-login-token")
		self.assertEqual(self.auth.check_qr.await_count, 2)

	async def test_expired_qr_is_replaced_before_login(self):
		expired = self.qr.model_copy(update={"ttl": 0})
		self.auth.request_qr.side_effect = [expired, self.qr]
		result = await self.flow.authenticate(self.app)
		self.assertEqual(result.token, "private-login-token")
		self.assertEqual(self.qrProvider.show_qr.await_count, 2)
		self.assertIn("Создаю новый QR-код", self.output.getvalue())

	async def test_repeated_expiry_stops_without_requesting_token(self):
		self.auth.request_qr.return_value = self.qr.model_copy(update={"ttl": 0})
		with self.assertRaisesRegex(RuntimeError, "Вход не подтверждён"):
			await self.flow.authenticate(self.app)
		self.assertEqual(self.auth.request_qr.await_count, 3)
		self.auth.confirm_qr.assert_not_awaited()

	async def test_stalled_poll_has_actionable_timeout(self):
		async def stalled(trackId):
			await asyncio.sleep(10)
		self.auth.check_qr.side_effect = stalled
		with self.assertRaisesRegex(TimeoutError, "проверка подтверждения QR"):
			await self.flow.authenticate(self.app)

	async def test_slow_request_near_expiry_does_not_abort_login(self):
		# Если лимит запроса обрезан остатком жизни QR (dRequestTimeout < self.dRequestTimeout),
		# медленный запрос не должен обрывать вход с TimeoutError: опрос продолжается,
		# а при истечении жизни QR возвращается False (создаётся новый QR-код).
		flow = CQRAuthFlow(self.qrProvider, self.passwordProvider, dRequestTimeout=10)
		short = RequestQrResponse(expires_at=1, polling_interval=1, qr_link="private-qr-link", track_id="private-track", ttl=100)
		async def slow(trackId):
			await asyncio.sleep(0.2)
			return CheckQrResponse.model_validate({"status": {"loginAvailable": True}})
		auth = SimpleNamespace(request_qr=self.auth.request_qr, check_qr=AsyncMock(side_effect=slow))
		app = SimpleNamespace(api=SimpleNamespace(auth=auth))
		result = await flow.poll(app, short)
		self.assertFalse(result)

	async def test_confirmation_without_token_fails_explicitly(self):
		self.auth.confirm_qr.return_value = CheckCodeResponse()
		with self.assertRaisesRegex(RuntimeError, "не выдал токен"):
			await self.flow.authenticate(self.app)

	async def test_password_challenge_is_completed(self):
		self.auth.confirm_qr.return_value = CheckCodeResponse.model_validate({"passwordChallenge": {"trackId": "private-track"}})
		self.auth.check_password.return_value = CheckPasswordResponse.model_validate({"tokenAttrs": {"LOGIN": {"token": "private-login-token"}}})
		result = await self.flow.authenticate(self.app)
		self.assertEqual(result.token, "private-login-token")
		self.auth.check_password.assert_awaited_once_with("private-track", "private-password")
		self.assertIn("требуется пароль", self.output.getvalue())

	async def test_cancellation_stops_polling(self):
		self.auth.check_qr.side_effect = asyncio.CancelledError()
		with self.assertRaises(asyncio.CancelledError):
			await self.flow.authenticate(self.app)
		self.auth.confirm_qr.assert_not_awaited()

	async def test_wrong_password_can_be_retried(self):
		self.auth.confirm_qr.return_value = CheckCodeResponse.model_validate({"passwordChallenge": {"trackId": "private-track"}})
		self.auth.check_password.side_effect = [ApiError(opcode=115, error="password2fa.wrong"), CheckPasswordResponse.model_validate({"tokenAttrs": {"LOGIN": {"token": "private-login-token"}}})]
		result = await self.flow.authenticate(self.app)
		self.assertEqual(result.token, "private-login-token")
		self.assertEqual(self.passwordProvider.get_password.await_count, 2)

	async def test_confirmed_qr_is_saved_and_native_login_completes(self):
		with tempfile.TemporaryDirectory() as sDirectory:
			client = WebClient(work_dir=sDirectory, auth_flow=self.flow, extra_config=ExtraConfig(telemetry=False, log_level="CRITICAL"))
			try:
				await client._ensure_runtime()
				app = client._app
				app.connection._is_open = True
				app.connection.open = AsyncMock()
				app.handshake = AsyncMock(return_value=SimpleNamespace())
				app._ping_loop = AsyncMock()
				app.api = self.app.api
				profile = SimpleNamespace(contact=SimpleNamespace(id=42))
				app.login = AsyncMock(return_value=(SimpleNamespace(login2_flags=None, profile=profile, token=None, chats=[], contacts=[], messages={}), None))
				await asyncio.wait_for(client.connect(), 2)
				self.assertEqual(client.me.contact.id, 42)
				self.assertTrue(app.started)
				session = await app.store.load_session()
				self.assertEqual(session.token, "private-login-token")
			finally:
				await asyncio.wait_for(client.close(), 2)
