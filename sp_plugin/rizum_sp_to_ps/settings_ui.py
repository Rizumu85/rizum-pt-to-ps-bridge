"""Painter Settings dialog."""

from __future__ import annotations

from . import edge_smoothing, painter_look
from .localization import text
from .ui_dialogs import run_modal
from .ui_kit import (
    PLUGIN_VERSION,
    PAINTER_DIALOG_STYLE,
    PAINTER_SETTINGS_LAYOUT,
    PainterSettingsDialog,
    SecondaryActionButton,
    apply_theme,
    default_theme,
    make_combo_input,
    make_compact_stepper,
    make_icon_button,
    make_inset_separator,
    optional_int,
)


RENDER_SCALE_OPTIONS = [("1\u00d7", 1), ("2\u00d7", 2), ("4\u00d7", 4)]
BLEND_MODES_HINT_KEYS = {
    painter_look.MATCH_PAINTER: "blend_match_painter_hint",
    painter_look.KEEP_BLEND_MODES: "blend_keep_modes_hint",
}
DEFAULT_DILATION = 8


def dilation_value(value):
    # 0 is a dilation the stepper offers; only a missing value is the default.
    dilation = optional_int(value)
    return DEFAULT_DILATION if dilation is None else dilation


# Captions are looked up when a dialog is built, so option lists with text
# are functions rather than constants fixed at import.
def psd_size_options():
    # Written the way Painter lists texture set sizes, which users already read.
    return [(text("texture_set"), None)] + [
        (str(size), size) for size in (128, 256, 512, 1024, 2048, 4096, 8192)
    ]


def blend_modes_options():
    return [
        (text("blend_match_painter"), painter_look.MATCH_PAINTER),
        (text("blend_keep_modes"), painter_look.KEEP_BLEND_MODES),
    ]


def _settings_label(QtWidgets, text, object_name):
    label = QtWidgets.QLabel(text)
    label.setObjectName(object_name)
    return label


def _settings_section(QtWidgets, text, first=False):
    label = _settings_label(QtWidgets, text.upper(), "RizumSettingsSection")
    metric = (
        PAINTER_SETTINGS_LAYOUT.first_section_height
        if first
        else PAINTER_SETTINGS_LAYOUT.section_height
    )
    label._rizum_layout_metric = metric
    label.setFixedHeight(metric.design)
    return label


def _settings_frame_row(QtWidgets, height=40):
    row = QtWidgets.QFrame()
    row.setObjectName("RizumSettingsRow")
    row._rizum_base_height = height
    row.setFixedHeight(height)
    layout = QtWidgets.QHBoxLayout(row)
    layout.setContentsMargins(
        0,
        PAINTER_SETTINGS_LAYOUT.row_padding_y.design,
        0,
        PAINTER_SETTINGS_LAYOUT.row_padding_y.design,
    )
    layout.setSpacing(PAINTER_SETTINGS_LAYOUT.row_spacing)
    return row, layout


def _settings_text_block(QtWidgets, name, meta=""):
    widget = QtWidgets.QWidget()
    widget.setObjectName("RizumSettingsTexts")
    layout = QtWidgets.QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(2)
    layout.addWidget(_settings_label(QtWidgets, name, "RizumSettingsItemName"))
    if meta:
        layout.addWidget(_settings_label(QtWidgets, meta, "RizumSettingsItemMeta"))
    return widget


def _make_settings_toggle(QtCore, QtGui, QtWidgets, checked=False):
    class _SettingsToggle(QtWidgets.QAbstractButton):
        BASE_WIDTH = 36
        BASE_HEIGHT = 20
        MIN_HEIGHT = 15

        def __init__(self):
            super().__init__()
            self.setObjectName("RizumSettingsToggle")
            self.setCheckable(True)
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAutoFillBackground(False)
            self.setStyleSheet("background: transparent; border: 0;")
            self._compact_height = self.BASE_HEIGHT
            self._knob_margin = 3.0
            self._knob_size = 14.0
            self._offset = 0.0
            self._animation = None
            self.toggled.connect(self._animate_to_state)
            self.setCompactHeight(self.BASE_HEIGHT)
            self.setChecked(bool(checked))

        def _knob_travel(self):
            return max(
                0.0,
                float(self.width()) - self._knob_size - self._knob_margin * 2,
            )

        def setCompactHeight(self, height):
            if self._animation is not None:
                self._animation.stop()
                self._animation = None
            self._compact_height = max(self.MIN_HEIGHT, int(round(height)))
            scale = self._compact_height / float(self.BASE_HEIGHT)
            self._knob_margin = 3.0 * scale
            self._knob_size = 14.0 * scale
            self.setFixedSize(
                max(27, int(round(self.BASE_WIDTH * scale))),
                self._compact_height,
            )
            self._offset = self._knob_travel() if self.isChecked() else 0.0
            self.updateGeometry()
            self.update()

        def getOffset(self):
            return self._offset

        def setOffset(self, value):
            self._offset = float(value)
            self.update()

        offset = QtCore.Property(float, getOffset, setOffset)

        def _animate_to_state(self, enabled):
            if self._animation is not None:
                self._animation.stop()
            animation = QtCore.QPropertyAnimation(self, b"offset", self)
            animation.setDuration(180)
            animation.setStartValue(self._offset)
            animation.setEndValue(self._knob_travel() if enabled else 0.0)
            animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            self._animation = animation
            animation.start()

        def paintEvent(self, event):
            del event
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            track = QtCore.QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(
                QtGui.QColor(PAINTER_DIALOG_STYLE["accent"])
                if self.isChecked()
                else QtGui.QColor(PAINTER_DIALOG_STYLE["control"])
            )
            painter.drawRoundedRect(track, track.height() / 2.0, track.height() / 2.0)
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["muted"]))
            painter.drawEllipse(
                QtCore.QRectF(
                    self._knob_margin + self._offset,
                    self._knob_margin,
                    self._knob_size,
                    self._knob_size,
                )
            )
            painter.end()

    return _SettingsToggle()


