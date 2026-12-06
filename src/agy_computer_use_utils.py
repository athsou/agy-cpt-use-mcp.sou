#!/usr/bin/env python3
"""Convenience wrapper re-exporting computer-use privilege, UI region, and macro-export helpers from cu_helpers."""
from pathlib import Path
import sys

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import cu_helpers  # noqa: E402

REGION_CONFIG_PATH = cu_helpers.UI_REGIONS_PATH
save_png_fast = cu_helpers.save_png_fast
warm_ocr_worker = cu_helpers.warm_ocr_worker


def macro_to_python(macro_json_path: str | Path) -> str:
    """Convert a macro JSON file into an editable, runnable Python script."""
    return cu_helpers.macro_to_python(macro_json_path, _HERE)


def check_window_privilege(hwnd: int) -> bool:
    """True when hwnd belongs to an elevated (Administrator/protected) process."""
    return cu_helpers.is_window_elevated(hwnd)


def get_region_for_app(app_name: str, preset: str | None = None, width: int = 0, height: int = 0):
    """Lookup configured UI crop region for app_name (supports proportional ratios when width/height given, else raw entry)."""
    cfg = cu_helpers.load_ui_regions(REGION_CONFIG_PATH)
    entry = cfg.get((app_name or "").strip().lower())
    if entry is None:
        return None
    if width > 0 and height > 0:
        return cu_helpers.resolve_app_region(app_name, preset, width, height, regions=cfg)
    if isinstance(entry, dict):
        key = (preset or "default").strip().lower()
        norm = {str(k).lower(): v for k, v in entry.items()}
        return norm.get(key) or norm.get("default") or next(iter(norm.values()), None)
    return entry
