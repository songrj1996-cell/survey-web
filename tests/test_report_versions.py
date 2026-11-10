from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.services import history_service, report_history, report_versions
from app.storage import history as history_storage


def _snapshot(title: str, *, created_at: str) -> dict:
    return {
        "report_md": f"# {title}\n\n正文",
        "title": title,
        "qa_context_md": f"<report>{title}</report>",
        "qa_messages": [{"role": "user", "content": f"关于{title}"}],
        "qa_provider": "direct_llm",
        "qa_model": f"qa-{title}",
        "report_writer_provider": "direct_llm",
        "report_writer_model": f"writer-{title}",
        "analyst_conv_id": f"conv-{title}",
        "analyst_app": "standard",
        "created_at": created_at,
    }


def _usage(model: str, *, total_tokens: int) -> dict:
    input_tokens = total_tokens - 10
    return {
        "schema_version": 1,
        "phases": {
            "writing": {
                "models_used": [model],
                "fallback_models_used": [],
                "input_tokens": input_tokens,
                "output_tokens": 10,
                "total_tokens": total_tokens,
                "call_count": 1,
                "usage_reported_call_count": 1,
                "usage_missing_call_count": 0,
            },
        },
        "totals": {
            "models_used": [model],
            "fallback_models_used": [],
            "input_tokens": input_tokens,
            "output_tokens": 10,
            "total_tokens": total_tokens,
            "call_count": 1,
            "usage_reported_call_count": 1,
            "usage_missing_call_count": 0,
        },
    }


