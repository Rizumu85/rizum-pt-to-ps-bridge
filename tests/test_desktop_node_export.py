import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from sp_plugin.rizum_sp_to_ps import exporter


class DesktopNodeExportTests(unittest.TestCase):
    def export(self, layer, render, tile=None):
        """Run export_desktop_nodes on one preview layer; render(node, png_dir) writes assets."""
        preview = {
            "texture_set": "M_body",
            "stack": "",
            "channel": "BaseColor",
            "udim": 1001,
            "layers": [layer],
        }
        previews = [preview]
        if tile:
            previews.append({**preview, "udim": 1012, "layers": [{**layer, "name": "Second"}]})
        captured = {}

        def build_request(item_preview, bundle, settings):
            captured["node"] = deepcopy(item_preview["layers"][0])
            captured["settings"] = dict(settings)
            node = deepcopy(item_preview["layers"][0])
            render(node, Path(bundle) / "png")
            return {"layers": [node]}

        def export_assets(request, **_kwargs):
            def write(node):
                for key in ("asset", "mask_asset"):
                    if node.get(key):
                        Path(node[key]["path"]).write_bytes(b"png")
                for child in node.get("children") or []:
                    write(child)
            write(request["layers"][0])

        closer = SimpleNamespace(close=lambda: None)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
            exporter, "_load_painter_modules", return_value={}
        ), mock.patch.object(
            exporter, "_iter_stack_records", return_value=[]
        ), mock.patch.object(
            exporter, "_build_export_requests", return_value=previews
        ), mock.patch.object(
            exporter, "build_request_from_preview", side_effect=build_request
        ), mock.patch.object(
            exporter, "export_request_assets", side_effect=export_assets
        ), mock.patch.object(
            exporter, "_plan_asset_work", return_value=([], [], [], 0, 0)
        ), mock.patch.object(
            exporter.stack_node_export, "StackNodeExporter", return_value=closer
        ), mock.patch.object(
            exporter.geometry_mask, "GeometryMaskBaker", return_value=closer
        ):
            result = exporter.export_desktop_nodes(
                directory,
                {"texture_set": "M_body", "stack": "", "channel": "BaseColor", "uv_tile": tile},
                [layer["uid_hex"]],
                {"channels": ["Normal"], "export_uv_map": True},
            )
            # A transfer inserts into an existing PSD: no UV wireframe to draw.
            self.assertNotIn("export_uv_map", captured["settings"])
            return captured["node"], result

    def test_render_uses_the_mapped_tile_and_refuses_a_removed_one(self):
        layer = {"uid_hex": "2c", "name": "First"}

        def render(node, png):
            node["asset"] = {"path": str(png / "layer.png")}

        with self.subTest("mapped"):
            node, _ = self.export(layer, render, {"u": 1, "v": 1, "udim": 1012})
            self.assertEqual(node["name"], "Second")
        with self.subTest("removed"), self.assertRaisesRegex(ValueError, "1013"):
            self.export(layer, render, {"u": 2, "v": 1, "udim": 1013})

    def test_apply_never_traverses_an_unrelated_texture_set(self):
        other = SimpleNamespace(name="Other", all_stacks=mock.Mock(return_value=[]))
        modules = {
            "textureset": SimpleNamespace(all_texture_sets=lambda: [other]),
            "layerstack": object(), "project": object(),
        }
        with mock.patch.object(exporter, "_load_painter_modules", return_value=modules):
            with self.assertRaisesRegex(ValueError, "mapped texture set"):
                exporter.export_desktop_nodes(".", {"texture_set": "Body", "channel": "BaseColor"}, ["1"])
        other.all_stacks.assert_not_called()

    def test_group_crosses_as_a_folder_of_its_layers(self):
        layer = {
            "uid_hex": "2b", "name": "Working", "kind": "GroupLayer", "bake_policy": "native",
            "ps_blend_mode": "PASSTHROUGH", "opacity": {"BaseColor": 1.0},
            "children": [
                {"uid_hex": "2c", "name": "Top", "ps_blend_mode": "MULTIPLY", "opacity": {"BaseColor": 0.5}},
                {"uid_hex": "2e", "name": "Bottom", "visible": False},
            ],
            "content_effects": [],
            "mask_effects": [],
        }

        def render(node, png):
            node["mask_asset"] = {"path": str(png / "group_mask.png")}
            for child in node["children"]:
                child["asset"] = {"path": str(png / f"{child['uid_hex']}.png")}

        node, result = self.export(layer, render)

        self.assertEqual(node["bake_policy"], "native")
        self.assertEqual([child["name"] for child in node["children"]], ["Top", "Bottom"])
        group = result[0]
        self.assertEqual(group["kind"], "group")
        self.assertIsNone(group["png"])
        self.assertTrue(group["mask_png"].endswith("group_mask.png"))
        top, bottom = group["children"]
        self.assertEqual((top["name"], top["kind"], top["blend_mode"], top["opacity"]), ("Top", "layer", "MULTIPLY", 50.0))
        self.assertTrue(top["png"].endswith("2c.png"))
        self.assertFalse(bottom["visible"])

    def test_single_layer_still_crosses_as_its_rendered_pixels(self):
        layer = {
            "uid_hex": "2c", "name": "Paint", "bake_policy": "hidden",
            "content_effects": [{"uid_hex": "2d", "name": "Effect"}], "mask_effects": [],
        }

        def render(node, png):
            node["asset"] = {"path": str(png / "layer.png")}

        node, result = self.export(layer, render)

        self.assertEqual(node["bake_policy"], "bake")
        self.assertEqual(node["content_effects"], [])
        self.assertEqual(result[0]["kind"], "layer")
        self.assertTrue(result[0]["png"].endswith("layer.png"))
        self.assertEqual(result[0]["children"], [])

    def test_a_layer_outside_the_channel_says_so(self):
        # "No visible pixels" sent the owner of a fill layer looking for
        # pixels, when the layer simply had this channel switched off.
        layer = {"uid_hex": "2c", "name": "Rough", "active_channels": ["Roughness"]}
        with self.assertRaisesRegex(RuntimeError, "'Rough' has no content in the BaseColor channel"):
            self.export(layer, lambda _node, _png: None)

    def test_group_with_nothing_to_render_is_refused(self):
        layer = {"uid_hex": "2b", "name": "Empty", "children": [{"uid_hex": "2c", "name": "Hidden"}]}
        with self.assertRaisesRegex(RuntimeError, "no visible pixels"):
            self.export(layer, lambda _node, _png: None)


if __name__ == "__main__":
    unittest.main()
