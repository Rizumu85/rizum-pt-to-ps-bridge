"""Painter dock registration for Rizum PT-to-PS Bridge."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from .exporter import (
    ExportCancelled,
    default_output_dir,
    export_root,
    planned_psd_files,
    session_dir,
    write_build_bundles,
)
from . import painter_look, photoshop_documents
from .edge_smoothing import DEFAULT_STRENGTH
from .localization import text
from .photoshop_automation import find_photoshop_executable, write_photoshop_launcher
from .photoshop_job import PhotoshopJob
from .ui_kit import (
    IconActionButton,
    PAINTER_DIALOG_STYLE,
    SETTINGS_APP,
    SETTINGS_ORG,
    apply_theme,
    build_compact_dock_stylesheet,
    call_or_attr,
    default_theme,
    install_compact_tooltip,
    make_icon_button,
    optional_int,
    to_bool,
)
from .ui_dialogs import (
    show_modal_message,
    CompactProgressDialog,
)
from .settings_ui import (
    SettingsDialog,
    dilation_value,
)
from .export_ui import (
    ExportDialog,
)


LAST_EXPORT_FILENAME = "_last_export.json"
_ACTIVE_PANEL = None

BRIDGE_DOCK_BG = "#2b2b2b"
BRIDGE_DOCK_MIN_WIDTH = 210
BRIDGE_DOCK_DEFAULT_WIDTH = 290


BRIDGE_DIALOG_STYLESHEET = """
QDialog {
    background: #1b1b1b;
    color: #e0e0e0;
}
QWidget#RizumSettingsBody,
QWidget#RizumSettingsRow,
QWidget#RizumSettingsFooter,
QWidget#RizumSettingsFooterRow,
QWidget#RizumSettingsTexts {
    background: transparent;
    border: 0;
}
QFrame#RizumSettingsRow {
    background: transparent;
    border: 0;
    border-radius: 6px;
}
QFrame#RizumSettingsRow:hover {
    background: #2b2b2b;
    border: 0;
}
QFrame#RizumSettingsMockSelect {
    background: #222222;
    border: 1px solid transparent;
    border-radius: 6px;
}
QLineEdit#RizumSettingsPathInput {
    color: #9e9e9e;
    background: transparent;
    border: 0;
    padding: 0;
    selection-background-color: #343434;
    selection-color: #e0e0e0;
}
QLineEdit#RizumSettingsPathInput:hover,
QLineEdit#RizumSettingsPathInput:focus {
    color: #e0e0e0;
    background: transparent;
    border: 0;
}
"""


def _apply_bridge_dock_surface(widget):
    """Apply shared dock styling without replacing Painter's unique dock objectName."""
    from PySide6 import QtGui

    compact_stylesheet = build_compact_dock_stylesheet().replace(
        "QWidget#RizumCompactDockSurface",
        "QWidget#RizumPtToPsBridgePanel",
    )
    widget.setStyleSheet(
        widget.styleSheet()
        + compact_stylesheet
        + f"""
QWidget#RizumPtToPsBridgePanel {{
    background: {BRIDGE_DOCK_BG};
    border: 0;
}}
QWidget#RizumPtToPsBridgePanel QLabel#RizumDimLabel {{
    background: transparent;
    border: 0;
    color: #9e9e9e;
    font-size: 12px;
}}
"""
    )
    palette = widget.palette()
    panel_color = QtGui.QColor(BRIDGE_DOCK_BG)
    palette.setColor(QtGui.QPalette.ColorRole.Window, panel_color)
    palette.setColor(QtGui.QPalette.ColorRole.Base, panel_color)
    widget.setPalette(palette)
    widget.setAutoFillBackground(True)


