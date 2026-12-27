"""Explicit reviewed engine installation, durable publication and safe recovery."""

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
import hashlib
from io import BytesIO
import os
from pathlib import Path
import shutil
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from amika.avatar.snapshot import _read_pin
from .engine_archive import EngineArchiveExtractor, AdmittedExtractor
from .engine_bge_launch import launch_verified_bge
from .engine_bootstrap import BootstrapOwners, verify_environment
from .engine_download import EngineDownloader, EngineProgress
from .engine_environment import EnvironmentInput, derive_environment_recipe, materialize_environment
from .engine_manifest import BGE_SERVICE_RESOURCE
from .engine_plan import (admit_plan, build_engine_plan, local_model_components, validate_engine_plan,
                          plan_from_wire, plan_to_wire)
from .engine_process import EngineProcessError, OwnedEngineProcess
from .engine_resources import read_bundled_component
from .engine_store import (CHUNK_BYTES, EngineInstallError, file_record, guard,
    open_write, read_json, safe_relative, scan_tree, validate_tree_record,
    pin_mutable as _pin_cache, delete_owned, json_bytes, json_exists)


def component_source(component):
    return {"sha256": component.sha256, "size_bytes": component.size_bytes,
            "destination": component.destination, "url": component.url}


def archive_kind(component):
    if component.bundled:
        return None
    suffix = Path(urlsplit(component.url).path).suffix.lower()
    return suffix[1:] if suffix in (".zip", ".7z") else None


def raw_destination(component):
    if component.bundled:
        return safe_relative(component.destination)
    if component.kind == "extractor":
        name = unquote(Path(urlsplit(component.url).path).name)
        return safe_relative(component.destination + "/" + safe_relative(name))
    # Manifest model destinations name the file; runtime raw tools name a folder.
    if Path(component.destination).suffix:
        return safe_relative(component.destination)
    name = unquote(Path(urlsplit(component.url).path).name)
    return safe_relative(component.destination + "/" + safe_relative(name))


def _local_model_record(path, sizes, *, cancel, pins):
    if (not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
            or len(str(path)) > 4096 or os.name == "nt" and not (
                len(path.drive) == 2 and path.drive[0].isascii() and path.drive[0].isalpha()
                and path.drive[1] == ":")):
        raise EngineInstallError("unsafe_path")
    safe_relative("/".join(path.parts[1:]))
    pins.enter_context(_pin_cache(path.parent))
    stream = pins.enter_context(_read_pin(path, snapshot_file=True))
    if os.fstat(stream.fileno()).st_size not in sizes:
        raise EngineInstallError("local_model_mismatch")
    return file_record(path, cancel=cancel)


def review_local_models(plan, paths, *, cancel=None):
    """Match explicitly selected files by size and SHA256 in the review worker."""
    components = local_model_components(plan)
    if not components or not 0 < len(paths) <= 3:
        raise EngineInstallError("local_models_unavailable")
    sizes = {component.size_bytes for component in components}
    result = {}
    for path in map(Path, paths):
        guard(cancel)
        with ExitStack() as pins:
            record = _local_model_record(path, sizes, cancel=cancel, pins=pins)
        matches = [c.id for c in components if record == {
            "size_bytes": c.size_bytes, "sha256": c.sha256}]
        if len(matches) != 1 or matches[0] in result:
            raise EngineInstallError("local_model_mismatch")
        result[matches[0]] = path
    return result


def _directories(files, additional=()):
    result = set(additional)
    for name in files:
        parts = name.split("/")
        for index in range(1, len(parts)):
            result.add("/".join(parts[:index]))
    return sorted(result)


