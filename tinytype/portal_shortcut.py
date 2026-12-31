"""Wayland global shortcuts through the XDG Desktop Portal.

On Wayland the compositor owns global keyboard shortcuts.  GNOME in
particular blocks XWayland clients from receiving keys grabbed with
``XGrabKey``, so the X11 listener cannot work there.  The
``org.freedesktop.portal.GlobalShortcuts`` portal exposes press/release
semantics as the ``Activated`` / ``Deactivated`` signals, which lets
push-to-talk start recording on press and stop/transcribe on release.

The portal flow is asynchronous (the desktop may ask the user to confirm or
change the shortcuts in a dialog).  A daemon thread runs a small asyncio
D-Bus session using :mod:`dbus_next`; events and status changes are handed
back to the Controller through callbacks which enqueue onto thread-safe
queues drained by the Qt main thread.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from typing import Callable

from . import x11

log = logging.getLogger("tinytype.portal_shortcut")

PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_APP_ID = "tinytype"
GLOBAL_SHORTCUTS_IFACE = "org.freedesktop.portal.GlobalShortcuts"
REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

DESCRIPTIONS = {
    "transcribe": "Start/stop voice recording (push-to-talk)",
    "next_language": "Switch to the next language",
    "next_model": "Switch to the next model",
    "fallback_toggle": "Start/stop voice recording (follows Activation mode)",
    "fallback_next_language": "Switch to the next language",
    "fallback_next_model": "Switch to the next model",
}

# Shortcuts XDG specification modifier names mapped from TinyType's canonical
# tokens.  Keys use the XKB keysym name without the XKB_KEY_ prefix.
_MODIFIER_NAMES = {
    "ctrl": "CTRL",
    "alt": "ALT",
    "shift": "SHIFT",
    "super": "LOGO",
}

_PORTAL_XML = """<node>
<interface name="org.freedesktop.host.portal.Registry">
  <method name="Register">
    <arg type="s" direction="in"/>
    <arg type="a{sv}" direction="in"/>
  </method>
</interface>
<interface name="org.freedesktop.portal.GlobalShortcuts">
  <method name="CreateSession">
    <arg type="a{sv}" direction="in"/>
    <arg type="o" direction="out"/>
  </method>
  <method name="BindShortcuts">
    <arg type="o" direction="in"/>
    <arg type="a(sa{sv})" direction="in"/>
    <arg type="s" direction="in"/>
    <arg type="a{sv}" direction="in"/>
    <arg type="o" direction="out"/>
  </method>
  <method name="ListShortcuts">
    <arg type="o" direction="in"/>
    <arg type="a{sv}" direction="in"/>
    <arg type="o" direction="out"/>
  </method>
  <signal name="Activated">
    <arg type="o"/>
    <arg type="s"/>
    <arg type="t"/>
    <arg type="a{sv}"/>
  </signal>
  <signal name="Deactivated">
    <arg type="o"/>
    <arg type="s"/>
    <arg type="t"/>
    <arg type="a{sv}"/>
  </signal>
  <property name="version" type="u" access="read"/>
</interface>
</node>"""

_REQUEST_XML = """<node>
<interface name="org.freedesktop.portal.Request">
  <method name="Close"/>
  <signal name="Response">
    <arg type="u"/>
    <arg type="a{sv}"/>
  </signal>
</interface>
</node>"""

_SESSION_XML = """<node>
<interface name="org.freedesktop.portal.Session">
  <method name="Close"/>
</interface>
</node>"""


class PortalShortcutError(RuntimeError):
    """The desktop portal could not provide the global shortcuts."""


def preferred_trigger(binding: str) -> str:
    """Convert TinyType's binding string to the Shortcuts XDG spec format."""
    parsed = x11.parse_shortcut(binding)
    parts = [_MODIFIER_NAMES[m] for m in parsed.modifiers if m in _MODIFIER_NAMES]
    parts.append(parsed.keysym_name)
    return "+".join(parts)


def _unwrap(value):
    """Unwrap dbus_next Variant objects recursively enough for portal results."""
    while value is not None and value.__class__.__name__ == "Variant":
        value = getattr(value, "value", None)
    return value


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, PortalShortcutError):
        return str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return "timed out waiting for the desktop portal"
    text = str(exc).strip()
    return text or exc.__class__.__name__


def extract_session_handle(results) -> str:
    """Read ``session_handle`` from a Request.Response results vardict."""
    if not isinstance(results, dict):
        return ""
    value = _unwrap(results.get("session_handle"))
    return str(value) if value else ""