def _make_settings_slider(QtCore, QtGui, QtWidgets):
    """A thin track with a round knob, drawn like the dialog's other controls.

    Qt style sheets cannot round a slider's handle reliably, so it is painted.
    """

    class _SettingsSlider(QtWidgets.QSlider):
        def __init__(self):
            super().__init__(QtCore.Qt.Orientation.Horizontal)
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        def _knob(self):
            return max(8.0, self.height() * 0.6)

        def _centre_x(self):
            span = max(1, self.maximum() - self.minimum())
            knob = self._knob()
            travel = self.width() - knob
            return knob / 2 + travel * (self.value() - self.minimum()) / span

        def _value_at(self, x):
            knob = self._knob()
            travel = max(1.0, self.width() - knob)
            fraction = max(0.0, min(1.0, (x - knob / 2) / travel))
            return round(self.minimum() + fraction * (self.maximum() - self.minimum()))

        def mousePressEvent(self, event):
            if event.button() != QtCore.Qt.MouseButton.LeftButton:
                return super().mousePressEvent(event)
            # A click moves the knob to the pointer and starts a drag there.
            self.setSliderDown(True)
            self.setValue(self._value_at(event.position().x()))
            event.accept()

        def mouseMoveEvent(self, event):
            if self.isSliderDown():
                self.setValue(self._value_at(event.position().x()))
                event.accept()

        def mouseReleaseEvent(self, event):
            if self.isSliderDown():
                self.setSliderDown(False)
                event.accept()

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            knob = self._knob()
            track = max(2.0, knob / 3)
            centre_y = self.height() / 2
            track_rect = QtCore.QRectF(knob / 2, centre_y - track / 2, self.width() - knob, track)
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["control"]))
            painter.drawRoundedRect(track_rect, track / 2, track / 2)
            x = self._centre_x()
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["accent"]))
            filled = QtCore.QRectF(track_rect.left(), track_rect.top(), x - track_rect.left(), track)
            painter.drawRoundedRect(filled, track / 2, track / 2)
            hovered = self.underMouse() or self.isSliderDown()
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["accent_hover" if hovered else "accent"]))
            painter.drawEllipse(QtCore.QPointF(x, centre_y), knob / 2, knob / 2)
            painter.end()

        def enterEvent(self, event):
            self.update()
            super().enterEvent(event)

        def leaveEvent(self, event):
            self.update()
            super().leaveEvent(event)

    return _SettingsSlider()


def _make_smoothing_preview(QtCore, QtGui, QtWidgets):
    """A magnified aliased sample that shows the chosen smoothing live.

    The user asked that this setting explain itself: at 0 the sample shows the
    jagged pixels Painter exports, and dragging the slider runs the export's
    own smoothing pass on it, so the preview is exactly what the PSD gets.
    """

    class _SmoothingPreview(QtWidgets.QWidget):
        SOURCE_WIDTH = 76
        SOURCE_HEIGHT = 18

        def __init__(self):
            super().__init__()
            self.setObjectName("RizumSettingsSmoothingPreview")
            self._source = self._draw_source()
            self._shown = self._source
            self._failed = False
            self.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Expanding,
                QtWidgets.QSizePolicy.Policy.Fixed,
            )

        def _draw_source(self):
            image = QtGui.QImage(
                self.SOURCE_WIDTH,
                self.SOURCE_HEIGHT,
                QtGui.QImage.Format.Format_RGBA8888,
            )
            image.fill(QtGui.QColor(0, 0, 0, 0))
            painter = QtGui.QPainter(image)
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            # A shallow curve, a steep edge and a one-pixel stroke: the edges
            # texture exports alias most.
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["text"]))
            painter.drawEllipse(QtCore.QPointF(20, 30), 26, 22)
            painter.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(44, 18),
                        QtCore.QPointF(52, 2),
                        QtCore.QPointF(56, 2),
                        QtCore.QPointF(50, 18),
                    ]
                )
            )
            painter.setPen(QtGui.QPen(QtGui.QColor(PAINTER_DIALOG_STYLE["text"]), 1))
            painter.drawLine(QtCore.QPointF(58, 16), QtCore.QPointF(74, 3))
            painter.end()
            return image

        def setStrength(self, strength):
            try:
                self._shown = edge_smoothing.smooth_image(self._source, strength)[0]
                self._failed = False
            except Exception:
                # A missing native library already stops exports with its own
                # error; the preview only falls back to the unsmoothed sample.
                self._shown = self._source
                self._failed = True
            self.update()

        def paintEvent(self, _event):
            painter = QtGui.QPainter(self)
            bounds = self.rect()
            radius = max(2, round(bounds.height() / 12))
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(PAINTER_DIALOG_STYLE["control"]))
            painter.drawRoundedRect(QtCore.QRectF(bounds), radius, radius)
            # Whole-number magnification keeps each source pixel square, so
            # the steps being smoothed stay readable.
            scale = max(
                1,
                min(
                    bounds.width() // self.SOURCE_WIDTH,
                    bounds.height() // self.SOURCE_HEIGHT,
                ),
            )
            width = self.SOURCE_WIDTH * scale
            height = self.SOURCE_HEIGHT * scale
            target = QtCore.QRect(
                bounds.x() + (bounds.width() - width) // 2,
                bounds.y() + (bounds.height() - height) // 2,
                width,
                height,
            )
            painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(target, self._shown)
            painter.end()

    return _SmoothingPreview()


