"""Thin wrappers around bin/minivm and the optimizer under test."""
import json
import os
import shlex
import subprocess
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _find_vm():
    """Prefer the native binary (same selection as bin/minivm) to skip the launcher's overhead."""
    import platform
    sysname = {"darwin": "macos", "linux": "linux", "windows": "windows"}.get(platform.system().lower())
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        platform.machine().lower())
    if sysname and arch:
        cand = os.path.join(ROOT, "bin", "minivm-%s-%s%s" % (sysname, arch, ".exe" if sysname == "windows" else ""))
        if os.access(cand, os.X_OK):
            try:  # a bare run prints usage (exit 2); OSError means the binary can't be exec'd directly
                import subprocess as sp
                sp.run([cand], capture_output=True, timeout=10)
                return cand
            except Exception:
                pass
    return os.path.join(ROOT, "bin", "minivm")


MINIVM = _find_vm()
VM_TIMEOUT = 30
OPT_TIMEOUT = 1.5


def run_vm(program_path, data_path):
    """Return ('ok', parsed_result) or ('err', message)."""
    from compare import parse_result
    try:
        p = subprocess.run([MINIVM, program_path, data_path], capture_output=True,
                           timeout=VM_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "err", "minivm timeout"
    if p.returncode != 0:
        return "err", p.stderr.decode("utf-8", "replace").strip()[:500]
    try:
        return "ok", parse_result(p.stdout.decode("utf-8"))
    except Exception as e:  # noqa
        return "err", "unparseable minivm output: %s" % e


def vm_schema(data_path):
    p = subprocess.run([MINIVM, "--schema", data_path], capture_output=True, timeout=VM_TIMEOUT)
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8")


def run_optimizer(optimizer, program_path, schema_path):
    """Return (status, text, seconds): status in ok|timeout|crash|empty."""
    cmd = shlex.split(optimizer) + [program_path, schema_path]
    last = None
    for attempt in range(2):  # one retry so CPU contention can't cause a false timeout
        t0 = time.time()
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=OPT_TIMEOUT)
        except subprocess.TimeoutExpired:
            last = ("timeout", "optimizer exceeded %.1fs" % OPT_TIMEOUT, time.time() - t0)
            continue
        except OSError as e:
            return "crash", "cannot execute optimizer: %s" % e, 0.0
        dt = time.time() - t0
        if p.returncode != 0:
            return "crash", "optimizer exit %d: %s" % (
                p.returncode, p.stderr.decode("utf-8", "replace").strip()[:300]), dt
        out = p.stdout.decode("utf-8", "replace")
        if not out.strip():
            return "empty", "optimizer printed nothing", dt
        return "ok", out, dt
    return last
