"""Execute explicit desktop mappings across Painter and Photoshop."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import exporter, painter_look, photoshop_automation
from .blend_map import normalized_blend_name, photoshop_to_painter_blend_modes
from .localization import text
from .udim import uv_to_udim


SCHEMA_VERSION = 3
REQUEST_TYPE = "desktop_transfer"

# Match rizum-pt-clipping-mask so Release recognises these markers and clips use the user's measured 0.2 edge.
CONTENT_MARKER = "Clipping Mask"
MASK_MARKER = "Clipping Mask (mask)"
EDGE = 0.2


class DesktopTransferError(RuntimeError):
    """Raised when a desktop transfer cannot be applied safely."""


@dataclass(frozen=True)
class PhotoshopLayer:
    """A Photoshop layer rendered by the mapper, or a folder of them."""

    name: str
    kind: str
    png: Path | None
    mask_png: Path | None
    blend_mode: str
    opacity: float
    visible: bool
    children: tuple["PhotoshopLayer", ...] = ()
    color: tuple[float, float, float] | None = None
    clipped: tuple["PhotoshopLayer", ...] = ()

    def assets(self):
        yield from (path for path in (self.png, self.mask_png) if path is not None)
        for child in self.children:
            yield from child.assets()
        for child in self.clipped:
            yield from child.assets()


@dataclass(frozen=True)
class PainterImportItem:
    """One mapped Photoshop layer or folder and its Painter destination."""

    order: int
    layer: PhotoshopLayer
    # None is the top of the texture set's stack: the mapper offers it for a
    # texture set with no layers, which has no layer to insert beside.
    target_uid: int | None
    target_kind: str
    insertion: str
    # The user switched this row to replace its target: Apply deletes the
    # Painter node once the row is inserted beside it.
    replace: bool = False

    @property
    def name(self):
        return self.layer.name


@dataclass(frozen=True)
class PhotoshopExportItem:
    """One Painter node insertion requested for the selected Photoshop document."""

    order: int
    name: str
    source_uid: int
    source_kind: str
    target_layer_id: int | None
    target_index_path: tuple[int, ...]
    target_name: str
    target_kind: str
    insertion: str
    blend_mode: str
    opacity: float
    visible: bool
    # As PainterImportItem.replace, for the Photoshop layer it lands beside.
    replace: bool = False


@dataclass(frozen=True)
class TransferPlan:
    """Validated bidirectional work requested by one desktop Apply action."""

    manifest_path: Path
    project_uuid: str
    project_path: str
    texture_set: str
    stack: str
    channel: str
    photoshop_document: dict
    painter_imports: tuple[PainterImportItem, ...]
    photoshop_exports: tuple[PhotoshopExportItem, ...]
    warnings: tuple[str, ...] = ()
    # Chosen in the Bridge window for this Apply; Settings only seed it.
    render_scale: int = 1
    uv_tile: dict | None = None


@dataclass(frozen=True)
class InsertionPoint:
    """One place in the PSD that Bridge inserts Painter layers at."""

    key: str
    target_layer_id: int | None
    target_index_path: tuple[int, ...]
    target_name: str
    insertion: str
    # Indexes into the rendered items, in the order they end up in Photoshop,
    # top first.
    items: tuple[int, ...]
    # The target is deleted by this Apply, so it is not part of what the
    # inserts will sit on.
    replace: bool = False


@dataclass(frozen=True)
class PreparedTransfer:
    """An Apply after Painter's render, before either document is changed.

    When Photoshop still has to report what lies below the inserts, the
    Apply waits for ``backdrop_launch`` and finishes with its result.
    """

    plan: TransferPlan
    painter: object
    settings: dict
    rendered: tuple = ()
    output_dir: Path | None = None
    points: tuple[InsertionPoint, ...] = ()
    backdrop_launch: photoshop_automation.PhotoshopScriptLaunch | None = None


@dataclass(frozen=True)
class TransferResult:
    """Summary returned after both host handoffs are prepared."""

    imported_count: int
    exported_count: int
    warnings: tuple[str, ...]
    photoshop_launch: photoshop_automation.PhotoshopScriptLaunch | None = None

    @property
    def count(self):
        return self.imported_count + self.exported_count


def load_transfer_plan(manifest_path):
    """Read and validate a desktop transfer manifest without importing Painter."""
    path = Path(manifest_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DesktopTransferError(f"Could not read transfer manifest: {path}") from exc
    except json.JSONDecodeError as exc:
        raise DesktopTransferError(f"Transfer manifest is not valid JSON: {path}") from exc

    root = _mapping(payload, "transfer manifest")
    if root.get("schema_version") != SCHEMA_VERSION:
        raise DesktopTransferError("Transfer manifest uses an unsupported schema_version.")
    if root.get("request_type") != REQUEST_TYPE:
        raise DesktopTransferError("JSON file is not a desktop_transfer manifest.")

    painter_record = _mapping(root.get("painter"), "painter")
    photoshop_record = _mapping(root.get("photoshop"), "photoshop")
    context = _mapping(painter_record.get("context"), "painter.context")
    document = _mapping(painter_record.get("document", {}), "painter.document")
    photoshop_document = _mapping(
        photoshop_record.get("document", {}),
        "photoshop.document",
    )
    texture_set = _required_text(context, "texture_set", "painter.context")
    channel = _required_text(context, "channel", "painter.context")
    stack = _optional_text(context.get("stack"))
    tile = context.get("uv_tile")
    if "uv_tile" in context:
        tile = _mapping(tile, "painter.context.uv_tile")
        if (not all(type(tile.get(key)) is int for key in ("u", "v", "udim"))
                or tile["udim"] != uv_to_udim(tile["u"], tile["v"])):
            raise DesktopTransferError("Transfer painter.context.uv_tile has invalid coordinates or UDIM.")

    transfers = root.get("transfers")
    if not isinstance(transfers, list) or not transfers:
        raise DesktopTransferError("Transfer manifest contains no mapped layers.")

    painter_imports = []
    photoshop_exports = []
    for index, record in enumerate(transfers):
        direction, item = _transfer_item(record, index, path.parent)
        if direction == "photoshop_to_painter":
            painter_imports.append(item)
        else:
            photoshop_exports.append(item)
    return TransferPlan(
        manifest_path=path,
        project_uuid=_optional_text(document.get("uuid")),
        project_path=_optional_text(document.get("path")),
        texture_set=texture_set,
        stack=stack,
        channel=channel,
        uv_tile=tile,
        photoshop_document=dict(photoshop_document),
        painter_imports=tuple(painter_imports),
        photoshop_exports=tuple(photoshop_exports),
        warnings=tuple(str(value) for value in root.get("warnings") or ()),
        render_scale=root.get("render_scale") if root.get("render_scale") in (1, 2, 4) else 1,
    )


def begin_transfer(manifest_path, settings=None, painter=None, progress_callback=None, cancelled=None):
    """Render what an Apply sends to Photoshop, changing no document yet.

    Returns the prepared Apply; when it needs Photoshop's backdrops, run its
    ``backdrop_launch`` and pass the result to ``finish_transfer``.
    """
    plan = load_transfer_plan(manifest_path)
    if painter is None:
        try:
            import substance_painter as painter
        except ImportError as exc:
            raise DesktopTransferError(
                "Desktop transfers must be applied inside Substance 3D Painter."
            ) from exc
    _validate_project(plan, painter.project)
    settings = dict(settings or {})
    output_dir = None
    points = ()
    backdrop_launch = None
    rendered = []
    if plan.photoshop_exports:
        output_dir = Path(tempfile.mkdtemp(prefix="photoshop-", dir=plan.manifest_path.parent))
    try:
        if output_dir is not None:
            rendered = _render_photoshop_items(plan, settings, output_dir, progress_callback)
            if painter_look.rewrites_channel(plan.channel):
                points = _insertion_points(plan)
                backdrop_launch = _write_backdrop_request(plan, points, output_dir)
        _raise_if_cancelled(cancelled)
    except Exception:
        if output_dir is not None:
            shutil.rmtree(output_dir, ignore_errors=True)
        raise
    return PreparedTransfer(
        plan=plan,
        painter=painter,
        settings=settings,
        rendered=tuple(rendered),
        output_dir=output_dir,
        points=points,
        backdrop_launch=backdrop_launch,
    )


def finish_transfer(prepared, backdrop_result=None, progress_callback=None, cancelled=None):
    """Rewrite against Photoshop's backdrops, edit Painter, and hand off the insert."""
    try:
        result = _finish_transfer(prepared, backdrop_result, progress_callback, cancelled)
    except Exception:
        release_backdrop_script(prepared)
        raise
    if prepared.points:
        _publish_match_progress(prepared, done=True)
    return result


