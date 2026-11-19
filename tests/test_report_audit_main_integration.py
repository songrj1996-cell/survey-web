"""Exercise the merged lifespan without importing app.main or starting services."""
from __future__ import annotations

import ast
import asyncio
from contextlib import asynccontextmanager, redirect_stderr, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
# The reusable runner auto-installs its default guard when ROOT_ENV is set.
# Select this entry point's approved root first, also in Windows spawn workers.
_inherited_root = os.environ.pop('SURVEY_AUDIT_OFFLINE_ROOT', None)
from scripts import run_report_audit_offline_tests as offline

# Catalog tests deliberately accept only .test-artifacts or .test-tmp DATA_DIR.
# Keep the same guards, using the approved artifacts root rather than relaxing
# that independent assertion or importing configuration before isolation.
offline.EVIDENCE = REPO / '.test-artifacts/report-audit-main-integration'
if _inherited_root is not None:
    os.environ['SURVEY_AUDIT_OFFLINE_ROOT'] = _inherited_root
GUARD = offline.ensure_offline_environment()
LIFESPANS = ('navigation_lifespan', 'group_workflow_lifespan',
             'catalog_sync_lifespan', 'audit_jobs_lifespan')


class StartupFailure(Exception):
    pass


def lifespan_fixture(events, *, fail_on=None):
    """Compile only the actual lifespan function; all external effects are doubles."""
    source = ast.parse((REPO / 'app/main.py').read_text('utf-8'))
    node = next(n for n in source.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'app_lifespan')
    imported = {alias.asname or alias.name: n.module for n in source.body
                if isinstance(n, ast.ImportFrom) for alias in n.names}
    assert imported['catalog_sync_lifespan'] == 'app.services.llm_model_catalog_sync'
    assert imported['audit_jobs_lifespan'] == 'app.services.report_audit_jobs'

    def context(name):
        @asynccontextmanager
        async def run(app):
            events.append((name, 'enter', app))
            if name == fail_on:
                raise StartupFailure(name)
            try:
                yield
            finally:
                events.append((name, 'exit', app))
        return run

    namespace = {'asynccontextmanager': asynccontextmanager,
                 'configure_runtime_logging': lambda: events.append(('logging', 'configure', None)),
                 **{name: context(name) for name in LIFESPANS}}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(REPO / 'app/main.py'), 'exec'), namespace)
    return namespace['app_lifespan']


class MainLifespanIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_background_services_enter_once_and_close_in_reverse_order(self):
        events = []; app = object()
        async with lifespan_fixture(events)(app):
            self.assertEqual([r[0] for r in events if r[1] == 'enter'], list(LIFESPANS))
        self.assertEqual([r[0] for r in events if r[1] == 'exit'], list(reversed(LIFESPANS)))
        self.assertTrue(all(r[2] is app for r in events if r[1] in ('enter', 'exit')))
        self.assertEqual(sum(r[0] == 'logging' for r in events), 1)

    async def test_partial_startup_failure_closes_only_successfully_started_services(self):
        for failed in ('catalog_sync_lifespan', 'audit_jobs_lifespan'):
            with self.subTest(failed=failed):
                events = []
                with self.assertRaisesRegex(StartupFailure, failed):
                    async with lifespan_fixture(events, fail_on=failed)(object()):
                        self.fail('application must not enter after startup failure')
                cutoff = LIFESPANS.index(failed)
                self.assertEqual([r[0] for r in events if r[1] == 'enter'], list(LIFESPANS[:cutoff + 1]))
                self.assertEqual([r[0] for r in events if r[1] == 'exit'], list(reversed(LIFESPANS[:cutoff])))

    async def test_application_error_and_cancellation_unwind_all_started_services(self):
        for error in (RuntimeError('synthetic application failure'), asyncio.CancelledError()):
            with self.subTest(error=type(error).__name__):
                events = []
                with self.assertRaises(type(error)):
                    async with lifespan_fixture(events)(object()):
                        raise error
                self.assertEqual([r[0] for r in events if r[1] == 'exit'], list(reversed(LIFESPANS)))


BACKEND_MODULES = ('tests.test_report_audit_main_integration',
                   'tests.test_llm_model_catalog_sync', 'tests.test_llm_model_settings',
                   'tests.test_llm_model_settings_routes', 'tests.test_reward_batches')


def run_backend(modules=BACKEND_MODULES):
    """All imports and multiprocessing workers inherit isolation before config."""
    started = time.perf_counter()
    counts = {}
    from app.core import config
    from tests import test_llm_model_catalog_sync as catalog_tests
    catalog_data = GUARD.root / '.test-artifacts/data'
    catalog_data.mkdir(parents=True)
    with (GUARD.root / 'integration-backend.log').open('w', encoding='utf-8') as log:
        with redirect_stdout(log), redirect_stderr(log):
            suite = unittest.TestSuite()
            for name in modules:
                if not any(name == allowed or name.startswith(allowed + '.') for allowed in BACKEND_MODULES):
                    raise ValueError('test outside approved integration modules')
                tests = unittest.defaultTestLoader.loadTestsFromName(name)
                counts[name] = tests.countTestCases()
                suite.addTests(tests)
            # Relocate only the catalog fixture root and DATA_DIR so its fixed
            # performance.json stays inside this run. Business assertions and
            # actual session/config persistence execute unchanged.
            with patch.object(catalog_tests, 'ROOT', GUARD.root), patch.object(config, 'DATA_DIR', str(catalog_data)):
                result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    GUARD.save_evidence()
    receipts = [json.loads(p.read_text('utf-8')) for p in GUARD.root.glob('guard-*.json')]
    violations = {k: sum(r[k] for r in receipts) for k in
                  ('unexpected_blocks', 'real_http_requests', 'real_data_read_attempts')}
    summary = {'modules': counts, 'tests_run': result.testsRun, 'failures': len(result.failures),
               'errors': len(result.errors), 'skipped': len(result.skipped), **violations,
               'real_model_calls': 0, 'guard_processes': len(receipts),
               'elapsed_seconds': round(time.perf_counter() - started, 3),
               'app_main_imported': 'app.main' in sys.modules,
               'runtime_module_files': {name: sys.modules[name].__file__ for name in
                                        ('app.core.config', 'app.storage.sessions', 'app.services.llm_model_catalog_sync')
                                        if name in sys.modules},
               'source_sha256': {p: hashlib.sha256((REPO / p).read_bytes()).hexdigest() for p in
                                 ('app/main.py', 'tests/test_report_audit_main_integration.py')},
               'isolation_root': str(GUARD.root),
               'limits': 'Lifespan composition uses actual AST and synthetic contexts; no real startup or recovery cancellation proof.'}
    summary['passed'] = result.wasSuccessful() and not any(violations.values()) and not summary['app_main_imported']
    (GUARD.root / 'integration-backend-summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(run_backend(tuple(sys.argv[1:]) or BACKEND_MODULES))
