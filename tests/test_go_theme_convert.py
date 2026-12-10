# -*- coding: utf-8 -*-
"""Сверка Python-порта тем с Go-исходниками OpenCode.

Порт живёт в max_term/go_theme/ и генерируется tools/go_theme_convert.py
из internal/tui/theme/*.go. Тест вызывает ту же проверку, что
`tools/go_theme_convert.py --check`, и дополнительно требует, чтобы у всех
тем заполнены оба варианта (Dark/Light) и совпал порядок реестра с Go.
"""
import importlib.util
import pathlib
import unittest

from max_term.go_theme import DEFAULT_THEME, get_theme, theme_names
from max_term.go_theme.base import CAdaptiveColor, CBaseTheme

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONVERTER = ROOT / "tools" / "go_theme_convert.py"

oSpec = importlib.util.spec_from_file_location("go_theme_convert", CONVERTER)
oConvert = importlib.util.module_from_spec(oSpec)
oSpec.loader.exec_module(oConvert)


class CGoThemePortTests(unittest.TestCase):
	def test_port_matches_go_sources(self):
		self.assertEqual(oConvert.check(), 0)

	def test_every_role_has_dark_and_light_variants(self):
		self.assertEqual(len(theme_names()), 9)
		for sName in theme_names():
			oTheme = get_theme(sName)
			self.assertIsInstance(oTheme, CBaseTheme)
			with self.subTest(theme=sName):
				for sRole in CBaseTheme.ROLES:
					oColor = getattr(oTheme, sRole)
					self.assertIsInstance(oColor, CAdaptiveColor)
					self.assertTrue(oColor.Dark, f"{sName}.{sRole}.Dark пуст")
					self.assertTrue(oColor.Light, f"{sName}.{sRole}.Light пуст")

	def test_registry_matches_go_manager_order(self):
		# Go manager.go: первая зарегистрированная тема — opencode, затем алфавит.
		self.assertEqual(DEFAULT_THEME, "opencode")
		self.assertEqual(theme_names(), ["opencode"] + sorted(name for name in theme_names() if name != "opencode"))

	def test_generated_modules_have_expected_shape(self):
		aLines = []
		for sName in theme_names():
			sPath = ROOT / "max_term" / "go_theme" / f"{sName}.py"
			self.assertTrue(sPath.exists(), sPath)
			aLines.append(sPath.read_text(encoding="utf-8"))
		for sContent in aLines:
			self.assertEqual(sContent.count("CAdaptiveColor("), 51)
			self.assertNotIn('CAdaptiveColor(Dark="", Light="")', sContent)


if __name__ == "__main__":
	unittest.main()