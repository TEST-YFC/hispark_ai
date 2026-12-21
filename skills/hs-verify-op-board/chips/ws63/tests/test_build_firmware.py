import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/build_firmware.py"
TARGET = "ws63-liteos-app"


def load_module():
    spec = importlib.util.spec_from_file_location("build_firmware_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fixture(tmp_path: Path, build_body: str | None = None):
    sdk = (tmp_path / "sdk").resolve()
    src = sdk / "src"
    src.mkdir(parents=True)
    firmware = src / "output/ws63/fwpkg/ws63-liteos-app/ws63-liteos-app_all.fwpkg"
    sample = (tmp_path / "sample").resolve()
    body = build_body or (
        "import os, pathlib, sys\n"
        "assert sys.argv[1:] == ['build', '--clean', 'ws63-liteos-app']\n"
        "assert pathlib.Path.cwd() == pathlib.Path(__file__).resolve().parent\n"
        f"assert os.environ['FIRMWARE_SDK_ROOT'] == {str(sdk)!r}\n"
        "assert os.environ['target'] == 'ws63-liteos-app'\n"
        "assert os.environ['ENABLE_AI_CUSTOM_SAMPLE'] == 'y'\n"
        f"assert os.environ['AI_CUSTOM_SAMPLE_DIR'] == {str(sample)!r}\n"
        "assert os.environ['AI_MCU_MODEL_VARIANT'] == 'Op_tc1_fp32'\n"
        f"assert os.environ['HISPARK_AI_SDK_LOCK'] == {str(sdk / '.hispark_ai_sdk.lock')!r}\n"
        f"assert pathlib.Path(os.environ['HISPARK_AI_SDK_LOCK']).is_dir()\n"
        f"p=pathlib.Path({str(firmware)!r}); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b'fresh')\n"
    )
    build_script = src / "build.py"
    build_script.write_text("raise SystemExit(2) # fbb owns the build\n", encoding="utf-8")
    (src / "fake_fbb_body.py").write_text(body, encoding="utf-8")
    (sample / "src").mkdir(parents=True)
    (sample / "src/ai_main.c").write_text("int x;\n", encoding="utf-8")
    (sample / "CMakeLists.txt").write_text("set(X 1)\n", encoding="utf-8")
    libs = (src / "middleware/utils/ai_mcu/lib/Op_tc1_fp32").resolve()
    libs.mkdir(parents=True)
    for name, data in (("libmicro_runtime.a", b"runtime"), ("libnet.a", b"net")):
        (libs / name).write_bytes(data)
    receipt = (tmp_path / "integration.json").resolve()
    payload = {
        "target": TARGET, "sdk_root": str(sdk), "sdk_src": str(src),
        "build_script": str(build_script), "sample": str(sample),
        "sample_files": {"CMakeLists.txt": digest(sample / "CMakeLists.txt"),
                         "src/ai_main.c": digest(sample / "src/ai_main.c")},
        "model_lib_dir": str(libs),
        "archives": {name: digest(libs / name) for name in ("libmicro_runtime.a", "libnet.a")},
        "variant": "Op_tc1_fp32",
        "environment": {
            "FIRMWARE_SDK_ROOT": str(sdk),
            "HISPARK_AI_SDK_LOCK": str(sdk / ".hispark_ai_sdk.lock"),
            "ENABLE_AI_CUSTOM_SAMPLE": "y", "AI_CUSTOM_SAMPLE_DIR": str(sample),
            "AI_MCU_MODEL_VARIANT": "Op_tc1_fp32", "target": TARGET,
        },
        "verification_kind": "training", "operator": "Op", "case_id": "tc1",
        "framework": None, "mode": "fp32", "train_mode": None, "run_id": None,
        "model_sha256": None, "training_config_sha256": None,
    }
    receipt.write_text(json.dumps(payload), encoding="utf-8")
    return receipt, firmware


def command_for(tmp_path: Path, receipt: Path, *extra: str):
    output = (tmp_path / "build-receipt.json").resolve()
    log = (tmp_path / "build.log").resolve()
    command = [sys.executable, str(SCRIPT), "--integration-receipt", str(receipt),
               "--output-receipt", str(output), "--log", str(log), *extra]
    return command, output, log


def write_fbb_shim(tmp_path: Path, receipt: Path) -> Path:
    executable = (tmp_path / "fbb-shim.py").resolve()
    sdk_src = Path(json.loads(receipt.read_text(encoding="utf-8"))["sdk_src"])
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, subprocess, sys\n"
        "if sys.argv[1:] == ['--version']:\n"
        " print('fbb 1.3.0'); raise SystemExit(0)\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'describe':\n"
        " print(json.dumps({'build_env': {'exists': True}, 'toolchain': "
        "{'riscv_gcc': 'gcc', 'flasher': 'flash'}, 'sdk': {'supported_verbs': "
        "['build','flash','monitor']}})); raise SystemExit(0)\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'build':\n"
        f" assert os.environ['FBB_SDK_DIR'] == {str(sdk_src)!r}\n"
        " assert sys.argv[1:] == ['build', '--clean', 'ws63-liteos-app']\n"
        " import runpy; runpy.run_path('fake_fbb_body.py', run_name='__main__'); raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8", newline="\n",
    )
    executable.chmod(0o755)
    if os.name == "nt":
        wrapper = executable.with_suffix(".cmd")
        wrapper.write_text(f'@"{sys.executable}" "{executable}" %*\n', encoding="utf-8", newline="\r\n")
        return wrapper
    return executable


