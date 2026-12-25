"""Use an isolated CWD and DATA_DIR. All answers, IDs and model replies are synthetic."""
import asyncio
import base64
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.core.llm_context import bind_llm_model_snapshot, current_llm_model_budget
from app.schemas.requests import QAAttachment
from app.services import llm_model_settings
from app.services import qa_workbench as qa
from app.services import report_partial_rerun as rerun


def entries(n=81):
    return [
        {"respondent_key": f"k{i}", "player_id": f"p{i}", "ids": {"MLBB ID": f"id{i}"},
         "text": "卡顿" if i % 2 == 0 else "价格高", "profile": {"地区": "北" if i % 2 == 0 else "南"},
         "segments": {"0": "组别甲"}}
        for i in range(n)
    ]


def dataset(items=None, mode="insight"):
    rows = entries() if items is None else items
    plan = {"columns": [{"index": 1, "name": "体验", "role": "open_text"}],
            "parts": [{"name": "反馈", "column_indexes": [1]}]}
    source = {"report_md": "# 示例报告", "mode": mode, "report_mode": "statistics" if mode == "crosstab" else mode,
              "input_snapshot": {"plan": plan, "stats_md": "客观统计 15%"}}
    frozen = source["input_snapshot"]
    if mode == "quick":
        frozen["postwrite_packet"] = {
            "source_units": [{"question_key": "1", "original": e["text"], "ref": f"q1/r{i}",
                              "column_index": 1, "player": e["player_id"], "kind": "open_text"}
                             for i, e in enumerate(rows)] + [
                {"question_key": "0", "kind": "objective_selection", "original": "不能进入原文池"}],
            "statistics_markdown": "客观统计 15%", "statistics": [{"debug": "大统计包"}],
        }
        frozen["source_questions"] = [{"question_key": "1", "question": "体验",
            "sources": [{**e, "source_id": e["player_id"], "response_id": f"q1/r{i}"} for i, e in enumerate(rows)]}]
    else:
        key = "qa_open_text" if mode == "crosstab" else "partial_rerun_source"
        frozen[key] = {"open_text": {"1": rows}, "headers": ["编号", "题目"]}
    return source


def clarify_card():
    return {"title": "请确认要用的题目和原话数量", "questions": [
        {"id": "question_keys", "title": "统计哪些题？", "multi": True, "options": [
            {"id": str(i), "label": f"体验题 {i}", "desc": "反馈", "recommended": i == 1}
            for i in range(1, 6)
        ]},
        {"id": "quotes", "title": "每类附几条原话？", "multi": False, "options": [
            {"id": "two", "label": "每类附 2 条原话", "desc": "紧凑", "recommended": True},
            {"id": "three", "label": "每类附 3 条原话", "desc": "详细", "recommended": False},
        ]},
    ]}


class CorpusTests(unittest.TestCase):
    def test_four_modes_use_selected_frozen_rows_and_distinct_respondents(self):
        for mode in ("quick", "insight", "statistics", "crosstab"):
            with self.subTest(mode=mode):
                items = entries(148)
                items += [{**items[0], "text": "另一条原话"}, {**items[1], "text": "  "}]
                source = dataset(items, mode)
                source["open_text"] = {1: [{"text": "别的版本"}]}
                original = deepcopy(source)
                corpus = qa.extract_qa_subjective_corpus(source)
                self.assertEqual(set(corpus), {"1"})
                scope = corpus["1"]
                self.assertEqual(scope["question_title"], "体验")
                self.assertEqual(scope["part_title"], "Part 1 反馈")
                self.assertEqual(scope["respondent_count"], 148)
                self.assertEqual(len(scope["entries"]), 149)
                self.assertEqual(scope["entries"][-1]["text"], "另一条原话")
                self.assertEqual(scope["entries"][-1]["player_id"], "id0")
                self.assertEqual(scope["entries"][-1]["profile"], {"地区": "北"})
                self.assertEqual(source, original)

    def test_thin_context_includes_only_one_statistics_copy_and_no_raw_data(self):
        for mode in ("quick", "insight", "statistics", "crosstab"):
            source = dataset(mode=mode)
            source.update(qa_context_md="<rows>旧原文</rows>", analysis_artifacts={"viewpoint_stats_md": "卡死 10 人"})
            context = qa.current_context(source)
            for tag in ("report", "stats", "question_catalog", "subjective_viewpoint_stats"):
                self.assertIn(f"<{tag}>", context)
            self.assertEqual(context.count("客观统计 15%"), 1)
            self.assertIn('"respondent_count":81', context)
            self.assertIn("卡死 10 人", context)
            for prohibited in ("<rows>", "大统计包", "source_units", "价格高", "id80", "旧原文"):
                self.assertNotIn(prohibited, context)
        self.assertEqual(qa.current_context({"qa_context_md": "旧版上下文"}), "旧版上下文")

    def test_crosstab_archive_survives_expiry_but_never_grants_partial_regeneration(self):
        session = {"mode": "crosstab", "plan": {}, "rows": [["ID", "开放题"]],
                   "open_text": {1: [{**entries(1)[0], "debug": "丢弃"}, {"text": ""}]}}
        archived = rerun.freeze_qa_open_text(session)
        self.assertEqual(archived["headers"], ["ID", "开放题"])
        self.assertNotIn("debug", str(archived))
        self.assertIsNone(rerun.build_partial_rerun_source(session))
        saved = {"input_snapshot": {"qa_open_text": json.loads(json.dumps(archived))}}
        self.assertEqual(qa.extract_qa_subjective_corpus(saved)["1"]["respondent_count"], 1)
        self.assertFalse(rerun.partial_rerun_capability({"mode": "crosstab"}, saved)["available"])

    def test_empty_frozen_scope_wins_over_live_version_and_raw_rows_are_last_resort(self):
        source = {"rows": [["ID", "体验"], ["one", "非常卡"], ["one", "一卡一卡"]],
                  "plan": {"columns": [{"role": "mlbbid", "index": 0}, {"role": "open_text", "index": 1}]}}
        self.assertEqual(qa.extract_qa_subjective_corpus(source)["1"]["respondent_count"], 1)
        for frozen in ({"postwrite_packet": {"source_units": []}}, {"partial_rerun_source": {"open_text": {}}},
                       {"qa_open_text": {"open_text": {}}}, {"source_fingerprint": "wrong"}):
            self.assertEqual(qa.extract_qa_subjective_corpus({**source, "input_snapshot": frozen}), {})

    def test_part_scoping_and_identifier_priority(self):
        source = dataset(entries(2), "quick")
        packet = source["input_snapshot"]["postwrite_packet"]
        source["input_snapshot"]["plan"]["parts"] = [
            {"name": f"分组{i}", "filter": {"column_index": 0}, "column_indexes": [1]} for i in (1, 2)]
        for i in range(2):
            packet["source_units"][i]["part_indexes"] = [i + 1]
        corpus = qa.extract_qa_subjective_corpus(source)
        self.assertEqual(corpus["part_2_col_1"]["entries"][0]["player_id"], "id1")
        ids = {"WhatsApp": "w", "discord": "d", "MLBB ID": "m"}
        for key, expected in (("MLBB ID", "m"), ("discord", "d"), ("WhatsApp", "w")):
            self.assertEqual(qa._entry({"ids": ids, "player_id": "p"}, 0)["player_id"], expected)
            del ids[key]
        self.assertEqual(qa._entry({"player_id": "p"}, 0)["player_id"], "p")
        self.assertNotIn("P00001", qa._entry({"respondent_key": "row:1"}, 0)["player_id"])