def parse_bound_shortcuts(results, expected: list[str] | None = None) -> dict[str, str] | None:
    """Return ``{shortcut_id: trigger_description}`` from a bind response.

    ``None`` means the response did not include the ``shortcuts`` entry at
    all; callers may then optimistically treat the requested shortcuts as
    bound.  An empty dict means the portal explicitly bound none.
    """
    if not isinstance(results, dict) or "shortcuts" not in results:
        return None
    raw = _unwrap(results.get("shortcuts"))
    bound: dict[str, str] = {}
    if isinstance(raw, (list, tuple)):
        for item in raw:
            try:
                shortcut_id = str(item[0])
                info = _unwrap(item[1])
            except Exception:  # noqa: BLE001 - malformed portal item
                continue
            if not isinstance(info, dict):
                continue
            description = str(
                _unwrap(info.get("trigger_description")) or ""
            )
            bound[shortcut_id] = description
    return bound


class PortalShortcutListener:
    """Async portal session that reports shortcut press/release edges.

    ``bindings`` maps action IDs (``transcribe``, ``next_language``,
    ``next_model``) to TinyType shortcut strings.  ``callback(action, pressed,
    at)`` is called from the worker thread for each edge.  ``control_callback
    (kind, payload)`` reports ``"waiting"``, ``"ready"`` and ``"failed"``
    lifecycle events; the Controller drains those on its Qt thread.
    """

    def __init__(
        self,
        bindings: dict[str, str],
        callback: Callable[[str, bool, float], None],
        control_callback: Callable[[str, object], None] | None = None,
    ):
        self.bindings = {
            str(action): str(binding).strip()
            for action, binding in bindings.items()
            if str(binding).strip()
        }
        self.callback = callback
        self.control_callback = control_callback
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._stop_requested = threading.Event()
        self._session_path = ""
        self._active_actions: set[str] = set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_requested.clear()
        self._active_actions.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="tinytype-portal-shortcut",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_requested.set()
        loop = self._loop
        task = self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive() and not self._stop_requested.is_set())

    def _notify(self, kind: str, payload: object) -> None:
        if self._stop_requested.is_set():
            return
        callback = self.control_callback
        if callback is None:
            return
        try:
            callback(kind, payload)
        except Exception:  # noqa: BLE001
            log.exception("Portal shortcut status callback failed")

    def _emit(self, action: str, pressed: bool) -> None:
        if self._stop_requested.is_set():
            return
        try:
            self.callback(str(action), bool(pressed), time.monotonic())
        except Exception:  # noqa: BLE001
            log.exception("Portal shortcut callback failed")

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        task = loop.create_task(self._session_main())
        self._task = task
        try:
            loop.run_until_complete(task)
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001
            if not self._stop_requested.is_set():
                message = _describe_error(exc)
                log.warning("Wayland portal global shortcut unavailable: %s", exc)
                self._notify("failed", message)
        finally:
            self._task = None
            self._loop = None
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()
            self._thread = None

    async def _session_main(self) -> None:
        try:
            from dbus_next import Variant
            from dbus_next.aio import MessageBus
            from dbus_next.introspection import Node
        except Exception as exc:  # noqa: BLE001
            raise PortalShortcutError(
                f"dbus_next is not installed ({exc})"
            ) from exc

        if not self.bindings:
            raise PortalShortcutError("no shortcut bindings configured")
        # Validate/convert all bindings before touching the portal.
        shortcuts = []
        for action, binding in self.bindings.items():
            parsed = x11.parse_shortcut(binding)
            shortcuts.append(
                [
                    action,
                    {
                        "description": Variant(
                            "s", DESCRIPTIONS.get(action, action)
                        ),
                        "preferred_trigger": Variant(
                            "s", preferred_trigger(binding)
                        ),
                    },
                ]
            )

        self._notify("waiting", "Waiting for Wayland desktop portal shortcut permission…")
        bus = None
        session_path = ""
        try:
            bus = await MessageBus().connect()
            portal_node = Node.parse(_PORTAL_XML)
            request_node = Node.parse(_REQUEST_XML)
            session_node = Node.parse(_SESSION_XML)

            # Unsandboxed apps must associate this connection with an app id
            # before using portals; older portals may not expose the registry.
            try:
                reg_obj = bus.get_proxy_object(
                    PORTAL_SERVICE, PORTAL_PATH, portal_node
                )
                registry = reg_obj.get_interface(REGISTRY_IFACE)
                await registry.call_register(PORTAL_APP_ID, {})
            except Exception as exc:  # noqa: BLE001
                log.debug("Portal app-id registration failed: %s", exc)

            gs_obj = bus.get_proxy_object(PORTAL_SERVICE, PORTAL_PATH, portal_node)
            try:
                gs = gs_obj.get_interface(GLOBAL_SHORTCUTS_IFACE)
                version = await gs.get_version()
            except Exception as exc:  # noqa: BLE001
                raise PortalShortcutError(
                    "Wayland desktop portal does not support GlobalShortcuts"
                ) from exc
            log.debug("Wayland GlobalShortcuts portal version %s", version)

            loop = asyncio.get_running_loop()

            def predicted_request_path(token: str) -> str:
                unique = str(getattr(bus, "unique_name", "") or "")
                if not unique:
                    return ""
                sender = unique.lstrip(":").replace(".", "_")
                return f"{PORTAL_PATH}/request/{sender}/{token}"

            async def request_response(method_call, token: str) -> tuple[int, object]:
                future = loop.create_future()

                def on_response(code, results):
                    if not future.done():
                        future.set_result((int(code), results))

                # Subscribe before invoking the method: the portal can emit
                # Response immediately (especially for CreateSession), before
                # this coroutine resumes after awaiting the method reply.
                predicted = predicted_request_path(token)
                request = None
                if predicted:
                    req_obj = bus.get_proxy_object(
                        PORTAL_SERVICE, predicted, request_node
                    )
                    request = req_obj.get_interface(REQUEST_IFACE)
                    request.on_response(on_response)
                try:
                    request_path = await method_call
                    actual = str(request_path) if request_path else predicted
                    if actual and actual != predicted:
                        if request is not None:
                            try:
                                request.off_response(on_response)
                            except Exception:  # noqa: BLE001
                                pass
                        req_obj = bus.get_proxy_object(
                            PORTAL_SERVICE, actual, request_node
                        )
                        request = req_obj.get_interface(REQUEST_IFACE)
                        request.on_response(on_response)
                    if not actual:
                        raise PortalShortcutError(
                            "Wayland portal did not return a request handle"
                        )
                    return await future
                finally:
                    if request is not None:
                        try:
                            request.off_response(on_response)
                        except Exception:  # noqa: BLE001
                            pass

            token = "tinytype_" + uuid.uuid4().hex[:12]
            session_token = "tinytype_s_" + uuid.uuid4().hex[:12]
            code, results = await request_response(
                gs.call_create_session(
                    {
                        "handle_token": Variant("s", token),
                        "session_handle_token": Variant("s", session_token),
                    }
                ),
                token,
            )
            if code != 0:
                raise PortalShortcutError("Wayland portal session was cancelled")
            session_path = extract_session_handle(results)
            if not session_path:
                raise PortalShortcutError(
                    "Wayland portal did not return a session handle"
                )
            self._session_path = session_path

            def on_activated(session_handle, shortcut_id, _timestamp, _options):
                if str(session_handle) != self._session_path:
                    return
                action = str(shortcut_id)
                if action in self._active_actions:
                    return
                self._active_actions.add(action)
                self._emit(action, True)

            def on_deactivated(session_handle, shortcut_id, _timestamp, _options):
                if str(session_handle) != self._session_path:
                    return
                action = str(shortcut_id)
                if action not in self._active_actions:
                    return
                self._active_actions.discard(action)
                self._emit(action, False)

            gs.on_activated(on_activated)
            gs.on_deactivated(on_deactivated)

            bind_token = "tinytype_b_" + uuid.uuid4().hex[:12]
            code, results = await request_response(
                gs.call_bind_shortcuts(
                    session_path,
                    shortcuts,
                    "",
                    {"handle_token": Variant("s", bind_token)},
                ),
                bind_token,
            )
            if code != 0:
                raise PortalShortcutError(
                    "Wayland portal shortcut binding was cancelled"
                )
            expected = list(self.bindings)
            bound = parse_bound_shortcuts(results, expected)
            if bound is None:
                bound = {action: "" for action in expected}
            if not bound:
                raise PortalShortcutError(
                    "Wayland portal did not bind any shortcuts"
                )
            if "transcribe" in expected and "transcribe" not in bound:
                raise PortalShortcutError(
                    "Wayland portal did not bind the recording shortcut"
                )
            log.info("Wayland portal shortcuts bound: %s", ", ".join(bound))
            self._notify("ready", bound)

            # Stay alive for Activated/Deactivated until stopped.
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        finally:
            self._session_path = ""
            if bus is not None:
                if session_path:
                    try:
                        sess_obj = bus.get_proxy_object(
                            PORTAL_SERVICE, session_path, session_node
                        )
                        sess = sess_obj.get_interface(SESSION_IFACE)
                        await asyncio.wait_for(sess.call_close(), 1.0)
                    except Exception as exc:  # noqa: BLE001
                        log.debug("Could not close portal session: %s", exc)
                try:
                    bus.disconnect()
                except Exception:  # noqa: BLE001
                    pass


__all__ = [
    "PortalShortcutListener",
    "PortalShortcutError",
    "preferred_trigger",
    "extract_session_handle",
    "parse_bound_shortcuts",
]