def _make_bridge_dock_toolbar(QtCore, QtWidgets):
    """Create the responsive primary-action strip used by the live dock."""
    toolbar = QtWidgets.QWidget()
    toolbar.setObjectName("RizumBridgeDockToolbar")
    toolbar.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
    toolbar.setStyleSheet(
        "QWidget#RizumBridgeDockToolbar { background: transparent; border: 0; }"
    )
    layout = QtWidgets.QHBoxLayout(toolbar)

    theme = PAINTER_DIALOG_STYLE
    export_button = IconActionButton(
        text("export"),
        "action-export.svg",
        theme["accent"],
        theme["accent_hover"],
        theme["accent_pressed"],
        theme["accent_text"],
        default_theme.radius_small,
    )
    export_button.setObjectName("RizumBridgeDockExport")
    export_button.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Fixed,
    )

    # Bridge is a primary workflow next to Export, so it gets a label rather
    # than an unlabelled glyph; desktop_bridge.DesktopBridgeController owns
    # its enabled state and tooltip.
    bridge_button = IconActionButton(
        text("bridge"),
        "action-bridge.svg",
        theme["control"],
        theme["control_hover"],
        theme["control_pressed"],
        theme["text"],
        default_theme.radius_small,
    )
    bridge_button.setObjectName("RizumBridgeDockBridge")
    bridge_button.setSizePolicy(
        QtWidgets.QSizePolicy.Policy.Expanding,
        QtWidgets.QSizePolicy.Policy.Fixed,
    )
    bridge_button.setAttribute(
        QtCore.Qt.WidgetAttribute.WA_AlwaysShowToolTips,
        True,
    )
    # The dock's compact tooltip, as the Settings button has; Qt's native one
    # ignored the panel's style. The controller only changes its text.
    install_compact_tooltip(bridge_button, text("bridge_tooltip"))

    settings_button = make_icon_button("settings.svg", text("settings"))
    settings_button.setObjectName("RizumBridgeDockSettings")

    layout.addWidget(export_button, 1)
    layout.addWidget(bridge_button, 1)
    layout.addWidget(settings_button)

    def set_ui_scale(scale):
        scale = max(0.75, min(2.0, float(scale)))

        def metric(value, minimum):
            return max(minimum, int(round(value * scale)))

        margin = metric(12, 9)
        spacing = metric(6, 5)
        control_height = metric(28, 21)
        icon_frame = metric(22, 17)
        icon_size = metric(16, 12)
        # Painter's dock title already leaves room under its caption, so the
        # strip adds almost none above the buttons: the caption-to-button gap
        # then matches the gap under the buttons, in the shortest dock that
        # still reads as evenly spaced.
        top = metric(2, 2)
        bottom = metric(10, 8)

        layout.setContentsMargins(margin, top, margin, bottom)
        layout.setSpacing(spacing)
        for button in (export_button, bridge_button):
            button.setCompactHeight(control_height)
            # A translated caption can be wider than the English design
            # width; the dock's minimum width follows these buttons.
            button.setMinimumWidth(max(metric(80, 64), button.sizeHint().width()))
        if hasattr(bridge_button, "setCompactTooltipScale"):
            bridge_button.setCompactTooltipScale(scale)
        for button in (settings_button,):
            button.setStyleSheet(
                f"QPushButton#{button.objectName()} {{"
                f" min-width: {icon_frame}px; max-width: {icon_frame}px;"
                f" min-height: {icon_frame}px; max-height: {icon_frame}px;"
                " padding: 0; margin: 0; border: 0; background: transparent; }"
            )
            button.setFixedSize(icon_frame, icon_frame)
            button.setPaintedIconSize(icon_size)
            if hasattr(button, "setCompactTooltipScale"):
                button.setCompactTooltipScale(scale)

        toolbar.setFixedHeight(top + control_height + bottom)
        toolbar.setMinimumWidth(
            margin * 2
            + export_button.minimumWidth()
            + bridge_button.minimumWidth()
            + icon_frame
            + spacing * 2
        )
        toolbar.updateGeometry()

    toolbar.setUiScale = set_ui_scale
    toolbar.actionButtons = lambda: (
        export_button,
        bridge_button,
        settings_button,
    )
    return toolbar

SETTINGS_CONFIRMED_KEY = "settings_confirmed"


