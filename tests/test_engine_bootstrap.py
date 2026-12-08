"""Parent verification binding and ownership; all process results are fixtures."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.setup import engine_bootstrap as bootstrap
from amika.setup.engine_contract import contract_digest
from amika.setup.engine_environment import EnvironmentError
from amika.setup.engine_process import CommandResult, EngineProcessError
from test_engine_contract import fixture_contract


class RecipeFixture:
    """Inert recipe seam; this does not admit an interpreter or source artifacts."""
    def __init__(self, contract):
        self.contract_digest = contract_digest(contract)
        self.python_version = contract.python.version
        self.digest = "b" * 64
        self.distributions = (SimpleNamespace(name="pip", version="1.0.0",
            metadata_path="site/pip-1.0.0.dist-info/METADATA", record_path="site/pip-1.0.0.dist-info/RECORD"),)
        self.records = {path: {"sha256": hashlib.sha256(path.encode()).hexdigest(), "size_bytes": len(path)}
            for path in ("runtime/python.exe", "runtime/python311.zip", "runtime/python311._pth",
                         "site/pip-1.0.0.dist-info/METADATA", "site/pip-1.0.0.dist-info/RECORD")}
        for name in contract.service.imports:
            self.records[f"site/{name}/__init__.py"] = {"sha256": "c" * 64, "size_bytes": 1}

    def tree(self):
        directories = {"runtime", "site", "site/pip-1.0.0.dist-info"}
        directories.update(str(Path(path).parent).replace("\\", "/") for path in self.records)
        return {"files": self.records, "directories": sorted(directories)}


@pytest.fixture
def request_fixture(tmp_path):
    contract, components = fixture_contract()
    recipe = RecipeFixture(contract)
    request = bootstrap.verification_request(recipe, contract, tmp_path / "environment",
        cache_root=tmp_path / "work/cache", temp_root=tmp_path / "work/temp")
    raw = bootstrap._canonical(request)
    return contract, components, recipe, request, hashlib.sha256(raw).hexdigest()


def test_request_binds_provenance_and_complete_exact_import_origins(request_fixture):
    contract, _, recipe, request, _ = request_fixture
    assert request["contract_digest"] == contract_digest(contract)
    assert request["recipe_digest"] == recipe.digest
    assert request["tree_digest"] == hashlib.sha256(bootstrap._canonical(recipe.tree())).hexdigest()
    assert [item["name"] for item in request["recipe"]["imports"]] == list(contract.service.imports)
    assert request["recipe"]["sys_path"] == ["runtime/python311.zip", "runtime", "site"]
    assert request["schema_version"] == 1
    assert "python_paths" not in request["recipe"] and "python_source" not in request["recipe"]
    assert all("data_paths" not in item for item in request["recipe"]["distributions"])


def _data_recipe(tmp_path):
    from amika.setup import engine_environment
    from test_engine_environment import environment_fixture
    contract, components, inputs = environment_fixture(tmp_path, wheel_additions={"torch": (
        ("torch-1.0.0.data/data/share/man/man1/torch.1", b"inert manual"),)})
    return contract, inputs, engine_environment.derive_environment_recipe(contract, components, inputs=inputs)


def test_data_request_binds_selected_python_zip_and_exact_source_partition(tmp_path):
    contract, inputs, recipe = _data_recipe(tmp_path)
    request = bootstrap.verification_request(recipe, contract, tmp_path / "environment",
        cache_root=tmp_path / "cache", temp_root=tmp_path / "temp", inputs=inputs)
    assert request["schema_version"] == 2
    source = next(item for item in inputs if item.component_id == contract.python.component_id)
    assert request["recipe"]["python_source"] == {"path": str(source.path),
        "sha256": hashlib.sha256(source.path.read_bytes()).hexdigest(), "size_bytes": source.path.stat().st_size}
    baseline = set(request["recipe"]["python_paths"])
    data = {path for item in request["recipe"]["distributions"] for path in item["data_paths"]}
    assert "runtime/LICENSE.txt" in baseline and data == {"runtime/share/man/man1/torch.1"}
    assert not baseline & data
    assert baseline | data == {path for path in request["tree"]["files"] if path.startswith("runtime/")}
    assert request["recipe_digest"] == recipe.digest


@pytest.mark.parametrize("selection", ["missing", "duplicate", "wrong_component", "relative", "environment", "cache"])
def test_data_request_rejects_unbound_or_overlapping_original_python_source(tmp_path, selection):
    from amika.setup.engine_environment import EnvironmentInput
    contract, inputs, recipe = _data_recipe(tmp_path)
    source = next(item for item in inputs if item.component_id == contract.python.component_id)
    selected = {
        "missing": None, "duplicate": (source, source),
        "wrong_component": (EnvironmentInput("unrelated", source.path),),
        "relative": (EnvironmentInput(source.component_id, Path("relative.zip")),),
        "environment": (EnvironmentInput(source.component_id, tmp_path / "environment/original.zip"),),
        "cache": (EnvironmentInput(source.component_id, tmp_path / "cache/original.zip"),),
    }[selection]
    with pytest.raises(bootstrap.EngineBootstrapError, match="python_source_required|invalid_python_source"):
        bootstrap.verification_request(recipe, contract, tmp_path / "environment",
            cache_root=tmp_path / "cache", temp_root=tmp_path / "temp", inputs=selected)


def test_data_result_requires_exact_schema_and_distribution_data_ownership(tmp_path):
    import copy
    contract, inputs, recipe = _data_recipe(tmp_path)
    request = bootstrap.verification_request(recipe, contract, tmp_path / "environment",
        cache_root=tmp_path / "cache", temp_root=tmp_path / "temp", inputs=inputs)
    request_hash = hashlib.sha256(bootstrap._canonical(request)).hexdigest()
    expected = bootstrap._expected_result(request, request_hash)
    assert bootstrap.admit_verification_result(request, request_hash,
        CommandResult(0, bootstrap._canonical(expected), b"")) == expected
    attacks = []
    for version in (1, True):
        attacks.append({**expected, "schema_version": version})
    for change in ("missing", "reclassified", "reordered"):
        changed = copy.deepcopy(expected)
        torch = next(item for item in changed["distributions"] if item["name"] == "torch")
        if change == "missing":
            torch.pop("data_paths")
        elif change == "reclassified":
            torch["data_paths"] = ["runtime/LICENSE.txt"]
        else:
            changed["distributions"].reverse()
        attacks.append(changed)
    for payload in attacks:
        with pytest.raises(bootstrap.EngineBootstrapError, match="verification_result_mismatch"):
            bootstrap.admit_verification_result(request, request_hash,
                CommandResult(0, bootstrap._canonical(payload), b""))


def test_changed_contract_and_ambiguous_import_are_rejected(request_fixture, tmp_path):
    contract, _, recipe, _, _ = request_fixture
    changed = replace(contract, variant="cu128")
    with pytest.raises(bootstrap.EngineBootstrapError, match="contract_changed"):
        bootstrap.verification_request(recipe, changed, tmp_path, cache_root=tmp_path / "cache", temp_root=tmp_path / "temp")
    first = contract.service.imports[0]
    recipe.records[f"site/{first}.py"] = {"sha256": "d" * 64, "size_bytes": 1}
    with pytest.raises(bootstrap.EngineBootstrapError, match="unsupported_import_origin"):
        bootstrap.verification_request(recipe, contract, tmp_path, cache_root=tmp_path / "cache", temp_root=tmp_path / "temp")


@pytest.mark.parametrize("name", ["os.path", "../../token", "bad-name", "", "x" * 129])
def test_arbitrary_or_nested_import_expression_is_rejected(name):
    with pytest.raises(bootstrap.EngineBootstrapError, match="unsupported_import"):
        bootstrap._imports((name,), {"files": {}, "directories": []})


def test_pinned_complete_result_admits_and_changed_evidence_rejects(request_fixture):
    _, _, _, request, request_hash = request_fixture
    expected = bootstrap._expected_result(request, request_hash)
    result = CommandResult(0, bootstrap._canonical(expected), b"fixture warning")
    assert bootstrap.admit_verification_result(request, request_hash, result) == expected
    mutations = [
        {**expected, "success": 1}, {**expected, "cleanup_confirmed": False},
        {**expected, "request_sha256": "f" * 64}, {**expected, "recipe_digest": "f" * 64},
        {**expected, "imports": []}, {**expected, "distributions": []},
        {**expected, "python": {**expected["python"], "no_site": False}},
        {**expected, "unreviewed": True},
    ]
    for changed in mutations:
        with pytest.raises(bootstrap.EngineBootstrapError):
            bootstrap.admit_verification_result(request, request_hash,
                                               CommandResult(0, bootstrap._canonical(changed), b""))


@pytest.mark.parametrize("output", [b'{"success":true,"success":false}', b"NaN", b"[]", b"{}", b"\xff",
                                     b"{}\n{}", b"x" * (bootstrap.MAX_RESULT_BYTES + 1)])
def test_unframed_duplicate_invalid_or_oversize_response_rejected(request_fixture, output):
    _, _, _, request, request_hash = request_fixture
    with pytest.raises(bootstrap.EngineBootstrapError):
        bootstrap.admit_verification_result(request, request_hash, CommandResult(0, output, b""))


def test_nonzero_exit_never_admits_a_success_payload(request_fixture):
    _, _, _, request, request_hash = request_fixture
    with pytest.raises(bootstrap.EngineBootstrapError, match="verification_failed"):
        bootstrap.admit_verification_result(request, request_hash,
            CommandResult(1, bootstrap._canonical(bootstrap._expected_result(request, request_hash)), b""))


def test_environment_ignores_ambient_tokens_settings_and_interpreters(tmp_path, monkeypatch):
    system = tmp_path / "Windows"
    (system / "System32").mkdir(parents=True)
    for key in ("HF_TOKEN", "OPENAI_API_KEY", "PYTHONHOME", "PYTHONPATH", "PIP_INDEX_URL", "PATH",
                "TORCHINDUCTOR_CACHE_DIR"):
        monkeypatch.setenv(key, "private-existing-user-state")
    environment = bootstrap.isolated_environment(system, tmp_path / "work")
    assert "private-existing-user-state" not in environment.values()
    assert not {"HF_TOKEN", "OPENAI_API_KEY", "PYTHONHOME", "PYTHONPATH", "PIP_INDEX_URL"} & environment.keys()
    assert environment["HF_HUB_OFFLINE"] == environment["TRANSFORMERS_OFFLINE"] == "1"
    assert environment["TEMP"] == str(tmp_path / "work/temp")
    assert environment["TORCHINDUCTOR_CACHE_DIR"] == str(tmp_path / "work/cache/inductor")


def test_parent_child_request_and_environment_protocol_match(request_fixture, tmp_path):
    from amika.setup import engine_verify
    _, _, _, request, _ = request_fixture
    assert engine_verify.validate_request(request) == request
    assert engine_verify.canonical_bytes(request) == bootstrap._canonical(request)
    system = tmp_path / "Windows"
    (system / "System32").mkdir(parents=True)
    parent = bootstrap.isolated_environment(system, tmp_path / "work")
    child = engine_verify.environment_variables(tmp_path / "work/cache", tmp_path / "work/temp")
    assert {key: parent[key] for key in child} == child


def test_request_read_lease_permits_independent_strict_native_child_pin(tmp_path):
    from amika.setup import engine_verify
    request = tmp_path / "request.json"
    raw = b'{"strict":"fixture"}'
    owner = bootstrap._write_request(request, raw)
    try:
        reader = engine_verify._Pin(request)
        try:
            assert reader.read(1024, capture=True) == raw
        finally:
            assert reader.close()
    finally:
        assert owner.retry_cleanup()
    assert request.read_bytes() == raw


class LeaseFixture:
    def __init__(self, close_ok=True):
        self.calls = 0
        self.close_ok = close_ok

    def retry_cleanup(self):
        self.calls += 1
        return self.close_ok


def test_cleanup_retains_exact_remaining_owners_and_retries():
    first, second, third = LeaseFixture(), LeaseFixture(False), LeaseFixture()
    owner = bootstrap.BootstrapOwners()
    owner.resources = [first, second, third]
    assert not owner.retry_cleanup()
    assert owner.resources == [second, third]
    assert first.calls == 1 and third.calls == 0
    second.close_ok = True
    assert owner.retry_cleanup()
    assert not owner.cleanup_pending and first.calls == 1


@pytest.mark.parametrize("timeout", [True, 0, -1, float("nan"), float("inf"), 3601, "120"])
def test_invalid_deadline_rejected_before_source_or_path_admission(timeout):
    with pytest.raises(bootstrap.EngineBootstrapError, match="invalid_deadline"):
        bootstrap.verify_environment(None, None, None, environment_root="relative", work_root="relative",
                                     system_root="relative", timeout_seconds=timeout)


def _mock_verification(monkeypatch, tmp_path, request_fixture):
    contract, components, recipe, _, _ = request_fixture
    environment = tmp_path / "environment"
    runtime = environment / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "python.exe").write_bytes(b"inert fixture, never executed")
    system = tmp_path / "Windows"
    (system / "System32").mkdir(parents=True)
    original_derive = []
    def derive(actual_contract, actual_components, *, inputs, cancel):
        original_derive.append((actual_contract, actual_components, inputs))
        return recipe
    monkeypatch.setattr(bootstrap, "derive_environment_recipe", derive)
    lease = LeaseFixture()
    monkeypatch.setattr(bootstrap, "open_environment", lambda *args, **kwargs: lease)
    admitted = []
    monkeypatch.setattr(bootstrap, "admit_environment", lambda *args, **kwargs: admitted.append(args))
    identity = SimpleNamespace(sha256="a" * 64)
    monkeypatch.setattr(bootstrap, "resource_identity", lambda *args, **kwargs: identity)
    export_owner = LeaseFixture()
    def export(*args, data_root, target_relative, **kwargs):
        path = data_root / target_relative
        path.write_bytes(b"inert script, never executed")
        return SimpleNamespace(owner=export_owner, path=path, assert_identity=lambda: None)
    monkeypatch.setattr(bootstrap, "export_resource", export)
    arguments = dict(environment_root=environment, work_root=tmp_path / "work", system_root=system)
    return contract, components, recipe, lease, export_owner, original_derive, admitted, arguments


def test_parent_reconstructs_sources_and_waits_for_owned_cleanup(monkeypatch, tmp_path, request_fixture):
    contract, components, recipe, lease, export_owner, derived, admitted, args = _mock_verification(
        monkeypatch, tmp_path, request_fixture)
    observed = []
    def runner(command, **kwargs):
        assert lease.calls == export_owner.calls == 0
        assert command.arguments[:3] == ("-I", "-S", "-B")
        raw = Path(command.arguments[5]).read_bytes()
        request = json.loads(raw)
        request_hash = command.arguments[7]
        assert hashlib.sha256(raw).hexdigest() == request_hash
        observed.append(command)
        assert kwargs["retained_resources"][0].close()
        return CommandResult(0, bootstrap._canonical(bootstrap._expected_result(request, request_hash)), b"")
    monkeypatch.setattr(bootstrap, "run_owned_command", runner)
    inputs = ("fixture-selected-source",)
    receipt = bootstrap.verify_environment(contract, components, inputs, **args)
    assert derived == [(contract, components, inputs)] and len(observed) == len(admitted) == 1
    assert receipt.recipe_digest == recipe.digest and receipt.interpreter_verified and not receipt.activated
    assert lease.calls == export_owner.calls == 1


def test_unconfirmed_process_retains_inventory_and_exports(monkeypatch, tmp_path, request_fixture):
    contract, components, _, lease, export_owner, _, admitted, args = _mock_verification(
        monkeypatch, tmp_path, request_fixture)
    process_owner = SimpleNamespace(resources=None)
    def runner(command, **kwargs):
        process_owner.resources = kwargs["retained_resources"]
        raise EngineProcessError("cleanup_pending", process_owner)
    monkeypatch.setattr(bootstrap, "run_owned_command", runner)
    with pytest.raises(bootstrap.EngineBootstrapError) as raised:
        bootstrap.verify_environment(contract, components, ("fixture",), **args)
    assert raised.value.retained_owners == (process_owner,)
    assert lease.calls == export_owner.calls == 0 and not admitted
    assert process_owner.resources[0].close()
    assert lease.calls == export_owner.calls == 1


def test_preexisting_work_preserved_without_export_or_process(monkeypatch, tmp_path, request_fixture):
    contract, components, _, lease, export_owner, _, admitted, args = _mock_verification(
        monkeypatch, tmp_path, request_fixture)
    work = args["work_root"]
    work.mkdir()
    unknown = work / "unknown.bin"
    unknown.write_bytes(b"keep")
    monkeypatch.setattr(bootstrap, "run_owned_command", lambda *args, **kwargs: pytest.fail("unexpected process"))
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_STAGE_EXISTS"):
        bootstrap.verify_environment(contract, components, ("fixture",), **args)
    assert unknown.read_bytes() == b"keep" and lease.calls == 1 and export_owner.calls == 0 and not admitted


@pytest.mark.parametrize("with_data", [False, True])
def test_synthetic_archive_to_parent_child_receipt_with_mocked_identity_and_imports(tmp_path, monkeypatch, with_data):
    """Actual admitted fixture bytes; interpreter/process/import evidence is mocked."""
    import os
    import sys
    from amika.setup import engine_environment, engine_verify
    from test_engine_environment import cleanup_stage, environment_fixture
    from test_engine_verify import target_identity
    additions = {"torch": (("torch-1.0.0.data/data/share/man/man1/torch.1", b"inert manual"),)} if with_data else None
    contract, components, inputs = environment_fixture(tmp_path, wheel_additions=additions)
    recipe = engine_environment.derive_environment_recipe(contract, components, inputs=inputs)
    materialization = engine_environment.materialize_environment(recipe, inputs, stage=tmp_path / "environment")
    system = tmp_path / "Windows"
    (system / "System32").mkdir(parents=True)
    checks = []
    def runner(command, **kwargs):
        request_path = command.arguments[5]
        request = json.loads(Path(request_path).read_bytes())
        with monkeypatch.context() as child:
            keys = {*engine_verify._CACHE_ENV, *engine_verify._PYTHON_ENV, "TEMP", "TMP", "HF_TOKEN",
                "HUGGING_FACE_HUB_TOKEN", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN", "TOKENIZERS_PARALLELISM", "DO_NOT_TRACK",
                "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"}
            keys.update(
                key for key in os.environ
                if key.upper().endswith("_KEY")
                or any(m in key.upper() for m in ("TOKEN", "PASSWORD", "SECRET", "CREDENTIAL", "API_KEY", "ACCESS_KEY"))
                or key.upper().startswith(("PYTHON", "_PYTHON"))
            )
            for key in keys:
                child.setenv(key, "")
            for key, value in command.environment.items():
                child.setenv(key, value)
            child.setattr(sys, "path", target_identity(request)["sys_path"])
            child.setattr(engine_verify, "_python_identity", lambda: target_identity(request))
            def importer(name):
                item = next(item for item in request["recipe"]["imports"] if item["name"] == name)
                origin = str(engine_verify._path(request, item["origin_path"]))
                module = SimpleNamespace(__spec__=SimpleNamespace(origin=origin), __file__=origin,
                    __path__=[str(engine_verify._path(request, path)) for path in item["package_paths"]])
                child.setitem(sys.modules, name, module)
                return module
            child.setattr(engine_verify.importlib, "import_module", importer)
            result = engine_verify.verify(request_path, command.arguments[7])
            assert result["tree_digest"] == recipe.tree_digest
            assert len(result["distributions"]) == 7 and len(result["imports"]) == 6
            assert result["schema_version"] == (2 if with_data else 1)
            if with_data:
                torch = next(item for item in result["distributions"] if item["name"] == "torch")
                assert torch["data_paths"] == ["runtime/share/man/man1/torch.1"]
                assert "runtime/LICENSE.txt" in request["recipe"]["python_paths"]
                assert Path(request["recipe"]["python_source"]["path"]) == inputs[0].path
            checks.append(result)
        assert kwargs["retained_resources"][0].close()
        return CommandResult(0, bootstrap._canonical(result), b"")
    monkeypatch.setattr(bootstrap, "run_owned_command", runner)
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as pool:
            receipt = pool.submit(
                bootstrap.verify_environment, contract, components, inputs,
                environment_root=materialization.root, work_root=tmp_path / "work", system_root=system,
            ).result()
        assert receipt.recipe_digest == recipe.digest and receipt.interpreter_verified and not receipt.activated
        assert len(checks) == 1 and not (tmp_path / "work/engine_verify.py").exists()
        assert (tmp_path / "work/request.json").is_file()
    finally:
        assert cleanup_stage(materialization.owner)
