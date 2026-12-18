"""Painter-owned lifecycle for the native PT Bridge mapper."""

from __future__ import annotations

import codecs
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import desktop_transfer, exporter, localization
from .localization import text
from .mapper_process import mapper_process_class
from .photoshop_documents import (
    SETTINGS_KEY as PHOTOSHOP_DOCUMENTS_KEY,
    DocumentMemory,
    material_name,
    project_key,
)
from .photoshop_job import PhotoshopJob
from .ui_dialogs import CompactProgressDialog


SETTINGS_ORG = "Rizum"
SETTINGS_APP = "PTBridge"
PHOTOSHOP_DIR_KEY = "photoshop_document_dir"
PHOTOSHOP_SUFFIXES = {".psd", ".psb", ".tif", ".tiff"}
DESKTOP_REQUEST_MARKER = "@ptbridge "
# The mapper's Cancel while Painter renders. It is read on the pipe's own
# thread, since Painter's UI thread is busy with the render it stops.
CANCEL_APPLY_LINE = (DESKTOP_REQUEST_MARKER + '{"type":"cancel_apply"}').encode("utf-8")


class DesktopBridgeController:
    """Launch the native mapper and apply its explicit response in Painter."""

    def __init__(self, panel, show_message):
        self.panel = panel
        self.QtCore = panel.QtCore
        self.QtWidgets = panel.QtWidgets
        self._show_message_callback = show_message
        self._process = None
        self._process_connections = ()
        self._snapshot_path = None
        self._documents_path = None
        self._project_key = None
        # Current texture set name -> the material name its PSDs are kept under.
        self._material_names = {}
        self._connect_context = {}
        self._closing = False
        self._applying_transfer = False
        self._photoshop_job = None
        self._pending_transfer_result = None
        self._pending_prepared = None
        self._photoshop_progress_dialog = None
        self._photoshop_phase = None
        self._picking = False
        self._trace_path = None
        self._stdout_buffer = ""
        self._stdout_decoder = None

        self.button = panel.dock_bridge_button
        self.button.clicked.connect(self.open)
        self._sync_button()

    def close(self):
        """Detach the controller and stop an owned desktop session on unload."""
        if self._closing:
            return
        self._closing = True
        self._clear_photoshop_export()
        try:
            self.button.clicked.disconnect(self.open)
        except (RuntimeError, TypeError):
            pass
        process = self._take_process()
        if process is not None:
            process.stop()

    def open(self):
        """Launch one mapping session, or return to the one already open."""
        if self._busy_reason() is not None:
            return
        if self._process is not None:
            self._return_to_desktop()
            return
        if not self.panel._project_is_open():
            self._show(text("bridge"), text("bridge_needs_project"))
            return
        if not self.panel._project_is_ready():
            self._show(text("bridge"), text("project_not_ready"))
            return

        self.panel.confirm_settings_once()
        self._launch_desktop()

    def _return_to_desktop(self):
        # Bridge pressed with the mapper already open: its window got lost
        # behind Painter, and Painter or the PSD may have changed since it
        # read them. The button used to be disabled here, which left finding
        # the window and reloading it to the user.
        self._process.bring_to_front()
        if not (self.panel._project_is_open() and self.panel._project_is_ready()):
            return
        try:
            exporter.write_painter_snapshot(self._snapshot_path, self.panel.user_settings)
            self._write_document_map()
        except Exception as exc:
            self._show(text("bridge"), str(exc))
            return
        # Not a reply to a request: the mapper reads both trees again unless
        # it holds staged mappings, which point into the trees it shows.
        self._reply_to_desktop({"type": "refresh"})

    def _launch_desktop(self):
        try:
            executable = _desktop_executable()
            session_dir = exporter.session_dir()
            session_dir.mkdir(parents=True, exist_ok=True)
            self._trace_path = session_dir / "desktop_session.log"
            self._trace("preparing_snapshot", reset=True)
            snapshot_path = session_dir / "painter_snapshot.json"
            transfer_path = session_dir / "desktop_transfer.json"
            exporter.write_painter_snapshot(
                snapshot_path,
                self.panel.user_settings,
            )
            self._snapshot_path = snapshot_path
            self._documents_path = session_dir / "photoshop_documents.json"
            self._write_document_map()
        except Exception as exc:
            self._show(text("bridge"), str(exc))
            return

        self._stdout_buffer = ""
        self._stdout_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        arguments = [
            "--painter",
            str(snapshot_path),
            "--documents",
            str(self._documents_path),
            "--output",
            str(transfer_path),
            # The window opens on the Settings default and can change it per Apply.
            "--render-scale",
            str(self.panel.user_settings.get("render_scale") or 1),
            # The window shows Painter's language; it has every one Painter has.
            "--language",
            localization.CURRENT_LANGUAGE,
        ]
        process = mapper_process_class(self.QtCore)(
            executable, arguments, interrupt_line=CANCEL_APPLY_LINE,
        )
        # Each signal names its process, so a late one from a closed session
        # cannot reach the mapper that replaced it.
        self._process = process
        self._process_connections = (
            process.output.connect(lambda chunk: self._desktop_output(process, chunk)),
            process.finished.connect(lambda code, stderr: self._desktop_finished(process, code, stderr)),
        )
        try:
            process.start()
        except OSError as exc:
            self._take_process()
            self._show(text("bridge"), text("bridge_start_failed", error=exc))
            return
        self._trace("desktop_started")
        self._sync_button()

    def _busy_reason(self):
        if self._photoshop_job is not None:
            return text("bridge_busy_photoshop")
        if self._applying_transfer:
            return text("bridge_busy_applying")
        return None

    def _sync_button(self):
        # The dock button is derived from session state here and nowhere else.
        # Imperative enable/disable writes from several owners left it disabled
        # after every export; export itself runs behind an application-modal
        # progress dialog, so the panel has no reason to gate this button.
        if self._closing:
            return
        reason = self._busy_reason()
        self.button.setEnabled(reason is None)
        self.button.setCompactTooltipText(reason or text("bridge_tooltip"))

    def _document_memory(self):
        settings = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        return DocumentMemory(settings.value(PHOTOSHOP_DOCUMENTS_KEY, "", str) or "")

    def _write_document_map(self):
        """Tell the mapper which PSD each Painter context in its snapshot uses."""
        snapshot = json.loads(self._snapshot_path.read_text(encoding="utf-8"))
        self._project_key = project_key(snapshot.get("project"))
        memory = self._document_memory()
        documents = []
        self._material_names = {}
        for context in snapshot.get("contexts") or []:
            self._material_names[context.get("texture_set")] = material_name(context)
            tile = context.get("uv_tile")
            psd = memory.resolve(
                self._project_key, material_name(context), context.get("stack") or "", context.get("channel"),
                tile["udim"] if tile else None,
            )
            documents.append({
                "texture_set": context.get("texture_set"),
                "stack": context.get("stack") or "",
                "channel": context.get("channel"),
                **({"uv_tile": tile} if tile else {}),
                "psd": psd,
            })
        exporter.write_json_atomic(self._documents_path, {"schema_version": 1, "documents": documents})

    def _connect_photoshop(self):
        self._trace("opening_photoshop_picker")
        settings = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        start_dir = settings.value(PHOTOSHOP_DIR_KEY, "", str) or ""
        # The system dialog keeps the user's shortcuts, recent folders and cloud
        # drives, which Qt's widget dialog lacked. Use the static call: an owned
        # native QFileDialog runs on a helper thread on Windows and crashed
        # Painter when deleted right after it closed. Blocking is harmless
        # here, since the mapper waits for this answer anyway; the mapper
        # grants Painter foreground rights first so the dialog is not hidden.
        self._picking = True
        self._sync_button()
        try:
            path, _selected_filter = self.QtWidgets.QFileDialog.getOpenFileName(
                self.panel.widget.window(),
                text("connect_photoshop_document"),
                start_dir,
                f"{text('filter_photoshop_document')} (*.psd *.psb *.tif *.tiff)",
            )
        finally:
            self._picking = False
        self._photoshop_source_chosen(path)

    def _photoshop_source_chosen(self, path):
        if self._closing:
            return
        self._sync_button()
        if self._process is None:
            # The mapper window closed while the picker was open; its connection
            # request ended with it.
            return
        if not path:
            self._trace("photoshop_picker_cancelled")
            self._reply_to_desktop({"type": "photoshop_connect_cancelled"})
            return
        source_path = Path(path)
        self._trace("photoshop_source_selected", source_path.suffix)
        if source_path.suffix.lower() not in PHOTOSHOP_SUFFIXES:
            self._reply_to_desktop({
                "type": "photoshop_connect_failed",
                "message": text("bridge_not_photoshop_document", name=source_path.name),
            })
            return
        context = self._connect_context
        memory = self._document_memory()
        memory.remember(
            self._project_key,
            # The mapper names the texture set as the snapshot showed it.
            self._material_names.get(context.get("texture_set"), context.get("texture_set")),
            context.get("stack") or "",
            context.get("channel"),
            str(source_path),
            context["uv_tile"]["udim"] if context.get("uv_tile") else None,
        )
        settings = self.QtCore.QSettings(SETTINGS_ORG, SETTINGS_APP)
        settings.setValue(PHOTOSHOP_DIR_KEY, str(source_path.parent))
        settings.setValue(PHOTOSHOP_DOCUMENTS_KEY, memory.dumps())
        settings.sync()
        # The mapper reads the PSD itself, so connecting never starts Photoshop.
        # The refreshed map tells it which of its other contexts share this PSD.
        self._write_document_map()
        self._reply_to_desktop({"type": "photoshop_connected", "psd": str(source_path)})

    def _reply_to_desktop(self, payload):
        # The mapper stays open while Painter connects Photoshop, so replies go
        # to its stdin instead of relaunching it with a new session.
        process = self._process
        if process is None:
            return
        self._trace("desktop_reply", payload.get("type", ""))
        process.write((json.dumps(payload) + "\n").encode("utf-8"))

    def _start_photoshop_job(self, launch, transfer_result):
        self._apply_progress({"stage": "photoshop", "message": text("photoshop_opening_document")})
        self._clear_photoshop_export()
        self._pending_transfer_result = transfer_result
        # Only Painter reads the script's progress receipts, so Painter shows
        # the layer count in the same card as export and the mapper.
        self._photoshop_progress_dialog = CompactProgressDialog(
            self.panel, text("photoshop"), text("progress_stage_photoshop"),
            cancellable=False, modal=False,
        )
        self._photoshop_progress_dialog.setLabelText(text("photoshop_opening_document"))
        self._photoshop_progress_dialog.show()
        try:
            launched, message = self.panel.launch_photoshop(
                launch.launcher_path,
            )
        except Exception as exc:
            self._photoshop_job_failed(str(exc))
            return
        if not launched:
            self._photoshop_job_failed(message)
            return
        self._trace("photoshop_launch_requested", str(launch.launcher_path))
        self._photoshop_job = PhotoshopJob(
            self.QtCore,
            self.panel.widget,
            launch,
            on_progress=self._update_photoshop_progress,
            on_done=self._finish_photoshop_transfer,
            on_failed=self._photoshop_job_failed,
        )
        self._photoshop_job.start()
        self._sync_button()

    def _update_photoshop_progress(self, payload):
        phase = payload.get("phase")
        if phase != self._photoshop_phase:
            self._trace("photoshop_progress", str(phase))
            self._photoshop_phase = phase
        dialog = self._photoshop_progress_dialog
        total = payload.get("total", 0)
        completed = payload.get("completed", 0)
        if not isinstance(total, int) or not isinstance(completed, int):
            return
        counted = phase == "transferring_layers" and total > 0
        # Both cards show the count under the step's title, not in the message.
        if counted:
            message = text("bridge_progress_adding_layers")
        elif phase == "saving_document":
            message = text("photoshop_saving_document")
        else:
            message = text("photoshop_opening_document")
        if dialog is not None:
            dialog.setRange(0, total if counted else 0)
            if counted:
                dialog.setValue(max(0, min(completed, total)))
            dialog.setLabelText(message)
        self._apply_progress({"stage": "photoshop", "message": message, **(
            {"completed": completed, "total": total} if counted else {}
        )})

    def _photoshop_job_failed(self, message):
        self._trace("photoshop_job_failed", message)
        transfer = self._pending_transfer_result
        self._clear_photoshop_export()
        if self._closing:
            return
        # A cross-host operation is not atomic. Never retry Painter edits
        # because Photoshop failed, or claim both hosts rolled back together.
        if transfer.imported_count:
            message = text(
                "bridge_already_imported",
                count=transfer.imported_count,
                message=message,
            )
        self._finish_apply("apply_failed", message)

    def _finish_photoshop_transfer(self, payload):
        transfer = self._pending_transfer_result
        inserted = payload.get("inserted") if isinstance(payload, dict) else None
        if not isinstance(inserted, list):
            self._photoshop_job_failed(text("photoshop_invalid_result"))
            return
        count = len(inserted)
        if payload.get("success") is not True or count != transfer.exported_count:
            self._photoshop_job_failed(text(
                "bridge_partial_insert",
                count=count,
                total=transfer.exported_count,
                errors=_photoshop_export_error_summary(payload),
            ))
            return
        self._trace("photoshop_transfer_ready", str(count))
        self._clear_photoshop_export()
        warnings = list(transfer.warnings) + [str(value) for value in payload.get("warnings", [])]
        if payload.get("saved") is not True and not payload.get("warnings"):
            warnings.append(text("photoshop_unsaved"))
        # The backup sits in a temporary folder no one would look in.
        if isinstance(payload.get("backup"), str):
            warnings.append(text("photoshop_backup_kept", path=payload["backup"]))
        self._report_transfer_complete(transfer.imported_count, count, warnings)

    def _report_transfer_complete(self, imported_count, exported_count, warnings):
        # One sentence per case: joining translated halves would fix the
        # English word order for every language.
        if imported_count and exported_count:
            key = "bridge_imported_and_inserted"
        elif imported_count:
            key = "bridge_imported"
        else:
            key = "bridge_inserted"
        message = text(key, imported=imported_count, exported=exported_count)
        if warnings:
            message += "\n\n" + "\n".join(warnings)
        self._finish_apply("applied", message)

    def _clear_photoshop_export(self):
        job = self._photoshop_job
        self._photoshop_job = None
        transfer = self._pending_transfer_result
        self._pending_transfer_result = None
        if transfer is not None:
            shutil.rmtree(transfer.photoshop_launch.request_path.parent, ignore_errors=True)
        prepared = self._pending_prepared
        self._pending_prepared = None
        if prepared is not None:
            # Only a close finds a backdrop read still pending here.
            desktop_transfer.release_backdrop_script(prepared)
        self._photoshop_phase = None
        dialog = self._photoshop_progress_dialog
        self._photoshop_progress_dialog = None
        if dialog is not None:
            dialog.close()
        if job is not None:
            job.stop()
        self._sync_button()

    def _desktop_finished(self, process, exit_code, stderr):
        # Unload can deliver a final signal after the dock is disposed. close()
        # owns that cleanup; an exiting child must not touch the old UI.
        if self._closing or process is not self._process:
            return
        self._trace("desktop_finished", str(exit_code))
        self._take_process()
        # Apply arrives as a request while the mapper is open, so an exit only
        # means the user closed the window; nothing is applied on the way out.
        if int(exit_code) != 0:
            self._show(
                text("bridge"),
                stderr or text("bridge_process_exited", code=exit_code),
            )

    def _take_process(self):
        process = self._process
        self._process = None
        # The reader thread can outlive the dock. Its signal closures hold both
        # the process and this controller until explicitly disconnected.
        for connection in self._process_connections:
            process.disconnect(connection)
        self._process_connections = ()
        self._sync_button()
        return process

    def _show(self, title, message):
        self._trace(title, message)
        self._show_message_callback(
            self.QtWidgets,
            self.panel.widget,
            title,
            message,
        )

    def _open_photoshop_picker(self):
        if self._closing:
            return
        try:
            self._connect_photoshop()
        except Exception as exc:
            self._sync_button()
            self._reply_to_desktop({"type": "photoshop_connect_failed", "message": str(exc)})

    def _desktop_output(self, process, chunk):
        if process is not self._process:
            return
        self._stdout_buffer += self._stdout_decoder.decode(bytes(chunk))
        *lines, self._stdout_buffer = self._stdout_buffer.split("\n")
        for line in lines:
            line = line.strip()
            if line.startswith(DESKTOP_REQUEST_MARKER):
                self._desktop_request(line[len(DESKTOP_REQUEST_MARKER):])
            elif line:
                self._trace("desktop", line)

    def _desktop_request(self, payload):
        try:
            request = json.loads(payload)
            request_type = request.get("type")
        except (ValueError, AttributeError):
            request, request_type = {}, None
        self._trace("desktop_request", str(request_type))
        if request_type == "cancel_apply":
            # Acted on by the pipe's reader thread already; there is no reply.
            return
        if self._picking or self._photoshop_job is not None or self._applying_transfer:
            self._reply_to_desktop({"type": "failed", "message": text("bridge_busy_request")})
            return
        # Leave the stdout signal before opening a modal owner or editing Painter.
        if request_type == "connect_photoshop":
            # The PSD is remembered for the Painter target the mapper shows.
            self._connect_context = {
                key: request.get(key) for key in ("texture_set", "stack", "channel", "uv_tile")
            }
            self.QtCore.QTimer.singleShot(0, self._open_photoshop_picker)
        elif request_type == "apply" and request.get("manifest"):
            manifest = Path(request["manifest"])
            self.QtCore.QTimer.singleShot(0, lambda: self._apply_desktop_transfer(manifest))
        else:
            self._reply_to_desktop({
                "type": "failed",
                "message": f"Unsupported desktop request: {request_type or '(missing)'}",
            })

    def _apply_desktop_transfer(self, manifest_path):
        if self._closing:
            return
        self._apply_progress({"message": text("bridge_progress_preparing")})
        prepared = self._run_apply_step(
            lambda progress, cancelled: desktop_transfer.begin_transfer(
                manifest_path,
                settings=self.panel.user_settings,
                progress_callback=progress,
                cancelled=cancelled,
            )
        )
        if prepared is None:
            return
        if prepared.backdrop_launch is not None:
            self._start_backdrop_job(prepared)
        else:
            self._continue_apply(prepared, None)

    def _apply_cancelled(self):
        # Every Painter render is checked against the mapper's Cancel here and
        # while Photoshop reads the backdrops.
        process = self._process
        # Not cleared here: a Cancel pressed while the mapper still waited
        # for Painter arrives before this runs and must still count.
        return lambda: process is not None and process.interrupted.is_set()

    def _run_apply_step(self, step):
        """Run one synchronous Apply step, answering the mapper if it fails."""
        self._applying_transfer = True
        self._sync_button()
        cancelled = self._apply_cancelled()

        def progress(payload):
            self._apply_progress(payload)
            return not cancelled()

        try:
            return step(progress, cancelled)
        except exporter.ExportCancelled:
            self._report_apply_cancelled()
        except Exception as exc:
            self._finish_apply("apply_failed", str(exc))
        finally:
            self._applying_transfer = False
            self._sync_button()
        return None

    def _report_apply_cancelled(self):
        self._finish_apply(
            "apply_cancelled",
            text("bridge_apply_cancelled"),
        )

    def _start_backdrop_job(self, prepared):
        """Have Photoshop report what lies below the inserts; nothing is written."""
        self._apply_progress({"stage": "match", "message": text("bridge_progress_reading_photoshop")})
        try:
            launched, message = self.panel.launch_photoshop(
                prepared.backdrop_launch.launcher_path,
            )
        except Exception as exc:
            launched, message = False, str(exc)
        if not launched:
            desktop_transfer.release_backdrop_script(prepared)
            self._finish_apply("apply_failed", message)
            return
        self._trace("photoshop_backdrop_requested", str(prepared.backdrop_launch.launcher_path))
        self._pending_prepared = prepared
        self._photoshop_job = PhotoshopJob(
            self.QtCore,
            self.panel.widget,
            prepared.backdrop_launch,
            on_progress=self._update_backdrop_progress,
            on_done=self._backdrop_ready,
            on_failed=self._backdrop_failed,
            cancelled=self._apply_cancelled(),
            on_cancelled=self._backdrop_cancelled,
        )
        self._photoshop_job.start()
        self._sync_button()

    def _update_backdrop_progress(self, payload):
        total, completed = payload.get("total", 0), payload.get("completed", 0)
        if payload.get("phase") == "reading_backdrop" and isinstance(total, int) and total > 0:
            self._apply_progress({
                "stage": "match", "message": text("bridge_progress_reading_photoshop"),
                "completed": completed, "total": total,
            })

    def _take_backdrop_job(self):
        prepared = self._pending_prepared
        self._pending_prepared = None
        job = self._photoshop_job
        self._photoshop_job = None
        if job is not None:
            job.stop()
        self._sync_button()
        return prepared

    def _backdrop_ready(self, payload):
        prepared = self._take_backdrop_job()
        if prepared is not None and not self._closing:
            self._continue_apply(prepared, payload)

    def _abandon_backdrop_job(self):
        """End a backdrop read whose Apply does not go on to match."""
        prepared = self._take_backdrop_job()
        if prepared is not None:
            desktop_transfer.release_backdrop_script(prepared)

    def _backdrop_failed(self, message):
        self._abandon_backdrop_job()
        if not self._closing:
            self._finish_apply("apply_failed", message)

    def _backdrop_cancelled(self):
        self._abandon_backdrop_job()
        if not self._closing:
            self._report_apply_cancelled()

    def _continue_apply(self, prepared, backdrop_result):
        result = self._run_apply_step(
            lambda progress, cancelled: desktop_transfer.finish_transfer(
                prepared,
                backdrop_result,
                progress_callback=progress,
                cancelled=cancelled,
            )
        )
        if result is None:
            return
        if result.photoshop_launch is not None:
            self._start_photoshop_job(result.photoshop_launch, result)
        else:
            self._report_transfer_complete(result.imported_count, 0, result.warnings)

    def _apply_progress(self, payload):
        process = self._process
        if process is None:
            return
        # The pipe write is synchronous, so progress reaches the mapper while
        # Painter keeps working on its own thread and no Qt events are pumped
        # into a partially applied transfer.
        process.write((json.dumps({**payload, "type": "apply_progress"}) + "\n").encode("utf-8"))

    def _finish_apply(self, reply_type, message):
        """Report an Apply to the open mapper with a fresh Painter snapshot."""
        if self._process is not None:
            # Every Apply ends here, so a Cancel never outlives its own Apply.
            self._process.interrupted.clear()
        if self._process is None:
            # The mapper was closed while Photoshop worked; Painter is the only
            # place left to report the outcome.
            title = text("bridge_complete" if reply_type == "applied" else "bridge_incomplete")
            self._show(title, message)
            return
        reply = {"type": reply_type, "message": message}
        try:
            self._apply_progress({"message": text("bridge_progress_refreshing")})
            # The mapper stays open after Apply, so it needs Painter's new
            # layer tree to keep mapping against what is really there now.
            exporter.write_painter_snapshot(self._snapshot_path, self.panel.user_settings)
            self._write_document_map()
            reply["snapshot"] = str(self._snapshot_path)
        except Exception as exc:
            reply["message"] = f"{message}\n\n{text('bridge_layers_not_refreshed', error=exc)}"
        self._reply_to_desktop(reply)

    def _trace(self, event, detail="", *, reset=False):
        # Keep only lifecycle diagnostics, not snapshot data, so real host-only
        # failures can be distinguished from a missed click without exporting art.
        if self._trace_path is None:
            return
        try:
            with self._trace_path.open("w" if reset else "a", encoding="utf-8") as stream:
                stream.write(f"{datetime.now(timezone.utc).isoformat()} {event} {detail}\n")
        except OSError:
            pass