class ReportVersionTests(unittest.TestCase):
    def test_legacy_report_projects_read_only_v1_and_resolves_active_or_explicit(self):
        source = {
            "report_md": "# 旧报告\n\n旧正文",
            "title": "旧报告",
            "created_at": "2026-08-01T10:00:00",
            "qa_context_md": "<report>旧报告</report>",
            "qa_messages": [{"role": "user", "content": "旧问题"}],
            "qa_provider": "direct_llm",
            "qa_model": "qa-old",
            "report_writer_provider": "direct_llm",
            "report_writer_model": "writer-old",
            "analyst_conv_id": "legacy-conv",
            "analyst_app": "standard",
        }
        before = deepcopy(source)

        versions = report_versions.normalize_report_versions(source)

        self.assertEqual(source, before)
        self.assertNotIn("report_versions", source)
        self.assertEqual(len(versions), 1)
        self.assertEqual(versions[0]["version"], 1)
        self.assertEqual(versions[0]["kind"], "initial")
        self.assertIsNone(versions[0]["base_version"])
        self.assertEqual(versions[0]["report_md"], source["report_md"])
        self.assertEqual(
            report_versions.resolve_report_version(source),
            versions[0],
        )
        self.assertEqual(
            report_versions.resolve_report_version(source, "V1"),
            versions[0],
        )

        summaries = report_versions.report_version_summaries(source)
        self.assertEqual(
            set(summaries[0]),
            {
                "version",
                "kind",
                "base_version",
                "instruction",
                "created_at",
                "title",
            },
        )
        self.assertNotIn("report_md", summaries[0])
        self.assertNotIn("qa_context_md", summaries[0])
        self.assertNotIn("report_llm_usage", versions[0])
        self.assertNotIn("report_llm_usage", summaries[0])

    def test_usage_is_bound_to_each_version_and_absent_usage_never_inherits(self):
        first_usage = _usage("writer-v1", total_tokens=110)
        second_usage = _usage("writer-v2", total_tokens=220)
        source = {
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
            "report_llm_usage": first_usage,
        }
        report_versions.sync_active_report_version(source)
        second_input = _snapshot("第二版", created_at="2026-08-02T10:00:00")
        second_input["report_llm_usage"] = second_usage

        report_versions.append_report_version(source, second_input)

        self.assertEqual(
            report_versions.resolve_report_version(source, 1)["report_llm_usage"],
            first_usage,
        )
        self.assertEqual(
            report_versions.resolve_report_version(source, 2)["report_llm_usage"],
            second_usage,
        )
        self.assertEqual(source["report_llm_usage"], second_usage)
        self.assertIsNot(source["report_llm_usage"], second_input["report_llm_usage"])

        report_versions.append_report_version(
            source,
            _snapshot("第三版", created_at="2026-08-03T10:00:00"),
        )
        self.assertNotIn(
            "report_llm_usage",
            report_versions.resolve_report_version(source, 3),
        )
        self.assertNotIn("report_llm_usage", source)

        source["active_report_version"] = 1
        report_versions.sync_active_report_version(source)
        self.assertEqual(source["report_llm_usage"], first_usage)
        source["active_report_version"] = 3
        report_versions.sync_active_report_version(source)
        self.assertNotIn("report_llm_usage", source)

    def test_usage_requires_an_object_and_can_be_explicitly_cleared(self):
        source = {
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
            "report_llm_usage": _usage("writer-v1", total_tokens=110),
        }
        report_versions.sync_active_report_version(source)

        cleared = report_versions.update_report_version(
            source,
            1,
            report_llm_usage=None,
        )

        self.assertNotIn("report_llm_usage", cleared)
        self.assertNotIn("report_llm_usage", source)
        self.assertNotIn("report_llm_usage", source["report_versions"][0])

        with self.assertRaisesRegex(ValueError, "report_llm_usage 必须是对象"):
            report_versions.update_report_version(
                source,
                1,
                report_llm_usage=123,
            )

    def test_append_legacy_v1_to_v2_and_mirrors_active_snapshot(self):
        source = {
            "report_md": "# V1 报告\n\n第一版",
            "title": "V1 报告",
            "created_at": "2026-08-01T10:00:00",
            "qa_context_md": "<report>V1</report>",
            "qa_messages": [],
            "report_writer_provider": "direct_llm",
            "report_writer_model": "writer-v1",
            "analyst_conv_id": "conv-v1",
            "analyst_app": "standard",
        }
        second_input = _snapshot("V2 报告", created_at="2026-08-02T10:00:00")

        second = report_versions.append_report_version(
            source,
            second_input,
            instruction="聚焦流失原因",
        )

        self.assertEqual(second["version"], 2)
        self.assertEqual(second["kind"], "regenerate")
        self.assertEqual(second["base_version"], 1)
        self.assertEqual(second["instruction"], "聚焦流失原因")
        self.assertEqual(source["active_report_version"], 2)
        self.assertEqual(source["next_report_version"], 3)
        self.assertEqual(
            [item["version"] for item in source["report_versions"]],
            [1, 2],
        )
        self.assertEqual(source["report_md"], second_input["report_md"])
        self.assertEqual(source["title"], second_input["title"])
        self.assertEqual(source["qa_context_md"], second_input["qa_context_md"])
        self.assertEqual(source["qa_messages"], second_input["qa_messages"])
        self.assertEqual(
            source["report_writer_model"],
            second_input["report_writer_model"],
        )
        self.assertEqual(source["analyst_conv_id"], "conv-V2 报告")
        self.assertEqual(
            report_versions.resolve_report_version(source, 1)["title"],
            "V1 报告",
        )
        self.assertEqual(
            report_versions.resolve_report_version(source)["title"],
            "V2 报告",
        )

    def test_sync_materializes_initial_version_and_honors_selected_active(self):
        source = {
            "report_md": "# 初始报告\n\n正文",
            "title": "初始报告",
            "created_at": "2026-08-01T10:00:00",
        }
        initial = report_versions.sync_active_report_version(source)
        self.assertEqual(initial["version"], 1)
        self.assertEqual(source["active_report_version"], 1)
        self.assertEqual(source["next_report_version"], 2)
        self.assertEqual(len(source["report_versions"]), 1)

        report_versions.append_report_version(
            source,
            _snapshot("第二版", created_at="2026-08-02T10:00:00"),
        )
        source["active_report_version"] = 1
        active = report_versions.sync_active_report_version(source)
        self.assertEqual(active["version"], 1)
        self.assertEqual(source["title"], "初始报告")
        self.assertEqual(source["next_report_version"], 3)

    def test_version_limit_and_invalid_append_leave_source_unchanged(self):
        source = {
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
        }
        report_versions.sync_active_report_version(source)
        with patch.object(report_versions, "MAX_REPORT_VERSIONS", 2):
            report_versions.append_report_version(
                source,
                _snapshot("第二版", created_at="2026-08-02T10:00:00"),
            )
            before_limit = deepcopy(source)
            with self.assertRaisesRegex(ValueError, "已达上限"):
                report_versions.append_report_version(
                    source,
                    _snapshot("第三版", created_at="2026-08-03T10:00:00"),
                )
            self.assertEqual(source, before_limit)

        before_invalid = deepcopy(source)
        with self.assertRaisesRegex(ValueError, "基础报告版本 V99 不存在"):
            report_versions.append_report_version(
                source,
                _snapshot("错误版本", created_at="2026-08-03T10:00:00"),
                base_version=99,
            )
        self.assertEqual(source, before_invalid)

    def test_update_materializes_legacy_and_only_active_update_changes_top_level(self):
        source = {
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
            "qa_messages": [],
        }
        updated_first = report_versions.update_report_version(
            source,
            1,
            qa_context_md="<report>第一版完整上下文</report>",
            qa_messages=[{"role": "user", "content": "新问题"}],
            qa_provider="direct_llm",
            qa_model="qa-v1",
        )
        self.assertEqual(updated_first["version"], 1)
        self.assertEqual(source["active_report_version"], 1)
        self.assertEqual(len(source["report_versions"]), 1)
        self.assertEqual(source["qa_messages"], updated_first["qa_messages"])
        self.assertEqual(source["qa_model"], "qa-v1")

        report_versions.append_report_version(
            source,
            _snapshot("第二版", created_at="2026-08-02T10:00:00"),
        )
        active_before = {
            field: deepcopy(source[field])
            for field in (
                "report_md",
                "title",
                "qa_context_md",
                "qa_messages",
                "report_writer_model",
            )
        }
        renamed_first = report_versions.update_report_version(
            source,
            1,
            title="第一版改名",
            report_md="# 第一版改名\n\n正文",
        )
        self.assertEqual(renamed_first["version"], 1)
        self.assertEqual(renamed_first["title"], "第一版改名")
        self.assertEqual(
            report_versions.resolve_report_version(source, 1)["title"],
            "第一版改名",
        )
        for field, value in active_before.items():
            self.assertEqual(source[field], value)

        before_invalid = deepcopy(source)
        with self.assertRaisesRegex(ValueError, "不可修改"):
            report_versions.update_report_version(
                source,
                1,
                active_report_version=9,
            )
        self.assertEqual(source, before_invalid)

    def test_delete_rules_choose_highest_remaining_active_and_never_reuse_number(self):
        source = {
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
        }
        report_versions.sync_active_report_version(source)
        report_versions.append_report_version(
            source,
            _snapshot("第二版", created_at="2026-08-02T10:00:00"),
        )
        report_versions.append_report_version(
            source,
            _snapshot("第三版", created_at="2026-08-03T10:00:00"),
            base_version=1,
        )

        deleted = report_versions.delete_report_version(source, 3)
        self.assertEqual(deleted["version"], 3)
        self.assertEqual(source["active_report_version"], 2)
        self.assertEqual(source["title"], "第二版")
        self.assertEqual(source["next_report_version"], 4)

        fourth = report_versions.append_report_version(
            source,
            _snapshot("第四版", created_at="2026-08-04T10:00:00"),
        )
        self.assertEqual(fourth["version"], 4)
        self.assertEqual(
            [item["version"] for item in source["report_versions"]],
            [1, 2, 4],
        )

        report_versions.delete_report_version(source, 1)
        report_versions.delete_report_version(source, 2)
        before_last_delete = deepcopy(source)
        with self.assertRaisesRegex(ValueError, "不能删除最后一个"):
            report_versions.delete_report_version(source, 4)
        self.assertEqual(source, before_last_delete)


class HistoryStorageTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix="history-version-test-")
        self.history_file = os.path.join(self.temp_dir.name, "history.json")
        self.path_patch = patch.object(
            history_storage,
            "HISTORY_FILE",
            self.history_file,
        )
        self.path_patch.start()

    def tearDown(self):
        self.path_patch.stop()
        self.temp_dir.cleanup()

    def _B10_session(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        session = {'id': 'B10-synthetic', 'mode': 'standard', 'filename': 'synthetic.xlsx',
                   'rows': [['id'], ['synthetic']], 'plan': {'parts': []}}
        first = _snapshot('B10固定正文', created_at='2026-11-10T10:00:00')
        first.update(report_mode='insight', input_snapshot={'synthetic': True}, report_status='partial',
                     report_audit={'protocol': TARGET_PROTOCOL, 'job_id': 'a' * 32, 'revision': 1, 'status': 'partial'},
                     comparison_validation={'status': 'pending', 'marker': 'session-old'})
        report_versions.append_report_version(session, first)
        return session

    def _B10_publish(self, session, *, job_id='a' * 32, revision=5):
        report_history.save_to_history(session['id'], session)
        def publish(rows):
            entry = next(row for row in rows if row['id'] == session['id'])
            old = report_versions.resolve_report_version(entry, 1)
            report_versions.update_report_version(entry, 1,
                report_audit={**old['report_audit'], 'job_id': job_id, 'revision': revision, 'status': 'ended'},
                report_status='complete', comparison_validation={'status': 'passed', 'marker': 'history-new'})
        history_storage.mutate_history(publish)
        return history_storage._load_history()[0]

    def test_B10_stale_session_save_preserves_newer_target_audit_and_new_followups(self):
        session = self._B10_session()
        published = self._B10_publish(session)
        messages = session['qa_messages'] + [{'role': 'user', 'content': '合成新增追问'}]
        report_versions.update_report_version(session, 1, qa_messages=messages, qa_context_md='合成更新后的追问上下文')
        before_body = session['report_md']
        report_history.save_to_history(session['id'], session)
        saved = history_storage._load_history()[0]
        for field in ('report_audit', 'report_status', 'comparison_validation'):
            self.assertEqual(saved[field], published[field], field)
            self.assertEqual(saved['report_versions'][0][field], published['report_versions'][0][field], field)
        self.assertEqual(saved['qa_messages'], messages)
        self.assertEqual(saved['qa_context_md'], '合成更新后的追问上下文')
        self.assertEqual(saved['report_md'], before_body)

    def test_B10_new_V2_save_cannot_undo_V1_audit(self):
        session = self._B10_session()
        published = self._B10_publish(session)
        second = _snapshot('B10第二版', created_at='2026-11-10T11:00:00')
        report_versions.append_report_version(session, second, kind='regenerate', base_version=1)
        report_history.save_to_history(session['id'], session)
        saved = history_storage._load_history()[0]
        self.assertEqual(saved['active_report_version'], 2)
        self.assertEqual(report_versions.resolve_report_version(saved, 2)['report_md'], second['report_md'])
        self.assertEqual(report_versions.resolve_report_version(saved, 1)['report_audit'], published['report_versions'][0]['report_audit'])

    def test_B10_newer_same_job_revision_is_accepted(self):
        session = self._B10_session()
        self._B10_publish(session)
        old = report_versions.resolve_report_version(session, 1)
        report_versions.update_report_version(session, 1,
            report_audit={**old['report_audit'], 'revision': 6, 'status': 'ended'}, report_status='complete',
            comparison_validation={'status': 'passed', 'marker': 'session-newest'})
        report_history.save_to_history(session['id'], session)
        saved = history_storage._load_history()[0]
        self.assertEqual(saved['report_audit']['revision'], 6)
        self.assertEqual(saved['comparison_validation']['marker'], 'session-newest')

    def test_B10_different_or_missing_job_id_cannot_replace_authoritative_history_job(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        for incoming in ({}, {'protocol': TARGET_PROTOCOL},
                         {'protocol': TARGET_PROTOCOL, 'job_id': 'a' * 32, 'revision': 999},
                         {'protocol': 'legacy', 'resume_attempts': []}):
            with self.subTest(incoming=incoming):
                history_storage._save_history([])
                session = self._B10_session()
                published = self._B10_publish(session, job_id='b' * 32)
                report_versions.update_report_version(session, 1, report_audit=incoming)
                report_history.save_to_history(session['id'], session)
                self.assertEqual(history_storage._load_history()[0]['report_audit'], published['report_audit'])

    def test_B10_legacy_resume_attempt_protection_is_unchanged(self):
        session = self._B10_session()
        report_versions.update_report_version(session, 1, report_audit={'protocol': 'legacy', 'resume_attempts': [1, 2]},
            qa_context_md='合成历史核验上下文', report_status='complete')
        published = report_history.save_to_history(session['id'], session)
        report_versions.update_report_version(session, 1, report_audit={'protocol': 'legacy', 'resume_attempts': [1]},
            qa_context_md='合成旧上下文', report_status='partial')
        report_history.save_to_history(session['id'], session)
        saved = history_storage._load_history()[0]
        self.assertEqual(saved['report_audit'], published['report_audit'])
        self.assertEqual(saved['qa_context_md'], published['qa_context_md'])

    def test_B10_missing_or_invalid_incoming_revision_keeps_published_target_revision(self):
        for revision in (None, -1, True, '6'):
            with self.subTest(revision=revision):
                history_storage._save_history([])
                session = self._B10_session()
                published = self._B10_publish(session)
                old = report_versions.resolve_report_version(session, 1)
                report_versions.update_report_version(session, 1, report_audit={**old['report_audit'], 'revision': revision})
                report_history.save_to_history(session['id'], session)
                self.assertEqual(history_storage._load_history()[0]['report_audit'], published['report_audit'])

    def test_B10_missing_new_comparison_field_does_not_restore_stale_comparison(self):
        session = self._B10_session()
        self._B10_publish(session)
        def remove(rows):
            rows[0]['report_versions'][0].pop('comparison_validation', None)
            report_versions.sync_active_report_version(rows[0])
        history_storage.mutate_history(remove)
        report_history.save_to_history(session['id'], session)
        saved = history_storage._load_history()[0]
        # Version normalization represents a missing comparison object as {}.
        # It must not restore the old session's pending result or marker.
        self.assertEqual(report_versions.resolve_report_version(saved, 1)['comparison_validation'], {})

    def test_atomic_save_failure_preserves_original_and_cleans_unique_temp(self):
        original = [{"id": "original", "report_no": "R-001"}]
        history_storage._save_history(original)
        self.assertEqual(history_storage._load_history(), original)
        self.assertEqual(os.listdir(self.temp_dir.name), ["history.json"])

        with patch.object(
            history_storage.json,
            "dump",
            side_effect=RuntimeError("serialization failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "serialization failed"):
                history_storage._save_history([{"id": "replacement"}])

        self.assertEqual(history_storage._load_history(), original)
        self.assertEqual(os.listdir(self.temp_dir.name), ["history.json"])

    def test_mutate_history_serializes_concurrent_read_modify_write(self):
        history_storage._save_history([])

        def add_item(index: int) -> int:
            def mutation(history: list) -> int:
                time.sleep(0.001)
                history.append({"id": index})
                return len(history)

            return history_storage.mutate_history(mutation)

        with ThreadPoolExecutor(max_workers=8) as executor:
            lengths = list(executor.map(add_item, range(32)))

        stored = history_storage._load_history()
        self.assertEqual(len(stored), 32)
        self.assertEqual({item["id"] for item in stored}, set(range(32)))
        self.assertEqual(sorted(lengths), list(range(1, 33)))
        self.assertEqual(os.listdir(self.temp_dir.name), ["history.json"])

    def test_mutation_exception_does_not_write_partial_changes(self):
        original = [{"id": "kept"}]
        history_storage._save_history(original)

        def failing_mutation(history: list) -> None:
            history.append({"id": "not-saved"})
            raise ValueError("stop")

        with self.assertRaisesRegex(ValueError, "stop"):
            history_storage.mutate_history(failing_mutation)
        self.assertEqual(history_storage._load_history(), original)

    def _windows_replace_error(self, code=5):
        error = PermissionError(13, "synthetic replace denial")
        error.winerror = code
        return error

    @unittest.skipUnless(os.name == "nt", "Windows-specific replace recovery")
    def test_transient_replace_retries_same_bytes_without_repeating_mutation(self):
        history_storage._save_history([{"id": "kept"}])
        real_replace = os.replace; pending = []; mutations = []
        def replace(source, target):
            pending.append(Path(source).read_bytes())
            if len(pending) == 1:
                raise self._windows_replace_error()
            return real_replace(source, target)
        def mutation(history):
            mutations.append(1); history.append({"id": "new"})
        with patch.object(history_storage.os, "replace", side_effect=replace), \
                patch.object(history_storage.time, "sleep") as sleep, \
                patch.object(history_storage, "runtime_log") as log:
            history_storage.mutate_history(mutation)
        self.assertEqual(mutations, [1]); self.assertEqual(len(pending), 2)
        self.assertEqual(pending[0], pending[1]); sleep.assert_called_once_with(0.0)
        self.assertEqual(history_storage._load_history(), [{"id": "kept"}, {"id": "new"}])
        self.assertEqual([c.args[1] for c in log.call_args_list], ["warning", "success"])

    @unittest.skipUnless(os.name == "nt", "Windows-specific replace recovery")
    def test_persistent_replace_denial_stops_after_four_calls_and_preserves_old_history(self):
        original = [{"id": "kept"}]; history_storage._save_history(original)
        for code in (5, 32):
            captured = []
            def replace(source, target):
                captured.append(Path(source).read_bytes()); raise self._windows_replace_error(code)
            with patch.object(history_storage.os, "replace", side_effect=replace), \
                    patch.object(history_storage.time, "sleep") as sleep, \
                    patch.object(history_storage, "runtime_log") as log:
                with self.assertRaises(PermissionError):history_storage._save_history([{"id": "not-saved"}])
            self.assertEqual(len(captured), 4); self.assertTrue(all(x == captured[0] for x in captured))
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.0, .02, .05])
            self.assertEqual(log.call_args_list[-1].args[1], "error")
            self.assertEqual(history_storage._load_history(), original)
            self.assertEqual(os.listdir(self.temp_dir.name), ["history.json"])

    def test_other_permission_errors_are_not_retried(self):
        original = [{"id": "kept"}]; history_storage._save_history(original)
        error = self._windows_replace_error(87)
        with patch.object(history_storage.os, "replace", side_effect=error) as replace, \
                patch.object(history_storage.time, "sleep") as sleep:
            with self.assertRaises(PermissionError):history_storage._save_history([{"id": "not-saved"}])
        replace.assert_called_once(); sleep.assert_not_called()
        self.assertEqual(history_storage._load_history(), original)

    @unittest.skipUnless(os.name == "nt", "Windows-specific replace recovery")
    def test_changed_pending_file_stops_before_retrying_replace(self):
        original = [{"id": "kept"}]; history_storage._save_history(original)
        sources = []
        def replace(source, target):sources.append(Path(source)); raise self._windows_replace_error()
        def changed(_):sources[0].write_bytes(b"different pending content")
        with patch.object(history_storage.os, "replace", side_effect=replace) as replace_mock, \
                patch.object(history_storage.time, "sleep", side_effect=changed):
            with self.assertRaises(PermissionError):history_storage._save_history([{"id": "not-saved"}])
        replace_mock.assert_called_once()
        self.assertEqual(history_storage._load_history(), original)

    @unittest.skipUnless(os.name == "nt", "Windows-specific replace recovery")
    def test_changed_target_is_not_overwritten_during_retry(self):
        import json
        history_storage._save_history([{"id": "kept"}])
        external = [{"id": "changed-by-another-writer"}]
        with patch.object(history_storage.os, "replace", side_effect=self._windows_replace_error()) as replace, \
                patch.object(history_storage.time, "sleep", side_effect=lambda _: Path(self.history_file).write_text(json.dumps(external), encoding="utf-8")):
            with self.assertRaises(PermissionError):history_storage._save_history([{"id": "stale"}])
        replace.assert_called_once()
        self.assertEqual(history_storage._load_history(), external)

    @unittest.skipUnless(os.name == "nt", "Windows-specific replace recovery")
    def test_logging_failure_does_not_break_same_write_recovery(self):
        history_storage._save_history([]); real_replace = os.replace; count = []
        def replace(source, target):
            count.append(1)
            if len(count) == 1:raise self._windows_replace_error()
            return real_replace(source, target)
        with patch.object(history_storage.os, "replace", side_effect=replace), \
                patch.object(history_storage.time, "sleep"), \
                patch.object(history_storage, "runtime_log", side_effect=RuntimeError("synthetic log failure")):
            history_storage._save_history([{"id": "saved"}])
        self.assertEqual(history_storage._load_history(), [{"id": "saved"}])

    def test_report_number_backfill_preserves_newer_qa_and_versions(self):
        original = [{
            "id": "report-1",
            "created_at": "2026-08-01T10:00:00",
            "qa_messages": [],
            "report_versions": [{"version": 1, "report_md": "# V1"}],
        }]
        history_storage._save_history(original)
        stale = history_storage._load_history()

        def add_newer_fields(history: list) -> None:
            history[0]["qa_messages"] = [
                {"role": "user", "content": "并发写入的问题"},
            ]
            history[0]["report_versions"].append({
                "version": 2,
                "report_md": "# V2",
            })

        history_storage.mutate_history(add_newer_fields)
        result = history_storage._ensure_history_report_numbers(stale)
        stored = history_storage._load_history()

        self.assertEqual(result, stored)
        self.assertEqual(stored[0]["report_no"], "R-001")
        self.assertEqual(len(stored[0]["report_versions"]), 2)
        self.assertEqual(
            stored[0]["qa_messages"][0]["content"],
            "并发写入的问题",
        )

    def test_clean_numbered_get_does_not_rewrite_history(self):
        original = [{"id": "report-1", "report_no": "R-001"}]
        history_storage._save_history(original)

        with patch.object(history_storage, "_save_history_unlocked") as save:
            loaded = history_storage._load_history_with_report_numbers()

        self.assertEqual(loaded, original)
        save.assert_not_called()

    def test_history_detail_projects_usage_for_selected_version_without_leakage(self):
        session = {
            "id": "usage-history",
            "filename": "responses.xlsx",
            "mode": "",
            "rows": [["id"], ["p1"]],
            "plan": {"parts": []},
            "report_md": "# 第一版\n\n正文",
            "title": "第一版",
            "created_at": "2026-08-01T10:00:00",
        }
        report_versions.sync_active_report_version(session)
        second = _snapshot("第二版", created_at="2026-08-02T10:00:00")
        second["report_llm_usage"] = _usage("writer-v2", total_tokens=220)
        report_versions.append_report_version(session, second)

        saved = report_history.save_to_history(session["id"], session)
        stored = history_storage._load_history()[0]

        self.assertEqual(stored["report_llm_usage"], second["report_llm_usage"])
        self.assertNotIn("report_llm_usage", stored["report_versions"][0])
        self.assertEqual(
            stored["report_versions"][1]["report_llm_usage"],
            second["report_llm_usage"],
        )

        with patch.object(
            history_service,
            "_find_history_for_login",
            return_value=saved,
        ):
            first_detail = history_service.get_history_entry(
                session["id"],
                None,
                1,
            )
            second_detail = history_service.get_history_entry(
                session["id"],
                None,
                2,
            )

        self.assertNotIn("report_llm_usage", first_detail)
        self.assertEqual(
            second_detail["report_llm_usage"],
            second["report_llm_usage"],
        )

        target = {"report_llm_usage": _usage("stale", total_tokens=999)}
        source = deepcopy(stored)
        source["active_report_version"] = 1
        report_versions.sync_active_report_version(source)
        report_history._copy_report_version_state(target, source)
        self.assertNotIn("report_llm_usage", target)


def postwrite_completion_fixture():
    initial = _snapshot("核验合成报告", created_at="2026-10-01T10:00:00")
    initial.update(report_mode="insight", report_status="partial", input_snapshot={"synthetic": True},
                   report_completed_at="2026-10-01T10:01:00", report_duration_seconds=60,
                   report_llm_usage=_usage("synthetic", total_tokens=30))
    initial["report_audit"] = {"status": "partial", "usage": {"requests": 1, "tokens": 30, "usage_complete": False},
        "checkpoint": {"draft": initial["report_md"], "steps": {}, "prompts": {"writer": "unchanged", "audit": "unchanged"}}}
    entry = {"id": "postwrite-completion", "owner_key": "email:owner@example.com", "mode": "standard", "filename": "synthetic.csv"}
    report_versions.append_report_version(entry, initial)
    base = report_versions.resolve_report_version(entry, 1)
    for n in range(2, 6):
        report_versions.append_report_version(entry, {**deepcopy(initial), "report_md": f"# 其他版本{n}\n\n不同的正文"}, base_version=1)
    result = deepcopy(base)
    result.update(report_status="complete", report_completed_at="2026-10-02T10:03:00", report_duration_seconds=5,
                  report_llm_usage=_usage("synthetic", total_tokens=17), qa_messages=[])
    result["report_audit"].update(status="complete", run_id="synthetic-new-run", usage={"requests": 2, "tokens": 47, "usage_complete": False})
    result["report_audit"]["checkpoint"]["steps"] = {"meaning:synthetic": {"complete": True}}
    return entry, base, result


class PostwriteAuditVersionTests(unittest.TestCase):
    def test_updates_selected_version_at_limit_preserving_every_other_field(self):
        entry, base, result = postwrite_completion_fixture()
        before = deepcopy(entry)
        updated = report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
        self.assertEqual((len(entry["report_versions"]), entry["active_report_version"], entry["next_report_version"]), (5, 5, 6))
        self.assertEqual(entry["report_versions"][1:], before["report_versions"][1:])
        for key in ("version", "kind", "base_version", "created_at", "report_md", "input_snapshot", "title", "qa_messages", "qa_provider", "qa_model", "report_duration_seconds", "report_completed_at"):
            self.assertEqual(updated.get(key), base.get(key), key)
        self.assertEqual(updated["report_audit"]["status"], "complete")
        self.assertEqual(updated["report_audit"]["usage"]["tokens"], 47)
        self.assertEqual(updated["report_llm_usage"]["totals"]["total_tokens"], 47)
        self.assertEqual(len(updated["report_audit"]["resume_attempts"]), 1)
        self.assertFalse(updated["report_audit"]["usage"]["usage_complete"])
        self.assertEqual(entry["report_status"], before["report_status"])

    def test_rejects_stale_or_body_input_changes_without_any_mutation(self):
        for field, value in (("report_md", "changed"), ("input_snapshot", {}), ("report_audit", {"status": "partial"})):
            entry, base, result = postwrite_completion_fixture()
            report_versions.update_report_version(entry, 1, **{field: value})
            before = deepcopy(entry)
            with self.assertRaises(ValueError):
                report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
            self.assertEqual(entry, before)
        for corrupt in ("body", "source", "checkpoint"):
            entry, base, result = postwrite_completion_fixture()
            if corrupt == "body": result["report_md"] += "changed"
            elif corrupt == "source": result["input_snapshot"] = {}
            else: result["report_audit"]["checkpoint"]["draft"] += "changed"
            before = deepcopy(entry)
            with self.assertRaises(ValueError):
                report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
            self.assertEqual(entry, before)

    def test_partial_retry_preserves_newer_followups_and_cumulative_usage_once(self):
        entry, base, result = postwrite_completion_fixture()
        messages = [{"role": "user", "content": "运行期间的新追问"}]
        report_versions.update_report_version(entry, 1, qa_messages=messages)
        result["report_audit"]["status"] = "partial"
        first = report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
        self.assertEqual(first["qa_messages"], messages)
        stale = deepcopy(entry)
        with self.assertRaises(ValueError):
            report_versions.complete_postwrite_audit_version(entry, result, expected_base=base)
        self.assertEqual(entry, stale)
        result["report_audit"]["run_id"] = "synthetic-next-run"
        result["report_audit"]["usage"].update(requests=3, tokens=64)
        second = report_versions.complete_postwrite_audit_version(entry, result, expected_base=first)
        self.assertEqual(len(second["report_audit"]["resume_attempts"]), 2)
        self.assertEqual(second["report_audit"]["usage"]["tokens"], 64)
        self.assertEqual(second["report_llm_usage"]["totals"]["total_tokens"], 64)


class B17RecoveryWarningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        self.entry = {'id': 'synthetic-history', 'versions': [
            {'version': number, 'report_md': '# 合成正文', 'report_audit': {
                'protocol': TARGET_PROTOCOL, 'writer_run_id': 'synthetic-run-' + str(number),
                'body_hash': 'synthetic-body', 'target_prompts': {}}} for number in (1, 2)]}

    async def _exercise(self, actions):
        from unittest.mock import AsyncMock
        from app.storage.report_postwrite_runs import RunStore
        from app.services import report_audit_jobs as jobs
        entries = [self.entry]
        before = deepcopy(entries)
        with patch.object(report_history, '_load_history', return_value=entries), \
                patch.object(report_history, 'normalize_report_versions', side_effect=lambda row: row['versions']), \
                patch.object(report_history, '_TARGET_AUDIT_RECOVERY_WARNINGS', {}, create=True), \
                patch.object(RunStore, 'load') as load, patch.object(jobs, 'create_job', return_value={'id': 'fake-job'}), \
                patch.object(report_history, 'publish_target_audit_job', new_callable=AsyncMock) as publish, \
                patch.object(report_history, 'runtime_log') as logged:
            await actions(entries, load, publish, logged)
        self.assertEqual(entries, before)

    async def test_B17_repeated_same_cause_warns_once_for_each_version(self):
        async def actions(entries, load, publish, logged):
            load.side_effect = ValueError('synthetic missing writer state')
            for _ in range(8):
                await report_history.recover_pending_target_audits()
            self.assertEqual(load.call_count, 16)  # Only logs are suppressed, not recovery attempts.
            self.assertEqual(logged.call_count, 2)
            publish.assert_not_awaited()
        await self._exercise(actions)

    async def test_B17_new_reason_warns_but_a_previous_reason_is_not_repeated(self):
        async def actions(entries, load, publish, logged):
            for reason in ('first reason', 'second reason', 'first reason'):
                load.side_effect = ValueError(reason)
                await report_history.recover_pending_target_audits()
            self.assertEqual(logged.call_count, 4)
            self.assertEqual({call.kwargs['version'] for call in logged.call_args_list}, {1, 2})
        await self._exercise(actions)

    async def test_B17_success_clears_suppression_for_later_failure(self):
        async def actions(entries, load, publish, logged):
            load.side_effect = OSError('same synthetic failure')
            await report_history.recover_pending_target_audits()
            load.side_effect = None
            load.return_value = {'state': {'draft': '# 合成正文'}}
            await report_history.recover_pending_target_audits()
            self.assertEqual(publish.await_count, 2)
            load.side_effect = OSError('same synthetic failure')
            await report_history.recover_pending_target_audits()
            self.assertEqual(logged.call_count, 4)
        await self._exercise(actions)

    async def test_B17_removed_pending_versions_release_warning_state(self):
        async def actions(entries, load, publish, logged):
            load.side_effect = ValueError('synthetic failure')
            await report_history.recover_pending_target_audits()
            saved = entries.pop()
            await report_history.recover_pending_target_audits()
            self.assertEqual(report_history._TARGET_AUDIT_RECOVERY_WARNINGS, {})
            entries.append(saved)
            await report_history.recover_pending_target_audits()
            self.assertEqual(logged.call_count, 4)
        await self._exercise(actions)


if __name__ == "__main__":
    unittest.main()