def release_backdrop_script(prepared):
    # The request doubles as a lease. Removing it ends even a late script's
    # wait, whereas a final progress receipt can disappear before it is read.
    if prepared.output_dir is not None:
        shutil.rmtree(prepared.output_dir, ignore_errors=True)


def _finish_transfer(prepared, backdrop_result, progress_callback, cancelled):
    plan = prepared.plan
    if prepared.points:
        _rewrite_inserts(prepared, backdrop_result, progress_callback)
    elif prepared.rendered and progress_callback is not None:
        # The mapper lists this step for every insert; say why it is empty.
        progress_callback({"stage": "match", "message": text("bridge_progress_match_not_needed", channel=plan.channel)})
    launcher = _write_transfer_request(prepared) if prepared.rendered else None
    _raise_if_cancelled(cancelled)
    result = apply_transfer_plan(plan, prepared.painter, progress_callback)
    return TransferResult(
        imported_count=result.imported_count,
        exported_count=len(plan.photoshop_exports),
        warnings=plan.warnings + result.warnings,
        photoshop_launch=launcher,
    )


MATCH_PROGRESS_FILE = "painter_match_progress.json"


def _raise_if_cancelled(cancelled):
    # Cancel is honoured until Painter is edited: rendering and reading the
    # PSD change no document. Past that point Painter and then Photoshop are
    # edited, and stopping part way would leave either half-applied.
    if cancelled is not None and cancelled():
        raise exporter.ExportCancelled("Apply cancelled before anything was changed.")