class BridgePanel:
    """Painter dock panel for the PT Bridge workflow."""

    def __init__(self):
        from PySide6 import QtCore, QtGui, QtWidgets

        self.QtCore = QtCore
        self.QtGui = QtGui
        self.QtWidgets = QtWidgets
        self._closing = False
        self._build_job = None
        self._dock = None
        self.user_settings = self._load_user_settings()
        self.widget = QtWidgets.QWidget()
        self.widget.setObjectName("RizumPtToPsBridgePanel")
        self.widget.setWindowTitle(text("dock_title"))
        apply_theme(self.widget, mode="overlay")
        _apply_bridge_dock_surface(self.widget)
        self.widget.setStyleSheet(self.widget.styleSheet() + BRIDGE_DIALOG_STYLESHEET)

        outer_layout = QtWidgets.QVBoxLayout(self.widget)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        dock_actions = _make_bridge_dock_toolbar(QtCore, QtWidgets)
        self._dock_toolbar = dock_actions
        self.dock_export_button, self.dock_bridge_button, self.dock_settings_button = (
            dock_actions.actionButtons()
        )
        self.dock_export_button.clicked.connect(self.open_export_dialog)
        self.dock_settings_button.clicked.connect(self.open_settings_dialog)
        outer_layout.addWidget(
            dock_actions,
            0,
            QtCore.Qt.AlignmentFlag.AlignTop,
        )
        outer_layout.addStretch(1)

        class _DockScaleFilter(QtCore.QObject):
            def eventFilter(filter_self, watched, event):
                del filter_self, watched
                if event.type() in (
                    QtCore.QEvent.Type.FontChange,
                    QtCore.QEvent.Type.ApplicationFontChange,
                ) and not self._closing:
                    QtCore.QTimer.singleShot(0, self._apply_dock_ui_scale)
                return False

        self._dock_scale_filter = _DockScaleFilter(self.widget)
        self.widget.installEventFilter(self._dock_scale_filter)
        # Owned, and stopped in close(): a closure queued with singleShot held
        # Painter's dock past the plugin's close, which crashes Painter's exit
        # (UI kit, docs/integration.md, "Painter's Widgets And Painter's Exit").
        self._floating_size = None
        self._floating_resize_timer = QtCore.QTimer(self.widget)
        self._floating_resize_timer.setSingleShot(True)
        self._floating_resize_timer.setInterval(0)
        self._floating_resize_timer.timeout.connect(self._resize_dock_again)
        self._apply_dock_ui_scale()

    def attach_dock(self, dock):
        """Follow the dock Painter made for the panel until close()."""
        self._dock = dock
        dock.topLevelChanged.connect(self._dock_floating_changed)
        self._resize_floating_dock()

    def close(self):
        """Stop owned Qt helpers before Painter removes the dock."""
        self._closing = True
        self.widget.removeEventFilter(self._dock_scale_filter)
        self._floating_resize_timer.stop()
        if self._dock is not None:
            # The dock is Painter's: nothing of the panel may stay connected
            # to it or hold it once the plugin is closed.
            self._dock.topLevelChanged.disconnect(self._dock_floating_changed)
            self._dock = None
        if self._build_job is not None:
            self._build_job.stop()
            self._build_job = None

    def _current_ui_scale(self):
        app = self.QtWidgets.QApplication.instance()
        value = app.property("rizumUiFontScale") if app is not None else 1.0
        try:
            return max(0.75, min(2.0, float(value or 1.0)))
        except (TypeError, ValueError):
            return 1.0

    def _apply_dock_ui_scale(self):
        if self._closing:
            return
        scale = self._current_ui_scale()
        self._dock_toolbar.setUiScale(scale)
        minimum_width = max(
            int(round(BRIDGE_DOCK_MIN_WIDTH * scale)),
            self._dock_toolbar.minimumWidth(),
        )
        self.widget.setMinimumSize(minimum_width, self._dock_toolbar.height())
        self.widget.updateGeometry()
        self._resize_floating_dock()

    def _dock_floating_changed(self, floating):
        if floating:
            self._resize_floating_dock()

    def _resize_floating_dock(self):
        dock = self._dock
        if dock is None:
            return
        minimum_width = self.widget.minimumWidth()
        dock.setMinimumWidth(minimum_width)
        if not dock.isFloating():
            return
        default_width = max(
            minimum_width,
            int(round(BRIDGE_DOCK_DEFAULT_WIDTH * self._current_ui_scale())),
        )
        self._floating_size = (default_width, dock.sizeHint().height())
        dock.resize(*self._floating_size)
        self.widget.resize(default_width, self._dock_toolbar.height())
        self._floating_resize_timer.start()

    def _resize_dock_again(self):
        self._dock.resize(*self._floating_size)

    def _project_is_open(self):
        try:
            import substance_painter.project

            return call_or_attr(substance_painter.project, "is_open", False)
        except Exception:
            return False

    def _project_is_ready(self):
        try:
            import substance_painter.project

            return (
                call_or_attr(substance_painter.project, "is_open", False)
                and call_or_attr(substance_painter.project, "is_in_edition_state", False)
            )
        except Exception:
            return False

    def active_target_key(self):
        import substance_painter.textureset

        stack = call_or_attr(substance_painter.textureset, "get_active_stack")
        texture_set = call_or_attr(stack, "material")
        return (texture_set.name, call_or_attr(stack, "name") or "")

    def open_settings_dialog(self):
        dialog = SettingsDialog(self)
        dialog.open()

    def confirm_settings_once(self):
        # The user asked that a new user go through Settings before the first
        # Export or Bridge, so the defaults are their own choice. Not when
        # Painter starts: the plugin stays quiet until it is asked for.
        store = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        if to_bool(store.value(SETTINGS_CONFIRMED_KEY, False)):
            return
        # Someone who used the plugin before has stored settings already.
        first_use = not store.allKeys()
        store.setValue(SETTINGS_CONFIRMED_KEY, True)
        if first_use:
            SettingsDialog(self, first_use=True).open()

    def _load_user_settings(self):
        store = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        bit_depth = optional_int(store.value("bit_depth", None))
        blend_modes = store.value("blend_modes", painter_look.DEFAULT_BLEND_MODES)
        if blend_modes not in (painter_look.MATCH_PAINTER, painter_look.KEEP_BLEND_MODES):
            blend_modes = painter_look.DEFAULT_BLEND_MODES
        return {
            "photoshop_path": store.value("photoshop_path", "", str) or "",
            "infinite_padding": to_bool(store.value("infinite_padding", False)),
            "dilation": dilation_value(store.value("dilation", None)),
            "export_uv_map": to_bool(store.value("export_uv_map", False)),
            "apply_layer_masks": to_bool(store.value("apply_layer_masks", False)),
            "file_format": "tif" if store.value("file_format", "psd") == "tif" else "psd",
            "bit_depth": bit_depth,
            "edge_smoothing": _smoothing_strength(store.value("edge_smoothing", None)),
            "psd_size": optional_int(store.value("psd_size", None)),
            "render_scale": _render_scale(store.value("render_scale", 1)),
            "blend_modes": blend_modes,
        }

    def save_user_settings(self, values):
        store = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        store.setValue("photoshop_path", values.get("photoshop_path") or "")
        store.setValue("infinite_padding", bool(values.get("infinite_padding")))
        store.setValue("dilation", dilation_value(values.get("dilation")))
        store.setValue("export_uv_map", bool(values.get("export_uv_map")))
        store.setValue("apply_layer_masks", bool(values.get("apply_layer_masks")))
        store.setValue("file_format", "tif" if values.get("file_format") == "tif" else "psd")
        store.setValue("edge_smoothing", _smoothing_strength(values.get("edge_smoothing")))
        if values.get("psd_size"):
            store.setValue("psd_size", int(values["psd_size"]))
        else:
            store.remove("psd_size")
        store.setValue("render_scale", _render_scale(values.get("render_scale")))
        # Was neither stored nor loaded: the Settings choice had no effect
        # and showed the default again on the next open.
        store.setValue("blend_modes", values.get("blend_modes") or painter_look.DEFAULT_BLEND_MODES)
        bit_depth = values.get("bit_depth")
        if bit_depth:
            store.setValue("bit_depth", int(bit_depth))
        else:
            store.remove("bit_depth")
        store.sync()
        self.user_settings = self._load_user_settings()

    def open_export_dialog(self):
        self.confirm_settings_once()
        dialog = ExportDialog(self)
        dialog.open()

    def _run_export_selections(self, label, selections, overrides=None, confirm_replace=None):
        if not self._project_is_open():
            return {"ok": False, "message": text("export_needs_project")}
        if not self._project_is_ready():
            return {"ok": False, "message": text("project_not_ready")}
        if not selections:
            return {"ok": False, "message": text("export_nothing_selected")}

        # Photoshop still reads this project's bundles and receipts after launch.
        if self._build_job is not None:
            return {"ok": False, "message": text("bridge_busy_photoshop")}
        base_settings = self._base_export_settings(overrides)
        output_dir = default_output_dir(base_settings)
        # The PSDs are the deliverable and go where Painter exports textures;
        # everything else stays in the working folder beside them.
        base_settings.setdefault("psd_dir", str(export_root()))
        selection_settings = [
            {
                **base_settings,
                "texture_sets": [target["texture_set"]],
                "stacks": [target["stack"]],
                "channels": list(selected_channels),
            }
            for target, selected_channels in selections
        ]
        if confirm_replace is not None:
            # Asked before anything renders, from the names the request
            # previews already give. Asked after the render, declining threw
            # the render away and left its working folder of PNGs in the
            # user's export folder, which only a finished build removes.
            try:
                planned = {}
                for settings in selection_settings:
                    for path in planned_psd_files(output_dir, settings):
                        # A packed preset can give two separate channel documents one filename.
                        if path in planned:
                            raise ValueError(f"Multiple export targets resolve to {path.name}")
                        planned[path] = None
                existing = [path.name for path in planned if path.is_file()]
            except Exception as exc:  # noqa: BLE001 - show host errors to the user.
                return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
            if existing and not confirm_replace(existing):
                return {"ok": False, "declined": True}
        all_paths = []
        texture_sets = []
        stacks = []
        channels = []

        self._set_action_buttons_enabled(False)
        progress = self._create_export_progress()
        # Each texture set renders, then matches Painter's look when asked to.
        steps_each = 2 if painter_look.matches_painter(base_settings) else 1

        try:
            for order, settings in enumerate(selection_settings):
                texture_set = settings["texture_sets"][0]
                texture_sets.append(texture_set)
                stacks.extend(settings["stacks"])
                channels.extend(settings["channels"])
                all_paths.extend(
                    write_build_bundles(
                        output_dir,
                        settings=settings,
                        progress_callback=lambda event, order=order, texture_set=texture_set: self._update_export_progress(
                            progress,
                            event,
                            first_step=order * steps_each + 1,
                            step_total=len(selections) * steps_each,
                            target=texture_set if len(selections) > 1 else "",
                        ),
                    )
                )
        except ExportCancelled:
            return {"ok": False, "message": text("export_cancelled")}
        except Exception as exc:  # noqa: BLE001 - show host errors to the user.
            return {"ok": False, "message": f"{type(exc).__name__}: {exc}"}
        finally:
            progress.close()
            self._set_action_buttons_enabled(True)

        combined_settings = {
            **base_settings,
            "texture_sets": sorted(set(texture_sets)),
            "stacks": _unique_preserving_order(stacks),
            "channels": sorted(set(channels)),
        }
        output_dir = Path(output_dir)
        export_list = self._write_last_export_list(
            label,
            all_paths,
            output_dir,
            combined_settings,
        )
        return {
            "ok": True,
            "message": text("export_done", count=len(all_paths)),
            "count": len(all_paths),
            "output_dir": output_dir,
            "export_list": export_list,
            "paths": list(all_paths),
        }

    def photoshop_executable(self):
        return find_photoshop_executable(self.user_settings.get("photoshop_path") or "")

    def launch_photoshop(self, launcher_path):
        """Start Photoshop on a script."""
        executable = self.photoshop_executable()
        if executable is None:
            return False, text("photoshop_not_found")

        # Passing JSX to Photoshop is the host-supported zero-click path used
        # by the released exporter; UXP panels are lazy and cannot receive a
        # reliable external launch event when they have never been opened.
        # Photoshop must not inherit Painter's handles: QProcess.startDetached
        # let it keep the open .spp, so Painter could not rename the project
        # for its incremental save and crashed. close_fds starts it with none.
        try:
            subprocess.Popen(
                [str(executable), str(Path(launcher_path).resolve())],
                close_fds=True,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except OSError as exc:
            return False, text(
                "photoshop_launch_failed",
                executable=executable,
                error=exc,
            )
        return True, ""

    def start_photoshop_build(self, export_list):
        """Launch the PSD build and watch it until Photoshop reports back."""
        # Outside the working folder, which the build removes when it succeeds.
        receipts = session_dir() / "photoshop_build"
        # Read now, for the same reason: the requests are gone by then.
        exported = photoshop_documents.exported_documents(export_list)
        launch = write_photoshop_launcher(export_list, receipts)
        launched, message = self.launch_photoshop(launch.launcher_path)
        if not launched:
            return False, message
        # Photoshop shows its own build progress and error summary, so Painter
        # stays quiet on success and only speaks up when the script never ran.
        self._build_job = PhotoshopJob(
            self.QtCore,
            self.widget,
            launch,
            on_progress=lambda _progress: None,
            on_done=lambda result: self._photoshop_build_finished(launch, exported, result),
            on_failed=self._photoshop_build_failed,
        )
        self._build_job.start()
        return True, ""

    def _photoshop_build_finished(self, launch, exported=(), result=None):
        self._build_job = None
        for receipt in (launch.progress_path, launch.result_path):
            receipt.unlink(missing_ok=True)
        self._link_built_psds(exported, result)

    def _link_built_psds(self, exported, result):
        # The user asked that a PSD Export builds be the one Bridge opens for
        # its texture set, without connecting it by hand first. Only PSDs
        # Photoshop reports as saved are linked. DocumentMemory keeps its
        # rule: the first PSD of a texture set serves all its channels, and a
        # different one exported for a channel belongs to that channel alone.
        built = set((result or {}).get("built") or []) if isinstance(result, dict) else set()
        linked = [entry for entry in exported if entry[-1] in built]
        if not linked:
            return
        store = self._document_store()
        memory = photoshop_documents.DocumentMemory(
            store.value(photoshop_documents.SETTINGS_KEY, "", str) or ""
        )
        for entry in linked:
            memory.remember(*entry)
        store.setValue(photoshop_documents.SETTINGS_KEY, memory.dumps())
        store.sync()

    def _document_store(self):
        return self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)

    def _photoshop_build_failed(self, message):
        self._build_job = None
        if not self._closing:
            show_modal_message(self.QtWidgets, self.widget, text("photoshop_build"), message)

    def _base_export_settings(self, overrides=None):
        settings = {
            "normal_map_format": "OpenGL",
            "infinite_padding": bool(self.user_settings.get("infinite_padding")),
            "dilation": dilation_value(self.user_settings.get("dilation")),
            "keep_alpha": True,
            "export_uv_map": bool(self.user_settings.get("export_uv_map")),
            "apply_layer_masks": bool(self.user_settings.get("apply_layer_masks")),
            "file_format": self.user_settings.get("file_format", "psd"),
            # These were read from Settings only by Bridge transfers; exports
            # silently used their defaults.
            "edge_smoothing": self.user_settings.get("edge_smoothing"),
            "psd_size": self.user_settings.get("psd_size"),
            "render_scale": self.user_settings.get("render_scale", 1),
            "blend_modes": self.user_settings.get("blend_modes", painter_look.DEFAULT_BLEND_MODES),
            # The Export dialog's size choices apply to this export only.
            **(overrides or {}),
        }
        bit_depth = self.user_settings.get("bit_depth")
        if bit_depth:
            settings["bit_depth"] = int(bit_depth)
        return settings

    def _write_last_export_list(self, label, paths, output_dir, settings):
        list_path = output_dir / LAST_EXPORT_FILENAME
        payload = {
            "schema_version": 1,
            "request_type": "build_list",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "label": label,
            "output_dir": str(output_dir),
            "settings": {
                "texture_sets": settings.get("texture_sets"),
                "stacks": settings.get("stacks"),
                "channels": settings.get("channels"),
                "export_uv_map": bool(settings.get("export_uv_map")),
                "apply_layer_masks": bool(settings.get("apply_layer_masks")),
            },
            "build_requests": [
                {
                    "path": str(path),
                    "relative_path": str(path.relative_to(output_dir))
                    if path.is_relative_to(output_dir)
                    else str(path),
                }
                for path in paths
            ],
        }
        list_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return list_path

    def _set_action_buttons_enabled(self, enabled):
        self.dock_export_button.setEnabled(enabled)
        self.dock_settings_button.setEnabled(enabled)

    def _create_export_progress(self):
        progress = CompactProgressDialog(self, text("export"), text("exporting"))
        progress.show()
        self.QtWidgets.QApplication.processEvents()
        return progress

    def _update_export_progress(self, progress, event, first_step=1, step_total=1, target=""):
        stage = event.get("stage")
        if stage == "heartbeat":
            # Painter host exports must stay on its UI thread. Geometry work
            # therefore yields cooperatively so returning to Painter still
            # repaints the dialog and lets Cancel or the title-bar X respond.
            progress.dialog.repaint()
            self.QtWidgets.QApplication.processEvents()
            return not progress.wasCanceled()

        if stage in ("render", "match"):
            step = first_step + (stage == "match")
            progress.setHeading(
                text(f"progress_stage_{stage}"),
                text("progress_step", step=step, total=step_total) if step_total > 1 else "",
            )
        total = int(event.get("total") or 0)
        value = int(event.get("value") or 0)
        if total > 0:
            progress.setRange(0, total)
            progress.setValue(max(0, min(value, total)))
        else:
            progress.setRange(0, 0)
        # The exporter names the PSD when a texture set has several; across
        # texture sets the dialog adds which one it is on.
        context = event.get("context") or (target if stage == "render" else "")
        message = " \u00b7 ".join(part for part in (context, event.get("detail")) if part)
        if message:
            progress.setLabelText(message)
        progress.dialog.repaint()
        self.QtWidgets.QApplication.processEvents()
        return not progress.wasCanceled()