def run_build(tmp_path: Path, receipt: Path, *extra: str, env=None):
    command, output, log = command_for(tmp_path, receipt, *extra)
    env = (env or os.environ.copy()).copy()
    env["FBB_CLI"] = str(write_fbb_shim(tmp_path, receipt))
    return subprocess.run(command, text=True, capture_output=True, env=env), output, log


def result_payload(result: subprocess.CompletedProcess[str]):
    return json.loads(result.stdout.splitlines()[-1])


def test_builds_fake_sdk_with_exact_target_and_writes_receipt(tmp_path):
    integration, firmware = fixture(tmp_path)
    original_hash = digest(integration)
    result, output, log = run_build(tmp_path, integration)
    assert result.returncode == 0, result.stderr + result.stdout
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["kind"] == "firmware_build"
    assert payload["status"] == "PASS"
    assert payload["argv"][0].endswith("fbb-shim.cmd" if os.name == "nt" else "fbb-shim.py")
    assert payload["argv"][1:] == ["build", "--clean", TARGET]
    assert payload["fbb_cli"] == payload["argv"][0]
    assert payload["cwd"] == str(integration.parent / "sdk/src")
    assert payload["firmware"] == str(firmware)
    assert payload["firmware_sha256"] == digest(firmware)
    assert payload["firmware_size"] == 5
    assert payload["integration_receipt_sha256"] == original_hash
    assert payload["returncode"] == 0
    assert payload["timed_out"] is False
    assert payload["timing"]["duration_seconds"] >= 0
    assert result_payload(result)["success"] is True
    assert log.is_file()


def test_child_environment_overwrites_all_stale_ambient_fields(tmp_path):
    integration, _firmware = fixture(tmp_path)
    env = os.environ.copy()
    for key in json.loads(integration.read_text(encoding="utf-8"))["environment"]:
        env[key] = "stale-ambient-value"
    result, _output, _log = run_build(tmp_path, integration, env=env)
    assert result.returncode == 0, result.stderr + result.stdout


@pytest.mark.parametrize("field", [
    "FIRMWARE_SDK_ROOT", "target", "ENABLE_AI_CUSTOM_SAMPLE",
    "AI_CUSTOM_SAMPLE_DIR", "AI_MCU_MODEL_VARIANT", "HISPARK_AI_SDK_LOCK",
])
def test_rejects_each_inexact_receipt_environment_field(tmp_path, field):
    integration, firmware = fixture(tmp_path)
    payload = json.loads(integration.read_text(encoding="utf-8"))
    payload["environment"][field] = "wrong"
    integration.write_text(json.dumps(payload), encoding="utf-8")
    result, output, log = run_build(tmp_path, integration)
    assert result.returncode != 0
    assert result_payload(result)["error"]["code"] in {"INVALID_ENVIRONMENT", "INVALID_SDK_LOCK"}
    assert not firmware.exists()
    assert json.loads(output.read_text(encoding="utf-8"))["environment"] is None
    assert not log.exists()


@pytest.mark.parametrize("option,value", [
    ("--timeout", "nan"), ("--timeout", "inf"), ("--timeout", "-inf"),
    ("--lock-timeout", "nan"), ("--lock-timeout", "inf"),
])
def test_rejects_nonfinite_timeouts_before_build(tmp_path, option, value):
    integration, firmware = fixture(tmp_path)
    # The equals form keeps a leading negative infinity from being parsed as an option.
    result, output, log = run_build(tmp_path, integration, f"{option}={value}")
    assert result.returncode != 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["error"]["code"] == "INVALID_TIMEOUT"
    assert payload["schema_version"] == 1
    assert payload["kind"] == "firmware_build"
    assert not firmware.exists()
    assert not log.exists()


