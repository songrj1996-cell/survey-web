"""Adversarial controls for measurement denominators and evidence separation."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.measure_report_audit_v13_offline import (
    augment_structural_example, canonical, deduplicate_reports, digest,
    estimate_tokens, load_corpus, ranking_hits, replay_receipt, summarize, unit_hits,
)


class OfflineMeasureTests(unittest.TestCase):
    def test_longest_matches_do_not_double_count(self):
        text = '3名玩家、5玩家、30% 的玩家、２０％的受访者；最主要、主要原因、最高、更常见；最近、最终。'
        units = unit_hits(text)
        self.assertEqual([x['unit'] for x in units], ['名玩家', '玩家', '%的玩家', '％的受访者'])
        self.assertEqual([x['text'] for x in units], ['名玩家', '玩家', '% 的玩家', '％的受访者'])
        ranking, exclusions = ranking_hits(text)
        self.assertEqual([x['lexeme'] for x in ranking], ['最主要', '主要原因', '最高', '更常见'])
        self.assertEqual([x['text'] for x in exclusions], ['最近', '最终'])
        self.assertEqual(sum(x['text'] == '主要' for x in ranking), 0)

    def test_legacy_missing_fields_separate_from_semantic_findings(self):
        body = '# 🎮报告\n\n3名玩家认可玩法。'
        raw = {'items': [{'original': '3名玩家认可玩法。'}], 'coverage': []}
        before = deepcopy(raw)
        result = replay_receipt(body, raw)
        self.assertEqual(result[0]['missing'], ['numeric_mentions', 'quantifier_mentions', 'ranking_mentions'])
        self.assertEqual(result[0]['mechanical'], [])
        at = body.index('3')
        row = {'span': {'start': at, 'end': at + 1}, 'text': '3', 'category': 'respondent_count'}
        present = {'items': [{**raw['items'][0], 'numeric_mentions': [row, deepcopy(row)],
                              'quantifier_mentions': [], 'ranking_mentions': []}]}
        duplicate = replay_receipt(body, present)[0]
        self.assertEqual(duplicate['missing'], [])
        self.assertIn('numeric_mentions:coverage_or_duplicate', duplicate['mechanical'])
        bad = deepcopy(present); bad['items'][0]['numeric_mentions'][0]['span']['start'] += 1
        self.assertIn('numeric_mentions:span_text_mismatch', replay_receipt(body, bad)[0]['mechanical'])
        self.assertEqual(raw, before)
        reused = {'items': [{'item_id': 'old', 'reuse_frozen_registration': True, 'frozen_registration_hash': 'saved'}]}
        self.assertEqual(replay_receipt(body, reused), [{'index': 0, 'reference': True, 'missing': [], 'mechanical': []}])
        repeated_body = '同一句。\n\n同一句。'
        selected = {'original': '同一句。', 'fragment_ids': ['F2'], 'numeric_mentions': [],
                    'quantifier_mentions': [], 'ranking_mentions': []}
        result = replay_receipt(repeated_body, {'items': [selected]}, [{'id': 'F2', 'start': 6, 'end': 10}])[0]
        self.assertIsNone(result['measurement_unavailable'])

    def test_synthetic_annotations_never_count_as_C_output(self):
        body = '# 报告\n\n3人认可，主要问题未定。'
        raw = {'items': [{'original': '3人认可，主要问题未定。'}]}
        before = deepcopy(raw)
        augmented = augment_structural_example(body, raw)
        self.assertEqual(raw, before)
        self.assertEqual(augmented['items'][0]['numeric_mentions'][0]['category'], 'UNCLASSIFIED')
        self.assertIn('numeric_mentions:category', replay_receipt(body, augmented)[0]['missing'])
        stats = summarize([], [{'body': body, 'raw': raw, 'source': 'synthetic-control',
                                'received_text': canonical(raw), 'receipt_id': 'one', 'origin': 'synthetic_control'}], [])
        self.assertEqual(stats['receipt_denominator'], 1)
        self.assertEqual(stats['item_denominator'], 1)
        self.assertIsNone(stats['semantic_error_rate'])
        self.assertIn('not C output', stats['size_rows'][0]['synthetic_kind'])
        for text in ('', 'ASCII', '中文🎮'):
            self.assertEqual(estimate_tokens(text), (len(text.encode('utf-8')) + 3) // 4)

    def test_denominators_deduplicate_same_report(self):
        body = '# 报告\n\n3人认可。'
        reports = deduplicate_reports([{'body': body, 'origin': 'historical_saved_C', 'source': str(i)} for i in range(3)]
                                      + [{'body': body, 'origin': 'synthetic_test_literal', 'source': 'test.py'}])
        self.assertEqual(len(reports), 2)
        self.assertEqual(len(reports[0]['sources']), 3)
        stats = summarize(reports, [], [])
        self.assertEqual(stats['strata']['historical_saved_C']['report_denominator'], 1)
        self.assertEqual(stats['strata']['synthetic_test_literal']['report_denominator'], 1)

    def test_old_protocol_fixtures_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / '.verification' / 'report-audit-target-v12'
            request_dir = source / 'C-saved' / 'requests' / '01'
            request_dir.mkdir(parents=True)
            body = '# 旧协议报告\n\n3人认可。'
            raw = {'coverage': [], 'items': [{'original': '3人认可。'}]}
            files = {request_dir / 'received-response.json': {'text': canonical(raw)},
                     request_dir / 'request.json': {'messages': [{'role': 'user', 'content': canonical({'readonly_report': body})}]}}
            for p, value in files.items():
                p.write_text(canonical(value), encoding='utf-8')
            (source / 'data').mkdir()
            (source / 'data' / 'received-response.json').write_text('do not parse runtime data', encoding='utf-8')
            repo = root / 'repo'; (repo / 'tests').mkdir(parents=True)
            for name in ('test_report_audit_target_contracts.py', 'test_report_audit_target_packing.py', 'test_report_audit_target_jobs.py'):
                (repo / 'tests' / name).write_text('BODY = "# 合成报告\\n\\n3名玩家认可玩法。"', encoding='utf-8')
            before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
            reports, receipts, manifest, excluded, candidates = load_corpus(repo, source)
            self.assertEqual(candidates, 1)
            self.assertEqual(len(receipts), 1)
            self.assertEqual(len(reports), 2)
            self.assertEqual(excluded, [])
            self.assertEqual(before, {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in before})
            self.assertFalse(any('/data/' in p.replace('\\', '/') for p in manifest))
            self.assertEqual(receipts[0]['raw'], raw)


if __name__ == '__main__':
    raise SystemExit('Run through scripts/run_report_audit_offline_tests.py --suite related')