def attach(panel, show_message):
    """Attach the desktop bridge lifecycle to an initialized Painter panel."""
    if panel is None:
        raise RuntimeError("Painter panel must exist before desktop Bridge attaches.")
    return DesktopBridgeController(panel, show_message)


def _desktop_executable():
    configured = os.environ.get("RIZUM_PT_BRIDGE_DESKTOP", "").strip()
    if configured:
        path = Path(configured)
    else:
        plugin_root = Path(__file__).resolve().parents[2]
        filename = "pt-bridge.exe" if sys.platform == "win32" else "pt-bridge"
        path = plugin_root / "desktop" / "dist" / filename
    if not path.is_file():
        raise FileNotFoundError(text("bridge_runtime_missing"))
    return path


def _photoshop_export_error_summary(payload):
    if not isinstance(payload, dict):
        return text("photoshop_invalid_result")
    errors = payload.get("errors")
    if not isinstance(errors, list) or not errors:
        return text("photoshop_no_error_detail")
    lines = []
    for entry in errors[:8]:
        if isinstance(entry, dict):
            layer = entry.get("layer") or entry.get("name") or text("photoshop")
            detail = entry.get("error") or entry.get("message") or text("unknown_error")
            lines.append(f"{layer}: {detail}")
        else:
            lines.append(str(entry))
    if len(errors) > 8:
        lines.append(text("photoshop_more_errors", count=len(errors) - 8))
    return "\n".join(lines)