def test_duplicate_key_receipt_fails_before_build(tmp_path):
    integration, firmware = fixture(tmp_path)
    text = integration.read_text(encoding="utf-8")
    integration.write_text(text[:-1] + ', "target": "ws63-liteos-app"}', encoding="utf-8")
    result, output, log = run_build(tmp_path, integration)
    assert result.returncode != 0
    assert result_payload(result)["error"]["code"] == "INVALID_INTEGRATION_RECEIPT"
    assert not firmware.exists()
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "FAIL"
    assert not log.exists()


def test_sample_hash_mismatch_fails_before_build(tmp_path):
    integration, firmware = fixture(tmp_path)
    sample = integration.parent / "sample/src/ai_main.c"
    sample.write_text("tampered\n", encoding="utf-8")
    result, output, log = run_build(tmp_path, integration)
    assert result.returncode != 0
    assert result_payload(result)["error"]["code"] == "SAMPLE_HASH_MISMATCH"
    assert not firmware.exists()
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "FAIL"
    assert not log.exists()


def test_rejects_unchanged_preexisting_firmware(tmp_path):
    body = "import sys\nassert sys.argv[1:] == ['build', '--clean', 'ws63-liteos-app']\n"
    integration, firmware = fixture(tmp_path, body)
    firmware.parent.mkdir(parents=True)
    firmware.write_bytes(b"old")
    result, output, _log = run_build(tmp_path, integration)
    assert result.returncode != 0
    assert result_payload(result)["error"]["code"] == "FIRMWARE_NOT_FRESH"
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "FAIL"


def test_output_receipt_is_exclusive_and_preflight_does_not_build(tmp_path):
    marker = (tmp_path / "spawned").resolve()
    integration, firmware = fixture(tmp_path, f"from pathlib import Path\nPath({str(marker)!r}).write_text('yes')\n")
    output = (tmp_path / "build-receipt.json").resolve()
    output.write_text("existing", encoding="utf-8")
    log = (tmp_path / "build.log").resolve()
    result = subprocess.run([sys.executable, str(SCRIPT), "--integration-receipt", str(integration),
                             "--output-receipt", str(output), "--log", str(log)],
                            text=True, capture_output=True)
    assert result.returncode != 0
    assert result_payload(result)["error"]["code"] == "OUTPUT_RECEIPT_EXISTS"
    assert not marker.exists()
    assert not firmware.exists()


def test_recovers_dead_sdk_lock_owner(tmp_path):
    integration, firmware = fixture(tmp_path)
    lock = integration.parent / "sdk/.hispark_ai_sdk.lock"
    lock.mkdir()
    (lock / "owner.json").write_text(json.dumps({"pid": 2_000_000_000}), encoding="utf-8")
    result, _output, _log = run_build(tmp_path, integration, "--lock-timeout", "1")
    assert result.returncode == 0, result.stderr + result.stdout
    assert firmware.is_file()
    assert not lock.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows process locking makes this POSIX lock handoff test hang")
def test_firmware_baseline_is_captured_only_after_lock_acquisition(tmp_path):
    integration, firmware = fixture(
        tmp_path, "import sys\nassert sys.argv[1:] == ['build', '--clean', 'ws63-liteos-app']\n")
    lock = integration.parent / "sdk/.hispark_ai_sdk.lock"
    lock.mkdir()
    (lock / "owner.json").write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    command, output, _log = command_for(tmp_path, integration, "--lock-timeout", "3")
    env = os.environ.copy()
    env["FBB_CLI"] = str(write_fbb_shim(tmp_path, integration))
    process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=env)
    try:
        time.sleep(0.3)
        firmware.parent.mkdir(parents=True)
        firmware.write_bytes(b"produced-by-prior-lock-owner")
        (lock / "owner.json").unlink()
        lock.rmdir()
        stdout, stderr = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode != 0, stderr + stdout
    assert json.loads(stdout.splitlines()[-1])["error"]["code"] == "FIRMWARE_NOT_FRESH"
    assert json.loads(output.read_text(encoding="utf-8"))["status"] == "FAIL"