class ContractTests(unittest.TestCase):
    def test_budget_extends_only_after_each_full_block_and_is_capped(self):
        for rows, seconds in ((0, 90), (400, 90), (401, 120), (800, 120), (801, 150),
                              (1601, 210), (2000, 210), (2001, 240), (100000, 240)):
            self.assertEqual(qa.qa_budget_seconds(rows), seconds)

    def test_clarify_accepts_real_choices_and_rejects_malformed_cards(self):
        card = clarify_card()
        first, second = card["questions"]
        third = {"id": "dimension", "title": "如何归类？", "multi": True,
                 "options": [{"id": f"d{i}", "label": f"维度 {i}"} for i in range(8)]}
        self.assertEqual(qa.validate_clarify(card), card)
        for blocks in ([second], [first, second, third]):
            result = qa.validate_clarify({**card, "questions": blocks})
            self.assertEqual(len(result["questions"]), len(blocks))
        for blocks in ([], [first, second, third, third], [first, {**second, "id": first["id"]}]):
            with self.assertRaises(ValueError):
                qa.validate_clarify({**card, "questions": blocks})
        o1, o2 = second["options"]
        for options in ([o1], third["options"] + [o2], [o1, {**o2, "id": o1["id"]}],
                        [o1, {**o2, "label": o1["label"]}], [o1, {**o2, "id": "a" * 65}],
                        [o1, {**o2, "label": " "}], [o1, {**o2, "desc": "字" * 201}],
                        [o1, {**o2, "recommended": 1}], [o1, {**o2, "recommended": True}],
                        [o1, {**o2, "data_base64": "private"}]):
            with self.assertRaises(ValueError):
                qa.validate_clarify({**card, "questions": [{**second, "options": options}]})
        for bad in (None, {**card, "title": "字" * 161}, {**card, "status": "resolved"},
                    {**card, "questions": [{**second, "multi": "false"}]}):
            with self.assertRaises(ValueError):
                qa.validate_clarify(bad)
        with self.assertRaisesRegex(ValueError, "不存在的题目"):
            qa.validate_route({"action": "clarify", "clarify": card}, {"1": {}})

    def test_inferred_intent_is_optional_bounded_and_single_line(self):
        route = {"action": "direct_answer"}
        self.assertEqual(qa.validate_route(route, {})["inferred_intent"], "")
        for text, expected in (("", ""), ("  技巧\n选人  ", "技巧 选人"), ("问" * 200, "问" * 200)):
            self.assertEqual(qa.validate_route({**route, "inferred_intent": text}, {})["inferred_intent"], expected)
        for invalid in (None, True, 1, [], {}, "问" * 201):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                qa.validate_route({**route, "inferred_intent": invalid}, {})

    def test_route_keeps_only_whitelisted_fields_outside_clarify(self):
        for action, template in (("direct_answer", False), ("format_fill", True)):
            route = {"action": action}
            expected = qa.validate_route(route, {}, template)
            for extra in ({"clarify": None, "reason": "核对报告", "explanation": None},
                          {"oops": 1, "note": None, "thinking": ["分析"], "image_context": {"excerpt": "旧内容"}},
                          {"clarify": {}, "reason": {}, "explanation": [], "confirmed_scope": True}):
                with self.subTest(action=action, extra=extra):
                    diag = {}
                    actual = qa.validate_route({**route, **extra}, {}, template, diag=diag)
                    self.assertEqual(actual, expected)
                    self.assertTrue(extra.keys().isdisjoint(actual))
                    self.assertEqual(diag, {"route_ignored_field_count": len(extra)})
            with self.assertRaises(ValueError):
                qa.validate_route({**route, "clarify": None}, {}, not template)
        for invalid in ({"question_keys": None}, {"evidence": None}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                qa.validate_route({"action": "direct_answer", "note": "说明", **invalid}, {})
        with self.assertRaises(ValueError):
            qa.validate_route({"action": "clarify", "clarify": clarify_card(), "reason": "多余字段"},
                              {str(i): {} for i in range(1, 6)})

    def test_default_prompt_names_the_internal_tags_and_prohibits_display(self):
        prompt = qa.config.DEFAULT_REPORT_QA_SYSTEM_PROMPT
        rule = prompt.split("回答要求：", 1)[1]
        self.assertIn("禁止出现", rule)
        for tag in ("rows", "stats", "qa_context", "report", "question_catalog", "subjective_viewpoint_stats"):
            self.assertIn(f"<{tag}>", rule)
        self.assertIn("我猜你想问的是", rule)
        self.assertIn("表述清晰时直接回答", rule)
        self.assertIn("不得自行心算或编造人数", prompt)

    def test_strict_route_and_independent_validator_gates(self):
        for value in ({"action": "invent"}, {"action": "format_fill"}, {},
                      {"action": "quantify_subjective", "question_keys": ["missing"]},
                      {"action": "quantify_subjective", "mode": "single_topic", "dimensions": []}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                qa.validate_route({**value, "oops": 1}, {})
        for labels in ([], [[0, []], [0, []]], [[0, []], [1, [1]]], [[0, [0, 0]], [1, []]],
                       [[False, []], [1, []]]):
            with self.assertRaises(ValueError):
                qa.validate_labels({"labels": labels}, 2, ["A"])
        self.assertEqual(qa.validate_labels({"labels": [[0, []]]}, 1, ["A"]), {0: []})
        self.assertEqual(qa.validate_checks({"checks": [[0, False, ""]]}, 1), {0: ""})
        for invalid in ({"checks": []}, {"checks": [[0, True, ""]]}, {"labels": [[0, []]]}):
            with self.assertRaises(ValueError):
                qa.validate_checks(invalid, 1)
        with self.assertRaises(ValueError):
            qa.validate_translations({"checks": [[0, True, "正确"]]}, 1)
        for n in (0, 3, 9):
            with self.assertRaises(ValueError):
                qa.validate_dimensions({"dimensions": list(map(str, range(n)))})


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.route = {"action": "quantify_subjective", "question_keys": ["1"], "mode": "single_topic",
                      "dimensions": ["卡顿"]}
        self.layout = {"heading": 2, "indent": 2, "quote": "block", "count": "both",
                       "bold": True, "bullet": "number", "columns": []}
        self.inspection = {"role": "template", "layout": self.layout}
        self.calls, self.progress = [], []
        self.classify = self.enterContext(patch.object(qa, "has_task_model", return_value=True))
        self.enterContext(patch.object(qa, "prepare_glossary_messages", side_effect=lambda m: m))
        self.enterContext(patch.object(qa, "runtime_log"))
        self.enterContext(patch.object(qa, "call_model", side_effect=self.model))
        self.direct = AsyncMock(return_value=("基于报告的答复", "direct", "报告上下文"))

    def work(self, source=None, question="谁提过卡顿"):
        return qa.QAWorkbench(source or dataset(), question, progress=lambda *args: self.progress.append(args),
                              direct=self.direct)

    async def model(self, collector, key, messages, **options):
        prompt, raw = [m["content"] for m in messages]
        self.calls.append((key, prompt, raw))
        observer = options["on_attempt_event"]
        observer({"status": "started"})
        observer({"status": "completed", "finish_reason": "stop"})
        if prompt == qa.templates.VISION_PROMPT:
            return json.dumps(self.layout), "vision"
        if prompt == qa.templates.IMAGE_INSPECT_PROMPT:
            return json.dumps(self.inspection), "vision"
        data = json.loads(raw)
        if prompt == qa._ROUTE:
            response = self.route
        elif prompt == qa._DISCOVER:
            response = {"dimensions": (["画面", "断网", "温度", "其他"] if data.get("parent_label")
                                       else ["卡顿", "价格高", "界面", "其他"])}
        elif prompt == qa._CLASSIFY:
            response = {"labels": [[i, [j for j, dim in enumerate(data["dimensions"]) if dim in text]]
                                   for i, text in data["rows"]]}
        elif prompt == qa._EVIDENCE:
            response = {"checks": [[i, "freeze" in text, "手机卡死" if "freeze" in text else ""]
                                   for i, title, text, player in data["rows"]]}
        elif prompt == qa._TRANSLATE:
            response = {"translations": [[i, "卡顿译文"] for i, text in data["rows"]]}
        else:
            self.fail("未预期的模型调用")
        return json.dumps(response, ensure_ascii=False), key

    async def test_fuzzy_topic_without_question_number_uses_report_meaning(self):
        rows = entries(2)
        rows[0]["text"] = "技巧选人很新鲜"
        source = dataset(rows)
        source["report_md"] = "本次测试的新玩法是技巧选人。"
        intent = "有多少位玩家提到了技巧选人？"
        self.route.update(inferred_intent=intent, dimensions=["技巧选人"],
                          keywords=["特殊玩法", "技巧选人"], condition="提及技巧选人玩法")
        result = await self.work(source, "有几个玩家提到了特殊玩法吗").run()
        self.assertTrue(result["answer"].startswith(f"> 我猜你想问的是：**{intent}**，以下是回答：\n\n"))
        self.assertIn("| 技巧选人 | 1 人 |", result["answer"])
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE, qa._CLASSIFY])
        self.assertIn("技巧选人", json.loads(self.calls[0][2])["context"])
        payload = json.loads(self.calls[1][2])
        self.assertEqual(payload["condition"], self.route["condition"])
        self.assertEqual(payload["keywords"], self.route["keywords"])
        self.direct.assert_not_awaited()

    async def test_reference_search_skips_unrelated_questions_and_classifies_only_keyword_hits(self):
        rows = entries(88)
        for i, row in enumerate(rows[-41:]):
            row["text"] = f"br freeze {i}"
        source = dataset(rows)
        pool = source["input_snapshot"]["partial_rerun_source"]["open_text"]
        pool.update({str(k): entries(80) for k in range(2, 12)})
        context = {"summary": "玩法反馈", "excerpt": "BR 和撤离玩法", "focus": "核对玩家原话"}
        self.inspection = {"role": "reference", "image_context": context}
        self.route = {"action": "find_evidence", "keywords": ["BR", "撤离"], "condition": "BR 游戏卡死"}

        result = await self.work(source, "这里说 BR 游戏卡死的玩家原话是什么？").run([self.screenshot()])
        diag = result["qa_diagnostics"][-1]
        self.assertEqual((diag["input_rows"], diag["candidates"], diag["matched_rows"]), (888, 41, 41))
        self.assertEqual((diag["planned_calls"], diag["logical_calls"]), (2, 2))
        batches = [(key, json.loads(raw)) for key, prompt, raw in self.calls if prompt == qa._EVIDENCE]
        self.assertCountEqual([(key, len(batch["rows"])) for key, batch in batches],
                              [("insight.classify", 40), ("insight.classify", 1)])
        self.assertCountEqual([row[2] for _, batch in batches for row in batch["rows"]],
                              [row["text"] for row in rows[-41:]])
        for _, batch in batches:
            self.assertEqual(batch["image_context"], context)

    async def test_search_threshold_is_global_and_sparse_hits_fall_back_to_all_rows(self):
        source = dataset([{"text": "phone freeze"}] * 2 + [{"text": "流畅"}])
        pool = source["input_snapshot"]["partial_rerun_source"]["open_text"]
        pool["2"] = [{"text": "phone freeze"}] * 3 + [{"text": "正常"}]
        self.route = {"action": "find_evidence", "keywords": ["phone"], "condition": "手机卡死"}
        with patch.object(qa.config, "QA_EVIDENCE_MIN_CANDIDATES", 5):
            result = await self.work(source).run()
            self.assertEqual(result["qa_diagnostics"][-1]["candidates"], 5)
            pool["2"][0] = {"text": "screen freeze"}
            self.classify.return_value = False
            result = await self.work(source).run()
        diag = result["qa_diagnostics"][-1]
        self.assertEqual((diag["candidates"], diag["matched_rows"]), (7, 5))
        self.assertIn("screen freeze", result["answer"])
        self.assertTrue(diag["fallback"])
        self.assertEqual(self.calls[-1][:2], ("survey.qa", qa._EVIDENCE))

    async def test_cross_question_count_deduplicates_people_but_keeps_every_quote(self):
        rows = entries(6)
        for row in rows[:5]:
            row["text"] = "phone freeze"
        rows[5]["text"] = "screen freeze"
        source = dataset(rows)
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = [
            {**rows[0], "ids": {"discord": "another-id"}, "text": "freeze again"},
            {**rows[1], "text": "运行流畅"},
        ]
        self.route = {"action": "find_evidence", "question_keys": [], "keywords": ["phone"],
                      "condition": "手机卡死", "inferred_intent": "全问卷有多少位玩家提过手机卡死？"}
        result = await self.work(source, "整个问卷几人提到手机卡死死").run()
        self.assertIn("共找到 **6 位**符合条件的玩家（按玩家去重）：", result["answer"])
        self.assertEqual(result["answer"].count("我猜你想问的是"), 1)
        self.assertIn("screen freeze", result["answer"])
        self.assertIn("freeze again", result["answer"])
        self.assertNotIn("运行流畅", result["answer"])
        self.assertNotIn("respondent_key", result["answer"])
        diag = result["qa_diagnostics"][-1]
        self.assertEqual((diag["input_rows"], diag["candidates"], diag["matched_rows"]), (8, 8, 7))

    async def test_mention_count_misrouted_as_direct_still_searches_anonymous_rows(self):
        source = dataset([{"text": "first freeze"}])
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = [{"text": "second freeze"}]
        self.route = {"action": "direct_answer"}
        result = await self.work(source, "有几个玩家提到了卡死吗").run()
        self.assertEqual(result["action"], "find_evidence")
        self.assertTrue(result["qa_diagnostics"][0]["fallback"])
        self.assertTrue(result["answer"].startswith("共找到 **2 位**"))
        self.assertIn("无法确认是否来自同一人", result["answer"])
        self.direct.assert_not_awaited()

    async def test_unscoped_topic_count_keeps_other_questions_when_one_filter_is_empty(self):
        north, south = entries(2)
        source = dataset([{**south, "text": "other freeze"}])
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = [{**north, "text": "phone freeze"}]
        self.route.update(question_keys=[], segment_filter={"地区": "北"}, condition="手机卡死")
        answer = (await self.work(source, "北方玩家里有多少人提过卡死").run())["answer"]
        self.assertTrue(answer.startswith("共找到 **1 位**"))
        self.assertIn("phone freeze", answer)
        self.assertNotIn("other freeze", answer)
        self.route["segment_filter"] = {"地区": "不存在的地区"}
        with self.assertRaisesRegex(ValueError, "核对筛选字段"):
            await self.work(source, "有多少人提过卡死").run()

    async def test_direct_reply_hides_tags_and_escapes_inference_once(self):
        intent = "什么是 **技巧选人** <img>？"
        self.route = {"action": "direct_answer", "inferred_intent": intent}
        self.direct.return_value = (
            "未提供 \x60<rows>\x60 原始回答。参考 <stats>、<qa_context>、<question_catalog>、"
            "&lt;subjective_viewpoint_stats&gt; 与 <report>。", "direct", "上下文"
        )
        answer = (await self.work(question="什么是技巧选人人").run())["answer"]
        self.assertTrue(answer.startswith(f"> 我猜你想问的是：**{qa.templates.escape(intent)}**，以下是回答：\n\n"))
        self.assertIn(intent, self.direct.await_args.args[1])
        self.assertNotIn("<", answer)
        self.assertNotIn("subjective_viewpoint_stats", answer)
        self.assertEqual(answer.count("原始回答"), 1)
        self.assertIn("确定性统计", answer)
        already = "> 我猜你想问的是：**技巧选人是什么意思？**，以下是回答：\n\n见报告。"
        self.route["inferred_intent"] = "技巧选人是什么意思？"
        self.direct.return_value = (already, "direct", "上下文")
        self.assertEqual((await self.work(question="技巧选人人是什么意思").run())["answer"], already)

    async def test_inference_does_not_prefix_machine_readable_chart(self):
        self.route = {"action": "direct_answer", "inferred_intent": "对比两道量表题"}
        for chart in ('{"qa_chart":null}', '\x60\x60\x60json\n{"qa_chart":{"view":"boxplot"}}\n\x60\x60\x60'):
            self.direct.return_value = (chart, "direct", "上下文")
            self.assertEqual((await self.work(question="量标对比表").run())["answer"], chart)

    async def test_single_topic_dedup_batches_cache_and_exact_followup(self):
        rows = entries()
        rows.append({**rows[0], "text": "严重卡顿"})
        source = dataset(rows)
        result = await self.work(source).run()
        self.assertIn("41 人", result["answer"])
        self.assertIn("50.6%", result["answer"])
        self.assertIn("id0", result["answer"])
        self.assertIn("N=81", str(result["qa_meta"]))
        diag = result["qa_diagnostics"][-1]
        self.assertEqual((diag["logical_calls"], diag["http_attempts"], diag["input_rows"], diag["matched_rows"]),
                         (3, 3, 82, 42))
        self.assertEqual([(k, len(json.loads(r)["rows"])) for k, p, r in self.calls if p == qa._CLASSIFY],
                         [("insight.classify", 40), ("insight.classify", 40), ("insight.classify", 2)])
        source["qa_messages"] = [{"role": "ai", "content": result["answer"], "qa_tool_cache": result["qa_tool_cache"]}]
        repeated = await self.work(source).run()
        self.assertTrue(repeated["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual(repeated["qa_diagnostics"][-1]["logical_calls"], 0)
        self.route = {"action": "find_evidence", "cache_label": "卡顿"}
        evidence = await self.work(source).run()
        self.assertIn("严重卡顿", evidence["answer"])
        self.assertNotIn("价格高", evidence["answer"])
        self.assertTrue(evidence["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual(evidence["qa_diagnostics"][-1]["logical_calls"], 0)
        self.assertNotIn("qa_tool_cache", str(qa.public_messages(source["qa_messages"])))

    async def test_custom_factors_single_filter_and_new_dimensions(self):
        self.route.update(mode="custom_dimensions", dimensions=["卡顿", "价格高"], segment_filter={"地区": "北"})
        filtered = await self.work(dataset(mode="statistics")).run()
        self.assertIn("N=41", str(filtered["qa_meta"]))
        self.assertIn("100.0%", filtered["answer"])
        self.assertIn("价格高 | 0 人", filtered["answer"])
        self.assertIn("quant.classify", [key for key, _, _ in self.calls])
        self.route.update(dimensions=[], segment_filter={})
        self.classify.return_value = False
        new = await self.work(dataset(mode="quick")).run()
        self.assertIn("其他", new["answer"])
        self.assertEqual(sum(p == qa._DISCOVER for _, p, _ in self.calls), 1)
        self.assertEqual(self.calls[-1][0], "quick.qa")
        self.assertTrue(new["qa_diagnostics"][-1]["fallback"])

    async def test_compare_by_counts_once_per_group_using_a_single_classification(self):
        rows = entries(5)
        rows[2]["text"] = "价格高"
        rows[3]["text"] = "卡顿且价格高"
        rows[4]["profile"] = {}
        rows.append({**rows[0], "text": "也是卡顿"})
        self.route.update(mode="custom_dimensions", dimensions=["卡顿", "价格高"], compare_by="地区")
        source = dataset(rows)
        result = await self.work(source, "各地区的观点有何不同？").run()
        batches = [json.loads(raw) for _, p, raw in self.calls if p == qa._CLASSIFY]
        self.assertEqual(len(batches), 1)
        self.assertEqual(len(batches[0]["rows"]), 6)
        self.assertNotIn("地区", str(batches[0]))
        self.assertIn("| 北（N=2） | 南（N=2） | 未填写（N=1） |", result["answer"])
        self.assertIn("| 卡顿 | 1 人（50.0%） | 1 人（50.0%） | 1 人（100.0%） |", result["answer"])
        self.assertIn("| 价格高 | 1 人（50.0%） | 2 人（100.0%） | 0 人（0.0%） |", result["answer"])
        self.assertIn("北（N=2）、南（N=2）、未填写（N=1）", str(result["qa_meta"]))
        self.assertEqual(result["qa_diagnostics"][-1]["logical_calls"], 0)
        source["qa_messages"] = [{"qa_tool_cache": result["qa_tool_cache"]}]
        self.route.update(compare_by="0")
        segments = await self.work(source).run()
        self.assertIn("组别甲（N=5）", segments["answer"])
        self.assertEqual(sum(p == qa._CLASSIFY for _, p, _ in self.calls), 1)

    async def test_compare_by_must_exist_on_every_target_and_profile_needs_label(self):
        source = dataset(entries(2))
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = [
            {"text": "卡顿", "profile": {"平台": "桌面"}}]
        corpus = qa.extract_qa_subjective_corpus(source)
        for bad in (None, [], "未知字段", " ", "地区"):
            with self.assertRaises(ValueError):
                qa.validate_route({**self.route, "question_keys": ["1", "2"], "compare_by": bad}, corpus)
        with self.assertRaises(ValueError):
            qa.validate_route({"action": "direct_answer", "compare_by": "地区"}, corpus)
        with self.assertRaises(ValueError):
            qa.validate_route({"action": "profile_breakdown", "cache_label": "  "}, corpus)
        self.route.update(compare_by="画像外的字段")
        with self.assertRaisesRegex(ValueError, "对比字段"):
            await self.work(source).run()
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE])

    async def test_conflicting_group_values_never_move_a_hit_into_another_group(self):
        rows = entries(2)
        rows[1]["respondent_key"] = rows[0]["respondent_key"]
        self.route.update(compare_by="地区")
        result = await self.work(dataset(rows)).run()
        self.assertIn("| 北（N=1） | 南（N=1） |", result["answer"])
        self.assertIn("| 卡顿 | 1 人（100.0%） | 0 人（0.0%） |", result["answer"])
        self.assertIn("组间有重叠", str(result["qa_meta"]))

    async def test_profile_uses_distinct_players_across_questions_and_handles_missing_values(self):
        rows = entries(5)
        rows[2]["profile"] = {"地区": "南"}
        rows[4]["profile"] = {}
        rows[4]["segments"] = {}
        source = dataset(rows)
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = [
            {**rows[0], "text": "依然卡顿"}, rows[2]]
        self.route.update(question_keys=["1", "2"])
        first = await self.work(source).run()
        source["qa_messages"] = [{"qa_tool_cache": first["qa_tool_cache"]}]
        self.calls.clear()
        self.route = {"action": "profile_breakdown", "cache_label": "卡顿"}
        result = await self.work(source, "上面这批人的画像分布？").run()
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE])
        self.assertIn("提及【卡顿】的玩家 N=3 人", result["answer"])
        for group in ("北", "南", "未填写"):
            self.assertIn(f"| 地区 | {group} | 1 人 | 33.3% |", result["answer"])
        self.assertIn("组别甲 | 2 人 | 66.7%", result["answer"])
        self.assertIn("未填写 | 1 人 | 33.3%", result["answer"])
        self.assertNotIn("id0", result["answer"])
        self.assertTrue(result["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual(result["qa_diagnostics"][-1]["logical_calls"], 0)

    async def test_drilldown_discovery_and_classification_use_only_parent_hits(self):
        rows = entries(7)
        rows[0]["text"], rows[2]["text"], rows[4]["text"] = "卡顿画面", "断网", "卡顿断网"
        rows[6]["text"] = "卡顿温度"
        rows.append({**rows[0], "text": "画面卡顿严重"})
        source = dataset(rows)
        self.route.update(segment_filter={"地区": "北"})
        first = await self.work(source).run()
        source["qa_messages"] = [{"qa_tool_cache": first["qa_tool_cache"]}]
        self.calls.clear()
        self.route = {"action": "quantify_subjective", "mode": "custom_dimensions", "cache_label": "卡顿"}
        child = await self.work(source, "把这些玩家反馈的原因细分").run()
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE, qa._DISCOVER, qa._CLASSIFY])
        expected = [rows[i]["text"] for i in (0, 4, 6, 7)]
        self.assertEqual(json.loads(self.calls[1][2])["sample"], expected)
        self.assertEqual([v for _, v in json.loads(self.calls[2][2])["rows"]], expected)
        self.assertIn("提及【卡顿】的有效回答 N=3 人", child["answer"])
        self.assertIn("地区=北", str(child["qa_meta"]))
        self.assertIn("| 画面 | 1 人 | 33.3% |", child["answer"])
        self.assertIn("| 断网 | 1 人 | 33.3% |", child["answer"])
        source["qa_messages"].append({"qa_tool_cache": child["qa_tool_cache"]})
        self.route = {"action": "find_evidence", "cache_label": "断网"}
        result = await self.work(source, "这批人提到断网的原话呢？").run()
        self.assertIn("卡顿断网", result["answer"])
        self.assertIn("id4", result["answer"])
        self.assertNotIn("id2", result["answer"])
        self.route = {"action": "profile_breakdown", "cache_label": "卡顿"}
        parent = await self.work(source).run()
        self.assertIn("N=3 人", parent["answer"])

    async def test_empty_unknown_corrupt_or_stale_cache_never_expands_to_full_question(self):
        source = dataset(entries(3))
        self.route.update(dimensions=["未提到"])
        first = await self.work(source).run()
        cache = first["qa_tool_cache"]
        source["qa_messages"] = [{"qa_tool_cache": cache}]
        self.calls.clear()
        self.route = {"action": "quantify_subjective", "cache_label": "未提到", "mode": "custom_dimensions"}
        empty = await self.work(source).run()
        self.assertIn("没有提及", empty["answer"])
        self.route.update(cache_label="不存在")
        with self.assertRaisesRegex(ValueError, "未找到"):
            await self.work(source).run()
        self.route.update(cache_label="未提到")
        for bad in ([-1], [99], [0, 0], [True]):
            cache["1"]["mapping"]["未提到"] = bad
            with self.assertRaisesRegex(ValueError, "回答位置"):
                await self.work(source).run()
        cache["1"]["mapping"]["未提到"] = [0]
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["1"].reverse()
        with self.assertRaisesRegex(ValueError, "打标范围"):
            await self.work(source).run()
        self.assertTrue(all(p == qa._ROUTE for _, p, _ in self.calls))

    async def test_drilldown_budget_and_early_stop_are_based_on_hit_rows(self):
        source = dataset(entries(801))
        first = await self.work(source).run()
        source["qa_messages"] = [{"qa_tool_cache": first["qa_tool_cache"]}]
        self.route = {"action": "quantify_subjective", "cache_label": "卡顿",
                      "mode": "custom_dimensions", "dimensions": ["画面"]}
        self.calls.clear()
        work = self.work(source)
        await work.run()
        self.assertEqual(work.budget_seconds, 120)
        batches = [json.loads(raw)["rows"] for _, p, raw in self.calls if p == qa._CLASSIFY]
        self.assertEqual(sorted(map(len, batches)), [1] + [40] * 10)
        self.route.update(dimensions=[])
        stopped = self.work(source)
        with self.assertRaisesRegex(ValueError, "没有命中"):
            await stopped.run()
        self.assertFalse(stopped.cache)
        self.assertEqual(stopped.diagnostics[-1]["input_rows"], 401)
        self.assertEqual(stopped.diagnostics[-1]["stop_reason"], "结果未通过校验")

    async def test_complete_cluster_reuse_including_row_based_crosstab(self):
        self.route = {"action": "quantify_subjective", "mode": "full_question", "question_keys": ["1"]}
        for mode, unit, members in (("insight", "players", ["k0", "k2"]),
                                    ("crosstab", "responses", ["entry:0", "entry:2"])):
            source = dataset(entries(3), mode)
            source["analysis_artifacts"] = {"clustered_themes": {"1": {"total": 3, "count_unit": unit,
                "all_themes": [{"name": "卡顿", "count": 2, "respondent_keys": members}]}}}
            result = await self.work(source).run()
            self.assertIn("66.7%", result["answer"])
            self.assertTrue(result["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE, qa._ROUTE])
        source["analysis_artifacts"]["open_text_cluster_diagnostics"] = {"1": {"quality_status": "degraded"}}
        await self.work(source).run()
        self.assertEqual(self.calls[-1][1], qa._CLASSIFY)

    async def test_classify_transport_failure_uses_qa_but_refusal_stops(self):
        async def unavailable(collector, key, messages, **options):
            if key == "insight.classify":
                options["on_attempt_event"]({"status": "started"})
                options["on_attempt_event"]({"status": "failed", "error_category": category})
                raise RuntimeError("synthetic failure")
            return await self.model(collector, key, messages, **options)

        with patch.object(qa, "call_model", side_effect=unavailable):
            category = "transport_error"
            result = await self.work(dataset(entries(2))).run()
            self.assertIn("50.0%", result["answer"])
            diag = result["qa_diagnostics"][-1]
            self.assertTrue(diag["fallback"])
            self.assertEqual((diag["logical_calls"], diag["http_attempts"]), (2, 2))
            self.assertEqual(self.calls[-1][0], "survey.qa")
            category = "refusal"
            with self.assertRaisesRegex(ValueError, "本轮已停止"):
                await self.work(dataset(entries(2))).run()
            self.assertEqual(sum(p == qa._CLASSIFY for _, p, _ in self.calls), 1)

    async def test_search_includes_row_after_first_hundred_and_full_original(self):
        rows = entries(152)
        original = "phone freeze " + "very " * 600 + "slow"
        rows[-1]["text"] = original
        rows[-1]["ids"] = {"discord": "d-synthetic", "whatsapp": "w-synthetic"}
        self.route = {"action": "find_evidence", "keywords": ["卡死", "freeze"], "condition": "卡死"}
        result = await self.work(dataset(rows)).run()
        self.assertIn(original, result["answer"])
        self.assertIn("d-synthetic", result["answer"])
        self.assertIn("地区", result["answer"])
        self.assertIn("手机卡死", result["answer"])
        self.assertNotIn("w-synthetic", result["answer"])
        self.assertEqual(result["qa_diagnostics"][-1]["input_rows"], 152)
        self.assertEqual(result["qa_diagnostics"][-1]["logical_calls"], 4)
        empty = await self.work(dataset(entries(1))).run()
        self.assertIn("未找到", empty["answer"])
        self.assertIn("共找到 **0 位**", empty["answer"])

    def screenshot(self):
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4AWJiYGBgAAAAAP//XRcpzQAAAAZJREFUAwAADwADJDd96QAAAABJRU5ErkJggg=="
        return QAAttachment(kind="image", name="模板.png", mime_type="image/png", data_base64=png)

    def vision_snapshot(self, key, names, limit=None):
        candidates = [{"model": name, "max_tokens": 2048 + i, "reasoning": "default" if not i else "low"}
                      for i, name in enumerate(names)]
        settings = {"primary": candidates[0], "fallbacks": candidates[1:],
                    "timeout_seconds": 30, "max_http_attempts": limit}
        return bind_llm_model_snapshot({"version": 7, "configuration": {
            "models": [{"id": name, "efforts": ["default", "low"]} for name in names], "tasks": {key: settings},
        }})

    async def test_empty_image_switches_to_frozen_qa_fallback_only_for_vision(self):
        primary, backup = "deepseek-v4-pro", "gpt-6.2-sol"
        image = self.screenshot()
        for mode, key in (("quick", "quick.qa"), ("insight", "survey.qa"), ("statistics", "quant.qa")):
            attempts = []

            async def collect(messages, **options):
                self.assertEqual(options["model_task_key"], key)
                prompt, content = (message["content"] for message in messages)
                if prompt == qa._ROUTE:
                    self.assertEqual(options["models"], (primary, backup))
                    self.assertEqual(json.loads(content)["attachments"], [])
                    self.assertIn("BR 游戏", json.loads(content)["image_context"]["excerpt"])
                    self.assertNotIn(image.data_base64, content)
                    return '{"action":"direct_answer"}', primary
                self.assertEqual(prompt, qa.templates.IMAGE_INSPECT_PROMPT)
                self.assertIn(image.data_base64, str(content))
                model = options["models"][0]
                attempts.append(model)
                self.assertEqual(options["models"], (primary, backup) if len(attempts) == 1 else (backup,))
                self.assertEqual([c["model"] for c in options["candidate_settings"]], list(options["models"]))
                budget = current_llm_model_budget()
                self.assertEqual(options["max_http_attempts"], 3 - len(attempts))
                budget["remaining"] -= 1  # Normally consumed by the HTTP adapter.
                observe = options["on_attempt_event"]
                observe({"status": "started", "model": model})
                observe({"status": "completed", "model": model, "http_status": 200})
                if model == primary:
                    return '{"role":"reference","image_context":{"summary":"","excerpt":"","focus":"私密线索"}}', model
                self.assertEqual((options["max_tokens"], options["reasoning_effort"]), (2049, "low"))
                return '{"role":"reference","excerpt":"这里说的是 BR 游戏"}', model

            with (self.subTest(mode=mode), self.vision_snapshot(key, (primary, backup), limit=2),
                  patch.object(qa, "call_model", llm_model_settings.call_model),
                  patch.object(qa, "collect_chat_completion", side_effect=collect),
                  patch.object(qa, "runtime_log") as logs):
                result = await self.work(dataset(mode=mode), "这里的 BR 是什么？").run([image])
                self.assertEqual(attempts, [primary, backup])
                self.assertEqual(result["answer"], "基于报告的答复")
                self.assertIn("BR 游戏", self.direct.await_args.args[1])
                stage = next(d for d in result["qa_diagnostics"] if d["stage"] == "读取截图内容")
                self.assertEqual((stage["logical_calls"], stage["http_attempts"], stage["matched_rows"]), (2, 2, 1))
                self.assertTrue(stage["fallback"])
                self.assertEqual(stage["calls"][0]["code"], "empty_content")
                self.assertEqual(stage["calls"][1]["model"], backup)
                self.assertIn("empty_content", str(logs.call_args_list))
                for private in (image.data_base64, "私密线索", "这里说的是 BR 游戏"):
                    self.assertNotIn(private, str(logs.call_args_list) + str(stage))

    async def test_empty_image_exhausts_each_distinct_legacy_model_once_with_guidance(self):
        attempts = []

        async def empty(collector, key, messages, **options):
            model = options["models"][0]
            attempts.append(model)
            return '{"role":"reference","summary":"","excerpt":"","focus":"仅有核查焦点"}', model

        with (patch.object(qa.config, "LLM_QA_MODEL", "first"),
              patch.object(qa.config, "LLM_QA_FALLBACK_MODELS", ("second", "second", "third")),
              patch.object(qa, "call_model", side_effect=empty)):
            with self.assertRaises(qa.templates.ImageInspectionError) as caught:
                await self.work().run([self.screenshot()])
        self.assertEqual(attempts, ["first", "second", "third"])
        self.assertEqual(caught.exception.code, "empty_content")
        for text in ("first、second、third", "「模型管理」", "多模态模型", "更清晰的截图"):
            self.assertIn(text, str(caught.exception))
        self.assertNotIn("仅有核查焦点", str(caught.exception))
        self.direct.assert_not_awaited()

    async def test_layout_retry_skips_models_already_attempted_by_http_fallback(self):
        chains = []

        async def collect(messages, **options):
            chains.append(options["models"])
            self.assertEqual(messages[0]["content"], qa.templates.VISION_PROMPT)
            if len(chains) == 1:
                # The first model rejected HTTP image input, the second silently ignored it.
                observe = options["on_attempt_event"]
                observe({"status": "started", "model": "first"})
                observe({"status": "failed", "model": "first", "http_status": 400})
                observe({"status": "started", "model": "second", "fallback": True})
                return '{"role":"reference","image_context":{"excerpt":""}}', "second"
            return json.dumps(self.layout), "third"

        work = self.work()
        _, images, _ = qa.templates.parse_attachments([self.screenshot()])
        with (self.vision_snapshot("survey.qa", ("first", "second", "third", "last")),
              patch.object(qa, "call_model", llm_model_settings.call_model),
              patch.object(qa, "collect_chat_completion", side_effect=collect),
              work.stage("截图结构识别", 1) as diag):
            layout = await work._read_image(qa.templates.VISION_PROMPT, {}, images, diag)
        self.assertEqual(chains, [("first", "second", "third", "last"), ("third", "last")])
        self.assertEqual(layout, self.layout)

    async def test_vision_stops_on_invalid_content_or_exhausted_budget(self):
        for reason, expected in (("blocked", "未能识别截图"), ("deadline", "超时"), ("cap", "请求上限")):
            work = self.work()

            async def collect(messages, **options):
                if reason == "blocked":
                    return '{"role":"reference","excerpt":"data:image/png;base64,abc"}', "first"
                if reason == "deadline":
                    work.deadline = 0
                else:
                    current_llm_model_budget()["remaining"] = 0
                return '{"role":"reference","excerpt":""}', "first"

            with (self.subTest(reason=reason), self.vision_snapshot("survey.qa", ("first", "second"), limit=2),
                  patch.object(qa, "call_model", llm_model_settings.call_model),
                  patch.object(qa, "collect_chat_completion", side_effect=collect) as transport):
                with self.assertRaisesRegex(ValueError, expected):
                    await work.run([self.screenshot()])
                transport.assert_awaited_once()

    async def test_reference_screenshot_checks_whole_question_without_treating_old_numbers_as_evidence(self):
        context = {"summary": "玩法反馈", "excerpt": "999 人提到 BR", "focus": "BR 是实际提到的玩法吗"}
        self.inspection = {"role": "reference", "image_context": context}
        rows = entries(42)
        rows[-1]["text"] = "更喜欢 BR 游戏"
        self.route.update(dimensions=["BR 游戏"], keywords=["BR"], condition="明确提及 BR 游戏",
                          clarify=None, reason="合成路由说明")
        question = "这里后面不是说很多人提到的实际是br游戏吗"
        image = self.screenshot()
        result = await self.work(dataset(rows), question).run([image])
        self.assertEqual(result["action"], "quantify_subjective")
        self.assertEqual([p for _, p, _ in self.calls],
                         [qa.templates.IMAGE_INSPECT_PROMPT, qa._ROUTE, qa._CLASSIFY, qa._CLASSIFY])
        self.assertEqual(json.loads(self.calls[0][2][0]["text"])["question"], question)
        request = json.loads(self.calls[1][2])
        self.assertEqual(request["attachments"], [])
        self.assertEqual(request["layout"], {})
        self.assertEqual(request["image_context"], context)
        self.assertIn("本轮没有排版模板（layout 为空），禁止返回 format_fill", qa._ROUTE)
        self.assertEqual(result["attachments"], [{"kind": "image", "name": image.name}])
        self.assertNotIn("合成路由说明", str(result))
        self.assertIn("| BR 游戏 | 1 人 | 2.4% |", result["answer"])
        self.assertNotIn("999", result["answer"])
        self.assertNotIn("999", str(self.calls[2:]))
        self.assertNotIn(image.data_base64, str(result) + str(self.calls[1:]))
        self.assertIn((10, "正在读取截图内容"), self.progress)
        self.assertIn("截图核对", str(result["qa_meta"]))
        self.assertNotIn("模板 ·", str(result["qa_meta"]))

    async def test_reference_can_answer_directly_but_cannot_be_routed_as_a_template(self):
        context = {"summary": "局部截图", "excerpt": "BR 与组队偏好", "focus": "解释简称"}
        self.inspection = {"role": "reference", "image_context": context}
        self.route = {"action": "direct_answer", "私密字段": None, "thinking": "私密说明",
                      "image_context": {"excerpt": "私密摘录"}}
        answer = await self.work(question="这里的简称指什么？").run([self.screenshot()])
        self.assertEqual(answer["action"], "direct_answer")
        self.assertIn(context["excerpt"], self.direct.await_args.args[1])
        self.assertNotIn(context["excerpt"], answer["context"])
        self.assertNotIn("私密", str(self.direct.await_args))
        diag = next(d for d in answer["qa_diagnostics"] if d["stage"] == "识别追问意图")
        log = next(c.kwargs for c in qa.runtime_log.call_args_list if c.kwargs.get("stage") == "识别追问意图")
        for fields in (diag, log):
            self.assertEqual(fields["route_ignored_field_count"], 3)
            self.assertNotIn("route_reject_reason", fields)
            self.assertNotIn("私密", str(fields))
        self.route = {"action": "format_fill"}
        with self.assertRaisesRegex(ValueError, "处理方式"):
            await self.work().run([self.screenshot()])
        self.assertEqual(qa.runtime_log.call_args.kwargs["route_reject_reason"], "template_mismatch")
        self.assertEqual(qa.runtime_log.call_args.kwargs["action"], "format_fill")
        self.inspection = {"role": "template", "layout": {**self.layout, "columns": ["旧业务 999 人"]}}
        with self.assertRaisesRegex(ValueError, "截图排版"):
            await self.work().run([self.screenshot()])
        self.assertNotIn(qa.templates.FILL_PROMPT, [p for _, p, _ in self.calls])

    async def test_rejected_route_diagnostics_never_include_model_text_or_screenshot(self):
        context = {"summary": "局部截图", "excerpt": "私密摘录", "focus": "解释简称"}
        self.inspection = {"role": "reference", "image_context": context}
        for route, action, code in (
            ({"action": "私密动作"}, "unknown", "invalid_action"),
            ({"action": "direct_answer", "evidence": None, "私密字段": None}, "direct_answer", "invalid_fields"),
            ({"action": "find_evidence", "keywords": None, "condition": "私密内容"}, "find_evidence", "invalid_fields"),
            ({"action": "clarify", "clarify": None}, "clarify", "invalid_clarify"),
        ):
            with self.subTest(code=code):
                self.route = route
                work = self.work()
                with self.assertRaises(ValueError):
                    await work.run([self.screenshot()])
                for fields in (work.diagnostics[-1], qa.runtime_log.call_args.kwargs):
                    self.assertEqual(fields["action"], action)
                    self.assertEqual(fields["route_reject_reason"], code)
                    self.assertNotIn("私密", str(fields))

    async def test_explicit_counts_and_two_examples_survive_plain_screenshot(self):
        self.route.update(action="format_fill")
        self.layout.update(count="none", quote="none")
        result = await self.work(dataset(entries(5)), "按图整理人数和两条原话").run([self.screenshot()])
        self.assertIn("3 人（60.0%）", result["answer"])
        self.assertIn("id0", result["answer"])
        self.assertIn("id2", result["answer"])
        self.assertNotIn("id4", result["answer"])
        self.layout.update(count="fraction", quote="letter")
        numbered = await self.work(dataset(entries(5)), "按图整理两条案例").run([self.screenshot()])
        self.assertIn("（3/5）卡顿", numbered["answer"])
        self.assertIn("b. 典型案例 2", numbered["answer"])
        self.assertNotIn("c. 典型案例", numbered["answer"])

    async def test_template_chains_both_tools_and_does_not_retransmit_picture_or_examples(self):
        image = self.screenshot()
        png = image.data_base64
        sample = "因素,人数,典型原话\n旧活动,999,旧示例".encode()
        table = QAAttachment(kind="table", name="模板.csv", mime_type="text/csv",
                             data_base64=base64.b64encode(sample).decode())
        self.route.update(action="format_fill")
        rows = entries(3)
        rows[0]["text"] += " freeze"
        screenshot = await self.work(dataset(rows)).run([image])
        self.assertIn("## Part 1", screenshot["answer"])
        self.assertIn("2 人（66.7%）", screenshot["answer"])
        self.assertIn(qa._TRANSLATE, [p for _, p, _ in self.calls])
        result = await self.work(dataset(rows)).run([image, table])
        self.assertTrue(result["answer"].startswith("| 因素 | 人数 | 典型原话 |"))
        self.assertIn("2 人", result["answer"])
        self.assertNotIn("旧活动", str(self.calls))
        self.assertNotIn(png, str(result))
        self.assertEqual(sum(png in str(raw) for _, _, raw in self.calls), 2)
        self.assertEqual(self.progress[-1][0], 100)

    async def test_unfinished_batches_fail_closed_and_cancel_siblings(self):
        work = self.work()
        with patch.object(qa, "validate_labels", side_effect=ValueError("缺行")):
            with self.assertRaisesRegex(ValueError, "缺行"):
                await work.run()
        self.assertFalse(work.cache)
        self.assertNotEqual(work.diagnostics[-1]["stop_reason"], "完成")
        async def wait(*args, **kwargs):
            await asyncio.sleep(30)
        with patch.object(qa.config, "QA_SUBJECTIVE_BUDGET_SECONDS", 0.01), patch.object(qa, "call_model", side_effect=wait):
            with self.assertRaisesRegex(ValueError, "超时"):
                await self.work().run()

    async def test_more_than_three_questions_share_one_extended_deadline(self):
        source = dataset()
        pool = {str(k): entries(101) for k in range(5)}
        source["input_snapshot"]["partial_rerun_source"]["open_text"] = pool
        self.route.update(question_keys=list("0123"))
        work = self.work(source)
        original = work.deadline
        seen = []
        async def observe_timer(*args, **kwargs):
            if args[2][0]["content"] == qa._CLASSIFY:
                seen.append(work._timeout.when() - asyncio.get_running_loop().time())
            return await self.model(*args, **kwargs)
        with patch.object(qa, "call_model", side_effect=observe_timer):
            result = await work.run()
        self.assertEqual(work.deadline - original, 30)
        self.assertTrue(seen and min(seen) > 90)
        self.assertEqual(set(result["qa_tool_cache"]), set("0123"))
        self.assertEqual(result["answer"].count("51 人"), 4)
        self.assertEqual(result["qa_diagnostics"][-1]["budget_seconds"], 120)
        self.route.update(segment_filter={"地区": "北"})
        filtered = self.work(source)
        await filtered.run()
        self.assertEqual(filtered.budget_seconds, 90)
        pool.update({str(k): entries(1) for k in range(5, 14)})
        self.route.update(question_keys=list(pool), segment_filter={})
        self.assertEqual(len((await self.work(source).run())["qa_tool_cache"]), 14)

    async def test_pending_layout_resumes_exact_multi_selection_without_reupload(self):
        source = dataset()
        source["version"] = 2
        source["input_snapshot"]["partial_rerun_source"]["open_text"] = {str(k): entries(5) for k in range(1, 6)}
        self.route = {"action": "clarify", "clarify": clarify_card()}
        image = self.screenshot()
        pending = await self.work(source, "按截图统计不满原因").run([image])
        self.assertEqual([p for _, p, _ in self.calls], [qa.templates.IMAGE_INSPECT_PROMPT, qa._ROUTE])
        self.assertEqual(pending["qa_pending_clarify"]["layout"], self.layout)
        self.assertNotIn(image.data_base64, str(pending))
        card = pending["qa_clarify"]
        self.assertEqual(card["status"], "pending")
        self.assertIn("无需重传", card["keep_template"])
        source["qa_messages"] = [{"role": "ai", "content": card["title"], "qa_clarify": card,
                                  "qa_pending_clarify": pending["qa_pending_clarify"]}]
        self.assertNotIn("qa_pending_clarify", qa.public_messages(source["qa_messages"])[0])
        reply = {"clarify_id": card["clarify_id"], "answers": [
            {"question_id": "question_keys", "option_ids": list("1234"), "custom_text": "只看卡顿"},
            {"question_id": "quotes", "option_ids": ["two"]},
        ]}
        self.route = {"action": "format_fill", "question_keys": ["5"], "dimensions": ["卡顿"],
                      "mode": "single_topic", "quantify": True, "evidence": True}
        result = await self.work(source, "").run(clarify_reply=reply)
        request = json.loads(self.calls[2][2])
        self.assertTrue(request["confirmed"])
        self.assertIn("按截图统计不满原因", request["question"])
        self.assertIn("只看卡顿", request["question"])
        self.assertIn("每类附 2 条原话", request["question"])
        self.assertIn("紧凑", request["question"])
        self.assertNotIn("每类附 3 条原话", request["question"])
        self.assertNotIn("详细", request["question"])
        self.assertEqual(request["layout"], self.layout)
        self.assertEqual(request["attachments"], ["image"])
        self.assertNotIn(image.data_base64, str(self.calls[1:]))
        self.assertEqual(set(result["qa_tool_cache"]), set("1234"))
        self.assertEqual(result["attachments"], [])
        self.assertNotIn("id4", result["answer"])
        self.assertIn("id2", result["answer"])
        alternative = deepcopy(reply)
        alternative["answers"][0]["custom_text"] = "排除 2 个特殊情况"
        alternative["answers"][1]["option_ids"] = ["three"]
        three = await self.work(source, "").run(clarify_reply=alternative)
        self.assertIn("id4", three["answer"])
        updated = qa.resolve_clarify_messages(source["qa_messages"], result["resolved_clarify"])
        self.assertEqual(updated[0]["qa_clarify"]["status"], "resolved")
        self.assertEqual(updated[0]["qa_clarify"]["selected_answers"][0], reply["answers"][0])
        self.assertNotIn("qa_pending_clarify", updated[0])
        self.assertEqual(card["status"], "pending")
        with self.assertRaisesRegex(ValueError, "已确认"):
            qa.resolve_clarify_messages(updated, result["resolved_clarify"])

    async def test_confirmed_scope_cannot_be_skipped_or_reuse_a_different_count(self):
        source = dataset(entries(3))
        source["input_snapshot"]["partial_rerun_source"]["open_text"]["2"] = entries(1)
        self.route.update(condition="包括网络卡顿")
        first = await self.work(source, "统计卡顿").run()
        source["qa_messages"] = [{"role": "ai", "qa_tool_cache": first["qa_tool_cache"]}]
        card = clarify_card()
        card["questions"] = card["questions"][:1]
        card["questions"][0]["options"] = card["questions"][0]["options"][:2]
        self.route = {"action": "clarify", "clarify": card}
        pending = await self.work(source, "按题统计卡顿").run()
        source["qa_messages"].append({k: pending[k] for k in ("qa_clarify", "qa_pending_clarify")})
        reply = {"clarify_id": pending["qa_clarify"]["clarify_id"], "answers": [
            {"question_id": "question_keys", "option_ids": ["1"], "custom_text": "不含网络卡顿"},
        ]}
        self.route = {"action": "direct_answer"}
        with self.assertRaisesRegex(ValueError, "已选题目"):
            await self.work(source, "").run(clarify_reply=reply)
        self.direct.assert_not_awaited()
        self.route = {"action": "quantify_subjective", "mode": "single_topic", "dimensions": ["卡顿"],
                      "question_keys": ["1"], "condition": "排除网络卡顿"}
        result = await self.work(source, "").run(clarify_reply=reply)
        self.assertFalse(result["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual(self.calls[-1][1], qa._CLASSIFY)
        self.assertIn("不含网络卡顿", json.loads(self.calls[-1][2])["confirmed_question"])
        source["analysis_artifacts"] = {"clustered_themes": {"1": {"total": 3, "count_unit": "players",
            "all_themes": [{"name": "卡顿", "count": 2, "respondent_keys": ["k0", "k2"]}]}}}
        self.route.update(mode="full_question", dimensions=[])
        full = await self.work(source, "").run(clarify_reply=reply)
        self.assertFalse(full["qa_diagnostics"][-1]["cache_hit"])
        self.assertEqual(self.calls[-1][1], qa._CLASSIFY)

    async def test_invalid_or_repeated_clarification_never_executes_tools(self):
        source = dataset(entries(2))
        card = clarify_card()
        card["questions"] = card["questions"][1:]
        self.route = {"action": "clarify", "clarify": card}
        pending = await self.work(source, "给我典型原话").run()
        source["qa_messages"] = [{k: pending[k] for k in ("qa_clarify", "qa_pending_clarify")}]
        original = deepcopy(source)
        reply = {"clarify_id": pending["qa_clarify"]["clarify_id"],
                 "answers": [{"question_id": "quotes", "option_ids": [], "custom_text": "每类一条"}]}
        for invalid in ({"question_id": "missing", "option_ids": ["two"]},
                        {"question_id": "quotes", "option_ids": ["two", "three"]},
                        {"question_id": "quotes", "option_ids": ["unknown"]}):
            with self.assertRaises(ValueError):
                await self.work(source, "").run(clarify_reply={**reply, "answers": [invalid]})
        with self.assertRaisesRegex(ValueError, "版本"):
            await self.work({**source, "version": 2}, "").run(clarify_reply=reply)
        self.assertEqual(len(self.calls), 1)
        with self.assertRaisesRegex(ValueError, "已经确认"):
            await self.work(source, "").run(clarify_reply=reply)
        self.assertEqual([p for _, p, _ in self.calls], [qa._ROUTE, qa._ROUTE])
        self.assertEqual(source, original)
        self.route = {"action": "direct_answer"}
        done = await self.work(source, "").run(clarify_reply=reply)
        self.assertIn("每类一条", self.direct.await_args.args[1])
        self.assertEqual(done["resolved_clarify"]["selected_answers"], reply["answers"])

    async def test_direct_path(self):
        self.route = {"action": "direct_answer"}
        normal = await self.work(question="怎么理解报告中第一段？").run()
        self.assertEqual(normal["answer"], "基于报告的答复")
        self.direct.assert_awaited_once()
        self.assertNotIn("source_units", self.direct.await_args.args[0]["_thin_context"])
