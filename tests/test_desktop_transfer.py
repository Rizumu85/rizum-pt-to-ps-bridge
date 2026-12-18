import json
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from sp_plugin.rizum_sp_to_ps.desktop_transfer import (
    DesktopTransferError,
    apply_transfer_plan,
    load_transfer_plan,
)


class _NamedValue:
    def __init__(self, name):
        self.name = name


class _Stack:
    def __init__(self, channel):
        self._channel = channel

    def material(self):
        return SimpleNamespace(name="M_body")

    def name(self):
        return ""

    def all_channels(self):
        return {self._channel: object()}


class _TargetNode:
    def __init__(self, stack):
        self._stack = stack

    def get_stack(self):
        return self._stack


class _FillNode:
    def __init__(self):
        self.name = ""
        self.active_channels = set()
        self.sources = []
        self.visible = None
        self.opacity = None
        self.blending_mode = None
        self.mask_background = None
        self.projection = None

    def set_projection_parameters(self, params):
        self.projection = params

    def set_name(self, value):
        self.name = value

    def set_source(self, channel, source):
        self.sources.append((channel, source))
        self.reference = mock.Mock(alpha_matte=None)
        return self.reference

    def set_visible(self, value):
        self.visible = value

    def set_opacity(self, value, channel):
        self.opacity = (value, channel)

    def set_blending_mode(self, mode, channel):
        self.blending_mode = (mode, channel)

    def add_mask(self, background):
        self.mask_background = background


class _ScopedModification:
    names = []

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.names.append(self.name)

    def __exit__(self, _type, _value, _traceback):
        return False


class _LayerStack:
    def __init__(self, target):
        self.target = target
        self.fills = []
        self.groups = []
        self.anchors = []
        self.deleted = []
        self.ScopedModification = _ScopedModification
        self.InsertPosition = SimpleNamespace(
            above_node=lambda node: ("above", node),
            below_node=lambda node: ("below", node),
            inside_node=lambda node, stack: ("inside", node, stack),
        )
        self.NodeStack = SimpleNamespace(Content="content", Mask="mask", Substack="substack")
        self.UVWrapMode = SimpleNamespace(RepeatNone="none")
        self.UVProjectionParams = self.UVTransformationParams = SimpleNamespace
        self.MaskBackground = SimpleNamespace(Black="black")
        self.BlendingMode = SimpleNamespace(Normal="normal", Overlay="overlay", Multiply="multiply", Passthrough="passthrough")

    def delete_node(self, node):
        self.deleted.append(node)

    def get_node_by_uid(self, uid):
        if uid != 0x1A:
            raise ValueError(uid)
        return self.target

    def insert_fill(self, position):
        fill = _FillNode()
        fill.position = position
        self.fills.append(fill)
        return fill

    def insert_group(self, position):
        group = _FillNode()
        group.position = position
        self.groups.append(group)
        return group

    def insert_anchor_point_effect(self, position, name):
        anchor = SimpleNamespace(position=position, name=name)
        self.anchors.append(anchor)
        return anchor


class _Resource:
    class Usage:
        TEXTURE = "texture"

    def __init__(self):
        self.imported = []

    def import_project_resource(self, path, usage):
        self.imported.append((path, usage))
        return SimpleNamespace(identifier=lambda: f"resource:{Path(path).name}")


class DesktopTransferTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.layer_png = self.root / "paint.png"
        self.mask_png = self.root / "paint_mask.png"
        self.layer_png.write_bytes(b"png")
        self.mask_png.write_bytes(b"mask")
        self.manifest = self.root / "desktop_transfer.json"
        self.manifest.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "request_type": "desktop_transfer",
                    "photoshop": {
                        "document": {
                            "id": 42,
                            "name": "example.psd",
                            "path": "C:/projects/example.psd",
                        },
                    },
                    "painter": {
                        "document": {
                            "uuid": "project-1",
                            "path": "C:/projects/example.spp",
                        },
                        "context": {
                            "texture_set": "M_body",
                            "stack": "",
                            "channel": "BaseColor",
                        },
                    },
                    "transfers": [
                        {
                            "order": 0,
                            "direction": "photoshop_to_painter",
                            "insertion": "after",
                            "source": {
                                "host": "photoshop",
                                "kind": "pixel",
                                "path": "Retouch/Paint edit",
                                "png": str(self.layer_png),
                                "mask_png": str(self.mask_png),
                                "blend_mode": "overlay",
                                "opacity": 65,
                                "visible": False,
                            },
                            "target": {
                                "host": "substance_painter",
                                "id": "1a",
                                "kind": "PaintLayer",
                                "path": "Working",
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_tiled_images_and_masks_in_a_folder_are_projected_once(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        transfer = payload["transfers"][0]
        transfer["source"] = {"kind": "group", "host": "photoshop", "mask_png": str(self.mask_png),
                              "children": [transfer["source"]]}
        for tile in (None, {"u": 2, "v": 1, "udim": 1013}):
            if tile:
                payload["painter"]["context"]["uv_tile"] = tile
            self.manifest.write_text(json.dumps(payload), encoding="utf-8")
            stack = _LayerStack(_TargetNode(_Stack(_NamedValue("BaseColor"))))
            apply_transfer_plan(load_transfer_plan(self.manifest), self.painter(stack))
            self.assertEqual(len(stack.fills), 3)
            for fill in stack.fills:
                if tile:
                    self.assertIsNotNone(fill.projection)
                    self.assertEqual(fill.projection.uv_wrapping_mode, "none")
                    self.assertEqual(fill.projection.uv_transformation.offset, [2, 1])
                else:
                    self.assertIsNone(fill.projection)

    def test_transfer_rejects_inconsistent_tile_coordinates(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["painter"]["context"]["uv_tile"] = {"u": 0, "v": 1, "udim": 1001}
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(DesktopTransferError, "uv_tile"):
            load_transfer_plan(self.manifest)

    def test_plan_preserves_painter_address_and_photoshop_layer_state(self):
        plan = load_transfer_plan(self.manifest)

        self.assertEqual(plan.texture_set, "M_body")
        self.assertEqual(plan.channel, "BaseColor")
        self.assertEqual(plan.painter_imports[0].target_uid, 0x1A)
        layer = plan.painter_imports[0].layer
        self.assertEqual(layer.name, "Paint edit")
        self.assertEqual(layer.blend_mode, "overlay")
        self.assertEqual(layer.opacity, 65)
        self.assertFalse(layer.visible)
        self.assertEqual(plan.photoshop_exports, ())

    def test_apply_creates_one_channel_fill_and_a_bitmap_mask(self):
        plan = load_transfer_plan(self.manifest)
        channel = _NamedValue("BaseColor")
        stack = _Stack(channel)
        layerstack = _LayerStack(_TargetNode(stack))
        resource = _Resource()
        painter = SimpleNamespace(
            project=SimpleNamespace(
                is_open=lambda: True,
                is_in_edition_state=lambda: True,
                get_uuid=lambda: "project-1",
                file_path=lambda: "C:/projects/example.spp",
            ),
            layerstack=layerstack,
            resource=resource,
        )

        progress = []
        result = apply_transfer_plan(plan, painter, progress_callback=progress.append)
        # Textures and the layer insert are one step with one count.
        counted = [event for event in progress if "total" in event]
        self.assertEqual({event["total"] for event in counted}, {3})
        self.assertEqual([event["completed"] for event in counted], sorted(event["completed"] for event in counted))
        self.assertEqual(counted[-1]["completed"], 3)
        self.assertNotIn("total", progress[-1])
        self.assertEqual({event["stage"] for event in progress}, {"import"})
        self.assertTrue(any(event["message"].startswith("Texture “") for event in progress))

        self.assertEqual(result.count, 1)
        self.assertEqual(len(layerstack.fills), 2)
        layer, mask = layerstack.fills
        self.assertEqual(layer.name, "Paint edit")
        self.assertEqual(layer.active_channels, {channel})
        self.assertEqual(layer.sources, [(channel, "resource:paint.png")])
        self.assertEqual(layer.opacity, (0.65, channel))
        self.assertEqual(layer.blending_mode, ("overlay", channel))
        self.assertFalse(layer.visible)
        self.assertEqual(layer.mask_background, "black")
        self.assertEqual(mask.sources, [(None, "resource:paint_mask.png")])
        self.assertEqual(
            _ScopedModification.names[-1],
            "PT Bridge: import Photoshop layers",
        )

    def test_before_inserts_above_the_target_so_a_list_top_is_reachable(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["insertion"] = "before"
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        target = _TargetNode(_Stack(_NamedValue("BaseColor")))
        layerstack = _LayerStack(target)
        painter = SimpleNamespace(
            project=SimpleNamespace(
                is_open=lambda: True,
                is_in_edition_state=lambda: True,
                get_uuid=lambda: "project-1",
            ),
            layerstack=layerstack,
            resource=_Resource(),
        )

        apply_transfer_plan(load_transfer_plan(self.manifest), painter)

        self.assertEqual(layerstack.fills[0].position, ("above", target))

    def test_the_photoshop_request_says_whether_to_apply_layer_masks(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer

        for setting in (False, True):
            prepared = SimpleNamespace(
                plan=SimpleNamespace(photoshop_exports=(), channel="BaseColor", photoshop_document={}),
                rendered=(),
                points=(),
                settings={"apply_layer_masks": setting},
                output_dir=self.root,
            )
            with mock.patch.object(desktop_transfer.photoshop_automation, "write_photoshop_transfer_launcher"):
                desktop_transfer._write_transfer_request(prepared)
            request = json.loads((self.root / "photoshop_transfer.json").read_text(encoding="utf-8"))
            self.assertIs(request["apply_layer_masks"], setting)

    def test_only_a_replacing_apply_asks_photoshop_to_back_up_the_file(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer

        for replace in (False, True):
            prepared = SimpleNamespace(
                plan=SimpleNamespace(
                    photoshop_exports=(SimpleNamespace(replace=replace),),
                    channel="BaseColor", photoshop_document={},
                ),
                rendered=(), points=(), settings={}, output_dir=self.root,
            )
            with mock.patch.object(desktop_transfer.photoshop_automation, "write_photoshop_transfer_launcher"), \
                    mock.patch.object(desktop_transfer.exporter, "session_dir", return_value=self.root / "session"):
                desktop_transfer._write_transfer_request(prepared)
            request = json.loads((self.root / "photoshop_transfer.json").read_text(encoding="utf-8"))
            # Outside the Apply's folder, which the next Apply removes.
            expected = str(self.root / "session" / "photoshop_backup") if replace else None
            self.assertEqual(request.get("backup_dir"), expected)

    def test_photoshop_follows_the_match_and_hears_when_painter_is_done(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer

        point = SimpleNamespace(key="0", items=(0,), target_name="Base")
        prepared = SimpleNamespace(
            plan=SimpleNamespace(channel="BaseColor"), points=(point,), rendered=({"build_request": {}},),
            settings={}, output_dir=self.root / "match", painter=None,
        )
        progress = prepared.output_dir / desktop_transfer.MATCH_PROGRESS_FILE
        with mock.patch.object(desktop_transfer.painter_look, "rewrite_insertion"):
            desktop_transfer._rewrite_inserts(prepared, {"success": True, "backdrops": [{"key": "0", "png": None}]})
        self.assertEqual(json.loads(progress.read_text(encoding="utf-8")), {"completed": 1, "total": 1, "done": False})

        # A failed Apply still ends the wait, or Photoshop would sit two minutes.
        with self.assertRaises(DesktopTransferError):
            desktop_transfer.finish_transfer(prepared, backdrop_result={"success": False, "errors": []})
        self.assertFalse(progress.exists())

    def _stack_top_manifest(self, **changes):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["insertion"] = "inside"
        payload["transfers"][0]["target"] = {"host": "substance_painter", "id": "", "kind": "stack", "path": ""}
        payload["transfers"][0].update(changes)
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

    def test_a_texture_set_without_layers_takes_the_layer_at_the_top_of_its_stack(self):
        self._stack_top_manifest()
        plan = load_transfer_plan(self.manifest)
        self.assertIsNone(plan.painter_imports[0].target_uid)
        channel = _NamedValue("BaseColor")
        stack = _Stack(channel)
        layerstack = _LayerStack(_TargetNode(stack))
        layerstack.InsertPosition.from_textureset_stack = lambda value: ("top", value)
        asked = []
        painter = SimpleNamespace(
            project=SimpleNamespace(
                is_open=lambda: True,
                is_in_edition_state=lambda: True,
                get_uuid=lambda: "project-1",
            ),
            textureset=SimpleNamespace(Stack=SimpleNamespace(
                from_name=lambda texture_set, stack_name="": asked.append((texture_set, stack_name)) or stack,
            )),
            layerstack=layerstack,
            resource=_Resource(),
        )

        apply_transfer_plan(plan, painter)

        self.assertEqual(asked, [("M_body", "")])
        self.assertEqual(layerstack.fills[0].position, ("top", stack))
        self.assertEqual(layerstack.fills[0].active_channels, {channel})
        self.assertEqual(layerstack.deleted, [])

    def test_the_top_of_a_stack_takes_a_layer_inside_and_from_photoshop_only(self):
        for changes in ({"insertion": "after"}, {"replace": True}):
            with self.subTest(changes=changes):
                self._stack_top_manifest(**changes)
                with self.assertRaises(DesktopTransferError):
                    load_transfer_plan(self.manifest)

    def test_inside_an_empty_folder_inserts_into_its_substack(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["insertion"] = "inside"
        payload["transfers"][0]["target"]["kind"] = "GroupLayer"
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        target = _TargetNode(_Stack(_NamedValue("BaseColor")))
        target.sub_layers = lambda: []
        layerstack = _LayerStack(target)
        painter = SimpleNamespace(
            project=SimpleNamespace(
                is_open=lambda: True,
                is_in_edition_state=lambda: True,
                get_uuid=lambda: "project-1",
            ),
            layerstack=layerstack,
            resource=_Resource(),
        )

        apply_transfer_plan(load_transfer_plan(self.manifest), painter)

        self.assertEqual(layerstack.fills[0].position, ("inside", target, "substack"))

    def test_inside_a_folder_lands_above_its_first_layer(self):
        # The top of the folder, where Painter's own drop puts a layer and
        # where the mapping preview shows it.
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["insertion"] = "inside"
        payload["transfers"][0]["target"]["kind"] = "GroupLayer"
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        target = _TargetNode(_Stack(_NamedValue("BaseColor")))
        target.sub_layers = lambda: ["first child", "last child"]
        layerstack = _LayerStack(target)

        apply_transfer_plan(load_transfer_plan(self.manifest), self.painter(layerstack))

        self.assertEqual(layerstack.fills[0].position, ("above", "first child"))

    def replace_plan(self, insertion="before"):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0].update({"insertion": insertion, "replace": True})
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        return load_transfer_plan(self.manifest)

    def test_replace_deletes_the_painter_layer_after_the_new_one_is_in(self):
        target = _TargetNode(_Stack(_NamedValue("BaseColor")))
        layerstack = _LayerStack(target)

        apply_transfer_plan(self.replace_plan(), self.painter(layerstack))

        self.assertEqual(layerstack.fills[0].position, ("above", target))
        self.assertEqual(layerstack.deleted, [target])

    def test_a_failed_insert_deletes_nothing(self):
        target = _TargetNode(_Stack(_NamedValue("BaseColor")))
        layerstack = _LayerStack(target)
        layerstack.insert_fill = mock.Mock(side_effect=RuntimeError("Painter refused the layer"))

        with self.assertRaises(RuntimeError):
            apply_transfer_plan(self.replace_plan(), self.painter(layerstack))

        self.assertEqual(layerstack.deleted, [])

    def test_replace_is_refused_for_a_drop_into_a_folder(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0].update({"insertion": "inside", "replace": True})
        payload["transfers"][0]["target"]["kind"] = "GroupLayer"
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaisesRegex(Exception, "cannot replace the group"):
            load_transfer_plan(self.manifest)

    def test_plan_preserves_painter_to_photoshop_direction_and_native_ids(self):
        reverse_manifest = self.root / "reverse_transfer.json"
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"] = [
            {
                "order": 0,
                "direction": "painter_to_photoshop",
                "insertion": "after",
                "source": {
                    "host": "substance_painter",
                    "id": "2b",
                    "kind": "FillLayer",
                    "path": "Working/Recolor",
                    "blend_mode": "COLOR",
                    "opacity": 72,
                    "visible": True,
                },
                "target": {
                    "host": "photoshop",
                    "id": "101",
                    "kind": "pixel",
                    "path": "Retouch",
                },
            }
        ]
        reverse_manifest.write_text(json.dumps(payload), encoding="utf-8")

        plan = load_transfer_plan(reverse_manifest)

        self.assertEqual(plan.painter_imports, ())
        self.assertEqual(plan.photoshop_exports[0].source_uid, 0x2B)
        self.assertEqual(plan.photoshop_exports[0].target_layer_id, 101)
        self.assertEqual(plan.photoshop_exports[0].name, "Recolor")

    def test_painter_renders_for_the_psd_at_the_applys_render_scale(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["render_scale"] = 2
        payload["painter"]["context"]["uv_tile"] = {"u": 1, "v": 0, "udim": 1002}
        payload["photoshop"]["document"].update({"width": 2048, "height": 2048})
        payload["transfers"] = [{
            "order": 0, "direction": "painter_to_photoshop", "insertion": "after",
            "source": {"host": "substance_painter", "id": "2b", "kind": "FillLayer", "path": "Recolor"},
            "target": {"host": "photoshop", "id": "101", "kind": "pixel", "path": "Retouch"},
        }]
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        plan = load_transfer_plan(self.manifest)
        self.assertEqual(plan.render_scale, 2)

        from sp_plugin.rizum_sp_to_ps import desktop_transfer
        node = {"name": "Recolor", "asset": {"path": str(self.layer_png)}, "opacity": {"BaseColor": 1.0}}
        rendered = [{"png": str(self.layer_png), "mask_png": None, "children": [],
                     "build_request": {"layers": [node]}}]
        settings = {"dilation": 3}
        with mock.patch.object(desktop_transfer.exporter, "export_desktop_nodes", return_value=rendered) as export:
            output_dir = self.root / "work"
            rendered = desktop_transfer._render_photoshop_items(plan, settings, output_dir)
        launch = desktop_transfer._write_transfer_request(desktop_transfer.PreparedTransfer(
            plan=plan, painter=None, settings=settings, rendered=tuple(rendered), output_dir=output_dir,
        ))
        self.assertEqual(export.call_args.args[1]["uv_tile"], payload["painter"]["context"]["uv_tile"])
        settings = export.call_args.args[3]
        self.assertEqual(settings["render_scale"], 2)
        self.assertEqual(settings["psd_resolution"], [2048, 2048])
        # Photoshop measures where Place lands with a probe the PSD's size.
        request = json.loads(Path(launch.request_path).read_text(encoding="utf-8"))
        from PySide6 import QtGui
        probe = QtGui.QImage(request["placement_probe"])
        self.assertEqual((probe.width(), probe.height()), (2048, 2048))

    def test_cancel_and_retry_never_share_photoshop_work(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer as transfer

        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"] = [{
            "direction": "painter_to_photoshop", "insertion": "after",
            "source": {"host": "substance_painter", "id": "2b", "kind": "FillLayer"},
            "target": {"host": "photoshop", "id": "101", "kind": "pixel"},
        }]
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        def render(directory, *_args, **_kwargs):
            directory.mkdir(parents=True)
            png = directory / "layer.png"
            png.write_bytes(b"png")
            return [{"png": str(png), "build_request": {"layers": [{"asset": {"path": str(png)}}]}}]

        with mock.patch.object(transfer.exporter, "export_desktop_nodes", side_effect=render):
            first = transfer.begin_transfer(self.manifest, painter=self.painter(None))
            second = transfer.begin_transfer(self.manifest, painter=self.painter(None))
            self.assertNotEqual(first.output_dir, second.output_dir)
            self.assertFalse(second.backdrop_launch.result_path.exists())
            self.assertFalse((second.output_dir / transfer.MATCH_PROGRESS_FILE).exists())
            for prepared in (first, second):
                for launch in (prepared.backdrop_launch, transfer._write_transfer_request(prepared)):
                    for path in (launch.request_path, launch.launcher_path, launch.progress_path, launch.result_path):
                        self.assertEqual(path.parent, prepared.output_dir)
                    self.assertIn(json.dumps(str(launch.request_path)), launch.launcher_path.read_text(encoding="utf-8"))
            first.backdrop_launch.result_path.write_text("late", encoding="utf-8")
            (first.output_dir / "backdrop_0.png").write_bytes(b"late")
            transfer.release_backdrop_script(first)
            self.assertFalse(first.output_dir.exists())
            self.assertTrue(second.backdrop_launch.request_path.exists())
            self.assertFalse(second.backdrop_launch.result_path.exists())
            self.assertFalse((second.output_dir / "backdrop_0.png").exists())
            with self.assertRaises(transfer.exporter.ExportCancelled):
                transfer.begin_transfer(self.manifest, painter=self.painter(None), cancelled=lambda: True)
            self.assertEqual([path for path in self.root.iterdir() if path.is_dir()], [second.output_dir])

    def test_cancel_after_the_render_stops_before_painter_is_edited(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer, exporter

        painter = SimpleNamespace(project=SimpleNamespace(
            is_open=lambda: True, is_in_edition_state=lambda: True,
            get_uuid=lambda: "project-1", file_path=lambda: "C:/projects/example.spp",
        ))
        with mock.patch.object(desktop_transfer, "apply_transfer_plan") as apply:
            with self.assertRaises(exporter.ExportCancelled):
                desktop_transfer.begin_transfer(self.manifest, painter=painter, cancelled=lambda: True)
            prepared = desktop_transfer.begin_transfer(self.manifest, painter=painter)
            with self.assertRaises(exporter.ExportCancelled):
                desktop_transfer.finish_transfer(prepared, cancelled=lambda: True)
        apply.assert_not_called()

    def test_replacing_from_below_also_excludes_the_target_from_inserts_above(self):
        from sp_plugin.rizum_sp_to_ps import desktop_transfer

        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"] = [
            {
                "direction": "painter_to_photoshop", "insertion": placement, "replace": replace,
                "source": {"host": "substance_painter", "id": uid, "kind": "FillLayer"},
                "target": {"host": "photoshop", "id": 3, "kind": "layer", "name": "Old"},
            }
            for uid, placement, replace in [("a", "before", False), ("b", "after", True), ("c", "after", False)]
        ]
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        points = desktop_transfer._insertion_points(load_transfer_plan(self.manifest))
        self.assertEqual(len(points), 1)
        self.assertTrue(points[0].replace)
        self.assertEqual(points[0].items, (0, 2, 1))

    def test_photoshop_target_without_layer_id_is_addressed_by_position(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"] = [{
            "order": 0, "direction": "painter_to_photoshop", "insertion": "after",
            "source": {"host": "substance_painter", "id": "2b", "kind": "FillLayer", "path": "Recolor"},
            "target": {"host": "photoshop", "id": None, "kind": "layer", "path": "Paint/Base", "index_path": [0, 1]},
        }]
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

        item = load_transfer_plan(self.manifest).photoshop_exports[0]

        self.assertIsNone(item.target_layer_id)
        self.assertEqual(item.target_index_path, (0, 1))
        self.assertEqual(item.target_name, "Base")

    def test_a_layer_name_holding_a_slash_arrives_whole(self):
        # "Hue/Saturation 1" is Photoshop's default name for that layer; the
        # last segment of its path is only "Saturation 1".
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["source"].update({"name": "Hue/Saturation 1", "path": "Retouch/Hue/Saturation 1"})
        payload["transfers"].append({
            "order": 1, "direction": "painter_to_photoshop", "insertion": "before",
            "source": {
                "host": "substance_painter", "id": "2b", "kind": "FillLayer",
                "name": "Light/Dark", "path": "Folder/Light/Dark",
            },
            "target": {
                "host": "photoshop", "id": None, "kind": "layer",
                "name": "Hue/Saturation 1", "path": "Paint/Hue/Saturation 1", "index_path": [0, 1],
            },
        })
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

        plan = load_transfer_plan(self.manifest)

        self.assertEqual(plan.painter_imports[0].layer.name, "Hue/Saturation 1")
        self.assertEqual(plan.photoshop_exports[0].name, "Light/Dark")
        self.assertEqual(plan.photoshop_exports[0].target_name, "Hue/Saturation 1")

    def painter(self, layerstack):
        return SimpleNamespace(
            project=SimpleNamespace(
                is_open=lambda: True,
                is_in_edition_state=lambda: True,
                get_uuid=lambda: "project-1",
            ),
            layerstack=layerstack,
            resource=_Resource(),
        )

    def test_photoshop_folder_becomes_a_painter_folder_of_its_layers(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        source = payload["transfers"][0]["source"]
        payload["transfers"][0]["source"] = {
            "host": "photoshop", "kind": "group", "path": "Retouch", "png": None,
            "mask_png": str(self.mask_png), "blend_mode": "pass through", "opacity": 80,
            "visible": True,
            "children": [
                {**source, "path": "Retouch/Top", "mask_png": None},
                {**source, "path": "Retouch/Bottom", "mask_png": None},
            ],
        }
        payload["warnings"] = ["Levels: Adjustment layer · not supported, skipped."]
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        channel = _NamedValue("BaseColor")
        target = _TargetNode(_Stack(channel))
        layerstack = _LayerStack(target)

        plan = load_transfer_plan(self.manifest)
        apply_transfer_plan(plan, self.painter(layerstack))

        folder = layerstack.groups[0]
        self.assertEqual(folder.name, "Retouch")
        self.assertEqual(folder.position, ("below", target))
        self.assertEqual(folder.blending_mode, ("passthrough", channel))
        self.assertEqual(folder.opacity, (0.8, channel))
        self.assertEqual(folder.mask_background, "black")
        mask, top, bottom = layerstack.fills
        self.assertEqual(mask.sources, [(None, "resource:paint_mask.png")])
        self.assertEqual(top.name, "Top")
        self.assertEqual(top.position, ("inside", folder, "substack"))
        self.assertEqual(bottom.name, "Bottom")
        self.assertEqual(bottom.position, ("below", top))
        self.assertEqual(plan.warnings, ("Levels: Adjustment layer · not supported, skipped.",))

    def test_photoshop_colour_fill_stays_an_editable_colour(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        source = payload["transfers"][0]["source"]
        source.update({"png": None, "mask_png": None, "color": [1.0, 0.5, 0.0]})
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        for is_color, space in ((True, "srgb"), (False, "working")):
            channel = _NamedValue("BaseColor")
            stack = _Stack(channel)
            stack.all_channels = lambda: {channel: SimpleNamespace(is_color=lambda: is_color)}
            layerstack = _LayerStack(_TargetNode(stack))
            painter = self.painter(layerstack)
            painter.colormanagement = SimpleNamespace(
                GenericColorSpace=SimpleNamespace(sRGB="srgb", Working="working"),
                Color=lambda *values: values,
            )

            apply_transfer_plan(load_transfer_plan(self.manifest), painter)

            self.assertEqual(layerstack.fills[0].sources, [(channel, (1.0, 0.5, 0.0, space))])
            self.assertEqual(painter.resource.imported, [])

    def test_clipped_layers_share_named_content_and_mask_anchors_in_stacking_order(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        base = payload["transfers"][0]["source"]
        upper_png = self.root / "upper.png"
        upper_png.write_bytes(b"upper")
        upper_mask = self.root / "upper_mask.png"
        upper_mask.write_bytes(b"upper mask")
        base["clipped"] = [
            {"name": "Lower", "png": str(self.layer_png)},
            {"name": "Upper", "png": str(upper_png), "mask_png": str(upper_mask)},
        ]
        payload["transfers"][0]["source"] = {
            "host": "photoshop", "kind": "group", "name": "Group",
            "children": [base, {"name": "Sibling", "png": str(self.layer_png)}],
        }
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        channel = _NamedValue("BaseColor")
        layerstack = _LayerStack(_TargetNode(_Stack(channel)))
        painter = self.painter(layerstack)
        painter.source = SimpleNamespace(AlphaMatte=SimpleNamespace(ExtractAlpha="extract-alpha"))
        painter.levels = SimpleNamespace(LevelsParamsMono=dict)

        apply_transfer_plan(load_transfer_plan(self.manifest), painter)

        base, mask, lower, lower_clip, lower_mask, upper, own_mask, upper_clip, upper_mask, sibling = layerstack.fills
        content_anchor, mask_anchor = layerstack.anchors
        self.assertEqual(mask.position, ("inside", base, "mask"))
        self.assertEqual(content_anchor.position, ("inside", base, "content"))
        self.assertEqual(content_anchor.name, "Clipping Mask")
        self.assertEqual(mask_anchor.position, ("inside", base, "mask"))
        self.assertEqual(mask_anchor.name, "Clipping Mask (mask)")
        self.assertEqual(lower.position, ("above", base))
        self.assertEqual(upper.position, ("above", lower))
        self.assertEqual(sibling.position, ("below", base))
        self.assertEqual(lower.mask_background, "black")
        self.assertIsNone(lower_clip.blending_mode)
        self.assertEqual(upper.sources, [(channel, "resource:upper.png")])
        self.assertEqual(own_mask.position, ("inside", upper, "mask"))
        self.assertEqual(own_mask.sources, [(None, "resource:upper_mask.png")])
        self.assertEqual(upper_clip.blending_mode, ("multiply", None))
        for layer, content_fill, mask_fill in ((lower, lower_clip, lower_mask), (upper, upper_clip, upper_mask)):
            self.assertEqual(content_fill.position, ("inside", layer, "mask"))
            self.assertEqual(content_fill.name, "Clipping Mask")
            self.assertEqual(content_fill.sources, [(None, content_anchor)])
            self.assertEqual(content_fill.reference.alpha_matte, "extract-alpha")
            self.assertEqual(mask_fill.position, ("inside", layer, "mask"))
            self.assertEqual(mask_fill.name, "Clipping Mask (mask)")
            self.assertEqual(mask_fill.sources, [(None, mask_anchor)])
            self.assertIsNone(mask_fill.reference.alpha_matte)
            self.assertEqual(mask_fill.blending_mode, ("multiply", None))
            for fill in (content_fill, mask_fill):
                fill.reference.set_levels.assert_called_once_with({"input_max": 0.2, "clamp": True})

    def test_unmasked_base_only_exposes_content_alpha(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        payload["transfers"][0]["source"].update(mask_png=None, clipped=[{"png": str(self.layer_png)}])
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")
        layerstack = _LayerStack(_TargetNode(_Stack(_NamedValue("BaseColor"))))
        painter = self.painter(layerstack)
        painter.source = SimpleNamespace(AlphaMatte=SimpleNamespace(ExtractAlpha="extract-alpha"))
        painter.levels = SimpleNamespace(LevelsParamsMono=dict)

        apply_transfer_plan(load_transfer_plan(self.manifest), painter)

        base, clipped, fill = layerstack.fills
        anchor, = layerstack.anchors
        self.assertIsNone(base.mask_background)
        self.assertEqual(anchor.position, ("inside", base, "content"))
        self.assertEqual(anchor.name, "Clipping Mask")
        self.assertEqual(fill.position, ("inside", clipped, "mask"))
        self.assertEqual(fill.sources, [(None, anchor)])

    def test_manifest_rejects_invalid_clipping_before_editing_painter(self):
        payload = json.loads(self.manifest.read_text(encoding="utf-8"))
        source = payload["transfers"][0]["source"]
        for changes, error in [
            ({"clipped": {}}, "must be a list"),
            ({"clipped": [42]}, "must be a JSON object"),
            ({"clipped": [{"png": str(self.layer_png)}], "kind": "group"}, "cannot use a folder as its base"),
        ]:
            with self.subTest(changes=changes):
                source.update(changes)
                self.manifest.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(DesktopTransferError, error):
                    load_transfer_plan(self.manifest)

    def test_missing_source_png_is_rejected_before_painter_import(self):
        self.layer_png.unlink()

        with self.assertRaisesRegex(DesktopTransferError, "does not exist"):
            load_transfer_plan(self.manifest)


if __name__ == "__main__":
    unittest.main()