def apply_transfer_plan(plan, painter, progress_callback=None):
    """Apply only the Photoshop-to-Painter portion as one history entry."""
    _validate_project(plan, painter.project)
    resolved = [
        _resolve_target(item, plan, painter)
        for item in plan.painter_imports
    ]

    resources = {}
    assets = list(dict.fromkeys(path for item in plan.painter_imports for path in item.layer.assets()))
    # Textures and layer inserts are one mapper step, so they share one count.
    total = len(assets) + len(resolved)

    def report(message, completed=None):
        if progress_callback:
            counted = {} if completed is None else {"completed": completed, "total": total}
            progress_callback({"stage": "import", "message": message, **counted})

    for index, path in enumerate(assets):
        report(text("bridge_progress_texture", name=Path(path).stem), index)
        resources[path] = _import_texture(path, painter.resource)

    warnings = []
    # The desktop Apply action is one user intent; grouping every layerstack edit
    # keeps both recomputation and Painter history aligned with that decision.
    if resolved:
        modification = painter.layerstack.ScopedModification(
            text("history_import_layers")
        )
    else:
        modification = _NullContext()
    with modification:
        for index, (item, target_node, channel_type, channel_is_color) in enumerate(resolved):
            report(text("bridge_progress_layer", name=item.name), len(assets) + index)
            position = _insertion_position(item, target_node, painter.layerstack)
            target = _InsertTarget(painter, channel_type, channel_is_color, resources, warnings, plan.uv_tile)
            _insert_photoshop_layer(item.layer, position, target)
            report(text("bridge_progress_layer", name=item.name), len(assets) + index + 1)
        # Replaced layers go last and inside the same history entry: every
        # insert positioned itself against them, and one undo restores them.
        # A failed insert raises before this, so nothing is deleted for it.
        replaced = {item.target_uid: node for item, node, _type, _color in resolved if item.replace}
        for node in replaced.values():
            painter.layerstack.delete_node(node)
        if resolved:
            report(text("bridge_progress_updating_stack"))

    return TransferResult(
        imported_count=len(plan.painter_imports),
        exported_count=0,
        warnings=tuple(warnings),
    )


@dataclass(frozen=True)
class _InsertTarget:
    painter: object
    channel_type: object
    channel_is_color: bool
    resources: dict
    warnings: list
    uv_tile: dict | None


def _tile_offset(tile):
    # Measured in Painter: positive U and V place the PNG on 1002 and 1011 respectively.
    return [float(tile["u"]), float(tile["v"])]


def _project_bitmap(fill, target):
    if target.uv_tile is not None:
        ls = target.painter.layerstack
        fill.set_projection_parameters(ls.UVProjectionParams(
            uv_wrapping_mode=ls.UVWrapMode.RepeatNone,
            uv_transformation=ls.UVTransformationParams(offset=_tile_offset(target.uv_tile)),
        ))