def _publish(source, target, expected, *, cancel=None):
    """Exclusive copy; retry appends only after proving every existing prefix byte."""
    guard(cancel)
    with _pin_cache(target.parent, create=True), ExitStack() as leases:
        if isinstance(source, bytes):
            if hashlib.sha256(source).hexdigest() != expected["sha256"]:
                raise EngineInstallError("source_changed")
            input_stream = leases.enter_context(BytesIO(source))
            size = len(source)
        else:
            leases.enter_context(_pin_cache(source.parent))
            input_stream = leases.enter_context(_read_pin(source, snapshot_file=True))
            size = os.fstat(input_stream.fileno()).st_size
        if size != expected["size_bytes"]:
            raise EngineInstallError("source_changed")
        with open_write(target, append=target.exists()) as output:
            offset = os.fstat(output.fileno()).st_size
            if offset > size:
                raise EngineInstallError("publication_conflict")
            if offset:
                output.seek(0)
                while chunk := output.read(CHUNK_BYTES):
                    guard(cancel)
                    if input_stream.read(len(chunk)) != chunk:
                        raise EngineInstallError("publication_conflict")
                output.seek(0, os.SEEK_END)
            while chunk := input_stream.read(CHUNK_BYTES):
                guard(cancel)
                output.write(chunk)
        if file_record(target, cancel=cancel) != expected:
            raise EngineInstallError("publication_changed")


def _disk_free(root):
    root = Path(root)
    while not root.exists():
        root = root.parent
    return shutil.disk_usage(root).free


def _bge_contract(plan):
    contract = plan.bootstrap_contract
    if (plan.engine != "bge" or contract is None or contract.model is None
            or contract.python.environment_strategy != "offline_embedded"
            or contract.service.host != "127.0.0.1"
            or not any(component.id == contract.service.component_id
                       and component.url == BGE_SERVICE_RESOURCE for component in plan.components)):
        raise EngineInstallError("invalid_bge_contract")
    return contract


class _BgeStageCleanup(BootstrapOwners):
    """Defer stage deletion to a retained verifier when startup is interrupted."""

    def close_after_error(self, error):
        owners = getattr(error, "retained_owners", ())
        process = next((owner for owner in owners if isinstance(owner, OwnedEngineProcess)), None)
        self.resources[:0] = [owner for owner in owners if owner is not process]
        if process is not None:
            try:
                process.retain_resource(self)
            except EngineProcessError:
                # The verifier finished its owned cleanup before the transfer.
                pass
            else:
                return
        if not self.retry_cleanup():
            raise EngineInstallError("cleanup_pending", retained_owners=(self,)) from None