def test_mutated_integration_receipt_cannot_produce_pass(tmp_path):
    integration = (tmp_path / "integration.json").resolve()
    # fixture writes the final receipt after constructing this body.
    body = (
        "from pathlib import Path\n"
        f"receipt=Path({str(integration)!r})\n"
        "receipt.write_bytes(receipt.read_bytes() + b'\\n')\n"
    )
    integration, firmware = fixture(tmp_path, body + (
        f"p=Path({str((tmp_path / 'sdk/src/output/ws63/fwpkg/ws63-liteos-app/ws63-liteos-app_all.fwpkg').resolve())!r}); "
        "p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(b'fresh')\n"
    ))
    original_hash = digest(integration)
    result, output, log = run_build(tmp_path, integration)
    assert result.returncode != 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["error"]["code"] == "INTEGRATION_RECEIPT_CHANGED"
    assert payload["integration_receipt_sha256"] == original_hash
    assert payload["returncode"] == 0
    assert payload["timed_out"] is False
    build_index = payload["argv"].index("build")
    assert payload["argv"][build_index:build_index + 2] == ["build", "--clean"]
    assert payload["argv"][-1] == TARGET
    assert payload["environment"]["target"] == TARGET
    assert payload["log"] == str(log)
    assert payload["log_sha256"] == digest(log)
    assert firmware.is_file()


def test_pass_receipt_is_written_while_sdk_lock_is_held(tmp_path, monkeypatch, capsys):
    module = load_module()
    integration, _firmware = fixture(tmp_path)
    output = (tmp_path / "build-receipt.json").resolve()
    log = (tmp_path / "build.log").resolve()
    lock = integration.parent / "sdk/.hispark_ai_sdk.lock"
    original = module.write_receipt_exclusive
    observed = []

    def checked_write(path, payload):
        if payload["status"] == "PASS":
            observed.append(lock.is_dir())
        return original(path, payload)

    monkeypatch.setattr(module, "write_receipt_exclusive", checked_write)
    monkeypatch.setenv("FBB_CLI", str(write_fbb_shim(tmp_path, integration)))
    code = module.main(["--integration-receipt", str(integration),
                        "--output-receipt", str(output), "--log", str(log)])
    capsys.readouterr()
    assert code == 0
    assert observed == [True]
    assert not lock.exists()


@pytest.mark.skipif(os.name == "nt", reason="process-group timeout test is POSIX-specific")
def test_timeout_terminates_descendant_process_tree_and_records_evidence(tmp_path):
    survivor = (tmp_path / "descendant-survived").resolve()
    grandchild_code = (
        "import pathlib,time; time.sleep(1); "
        f"pathlib.Path({str(survivor)!r}).write_text('alive')"
    )
    body = (
        "import subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable, '-c', {grandchild_code!r}])\n"
        "print('parent and descendant started', flush=True)\n"
        "time.sleep(30)\n"
    )
    integration, firmware = fixture(tmp_path, body)
    result, output, log = run_build(tmp_path, integration, "--timeout", "0.25")
    assert result.returncode != 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["error"]["code"] == "BUILD_TIMEOUT"
    assert payload["timed_out"] is True
    assert payload["returncode"] is not None
    build_index = payload["argv"].index("build")
    assert payload["argv"][build_index:build_index + 2] == ["build", "--clean"]
    assert payload["argv"][-1] == TARGET
    assert payload["environment"]["HISPARK_AI_SDK_LOCK"].endswith(".hispark_ai_sdk.lock")
    assert payload["timing"]["started_at_utc"] is not None
    assert payload["log_sha256"] == digest(log)
    assert "parent and descendant started" in log.read_text(encoding="utf-8")
    time.sleep(1.2)
    assert not survivor.exists()
    assert not firmware.exists()
    assert not (integration.parent / "sdk/.hispark_ai_sdk.lock").exists()


def test_owned_process_helper_requests_platform_group_and_tree_cleanup(monkeypatch, tmp_path):
    module = load_module()
    calls = {}

    class FakeProcess:
        pid = 1234
        returncode = -9

        def communicate(self, timeout):
            calls.setdefault("timeouts", []).append(timeout)
            raise subprocess.TimeoutExpired(["fake"], timeout)

    def fake_popen(argv, **kwargs):
        calls["argv"] = argv
        calls["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(module.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(module, "terminate_process_tree",
                        lambda process: calls.setdefault("terminated", process.pid))
    stream = (tmp_path / "helper.log").open("w", encoding="utf-8")
    try:
        returncode, timed_out = module.run_owned_process(
            ["tool", "arg"], tmp_path, {"X": "1"}, stream, 0.5)
    finally:
        stream.close()
    assert (returncode, timed_out) == (-9, True)
    assert calls["terminated"] == 1234
    assert calls["kwargs"]["shell"] is False
    if os.name == "nt":
        assert calls["kwargs"]["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert calls["kwargs"]["start_new_session"] is True