def _insert_photoshop_layer(layer, position, target):
    layerstack = target.painter.layerstack
    channel_type = target.channel_type
    resources = target.resources
    warnings = target.warnings
    if layer.kind == "group":
        # A Photoshop folder stays a folder so its layers remain editable in Painter.
        node = layerstack.insert_group(position)
    else:
        node = layerstack.insert_fill(position)
        node.active_channels = {channel_type}
        node.set_source(channel_type, _layer_source(layer, target))
        if layer.png is not None:
            _project_bitmap(node, target)
    node.set_name(layer.name)
    node.set_visible(layer.visible)
    node.set_opacity(max(0.0, min(100.0, layer.opacity)) / 100.0, channel_type)

    blending_mode = _resolve_blending_mode(layerstack, layer.blend_mode)
    if blending_mode is None:
        warnings.append(
            f"{layer.name}: Photoshop blend mode {layer.blend_mode!r} "
            "has no direct Painter equivalent; Normal was kept."
        )
    else:
        node.set_blending_mode(blending_mode, channel_type)

    if layer.mask_png is not None:
        node.add_mask(layerstack.MaskBackground.Black)
        mask_position = layerstack.InsertPosition.inside_node(
            node,
            layerstack.NodeStack.Mask,
        )
        mask_fill = layerstack.insert_fill(mask_position)
        mask_fill.set_name("Photoshop Mask")
        mask_fill.set_source(None, resources[layer.mask_png].identifier())
        _project_bitmap(mask_fill, target)

    if layer.clipped:
        inside = layerstack.InsertPosition.inside_node
        content_anchor = layerstack.insert_anchor_point_effect(inside(node, layerstack.NodeStack.Content), CONTENT_MARKER)
        mask_anchor = None
        if layer.mask_png is not None:
            mask_anchor = layerstack.insert_anchor_point_effect(inside(node, layerstack.NodeStack.Mask), MASK_MARKER)
        edge = target.painter.levels.LevelsParamsMono(input_max=EDGE, clamp=True)
        previous = node
        for clipped in layer.clipped:
            previous = _insert_photoshop_layer(clipped, layerstack.InsertPosition.above_node(previous), target)
            if clipped.mask_png is None:
                previous.add_mask(layerstack.MaskBackground.Black)
            mask_position = inside(previous, layerstack.NodeStack.Mask)
            fill = layerstack.insert_fill(mask_position)
            fill.set_name(CONTENT_MARKER)
            ref = fill.set_source(None, content_anchor)
            ref.alpha_matte = target.painter.source.AlphaMatte.ExtractAlpha
            ref.set_levels(edge)
            if clipped.mask_png is not None:
                fill.set_blending_mode(layerstack.BlendingMode.Multiply, None)
            if mask_anchor is not None:
                fill = layerstack.insert_fill(mask_position)
                fill.set_name(MASK_MARKER)
                fill.set_source(None, mask_anchor).set_levels(edge)
                fill.set_blending_mode(layerstack.BlendingMode.Multiply, None)

    previous = None
    for child in layer.children:
        child_position = (
            layerstack.InsertPosition.inside_node(node, layerstack.NodeStack.Substack)
            if previous is None
            else layerstack.InsertPosition.below_node(previous)
        )
        previous = _insert_photoshop_layer(child, child_position, target)
    return node


def _layer_source(layer, target):
    if layer.color is None:
        return target.resources[layer.png].identifier()
    colormanagement = target.painter.colormanagement
    # Photoshop fill colours are document (sRGB-encoded) values. Colour
    # channels keep that encoding; data channels take the values as-is.
    space = (
        colormanagement.GenericColorSpace.sRGB
        if target.channel_is_color
        else colormanagement.GenericColorSpace.Working
    )
    return colormanagement.Color(*layer.color, space)


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, _type, _value, _traceback):
        return False


def _write_placement_probe(output_dir, size):
    """An opaque PNG the PSD's size, which shows Photoshop where Place puts it.

    Photoshop places into the centre of the visible part of the window, not
    of the canvas. Zoomed in on a corner, every insert landed shifted by the
    distance to that corner. The probe's placed position is that shift.
    """
    from PySide6 import QtGui

    image = QtGui.QImage(int(size[0]), int(size[1]), QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(0, 0, 0))
    # Place honours a PNG's physical size; 72 ppi matches the payload PNGs.
    image.setDotsPerMeterX(2835)
    image.setDotsPerMeterY(2835)
    path = output_dir / "placement_probe.png"
    output_dir.mkdir(parents=True, exist_ok=True)
    if not image.save(str(path), "PNG"):
        raise DesktopTransferError("Could not write the Photoshop placement probe.")
    return path


