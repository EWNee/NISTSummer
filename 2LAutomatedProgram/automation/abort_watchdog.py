"""Global-hotkey abort, independent of anything gui_driver.py is doing with
the mouse.

WHY THIS EXISTS: gui_driver.py physically moves the OS mouse cursor to
click real buttons. If the operator's abort were also mouse-based, they'd
have to fight the automation for control of the pointer at the exact
moment they need to stop it -- exactly backwards for a safety control.
This listens for a dedicated keyboard press SYSTEM-WIDE (not just when the
2L Chamber window has focus) and, the instant it fires, invokes the real
Stop button via the same UIA Invoke pattern gui_driver.py already relies
on -- which works regardless of window focus (see gui_driver.py's module
docstring / the conversation that established this). No mouse movement, no
dependency on where the automation currently is.

This finds the Stop button itself, fresh, on every press -- it does not
hold a stale reference -- and only acts if the button is actually enabled
(i.e., a fill test is genuinely running). It touches nothing else: no
relay, no other button, no core code. It is not one of the 3 allowed
automation actions and never will be -- it exists to counteract them.

Run this ONCE, for the duration of any session where gui_driver.py might
be active, in its own terminal/process:

    python -m automation.abort_watchdog
    python -m automation.abort_watchdog --key f9   # default

It prints a line every time it fires, and keeps listening after firing
(so it survives repeated runs in one sitting).
"""

from __future__ import annotations

import argparse
import time

import keyboard
from pywinauto import Desktop


def _try_abort_all():
    fired = False
    for w in Desktop(backend="uia").windows():
        try:
            title = w.window_text()
        except Exception:
            continue
        if not title.startswith("2L Chamber"):
            continue
        try:
            stop_candidates = w.descendants(title="Stop", control_type="Button")
        except Exception:
            continue
        for btn in stop_candidates:
            try:
                if btn.is_enabled():
                    btn.invoke()
                    fired = True
                    print(f"[abort_watchdog] Stop invoked on {title!r} at {time.strftime('%H:%M:%S')}")
            except Exception as e:
                print(f"[abort_watchdog] WARNING: could not invoke Stop on {title!r}: {e}")
    if not fired:
        print(f"[abort_watchdog] key pressed at {time.strftime('%H:%M:%S')} -- "
              "no running fill test found on any 2L Chamber window (nothing to abort).")


def main():
    ap = argparse.ArgumentParser(description="System-wide abort hotkey for fill tests.")
    ap.add_argument("--key", default="f9", help="Hotkey to listen for (default: f9)")
    args = ap.parse_args()

    print(f"[abort_watchdog] Listening for {args.key!r} -- press it any time to abort "
          "whatever fill test is currently running, on any 2L Chamber window, instantly. "
          "Ctrl+C to stop watching.")
    keyboard.add_hotkey(args.key, _try_abort_all)
    keyboard.wait()


if __name__ == "__main__":
    main()
