import asyncio
import os
import shutil


class CFocusSpeech:
	"""Озвучивает названия элементов при смене фокуса терминала."""

	def __init__(self, labels):
		self.sCommand = shutil.which("spd-say") if os.environ.get("MAX_TERM_SPEAK_FOCUS") == "1" else None
		self.labels = labels
		self.sLabel = None
		self.task = None

	def update(self, app, bWindowFocused):
		if not self.sCommand:
			return
		sLabel = self.labels.get(app.layout.current_control) if bWindowFocused else None
		if sLabel == self.sLabel:
			return
		self.sLabel = sLabel
		if self.task is not None:
			self.task.cancel()
		self.task = app.create_background_task(self.speak(sLabel)) if sLabel else None

	async def speak(self, sLabel):
		await asyncio.sleep(0.15)
		try:
			proc = await asyncio.create_subprocess_exec(
				self.sCommand, "--application-name", "max-term", "--language", "ru",
				"--priority", "notification", sLabel, stdin=asyncio.subprocess.DEVNULL,
				stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
		except OSError:
			return
		try:
			await asyncio.wait_for(proc.wait(), 3)
		except asyncio.TimeoutError:
			pass
		finally:
			if proc.returncode is None:
				try:
					proc.kill()
				except ProcessLookupError:
					pass
				await proc.wait()
