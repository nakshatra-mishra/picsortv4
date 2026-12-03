"""SmartSort V1.5.1: local pywebview interface and a restricted Python bridge.

The HTML is self-contained. Only the methods listed in main() are exposed to
JavaScript. Model features, source reference paths, and image access allowlists
stay in Python. The engine owns image processing and all persistent changes.
"""

from __future__ import annotations

import base64
from datetime import datetime
import io
import json
import logging
import math
import os
from pathlib import Path
import threading
import traceback
import uuid

from PIL import Image, ImageOps
from engine import ImageSorterEngine, ScanCancelled, VALID_EXTENSIONS, MAX_SCAN_IMAGES, MIN_FAMILY_REFERENCES, VERSION

BASE = Path(__file__).resolve().parent
PAGE_SIZE = 48
REFERENCE_LIMIT = 24


def _public_report(value):
    """Copy JSON-safe diagnostics without ever exposing model vectors."""
    private = {"feature", "features", "embedding", "embeddings", "vector", "discovered_clusters"}
    if isinstance(value, dict):
        return {str(key): _public_report(item) for key, item in value.items() if key not in private}
    if isinstance(value, (list, tuple)):
        return [_public_report(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return "[diagnostic value omitted]"


def _fingerprint(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class Bridge:
    """Serialize mutations and serve images only from approved snapshots."""

    def __init__(self, engine=None):
        self.engine = engine if engine is not None else ImageSorterEngine()
        self._window = None
        self.lock = threading.RLock()
        self.cancel_event = threading.Event()
        self.worker = None
        self.busy = False
        self._dialog_open = False
        self._closing = False
        self.source = None
        self.files = []
        self._preferences = self.engine.get_preferences()
        self.output = self.engine.default_output()
        self.stats = {}
        self.message = "Your library is ready"
        self.progress = [0, 0]
        self.error = ""
        self.revision = 0
        self.job = ""
        self.items = {}
        self.groups = {}
        self.suggestions = {}
        self.counts = {}
        self._categories = {}
        self._group_previews = {}
        self._members = []
        self._family_counts = {}
        self._duplicates = []
        self._duplicate_images = {}
        self._near_duplicates = []
        self._undo_status = {"available": False, "label": ""}
        self._album_covers = {}
        self._activity = []
        self._rename_plan = None
        self._restore_plan = None
        self._search = None
        self._failed_inputs = []
        self._enrollment_generation = ""
        self._enrollment_member = None
        self._enrollment_files = []
        self._enrollment_ready = False
        self._enrollment_error = ""
        self._candidate_faces = {}
        self._enrollment_output = None
        self._operation_plan = None
        self._category_state = {"categories": [], "hide_empty": False}
        self._people_hints = {}
        self._runtime = {}
        self._refresh()

    def _read_library(self, output):
        """Build a complete candidate snapshot before changing the active output."""
        items, groups, counts, seen = {}, {}, {}, set()
        root = Path(output).resolve()
        raw_metadata = self.engine.library_metadata(output)
        metadata = {os.path.normcase(str(Path(path).resolve())): value for path, value in raw_metadata.items()}
        descriptions = {
            os.path.normcase(str(Path(path).resolve())): value
            for path, value in self.engine.get_photo_descriptions(output).items()
        }
        members = []
        for member in self.engine.family_members():
            members.append({
                "id": str(member["id"]), "name": str(member["name"]),
                "references": int(member.get("references", 0)),
                "active": bool(member.get("active", int(member.get("references", 0)) >= MIN_FAMILY_REFERENCES)),
                "preview": member.get("preview"),
            })
        member_ids = {member["id"] for member in members}
        raw_labels = self.engine.family_labels(output)
        labels = {
            os.path.normcase(str(Path(path).resolve())): [str(mid) for mid in ids if str(mid) in member_ids]
            for path, ids in raw_labels.items()
        }

        def add(paths, category, group=""):
            added = 0
            for path in paths:
                resolved = Path(path).resolve()
                identity = os.path.normcase(str(resolved))
                if identity in seen or not resolved.is_relative_to(root):
                    continue
                seen.add(identity)
                key = str(len(items))
                items[key] = {
                    "id": key, "name": resolved.name, "category": category,
                    "group": group, "path": str(resolved), "family": labels.get(identity, []),
                    **self._photo_metadata(metadata.get(identity, {})),
                    "description": self._description(descriptions.get(identity, {})),
                }
                added += 1
            counts[category] = counts.get(category, 0) + added
            return added

        for category in self.engine.get_output_categories(output):
            if category != "Others":
                add(self.engine.get_category_images(output, category), category)
        discovered = self.engine.get_discovered_clusters(output)
        for group, paths in discovered.items():
            groups[group] = add(paths, "Others", group)
        suggestions = self.engine.get_cluster_suggestions(output, discovered)
        family_counts = {member["id"]: 0 for member in members}
        family_counts["all"] = 0
        for item in items.values():
            if item["family"] or item["category"] == "Family":
                family_counts["all"] += 1
            for mid in set(item["family"]):
                family_counts[mid] = family_counts.get(mid, 0) + 1

        duplicate_groups, duplicate_images = [], {}
        for raw in self.engine.get_duplicate_groups(output):
            gid = str(raw["id"])
            group = {"id": gid, "kind": str(raw.get("kind", "exact")), "existing": None, "incoming": []}
            for role, entries in (("existing", [raw.get("existing")]), ("incoming", raw.get("incoming", []))):
                for entry in entries:
                    if not entry:
                        continue
                    iid = str(entry["id"])
                    safe = {"id": iid, "name": str(entry.get("name") or Path(entry["path"]).name)}
                    if role == "existing":
                        group[role] = safe
                    else:
                        group[role].append(safe)
                    path = Path(entry["path"])
                    try:
                        if not path.is_symlink() and path.is_file():
                            duplicate_images[("exact", gid, iid)] = (str(path.resolve()), _fingerprint(path), gid)
                    except OSError:
                        pass  # The decision still reports a now-missing source through the engine.
            group["count"] = len(group["incoming"]) + (1 if group["existing"] else 0)
            duplicate_groups.append(group)
        near_groups = []
        for raw in self.engine.get_near_duplicate_groups(output):
            gid = str(raw["id"])
            public = {"id": gid, "kind": "similar", "members": [], "recommended_id": str(raw["recommended_id"])}
            for entry in raw.get("members", []):
                iid = str(entry.get("id") or entry["file_hash"])
                safe = {"id": iid, "name": str(entry.get("name") or Path(entry["path"]).name),
                        "width": int(entry.get("width") or 0), "height": int(entry.get("height") or 0),
                        "size": int(entry.get("size") or 0)}
                public["members"].append(safe)
                path = Path(entry["path"])
                try:
                    if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root):
                        duplicate_images[("similar", gid, iid)] = (str(path.resolve()), _fingerprint(path), str(entry["file_hash"]))
                except OSError:
                    pass
            public["count"] = len(public["members"])
            near_groups.append(public)
        paths_to_keys = {os.path.normcase(item["path"]): key for key, item in items.items()}
        covers = {}
        for album, value in self.engine.get_album_covers(output).items():
            cover_path = value.get("path")
            key = paths_to_keys.get(os.path.normcase(str(Path(cover_path).resolve()))) if cover_path else None
            covers[str(album)] = {"key": key, "manual": bool(value.get("manual")), "count": int(value.get("count", 0))}
        activity = [{field: row.get(field) for field in ("id", "kind", "label", "created", "undone", "count")}
                    for row in self.engine.recent_activity(output, limit=100)]
        return {
            "items": items, "groups": groups, "counts": counts, "suggestions": suggestions,
            "group_previews": {group: [item["id"] for item in items.values() if item["group"] == group][:3] for group in groups},
            "members": members, "family_counts": family_counts, "duplicates": duplicate_groups,
            "duplicate_images": duplicate_images, "categories": dict(self.engine.categories),
            "near_duplicates": near_groups, "undo": self.engine.get_undo_status(output),
            "covers": covers, "activity": activity,
            "category_state": self.engine.category_state(output),
            "people_hints": self.engine.get_discovery_people_hints(output),
        }

    def _refresh(self, output=None):
        proposed = self.output if output is None else str(output)
        snapshot = self._read_library(proposed)
        if proposed != self.output:
            self._search = None
            self._restore_plan = None
        self.output = proposed
        self.items = snapshot["items"]
        self.groups = snapshot["groups"]
        self.counts = snapshot["counts"]
        self.suggestions = snapshot["suggestions"]
        self._group_previews = snapshot["group_previews"]
        self._categories = snapshot["categories"]
        self._members = snapshot["members"]
        self._family_counts = snapshot["family_counts"]
        self._duplicates = snapshot["duplicates"]
        self._duplicate_images = snapshot["duplicate_images"]
        self._near_duplicates = snapshot["near_duplicates"]
        self._undo_status = snapshot["undo"]
        self._album_covers = snapshot["covers"]
        self._activity = snapshot["activity"]
        self._category_state = snapshot["category_state"]
        self._people_hints = snapshot["people_hints"]
        self._runtime = self.engine.runtime_status()
        if self._operation_plan and self._operation_plan.get("revision") is not None:
            self._operation_plan = None
        self._rename_plan = None
        self.revision += 1

    def state(self):
        with self.lock:
            return {
                "busy": self.busy or self._dialog_open, "job": self.job,
                "source": self.source or (f"{len(self.files)} selected files" if self.files else ""),
                "output": self.output, "categories": dict(self._categories),
                "counts": dict(self.counts), "groups": dict(self.groups),
                "suggestions": _public_report(self.suggestions), "group_previews": dict(self._group_previews), "stats": _public_report(self.stats),
                "message": self.message, "progress": list(self.progress), "error": self.error,
                "revision": self.revision, "device": self.engine.device_label,
                "total": len(self.items), "notices": list(self.engine.startup_warnings),
                "family_members": [dict(member) for member in self._members],
                "family_counts": dict(self._family_counts),
                "duplicate_groups": len(self._duplicates),
                "duplicate_pending": sum(len(group["incoming"]) for group in self._duplicates),
                "enrollment_generation": self._enrollment_generation,
                "enrollment_ready": self._enrollment_ready,
                "input_limit": MAX_SCAN_IMAGES, "reference_minimum": MIN_FAMILY_REFERENCES,
                "preferences": dict(self._preferences), "undo": dict(self._undo_status),
                "favorites": sum(item["favorite"] for item in self.items.values()),
                "near_duplicate_groups": len(self._near_duplicates),
                "retry_count": len(self._failed_inputs),
                "album_covers": _public_report(self._album_covers),
                "captioning": _public_report(self.engine.caption_status()),
                "category_state": _public_report(self._category_state),
                "people_hints": _public_report(self._people_hints),
                "runtime": _public_report(self._runtime),
                "formats": _public_report(self.engine.format_support()),
                "operation_preview": _public_report(self._operation_plan),
                "search": ({"query": self._search["query"], "ready": self._search["ready"],
                            "kind": self._search.get("kind", "text"),
                            "total": len(self._search["matches"]), "generation": self._search["generation"]}
                           if self._search else None),
            }

    def _guard(self):
        if self._closing:
            raise RuntimeError("The application is closing.")
        if self.busy or self._dialog_open:
            raise RuntimeError("Wait for the current operation to finish.")

    def _dialog(self, files=False):
        import webview
        with self.lock:
            self._guard()
            if self._window is None:
                raise RuntimeError("The desktop window is not ready.")
            self._dialog_open = True
        try:
            mode = webview.FileDialog.OPEN if files else webview.FileDialog.FOLDER
            options = {"allow_multiple": files}
            if files:
                patterns = ";".join("*" + ext for ext in VALID_EXTENSIONS)
                options["file_types"] = (f"Images ({patterns})", "All files (*.*)")
            result = self._window.create_file_dialog(mode, **options)
            return [result] if isinstance(result, str) else list(result or [])
        finally:
            with self.lock:
                self._dialog_open = False

    def choose(self, kind):
        if kind not in ("source", "files", "output"):
            raise ValueError("Invalid selection.")
        result = self._dialog(files=kind == "files")
        with self.lock:
            self._guard()
            if result:
                if kind == "source":
                    self.source, self.files = result[0], []
                    self._failed_inputs = []
                elif kind == "files":
                    self.source, self.files = None, result
                    self._failed_inputs = []
                else:
                    proposed = self.engine.validate_paths([], result[0])
                    self._refresh(proposed)
                    self._preferences = self.engine.set_preferences({"output_folder": self.output})
            return self.state()

    def set_output(self, path):
        with self.lock:
            self._guard()
            proposed = self.engine.validate_paths([], path)
            self._refresh(proposed)
            self._preferences = self.engine.set_preferences({"output_folder": self.output})
            return self.state()

    def _progress(self, done, total, message):
        with self.lock:
            self.progress = [int(done), int(total)]
            self.message = str(message)

    def _start(self, work, job="operation", message="Working…", after_refresh=None):
        self._guard()
        self._operation_plan = None
        self.busy, self.error, self.job = True, "", job
        self.message, self.progress = message, [0, 0]
        self.stats = {}
        self.cancel_event = threading.Event()

        def run():
            succeeded = False
            try:
                work()
                succeeded = True
            except ScanCancelled:
                with self.lock:
                    self.message = "Cancelled; completed work preserved."
            except Exception as exc:
                self.engine.logger.exception("UI operation failed")
                with self.lock:
                    self.error = str(exc)
                    self.message = "Operation stopped — see details"
            finally:
                with self.lock:
                    try:
                        self._refresh()
                        if succeeded and after_refresh is not None:
                            after_refresh()
                    except Exception as exc:
                        self.engine.logger.exception("Could not refresh the output snapshot")
                        self.error = (self.error + "\n" if self.error else "") + f"Could not refresh: {exc}"
                        self._operation_plan = None
                    self.busy = False
                    self.job = ""

        self.worker = threading.Thread(target=run, name=f"smartsort-{job}", daemon=False)
        try:
            self.worker.start()
        except Exception as exc:
            self.worker = None
            self.busy, self.job = False, ""
            self.error = str(exc)
            self.message = "Could not start background work"
            raise RuntimeError(self.message + f": {exc}") from exc
        return True

    @staticmethod
    def _settings(settings):
        if not isinstance(settings, dict):
            raise ValueError("Invalid scan settings.")
        batch = int(settings.get("batch", 16))
        threshold = float(settings.get("threshold", .25))
        device = settings.get("device", "auto")
        face_threshold = float(settings.get("face_threshold", .50))
        if not 1 <= batch <= 128 or not .18 <= threshold <= .34 or device not in ("auto", "cpu", "cuda"):
            raise ValueError("Check the batch size, match threshold, and compute device.")
        if not math.isfinite(face_threshold) or not .35 <= face_threshold <= .90:
            raise ValueError("Family match threshold must be between 0.35 and 0.90.")
        return batch, threshold, device, face_threshold

    def scan(self, settings):
        with self.lock:
            self._guard()
            if not self.source and not self.files:
                raise ValueError("Select a source folder or files first.")
            batch, threshold, device, face_threshold = self._settings(settings)
            output, source, paths = self.output, self.source, list(self.files)
            self._failed_inputs = []
            recursive = bool(settings.get("recursive", True))
            family_enabled = bool(settings.get("family_enabled", True))
            clustering = self.engine.clustering_options(settings.get("clustering"))
            self.stats = {}

            def work():
                discovery = {}
                if source:
                    files = self.engine.discover_images(source, output, recursive, self.cancel_event, report=discovery)
                else:
                    files, skipped = [], []
                    for path in paths:
                        if Path(path).suffix.lower() in VALID_EXTENSIONS:
                            files.append(path)
                        else:
                            skipped.append(path)
                    files = list(dict.fromkeys(files))
                    discovery = {"unsupported_skipped": len(skipped), "unsupported_files": skipped[:50]}
                with self.lock:
                    self.stats = dict(discovery, supported_found=len(files))
                if len(files) > MAX_SCAN_IMAGES:
                    raise ValueError(f"This scan has {len(files):,} supported images. Select at most {MAX_SCAN_IMAGES:,} per scan.")
                if not files:
                    with self.lock:
                        self.stats = discovery
                    raise ValueError("No supported images found. Check the skipped-file report or choose another source.")
                stats = self.engine.process_images(
                    files, output, confidence_threshold=threshold, progress_callback=self._progress,
                    cancel_event=self.cancel_event, batch_size=batch,
                    source_roots=[source] if source else [], device=device,
                    cluster_settings=clustering, family_enabled=family_enabled,
                    face_threshold=face_threshold, discovery_report=discovery,
                    caption_settings={"enabled": bool(settings.get("captioning_enabled", True)),
                                      "automatic": bool(settings.get("captioning_auto", True))},
                )
                with self.lock:
                    self.stats = _public_report(stats)
                    allowed = {os.path.normcase(str(Path(path).resolve())) for path in files}
                    self._failed_inputs = list(dict.fromkeys(str(error.get("path")) for error in stats.get("errors", [])
                        if error.get("path") and os.path.normcase(str(Path(error["path"]).resolve())) in allowed))
                    self.message = "Cancelled; completed work preserved." if stats.get("cancelled") else "Scan complete"
                    problems = self._report_problems(stats)
                    if problems:
                        self.error = json.dumps(_public_report(problems), indent=2)
                        self.message = ("Stopped safely; completed work was preserved. Some items need attention."
                                        if stats.get("cancelled") else "Finished with some items needing attention — open Details")

            return self._start(work, "scan", "Discovering images…")

    def cancel(self):
        with self.lock:
            self.cancel_event.set()
            if self.busy:
                self.message = "Stopping safely after the current operation…"
        return True

    @staticmethod
    def _description(value):
        """Publish text only; caption internals and model data remain private."""
        if not isinstance(value, dict):
            return {"text": "", "source": "", "concepts": []}
        concepts = value.get("concepts") or []
        return {"text": str(value.get("text") or ""),
                "source": str(value.get("source") or ""),
                "concepts": [str(item) for item in concepts[:20]] if isinstance(concepts, list) else [],
                "updated_at": value.get("updated_at") if isinstance(value.get("updated_at"), (int, float)) else None}

    @staticmethod
    def _photo_metadata(values):
        def timestamp(value):
            if isinstance(value, (int, float)):
                if not math.isfinite(value):
                    return 0.0
                try:
                    datetime.fromtimestamp(value)
                    return float(value)
                except (OverflowError, OSError, ValueError):
                    return 0.0
            if isinstance(value, str) and value:
                try:
                    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
                except (OverflowError, OSError, ValueError):
                    try:
                        return datetime.strptime(value, "%Y:%m:%d %H:%M:%S").timestamp()
                    except (OverflowError, OSError, ValueError):
                        return 0.0
            return 0.0
        taken = timestamp(values.get("taken_at"))
        added = timestamp(values.get("added_at"))
        return {"favorite": bool(values.get("favorite", False)), "taken_at": taken,
                "added_at": added, "width": int(values.get("width") or 0),
                "height": int(values.get("height") or 0), "size": int(values.get("size") or 0),
                "date_source": str(values.get("date_source") or "unknown"),
                "date_group": datetime.fromtimestamp(taken).strftime("%Y-%m") if taken else "undated"}

    def gallery(self, category, group, query, page, sort, filters=None):
        with self.lock:
            category, group, query = str(category or ""), str(group or ""), str(query or "")
            filters = filters or {}
            people = {str(mid) for mid in filters.get("people", [])}
            match_all = bool(filters.get("match_all", True))
            use_search = bool(filters.get("search", False)) and self._search is not None
            matches = self._search["matches"] if use_search else None

            def accepted(item):
                if category == "family:all":
                    included = bool(item["family"]) or item["category"] == "Family"
                elif category.startswith("family:"):
                    included = category[7:] in item["family"]
                elif category == "library:favorites":
                    included = item["favorite"]
                elif category == "library:recent":
                    included = True
                else:
                    included = not category or item["category"] == category
                if not included or (group and item["group"] != group):
                    return False
                if query.casefold() not in item["name"].casefold():
                    return False
                if filters.get("favorites") and not item["favorite"]:
                    return False
                tags = set(item["family"])
                if people and not (people <= tags if match_all else bool(people & tags)):
                    return False
                if matches is not None and os.path.normcase(item["path"]) not in matches:
                    return False
                return True

            rows = [dict(item) for item in self.items.values() if accepted(item)]
            for item in rows:
                item["score"] = matches.get(os.path.normcase(item["path"])) if matches is not None else None
            if matches is not None and sort == "relevance":
                rows.sort(key=lambda item: (-(item["score"] or 0), item["name"].casefold()))
            elif sort == "added_desc":
                rows.sort(key=lambda item: (-item["added_at"], item["name"].casefold()))
            elif sort in ("date_desc", "date_asc"):
                rows.sort(key=lambda item: (item["taken_at"] == 0,
                          (-item["taken_at"] if sort == "date_desc" else item["taken_at"]), item["name"].casefold()))
            else:
                rows.sort(key=lambda item: (item["name"].casefold(), item["id"]), reverse=sort == "desc")
            pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
            page = max(1, min(int(page), pages))
            public = [{key: value for key, value in item.items() if key != "path"}
                      for item in rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]]
            return {"items": public, "total": len(rows), "pages": pages, "page": page, "revision": self.revision}

    @staticmethod
    def _render_image(path, large=False):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            return None
        before = _fingerprint(path)
        with Image.open(path) as source:
            picture = ImageOps.exif_transpose(source)
            try:
                dimensions = list(picture.size)
                picture.thumbnail((1600, 1600) if large else (360, 280))
                rgb = picture.convert("RGB")
                try:
                    buffer = io.BytesIO()
                    rgb.save(buffer, "JPEG", quality=85 if large else 75)
                finally:
                    rgb.close()
            finally:
                picture.close()
        if before != _fingerprint(path):
            return None
        return {"src": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
                "dimensions": dimensions, "size": before[2]}

    def image(self, key, revision, large=False):
        with self.lock:
            if revision != self.revision or str(key) not in self.items:
                return None
            path = Path(self.items[str(key)]["path"])
            output = Path(self.output).resolve()
        try:
            if not path.resolve().is_relative_to(output):
                return None
            result = self._render_image(path, bool(large))
            with self.lock:
                return result if revision == self.revision else None
        except Exception:
            return None

    def move(self, keys, revision, target):
        with self.lock:
            self._guard()
            if revision != self.revision:
                raise ValueError("The gallery changed. Refresh your selection.")
            if not isinstance(keys, list) or any(str(key) not in self.items for key in keys):
                raise ValueError("Select images from the current gallery.")
            paths = list(dict.fromkeys(self.items[str(key)]["path"] for key in keys))
            if not paths:
                raise ValueError("Select images first.")
            output = self.output

            def work():
                moved = self.engine.move_images_to_category(paths, output, target, self.cancel_event)
                with self.lock:
                    self.message = f"Moved {len(moved)} images"
                    if self.engine.last_move_errors:
                        self.error = json.dumps(_public_report(self.engine.last_move_errors), indent=2)

            return self._start(work, "move", "Moving selected output copies…")

    def preview_category(self, operation, name, options, revision):
        with self.lock:
            self._guard()
            if revision != self.revision:
                raise ValueError("The library changed. Open the album options again.")
            if operation not in {"create", "edit", "rename", "merge", "delete", "reset_defaults"}:
                raise ValueError("Unknown album operation.")
            if not isinstance(name, str) or not isinstance(options, dict):
                raise ValueError("Check the album details.")
            output = self.output

            def work():
                report = self.engine.preview_category_change(output, operation, name, options,
                    cancel_event=self.cancel_event, progress_callback=self._progress)
                public = {key: _public_report(report.get(key)) for key in
                          ("operation", "name", "target", "count", "warnings", "changed", "destinations", "added_defaults")}
                public["description"] = str(options.get("description") or "")
                public["items"] = [{"name": str(item.get("name") or Path(item.get("path", "")).name)}
                                   for item in report.get("items", [])[:100]]
                with self.lock:
                    self._operation_plan = {"kind": "category", "token": str(report["token"]),
                                            "revision": None, "report": public}
                    self.message = "Album change ready to review."

            return self._start(work, "category-preview", "Preparing an album change preview…", self._finish_operation_preview)

    def _finish_operation_preview(self):
        if self._operation_plan:
            self._operation_plan["revision"] = self.revision

    def apply_operation(self, token, revision):
        with self.lock:
            self._guard()
            plan = self._operation_plan
            if (not plan or str(token) != plan["token"] or revision != self.revision or
                    plan["revision"] != self.revision):
                raise ValueError("This preview is out of date. Preview the change again.")
            kind, output = plan["kind"], self.output

            def work():
                options = {"cancel_event": self.cancel_event, "progress_callback": self._progress}
                if kind == "category":
                    report = self.engine.apply_category_change(output, str(token), **options)
                    if plan["report"].get("operation") == "reset_defaults" and report.get("completed"):
                        self._preferences = self.engine.set_preferences({"categories_onboarded": True})
                    self._completed(report, "Album change saved. Undo is available for supported changes.")
                elif kind == "legacy":
                    report = self.engine.import_legacy_data(str(token), **options)
                    with self.lock:
                        self._preferences = self.engine.get_preferences()
                        self._search = None
                        if report.get("output_folder"):
                            self.output = str(report["output_folder"])
                    self._completed(report, "Previous SmartSort data imported. A backup of current metadata was saved.")
                elif kind == "relocate":
                    report = self.engine.relocate_library(str(token), **options)
                    with self.lock:
                        self.output = str(report["output_folder"])
                        self._preferences = self.engine.get_preferences()
                        self._search = None
                    self._completed(report, "Library location updated. Photo files stayed in place.")
                else:
                    raise ValueError("Unknown operation preview.")
            return self._start(work, kind + "-apply", "Applying the reviewed change…")

    def category_preferences(self, revision, name=None, pinned=None, hide_empty=None):
        with self.lock:
            self._guard()
            if revision != self.revision:
                raise ValueError("The library changed. Refresh the album list.")
            self.engine.set_category_preferences(self.output, name=name, pinned=pinned, hide_empty=hide_empty)
            self._refresh()
            return self.state()

    def promote(self, group, name, description):
        with self.lock:
            self._guard()
            if group not in self.groups or not str(name).strip():
                raise ValueError("Choose an existing cluster and enter a category name.")
            output = self.output

            def work():
                category = self.engine.promote_cluster(output, group, name, description, self.cancel_event)
                with self.lock:
                    self.message = f"Promoted to {category}"

            return self._start(work, "promote", "Promoting cluster…")

    def recluster(self, settings):
        with self.lock:
            self._guard()
            batch, _threshold, device, _face = self._settings(settings)
            options = self.engine.clustering_options(settings.get("clustering"))
            output = self.output
            self.stats = {}

            def work():
                report = self.engine.recluster_others(output, options, self._progress, self.cancel_event, device, batch)
                with self.lock:
                    self.stats = _public_report(report)
                    if report.get("clustering_skipped"):
                        self.message = "Regrouping skipped — see report"
                    elif report.get("cluster_errors"):
                        self.message = "Regrouped with warnings — see report"
                    else:
                        self.message = f"Regrouped {report.get('cluster_images', 0)} Others images · {report.get('regrouped', 0)} moved"

            return self._start(work, "recluster", "Preparing Others for reclustering…")

    def merge(self, source, target, revision):
        with self.lock:
            self._guard()
            if revision != self.revision or source not in self.groups or target not in self.groups:
                raise ValueError("The gallery changed. Refresh and try again.")
            output = self.output

            def work():
                report = self.engine.merge_clusters(output, source, target, self.cancel_event)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = f"Merged {report.get('moved', 0)} images into {target}"
                    if report.get("errors"):
                        self.error = json.dumps(_public_report(report["errors"]), indent=2)

            return self._start(work, "merge", "Merging discovered groups…")

    def refresh_library(self):
        with self.lock:
            self._guard()
            self._refresh()
            return self.state()

    def choose_family_references(self, member_id=None):
        with self.lock:
            self._guard()
            if member_id is not None and str(member_id) not in {member["id"] for member in self._members}:
                raise ValueError("Choose an existing family member.")
        paths = self._dialog(files=True)
        with self.lock:
            self._guard()
            if not paths:
                return False
            if len(paths) > REFERENCE_LIMIT:
                raise ValueError(f"Choose at most {REFERENCE_LIMIT} reference photos at a time.")
            return self._prepare_family_references(paths, member_id)

    def discovery_photos(self, group, revision, page=1):
        """Bounded photo selection; JavaScript receives no reference/source paths."""
        with self.lock:
            if revision != self.revision or str(group) not in self.groups:
                raise ValueError("This group changed. Open it again.")
            items = [item for item in self.items.values() if item["group"] == str(group)]
            pages = max(1, (len(items) + 23) // 24)
            page = max(1, min(int(page), pages))
            return {"items": [{key: item[key] for key in ("id", "name", "family")}
                              for item in items[(page - 1) * 24:page * 24]],
                    "page": page, "pages": pages, "total": len(items), "revision": self.revision}

    def references_from_discovery(self, group, keys, revision, member_id=None):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            if str(group) not in self.groups or any(self.items[str(key)]["group"] != str(group) for key in keys):
                raise ValueError("Choose photos from this discovery only.")
            if member_id is not None:
                self._member(member_id)
            if len(paths) > REFERENCE_LIMIT:
                raise ValueError(f"Choose at most {REFERENCE_LIMIT} photos for reference review.")
            return self._prepare_family_references(paths, member_id, output=self.output)

    def add_discovery_person(self, group, keys, revision, member_id):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            if str(group) not in self.groups or any(self.items[str(key)]["group"] != str(group) for key in keys):
                raise ValueError("Choose photos from this discovery only.")
            self._member(member_id)
            output = self.output

            def work():
                report = self.engine.add_photos_to_person(output, paths, str(member_id),
                    cancel_event=self.cancel_event, progress_callback=self._progress)
                self._completed(report, "Added the reviewed photos to this person's album. Existing people tags were preserved.")
            return self._start(work, "people", "Adding reviewed photos to this person…")

    def analyze_people(self, group, revision):
        with self.lock:
            self._guard()
            if revision != self.revision or str(group) not in self.groups:
                raise ValueError("This group changed. Open it again.")
            output = self.output

            def work():
                report = self.engine.analyze_discovery_people(output, str(group),
                    cancel_event=self.cancel_event, progress_callback=self._progress)
                self._completed(report, "Face check complete. Review who appears in the photos before naming a person.")
            return self._start(work, "people-analysis", "Checking this discovery for faces…")

    def _prepare_family_references(self, paths, member_id=None, output=None):
        """Private testable entry point; source paths cannot be supplied by JS."""
        self._guard()
        if len(paths) > REFERENCE_LIMIT:
            raise ValueError(f"Choose at most {REFERENCE_LIMIT} reference photos at a time.")
        self._enrollment_generation = uuid.uuid4().hex
        self._enrollment_member = str(member_id) if member_id is not None else None
        self._enrollment_output = output
        self._enrollment_files, self._candidate_faces = [], {}
        self._enrollment_ready, self._enrollment_error = False, ""

        def work():
            try:
                prepared = self.engine.prepare_family_references(
                    paths, cancel_event=self.cancel_event, progress_callback=self._progress)
                public_rows, candidates = [], {}
                for row in prepared:
                    path = str(row.get("path", ""))
                    filename = Path(path).name or "Reference photo"
                    file_id = uuid.uuid4().hex
                    public = {"id": file_id, "name": filename, "faces": [], "error": ""}
                    if row.get("error"):
                        public["error"] = str(row["error"]).replace(path, filename) if path else str(row["error"])
                    for face in row.get("faces", []):
                        face_id = uuid.uuid4().hex
                        candidates[face_id] = {
                            "file_hash": row["file_hash"], "feature": face["feature"],
                            "thumbnail": face.get("thumbnail"), "face_index": int(face["index"]),
                            "source_name": filename,
                        }
                        public["faces"].append({
                            "id": face_id, "index": int(face["index"]),
                            "thumbnail": face.get("thumbnail"),
                            "warning": str(face.get("quality_warning", "")),
                        })
                    if not public["faces"] and not public["error"]:
                        public["error"] = "No usable face found. Try a clearer photo."
                    public_rows.append(public)
                with self.lock:
                    self._enrollment_files = public_rows
                    self._candidate_faces = candidates
                    self.message = "Reference photos ready. Choose this person's face in each photo."
            except Exception as exc:
                message = str(exc)
                for original in paths:
                    message = message.replace(str(original), Path(original).name)
                with self.lock:
                    self._enrollment_error = "Preparation cancelled." if isinstance(exc, ScanCancelled) else message
                if isinstance(exc, ScanCancelled):
                    raise
                raise RuntimeError(message) from exc
            finally:
                with self.lock:
                    self._enrollment_ready = True

        return self._start(work, "family-references", "Finding faces in reference photos…")

    def enrollment(self):
        with self.lock:
            return {
                "generation": self._enrollment_generation, "member_id": self._enrollment_member,
                "ready": self._enrollment_ready, "error": self._enrollment_error,
                "files": _public_report(self._enrollment_files),
            }

    def save_family(self, name, selected_face_ids, generation, member_id=None):
        with self.lock:
            self._guard()
            target = str(member_id) if member_id is not None else None
            if generation != self._enrollment_generation or target != self._enrollment_member:
                raise ValueError("Reference selection changed. Choose the current reference photos again.")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("Enter the person's name.")
            if not isinstance(selected_face_ids, list) or not selected_face_ids:
                raise ValueError("Choose the person's face in at least one reference photo.")
            if any(key not in self._candidate_faces for key in selected_face_ids):
                raise ValueError("The reference selection is no longer available.")
            references = [dict(self._candidate_faces[key]) for key in dict.fromkeys(selected_face_ids)]
            hashes = [reference["file_hash"] for reference in references]
            if len(hashes) != len(set(hashes)):
                raise ValueError("Choose only one face per source photo; duplicate photos count as one reference.")
            if target is None and len(hashes) < MIN_FAMILY_REFERENCES:
                raise ValueError(f"A new person needs at least {MIN_FAMILY_REFERENCES} different approved reference photos. Add varied references later.")
            if len(references) > REFERENCE_LIMIT:
                raise ValueError(f"A member can have at most {REFERENCE_LIMIT} references.")
            output = self._enrollment_output

            def work():
                saved = self.engine.save_family_member(name.strip(), references, member_id=target)
                report = (self.engine.associate_approved_references(output, str(saved), hashes)
                          if output else {})
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = f"Saved references for {name.strip()}" + (" and tagged the approved library photos." if output else ".")
                    self._candidate_faces, self._enrollment_files = {}, []
                    self._enrollment_generation = uuid.uuid4().hex
                    self._enrollment_member = str(saved)
                    self._enrollment_output = None
                    self._enrollment_ready = True

            return self._start(work, "family-save", "Saving family references…")

    def _member(self, member_id):
        member = next((member for member in self._members if member["id"] == str(member_id)), None)
        if member is None:
            raise ValueError("This family member is no longer available.")
        return member

    def family_details(self, member_id):
        with self.lock:
            member = dict(self._member(member_id))
            references = self.engine.family_references(str(member_id))
            return {
                "member": member,
                "references": [{"id": str(reference["id"]), "thumbnail": reference.get("thumbnail")}
                               for reference in references],
                "revision": self.revision,
            }

    def family_change(self, action, member_id, value=""):
        with self.lock:
            self._guard()
            self._member(member_id)
            if action == "rename":
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Enter the person's name.")
                self.engine.rename_family_member(str(member_id), value.strip())
            elif action == "remove":
                self.engine.remove_family_member(str(member_id))
            else:
                raise ValueError("Unknown family operation.")
            self._refresh()
            return self.state()

    def remove_family_reference(self, member_id, reference_id):
        with self.lock:
            self._guard()
            self._member(member_id)
            ids = {str(reference["id"]) for reference in self.engine.family_references(str(member_id))}
            if str(reference_id) not in ids:
                raise ValueError("This reference no longer belongs to the selected person.")
            self.engine.remove_family_reference(str(reference_id))
            self._refresh()
            return self.family_details(member_id)

    def recheck_family(self, threshold=.50):
        with self.lock:
            self._guard()
            threshold = float(threshold)
            if not math.isfinite(threshold) or not .35 <= threshold <= .90:
                raise ValueError("Family match threshold must be between 0.35 and 0.90.")
            if not any(member["active"] for member in self._members):
                raise ValueError(f"Add at least {MIN_FAMILY_REFERENCES} different approved reference photos for one person first.")
            output = self.output
            self.stats = {}

            def work():
                report = self.engine.recheck_family(output, threshold=threshold,
                                                    cancel_event=self.cancel_event, progress_callback=self._progress)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = "Family recheck cancelled; completed tags preserved." if report.get("cancelled") else "Family albums updated. Existing category folders were preserved."
                    if report.get("errors"):
                        self.error = json.dumps(_public_report(report["errors"]), indent=2)
                        self.message = "Family recheck finished with file errors — see details"

            return self._start(work, "family-recheck", "Checking existing output for family members…")

    def duplicate_groups(self, page=1, kind="all"):
        with self.lock:
            if kind not in ("all", "exact", "similar"):
                raise ValueError("Choose an existing review filter.")
            groups = ((self._duplicates if kind != "similar" else [])
                      + (self._near_duplicates if kind != "exact" else []))
            size = 12
            pages = max(1, (len(groups) + size - 1) // size)
            page = max(1, min(int(page), pages))
            return {"groups": _public_report(groups[(page - 1) * size:page * size]),
                    "total": len(groups), "page": page, "pages": pages, "revision": self.revision}

    def duplicate_image(self, group_id, item_id, revision, large=False, kind="exact"):
        with self.lock:
            if revision != self.revision:
                return None
            approved = self._duplicate_images.get((str(kind), str(group_id), str(item_id)))
            if approved is None:
                return None
            path, signature, expected_hash = approved
        try:
            if signature != _fingerprint(path) or self.engine.get_file_hash(path) != expected_hash:
                return None
            result = self._render_image(path, bool(large))
            if signature != _fingerprint(path):
                return None
            with self.lock:
                return result if revision == self.revision else None
        except Exception:
            return None

    def resolve_duplicate(self, group_id, choice, revision, keep_id=None, kind="exact"):
        with self.lock:
            self._guard()
            groups = self._near_duplicates if kind == "similar" else self._duplicates
            selected = next((group for group in groups if group["id"] == str(group_id)), None)
            if kind not in ("exact", "similar") or revision != self.revision or selected is None:
                raise ValueError("The review list changed. Refresh and choose again.")
            if choice not in ("one", "both"):
                raise ValueError("Choose Keep one or Keep both.")
            if kind == "similar":
                keep_id = str(keep_id or selected["recommended_id"])
                if keep_id not in {member["id"] for member in selected["members"]}:
                    raise ValueError("Select a copy from this group.")
            output = self.output

            def work():
                if kind == "similar":
                    report = self.engine.resolve_near_duplicate(output, str(group_id), choice,
                                                                keep_id=keep_id, cancel_event=self.cancel_event)
                else:
                    report = self.engine.resolve_duplicate(output, str(group_id), choice, cancel_event=self.cancel_event)
                with self.lock:
                    self.stats = _public_report(report) if isinstance(report, dict) else {}
                    self.message = "Kept the selected copy. Undo can restore the others." if kind == "similar" and choice == "one" else "Duplicate decision saved."
                    if isinstance(report, dict) and report.get("cancelled"):
                        self.message = "Stopped safely; completed decisions were preserved."
                    if isinstance(report, dict) and report.get("errors"):
                        self.error = json.dumps(_public_report(report["errors"]), indent=2)
                        self.message = "Some copies need attention — open Details"

            return self._start(work, "duplicate", "Saving your choice…")

    def _selected_paths(self, keys, revision):
        if revision != self.revision or not isinstance(keys, list) or not keys:
            raise ValueError("Select photos from the current view.")
        if len(keys) > MAX_SCAN_IMAGES:
            raise ValueError(f"Select at most {MAX_SCAN_IMAGES:,} photos per operation.")
        if any(str(key) not in self.items for key in keys):
            raise ValueError("The photo selection changed. Select the photos again.")
        return list(dict.fromkeys(self.items[str(key)]["path"] for key in keys))

    def preferences(self, updates):
        with self.lock:
            self._guard()
            if not isinstance(updates, dict):
                raise ValueError("Invalid preferences.")
            allowed = {"theme", "density", "inspector_open", "timeline", "sort", "advanced_settings", "sidebar_mode", "sidebar_width", "inspector_width",
                       "collapsed_sections", "focus_mode", "categories_onboarded"}
            if set(updates) - allowed:
                raise ValueError("Change the output folder through Import photos.")
            if "advanced_settings" in updates:
                self._settings(updates["advanced_settings"])
                self.engine.clustering_options(updates["advanced_settings"].get("clustering"))
            self._preferences = self.engine.set_preferences(updates)
            return dict(self._preferences)

    def search(self, query, person_ids=None, match_all=True, favorites=False):
        with self.lock:
            self._guard()
            query = str(query).strip()
            if len(query) > 500:
                raise ValueError("Keep the search description under 500 characters.")
            if not query:
                self._search = None
                self.revision += 1
                self.message = "Showing your library"
                return True
            person_ids = [str(mid) for mid in (person_ids or [])]
            if set(person_ids) - {member["id"] for member in self._members}:
                raise ValueError("Choose people from the current family list.")
            output = self.output
            generation = uuid.uuid4().hex
            self._search = {"query": query, "generation": generation, "ready": False, "matches": {}}

            def work():
                rows = self.engine.search_images(output, query, person_ids=person_ids,
                                                 match_all=bool(match_all), favorites=bool(favorites),
                                                 cancel_event=self.cancel_event, progress_callback=self._progress)
                mapping = {os.path.normcase(str(Path(row["path"]).resolve())): float(row["score"])
                           for row in rows if math.isfinite(float(row["score"]))}
                with self.lock:
                    if self._search and self._search["generation"] == generation:
                        self._search["matches"] = mapping
                        self._search["ready"] = True
                        self.message = f"Ranked {len(mapping)} photos, with the closest first"

            return self._start(work, "search", "Finding matching photos…")

    def favorite(self, keys, revision, value):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            output = self.output

            def work():
                report = self.engine.set_favorite(output, paths, bool(value))
                with self.lock:
                    self.message = "Added to favorites" if value else "Removed from favorites"
                    self.stats = _public_report(report)
            return self._start(work, "favorite", "Updating favorites…")

    def people(self, keys, revision, member_ids):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            if not isinstance(member_ids, list):
                raise ValueError("Choose people from the current family list.")
            ids = list(dict.fromkeys(str(mid) for mid in member_ids))
            if set(ids) - {member["id"] for member in self._members}:
                raise ValueError("Choose people from the current family list.")
            output = self.output

            def work():
                report = self.engine.set_photo_people(output, paths, ids)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = "People tags updated. Your choices will be preserved."
            return self._start(work, "people", "Saving people tags…")

    def undo(self):
        with self.lock:
            self._guard()
            output = self.output
            if not self.engine.get_undo_status(output).get("available"):
                raise ValueError("There is no recent action to undo.")

            def work():
                report = self.engine.undo_last(output, cancel_event=self.cancel_event)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = f"Undid: {report.get('label', 'last action')}" if report.get("undone") else "Undo stopped — see Details"
                    if report.get("errors"):
                        self.error = json.dumps(_public_report(report["errors"]), indent=2)
            return self._start(work, "undo", "Restoring the previous state…")

    def find_similar(self):
        with self.lock:
            self._guard()
            output = self.output

            def work():
                report = self.engine.find_near_duplicates(output, cancel_event=self.cancel_event,
                                                           progress_callback=self._progress)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = ("Similar-copy search stopped; completed groups are ready to review."
                                    if report.get("cancelled") else "Similar-copy review is ready. Choose what to keep.")
                    if report.get("errors"):
                        self.error = json.dumps(_public_report(report["errors"]), indent=2)
            return self._start(work, "similar", "Looking for similar copies…")

    def refresh_suggestions(self, settings=None):
        with self.lock:
            self._guard()
            output = self.output

            def work():
                report = self.engine.refresh_cluster_suggestions(output, cancel_event=self.cancel_event,
                                                                  progress_callback=self._progress)
                with self.lock:
                    self.stats = _public_report(report)
                    self.message = ("Suggestion refresh stopped; completed names were preserved."
                                    if report.get("cancelled") else "Discovery suggestions refreshed. Photo locations stayed the same.")
                    if report.get("naming_errors"):
                        self.error = json.dumps(_public_report(report["naming_errors"]), indent=2)
                        self.message = "Some discovery names need attention — open Details"
            return self._start(work, "suggestions", "Refreshing discovery names…")

    def reference_from_photo(self, key, revision, member_id):
        with self.lock:
            self._guard()
            self._member(member_id)
            path = self._selected_paths([key], revision)[0]
            return self._prepare_family_references([path], str(member_id), output=self.output)

    @staticmethod
    def _report_problems(report):
        problems = []
        for field in ("errors", "caption_errors", "naming_errors", "cluster_errors", "face_discovery_errors"):
            values = report.get(field)
            if values:
                problems.extend(values if isinstance(values, (list, tuple)) else [values])
        return problems

    def _completed(self, report, message):
        """Keep partial/cancelled outcomes visible instead of claiming full success."""
        with self.lock:
            self.stats = _public_report(report)
            problems = self._report_problems(report)
            if report.get("cancelled"):
                self.message = "Stopped safely; completed work was preserved."
            elif problems:
                self.message = message + " Some items need attention — open Details."
            else:
                self.message = message
            if problems:
                self.error = json.dumps(_public_report(problems), indent=2)

    def describe(self, keys, revision):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            output = self.output

            def work():
                report = self.engine.describe_photos(output, paths, cancel_event=self.cancel_event,
                                                     progress_callback=self._progress)
                self._completed(report, "Photo descriptions updated.")
            return self._start(work, "descriptions", "Preparing local image descriptions…")

    def analyze_discoveries(self):
        with self.lock:
            self._guard()
            output = self.output

            def work():
                report = self.engine.analyze_discoveries(output, cancel_event=self.cancel_event,
                                                        progress_callback=self._progress)
                message = "Discovery analysis finished."
                if report.get("caption_remaining", 0):
                    message += " More discoveries can be analyzed."
                self._completed(report, message)
            return self._start(work, "discovery-analysis", "Examining discovered photos…")

    def edit_description(self, key, revision, text):
        with self.lock:
            self._guard()
            path = self._selected_paths([key], revision)[0]
            if not isinstance(text, str) or len(text) > 2000:
                raise ValueError("Use a description of at most 2,000 characters.")
            output = self.output

            def work():
                report = self.engine.set_photo_description(output, path, text.strip())
                self._completed(report, "Description saved." if text.strip() else "Custom description cleared.")
            return self._start(work, "description-edit", "Saving your description…")

    def similar_photos(self, key, revision):
        """Rank library photos by image meaning; this never removes duplicate copies."""
        with self.lock:
            self._guard()
            path = self._selected_paths([key], revision)[0]
            output = self.output
            generation = uuid.uuid4().hex
            self._search = {"query": self.items[str(key)]["name"], "kind": "image",
                            "generation": generation, "ready": False, "matches": {}}
            allowed = {os.path.normcase(item["path"]) for item in self.items.values()}

            def work():
                try:
                    rows = self.engine.find_similar_images(output, path, cancel_event=self.cancel_event,
                                                            progress_callback=self._progress)
                except ScanCancelled:
                    self._completed({"matched": 0, "cancelled": True,
                                     "errors": list(getattr(self.engine, "last_search_errors", []))}, "")
                    return
                mapping = {}
                for row in rows:
                    identity = os.path.normcase(str(Path(row["path"]).resolve()))
                    score = float(row["score"])
                    if identity in allowed and math.isfinite(score):
                        mapping[identity] = score
                with self.lock:
                    if self._search and self._search["generation"] == generation:
                        self._search["matches"] = mapping
                        self._search["ready"] = True
                        self._completed({"matched": len(mapping), "errors": list(getattr(self.engine, "last_search_errors", []))},
                                        f"Found {len(mapping):,} related photos, with the closest first.")
            return self._start(work, "image-search", "Finding photos with similar content…")

    def preview_rename(self, keys, revision, options):
        with self.lock:
            self._guard()
            paths = self._selected_paths(keys, revision)
            if not isinstance(options, dict):
                raise ValueError("Enter a new name or a numbering prefix.")
            report = self.engine.preview_rename(self.output, paths, stem=options.get("stem"),
                                                prefix=options.get("prefix"), start=options.get("start", 1))
            self._rename_plan = {"token": str(report["token"]), "revision": revision}
            return {"token": str(report["token"]), "count": int(report["count"]),
                    "changed": int(report["changed"]), "revision": revision,
                    "items": [{field: item.get(field) for field in ("old_name", "new_name", "changed")}
                              for item in report["items"]]}

    def rename(self, token, revision):
        with self.lock:
            self._guard()
            if (not self._rename_plan or str(token) != self._rename_plan["token"] or
                    revision != self.revision or revision != self._rename_plan["revision"]):
                raise ValueError("The rename preview is out of date. Preview the names again.")
            output = self.output
            self._rename_plan = None

            def work():
                report = self.engine.rename_photos(output, str(token), cancel_event=self.cancel_event,
                                                   progress_callback=self._progress)
                self._completed(report, f"Renamed {int(report.get('renamed', 0)):,} output copies.")
            return self._start(work, "rename", "Renaming output copies…")

    def cover(self, album, key, revision):
        with self.lock:
            self._guard()
            if revision != self.revision:
                raise ValueError("The library changed. Select the album again.")
            allowed = ({"category:" + str(name) for name in set(self._categories) | set(self.counts)} |
                       {"person:" + member["id"] for member in self._members} |
                       {"group:" + group for group in self.groups})
            if str(album) not in allowed:
                raise ValueError("Choose an album from the current library.")
            path = self._selected_paths([key], revision)[0] if key is not None else None
            output = self.output

            def work():
                report = self.engine.set_album_cover(output, str(album), path)
                self._completed(report, "Album cover saved." if path else "Automatic cover restored.")
            return self._start(work, "album-cover", "Updating album cover…")

    def export(self, scope, ids, revision):
        with self.lock:
            self._guard()
            if revision != self.revision or not isinstance(ids, list) or not ids:
                raise ValueError("Choose photos or people from the current library.")
            output = self.output
            if scope == "photos":
                selection = self._selected_paths(ids, revision)
            elif scope == "people":
                selection = list(dict.fromkeys(str(mid) for mid in ids))
                if set(selection) - {member["id"] for member in self._members}:
                    raise ValueError("Choose people from the current family list.")
            elif scope == "category":
                if len(ids) != 1 or str(ids[0]) not in {row["name"] for row in self._category_state["categories"]}:
                    raise ValueError("Choose an album from the current library.")
                selection = str(ids[0])
            else:
                raise ValueError("Choose photos or people to export.")
        destinations = self._dialog()
        if not destinations:
            return False
        with self.lock:
            self._guard()
            if revision != self.revision or output != self.output:
                raise ValueError("The library changed while choosing a destination. Select again.")

            def work():
                method = {"photos": self.engine.export_photos, "people": self.engine.export_people_albums,
                          "category": self.engine.export_category}[scope]
                report = method(output, selection, destinations[0], cancel_event=self.cancel_event,
                                progress_callback=self._progress)
                self._completed(report, "Export finished.")
            return self._start(work, "export", "Exporting photo copies…")

    def activity(self):
        with self.lock:
            return {"items": _public_report(self._activity), "revision": self.revision}

    def _backup_dialog(self, save=False):
        import webview
        with self.lock:
            self._guard()
            if self._window is None:
                raise RuntimeError("The desktop window is not ready.")
            self._dialog_open = True
        try:
            options = {"file_types": ("SmartSort metadata backup (*.zip)",)}
            if save:
                options["save_filename"] = "SmartSort-backup-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".zip"
            else:
                options["allow_multiple"] = False
            result = self._window.create_file_dialog(webview.FileDialog.SAVE if save else webview.FileDialog.OPEN, **options)
            return result if isinstance(result, str) else (result[0] if result else None)
        finally:
            with self.lock:
                self._dialog_open = False

    def backup(self):
        destination = self._backup_dialog(save=True)
        if not destination:
            return False
        with self.lock:
            self._guard()

            def work():
                report = self.engine.create_library_backup(destination, cancel_event=self.cancel_event)
                self._completed(report, "Metadata backup saved. Keep your photo folders backed up separately.")
            return self._start(work, "backup", "Saving library metadata…")

    def preview_restore(self):
        path = self._backup_dialog(save=False)
        if not path:
            return None
        with self.lock:
            self._guard()
            report = self.engine.inspect_library_backup(path)
            self._restore_plan = {"token": str(report["token"]), "revision": self.revision}
            public = {field: _public_report(report.get(field)) for field in
                      ("token", "created", "counts", "contains_photos", "contains_models", "version")}
            public["revision"] = self.revision
            return public

    def restore(self, token):
        with self.lock:
            self._guard()
            if (not self._restore_plan or str(token) != self._restore_plan["token"] or
                    self._restore_plan["revision"] != self.revision):
                raise ValueError("The restore preview is out of date. Choose the backup again.")
            self._restore_plan = None

            def work():
                report = self.engine.restore_library_backup(str(token), cancel_event=self.cancel_event)
                with self.lock:
                    self._preferences = self.engine.get_preferences()
                    self._search = None
                self._completed(report, "Library metadata restored. Photo files stayed in place.")
            return self._start(work, "restore", "Restoring library metadata…")

    def fullscreen(self):
        """Expose only the supported native fullscreen action, never the window."""
        with self.lock:
            if self._closing or self._window is None:
                raise RuntimeError("The desktop window is not available.")
            self._window.toggle_fullscreen()
            return True

    def offline(self, operation, enabled=None):
        with self.lock:
            self._guard()
            if operation == "mode":
                if not isinstance(enabled, bool):
                    raise ValueError("Choose whether strict offline mode is enabled.")
                report = self.engine.set_offline_mode(enabled)
                self._runtime = report
                self._preferences = self.engine.get_preferences()
                return _public_report(report)
            if operation not in {"verify", "prepare"}:
                raise ValueError("Unknown model setup operation.")

            def work():
                if operation == "prepare":
                    report = self.engine.prepare_offline_models(cancel_event=self.cancel_event,
                                                                 progress_callback=self._progress)
                    self._completed(report, "Local model preparation finished. Check offline readiness for each model.")
                else:
                    report = self.engine.runtime_status(verify=True, cancel_event=self.cancel_event,
                                                        progress_callback=self._progress)
                    with self.lock:
                        self.stats = _public_report(report)
                        self.message = "Offline model verification complete."
            return self._start(work, "models-" + operation, "Checking local model files…" if operation == "verify" else "Preparing models for offline use…")

    def preview_library_change(self, kind, revision):
        with self.lock:
            self._guard()
            if kind not in {"legacy", "relocate"} or revision != self.revision:
                raise ValueError("Open the current library settings and try again.")
            output = self.output
        chosen = self._dialog()
        if not chosen:
            return False
        with self.lock:
            self._guard()
            if revision != self.revision or output != self.output:
                raise ValueError("The library changed while choosing a folder. Try again.")

            def work():
                report = (self.engine.inspect_legacy_data(chosen[0]) if kind == "legacy" else
                          self.engine.preview_library_relocation(output, chosen[0]))
                fields = (("name", "source", "counts", "current_counts", "replaces_existing", "warnings")
                          if kind == "legacy" else ("old_root", "new_root", "photos_verified", "recovery_verified", "warnings"))
                with self.lock:
                    self._operation_plan = {"kind": kind, "token": str(report["token"]), "revision": None,
                        "report": {key: _public_report(report.get(key)) for key in fields}}
                    self.message = "Folder change ready to review."
            return self._start(work, kind + "-preview", "Inspecting the selected folder…", self._finish_operation_preview)

    def retry_failed(self, settings):
        with self.lock:
            self._guard()
            if not self._failed_inputs:
                raise ValueError("There are no failed input files to retry.")
            source, files = self.source, self.files
            try:
                self.source, self.files = None, list(self._failed_inputs)
                return self.scan(settings)
            finally:
                self.source, self.files = source, files


# HTML is embedded so distributing app.py and engine.py remains sufficient.
HTML = r'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>SmartSort</title>
  <style>
    :root {
      color-scheme: light;
      --bg:#f7f8fb; --panel:#fff; --soft:#eef1f7; --line:#e0e5ee; --text:#202b40;
      --muted:#788399; --accent:#5269d8; --accent-soft:#e9edff; --good:#228267;
      --warn:#96651e; --shadow:0 12px 35px #2433540d; --tile:190px;
    }
    body.dark {
      color-scheme:dark;
      --bg:#111722; --panel:#182131; --soft:#202c3e; --line:#2e3b50; --text:#e7edf8;
      --muted:#9caac0; --accent:#a5b6ff; --accent-soft:#2a385d; --good:#7ed4b5;
      --warn:#eac18c; --shadow:0 12px 35px #0002;
    }
    * {box-sizing:border-box}
    body {margin:0;background:var(--bg);color:var(--text);font:14px 'Segoe UI',system-ui,sans-serif;height:100vh;display:flex;flex-direction:column;overflow:hidden}
    button,input,select,textarea {font:inherit;color:var(--text);border:1px solid var(--line);background:var(--panel);border-radius:10px;padding:9px 12px}
    button {cursor:pointer;white-space:nowrap;transition:background .15s,border-color .15s}
    button:hover {background:var(--soft);border-color:var(--accent)}
    button:disabled {opacity:.42;cursor:default}
    button.primary {background:#5269d8;color:white;border-color:#5269d8;font-weight:600;padding:11px 17px}
    button.quiet {background:transparent;border-color:transparent}
    button.icon {padding:8px 11px;font-size:17px}
    button.danger {color:#c05f69}
    button:focus-visible,input:focus-visible,select:focus-visible {outline:2px solid var(--accent);outline-offset:2px}
    h1,h2,h3,p {margin-top:0}
    h1 {font-size:28px;letter-spacing:-.8px;margin-bottom:6px;font-weight:650}
    h2 {font-size:18px;margin-bottom:12px;font-weight:650}
    h3 {font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:1.4px;margin:24px 10px 9px}
    p {line-height:1.65}
    small,.muted {color:var(--muted)}
    small {font-size:12px;line-height:1.55}
    .row {display:flex;align-items:center;gap:9px;flex-wrap:wrap}
    .spacer {flex:1}
    .hidden {display:none!important}
    header {height:84px;flex:none;background:var(--panel);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:20px;padding:16px 25px}
    .brand {display:flex;align-items:center;gap:10px;min-width:187px}
    .brandmark {display:grid;grid-template-columns:repeat(2,11px);gap:4px;padding:10px;background:#5269d8;border-radius:13px}
    .brandmark i {display:block;width:11px;height:11px;border-radius:3px;background:#fff}
    .brandmark i:last-child {opacity:.45}
    .brandname {font-size:23px;font-weight:700;letter-spacing:-.7px}
    .brand small {display:block;font-size:10px;letter-spacing:.3px}
    .searchbar {display:flex;align-items:center;gap:4px;background:var(--bg);border:1px solid var(--line);border-radius:13px;flex:1;max-width:670px;padding:4px 5px 4px 10px}
    .searchbar input {flex:1;width:50px;min-width:50px;border:0;background:transparent;outline:none;padding:9px}
    .searchbar select {max-width:110px;padding:7px;background:transparent;border:0;font-size:12px;color:var(--muted)}
    .searchbar button {background:transparent;border:0}
    .shell {display:grid;grid-template-columns:228px minmax(0,1fr);flex:1;min-height:0}
    .shell.inspector-open.inspector-active {grid-template-columns:228px minmax(0,1fr) 260px}
    aside {background:var(--panel);border-right:1px solid var(--line);padding:17px 12px;overflow:auto}
    aside.right {border-right:0;border-left:1px solid var(--line);padding:20px 16px}
    main {padding:26px 30px;min-width:0;overflow:auto}
    .nav {display:flex;align-items:center;gap:11px;width:100%;text-align:left;border-color:transparent;background:transparent;padding:11px 12px;margin:3px 0}
    .nav.active {color:var(--accent);background:var(--accent-soft);font-weight:600}
    .nav .nav-icon {font-size:17px;color:var(--muted);width:19px;text-align:center;flex:none}
    .nav.active .nav-icon {color:var(--accent)}
    .nav .label {min-width:0;flex:1;overflow-wrap:anywhere;white-space:normal;line-height:1.4}
    .nav .count {flex:none;font-size:11px;color:var(--muted);font-weight:400}
    .nav.drop-target {border:1px dashed var(--accent);background:var(--accent-soft)}
    .sidebar-heading {display:flex;align-items:center;margin-top:18px}
    .sidebar-heading h3 {flex:1;margin:0 10px}
    .sidebar-heading button {padding:5px 9px}
    .sidebar-footer {border-top:1px solid var(--line);margin-top:22px;padding-top:12px}
    .person-dot {width:22px;height:22px;border-radius:50%;background:var(--soft);object-fit:cover;flex:none;display:grid;place-items:center;font-size:11px}
    .toolbar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:17px 0}
    .toolbar select {padding:8px 10px;font-size:12px;background:transparent}
    .toolbar .active {background:var(--accent-soft);border-color:var(--accent);color:var(--accent)}
    .titlebar {display:flex;align-items:flex-start;gap:12px;flex-wrap:wrap}
    .chips {display:flex;gap:7px;align-items:center;flex-wrap:wrap}
    .chip {padding:6px 10px;border-radius:20px;font-size:12px;background:var(--panel)}
    .chip.selected {background:var(--accent-soft);border-color:var(--accent);color:var(--accent)}
    .people-filter-row {border-bottom:1px solid var(--line);padding-bottom:16px;margin-bottom:20px}
    .selectionbar {display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:var(--accent-soft);border:1px solid var(--line);border-radius:11px;padding:10px 12px;margin:15px 0}
    .selectionbar button {padding:7px 11px;font-size:12px}
    .gallery {display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--tile)),1fr));gap:19px 16px}
    .tile {position:relative;min-width:0;cursor:pointer;border-radius:12px;border:2px solid transparent;padding:0;outline:0}
    .tile.selected {border-color:var(--accent);background:var(--accent-soft)}
    .thumb {aspect-ratio:4/3;border-radius:10px;overflow:hidden;display:grid;place-items:center;background:var(--soft);color:var(--muted);font-size:12px}
    .thumb img {width:100%;height:100%;object-fit:cover;transition:transform .2s}
    .tile:hover .thumb img {transform:scale(1.025)}
    .tileinfo {padding:9px 4px 4px;font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .tileinfo small {font-size:11px}
    .tick {position:absolute;top:9px;left:9px;display:grid;place-items:center;width:21px;height:21px;background:#1d2a3f60;color:white;border:1px solid #ffffffaa;border-radius:6px;font-size:13px;opacity:0}
    .tile:hover .tick,.tile.selected .tick {opacity:1}
    .tile.selected .tick {background:#5269d8;border-color:#5269d8}
    .favorite-button {position:absolute;top:7px;right:7px;color:#fff;background:#1d2a3f75;border:0;border-radius:50%;width:29px;height:29px;padding:0;font-size:19px;line-height:1;opacity:0}
    .tile:hover .favorite-button,.favorite-button.saved {opacity:1}
    .favorite-button.saved {color:#ffd77a}
    .date-heading {grid-column:1/-1;padding-top:14px;margin-top:2px;font-size:17px;font-weight:600;color:var(--text)}
    .date-heading:first-child {padding-top:0}
    .tag {display:inline-block;font-size:10px;background:var(--accent-soft);color:var(--accent);padding:2px 6px;border-radius:5px;margin:3px 3px 0 0}
    .page-controls {justify-content:center;margin:25px 0 5px}
    .page-controls button {background:transparent;font-size:12px;padding:7px 11px}
    .empty {text-align:center;padding:65px 25px 45px;color:var(--muted);max-width:600px;margin:20px auto}
    .empty-symbol {width:92px;height:92px;display:grid;place-items:center;background:var(--accent-soft);color:var(--accent);border-radius:28px;font-size:40px;margin:0 auto 24px}
    .empty h2 {color:var(--text);font-size:24px}
    .panel {background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px;box-shadow:var(--shadow)}
    .section {margin:20px 0}
    .formgrid {display:grid;grid-template-columns:1fr 1fr;gap:8px 20px}
    .field {display:flex;flex-direction:column;gap:8px;margin:14px 0;min-width:0}
    .field label {font-size:12px;color:var(--muted)}
    .field input,.field select,.field textarea {width:100%;min-width:0}
    .field input[type=checkbox] {width:auto}
    .option {display:flex;gap:8px;align-items:flex-start;line-height:1.5}
    .option input {margin-top:3px}
    .notice {padding:12px 15px;border:1px solid var(--line);background:var(--accent-soft);border-radius:10px;margin:14px 0;line-height:1.55}
    .notice.warning {color:var(--warn);background:var(--panel)}
    .notice.error {background:var(--panel);border-color:#d5a4a9;color:#b45a66}
    #taskBanner {background:var(--panel);border:1px solid var(--line);padding:13px 16px;border-radius:12px;margin-bottom:22px;box-shadow:var(--shadow)}
    .progress {height:5px;background:var(--soft);border-radius:6px;overflow:hidden;margin-top:12px}
    .progress div {height:100%;background:#7385df;transition:width .2s}
    #taskMessage {font-weight:600;font-size:13px}
    #taskCount {color:var(--muted);font-size:12px}
    details {background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px;margin:18px 0}
    summary {cursor:pointer;font-weight:600}
    details .advanced-content {padding:14px 0 2px}
    .cluster-options {border-top:1px solid var(--line);margin-top:20px;padding-top:18px}
    .discovery-grid {display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:18px;margin:22px 0}
    .discovery-card {padding:13px;background:var(--panel);border:1px solid var(--line);border-radius:15px;box-shadow:var(--shadow)}
    .discovery-cover {display:grid;grid-template-columns:2fr 1fr;grid-template-rows:76px 76px;gap:4px;border-radius:10px;overflow:hidden;background:var(--soft);margin-bottom:16px}
    .discovery-cover img {width:100%;height:100%;object-fit:cover;background:var(--soft)}
    .discovery-cover img:first-child {grid-row:span 2}
    .discovery-card h2 {margin-bottom:5px}
    .suggestion {display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px;padding:7px 0;border-bottom:1px solid var(--line)}
    .suggestion:last-child {border:0}
    .evidence {color:var(--muted);font-size:10px;white-space:nowrap}
    .evidence.strong {color:var(--good)}
    .evidence.possible {color:var(--accent)}
    .discovery-card .row {margin-top:14px}
    .discovery-card button {padding:8px 10px;font-size:12px}
    .family-cards {display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:18px}
    .member-face {width:66px;height:66px;border-radius:50%;background:var(--soft);object-fit:cover;display:grid;place-items:center;font-size:24px}
    .member-name {font-size:19px;font-weight:650;overflow-wrap:anywhere}
    .member-status {font-size:12px;color:var(--good);margin:14px 0}
    .member-status.inactive {color:var(--warn)}
    .reference-list {display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:12px;margin:18px 0}
    .reference-card {padding:8px;background:var(--soft);border-radius:10px;text-align:center}
    .reference-card img {width:100%;aspect-ratio:1;object-fit:cover;border-radius:7px;margin-bottom:6px}
    .reference-card button {padding:6px 10px;width:100%;font-size:12px}
    #referenceCandidates {max-height:44vh;overflow:auto;margin:12px 0}
    .reference-row {padding:12px;margin:10px 0;border:1px solid var(--line);border-radius:10px}
    .faces {display:flex;flex-wrap:wrap;gap:10px;margin-top:9px}
    .face-choice {width:100px;padding:5px;border:2px solid var(--line)}
    .face-choice img {display:block;width:100%;aspect-ratio:1;object-fit:cover;border-radius:5px}
    .face-choice.selected {border-color:var(--accent);background:var(--accent-soft)}
    .face-choice small {display:block;margin-top:4px}
    .duplicate-card {margin:18px 0}
    .duplicate-pair {display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:14px;margin:16px 0}
    .duplicate-pair .thumb {cursor:zoom-in;border:2px solid transparent;max-height:260px}
    .duplicate-pair .chosen .thumb {border-color:var(--accent)}
    .duplicate-pair p {font-size:12px;margin:7px 0;overflow-wrap:anywhere}
    .duplicate-choice {display:flex;align-items:center;gap:7px;font-size:12px;margin-top:10px}
    .duplicate-more {font-size:12px;color:var(--muted);margin:12px 0;line-height:1.5}
    .duplicate-actions {display:flex;gap:10px;justify-content:flex-end}
    .duplicate-actions button {min-width:110px}
    .review-tabs {display:flex;gap:8px;margin:18px 0}
    .review-tabs .active {background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}
    .details img {width:100%;max-height:240px;object-fit:contain;background:var(--soft);border-radius:10px}
    .prop {padding:13px 0;border-bottom:1px solid var(--line);overflow-wrap:anywhere;font-size:12px;color:var(--muted)}
    .prop b {display:block;color:var(--text);margin-top:5px;font-weight:500}
    .details-actions {display:flex;flex-direction:column;gap:8px;margin-top:18px}
    .description-copy {color:var(--text);font-size:13px;line-height:1.6;white-space:pre-wrap;margin:10px 0}
    .source-label {display:inline-block;font-size:10px;letter-spacing:.6px;text-transform:uppercase;color:var(--accent);background:var(--accent-soft);border-radius:5px;padding:3px 6px}
    .album-grid {display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:18px}
    .album-card {padding:0;overflow:hidden;margin:0}
    .album-cover {height:165px;display:grid;place-items:center;background:var(--soft);color:var(--muted);border:0;border-radius:0;width:100%;overflow:hidden}
    .album-cover img {width:100%;height:100%;object-fit:cover}
    .album-body {padding:17px}.album-body h2 {margin:0}.album-body p {font-size:12px;min-height:38px;margin:10px 0 15px}
    .album-body .row button {font-size:12px;padding:7px 10px}
    .activity-row {display:flex;align-items:flex-start;gap:14px;padding:20px 0;border-bottom:1px solid var(--line)}
    .activity-icon {display:grid;place-items:center;width:35px;height:35px;border-radius:10px;background:var(--accent-soft);color:var(--accent);flex:none}
    .activity-row p {margin:4px 0 0;font-size:12px}.activity-row .undone {text-decoration:line-through;color:var(--muted)}
    .rename-table {width:100%;border-collapse:collapse;font-size:12px}.rename-table td,.rename-table th {text-align:left;padding:10px 9px;border-bottom:1px solid var(--line);overflow-wrap:anywhere}
    .rename-table th {color:var(--muted);font-weight:500}.rename-list {max-height:36vh;overflow:auto;margin:18px 0}
    .selectionbar {flex-wrap:wrap}.selectionbar button {font-size:12px;padding:8px 10px}
    .metadata-grid {display:grid;grid-template-columns:1fr auto;gap:9px 18px;font-size:13px;margin:18px 0}
    .context-divider {height:1px;background:var(--line);margin:5px 7px}
    dialog {padding:25px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:17px;max-width:94vw;max-height:91vh;overflow:auto;box-shadow:0 25px 100px #0003}
    dialog::backdrop {background:#101a2f80;backdrop-filter:blur(4px)}
    .dialogmedium {width:470px}.dialogwide {width:780px}
    #importDialog {width:650px}
    .import-choice {border:1px dashed var(--line);padding:24px;border-radius:12px;text-align:center;background:var(--bg);margin:20px 0}
    .import-choice .row {justify-content:center}
    .import-choice #sourceLabel {display:block;overflow-wrap:anywhere;margin-top:12px;font-size:12px}
    #pickerList,#mergeList,#referenceMemberList {max-height:45vh;overflow:auto}
    #peopleEditorList {display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:8px;margin:20px 0}
    #peopleEditorList label {display:flex;gap:8px;align-items:center;padding:11px;background:var(--soft);border-radius:9px}
    #contextMenu {max-height:calc(100vh - 16px);overflow:auto;position:fixed;z-index:500;padding:6px;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 15px 45px #0003;min-width:200px}
    #contextMenu button {display:block;width:100%;text-align:left;border:0;padding:10px;background:transparent}
    #contextMenu button:hover {background:var(--soft)}
    #preview {width:100vw;height:100vh;max-width:100vw;max-height:100vh;border:0;border-radius:0;margin:0;padding:0;background:#0c111a;color:#f1f4f9;overflow:hidden}
    #preview[open] {display:flex;flex-direction:column}
    .viewer-toolbar {display:flex;align-items:center;gap:9px;padding:15px 20px;background:#101723;flex:none;min-height:65px}
    .viewer-toolbar button {color:#edf2fb;background:#1c273a;border-color:#33425b}
    #previewName {font-weight:500;font-size:13px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    #viewerStage {position:relative;flex:1;min-height:0;overflow:hidden;display:grid;place-items:center;touch-action:none;cursor:default}
    #viewerStage.zoomed {cursor:grab}
    #viewerStage.dragging {cursor:grabbing}
    #previewImage {display:block;max-width:94%;max-height:94%;width:auto;height:auto;object-fit:contain;transform-origin:center;user-select:none;pointer-events:none}
    #previewStatus {position:absolute;left:20px;bottom:10px;color:#9aa7bd;font-size:12px}
    .viewer-bottom {justify-content:center;color:#9aa7bd;font-size:12px;padding:10px}
    #toast {position:fixed;bottom:50px;right:25px;z-index:1000;padding:14px 17px;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);max-width:450px;white-space:pre-wrap}
    footer {display:flex;align-items:center;gap:10px;padding:9px 20px;background:var(--panel);border-top:1px solid var(--line);font-size:11px;color:var(--muted);flex:none}
    #status {min-width:0;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
    pre {white-space:pre-wrap;overflow-wrap:anywhere;font:12px 'Segoe UI',sans-serif;line-height:1.65}
    @media(max-width:1150px) {header{gap:12px;padding:14px 18px}.brand{min-width:165px}.brandname{font-size:21px}main{padding:22px}.shell{grid-template-columns:205px minmax(0,1fr)}.shell.inspector-open.inspector-active{grid-template-columns:205px minmax(0,1fr) 225px}.toolbar{gap:6px}.searchbar select{max-width:85px}}
    @media(max-width:900px) {.shell{grid-template-columns:180px minmax(0,1fr)}.shell.inspector-open.inspector-active{grid-template-columns:180px minmax(0,1fr) 205px}.brand small{display:none}.brand{min-width:145px}.brandname{font-size:19px}.searchbar select{display:none}.formgrid{grid-template-columns:1fr}main{padding:18px}.gallery{gap:14px 10px}#undo{padding:8px}}
    .tileinfo b {display:block;font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .tileinfo small {display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .tick {padding:0}
    .discovery-thumb {min-width:0;overflow:hidden}
    .discovery-thumb:first-child {grid-row:span 2}
    .discovery-thumb img {width:100%;height:100%;object-fit:cover}
    .suggestions {margin-top:12px}
    .suggestions>div {display:flex;align-items:center;justify-content:space-between;gap:8px;padding:7px 0;border-bottom:1px solid var(--line);font-size:12px}
    .suggestions>div:last-child {border-bottom:0}
    .choice-row {display:flex;align-items:center;gap:8px;line-height:1.5;margin:10px 0;font-size:12px}
    .duplicate-note {display:block;margin:16px 0}
    .details h2 {font-size:15px;overflow-wrap:anywhere;margin-top:14px}
    #categoryCards {display:grid;gap:16px}

    /* V1.5.1: user-controlled panels. Keep the restore button outside the sidebar. */
    :root {--sidebar-width:228px;--inspector-width:280px}
    .shell {--left-panel:var(--sidebar-width);grid-template-columns:var(--left-panel) minmax(0,1fr)}
    .shell.inspector-open.inspector-active {grid-template-columns:var(--left-panel) minmax(0,1fr) var(--inspector-width)}
    #leftSidebar {grid-column:1;grid-row:1;position:relative;min-width:0;padding-right:15px}
    #mainContent {grid-column:2;grid-row:1}
    #inspector {grid-column:3;grid-row:1;position:relative;min-width:0}
    .panel-resizer {position:absolute;top:0;bottom:0;width:7px;cursor:ew-resize;touch-action:none;border:0;border-radius:0;padding:0;background:transparent;z-index:8}
    .panel-resizer:hover,.panel-resizer:focus-visible {background:var(--accent-soft)}
    #sidebarResize {right:0} #inspectorResize {left:0}
    .panel-dragging,.panel-dragging * {cursor:ew-resize!important;user-select:none!important}
    body.sidebar-compact .shell {--left-panel:68px}
    body.sidebar-compact #leftSidebar {padding:15px 7px}
    body.sidebar-compact #leftSidebar .label,body.sidebar-compact #leftSidebar .count,
    body.sidebar-compact #leftSidebar h3,body.sidebar-compact .sidebar-heading,
    body.sidebar-compact #sidebarResize {display:none}
    body.sidebar-compact #leftSidebar .nav {justify-content:center;padding:11px 9px}
    body.sidebar-compact .sidebar-section {display:block!important}
    body.sidebar-hidden .shell,body.focus-mode .shell {--left-panel:0px}
    body.sidebar-hidden #leftSidebar,body.focus-mode #leftSidebar {display:none}
    body.focus-mode #inspector {display:none!important}
    body.focus-mode .shell.inspector-open.inspector-active {grid-template-columns:0 minmax(0,1fr)}
    .section-toggle {flex:1;display:flex;gap:8px;align-items:center;font-size:11px;letter-spacing:1px;text-transform:uppercase;text-align:left;color:var(--muted);padding:7px 9px!important}
    .section-toggle .chevron {font-size:12px;width:11px;transform:rotate(90deg);transition:transform .15s}
    .section-toggle[aria-expanded="false"] .chevron {transform:rotate(0)}
    .layout-controls {display:flex;align-items:center;gap:4px;flex:none}
    .layout-controls button {padding:8px}
    .layout-options {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}
    .layout-options button.active {background:var(--accent-soft);border-color:var(--accent)}
    * {scrollbar-width:thin;scrollbar-color:var(--line) transparent}
    ::-webkit-scrollbar {width:8px;height:8px} ::-webkit-scrollbar-thumb {background:var(--line);border-radius:10px}
    ::-webkit-scrollbar-thumb:hover {background:var(--muted)} ::-webkit-scrollbar-track {background:transparent}
    .nav .label {overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    .gallery {grid-template-columns:repeat(auto-fill,minmax(min(var(--tile),100%),1fr))}
    @media(max-width:1100px) {header{gap:8px;padding:12px}.brand{min-width:0}.brand small{display:none}.brandmark{display:none}.brandname{font-size:19px}#start{font-size:12px;padding:10px}#undo{font-size:0}#undo::first-letter{font-size:16px}}
    @media(max-width:900px) {main{padding:15px}.shell{--sidebar-width:190px;--inspector-width:230px}.shell.inspector-open.inspector-active{grid-template-columns:var(--left-panel) minmax(0,1fr) min(var(--inspector-width),26vw)}.brandname{font-size:17px}.searchbar{min-width:100px}header{gap:6px}.layout-controls{gap:1px}.layout-controls button{padding:7px}}

    .popup-menu {position:fixed;z-index:510;padding:6px;background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:0 15px 45px #0003;min-width:225px;max-height:calc(100vh - 16px);overflow:auto}
    .popup-menu button {display:block;width:100%;text-align:left;border:0;background:transparent;padding:10px}
    .popup-menu button:hover {background:var(--soft)} .album-body .row {flex-wrap:wrap}
    .review-photo-grid {display:grid;grid-template-columns:repeat(auto-fill,minmax(135px,1fr));gap:12px;max-height:40vh;overflow:auto;padding:3px}
    .review-photo {position:relative;padding:8px;background:var(--soft);border:2px solid transparent;border-radius:10px;overflow:hidden;cursor:pointer}
    .review-photo:has(input:checked) {border-color:var(--accent)} .review-photo img {display:block;width:100%;height:115px;object-fit:cover;border-radius:6px}
    .review-photo .photo-placeholder {display:grid;place-items:center;width:100%;height:115px;background:var(--bg);border-radius:6px}
    .review-photo input {position:absolute;top:12px;left:12px;width:18px;height:18px;accent-color:var(--accent)} .review-photo span {display:block;margin-top:7px;font-size:11px;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}
    .model-readiness {display:grid;gap:8px}.model-row {display:grid;grid-template-columns:1fr auto;align-items:center;gap:8px;padding:12px;border:1px solid var(--line);border-radius:10px}
    .model-row small {grid-column:1/-1;overflow-wrap:anywhere}.ready {color:var(--good)} .storage-details {font-size:12px;overflow-wrap:anywhere;line-height:1.7;margin-top:12px}.storage-details b {display:block;margin-top:10px}
    .face-note {margin:12px 0;color:var(--muted);font-size:12px;line-height:1.55}.discovery-card .row {flex-wrap:wrap;gap:7px}.discovery-card .row button {font-size:12px;padding:8px 10px}
    #operationSummary p {overflow-wrap:anywhere} #operationWarnings {white-space:pre-line}
  </style>
</head>
<body>
  <header>
    <div class="layout-controls"><button id="sidebarToggle" class="quiet icon" title="Hide sidebar · Ctrl+B" aria-label="Toggle navigation sidebar">☰</button><button id="focusToggle" class="quiet icon" title="Focus mode · Ctrl+Shift+F" aria-label="Toggle focus mode">▣</button></div>
    <div class="brand"><div class="brandmark"><i></i><i></i><i></i><i></i></div><div><span class="brandname">SmartSort</span><small>A LITTLE ORDER. MORE MEMORIES.</small></div></div>
    <div class="searchbar"><span class="muted">⌕</span><input id="search" placeholder="Search your photos…" aria-label="Search photos"><select id="searchMode" aria-label="Search method"><option value="semantic">Describe</option><option value="filename">Filename</option></select><button id="clearSearch" class="hidden" title="Clear search">×</button><button id="runSearch" title="Search">↵</button></div>
    <div class="spacer"></div><button id="undo" class="quiet" data-write title="Undo the most recent change">↶ Undo</button><button id="start" class="primary">＋ Organize photos</button>
  </header>
  <div class="shell" id="shell">
    <aside id="leftSidebar" aria-label="Library navigation">
      <button id="sidebarResize" class="panel-resizer" role="separator" aria-label="Resize navigation sidebar" aria-orientation="vertical" tabindex="0"></button>
      <h3 style="margin-top:4px">Library</h3><div id="nav"></div>
      <div class="sidebar-heading"><button class="section-toggle quiet" data-section="discoveries" aria-expanded="true"><span class="chevron">›</span>Discover</button></div><div id="discoverySection" class="sidebar-section"><div id="discoveryNav"></div></div>
      <div class="sidebar-heading"><button class="section-toggle quiet" data-section="people" aria-expanded="true"><span class="chevron">›</span>People</button><button id="addFamilySidebar" data-write class="quiet" title="Add person">＋</button></div><div id="peopleSection" class="sidebar-section"><div id="familyNav"></div><button id="managePeople" class="nav quiet" title="Manage people" aria-label="Manage people"><span class="nav-icon">⋯</span><span class="label">Manage people</span></button></div>
      <div class="sidebar-heading"><button class="section-toggle quiet" data-section="albums" aria-expanded="true"><span class="chevron">›</span>Albums</button><button id="addCat" data-write class="quiet" title="New album">＋</button></div><div id="albumsSection" class="sidebar-section"><button id="albumsNav" class="nav quiet" title="Album overview" aria-label="Album overview"><span class="nav-icon">▣</span><span class="label">Album overview</span></button><div id="cats"></div></div>
      <div class="sidebar-footer"><button id="settingsNav" class="nav" title="Settings" aria-label="Settings"><span class="nav-icon">⚙</span><span class="label">Settings</span></button></div>
    </aside>
    <main id="mainContent">
      <div id="taskBanner" class="hidden"><div class="row"><span id="taskMessage"></span><span id="taskCount"></span><div class="spacer"></div><button id="cancel" class="quiet hidden">Stop</button><button id="retryFailed" data-write class="quiet hidden">Retry failed photos</button><button id="resumeScan" data-write class="quiet hidden">Continue</button><button id="showReport" class="quiet">Details</button></div><div id="taskProgress" class="progress hidden"><div id="bar" style="width:0%"></div></div></div>
      <section id="galleryPage">
        <div class="titlebar"><div><h1 id="heading">All photos</h1><small id="galleryCount">Your library is ready for its first photos.</small></div><div class="spacer"></div><button id="inspectorToggle" class="quiet icon" title="Show or hide photo details">☷</button></div>
        <div id="searchSummary" class="notice hidden"></div>
        <div id="clusterSummary" class="notice hidden"></div>
        <div class="toolbar"><button id="filtersToggle" class="quiet">People filters</button><button id="timelineToggle" class="quiet">▤ Timeline</button><div class="spacer"></div><select id="sort" aria-label="Sort photos"><option value="date_desc">Newest taken</option><option value="date_asc">Oldest taken</option><option value="added_desc">Recently added</option><option value="asc">Name A–Z</option><option value="desc">Name Z–A</option><option value="relevance">Relevance</option></select><select id="size" aria-label="Gallery density"><option value="140">Compact</option><option value="190" selected>Comfortable</option><option value="250">Roomy</option></select><button id="refresh" data-write class="quiet icon" title="Refresh library">↻</button></div>
        <div id="peopleFilterRow" class="people-filter-row hidden"><div class="row"><div id="peopleFilters" class="chips"></div><div class="spacer"></div><select id="peopleMatch" aria-label="People filter match"><option value="all">All selected people</option><option value="any">Any selected person</option></select><button id="clearPeopleFilters" class="quiet">Clear</button></div></div>
        <div id="selectionBar" class="selectionbar hidden"><b id="selection">0 selected</b><button id="selectAll">Select page</button><button id="clear">Clear</button><div class="spacer"></div><button id="favoriteSelected" data-write>☆ Favorite</button><button id="editPeople" data-write>People…</button><button id="move" data-write>Move…</button><button id="renameSelected" data-write>Rename…</button><button id="describeSelected" data-write>Describe</button><button id="exportSelected" data-write>Export…</button></div>
        <div id="groupActions" class="toolbar hidden"><button id="promote" data-write>Make an album…</button><button id="groupPeople" data-write>People…</button><button id="merge" data-write>Combine groups…</button><button id="galleryRecluster" class="quiet">Grouping settings</button></div>
        <div id="gallery" class="gallery"></div>
        <div id="galleryEmpty" class="empty"><div class="empty-symbol">▧</div><h2 id="emptyTitle">Your photos, together.</h2><p id="emptyText">Bring in a folder of photos. SmartSort helps you find the people, places, and moments inside.</p><button id="emptyImport">Choose photos</button></div>
        <div class="toolbar page-controls"><button id="prev">‹ Previous</button><small id="pageLabel"></small><button id="next">Next ›</button></div>
      </section>
      <section id="discoveryPage" class="hidden"><div class="titlebar"><div><h1>Discoveries</h1><small>Related photos, with a few ideas for what to call them.</small></div><div class="spacer"></div><div class="row"><button id="refreshSuggestions" data-write>↻ Refresh names</button><button id="analyzeDiscoveries" data-write>✦ Analyze discoveries</button></div></div><p id="discoveryAnalysisNote" class="muted section">Analyze photos to find fresh descriptions, names, and connections. Suggestions are ideas you can review.</p><div id="discoveryCards" class="discovery-grid"></div><div id="discoveryPaging" class="toolbar page-controls"><button id="discoveryPrev">‹ Previous</button><small id="discoveryPageLabel"></small><button id="discoveryNext">Next ›</button></div><div id="discoveryEmpty" class="empty hidden"><div class="empty-symbol">✧</div><h2>New connections will appear here.</h2><p>Organize your photos to discover groups that do not yet have an album.</p></div></section>
      <section id="categoryPage" class="hidden"><div class="titlebar"><div><h1>Albums</h1><small>A familiar place for every collection.</small></div><div class="spacer"></div><label class="option"><input id="hideEmptyAlbums" type="checkbox" data-write> Hide empty</label><button id="newAlbum" data-write>＋ New album</button></div><div id="starterAlbums" class="panel section hidden"><h2>Choose your starting point</h2><p class="muted">Make your own albums as you go, or add familiar starter categories such as office scenes, cooking, and family meals.</p><div class="row"><button id="keepEmptyAlbums" data-write>Keep my own albums</button><button id="addStarterAlbums" data-write class="primary">Preview starter albums…</button></div></div><div id="categoryCards" class="album-grid section"></div></section>
      <section id="familyPage" class="hidden"><div class="titlebar"><div><h1>People</h1><small>Familiar faces. Shared memories.</small></div><div class="spacer"></div><button id="exportPeople" data-write>Export albums…</button><button id="addFamily" data-write>＋ Add person</button></div><div class="panel section"><div class="row"><div style="flex:1"><b>Help SmartSort recognize someone</b><p class="muted" style="margin:7px 0 0">Start with 2 clear, different reference photos. Add varied angles and lighting later. Approve their face in each photo.</p></div><button id="familyRecheck" data-write>Update people albums</button></div></div><div id="familyCards" class="family-cards"></div><div id="familyEmpty" class="empty hidden"><div class="empty-symbol">♡</div><h2>Make room for your favorite people.</h2><p>Add a person to begin their photo album.</p></div></section>
      <section id="duplicatePage" class="hidden"><div class="titlebar"><div><h1>Review copies</h1><small>Keep the photos you want. Original source files stay untouched.</small></div><div class="spacer"></div><button id="findSimilar" data-write>Find similar copies</button></div><div class="review-tabs"><button data-review="all" class="active">All</button><button data-review="exact">Exact copies</button><button data-review="similar">Similar photos</button></div><small id="duplicateCount"></small><div id="duplicateCards"></div><div id="duplicateEmpty" class="empty hidden"><div class="empty-symbol">✓</div><h2>Nothing waiting for a decision.</h2><p>Exact copies are collected during organizing. Use Find similar copies to compare edited or resized photos already in your library.</p></div><div class="toolbar page-controls"><button id="duplicatePrev">‹ Previous</button><small id="duplicatePageLabel"></small><button id="duplicateNext">Next ›</button></div></section>
      <section id="settingsPage" class="hidden">
        <div class="panel section"><h2>Your workspace</h2><p class="muted">Give your photographs more room. Ctrl+B shows or hides navigation; F11 toggles fullscreen.</p><div class="layout-options"><button data-sidebar-mode="expanded">Expanded sidebar</button><button data-sidebar-mode="compact">Icons only</button><button data-sidebar-mode="hidden">Hide sidebar</button></div><div class="row section"><button id="settingsFocus">Toggle focus mode</button><button id="fullscreenToggle">Fullscreen · F11</button><button id="resetLayout" class="quiet">Reset panel sizes</button></div></div>
        <h1>Settings</h1><small>Make SmartSort feel right for you.</small>
        <div class="panel section"><h2>Appearance</h2><div class="row"><label for="themeChoice">Theme</label><select id="themeChoice" data-write><option value="light">Light</option><option value="dark">Dark</option></select><div class="spacer"></div><button id="manageAlbums">Manage albums</button></div></div>
        <div class="panel section"><h2>Your library</h2><p class="muted" id="savedOutput"></p><div class="row"><button id="settingsOutput" data-write>Change destination…</button><button id="relocateLibrary" data-write>Locate a moved library…</button></div><p><small>Photos are copied into the destination. Your saved people and settings live in the app data folder shown below. Moving the two Python files does not reset them.</small></p></div>
        <div class="panel section"><h2>Keep your library settings</h2><p class="muted">Back up saved people and their face references, albums, descriptions, favorites, and decisions. Photo files and downloaded models are kept separately.</p><div class="row"><button id="backupLibrary" data-write>Save metadata backup…</button><button id="restoreLibrary" data-write>Restore a backup…</button><button id="importLegacy" data-write>Import earlier version…</button></div></div>
        <div class="panel section"><h2>Offline readiness</h2><p class="muted">Prepare the models once, then keep all photo processing on this computer. Strict offline mode prevents model downloads.</p><div id="modelReadiness" class="model-readiness"></div><div class="row section"><button id="prepareModels" data-write>Prepare offline models</button><button id="verifyModels" data-write>Verify local files</button></div><label class="option"><input id="strictOffline" type="checkbox" data-write> Strict offline mode</label><p id="offlineSummary" class="muted"></p><details><summary>Storage and image support</summary><div id="storageDetails" class="storage-details"></div></details></div>
        <div class="panel section"><h2>Suggested starter albums</h2><p class="muted">Start with your own albums, or add SmartSort’s suggested categories. Restoring the defaults only adds missing definitions; it preserves your existing collections.</p><button id="restoreDefaults" data-write>Add missing starter albums…</button></div>
        <details id="advancedSettings"><summary>Advanced</summary><div class="advanced-content">
          <p class="muted">The defaults are a good starting point. These settings control local processing and how photos are grouped.</p>
          <div class="panel"><h2>Image descriptions</h2><p id="captionStatus" class="muted">Checking local description model…</p><label class="option"><input id="captionEnabled" data-write type="checkbox" checked> Enable AI descriptions during organizing</label><label class="option"><input id="captionAutomatic" data-write type="checkbox" checked> Automatically examine a few new discoveries after each scan</label><small>First use downloads the description model once. After setup, descriptions run on this computer. You can also use Describe on selected photos, or Analyze discoveries.</small></div>
          <div class="formgrid"><div class="field"><label for="device">Compute device</label><select id="device" data-write><option value="auto">Automatic</option><option value="cuda">NVIDIA CUDA</option><option value="cpu">CPU</option></select></div><div class="field"><label for="batch">Batch size</label><input id="batch" data-write type="number" min="1" max="128" value="16"></div><div class="field"><label for="threshold">Album match threshold · <span id="thresholdValue">0.25</span></label><input id="threshold" data-write type="range" min="0.18" max="0.34" step="0.01" value="0.25"></div><div class="field"><label for="faceThreshold">Face match threshold · <span id="faceThresholdValue">0.50</span></label><input id="faceThreshold" data-write type="range" min="0.35" max="0.90" step="0.01" value="0.50"></div></div>
          <label class="option"><input id="familyEnabled" data-write type="checkbox" checked> Recognize people with saved references when organizing new photos</label>
          <p><small>Thresholds are similarity scores, not confidence percentages. Manual people corrections are preserved during later automatic checks.</small></p>
          <div class="cluster-options"><h2>Discovery grouping</h2><div class="formgrid"><div class="field"><label for="clusterMode">Grouping method</label><select id="clusterMode" data-write><option value="hybrid">Hybrid</option><option value="visual">Visual</option><option value="semantic">Semantic</option></select></div><div class="field"><label for="clusterDistance">Group distance · <span id="clusterDistanceValue">0.35</span></label><input id="clusterDistance" data-write type="range" min="0.15" max="0.60" step="0.01" value="0.35"></div><div class="field" id="weightField"><label for="semanticWeight">Semantic influence · <span id="semanticWeightValue">60%</span></label><input id="semanticWeight" data-write type="range" min="0" max="100" step="5" value="60"></div><div class="field"><label class="option"><input id="clusterRefine" data-write type="checkbox" checked> Second-pass grouping of isolated images</label><label class="option"><input id="clusterNaming" data-write type="checkbox" checked> Suggest names for discovered groups</label><label class="option"><input id="clusterExisting" data-write type="checkbox" checked> Include previous unclassified groups</label></div></div><button id="recluster" data-write>Regroup existing discoveries</button><p><small>Regrouping can change discovered groups. Refresh suggestions only updates their proposed names.</small></p></div>
          <div class="row"><button id="saveAdvanced" data-write>Save advanced settings</button><small id="hardware"></small></div>
        </div></details>
      </section>
      <section id="activityPage" class="hidden"><div class="titlebar"><div><h1>Recent activity</h1><small>Your latest library changes, in one place.</small></div><div class="spacer"></div><button id="activityUndo" data-write>Undo last action</button></div><div id="activityList" class="section"></div><div id="activityEmpty" class="empty hidden"><div class="empty-symbol">◷</div><h2>Your library's story starts here.</h2><p>Renames, album changes, exports, and other saved actions will appear here.</p></div><p class="muted"><small>Showing up to 100 recent recorded actions. Undo is available for the most recent supported action.</small></p></section>
    </main>
    <aside id="inspector" class="right hidden"><button id="inspectorResize" class="panel-resizer" role="separator" aria-label="Resize photo details" aria-orientation="vertical" tabindex="0"></button><div class="row"><b style="font-size:12px">Photo details</b><div class="spacer"></div><button id="closeInspector" class="quiet">×</button></div><div id="details" class="details muted section">Select a photo to see its details.</div></aside>
  </div>
  <footer><span style="color:var(--good)">●</span><span id="status">Opening your library…</span><div class="spacer"></div><span>On this computer · SmartSort 1.5.1</span></footer>

  <dialog id="importDialog"><div class="row"><h2 style="font-size:23px;margin:0">Organize photos</h2><div class="spacer"></div><button id="importClose" class="quiet">×</button></div><p class="muted" style="margin-top:12px">Choose the photos you want to bring into your library.</p><div class="import-choice"><div class="row"><button id="source" data-write>Choose a folder</button><button id="files" data-write>Choose photos</button></div><span id="sourceLabel" class="muted">No photos selected yet</span></div><div class="field"><label for="output">Save organized photos to</label><div class="row"><input id="output" data-write style="flex:1"><button id="outputPick" data-write>Browse</button></div></div><div class="row"><label class="option muted"><input id="recursive" data-write type="checkbox" checked> Include subfolders</label><div class="spacer"></div><small>Up to <span id="inputLimit">5,000</span> photos at a time</small></div><div class="row" style="margin-top:26px"><button id="importAdvanced" class="quiet">Advanced settings</button><div class="spacer"></div><button id="organizeConfirm" data-write class="primary">Organize photos</button></div></dialog>
  <dialog id="reportDialog" class="dialogwide"><div class="row"><h2>Task details</h2><div class="spacer"></div><button id="reportClose" class="quiet">Close</button></div><p class="muted">The summary includes skipped files and anything that needs another try.</p><pre id="report">No task has run yet.</pre></dialog>
  <dialog id="picker" class="dialogmedium"><h2>Move to an album</h2><input id="pickerSearch" placeholder="Find an album…" style="width:100%"><div id="pickerList"></div><button id="pickerClose" class="quiet">Cancel</button></dialog>
  <dialog id="edit" class="dialogmedium"><h2 id="editTitle">New album</h2><div class="field"><label for="editName">Album name</label><input id="editName" data-write placeholder="e.g. Aircraft"></div><div class="field"><label for="editDesc">What belongs here? (optional)</label><textarea id="editDesc" data-write rows="3" placeholder="Describe the kinds of photos to collect."></textarea></div><div class="row"><button id="editClose" class="quiet">Cancel</button><div class="spacer"></div><button id="editSave" data-write class="primary">Save album</button></div></dialog>
  <dialog id="mergeDialog" class="dialogmedium"><h2>Combine discovered groups</h2><p class="muted">Choose the group these photos should join.</p><div id="mergeList"></div><button id="mergeClose" class="quiet">Cancel</button></dialog>
  <dialog id="peopleEditor" class="dialogmedium"><h2>Who is in these photos?</h2><p id="peopleEditorNote" class="muted"></p><div id="peopleEditorList"></div><small>Leaving everyone unchecked marks these photos as having no enrolled people. Your choice overrides automatic tags.</small><div class="row" style="margin-top:22px"><button id="peopleEditorClose" class="quiet">Cancel</button><div class="spacer"></div><button id="savePeople" data-write class="primary">Save people</button></div></dialog>
  <dialog id="referenceMemberPicker" class="dialogmedium"><h2>Use photo as a reference</h2><p class="muted">Choose the person, then select their face. Nothing is added until you confirm.</p><div id="referenceMemberList"></div><button id="referenceMemberClose" class="quiet">Cancel</button></dialog>
  <dialog id="preview"><div class="viewer-toolbar"><button id="previewPrev" title="Previous photo">‹</button><button id="previewNext" title="Next photo">›</button><b id="previewName"></b><div class="spacer"></div><button id="previewFavorite" data-write title="Favorite">☆</button><button id="previewPeople" data-write>People</button><button id="previewReference" data-write>Use as reference</button><button id="previewClose" title="Close · Esc">×</button></div><div id="viewerStage"><img id="previewImage" alt="Photo preview" draggable="false"><p id="previewStatus"></p></div><div class="viewer-toolbar viewer-bottom"><button id="zoomOut">−</button><span id="zoomLabel">100%</span><button id="zoomIn">＋</button><button id="fitImage">Fit</button><span>Scroll to zoom · drag to pan · ← → to browse</span></div></dialog>
  <dialog id="familyEnrollment" class="dialogwide"><div class="row"><h2 id="enrollmentTitle">Add a person</h2><div class="spacer"></div><button id="enrollmentClose" class="quiet">Close</button></div><div class="field"><label for="familyName">Person's name</label><input id="familyName" data-write maxlength="60" placeholder="e.g. Aai"></div><p class="muted">Start with 2 clear, different photos. Add more varied references when useful, up to 24. In group photos, choose only this person's face.</p><div class="row"><button id="chooseReferences" data-write>Choose reference photos</button><button id="cancelReferences" class="quiet hidden">Stop preparing</button><small id="referenceSelection">No faces selected</small></div><div id="enrollmentStatus" class="notice hidden"></div><div id="referenceCandidates"></div><div class="row"><div class="spacer"></div><button id="saveFamily" data-write class="primary">Save person</button></div></dialog>
  <dialog id="familyProfile" class="dialogwide"><div class="row"><h2 id="profileTitle">Person</h2><div class="spacer"></div><button id="profileClose" class="quiet">Close</button></div><div class="field"><label for="profileName">Name</label><div class="row"><input id="profileName" data-write maxlength="60" style="flex:1"><button id="renameFamily" data-write>Rename</button></div></div><div id="profileStatus" class="notice"></div><div class="row"><button id="profileAddReferences" data-write>Add reference photos</button><button id="profileAlbum">View photos</button><div class="spacer"></div><button id="deleteFamily" data-write class="danger">Remove person</button></div><div id="profileReferences" class="reference-list"></div><small>Fewer than 2 references pauses automatic recognition. Removing a person does not delete photographs.</small></dialog>
  <dialog id="renameDialog" class="dialogwide">
    <div class="row"><h2 id="renameTitle">Rename photo</h2><div class="spacer"></div><button id="renameClose" class="quiet">Cancel</button></div>
    <p class="muted">Change the names of the copies in your library. Original source files keep their names, and each photo keeps its extension.</p>
    <div id="singleRename" class="field"><label for="renameStem">Photo name <small id="renameExtension"></small></label><input id="renameStem" data-write maxlength="180" autocomplete="off"></div>
    <div id="bulkRename" class="formgrid hidden"><div class="field"><label for="renamePrefix">Name prefix</label><input id="renamePrefix" data-write maxlength="120" placeholder="e.g. Holiday" autocomplete="off"></div><div class="field"><label for="renameStart">Start numbering at</label><input id="renameStart" data-write type="number" min="1" max="9999999" value="1"></div></div>
    <div class="row"><button id="previewRename" data-write>Preview names</button><small id="renameNote">Preview the changes before saving.</small></div>
    <div id="renameList" class="rename-list hidden"></div>
    <div class="row"><small>You can undo the rename after it finishes.</small><div class="spacer"></div><button id="applyRename" data-write class="primary" disabled>Rename copies</button></div>
  </dialog>
  <dialog id="descriptionDialog" class="dialogmedium"><div class="row"><h2>Edit description</h2><div class="spacer"></div><button id="descriptionClose" class="quiet">Cancel</button></div><p id="descriptionPhoto" class="muted"></p><div class="field"><label for="descriptionText">Your description</label><textarea id="descriptionText" data-write rows="7" maxlength="2000" placeholder="Describe what is in this photo…"></textarea></div><p><small>Your wording takes priority. Restore AI removes your edit and shows a saved AI description when one is available.</small></p><div class="row"><button id="resetDescription" data-write>Restore AI</button><div class="spacer"></div><button id="saveDescription" data-write class="primary">Save description</button></div></dialog>
  <dialog id="coverDialog" class="dialogmedium"><h2>Use as album cover</h2><p class="muted">Choose an album that contains this photo.</p><div id="coverChoices"></div><button id="coverClose" class="quiet">Cancel</button></dialog>
  <dialog id="exportPeopleDialog" class="dialogmedium"><div class="row"><h2>Export people albums</h2><div class="spacer"></div><button id="exportPeopleClose" class="quiet">Cancel</button></div><p class="muted">Each selected person gets a folder of photo copies. If you kept two copies, both are exported. Group photos appear in each matching person's folder.</p><div id="exportPeopleChoices"></div><div class="row section"><div class="spacer"></div><button id="exportPeopleConfirm" data-write class="primary">Choose destination…</button></div></dialog>
  <dialog id="restoreDialog" class="dialogmedium"><h2>Restore this backup?</h2><p class="muted" id="restoreDate"></p><div id="restoreCounts" class="metadata-grid"></div><div class="notice">This replaces saved library metadata, including people, descriptions, favorites, albums, and previous decisions. Photo files stay in place. Previous file-operation Undo history is cleared. A safety copy of current metadata is saved first.</div><p><small>The backup contains face references and personal names. Keep it somewhere you trust. It contains no original photos or model weights.</small></p><div class="row"><button id="restoreClose" class="quiet">Cancel</button><div class="spacer"></div><button id="restoreConfirm" data-write class="primary">Restore metadata</button></div></dialog>
  <dialog id="categoryDialog" class="dialogmedium"><h2 id="categoryDialogTitle">Manage album</h2><p id="categoryDialogInfo" class="muted"></p><div id="categoryNewNameField" class="field"><label for="categoryNewName">New album name</label><input id="categoryNewName" data-write maxlength="100"></div><div id="categoryDispositionField" class="field"><label for="categoryDisposition">What should happen to its photos?</label><select id="categoryDisposition" data-write><option value="others">Return to Discoveries / Others</option><option value="category">Move to another album</option><option value="auto">Automatically organize into remaining albums</option></select></div><div id="categoryTargetField" class="field"><label for="categoryTarget">Destination album</label><select id="categoryTarget" data-write></select></div><p class="muted"><small>A preview appears before anything changes. Only organized output copies are affected.</small></p><div class="row"><button id="categoryCancel" class="quiet">Cancel</button><div class="spacer"></div><button id="categoryPreview" data-write class="primary">Preview change</button></div></dialog>
  <dialog id="operationDialog" class="dialogwide"><h2 id="operationTitle">Review change</h2><div id="operationSummary"></div><div id="operationWarnings" class="notice hidden"></div><div id="operationItems" class="rename-list"></div><p id="operationStale" class="warning hidden">The library changed. Close this preview and prepare it again.</p><div class="row"><button id="operationClose" class="quiet">Cancel</button><div class="spacer"></div><button id="operationApply" data-write class="primary">Apply change</button></div></dialog>
  <dialog id="discoveryPeopleDialog" class="dialogwide"><div class="row"><h2>People in this discovery</h2><div class="spacer"></div><button id="discoveryPeopleClose" class="quiet">Cancel</button></div><p class="muted">Similar photos can show different people. Select only the photos you want to review for one person.</p><div class="formgrid"><div class="field"><label for="discoveryPeopleMode">What would you like to do?</label><select id="discoveryPeopleMode" data-write><option value="new">Create a new person</option><option value="tag">Add photos to an existing person</option><option value="references">Add approved reference faces to a person</option></select></div><div id="discoveryPersonField" class="field"><label for="discoveryPerson">Person</label><select id="discoveryPerson" data-write></select></div></div><p id="discoveryPeopleNote" class="muted"></p><div class="row"><button id="discoverySelectPage" data-write>Select this page</button><button id="discoveryClear" data-write class="quiet">Clear selection</button><div class="spacer"></div><small id="discoverySelectionCount"></small></div><div id="discoveryPhotoChoices" class="review-photo-grid section"></div><div class="row section"><button id="discoveryPhotosPrev">‹ Previous</button><small id="discoveryPhotosPage"></small><button id="discoveryPhotosNext">Next ›</button></div><label id="discoveryConfirmField" class="option"><input id="discoveryConfirmPerson" data-write type="checkbox"> I checked that the selected photos show this person.</label><div class="row section"><div class="spacer"></div><button id="discoveryPeopleContinue" data-write class="primary">Review faces</button></div></dialog>
  <div id="albumMenu" class="popup-menu hidden" role="menu" aria-label="Album options"></div>
  <div id="contextMenu" class="hidden"><button id="contextOpen">Open photo</button><button id="contextSimilar" data-write>Find similar photos</button><button id="contextFavorite" data-write>Favorite</button><div class="context-divider"></div><button id="contextRename" data-write>Rename… <small style="float:right">F2</small></button><button id="contextMove" data-write>Move to album…</button><button id="contextCover" data-write>Use as album cover…</button><button id="contextDescribe" data-write>Describe selected photos</button><button id="contextExport" data-write>Export selected photos…</button><div class="context-divider"></div><button id="contextPeople" data-write>Edit people…</button><button id="contextReference" data-write>Use as reference…</button></div>
  <div id="toast" class="hidden" role="status"></div>
  <script>
'use strict';

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const pretty = value => String(value).replace(/_/g, ' ');
const memberName = id => state?.family_members.find(member => member.id === id)?.name || 'Person';
const bytes = size => size >= 1048576 ? (size / 1048576).toFixed(1) + ' MB' : Math.round(size / 1024) + ' KB';

let state = null, result = null, view = 'gallery', category = '', group = '', page = 1;
let selected = new Set(), filterPeople = new Set(), rangeAnchor = -1, activeItem = null;
let commandBusy = false, polling = false, preferencesLoaded = false, outputDirty = false;
let galleryToken = 0, inspectToken = 0, previewToken = 0, discoveryToken = 0;
let duplicateToken = 0, duplicatePage = 1, duplicateResult = null, reviewKind = 'all';
let editOriginal='', editRevision=-1;
let editMode = 'category', editGroup = '', selectionContext = null, peopleContext = null, referenceContext = null;
let previewContext = '', previewIndex = -1, previewItem = null, previewRevision = -1;
let viewerZoom = 1, panX = 0, panY = 0, pointerStart = null;
let enrollmentTarget = null, enrollmentData = null, referenceChoices = new Map();
let lastEnrollmentSignature = '', enrollmentToken = 0, profileToken = 0, profileId = null;
let toastTimer, preferenceTimer, preferenceUpdates = {};
let albumToken = 0, activityToken = 0, renameContext = null, renamePlan = null;
let descriptionContext = null, restorePlan = null, peopleExportContext = null;
let discoveryPageIndex = 1;
const DISCOVERY_PAGE_SIZE = 24;
let categoryContext=null, operationPlan=null, shownOperationToken='', discoveryPeopleContext=null, discoveryPhotoResult=null, discoveryPhotoToken=0;
let discoveryPeopleSelection=new Set();
let sidebarMode = 'expanded', lastSidebarMode = 'expanded', focusMode = false;
let collapsedSections = {}, sidebarWidth = 228, inspectorWidth = 280;

function applyLayout(save = false) {
  document.body.classList.toggle('sidebar-compact', sidebarMode === 'compact');
  document.body.classList.toggle('sidebar-hidden', sidebarMode === 'hidden');
  document.body.classList.toggle('focus-mode', focusMode);
  document.documentElement.style.setProperty('--sidebar-width', sidebarWidth+'px');
  document.documentElement.style.setProperty('--inspector-width', inspectorWidth+'px');
  $('sidebarToggle').title = (focusMode || sidebarMode === 'hidden' ? 'Show sidebar' : 'Hide sidebar') + ' · Ctrl+B';
  $('sidebarToggle').setAttribute('aria-expanded',String(!focusMode && sidebarMode !== 'hidden'));
  $('focusToggle').setAttribute('aria-pressed',String(focusMode));
  for(const [id,value,min,max] of [['sidebarResize',sidebarWidth,170,360],['inspectorResize',inspectorWidth,220,440]]){const el=$(id);el.setAttribute('aria-valuenow',String(value));el.setAttribute('aria-valuemin',String(min));el.setAttribute('aria-valuemax',String(max));}
  $('focusToggle').classList.toggle('active',focusMode);
  document.querySelectorAll('[data-sidebar-mode]').forEach(button => button.classList.toggle('active',button.dataset.sidebarMode===sidebarMode));
  const ids = {people:'peopleSection',albums:'albumsSection',discoveries:'discoverySection'};
  document.querySelectorAll('[data-section]').forEach(button => {
    const key=button.dataset.section, collapsed=!!collapsedSections[key];
    button.setAttribute('aria-expanded',String(!collapsed));
    $(ids[key]).classList.toggle('hidden',collapsed && sidebarMode !== 'compact');
  });
  if (save) savePreference({sidebar_mode:sidebarMode,sidebar_width:sidebarWidth,inspector_width:inspectorWidth,collapsed_sections:collapsedSections,focus_mode:focusMode});
}
function toggleSidebar() {
  if (focusMode) { focusMode=false; sidebarMode=lastSidebarMode; }
  else if(sidebarMode==='hidden') sidebarMode=lastSidebarMode;
  else { lastSidebarMode=sidebarMode; sidebarMode='hidden'; }
  applyLayout(true);
}
function toggleFocus() { focusMode=!focusMode; applyLayout(true); }
function setupResize(id,panel) {
  const handle=$(id);let drag=null;
  const update=x=>{
    if(panel==='sidebar') sidebarWidth=Math.round(Math.max(170,Math.min(360,window.innerWidth*.34,x)));
    else inspectorWidth=Math.round(Math.max(220,Math.min(440,window.innerWidth*.38,window.innerWidth-x)));
    applyLayout();
  };
  handle.addEventListener('pointerdown',event=>{drag=event.pointerId;handle.setPointerCapture(drag);document.body.classList.add('panel-dragging');event.preventDefault();});
  handle.addEventListener('pointermove',event=>{if(drag===event.pointerId)update(event.clientX);});
  ['pointerup','pointercancel','lostpointercapture'].forEach(name=>handle.addEventListener(name,()=>{if(drag===null)return;drag=null;document.body.classList.remove('panel-dragging');applyLayout(true);}));
  handle.addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight'].includes(event.key))return;event.preventDefault();const delta=event.key==='ArrowRight'?10:-10;if(panel==='sidebar')sidebarWidth=Math.max(170,Math.min(360,sidebarWidth+delta));else inspectorWidth=Math.max(220,Math.min(440,inspectorWidth-delta));applyLayout(true);});
}


async function api(name, ...args) {
  if (!window.pywebview?.api?.[name]) throw new Error('The desktop connection is not ready.');
  return await window.pywebview.api[name](...args);
}

function toast(message) {
  $('toast').textContent = String(message);
  $('toast').classList.remove('hidden');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').classList.add('hidden'), 5500);
}

async function action(callback) {
  if (commandBusy || state?.busy) return;
  commandBusy = true;
  controls();
  try { await callback(); }
  catch (error) { toast(error.message || String(error)); }
  finally { commandBusy = false; await poll(); controls(); }
}

function savePreference(updates) {
  Object.assign(preferenceUpdates, updates);
  clearTimeout(preferenceTimer);
  preferenceTimer = setTimeout(async () => {
    if (!state || state.busy || commandBusy) return savePreference({});
    const pending = preferenceUpdates;
    preferenceUpdates = {};
    try { await api('preferences', pending); }
    catch (error) { toast(error.message || String(error)); }
  }, 350);
}

function controls() {
  const busy = commandBusy || !!state?.busy;
  document.querySelectorAll('[data-write]').forEach(element => element.disabled = busy);
  $('start').disabled = busy;
  $('runSearch').disabled = busy || !state?.total;
  $('searchMode').disabled = busy;
  $('undo').disabled = busy || !state?.undo?.available;
  $('undo').title = state?.undo?.available ? 'Undo ' + state.undo.label : 'No recent action to undo';
  $('cancel').classList.toggle('hidden', !state?.busy);
  $('cancelReferences').classList.toggle('hidden', !(state?.busy && state.job === 'family-references'));
  $('enrollmentClose').disabled = !!state?.busy && state.job === 'family-references';
  $('chooseReferences').disabled = busy;
  $('saveFamily').disabled = busy || !enrollmentData?.ready || !referenceChoices.size || !$('familyName').value.trim() || (enrollmentTarget === null && referenceChoices.size < (state?.reference_minimum || 2));
  $('familyRecheck').disabled = busy || !state?.family_members.some(member => member.active);
  $('exportPeople').disabled = busy || !state?.family_members.length;
  $('findSimilar').disabled = busy || !state?.total;
  $('refreshSuggestions').disabled = busy || !Object.keys(state?.groups || {}).length;
  $('analyzeDiscoveries').disabled = busy || !Object.values(state?.groups || {}).some(count => count > 0);
  ['move','editPeople','favoriteSelected','renameSelected','describeSelected','exportSelected'].forEach(id => $(id).disabled = busy || !selected.size);
  $('selectionBar').classList.toggle('hidden', !selected.size);
  $('previewFavorite').disabled = busy || previewContext !== 'gallery';
  $('previewPeople').disabled = busy || previewContext !== 'gallery';
  $('previewReference').disabled = busy || previewContext !== 'gallery' || !state?.family_members.length;
  $('refresh').disabled = busy;
  $('applyRename').disabled = busy || !renamePlan?.changed || renamePlan.revision !== state?.revision;
  $('previewRename').disabled = busy || !renameContext || renameContext.revision !== state?.revision;
  $('saveDescription').disabled = busy || !descriptionContext || descriptionContext.revision !== state?.revision || !$('descriptionText').value.trim();
  $('resetDescription').disabled = busy || !descriptionContext || descriptionContext.revision !== state?.revision;
  $('restoreConfirm').disabled = busy || !restorePlan || restorePlan.revision !== state?.revision;
  $('activityUndo').disabled = busy || !state?.undo?.available;
  $('strictOffline').disabled=busy || !!state?.runtime?.packaged;
  $('operationApply').disabled=busy || !operationPlan || operationPlan.revision!==state?.revision || (operationPlan.kind==='category' && operationPlan.report?.changed===false);
  $('operationStale').classList.toggle('hidden',!operationPlan || operationPlan.revision===state?.revision);
  updateDiscoveryControls(busy);
  $('exportPeopleConfirm').disabled = busy || !peopleExportContext || peopleExportContext.revision !== state?.revision || !$('exportPeopleChoices').querySelector('input:checked');
}

function applyPreferences(preferences) {
  preferencesLoaded = true;
  sidebarMode=['expanded','compact','hidden'].includes(preferences.sidebar_mode)?preferences.sidebar_mode:'expanded';
  if(sidebarMode!=='hidden')lastSidebarMode=sidebarMode;
  sidebarWidth=Math.max(170,Math.min(360,Number(preferences.sidebar_width)||228));
  inspectorWidth=Math.max(220,Math.min(440,Number(preferences.inspector_width)||280));
  collapsedSections=preferences.collapsed_sections&&typeof preferences.collapsed_sections==='object'?preferences.collapsed_sections:{};
  focusMode=!!preferences.focus_mode;applyLayout();
  const theme = preferences.theme === 'dark' ? 'dark' : 'light';
  document.body.classList.toggle('dark', theme === 'dark');
  $('themeChoice').value = theme;
  const density = [140, 190, 250].includes(Number(preferences.density)) ? Number(preferences.density) : 190;
  $('size').value = String(density);
  document.documentElement.style.setProperty('--tile', density + 'px');
  $('timelineToggle').classList.toggle('active', !!preferences.timeline);
  $('timelineToggle').setAttribute('aria-pressed', String(!!preferences.timeline));
  setInspector(!!preferences.inspector_open, false);
  if ([...$('sort').options].some(option => option.value === preferences.sort)) $('sort').value = preferences.sort;
  const settings = preferences.advanced_settings || {};
  if (settings.device) $('device').value = settings.device;
  if (settings.batch) $('batch').value = settings.batch;
  if (settings.threshold != null) $('threshold').value = settings.threshold;
  if (settings.face_threshold != null) $('faceThreshold').value = settings.face_threshold;
  if (settings.family_enabled != null) $('familyEnabled').checked = !!settings.family_enabled;
  if (settings.recursive != null) $('recursive').checked = !!settings.recursive;
  $('captionEnabled').checked = settings.captioning_enabled !== false;
  $('captionAutomatic').checked = settings.captioning_auto !== false;
  const clustering = settings.clustering || {};
  if (clustering.mode) $('clusterMode').value = clustering.mode;
  if (clustering.distance != null) $('clusterDistance').value = clustering.distance;
  if (clustering.weight != null) $('semanticWeight').value = Number(clustering.weight) * 100;
  if (clustering.refine != null) $('clusterRefine').checked = !!clustering.refine;
  if (clustering.naming != null) $('clusterNaming').checked = !!clustering.naming;
  if (clustering.include_existing != null) $('clusterExisting').checked = !!clustering.include_existing;
  updateSettingLabels();
}

function clusterSettings() {
  return {mode:$('clusterMode').value, distance:Number($('clusterDistance').value),
    weight:Number($('semanticWeight').value) / 100, refine:$('clusterRefine').checked,
    naming:$('clusterNaming').checked, include_existing:$('clusterExisting').checked};
}

function scanSettings() {
  return {device:$('device').value, batch:Number($('batch').value), threshold:Number($('threshold').value),
    face_threshold:Number($('faceThreshold').value), family_enabled:$('familyEnabled').checked,
    recursive:$('recursive').checked, clustering:clusterSettings(),
    captioning_enabled:$('captionEnabled').checked, captioning_auto:$('captionAutomatic').checked};
}

function updateSettingLabels() {
  $('thresholdValue').textContent = Number($('threshold').value).toFixed(2);
  $('faceThresholdValue').textContent = Number($('faceThreshold').value).toFixed(2);
  $('clusterDistanceValue').textContent = Number($('clusterDistance').value).toFixed(2);
  $('semanticWeightValue').textContent = $('semanticWeight').value + '%';
  $('weightField').classList.toggle('hidden', $('clusterMode').value !== 'hybrid');
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    const next = await api('state');
    const changed = !state || state.revision !== next.revision;
    if (changed && ['restore','legacy-apply'].includes(state?.job) && !next.busy) preferencesLoaded = false;
    state = next;
    if (!preferencesLoaded) applyPreferences(state.preferences || {});
    if (!outputDirty && document.activeElement !== $('output')) $('output').value = state.output;
    $('savedOutput').textContent = state.output;
    $('sourceLabel').textContent = state.source || 'No photos selected yet';
    $('inputLimit').textContent = state.input_limit.toLocaleString();
    $('hardware').textContent = state.device;
    const caption = state.captioning || {};
    $('captionStatus').textContent = caption.error ? 'Description setup needs attention: ' + caption.error
      : caption.loaded ? 'Description model ready · ' + (caption.device || 'local processing')
      : caption.downloaded ? 'Description model downloaded. It loads when needed.'
      : caption.available === false ? 'Description support is not installed. Follow the additional installation step in the guide.'
      : state.runtime?.strict_offline ? (state.runtime?.packaged ? 'Local description resources need repair. Reinstall or repair the packaged model files.' : 'Description files are not ready locally. Prepare offline models in Settings, allowing downloads if needed.')
      : 'Ready for setup. Use Prepare offline models to download and verify the description resources.';
    $('discoveryAnalysisNote').textContent = state.stats?.caption_remaining > 0
      ? `More discoveries can be analyzed. Run Analyze discoveries to continue from the saved progress.`
      : 'Analyze photos to find fresh descriptions, names, and connections. Suggestions are ideas you can review.';
    $('status').textContent = state.busy ? 'Working locally · ' + state.message : (state.error ? 'Some items need attention · open Details' : state.message || 'Ready');
    updateTaskBanner();
    renderRuntime();
    if(!state.busy && state.operation_preview?.revision===state.revision && shownOperationToken!==state.operation_preview.token)showOperationPreview(state.operation_preview);
    if (changed) {
      selected.clear(); activeItem = null; rangeAnchor = -1;
      inspectToken++; previewToken++; discoveryToken++;
      if ($('preview').open) $('preview').close();
      renderSidebar(); renderPeopleFilters();
      if (view === 'gallery') await loadGallery();
      if (view === 'family') renderFamily();
      if (view === 'categories') renderCategories();
      if (view === 'discoveries') renderDiscoveries();
      if (view === 'duplicates') await loadDuplicates();
      if (view === 'activity') renderActivity();
      if ($('familyProfile').open && profileId) await loadProfile(profileId);
      inspect(null);
    }
    if ($('familyEnrollment').open) {
      const signature = state.enrollment_generation + ':' + state.enrollment_ready + ':' + state.busy;
      if (lastEnrollmentSignature !== signature) {
        lastEnrollmentSignature = signature;
        await loadEnrollment();
      }
    }
    controls();
  } catch (error) { $('status').textContent = error.message || String(error); }
  finally { polling = false; }
}

function updateTaskBanner() {
  const stats = state.stats || {};
  const issues = (stats.errors?.length || 0) + (stats.naming_errors?.length || 0) + (stats.caption_errors?.length || 0) + (stats.cluster_errors?.length || 0) + (stats.face_discovery_errors?.length || 0);
  const notices = (stats.warnings?.length || 0) + (state.notices?.length || 0);
  const visible = state.busy || !!state.error || Object.keys(stats).length > 0 || notices > 0;
  $('taskBanner').classList.toggle('hidden', !visible);
  const jobNames = {scan:'Organizing your photos',search:'Finding the closest photos',similar:'Looking for similar copies',
    'family-references':'Preparing reference photos', 'family-save':'Saving this person', 'family-recheck':'Checking people in your library',
    move:'Moving selected photos', people:'Saving your people tags', favorite:'Updating favorites',
    duplicate:'Saving your choice',undo:'Undoing the last action',suggestions:'Refreshing discovery names',recluster:'Regrouping discoveries',
    descriptions:'Describing your photos','description-edit':'Saving your description','discovery-analysis':'Examining discoveries',
    'image-search':'Finding similar content',rename:'Renaming output copies','album-cover':'Updating the album cover',
    'category-preview':'Preparing album change','category-apply':'Updating your album','people-analysis':'Checking faces',
    'models-prepare':'Preparing offline models','models-verify':'Verifying model files','legacy-preview':'Inspecting earlier data','legacy-apply':'Importing earlier data','relocate-preview':'Checking the new location','relocate-apply':'Updating library paths',
    export:'Exporting photo copies',backup:'Saving library metadata',restore:'Restoring library metadata'};
  let title = state.busy ? (jobNames[state.job] || 'Updating your library') : state.message;
  if (!state.busy && (state.error || issues)) title = 'Some photos need attention';
  $('taskMessage').textContent = title || (notices ? 'A note about your library' : 'Ready');
  const [done,total] = state.progress;
  let detail = state.busy && total ? `${done.toLocaleString()} / ${total.toLocaleString()}` : '';
  if (!state.busy && stats.total_scanned != null) {
    const added = (stats.main_sorted || 0) + (stats.others_count || 0);
    detail = `${added.toLocaleString()} added · ${(stats.already_sorted || 0).toLocaleString()} already organized`;
    if (stats.unsupported_skipped) detail += ` · ${stats.unsupported_skipped} unsupported`;
    if (issues) detail += ` · ${issues} need attention`;
  }
  if (!state.busy && notices) detail += (detail ? ' · ' : '') + notices + ' notices in Details';
  $('taskCount').textContent = detail;
  $('taskProgress').classList.toggle('hidden', !state.busy);
  $('bar').style.width = total ? Math.max(2,Math.min(100,done / total * 100)) + '%' : '15%';
  $('retryFailed').classList.toggle('hidden', !state.retry_count || state.busy);
  $('retryFailed').textContent = `Retry ${state.retry_count || ''} failed`;
  $('resumeScan').classList.toggle('hidden', !stats.cancelled || state.busy || !state.source);
  $('report').textContent = JSON.stringify({message:state.message, error:state.error || undefined,
    report:stats, notices:state.notices}, null, 2);
}

function navButton(label, count, active, callback, icon = '▧') {
  const button = document.createElement('button');
  button.className = 'nav' + (active ? ' active' : '');
  button.innerHTML = `<span class="nav-icon">${esc(icon)}</span><span class="label">${esc(label)}</span>${count != null ? `<span class="count">${Number(count).toLocaleString()}</span>` : ''}`;
  button.onclick = callback;
  button.title = label + (count != null ? ' · ' + Number(count).toLocaleString() + ' photos' : '');
  button.setAttribute('aria-label',button.title);
  return button;
}

function usefulSuggestions(id) {
  return (state?.suggestions?.[id] || []).filter(hint => ['strong','possible'].includes(hint.level) && hint.name && !/^(image|photo|picture|unknown|object|others?|uncategorized|a person|person|people|man|woman|a man|a woman)$/i.test(String(hint.name).trim()));
}
function groupTitle(id) {
  const hint=usefulSuggestions(id)[0];
  if(hint) return pretty(hint.name);
  if(state?.people_hints?.[id]?.kind==='people')return 'People to review';
  return id === 'Unclustered' || id === 'unclustered' ? 'Photos to explore' : 'Unsorted group';
}
function categoryRows(includeHidden=false) {
  return [...(state?.category_state?.categories || [])].filter(row => includeHidden || !state.category_state.hide_empty || row.count || row.pinned)
    .sort((a,b)=>Number(b.pinned)-Number(a.pinned) || a.name.localeCompare(b.name));
}

function renderSidebar() {
  if (!state) return;
  const isGallery = value => view === 'gallery' && category === value && !group;
  $('nav').replaceChildren(
    navButton('All photos',state.total,isGallery(''),() => go('gallery'),'▦'),
    navButton('Recently added',null,isGallery('library:recent'),() => go('gallery','library:recent'),'◷'),
    navButton('Favorites',state.favorites,isGallery('library:favorites'),() => go('gallery','library:favorites'),'☆'),
    navButton('Recent activity',null,view === 'activity',() => go('activity'),'↶')
  );
  $('familyNav').replaceChildren(...state.family_members.map(member => navButton(
    member.name,state.family_counts[member.id] || 0,isGallery('family:'+member.id),() => go('gallery','family:'+member.id),'◉')));
  const rows=categoryRows();
  if(state.counts.Family) rows.push({name:'Family',count:state.counts.Family});
  $('cats').replaceChildren(...rows.map(row => {
    const name=row.name;
    const button = navButton(pretty(name),row.count || 0,isGallery(name),() => go('gallery',name),row.pinned?'★':'▰');
    if(name!=='Family') attachAlbumMenu(button,name);
    button.dataset.album = name;
    button.addEventListener('dragover', event => {
      if (!state.busy && Object.hasOwn(state.categories,name) && event.dataTransfer.types.includes('application/x-smartsort-selection')) {
        event.preventDefault(); event.dataTransfer.dropEffect = 'move'; button.classList.add('drop-target');
      }
    });
    button.addEventListener('dragleave', () => button.classList.remove('drop-target'));
    button.addEventListener('drop', event => {
      event.preventDefault(); button.classList.remove('drop-target');
      if (!Object.hasOwn(state.categories,name)) return;
      try {
        const payload = JSON.parse(event.dataTransfer.getData('application/x-smartsort-selection'));
        if (!Array.isArray(payload.keys) || payload.revision !== state.revision) return toast('Select photos from the current view.');
        action(() => api('move',payload.keys,payload.revision,name));
      } catch (_) { toast('This is not a photo selection from SmartSort.'); }
    });
    return button;
  }));
  $('discoveryNav').replaceChildren(
    navButton('Discoveries',Object.values(state.groups).reduce((a,b) => a+b,0),view === 'discoveries' || !!group,() => go('discoveries'),'✦'),
    navButton('Review copies',state.duplicate_groups + state.near_duplicate_groups,view === 'duplicates',() => go('duplicates'),'▱')
  );
  $('settingsNav').classList.toggle('active',view === 'settings');
  $('managePeople').classList.toggle('active',view === 'family');
  $('albumsNav').classList.toggle('active',view === 'categories');
}

function go(nextView, nextCategory = '', nextGroup = '') {
  view = nextView; category = nextCategory; group = nextGroup; page = 1;
  $('mainContent').scrollTop=0;
  if (nextCategory === 'library:recent') {
    $('sort').value = 'added_desc';
    $('timelineToggle').setAttribute('aria-pressed','false');
    $('timelineToggle').classList.remove('active');
  }
  selected.clear(); activeItem = null; rangeAnchor = -1;
  galleryToken++; inspectToken++; duplicateToken++; discoveryToken++; albumToken++; activityToken++;
  hideContext();
  const pages = {gallery:'galleryPage',discoveries:'discoveryPage',categories:'categoryPage',family:'familyPage',duplicates:'duplicatePage',settings:'settingsPage',activity:'activityPage'};
  Object.values(pages).forEach(id => $(id).classList.toggle('hidden',id !== pages[view]));
  $('inspector').classList.toggle('hidden',view !== 'gallery' || !document.querySelector('.shell').classList.contains('inspector-open'));
  document.querySelector('.shell').classList.toggle('inspector-active',view === 'gallery');
  renderSidebar();
  if (view === 'gallery') loadGallery();
  if (view === 'family') renderFamily();
  if (view === 'categories') renderCategories();
  if (view === 'discoveries') { discoveryPageIndex = 1; renderDiscoveries(); }
  if (view === 'duplicates') { duplicatePage = 1; loadDuplicates(); }
  if (view === 'activity') renderActivity();
  inspect(null); controls();
}

function renderPeopleFilters() {
  const valid = new Set(state.family_members.map(member => member.id));
  filterPeople = new Set([...filterPeople].filter(id => valid.has(id)));
  $('peopleFilters').replaceChildren(...state.family_members.map(member => {
    const button = document.createElement('button');
    button.className = 'chip' + (filterPeople.has(member.id) ? ' selected' : '');
    button.textContent = member.name;
    button.setAttribute('aria-pressed',String(filterPeople.has(member.id)));
    button.onclick = () => {
      if (filterPeople.has(member.id)) filterPeople.delete(member.id); else filterPeople.add(member.id);
      renderPeopleFilters(); page = 1; loadGallery();
    };
    return button;
  }));
  if (!state.family_members.length) $('peopleFilters').innerHTML = '<small>Add people to filter by who appears in a photo.</small>';
  $('filtersToggle').classList.toggle('active',filterPeople.size > 0);
  $('filtersToggle').textContent = filterPeople.size ? `People · ${filterPeople.size}` : 'People';
}

function galleryHeading() {
  if (group) return groupTitle(group);
  if (category === 'library:favorites') return 'Favorites';
  if (category === 'library:recent') return 'Recently added';
  if (category === 'family:all') return 'People';
  if (category.startsWith('family:')) return memberName(category.slice(7));
  return category ? pretty(category) : 'All photos';
}

async function loadGallery() {
  if (!state || view !== 'gallery') return;
  const token = ++galleryToken;
  const semantic = $('searchMode').value === 'semantic' && !!state.search;
  const filename = $('searchMode').value === 'filename' ? $('search').value : '';
  const timeline = $('timelineToggle').getAttribute('aria-pressed') === 'true';
  let sort = $('sort').value;
  if (timeline && !['date_desc','date_asc'].includes(sort)) sort = 'date_desc';
  try {
    const response = await api('gallery',category,group,filename,page,sort,
      {people:[...filterPeople],match_all:$('peopleMatch').value === 'all',search:semantic});
    if (token !== galleryToken || view !== 'gallery' || response.revision !== state.revision) return;
    result = response; page = response.page; selected.clear(); rangeAnchor = -1;
    $('heading').textContent = galleryHeading();
    $('galleryCount').textContent = response.total.toLocaleString() + (response.total === 1 ? ' photo' : ' photos');
    $('pageLabel').textContent = `${response.page} / ${response.pages}`;
    $('prev').disabled = response.page === 1; $('next').disabled = response.page === response.pages;
    $('groupActions').classList.toggle('hidden',!group || !/^cluster_\d+$/.test(group));
    $('searchSummary').classList.toggle('hidden',!semantic);
    $('searchSummary').textContent = semantic ? (state.search.ready
      ? (state.search.kind === 'image' ? `Photos with similar content to “${state.search.query}” · closest first with Relevance sort`
          : `Ranked ${response.total.toLocaleString()} photos for “${state.search.query}” · closest first with Relevance sort`)
      : state.busy ? 'Searching your photos…' : 'Search stopped. Search again to finish.') : '';
    $('clearSearch').classList.toggle('hidden',!state.search && !$('search').value);
    const suggestions = group ? usefulSuggestions(group) : [];
    $('clusterSummary').classList.toggle('hidden',!suggestions.length);
    $('clusterSummary').innerHTML = suggestions.length ? '<b>' + (suggestions[0].level === 'low' ? 'Possible topics: ' : 'Suggested topics: ') + '</b>' + suggestions.slice(0,3).map(hint => `${esc(pretty(hint.name))} <span class="evidence ${esc(hint.level)}">${esc(hint.level)}</span>`).join(' · ') : '';
    const grid = $('gallery'); grid.replaceChildren();
    let previousDate = null;
    const thumbnails = [];
    response.items.forEach((item,index) => {
      if (timeline && item.date_group !== previousDate) {
        const heading = document.createElement('div'); heading.className = 'date-heading';
        heading.textContent = item.date_group === 'undated' ? 'Date unavailable' : new Date(item.date_group + '-01T12:00:00').toLocaleDateString(undefined,{month:'long',year:'numeric'});
        grid.append(heading); previousDate = item.date_group;
      }
      const tile = document.createElement('article');
      tile.className = 'tile'; tile.dataset.id = item.id; tile.tabIndex = 0; tile.draggable = true;
      tile.setAttribute('aria-label',item.name);
      tile.innerHTML = `<div class="thumb"><span class="placeholder">Loading…</span><button class="tick" aria-label="Select photo">✓</button><button class="favorite favorite-button ${item.favorite ? 'saved' : ''}" data-write title="${item.favorite ? 'Remove favorite' : 'Add favorite'}">${item.favorite ? '★' : '☆'}</button></div><div class="tileinfo"><b title="${esc(item.name)}">${esc(item.name)}</b><small>${item.family.length ? item.family.map(memberName).map(esc).join(', ') : esc(pretty(item.category))}</small></div>`;
      tile.onclick = event => selectTile(item,index,event);
      tile.ondblclick = event => { if (!event.target.closest('button')) openPreview(item); };
      tile.onkeydown = event => { if (event.key === 'Enter') openPreview(item); };
      tile.querySelector('.tick').onclick = event => { event.stopPropagation(); selectTile(item,index,event); };
      tile.querySelector('.favorite').onclick = event => { event.stopPropagation(); action(() => api('favorite',[item.id],response.revision,!item.favorite)); };
      tile.oncontextmenu = event => {
        event.preventDefault();
        if (!selected.has(item.id)) { selected = new Set([item.id]); updateSelection(); }
        activeItem = item; inspect(item); showContext(event.clientX,event.clientY,item);
      };
      tile.ondragstart = event => {
        if (state.busy) return event.preventDefault();
        if (!selected.has(item.id)) { selected = new Set([item.id]); updateSelection(); }
        event.dataTransfer.setData('application/x-smartsort-selection',JSON.stringify({keys:[...selected],revision:response.revision}));
        event.dataTransfer.effectAllowed = 'move';
      };
      grid.append(tile); thumbnails.push({tile,item});
    });
    $('galleryEmpty').classList.toggle('hidden',response.items.length > 0);
    $('emptyTitle').textContent = state.total ? 'No photos in this view' : 'A home for your photos';
    $('emptyText').textContent = state.total ? 'Try another album, clear the people filters, or change your search.' : 'Bring in a folder or a selection of photos. SmartSort will organize copies in your library.';
    updateSelection();
    let cursor = 0;
    await Promise.all(Array.from({length:Math.min(4,thumbnails.length)},async () => {
      while (cursor < thumbnails.length && token === galleryToken) {
        const {tile,item} = thumbnails[cursor++];
        let image = null;
        try { image = await api('image',item.id,response.revision,false); } catch (_) {}
        if (token !== galleryToken || response.revision !== state?.revision || !tile.isConnected) return;
        const placeholder = tile.querySelector('.placeholder');
        if (image) {
          const img = document.createElement('img'); img.src = image.src; img.alt = item.name; img.draggable = false;
          placeholder.replaceWith(img);
        } else placeholder.textContent = 'Preview unavailable';
      }
    }));
  } catch (error) { if (token === galleryToken) toast(error.message || String(error)); }
}

function selectTile(item,index,event) {
  if (event.shiftKey && rangeAnchor >= 0) {
    const low = Math.min(index,rangeAnchor), high = Math.max(index,rangeAnchor);
    for (let at = low; at <= high; at++) selected.add(result.items[at].id);
  } else {
    if (selected.has(item.id)) selected.delete(item.id); else selected.add(item.id);
    rangeAnchor = index;
  }
  activeItem = item; updateSelection(); inspect(item);
}

function updateSelection() {
  document.querySelectorAll('.tile').forEach(tile => tile.classList.toggle('selected',selected.has(tile.dataset.id)));
  $('selection').textContent = selected.size.toLocaleString() + ' selected';
  const allFavorite = selected.size && result?.items.filter(item => selected.has(item.id)).every(item => item.favorite);
  $('favoriteSelected').textContent = allFavorite ? '★ Remove favorite' : '☆ Favorite';
  controls();
}

function setInspector(open,save = true) {
  document.querySelector('.shell').classList.toggle('inspector-open',open);
  document.querySelector('.shell').classList.toggle('inspector-active',view === 'gallery');
  $('inspector').classList.toggle('hidden',!open || view !== 'gallery');
  $('inspectorToggle').classList.toggle('active',open);
  $('inspectorToggle').setAttribute('aria-pressed',String(open));
  if (save) savePreference({inspector_open:open});
  if (open && activeItem) inspect(activeItem);
}

async function inspect(item) {
  const token = ++inspectToken;
  $('details').textContent = 'Select a photo to see its details.';
  if (!item || !result || !$('inspector').offsetParent) return;
  const revision = result.revision;
  $('details').textContent = 'Loading…';
  let image = null;
  try { image = await api('image',item.id,revision,false); } catch (_) {}
  if (token !== inspectToken || revision !== state?.revision || view !== 'gallery') return;
  const description = item.description || {};
  $('details').innerHTML = `
    ${image ? `<img src="${esc(image.src)}" alt="${esc(item.name)}">` : '<p>Preview unavailable</p>'}
    <h2>${esc(item.name)}</h2>
    <div class="prop">Album<b>${esc(item.group ? groupTitle(item.group) : pretty(item.category))}</b></div>
    <div class="prop">${item.date_source === 'exif' ? 'Captured' : 'Photo date · from file'}<b>${item.taken_at ? new Date(item.taken_at*1000).toLocaleString() : 'Date unavailable'}</b></div>
    <div class="prop">Image<b>${image ? image.dimensions.join(' × ') : (item.width && item.height ? item.width+' × '+item.height : 'Unknown')} · ${bytes(item.size || image?.size || 0)}</b></div>
    <div class="prop">People<div>${item.family.length ? item.family.map(id => `<span class="tag">${esc(memberName(id))}</span>`).join(' ') : '<small>No people tagged</small>'}</div></div>
    <div class="prop"><div class="row"><span>Description</span><div class="spacer"></div>${description.text ? `<span class="source-label">${description.source === 'user' ? 'Your words' : 'AI description'}</span>` : ''}</div>
      <p class="description-copy">${esc(description.text || 'Add your own description or let SmartSort describe this photo.')}</p>
      <div class="row"><button id="inspectDescribe" data-write>Describe photo</button><button id="inspectEditDescription" data-write>Edit</button></div>
    </div>
    <div class="details-actions"><button id="inspectPreview">Open photo</button><button id="inspectSimilar" data-write>Find similar photos</button><button id="inspectRename" data-write>Rename photo…</button><button id="inspectFavorite" data-write>${item.favorite ? '★ Remove favorite' : '☆ Favorite'}</button><button id="inspectCover" data-write>Use as album cover…</button><button id="inspectPeople" data-write>Edit people</button><button id="inspectReference" data-write>Use photo as reference</button><button id="inspectExport" data-write>Export photo…</button></div>`;
  $('inspectPreview').onclick = () => openPreview(item);
  $('inspectSimilar').onclick = () => findRelated(item,revision);
  $('inspectRename').onclick = () => openRename([item.id],revision);
  $('inspectFavorite').onclick = () => action(() => api('favorite',[item.id],revision,!item.favorite));
  $('inspectPeople').onclick = () => openPeopleEditor([item.id],revision);
  $('inspectReference').onclick = () => chooseReferenceMember(item,revision);
  $('inspectDescribe').onclick = () => action(() => api('describe',[item.id],revision));
  $('inspectEditDescription').onclick = () => openDescription(item,revision);
  $('inspectCover').onclick = () => openCover(item,revision);
  $('inspectExport').onclick = () => action(() => api('export','photos',[item.id],revision));
  controls();
}

function resetZoom() { viewerZoom = 1; panX = 0; panY = 0; pointerStart = null; applyZoom(); }
function applyZoom() {
  $('previewImage').style.transform = `translate(${panX}px,${panY}px) scale(${viewerZoom})`;
  $('zoomLabel').textContent = Math.round(viewerZoom*100) + '%';
  $('viewerStage').classList.toggle('zoomed',viewerZoom > 1);
}
function changeZoom(factor) {
  viewerZoom = Math.max(1,Math.min(8,viewerZoom*factor));
  if (viewerZoom === 1) { panX = 0; panY = 0; }
  applyZoom();
}

async function openPreview(item) {
  if (!result) return;
  const token = ++previewToken, revision = result.revision;
  previewContext = 'gallery'; previewItem = item; previewRevision = revision;
  previewIndex = result.items.findIndex(row => row.id === item.id);
  $('previewName').textContent = item.name;
  $('previewImage').removeAttribute('src'); $('previewStatus').textContent = 'Loading…';
  ['previewFavorite','previewPeople','previewReference','previewPrev','previewNext'].forEach(id => $(id).classList.remove('hidden'));
  $('previewFavorite').textContent = item.favorite ? '★' : '☆';
  $('previewPrev').disabled = previewIndex <= 0; $('previewNext').disabled = previewIndex >= result.items.length-1;
  resetZoom();
  if (!$('preview').open) $('preview').showModal();
  controls();
  let image = null;
  try { image = await api('image',item.id,revision,true); } catch (_) {}
  if (token !== previewToken || revision !== state?.revision || !$('preview').open) return;
  $('previewStatus').textContent = image ? '' : 'Preview unavailable.';
  if (image) $('previewImage').src = image.src;
}

function stepPreview(step) {
  if (previewContext !== 'gallery') return;
  const item = result?.items[previewIndex+step];
  if (item) openPreview(item);
}

function showContext(x,y,item) {
  const menu = $('contextMenu');
  menu.classList.remove('hidden');
  menu.style.left = Math.max(8,Math.min(x,window.innerWidth-menu.offsetWidth-8))+'px';
  menu.style.top = Math.max(8,Math.min(y,window.innerHeight-menu.offsetHeight-8))+'px';
  $('contextFavorite').textContent = item.favorite ? 'Remove favorite' : 'Favorite';
  $('contextReference').disabled = commandBusy || state.busy || !state.family_members.length;
}
function hideContext() { $('contextMenu').classList.add('hidden'); $('albumMenu').classList.add('hidden'); }

function favoriteSelection() {
  if (!result || !selected.size) return;
  const value = !result.items.filter(item => selected.has(item.id)).every(item => item.favorite);
  const keys = [...selected], revision = result.revision;
  action(() => api('favorite',keys,revision,value));
}

function openPeopleEditor(keys,revision) {
  if (state.busy || !keys.length) return;
  const photos = result?.items.filter(item => keys.includes(item.id)) || [];
  const common = photos.length ? photos[0].family.filter(id => photos.every(photo => photo.family.includes(id))) : [];
  peopleContext = {keys:[...keys],revision};
  $('peopleEditorNote').textContent = keys.length === 1 ? 'Choose everyone who appears in this photo.' : `Your selection will replace the people tags on all ${keys.length} photos. Shared tags are checked below.`;
  $('peopleEditorList').replaceChildren(...state.family_members.map(member => {
    const label = document.createElement('label'); label.className = 'choice-row';
    const input = document.createElement('input'); input.type = 'checkbox'; input.value = member.id; input.checked = common.includes(member.id);
    label.append(input,document.createTextNode(member.name));
    return label;
  }));
  if (!state.family_members.length) $('peopleEditorList').innerHTML = '<p>Add a person from People to create tags. You can still save an empty selection.</p>';
  if ($('preview').open) $('preview').close();
  $('peopleEditor').showModal(); controls();
}

function chooseReferenceMember(item,revision) {
  if (!item || state.busy) return;
  if (!state.family_members.length) return toast('Add a person from People first, then add this photo to their references.');
  referenceContext = {key:item.id,revision};
  if ($('preview').open) $('preview').close();
  $('referenceMemberList').replaceChildren(...state.family_members.map(member => {
    const button = navButton(member.name,member.references,false,async () => {
      const context = referenceContext;
      $('referenceMemberPicker').close();
      await openEnrollment(member.id);
      action(async () => { await api('reference_from_photo',context.key,context.revision,member.id); await loadEnrollment(); });
    },'◉');
    button.dataset.write = ''; return button;
  }));
  $('referenceMemberPicker').showModal(); controls();
}

function openMovePicker() {
  if (!result || !selected.size) return toast('Select photos first.');
  selectionContext = {keys:[...selected],revision:result.revision};
  $('pickerSearch').value = ''; pickerList(); $('picker').showModal();
}

function pickerList() {
  const names = Object.keys(state.categories);
  $('pickerList').replaceChildren(...names.filter(name => pretty(name).toLowerCase().includes($('pickerSearch').value.toLowerCase())).map(name => {
    const button = navButton(pretty(name),state.counts[name] || 0,false,() => {
      const context = selectionContext; $('picker').close();
      action(() => api('move',context.keys,context.revision,name));
    },'▰');
    button.dataset.write = ''; return button;
  }));
  controls();
}

function edit(mode,name = '',description = '',targetGroup = group) {
  if (state?.busy) return;
  editOriginal=name;editRevision=state.revision;
  editMode = mode; editGroup = targetGroup;
  $('editTitle').textContent = mode === 'promote' ? 'Make this group an album' : name ? 'Edit album' : 'New album';
  $('editName').value = name; $('editName').readOnly = mode === 'category' && !!name;
  $('editDesc').value = description;
  $('edit').showModal(); controls();
}

function attachAlbumMenu(element,name) {
  element.addEventListener('contextmenu',event=>{event.preventDefault();openAlbumMenu(event,name);});
  element.addEventListener('keydown',event=>{if(event.key==='ContextMenu'||(event.shiftKey&&event.key==='F10')){event.preventDefault();openAlbumMenu(event,name);}});
}
function openAlbumMenu(event,name) {
  if(!state||state.busy)return;
  event?.preventDefault();event?.stopPropagation();hideContext();
  const row=categoryRows(true).find(item=>item.name===name);if(!row)return;
  const revision=state.revision;
  const commands=[
    ['Open album',()=>go('gallery',name)],
    [row.pinned?'Unpin album':'Pin to top',()=>action(()=>api('category_preferences',revision,name,!row.pinned,null))],
    ['Edit description…',()=>edit('category',name,row.description||'')],
    ['Rename album…',()=>openCategoryOperation('rename',name)],
    ['Merge into another album…',()=>openCategoryOperation('merge',name)],
    ['Export photo copies…',()=>action(()=>api('export','category',[name],revision))],
    ['Delete album…',()=>openCategoryOperation('delete',name)]
  ];
  $('albumMenu').replaceChildren(...commands.map(([label,callback])=>{const button=document.createElement('button');button.type='button';button.role='menuitem';button.textContent=label;button.onclick=()=>{hideContext();if(state.revision!==revision)return toast('The library changed. Open album options again.');callback();};return button;}));
  $('albumMenu').classList.remove('hidden');
  const rect=event?.currentTarget?.getBoundingClientRect();
  const x=event?.clientX || rect?.left || 20,y=event?.clientY || rect?.bottom || 80;
  $('albumMenu').style.left=Math.max(8,Math.min(x,innerWidth-$('albumMenu').offsetWidth-8))+'px';
  $('albumMenu').style.top=Math.max(8,Math.min(y,innerHeight-$('albumMenu').offsetHeight-8))+'px';
  $('albumMenu').querySelector('button')?.focus();
}
function openCategoryOperation(operation,name) {
  if(state.busy)return;
  const row=categoryRows(true).find(item=>item.name===name);if(!row)return;
  categoryContext={operation,name,revision:state.revision};
  $('categoryDialogTitle').textContent={rename:'Rename album',merge:'Merge album',delete:'Delete album'}[operation];
  $('categoryDialogInfo').textContent=`${pretty(name)} · ${Number(row.count||0).toLocaleString()} photos`;
  $('categoryNewName').value=name;$('categoryDisposition').value='others';
  $('categoryNewNameField').classList.toggle('hidden',operation!=='rename');
  $('categoryDispositionField').classList.toggle('hidden',operation!=='delete'||!row.count);
  $('categoryTargetField').classList.toggle('hidden',operation!=='merge');
  const targets=categoryRows(true).filter(item=>item.name!==name&&item.is_registered!==false);
  $('categoryTarget').replaceChildren(...targets.map(item=>new Option(pretty(item.name),item.name)));
  $('categoryTarget').disabled=!targets.length;
  $('categoryDisposition').querySelector('[value="category"]').disabled=!targets.length;
  if(operation==='merge'&&!targets.length)return toast('Create a destination album first.');
  $('categoryDialog').showModal();controls();
}
function showOperationPreview(plan) {
  shownOperationToken=plan.token;operationPlan=plan;
  const report=plan.report||{},warnings=Array.isArray(report.warnings)?report.warnings:[];
  let title='Review change',summary='',items='';
  if(plan.kind==='category'){
    const labels={create:'Create album',edit:'Update album description',rename:'Rename album',merge:'Merge albums',delete:'Delete album',reset_defaults:'Add missing starter albums'};
    title=labels[report.operation]||title;
    summary=`<p><b>${esc(pretty(report.name||'Starter albums'))}</b>${report.target?' → <b>'+esc(pretty(report.target))+'</b>':''}</p><p>${Number(report.count||0).toLocaleString()} organized photos are included in this preview.</p>`;
    if(report.operation==='delete')summary+='<p>The album definition will be removed. Photos will be placed in the destination shown by this preview. Original source files remain unchanged.</p>';
    if(report.destinations&&Object.keys(report.destinations).length)summary+='<div class="metadata-grid">'+Object.entries(report.destinations).map(([name,count])=>`<span>Move to ${esc(pretty(name))}</span><b>${Number(count).toLocaleString()} photos</b>`).join('')+'</div>';
    if(report.added_defaults?.length)summary+='<p><b>Albums to add:</b> '+report.added_defaults.map(name=>esc(pretty(name))).join(', ')+'</p>';
    if(report.changed===false)summary+='<p class="muted">Everything in this preview is already up to date.</p>';
    if(report.description)summary+=`<p class="muted">${esc(report.description)}</p>`;
    if(report.items?.length)items='<table class="rename-table"><thead><tr><th>Photos included'+(report.count>100?' · first 100 shown':'')+'</th></tr></thead><tbody>'+report.items.map(item=>`<tr><td>${esc(item.name)}</td></tr>`).join('')+'</tbody></table>';
  }else if(plan.kind==='legacy'){
    title='Import earlier SmartSort data';
    summary=`<p><b>From:</b> ${esc(report.source||report.name)}</p><p>This imports saved people, categories, and the photo index. It replaces current metadata after saving a backup. The photo files are kept in place.</p><div class="metadata-grid">`+Object.entries(report.counts||{}).map(([key,value])=>`<span>${esc(pretty(key))}</span><b>${esc(value)}</b>`).join('')+'</div>';
    if(report.replaces_existing)summary+='<p class="warning">This installation already has saved data. Review the source carefully before replacing it.</p>';
  }else if(plan.kind==='relocate'){
    title='Use this library location';
    summary=`<p><b>Previous:</b> ${esc(report.old_root)}</p><p><b>New:</b> ${esc(report.new_root)}</p><p>${Number(report.photos_verified||0).toLocaleString()} managed photos verified. SmartSort will update saved paths to this location. It does not move or delete the folders.</p>`;
  }
  $('operationTitle').textContent=title;$('operationSummary').innerHTML=summary;$('operationItems').innerHTML=items;
  $('operationWarnings').textContent=warnings.map(item=>typeof item==='string'?item:JSON.stringify(item)).join('\n');
  $('operationWarnings').classList.toggle('hidden',!warnings.length);
  $('operationApply').textContent=plan.kind==='legacy'?'Import this data':plan.kind==='relocate'?'Update library location':'Apply change';
  if(!$('operationDialog').open)$('operationDialog').showModal();controls();
}
function renderRuntime() {
  const runtime=state?.runtime||{},models=runtime.models||[];
  const signature=JSON.stringify(runtime)+JSON.stringify(state?.formats)+state.output;
  $('strictOffline').checked=!!runtime.strict_offline;
  if($('modelReadiness').dataset.signature===signature)return;
  $('modelReadiness').dataset.signature=signature;
  $('modelReadiness').replaceChildren(...models.map(model=>{
    const row=document.createElement('div');row.className='model-row';
    const status=model.ready?'Verified':model.state==='present'?'Present · verify files':pretty(model.state||'Missing');
    row.innerHTML=`<b>${esc(model.name||model.key)}</b><span class="${model.ready?'ready':'muted'}">${esc(status)}</span>${model.error?'<small class="warning">'+esc(model.error)+'</small>':''}`;return row;
  }));
  $('strictOffline').checked=!!runtime.strict_offline;
  $('offlineSummary').textContent=runtime.offline_models_ready?'All model bundles are verified for local use.':runtime.strict_offline?'Downloads are disabled. Prepare missing models from local caches, or temporarily allow downloads.':'Prepare offline models may download missing weights. After verification, enable strict offline mode.';
  const fields=[['Your library',state.output],['Saved people and settings',runtime.data_dir],['Model weights',runtime.models_dir],['Application resources',runtime.resource_dir]];
  const formats=state.formats||{};
  $('storageDetails').innerHTML=fields.map(([label,path])=>`<b>${esc(label)}</b>${esc(path||'Not available')}`).join('')+`<b>Image support</b>AVIF: ${formats.avif?'available':'Pillow support is needed'} · HEIC / HEIF: ${formats.heif?'available':'pillow-heif support is needed'}<br>${esc((formats.extensions||[]).join(', '))}`;
}
function openDiscoveryPeople(id) {
  if(state.busy||!state.groups[id])return;
  discoveryPeopleContext={group:id,revision:state.revision,page:1};discoveryPhotoResult=null;discoveryPeopleSelection.clear();
  $('discoveryPeopleMode').value='new';$('discoveryConfirmPerson').checked=false;
  $('discoveryPerson').replaceChildren(...state.family_members.map(member=>new Option(member.name,member.id)));
  for(const option of $('discoveryPeopleMode').options)if(option.value!=='new')option.disabled=!state.family_members.length;
  $('discoveryPeopleDialog').showModal();updateDiscoveryControls();loadDiscoveryPhotos();
}
function updateDiscoveryControls(busy=commandBusy||!!state?.busy) {
  if(!discoveryPeopleContext)return;
  const mode=$('discoveryPeopleMode').value,newPerson=mode==='new',tag=mode==='tag';
  const stale=discoveryPeopleContext.revision!==state?.revision,count=discoveryPeopleSelection.size;
  $('discoveryPersonField').classList.toggle('hidden',newPerson);
  $('discoveryConfirmField').classList.toggle('hidden',!tag);
  $('discoverySelectionCount').textContent=`${count} selected${tag?'':' · up to 24 references'}`;
  $('discoveryPeopleNote').textContent=stale?'This discovery changed. Close this dialog and open it again.':tag?'Choose photos that show the selected person. Existing people tags are preserved. These photos will not train recognition.':'Next, approve the correct face in each selected photo. Only approved reference photos will receive this person’s tag. Other photos can be checked later with Update people albums.';
  $('discoveryPeopleContinue').textContent=tag?'Add reviewed photos':'Review faces';
  $('discoveryPeopleContinue').disabled=busy||stale||!count||(!tag&&count>24)||(newPerson&&count<(state?.reference_minimum||2))||(!newPerson&&!$('discoveryPerson').value)||(tag&&!$('discoveryConfirmPerson').checked);
  $('discoverySelectPage').disabled=busy||stale||!discoveryPhotoResult?.items?.length;
  $('discoveryClear').disabled=busy||stale||!count;
  $('discoveryPhotosPrev').disabled=busy||stale||!discoveryPhotoResult||discoveryPhotoResult.page<=1;
  $('discoveryPhotosNext').disabled=busy||stale||!discoveryPhotoResult||discoveryPhotoResult.page>=discoveryPhotoResult.pages;
}
function renderDiscoveryPhotoChecks() {
  $('discoveryPhotoChoices').querySelectorAll('input[data-photo]').forEach(input=>input.checked=discoveryPeopleSelection.has(input.dataset.photo));
  $('discoveryConfirmPerson').checked=false;updateDiscoveryControls();
}
async function loadDiscoveryPhotos() {
  const context=discoveryPeopleContext,token=++discoveryPhotoToken;if(!context)return;
  try{
    const response=await api('discovery_photos',context.group,context.revision,context.page);
    if(token!==discoveryPhotoToken||!$('discoveryPeopleDialog').open||context!==discoveryPeopleContext)return;
    discoveryPhotoResult=response;context.page=response.page;
    $('discoveryPhotosPage').textContent=`${response.page} / ${response.pages} · ${response.total} photos`;
    const previews=[];
    $('discoveryPhotoChoices').replaceChildren(...response.items.map(item=>{
      const label=document.createElement('label');label.className='review-photo';label.title=item.name;
      label.innerHTML=`<div class="photo-placeholder">Loading…</div><input data-photo="${esc(item.id)}" type="checkbox" aria-label="Select ${esc(item.name)}" ${discoveryPeopleSelection.has(item.id)?'checked':''}><span>${esc(item.name)}</span>`;
      label.querySelector('input').onchange=event=>{const limit=$('discoveryPeopleMode').value==='tag'?5000:24;if(event.target.checked){if(discoveryPeopleSelection.size>=limit){event.target.checked=false;return toast('Select up to '+limit+' photos for this step.');}discoveryPeopleSelection.add(item.id);}else discoveryPeopleSelection.delete(item.id);$('discoveryConfirmPerson').checked=false;updateDiscoveryControls();};
      previews.push({holder:label.querySelector('.photo-placeholder'),key:item.id});return label;
    }));updateDiscoveryControls();let cursor=0;
    await Promise.all(Array.from({length:Math.min(4,previews.length)},async()=>{while(cursor<previews.length&&token===discoveryPhotoToken){const {holder,key}=previews[cursor++];let image=null;try{image=await api('image',key,context.revision,false);}catch(_){}if(token!==discoveryPhotoToken||!holder.isConnected)return;if(image){const img=document.createElement('img');img.src=image.src;img.alt='Photo to review';holder.replaceWith(img);}else holder.textContent='Preview unavailable';}}));
  }catch(error){if(token===discoveryPhotoToken)toast(error.message||String(error));}
}

async function renderCategories() {
  const token = ++albumToken, revision = state.revision, previews = [];
  $('hideEmptyAlbums').checked=!!state.category_state?.hide_empty;
  $('starterAlbums').classList.toggle('hidden',!!state.preferences?.categories_onboarded || categoryRows(true).length>0);
  const albums = [
    ...state.family_members.map(member=>({name:member.name,key:'person:'+member.id,category:'family:'+member.id,description:'Photos with '+member.name,person:member.id})),
    ...categoryRows().map(row=>({name:pretty(row.name),key:'category:'+row.name,category:row.name,description:row.description,pinned:row.pinned,count:row.count,managed:true}))
  ];
  if(state.counts.Family)albums.push({name:'Family',key:'category:Family',category:'Family',description:'Photos organized by an earlier SmartSort version.'});
  $('categoryCards').replaceChildren(...albums.map(album=>{
    const cover=state.album_covers?.[album.key] || {}, count=album.count ?? cover.count ?? (album.person?state.family_counts[album.person]:state.counts[album.category]) ?? 0;
    const card=document.createElement('article');card.className='panel album-card';
    card.innerHTML=`<button class="album-cover" title="Open ${esc(album.name)}"><span>${count?'Loading cover…':'No photos yet'}</span></button><div class="album-body"><div class="row"><h2>${album.pinned?'★ ':''}${esc(album.name)}</h2><div class="spacer"></div><small>${Number(count).toLocaleString()}</small></div><p class="muted">${esc(album.description || 'Your photo collection.')}</p><div class="row"><button class="open-album">Open album</button>${album.managed?'<button class="manage-album" data-write aria-label="Album options">Manage…</button>':''}${album.person?'<button class="export-album" data-write>Export…</button>':''}${cover.manual?'<button class="reset-cover quiet" data-write>Auto cover</button>':''}</div></div>`;
    card.querySelector('.album-cover').onclick=card.querySelector('.open-album').onclick=()=>go('gallery',album.category);
    if(album.managed){attachAlbumMenu(card,album.category);card.querySelector('.manage-album').onclick=event=>openAlbumMenu(event,album.category);}
    if(album.person)card.querySelector('.export-album').onclick=()=>action(()=>api('export','people',[album.person],revision));
    if(cover.manual)card.querySelector('.reset-cover').onclick=()=>action(()=>api('cover',album.key,null,revision));
    if(cover.key!=null)previews.push({holder:card.querySelector('.album-cover'),key:cover.key,name:album.name});
    else if(count)card.querySelector('.album-cover span').textContent='Cover unavailable';
    return card;
  }));
  if(!albums.length)$('categoryCards').innerHTML='<div class="panel"><h2>A collection of your own</h2><p class="muted">Create your first album, name a discovery, or add starter albums in Settings.</p></div>';
  controls();let cursor=0;
  await Promise.all(Array.from({length:Math.min(4,previews.length)},async()=>{
    while(cursor<previews.length&&token===albumToken){const {holder,key,name}=previews[cursor++];let image=null;try{image=await api('image',key,revision,false);}catch(_){}
      if(token!==albumToken||revision!==state.revision||!holder.isConnected)return;
      if(image){const img=document.createElement('img');img.src=image.src;img.alt=name+' album cover';holder.replaceChildren(img);}else holder.textContent='Cover unavailable';}
  }));
}

function openRename(keys = [...selected], revision = result?.revision) {
  if (state.busy || !keys.length || revision !== state.revision) return;
  const photos = (result?.items || []).filter(item => keys.includes(item.id));
  if (photos.length !== keys.length) return toast('Select photos from the current page.');
  renameContext = {keys:[...keys],revision,photos}; renamePlan = null;
  const single = photos.length === 1, name = photos[0].name, dot = name.lastIndexOf('.');
  $('renameTitle').textContent = single ? 'Rename photo' : `Rename ${photos.length} photos`;
  $('singleRename').classList.toggle('hidden',!single); $('bulkRename').classList.toggle('hidden',single);
  $('renameStem').value = dot > 0 ? name.slice(0,dot) : name;
  $('renameExtension').textContent = dot > 0 ? '· ' + name.slice(dot) + ' stays the same' : '';
  $('renamePrefix').value = ''; $('renameStart').value = '1';
  invalidateRename(); hideContext();
  if ($('preview').open) $('preview').close();
  $('renameDialog').showModal();
  setTimeout(() => { const input = single ? $('renameStem') : $('renamePrefix'); input.focus(); input.select(); },0);
  controls();
}

function invalidateRename() {
  renamePlan = null; $('renameList').classList.add('hidden'); $('renameList').replaceChildren();
  $('renameNote').textContent = 'Preview the changes before saving.'; controls();
}

async function previewNames() {
  if (!renameContext) return;
  const context = renameContext;
  const options = context.keys.length === 1 ? {stem:$('renameStem').value.trim()}
    : {prefix:$('renamePrefix').value.trim(),start:Number($('renameStart').value)};
  await action(async () => {
    const response = await api('preview_rename',context.keys,context.revision,options);
    if (renameContext !== context || !$('renameDialog').open || response.revision !== state.revision) return;
    renamePlan = response;
    $('renameList').innerHTML = '<table class="rename-table"><thead><tr><th>Current name</th><th>New name</th></tr></thead><tbody>' + response.items.map(item => `<tr><td>${esc(item.old_name)}</td><td>${esc(item.new_name)}${item.changed ? '' : ' <small>unchanged</small>'}</td></tr>`).join('') + '</tbody></table>';
    $('renameList').classList.remove('hidden');
    $('renameNote').textContent = `${response.changed} ${response.changed === 1 ? 'copy' : 'copies'} will be renamed. Name conflicts are resolved in this preview.`;
  });
}

function openDescription(item,revision) {
  if (state.busy || revision !== state.revision) return;
  descriptionContext = {key:item.id,revision};
  $('descriptionPhoto').textContent = item.name;
  $('descriptionText').value = item.description?.text || '';
  $('descriptionDialog').showModal(); controls(); $('descriptionText').focus();
}

function findRelated(item,revision) {
  if (!item) return;
  hideContext();
  action(async () => {
    await api('similar_photos',item.id,revision);
    $('searchMode').value = 'semantic'; $('search').value = '';
    $('sort').value = 'relevance'; $('timelineToggle').setAttribute('aria-pressed','false');
    $('timelineToggle').classList.remove('active'); filterPeople.clear(); renderPeopleFilters();
    go('gallery');
  });
}

function openCover(item,revision) {
  if (!item || state.busy || revision !== state.revision) return;
  const albums = item.group ? [{key:'group:'+item.group,name:groupTitle(item.group)}]
    : [{key:'category:'+item.category,name:pretty(item.category)}];
  item.family.forEach(id => albums.push({key:'person:'+id,name:memberName(id)}));
  $('coverChoices').replaceChildren(...albums.map(album => {
    const button = navButton(album.name,null,false,() => {
      $('coverDialog').close(); action(() => api('cover',album.key,item.id,revision));
    },'▣'); button.dataset.write = ''; return button;
  }));
  hideContext(); $('coverDialog').showModal(); controls();
}

function openPeopleExport() {
  if (!state.family_members.length || state.busy) return;
  peopleExportContext = {revision:state.revision};
  $('exportPeopleChoices').replaceChildren(...state.family_members.map(member => {
    const label = document.createElement('label'); label.className = 'option';
    const input = document.createElement('input'); input.type='checkbox'; input.value=member.id; input.checked=true;
    input.onchange = controls; label.append(input,document.createTextNode(member.name + ' · ' + (state.family_counts[member.id] || 0) + ' photos')); return label;
  }));
  $('exportPeopleDialog').showModal(); controls();
}

async function renderActivity() {
  const token = ++activityToken;
  try {
    const response = await api('activity');
    if (token !== activityToken || response.revision !== state.revision || view !== 'activity') return;
    $('activityEmpty').classList.toggle('hidden',response.items.length > 0);
    $('activityList').replaceChildren(...response.items.map(item => {
      const row = document.createElement('article'); row.className = 'activity-row';
      const date = typeof item.created === 'number' ? new Date(item.created*1000) : new Date(item.created);
      row.innerHTML = `<span class="activity-icon">${item.undone ? '↶' : '✓'}</span><div style="flex:1"><b class="${item.undone ? 'undone' : ''}">${esc(item.label || pretty(item.kind || 'Library updated'))}</b><p class="muted">${esc(Number.isFinite(date.valueOf()) ? date.toLocaleString() : '')}${item.count ? ' · ' + Number(item.count).toLocaleString() + ' photos' : ''}</p></div>${item.undone ? '<small>Undone</small>' : ''}`;
      return row;
    })); controls();
  } catch (error) { if (token === activityToken) toast(error.message || String(error)); }
}

async function previewRestore() {
  await action(async () => {
    const response = await api('preview_restore');
    if (!response) return;
    restorePlan = response;
    const date = typeof response.created === 'number' ? new Date(response.created*1000) : new Date(response.created);
    $('restoreDate').textContent = 'Backup created ' + (Number.isFinite(date.valueOf()) ? date.toLocaleString() : 'on an unknown date');
    const labels = {family_members:'Saved people',family_references:'Face references',categories:'Album definitions',photo_descriptions:'Photo descriptions',favorites:'Favorites',outputs:'Tracked photos',photo_people:'People tags',activity:'Recent actions',album_covers:'Album covers'};
    $('restoreCounts').innerHTML = Object.entries(response.counts || {}).map(([key,count]) => `<span>${esc(labels[key] || pretty(key))}</span><b>${esc(typeof count === 'number' ? count.toLocaleString() : String(count))}</b>`).join('');
    $('restoreDialog').showModal();
  });
}

async function renderDiscoveries() {
  const token=++discoveryToken,revision=state.revision;
  const allGroups=Object.entries(state.groups).filter(([,count])=>count>0),pages=Math.max(1,Math.ceil(allGroups.length/DISCOVERY_PAGE_SIZE));
  discoveryPageIndex=Math.max(1,Math.min(discoveryPageIndex,pages));
  const groups=allGroups.slice((discoveryPageIndex-1)*DISCOVERY_PAGE_SIZE,discoveryPageIndex*DISCOVERY_PAGE_SIZE);
  $('discoveryEmpty').classList.toggle('hidden',allGroups.length>0);$('discoveryPaging').classList.toggle('hidden',pages<=1);
  $('discoveryPageLabel').textContent=`${discoveryPageIndex} / ${pages}`;$('discoveryPrev').disabled=discoveryPageIndex===1;$('discoveryNext').disabled=discoveryPageIndex===pages;
  const previews=[];
  $('discoveryCards').replaceChildren(...groups.map(([id,count])=>{
    const hints=usefulSuggestions(id),top=hints[0],promotable=/^cluster_\d+$/.test(id),faces=state.people_hints?.[id]||{};
    const faceNote=faces.checked?`${Number(faces.checked)} of ${Number(faces.total||count)} photos checked · faces found in ${Number(faces.photos_with_faces||0)}. Review who appears before creating a person.`:'Faces have not been checked in this group yet.';
    const card=document.createElement('article');card.className='panel discovery-card';
    card.innerHTML=`<div class="discovery-cover"></div><div class="row"><div><h2>${esc(groupTitle(id))}</h2><small>${count} photos · ${faces.kind==='people'?'people to review':top?'suggested album':'ready to explore'}</small></div></div><div class="suggestions">${hints.length?hints.slice(0,3).map(hint=>`<div><span>${esc(pretty(hint.name))}</span><span class="evidence ${esc(hint.level)}">${hint.level==='strong'?'Strong suggestion':'Possible'}</span></div>`).join(''):'<small>No clear name yet. Choose a name or analyze the photos.</small>'}</div><p class="face-note">${esc(faceNote)}</p><div class="row"><button class="review-discovery">Review photos</button>${promotable?'<button class="name-discovery" data-write>'+(top?'Name album…':'Create album…')+'</button>':''}<button class="people-discovery" data-write>People…</button>${!faces.checked||faces.checked<count?'<button class="check-discovery quiet" data-write>Check faces</button>':''}</div>`;
    card.querySelector('.review-discovery').onclick=()=>go('gallery','Others',id);
    if(promotable)card.querySelector('.name-discovery').onclick=()=>edit('promote',top?.name||'',top?.name||'',id);
    card.querySelector('.people-discovery').onclick=()=>openDiscoveryPeople(id);
    const check=card.querySelector('.check-discovery');if(check)check.onclick=()=>action(()=>api('analyze_people',id,revision));
    for(const key of state.group_previews[id]||[]){const holder=document.createElement('div');holder.className='discovery-thumb';card.querySelector('.discovery-cover').append(holder);previews.push({holder,key});}
    return card;
  }));controls();let cursor=0;
  await Promise.all(Array.from({length:Math.min(4,previews.length)},async()=>{while(cursor<previews.length&&token===discoveryToken){const {holder,key}=previews[cursor++];let image=null;try{image=await api('image',key,revision,false);}catch(_){}if(token!==discoveryToken||revision!==state.revision||!holder.isConnected)return;if(image){const img=document.createElement('img');img.src=image.src;img.alt='Group preview';holder.append(img);}}}));
}

    function renderFamily() {
      if (!state) return;
      const revision = state.revision;
      $('familyEmpty').classList.toggle('hidden', !!state.family_members.length);
      $('familyCards').replaceChildren(...state.family_members.map(member => {
        const card = document.createElement('div');
        card.className = 'panel';
        const avatar = member.preview ? `<img class="member-face" src="${esc(member.preview)}" alt="Reference face">` : '<div class="member-face">♡</div>';
        card.innerHTML = `<div class="row">${avatar}<div style="min-width:0;flex:1"><div class="member-name">${esc(member.name)}</div><small>${state.family_counts[member.id] || 0} photos</small></div></div><div class="member-status ${member.active ? '' : 'inactive'}">${member.references} references · ${member.active ? 'Ready' : 'Needs at least 2 to recognize'}</div><div class="row"><button>View photos</button><button data-write>Manage references</button><button class="export-person" data-write>Export…</button></div>`;
        const [album, manage] = card.querySelectorAll('button');
        album.onclick = () => go('gallery', 'family:' + member.id);
        manage.onclick = () => openProfile(member.id);
        card.querySelector('.export-person').onclick = () => action(() => api('export','people',[member.id],revision));
        return card;
      }));
      controls();
    }

    async function openEnrollment(memberId = null, deferred = false) {
      if (state?.busy) return;
      enrollmentTarget = memberId;
      enrollmentData = null;
      referenceChoices.clear();
      lastEnrollmentSignature = '';
      $('familyName').value = memberId === null ? '' : memberName(memberId);
      $('familyName').readOnly = memberId !== null;
      $('enrollmentTitle').textContent = memberId === null ? 'Add a person' : 'Add reference photos';
      $('saveFamily').textContent = memberId === null ? 'Save person' : 'Add selected references';
      $('referenceCandidates').replaceChildren();
      $('referenceSelection').textContent = 'No faces selected';
      $('enrollmentStatus').classList.add('hidden');
      if ($('familyProfile').open) $('familyProfile').close();
      if (!$('familyEnrollment').open) $('familyEnrollment').showModal();
      controls();
      if(!deferred) await loadEnrollment();
    }

    async function loadEnrollment() {
      const token = ++enrollmentToken;
      try {
        const response = await api('enrollment');
        if (token !== enrollmentToken || !$('familyEnrollment').open || response.member_id !== enrollmentTarget) return;
        if (enrollmentData?.generation !== response.generation) referenceChoices.clear();
        enrollmentData = response;
        renderEnrollment();
      } catch (error) { if (token === enrollmentToken) toast(error.message || String(error)); }
    }

    function renderEnrollment() {
      const response = enrollmentData;
      if (!response) return;
      $('referenceCandidates').replaceChildren(...response.files.map(file => {
        const row = document.createElement('div');
        row.className = 'reference-row';
        const title = document.createElement('b'); title.textContent = file.name; row.append(title);
        if (file.error) { const text = document.createElement('p'); text.className = 'muted'; text.textContent = file.error; row.append(text); }
        const faces = document.createElement('div'); faces.className = 'faces';
        for (const face of file.faces) {
          const button = document.createElement('button');
          const checked = referenceChoices.get(file.id) === face.id;
          button.className = 'face-choice' + (checked ? ' selected' : '');
          button.dataset.write = '';
          button.setAttribute('aria-pressed', String(checked));
          button.innerHTML = `${face.thumbnail ? `<img src="${esc(face.thumbnail)}" alt="Detected face ${face.index + 1}">` : '<span>Face preview</span>'}<small>${checked ? '✓ Selected' : 'Face ' + (face.index + 1)}</small>`;
          if (face.warning) button.title = face.warning;
          button.onclick = () => {
            if (referenceChoices.get(file.id) === face.id) referenceChoices.delete(file.id);
            else referenceChoices.set(file.id, face.id);
            renderEnrollment();
          };
          faces.append(button);
        }
        row.append(faces); return row;
      }));
      $('referenceSelection').textContent = `${referenceChoices.size} reference face${referenceChoices.size === 1 ? '' : 's'} selected`;
      const text = response.error || (!response.ready && response.generation ? 'Preparing reference photos…' : response.files.length ? 'Choose this person’s face in each useful photo. You can leave unsuitable photos unselected.' : 'Choose reference photos to begin.');
      $('enrollmentStatus').textContent = text;
      $('enrollmentStatus').classList.remove('hidden');
      controls();
    }

    async function openProfile(memberId) {
      profileId = memberId;
      $('profileTitle').textContent = memberName(memberId);
      $('profileReferences').replaceChildren();
      if (!$('familyProfile').open) $('familyProfile').showModal();
      await loadProfile(memberId);
    }

    async function loadProfile(memberId) {
      const token = ++profileToken;
      try {
        const response = await api('family_details', memberId);
        if (token !== profileToken || profileId !== memberId || !$('familyProfile').open) return;
        const member = response.member;
        $('profileTitle').textContent = member.name;
        if (document.activeElement !== $('profileName')) $('profileName').value = member.name;
        $('profileStatus').textContent = `${member.references} / 24 references. ` + (member.active ? 'Ready. 7–9 varied photos are a good starting set.' : 'Inactive: add references to reach the 2-photo minimum.');
        $('profileStatus').classList.toggle('warning', !member.active);
        $('profileReferences').replaceChildren(...response.references.map(reference => {
          const card = document.createElement('div'); card.className = 'reference-card';
          card.innerHTML = `${reference.thumbnail ? `<img src="${esc(reference.thumbnail)}" alt="Saved reference face">` : '<p>No preview</p>'}<button data-write>Remove</button>`;
          card.querySelector('button').onclick = () => {
            if (!confirm('Remove this reference? Recognition pauses if fewer than 2 references remain.')) return;
            action(async () => { await api('remove_family_reference', memberId, reference.id); await loadProfile(memberId); });
          };
          return card;
        }));
        controls();
      } catch (error) { if (token === profileToken) toast(error.message || String(error)); }
    }



async function loadDuplicates() {
  if (!state || view !== 'duplicates') return;
  const token = ++duplicateToken;
  try {
    const response = await api('duplicate_groups',duplicatePage,reviewKind);
    if (token !== duplicateToken || view !== 'duplicates' || response.revision !== state.revision) return;
    duplicateResult = response; duplicatePage = response.page;
    $('duplicateCount').textContent = `${response.total} ${response.total === 1 ? 'group' : 'groups'} to review`;
    $('duplicatePageLabel').textContent = `${response.page} / ${response.pages}`;
    $('duplicatePrev').disabled = response.page === 1; $('duplicateNext').disabled = response.page === response.pages;
    $('duplicateEmpty').classList.toggle('hidden',response.groups.length > 0);
    const previews = [];
    $('duplicateCards').replaceChildren(...response.groups.map(duplicate => {
      const similar = duplicate.kind === 'similar';
      const card = document.createElement('article'); card.className = 'panel duplicate-card';
      const count = similar ? duplicate.members.length : duplicate.count;
      card.innerHTML = `<div class="row"><h2>${similar ? 'Possibly similar photos' : 'Identical photo copies'}</h2><div class="spacer"></div><span class="tag">${similar ? 'Review visually' : 'Exact match'}</span></div><p class="muted">${similar ? 'Choose the photo to keep. The larger version is preselected; compare the pictures before deciding.' : 'These files have the same image bytes. Keep one skips the pending extra copies.'}</p><div class="duplicate-pair"></div><small class="duplicate-note">${similar ? 'Keep one moves the other output copies aside; Undo can restore them.' : 'Your original source photos remain in place.'}${count > 2 ? ' “Keep both” keeps all '+count+' copies in this group.' : ''}</small><div class="duplicate-actions"><button data-write class="primary">Keep one</button><button data-write>Keep both</button></div>`;
      const entries = similar ? duplicate.members : [duplicate.existing,duplicate.incoming[0]].filter(Boolean);
      let keepId = duplicate.recommended_id || null;
      for (let index = 0; index < entries.length; index++) {
        const entry = entries[index];
        const side = document.createElement('div'); side.className = 'duplicate-option';
        const holder = document.createElement('div'); holder.className = 'thumb'; holder.textContent = 'Loading…';
        holder.onclick = () => openDuplicatePreview(duplicate,entry,response.revision);
        side.append(holder);
        if (similar) {
          const label = document.createElement('label'); label.className = 'choice-row';
          const radio = document.createElement('input'); radio.type = 'radio'; radio.name = 'keep-'+duplicate.id;
          radio.value = entry.id; radio.checked = entry.id === keepId; radio.dataset.write = '';
          radio.onchange = () => keepId = entry.id;
          label.append(radio,document.createTextNode(entry.id === duplicate.recommended_id ? 'Recommended · larger version' : 'Keep this version'));
          side.append(label);
          const dimensions = document.createElement('small'); dimensions.textContent = `${entry.width || '?'} × ${entry.height || '?'} · ${bytes(entry.size || 0)}`; side.append(dimensions);
        } else {
          const label = document.createElement('small'); label.textContent = index === 0 ? 'Existing library copy' : 'Additional source copy'; side.append(label);
        }
        const name = document.createElement('p'); name.textContent = entry.name; side.append(name);
        card.querySelector('.duplicate-pair').append(side);
        previews.push({holder,duplicate,entry});
      }
      const [one,both] = card.querySelectorAll('.duplicate-actions button');
      const decide = choice => action(() => api('resolve_duplicate',duplicate.id,choice,response.revision,keepId,duplicate.kind));
      one.onclick = () => decide('one'); both.onclick = () => decide('both');
      return card;
    }));
    controls();
    let cursor = 0;
    await Promise.all(Array.from({length:Math.min(4,previews.length)},async () => {
      while (cursor < previews.length && token === duplicateToken) {
        const {holder,duplicate,entry} = previews[cursor++];
        let image = null;
        try { image = await api('duplicate_image',duplicate.id,entry.id,response.revision,false,duplicate.kind); } catch (_) {}
        if (token !== duplicateToken || response.revision !== state.revision || !holder.isConnected) return;
        holder.replaceChildren();
        if (image) { const img = document.createElement('img'); img.src = image.src; img.alt = entry.name; holder.append(img); }
        else holder.textContent = 'Preview unavailable or file changed';
      }
    }));
  } catch (error) { if (token === duplicateToken) toast(error.message || String(error)); }
}

async function openDuplicatePreview(duplicate,entry,revision) {
  const token = ++previewToken;
  previewContext = 'duplicate'; previewItem = null;
  $('previewName').textContent = entry.name;
  $('previewImage').removeAttribute('src'); $('previewStatus').textContent = 'Loading…';
  ['previewFavorite','previewPeople','previewReference','previewPrev','previewNext'].forEach(id => $(id).classList.add('hidden'));
  resetZoom();
  if (!$('preview').open) $('preview').showModal();
  let image = null;
  try { image = await api('duplicate_image',duplicate.id,entry.id,revision,true,duplicate.kind); } catch (_) {}
  if (token !== previewToken || revision !== state?.revision || !$('preview').open) return;
  $('previewStatus').textContent = image ? '' : 'Preview unavailable or file changed.';
  if (image) $('previewImage').src = image.src;
}

function showClusterSettings() {
  go('settings'); $('advancedSettings').open = true;
  $('clusterMode').scrollIntoView({block:'center',behavior:'smooth'});
}

function openImport() {
  if (state?.busy || commandBusy) return;
  if (!outputDirty) $('output').value = state?.output || '';
  $('importDialog').showModal(); controls();
}

async function applyOutput() {
  if (outputDirty || $('output').value !== state.output) {
    await api('set_output',$('output').value); outputDirty = false;
  }
}

async function runSearch() {
  if ($('searchMode').value === 'filename') { page = 1; return loadGallery(); }
  const query = $('search').value.trim();
  await action(async () => {
    await api('search',query,[],true,false);
    $('sort').value = query ? 'relevance' : 'date_desc';
    $('timelineToggle').setAttribute('aria-pressed','false'); $('timelineToggle').classList.remove('active');
    go('gallery',category,group);
  });
}

// Navigation and import. Advanced controls are only in Settings.
$('start').onclick = $('emptyImport').onclick = openImport;
$('importClose').onclick = () => $('importDialog').close();
$('source').onclick = () => action(() => api('choose','source'));
$('files').onclick = () => action(() => api('choose','files'));
$('outputPick').onclick = () => action(async () => { await api('choose','output'); outputDirty = false; });
$('output').oninput = () => outputDirty = true;
$('settingsOutput').onclick = openImport;
$('importAdvanced').onclick = () => { $('importDialog').close(); go('settings'); $('advancedSettings').open = true; };
$('organizeConfirm').onclick = () => action(async () => {
  await applyOutput();
  const settings = scanSettings(); await api('preferences',{advanced_settings:settings});
  await api('scan',settings); $('importDialog').close(); go('gallery');
});
$('cancel').onclick = $('cancelReferences').onclick = () => api('cancel').catch(error => toast(error.message));
$('retryFailed').onclick = () => action(() => api('retry_failed',scanSettings()));
$('resumeScan').onclick = () => action(() => api('scan',scanSettings()));
$('showReport').onclick = () => $('reportDialog').showModal();
$('reportClose').onclick = () => $('reportDialog').close();
$('settingsNav').onclick = () => go('settings');
$('managePeople').onclick = () => go('family');
$('manageAlbums').onclick = () => go('categories');
$('albumsNav').onclick = () => go('categories');
$('addCat').onclick = $('newAlbum').onclick = () => edit('category');
$('saveAdvanced').onclick = () => action(async () => { await api('preferences',{advanced_settings:scanSettings()}); toast('Preferences saved.'); });
$('themeChoice').onchange = () => { document.body.classList.toggle('dark',$('themeChoice').value === 'dark'); savePreference({theme:$('themeChoice').value}); };
['threshold','faceThreshold','clusterDistance','semanticWeight','clusterMode'].forEach(id => $(id).addEventListener('input',updateSettingLabels));

// Search, view controls, and selection.
$('runSearch').onclick = runSearch;
$('search').onkeydown = event => { if (event.key === 'Enter') runSearch(); };
$('search').oninput = () => { if ($('searchMode').value === 'filename') { page = 1; loadGallery(); } $('clearSearch').classList.toggle('hidden',!$('search').value && !state?.search); };
$('searchMode').onchange = () => { $('search').placeholder = $('searchMode').value === 'semantic' ? 'Describe a photo… mountains, birthday, red car' : 'Find by filename…'; page = 1; loadGallery(); };
$('clearSearch').onclick = () => { $('search').value = ''; action(async () => { await api('search',''); $('sort').value = 'date_desc'; }); };
$('sort').onchange = () => { page = 1; loadGallery(); savePreference({sort:$('sort').value}); };
$('size').onchange = () => { document.documentElement.style.setProperty('--tile',$('size').value+'px'); savePreference({density:Number($('size').value)}); };
$('filtersToggle').onclick = () => $('peopleFilterRow').classList.toggle('hidden');
$('peopleMatch').onchange = () => { page = 1; loadGallery(); };
$('clearPeopleFilters').onclick = () => { filterPeople.clear(); renderPeopleFilters(); page = 1; loadGallery(); };
$('timelineToggle').onclick = () => {
  const value = $('timelineToggle').getAttribute('aria-pressed') !== 'true';
  $('timelineToggle').setAttribute('aria-pressed',String(value)); $('timelineToggle').classList.toggle('active',value);
  if (value) $('sort').value = 'date_desc';
  page = 1; loadGallery(); savePreference({timeline:value,sort:$('sort').value});
};
$('inspectorToggle').onclick = () => setInspector(!document.querySelector('.shell').classList.contains('inspector-open'));
$('closeInspector').onclick = () => setInspector(false);
$('refresh').onclick = () => action(() => api('refresh_library'));
$('prev').onclick = () => { page--; loadGallery(); };
$('next').onclick = () => { page++; loadGallery(); };
$('selectAll').onclick = () => { selected = new Set(result?.items.map(item => item.id) || []); updateSelection(); };
$('clear').onclick = () => { selected.clear(); updateSelection(); };
$('favoriteSelected').onclick = favoriteSelection;
$('move').onclick = openMovePicker;
$('editPeople').onclick = () => { if (result) openPeopleEditor([...selected],result.revision); };
$('renameSelected').onclick = () => openRename();
$('describeSelected').onclick = () => { if (result && selected.size) action(() => api('describe',[...selected],result.revision)); };
$('exportSelected').onclick = () => { if (result && selected.size) action(() => api('export','photos',[...selected],result.revision)); };
$('pickerSearch').oninput = pickerList;
$('pickerClose').onclick = () => $('picker').close();
$('peopleEditorClose').onclick = () => $('peopleEditor').close();
$('savePeople').onclick = () => action(async () => {
  const ids = [...$('peopleEditorList').querySelectorAll('input:checked')].map(input => input.value);
  await api('people',peopleContext.keys,peopleContext.revision,ids); $('peopleEditor').close();
});
$('referenceMemberClose').onclick = () => $('referenceMemberPicker').close();
$('undo').onclick = () => action(() => api('undo'));
$('activityUndo').onclick = () => action(() => api('undo'));

// Output-copy names are always previewed before being changed.
['renameStem','renamePrefix','renameStart'].forEach(id => $(id).oninput = invalidateRename);
$('previewRename').onclick = previewNames;
$('renameClose').onclick = () => $('renameDialog').close();
$('renameDialog').addEventListener('close',() => { renamePlan = null; renameContext = null; });
$('applyRename').onclick = () => action(async () => {
  if (!renamePlan) return;
  await api('rename',renamePlan.token,renamePlan.revision); $('renameDialog').close();
});
$('descriptionClose').onclick = () => $('descriptionDialog').close();
$('descriptionText').oninput = controls;
$('saveDescription').onclick = () => action(async () => {
  await api('edit_description',descriptionContext.key,descriptionContext.revision,$('descriptionText').value);
  $('descriptionDialog').close();
});
$('resetDescription').onclick = () => action(async () => {
  await api('edit_description',descriptionContext.key,descriptionContext.revision,''); $('descriptionDialog').close();
});
$('coverClose').onclick = () => $('coverDialog').close();
$('exportPeopleClose').onclick = () => $('exportPeopleDialog').close();
$('exportPeople').onclick = openPeopleExport;
$('exportPeopleConfirm').onclick = () => action(async () => {
  const ids = [...$('exportPeopleChoices').querySelectorAll('input:checked')].map(input => input.value);
  const revision = peopleExportContext.revision;
  $('exportPeopleDialog').close(); await api('export','people',ids,revision);
});
$('backupLibrary').onclick = () => action(() => api('backup'));
$('restoreLibrary').onclick = previewRestore;
$('restoreClose').onclick = () => $('restoreDialog').close();
$('restoreDialog').addEventListener('close',() => restorePlan = null);
$('restoreConfirm').onclick = () => action(async () => {
  if (!restorePlan) return;
  await api('restore',restorePlan.token); $('restoreDialog').close();
});

// Albums, discovery suggestions, and regrouping.
$('promote').onclick = () => {
  const hint = usefulSuggestions(group)[0];
  const name = hint && ['strong','possible'].includes(hint.level) ? hint.name : '';
  edit('promote',name,name);
};
$('editClose').onclick = () => $('edit').close();
$('editSave').onclick = () => action(async () => {
  if (editMode === 'promote') await api('promote',editGroup,$('editName').value,$('editDesc').value);
  else await api('preview_category',editOriginal?'edit':'create',$('editName').value,{description:$('editDesc').value},editRevision);
  $('edit').close();
});
$('refreshSuggestions').onclick = () => action(() => api('refresh_suggestions'));
$('analyzeDiscoveries').onclick = () => action(() => api('analyze_discoveries'));
$('discoveryPrev').onclick = () => { discoveryPageIndex--; renderDiscoveries(); };
$('discoveryNext').onclick = () => { discoveryPageIndex++; renderDiscoveries(); };
$('galleryRecluster').onclick = showClusterSettings;
$('recluster').onclick = () => {
  if (!confirm('Regroup photos in Discoveries using these settings? Named albums and source photos will stay in place.')) return;
  action(() => api('recluster',{clustering:clusterSettings(),device:$('device').value,batch:Number($('batch').value)}));
};
$('merge').onclick = () => {
  const source = group, revision = state.revision;
  const targets = Object.keys(state.groups).filter(id => /^cluster_\d+$/.test(id) && id !== source);
  $('mergeList').replaceChildren(...targets.map(id => {
    const button = navButton(groupTitle(id),state.groups[id],false,() => {
      $('mergeDialog').close(); action(() => api('merge',source,id,revision));
    },'✦');
    button.dataset.write = ''; return button;
  }));
  if (!targets.length) $('mergeList').innerHTML = '<p>No other discovered groups are available.</p>';
  $('mergeDialog').showModal(); controls();
};
$('mergeClose').onclick = () => $('mergeDialog').close();

// The face picker always requires an explicit selection and confirmation.
$('addFamily').onclick = $('addFamilySidebar').onclick = () => openEnrollment();
$('enrollmentClose').onclick = () => { enrollmentToken++; $('familyEnrollment').close(); };
$('familyEnrollment').addEventListener('cancel',event => { if (state?.busy && state.job === 'family-references') event.preventDefault(); });
$('familyName').oninput = controls;
$('chooseReferences').onclick = () => action(async () => { await api('choose_family_references',enrollmentTarget); await loadEnrollment(); });
$('saveFamily').onclick = () => action(async () => {
  await api('save_family',$('familyName').value,[...referenceChoices.values()],enrollmentData.generation,enrollmentTarget);
  $('familyEnrollment').close(); go('family');
});
$('familyRecheck').onclick = () => action(() => api('recheck_family',Number($('faceThreshold').value)));
$('profileClose').onclick = () => { profileToken++; $('familyProfile').close(); };
$('profileAddReferences').onclick = () => openEnrollment(profileId);
$('profileAlbum').onclick = () => { $('familyProfile').close(); go('gallery','family:'+profileId); };
$('renameFamily').onclick = () => action(async () => { await api('family_change','rename',profileId,$('profileName').value); await loadProfile(profileId); });
$('deleteFamily').onclick = () => {
  const id = profileId;
  if (!confirm('Remove '+memberName(id)+' and their saved references? Photograph files will remain in place.')) return;
  action(async () => { await api('family_change','remove',id,''); $('familyProfile').close(); });
};

// Duplicate review. The only decisions are Keep one and Keep both.
$('findSimilar').onclick = () => action(() => api('find_similar'));
$('duplicatePrev').onclick = () => { duplicatePage--; loadDuplicates(); };
$('duplicateNext').onclick = () => { duplicatePage++; loadDuplicates(); };
document.querySelectorAll('[data-review]').forEach(button => button.onclick = () => {
  reviewKind = button.dataset.review; duplicatePage = 1;
  document.querySelectorAll('[data-review]').forEach(item => item.classList.toggle('active',item === button));
  loadDuplicates();
});

// Full-window viewer with bounded zoom and pointer panning.
$('previewClose').onclick = () => $('preview').close();
$('preview').addEventListener('close',() => { previewToken++; pointerStart = null; });
$('previewPrev').onclick = () => stepPreview(-1);
$('previewNext').onclick = () => stepPreview(1);
$('zoomIn').onclick = () => changeZoom(1.3);
$('zoomOut').onclick = () => changeZoom(1/1.3);
$('fitImage').onclick = resetZoom;
$('viewerStage').addEventListener('wheel',event => { event.preventDefault(); changeZoom(event.deltaY < 0 ? 1.15 : 1/1.15); },{passive:false});
$('viewerStage').addEventListener('pointerdown',event => {
  if (viewerZoom <= 1) return;
  pointerStart = {x:event.clientX,y:event.clientY,panX,panY,id:event.pointerId};
  $('viewerStage').setPointerCapture(event.pointerId);
});
$('viewerStage').addEventListener('pointermove',event => {
  if (!pointerStart || event.pointerId !== pointerStart.id) return;
  const bound = Math.max($('viewerStage').clientWidth,$('viewerStage').clientHeight)*viewerZoom/2;
  panX = Math.max(-bound,Math.min(bound,pointerStart.panX+event.clientX-pointerStart.x));
  panY = Math.max(-bound,Math.min(bound,pointerStart.panY+event.clientY-pointerStart.y)); applyZoom();
});
['pointerup','pointercancel'].forEach(name => $('viewerStage').addEventListener(name,() => pointerStart = null));
$('previewFavorite').onclick = () => { if (previewItem) action(() => api('favorite',[previewItem.id],previewRevision,!previewItem.favorite)); };
$('previewPeople').onclick = () => { if (previewItem) openPeopleEditor([previewItem.id],previewRevision); };
$('previewReference').onclick = () => chooseReferenceMember(previewItem,previewRevision);
$('contextOpen').onclick = () => { hideContext(); if (activeItem) openPreview(activeItem); };
$('contextSimilar').onclick = () => { if (result) findRelated(activeItem,result.revision); };
$('contextRename').onclick = () => { hideContext(); openRename(); };
$('contextCover').onclick = () => { if (result) openCover(activeItem,result.revision); };
$('contextDescribe').onclick = () => { hideContext(); if (result) action(() => api('describe',[...selected],result.revision)); };
$('contextExport').onclick = () => { hideContext(); if (result) action(() => api('export','photos',[...selected],result.revision)); };
$('contextFavorite').onclick = () => { hideContext(); favoriteSelection(); };
$('contextMove').onclick = () => { hideContext(); openMovePicker(); };
$('contextPeople').onclick = () => { hideContext(); if (result) openPeopleEditor([...selected],result.revision); };
$('contextReference').onclick = () => { hideContext(); if (result) chooseReferenceMember(activeItem,result.revision); };
document.addEventListener('click',event => { if (!event.target.closest('#contextMenu,#albumMenu,.manage-album')) hideContext(); });
document.addEventListener('keydown',event => {
  if(event.key==='F11') {event.preventDefault();api('fullscreen').catch(error=>toast(error.message||String(error)));return;}
  if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='b'&&!document.querySelector('dialog[open]')){event.preventDefault();toggleSidebar();return;}
  if((event.ctrlKey||event.metaKey)&&event.shiftKey&&event.key.toLowerCase()==='f'&&!document.querySelector('dialog[open]')){event.preventDefault();toggleFocus();return;}
  if ($('preview').open) {
    if (event.key === 'ArrowLeft') { event.preventDefault(); stepPreview(-1); }
    if (event.key === 'ArrowRight') { event.preventDefault(); stepPreview(1); }
    if (event.key === '+' || event.key === '=') changeZoom(1.3);
    if (event.key === '-') changeZoom(1/1.3);
    return;
  }
  if (event.key === 'Escape') hideContext();
  if (event.target.closest('input,textarea,select') || document.querySelector('dialog[open]')) return;
  if (event.key === 'F2' && view === 'gallery' && selected.size) { event.preventDefault(); openRename(); }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a' && view === 'gallery') {
    event.preventDefault(); selected = new Set(result?.items.map(item => item.id) || []); updateSelection();
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') { event.preventDefault(); if (!state?.busy && state?.undo?.available) action(() => api('undo')); }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f') { event.preventDefault(); $('search').focus(); }
});

$('categoryCancel').onclick=()=>$('categoryDialog').close();
$('categoryDisposition').onchange=()=>{$('categoryTargetField').classList.toggle('hidden',$('categoryDisposition').value!=='category');};
$('categoryPreview').onclick=()=>action(async()=>{const ctx=categoryContext;if(!ctx)return;const options={};if(ctx.operation==='rename')options.new_name=$('categoryNewName').value.trim();if(ctx.operation==='merge')options.target=$('categoryTarget').value;if(ctx.operation==='delete'){options.disposition=$('categoryDisposition').value;if(options.disposition==='category')options.target=$('categoryTarget').value;}await api('preview_category',ctx.operation,ctx.name,options,ctx.revision);$('categoryDialog').close();});
$('operationClose').onclick=()=>$('operationDialog').close();
$('operationDialog').addEventListener('close',()=>operationPlan=null);
$('operationApply').onclick=()=>action(async()=>{const plan=operationPlan;if(!plan)return;await api('apply_operation',plan.token,plan.revision);$('operationDialog').close();});
$('hideEmptyAlbums').onchange=()=>action(()=>api('category_preferences',state.revision,null,null,$('hideEmptyAlbums').checked));
$('keepEmptyAlbums').onclick=()=>action(async()=>{await api('preferences',{categories_onboarded:true});$('starterAlbums').classList.add('hidden');});
$('addStarterAlbums').onclick=()=>action(()=>api('preview_category','reset_defaults','',{},state.revision));
$('restoreDefaults').onclick=()=>action(()=>api('preview_category','reset_defaults','',{},state.revision));
$('prepareModels').onclick=()=>action(()=>api('offline','prepare'));
$('verifyModels').onclick=()=>action(()=>api('offline','verify'));
$('strictOffline').onchange=()=>action(()=>api('offline','mode',$('strictOffline').checked));
$('importLegacy').onclick=()=>action(()=>api('preview_library_change','legacy',state.revision));
$('relocateLibrary').onclick=()=>{if(confirm('First move or copy your entire organized photo folder to its new location. SmartSort will verify its managed photos before updating paths. Choose that new folder now?'))action(()=>api('preview_library_change','relocate',state.revision));};
$('groupPeople').onclick=()=>openDiscoveryPeople(group);
$('discoveryPeopleClose').onclick=()=>$('discoveryPeopleDialog').close();
$('discoveryPeopleDialog').addEventListener('close',()=>{discoveryPhotoToken++;});
$('discoveryPeopleMode').onchange=()=>{discoveryPeopleSelection.clear();$('discoveryConfirmPerson').checked=false;updateDiscoveryControls();loadDiscoveryPhotos();};
$('discoveryPerson').onchange=()=>{$('discoveryConfirmPerson').checked=false;updateDiscoveryControls();};
$('discoveryConfirmPerson').onchange=()=>updateDiscoveryControls();
$('discoverySelectPage').onclick=()=>{const limit=$('discoveryPeopleMode').value==='tag'?5000:24;for(const item of discoveryPhotoResult?.items||[]){if(discoveryPeopleSelection.size>=limit)break;discoveryPeopleSelection.add(item.id);}renderDiscoveryPhotoChecks();};
$('discoveryClear').onclick=()=>{discoveryPeopleSelection.clear();renderDiscoveryPhotoChecks();};
$('discoveryPhotosPrev').onclick=()=>{discoveryPeopleContext.page--;loadDiscoveryPhotos();};
$('discoveryPhotosNext').onclick=()=>{discoveryPeopleContext.page++;loadDiscoveryPhotos();};
$('discoveryPeopleContinue').onclick=()=>action(async()=>{const ctx=discoveryPeopleContext,keys=[...discoveryPeopleSelection],mode=$('discoveryPeopleMode').value,member=mode==='new'?null:$('discoveryPerson').value;if(!ctx||!keys.length||ctx.revision!==state.revision)return;if(mode==='tag'){if(!$('discoveryConfirmPerson').checked)return;await api('add_discovery_person',ctx.group,keys,ctx.revision,member);$('discoveryPeopleDialog').close();}else{$('discoveryPeopleDialog').close();await openEnrollment(member,true);await api('references_from_discovery',ctx.group,keys,ctx.revision,member);await loadEnrollment();}});

$('sidebarToggle').onclick=toggleSidebar;
$('focusToggle').onclick=$('settingsFocus').onclick=toggleFocus;
$('fullscreenToggle').onclick=()=>api('fullscreen').catch(error=>toast(error.message||String(error)));
$('resetLayout').onclick=()=>{sidebarWidth=228;inspectorWidth=280;applyLayout(true);};
document.querySelectorAll('[data-sidebar-mode]').forEach(button=>button.onclick=()=>{sidebarMode=button.dataset.sidebarMode;if(sidebarMode!=='hidden')lastSidebarMode=sidebarMode;focusMode=false;applyLayout(true);});
document.querySelectorAll('[data-section]').forEach(button=>button.onclick=()=>{collapsedSections[button.dataset.section]=!collapsedSections[button.dataset.section];applyLayout(true);});
setupResize('sidebarResize','sidebar');setupResize('inspectorResize','inspector');
window.addEventListener('pywebviewready',() => { poll(); setInterval(poll,600); });

  </script>
</body>
</html>
'''


def main():
    bridge = None
    try:
        import webview
        bridge = Bridge()
        window = webview.create_window(f"SmartSort {VERSION}", html=HTML, width=1440, height=940, min_size=(850, 650))
        bridge._window = window
        # Do not pass js_api=bridge: its engine and filesystem helpers are private.
        window.expose(
            bridge.state, bridge.choose, bridge.set_output, bridge.scan, bridge.cancel,
            bridge.gallery, bridge.image, bridge.move, bridge.promote,
            bridge.preview_category, bridge.apply_operation, bridge.category_preferences,
            bridge.refresh_library, bridge.recluster, bridge.merge,
            bridge.choose_family_references, bridge.enrollment, bridge.save_family,
            bridge.family_details, bridge.family_change, bridge.remove_family_reference,
            bridge.recheck_family, bridge.duplicate_groups, bridge.duplicate_image,
            bridge.resolve_duplicate, bridge.preferences, bridge.search, bridge.favorite,
            bridge.people, bridge.undo, bridge.find_similar, bridge.refresh_suggestions,
            bridge.reference_from_photo, bridge.retry_failed,
            bridge.describe, bridge.analyze_discoveries, bridge.edit_description, bridge.similar_photos,
            bridge.preview_rename, bridge.rename, bridge.cover, bridge.export, bridge.activity,
            bridge.backup, bridge.preview_restore, bridge.restore, bridge.fullscreen,
            bridge.discovery_photos, bridge.references_from_discovery, bridge.add_discovery_person,
            bridge.analyze_people, bridge.offline, bridge.preview_library_change,
        )

        def closing():
            with bridge.lock:
                bridge._closing = True
                bridge.cancel_event.set()
            return True

        window.events.closing += closing
        renderer_storage = bridge.engine.data_dir / "webview"
        renderer_storage.mkdir(parents=True, exist_ok=True)
        webview.start(gui="edgechromium" if os.name == "nt" else None, debug=False,
                      storage_path=str(renderer_storage))
        return 0
    except Exception as exc:
        message = f"SmartSort could not start:\n{exc}\n\nRun app.py from your prepared virtual environment with engine.py beside it."
        logging.exception("SmartSort startup failed")
        print(message)
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, message, "SmartSort startup error", 0x10)
            except Exception:
                pass
        return 1
    finally:
        if bridge is not None:
            bridge.cancel_event.set()
            if bridge.worker is not None and bridge.worker.is_alive():
                bridge.worker.join()
            bridge.engine.close()


if __name__ == "__main__":
    raise SystemExit(main())
