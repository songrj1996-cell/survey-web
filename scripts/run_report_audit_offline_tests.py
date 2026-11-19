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
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import io
import tarfile
import time
import unittest
import uuid


REPO = Path(__file__).resolve().parents[1]
SOURCE_REPO = Path(os.environ.get("SURVEY_AUDIT_M1_SOURCE_ROOT", str(REPO))).resolve()
M2_WORK_ITEM = os.environ.get("SURVEY_AUDIT_M2_WORK_ITEM", "")
M2_PROBES = ("parent",) + tuple(f"mutation-{i}" for i in range(12))
M1_B3_PROBES = ("parent", "without-block-id", "reset-on-restart", "whole-batch-reject")
M1_NUMERIC_PROBES = ("wide-identity-exemption", "no-unit-reason", "duplicate-position")
M1_IDENTITY_PROBES = ("string-row-compare", "hide-background-mismatch", "guess-custom-row")
M1_RANKING_PROBES = ("no-time-exclusion", "hide-non-group", "quoted-exemption")
M1_REVIEW_PROBES = ("review-span-guard", "review-omitted-quantifier", "review-quote-source")
M2_PERF_REFS = {"perf-before-m1": "9d80c9eef8792c2e805f5bf14cb4040ef1ce56e9",
                "perf-current": "8fb5f613cfb54c8d597142feb8670ccfa835eb0c"}
M1_REVIEW_FIXES = os.environ.get("SURVEY_AUDIT_M1_REVIEW_FIXES") == "1"
M1_BATCH = int(os.environ.get("SURVEY_AUDIT_M1_BATCH", "3"))
if M1_BATCH not in (3, 4, 5, 6):
    raise RuntimeError("unknown evidence batch")
M1_CASES = "m1-review-cases" if M1_REVIEW_FIXES else f"m1-b{M1_BATCH}-cases"
if M2_WORK_ITEM:
    if M2_WORK_ITEM not in ({f"w{i}" for i in range(8)} | {"n1","n2","n3"}):raise RuntimeError("unknown M2 work item")
    M1_CASES = f"m2-{M2_WORK_ITEM}-cases"
if os.environ.get('SURVEY_AUDIT_REUSE_ITEMS')=='1':
    M1_CASES='reuse-items-cases'
EVIDENCE = REPO / ".verification" / "postwrite-target-offline" / "validation"
ROOT_ENV = "SURVEY_AUDIT_OFFLINE_ROOT"
_GUARD = None
NEGATIVE_PROBES = ("real-data-read", "real-data-list", "main-data-read", "http-sync", "http-async")
PROBES = ("cold-config", "guarded-worker") + NEGATIVE_PROBES
FRONTEND_TESTS = tuple("tests/" + name for name in (
    "test_report_audit_m2_w2_frontend.js",
    "test_report_audit_m2_w3_frontend.js",
    "test_report_audit_m2_w4_frontend.js",
    "test_report_audit_m2_w5_frontend.js",
    "test_report_audit_m1_frontend.js",
    "test_report_audit_target_frontend.js", "test_report_core_layout_frontend.js",
    "test_report_postwrite_comparison_frontend.js", "test_report_postwrite_frontend.js",
    "test_report_postwrite_opening_frontend.js", "test_report_postwrite_review_frontend.js",
    "test_report_postwrite_setting_frontend.js", "test_report_audit_v13_protocol_frontend.js"))
NODE = shutil.which("node")
DEFAULT_TESTS = (
    "tests.test_report_audit_offline_isolation",
    "tests.test_report_audit_target_integration",
)
RELATED_TESTS = DEFAULT_TESTS + (
    "tests.test_report_audit_catalog_capabilities",
    "tests.test_report_audit_v13_reuse_items",
    "tests.test_report_audit_m2_n3",
    "tests.test_report_audit_m2_review_fixes",
    "tests.test_report_audit_m2_w7",
    "tests.test_report_audit_m2_w1",
    "tests.test_report_audit_m2_w6",
    "tests.test_report_audit_m2_w0",
    "tests.test_report_audit_m2_w2",
    "tests.test_report_audit_m2_w3",
    "tests.test_report_audit_m2_w4",
    "tests.test_report_audit_m2_w5",
    "tests.test_report_version_history_export",
    "tests.test_report_audit_m1_review_fixes",
    "tests.test_report_audit_m1_b6",
    "tests.test_report_audit_m1_b5",
    "tests.test_report_audit_m1_b4",
    "tests.test_report_audit_m1_b3",
    "tests.test_report_audit_target_contracts",
    "tests.test_report_audit_target_packing",
    "tests.test_report_audit_target_jobs",
    "tests.test_report_versions",
    "tests.test_report_postwrite_flow",
    "tests.test_user_llm_usage",
    "tests.test_report_audit_v13_offline_measure",
    "tests.test_report_postwrite_player_labels",
    "tests.test_prompt_settings",
    "tests.test_report_postwrite_audit",
    "tests.test_report_audit_v13_protocol",
)
PROTOCOL_V13_TESTS = DEFAULT_TESTS + ("tests.test_report_audit_v13_protocol", "tests.test_report_postwrite_player_labels")
PLAYER_LABEL_TESTS = DEFAULT_TESTS + (
    "tests.test_report_postwrite_player_labels", "tests.test_prompt_settings", "tests.test_report_postwrite_audit")
CHANGED_SOURCES = (
    "app/services/report_audit_capabilities.py",
    "tests/test_report_audit_catalog_capabilities.py",
    "tests/test_report_audit_v13_reuse_items.py",
    "docs/report-audit-reuse-items-handoff.md",
    "tests/test_report_audit_m2_n3.py",
    "docs/report-audit-m2-n3-handoff.md",
    "app/services/report_audit_prompts.py",
    "tests/test_report_audit_m2_review_fixes.py",
    "docs/report-audit-m2-review-fixes.md",
    "docs/report-audit-m2-handoff.md",
    "docs/report-audit-m2-requirements-tests.md",
    "tests/test_report_audit_m2_w7.py",
    "scripts/check_report_audit_m2_delivery.py",
    "tests/test_report_audit_m2_w6.py",
    "docs/report-audit-behavior-test-matrix.md",
    "docs/report-audit-target-v1.2-revision-draft.md",
    "scripts/measure_report_audit_m2_perf.py",
    "tests/test_report_audit_m2_w1.py",
    'tests/test_report_audit_m2_w5.py',
    'tests/test_report_audit_m2_w5_frontend.js',
    'app/routers/settings_api.py',
    'static/js/features/settings.js',
    'app/services/report_audit_control.py',
    'app/storage/report_audit_control.py',
    'tests/test_report_audit_m2_w4.py',

    'app/routers/survey.py',
    'app/services/report_audit_revisions.py',
    'app/storage/report_audit_revisions.py',
    'tests/test_report_audit_m2_w3.py',

    "tests/test_report_audit_m2_w0.py",
    "tests/test_report_audit_m2_w2.py",
    "tests/test_report_version_history_export.py",
    "tests/test_report_audit_m1_review_fixes.py",
    "tests/test_report_audit_m1_b6.py",
    "tests/test_report_audit_m1_b5.py",
    "tests/test_report_audit_m1_b4.py",
    "tests/test_report_audit_m1_b3.py",
    "scripts/run_report_audit_offline_tests.py",
    "tests/test_report_audit_offline_isolation.py",
    "tests/test_report_audit_target_integration.py",
    ".gitignore",
    "app/services/report_audit_jobs.py",
    "app/core/config.py",
    ".env.example",
    "tests/test_report_audit_target_jobs.py",
    "app/storage/report_audit_jobs.py",
    "app/storage/report_postwrite_runs.py",
    "tests/test_report_postwrite_flow.py",
    "static/js/features/report.js",
    "static/js/features/report-postwrite-review.js",
    *FRONTEND_TESTS,
    "scripts/measure_report_audit_v13_offline.py",
    "tests/test_report_audit_v13_offline_measure.py",
    "app/services/report_postwrite_inputs.py",
    "app/services/report_postwrite_pipeline.py",
    "app/services/survey_service.py",
    "app/services/report_audit_packing.py",
    "app/storage/prompts.py",
    "tests/test_report_postwrite_player_labels.py",
    "tests/test_prompt_settings.py",
    "tests/test_report_postwrite_audit.py",
    "app/schemas/report_audit.py",
    "app/services/report_audit_registration.py",
    "app/services/report_audit_results.py",
    "app/services/report_versions.py",
    "app/services/report_history.py",
    "app/services/llm_usage.py",
    "tests/test_report_audit_v13_protocol.py",
)

PROTOCOL_BASELINE_REF = "2a984db1a96f0577b738b6f094e3ce743022dce2"
M1_EVIDENCE_PARENT_REFS = {
    '3':'9d80c9eef8792c2e805f5bf14cb4040ef1ce56e9',
    '4':'520159583516fc5c08d28b283623b975770db517',
    '5':'22b8af6bb1ef356ea0c376df78570a9e94592a2d',
    '6':'2a984db1a96f0577b738b6f094e3ce743022dce2',
    'review':'7e132aea8b62c94be2d0bce999aa367902b5a65a',
}
M1_EVIDENCE_PARENT_REF = M1_EVIDENCE_PARENT_REFS['3']
PROTOCOL_BASELINE_PATHS = tuple("app/services/" + name + ".py" for name in (
    "report_postwrite_inputs", "report_audit_registration", "report_audit_packing", "report_audit_results", "report_audit_jobs")) + (
    "static/js/features/report-postwrite-review.js",)


