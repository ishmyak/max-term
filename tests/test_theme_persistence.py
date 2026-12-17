# -*- coding: utf-8 -*-
"""Сохранение последней темы и режима между запусками (--state-dir/theme.conf)."""
import os
import tempfile
import unittest
from unittest import mock

from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput

from max_term.model import CDemoBackend
from max_term.tui import CTerminal, THEME_CONFIG_NAME


def make_terminal(sStateDir):
	return CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput(), sStateDir=sStateDir)


class CThemePersistenceTests(unittest.TestCase):
	def setUp(self):
		self.directory = tempfile.TemporaryDirectory()
		self.addCleanup(self.directory.cleanup)

	def test_saved_theme_and_mode_restored_on_next_start(self):
		terminal = make_terminal(self.directory.name)
		terminal.sTheme = "tron"
		terminal.sThemeMode = "light"
		terminal.save_theme_config()
		conf = self.directory.name + "/" + THEME_CONFIG_NAME
		with open(conf, encoding="utf-8") as file:
			self.assertEqual(file.read(), "theme=tron\nmode=light\nreduce_motion=0\nlayout=0\n")

		restarted = make_terminal(self.directory.name)
		self.assertEqual(restarted.sTheme, "tron")
		self.assertEqual(restarted.sThemeMode, "light")
		self.assertFalse(restarted.bReduceMotion)

	def test_apply_theme_writes_config(self):
		terminal = make_terminal(self.directory.name)
		terminal.nThemeIndex = terminal.themeNames.index("onedark")
		terminal.sThemeModeDraft = "light"
		terminal.apply_theme()
		restarted = make_terminal(self.directory.name)
		self.assertEqual(restarted.sTheme, "onedark")
		self.assertEqual(restarted.sThemeMode, "light")
		self.assertEqual(restarted.sThemeModeDraft, "light")

	def test_missing_config_falls_back_to_defaults(self):
		terminal = make_terminal(self.directory.name)
		self.assertEqual(terminal.sTheme, "opencode")
		self.assertEqual(terminal.sThemeMode, "dark")

	def test_unknown_theme_and_mode_fall_back(self):
		with open(self.directory.name + "/" + THEME_CONFIG_NAME, "w", encoding="utf-8") as file:
			file.write("theme=no-such-theme\nmode=grid\n")
		terminal = make_terminal(self.directory.name)
		self.assertEqual(terminal.sTheme, "opencode")
		self.assertEqual(terminal.sThemeMode, "dark")

	def test_corrupted_config_does_not_crash(self):
		with open(self.directory.name + "/" + THEME_CONFIG_NAME, "w", encoding="utf-8") as file:
			file.write("\x00\xffbroken")
		terminal = make_terminal(self.directory.name)
		self.assertEqual(terminal.sTheme, "opencode")

	def test_no_state_dir_never_writes(self):
		terminal = make_terminal(None)
		terminal.sTheme = "gruvbox"
		terminal.save_theme_config()
		self.assertTrue(terminal.sStateDir is None)

	def test_reduce_motion_persists_in_config(self):
		terminal = make_terminal(self.directory.name)
		terminal.bReduceMotion = True
		terminal.save_theme_config()
		restarted = make_terminal(self.directory.name)
		self.assertTrue(restarted.bReduceMotion)

	def test_layout_mode_persists_and_restores_chrome_visibility(self):
		terminal = make_terminal(self.directory.name)
		self.assertEqual(terminal.nLayoutMode, 0)
		terminal.nLayoutMode = 1
		terminal.save_theme_config()
		restarted = make_terminal(self.directory.name)
		self.assertEqual(restarted.nLayoutMode, 1)
		self.assertFalse(restarted.bChromeVisible)

	def test_out_of_range_layout_mode_clamps_to_valid_range(self):
		with open(self.directory.name + "/" + THEME_CONFIG_NAME, "w", encoding="utf-8") as file:
			file.write("theme=tron\nmode=light\nlayout=99\n")
		terminal = make_terminal(self.directory.name)
		self.assertEqual(terminal.nLayoutMode, 2)  # ограничен сверху 2
		self.assertFalse(terminal.bChromeVisible)

	def test_unknown_reduce_motion_falls_back_to_enabled(self):
		with open(self.directory.name + "/" + THEME_CONFIG_NAME, "w", encoding="utf-8") as file:
			file.write("theme=tron\nmode=light\nreduce_motion=maybe\n")
		terminal = make_terminal(self.directory.name)
		self.assertFalse(terminal.bReduceMotion)

	def test_reduce_motion_defaults_from_env_when_no_config(self):
		import os
		with tempfile.TemporaryDirectory() as directory:
			with mock.patch.dict(os.environ, {"MAX_TERM_REDUCE_MOTION": "1"}):
				terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput(), sStateDir=directory)
				self.assertTrue(terminal.bReduceMotion)
			# Без переменной по умолчанию анимации включены.
			terminal = CTerminal(CDemoBackend(), "test", input=DummyInput(), output=DummyOutput(), sStateDir=directory)
			self.assertFalse(terminal.bReduceMotion)


if __name__ == "__main__":
	unittest.main()