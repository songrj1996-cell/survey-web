"""Version-isolated player labels. All calls use synthetic collectors or files."""
import asyncio
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.core import config
from app.services import report_audit_packing as packing
from app.services import report_postwrite_pipeline as pipeline
from app.services.report_postwrite_inputs import (
    freeze_inputs, validate_frozen, writer_payload, fingerprint,
    PLAYER_LABEL_TARGET_PROTOCOL, PLAYER_LABEL_CONTRACT_V1,
)
from app.services.survey_service import _postwrite_prompt_snapshot
from app.storage import prompts as prompt_storage
from app.storage.report_postwrite_runs import RunStore
from tests.test_report_postwrite_audit import session
from tests.test_report_audit_target_contracts import packet_fixture, validated_items, capabilities


class PlayerLabelContracts(unittest.TestCase):
    def test_labels_use_physical_rows_once_per_player_and_leave_packet_hash_unchanged(self):
        source = session(); before = deepcopy(source)
        old = freeze_inputs(source)
        new = freeze_inputs(source, target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        self.assertEqual(source, before)
        self.assertEqual(new['postwrite_packet'], old['postwrite_packet'])
        self.assertEqual(new['packet_fingerprint'], old['packet_fingerprint'])
        labels = new['writer_player_labels']
        self.assertEqual({p: x['report_label'] for p, x in labels.items()},
                         {'P00002': 'R002', 'P00003': 'R003', 'P00004': 'R004'})
        payload = writer_payload(new, '固定写作要求')
        self.assertEqual(len(payload['player_report_labels']), 3)
        self.assertGreater(len(payload['source_units']), 3)
        self.assertTrue(all('report_label' not in row for row in payload['source_units']))
        self.assertNotIn('player_report_labels', validate_frozen(new))
        self.assertEqual(payload['instruction'], '固定写作要求')
        self.assertNotEqual(pipeline.run_identity(old, {'writer': '固定'}), pipeline.run_identity(new, {'writer': '固定'}))

    def test_blank_rows_and_rows_over_999_are_not_renumbered(self):
        source = {'rows': [['回答']] + [[''] for _ in range(999)],
                  'confirmed_columns': [{'column_indexes': [0], 'role': 'open_text', 'name': '回答'}],
                  'report_mode': 'insight', 'mode': 'standard', 'plan': {'parts': []}}
        source['rows'][5][0] = '第6行原答'
        source['rows'][999][0] = '第1000行原答'
        frozen = freeze_inputs(source, target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        labels = writer_payload(frozen)['player_report_labels']
        self.assertEqual(labels['P00006']['report_label'], 'R006')
        self.assertEqual(labels['P01000']['report_label'], 'R1000')
        self.assertEqual(labels['P00003']['report_label'], 'R003')
        self.assertNotIn('P00001', labels)
        self.assertEqual({x['source_row'] for x in frozen['postwrite_packet']['source_units']}, {6, 1000})

    def test_corrupt_or_conflicting_new_labels_fail_before_writer_dispatch(self):
        frozen = freeze_inputs(session(), target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        for mutation in ('wrong_text', 'wrong_row', 'missing', 'unknown_contract', 'partial_contract', 'source_conflict'):
            value = deepcopy(frozen)
            if mutation == 'wrong_text': value['writer_player_labels']['P00002']['report_label'] = 'R003'
            elif mutation == 'wrong_row': value['writer_player_labels']['P00002']['source_row'] = 3
            elif mutation == 'missing': del value['writer_player_labels']['P00002']
            elif mutation == 'unknown_contract': value['writer_label_contract'] = 'unknown'
            elif mutation == 'partial_contract': del value['writer_label_contract']
            else:
                value['postwrite_packet']['source_units'][0]['source_row'] = 3
                value['packet_fingerprint'] = fingerprint(value['postwrite_packet'])
            # Rehashing corrupt table bytes cannot override the row invariant.
            value['writer_player_labels_fingerprint'] = fingerprint(value['writer_player_labels'])
            with self.subTest(mutation=mutation), self.assertRaises(ValueError): writer_payload(value)

    def test_existing_identity_and_registration_parsers_keep_mixed_width_and_large_rows(self):
        from app.services.report_audit_registration import registration_payload, fragments
        from app.services.report_audit_results import explicit_citation_identities
        source = {'rows': [['回答']] + [[''] for _ in range(999)],
                  'confirmed_columns': [{'column_indexes': [0], 'role': 'open_text', 'name': '回答'}],
                  'report_mode': 'insight', 'mode': 'standard', 'plan': {'parts': []}}
        source['rows'][5][0] = '第6行原答'; source['rows'][999][0] = '第1000行原答'
        packet = freeze_inputs(source)['postwrite_packet']
        report = '# 合成报告\n\nR6和R006认为有趣。\n\nR1000认为规则清楚。'
        payload = registration_payload(report, [block['id'] for block in fragments(report)], packet)
        selected = [unit for unit in payload['source_units'] if unit.get('source_row') is not None]
        self.assertEqual({unit['source_row'] for unit in selected}, {6, 1000})
        self.assertEqual(len(selected), 2)
        for row in (6, 1000):
            ref = f'q0/r{row}'
            snapshot = {'stage': 'meaning', 'original': f'R{row}和R{row:03d}认为有趣 [{ref}]',
                        'sources': packet['source_units'], 'source_records': [
                            {'raw_citation': ref, 'source_refs': [ref], 'provenance': 'original_citation'}]}
            identities = explicit_citation_identities(snapshot)
            self.assertEqual(len(identities), 1)
            self.assertEqual(identities[0]['source_row'], row)
            self.assertTrue(identities[0]['identity_matches'])

    def test_legacy_payload_identity_and_prompt_bytes_are_preserved(self):
        old = freeze_inputs(session())
        self.assertEqual(old, freeze_inputs(session(), target_protocol='postwrite-target-v1.2'))
        self.assertNotIn('writer_label_contract', old)
        packet = validate_frozen(old)
        expected = pipeline.messages('旧提示词', {**packet, 'instruction': '旧要求'}, '')
        actual = pipeline.messages('旧提示词', writer_payload(old, '旧要求'), '')
        self.assertEqual(json.dumps(actual, ensure_ascii=False), json.dumps(expected, ensure_ascii=False))
        self.assertEqual(fingerprint(actual), fingerprint(expected))
        before = fingerprint(old)
        validate_frozen(old); writer_payload(old)
        self.assertEqual(fingerprint(old), before)
        self.assertIn('R24玩家', config.DEFAULT_POSTWRITE_WRITER)
        # Baseline 34492d8 literals: detect an unintended shared-prompt change.
        self.assertEqual(hashlib.sha256(config.DEFAULT_POSTWRITE_WRITER.encode()).hexdigest(),
                         '28631ba2df56408fc23019b4f4431e96cb370b841dcd6d43bd70f6df654f8c13')
        self.assertEqual(hashlib.sha256(config.DEFAULT_POSTWRITE_WRITER_V1.encode()).hexdigest(),
                         '7f08cf579022b0354a4e47330f53e9a3dbf01a00d1d0844570f6871ec111ebc3')
        self.assertNotIn('R24玩家', config.DEFAULT_POSTWRITE_WRITER_V13)
        self.assertNotIn('R006玩家', config.DEFAULT_POSTWRITE_WRITER_V13)
        for text in ('R006认为', 'R006、R042认为', 'R1000', 'N/M人', '不使用R6', '不放在‘共’‘约’‘第’之后'):
            self.assertIn(text, config.DEFAULT_POSTWRITE_WRITER_V13)
        self.assertIn('需要案例时另起独立段落', config.DEFAULT_POSTWRITE_WRITER_V13)
        old_lines, new_lines = config.DEFAULT_POSTWRITE_WRITER.splitlines(), config.DEFAULT_POSTWRITE_WRITER_V13.splitlines()
        self.assertEqual([x for x in old_lines if not x.startswith('3. ')],
                         [x for x in new_lines if not x.startswith('3. ')])

    def test_versioned_prompt_read_preserves_old_catalog_and_both_custom_prompts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'prompts.json'
            stored = deepcopy(prompt_storage.DEFAULT_PROMPTS)
            stored['postwrite_writer_system']['current'] = 'OLD_CUSTOM_BYTE_EXACT'
            path.write_text(json.dumps(stored, ensure_ascii=False), encoding='utf-8')
            with patch.object(prompt_storage, 'PROMPTS_FILE', str(path)):
                before = path.read_bytes()
                old = freeze_inputs(session()); new = freeze_inputs(session(), target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
                self.assertEqual(_postwrite_prompt_snapshot(old)['writer'], 'OLD_CUSTOM_BYTE_EXACT')
                self.assertEqual(_postwrite_prompt_snapshot(new)['writer'], config.DEFAULT_POSTWRITE_WRITER_V13)
                self.assertEqual(path.read_bytes(), before)
                self.assertNotIn('postwrite_v13_writer_system', prompt_storage.DEFAULT_PROMPTS)
                stored['postwrite_v13_writer_system'] = {'current': 'NEW_CUSTOM_BYTE_EXACT', 'version': 1, 'history': []}
                path.write_text(json.dumps(stored, ensure_ascii=False), encoding='utf-8')
                before = path.read_bytes()
                self.assertEqual(_postwrite_prompt_snapshot(new)['writer'], 'NEW_CUSTOM_BYTE_EXACT')
                self.assertEqual(_postwrite_prompt_snapshot(old)['writer'], 'OLD_CUSTOM_BYTE_EXACT')
                self.assertEqual(path.read_bytes(), before)

    def test_new_writer_input_does_not_change_existing_v12_route_or_schema_default(self):
        from app.schemas.report_audit import TARGET_PROTOCOL
        self.assertEqual(TARGET_PROTOCOL, 'postwrite-target-v1.2')
        self.assertNotIn('writer_label_contract', freeze_inputs(session()))


class PlayerLabelPacking(unittest.TestCase):
    def test_mixed_width_personal_values_reach_admission_only_in_explicit_new_branch(self):
        report = '# 合成报告\n\nR2玩家认为增益只有5%。'
        item = validated_items(report)[0]; item['target'] = 'R002认为增益只有5%。'
        packet = packet_fixture(); before = deepcopy(item)
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            with self.assertRaisesRegex(ValueError, '群体、分母'): packing.admit_item(item, report, packet, '固定规则')
            tasks, local = packing.admit_item(item, report, packet, '固定规则', player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        self.assertEqual(item, before)
        self.assertEqual(tasks[0]['snapshot']['original'], item['original'])
        self.assertEqual(tasks[0]['snapshot']['target'], item['target'])
        self.assertEqual(tasks[0]['snapshot']['allowed_source_refs'], ['q1/r2'])
        self.assertFalse(any(x['kind'] == 'quantity' for x in local))

    def test_all_actor_sets_use_integer_identity_without_exempting_other_people_or_counts(self):
        sources = {'q1/r2': {'ref': 'q1/r2', 'player': 'P00002', 'source_row': 2, 'kind': 'open_text'}}
        from app.services.report_audit_registration import REGISTRATION_CONTRACT
        base = {'registration_contract': REGISTRATION_CONTRACT,
                'kind': 'fact', 'required_checks': ['meaning'], 'required_source_refs': ['q1/r2']}
        for fn, text in ((packing._personal_value_statement, 'R2玩家认为增益只有5%。'),
                         (packing._attributed_winrate_examples, 'R2认为胜率60%更可靠。'),
                         (packing._attributed_deduction_percentages, 'R2希望减扣10%。')):
            item = {**base, 'original': text, 'target': text.replace('R2', 'R002')}
            with self.subTest(function=fn.__name__):
                self.assertFalse(fn(item, sources))
                self.assertTrue(fn(item, sources, player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL))
                self.assertFalse(fn({**item, 'target': text.replace('R2', 'R003')}, sources,
                                    player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL))
        self.assertEqual(packing._player_row_set('R6、R006、R1000', PLAYER_LABEL_TARGET_PROTOCOL), {6, 1000})
        self.assertEqual(packing._player_row_set('R6、R006'), {'6', '006'})
        mixed = {**base, 'original': 'R2认为胜率60%，另有23人认可。', 'target': 'R002认为胜率60%。'}
        self.assertFalse(packing._attributed_winrate_examples(mixed, sources, player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL))

    def test_citation_actor_sets_and_legacy_personal_count_are_width_independent_only_when_opted_in(self):
        from app.services.report_audit_registration import REGISTRATION_CONTRACT
        source = {'q1/r2': {'player': 'P00002', 'source_row': 2, 'kind': 'open_text'}}
        item = {'registration_contract': REGISTRATION_CONTRACT, 'kind': 'fact', 'required_checks': ['meaning'],
                'original': '该增益只有5%。', 'target': 'R002认为增益只有5%。',
                'original_citations': [{'raw_citation': 'R2'}], 'required_source_refs': ['q1/r2']}
        self.assertFalse(packing._personal_value_statement(item, source))
        self.assertTrue(packing._personal_value_statement(item, source, player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL))
        report = '# 合成报告\n\nR2和R002提到主要原因是奖励。'
        item = validated_items(report)[0]; item['registration_contract'] = None
        with patch.object(config, 'REPORT_AUDIT_CAPABILITIES', capabilities()):
            with self.assertRaisesRegex(ValueError, '群体、分母'): packing.admit_item(item, report, packet_fixture(), '固定规则')
            tasks, _ = packing.admit_item(item, report, packet_fixture(), '固定规则', player_label_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        self.assertEqual(len(tasks), 1)


class PlayerLabelWriterFlow(unittest.IsolatedAsyncioTestCase):
    async def test_existing_service_entry_keeps_legacy_writer_request_and_freeze_arguments(self):
        from app.services import survey_service
        from tests.test_report_postwrite_flow import runtime, events, fake_collect
        source = session(); seen = []
        async def collect(request, **kwargs):
            seen.append(deepcopy(request))
            return await fake_collect(request, **kwargs)
        with runtime(source, collect), patch.object(survey_service, '_use_target_audit', return_value=False), \
                patch.object(survey_service, 'freeze_postwrite_inputs', wraps=freeze_inputs) as freeze:
            output = events([e async for e in survey_service.report_stream('labels-legacy-entry', None)])
        self.assertTrue(any(e['type'] == 'report_done' for e in output), output)
        freeze.assert_called_once()
        self.assertEqual(freeze.call_args.kwargs, {})
        self.assertNotIn('player_report_labels', json.loads(seen[0][1]['content']))
        self.assertEqual(seen[0][0]['content'], config.DEFAULT_POSTWRITE_WRITER + '\n\n' + config.POSTWRITE_OPENING_REQUIREMENTS)

    async def test_actual_writer_copies_frozen_table_once_and_keeps_output_verbatim(self):
        frozen = freeze_inputs(session(), target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        expected = '# 合成报告\n\nR006认为卡牌有趣。'  # Deliberate model mistake: never auto-repair.
        requests = []
        async def collect(request, **kwargs):
            requests.append(deepcopy(request))
            return expected, kwargs.get('model', config.LLM_POSTWRITE_MODEL)
        result = await pipeline.write_target_body(frozen, prompts={'writer': config.DEFAULT_POSTWRITE_WRITER_V13}, collect=collect)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result['draft'], expected)
        payload = json.loads(requests[0][1]['content'])
        self.assertEqual(payload['player_report_labels']['P00002']['report_label'], 'R002')
        self.assertEqual(result['writer_request_hash'], fingerprint(requests[0]))
        self.assertTrue(all('report_label' not in u for u in payload['source_units']))

    async def test_saved_run_recovery_reuses_prompt_table_hash_and_ledger_after_config_changes(self):
        from tests.test_report_postwrite_flow import fake_collect, REPORT
        frozen = freeze_inputs(session(), target_protocol=PLAYER_LABEL_TARGET_PROTOCOL)
        prompts = {'writer': config.DEFAULT_POSTWRITE_WRITER_V13, 'registry': config.DEFAULT_POSTWRITE_REGISTRY,
                   'audit': config.DEFAULT_POSTWRITE_AUDITOR}
        request = pipeline.messages(prompts['writer'], writer_payload(frozen, '固定要求'), '')
        inputs = {'frozen': frozen, 'prompts': prompts, 'instruction': '固定要求', 'writer_request_hash': fingerprint(request)}
        with tempfile.TemporaryDirectory() as folder:
            store = RunStore(folder); identifier = store.create(inputs)
            entered = asyncio.Event(); seen = []
            async def collect(messages, **kwargs):
                seen.append(deepcopy(messages))
                if 'blocks' in json.loads(messages[-1]['content']):
                    entered.set(); await asyncio.Event().wait()
                return await fake_collect(messages, **kwargs)
            async def checkpoint(state): store.save(identifier, {'inputs': inputs, 'state': state})
            task = asyncio.create_task(pipeline.run_pipeline(frozen, prompts=prompts, instruction=inputs['instruction'],
                collect=collect, on_checkpoint=checkpoint))
            await asyncio.wait_for(entered.wait(), timeout=10); task.cancel()
            state = await task
            self.assertEqual(seen[0], request)
            self.assertEqual(state['draft'], REPORT)
            self.assertEqual(state['calls'][-1]['state'], 'cancelled')
            self.assertFalse(state['calls'][-1]['usage_complete'])
            self.assertGreater(state['calls'][-1]['charged_or_reserved_tokens'], 0)
            with patch.object(config, 'DEFAULT_POSTWRITE_WRITER_V13', 'NEW_LIVE_DEFAULT_MUST_NOT_REPLACE_SNAPSHOT'):
                saved = RunStore(folder).load(identifier)
                rebuilt = pipeline.messages(saved['inputs']['prompts']['writer'],
                    writer_payload(saved['inputs']['frozen'], saved['inputs']['instruction']), '')
                resumed_requests = []
                async def resume_collect(messages, **kwargs):
                    self.assertNotIn('player_report_labels', json.loads(messages[-1]['content']))
                    resumed_requests.append(deepcopy(messages))
                    return await fake_collect(messages, **kwargs)
                resumed = await pipeline.run_pipeline(saved['inputs']['frozen'], prompts=saved['inputs']['prompts'],
                    instruction=saved['inputs']['instruction'], previous=saved['state'], collect=resume_collect)
            self.assertEqual(rebuilt, request)
            self.assertEqual(fingerprint(rebuilt), saved['inputs']['writer_request_hash'])
            self.assertEqual(saved['state'], state)
            self.assertEqual(resumed['draft'], REPORT)
            self.assertEqual(resumed['calls'][:len(state['calls'])], state['calls'])
            self.assertTrue(resumed_requests)
            altered = deepcopy(inputs); altered['frozen']['writer_player_labels']['P00002']['report_label'] = 'R999'
            with self.assertRaisesRegex(ValueError, '冻结输入'): store.save(identifier, {'inputs': altered, 'state': state})
            downgraded = deepcopy(frozen)
            for key in ('writer_target_protocol', 'writer_label_contract', 'writer_player_labels', 'writer_player_labels_fingerprint'):
                del downgraded[key]
            with self.assertRaisesRegex(ValueError, '不能混用检查点'):
                await pipeline.run_pipeline(downgraded, prompts=prompts, instruction=inputs['instruction'],
                                            previous=state, collect=resume_collect)


def measure_saved_writer_requests(archive, destination):
    """Real payload builder, saved A requests only; no network or raw-answer copy."""
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard = ensure_offline_environment()
    destination = Path(destination).resolve()
    if not destination.is_relative_to(guard.root): raise ValueError('测算输出必须隔离')
    destination.mkdir(parents=True, exist_ok=False)
    cases = [('test_fixture', pipeline.messages(config.DEFAULT_POSTWRITE_WRITER,
        {**packet_fixture(), 'instruction': ''}, ''), None)]
    hashes = {}
    if archive:
        archive = Path(archive).resolve()
        if archive.name != 'approved-A-live-01' or archive.parent.name != 'report-audit-target-v12':
            raise ValueError('只接受已有A请求验证目录')
        for name in ('S003', 'S004', 'S005'):
            path = archive / name / 'request.json'
            data = path.read_bytes(); hashes[str(path)] = hashlib.sha256(data).hexdigest()
            cases.append((name, json.loads(data)['messages'], str(path)))
    old_rule = next(line for line in config.DEFAULT_POSTWRITE_WRITER.splitlines() if line.startswith('3. '))
    compact_rule = ('3. 正文不堆放题目/来源代码、括号引用后缀或证据编号清单；需要案例时另起独立段落。'
                    '玩家编号使用R加至少三位补零的来源行号，如source_row=6写成R006，超过999自然变宽为R1000；'
                    '编号后直接接动词、冒号或并列，不再加玩家。不得写R6、#6、玩家6、P00006或q7/r6。'
                    '人数写N人或N/M人，编号不得放在共、约、第后或充当数量；保留可回溯编号，不展示账号或私人信息。')
    def size(messages):
        text = ''.join(m['content'] for m in messages)
        return {'characters': len(text), 'token_proxy': math.ceil(len(text.encode('utf-8')) / 4)}
    rows = []
    for name, messages, source in cases:
        payload = json.loads(messages[1]['content']); instruction = payload.pop('instruction', '')
        labels = {}
        for unit in payload['source_units']:
            player, row = unit['player'], unit['source_row']
            record = {'source_row': row, 'report_label': f'R{row:03d}'}
            if player in labels and labels[player] != record: raise ValueError('历史来源身份冲突')
            labels[player] = record
        if set(labels) != set(payload['players']): raise ValueError('历史夹具缺玩家映射')
        frozen = {'report_engine': 'postwrite-v1', 'postwrite_packet': payload, 'packet_fingerprint': fingerprint(payload),
                  'writer_target_protocol': PLAYER_LABEL_TARGET_PROTOCOL, 'writer_label_contract': PLAYER_LABEL_CONTRACT_V1,
                  'writer_player_labels': labels, 'writer_player_labels_fingerprint': fingerprint(labels)}
        baseline = size(messages); variants = {}
        for variant in ('prompt_only', 'per_source', 'per_player'):
            updated = deepcopy(messages)
            if old_rule not in updated[0]['content']: raise ValueError('历史提示词与比较基线不符')
            rule = compact_rule if variant == 'prompt_only' else config.POSTWRITE_PLAYER_LABEL_REQUIREMENTS_V13
            if variant == 'per_source': rule = rule.replace('player_report_labels中对应player的report_label', 'source_units中各条来源的report_label')
            updated[0]['content'] = updated[0]['content'].replace(old_rule, rule)
            projected = writer_payload(frozen, instruction) if variant == 'per_player' else {**deepcopy(payload), 'instruction': instruction}
            if variant == 'per_source':
                for unit in projected['source_units']: unit['report_label'] = labels[unit['player']]['report_label']
            updated[1]['content'] = json.dumps(projected, ensure_ascii=False)
            actual = size(updated)
            variants[variant] = {**actual, 'delta_characters': actual['characters'] - baseline['characters'],
                                 'delta_token_proxy': actual['token_proxy'] - baseline['token_proxy']}
        rows.append({'fixture': name, 'source': source, 'source_units': len(payload['source_units']),
                     'players': len(labels), 'baseline': baseline, 'variants': variants})
    if any(hashlib.sha256(Path(p).read_bytes()).hexdigest() != h for p, h in hashes.items()): raise ValueError('夹具变化')
    result = {'rows': rows, 'source_sha256': hashes, 'source_unchanged': True,
              'method': 'sum system/user content characters; ceil(UTF8 content bytes/4); proxy only',
              'real_model_calls': 0, 'stability': '稳定性改善证据不足，无法判断'}
    (destination / 'input-measurement.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'source_unchanged': True, 'output': str(destination), 'cases': len(rows)}