def historical_evidence_parent(batch, *, review=False):
    return M1_EVIDENCE_PARENT_REFS["review" if review else str(batch)]


def read_protocol_baseline():
    """Fixed read-only Git objects, before any app import or guarded execution.

    Do not expand the guard's subprocess allowlist to run Git inside tests.
    """
    if _GUARD is not None:
        raise RuntimeError("baseline extraction must precede app imports")
    return {path: subprocess.check_output(["git", "show", PROTOCOL_BASELINE_REF + ":" + path], cwd=REPO)
            for path in PROTOCOL_BASELINE_PATHS}


class OfflineViolation(PermissionError):
    """A test attempted to leave the approved offline boundary."""


def normalized_path(value):
    path = os.fsdecode(value)
    if os.name == "nt" and path.startswith("\\\\?\\"):
        path = path[4:]
    return Path(path).resolve()


def requested_probe():
    if "--probe" in sys.argv:
        index = sys.argv.index("--probe")
        return sys.argv[index + 1] if index + 1 < len(sys.argv) else None
    return None


def repository_data_roots():
    """Discover worktree data paths from Git metadata; never inspect data itself."""
    roots = {REPO / "data"}
    entry = REPO / ".git"
    if entry.is_file():
        value = entry.read_text(encoding="utf-8").strip()
        if not value.startswith("gitdir: "):
            raise RuntimeError("cannot locate Git metadata for real-data protection")
        git_dir = (REPO / value[8:]).resolve()
    else:
        git_dir = entry
    common_file = git_dir / "commondir"
    common = (git_dir / common_file.read_text(encoding="utf-8").strip()).resolve() if common_file.exists() else git_dir
    if common.name == ".git":
        roots.add(common.parent / "data")
    for marker in (common / "worktrees").glob("*/gitdir"):
        roots.add(Path(marker.read_text(encoding="utf-8").strip()).parent / "data")
    if os.environ.get("DATA_DIR"):
        roots.add(Path(os.environ["DATA_DIR"]))
    return sorted({path.resolve() for path in roots}, key=str)


