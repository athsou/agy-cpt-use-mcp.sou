"""Example: target-locked, ESC-interruptible local batch runner via cu_batch_runner.BatchSession.

Demonstrates how to run >= 5 repetitive steps on a custom-drawn / canvas / game window
in a single local Python script (~20s total) instead of dozens of LLM screenshot round-trips.

Usage:
    python examples/batch_runner_example.py --hwnd 123456
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

from cu_batch_runner import BatchSession  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description="BatchSession example for canvas/custom UIs")
    parser.add_argument("--hwnd", type=int, required=True, help="Target window HWND (from list_windows / launch_app)")
    parser.add_argument("--allow-while-calling", action="store_true", help="Scope focus strictly to --hwnd while on a call")
    args = parser.parse_args()

    items_to_select = ["Item Alpha", "Item Beta", "Item Gamma", "Item Delta", "Item Epsilon"]

    # Safety invariants enforced automatically by BatchSession:
    # - Hardware ESC aborts within <50ms and releases held modifier keys
    # - Initial privacy/elevation guard checks [CALLING]/[BANKING]/[PRIVATE_CHAT]/[ADMIN]
    # - If the user clicks another app mid-run, BatchSession stops instead of stealing focus
    with BatchSession(
        hwnd=args.hwnd,
        ref_size=(1280, 720),
        allow_while_calling=args.allow_while_calling,
    ) as session:
        for label in items_to_select:
            session.click(220, 140, wait_ms=250)
            session.scroll_until_ocr(
                label,
                region=[180, 160, 460, 440],
                scroll_xy=(320, 300),
                click_match=True,
                wait_ms=200,
            )
            session.type_text(label, method="unicode", clear_backspaces=16, focus_delay_ms=150)

        summary = session.capture_summary(include_grid=True)
        print(f"Completed {summary['steps_run']} logged operations.")
        print(summary["text"])


if __name__ == "__main__":
    main()
