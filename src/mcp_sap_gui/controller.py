"""
SAP GUI Controller Base - connection, navigation, and screen info.

This module provides the core controller class with connection management,
transaction execution, and screen information retrieval.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from .models import (
    SAPGUIError,
    SAPGUINotAvailableError,
    SAPGUINotConnectedError,
    SessionInfo,
    VKey,
    _strip_tcode_prefix,
)

logger = logging.getLogger(__name__)

# Initial screens where Shift+F2 deletes the entered object without asking
_DELETE_INITIAL_SCREEN_FIELDS = {
    "SE38": "wnd[0]/usr/ctxtRS38M-PROGRAMM",
    "SE11": "wnd[0]/usr/txtRSRD1-TBMA_VAL",
}


_WINDOW_ID_RE = re.compile(r"^wnd\[(\d+)\]$")
_NORMALIZED_WND_PATH_RE = re.compile(r"(?:^|/)(wnd\[\d+\].*)$")
_ELEMENT_ID_RE = re.compile(
    r"^wnd\[(\d+)\]"
    r"(?:/(?:usr|mbar|sbar|tbar\[\d+\])"
    r"(?:/[A-Za-z0-9_.:%\\-]+(?:\[[A-Za-z0-9_,]+\])*)*)$"
)


class SAPGUIControllerBase:
    """
    Base controller for SAP GUI Scripting API via COM automation.

    Provides connection management, transaction navigation, and screen
    information retrieval.  Extended by mixins for fields, tables, trees,
    and discovery operations.
    """

    def __init__(self):
        """Initialize the SAP GUI controller."""
        self._win32com = None
        self._sap_gui_auto = None
        self._application = None
        self._connection = None
        self._session = None
        self._owns_session = False
        self._check_dependencies()

    def _check_dependencies(self):
        """Check if required dependencies are available."""
        try:
            import win32com.client
            self._win32com = win32com.client
        except ImportError:
            raise SAPGUINotAvailableError(
                "pywin32 is required but not installed. "
                "Install with: pip install pywin32"
            )

    @property
    def is_connected(self) -> bool:
        """Check if connected to an SAP system."""
        return self._session is not None

    def _ensure_com_initialized(self):
        """Ensure COM is initialized on the current thread (needed for thread pool workers)."""
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except Exception:
            pass  # Already initialized or not needed

    def _get_sap_gui(self):
        """Get the SAP GUI automation object.

        Detects stale COM references (e.g. after SAP GUI restart) and
        automatically re-acquires a fresh object from the ROT.
        """
        if self._sap_gui_auto is not None:
            # Verify the cached object is still alive with a lightweight probe
            try:
                _ = self._sap_gui_auto.GetScriptingEngine  # property – cheap
            except Exception:
                logger.info(
                    "Cached SAP GUI COM reference is stale (SAP may have restarted). "
                    "Re-acquiring…"
                )
                self._sap_gui_auto = None
                self._application = None

        if self._sap_gui_auto is None:
            self._ensure_com_initialized()
            try:
                self._sap_gui_auto = self._win32com.GetObject("SAPGUI")
            except Exception as e:
                logger.warning(
                    "Failed to get SAP GUI automation object: %s",
                    e,
                    exc_info=logger.isEnabledFor(logging.DEBUG),
                )
                raise SAPGUINotAvailableError(
                    "Cannot connect to SAP GUI. Ensure SAP Logon Pad is running."
                )
        return self._sap_gui_auto

    def _get_application(self):
        """Get the SAP GUI scripting engine."""
        if self._application is None:
            sap_gui = self._get_sap_gui()
            # Use property access (no parentheses) - works more reliably
            self._application = sap_gui.GetScriptingEngine
            if self._application is None:
                raise SAPGUINotAvailableError(
                    "Could not get SAP GUI Scripting Engine. "
                    "Is SAP GUI Scripting enabled?"
                )
        return self._application

    def _normalize_window_id(self, window_id: Any) -> str:
        """Normalize SAP window IDs to the short form used by findById()."""
        if not isinstance(window_id, str):
            raise ValueError("SAP window ID must be a string like 'wnd[0]'")
        window_id = window_id.strip()
        match = _NORMALIZED_WND_PATH_RE.search(window_id)
        if match:
            return match.group(1)
        return window_id

    def _normalize_element_id(self, element_id: Any) -> str:
        """Normalize SAP element IDs to the short form used by findById()."""
        if not isinstance(element_id, str):
            raise ValueError("SAP element ID must be a string like 'wnd[0]/usr/...'")
        element_id = element_id.strip()
        match = _NORMALIZED_WND_PATH_RE.search(element_id)
        if match:
            return match.group(1)
        return element_id

    def _validate_window_id(self, window_id: Any) -> str:
        """Validate a user-supplied SAP window ID."""
        normalized = self._normalize_window_id(window_id)
        if not _WINDOW_ID_RE.fullmatch(normalized):
            raise ValueError(
                f"Invalid SAP window ID: {window_id!r}. Expected format like 'wnd[0]'."
            )
        return normalized

    def _validate_element_id(self, element_id: Any) -> str:
        """Validate a user-supplied SAP element/container ID."""
        normalized = self._normalize_element_id(element_id)
        if not _ELEMENT_ID_RE.fullmatch(normalized):
            raise ValueError(
                "Invalid SAP element ID: "
                f"{element_id!r}. Expected format like 'wnd[0]/usr/...', "
                "'wnd[0]/mbar/...', 'wnd[0]/sbar', or 'wnd[0]/tbar[0]/...'."
            )
        return normalized

    def _find_window(self, window_id: Any):
        """Validate and resolve an SAP window by short ID."""
        normalized = self._validate_window_id(window_id)
        return self._session.findById(normalized)

    def _find_element(self, element_id: Any):
        """Validate and resolve an SAP element by short ID."""
        normalized = self._validate_element_id(element_id)
        return self._session.findById(normalized)

    def _is_sensitive_field_id(self, field_id: str) -> bool:
        """Return True when a field ID likely refers to a secret input."""
        normalized = (field_id or "").upper()
        return any(token in normalized for token in ("PWD", "BCODE", "PASSWORD"))

    def _mask_field_value(self, field_id: str, value: Any) -> str:
        """Mask sensitive field values before logging them."""
        if self._is_sensitive_field_id(field_id):
            return "***"
        return str(value)

    def _sanitize_error_message(self, exc: Exception, fallback: str) -> str:
        """Return a client-safe error message without raw COM details."""
        message = str(exc).strip()
        if isinstance(exc, SAPGUINotAvailableError):
            return (
                "Cannot connect to SAP GUI. Ensure SAP Logon Pad is running "
                "and SAP GUI Scripting is enabled."
            )
        if isinstance(exc, (SAPGUINotConnectedError, SAPGUIError, ValueError)):
            return message or fallback
        if message:
            lower = message.lower()
            blocked_tokens = (
                "host=",
                "server=",
                "path=",
                "traceback",
                "clsid",
                "progid",
                "c:\\",
                "\\",
                "/app/",
                "/con[",
                "/ses[",
                ".dll",
                ".exe",
                "0x",
            )
            if not any(token in lower for token in blocked_tokens):
                if re.fullmatch(r"[A-Za-z0-9 _.,'()/-]{1,120}", message):
                    return message
        return fallback

    def _error_result(
        self, context: Dict[str, Any], exc: Exception, fallback: str,
    ) -> Dict[str, Any]:
        """Log full error details server-side and return a safe client payload."""
        logger.warning(
            "%s: %s",
            fallback,
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        result = dict(context)
        result["error"] = self._sanitize_error_message(exc, fallback)
        hint = self._not_found_hint(exc, context)
        if hint:
            result["hint"] = hint
        return result

    def _not_found_hint(self, exc: Exception, context: Dict[str, Any]) -> str:
        """Explain the window-state cause when a toolbar, button or menu element is not found."""
        if "not found" not in str(exc).lower():
            return ""
        targets = " ".join(str(value) for value in context.values() if isinstance(value, str))
        if not any(token in targets for token in ("/tbar[", "/btn[", "/mbar")):
            return ""
        return (
            "When the SAP window is minimized or small, toolbar buttons move into "
            "an overflow that the scripting API cannot reach. Call "
            "sap_window with action 'maximize' and retry."
        )

    def _require_session(self):
        """Ensure we have an active session that is not busy."""
        if not self.is_connected:
            raise SAPGUINotConnectedError(
                "Not connected to SAP. Call connect() first."
            )
        try:
            if self._session.Busy:
                raise SAPGUIError(
                    "SAP session is busy processing a previous request. "
                    "Wait for it to complete before sending another command."
                )
        except AttributeError:
            pass  # Busy property not available on this version

    # =========================================================================
    # Connection Management
    # =========================================================================

    def connect(self, system_description: str,
                client: str = None,
                user: str = None,
                password: str = None,
                language: str = None) -> SessionInfo:
        """
        Connect to an SAP system.

        Opens a connection exactly like double-clicking in SAP Logon Pad.
        Optionally fills login credentials.

        Args:
            system_description: Exact system name as shown in SAP Logon
            client: SAP client number (optional)
            user: SAP username (optional)
            password: SAP password (optional)
            language: Login language (optional, e.g., "EN")

        Returns:
            SessionInfo with connection details

        Raises:
            SAPGUIError: If connection fails
        """
        try:
            app = self._get_application()

            logger.info("Opening connection to: %s", system_description)
            self._connection = app.OpenConnection(system_description, True)
            self._owns_session = True

            if self._connection is None:
                raise SAPGUIError(f"Failed to open connection to '{system_description}'")

            self._session = self._connection.Children(0)

            if self._session is None:
                raise SAPGUIError("No session available on the connection")

            # Fill login credentials if provided
            if client:
                self._safe_set_field("wnd[0]/usr/txtRSYST-MANDT", str(client))
            if user:
                self._safe_set_field("wnd[0]/usr/txtRSYST-BNAME", user)
            if password:
                self._safe_set_field("wnd[0]/usr/pwdRSYST-BCODE", password)
            if language:
                self._safe_set_field("wnd[0]/usr/txtRSYST-LANGU", language)

            # Press Enter to login if credentials were provided
            has_credentials = password is not None
            if has_credentials:
                self.send_vkey(VKey.ENTER)

            logger.info("Connected successfully to %s as %s",
                         system_description, user or "(existing credentials)")
            return self.get_session_info()

        except SAPGUIError:
            raise
        except Exception as e:
            logger.warning(
                "Connection failed for '%s': %s",
                system_description,
                e,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )
            raise SAPGUIError(
                "Connection failed. Verify the SAP Logon entry and login screen state."
            )

    def connect_to_existing_session(self, connection_index: int = 0,
                                     session_index: int = 0) -> SessionInfo:
        """
        Connect to an already open SAP session.

        Args:
            connection_index: Index of the connection (0 = first)
            session_index: Index of the session within the connection (0 = first)

        Returns:
            SessionInfo with session details
        """
        try:
            app = self._get_application()
            connection_count = app.Children.Count

            if connection_count == 0:
                raise SAPGUIError("No SAP connections found")

            if connection_index < 0 or connection_index >= connection_count:
                raise SAPGUIError(
                    f"Connection index {connection_index} out of range. "
                    f"Available: 0-{connection_count - 1}"
                )

            connection = app.Children(connection_index)
            if self._is_scripting_disabled(connection):
                raise SAPGUIError(self._scripting_disabled_hint(connection_index))

            session_count = connection.Children.Count
            if session_count == 0:
                raise SAPGUIError(
                    f"Connection {self._describe_connection(connection, connection_index)} "
                    "has no session: it is an open Logon entry that is not logged on. "
                    + self._attachable_sessions_hint(app)
                )
            if session_index < 0 or session_index >= session_count:
                raise SAPGUIError(
                    f"Session index {session_index} out of range. "
                    f"Available: 0-{session_count - 1}"
                )

            self._connection = connection
            self._session = connection.Children(session_index)
            self._owns_session = False

            logger.info(f"Connected to existing session {connection_index}/{session_index}")
            return self.get_session_info()

        except SAPGUIError:
            raise
        except Exception as e:
            logger.warning(
                "Failed to connect to existing session %s/%s: %s",
                connection_index,
                session_index,
                e,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )
            raise SAPGUIError("Failed to connect to the requested SAP session.")

    def _describe_connection(self, connection: Any, index: int) -> str:
        """Name a connection by index and, when SAP reports one, its description."""
        try:
            description = str(connection.Description or "").strip()
        except Exception:
            description = ""
        name = f"connection {index}"
        return f"{name} ({description})" if description else name

    def _is_scripting_disabled(self, connection: Any) -> bool:
        """Return True when SAP reports scripting as disabled for a connection."""
        try:
            # strictly True: a missing or unreadable property must not look like "disabled"
            return connection.DisabledByServer is True
        except Exception:
            return False

    def _scripting_disabled_hint(self, connection_index: int) -> str:
        """Explain why a connection cannot be scripted and how to change it."""
        return (
            f"Scripting is disabled for connection {connection_index}. "
            "sapgui/user_scripting applies only to connections opened after it "
            "was set: open a new connection, or ask the user to enable the "
            "parameter (RZ11) and reconnect."
        )

    def _attachable_sessions_hint(self, app: Any) -> str:
        """List the sessions that can be attached, skipping connections without one."""
        parts = []
        for i in range(app.Children.Count):
            connection = app.Children(i)
            if self._is_scripting_disabled(connection):
                continue
            try:
                session_count = connection.Children.Count
            except Exception:
                continue
            for j in range(session_count):
                try:
                    session = connection.Children(j)
                    info = session.Info
                    parts.append(
                        f"connection {i} / session {j} ({info.SystemName} client "
                        f"{info.Client}, user {info.User}, transaction {info.Transaction})"
                    )
                except Exception:
                    continue
        if not parts:
            return ""
        return "Sessions to attach to: " + "; ".join(parts) + "."

    def disconnect(self):
        """Detach from the current SAP session.

        Sessions opened by this controller are closed on disconnect. Sessions
        attached via connect_to_existing_session() are left open.
        """
        if self._session and self._owns_session and self._connection:
            try:
                self._connection.CloseSession(self._session.Id)
            except Exception:
                pass
        self._session = None
        self._connection = None
        self._owns_session = False
        # Reset cached COM application/GUI references so the next
        # call re-acquires them fresh (handles SAP restarts cleanly).
        self._application = None
        self._sap_gui_auto = None
        logger.info("Disconnected")

    def _find_session_by_id(self, session_id: str):
        """Locate a session by ID and return its connection plus session object."""
        app = self._get_application()
        for connection_index in range(app.Children.Count):
            connection = app.Children(connection_index)
            for session_index in range(connection.Children.Count):
                session = connection.Children(session_index)
                if getattr(session, "Id", None) == session_id:
                    return connection, session
        return None, None

    def _rebind_after_new_session(
        self, previous_session_id: str, previous_session_count: int | None,
    ) -> None:
        """Rebind to the newest session after a /o command opens a new window."""
        try:
            active_session = self._get_application().ActiveSession
            active_session_id = getattr(active_session, "Id", None)
            if active_session_id and active_session_id != previous_session_id:
                connection, session = self._find_session_by_id(active_session_id)
                if session is not None:
                    self._connection = connection
                    self._session = session
                    return
        except Exception:
            pass

        if self._connection is None or previous_session_count is None:
            return

        try:
            current_session_count = self._connection.Children.Count
            if current_session_count > previous_session_count:
                self._session = self._connection.Children(current_session_count - 1)
        except Exception:
            pass

    def get_session_info(self) -> SessionInfo:
        """Get information about the current session."""
        self._require_session()

        info = self._session.Info
        return SessionInfo(
            system_name=info.SystemName,
            system_number=str(info.SystemNumber),
            client=info.Client,
            user=info.User,
            language=info.Language,
            transaction=info.Transaction,
            program=info.Program,
            screen_number=info.ScreenNumber,
            session_number=info.SessionNumber,
        )

    def list_connections(self) -> List[Dict[str, Any]]:
        """List all open SAP connections and sessions."""
        app = self._get_application()

        connections = []
        for i in range(app.Children.Count):
            conn = app.Children(i)
            sessions = []

            # Get connection description (try multiple properties)
            conn_desc = ""
            try:
                conn_desc = conn.Description
            except Exception:
                try:
                    conn_desc = conn.ConnectionString
                except Exception:
                    conn_desc = f"Connection {i}"

            for j in range(conn.Children.Count):
                try:
                    sess = conn.Children(j)
                    info = sess.Info
                    sessions.append({
                        "index": j,
                        "id": sess.Id,
                        "user": info.User,
                        "transaction": info.Transaction,
                        "system": info.SystemName,
                        "client": info.Client,
                    })
                except Exception as e:
                    sessions.append(
                        self._error_result(
                            {"index": j},
                            e,
                            "Could not inspect SAP session",
                        )
                    )

            connections.append({
                "index": i,
                "id": getattr(conn, 'Id', f"conn_{i}"),
                "description": conn_desc,
                "session_count": conn.Children.Count,
                "sessions": sessions,
            })

        return connections

    # =========================================================================
    # Transaction & Navigation
    # =========================================================================

    def execute_transaction(self, tcode: str) -> Dict[str, Any]:
        """
        Execute a transaction code.

        Uses Session.StartTransaction() when possible (cleaner API),
        falls back to okcd + sendVKey for /o (new window) prefix.

        Args:
            tcode: Transaction code (e.g., "MM03", "VA01", "SE80")
                   Can include /n prefix for new session or /o for new window

        Returns:
            Dict with transaction and screen info
        """
        self._require_session()
        try:
            # Ensure proper format
            if not tcode.startswith("/"):
                tcode = f"/n{tcode}"

            logger.info("Executing transaction: %s", tcode)

            # /o and /* prefixes must use okcd approach (not StartTransaction)
            upper = tcode.upper()
            opens_new_session = upper.startswith("/O")
            previous_session_id = getattr(self._session, "Id", "")
            previous_session_count = None
            if opens_new_session and self._connection is not None:
                try:
                    previous_session_count = self._connection.Children.Count
                except Exception:
                    previous_session_count = None

            if opens_new_session or upper.startswith("/*"):
                self._session.findById("wnd[0]/tbar[0]/okcd").text = tcode
                self._session.findById("wnd[0]").sendVKey(VKey.ENTER)
                if opens_new_session and previous_session_id:
                    self._rebind_after_new_session(
                        previous_session_id, previous_session_count,
                    )
            else:
                # Use StartTransaction for /n prefix (preferred API)
                plain_tcode = tcode.removeprefix("/n").removeprefix("/N")
                try:
                    self._session.StartTransaction(plain_tcode)
                except Exception:
                    # Fallback to okcd approach
                    self._session.findById("wnd[0]/tbar[0]/okcd").text = tcode
                    self._session.findById("wnd[0]").sendVKey(VKey.ENTER)

            return {
                "transaction": _strip_tcode_prefix(tcode),
                "screen": self.get_screen_info(),
            }
        except Exception as e:
            return self._error_result(
                {"transaction": _strip_tcode_prefix(tcode)},
                e,
                "Could not execute transaction",
            )

    def send_vkey(self, vkey: int, window: str = "wnd[0]") -> Dict[str, Any]:
        """
        Send a virtual key to SAP.

        Args:
            vkey: Virtual key code (use VKey enum)
            window: Target window ID (default: main window)

        Returns:
            Dict with screen info after key press
        """
        self._require_session()

        try:
            window = self._validate_window_id(window)
            logger.debug("Sending VKey %s to %s", vkey, window)
            self._find_window(window).sendVKey(vkey)
            return {"vkey": vkey, "screen": self.get_screen_info()}
        except Exception as e:
            return self._error_result(
                {"vkey": vkey, "window": window},
                e,
                "Could not send SAP key",
            )

    def press_enter(self) -> Dict[str, Any]:
        """Press Enter key."""
        return self.send_vkey(VKey.ENTER)

    def press_back(self) -> Dict[str, Any]:
        """Press Back (F3)."""
        return self.send_vkey(VKey.F3)

    def press_cancel(self) -> Dict[str, Any]:
        """Press Cancel (F12/ESC)."""
        return self.send_vkey(VKey.F12)

    def press_save(self) -> Dict[str, Any]:
        """Press Save (Ctrl+S/F11)."""
        return self.send_vkey(VKey.F11)

    def press_execute(self) -> Dict[str, Any]:
        """Press Execute (F8)."""
        return self.send_vkey(VKey.F8)

    def get_screen_info(self) -> Dict[str, Any]:
        """Get information about the current screen.

        Reads from ``session.ActiveWindow`` so the title always reflects
        what the user actually sees.  When ActiveWindow is a popup
        (wnd[1], wnd[2], ...) the response ``active_window`` field tells
        the caller which window is in focus -- no separate tool call
        needed.

        ``session.Info`` (transaction, program, screen_number) already
        reflects the active screen regardless of which window is focused.
        """
        self._require_session()

        try:
            info = self._session.Info

            # Determine the active window -- use ActiveWindow when
            # available, fall back to wnd[0].
            active_wnd_id = "wnd[0]"
            try:
                active = self._session.ActiveWindow
                if active is not None:
                    active_wnd_id = self._normalize_window_id(active.Id)
            except Exception:
                pass

            # Read title from the active window
            try:
                title = self._session.findById(active_wnd_id).Text
            except Exception:
                title = ""

            # Status bar -- try active window first, fall back to wnd[0]
            status = self._get_status_bar_info(active_wnd_id)

            result: Dict[str, Any] = {
                "active_window": active_wnd_id,
                "transaction": info.Transaction,
                "program": info.Program,
                "screen_number": info.ScreenNumber,
                "title": title,
                "message": status.get("text"),
                "message_type": status.get("message_type", ""),
                "message_id": status.get("message_id", ""),
                "message_number": status.get("message_number", ""),
            }

            return result
        except Exception as e:
            return self._error_result({}, e, "Could not read screen information")

    def _get_status_bar_info(
        self, window_id: str = "wnd[0]",
    ) -> Dict[str, Any]:
        """Get structured information from the status bar.

        Tries the given *window_id*'s status bar first (e.g. a popup's
        ``wnd[1]/sbar``).  Falls back to ``wnd[0]/sbar`` when the
        active window doesn't have one.

        Returns a dict with:
        - text: The full message text
        - message_type: S=Success, W=Warning, E=Error, A=Abort, I=Info
        - message_id: SAP message class (e.g., 'MM', 'SD')
        - message_number: Three-digit message number
        - message_parameters: List of up to 4 message parameters
        """
        sbar = None
        for wnd in dict.fromkeys([window_id, "wnd[0]"]):
            try:
                sbar = self._session.findById(f"{wnd}/sbar")
                break
            except Exception:
                continue
        if sbar is None:
            return {"text": None}
        try:
            info: Dict[str, Any] = {"text": sbar.Text}
            for attr, key in [
                ("MessageType", "message_type"),
                ("MessageId", "message_id"),
                ("MessageNumber", "message_number"),
            ]:
                try:
                    info[key] = getattr(sbar, attr)
                except Exception:
                    info[key] = ""
            # Message parameters (up to 4)
            params = []
            for attr in ["MessageParameter", "MessageParameter1",
                         "MessageParameter2", "MessageParameter3"]:
                try:
                    val = getattr(sbar, attr, None)
                    if val is not None:
                        params.append(str(val))
                except Exception:
                    pass
            if params:
                info["message_parameters"] = params
            return info
        except Exception:
            return {"text": None}

    def _get_status_bar_message(self) -> Optional[str]:
        """Get the message text from the status bar (legacy helper)."""
        return self._get_status_bar_info().get("text")

    def _safe_set_field(self, field_id: str, value: str) -> bool:
        """Set field value, returning False on error instead of raising."""
        try:
            self._session.findById(field_id).text = value
            return True
        except Exception:
            return False

    def deletion_guard_reason(self) -> str:
        """Describe what Shift+F2 deletes on the current screen.

        Returns an empty string when the current screen is not one of the
        object initial screens where Shift+F2 deletes without a confirmation
        dialog (SE38 program entry, SE11 dictionary entry).
        """
        self._require_session()
        field_id = _DELETE_INITIAL_SCREEN_FIELDS.get(self._current_transaction())
        if not field_id:
            return ""
        try:
            element = self._session.findById(field_id)
            object_name = str(getattr(element, "Text", "") or "").strip()
        except Exception:
            return ""
        return (
            f"Shift+F2 on the {self._current_transaction()} initial screen deletes "
            f"'{object_name or 'the entered object'}' without a confirmation dialog"
        )

    def _current_transaction(self) -> str:
        """Return the current transaction code in upper case ('' when unavailable)."""
        try:
            return str(self._session.Info.Transaction or "").strip().upper()
        except Exception:
            return ""