def _render_photoshop_items(plan, settings, output_dir, progress_callback=None):
    context = {
        "texture_set": plan.texture_set,
        "stack": plan.stack,
        "channel": plan.channel,
    }
    if plan.uv_tile is not None:
        context["uv_tile"] = plan.uv_tile

    settings["render_scale"] = plan.render_scale
    width, height = plan.photoshop_document.get("width"), plan.photoshop_document.get("height")
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        # Layers are rendered for the PSD they go into. Painter's own size
        # was placed at the mercy of Photoshop's place-resize preference.
        settings["psd_resolution"] = [width, height]
    rendered = exporter.export_desktop_nodes(
        output_dir / "assets",
        context,
        [format(item.source_uid, "x") for item in plan.photoshop_exports],
        settings,
        progress_callback=progress_callback,
    )
    if len(rendered) != len(plan.photoshop_exports):
        raise DesktopTransferError(
            "Painter did not render every mapped Photoshop transfer source."
        )
    return rendered


def _insertion_points(plan):
    """Group the inserts by the place they land, each in its final order."""
    def target(item):
        if item.target_layer_id is not None:
            return str(item.target_layer_id)
        return "@" + "/".join(map(str, item.target_index_path))

    replaced = {target(item) for item in plan.photoshop_exports if item.replace}
    grouped = {}
    for index, item in enumerate(plan.photoshop_exports):
        # Once the target goes, both sides of it share a single backdrop.
        anchor = target(item)
        placement = "before" if anchor in replaced else item.insertion
        key = f"{anchor}|{placement}"
        grouped.setdefault(key, (item, [], []))[1 if item.insertion == "before" else 2].append(index)
    points = []
    for key, (item, above, below) in grouped.items():
        # Each after/inside drop lands nearest the anchor.
        ordered = (*above, *reversed(below))
        points.append(InsertionPoint(
            key=key,
            target_layer_id=item.target_layer_id,
            target_index_path=tuple(item.target_index_path),
            target_name=item.target_name,
            insertion=item.insertion,
            items=ordered,
            replace=target(item) in replaced,
        ))
    return tuple(points)


def _write_backdrop_request(plan, points, output_dir):
    request_path = output_dir / "photoshop_backdrop.json"
    exporter.write_json_atomic(request_path, {
        "schema_version": 1,
        "request_type": "photoshop_backdrop_request",
        "document": plan.photoshop_document,
        "points": [
            {
                "key": point.key,
                "target_layer_id": point.target_layer_id,
                "target_index_path": list(point.target_index_path),
                "target_name": point.target_name,
                "insertion": point.insertion,
                "replace": point.replace,
            }
            for point in points
        ],
    })
    return photoshop_automation.write_photoshop_backdrop_launcher(request_path)


def _rewrite_inserts(prepared, backdrop_result, progress_callback=None):
    """Make each insert look in the PSD as it does in Painter (design.md §4.3).

    Inserts at one place are rewritten together over the PSD's content there.
    Places are read from the PSD as it was before this Apply, so where two
    new inserts at different places overlap, the upper one does not see the
    lower one; reading again after every insert would cost a Photoshop round
    trip per place.
    """
    backdrops = {}
    if not isinstance(backdrop_result, dict) or backdrop_result.get("success") is not True:
        errors = (backdrop_result or {}).get("errors") if isinstance(backdrop_result, dict) else None
        detail = "; ".join(str(error.get("message")) for error in errors or [] if isinstance(error, dict))
        raise DesktopTransferError(
            "Photoshop could not read what lies below the inserts" + (f": {detail}" if detail else ".")
        )
    for entry in backdrop_result.get("backdrops") or []:
        if isinstance(entry, dict) and entry.get("key"):
            backdrops[str(entry["key"])] = entry.get("png")
    for index, point in enumerate(prepared.points, start=1):
        if point.key not in backdrops:
            raise DesktopTransferError(f"Photoshop did not read the place for {point.target_name}.")
        _publish_match_progress(prepared, index - 1)
        if progress_callback is not None:
            progress_callback({
                "stage": "match", "message": text("bridge_progress_matching"),
                "completed": index - 1, "total": len(prepared.points),
            })
        backdrop = backdrops[point.key]
        try:
            painter_look.rewrite_insertion(
                [prepared.rendered[item]["build_request"] for item in point.items],
                prepared.settings,
                backdrop,
            )
        finally:
            if backdrop:
                Path(backdrop).unlink(missing_ok=True)
    _publish_match_progress(prepared, len(prepared.points))
    if progress_callback is not None:
        progress_callback({
            "stage": "match", "message": text("bridge_progress_matching"),
            "completed": len(prepared.points), "total": len(prepared.points),
        })


