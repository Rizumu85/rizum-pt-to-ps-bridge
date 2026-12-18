import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from sp_plugin.rizum_sp_to_ps.photoshop_automation import (
    write_photoshop_transfer_launcher,
)


class PhotoshopTransferLauncherTests(unittest.TestCase):
    def test_preparing_transfer_removes_stale_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "photoshop_transfer.json"
            request.write_text("{}", encoding="utf-8")
            launch = write_photoshop_transfer_launcher(request)
            launch.result_path.write_text('{"success":true}', encoding="utf-8")
            launch.progress_path.write_text('{"phase":"saving_document"}', encoding="utf-8")
            write_photoshop_transfer_launcher(request)
            self.assertFalse(launch.result_path.exists())
            self.assertFalse(launch.progress_path.exists())

    def test_fresh_host_returns_the_real_error_without_global_json(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "photoshop_transfer.json"
            request.write_text("{}", encoding="utf-8")
            launch = write_photoshop_transfer_launcher(request)
            host = Path(__file__).parent / "fixtures" / "photoshop_document_host.cjs"
            completed = subprocess.run(
                ["node", str(host), str(launch.launcher_path)], capture_output=True, text=True, encoding="utf-8",
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            calls = json.loads(completed.stdout)
            result = json.loads((request.parent / "photoshop_transfer_result.json").read_text())
            self.assertIn("Expected a Painter-to-Photoshop", result["errors"][0]["message"])
            self.assertEqual(calls["globalJson"], "undefined")
            self.assertEqual(calls["dialogs"], "original")
            self.assertEqual(calls["rulerUnits"], "original")

    def test_launcher_embeds_request_path_and_keeps_runtime_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            request = Path(directory) / "photoshop_transfer.json"
            request.write_text("{}", encoding="utf-8")

            launch = write_photoshop_transfer_launcher(request)
            script = launch.launcher_path.read_text(encoding="utf-8")

            self.assertIn(str(request.resolve()).replace("\\", "\\\\"), script)
            self.assertNotIn("__RIZUM_TRANSFER_REQUEST_PATH__", script)
            self.assertIn('request_type !== "painter_to_photoshop_transfer"', script)
            self.assertIn("document.save();", script)


    def run_group_transfer(self, insertion, target_id, target_name, view_offset=None, replace=False, folded=False,
                           language="en", disk_changed="", group_mode="Passthrough", backup=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            png = lambda name: str((root / f"{name}.png").resolve())
            for name in ("top", "top_mask", "deep", "bottom"):
                Path(png(name)).write_bytes(b"png")
            layer = lambda name, **fields: {
                "name": name, "kind": "layer", "png": png(name.lower()), "mask_png": None,
                "blend_mode": "NORMAL", "opacity": 100.0, "visible": True, "children": [], **fields,
            }
            request = root / "photoshop_transfer.json"
            probe = root / "placement_probe.png"
            probe.write_bytes(b"png")
            backup_dir = root / "backup"
            if backup:
                (root / "document.psd").write_text("before", encoding="utf-8")
            request.write_text(json.dumps({
                **({"backup_dir": str(backup_dir)} if backup else {}),
                "request_type": "painter_to_photoshop_transfer",
                "placement_probe": str(probe),
                "document": {"path": str(root / "document.psd")},
                "layers": [{
                    "order": 0, "name": "Working", "png": None, "mask_png": None,
                    "target_layer_id": target_id, "target_index_path": [], "target_name": target_name,
                    "target_kind": "layer", "insertion": insertion, "replace": replace,
                    "blend_mode": group_mode, "opacity": 80.0, "visible": True,
                    "children": [
                        layer("Top", blend_mode="MULTIPLY", opacity=50.0, mask_png=png("top_mask")),
                        {**layer("Sub"), "kind": "group", "png": None, "blend_mode": "PASSTHROUGH",
                         "children": [layer("Deep")]},
                        layer("Bottom", visible=False, blend_mode="DIVIDE"),
                    ],
                }],
            }), encoding="utf-8")
            launch = write_photoshop_transfer_launcher(request, language=language)
            host = Path(__file__).parent / "fixtures" / "photoshop_transfer_host.cjs"
            environment = {
                **os.environ,
                "FAKE_VIEW_OFFSET": ",".join(map(str, view_offset or (0, 0))),
                "FAKE_FOLDED": "1" if folded else "0",
                "FAKE_DISK_CHANGED": disk_changed,
            }
            completed = subprocess.run(
                ["node", str(host), str(launch.launcher_path), str(request)],
                capture_output=True, text=True, encoding="utf-8", env=environment,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(launch.result_path.read_text(encoding="utf-8"))
            self.last_result = result
            kept = backup_dir / "document.psd"
            self.backup_text = kept.read_text(encoding="utf-8") if kept.exists() else None
            if disk_changed != "unsaved":
                self.assertTrue(result["success"], result["errors"])
            return json.loads(completed.stdout)

    @staticmethod
    def outline(layers):
        return [
            (item["name"], PhotoshopTransferLauncherTests.outline(item["layers"])) if "layers" in item else item["name"]
            for item in layers
        ]

    def test_mapped_painter_group_arrives_as_a_folder_of_its_layers(self):
        document = self.run_group_transfer("after", 3, "Base")

        self.assertTrue(document["saved"])
        self.assertEqual(self.outline(document["layers"]), [
            ("Group", ["Detail"]), "Base", ("Working", ["Top", ("Sub", ["Deep"]), "Bottom"]),
        ])
        working = document["layers"][2]
        self.assertEqual((working["blendMode"], working["opacity"]), ("PASSTHROUGH", 80.0))
        top, sub, bottom = working["layers"]
        self.assertEqual((top["blendMode"], top["opacity"], top["rasterized"]), ("MULTIPLY", 50.0, True))
        # The mask PNG becomes Top's layer mask, never a layer of its own.
        self.assertEqual(top["mask"], "pasted Placed")
        self.assertEqual(sub["blendMode"], "PASSTHROUGH")
        self.assertFalse(bottom["visible"])
        # A blend mode Photoshop refuses warns and keeps Normal; the folder still lands.
        self.assertEqual(bottom["blendMode"], "BlendMode.NORMAL")
        self.assertEqual(self.last_result["warnings"], ["Bottom: Photoshop refused blend mode DIVIDE here; Normal was kept."])

    def test_normal_folder_is_isolated_from_the_document_backdrop(self):
        document = self.run_group_transfer("after", 3, "Base", group_mode="NORMAL")
        self.assertEqual(document["layers"][2]["blendMode"], "NORMAL")

    def test_a_folded_folder_is_folded_again_after_layers_go_into_it(self):
        # Top's mask is pasted with Top selected, which opens the folder above it.
        document = self.run_group_transfer("inside", 1, "Group", folded=True)

        group = document["layers"][0]
        self.assertEqual(self.outline([group]), [("Group", [("Working", ["Top", ("Sub", ["Deep"]), "Bottom"]), "Detail"])])
        self.assertFalse(group["expanded"])
        # The folder this Apply added stays as Photoshop opened it.
        self.assertTrue(group["layers"][0]["expanded"])

    def test_photoshop_shows_the_insert_progressing_and_then_clears_it(self):
        # Photoshop is in front while this runs; Painter's dialog is behind it.
        progress = self.run_group_transfer("after", 3, "Base")["progress"]

        statuses = [status for status, _value in progress["shown"]]
        self.assertEqual(statuses[0], "Opening Photoshop document...")
        self.assertIn("Inserting Photoshop layers: 2 / 5", statuses)
        self.assertEqual(progress["shown"][-1], ["Saving Photoshop document...", 100])
        self.assertFalse(progress["open"])

    def test_photoshop_progress_is_in_painters_language(self):
        progress = self.run_group_transfer("after", 3, "Base", language="zh-CN")["progress"]

        self.assertIn("正在插入 Photoshop 图层：2 / 5", [status for status, _value in progress["shown"]])

    def test_a_psd_another_program_saved_is_opened_afresh_before_the_insert(self):
        # Photoshop still shows the copy it opened; the mapper read the newer file.
        document = self.run_group_transfer("after", 3, "Base", disk_changed="saved")

        self.assertTrue(document["reopened"])
        self.assertIn("Working", [item["name"] for item in document["layers"]])

    def test_unsaved_photoshop_changes_are_not_dropped_for_the_newer_file(self):
        document = self.run_group_transfer("after", 3, "Base", disk_changed="unsaved")

        self.assertFalse(document["reopened"])
        self.assertNotIn("Working", [item["name"] for item in document["layers"]])
        self.assertIn("has unsaved changes in Photoshop", self.last_result["errors"][0]["message"])

    def test_before_places_above_the_target_including_the_topmost_layer(self):
        document = self.run_group_transfer("before", 1, "Group")

        self.assertEqual([item["name"] for item in document["layers"]], ["Working", "Group", "Base"])

    def test_inserts_land_on_the_canvas_whatever_part_of_it_is_in_view(self):
        # Zoomed in on a corner, Photoshop placed every PNG around that
        # corner's centre; the probe measures the shift and each insert
        # moves back by it, masks included.
        document = self.run_group_transfer("after", 3, "Base", view_offset=(-998, -641))

        def offsets(layers):
            for item in layers:
                if item["typename"] == "ArtLayer" and item["name"] not in ("Base", "Detail"):
                    yield item["name"], item["offset"]
                yield from offsets(item.get("layers", []))

        placed = dict(offsets(document["layers"]))
        self.assertTrue(placed)
        self.assertEqual(set(map(tuple, placed.values())), {(0, 0)}, placed)
        # The probe itself is gone.
        self.assertNotIn("Placed", placed)

    def test_replace_removes_the_layer_the_insert_landed_beside(self):
        document = self.run_group_transfer("before", 3, "Base", replace=True)

        self.assertEqual(self.outline(document["layers"]), [
            ("Group", ["Detail"]), ("Working", ["Top", ("Sub", ["Deep"]), "Bottom"]),
        ])
        self.assertEqual(self.last_result["replaced"], ["Base"])

    def test_an_apply_is_one_photoshop_history_step(self):
        # A wrong Replace is undone with one Ctrl+Z, whatever the Apply placed.
        document = self.run_group_transfer("before", 3, "Base", replace=True)

        self.assertEqual(document["history"], ["PT Bridge"])

    def test_a_replace_keeps_the_file_it_saves_over(self):
        document = self.run_group_transfer("before", 3, "Base", replace=True, backup=True)

        self.assertTrue(document["saved"])
        self.assertEqual(self.backup_text, "before")
        self.assertTrue(self.last_result["backup"].endswith("document.psd"))

    def test_an_apply_without_a_request_for_it_keeps_no_backup(self):
        self.run_group_transfer("after", 3, "Base")

        self.assertIsNone(self.backup_text)
        self.assertNotIn("backup", self.last_result)

    def test_folder_mapped_inside_a_group_lands_at_its_top(self):
        # Where Photoshop's own drop into a group puts it, and what the
        # mapping preview shows.
        document = self.run_group_transfer("inside", 1, "Group")

        self.assertEqual(self.outline(document["layers"]), [
            ("Group", [("Working", ["Top", ("Sub", ["Deep"]), "Bottom"]), "Detail"]), "Base",
        ])

if __name__ == "__main__":
    unittest.main()