def _make_settings_reveal_row(QtCore, QtWidgets, content, expanded_height):
    class _SettingsRevealRow(QtWidgets.QFrame):
        def __init__(self):
            super().__init__()
            self.setObjectName("RizumSettingsRevealRow")
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setAutoFillBackground(False)
            self.setStyleSheet("background: transparent; border: 0;")
            self._expanded_height = int(expanded_height)
            self._gap = PAINTER_SETTINGS_LAYOUT.body_spacing.design
            self._progress = 1.0
            self._gap_layout = None
            self._geometry_callback = None
            self._animation = None
            reveal_layout = QtWidgets.QVBoxLayout(self)
            reveal_layout.setContentsMargins(0, 0, 0, 0)
            reveal_layout.setSpacing(0)
            reveal_layout.addWidget(content)
            self.setFixedHeight(self._expanded_height)

        def setExpandedHeight(self, height):
            self._expanded_height = max(0, int(round(height)))
            self._sync_geometry()

        def expandedHeight(self):
            return self._expanded_height

        def setGapLayout(self, layout):
            self._gap_layout = layout
            self._sync_geometry()

        def setGap(self, gap):
            self._gap = max(0, int(round(gap)))
            self._sync_geometry()

        def setGeometryCallback(self, callback):
            self._geometry_callback = callback

        def _sync_geometry(self):
            progress = max(0.0, min(1.0, self._progress))
            self.setFixedHeight(round(self._expanded_height * progress))
            if self._gap_layout is not None:
                self._gap_layout.setSpacing(round(self._gap * progress))
            if self._geometry_callback is not None:
                self._geometry_callback(progress)

        def getRevealProgress(self):
            return self._progress

        def setRevealProgress(self, value):
            self._progress = float(value)
            self._sync_geometry()

        revealProgress = QtCore.Property(
            float,
            getRevealProgress,
            setRevealProgress,
        )

        def setExpanded(self, expanded, animate=True):
            target = 1.0 if expanded else 0.0
            self.setAttribute(
                QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                not expanded,
            )
            if self._animation is not None:
                self._animation.stop()
            if not animate:
                self.setRevealProgress(target)
                return
            animation = QtCore.QPropertyAnimation(self, b"revealProgress", self)
            animation.setDuration(
                max(100, round(180 * abs(target - self._progress)))
            )
            animation.setStartValue(self._progress)
            animation.setEndValue(target)
            animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            self._animation = animation
            animation.start()

    return _SettingsRevealRow()