def _publish_match_progress(prepared, completed=0, done=False):
    # Photoshop's backdrop script stays open after it reads the PSD and shows
    # this until it says done: Photoshop came to the front for that read and
    # then showed nothing while Painter matched, which read as a finished Apply.
    try:
        exporter.write_json_atomic(prepared.output_dir / MATCH_PROGRESS_FILE, {
            "completed": completed, "total": len(prepared.points), "done": done,
        })
    except OSError:
        pass


def _write_transfer_request(prepared):
    plan = prepared.plan
    layers = []
    for item, rendered in zip(plan.photoshop_exports, prepared.rendered):
        # A rewritten insert carries its own mode and opacity: Match Painter
        # look folds opacity into the pixels and may turn the layer Normal.
        node = exporter.transfer_node(rendered["build_request"]["layers"][0], plan.channel) or rendered
        rewritten = bool(prepared.points)
        layers.append(
            {
                "order": item.order,
                "name": item.name,
                "source_uid": format(item.source_uid, "x"),
                "source_kind": item.source_kind,
                "png": node["png"],
                "mask_png": node.get("mask_png"),
                # Children arrive top to bottom, the order Photoshop shows.
                "children": node.get("children") or [],
                "target_layer_id": item.target_layer_id,
                "target_index_path": list(item.target_index_path),
                "target_name": item.target_name,
                "target_kind": item.target_kind,
                "insertion": item.insertion,
                "blend_mode": node["blend_mode"] if rewritten else item.blend_mode,
                "opacity": node["opacity"] if rewritten else item.opacity,
                "visible": item.visible,
                "replace": item.replace,
            }
        )

    request_path = prepared.output_dir / "photoshop_transfer.json"
    request = {
        "schema_version": 1,
        "request_type": "painter_to_photoshop_transfer",
        "document": plan.photoshop_document,
        "layers": layers,
        "apply_layer_masks": bool(prepared.settings.get("apply_layer_masks")),
    }
    # Outside the Apply's own folder, which the next Apply or mapper start
    # removes: the backup is for a mistake noticed after both.
    if any(item.replace for item in plan.photoshop_exports):
        request["backup_dir"] = str(exporter.session_dir() / "photoshop_backup")
    if "psd_resolution" in prepared.settings:
        request["placement_probe"] = str(
            _write_placement_probe(prepared.output_dir, prepared.settings["psd_resolution"])
        )
    exporter.write_json_atomic(request_path, request)
    return photoshop_automation.write_photoshop_transfer_launcher(request_path)


def _transfer_item(value, fallback_order, manifest_dir):
    record = _mapping(value, f"transfers[{fallback_order}]")
    source = _mapping(record.get("source"), f"transfers[{fallback_order}].source")
    target = _mapping(record.get("target"), f"transfers[{fallback_order}].target")
    direction = _required_text(
        record,
        "direction",
        f"transfers[{fallback_order}]",
    )
    hosts = {
        "photoshop_to_painter": ("photoshop", "substance_painter"),
        "painter_to_photoshop": ("substance_painter", "photoshop"),
    }
    if direction not in hosts:
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} uses unsupported direction {direction!r}."
        )
    expected_source, expected_target = hosts[direction]
    if source.get("host") != expected_source or target.get("host") != expected_target:
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} hosts do not match {direction}."
        )

    insertion = _required_text(record, "insertion", f"transfers[{fallback_order}]")
    target_kind = _required_text(
        target,
        "kind",
        f"transfers[{fallback_order}].target",
    )
    if insertion not in {"before", "after", "inside"}:
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} uses unsupported insertion {insertion!r}."
        )
    stack_top = target_kind == "stack"
    if stack_top and (direction != "photoshop_to_painter" or insertion != "inside"):
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} can only go inside a Painter texture set's stack."
        )
    if insertion == "inside" and "group" not in target_kind.casefold() and not stack_top:
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} can only insert inside a group."
        )
    replace = record.get("replace") is True
    if replace and insertion == "inside":
        raise DesktopTransferError(
            f"Transfer {fallback_order + 1} cannot replace the group it goes inside."
        )

    if direction == "painter_to_photoshop":
        target_layer_id = (
            _decimal_id(target.get("id"), fallback_order)
            if _optional_text(target.get("id"))
            else None
        )
        target_index_path = _index_path(target.get("index_path"), fallback_order)
        if target_layer_id is None and not target_index_path:
            raise DesktopTransferError(
                f"Transfer {fallback_order + 1} has no Photoshop layer id or position."
            )
        return direction, PhotoshopExportItem(
            order=_integer(record.get("order"), fallback_order),
            name=_layer_name(source, "Painter Layer"),
            source_uid=_uid(source.get("id"), fallback_order),
            source_kind=_required_text(
                source,
                "kind",
                f"transfers[{fallback_order}].source",
            ),
            target_layer_id=target_layer_id,
            target_index_path=target_index_path,
            target_name=_layer_name(target, ""),
            target_kind=target_kind,
            insertion=insertion,
            blend_mode=_optional_text(source.get("blend_mode")) or "normal",
            opacity=_number(source.get("opacity"), 100.0),
            visible=source.get("visible") is not False,
            replace=replace,
        )

    return direction, PainterImportItem(
        order=_integer(record.get("order"), fallback_order),
        layer=_photoshop_layer(source, manifest_dir, f"transfers[{fallback_order}].source"),
        target_uid=None if stack_top else _uid(target.get("id"), fallback_order),
        target_kind=target_kind,
        insertion=insertion,
        replace=replace,
    )


