"""Phase 1 regression tests: CI release_guards, brain_prompt_api, stock_api, number.py."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from . import ha_stubs

ha_stubs.install()

from custom_components.crop_steering import admin, brain_prompt_api  # noqa: E402


def _load_release_guards():
    path = Path(__file__).resolve().parent.parent / ".github" / "scripts" / "release_guards.py"
    spec = importlib.util.spec_from_file_location("release_guards", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ H-18: release_guards bypasses closed
def test_release_guards_blocks_single_line_python_smuggling_in_const_py():
    rg = _load_release_guards()
    before = 'DOMAIN = "crop_steering"\nSOFTWARE_VERSION = "3.21.0"\n'
    smuggled = 'DOMAIN = "crop_steering"\nSOFTWARE_VERSION = "3.21.1"; __import__("os").system("id")\n'
    assert rg.without_version(rg.CONST, before) is not None
    assert rg.without_version(rg.CONST, smuggled) is None

    # Legitimate plain string literal bump still succeeds
    clean = 'DOMAIN = "crop_steering"\nSOFTWARE_VERSION = "3.21.1"\n'
    assert rg.without_version(rg.CONST, clean) == rg.without_version(rg.CONST, before)


def test_release_guards_blocks_intake_branch_version_bump_and_non_md_docs():
    rg = _load_release_guards()
    assert rg.is_document("docs/GUIDE.md") is True
    assert rg.is_document("docs/error-codes.json") is False

    problems = rg.check_pull_request(
        base_ref="testing",
        head_ref="intake/sneaky-bump",
        base_versions={"integration": "3.21.0", "controller": "3.21.0"},
        head_versions={"integration": "3.21.1", "controller": "3.21.1"},
        changed_paths=["custom_components/crop_steering/manifest.json", "custom_components/crop_steering/controller.py"],
        tags=set(),
        version_files={},
    )
    assert any("release/<the new version>" in p for p in problems)


# ------------------------------------------------------------------ M-02: brain_prompt_api admin + blocks validation
def test_brain_prompt_publish_rejects_non_dict_blocks_cleanly():
    hass = ha_stubs.FakeHass()
    entry = SimpleNamespace(entry_id="e1", data={"room_slug": "f2"}, options={})
    store = brain_prompt_api.BrainPromptStore(hass, entry)
    with pytest.raises(ValueError):
        asyncio.run(
            store.publish(
                0,
                {"blocks": [{"id": "A", "text": "x", "hash": "0"}, "not-a-dict", {"id": "B", "text": "y", "hash": "0"}]},
            )
        )
