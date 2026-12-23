"""Structural validation tests for manifest, translations, Python syntax, and Blueprints."""

from __future__ import annotations

import ast
import json
import re
import unittest
from pathlib import Path
from typing import Any

from tests._loader import load_airdry_modules

const, _, _ = load_airdry_modules()

ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = ROOT / "custom_components" / "airdry"
BLUEPRINT_DIR = ROOT / "blueprints" / "automation" / "airdry"


def _flatten_keys(obj: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in obj.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            keys |= _flatten_keys(value, path)
        else:
            keys.add(path)
    return keys


class TestRepositoryIntegrity(unittest.TestCase):
    """Ensure Hassfest, HACS, translation, and blueprint compliance."""

    def test_all_python_files_parse(self) -> None:
        py_files = sorted(COMPONENT_DIR.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 14)
        for path in py_files:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def test_manifest_valid_and_sorted(self) -> None:
        manifest = json.loads((COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8"))
        required = {
            "domain",
            "name",
            "codeowners",
            "config_flow",
            "documentation",
            "integration_type",
            "iot_class",
            "issue_tracker",
            "version",
        }
        self.assertTrue(required.issubset(manifest.keys()))
        self.assertEqual(manifest["domain"], const.DOMAIN)
        self.assertRegex(manifest["version"], r"^\d+\.\d+\.\d+$")

        keys = list(manifest.keys())
        self.assertEqual(keys[:2], ["domain", "name"])
        self.assertEqual(keys[2:], sorted(keys[2:]))

    def test_hacs_json_valid(self) -> None:
        hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
        self.assertEqual(hacs["name"], "AirDry")
        self.assertIn("homeassistant", hacs)

    def test_translations_parity_and_coverage(self) -> None:
        strings = json.loads((COMPONENT_DIR / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((COMPONENT_DIR / "translations" / "en.json").read_text(encoding="utf-8"))
        es = json.loads((COMPONENT_DIR / "translations" / "es.json").read_text(encoding="utf-8"))

        self.assertNotIn("services", strings)
        self.assertEqual(strings, en)
        self.assertEqual(_flatten_keys(strings), _flatten_keys(es))

        for lang_name, data in (("en", en), ("es", es)):
            advice_states = data["entity"]["sensor"]["primary_advice"]["state"]
            status_states = data["entity"]["sensor"]["status"]["state"]
            load_states = data["entity"]["select"]["load_type"]["state"]
            self.assertEqual(set(advice_states.keys()), set(const.ALL_ADVICE_CODES), lang_name)
            self.assertEqual(set(status_states.keys()), set(const.ZONE_STATUSES), lang_name)
            self.assertEqual(set(load_states.keys()), set(const.LOAD_TYPES), lang_name)

        subentry_cfg = strings["config_subentries"]["zone"]
        self.assertIn("entry_type", subentry_cfg)
        self.assertIn("user", subentry_cfg["initiate_flow"])

    def test_blueprints_follow_best_practices(self) -> None:
        # telegram_bot.send_message accepts chat_id since Home Assistant 2026.3
        min_versions = {
            "mobile_app_drying_flow.yaml": "2025.6.0",
            "telegram_drying_flow.yaml": "2026.3.0",
        }
        bp_files = sorted(BLUEPRINT_DIR.glob("*.yaml"))
        self.assertEqual({path.name for path in bp_files}, set(min_versions))
        for path in bp_files:
            text = path.read_text(encoding="utf-8")
            self.assertIn("domain: automation", text, path.name)
            self.assertIn("source_url: https://github.com/jimartincorral/ha-airdry/", text, path.name)
            self.assertIn(f'min_version: "{min_versions[path.name]}"', text, path.name)
            self.assertIsNone(re.search(r"\{\{[^}]*!input", text), f"Invalid !input in template: {path.name}")


if __name__ == "__main__":
    unittest.main()