class EngineInstaller:
    def __init__(self, store, downloader=None, extractor=None, *, disk_probe=None):
        self.store = store
        self.downloader = downloader or EngineDownloader(store)
        self.extractor = extractor or EngineArchiveExtractor(runner=store.archive_runner,
                                                             disk_probe=store.proof_disk_probe)
        self.disk_probe = disk_probe or _disk_free

    def inspect(self, plan, *, cancel=None):
        if plan.engine in ("bge", "comfyui"):
            validate_engine_plan(plan)
            with self.store.locked(cancel=cancel):
                if not plan.ready or not self._is_selected(plan):
                    return None
                return self.store._receipt(plan, cancel=cancel)
        return self.store.inspect(plan, cancel=cancel)

    def reviewed_cache(self, plan, *, cancel=None):
        """Hash existing downloads under the store lock. Never create a cache for review."""
        directory = self.store.path('downloads')
        if not directory.is_dir():
            return ()
        with self.store.locked(cancel=cancel), _pin_cache(directory):
            cached = []
            for component in plan.components:
                guard(cancel)
                if component.bundled or component.id in plan.local_model_ids:
                    continue
                path = self.store.path(f'downloads/{component.sha256}.blob')
                if not os.path.lexists(path) or path.lstat().st_size != component.size_bytes:
                    continue
                if file_record(path, cancel=cancel) == {
                        'size_bytes': component.size_bytes, 'sha256': component.sha256}:
                    cached.append(component.id)
            return tuple(sorted(cached))

    def install(self, plan, acceptance, *, download_consent=False, cancel=None,
                on_progress=None, local_models=None):
        if download_consent is not True:
            raise EngineInstallError("download_consent_required")
        # The worker uses the immutable reviewed snapshot, never GUI supplied URLs.
        acceptance = replace(acceptance, download=True)
        admit_plan(plan, acceptance)
        if local_models and not local_models.keys() <= set(plan.local_model_ids):
            raise EngineInstallError("local_model_mismatch")
        if plan.engine == "bge":
            _bge_contract(plan)
        free = self.disk_probe(self.store.data_root)
        if type(free) is not int or (not plan.local_model_ids and free < plan.required_bytes):
            raise EngineInstallError("insufficient_current_disk")
        progress = on_progress or (lambda _: None)
        with self.store.locked(cancel=cancel):
            guard(cancel)
            for component in plan.components:
                if component.id in plan.cached_component_ids:
                    progress(EngineProgress('verifying', component.id))
                    path = self.store.path(f'downloads/{component.sha256}.blob')
                    if not os.path.lexists(path) or file_record(path, cancel=cancel) != {
                            'size_bytes': component.size_bytes, 'sha256': component.sha256}:
                        raise EngineInstallError('cached_download_changed')
            published = {}
            if plan.local_model_ids:
                published = self._published_local_models(plan, cancel=cancel)
                free = self.disk_probe(self.store.data_root)
                if type(free) is not int or free + sum(published.values()) < plan.required_bytes:
                    raise EngineInstallError("insufficient_current_disk")
            existing = self._verify_receipt_and_select(plan, cancel=cancel, progress=progress)
            if existing is not None:
                return existing
            pending = self.store.path(f"pending-{plan.engine}.json")
            if json_exists(pending):
                try:
                    value = read_json(pending)
                except (EngineInstallError, ValueError):
                    if pending.exists():
                        raise
                    self.store.write_json(pending, {"schema_version": 1, "plan": plan_to_wire(plan)})
                    value = read_json(pending)
                if (not isinstance(value, dict) or set(value) != {"schema_version", "plan"}
                        or value["schema_version"] != 1
                        or plan_from_wire(value["plan"]) != plan):
                    raise EngineInstallError("pending_plan_changed")
            else:
                self.store.write_json(pending, {"schema_version": 1, "plan": plan_to_wire(plan)})
            if plan.local_model_ids:
                self._import_local_models(plan, local_models or {}, published, cancel=cancel, progress=progress)
            directory = self.store.plan_path(plan)
            with _pin_cache(directory, create=True):
                journal_path = directory / "journal.json"
                if json_exists(journal_path):
                    journal = self._journal(plan, journal_path)
                else:
                    journal = {"schema_version": 1, "plan": plan_to_wire(plan), "components": {}}
                    self.store.write_json(journal_path, journal)
            ordered = tuple(component for component in plan.components if component.kind == "extractor") \
                + tuple(component for component in plan.components if component.kind != "extractor")
            for component in ordered:
                guard(cancel)
                if component.id not in journal["components"]:
                    record = self._stage_component(plan, component, cancel=cancel, progress=progress)
                    previous = deepcopy(journal)
                    journal["components"][component.id] = record
                    self.store.write_json(journal_path, journal, replace=True, expected=previous)
                elif component in plan.download_components:
                    progress(EngineProgress('verified', component.id, component.size_bytes,
                                            component.size_bytes))
                self._configure_extractor(component, plan, journal)
            receipt = self._publish(plan, journal, cancel=cancel, progress=progress)
            guard(cancel)
            self.store.write_json(directory / "receipt.json", receipt)
            installation = self._verify_receipt_and_select(plan, cancel=cancel, progress=progress)
            if installation is None:
                raise EngineInstallError("not_installed")
            progress(EngineProgress("installed"))
            return installation

    def _is_selected(self, plan):
        pointer = self.store.path(f"selected-{plan.engine}.json")
        if not json_exists(pointer):
            return False
        value = read_json(pointer)
        if (not isinstance(value, dict) or set(value) != {"schema_version", "plan"}
                or type(value["schema_version"]) is not int or value["schema_version"] != 1):
            raise EngineInstallError("selection_changed")
        selected = plan_from_wire(value["plan"])
        if selected.engine != plan.engine:
            raise EngineInstallError("selection_changed")
        return selected == plan

    def _verify_receipt_and_select(self, plan, *, cancel=None, progress=None):
        receipt = self.store.plan_path(plan) / 'receipt.json'
        managed_comfyui = plan.engine == 'comfyui'
        if managed_comfyui and receipt.with_name('receipt.json.transaction').exists():
            # Finish replay only after admission, before retaining launch pins.
            if self.store._receipt(plan, cancel=cancel) is None:
                return None
            self.store.finish_json(receipt)
        with ExitStack() as pins:
            installation = self.store._receipt(plan, cancel=cancel,
                pins=pins if managed_comfyui else None)
            if installation is not None:
                if not managed_comfyui:
                    self.store.finish_json(receipt)
                self._verify_and_select(plan, installation, pins=pins, cancel=cancel,
                                        progress=progress)
            return installation

    def _verify_and_select(self, plan, installation, *, pins, cancel=None, progress=None):
        if plan.engine not in ("bge", "comfyui"):
            self._select(plan)
            return
        if progress is not None:
            progress(EngineProgress("verifying"))
        if plan.engine == "comfyui":
            if not self._is_selected(plan):
                from .engine_comfyui import launch_comfyui
                service = launch_comfyui(plan, installation, self.store.path('cu'),
                                         pins=pins.pop_all(), cancel=cancel, verify_only=True)
                self._stop_service(service)
            guard(cancel)
            self._select(plan)
            return
        with ExitStack() as pins:
            checked = self.store._receipt(plan, pins=pins, cancel=cancel)
            if checked is None or checked != installation:
                raise EngineInstallError("installation_changed")
            if not self._is_selected(plan):
                service = self._start_bge(plan, checked, cancel=cancel)
                self._stop_service(service)
            guard(cancel)
            self._select(plan)

    @staticmethod
    def _stop_service(service):
        try:
            closed = service.close()
        except BaseException:
            closed = False
        if not closed:
            raise EngineInstallError("cleanup_pending", retained_owners=(service.process,))

    def start_bge_installation(self, plan, *, manifest, cancel=None):
        """Re-admit a selected installation against the caller's trusted catalog."""
        validate_engine_plan(plan)
        if not plan.ready:
            raise EngineInstallError("not_installed")
        _bge_contract(plan)
        if build_engine_plan(manifest, "bge", plan.hardware, variant=plan.variant,
                             cached_component_ids=plan.cached_component_ids) != plan:
            raise EngineInstallError("catalog_changed")
        service = None
        try:
            with self.store.locked(cancel=cancel), ExitStack() as pins:
                if not self._is_selected(plan):
                    raise EngineInstallError("not_installed")
                installation = self.store._receipt(plan, pins=pins, cancel=cancel)
                if installation is None:
                    raise EngineInstallError("not_installed")
                service = self._start_bge(plan, installation, cancel=cancel)
                guard(cancel)
        except BaseException:
            if service is not None:
                self._stop_service(service)
            raise
        return service

    def start_comfyui_installation(self, plan, *, manifest, cancel=None):
        """Open the selected, currently reviewed portable runtime from its receipt."""
        validate_engine_plan(plan)
        if plan.engine != 'comfyui' or not plan.ready:
            raise EngineInstallError('not_installed')
        if build_engine_plan(manifest, 'comfyui', plan.hardware, variant=plan.variant,
                             local_model_ids=plan.local_model_ids,
                             cached_component_ids=plan.cached_component_ids) != plan:
            raise EngineInstallError('catalog_changed')
        service = None
        try:
            with self.store.locked(cancel=cancel):
                if not self._is_selected(plan):
                    raise EngineInstallError('not_installed')
                service = self._start_comfyui(plan, cancel=cancel)
                guard(cancel)
        except BaseException:
            if service is not None:
                self._stop_service(service)
            raise
        return service

    def _start_comfyui(self, plan, *, cancel):
        from .engine_comfyui import launch_comfyui

        with ExitStack() as pins:
            installation = self.store._receipt(plan, pins=pins, cancel=cancel)
            if installation is None:
                raise EngineInstallError('not_installed')
            return launch_comfyui(plan, installation, self.store.path('cu'),
                                  pins=pins.pop_all(), cancel=cancel)

    def _start_bge(self, plan, installation, *, cancel):
        contract = _bge_contract(plan)
        identifiers = {contract.python.component_id, *(wheel.component_id for wheel in contract.wheels)}
        inputs = tuple(EnvironmentInput(component.id, self.store.path(f"downloads/{component.sha256}.blob"))
                       for component in plan.components if component.id in identifiers)
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        recipe = derive_environment_recipe(contract, plan.components, inputs=inputs, cancel=cancel)
        # Native DLL loading can still be limited by MAX_PATH. The exclusive
        # UUID directory keeps the disposable work separate from plan storage.
        work = self.store.path(f"bge-work/{uuid4().hex}")
        stage = _BgeStageCleanup()
        try:
            with _pin_cache(work.parent, create=True):
                guard(cancel)
                work.mkdir()
            copied = materialize_environment(recipe, inputs, stage=work / "environment", cancel=cancel,
                                             disk_probe=self.disk_probe)
            stage.resources.append(copied.owner)
            receipt = verify_environment(contract, plan.components, inputs, environment_root=copied.root,
                                         work_root=work / "verify", system_root=system_root,
                                         timeout_seconds=180, cancel=cancel)
        except BaseException as error:
            stage.close_after_error(error)
            raise
        return launch_verified_bge(recipe, inputs, receipt, installation_root=installation.root,
                                   work_root=work / "startup", system_root=system_root, cancel=cancel,
                                   retained_resources=(stage,))

    def _stage_component(self, plan, component, *, cancel, progress):
        record = {"source": component_source(component), "stage": None}
        if component.id in plan.local_model_ids:
            return record
        if component.bundled:
            read_bundled_component(component, cancel=cancel)
            return record
        if component.id in plan.cached_component_ids:
            archive = self.store.path(f'downloads/{component.sha256}.blob')
        else:
            progress(EngineProgress('preparing', component.id))
            archive = self.downloader.download(component, cancel=cancel, on_progress=progress)
        if file_record(archive, cancel=cancel) != {
                "size_bytes": component.size_bytes, "sha256": component.sha256}:
            raise EngineInstallError("download_changed")
        kind = archive_kind(component)
        if kind:
            progress(EngineProgress("extracting", component.id))
            stage = self.store.new_stage(plan, component)
            extracted, owner = self.extractor.extract(archive, stage / "tree",
                archive_kind=kind, cancel=cancel, on_progress=progress)
            tree = (validate_tree_record({"files": owner.files, "directories": sorted(owner.directories)})
                    if isinstance(self.extractor, EngineArchiveExtractor) else
                    scan_tree(extracted, cancel=cancel))
            self.store.write_json(stage / "receipt.json",
                                  {"schema_version": 1, "source": record["source"], "tree": tree})
            record["stage"] = stage.relative_to(self.store.root).as_posix()
        return record

    def _select(self, plan):
        path = self.store.path(f"selected-{plan.engine}.json")
        before = None
        if json_exists(path):
            before = read_json(path)
            if (not isinstance(before, dict) or set(before) != {"schema_version", "plan"}
                    or before["schema_version"] != 1
                    or plan_from_wire(before["plan"]).engine != plan.engine):
                raise EngineInstallError("selection_changed")
        self.store.write_json(path, {"schema_version": 1, "plan": plan_to_wire(plan)},
                              replace=before is not None, expected=before)
        pending = self.store.path(f"pending-{plan.engine}.json")
        if json_exists(pending):
            value = read_json(pending)
            if (isinstance(value, dict) and set(value) == {"schema_version", "plan"}
                    and value["schema_version"] == 1 and plan_from_wire(value["plan"]) == plan):
                with _pin_cache(pending.parent):
                    if pending.with_name(pending.name + ".transaction").exists():
                        self.store.write_json(pending, value)
                    raw = json_bytes(value)
                    delete_owned(pending, {"size_bytes": len(raw),
                                          "sha256": hashlib.sha256(raw).hexdigest()})

    def _journal(self, plan, path):
        journal = read_json(path)
        if (not isinstance(journal, dict) or set(journal) != {"schema_version", "plan", "components"}
                or journal["schema_version"] != 1 or type(journal["schema_version"]) is not int
                or plan_from_wire(journal["plan"]) != plan
                or not isinstance(journal["components"], dict)
                or not set(journal["components"]).issubset(c.id for c in plan.components)):
            raise EngineInstallError("invalid_journal")
        for component in plan.components:
            if component.id not in journal["components"]:
                continue
            record = journal["components"][component.id]
            if (not isinstance(record, dict) or set(record) != {"source", "stage"}
                    or record["source"] != component_source(component)
                    or (component.bundled or component.id in plan.local_model_ids)
                    and record["stage"] is not None):
                raise EngineInstallError("invalid_journal")
            if record["stage"] is not None:
                safe_relative(record["stage"])
                parent = f"staging/{plan.digest}/{component.sha256}-"
                if not record["stage"].startswith(parent) or "/" in record["stage"][len(parent):]:
                    raise EngineInstallError("invalid_journal")
        return journal

    def _configure_extractor(self, component, plan, journal):
        if component.kind == "extractor" and journal["components"][component.id]["stage"] is None:
            archive = self.store.path(f"downloads/{component.sha256}.blob")
            if file_record(archive) != {"sha256": component.sha256, "size_bytes": component.size_bytes}:
                raise EngineInstallError("extractor_changed")
            # Execute only the current plan's verified pinned extractor bytes.
            self.extractor.extractor = AdmittedExtractor(archive, component.sha256, component.size_bytes)

    def local_model_credit(self, plan, *, cancel=None):
        """Recheck already published models before adjusting a restored review."""
        with self.store.locked(cancel=cancel):
            return sum(self._published_local_models(plan, cancel=cancel).values())

    def _published_local_models(self, plan, *, cancel):
        root = self.store.plan_path(plan) / "tree"
        result = {}
        for component in plan.components:
            if component.id not in plan.local_model_ids:
                continue
            guard(cancel)
            target = root / raw_destination(component)
            if not target.parent.exists():
                continue
            with _pin_cache(target.parent):
                if not os.path.lexists(target) or target.lstat().st_size != component.size_bytes:
                    continue
                if file_record(target, cancel=cancel) != {
                        "size_bytes": component.size_bytes, "sha256": component.sha256}:
                    raise EngineInstallError("publication_conflict")
                result[component.id] = component.size_bytes
        return result

    def _import_local_models(self, plan, sources, published, *, cancel, progress):
        root = self.store.plan_path(plan) / "tree"
        with ExitStack() as pins:
            copies = []
            for component in plan.components:
                if component.id not in plan.local_model_ids or component.id in published:
                    continue
                guard(cancel)
                target = root / raw_destination(component)
                expected = {"size_bytes": component.size_bytes, "sha256": component.sha256}
                source = sources.get(component.id)
                if source is None:
                    raise EngineInstallError("local_models_required")
                source = Path(source)
                if _local_model_record(source, {component.size_bytes}, cancel=cancel, pins=pins) != expected:
                    raise EngineInstallError("local_model_mismatch")
                copies.append((component, source, target, expected))
            for component, source, target, expected in copies:
                progress(EngineProgress("publishing", component.id))
                _publish(source, target, expected, cancel=cancel)

    def _publish(self, plan, journal, *, cancel=None, progress=None):
        files, extra_dirs, components = {}, set(), {}
        directory = self.store.plan_path(plan)
        root = directory / "tree"
        with _pin_cache(root, create=True):
            for component in plan.components:
                guard(cancel)
                record = journal["components"].get(component.id)
                if record is None:
                    raise EngineInstallError("incomplete_installation")
                expected = {"sha256": component.sha256, "size_bytes": component.size_bytes}
                if component.id in plan.local_model_ids:
                    name = raw_destination(component)
                    if name in files:
                        raise EngineInstallError("publication_collision")
                    files[name] = expected
                    components[component.id] = {"source": component_source(component), "files": [name]}
                    continue
                if component.bundled:
                    source = read_bundled_component(component, cancel=cancel)
                else:
                    source = self.store.path(f"downloads/{component.sha256}.blob")
                    if file_record(source, cancel=cancel) != expected:
                        raise EngineInstallError("download_changed")
                stage = record["stage"]
                if stage is None:
                    name = raw_destination(component)
                    mapped = {name: expected}
                    sources = {name: source}
                else:
                    stage_path = self.store.path(stage)
                    saved = read_json(stage_path / "receipt.json")
                    if (not isinstance(saved, dict) or set(saved) != {"schema_version", "source", "tree"}
                            or saved["schema_version"] != 1
                            or saved["source"] != component_source(component)):
                        raise EngineInstallError("stage_changed")
                    tree = validate_tree_record(saved["tree"])
                    if scan_tree(stage_path / "tree", cancel=cancel) != tree:
                        raise EngineInstallError("stage_changed")
                    roots = set(name.split("/")[0] for name in (*tree["files"], *tree["directories"]))
                    wrapper = next(iter(roots)) + "/" if len(roots) == 1 and all(
                        "/" in name for name in tree["files"]) else ""
                    mapped, sources = {}, {}
                    for name, checked in tree["files"].items():
                        relative = name[len(wrapper):] if wrapper else name
                        output = safe_relative(component.destination + "/" + relative)
                        mapped[output] = checked
                        sources[output] = stage_path / "tree" / name
                    for name in tree["directories"]:
                        if wrapper and name == wrapper[:-1]:
                            continue
                        relative = name[len(wrapper):] if wrapper else name
                        extra_dirs.add(safe_relative(component.destination + "/" + relative))
                if set(mapped).intersection(files):
                    raise EngineInstallError("publication_collision")
                for name, checked in mapped.items():
                    if progress:
                        progress(EngineProgress("publishing", component.id))
                    _publish(sources[name], root / name, checked, cancel=cancel)
                files.update(mapped)
                components[component.id] = {"source": component_source(component), "files": sorted(mapped)}
            directories = _directories(files, extra_dirs)
            for name in directories:
                with _pin_cache((root / name).parent, create=True):
                    (root / name).mkdir(exist_ok=True)
            tree = validate_tree_record({"files": files, "directories": directories})
            if scan_tree(root, cancel=cancel) != tree:
                raise EngineInstallError("publication_unknown_bytes")
        return {"schema_version": 1, "plan_digest": plan.digest,
                "manifest_digest": plan.manifest_digest, "engine": plan.engine, "variant": plan.variant,
                "licenses": sorted(license.key for license in plan.licenses),
                "components": components, "tree": tree}

    def recover(self, plan, *, cancel=None):
        """Explicit recovery admits exact complete work; never starts downloads."""
        validate_engine_plan(plan)
        with self.store.locked(recover=True, cancel=cancel):
            guard(cancel)
            if not plan.ready:
                return None
            if plan.engine == "bge":
                _bge_contract(plan)
            existing = self._verify_receipt_and_select(plan, cancel=cancel)
            if existing is not None:
                return existing
            directory = self.store.plan_path(plan)
            if not json_exists(directory / "journal.json"):
                return None
            journal = self._journal(plan, directory / "journal.json")
            if set(journal["components"]) != {c.id for c in plan.components}:
                return None
            receipt = self._publish(plan, journal, cancel=cancel)
            guard(cancel)
            self.store.write_json(directory / "receipt.json", receipt)
            return self._verify_receipt_and_select(plan, cancel=cancel)