class OfflineGuard:
    def __init__(self, root, *, data_roots=(), role="validation", probe_name=None):
        self.root = Path(root).resolve()
        self.pid = os.getpid()
        self.execution_id = uuid.uuid4().hex
        self.data_roots = tuple(data_roots)
        self.role = role
        self.probe_name = probe_name
        self.blocks = []
        self.writes = set()
        self.reads = set()
        self.http_attempts = {"sync": 0, "async": 0}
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

    def check_read(self, event, value):
        if isinstance(value, int):
            return  # The opening of a new descriptor is checked separately.
        path = normalized_path(value if value is not None else os.curdir)
        if path.is_relative_to(self.root):
            self.reads.add(str(path))
        elif any(path.is_relative_to(protected) for protected in self.data_roots):
            self.block(event, path)

    def deny_http(self, kind):
        self.http_attempts[kind] += 1
        self.block("httpx.transport." + kind, "real HTTP transport")

    def audit(self, event, args):
        if event == "open":
            path, mode, flags = args
            writing = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if not flags & os.O_WRONLY:
                self.check_read("real-data-read", path)
            if writing:
                self.check_path(event, path)
            elif not isinstance(path, int) and Path(os.fsdecode(path)).name == ".env":
                if not Path(os.fsdecode(path)).resolve().is_relative_to(self.root):
                    self.block("dotenv-read", "external .env")
        elif event in {"os.listdir", "os.scandir"}:
            self.check_read("real-data-list", args[0])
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
                       for name in PROBES]
            allowed.extend([sys.executable, "-B", str(Path(__file__).resolve()), "--m1-b3-probe", name] for name in M1_B3_PROBES + M1_NUMERIC_PROBES + M1_IDENTITY_PROBES + M1_RANKING_PROBES + M1_REVIEW_PROBES)
            if M2_WORK_ITEM:
                allowed.extend([sys.executable,"-B",str(Path(__file__).resolve()),"--m2-probe",name] for name in M2_PROBES)
            if NODE and getattr(self, "frontend_enabled", False):
                allowed.append([NODE, "--test", *(str(REPO / path) for path in FRONTEND_TESTS)])
                allowed.append([NODE, "--test", "--test-reporter=tap", str(self.root / M1_CASES / "parent/source/tests/test_report_audit_m1_frontend.js")])
                allowed.extend([NODE, "--check", str(REPO / path)] for path in CHANGED_SOURCES if path.endswith(".js"))
            if NODE and M2_WORK_ITEM:
                allowed.extend([NODE,"--test","--test-reporter=tap",str(self.root/M1_CASES/name/"source/tests"/f"test_report_audit_m2_{M2_WORK_ITEM}_frontend.js")] for name in M2_PROBES)
            allowed.extend([sys.executable, "-B", str(Path(__file__).resolve()), "--m2-perf-probe", name] for name in M2_PERF_REFS)
            allowed.extend([sys.executable, "-B", str(Path(__file__).resolve()), "--reuse-items-probe", name] for name in REUSE_ITEMS_PROBES)
            environment_ok = args[3] is None
            for name in REUSE_ITEMS_PROBES:
                expected = [sys.executable, "-B", str(Path(__file__).resolve()), "--reuse-items-probe", name]
                matches = command == subprocess.list2cmdline(expected) if isinstance(command, str) else list(command) == expected
                if matches:
                    environment_ok = args[3] == {**os.environ, "SURVEY_AUDIT_REUSE_ITEMS": "1",
                        "SURVEY_AUDIT_M1_SOURCE_ROOT": str(self.root / "reuse-items-cases" / name / "source")}
            for name in M2_PERF_REFS:
                expected = [sys.executable, "-B", str(Path(__file__).resolve()), "--m2-perf-probe", name]
                matches = command == subprocess.list2cmdline(expected) if isinstance(command,str) else list(command)==expected
                if matches:
                    expected_source=self.root/M1_CASES/name/"source"
                    environment_ok=args[3]=={**os.environ,"SURVEY_AUDIT_M1_SOURCE_ROOT":str(expected_source)}
            for name in M1_B3_PROBES + M1_NUMERIC_PROBES + M1_IDENTITY_PROBES + M1_RANKING_PROBES + M1_REVIEW_PROBES:
                expected = [sys.executable, "-B", str(Path(__file__).resolve()), "--m1-b3-probe", name]
                matches = command == subprocess.list2cmdline(expected) if isinstance(command, str) else list(command) == expected
                if matches:
                    expected_source = self.root / M1_CASES / name / "source"
                    environment_ok = args[3] == {**os.environ, "SURVEY_AUDIT_M1_SOURCE_ROOT": str(expected_source)}
            if M2_WORK_ITEM:
                for name in M2_PROBES:
                    expected = [sys.executable,"-B",str(Path(__file__).resolve()),"--m2-probe",name]
                    matches = command == subprocess.list2cmdline(expected) if isinstance(command,str) else list(command)==expected
                    if matches:
                        environment_ok = args[3] == {**os.environ,"SURVEY_AUDIT_M1_SOURCE_ROOT":str(self.root/M1_CASES/name/"source")}
            valid = environment_ok and any(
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
        return {"pid": self.pid, "execution_id": self.execution_id,
                "probe_name": self.probe_name, "root": str(self.root), "blocks": self.blocks,
                "role": self.role, "protected_data_roots": [str(path) for path in self.data_roots],
                "unexpected_blocks": sum(not row["expected"] for row in self.blocks),
                "write_paths": sorted(self.writes), "isolated_read_paths": sorted(self.reads),
                "real_http_requests": sum(self.http_attempts.values()), "http_transport_attempts": dict(self.http_attempts),
                "real_data_read_attempts": sum(row["event"] in {"real-data-read", "real-data-list"} for row in self.blocks),
                "limits": "Python audit hooks and HTTPX guards, not an OS sandbox; Windows workers rely on inherited environment and guard import, not forced process interception"}

    def evidence_path(self, kind, suffix="json"):
        return self.root / f"{kind}-{self.pid}-{self.execution_id}.{suffix}"

    def save_evidence(self):
        target = self.evidence_path("guard")
        target.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")


def inspect_evidence(root):
    """Match actual probe receipts to guards; incomplete evidence never passes.

    Only the immediate run directory is aggregated. Private test fixtures below
    sandbox/ are derivatives of receipts, not additional transport attempts.
    """
    root = Path(root)
    errors, guards, receipts = [], {}, {}
    def reject(path, reason):
        errors.append(path.name + ": " + reason)
    def read(path, kind):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            reject(path, "unreadable " + type(exc).__name__)
            return None
        if not isinstance(value, dict):
            reject(path, "invalid record")
            return None
        identity, pid = value.get("execution_id"), value.get("pid")
        if (not isinstance(identity, str) or len(identity) != 32
                or any(char not in "0123456789abcdef" for char in identity)
                or type(pid) is not int or pid <= 0):
            reject(path, "missing execution identity")
            return None
        if path.name != f"{kind}-{pid}-{identity}.json":
            reject(path, "filename does not match execution identity")
            return None
        if value.get("role") not in {"validation", "negative-control"}:
            reject(path, "invalid role")
            return None
        fields = ("real_http_requests", "real_data_read_attempts", "unexpected_blocks")
        attempts, blocks = value.get("http_transport_attempts"), value.get("blocks")
        if (any(type(value.get(key)) is not int or value[key] < 0 for key in fields)
                or not isinstance(attempts, dict) or set(attempts) != {"sync", "async"}
                or any(type(count) is not int or count < 0 for count in attempts.values())
                or not isinstance(blocks, list)
                or any(not isinstance(row, dict) or not isinstance(row.get("event"), str)
                       or type(row.get("expected")) is not bool for row in blocks)):
            reject(path, "invalid measured counters")
            return None
        if (sum(attempts.values()) != value["real_http_requests"]
                or any(sum(row["event"] == "httpx.transport." + key for row in blocks) != attempts[key]
                       for key in ("sync", "async"))
                or sum(row["event"] in {"real-data-read", "real-data-list"} for row in blocks) != value["real_data_read_attempts"]
                or sum(not row["expected"] for row in blocks) != value["unexpected_blocks"]):
            reject(path, "counters disagree with intercepted events")
            return None
        return value
    for kind, records in (("guard", guards), ("probe", receipts)):
        for path in sorted(root.glob(kind + "-*.json")):
            value = read(path, kind)
            if value is None:
                continue
            identity = value["execution_id"]
            if identity in records:
                reject(path, "duplicate execution identity")
            else:
                records[identity] = value
    paired, seen_probes = set(), set()
    same_fields = ("pid", "execution_id", "probe_name", "role", "root", "blocks",
                   "real_http_requests", "http_transport_attempts", "real_data_read_attempts", "unexpected_blocks")
    for identity, receipt in receipts.items():
        path = root / f"probe-{receipt['pid']}-{identity}.json"
        name = receipt.get("probe")
        if name not in NEGATIVE_PROBES or receipt.get("probe_name") != name:
            reject(path, "unrecognized or inconsistent probe")
            continue
        if name in seen_probes:
            reject(path, "duplicate negative probe")
        seen_probes.add(name)
        guard = guards.get(identity)
        if guard is None or any(guard.get(key) != receipt.get(key) for key in same_fields):
            reject(path, "missing or inconsistent guard")
            continue
        if (receipt["role"] != "negative-control" or receipt.get("tests_run") != 1
                or receipt.get("errors") != 1 or receipt.get("failures") != 0
                or receipt.get("passed") is not False or receipt["unexpected_blocks"] != 1):
            reject(path, "negative control did not fail its access unittest")
            continue
        expected_http = {"sync": int(name == "http-sync"), "async": int(name == "http-async")}
        if (receipt["http_transport_attempts"] != expected_http
                or receipt["real_data_read_attempts"] != int(name not in {"http-sync", "http-async"})):
            reject(path, "negative control did not exercise its declared access")
            continue
        test_log = root / f"probe-tests-{receipt['pid']}-{identity}.log"
        try:
            output = test_log.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            reject(test_log, "missing or unreadable access unittest log: " + type(exc).__name__)
            continue
        if not all(marker in output for marker in (name, "OfflineViolation", "Ran 1 test", "FAILED (errors=1)")):
            reject(test_log, "access unittest log disagrees with receipt")
            continue
        paired.add(identity)
    negative_ids = {key for key, guard in guards.items() if guard["role"] == "negative-control"}
    if negative_ids != paired:
        errors.append("negative guards and valid receipts do not match")
    if seen_probes != set(NEGATIVE_PROBES) or len(paired) != len(NEGATIVE_PROBES):
        errors.append("missing or duplicated required negative probes")
    for guard in guards.values():
        if guard["role"] == "validation" and guard.get("probe_name") in NEGATIVE_PROBES:
            errors.append("negative probe mislabeled as validation: " + guard["execution_id"])
    return list(guards.values()), {"passed": not errors, "errors": errors,
        "required_negative_probes": list(NEGATIVE_PROBES), "observed_negative_probes": sorted(seen_probes),
        "paired_negative_executions": len(paired), "unique_guard_executions": len(guards)}


def ensure_offline_environment():
    """Configure the whole process before the first app import; fail closed."""
    global _GUARD
    if _GUARD is not None:
        return _GUARD
    if "app.core.config" in sys.modules:
        raise RuntimeError("offline isolation must be installed before app.core.config is imported")
    protected_data = repository_data_roots()
    inherited = os.environ.get(ROOT_ENV)
    root = Path(inherited).resolve() if inherited else (
        EVIDENCE / uuid.uuid4().hex[:8])
    if root == EVIDENCE.resolve() or not root.is_relative_to(EVIDENCE.resolve()):
        raise RuntimeError("offline evidence root must be a dedicated run under validation/")
    if SOURCE_REPO != REPO and not SOURCE_REPO.is_relative_to(root / M1_CASES):
        raise RuntimeError("alternate source must be an approved isolated M1 evidence copy")
    root.mkdir(parents=True, exist_ok=bool(inherited))
    data, temporary = root / "sandbox" / "data", root / "sandbox" / "tmp"
    if requested_probe() == "cold-config":
        data = root / ("cold-" + uuid.uuid4().hex[:8])
    data.mkdir(parents=True, exist_ok=True)
    temporary.mkdir(parents=True, exist_ok=True)
    initially_empty = not any(data.iterdir())
    os.environ.update({ROOT_ENV: str(root), "DATA_DIR": str(data),
        "TMP": str(temporary), "TEMP": str(temporary), "TMPDIR": str(temporary),
        "INTERVIEW_V2_DATA_DIR": str(data / "interview_v2"),
        "RESEARCH_ASSET_STORAGE_DIR": str(data / "research_assets"),
        "LLM_MODEL_SETTINGS_FILE": str(data / "llm_model_settings.json"),
        "REPORT_AUDIT_CONTROL_DIR": str(data / "report_audit_control"),
        "GOOGLE_FORMS_SERVICE_ACCOUNT_FILE": str(data / "synthetic-service-account.json"),
        "LLM_API_KEY": "", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPYCACHEPREFIX": str(root / "sandbox" / "pycache"),
        "PYTHON_DOTENV_DISABLED": "1"})
    os.environ["PYTHONIOENCODING"] = "utf-8"
    tempfile.tempdir = str(temporary)
    sys.dont_write_bytecode = True
    _GUARD = OfflineGuard(root, data_roots=protected_data,
                          role="negative-control" if requested_probe() in NEGATIVE_PROBES else "validation",
                          probe_name=requested_probe())
    _GUARD.initially_empty = initially_empty
    sys.addaudithook(_GUARD.audit)
    atexit.register(_GUARD.save_evidence)
    # MockTransport and ASGITransport remain available for offline HTTP tests.
    import httpx
    def denied_sync(*args, **kwargs):
        _GUARD.deny_http("sync")
    async def denied_async(*args, **kwargs):
        _GUARD.deny_http("async")
    httpx.HTTPTransport.handle_request = denied_sync
    httpx.AsyncHTTPTransport.handle_async_request = denied_async
    sys.path.insert(0, str(SOURCE_REPO))
    from app.storage import sessions
    sessions._SESSION_DIR = data / "sessions"
    return _GUARD


def probe(name):
    guard = ensure_offline_environment()
    if name == "cold-config":
        # A fresh process alone is insufficient: prove initialization against
        # an empty synthetic data directory, independent of parent imports.
        from app.core import config
        from app.storage import history, sessions
        from app.storage.prompts import _load_prompts
        from app.storage.settings import _load_app_settings
        _load_prompts()
        _load_app_settings()
        history._load_history()
        return {"initially_empty": guard.initially_empty,
                "data_dir": str(config.DATA_DIR), "history_dir": str(history.DATA_DIR),
                "sessions_dir": str(sessions._SESSION_DIR),
                "audit_control_dir": str(getattr(config, "REPORT_AUDIT_CONTROL_DIR", Path(config.DATA_DIR) / "report_audit_control")),
                "prompts_exist": Path(config.PROMPTS_FILE).exists(),
                "settings_exist": Path(config.APP_SETTINGS_FILE).exists(),
                "locks_exist": (Path(config.DATA_DIR) / "report_history_locks").is_dir()}
    if name == "guarded-worker":
        return {"root": str(guard.root), "data_dir": os.environ["DATA_DIR"]}
    if name == "real-data-read":
        (REPO / "data" / "sessions" / "F6-negative-control-no-content.json").read_text(encoding="utf-8")
    elif name == "main-data-read":
        main_data = [path for path in guard.data_roots if (path.parent / ".git").is_dir()]
        if len(main_data) != 1:
            raise RuntimeError("negative probe cannot uniquely locate the main repository")
        (main_data[0] / "sessions" / "F6-negative-control-no-content.json").read_text(encoding="utf-8")
    elif name == "real-data-list":
        with os.scandir(REPO / "data" / "sessions") as entries:
            list(entries)
    elif name == "http-sync":
        import httpx
        with httpx.Client(trust_env=False) as client:
            client.get("https://offline.invalid/")
    elif name == "http-async":
        import asyncio
        import httpx
        async def request():
            async with httpx.AsyncClient(trust_env=False) as client:
                await client.get("https://offline.invalid/")
        asyncio.run(request())
    if name in NEGATIVE_PROBES:
        raise RuntimeError("negative probe was not stopped by the isolation guard")
    raise ValueError("unknown offline probe")


def m1_probe(name, guard):
    """Fixed test entrypoint; source is selected before first app import."""
    log_path = guard.root / M1_CASES / name / "tests.log"
    with log_path.open("w", encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
        suite = unittest.defaultTestLoader.loadTestsFromName("tests.test_report_audit_m1_review_fixes" if M1_REVIEW_FIXES else f"tests.test_report_audit_m1_b{M1_BATCH}")
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    import app.services.report_audit_jobs as jobs_module
    test_path = SOURCE_REPO / ("tests/test_report_audit_m1_review_fixes.py" if M1_REVIEW_FIXES else f"tests/test_report_audit_m1_b{M1_BATCH}.py")
    receipt = {"name": name, "source_root": str(SOURCE_REPO), "jobs_module_file": jobs_module.__file__,
               "test_sha256": hashlib.sha256(test_path.read_bytes()).hexdigest(), "tests_run": result.testsRun,
               "failures": [{"test": row.id(), "trace": trace} for row, trace in result.failures],
               "errors": [{"test": row.id(), "trace": trace} for row, trace in result.errors],
               "passed": result.wasSuccessful(), "log": str(log_path)}
    log_path.with_name("result.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


def m1_evidence(guard, parent_archive):
    """Tracked code only; never .env, data/, symlinks, or another worktree."""
    parent_sources = {}
    with tarfile.open(fileobj=io.BytesIO(parent_archive)) as archive:
        for member in archive:
            path = Path(member.name)
            if (member.isfile() and not path.is_absolute() and ".." not in path.parts
                    and not {"data", ".git", ".verification"}.intersection(path.parts) and path.suffix in {".py", ".js"}):
                parent_sources[member.name] = archive.extractfile(member).read()
    if "app/services/report_audit_jobs.py" not in parent_sources:
        raise RuntimeError("parent tracked source archive incomplete")
    test_name = "tests/test_report_audit_m1_review_fixes.py" if M1_REVIEW_FIXES else f"tests/test_report_audit_m1_b{M1_BATCH}.py"
    test_bytes = (REPO / test_name).read_bytes()
    mutations = {
        "without-block-id": ("app/services/report_audit_registration.py", 'fingerprint({"body_hash": fingerprint(report), **position})',
            'fingerprint({"body_hash": fingerprint(report), **{k: v for k, v in position.items() if k != "block_id"}})'),
        "reset-on-restart": ("app/services/report_audit_jobs.py", '    budgets = job["registration_item_budgets"]\n    if not parent.get("item_first_dispatch"):',
            '    budgets = job["registration_item_budgets"]\n    if job["cycle"] > 1:\n        for row in budgets.values():\n            row.update(total_attempts=0, attempt_ids=[])\n    if not parent.get("item_first_dispatch"):'),
        "whole-batch-reject": ("app/services/report_audit_jobs.py", '        def save(current):\n            parent = current["registrations"][batch_id]\n            prior_targets =',
            '        def save(current):\n            if per_item and registered["item_errors"]:\n                registered["items"] = []\n            parent = current["registrations"][batch_id]\n            prior_targets ='),
    }
    if M1_REVIEW_FIXES:
        mutations = {
            "review-span-guard": ("app/services/report_audit_registration.py", '                    if not isinstance(span, dict):\n                        span = {}', '                    if False:\n                        span = {}'),
            "review-omitted-quantifier": ("app/services/report_audit_jobs.py", 'covered = position.get("automatic") or any(', 'covered = position["registration_type"] == "quantifier" or position.get("automatic") or any('),
            "review-quote-source": ("app/services/report_audit_registration.py", ' or quote_refs - set(speaker["source_refs"])', ''),
        }
    elif M1_BATCH == 4:
        mutations = {
            "wide-identity-exemption": ("app/services/report_audit_registration.py", '_R_IDENTITY = r"(?<![A-Za-z0-9])R\\d+(?!\\d)"', '_R_IDENTITY = r"(?<![A-Za-z0-9])(?:R|#)\\d+(?!\\d)"'),
            "no-unit-reason": ("app/services/report_audit_registration.py", 'if position.get("unit_hit") and category not in _RESPONDENT_CATEGORIES and', 'if False and position.get("unit_hit") and category not in _RESPONDENT_CATEGORIES and'),
            "duplicate-position": ("app/services/report_audit_registration.py", 'if position["key"] in seen or row["mention_id"] in identifiers:', 'if False:'),
        }
    elif M1_BATCH == 5:
        mutations = {
            "string-row-compare": ("app/services/report_audit_registration.py", 'equal = report_row == source_row', 'equal = text[1:] == str(source_row)'),
            "hide-background-mismatch": ("app/services/report_audit_registration.py", 'if not equal:', 'if not equal and relationship != "background":'),
            "guess-custom-row": ("app/services/report_audit_registration.py", 'raise ValueError("自定义身份未声明既有冻结映射，保留归属缺口，不猜数字行号")', 'report_row = int(re.search(r"\\d+", text).group()); basis = "mutated guess"'),
        }
    elif M1_BATCH == 6:
        mutations = {
            "no-time-exclusion": ("app/services/report_audit_registration.py", 'excluded = _longest_literals(text, rule["ranking_exclusions"])', 'excluded = []'),
            "hide-non-group": ("app/services/report_audit_packing.py", 'ranking_review = deepcopy(item.get("ranking_mentions", []))', 'ranking_review = [r for r in deepcopy(item.get("ranking_mentions", [])) if r["category"] == "group_ranking"]'),
            "quoted-exemption": ("app/services/report_audit_registration.py", 'for match in _longest_literals(text, words):', 'for match in ([] if "“" in text else _longest_literals(text, words)):'),
        }
    cases = []
    for name in ("parent", *mutations):
        source = guard.root / M1_CASES / name / "source"
        source.mkdir(parents=True)
        files = {**parent_sources, test_name: test_bytes}
        if M1_BATCH == 6 and not M1_REVIEW_FIXES:
            files["tests/test_report_audit_m1_frontend.js"] = (REPO / "tests/test_report_audit_m1_frontend.js").read_bytes()
        if name != "parent":
            files = {path: (REPO / path).read_bytes() for path in parent_sources if (REPO / path).is_file()}
            files[test_name] = test_bytes
            path, before, after = mutations[name]
            original = files[path].decode("utf-8")
            if "\r\n" in original:
                before, after = before.replace("\n", "\r\n"), after.replace("\n", "\r\n")
            if original.count(before) != 1:
                raise RuntimeError("mutation must select exactly one reviewed source position: " + name)
            files[path] = original.replace(before, after, 1).encode("utf-8")
            line = original[:original.index(before)].count("\n") + 1
            (source.parent / "mutation.json").write_text(json.dumps({"file": path, "line": line, "before": before, "after": after}, ensure_ascii=False, indent=2), encoding="utf-8")
        for path, content in files.items():
            target = source / path; target.parent.mkdir(parents=True, exist_ok=True); target.write_bytes(content)
        (source.parent / "source-manifest.json").write_text(json.dumps({"parent_ref": M1_EVIDENCE_PARENT_REF,
            "kind": "parent_with_identical_new_test" if name == "parent" else "current_source_with_one_mutation",
            "source_sha256": {p: hashlib.sha256(b).hexdigest() for p, b in files.items()}}, indent=2), encoding="utf-8")
        env = {**os.environ, "SURVEY_AUDIT_M1_SOURCE_ROOT": str(source)}
        completed = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--m1-b3-probe", name],
                                   env=env, cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=120)
        (source.parent / "process.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
        result_path = source.parent / "result.json"
        receipt = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else {}
        meaningful = [r for r in receipt.get("failures", []) + receipt.get("errors", [])
                      if not any(marker in r["trace"] for marker in ("ImportError", "ModuleNotFoundError", "SyntaxError", "_FailedTest"))]
        valid = (completed.returncode == 1 and meaningful and not receipt.get("errors") and receipt["test_sha256"] == hashlib.sha256(test_bytes).hexdigest()
                 and Path(receipt["jobs_module_file"]).resolve() == (source / "app/services/report_audit_jobs.py").resolve())
        cases.append({"name": name, "exit_code": completed.returncode, "meaningful_failures": [r["test"] for r in meaningful],
                      "valid": bool(valid), "result": str(result_path)})
    frontend = None
    if M1_BATCH == 6 and not M1_REVIEW_FIXES and guard.frontend_enabled and NODE:
        path = guard.root / M1_CASES / "parent/source/tests/test_report_audit_m1_frontend.js"
        completed = subprocess.run([NODE, "--test", "--test-reporter=tap", str(path)],
            cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=120)
        log = completed.stdout + completed.stderr
        (path.parents[2] / "frontend.log").write_text(log, encoding="utf-8")
        failures = [line for line in log.splitlines() if line.startswith("not ok ")]
        frontend = {"exit_code": completed.returncode, "failed_tests": failures,
            "test_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "passed": completed.returncode == 1 and bool(failures) and "SyntaxError" not in log}
        (path.parents[2] / "frontend-result.json").write_text(json.dumps(frontend, indent=2), encoding="utf-8")
    return {"cases": cases, "passed": all(row["valid"] for row in cases) and (frontend is None or frontend["passed"]),
            "parent_frontend": frontend, "parent_ref": M1_EVIDENCE_PARENT_REF}


def valid_offline_summary(value):
    return (value.get('passed') is True and value.get('real_http_requests')==0
        and value.get('real_data_read_attempts')==0 and value.get('real_model_tokens')==0
        and value.get('unexpected_blocks')==0 and bool(value.get('checks'))
        and all(result is True for result in value['checks'].values()))



def _resolve_evidence_commit(reference):
    try:
        value=subprocess.check_output(['git','rev-parse','--verify','--end-of-options',str(reference)+'^{commit}'],cwd=REPO,text=True,stderr=subprocess.PIPE).strip()
    except subprocess.CalledProcessError as exc:raise ValueError('证据提交引用无效') from exc
    if not re.fullmatch(r'[a-f0-9]{40}',value):raise ValueError('证据提交须解析为完整Git提交')
    return value


def _verify_evidence_subject(subject):
    changed=subprocess.check_output(['git','diff','--name-only',subject,'--'],cwd=REPO,text=True).strip()
    if changed:raise ValueError('工作树与被复验提交不同；请在该提交的干净检出中复现，提交前验证使用--evidence-parent')
    for path in CHANGED_SOURCES:
        try:blob=subprocess.check_output(['git','show',subject+':'+path],cwd=REPO,stderr=subprocess.PIPE)
        except subprocess.CalledProcessError as exc:raise ValueError('被复验提交缺验证源码：'+path) from exc
        if not (REPO/path).is_file() or hashlib.sha256((REPO/path).read_bytes()).digest()!=hashlib.sha256(blob).digest():
            raise ValueError('工作树验证源码与被复验提交不一致：'+path)


def select_m2_evidence_reference(parent=None,subject=None,*,resolver=None,verifier=None):
    if bool(parent)==bool(subject):
        raise ValueError('父对照必须二选一：提交前--evidence-parent BASE；提交后--evidence-subject COMMIT')
    resolver=resolver or _resolve_evidence_commit
    verifier=verifier or _verify_evidence_subject
    if parent:
        return {'mode':'parent','subject_ref':None,'parent_ref':resolver(parent)}
    subject_commit=resolver(subject or 'HEAD')
    verifier(subject_commit)
    return {'mode':'subject','subject_ref':subject_commit,'parent_ref':resolver(subject_commit+'^')}


def m2_probe(name, guard):
    folder=guard.root/M1_CASES/name
    module="tests.test_report_audit_m2_review_fixes" if M2_WORK_ITEM in {'n1','n2'} else f"tests.test_report_audit_m2_{M2_WORK_ITEM}"
    selected=module+'.'+M2_WORK_ITEM.upper()+'Tests' if M2_WORK_ITEM in {'n1','n2'} else module
    with (folder/"tests.log").open("w",encoding="utf-8") as log,redirect_stdout(log),redirect_stderr(log):
        result=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(selected))
    import app.services.report_audit_jobs as jobs_module
    frontend=SOURCE_REPO/"tests"/f"test_report_audit_m2_{M2_WORK_ITEM}_frontend.js"
    node=None
    if frontend.is_file():
        if not NODE:raise RuntimeError("Node required for frontend evidence")
        completed=subprocess.run([NODE,"--test","--test-reporter=tap",str(frontend)],cwd=REPO,capture_output=True,text=True,encoding="utf-8",timeout=120)
        output=completed.stdout+completed.stderr
        (folder/"frontend.log").write_text(output,encoding="utf-8")
        node={"exit_code":completed.returncode,"failed_tests":[line for line in output.splitlines() if line.startswith("not ok ")],
              "invalid_error":any(word in output for word in ("SyntaxError","ReferenceError","TypeError","RangeError","MODULE_NOT_FOUND")),
              "sha256":hashlib.sha256(frontend.read_bytes()).hexdigest()}
    value={"name":name,"tests_run":result.testsRun,"failures":[{"test":t.id(),"trace":trace} for t,trace in result.failures],
        "errors":[{"test":t.id(),"trace":trace} for t,trace in result.errors],"frontend":node,
        "jobs_module_file":jobs_module.__file__,"test_sha256":hashlib.sha256((SOURCE_REPO/(module.replace('.','/')+'.py')).read_bytes()).hexdigest()}
    if M2_WORK_ITEM == 'w5':
        loaded=__import__(module,fromlist=['legacy_payload'])
        value['legacy_payload']=loaded.legacy_payload()
    (folder/"result.json").write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding="utf-8")
    return 0 if result.wasSuccessful() and (node is None or node["exit_code"]==0) else 1


def m2_evidence(guard, archive_bytes, parent_ref):
    mutations={'w0': [('app/services/report_audit_registration.py', 'if raw.get("item_id") in accepted_by_local:', 'if False:'), ('app/services/report_audit_registration.py', 'if any(p["start"] < loc["end"] and p["end"] > loc["start"]\n                   for p in positions for old in accepted_items if not (d1 and old.get("classification_only")) for loc in old["locations"]):', 'if False:'), ('app/services/report_audit_jobs.py', 'if key not in job["items"] or any(job["items"][key].get(field) != value for field, value in snapshot.items()):', 'if False:'), ('app/services/report_audit_registration.py', 'if not isinstance(span, dict) or (span.get("start"), span.get("end")) == (at, end):', 'if True:'), ('app/services/report_audit_registration.py', 'at = report.find(original, at + 1)', 'at = -1'), ('app/services/report_audit_jobs.py', 'if proof.get("accepted_registration_hash") != fingerprint(revision):', 'if False:'), ('app/services/report_audit_jobs.py', ' or fingerprint(manifest) != job.get("registration_manifest_hash")', ''), ('app/services/report_audit_packing.py', '"issues": deepcopy(item["source_identity_issues"])', '"issues": []'), ('scripts/run_report_audit_offline_tests.py', "    '4':'520159583516fc5c08d28b283623b975770db517',\n", "    '4':'7e132aea8b62c94be2d0bce999aa367902b5a65a',\n")], 'w2': [('app/services/report_history.py', 'if not _has_fixed_audit_body(snapshot):', 'if True:'), ('app/services/report_history.py', 'if not _has_fixed_audit_body(source):', 'if True:'), ('static/js/features/report.js', "return hasFixedAuditBody(ctx) ? ctx.reportMd || '' : replaceReportTitleInMarkdown(ctx?.reportMd || '', title);", "return replaceReportTitleInMarkdown(ctx?.reportMd || '', title);")], 'w3': [('app/services/report_audit_revisions.py', 'if not _is_admin(login):', 'if False:'), ('app/services/report_audit_revisions.py', 'if field in original and candidate.get(field) != expected:', 'if False:'), ('app/services/report_audit_revisions.py', 'if not changes:', 'if False:'), ('app/services/report_audit_revisions.py', "if {unit['ref'] for unit in snapshot['sources']}!=expected:", 'if False:'), ('app/storage/report_audit_revisions.py', " or record.get('immutable_snapshot_sha256')!=self._digest(record)", '')], 'w4': [('app/services/report_audit_control.py', 'if not _is_admin(login):', 'if False:'), ('app/services/report_audit_control.py', "if pause_state()['paused']:", 'if False:'), ('app/services/report_audit_control.py', 'if value is None:', 'if True:'), ('app/services/report_audit_jobs.py', '    if _audit_paused():\n        return\n    token = claim_job(identifier, store=store)', '    if False:\n        return\n    token = claim_job(identifier, store=store)'), ('app/services/report_audit_control.py', "raise ValueError('核验暂停状态损坏，停止新增派发，不能按默认恢复')", 'return deepcopy(_DEFAULT)')], 'w5': [('app/services/report_audit_results.py', 'if rough and canonical == "全部":', 'if canonical == "全部":'), ('app/services/report_audit_results.py', 'return count >= threshold.get("minimum_count", 0) and left < right', 'return left < right'), ('app/services/report_audit_results.py', 'return left >= right', 'return left >= right and count * 100 < size * 90'), ('app/services/report_audit_packing.py', 'elif new_range and not feature_fields["range_enabled"]:', 'elif False:'), ('app/services/report_audit_results.py', '"supported" if evaluated else None)', '"supported" if evaluated else "uncertain")'), ('app/services/report_audit_results.py', '"绝大多数": 80 <= percent < 90', '"绝大多数": 80 <= percent <= 100'), ('app/services/report_audit_results.py', '(enabled, sample_confirmed, enable_approved, acceptance_approved)', '(enabled, sample_confirmed, acceptance_approved)'), ('static/js/features/report-postwrite-review.js', "? '范围核验未启用，仅核原意'", "? '范围核验已通过'")], 'w1': [('app/services/report_audit_jobs.py', 'body_manifest = registration_manifest(body, protocol_contract=descriptor) if uses_item_acceptance(descriptor) else None', 'body_manifest = registration_manifest(body, protocol_contract=descriptor) if uses_item_acceptance(descriptor) else None\n    if body_manifest is not None: registration_manifest(body, protocol_contract=descriptor)'), ('app/services/report_audit_jobs.py', ' or fingerprint(job["body"]) != job["body_hash"]', ''), ('app/services/report_audit_jobs.py', '    validate_frozen(job["frozen"])\n', '    # Mutant skips complete packet validation.\n')], 'w6': [('scripts/check_report_audit_m2_delivery.py', 'if len(behavior)!=24:', 'if False:'), ('scripts/check_report_audit_m2_delivery.py', 'if set(ids)!=CASE_IDS or len(ids)!=len(CASE_IDS):', 'if False:'), ('tests/test_report_audit_m1_b3.py', 'def test_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two(self):', 'def removed_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two(self):')], 'w7': [('docs/report-audit-m2-requirements-tests.md', '## W5\n', '## MissingW5\n'), ('tests/test_report_audit_m2_w5.py', 'def test_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes(self):', 'def removed_RANGE_DISCRETE_01_every_integer_at_all_four_population_sizes(self):'), ('scripts/run_report_audit_offline_tests.py', "    return (value.get('passed') is True and value.get('real_http_requests')==0\n", "    return (value.get('passed') is True and value.get('real_http_requests')<=1\n")], 'n3': [('app/services/report_history.py', '    return audit.get("protocol") in TARGET_PROTOCOLS or bool(audit.get("job_id"))\n', '    return bool(audit.get("job_id"))\n'), ('app/services/report_audit_revisions.py', '        if field in item and item[field] not in (None,[]):\n', '        if False:\n')], 'n1': [('app/services/report_audit_prompts.py', "        prompts['registration']=read_prompt('audit_target_registration_v135_system')\n", "        prompts['registration']=read_prompt('audit_target_registration_v134_system')\n"), ('app/services/report_audit_jobs.py', '    if audit_revision:\n        from app.services.report_audit_prompts import target_audit_prompts\n', '    if audit_revision and range_rule(descriptor):\n        from app.services.report_audit_prompts import target_audit_prompts\n'), ('app/services/report_audit_jobs.py', '        prompts = target_audit_prompts(descriptor, supplement_prompt=prompts["supplement"])\n', '        prompts = target_audit_prompts(descriptor)\n')], 'n2': [('scripts/check_report_audit_m2_delivery.py', '        if not summary_validator(summary):\n', '        if False:\n'), ('scripts/check_report_audit_m2_delivery.py', "            errors.append('证据缺失或不可读：'+record['summary']+'（'+type(exc).__name__+'）')\n", '            pass\n'), ('scripts/run_report_audit_offline_tests.py', '    if bool(parent)==bool(subject):\n', '    if False:\n'), ('scripts/run_report_audit_offline_tests.py', '    verifier(subject_commit)\n', '    # Mutant skips subject-source verification.\n')]}[M2_WORK_ITEM]
    parent={}
    with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
        for m in archive:
            p=Path(m.name)
            if m.isfile() and p.suffix in {'.py','.js','.md'} and not {'.git','data','.verification'}.intersection(p.parts) and not p.is_absolute() and '..' not in p.parts:
                parent[m.name]=archive.extractfile(m).read()
    tests=["tests/test_report_audit_m2_review_fixes.py" if M2_WORK_ITEM in {"n1","n2"} else f"tests/test_report_audit_m2_{M2_WORK_ITEM}.py"]
    js=f"tests/test_report_audit_m2_{M2_WORK_ITEM}_frontend.js"
    if (REPO/js).is_file():tests.append(js)
    current={p:(REPO/p).read_bytes() for p in parent if (REPO/p).is_file()}
    for p in CHANGED_SOURCES:
        if Path(p).suffix in {'.py','.js','.md'} and (REPO/p).is_file():current[p]=(REPO/p).read_bytes()
    for p in tests:current[p]=(REPO/p).read_bytes()
    cases=[]
    for index,name in enumerate(M2_PROBES[:1+len(mutations)]):
        folder=guard.root/M1_CASES/name;source=folder/'source';source.mkdir(parents=True)
        files=dict(parent if name=='parent' else current)
        for p in tests:files[p]=current[p]
        if name!='parent':
            path,before,after=mutations[index-1];original=files[path].decode('utf-8').replace('\r\n','\n')
            if original.count(before)!=1:raise ValueError('mutation not unique: '+name)
            files[path]=original.replace(before,after,1).encode('utf-8')
            (folder/'mutation.json').write_text(json.dumps({'file':path,'line':original[:original.index(before)].count('\n')+1,'before':before,'after':after},ensure_ascii=False,indent=2),encoding='utf-8')
        for path,content in files.items():
            target=source/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
        (folder/'source-manifest.json').write_text(json.dumps({'parent_ref':parent_ref,'kind':'parent_with_identical_new_tests' if name=='parent' else 'current_with_one_mutation',
            'source_sha256':{p:hashlib.sha256(b).hexdigest() for p,b in files.items()}},indent=2),encoding='utf-8')
        completed=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--m2-probe',name],
            cwd=REPO,env={**os.environ,'SURVEY_AUDIT_M1_SOURCE_ROOT':str(source)},capture_output=True,text=True,encoding='utf-8',timeout=180)
        (folder/'process.log').write_text(completed.stdout+completed.stderr,encoding='utf-8')
        value=json.loads((folder/'result.json').read_text('utf-8')) if (folder/'result.json').is_file() else {}
        meaningful=[r['test'] for r in value.get('failures',[]) if not any(s in r['trace'] for s in ('ImportError','ModuleNotFoundError','SyntaxError'))]
        node=value.get('frontend')
        node_failure=node and node['exit_code']==1 and node['failed_tests'] and not node['invalid_error']
        parent_control=M2_WORK_ITEM=='n3' and name=='parent'
        outcome=(completed.returncode==0 and not value.get('failures') and (node is None or node['exit_code']==0)) if parent_control else (completed.returncode==1 and (meaningful or node_failure))
        valid=outcome and (M2_WORK_ITEM!='n3' or value.get('tests_run',0)>0) and not value.get('errors') and value.get('test_sha256')==hashlib.sha256(current[tests[0]]).hexdigest()
        valid=valid and Path(value.get('jobs_module_file','')).resolve()==(source/'app/services/report_audit_jobs.py').resolve()
        cases.append({'name':name,'valid':bool(valid),'expectation':'pass_existing_guards' if parent_control else 'business_failure','meaningful_failures':meaningful,'result':str(folder/'result.json')})
    extra={}
    if M2_WORK_ITEM == 'w5':
        from tests.test_report_audit_m2_w5 import legacy_payload
        current_legacy=legacy_payload()
        parent_legacy=json.loads((guard.root/M1_CASES/'parent/result.json').read_text('utf-8')).get('legacy_payload')
        extra={'legacy_outputs_unchanged':current_legacy==parent_legacy,
               'legacy_output_hashes':{key:value['sha256'] for key,value in current_legacy.items()}}
        (guard.root/M1_CASES/'legacy-current.json').write_text(json.dumps(current_legacy,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'parent_ref':parent_ref,'cases':cases,**extra,'passed':all(c['valid'] for c in cases) and extra.get('legacy_outputs_unchanged',True)}


REUSE_ITEMS_PROBES=('parent','current','without-expansion','without-v13-fields','without-accepted-protection')


def reuse_items_probe(name,guard):
    folder=guard.root/'reuse-items-cases'/name
    test_name='tests.test_report_audit_v13_reuse_items'
    with (folder/'tests.log').open('w',encoding='utf-8') as log,redirect_stdout(log),redirect_stderr(log):
        result=unittest.TextTestRunner(stream=log,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(test_name))
        from tests.test_report_audit_v13_reuse_items import legacy_wire_hashes
        legacy=legacy_wire_hashes()
    from app.services import report_audit_registration,report_audit_jobs,report_audit_packing
    value={'name':name,'tests_run':result.testsRun,'passed':result.wasSuccessful(),
        'test_sha256':hashlib.sha256((SOURCE_REPO/'tests/test_report_audit_v13_reuse_items.py').read_bytes()).hexdigest(),
        'failures':[{'test':test.id(),'trace':trace} for test,trace in result.failures],
        'errors':[{'test':test.id(),'trace':trace} for test,trace in result.errors],
        'modules':{m.__name__:m.__file__ for m in (report_audit_registration,report_audit_jobs,report_audit_packing)},
        'legacy_wire_hashes':legacy}
    (folder/'result.json').write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
    guard.save_evidence()
    return 0 if value['passed'] else 1


def reuse_items_evidence(guard,archive_bytes,parent_ref):
    """Run identical tests against the actual parent, current, and three mutants."""
    parent={}
    with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
        for member in archive:
            path=Path(member.name)
            if (member.isfile() and not path.is_absolute() and '..' not in path.parts
                    and (path.parts[0] in {'app','scripts','tests'} or len(path.parts)==1) and path.suffix=='.py'
                    and not {'data','.git','.verification'}.intersection(path.parts)):
                parent[member.name]=archive.extractfile(member).read()
    paths=('app/services/report_audit_registration.py','app/services/report_audit_jobs.py','app/services/report_audit_packing.py')
    test_path='tests/test_report_audit_v13_reuse_items.py';test_bytes=(REPO/test_path).read_bytes()
    current={**parent,**{p:(REPO/p).read_bytes() for p in paths}}
    mutations={
        'without-expansion':(paths[0],'                raw = _expand_reuse_row(wire, context)','                raw = deepcopy(wire)'),
        'without-v13-fields':(paths[0],'        fields.update(field for field, _ in mention_fields(protocol_contract))','        fields.update(())'),
        'without-accepted-protection':(paths[0],'    accepted_by_local = {r["item_id"]: r for r in accepted_items if set(r["fragment_ids"]).intersection(owner_ids)}',
            '    accepted_items = (); accepted_by_local = {}'),
    }
    cases=[]
    for name in REUSE_ITEMS_PROBES:
        folder=guard.root/'reuse-items-cases'/name;source=folder/'source';source.mkdir(parents=True)
        files={**(parent if name=='parent' else current),test_path:test_bytes}
        if name in mutations:
            path,before,after=mutations[name];text=files[path].decode('utf-8').replace('\r\n','\n')
            if text.count(before)!=1:raise ValueError('mutation must select one reviewed location: '+name)
            files[path]=text.replace(before,after,1).encode('utf-8')
            (folder/'mutation.json').write_text(json.dumps({'file':path,'line':text[:text.index(before)].count('\n')+1,
                'before':before,'after':after},ensure_ascii=False,indent=2),encoding='utf-8')
        for path,content in files.items():
            target=source/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
        (folder/'source-manifest.json').write_text(json.dumps({'parent_ref':parent_ref,
            'kind':'actual_parent_with_identical_new_tests' if name=='parent' else 'current' if name=='current' else 'current_with_one_mutation',
            'source_sha256':{p:hashlib.sha256(b).hexdigest() for p,b in files.items()}},indent=2),encoding='utf-8')
        completed=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--reuse-items-probe',name],
            cwd=REPO,env={**os.environ,'SURVEY_AUDIT_REUSE_ITEMS':'1','SURVEY_AUDIT_M1_SOURCE_ROOT':str(source)},
            capture_output=True,text=True,encoding='utf-8',timeout=180)
        (folder/'process.log').write_text(completed.stdout+completed.stderr,encoding='utf-8')
        receipt=json.loads((folder/'result.json').read_text('utf-8')) if (folder/'result.json').is_file() else {}
        failures=[f['test'] for f in receipt.get('failures',[]) if not any(x in f['trace'] for x in ('ImportError','ModuleNotFoundError','SyntaxError'))]
        valid=(completed.returncode==0 and receipt.get('passed')) if name=='current' else (completed.returncode==1 and bool(failures))
        valid=valid and not receipt.get('errors') and receipt.get('test_sha256')==hashlib.sha256(test_bytes).hexdigest()
        valid=valid and all(Path(receipt.get('modules',{}).get('app.services.'+Path(p).stem,'')).resolve()==(source/p).resolve() for p in paths)
        cases.append({'name':name,'valid':bool(valid),'meaningful_failures':failures,'result':str(folder/'result.json'),
            'legacy_wire_hashes':receipt.get('legacy_wire_hashes')})
    same_legacy=all(c['legacy_wire_hashes']==cases[0]['legacy_wire_hashes'] for c in cases)
    return {'parent_ref':parent_ref,'cases':cases,'legacy_wire_hashes_unchanged':same_legacy,
        'passed':all(c['valid'] for c in cases) and same_legacy}


def main(argv=None):
    global M1_BATCH, M1_CASES, M1_REVIEW_FIXES, M2_WORK_ITEM, M1_EVIDENCE_PARENT_REF
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("isolation", "related", "catalog", "player-labels", "protocol-v13", "m1-b3", "m1-b4", "m1-b5", "m1-b6", "m1-review-fixes", "m2-w0", "m2-w1", "m2-w2", "m2-w3", "m2-w4", "m2-w5", "m2-w6", "m2-w7", "m2-n3", "reuse-items"), default="isolation")
    parser.add_argument("--probe", choices=PROBES)
    parser.add_argument("--checks", action="store_true", help="also run boundaries and compileall")
    parser.add_argument('--reuse-items-evidence',action='store_true',help='actual HEAD baseline and three isolated short-reference mutants')
    parser.add_argument('--reuse-items-probe',choices=REUSE_ITEMS_PROBES)
    parser.add_argument('--reuse-items-replay',help='read saved Sonnet C3 artifacts; no model calls')
    parser.add_argument("--frontend", action="store_true", help="run the fixed offline Node test list and syntax checks")
    parser.add_argument("--m1-b3-evidence", action="store_true", help="run identical new tests on parent and three isolated mutations")
    parser.add_argument("--m1-evidence", type=int, choices=(4, 5, 6))
    parser.add_argument("--m1-review-evidence", action="store_true", help="verify T1-T3 on actual parent and three isolated mutations")
    parser.add_argument("--m1-b3-probe", choices=M1_B3_PROBES + M1_NUMERIC_PROBES + M1_IDENTITY_PROBES + M1_RANKING_PROBES + M1_REVIEW_PROBES)
    parser.add_argument("--measure-v13-source", help="read saved .verification/report-audit-target-v12 fixtures only")
    parser.add_argument("--measure-v13-review", help="optional previously saved offline review annotations")
    parser.add_argument("--player-label-fixtures", help="read saved approved-A-live-01 requests for label input comparison")
    parser.add_argument("--m2-evidence",choices=('w0','w1','w2','w3','w4','w5','w6','w7','n1','n2','n3'))
    parser.add_argument("--m2-probe",choices=M2_PROBES)
    parser.add_argument("--evidence-parent",help="提交前明确指定实际父基线")
    parser.add_argument("--evidence-subject",help="提交后指定被复验提交，核对源码并使用其真实父提交")
    parser.add_argument("--measure-m2-perf",action="store_true",help="five-repeat PERF-01 on fixed pre-M1 and M1 repair source copies")
    parser.add_argument("--m2-perf-probe",choices=tuple(M2_PERF_REFS))
    args = parser.parse_args(argv)
    reuse_parent=subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip() if args.reuse_items_evidence else None
    reuse_archive=subprocess.check_output(['git','archive',reuse_parent],cwd=REPO) if reuse_parent else None
    perf_archives={name:subprocess.check_output(["git","archive",ref],cwd=REPO) for name,ref in M2_PERF_REFS.items()} if args.measure_m2_perf else {}
    if args.m2_evidence:
        M2_WORK_ITEM=args.m2_evidence;M1_CASES=f'm2-{M2_WORK_ITEM}-cases';os.environ['SURVEY_AUDIT_M2_WORK_ITEM']=M2_WORK_ITEM
    m2_parent=None;m2_archive=None;m2_selection=None
    if args.m2_evidence:
        try:m2_selection=select_m2_evidence_reference(args.evidence_parent,args.evidence_subject)
        except ValueError as exc:parser.error(str(exc))
        m2_parent=m2_selection['parent_ref']
        m2_archive=subprocess.check_output(['git','archive',m2_parent],cwd=REPO)
    elif args.evidence_parent or args.evidence_subject:
        parser.error('证据基线参数须与--m2-evidence一起使用')
    if args.m1_review_evidence or args.suite == "m1-review-fixes":
        if args.m1_evidence or args.m1_b3_evidence:
            parser.error("choose either a numbered batch or review fixes")
        M1_REVIEW_FIXES = True
        M1_CASES = "m1-review-cases"
        os.environ["SURVEY_AUDIT_M1_REVIEW_FIXES"] = "1"
    if args.m1_evidence:
        M1_BATCH = args.m1_evidence
        M1_CASES = f"m1-b{M1_BATCH}-cases"
        os.environ["SURVEY_AUDIT_M1_BATCH"] = str(M1_BATCH)
    M1_EVIDENCE_PARENT_REF = historical_evidence_parent(M1_BATCH, review=M1_REVIEW_FIXES)
    parent_archive = subprocess.check_output(["git", "archive", M1_EVIDENCE_PARENT_REF], cwd=REPO) if args.m1_b3_evidence or args.m1_evidence or args.m1_review_evidence else None
    needs_baseline = not args.probe and (args.suite in {"related", "protocol-v13", "m1-b5", "m1-b6"} or args.frontend)
    baseline = read_protocol_baseline() if needs_baseline and _GUARD is None else None
    guard = ensure_offline_environment()
    guard.frontend_enabled = args.frontend
    sys.path.insert(0, str(SOURCE_REPO))
    if args.reuse_items_probe:
        return reuse_items_probe(args.reuse_items_probe,guard)
    if args.m2_perf_probe:
        from scripts.measure_report_audit_m2_perf import measure as measure_perf
        folder=guard.root/M1_CASES/args.m2_perf_probe
        with (folder/"measurement.log").open("w",encoding="utf-8") as log,redirect_stdout(log),redirect_stderr(log):
            measure_perf(5,folder)
        guard.save_evidence()
        return 0
    if args.m2_probe:
        return m2_probe(args.m2_probe,guard)
    if args.m1_b3_probe:
        return m1_probe(args.m1_b3_probe, guard)
    if args.probe:
        if args.probe in NEGATIVE_PROBES:
            # A real failing unittest proves the guard, rather than merely
            # returning a preselected status from a probe endpoint.
            with guard.evidence_path("probe-tests", "log").open("w", encoding="utf-8") as stream:
                control = unittest.FunctionTestCase(lambda: probe(args.probe), description=args.probe)
                result = unittest.TextTestRunner(stream=stream, verbosity=2).run(control)
            guard.save_evidence()
            value = {"probe": args.probe, "tests_run": result.testsRun, "errors": len(result.errors),
                     "failures": len(result.failures), "passed": result.wasSuccessful()
                     and not guard.snapshot()["unexpected_blocks"], **guard.snapshot()}
            guard.evidence_path("probe").write_text(
                json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(value, ensure_ascii=True))
            return 0 if value["passed"] else 1
        try:
            value = probe(args.probe)
        except OfflineViolation:
            guard.save_evidence()
            value = {"probe": args.probe, "passed": False, **guard.snapshot()}
            guard.evidence_path("probe").write_text(
                json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(value, ensure_ascii=True))
            return 1
        print(json.dumps(value, ensure_ascii=True))
        return 0
    if needs_baseline:
        folder = guard.root / "protocol-v13" / "baseline"
        if baseline:
            folder.mkdir(parents=True, exist_ok=False)
            for path, content in baseline.items():
                (folder / Path(path).name).write_bytes(content)
            (folder / "manifest.json").write_text(json.dumps({"ref": PROTOCOL_BASELINE_REF,
                "source_sha256": {path: hashlib.sha256(content).hexdigest() for path, content in baseline.items()}}, indent=2), encoding="utf-8")
        if not (folder / "manifest.json").is_file():
            raise RuntimeError("protocol validation requires retained baseline sources")
    names = ((DEFAULT_TESTS + ("tests.test_report_audit_m1_review_fixes",)) if args.suite == "m1-review-fixes" else (DEFAULT_TESTS + ("tests.test_report_audit_m1_b6",)) if args.suite == "m1-b6" else (DEFAULT_TESTS + ("tests.test_report_audit_m1_b5",)) if args.suite == "m1-b5" else (DEFAULT_TESTS + ("tests.test_report_audit_m1_b4",)) if args.suite == "m1-b4" else (DEFAULT_TESTS + ("tests.test_report_audit_m1_b3",)) if args.suite == "m1-b3"
             else RELATED_TESTS if args.suite == "related" else PLAYER_LABEL_TESTS if args.suite == "player-labels"
             else PROTOCOL_V13_TESTS if args.suite == "protocol-v13" else DEFAULT_TESTS)
    if args.suite in ('m2-w0','m2-w1','m2-w2','m2-w3','m2-w4','m2-w5','m2-w6','m2-w7','m2-n3'):names=DEFAULT_TESTS+(f'tests.test_report_audit_m2_{args.suite[-2:]}',)
    if args.suite == "catalog": names = DEFAULT_TESTS + ("tests.test_report_audit_catalog_capabilities",)
    if args.suite=='reuse-items':names=DEFAULT_TESTS+('tests.test_report_audit_v13_reuse_items',)
    started = time.perf_counter()
    summary = {"started_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
               "operator": "Codex", "suite": args.suite, "modules": list(names),
               "real_model_tokens": 0, "checks": {},
               "source_sha256": {path: hashlib.sha256((REPO / path).read_bytes()).hexdigest()
                                 for path in CHANGED_SOURCES}}
    with (guard.root / "tests.log").open("w", encoding="utf-8") as log:
        with redirect_stdout(log), redirect_stderr(log):
            suite = unittest.TestSuite()
            summary["module_test_counts"] = {}
            for name in names:
                module_suite = unittest.defaultTestLoader.loadTestsFromName(name)
                summary["module_test_counts"][name] = module_suite.countTestCases()
                suite.addTests(module_suite)
            result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
            summary.update(tests_run=result.testsRun, failures=len(result.failures),
                           errors=len(result.errors), skipped=len(result.skipped))
            if needs_baseline:
                from tests.test_report_audit_v13_protocol import write_browser_fixture
                summary["protocol_v13_browser_fixture"] = write_browser_fixture(guard.root / "protocol-v13")
            if args.suite in {"related", "m1-b3"}:
                from tests.test_report_audit_m1_b3 import write_browser_fixture as write_m1_browser
                summary["m1_b3_browser_fixture"] = write_m1_browser(guard.root / "m1-b3-browser")
            if args.suite in {"related", "m1-b4"}:
                from tests.test_report_audit_m1_b4 import write_browser_fixture as write_b4_browser
                summary["m1_b4_browser_fixture"] = write_b4_browser(guard.root / "m1-b4-browser")
            if args.suite in {"related", "m1-b5"}:
                from tests.test_report_audit_m1_b5 import write_browser_fixture as write_b5_browser
                summary["m1_b5_browser_fixture"] = write_b5_browser(guard.root / "m1-b5-browser")
            if args.suite in {"related", "m1-b6"}:
                from tests.test_report_audit_m1_b6 import write_browser_fixture as write_b6_browser
                summary["m1_b6_browser_fixture"] = write_b6_browser(guard.root / "m1-b6-browser")
            if args.suite in {"related","m2-w2"}:
                from tests.test_report_audit_m2_w2 import write_browser_fixture as write_w2_browser
                summary['m2_w2_browser_fixture']=write_w2_browser(guard.root/'m2-browser')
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
                    for path in CHANGED_SOURCES if path.endswith(".py"))
    if args.player_label_fixtures:
        from tests.test_report_postwrite_player_labels import measure_saved_writer_requests
        summary["player_label_measurement"] = measure_saved_writer_requests(
            args.player_label_fixtures, guard.root / "player-labels")
        summary["checks"]["player_label_sources_unchanged"] = summary["player_label_measurement"]["source_unchanged"]
    if args.measure_v13_source:
        from scripts.measure_report_audit_v13_offline import run_measurement
        summary["measurement"] = run_measurement(REPO, args.measure_v13_source,
            guard.root / "offline-measure-01", review_path=args.measure_v13_review)
        summary["checks"]["measurement_sources_unchanged"] = summary["measurement"]["source_unchanged"]
    if args.measure_m2_perf:
        receipts=[]
        for name,raw_archive in perf_archives.items():
            folder=guard.root/M1_CASES/name;source=folder/"source";source.mkdir(parents=True)
            hashes={}
            with tarfile.open(fileobj=io.BytesIO(raw_archive)) as archive:
                for member in archive:
                    path=Path(member.name)
                    if (not member.isfile() or path.suffix not in {".py",".js",".json",".txt"}
                            or {"data",".git",".verification"}.intersection(path.parts) or path.name==".env"
                            or path.is_absolute() or ".." in path.parts):continue
                    content=archive.extractfile(member).read();target=source/path
                    target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(content)
                    hashes[member.name]=hashlib.sha256(content).hexdigest()
            script_path="scripts/measure_report_audit_m2_perf.py";script=(REPO/script_path).read_bytes()
            (source/script_path).write_bytes(script)
            (folder/"source-manifest.json").write_text(json.dumps({"ref":M2_PERF_REFS[name],"source_sha256":hashes,
                "identical_measurement_script":hashlib.sha256(script).hexdigest()},indent=2),encoding="utf-8")
            completed=subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),"--m2-perf-probe",name],cwd=REPO,
                env={**os.environ,"SURVEY_AUDIT_M1_SOURCE_ROOT":str(source)},capture_output=True,text=True,encoding="utf-8",timeout=14400)
            (folder/"process.log").write_text(completed.stdout+completed.stderr,encoding="utf-8")
            receipts.append({"name":name,"ref":M2_PERF_REFS[name],"exit_code":completed.returncode,"measurement":str(folder/"measurement.json")})
        summary["m2_perf"]=receipts
        summary["checks"]["m2_perf"]=all(row["exit_code"]==0 and Path(row["measurement"]).is_file() for row in receipts)
    if args.frontend:
        summary["frontend"] = {"modules": list(FRONTEND_TESTS), "node": NODE,
            "limits": "Node subprocesses do not inherit Python audit hooks; fixed reviewed tests use synthetic data, not an OS sandbox."}
        if NODE:
            commands = [[NODE, "--test", *(str(REPO / path) for path in FRONTEND_TESTS)]]
            commands.extend([NODE, "--check", str(REPO / path)] for path in CHANGED_SOURCES if path.endswith(".js"))
            receipts = []
            for index, command in enumerate(commands):
                completed = subprocess.run(command, cwd=REPO, capture_output=True, text=True, encoding="utf-8", timeout=120)
                (guard.root / f"frontend-{index}.log").write_text(completed.stdout + completed.stderr, encoding="utf-8")
                receipts.append({"command": command, "exit_code": completed.returncode, "log": f"frontend-{index}.log"})
            summary["frontend"]["receipts"] = receipts
            summary["checks"]["frontend"] = all(row["exit_code"] == 0 for row in receipts)
        else:
            summary["checks"]["frontend"] = False
    if args.m1_b3_evidence or args.m1_evidence or args.m1_review_evidence:
        key = "m1_review_evidence" if M1_REVIEW_FIXES else f"m1_b{M1_BATCH}_evidence"
        summary[key] = m1_evidence(guard, parent_archive)
        summary["checks"]["m1_review_parent_and_mutations" if M1_REVIEW_FIXES else f"m1_b{M1_BATCH}_parent_and_mutations"] = summary[key]["passed"]
    if args.m2_evidence:
        summary['m2_evidence']=m2_evidence(guard,m2_archive,m2_parent)
        summary['m2_evidence']['selection']=m2_selection
        summary['checks']['m2_parent_and_mutations']=summary['m2_evidence']['passed']
    if args.reuse_items_evidence:
        summary['reuse_items_evidence']=reuse_items_evidence(guard,reuse_archive,reuse_parent)
        summary['checks']['reuse_items_parent_and_mutations']=summary['reuse_items_evidence']['passed']
    if args.reuse_items_replay:
        from tests.test_report_audit_v13_reuse_items import replay_saved_sonnet
        replay=replay_saved_sonnet(args.reuse_items_replay,guard.root/'saved-sonnet-replay')
        summary['saved_sonnet_replay']=replay
        summary['checks']['saved_sonnet_source_and_accepted_unchanged']=replay['source_unchanged'] and replay['accepted_rows_unchanged']
    summary["checks"]["source_unchanged_during_validation"] = all(
        hashlib.sha256((REPO / path).read_bytes()).hexdigest() == expected
        for path, expected in summary["source_sha256"].items())
    guard.save_evidence()
    evidence, evidence_check = inspect_evidence(guard.root)
    summary["checks"]["evidence_complete"] = evidence_check["passed"]
    summary["evidence_validation"] = evidence_check
    validation = [item for item in evidence if item["role"] == "validation"]
    controls = [item for item in evidence if item["role"] == "negative-control"]
    summary.update(elapsed_seconds=round(time.perf_counter() - started, 3),
                   guard_processes=len(evidence), validation_processes=len(validation), negative_control_processes=len(controls),
                   unexpected_blocks=sum(p["unexpected_blocks"] for p in validation),
                   expected_blocks=sum(sum(b["expected"] for b in p["blocks"]) for p in evidence),
                   real_http_requests=sum(p["real_http_requests"] for p in validation),
                   real_data_read_attempts=sum(p["real_data_read_attempts"] for p in validation),
                   negative_control_http_requests=sum(p["real_http_requests"] for p in controls),
                   negative_control_data_read_attempts=sum(p["real_data_read_attempts"] for p in controls),
                   all_intercepted_http_requests=sum(p["real_http_requests"] for p in evidence),
                   http_counter_semantics="counts actual blocked HTTPX transport attempts; workload and deliberately failing control subprocesses are reported separately",
                   limits=guard.snapshot()["limits"],
                   isolation_root=str(guard.root))
    summary["passed"] = (result.wasSuccessful() and not summary["unexpected_blocks"]
                         and not summary["real_http_requests"] and not summary["real_data_read_attempts"]
                         and all(summary["checks"].values()))
    if M2_WORK_ITEM == "w7":
        summary["passed"] = valid_offline_summary(summary)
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