def _photoshop_layer(source, manifest_dir, label):
    kind = "group" if _optional_text(source.get("kind")) == "group" else "layer"
    def layers(key):
        entries = source.get(key, [])
        if not isinstance(entries, list):
            raise DesktopTransferError(f"Transfer {label}.{key} must be a list.")
        result = []
        for index, entry in enumerate(entries):
            entry_label = f"{label}.{key}[{index}]"
            result.append(_photoshop_layer(_mapping(entry, entry_label), manifest_dir, entry_label))
        return tuple(result)

    color = _color(source.get("color"), label)
    clipped = layers("clipped")
    if clipped and kind == "group":
        raise DesktopTransferError(f"Transfer {label}.clipped cannot use a folder as its base.")
    return PhotoshopLayer(
        name=_layer_name(source, "Photoshop Layer"),
        kind=kind,
        color=color,
        png=None if kind == "group" or color is not None
        else _asset_path(source.get("png"), manifest_dir, "source PNG"),
        mask_png=_asset_path(source.get("mask_png"), manifest_dir, "source mask PNG", required=False),
        blend_mode=_optional_text(source.get("blend_mode")) or "normal",
        opacity=_number(source.get("opacity"), 100.0),
        visible=source.get("visible") is not False,
        children=layers("children"),
        clipped=clipped,
    )


def _layer_name(record, default):
    # The mapper sends a layer's name beside its path: a name can hold "/"
    # itself ("Hue/Saturation 1" is Photoshop's default), and the path's last
    # segment was then only "Saturation 1". A mapper built before the field
    # sends the path alone.
    name = record.get("name")
    if isinstance(name, str) and name:
        return name
    logical_path = _optional_text(record.get("path")).replace("\\", "/")
    return logical_path.rsplit("/", 1)[-1] if logical_path else default


def _validate_project(plan, project):
    if not _call_or_attr(project, "is_open", False):
        raise DesktopTransferError("Open the Painter project used by this transfer.")
    if not _call_or_attr(project, "is_in_edition_state", False):
        raise DesktopTransferError("Painter project is still loading or not editable.")

    current_uuid = _call_or_attr(project, "get_uuid")
    if plan.project_uuid and current_uuid is not None:
        if str(current_uuid) != plan.project_uuid:
            # A stale manifest must never mutate another open project merely
            # because an old node UID happens to resolve there as well.
            raise DesktopTransferError(
                "Transfer belongs to a different Painter project. Reopen Bridge "
                "from the intended project."
            )
        return

    current_path = _optional_text(_call_or_attr(project, "file_path"))
    if plan.project_path and current_path:
        if _normalized_path(current_path) != _normalized_path(plan.project_path):
            raise DesktopTransferError(
                "Transfer belongs to a different Painter project. Reopen Bridge "
                "from the intended project."
            )


def _resolve_target(item, plan, painter):
    if item.target_uid is None:
        try:
            stack = painter.textureset.Stack.from_name(plan.texture_set, plan.stack or "")
        except (TypeError, ValueError) as exc:
            raise DesktopTransferError(
                f"Painter texture set {plan.texture_set!r} no longer exists. Refresh Bridge and map again."
            ) from exc
        channel_type = _matching_channel_type(stack, plan.channel)
        channel = _call_or_attr(stack, "all_channels", {}).get(channel_type)
        return item, stack, channel_type, bool(_call_or_attr(channel, "is_color", True))

    try:
        node = painter.layerstack.get_node_by_uid(item.target_uid)
    except (TypeError, ValueError) as exc:
        raise DesktopTransferError(
            f"Painter target for {item.name!r} no longer exists. Refresh Bridge and map again."
        ) from exc

    stack = _call_or_attr(node, "get_stack")
    material = _call_or_attr(stack, "material")
    texture_set_name = _optional_text(material.name)
    stack_name = _optional_text(_call_or_attr(stack, "name"))
    if texture_set_name != plan.texture_set or stack_name != plan.stack:
        raise DesktopTransferError(
            f"Painter target for {item.name!r} moved outside the mapped stack. "
            "Refresh Bridge and map again."
        )

    channel_type = _matching_channel_type(stack, plan.channel)
    channel = _call_or_attr(stack, "all_channels", {}).get(channel_type)
    return item, node, channel_type, bool(_call_or_attr(channel, "is_color", True))


