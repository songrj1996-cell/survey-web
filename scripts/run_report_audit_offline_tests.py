"""Run report-audit tests without real data writes or upstream requests.

Usage: python -B scripts/run_report_audit_offline_tests.py [--suite related]
The guard is a test safeguard for Python operations, not an OS security sandbox.
Each invocation retains its own evidence under .verification/; it never cleans
up an earlier run. Spawned Python workers install the same guard before tests.
"""
from __future__ import annotations

import argparse
import atexit
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid


REPO = Path(__file__).resolve().parents[1]
EVIDENCE = REPO / ".verification" / "postwrite-target-offline" / "validation"
ROOT_ENV = "SURVEY_AUDIT_OFFLINE_ROOT"
_GUARD = None
DEFAULT_TESTS = (
    "tests.test_report_audit_offline_isolation",
    "tests.test_report_audit_target_integration",
)
RELATED_TESTS = DEFAULT_TESTS + (
    "tests.test_report_audit_target_contracts",
    "tests.test_report_audit_target_packing",
    "tests.test_report_audit_target_jobs",
    "tests.test_report_versions",
    "tests.test_report_postwrite_flow",
)
CHANGED_SOURCES = (
    "scripts/run_report_audit_offline_tests.py",
    "tests/test_report_audit_offline_isolation.py",
    "tests/test_report_audit_target_integration.py",
)


class OfflineViolation(PermissionError):
    """A test attempted to leave the approved offline boundary."""


def normalized_path(value):
    path = os.fsdecode(value)
    if os.name == "nt" and path.startswith("\\\\?\\"):
        path = path[4:]
    return Path(path).resolve()


class OfflineGuard:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.blocks = []
        self.writes = set()
        self.expected_depth = 0

    def block(self, event, target):
        self.blocks.append({"event": event, "target": str(target),
                            "expected": self.expected_depth > 0})
        raise OfflineViolation(f"offline guard blocked {event}: {target}")

    @contextmanager
    def expected_block(self):
        self.expected_depth += 1
        try:
            yield
        finally:
            self.expected_depth -= 1

    def check_path(self, event, value, dir_fd=None):
        if isinstance(value, int):
            # Already-open descriptors are checked when their paths are opened.
            return
        if dir_fd not in (None, -1) and not os.path.isabs(value):
            self.block(event, "relative path with dir_fd")
        path = normalized_path(value)
        if not path.is_relative_to(self.root):
            self.block(event, path)
        self.writes.add(str(path))

    def audit(self, event, args):
        if event == "open":
            path, mode, flags = args
            writing = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if writing:
                self.check_path(event, path)
            elif not isinstance(path, int) and Path(os.fsdecode(path)).name == ".env":
                if not Path(os.fsdecode(path)).resolve().is_relative_to(self.root):
                    self.block("dotenv-read", "external .env")
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime"}:
            index = {"os.mkdir": 2, "os.remove": 1, "os.rmdir": 1,
                     "os.chmod": 2, "os.utime": 3}[event]
            self.check_path(event, args[0], args[index] if len(args) > index else None)
        elif event in {"os.rename", "os.link"}:
            self.check_path(event, args[0], args[2] if len(args) > 2 else None)
            self.check_path(event, args[1], args[3] if len(args) > 3 else None)
        elif event == "os.truncate":
            self.check_path(event, args[0])
        elif event in {"os.symlink", "os.system", "os.exec", "os.posix_spawn"}:
            self.block(event, "operation disabled in offline tests")
        elif event == "subprocess.Popen":
            command = args[1]
            # Only this guarded entry point may be started by isolation tests.
            allowed = [[sys.executable, "-B", str(Path(__file__).resolve()), "--probe", name]
                       for name in ("cold-config", "guarded-worker")]
            valid = args[3] is None and any(
                command == subprocess.list2cmdline(candidate) if isinstance(command, str)
                else list(command) == candidate for candidate in allowed)
            if not valid:
                self.block(event, "unguarded subprocess")
        elif event in {"socket.connect", "socket.sendto", "socket.getaddrinfo"}:
            address = args[1] if event != "socket.getaddrinfo" else args[0]
            host = address[0] if isinstance(address, tuple) else address
            # Windows asyncio uses socketpair's local TCP handshake internally.
            frame = sys._getframe(1)
            internal_pair = False
            while frame is not None:
                if (frame.f_globals.get("__name__") == "socket"
                        and frame.f_code.co_name in {"socketpair", "_fallback_socketpair"}):
                    internal_pair = True
                    break
                frame = frame.f_back
            if not (internal_pair and host in {"127.0.0.1", "::1", "localhost"}):
                self.block(event, "network access")

    def snapshot(self):
        return {"pid": os.getpid(), "root": str(self.root), "blocks": self.blocks,
                "unexpected_blocks": sum(not row["expected"] for row in self.blocks),
                "write_paths": sorted(self.writes), "real_http_requests": 0,
                "limits": "Python audit hooks and HTTPX transport guards; not an OS sandbox"}

    def save_evidence(self):
        target = self.root / f"guard-{os.getpid()}.json"
        target.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")


