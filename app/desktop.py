from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import pystray
import webview

from app.api import MeetNotesAPI
from app.db import Database
from app.models import SessionState
from app.ollama_client import OllamaClient
from app.session import SessionController
from app.templates_store import TemplatesStore
from app.transcriber import Transcriber
from app.win_native import (
    GlobalHotkeyListener,
    SingleInstanceMutex,
    get_window_hwnd,
    get_window_rect,
    get_work_area,
    move_window_no_resize,
    resize_window_anchor_bottom,
    set_app_user_model_id,
    set_window_capture_excluded,
    set_window_icon,
)

MAIN_TITLE = "MeetNotes"
OVERLAY_TITLE = "MeetNotes Overlay"
OVERLAY_WIDTH = 620
OVERLAY_HEIGHT_COLLAPSED = 54
OVERLAY_HEIGHT_EXPANDED = 212


def generate_icon_image(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = int(size * 0.08)
    radius = int(size * 0.22)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=radius,
        fill=(24, 24, 28, 255),
        outline=(58, 58, 66, 255),
        width=max(2, int(size * 0.025)),
    )
    dot_r = int(size * 0.20)
    cx = size // 2
    cy = size // 2
    draw.ellipse(
        (cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r),
        fill=(230, 82, 108, 255),
    )
    inner_r = int(size * 0.08)
    draw.ellipse(
        (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
        fill=(255, 224, 230, 255),
    )
    return img


def ensure_app_icon(icon_path: Path) -> Path:
    icon_path = Path(icon_path)
    icon_path.parent.mkdir(parents=True, exist_ok=True)
    if not icon_path.exists():
        img = generate_icon_image(256)
        img.save(str(icon_path), format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return icon_path


def _overlay_coords(position: str, width: int = OVERLAY_WIDTH, height: int = OVERLAY_HEIGHT_COLLAPSED) -> tuple[int, int]:
    left, top, right, bottom = get_work_area()
    margin = 20
    pos = (position or "bottom-center").lower()
    if pos == "top-left":
        return left + margin, top + margin
    if pos == "top-center":
        return left + (right - left - width) // 2, top + margin
    if pos == "top-right":
        return right - width - margin, top + margin
    if pos == "bottom-left":
        return left + margin, bottom - height - margin
    if pos == "bottom-right":
        return right - width - margin, bottom - height - margin
    return left + (right - left - width) // 2, bottom - height - margin


class DesktopApp:
    def __init__(self, project_root: Path) -> None:
        self.project_root = Path(project_root).resolve()
        self.data_dir = self.project_root / "data"
        self.ui_dir = self.project_root / "app" / "ui"

        ensure_app_icon(self.data_dir / "meetnotes.ico")

        self.db = Database(self.data_dir)
        self.templates = TemplatesStore(self.db.templates_dir)
        settings = self.db.get_settings()

        self.ollama = OllamaClient(
            base_url=settings.ollama_url,
            default_model=settings.ollama_model,
            default_num_ctx=settings.num_ctx,
        )
        self.transcriber = Transcriber(
            model_name=settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute,
            language=settings.whisper_language,
            vad_enabled=settings.vad_enabled,
            vad_threshold=settings.vad_threshold,
        )
        self.session = SessionController(
            db=self.db,
            templates=self.templates,
            ollama=self.ollama,
            transcriber=self.transcriber,
            emit=self.emit_event,
        )
        self.api = MeetNotesAPI(
            project_root=self.project_root,
            db=self.db,
            templates=self.templates,
            ollama=self.ollama,
            transcriber=self.transcriber,
            session=self.session,
            emit=self.emit_event,
            desktop_hooks=self,
        )

        self.main_window: webview.Window | None = None
        self.overlay_window: webview.Window | None = None
        self._overlay_visible = bool(settings.overlay_enabled)
        self._stealth_active = False
        self._quitting = False
        self._shutdown_done = False
        self._loaded_lock = threading.Lock()
        self._main_loaded = False
        self._overlay_loaded = False
        self._tray: pystray.Icon | None = None
        self._hotkey = GlobalHotkeyListener(self._on_global_bookmark_hotkey)

    def emit_event(self, event: dict[str, Any]) -> None:
        script = f"window.meetnotesOnEvent && window.meetnotesOnEvent({json.dumps(event)});"
        with self._loaded_lock:
            main_ready = self._main_loaded
            overlay_ready = self._overlay_loaded
        if main_ready and self.main_window is not None:
            try:
                self.main_window.evaluate_js(script)
            except Exception:
                pass
        if overlay_ready and self.overlay_window is not None:
            try:
                self.overlay_window.evaluate_js(script)
            except Exception:
                pass

    def get_hotkey_status(self) -> dict[str, object]:
        return self._hotkey.status()

    def update_hotkey(self, combo: str) -> dict[str, object]:
        return self._hotkey.start(combo)

    def _on_global_bookmark_hotkey(self) -> None:
        try:
            self.session.add_bookmark("Hotkey bookmark")
        except Exception:
            pass

    def show_main_window(self) -> None:
        if self.main_window is None:
            return
        try:
            self.main_window.show()
            self.main_window.restore()
        except Exception:
            pass

    def toggle_overlay(self, visible: bool | None = None) -> bool:
        target = (not self._overlay_visible) if visible is None else bool(visible)
        self._overlay_visible = target
        if self.overlay_window is not None:
            try:
                if target:
                    self.overlay_window.show()
                    settings = self.db.get_settings()
                    self.apply_overlay_stealth(settings.overlay_stealth)
                else:
                    self.overlay_window.hide()
            except Exception:
                pass
        self.emit_event({"type": "overlay_state", "visible": self._overlay_visible, "stealth": self._stealth_active})
        return self._overlay_visible

    def reposition_overlay(self, position: str) -> None:
        if self.overlay_window is None:
            return
        cur_h = OVERLAY_HEIGHT_EXPANDED if getattr(self, "_overlay_expanded", False) else OVERLAY_HEIGHT_COLLAPSED
        x, y = _overlay_coords(position, OVERLAY_WIDTH, cur_h)
        hwnd = get_window_hwnd(self.overlay_window, OVERLAY_TITLE)
        if hwnd and move_window_no_resize(hwnd, x, y):
            return
        try:
            self.overlay_window.move(x, y)
        except Exception:
            pass

    def set_overlay_expanded(self, expanded: bool) -> bool:
        self._overlay_expanded = bool(expanded)
        target_h = OVERLAY_HEIGHT_EXPANDED if self._overlay_expanded else OVERLAY_HEIGHT_COLLAPSED
        if self.overlay_window is not None:
            hwnd = get_window_hwnd(self.overlay_window, OVERLAY_TITLE)
            if hwnd and resize_window_anchor_bottom(hwnd, OVERLAY_WIDTH, target_h):
                return self._overlay_expanded
            try:
                self.overlay_window.resize(OVERLAY_WIDTH, target_h)
            except Exception:
                pass
        return self._overlay_expanded

    def move_overlay_by(self, dx: int, dy: int) -> None:
        if self.overlay_window is None:
            return
        hwnd = get_window_hwnd(self.overlay_window, OVERLAY_TITLE)
        if hwnd:
            rect = get_window_rect(hwnd)
            if rect is not None:
                move_window_no_resize(hwnd, rect[0] + int(dx), rect[1] + int(dy))
                return
        try:
            cur_x = int(getattr(self.overlay_window, "x", 0) or 0)
            cur_y = int(getattr(self.overlay_window, "y", 0) or 0)
            self.overlay_window.move(cur_x + int(dx), cur_y + int(dy))
        except Exception:
            pass

    def apply_overlay_stealth(self, enabled: bool) -> tuple[bool, str]:
        if self.overlay_window is None:
            self._stealth_active = False
            return False, "Overlay window not initialized"
        hwnd = get_window_hwnd(self.overlay_window, OVERLAY_TITLE)
        if not hwnd:
            self._stealth_active = False
            return False, "Overlay window handle not available"
        ok, err = set_window_capture_excluded(hwnd, enabled)
        self._stealth_active = bool(enabled and ok)
        self.emit_event({"type": "overlay_state", "visible": self._overlay_visible, "stealth": self._stealth_active})
        return self._stealth_active, err

    def _shutdown_services(self) -> None:
        with self._loaded_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        self._hotkey.stop()
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
        self.session.shutdown()
        self.db.close()

    def _on_main_closing(self) -> bool:
        if self._quitting:
            return True
        if self.db.get_settings().close_to_tray:
            if self.main_window is not None:
                try:
                    self.main_window.hide()
                except Exception:
                    pass
            return False
        self._quitting = True
        overlay = self.overlay_window
        self._shutdown_services()
        if overlay is not None:
            threading.Thread(target=lambda: self._safe_destroy(overlay), daemon=True).start()
        return True

    def _safe_destroy(self, win: webview.Window) -> None:
        try:
            win.destroy()
        except Exception:
            pass

    def _on_overlay_closing(self) -> bool:
        if self._quitting:
            return True
        self._overlay_visible = False
        if self.overlay_window is not None:
            try:
                self.overlay_window.hide()
            except Exception:
                pass
        self.emit_event({"type": "overlay_state", "visible": False, "stealth": self._stealth_active})
        return False

    def _on_main_loaded(self) -> None:
        with self._loaded_lock:
            self._main_loaded = True
        hwnd = get_window_hwnd(self.main_window, MAIN_TITLE)
        if hwnd:
            set_window_icon(hwnd, self.data_dir / "meetnotes.ico")

    def _on_overlay_loaded(self) -> None:
        with self._loaded_lock:
            self._overlay_loaded = True
        hwnd = get_window_hwnd(self.overlay_window, OVERLAY_TITLE)
        if hwnd:
            set_window_icon(hwnd, self.data_dir / "meetnotes.ico")
        settings = self.db.get_settings()
        self.reposition_overlay(settings.overlay_position)
        self.apply_overlay_stealth(settings.overlay_stealth)
        self.emit_event({"type": "overlay_state", "visible": self._overlay_visible, "stealth": self._stealth_active})

    def _tray_toggle_recording(self, _icon: pystray.Icon, _item: pystray.MenuItem) -> None:
        try:
            state = self.session.get_state()
            if state == SessionState.IDLE:
                self.session.start_meeting()
            elif state in (SessionState.RECORDING, SessionState.PAUSED):
                self.session.stop_meeting()
        except Exception as exc:
            self.emit_event({"type": "meeting_error", "message": str(exc)})

    def _start_tray(self) -> None:
        settings = self.db.get_settings()
        menu = pystray.Menu(
            pystray.MenuItem("Show MeetNotes", lambda _i, _m: self.show_main_window(), default=True),
            pystray.MenuItem("Toggle Overlay", lambda _i, _m: self.toggle_overlay()),
            pystray.MenuItem("Start / Stop Recording", self._tray_toggle_recording),
            pystray.MenuItem(
                f"Add Bookmark ({settings.bookmark_hotkey})",
                lambda _i, _m: self._on_global_bookmark_hotkey(),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _i, _m: self.quit()),
        )
        self._tray = pystray.Icon("MeetNotes", generate_icon_image(64), "MeetNotes", menu)
        threading.Thread(target=self._tray.run, name="meetnotes-tray", daemon=True).start()

    def _on_webview_ready(self) -> None:
        settings = self.db.get_settings()
        self._hotkey.start(settings.bookmark_hotkey)
        self._start_tray()

    def quit(self) -> None:
        self._quitting = True
        self._shutdown_services()
        for win in (self.overlay_window, self.main_window):
            if win is not None:
                self._safe_destroy(win)

    def run(self) -> None:
        set_app_user_model_id("DSeahYS.MeetNotes.App")
        icon_path = ensure_app_icon(self.data_dir / "meetnotes.ico")
        settings = self.db.get_settings()
        ox, oy = _overlay_coords(settings.overlay_position)
        index_url = str((self.ui_dir / "index.html").resolve())
        overlay_url = str((self.ui_dir / "overlay.html").resolve())

        self.main_window = webview.create_window(
            title=MAIN_TITLE,
            url=index_url,
            js_api=self.api,
            width=1240,
            height=800,
            min_size=(960, 640),
            background_color="#141416",
            text_select=True,
            hidden=bool(settings.start_hidden),
        )
        self.main_window.events.closing += self._on_main_closing
        self.main_window.events.loaded += self._on_main_loaded

        self.overlay_window = webview.create_window(
            title=OVERLAY_TITLE,
            url=overlay_url,
            js_api=self.api,
            width=OVERLAY_WIDTH,
            height=OVERLAY_HEIGHT_COLLAPSED,
            min_size=(400, OVERLAY_HEIGHT_COLLAPSED),
            x=ox,
            y=oy,
            frameless=True,
            on_top=True,
            easy_drag=False,
            resizable=False,
            background_color="#141416",
            text_select=True,
            hidden=not bool(settings.overlay_enabled),
        )
        self.overlay_window.events.closing += self._on_overlay_closing
        self.overlay_window.events.loaded += self._on_overlay_loaded

        webview.start(self._on_webview_ready, gui="edgechromium", debug=False, icon=str(icon_path))


def main() -> None:
    project_root = Path(__file__).resolve().parent.parent
    mutex = SingleInstanceMutex()
    if not mutex.acquire():
        return
    app = DesktopApp(project_root)
    try:
        app.run()
    finally:
        mutex.release()


if __name__ == "__main__":
    main()