class SettingsDialog:
    """Global Painter-side bridge settings."""

    def __init__(self, panel, first_use=False):
        self.panel = panel
        self.QtCore = panel.QtCore
        self.QtGui = panel.QtGui
        self.QtWidgets = panel.QtWidgets

        self.dialog = PainterSettingsDialog(panel.widget)
        self.dialog.setObjectName("RizumSettingsDialog")
        self.dialog.setWindowTitle(text("settings"))
        self.dialog.setModal(True)
        self.dialog.setSizePolicy(
            self.QtWidgets.QSizePolicy.Policy.Fixed,
            self.QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._settings_sections = []
        self._settings_rows = []
        self._text_blocks = []
        self._base_height = None
        self._design_height = None
        self._loading_values = False

        surface_layout = self.dialog.settingsSurfaceLayout()

        body = self.QtWidgets.QWidget()
        body.setObjectName("RizumSettingsBody")
        body_layout = self.QtWidgets.QVBoxLayout(body)
        body_layout.setContentsMargins(
            PAINTER_SETTINGS_LAYOUT.body_margin_x.design,
            PAINTER_SETTINGS_LAYOUT.body_margin_top.design,
            PAINTER_SETTINGS_LAYOUT.body_margin_x.design,
            PAINTER_SETTINGS_LAYOUT.body_margin_bottom.design,
        )
        body_layout.setSpacing(PAINTER_SETTINGS_LAYOUT.body_spacing.design)
        self._settings_body = body
        self._body_layout = body_layout

        export_section = _settings_section(self.QtWidgets, text("export"), first=True)
        self._settings_sections.append(export_section)
        body_layout.addWidget(export_section)

        padding_stack = self.QtWidgets.QWidget()
        padding_stack.setObjectName("RizumSettingsPaddingStack")
        padding_stack_layout = self.QtWidgets.QVBoxLayout(padding_stack)
        padding_stack_layout.setContentsMargins(0, 0, 0, 0)
        padding_stack_layout.setSpacing(0)

        self.infinite_padding = _make_settings_toggle(self.QtCore, self.QtGui, self.QtWidgets)
        padding_row, padding_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(padding_row)
        # The switch toggles infinite padding; "Padding" alone read as turning
        # padding off. When it is off, the Dilation row below appears.
        self.padding_texts = self._make_text_block(text("infinite_padding"), text("on"))
        self.padding_meta = self.padding_texts._rizum_meta_label
        padding_layout.addWidget(self.padding_texts)
        padding_layout.addStretch(1)
        padding_layout.addWidget(self.infinite_padding)
        padding_stack_layout.addWidget(padding_row)

        dilation_row, dilation_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(dilation_row)
        dilation_layout.addWidget(self._make_text_block(text("dilation"), "px"))
        dilation_layout.addStretch(1)
        self.dilation_stepper = make_compact_stepper(DEFAULT_DILATION, minimum=0, maximum=999, step=1)
        dilation_layout.addWidget(self.dilation_stepper)
        self.dilation_reveal = _make_settings_reveal_row(
            self.QtCore,
            self.QtWidgets,
            dilation_row,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self.dilation_reveal.setGapLayout(padding_stack_layout)
        self.dilation_reveal.setGeometryCallback(self._sync_dialog_height)
        padding_stack_layout.addWidget(self.dilation_reveal)
        body_layout.addWidget(padding_stack)

        self.bit_depth = make_combo_input([
            (text("texture_set"), None),
            (text("bit_depth_8"), 8),
            (text("bit_depth_16"), 16),
        ])
        self.bit_depth.setFitToContents(False)
        self.bit_depth.setFixedWidth(126)
        bit_depth_row, bit_depth_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.row_height.design,
        )
        self._settings_rows.append(bit_depth_row)
        self.bit_depth_label = _settings_label(self.QtWidgets, text("bit_depth"), "RizumSettingsItemName")
        bit_depth_layout.addWidget(self.bit_depth_label)
        bit_depth_layout.addStretch(1)
        bit_depth_layout.addWidget(self.bit_depth)
        body_layout.addWidget(bit_depth_row)

        self.file_format = make_combo_input([("PSD", "psd"), ("TIFF", "tif")])
        self.file_format.setFitToContents(False)
        self.file_format.setFixedWidth(126)
        file_format_row, file_format_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.row_height.design,
        )
        self._settings_rows.append(file_format_row)
        self.file_format_label = _settings_label(self.QtWidgets, text("file_format"), "RizumSettingsItemName")
        file_format_layout.addWidget(self.file_format_label)
        file_format_layout.addStretch(1)
        file_format_layout.addWidget(self.file_format)
        body_layout.addWidget(file_format_row)

        # Settings hold the defaults; the Export dialog and the Bridge window
        # start from them and change them for one export or Apply, because
        # the user wanted size to adapt case by case without a trip here.
        self.psd_size = make_combo_input(psd_size_options())
        self.psd_size.setFitToContents(False)
        self.psd_size.setFixedWidth(126)
        psd_size_row, psd_size_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.row_height.design,
        )
        self._settings_rows.append(psd_size_row)
        psd_size_layout.addWidget(_settings_label(self.QtWidgets, text("size"), "RizumSettingsItemName"))
        psd_size_layout.addStretch(1)
        psd_size_layout.addWidget(self.psd_size)
        body_layout.addWidget(psd_size_row)

        self.render_scale = make_combo_input(RENDER_SCALE_OPTIONS)
        self.render_scale.setFitToContents(False)
        self.render_scale.setFixedWidth(126)
        render_row, render_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(render_row)
        self.render_texts = self._make_text_block(text("render_at"), text("supersampling"))
        render_layout.addWidget(self.render_texts)
        render_layout.addStretch(1)
        render_layout.addWidget(self.render_scale)
        body_layout.addWidget(render_row)

        self.blend_modes = make_combo_input(blend_modes_options())
        self.blend_modes.setFitToContents(False)
        self.blend_modes.setFixedWidth(126)
        blend_row, blend_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(blend_row)
        self.blend_modes_texts = self._make_text_block(
            text("blend_modes"),
            text(BLEND_MODES_HINT_KEYS[painter_look.DEFAULT_BLEND_MODES]),
        )
        blend_layout.addWidget(self.blend_modes_texts)
        blend_layout.addStretch(1)
        blend_layout.addWidget(self.blend_modes)
        body_layout.addWidget(blend_row)

        self.export_uv_map = _make_settings_toggle(
            self.QtCore,
            self.QtGui,
            self.QtWidgets,
        )
        uv_map_row, uv_map_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(uv_map_row)
        self.uv_map_texts = self._make_text_block(
            text("uv_map"),
            text("uv_map_hint"),
        )
        uv_map_layout.addWidget(self.uv_map_texts)
        uv_map_layout.addStretch(1)
        uv_map_layout.addWidget(self.export_uv_map)
        body_layout.addWidget(uv_map_row)

        self.apply_layer_masks = _make_settings_toggle(self.QtCore, self.QtGui, self.QtWidgets)
        masks_row, masks_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(masks_row)
        self.masks_texts = self._make_text_block(text("apply_layer_masks"))
        masks_layout.addWidget(self.masks_texts)
        masks_layout.addStretch(1)
        masks_layout.addWidget(self.apply_layer_masks)
        body_layout.addWidget(masks_row)

        # Edge smoothing has one setting on purpose: texture export should not
        # ask for a colour threshold, gamma or extra-smooth. Strength covers
        # off (0) to the full reconstruction (100).
        smoothing_row, smoothing_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.detail_row_height.design,
        )
        self._settings_rows.append(smoothing_row)
        self.smoothing_texts = self._make_text_block(
            text("edge_smoothing"),
            text("edge_smoothing_hint", strength=100),
        )
        self.smoothing_meta = self.smoothing_texts._rizum_meta_label
        smoothing_layout.addWidget(self.smoothing_texts)
        smoothing_layout.addStretch(1)
        self.smoothing_slider = _make_settings_slider(self.QtCore, self.QtGui, self.QtWidgets)
        self.smoothing_slider.setRange(0, 100)
        self.smoothing_slider.setSingleStep(5)
        self.smoothing_slider.setPageStep(10)
        smoothing_layout.addWidget(self.smoothing_slider)
        body_layout.addWidget(smoothing_row)
        self.smoothing_preview = _make_smoothing_preview(self.QtCore, self.QtGui, self.QtWidgets)
        body_layout.addWidget(self.smoothing_preview)

        photoshop_section = _settings_section(self.QtWidgets, text("photoshop"))
        self._settings_sections.append(photoshop_section)
        body_layout.addWidget(photoshop_section)
        path_row, path_row_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.row_height.design,
        )
        self._settings_rows.append(path_row)
        self.path_field = self.QtWidgets.QFrame()
        self.path_field.setObjectName("RizumSettingsMockSelect")
        self.path_field.setFixedHeight(PAINTER_SETTINGS_LAYOUT.control_height.design)
        path_layout = self.QtWidgets.QHBoxLayout(self.path_field)
        path_layout.setContentsMargins(8, 0, 8, 0)
        path_layout.setSpacing(6)
        self.photoshop_path = self.QtWidgets.QLineEdit()
        self.photoshop_path.setObjectName("RizumSettingsPathInput")
        self.photoshop_path.setPlaceholderText("Photoshop.exe")
        self.photoshop_path.setFrame(False)
        self.photoshop_path.setClearButtonEnabled(False)
        self.photoshop_path.setCursorPosition(0)
        self.photoshop_path.setAlignment(self.panel.QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.photoshop_path.setSizePolicy(
            self.QtWidgets.QSizePolicy.Policy.Expanding,
            self.QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.browse_button = make_icon_button("folder.svg", text("browse_executable"), size=14, compact=False)
        self.browse_button.setFixedSize(26, 26)
        self.browse_button.clicked.connect(self.browse_photoshop)
        path_layout.addWidget(self.photoshop_path, 1, self.panel.QtCore.Qt.AlignmentFlag.AlignVCenter)
        path_row_layout.addWidget(self.path_field, 1)
        path_row_layout.addWidget(self.browse_button)
        body_layout.addWidget(path_row)

        about_section = _settings_section(self.QtWidgets, text("about"))
        self._settings_sections.append(about_section)
        body_layout.addWidget(about_section)
        version_row, version_layout = _settings_frame_row(
            self.QtWidgets,
            PAINTER_SETTINGS_LAYOUT.row_height.design,
        )
        self._settings_rows.append(version_row)
        version_layout.addWidget(_settings_label(self.QtWidgets, text("version"), "RizumSettingsItemName"))
        version_layout.addStretch(1)
        version_layout.addWidget(_settings_label(self.QtWidgets, PLUGIN_VERSION, "RizumSettingsItemMeta"))
        body_layout.addWidget(version_row)

        surface_layout.addWidget(body)
        self._footer_separator = make_inset_separator(
            PAINTER_SETTINGS_LAYOUT.footer_margin_x.design,
            thickness=1,
        )
        self._footer_separator.setObjectName("RizumSettingsFooterDivider")
        surface_layout.addWidget(self._footer_separator)

        footer = self.QtWidgets.QWidget()
        footer.setObjectName("RizumSettingsFooter")
        footer_outer = self.QtWidgets.QVBoxLayout(footer)
        footer_outer.setContentsMargins(0, 0, 0, 0)
        footer_outer.setSpacing(0)
        footer_row = self.QtWidgets.QWidget()
        footer_row.setObjectName("RizumSettingsFooterRow")
        footer_layout = self.QtWidgets.QHBoxLayout(footer_row)
        footer_layout.setContentsMargins(
            PAINTER_SETTINGS_LAYOUT.footer_margin_x.design,
            0,
            PAINTER_SETTINGS_LAYOUT.footer_margin_x.design,
            0,
        )
        footer_layout.setSpacing(PAINTER_SETTINGS_LAYOUT.footer_button_spacing)
        self.footer_hint = _settings_label(
            self.QtWidgets,
            text("changes_save_automatically"),
            "RizumSettingsFooterHint",
        )
        footer_layout.addWidget(self.footer_hint)
        footer_layout.addStretch(1)
        self.done_button = SecondaryActionButton(
            text("done"),
            PAINTER_DIALOG_STYLE["accent"],
            PAINTER_DIALOG_STYLE["accent_hover"],
            PAINTER_DIALOG_STYLE["accent_pressed"],
            PAINTER_DIALOG_STYLE["accent_text"],
            default_theme.radius_small,
        )
        self.done_button.clicked.connect(self.save)
        if first_use:
            # Shown before a new user's first Export or Bridge, which goes on
            # once this closes; the footer says why it opened.
            self.footer_hint.setText(text("settings_first_use"))
            self.done_button.setText(text("continue"))
        footer_layout.addWidget(self.done_button)
        footer_outer.addWidget(footer_row)
        surface_layout.addWidget(footer)
        self._footer = footer
        self._footer_outer = footer_outer
        self._footer_row = footer_row
        self._footer_layout = footer_layout

        self._bind_toggle_row(padding_row, self.infinite_padding)
        self._bind_toggle_row(uv_map_row, self.export_uv_map)
        self.infinite_padding.toggled.connect(self._sync_padding_mode)
        self.infinite_padding.toggled.connect(self._save_live)
        self.dilation_stepper.valueChanged.connect(self._save_live)
        self.bit_depth.currentIndexChanged.connect(self._save_live)
        self.file_format.currentIndexChanged.connect(self._save_live)
        self.psd_size.currentIndexChanged.connect(self._save_live)
        self.render_scale.currentIndexChanged.connect(self._save_live)
        self.blend_modes.currentIndexChanged.connect(self._sync_blend_modes)
        self.blend_modes.currentIndexChanged.connect(self._save_live)
        self.export_uv_map.toggled.connect(self._save_live)
        self._bind_toggle_row(masks_row, self.apply_layer_masks)
        self.apply_layer_masks.toggled.connect(self._save_live)
        self.smoothing_slider.valueChanged.connect(self._sync_smoothing)
        # Dragging previews every step; the setting is written once, on release.
        self.smoothing_slider.sliderReleased.connect(self._save_live)
        self.photoshop_path.editingFinished.connect(self._save_live)
        self.photoshop_path.editingFinished.connect(self._sync_photoshop_hint)

        apply_theme(self.dialog, mode="overlay")
        self.dialog.syncSettingsUiScale()
        self.load_values()
        self.dialog.settingsUiScaleChanged.connect(self._apply_ui_scale)
        self._apply_ui_scale(self.dialog.settingsUiScale())

    def open(self):
        self.load_values()
        return run_modal(self.dialog)

    def _make_text_block(self, name, meta=""):
        block = _settings_text_block(self.QtWidgets, name, meta)
        block._rizum_name_label = block.findChild(
            self.QtWidgets.QLabel,
            "RizumSettingsItemName",
        )
        block._rizum_meta_label = block.findChild(
            self.QtWidgets.QLabel,
            "RizumSettingsItemMeta",
        )
        self._text_blocks.append(block)
        return block

    def _metric(self, pixels, minimum=None):
        return self.dialog.settingsMetric(pixels, minimum)

    def _text_font(self, pixel_size, weight):
        font = self.QtGui.QFont(self.dialog.font())
        font.setPixelSize(self._metric(pixel_size))
        font.setWeight(weight)
        return font

    def _bind_toggle_row(self, row, toggle):
        def press(event):
            if event.button() == self.QtCore.Qt.MouseButton.LeftButton:
                toggle.toggle()
                event.accept()
                return
            self.QtWidgets.QFrame.mousePressEvent(row, event)

        row.mousePressEvent = press

    def _current_extra_height(self):
        progress = max(
            0.0,
            min(1.0, self.dilation_reveal.getRevealProgress()),
        )
        return round(self.dilation_reveal.expandedHeight() * progress) + round(
            self._body_layout.spacing() * progress
        )

    def _sync_dialog_height(self, _progress=0.0):
        del _progress
        if self._base_height is None:
            return
        self.dialog.setFixedHeight(
            self._base_height + self._current_extra_height()
        )
        self.dialog.updateGeometry()

    def _text_block_width(self, block, subtitles):
        """Width of a text block at the widest subtitle it can show."""
        label = block._rizum_meta_label
        # A label that was never shown takes its styled font only once polished.
        label.ensurePolished()
        metrics = label.fontMetrics()
        return max(
            block.sizeHint().width(),
            *(metrics.horizontalAdvance(subtitle) for subtitle in subtitles),
        )

    def _required_width(self):
        metric = self._metric
        body_margin = PAINTER_SETTINGS_LAYOUT.body_margin_x.resolve(self.dialog)
        footer_margin = PAINTER_SETTINGS_LAYOUT.footer_margin_x.resolve(self.dialog)
        footer_need = (
            self.footer_hint.sizeHint().width()
            + self.done_button.width()
            + PAINTER_SETTINGS_LAYOUT.footer_button_spacing
            + 2 * footer_margin
        )
        bit_depth_need = (
            self.bit_depth.width()
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            # Measured through the label, never layout().itemAt(): the item
            # wrapper that call leaves behind made the garbage collector free
            # the row's layout item twice when a closed dialog was collected
            # (heap corruption, 0xC0000374).
            + self.bit_depth_label.sizeHint().width()
            + 2 * body_margin
        )
        file_format_need = (
            self.file_format.width()
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.file_format_label.sizeHint().width()
            + 2 * body_margin
        )
        uv_map_need = (
            self.uv_map_texts.sizeHint().width()
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.export_uv_map.width()
            + 2 * body_margin
        )
        masks_need = (
            self.masks_texts.sizeHint().width()
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.apply_layer_masks.width()
            + 2 * body_margin
        )
        # Rows whose subtitle changes are sized for every text they can
        # show, so the dialog keeps one width while a setting changes.
        smoothing_need = (
            self._text_block_width(
                self.smoothing_texts,
                (text("edge_smoothing_off"), text("edge_smoothing_hint", strength=100)),
            )
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.smoothing_slider.width()
            + 2 * body_margin
        )
        padding_need = (
            self._text_block_width(
                self.padding_texts,
                (text("on"), text("padding_off")),
            )
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.infinite_padding.width()
            + 2 * body_margin
        )
        render_need = (
            self.render_texts.sizeHint().width()
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.render_scale.width()
            + 2 * body_margin
        )
        blend_need = (
            self._text_block_width(
                self.blend_modes_texts,
                [text(key) for key in BLEND_MODES_HINT_KEYS.values()],
            )
            + PAINTER_SETTINGS_LAYOUT.row_spacing
            + self.blend_modes.width()
            + 2 * body_margin
        )
        return max(
            metric(338, 254),
            footer_need,
            bit_depth_need,
            file_format_need,
            uv_map_need,
            masks_need,
            smoothing_need,
            padding_need,
            render_need,
            blend_need,
        )

    def _apply_ui_scale(self, _scale):
        metric = self._metric
        body_margin = PAINTER_SETTINGS_LAYOUT.body_margin_x.resolve(self.dialog)
        self._body_layout.setContentsMargins(
            body_margin,
            PAINTER_SETTINGS_LAYOUT.body_margin_top.resolve(self.dialog),
            body_margin,
            PAINTER_SETTINGS_LAYOUT.body_margin_bottom.resolve(self.dialog),
        )
        self._body_layout.setSpacing(
            PAINTER_SETTINGS_LAYOUT.body_spacing.resolve(self.dialog)
        )
        for label in self._settings_sections:
            label.setFixedHeight(label._rizum_layout_metric.resolve(self.dialog))
        row_padding = PAINTER_SETTINGS_LAYOUT.row_padding_y.resolve(self.dialog)
        for row in self._settings_rows:
            row.setFixedHeight(
                metric(
                    row._rizum_base_height,
                    round(row._rizum_base_height * 0.75),
                )
            )
            row.layout().setContentsMargins(0, row_padding, 0, row_padding)
            row.layout().setSpacing(PAINTER_SETTINGS_LAYOUT.row_spacing)

        name_metrics = self.QtGui.QFontMetrics(
            self._text_font(13, self.QtGui.QFont.Weight.Medium)
        )
        meta_metrics = self.QtGui.QFontMetrics(
            self._text_font(11, self.QtGui.QFont.Weight.Medium)
        )
        text_spacing = PAINTER_SETTINGS_LAYOUT.text_spacing.resolve(self.dialog)
        for block in self._text_blocks:
            block.layout().setSpacing(text_spacing)
            block._rizum_name_label.setFixedHeight(name_metrics.height())
            if block._rizum_meta_label is not None:
                block._rizum_meta_label.setFixedHeight(meta_metrics.height())
                block.setFixedHeight(
                    name_metrics.height() + text_spacing + meta_metrics.height()
                )

        self.infinite_padding.setCompactHeight(metric(20))
        self.export_uv_map.setCompactHeight(metric(20))
        self.apply_layer_masks.setCompactHeight(metric(20))
        self.smoothing_slider.setFixedWidth(metric(132, 99))
        self.smoothing_slider.setFixedHeight(metric(20))
        self.smoothing_preview.setFixedHeight(metric(62, 46))
        self.dilation_stepper.setCompactHeight(
            PAINTER_SETTINGS_LAYOUT.stepper_height.resolve(self.dialog)
        )
        control_height = PAINTER_SETTINGS_LAYOUT.control_height.resolve(self.dialog)
        # The combo width is measured from these labels' metrics, and a
        # label that was never shown has its styled font only once polished.
        for combo in (self.bit_depth, self.blend_modes):
            combo._label.ensurePolished()
        self.bit_depth.setCompactHeight(control_height)
        self.bit_depth.setFitToContents(True)
        self.bit_depth.fitToContents()
        combo_margins = self.bit_depth.layout().contentsMargins()
        localized_width = max(
            self.bit_depth.width(),
            self.bit_depth._label.sizeHint().width()
            + combo_margins.left()
            + combo_margins.right()
            + self.bit_depth.layout().spacing()
            + self.bit_depth._arrow_size
            + metric(6, 5),
        )
        self.bit_depth.setFitToContents(False)
        # The PSD combos share one width so their right edges line up; it has
        # to hold Blend modes' longest option, not only the one showing.
        self.blend_modes.setCompactHeight(control_height)
        blend_metrics = self.blend_modes._label.fontMetrics()
        blend_width = (
            max(blend_metrics.horizontalAdvance(caption) for caption, _value in blend_modes_options())
            + combo_margins.left()
            + combo_margins.right()
            + self.bit_depth.layout().spacing()
            + self.bit_depth._arrow_size
            + metric(6, 5)
        )
        self.bit_depth.setFixedWidth(max(metric(126, 95), localized_width, blend_width))
        for combo in (self.file_format, self.psd_size, self.render_scale, self.blend_modes):
            combo.setCompactHeight(control_height)
            combo.setFixedWidth(self.bit_depth.width())
        self.dilation_reveal.setExpandedHeight(
            PAINTER_SETTINGS_LAYOUT.detail_row_height.resolve(self.dialog)
        )
        self.dilation_reveal.setGap(self._body_layout.spacing())

        self.path_field.setFixedHeight(control_height)
        self.photoshop_path.setFixedHeight(max(15, control_height - metric(8, 6)))
        # QLineEdit centres the font's whole line box, which left the capitals
        # of Painter's UI font below the folder icon's centre. Shift the text
        # so cap height, what the eye aligns, sits on the field's centre.
        path_metrics = self.photoshop_path.fontMetrics()
        cap_offset = path_metrics.ascent() - path_metrics.descent() - path_metrics.capHeight()
        self.photoshop_path.setTextMargins(
            0,
            max(0, -cap_offset),
            0,
            max(0, cap_offset),
        )
        browse_size = metric(26)
        self.browse_button.setFixedSize(browse_size, browse_size)
        if hasattr(self.browse_button, "setPaintedIconSize"):
            self.browse_button.setPaintedIconSize(metric(14))
        if hasattr(self.browse_button, "setCompactTooltipScale"):
            self.browse_button.setCompactTooltipScale(
                self.dialog.settingsUiScale()
            )

        footer_margin = PAINTER_SETTINGS_LAYOUT.footer_margin_x.resolve(self.dialog)
        footer_top = PAINTER_SETTINGS_LAYOUT.footer_top.resolve(self.dialog)
        footer_gap = PAINTER_SETTINGS_LAYOUT.footer_gap.resolve(self.dialog)
        footer_bottom = PAINTER_SETTINGS_LAYOUT.footer_bottom.resolve(self.dialog)
        footer_row_height = PAINTER_SETTINGS_LAYOUT.footer_row_height.resolve(self.dialog)
        self._footer_outer.setContentsMargins(
            0,
            footer_top + footer_gap,
            0,
            footer_bottom,
        )
        self._footer_row.setFixedHeight(footer_row_height)
        self._footer.setFixedHeight(
            footer_top + footer_gap + footer_row_height + footer_bottom
        )
        self._footer_layout.setContentsMargins(
            footer_margin,
            0,
            footer_margin,
            0,
        )
        self._footer_separator.layout().setContentsMargins(
            footer_margin,
            0,
            footer_margin,
            0,
        )
        button_height = PAINTER_SETTINGS_LAYOUT.footer_button_height.resolve(self.dialog)
        self.done_button.setCompactHeight(button_height)
        self.done_button.setFixedWidth(
            max(metric(72, 54), self.done_button.sizeHint().width() + metric(8, 6))
        )
        self.dialog.setFixedWidth(self._required_width())
        self._restyle()
        self._remeasure_base_height()

    def _restyle(self):
        theme = PAINTER_DIALOG_STYLE
        self.dialog._update_surface_stylesheet()
        surface = self.dialog.settingsSurface()
        surface.setStyleSheet(
            surface.styleSheet()
            + f"""
QFrame#RizumPainterSettingsSurface {{
    background: {theme["surface"]};
}}
QWidget#RizumSettingsBody,
QWidget#RizumSettingsFooter,
QWidget#RizumSettingsFooterRow,
QWidget#RizumSettingsPaddingStack,
QWidget#RizumSettingsTexts,
QWidget#RizumSettingsFooterDivider,
QFrame#RizumSettingsRevealRow {{
    background: transparent;
    border: 0;
}}
QLabel#RizumSettingsSection {{ color: {theme["faint"]}; }}
QLabel#RizumSettingsItemName {{ color: {theme["text"]}; }}
QLabel#RizumSettingsItemMeta,
QLabel#RizumSettingsFooterHint {{ color: {theme["muted"]}; }}
QFrame#RizumSettingsRow,
QFrame#RizumSettingsRow:hover {{
    background: transparent;
    border: 0;
}}
QWidget#RizumSettingsFooterDivider QFrame#RizumInsetSeparator {{
    background: #3a3b3e;
}}
QFrame#RizumSettingsMockSelect {{
    background: transparent;
    border: 0;
}}
QLineEdit#RizumSettingsPathInput {{
    color: {theme["muted"]};
    background: transparent;
    border: 0;
    padding: 0;
    selection-background-color: {theme["control_hover"]};
    selection-color: {theme["text"]};
}}
QLineEdit#RizumSettingsPathInput:hover,
QLineEdit#RizumSettingsPathInput:focus {{
    color: {theme["text"]};
    background: transparent;
    border: 0;
}}
QPushButton[variant="icon"] {{
    background: transparent;
    border: 0;
    border-radius: {default_theme.radius_small}px;
}}
QPushButton[variant="icon"]:hover {{
    background: {theme["control_hover"]};
}}
QPushButton[variant="icon"]:pressed {{
    background: {theme["control_pressed"]};
}}
"""
        )
        self.dilation_stepper.setTheme(
            {
                "window_bg": theme["surface"],
                "text": theme["text"],
                "muted": theme["muted"],
                "control_hover": theme["control_hover"],
            }
        )
        self.browse_button.setProperty("iconColor", theme["muted"])
        self.browse_button.setProperty("iconHoverColor", theme["text"])
        self.browse_button.update()

    def _remeasure_base_height(self):
        self.dialog.setMinimumHeight(0)
        self.dialog.setMaximumHeight(16777215)
        self.dialog.layout().invalidate()
        self.dialog.settingsSurfaceLayout().invalidate()
        self.dialog.layout().activate()
        self.dialog.settingsSurfaceLayout().activate()
        measured = max(
            1,
            self.dialog.sizeHint().height() - self._current_extra_height(),
        )
        scale = self.dialog.settingsUiScale()
        if self._design_height is None:
            normalizer = scale if scale >= 1.0 else 1.0
            self._design_height = int(round(measured / normalizer))
        self._base_height = max(measured, int(round(self._design_height * scale)))
        self._sync_dialog_height()

    def load_values(self):
        self._loading_values = True
        try:
            settings = self.panel.user_settings
            self.photoshop_path.setText(settings.get("photoshop_path") or "")
            # Show the path's start (drive and Photoshop version), not its end.
            self.photoshop_path.setCursorPosition(0)
            self._sync_photoshop_hint()
            self.infinite_padding.setChecked(bool(settings.get("infinite_padding")))
            self.dilation_stepper.setValue(
                dilation_value(settings.get("dilation")),
                emit=False,
            )
            self.export_uv_map.setChecked(bool(settings.get("export_uv_map")))
            self.apply_layer_masks.setChecked(bool(settings.get("apply_layer_masks")))
            strength = settings.get("edge_smoothing")
            self.smoothing_slider.setValue(
                edge_smoothing.DEFAULT_STRENGTH if strength is None else int(strength)
            )
            self._sync_smoothing()
            self._sync_padding_mode(animate=False)

            bit_depth = settings.get("bit_depth")
            index = self.bit_depth.findData(bit_depth)
            self.bit_depth.setCurrentIndex(index if index >= 0 else 0)
            index = self.file_format.findData(settings.get("file_format", "psd"))
            self.file_format.setCurrentIndex(index if index >= 0 else 0)
            index = self.psd_size.findData(settings.get("psd_size"))
            self.psd_size.setCurrentIndex(index if index >= 0 else 0)
            index = self.render_scale.findData(settings.get("render_scale", 1))
            self.render_scale.setCurrentIndex(index if index >= 0 else 0)
            index = self.blend_modes.findData(
                settings.get("blend_modes", painter_look.DEFAULT_BLEND_MODES)
            )
            self.blend_modes.setCurrentIndex(index if index >= 0 else 0)
            self._sync_blend_modes()
        finally:
            self._loading_values = False

    def _sync_blend_modes(self, *_args):
        hint_key = BLEND_MODES_HINT_KEYS.get(self.blend_modes.currentData())
        self.blend_modes_texts._rizum_meta_label.setText(
            text(hint_key) if hint_key else ""
        )

    def _sync_smoothing(self, *_args):
        strength = self.smoothing_slider.value()
        self.smoothing_meta.setText(
            text("edge_smoothing_off")
            if strength == 0
            else text("edge_smoothing_hint", strength=strength)
        )
        self.smoothing_preview.setStrength(strength)
        if not self._loading_values and not self.smoothing_slider.isSliderDown():
            # Keyboard and click steps have no release to save on.
            self._save_live()

    def _sync_padding_mode(self, _enabled=None, animate=True):
        infinite = self.infinite_padding.isChecked()
        if self.padding_meta is not None:
            self.padding_meta.setText(text("on") if infinite else text("padding_off"))
        self.dilation_reveal.setExpanded(not infinite, animate=animate)
        self._sync_dialog_height()

    def browse_photoshop(self):
        path, _selected_filter = self.QtWidgets.QFileDialog.getOpenFileName(
            self.dialog,
            text("choose_photoshop"),
            self.photoshop_path.text() or "",
            f"{text('filter_executable')} (*.exe);;{text('filter_all_files')} (*)",
        )
        if path:
            self.photoshop_path.setText(path)
            self.photoshop_path.setCursorPosition(0)
            self._save_live()

    def _sync_photoshop_hint(self, *_args):
        # Exports find the newest installed Photoshop when no path is set, so
        # show which one will be used instead of an empty required field.
        detected = self.panel.photoshop_executable()
        if detected is None:
            self.photoshop_path.setPlaceholderText(text("photoshop_exe_not_found"))
        else:
            self.photoshop_path.setPlaceholderText(text("photoshop_auto_detected", path=detected))
        self.photoshop_path.setToolTip(self.photoshop_path.text() or str(detected or ""))

    def _settings_values(self):
        return {
            "photoshop_path": self.photoshop_path.text().strip(),
            "infinite_padding": self.infinite_padding.isChecked(),
            "dilation": self.dilation_stepper.value(),
            "export_uv_map": self.export_uv_map.isChecked(),
            "apply_layer_masks": self.apply_layer_masks.isChecked(),
            "bit_depth": self.bit_depth.currentData(),
            "file_format": self.file_format.currentData(),
            "psd_size": self.psd_size.currentData(),
            "render_scale": self.render_scale.currentData(),
            "blend_modes": self.blend_modes.currentData(),
            "edge_smoothing": self.smoothing_slider.value(),
        }

    def _save_live(self, *_args):
        if self._loading_values:
            return
        self.panel.save_user_settings(self._settings_values())

    def save(self):
        self._save_live()
        self.dialog.accept()