def ensure_offline_environment():
    """Configure the whole process before the first app import; fail closed."""
    global _GUARD
    if _GUARD is not None:
        return _GUARD
    if "app.core.config" in sys.modules:
        raise RuntimeError("offline isolation must be installed before app.core.config is imported")
    inherited = os.environ.get(ROOT_ENV)
    root = Path(inherited).resolve() if inherited else (
        EVIDENCE / uuid.uuid4().hex[:8])
    if root == EVIDENCE.resolve() or not root.is_relative_to(EVIDENCE.resolve()):
        raise RuntimeError("offline evidence root must be a dedicated run under validation/")
    root.mkdir(parents=True, exist_ok=bool(inherited))
    data, temporary = root / "sandbox" / "data", root / "sandbox" / "tmp"
    data.mkdir(parents=True, exist_ok=True)
    temporary.mkdir(parents=True, exist_ok=True)
    os.environ.update({ROOT_ENV: str(root), "DATA_DIR": str(data),
        "TMP": str(temporary), "TEMP": str(temporary), "TMPDIR": str(temporary),
        "INTERVIEW_V2_DATA_DIR": str(data / "interview_v2"),
        "RESEARCH_ASSET_STORAGE_DIR": str(data / "research_assets"),
        "LLM_MODEL_SETTINGS_FILE": str(data / "llm_model_settings.json"),
        "GOOGLE_FORMS_SERVICE_ACCOUNT_FILE": str(data / "synthetic-service-account.json"),
        "LLM_API_KEY": "", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(root / "sandbox" / "pycache"),
        "PYTHON_DOTENV_DISABLED": "1"})
    tempfile.tempdir = str(temporary)
    sys.dont_write_bytecode = True
    _GUARD = OfflineGuard(root)
    sys.addaudithook(_GUARD.audit)
    atexit.register(_GUARD.save_evidence)
    # MockTransport and ASGITransport remain available for offline HTTP tests.
    import httpx
    def denied_sync(*args, **kwargs):
        _GUARD.block("httpx.transport", "real HTTP transport")
    async def denied_async(*args, **kwargs):
        _GUARD.block("httpx.transport", "real HTTP transport")
    httpx.HTTPTransport.handle_request = denied_sync
    httpx.AsyncHTTPTransport.handle_async_request = denied_async
    return _GUARD


