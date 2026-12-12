import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6 import QtCore, QtWidgets

from sp_plugin.rizum_sp_to_ps import localization
from sp_plugin.rizum_sp_to_ps.desktop_bridge import DesktopBridgeController
from sp_plugin.rizum_sp_to_ps.desktop_transfer import TransferResult
from sp_plugin.rizum_sp_to_ps.ui_kit import install_compact_tooltip
from sp_plugin.rizum_sp_to_ps.photoshop_automation import (
    write_photoshop_backdrop_launcher,
    write_photoshop_transfer_launcher,
)


class DesktopConnectDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.settings = QtCore.QSettings(
            str(Path(self.directory.name) / "settings.ini"), QtCore.QSettings.Format.IniFormat
        )
        self.widget = QtWidgets.QWidget()
        self.panel = SimpleNamespace(
            QtCore=SimpleNamespace(QSettings=lambda *_: self.settings, QTimer=QtCore.QTimer, Qt=QtCore.Qt, QProcess=QtCore.QProcess),
            QtWidgets=QtWidgets, widget=self.widget,
            dock_bridge_button=install_compact_tooltip(QtWidgets.QPushButton(self.widget), "Map layers"),
            user_settings={}, launch_photoshop=Mock(return_value=(True, "")),
        )
        self.controller = DesktopBridgeController(self.panel, Mock())
        self.controller._launch_desktop = Mock()
        # Connections start from an open mapper, which stays open for the reply.
        self.process = Mock()
        self.process.interrupted = threading.Event()
        self.controller._process = self.process
        root = Path(self.directory.name)
        self.controller._snapshot_path = root / "painter_snapshot.json"
        self.controller._snapshot_path.write_text(json.dumps({
            "project": {"uuid": "project-1"},
            "contexts": [
                {"texture_set": "M_body", "stack": "", "channel": "BaseColor"},
                {"texture_set": "M_body", "stack": "", "channel": "Normal"},
                {"texture_set": "M_head", "stack": "", "channel": "BaseColor"},
            ],
        }), encoding="utf-8")
        self.controller._documents_path = root / "photoshop_documents.json"
        self.controller._write_document_map()

    def tearDown(self):
        if not self.controller._closing:
            self.controller.close()
        self.widget.close()
        self.widget.deleteLater()
        self.app.processEvents()
        self.directory.cleanup()

    def replies(self):
        return [json.loads(call.args[0].decode("utf-8")) for call in self.process.write.call_args_list]

    def choose(self, path, during=None, channel="BaseColor"):
        self.controller._connect_context = {"texture_set": "M_body", "stack": "", "channel": channel}
        def picker(*_args):
            if during:
                during()
            return (str(path) if path else "", "")
        with patch.object(QtWidgets.QFileDialog, "getOpenFileName", side_effect=picker) as dialog:
            self.controller._connect_photoshop()
        return dialog

    def documents(self):
        payload = json.loads(self.controller._documents_path.read_text(encoding="utf-8"))
        return {(item["texture_set"], item["channel"]): item["psd"] for item in payload["documents"]}

    def psd(self, name):
        path = Path(self.directory.name) / name
        path.touch()
        return path

    def test_picker_uses_the_system_dialog_filtered_to_photoshop_documents(self):
        dialog = self.choose(None)
        args = dialog.call_args.args
        self.assertEqual(args[1], "Connect Photoshop Document")
        self.assertEqual(args[3], "Photoshop Document (*.psd *.psb *.tif *.tiff)")

    def test_accepting_a_psd_connects_the_open_mapper_without_photoshop(self):
        source = self.psd("external.psd")
        self.choose(source)
        self.assertEqual(self.replies(), [{"type": "photoshop_connected", "psd": str(source)}])
        self.panel.launch_photoshop.assert_not_called()
        self.assertTrue(self.settings.value("photoshop_document_dir", "", str).endswith(Path(self.directory.name).name))

    def test_first_psd_serves_the_whole_texture_set_and_only_it(self):
        source = self.psd("body.psd")
        self.choose(source, channel="Normal")
        self.assertEqual(self.documents(), {
            ("M_body", "BaseColor"): str(source), ("M_body", "Normal"): str(source), ("M_head", "BaseColor"): None,
        })

    def test_another_psd_on_a_channel_overrides_that_channel_until_the_default_returns(self):
        body, normal = self.psd("body.psd"), self.psd("body_normal.psd")
        self.choose(body)
        self.choose(normal, channel="Normal")
        self.assertEqual(self.documents()[("M_body", "BaseColor")], str(body))
        self.assertEqual(self.documents()[("M_body", "Normal")], str(normal))
        self.choose(body, channel="Normal")
        self.assertEqual(self.documents()[("M_body", "Normal")], str(body))

    def rename_body_to(self, name):
        """Painter's snapshot after the user renamed the M_body texture set."""
        self.controller._snapshot_path.write_text(json.dumps({
            "project": {"uuid": "project-1"},
            "contexts": [
                {"texture_set": name, "texture_set_original": "M_body", "stack": "", "channel": "BaseColor"},
            ],
        }), encoding="utf-8")
        self.controller._write_document_map()

    def test_connect_and_document_map_keep_a_tile_local_override(self):
        tiles = [{"u": u, "v": 0, "udim": 1001 + u} for u in (0, 1)]
        contexts = [{"texture_set": "M_body", "stack": "", "channel": channel, "uv_tile": tile}
                    for tile in tiles for channel in ("BaseColor", "Normal")]
        self.controller._snapshot_path.write_text(json.dumps({
            "project": {"uuid": "project-1"}, "contexts": contexts,
        }), encoding="utf-8")
        paths = [str(self.psd(name)) for name in ("first.psd", "second.psd", "normal.psd")]
        with patch.object(self.controller.QtCore, "QTimer"):
            for index, path in zip((0, 2, 3), paths):
                self.controller._desktop_request(json.dumps({"type": "connect_photoshop", **contexts[index]}))
                self.controller._photoshop_source_chosen(path)
        records = json.loads(self.controller._documents_path.read_text(encoding="utf-8"))["documents"]
        self.assertEqual([item["psd"] for item in records], [paths[0], *paths])
        self.assertEqual([item["uv_tile"] for item in records], [tile for tile in tiles for _ in range(2)])

    def test_a_renamed_texture_set_keeps_its_psd(self):
        source = self.psd("body.psd")
        self.choose(source)

        self.rename_body_to("Body")

        self.assertEqual(self.documents(), {("Body", "BaseColor"): str(source)})

    def test_a_psd_connected_after_the_rename_is_kept_through_the_next_one(self):
        self.rename_body_to("Body")
        source = self.psd("body.psd")
        self.controller._connect_context = {"texture_set": "Body", "stack": "", "channel": "BaseColor"}
        with patch.object(QtWidgets.QFileDialog, "getOpenFileName", return_value=(str(source), "")):
            self.controller._connect_photoshop()

        self.rename_body_to("Torso")

        self.assertEqual(self.documents(), {("Torso", "BaseColor"): str(source)})

    def test_remembered_psd_that_moved_opens_bridge_disconnected(self):
        source = self.psd("external.psd")
        self.choose(source)
        source.unlink()
        self.controller._write_document_map()
        self.assertIsNone(self.documents()[("M_body", "BaseColor")])

    def test_cancel_replies_to_open_mapper(self):
        self.choose(None)
        self.assertEqual(self.replies(), [{"type": "photoshop_connect_cancelled"}])
        self.controller._launch_desktop.assert_not_called()

    def test_mapper_closed_while_picking_ignores_the_answer(self):
        source = Path(self.directory.name) / "external.psd"
        source.touch()
        self.choose(source, during=self.controller._take_process)
        self.assertEqual(self.replies(), [])
        self.assertTrue(self.panel.dock_bridge_button.isEnabled())
        self.assertIsNone(self.documents()[("M_body", "BaseColor")])

    def begin_transfer(self):
        # Apply is terminal for the mapper; Painter continues without it.
        self.controller._process = None
        request = Path(self.directory.name) / "apply-insert" / "photoshop_transfer.json"
        request.parent.mkdir()
        request.write_text("{}", encoding="utf-8")
        launch = write_photoshop_transfer_launcher(request)
        transfer = TransferResult(2, 3, (), launch)
        self.controller._start_photoshop_job(launch, transfer)
        return launch

    def poll(self):
        if self.controller._photoshop_job is not None:
            self.controller._photoshop_job.poll()

    def failure_message(self):
        args = self.controller._show_message_callback.call_args.args
        self.assertEqual(args[-2], "Bridge transfer incomplete")
        return args[-1]

    def test_pending_job_has_visible_nonmodal_progress_and_blocks_duplicates(self):
        self.begin_transfer()
        progress = self.controller._photoshop_progress_dialog
        self.assertTrue(progress.dialog.isVisible())
        self.assertFalse(progress.dialog.isModal())
        self.assertEqual(progress.progress_bar.maximum(), 0)
        self.assertIsNone(progress.cancel_button)
        self.assertFalse(self.panel.dock_bridge_button.isEnabled())
        self.controller.open()
        self.controller._launch_desktop.assert_not_called()

    def test_script_progress_updates_layer_count(self):
        launch = self.begin_transfer()
        launch.progress_path.write_text(json.dumps({
            "phase": "transferring_layers", "completed": 2, "total": 5,
        }), encoding="utf-8")
        self.poll()
        progress = self.controller._photoshop_progress_dialog
        self.assertEqual(progress.progress_bar.value(), 2)
        self.assertEqual(progress.progress_bar.maximum(), 5)
        self.assertEqual(progress.count_label.text(), "2 / 5")
        self.assertTrue(self.controller._photoshop_job.started)

    def test_missing_start_ack_times_out(self):
        self.begin_transfer()
        progress = self.controller._photoshop_progress_dialog
        self.controller._photoshop_job._started_at -= 121
        self.poll()
        self.assertFalse(progress.dialog.isVisible())
        self.assertIsNone(self.controller._photoshop_job)
        self.assertIn("2 minutes", self.failure_message())

    def test_acknowledged_job_uses_long_timeout(self):
        launch = self.begin_transfer()
        launch.progress_path.write_text('{"phase":"opening_document"}', encoding="utf-8")
        self.controller._photoshop_job._started_at -= 121
        self.poll()
        self.controller._show_message_callback.assert_not_called()
        self.controller._photoshop_job._started_at -= 1800
        self.poll()
        self.assertIn("30 minutes", self.failure_message())

    def test_corrupt_published_receipt_is_not_an_endless_wait(self):
        launch = self.begin_transfer()
        launch.result_path.write_text("not json", encoding="utf-8")
        self.poll()
        self.assertIn("could not be read", self.failure_message())
        self.assertIsNone(self.controller._photoshop_job)

    def test_launch_failure_cleans_progress_and_reports(self):
        self.panel.launch_photoshop.return_value = (False, "Photoshop unavailable")
        self.begin_transfer()
        self.assertIsNone(self.controller._photoshop_progress_dialog)
        self.assertIsNone(self.controller._photoshop_job)
        self.assertIn("Photoshop unavailable", self.failure_message())

    def test_unload_closes_pending_job(self):
        self.begin_transfer()
        progress = self.controller._photoshop_progress_dialog
        self.controller.close()
        self.assertFalse(progress.dialog.isVisible())
        self.assertIsNone(self.controller._photoshop_job)
        self.poll()
        self.controller._show_message_callback.assert_not_called()

    def test_apply_waits_for_photoshop_receipt_instead_of_reporting_launch_as_success(self):
        launch = self.begin_transfer()
        self.poll()
        self.controller._show_message_callback.assert_not_called()
        self.assertFalse(self.panel.dock_bridge_button.isEnabled())
        launch.result_path.write_text(json.dumps({
            "success": True, "inserted": ["A", "B", "C"], "saved": True,
        }), encoding="utf-8")
        self.poll()
        args = self.controller._show_message_callback.call_args.args
        self.assertEqual(args[-2], "Bridge complete")
        self.assertIn("Imported 2", args[-1])
        self.assertIn("inserted 3", args[-1])
        self.assertIsNone(self.controller._photoshop_progress_dialog)

    def apply_request(self, result=None, error=None):
        manifest = Path(self.directory.name) / "desktop_transfer.json"
        manifest.write_text("{}", encoding="utf-8")
        def apply(*_args, **_kwargs):
            self.assertFalse(self.panel.dock_bridge_button.isEnabled())
            if error:
                raise error
            return result
        prepared = SimpleNamespace(backdrop_launch=None)
        with (
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.desktop_transfer.begin_transfer", return_value=prepared),
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.desktop_transfer.finish_transfer", side_effect=apply),
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.exporter.write_painter_snapshot") as snapshot,
        ):
            self.controller._apply_desktop_transfer(manifest)
            if self.controller._photoshop_job is not None:
                launch = self.controller._photoshop_job.launch
                launch.result_path.write_text(json.dumps({
                    "success": True, "inserted": ["A"], "saved": True,
                }), encoding="utf-8")
                self.poll()
        return snapshot

    def test_apply_replies_to_the_open_mapper_with_a_fresh_snapshot(self):
        snapshot = self.apply_request(TransferResult(2, 0, ("Tint: Normal was kept.",), None))
        reply = self.replies()[-1]
        self.assertEqual(reply["type"], "applied")
        self.assertIn("Imported 2 Photoshop layer(s)", reply["message"])
        self.assertIn("Normal was kept", reply["message"])
        self.assertEqual(reply["snapshot"], str(self.controller._snapshot_path))
        snapshot.assert_called_once()
        self.controller._show_message_callback.assert_not_called()
        self.assertEqual(self.controller._process, self.process)

    def test_outcome_is_in_painters_language_in_the_mapper_and_in_its_own_dialog(self):
        with patch.object(localization, "CURRENT_LANGUAGE", "zh"):
            self.apply_request(TransferResult(2, 0, (), None))
            self.assertEqual(
                self.replies()[-1]["message"], localization.text("bridge_imported", language="zh", imported=2),
            )
            self.controller._show_message_callback.assert_not_called()

            # The mapper was closed: Painter is the only place left to report.
            self.controller._process = None
            self.apply_request(TransferResult(2, 0, (), None))
        args = self.controller._show_message_callback.call_args.args
        self.assertEqual(args[-2], localization.text("bridge_complete", language="zh"))
        self.assertEqual(
            args[-1], localization.text("bridge_imported", language="zh", imported=2),
        )

    def test_cancel_gets_no_reply_even_while_painter_is_busy(self):
        # The reader thread acts on Cancel; an answer here would settle the
        # mapper's pending Apply as a failure.
        self.controller._applying_transfer = True
        self.controller._desktop_request('{"type":"cancel_apply"}')
        self.assertEqual(self.replies(), [])

    def test_apply_waits_for_photoshop_before_replying(self):
        request_path = Path(self.directory.name) / "apply-insert" / "photoshop_transfer.json"
        request_path.parent.mkdir()
        request_path.write_text("{}", encoding="utf-8")
        launch = write_photoshop_transfer_launcher(request_path)
        self.apply_request(TransferResult(0, 1, (), launch))
        reply = self.replies()[-1]
        self.assertEqual(reply["type"], "applied")
        self.assertEqual(reply["message"], "Inserted 1 Painter layer(s) into Photoshop.")
        self.assertIsNone(self.controller._photoshop_job)

    def start_backdrop_apply(self):
        """An Apply that needs Photoshop's backdrops; returns (launch, finish mock)."""
        manifest = Path(self.directory.name) / "desktop_transfer.json"
        manifest.write_text("{}", encoding="utf-8")
        request = Path(self.directory.name) / "painter_to_photoshop" / "photoshop_backdrop.json"
        request.parent.mkdir()
        request.write_text("{}", encoding="utf-8")
        launch = write_photoshop_backdrop_launcher(request)
        prepared = SimpleNamespace(backdrop_launch=launch, output_dir=request.parent, points=())
        finish = Mock(return_value=TransferResult(1, 0, (), None))
        self.patches = [
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.desktop_transfer.begin_transfer", return_value=prepared),
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.desktop_transfer.finish_transfer", finish),
            patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.exporter.write_painter_snapshot"),
        ]
        for active in self.patches:
            active.start()
            self.addCleanup(active.stop)
        self.controller._apply_desktop_transfer(manifest)
        return launch, finish

    def test_apply_reads_photoshops_backdrops_before_changing_anything(self):
        launch, finish = self.start_backdrop_apply()

        # Photoshop reads first; neither document is touched until it answers,
        # and Painter stays free meanwhile.
        self.panel.launch_photoshop.assert_called_once_with(launch.launcher_path)
        finish.assert_not_called()
        self.assertFalse(self.panel.dock_bridge_button.isEnabled())
        payload = {"success": True, "backdrops": [{"key": "3|before", "png": None}], "errors": []}
        launch.result_path.write_text(json.dumps(payload), encoding="utf-8")
        self.poll()

        self.assertEqual(finish.call_args.args[1], payload)
        self.assertEqual(self.replies()[-1]["type"], "applied")
        self.assertIsNone(self.controller._photoshop_job)

    def test_failed_backdrop_launch_cleans_its_work(self):
        self.panel.launch_photoshop.return_value = (False, "Launch failed")
        launch, _ = self.start_backdrop_apply()
        self.assertFalse(launch.request_path.parent.exists())

    def test_cancel_while_photoshop_reads_changes_nothing(self):
        launch, finish = self.start_backdrop_apply()

        self.process.interrupted.set()
        self.poll()

        finish.assert_not_called()
        self.assertEqual(self.replies()[-1]["type"], "apply_cancelled")
        self.assertIsNone(self.controller._photoshop_job)
        self.assertFalse(launch.request_path.parent.exists())

    def test_a_failed_backdrop_read_releases_photoshops_script(self):
        # The script waits two minutes for Painter's matching after its read;
        # an Apply that will not match has to say so.
        launch, _finish = self.start_backdrop_apply()
        self.assertTrue(launch.request_path.exists())
        launch.result_path.write_text("not json", encoding="utf-8")
        self.poll()
        self.assertEqual(self.replies()[-1]["type"], "apply_failed")
        self.assertFalse(launch.request_path.parent.exists())

    def test_closing_during_the_backdrop_read_releases_photoshops_script(self):
        launch, _finish = self.start_backdrop_apply()
        self.controller.close()
        self.assertFalse(launch.request_path.parent.exists())

    def test_failed_apply_still_refreshes_the_mapper(self):
        self.apply_request(error=RuntimeError("Painter target moved"))
        reply = self.replies()[-1]
        self.assertEqual(reply["type"], "apply_failed")
        self.assertEqual(reply["message"], "Painter target moved")
        self.assertIn("snapshot", reply)
        # The mapper is still open and idle: Bridge returns to it.
        self.assertTrue(self.panel.dock_bridge_button.isEnabled())

    def test_closing_the_mapper_needs_no_apply(self):
        process = SimpleNamespace()
        self.controller._process = process
        with patch("sp_plugin.rizum_sp_to_ps.desktop_bridge.desktop_transfer.begin_transfer") as apply:
            self.controller._desktop_finished(process, 0, "")
        apply.assert_not_called()
        self.controller._show_message_callback.assert_not_called()
        self.assertTrue(self.panel.dock_bridge_button.isEnabled())

    def test_partial_transfer_reports_both_hosts_without_reapplying_painter(self):
        launch = self.begin_transfer()
        launch.result_path.write_text(json.dumps({
            "success": False, "inserted": ["A"],
            "errors": [{"name": "B", "message": "Missing target"}],
        }), encoding="utf-8")
        self.poll()
        message = self.failure_message()
        self.assertIn("Already imported 2", message)
        self.assertIn("Inserted 1 of 3", message)
        self.assertIn("Missing target", message)
        self.assertFalse(launch.request_path.parent.exists())
        self.controller._launch_desktop.assert_not_called()

    def test_success_with_missing_inserts_is_not_reported_as_complete(self):
        launch = self.begin_transfer()
        launch.result_path.write_text('{"success":true,"inserted":[]}', encoding="utf-8")
        self.poll()
        self.failure_message()

    def test_unsaved_photoshop_changes_are_reported_as_unsaved(self):
        launch = self.begin_transfer()
        launch.result_path.write_text(json.dumps({
            "success": True, "inserted": ["A", "B", "C"], "saved": False,
        }), encoding="utf-8")
        self.poll()
        self.assertFalse(launch.request_path.parent.exists())
        self.assertIn("not been saved", self.controller._show_message_callback.call_args.args[-1])

    def finish_saved_transfer(self):
        launch = self.begin_transfer()
        assets = launch.request_path.parent / "assets"
        (assets / "001_Layer" / "png").mkdir(parents=True)
        (assets / "001_Layer" / "png" / "layer.png").write_bytes(b"png")
        launch.result_path.write_text(json.dumps({
            "success": True, "inserted": ["A", "B", "C"], "saved": True,
        }), encoding="utf-8")
        self.poll()
        return assets

    def test_saved_transfer_cleans_up_its_private_folder(self):
        assets = self.finish_saved_transfer()
        self.assertFalse(assets.exists())
        self.assertFalse(assets.parent.exists())
        self.assertTrue(self.controller._snapshot_path.exists())


if __name__ == "__main__":
    unittest.main()