def _render_scale(value):
    scale = optional_int(value) or 1
    return scale if scale in (1, 2, 4) else 1


def _smoothing_strength(value):
    strength = optional_int(value)
    return DEFAULT_STRENGTH if strength is None else max(0, min(100, strength))


def _unique_preserving_order(values):
    seen = set()
    unique = []
    for value in values:
        marker = "" if value is None else value
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(value)
    return unique


def register():
    """Register Painter UI elements and return handles for cleanup."""
    import substance_painter as sp
    from PySide6 import QtWidgets

    global _ACTIVE_PANEL
    panel = BridgePanel()
    _ACTIVE_PANEL = panel
    dock = sp.ui.add_dock_widget(panel.widget)
    dock.setObjectName("RizumPtToPsBridgeDock")
    dock.setWindowTitle(text("dock_title"))
    # Qt shares each change of the Painter window's height among the docks
    # that may grow, so a dock dragged to its smallest came back a little
    # taller after a restart. The strip has nothing to show in extra height:
    # a fixed vertical policy takes it out of that sharing. It is not a
    # maximum, the user can still drag the dock taller.
    policy = dock.sizePolicy()
    policy.setVerticalPolicy(QtWidgets.QSizePolicy.Policy.Fixed)
    dock.setSizePolicy(policy)
    dock.show()
    dock.raise_()
    panel.attach_dock(dock)
    sp.logging.info("Rizum PT-to-PS Painter plugin loaded")
    return [dock]


def unregister(handles):
    """Remove Painter UI elements registered by this plugin."""
    import substance_painter as sp

    global _ACTIVE_PANEL
    if _ACTIVE_PANEL is not None:
        _ACTIVE_PANEL.close()
        _ACTIVE_PANEL = None

    for handle in handles:
        sp.ui.delete_ui_element(handle)
    handles.clear()
    sp.logging.info("Rizum PT-to-PS Painter plugin unloaded")
