"""Load pure-Python AirDry modules without requiring Home Assistant installed."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = ROOT / "custom_components" / "airdry"
PKG_NAME = "_airdry_test_pkg"


def load_airdry_modules() -> tuple[types.ModuleType, types.ModuleType, types.ModuleType]:
    """Load const, physics, and advisor as submodules of a virtual package."""
    if PKG_NAME not in sys.modules:
        pkg = types.ModuleType(PKG_NAME)
        pkg.__path__ = [str(COMPONENT_DIR)]  # type: ignore[attr-defined]
        sys.modules[PKG_NAME] = pkg

    loaded = []
    for name in ("const", "physics", "advisor"):
        full_name = f"{PKG_NAME}.{name}"
        if full_name in sys.modules:
            loaded.append(sys.modules[full_name])
            continue
        path = COMPONENT_DIR / f"{name}.py"
        spec = importlib.util.spec_from_file_location(full_name, path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = module
        spec.loader.exec_module(module)
        loaded.append(module)

    return loaded[0], loaded[1], loaded[2]