def probe(name):
    guard = ensure_offline_environment()
    if name == "cold-config":
        # A fresh process alone is insufficient: prove initialization against
        # an empty synthetic data directory, independent of parent imports.
        cold_data = guard.root / ("cold-" + uuid.uuid4().hex[:8])
        cold_data.mkdir()
        initially_empty = not any(cold_data.iterdir())
        os.environ["DATA_DIR"] = str(cold_data)
        from app.core import config
        from app.storage import history
        from app.storage.prompts import _load_prompts
        from app.storage.settings import _load_app_settings
        _load_prompts()
        _load_app_settings()
        history._load_history()
        return {"initially_empty": initially_empty,
                "data_dir": str(config.DATA_DIR), "history_dir": str(history.DATA_DIR),
                "prompts_exist": Path(config.PROMPTS_FILE).exists(),
                "settings_exist": Path(config.APP_SETTINGS_FILE).exists(),
                "locks_exist": (Path(config.DATA_DIR) / "report_history_locks").is_dir()}
    if name == "guarded-worker":
        return {"root": str(guard.root), "data_dir": os.environ["DATA_DIR"]}
    raise ValueError("unknown offline probe")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("isolation", "related"), default="isolation")
    parser.add_argument("--probe", choices=("cold-config", "guarded-worker"))
    parser.add_argument("--checks", action="store_true", help="also run boundaries and compileall")
    args = parser.parse_args(argv)
    guard = ensure_offline_environment()
    sys.path.insert(0, str(REPO))
    if args.probe:
        print(json.dumps(probe(args.probe), ensure_ascii=False))
        return 0
    names = RELATED_TESTS if args.suite == "related" else DEFAULT_TESTS
    started = time.perf_counter()
    summary = {"started_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
               "operator": "Codex", "suite": args.suite, "modules": list(names),
               "real_http_requests": 0, "real_model_tokens": 0, "checks": {},
               "source_sha256": {path: hashlib.sha256((REPO / path).read_bytes()).hexdigest()
                                 for path in CHANGED_SOURCES}}
    with (guard.root / "tests.log").open("w", encoding="utf-8") as log:
        with redirect_stdout(log), redirect_stderr(log):
            suite = unittest.defaultTestLoader.loadTestsFromNames(names)
            result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
            summary.update(tests_run=result.testsRun, failures=len(result.failures),
                           errors=len(result.errors), skipped=len(result.skipped))
            if args.checks:
                import runpy
                import compileall
                try:
                    runpy.run_path(str(REPO / "scripts" / "check_boundaries.py"), run_name="__main__")
                    summary["checks"]["boundaries"] = True
                except (Exception, SystemExit) as exc:
                    summary["checks"]["boundaries"] = False
                    print("Boundary check failed:", type(exc).__name__)
                prefix = os.environ["PYTHONPYCACHEPREFIX"]
                sys.pycache_prefix = "\\\\?\\" + prefix if os.name == "nt" else prefix
                summary["checks"]["compileall_app"] = compileall.compile_dir(str(REPO / "app"), quiet=1)
                summary["checks"]["compileall_changed"] = all(compileall.compile_file(str(REPO / path), quiet=1)
                    for path in CHANGED_SOURCES)
    summary["checks"]["source_unchanged_during_validation"] = all(
        hashlib.sha256((REPO / path).read_bytes()).hexdigest() == expected
        for path, expected in summary["source_sha256"].items())
    guard.save_evidence()
    evidence = [json.loads(path.read_text(encoding="utf-8")) for path in guard.root.glob("guard-*.json")]
    summary.update(elapsed_seconds=round(time.perf_counter() - started, 3),
                   guard_processes=len(evidence), unexpected_blocks=sum(p["unexpected_blocks"] for p in evidence),
                   expected_blocks=sum(sum(b["expected"] for b in p["blocks"]) for p in evidence),
                   isolation_root=str(guard.root))
    summary["passed"] = (result.wasSuccessful() and not summary["unexpected_blocks"]
                         and all(summary["checks"].values()))
    (guard.root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] else 1


# The canonical import and multiprocessing's reconstructed main share one guard.
if __name__ in {"__main__", "__mp_main__"}:
    sys.modules["scripts.run_report_audit_offline_tests"] = sys.modules[__name__]
if os.environ.get(ROOT_ENV):
    ensure_offline_environment()
if __name__ == "__main__":
    raise SystemExit(main())
