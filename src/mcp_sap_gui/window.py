"""
Window Mixin - state of the SAP GUI window of the attached session.

SAP GUI Scripting reaches only what is on the screen: when the SAP window is
minimized or small, toolbar buttons collapse into a native overflow that the
scripting API cannot read. This mixin maximizes, restores, minimizes or
activates the window through the Win32 API, using the window handle that SAP
GUI reports for the session's main window.
"""

import ctypes
import logging
from typing import Any, Dict

from .models import SAPGUIError

logger = logging.getLogger(__name__)

WINDOW_ACTIONS = ("state", "maximize", "restore", "minimize", "activate")

_SW_MAXIMIZE = 3
_SW_MINIMIZE = 6
_SW_RESTORE = 9

# Win32 functions that take only a window handle. A handle is pointer sized,
# so the argument type must be set explicitly or a 64-bit handle is cut to 32 bits.
_HANDLE_FUNCTIONS = (
    "IsWindow",
    "IsWindowVisible",
    "IsIconic",
    "IsZoomed",
    "SetForegroundWindow",
)


def _user32():
    """Return the Win32 user32 API with handle-safe argument types."""
    if not hasattr(ctypes, "windll"):
        raise SAPGUIError("Window control is only available on Windows.")
    user32 = ctypes.windll.user32
    for name in _HANDLE_FUNCTIONS:
        function = getattr(user32, name)
        function.argtypes = [ctypes.c_void_p]
        function.restype = ctypes.c_int
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = ctypes.c_int
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    return user32


def _read_window_state(user32: Any, handle: int) -> Dict[str, Any]:
    """Read visibility, minimize and maximize flags of a window."""
    return {
        "handle": int(handle),
        "visible": bool(user32.IsWindowVisible(handle)),
        "minimized": bool(user32.IsIconic(handle)),
        "maximized": bool(user32.IsZoomed(handle)),
        "foreground": int(user32.GetForegroundWindow() or 0) == int(handle),
    }


def apply_window_action(handle: int, action: str) -> Dict[str, Any]:
    """Apply a window action and report the state before and after it."""
    user32 = _user32()
    if not user32.IsWindow(handle):
        raise SAPGUIError(
            "The SAP window handle is no longer valid. Reconnect to the session and retry."
        )
    before = _read_window_state(user32, handle)
    if action == "maximize":
        user32.ShowWindow(handle, _SW_MAXIMIZE)
    elif action == "minimize":
        user32.ShowWindow(handle, _SW_MINIMIZE)
    elif action == "restore":
        user32.ShowWindow(handle, _SW_RESTORE)
    elif action == "activate":
        user32.SetForegroundWindow(handle)
    after = _read_window_state(user32, handle)
    after["action"] = action
    after["changed"] = {
        key: [before[key], after[key]] for key in before if before[key] != after[key]
    }
    return after


class WindowMixin:
    """Mixin for the window state of the attached SAP session."""

    def set_window_state(self, action: str = "state") -> Dict[str, Any]:
        """
        Read or change the SAP GUI window of the attached session.

        Args:
            action: 'state' (read only), 'maximize', 'restore' (from minimized
                or maximized), 'minimize' or 'activate' (bring to the
                foreground; Windows may refuse it while another window is
                in the foreground, reported as foreground=False).

        Returns:
            Dict with the window state after the action and the flags it changed
        """
        self._require_session()
        action = (action or "state").strip().lower()
        if action not in WINDOW_ACTIONS:
            raise ValueError(
                f"Unknown window action {action!r}. Valid actions: {', '.join(WINDOW_ACTIONS)}"
            )
        try:
            return apply_window_action(self._get_window_handle(), action)
        except SAPGUIError:
            raise
        except Exception as e:
            logger.warning("Window action %s failed: %s", action, e)
            raise SAPGUIError(f"Could not change the SAP window ({type(e).__name__}).")

    def _get_window_handle(self) -> int:
        """Return the window handle SAP GUI reports for the main window."""
        candidates = []
        for read in (
            lambda: self._session.findById("wnd[0]").Handle,
            lambda: self._session.Handle,
        ):
            try:
                candidates.append(read())
            except Exception:
                continue
        for value in candidates:
            if isinstance(value, int) and value:
                return value
        raise SAPGUIError("The SAP session does not report a window handle.")
