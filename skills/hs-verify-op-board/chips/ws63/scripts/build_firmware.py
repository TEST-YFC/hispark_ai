#!/usr/bin/env python3
"""Build the fixed WS63 firmware target from an SDK integration receipt."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import shutil
from pathlib import Path
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any
import uuid


TARGET = "ws63-liteos-app"
FIRMWARE_RELATIVE = Path("src/output/ws63/fwpkg/ws63-liteos-app/ws63-liteos-app_all.fwpkg")
ENVIRONMENT_FIELDS = (
    "FIRMWARE_SDK_ROOT",
    "target",
    "ENABLE_AI_CUSTOM_SAMPLE",
    "AI_CUSTOM_SAMPLE_DIR",
    "AI_MCU_MODEL_VARIANT",
    "HISPARK_AI_SDK_LOCK",
)
SCHEMA_VERSION = 1
RECEIPT_KIND = "firmware_build"
PROCESS_CLEANUP_TIMEOUT = 5.0


class BuildError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def resolve_fbb() -> Path:
    selected = os.environ.get("FBB_CLI") or shutil.which("fbb")
    if not selected:
        raise BuildError("FBB_NOT_FOUND", "hibot fbb CLI is missing; run hs-dev-env-prep")
    candidate = Path(selected).expanduser()
    path = Path(shutil.which(str(candidate)) or candidate).absolute()
    if not path.is_file():
        raise BuildError("FBB_NOT_FOUND", f"hibot fbb CLI does not exist: {path}")
    return path


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON member: {key}")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def load_json_bytes(path: Path, label: str) -> tuple[dict[str, Any], bytes, str]:
    """Read once, strictly parse exactly those bytes, and hash the same bytes."""
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object,
                           parse_constant=_constant)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise BuildError(f"INVALID_{label.upper()}", f"invalid {label}: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise BuildError(f"INVALID_{label.upper()}", f"{label} root must be an object: {path}")
    return value, raw, hashlib.sha256(raw).hexdigest()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def absolute_file(value: str, label: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise BuildError(f"INVALID_{label.upper()}", f"{label} must be an absolute file: {path}")
    return path.resolve()


def validate_hash_map(root: Path, values: Any, label: str) -> None:
    if not isinstance(values, dict) or not values:
        raise BuildError(f"INVALID_{label.upper()}", f"{label} hashes are missing")
    for relative, expected in values.items():
        if not isinstance(relative, str) or not isinstance(expected, str):
            raise BuildError(f"INVALID_{label.upper()}", f"invalid {label} hash entry")
        path = (root / relative).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise BuildError(f"INVALID_{label.upper()}", f"{label} path escapes root: {relative}") from exc
        if not path.is_file() or sha256(path) != expected:
            raise BuildError(f"{label.upper()}_HASH_MISMATCH", f"{label} hash mismatch: {path}")


def _pid_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError):
        return False
    except OSError as exc:
        return exc.errno not in (errno.ESRCH, errno.EINVAL)
    return True


class SdkLock:
    """Bounded directory lock compatible with integrate_sdk.py, with dead-owner recovery."""

    def __init__(self, path: Path, timeout: float):
        self.path = path
        self.owner = path / "owner.json"
        self.timeout = timeout
        self.token = uuid.uuid4().hex
        self.acquired = False

    def _remove_dead_owner(self) -> bool:
        try:
            owner = json.loads(self.owner.read_text(encoding="utf-8-sig"))
            if not isinstance(owner, dict) or _pid_alive(owner.get("pid")):
                return False
            self.owner.unlink(missing_ok=True)
            self.path.rmdir()
            return True
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            return False

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                self.path.mkdir()
            except FileExistsError:
                if self._remove_dead_owner():
                    continue
                if time.monotonic() >= deadline:
                    raise BuildError("SDK_LOCK_TIMEOUT", f"SDK lock is busy: {self.path}")
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
                continue
            try:
                self.owner.write_text(
                    json.dumps({"pid": os.getpid(), "token": self.token}, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                try:
                    self.path.rmdir()
                except OSError:
                    pass
                raise
            self.acquired = True
            return

    def release(self) -> None:
        if not self.acquired:
            return
        try:
            owner = json.loads(self.owner.read_text(encoding="utf-8-sig"))
            if (isinstance(owner, dict) and owner.get("pid") == os.getpid()
                    and owner.get("token") == self.token):
                self.owner.unlink()
                self.path.rmdir()
        except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
            pass
        self.acquired = False

    def __enter__(self) -> "SdkLock":
        self.acquire()
        return self

    def __exit__(self, *_args: object) -> None:
        self.release()


def validate_integration(
    path: Path,
) -> tuple[dict[str, Any], bytes, str, Path, Path, dict[str, str], Path]:
    receipt, receipt_bytes, receipt_hash = load_json_bytes(path, "integration_receipt")
    if receipt.get("target") != TARGET:
        raise BuildError("TARGET_MISMATCH", f"integration target must be {TARGET}")
    if receipt.get("verification_kind") != "training":
        raise BuildError("VERIFICATION_KIND_MISMATCH", "this adapter only builds training firmware")
    sdk_text = receipt.get("sdk_root")
    if not isinstance(sdk_text, str):
        raise BuildError("INVALID_INTEGRATION_RECEIPT", "sdk_root is missing")
    sdk_root = Path(sdk_text)
    if not sdk_root.is_absolute() or not sdk_root.is_dir():
        raise BuildError("INVALID_SDK_ROOT", f"SDK root must be an absolute directory: {sdk_root}")
    sdk_root = sdk_root.resolve()
    build_script = sdk_root / "src/build.py"
    if receipt.get("build_script") != str(build_script) or not build_script.is_file():
        raise BuildError("INVALID_BUILD_SCRIPT", f"receipt must identify SDK build script: {build_script}")

    sample_text = receipt.get("sample")
    if not isinstance(sample_text, str):
        raise BuildError("INVALID_SAMPLE", "sample path is missing")
    sample = Path(sample_text)
    if not sample.is_absolute() or not sample.is_dir():
        raise BuildError("INVALID_SAMPLE", f"sample must be an absolute directory: {sample}")
    sample = sample.resolve()
    validate_hash_map(sample, receipt.get("sample_files"), "sample")

    lib_text = receipt.get("model_lib_dir")
    if not isinstance(lib_text, str):
        raise BuildError("INVALID_ARCHIVES", "model_lib_dir is missing")
    lib_dir = Path(lib_text)
    if not lib_dir.is_absolute() or not lib_dir.is_dir():
        raise BuildError("INVALID_ARCHIVES", f"model_lib_dir must be an absolute directory: {lib_dir}")
    lib_dir = lib_dir.resolve()
    archives = receipt.get("archives")
    if not isinstance(archives, dict) or set(archives) != {"libmicro_runtime.a", "libnet.a"}:
        raise BuildError("INVALID_ARCHIVES", "exact archive hash set is required")
    validate_hash_map(lib_dir, archives, "archive")

    variant = receipt.get("variant")
    if not isinstance(variant, str) or not variant:
        raise BuildError("INVALID_ENVIRONMENT", "variant is missing")
    lock = (sdk_root / ".hispark_ai_sdk.lock").resolve()
    expected_environment = {
        "FIRMWARE_SDK_ROOT": sdk_text,
        "target": TARGET,
        "ENABLE_AI_CUSTOM_SAMPLE": "y",
        "AI_CUSTOM_SAMPLE_DIR": str(sample),
        "AI_MCU_MODEL_VARIANT": variant,
        "HISPARK_AI_SDK_LOCK": str(lock),
    }
    source_env = receipt.get("environment")
    if not isinstance(source_env, dict):
        raise BuildError("INVALID_ENVIRONMENT", "integration environment is missing")
    for key in ENVIRONMENT_FIELDS:
        if source_env.get(key) != expected_environment[key]:
            code = "INVALID_SDK_LOCK" if key == "HISPARK_AI_SDK_LOCK" else "INVALID_ENVIRONMENT"
            raise BuildError(code, f"integration environment has invalid {key}")
    return receipt, receipt_bytes, receipt_hash, sdk_root, build_script, expected_environment, lock


def ensure_receipt_unchanged(path: Path, expected: bytes) -> None:
    try:
        current = path.read_bytes()
    except OSError as exc:
        raise BuildError("INTEGRATION_RECEIPT_CHANGED",
                         f"integration receipt became unreadable: {path}: {exc}") from exc
    if current != expected:
        raise BuildError("INTEGRATION_RECEIPT_CHANGED",
                         f"integration receipt changed during build: {path}")


def _wait_after_kill(process: subprocess.Popen[Any]) -> None:
    try:
        process.communicate(timeout=PROCESS_CLEANUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.communicate(timeout=PROCESS_CLEANUP_TIMEOUT)
        except subprocess.TimeoutExpired as exc:
            raise BuildError("PROCESS_CLEANUP_FAILED",
                             f"build process {process.pid} did not terminate") from exc


def terminate_process_tree(process: subprocess.Popen[Any]) -> None:
    """Terminate the entire owned process tree and reap the direct child."""
    if os.name == "nt":
        taskkill_succeeded = False
        try:
            killer = subprocess.Popen(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
            )
            try:
                killer.communicate(timeout=PROCESS_CLEANUP_TIMEOUT)
            except subprocess.TimeoutExpired:
                killer.kill()
                killer.communicate(timeout=PROCESS_CLEANUP_TIMEOUT)
            taskkill_succeeded = killer.returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
        if not taskkill_succeeded and process.poll() is None:
            process.kill()
        _wait_after_kill(process)
        return

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.communicate(timeout=PROCESS_CLEANUP_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass
    # The group can outlive its leader, so force-kill it even if the leader exited.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    _wait_after_kill(process)


def run_owned_process(
    argv: list[str], cwd: Path, env: dict[str, str], stream: Any, timeout: float,
) -> tuple[int, bool]:
    """Run a command in an owned process group and clean up its whole tree on timeout."""
    options: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdout": stream,
        "stderr": subprocess.STDOUT,
        "shell": False,
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    process = subprocess.Popen(argv, **options)
    try:
        process.communicate(timeout=timeout)
        return int(process.returncode), False
    except subprocess.TimeoutExpired:
        terminate_process_tree(process)
        stream.write(f"\nBUILD_TIMEOUT: terminated process tree rooted at PID {process.pid}\n")
        stream.flush()
        return int(process.returncode), True


def write_receipt_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except FileExistsError as exc:
        raise BuildError("OUTPUT_RECEIPT_EXISTS", f"output receipt already exists: {path}") from exc


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _evidence_payload(
    *, status: str, integration_path: Path | None, integration_hash: str | None,
    sdk_root: Path | None, build_script: Path | None, argv_child: list[str] | None,
    build_env: dict[str, str] | None, started_at: str | None,
    completed_at: str, duration: float | None, returncode: int | None,
    timed_out: bool, log: Path | None, error: dict[str, str] | None,
) -> dict[str, Any]:
    log_exists = log is not None and log.is_file()
    timing = {
        "started_at_utc": started_at,
        "completed_at_utc": completed_at,
        "duration_seconds": duration,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": RECEIPT_KIND,
        "status": status,
        "success": status == "PASS",
        "target": TARGET,
        "integration_receipt": str(integration_path) if integration_path else None,
        "integration_receipt_sha256": integration_hash,
        "sdk_root": str(sdk_root) if sdk_root else None,
        "build_script": str(build_script) if build_script else None,
        "fbb_cli": (argv_child[0] if argv_child else None),
        "argv": argv_child,
        "cwd": str(build_script.parent) if build_script else None,
        "environment": build_env,
        "timing": timing,
        **timing,
        "returncode": returncode,
        "timed_out": timed_out,
        "log": str(log) if log else None,
        "log_sha256": sha256(log) if log_exists else None,
        "log_size": log.stat().st_size if log_exists else None,
        "error": error,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--integration-receipt", required=True)
    parser.add_argument("--output-receipt", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--lock-timeout", type=float, default=300.0)
    args = parser.parse_args(argv)

    output: Path | None = None
    log: Path | None = None
    integration_path: Path | None = None
    integration_hash: str | None = None
    sdk_root: Path | None = None
    build_script: Path | None = None
    build_env: dict[str, str] | None = None
    argv_child: list[str] | None = None
    started_at: str | None = None
    started_monotonic: float | None = None
    returncode: int | None = None
    timed_out = False
    try:
        if (not math.isfinite(args.timeout) or not math.isfinite(args.lock_timeout)
                or args.timeout <= 0 or args.lock_timeout <= 0):
            raise BuildError("INVALID_TIMEOUT", "timeouts must be finite and positive")
        integration_path = absolute_file(args.integration_receipt, "integration_receipt")
        output = Path(args.output_receipt)
        log = Path(args.log)
        if not output.is_absolute() or not log.is_absolute():
            raise BuildError("PATH_NOT_ABSOLUTE", "output receipt and log must be absolute paths")
        output = output.resolve()
        log = log.resolve()
        if output == log:
            raise BuildError("OUTPUT_PATH_COLLISION", "output receipt and log must differ")
        if output.exists():
            raise BuildError("OUTPUT_RECEIPT_EXISTS", f"output receipt already exists: {output}")
        if log.exists():
            raise BuildError("LOG_EXISTS", f"log already exists: {log}")
        (receipt, receipt_bytes, integration_hash, sdk_root, build_script,
         build_env, lock_path) = validate_integration(integration_path)
        firmware = (sdk_root / FIRMWARE_RELATIVE).resolve()
        child_env = os.environ.copy()
        # Assignment of every protocol field prevents stale ambient values surviving.
        for key in ENVIRONMENT_FIELDS:
            child_env[key] = build_env[key]
        fbb_cli = resolve_fbb()
        build_env.update(FBB_CLI=str(fbb_cli), FBB_SDK_DIR=str(sdk_root / "src"))
        child_env.update(build_env)
        argv_child = [str(fbb_cli), "build", "--clean", TARGET]
        log.parent.mkdir(parents=True, exist_ok=True)

        with SdkLock(lock_path, args.lock_timeout):
            # Validation happens before locking to discover the lock path. Recheck on entry
            # so no bytes changed while this process waited for the lock.
            ensure_receipt_unchanged(integration_path, receipt_bytes)
            before = None
            if firmware.exists():
                stat = firmware.stat()
                before = (stat.st_mtime_ns, stat.st_size, sha256(firmware))
            started_at = _utc_now()
            started_ns = time.time_ns()
            started_monotonic = time.monotonic()
            with log.open("x", encoding="utf-8") as stream:
                stream.write("argv=" + json.dumps(argv_child, ensure_ascii=False) + "\n")
                stream.flush()
                returncode, timed_out = run_owned_process(
                    argv_child, sdk_root / "src", child_env, stream, args.timeout)
            if timed_out:
                raise BuildError("BUILD_TIMEOUT", f"firmware build timed out after {args.timeout}s")
            if returncode != 0:
                raise BuildError("BUILD_FAILED", f"SDK build exited with {returncode}")
            if not firmware.is_file() or firmware.stat().st_size == 0:
                raise BuildError("FIRMWARE_MISSING", f"expected firmware was not produced: {firmware}")
            stat = firmware.stat()
            current_hash = sha256(firmware)
            current = (stat.st_mtime_ns, stat.st_size, current_hash)
            if current == before or stat.st_mtime_ns < started_ns:
                raise BuildError("FIRMWARE_NOT_FRESH",
                                 f"firmware was not newly produced or updated: {firmware}")
            # Bind the PASS receipt to the exact bytes parsed before the build.
            ensure_receipt_unchanged(integration_path, receipt_bytes)
            completed_at = _utc_now()
            duration = time.monotonic() - started_monotonic
            final = _evidence_payload(
                status="PASS", integration_path=integration_path,
                integration_hash=integration_hash, sdk_root=sdk_root,
                build_script=build_script, argv_child=argv_child,
                build_env=build_env, started_at=started_at,
                completed_at=completed_at, duration=duration,
                returncode=returncode, timed_out=timed_out, log=log, error=None,
            )
            final.update({
                "firmware": str(firmware),
                "firmware_sha256": current_hash,
                "firmware_size": stat.st_size,
                "firmware_mtime_ns": stat.st_mtime_ns,
                "identity": {key: receipt.get(key) for key in (
                    "verification_kind", "operator", "case_id", "framework", "mode",
                    "train_mode", "run_id", "model_sha256", "training_config_sha256",
                    "variant")},
            })
            # The SDK lock remains held through this exclusive PASS receipt write.
            write_receipt_exclusive(output, final)
        print(json.dumps(final, ensure_ascii=False))
        return 0
    except (BuildError, OSError, subprocess.SubprocessError) as exc:
        code = exc.code if isinstance(exc, BuildError) else "IO_ERROR"
        completed_at = _utc_now()
        duration = (time.monotonic() - started_monotonic
                    if started_monotonic is not None else None)
        final = _evidence_payload(
            status="FAIL", integration_path=integration_path,
            integration_hash=integration_hash, sdk_root=sdk_root,
            build_script=build_script, argv_child=argv_child,
            build_env=build_env, started_at=started_at,
            completed_at=completed_at, duration=duration,
            returncode=returncode, timed_out=timed_out, log=log,
            error={"code": code, "message": str(exc)},
        )
        if output is None:
            candidate = Path(args.output_receipt)
            if candidate.is_absolute() and not candidate.exists():
                output = candidate.resolve()
        if output is not None and not output.exists():
            try:
                write_receipt_exclusive(output, final)
            except (BuildError, OSError):
                pass
        print(json.dumps(final, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