def _matching_channel_type(stack, expected):
    target = _normalized(expected)
    channels = _call_or_attr(stack, "all_channels", {})
    for channel_type in channels:
        if _normalized(getattr(channel_type, "name", channel_type)) == target:
            return channel_type
    available = ", ".join(
        str(getattr(channel_type, "name", channel_type)) for channel_type in channels
    )
    raise DesktopTransferError(
        f"Mapped Painter channel {expected!r} is unavailable. "
        f"Available channels: {available or '(none)'}."
    )


def _insertion_position(item, target_node, layerstack):
    if item.target_uid is None:
        return layerstack.InsertPosition.from_textureset_stack(target_node)
    if item.insertion == "before":
        return layerstack.InsertPosition.above_node(target_node)
    if item.insertion == "after":
        return layerstack.InsertPosition.below_node(target_node)

    children = list(_call_or_attr(target_node, "sub_layers", []))
    if children:
        # A drop into a folder lands at its top in the mapping preview, as it
        # does in Painter itself; targeting the first child keeps Painter's
        # insertion order identical to that preview.
        return layerstack.InsertPosition.above_node(children[0])
    # Folder children live in the Substack; Content only accepts effects.
    return layerstack.InsertPosition.inside_node(
        target_node,
        layerstack.NodeStack.Substack,
    )


def _import_texture(path, resource):
    try:
        return resource.import_project_resource(str(path), resource.Usage.TEXTURE)
    except Exception as exc:
        raise DesktopTransferError(f"Painter could not import texture: {path}") from exc


def _resolve_blending_mode(layerstack, photoshop_mode):
    painter_name = photoshop_to_painter_blend_modes().get(normalized_blend_name(photoshop_mode))
    return getattr(layerstack.BlendingMode, painter_name, None) if painter_name else None


def _asset_path(value, manifest_dir, label, required=True):
    text = _optional_text(value)
    if not text:
        if required:
            raise DesktopTransferError(f"Transfer is missing its {label} path.")
        return None
    path = Path(text)
    if not path.is_absolute():
        path = manifest_dir / path
    path = path.resolve()
    if not path.is_file():
        raise DesktopTransferError(f"Transfer {label} does not exist: {path}")
    return path


def _uid(value, index):
    text = _optional_text(value)
    try:
        return int(text, 16)
    except (TypeError, ValueError) as exc:
        raise DesktopTransferError(
            f"Transfer {index + 1} has an invalid Painter node UID: {text!r}."
        ) from exc


def _decimal_id(value, index):
    text = _optional_text(value)
    try:
        return int(text, 10)
    except (TypeError, ValueError) as exc:
        raise DesktopTransferError(
            f"Transfer {index + 1} has an invalid Photoshop layer id: {text!r}."
        ) from exc


def _color(value, label):
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or len(value) != 3
        or not all(isinstance(item, (int, float)) for item in value)
    ):
        raise DesktopTransferError(f"Transfer {label}.color must be three numbers.")
    return tuple(max(0.0, min(1.0, float(item))) for item in value)


def _index_path(value, index):
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, int) and item >= 0 for item in value):
        raise DesktopTransferError(
            f"Transfer {index + 1} has an invalid Photoshop layer position: {value!r}."
        )
    return tuple(value)


def _mapping(value, label):
    if not isinstance(value, dict):
        raise DesktopTransferError(f"Transfer {label} must be a JSON object.")
    return value


def _required_text(mapping, key, label):
    value = _optional_text(mapping.get(key))
    if not value:
        raise DesktopTransferError(f"Transfer {label} is missing {key}.")
    return value


def _optional_text(value):
    return str(value).strip() if value is not None else ""


def _integer(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _number(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _normalized(value):
    return "".join(
        character.casefold()
        for character in str(value or "")
        if character.isalnum()
    )


def _normalized_path(value):
    return os.path.normcase(os.path.abspath(str(value)))


def _call_or_attr(obj, name, default=None):
    value = getattr(obj, name, default)
    return value() if callable(value) else value
