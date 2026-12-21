#!/usr/bin/env python3
"""Flash a receipt-bound WS63 firmware through the hibot fbb CLI.

This training-board helper owns evidence and validation only.  Firmware flashing
is deliberately delegated to ``fbb flash``; no independent flashing runtime is installed,
located, or invoked here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TARGET = "ws63-liteos-app"
FLASH_RECEIPT_KIND = "firmware_flash"
SCHEMA_VERSION = 1


class FlashError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise FlashError("INVALID_" + label.upper(), f"invalid {label}: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise FlashError("INVALID_" + label.upper(), f"{label} must be a JSON object: {path}")
    return value


def absolute_file(value: str, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise FlashError("INVALID_" + label.upper(), f"{label} must be an absolute regular file: {path}")
    return path.resolve()


def resolve_fbb(value: str | None) -> Path:
    selected = value or os.environ.get("FBB_CLI") or shutil.which("fbb")
    if not selected:
        raise FlashError("FBB_NOT_FOUND", "hibot fbb CLI is missing; run hs-dev-env-prep")
    candidate = Path(selected).expanduser()
    path = Path(shutil.which(str(candidate)) or candidate).absolute()
    if not path.is_file():
        raise FlashError("FBB_NOT_FOUND", f"hibot fbb CLI does not exist: {path}")
    return path


def fbb_version(binary: Path) -> str:
    result = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, timeout=20, check=False,
    )
    text = (result.stdout + "\n" + result.stderr).strip()
    if result.returncode != 0:
        raise FlashError("FBB_CHECK_FAILED", text or f"fbb --version exited {result.returncode}")
    return text or "fbb"


def select_port(probe: dict[str, Any], requested: str | None) -> str:
    try:
        probe_time = datetime.fromisoformat(probe["probed_at_utc"].replace("Z", "+00:00"))
        age = datetime.now(timezone.utc) - probe_time
    except (KeyError, AttributeError, ValueError, TypeError) as exc:
        raise FlashError("INVALID_SERIAL_PROBE", "serial probe timestamp is invalid") from exc
    if age < timedelta(0) or age > timedelta(minutes=15):
        raise FlashError("STALE_SERIAL_PROBE", "serial probe must be from the last 15 minutes")
    candidates = probe.get("compatible_candidates")
    if probe.get("schema_version") != 1 or not isinstance(candidates, list):
        raise FlashError("INVALID_SERIAL_PROBE", "compatible serial candidates are missing")
    ports: list[str] = []
    for item in candidates:
        if (not isinstance(item, dict) or item.get("class") != "usb_uart_candidate"
                or not isinstance(item.get("port"), str)):
            raise FlashError("INVALID_SERIAL_PROBE", "invalid serial probe candidate")
        port = item["port"]
        if not re.fullmatch(r"COM[1-9][0-9]*|/dev/(?:tty(?:USB|ACM)[0-9]+|serial/by-(?:id|path)/[^/]+)", port, re.IGNORECASE):
            raise FlashError("INVALID_SERIAL_PROBE", f"unsupported port: {port}")
        ports.append(port)
    ports = list(dict.fromkeys(ports))
    if requested:
        normalized = requested.upper() if os.name == "nt" else requested
        matches = [port for port in ports if (port.upper() if os.name == "nt" else port) == normalized]
        if len(matches) != 1:
            raise FlashError("PORT_MISMATCH", f"requested port is not a unique probe candidate: {requested}")
        return matches[0]
    if len(ports) != 1:
        raise FlashError("SERIAL_PORT_NOT_UNIQUE", "serial probe must contain exactly one compatible port or --port")
    return ports[0]


def validate_receipts(build_path: Path, content_path: Path) -> tuple[dict[str, Any], Path, str]:
    build = read_json(build_path, "firmware_build_receipt")
    content = read_json(content_path, "firmware_content_receipt")
    if build.get("status") != "PASS" or build.get("success") is not True:
        raise FlashError("BUILD_RECEIPT_NOT_PASS", "firmware build receipt is not PASS")
    if content.get("status") != "PASS" or content.get("success") is not True:
        raise FlashError("CONTENT_RECEIPT_NOT_PASS", "firmware content receipt is not PASS")
    if build.get("target") != TARGET or content.get("target") != TARGET:
        raise FlashError("TARGET_MISMATCH", f"both receipts must target {TARGET}")
    identity = build.get("identity")
    if (not isinstance(identity, dict) or identity.get("verification_kind") != "training"
            or content.get("identity") != identity or content.get("build_receipt") != str(build_path)
            or content.get("build_receipt_sha256") != sha256(build_path)):
        raise FlashError("FIRMWARE_EVIDENCE_MISMATCH", "content receipt must bind the same training build")
    firmware_value = build.get("firmware")
    if not isinstance(firmware_value, str):
        raise FlashError("FIRMWARE_MISSING", "firmware path is missing from build receipt")
    firmware = absolute_file(firmware_value, "firmware")
    digest = sha256(firmware)
    if build.get("firmware_sha256") != digest or content.get("firmware_sha256") != digest:
        raise FlashError("FIRMWARE_EVIDENCE_MISMATCH", "firmware hash does not match receipts")
    if content.get("firmware") != str(firmware):
        raise FlashError("FIRMWARE_EVIDENCE_MISMATCH", "content receipt firmware path disagrees")
    return build, firmware, digest


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_receipt(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--firmware-build-receipt", required=True)
    parser.add_argument("--firmware-content-receipt", required=True)
    parser.add_argument("--serial-probe", required=True)
    parser.add_argument("--output-receipt", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--port")
    parser.add_argument("--fbb")
    parser.add_argument("--fbb-target", default=TARGET)
    parser.add_argument("--sdk-root")
    parser.add_argument("--timeout", type=float, default=300.0)
    args = parser.parse_args(argv)

    output = Path(args.output_receipt).expanduser().resolve()
    log = Path(args.log).expanduser().resolve()
    started = now()
    started_monotonic = time.monotonic()
    state: dict[str, Any] = {
        "status": "FAIL", "success": False, "error": None, "target": args.fbb_target,
        "identity": None, "tool_version": None, "executable": None,
        "executable_sha256": None, "argv": None, "command": None, "port": None,
        "firmware": None, "firmware_sha256": None,
        "firmware_build_receipt": None, "firmware_build_receipt_sha256": None,
        "firmware_content_receipt": None, "firmware_content_receipt_sha256": None,
        "serial_probe": None, "serial_probe_sha256": None, "cwd": None,
        "started_at_utc": started, "ended_at_utc": None, "returncode": None,
        "timed_out": False, "log": str(log), "fbb_cli": None,
    }
    try:
        if args.fbb_target != TARGET:
            raise FlashError("TARGET_MISMATCH", f"only {TARGET} is supported by this board adapter")
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise FlashError("INVALID_TIMEOUT", "timeout must be positive")
        if output.exists() or log.exists():
            raise FlashError("OUTPUT_EXISTS", "output receipt and log paths must be new")
        build_path = absolute_file(args.firmware_build_receipt, "firmware_build_receipt")
        content_path = absolute_file(args.firmware_content_receipt, "firmware_content_receipt")
        probe_path = absolute_file(args.serial_probe, "serial_probe")
        for key, path in (("firmware_build_receipt", build_path),
                          ("firmware_content_receipt", content_path), ("serial_probe", probe_path)):
            state[key], state[key + "_sha256"] = str(path), sha256(path)
        build, firmware, firmware_hash = validate_receipts(build_path, content_path)
        port = select_port(read_json(probe_path, "serial_probe"), args.port)
        root = build.get("sdk_root")
        if not isinstance(root, str) or not Path(root).is_absolute():
            raise FlashError("INVALID_SDK_ROOT", "build receipt has no absolute SDK root")
        cwd = (Path(root) / "src").resolve()
        if (not cwd.is_dir() or (args.sdk_root and Path(args.sdk_root).expanduser().resolve() != cwd)
                or firmware != cwd / "output/ws63/fwpkg" / TARGET / f"{TARGET}_all.fwpkg"):
            raise FlashError("INVALID_SDK_ROOT", "SDK src and target package must match the build receipt")
        fbb = resolve_fbb(args.fbb)
        version = fbb_version(fbb)
        command = [str(fbb), "flash", TARGET, "--file", str(firmware), "--chip", "ws63",
                   "--port", port, "--sdk-dir", str(cwd), "--json-summary"]
        env = os.environ.copy()
        env.update(FBB_CLI=str(fbb), FBB_SDK_DIR=str(cwd))
        state["cwd"] = str(cwd)
        state.update(identity=build.get("identity"), tool_version="fbb", executable=str(fbb),
                     executable_sha256=sha256(fbb), argv=command, command=command, port=port,
                     firmware=str(firmware), firmware_sha256=firmware_hash, fbb_cli=str(fbb))
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("x", encoding="utf-8") as stream:
            stream.write("INFO tool=hibot-fbb version=" + version.replace("\n", " ") + "\n")
            stream.write("INFO cwd=" + str(cwd or Path.cwd()) + "\n")
            stream.write("INFO command=" + json.dumps(command, ensure_ascii=False) + "\n")
            stream.flush()
            try:
                proc = subprocess.run(command, cwd=str(cwd) if cwd else None, env=env,
                                      stdout=stream, stderr=subprocess.STDOUT,
                                      timeout=args.timeout, check=False)
            except subprocess.TimeoutExpired as exc:
                state["timed_out"] = True
                raise FlashError("FLASH_TIMEOUT", f"fbb flash timed out after {args.timeout:g}s") from exc
            state["returncode"] = int(proc.returncode)
        lines = log.read_text(encoding="utf-8", errors="replace").rstrip().splitlines()
        try:
            summary = json.loads(lines[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise FlashError("FLASH_SUMMARY_MISSING", "fbb flash did not emit a final JSON summary") from exc
        if not isinstance(summary, dict) or not isinstance(summary.get("success"), bool):
            raise FlashError("FBB_INVALID_OUTPUT", "fbb flash did not emit a valid summary")
        state["fbb_summary"] = summary
        if state["returncode"] != 0 or summary["success"] is not True:
            error = summary.get("error") if isinstance(summary.get("error"), dict) else {}
            raise FlashError(str(error.get("code", "FLASH_FAILED")), str(error.get("message", "fbb flash reported failure")))
        if (("fwpkg" in summary and (not isinstance(summary["fwpkg"], str) or Path(summary["fwpkg"]).resolve() != firmware))
                or sha256(firmware) != firmware_hash
                or any(sha256(path) != state[key + "_sha256"] for key, path in (
                    ("firmware_build_receipt", build_path), ("firmware_content_receipt", content_path),
                    ("serial_probe", probe_path)))):
            raise FlashError("FIRMWARE_EVIDENCE_MISMATCH", "firmware or linked evidence changed during flash")
        state.update(status="PASS", success=True)
        completed_at = now()
        payload = {"schema_version": SCHEMA_VERSION, "kind": FLASH_RECEIPT_KIND, **state,
                   "ended_at_utc": completed_at, "completed_at_utc": completed_at,
                   "duration_seconds": time.monotonic() - started_monotonic,
                   "log_sha256": sha256(log)}
        write_receipt(output, payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except (FlashError, OSError, subprocess.SubprocessError) as exc:
        state["error"] = {"code": exc.code if isinstance(exc, FlashError) else "IO_ERROR", "message": str(exc)}
        state["ended_at_utc"] = now()
        if log.is_file():
            state["log_sha256"] = sha256(log)
        payload = {"schema_version": SCHEMA_VERSION, "kind": FLASH_RECEIPT_KIND, **state,
                   "completed_at_utc": state["ended_at_utc"],
                   "duration_seconds": time.monotonic() - started_monotonic}
        try:
            write_receipt(output, payload)
        except FileExistsError:
            pass
        print(json.dumps(payload, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
