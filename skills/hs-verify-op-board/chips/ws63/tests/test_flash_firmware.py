import hashlib
import importlib.util
import json
import os
from types import SimpleNamespace
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/flash_firmware.py"
TARGET = "ws63-liteos-app"
IDENTITY = {
    "verification_kind": "training", "operator": "Op", "case_id": "tc1",
    "framework": None, "mode": "fp32", "train_mode": None, "run_id": None,
}


def load_module():
    name = f"flash_firmware_under_test_{os.urandom(5).hex()}"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evidence(tmp_path: Path, *, candidates=None, age=0):
    sdk_root = (tmp_path / "sdk").resolve()
    sdk_src = sdk_root / "src"
    firmware = sdk_src / "output/ws63/fwpkg/ws63-liteos-app/ws63-liteos-app_all.fwpkg"
    firmware.parent.mkdir(parents=True)
    firmware.write_bytes(b"firmware")
    build = (tmp_path / "build.json").resolve()
    build.write_text(json.dumps({
        "status": "PASS", "success": True, "target": TARGET,
        "sdk_root": str(sdk_root), "firmware": str(firmware),
        "firmware_sha256": digest(firmware), "identity": IDENTITY,
    }), encoding="utf-8")
    content = (tmp_path / "content.json").resolve()
    content.write_text(json.dumps({
        "status": "PASS", "success": True, "target": TARGET,
        "firmware": str(firmware), "firmware_sha256": digest(firmware),
        "identity": IDENTITY, "build_receipt": str(build),
        "build_receipt_sha256": digest(build),
    }), encoding="utf-8")
    candidates = candidates if candidates is not None else [{
        "port": "COM12", "class": "usb_uart_candidate", "evidence": ["CH340"],
    }]
    probe = (tmp_path / "probe.json").resolve()
    probe.write_text(json.dumps({
        "schema_version": 1,
        "probed_at_utc": (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat(),
        "unique_compatible": len(candidates) == 1,
        "compatible_candidates": candidates,
    }), encoding="utf-8")
    return firmware, build, content, probe, sdk_src


def args(tmp_path, build, content, probe, *extra):
    return [
        "--firmware-build-receipt", str(build),
        "--firmware-content-receipt", str(content),
        "--serial-probe", str(probe),
        "--output-receipt", str((tmp_path / "flash.json").resolve()),
        "--log", str((tmp_path / "flash.log").resolve()), *extra,
    ]


def install_fbb(monkeypatch, module, tmp_path, *, summary=None, returncode=0, timed_out=False):
    executable = (tmp_path / "fbb.exe").resolve()
    executable.write_bytes(b"fbb")
    monkeypatch.setenv("FBB_CLI", str(executable))
    monkeypatch.setattr(module, "fbb_version", lambda binary: "fbb 1.3.0")
    if summary is None:
        firmware = next(tmp_path.rglob("*_all.fwpkg"))
        summary = {
            "verb": "flash", "schema_version": 1, "success": True,
            "target": TARGET, "chip": "ws63", "port": "COM12",
            "baud": 921600, "fwpkg": str(firmware), "burned_sections": 7,
            "error": None,
        }
    calls = {}
    def fake_run(argv, *, cwd, env, stdout, stderr, timeout, check):
        calls.update(argv=argv, cwd=cwd, env=env, timeout=timeout)
        if timed_out:
            raise module.subprocess.TimeoutExpired(argv, timeout)
        stdout.write(json.dumps(summary) + "\n")
        return SimpleNamespace(returncode=returncode)
    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return calls


def invoke(module, argv, capsys):
    code = module.main(argv)
    lines = capsys.readouterr().out.splitlines()
    return code, lines, json.loads(lines[-1])


def test_flash_uses_fbb_with_exact_firmware_and_receipt_chain(monkeypatch, tmp_path, capsys):
    module = load_module()
    firmware, build, content, probe, sdk_src = evidence(tmp_path)
    calls = install_fbb(monkeypatch, module, tmp_path)
    code, lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 0
    assert payload["kind"] == "firmware_flash" and payload["tool_version"] == "fbb"
    assert payload["completed_at_utc"] == payload["ended_at_utc"]
    assert payload["cwd"] == str(sdk_src)
    assert calls["env"]["FBB_SDK_DIR"] == str(sdk_src)
    assert calls["argv"] == [
        str((tmp_path / "fbb.exe").resolve()), "flash", TARGET,
        "--file", str(firmware), "--chip", "ws63", "--port", "COM12",
        "--sdk-dir", str(sdk_src), "--json-summary",
    ]
    assert payload["firmware_build_receipt_sha256"] == digest(build)
    assert payload["firmware_content_receipt_sha256"] == digest(content)

def test_fbb_summary_success_is_authoritative_even_zero_sections(monkeypatch, tmp_path, capsys):
    module = load_module()
    firmware, build, content, probe, _ = evidence(tmp_path)
    summary = {"verb": "flash", "schema_version": 1, "success": True,
               "port": "COM12", "fwpkg": str(firmware), "burned_sections": 0}
    install_fbb(monkeypatch, module, tmp_path, summary=summary)
    code, _lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 0 and payload["status"] == "PASS"


def test_fbb_error_code_is_preserved(monkeypatch, tmp_path, capsys):
    module = load_module()
    firmware, build, content, probe, _ = evidence(tmp_path)
    summary = {"verb": "flash", "schema_version": 1, "success": False,
               "port": "COM12", "fwpkg": str(firmware),
               "error": {"code": "PORT_BUSY", "message": "busy"}}
    install_fbb(monkeypatch, module, tmp_path, summary=summary, returncode=1)
    code, lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 1
    assert payload["error"]["code"] == "PORT_BUSY"


def test_fbb_invalid_final_json_fails(monkeypatch, tmp_path, capsys):
    module = load_module()
    _firmware, build, content, probe, _ = evidence(tmp_path)
    install_fbb(monkeypatch, module, tmp_path, summary={"wrong": True})
    code, _lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 1
    assert payload["error"]["code"] == "FBB_INVALID_OUTPUT"


def test_missing_fbb_reports_hibot_prerequisite(monkeypatch, tmp_path, capsys):
    module = load_module()
    _firmware, build, content, probe, _ = evidence(tmp_path)
    monkeypatch.setenv("FBB_CLI", str(tmp_path / "missing-fbb"))
    code, _, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 1 and payload["error"]["code"] == "FBB_NOT_FOUND"


def test_requested_port_selects_one_ambiguous_candidate(monkeypatch, tmp_path, capsys):
    module = load_module()
    candidates = [{"port": p, "class": "usb_uart_candidate"} for p in ("COM11", "COM12")]
    firmware, build, content, probe, _ = evidence(tmp_path, candidates=candidates)
    calls = install_fbb(monkeypatch, module, tmp_path, summary={"success": True, "port": "COM11"})
    code, _lines, _payload = invoke(module, args(tmp_path, build, content, probe,
                                                  "--port", "COM11"), capsys)
    assert code == 0 and "COM11" in calls["argv"]


def test_stale_probe_fails_before_fbb(monkeypatch, tmp_path, capsys):
    module = load_module()
    _firmware, build, content, probe, _ = evidence(tmp_path, age=3600)
    monkeypatch.setattr(module, "resolve_fbb", lambda *_: pytest.fail("must not invoke fbb"))
    code, _lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 1 and payload["error"]["code"] == "STALE_SERIAL_PROBE"


def test_firmware_hash_mismatch_fails_before_fbb(monkeypatch, tmp_path, capsys):
    module = load_module()
    firmware, build, content, probe, _ = evidence(tmp_path)
    firmware.write_bytes(b"tampered")
    monkeypatch.setattr(module, "resolve_fbb", lambda *_: pytest.fail("must not invoke fbb"))
    code, _lines, payload = invoke(module, args(tmp_path, build, content, probe), capsys)
    assert code == 1 and payload["error"]["code"] == "FIRMWARE_EVIDENCE_MISMATCH"


@pytest.mark.parametrize("timeout", ["nan", "inf", "0", "-1"])
def test_timeout_is_positive_finite(timeout, tmp_path, capsys):
    module = load_module()
    _firmware, build, content, probe, _ = evidence(tmp_path)
    code, _lines, payload = invoke(module, args(tmp_path, build, content, probe,
                                                 "--timeout", timeout), capsys)
    assert code == 1 and payload["error"]["code"] == "INVALID_TIMEOUT"
