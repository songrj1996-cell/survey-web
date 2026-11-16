"""D1 adversarial receipts exercise real validators, jobs and B admission."""
from copy import deepcopy
import inspect
import json
import multiprocessing
import re
import unittest
from unittest.mock import patch

from app.core import config
from app.schemas import report_audit as schema
from app.services import report_audit_registration as registration, report_audit_packing as packing, report_audit_results as results
from app.services import report_audit_jobs as jobs
from app.services.report_postwrite_inputs import target_rule_descriptor, validate_frozen, fingerprint
from tests import test_report_audit_m1_b3 as b3


VERSION = "target-rules-v1.3.3"
PARENT = "target-rules-v1.3.2"


def frozen():
    # Parent runs use its real published contract, rather than fail at import
    # or unknown-version lookup before exercising the changed behavior.
    return b3.frozen(VERSION if VERSION in schema.TARGET_RULE_CONTRACTS else PARENT)


def options():
    return {"target_protocol": schema.TARGET_PROTOCOL_V13,
            "protocol_contract": target_rule_descriptor(frozen()["target_protocol_contract"])}


def manifest(body):
    kw = {"protocol_contract": options()["protocol_contract"]} if "protocol_contract" in inspect.signature(registration.registration_manifest).parameters else {}
    return registration.registration_manifest(body, **kw)


def numeric(body, text, *, at=None, category="game_value", qid=None, label="A", population="all", role="value"):
    at = body.index(text) if at is None else at
    return {"mention_id": f"n{at}", "span": {"start": at, "end": at + len(text), "offset_unit": "unicode_codepoints"},
            "text": text, "category": category, "quantity_item_id": qid, "category_label": label,
            "population_id": population, "role": role, "category_reason": "测试用分类，交B判断",
            "non_respondent_reason": "该数值按原句用途分类，仍须B核实"}


def item(body, text, local, *, category="game_value", label="A", role="count", at=None, roles=None):
    at = body.index(text) if at is None else at
    block = next(b for b in registration.fragments(body) if b["start"] <= at < b["end"])
    rows = []
    quantity = None
    respondent = category in {"respondent_count", "respondent_percent", "denominator"}
    if respondent:
        quantity = {"question_keys": ["1"], "mode": "subjective", "population": "all", "predicate": label,
                    "reported_count": None, "reported_percent": None, "reported_denominator": None,
                    "scope_text": "", "comparison_targets": [], "precision_digits": 0}
    for m in re.finditer(r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?|[零〇一二两三四五六七八九十百千万亿]+", text):
        if m.start() and text[m.start()-1] == "R":
            continue
        current_role = roles[len(rows)] if roles else role
        current_category = {"count": "respondent_count", "percent": "respondent_percent", "denominator": "denominator"}[current_role] if respondent else category
        rows.append(numeric(body, m.group(), at=at+m.start(), category=current_category, qid=local if respondent else None,
                            label=label, role=current_role if respondent else "value"))
        if quantity:
            quantity[{"count": "reported_count", "percent": "reported_percent", "denominator": "reported_denominator"}[current_role]] = float(m.group().rstrip("%"))
    named = re.search(r"R(\d+)", text)
    ref = "q1/r" + named.group(1) if named else "q1/r2"
    return {"item_id": local, "original": text, "original_span": {"start": at, "end": at+len(text), "offset_unit": "unicode_codepoints"},
            "fragment_ids": [block["id"]], "target": text, "kind": "quantity" if respondent and role != "denominator" else "fact",
            "importance": "core", "business_role": "合成业务判断", "supports_core_ids": [], "original_citations": [],
            "report_internal_links": [], "required_source_refs": sorted({"q1/r"+str(int(n)) for n in re.findall(r"R(\d+)", text)}) or [ref], "required_checks": ["source", "meaning"],
            "context_complete": True, "required_context_fragment_ids": [], "gaps": [], "quantity": quantity,
            "category_label": label, "population_id": "all", "numeric_mentions": rows, "quantifier_mentions": []}


def receipt(body, segments):
    rows = [item(body, text, f"C{i}", **kwargs) for i, (text, kwargs) in enumerate(segments, 1)]
    coverage = []
    for b in registration.fragments(body):
        ids = [r["item_id"] for r in rows if b["id"] in r["fragment_ids"]]
        coverage.append({"fragment_id": b["id"], "disposition": "registered" if ids else "no_claim",
                         "item_ids": ids, "reason": "无业务判断，仅结构或过渡"})
    return {"registration_contract": registration.REGISTRATION_CONTRACT, "items": rows, "coverage": coverage, "context_requests": {}}


def validate(body, raw, packet=None):
    packet = packet or validate_frozen(frozen())
    return registration.validate_registration_items(raw, body, [b["id"] for b in registration.fragments(body)], packet,
        delivered_refs=[u["ref"] for u in registration.registration_sources(packet)], body_manifest=manifest(body), **options())


def bind(task, *, incorrect=None):
    s = task["snapshot"]
    checks = [{"mention_id": r["mention_id"], "verdict": "incorrect" if r["mention_id"] == incorrect else "correct",
               "reason": "按完整原句和指定材料复核分类"} for r in s.get("classification_review", [])]
    row = {"task_id": task["id"], "task_snapshot_hash": task["snapshot_hash"], "precision": "meaning",
           "execution_status": "completed", "verdict": "issue" if incorrect else "supported", "risk": "low" if incorrect else "none",
           "source_refs": s["allowed_source_refs"], "reason": "分类与原句用途不符" if incorrect else "分类与原句用途一致",
           "citation_issues": [], "classification_checks": checks, "identity_checks": []}
    return results.bind_results({"results": [row]}, [task])


PROBES = [
    [("提到玩法好的有2人", {"category": "respondent_count", "label": "A"}), ("提到奖励少的有3人", {"category": "respondent_count", "label": "B"})],
    [("选A的有20人", {"category": "respondent_count", "label": "A"}), ("选B的有20人", {"category": "respondent_count", "label": "B"})],
    [("100人中选A的有30人", {"category": "respondent_count", "roles": ["denominator", "count"], "label": "A"}), ("选B的有100人", {"category": "respondent_count", "label": "B"})],
    [("A占25%", {"category": "respondent_percent", "role": "percent", "label": "A"}), ("B也占25%", {"category": "respondent_percent", "role": "percent", "label": "B"})],
    [("R2玩家认为增益只有5%", {"category": "personal_report"}), ("另外有23人也认可", {"category": "respondent_count"})],
    [("R2玩家认为增益只有5%", {"category": "personal_report"}), ("且30%的玩家认可", {"category": "respondent_percent", "role": "percent"})],
    [("3名受访者认可玩法", {"category": "respondent_count", "label": "认可"}), ("3个玩家反对玩法", {"category": "respondent_count", "label": "反对"})],
    [("R2、R3建议减少10%的扣分", {"category": "proposed_change"})],
    [("R2、R3建议扣分比例减扣10%", {"category": "proposed_change"})],
    [("R2、R3建议减扣10%", {"category": "proposed_change"}), ("R4说胜率52%", {"category": "personal_report"})],
    [("R2胜率52%", {"category": "personal_report"}), ("30%的玩家认可玩法", {"category": "respondent_percent", "role": "percent"})],
]


class NumericTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b3.ItemAcceptanceTests.setUp(self)

    def create(self, body, version=None, **kw):
        chosen = version or (VERSION if VERSION in schema.TARGET_RULE_CONTRACTS else PARENT)
        return b3.ItemAcceptanceTests.create(self, body, version=chosen, **kw)

    async def step(self, *args):
        return await b3.ItemAcceptanceTests.step(self, *args)

    def test_NUM_UNIT_01_reason_required_only_rejects_offending_item(self):
        body = "# 报告\n\n23人认可玩法。\n\n独立观点甲。"
        raw = receipt(body, [("23人认可玩法。", {}), ("独立观点甲。", {})])
        raw["items"][0]["numeric_mentions"][0].pop("non_respondent_reason")
        checked = validate(body, raw)
        self.assertEqual([i["item_id"] for i in checked["items"]], ["C2"])
        self.assertIn("非受访者", checked["item_errors"][0]["reason"])

    def test_NUM_OTHER_01_requires_reason_even_without_unit(self):
        body = "# 报告\n\n版本12发布。"
        raw = receipt(body, [("版本12发布。", {"category": "other"})])
        raw["items"][0]["numeric_mentions"][0]["category_reason"] = " "
        self.assertFalse(validate(body, raw)["items"])

    def test_one_position_cannot_have_two_categories(self):
        body = "# 报告\n\n数值23。"
        raw = receipt(body, [("数值23。", {})]); row = deepcopy(raw["items"][0]["numeric_mentions"][0])
        row.update(mention_id="other-id", category="proposed_change")
        raw["items"][0]["numeric_mentions"].append(row)
        self.assertFalse(validate(body, raw)["items"])

    def test_strict_R_unit_exemption_does_not_extend_to_custom_ids_or_people(self):
        body = "R006认为，R006玩家，R006 玩家，R6玩家；6人、6位玩家、共 R006 人；#6玩家、玩家6、编号6、P00006。"
        ps = manifest(body)["positions"]
        numeric_ps = [p for p in ps if p["registration_type"] == "numeric"]
        auto = [p for p in numeric_ps if p.get("automatic")]
        self.assertEqual(len(auto), 4)
        hit = [p["unit_hit"]["text"] for p in numeric_ps if p.get("unit_hit")]
        self.assertEqual(hit, ["6人", "6位玩家", "006 人", "6玩家"])
        self.assertFalse(any(p.get("automatic") for p in numeric_ps if body[p["start"]-1:p["start"]] == "#"))

    def test_literal_grammar_excludes_fixed_words_but_keeps_first_and_fullwidth(self):
        body = "一般一直一定统一；第一名、３．５％、23人。"
        nums = [p["text"] for p in manifest(body)["positions"] if p["registration_type"] == "numeric"]
        self.assertEqual(nums, ["一", "３．５％", "23"])

    def test_14_over_46_requires_both_positions_and_never_uses_equal_value_coverage(self):
        body = "# 报告\n\n14/46提到。"
        raw = receipt(body, [("14/46提到。", {})]); raw["items"][0]["numeric_mentions"].pop()
        self.assertFalse(validate(body, raw)["items"])

    async def test_O1_no_claim_heading_classifications_finish_without_business_claims(self):
        body = "# 一、样本说明\n\n## 3. 方法\n\n一般来说，本报告只做合成演示。"
        raw = receipt(body, [])
        for p in manifest(body)["positions"]:
            if p["registration_type"] == "numeric":
                row = next(r for r in raw["coverage"] if r["fragment_id"] == p["block_id"])
                row.setdefault("numeric_mentions", []).append(numeric(body, p["text"], at=p["start"], category="other", role="structure"))
        job, token, parent = self.create(body)
        done = await self.step(job, token, parent, raw)
        self.assertTrue(jobs.job_view(done)["registration_complete"])
        self.assertEqual(len(done["items"]), 2)
        self.assertTrue(all(i.get("classification_only") for i in done["items"].values()))
        self.assertTrue(all(r["total_attempts"] == 1 for r in done["registration_item_budgets"].values()))
        self.assertTrue(all(bind(t)[0] for t in done["tasks"].values()))

    async def test_R_automatic_identity_spends_no_numeric_correction_attempt(self):
        body = "# 报告\n\nR2认为独立观点甲。"
        raw = receipt(body, [("R2认为独立观点甲。", {})])
        job, token, parent = self.create(body); done = await self.step(job, token, parent, raw)
        self.assertTrue(jobs.job_view(done)["registration_complete"])
        self.assertFalse([p for p in done["registration_item_budgets"].values() if p["registration_type"] == "numeric"])

    def test_real_counts_in_heading_are_not_exempted(self):
        body = "# 23人认可玩法、90%受访者反对"
        raw = receipt(body, []); c = raw["coverage"][0]
        c["numeric_mentions"] = [numeric(body, "23", category="game_value"), numeric(body, "90%", category="game_value")]
        c["numeric_mentions"][0]["non_respondent_reason"] = ""
        checked = validate(body, raw)
        self.assertTrue(checked["item_errors"])
        self.assertEqual(len(checked["items"]), 1)
        self.assertEqual(checked["items"][0]["numeric_mentions"][0]["unit_hit"]["unit"], "受访者")

    def test_missing_quantifier_is_not_hidden_by_numeric_completeness(self):
        body = "# 报告\n\n多数认可玩法。"
        raw = receipt(body, [("多数认可玩法。", {})])
        self.assertFalse(validate(body, raw)["items"])

    def test_quantifier_binding_and_unlisted_expression_are_preserved(self):
        for word in ("多数", "罕见", "很多"):
            with self.subTest(word=word):
                body = "# 报告\n\n" + word + "认可玩法。"
                raw = receipt(body, [(word + "认可玩法。", {})]); r = raw["items"][0]
                r.update(kind="quantity", quantity={"question_keys": ["1"], "mode": "subjective", "population": "all",
                    "predicate": "认可玩法", "reported_count": None, "reported_percent": None, "scope_text": word})
                start = body.index(word)
                r["quantifier_mentions"] = [{"mention_id": "scope", "span": {"start": start, "end": start+len(word), "offset_unit": "unicode_codepoints"},
                    "text": word, "kind": "scope", "quantity_item_id": "C1", "category_label": "A", "population_id": "all"}]
                checked = validate(body, raw)
                self.assertFalse(checked["item_errors"], str(checked["item_errors"]))
                mark = checked["items"][0]["quantifier_mentions"][0]
                self.assertEqual(mark.get("range_rule_state"), "registered" if word == "多数" else "rule_not_covered")
                r["quantifier_mentions"][0]["population_id"] = "different-population"
                self.assertFalse(validate(body, raw)["items"])

    def test_equal_values_cannot_bind_to_another_category_or_population(self):
        body = "# 报告\n\n选A的有20人，选B的有20人。"
        raw = receipt(body, PROBES[1]); row = raw["items"][0]["numeric_mentions"][0]
        row["quantity_item_id"] = "C2"
        checked = validate(body, raw)
        self.assertNotIn("C1", [r["item_id"] for r in checked["items"]])
        self.assertIn("C2", [r["item_id"] for r in checked["items"]])

    def test_chinese_and_fullwidth_claim_values_must_match_the_bound_declaration(self):
        for text, value, category, role, field in (("三人认可玩法。", 3, "respondent_count", "count", "reported_count"),
                ("３．５％玩家认可玩法。", 3.5, "respondent_percent", "percent", "reported_percent")):
            with self.subTest(text=text):
                body = "# 报告\n\n" + text; raw = receipt(body, [(text, {})]); r = raw["items"][0]
                r.update(kind="quantity", quantity={"question_keys": ["1"], "mode": "subjective", "population": "all",
                    "predicate": "认可玩法", field: value, "scope_text": "", "precision_digits": 1})
                r["numeric_mentions"][0].update(category=category, role=role, quantity_item_id="C1")
                self.assertFalse(validate(body, raw)["item_errors"])
                r["quantity"][field] = value + 1
                self.assertFalse(validate(body, raw)["items"])

    def test_metadata_count_is_bound_to_its_declared_metadata_field(self):
        from tests.test_report_audit_target_contracts import metadata_packet_fixture
        body = "# 报告\n\n总样本3人。"; raw = receipt(body, [("总样本3人。", {"category": "respondent_count", "label": "total_samples"})])
        r = raw["items"][0]; r.update(quantity={"basis": "statistics_metadata", "metadata_source_ref": registration.STATISTICS_METADATA_REF,
            "metadata_counts": [{"field": "total_samples", "reported_count": 3}]}, required_source_refs=[registration.STATISTICS_METADATA_REF])
        checked = validate(body, raw, metadata_packet_fixture())
        self.assertFalse(checked["item_errors"])
        self.assertTrue(checked["items"][0]["numeric_mentions"][0].get("position_key"))
        r["numeric_mentions"][0]["category_label"] = "valid_samples"
        self.assertFalse(validate(body, raw, metadata_packet_fixture())["items"])

    def test_duplicate_position_in_separate_items_rejects_both_classifications(self):
        body = "# 报告\n\n23人认可玩法。\n\n独立观点甲。"
        raw = receipt(body, [("23人认可玩法。", {"category": "respondent_count"}), ("独立观点甲。", {})])
        extra = deepcopy(raw["items"][0]); extra["item_id"] = "extra"
        extra["numeric_mentions"][0]["quantity_item_id"] = "extra"
        raw["items"].append(extra); raw["coverage"][1]["item_ids"].append("extra")
        checked = validate(body, raw)
        self.assertEqual([r["item_id"] for r in checked["items"]], ["C2"])

    async def test_corrected_quantity_alias_preserves_binding_and_lifetime_key(self):
        body = "# 报告\n\n23人认可玩法。\n\n独立观点甲。"
        good = receipt(body, [("23人认可玩法。", {"category": "respondent_count"}), ("独立观点甲。", {})])
        raw = deepcopy(good); raw["items"][0]["context_complete"] = False
        job, token, parent = self.create(body); first = await self.step(job, token, parent, raw)
        retained = deepcopy(next(i for i in first["items"].values() if i["item_id"] == "C2"))
        correction = deepcopy(good); correction["items"] = correction["items"][:1]
        correction["items"][0]["item_id"] = "renamed"
        correction["items"][0]["numeric_mentions"][0]["quantity_item_id"] = "renamed"
        correction["coverage"] = [correction["coverage"][1]]; correction["coverage"][0]["item_ids"] = ["renamed"]
        done = await self.step(job, token, parent, correction)
        fixed = next(i for i in done["items"].values() if i["item_id"] == "C1")
        self.assertEqual(fixed["numeric_mentions"][0]["quantity_item_id"], "C1")
        self.assertTrue(jobs.job_view(done)["registration_complete"])
        self.assertEqual(done["items"][retained["id"]], retained)
        self.assertTrue(any(p["total_attempts"] == 2 for p in done["registration_item_budgets"].values()))
        self.assertEqual(len(done["ledger"]), 2)

    def test_R_number_followed_by_people_still_requires_a_reason_and_B_review(self):
        body = "# 报告\n\n共 R002 人认可。"; raw = receipt(body, [("共 R002 人认可。", {})])
        r = numeric(body, "002", category="identity_number", role="identity")
        raw["items"][0]["numeric_mentions"] = [r]
        checked = validate(body, raw)
        self.assertFalse(checked["item_errors"])
        self.assertEqual((checked["items"][0]["numeric_mentions"][0].get("unit_hit") or {}).get("unit"), "人")
        r["non_respondent_reason"] = ""
        self.assertFalse(validate(body, raw)["items"])

    async def test_D1_missing_literal_keeps_three_attempts_after_real_process_reload(self):
        body = "# 报告\n\n23人认可玩法。\n\n独立观点甲。"
        raw = receipt(body, [("独立观点甲。", {})]); job, token, parent = self.create(body)
        first = await self.step(job, token, parent, raw)
        kept = deepcopy(first["items"])
        entry = next(p for p in first["registration_item_budgets"].values() if p["registration_type"] == "numeric" and p["text"] == "23")
        key = entry["key"]
        self.assertEqual(key, fingerprint({"body_hash": fingerprint(body), "start": body.index("23"), "end": body.index("23")+2,
            "registration_type": "numeric", "block_id": "F0002"}))
        omitted = {"items": [], "coverage": [raw["coverage"][1]], "context_requests": {}}
        second = await self.step(job, token, parent, omitted)
        self.assertEqual(second["registration_item_budgets"][key]["total_attempts"], 2)
        process = multiprocessing.get_context('spawn').Process(target=b3.restart_registration_step,
            args=(str(self.store.root), job["id"], token, parent, omitted))
        process.start(); process.join(30)
        self.assertEqual(process.exitcode, 0)
        third = self.store.read(job["id"])
        self.assertEqual(third["registration_item_budgets"][key]["total_attempts"], 3)
        self.assertEqual(third["items"], kept)
        fourth = await self.step(job, token, parent, omitted)
        self.assertEqual(len(fourth["ledger"]), 3)
        self.assertEqual(len(fourth["calls"]), 3)
        self.assertFalse(jobs.job_view(fourth)["registration_complete"])

    async def test_frozen_category_and_population_definitions_cannot_be_changed(self):
        body = "# 报告\n\n23人认可玩法。"; raw = receipt(body, [("23人认可玩法。", {"category": "respondent_count"})])
        job, token, parent = self.create(body); done = await self.step(job, token, parent, raw)
        key = next(iter(done["items"]))
        for field in ("category_label", "population_id"):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    jobs._mutate(self.store, job["id"], lambda current: current["items"][key].update({field: "changed"}), token=token)
                self.assertEqual(self.store.read(job["id"])["items"][key][field], done["items"][key][field])

    def test_cross_parent_quantity_names_require_explicit_platform_identity(self):
        body = "# 报告\n\n20人认可玩法。"; raw = receipt(body, [("20人认可玩法。", {"category": "respondent_count"})])
        target = validate(body, raw)["items"][0]; target["registration_batch_id"] = "other-parent"
        own = deepcopy(target); own.update(item_id="C2", id="self-item", quantity=None, kind="fact", registration_batch_id="own-parent")
        own["numeric_mentions"][0]["quantity_item_id"] = "C1"
        kw = {"classification_prerequisites": [target]} if "classification_prerequisites" in inspect.signature(packing.admit_item).parameters else {}
        with self.assertRaisesRegex(ValueError, "实际存在的数量条目"):
            packing.admit_item(own, body, validate_frozen(frozen()), "B", **kw, **options())
        own["numeric_mentions"][0]["quantity_item_id"] = target["id"]
        try:
            tasks, local = packing.admit_item(own, body, validate_frozen(frozen()), "B", **kw, **options())
        except ValueError as exc:
            self.fail("显式平台身份关联应能交付B：" + str(exc))
        self.assertTrue(any(t["snapshot"].get("classification_review") for t in tasks))

    async def test_delivery_proof_and_manifest_hash_guards_are_independently_protected(self):
        body = "# 报告\n\n独立观点甲。"
        job, token, parent = self.create(body)
        done = await self.step(job, token, parent, receipt(body, [("独立观点甲。", {})]))
        changed = deepcopy(done); changed["registration_manifest_hash"] = "0"*64
        with self.assertRaisesRegex(ValueError, "清单"):
            jobs._guard(changed)
        changed = deepcopy(done); changed["registrations"][parent]["accepted_deliveries"]["1"]["accepted_registration_hash"] = "0"*64
        with self.assertRaisesRegex(ValueError, "交付证明"):
            jobs._guard(changed)

    def test_original_span_restricts_repeated_sentence_candidate(self):
        body = "🎮同句。同句。"; start = body.rindex("同句。")
        block = registration.fragments(body)[0]
        rows = registration.candidate_positions({"original": "同句。", "fragment_ids": [block["id"]],
            "original_span": {"start": start, "end": start+3}}, body, [block], [block["id"]])
        self.assertEqual([(r["start"], r["end"]) for r in rows], [(start, start+3)])

    def test_accepted_id_and_position_guards_have_independent_failure_reasons(self):
        body = "# 报告\n\n独立观点甲。"; raw = receipt(body, [("独立观点甲。", {})])
        accepted = validate(body, raw)["items"]
        blocks = registration.fragments(body); loc = accepted[0]["locations"][0]; block = blocks[-1]
        pending = [registration.registration_position(body, block, loc["start"], loc["end"], "item")]
        for renamed, message in ((False, "已接收条目不在本轮纠正对象内"), (True, "换编号也不允许")):
            candidate = deepcopy(raw)
            if renamed:candidate["items"][0]["item_id"] = "renamed"
            packet = validate_frozen(frozen())
            checked = registration.validate_registration_items(candidate, body, [b["id"] for b in blocks], packet,
                delivered_refs=[u["ref"] for u in registration.registration_sources(packet)], accepted_items=accepted,
                correction_targets=pending, **options())
            self.assertFalse(checked["items"])
            self.assertIn(message, checked["readonly_rejections"][0]["reason"])

    def test_old_contract_keeps_unclassified_numeric_receipts_unchanged(self):
        body = "# 报告\n\n23人认可玩法。"
        raw = receipt(body, [("23人认可玩法。", {})]); raw["items"][0].pop("numeric_mentions")
        packet = validate_frozen(b3.frozen(PARENT))
        descriptor = target_rule_descriptor(b3.frozen(PARENT)["target_protocol_contract"])
        checked = registration.validate_registration_items(raw, body, [b["id"] for b in registration.fragments(body)], packet,
            delivered_refs=[u["ref"] for u in registration.registration_sources(packet)],
            target_protocol=schema.TARGET_PROTOCOL_V13, protocol_contract=descriptor)
        self.assertEqual(len(checked["items"]), 1)

    def test_legacy_optional_classification_metadata_does_not_activate_new_rules(self):
        body = "# 报告\n\n独立观点甲。"; raw = receipt(body, [("独立观点甲。", {})])
        raw["items"][0].update(classification_only=True, classification_sentence="旧可选字段")
        packet = validate_frozen(b3.frozen(PARENT)); owners = [b["id"] for b in registration.fragments(body)]
        old_options = {"target_protocol": schema.TARGET_PROTOCOL_V13,
            "protocol_contract": target_rule_descriptor(b3.frozen(PARENT)["target_protocol_contract"])}
        old = registration.validate_registration_items(raw, body, owners, packet,
            delivered_refs=[u["ref"] for u in registration.registration_sources(packet)], **old_options)["items"][0]
        old.update(frozen_at="synthetic-fixed-time", registration_batch_id=fingerprint(owners)[:24])
        reference = registration.frozen_registration_reference(old, body, owners)
        stripped = deepcopy(old)
        for field in ("numeric_mentions", "quantifier_mentions", "classification_only", "classification_sentence", "category_label", "population_id"):
            stripped.pop(field, None)
        self.assertEqual(reference, registration.frozen_registration_reference(stripped, body, owners))
        candidate = deepcopy(raw); candidate["items"][0]["item_id"] = "renamed"
        block = registration.fragments(body)[-1]
        pending = [registration.registration_position(body, block, block["start"], block["end"], "item")]
        checked = registration.validate_registration_items(candidate, body, owners, packet,
            delivered_refs=[u["ref"] for u in registration.registration_sources(packet)], accepted_items=[old],
            correction_targets=pending, **old_options)
        self.assertFalse(checked["items"])
        self.assertIn("换编号也不允许", checked["readonly_rejections"][0]["reason"])
        plain = deepcopy(stripped); plain.pop("frozen_at")
        tasks, _ = packing.admit_item(plain, body, packet, 'B', **old_options)
        task = next(t for t in tasks if t["snapshot"]["stage"] == "meaning")
        task['snapshot'].update(classification_only=True, classification_review=[{'mention_id':'future-field'}])
        task['snapshot_hash'] = fingerprint(task['snapshot'])
        row = {'task_id':task['id'],'task_snapshot_hash':task['snapshot_hash'],'execution_status':'completed',
            'verdict':'supported','risk':'none','reason':'旧规则仍须指定材料','precision':'meaning','source_refs':[],
            'classification_checks':[{'mention_id':'future-field','verdict':'correct','reason':'未来字段不能改变旧协议'}]}
        output, errors = results.bind_results({'results':[row]},[task])
        self.assertFalse(output)
        self.assertIn('指定材料', errors[task['id']])

    def test_scope_results_do_not_require_meaning_classification_receipts(self):
        body = "# 报告\n\n23人认可玩法。"; raw = receipt(body, [("23人认可玩法。", {"category": "respondent_count"})])
        checked = validate(body, raw)
        kw = {"classification_prerequisites": checked["items"]} if "classification_prerequisites" in inspect.signature(packing.admit_item).parameters else {}
        tasks, _ = packing.admit_item(checked['items'][0], body, validate_frozen(frozen()), 'B', **kw, **options())
        scope_tasks = [t for t in tasks if t['snapshot']['stage'] == 'scope']
        self.assertTrue(scope_tasks)
        task = scope_tasks[0]; snap = task['snapshot']
        row = {'task_id':task['id'],'task_snapshot_hash':task['snapshot_hash'],'precision':'rough',
            'execution_status':'completed','verdict':'uncertain','risk':'none','reason':'保留指定分片原答的真实歧义',
            'source_refs':snap['allowed_source_refs'],'interval':[0,len(snap['players'])],'comparison_intervals':[]}
        output, errors = results.bind_results({'results':[row]},[task])
        self.assertFalse(errors)
        self.assertNotIn('classification_checks', output[task['id']])


def probe_test(index, mode):
    def test(self):
        segments = deepcopy(PROBES[index]); body = "# 报告\n\n" + "，".join(t for t, kw in segments) + "。\n\n独立观点甲。"
        raw = receipt(body, segments + [("独立观点甲。", {})])
        row = next(r for i in raw["items"] for r in i["numeric_mentions"])
        if mode == "missing":
            next(i for i in raw["items"] if row in i["numeric_mentions"])["numeric_mentions"].remove(row)
        elif mode == "wrong_binding":
            row["quantity_item_id"] = "not-the-declared-quantity"
        elif mode == "misclassification":
            row.update(category="game_value" if row["category"] != "game_value" else "personal_report", quantity_item_id=None, role="value")
        checked = validate(body, raw)
        if mode in {"missing", "wrong_binding"}:
            self.assertTrue(checked["item_errors"], "new literal coverage/binding must reject this candidate")
            self.assertIn("独立观点甲。", [i["original"] for i in checked["items"]])
            return
        self.assertFalse(checked["item_errors"], str(checked["item_errors"]))
        if mode == "correct":
            records = [r for i in checked["items"] for r in i.get("numeric_mentions", []) if not r.get("automatic")]
            self.assertEqual(len(records), sum(len(i["numeric_mentions"]) for i in raw["items"]))
            self.assertTrue(all(r.get("position_key") for r in records))
        else:
            owner = next(i for i in checked["items"] if any(r["mention_id"] == row["mention_id"] for r in i.get("numeric_mentions", [])))
            kw = {"classification_prerequisites": checked["items"]} if "classification_prerequisites" in inspect.signature(packing.admit_item).parameters else {}
            try:
                tasks, local = packing.admit_item(owner, body, validate_frozen(frozen()), "B", **kw, **options())
            except ValueError as exc:
                self.fail("分类完整的数值应交B而非旧语义豁免门禁：" + str(exc))
            meaning_tasks = [t for t in tasks if t["snapshot"]["stage"] == "meaning"]
            self.assertTrue(meaning_tasks, "分类完整的数量条目必须有B分类复核任务")
            meaning = meaning_tasks[0]
            self.assertTrue(meaning["snapshot"].get("classification_review"))
            output, errors = bind(meaning, incorrect=row["mention_id"])
            self.assertFalse(errors)
            self.assertEqual(output[meaning["id"]]["verdict"], "issue")
            self.assertTrue(output[meaning["id"]]["classification_checks"])
    return test


for _index in range(len(PROBES)):
    for _mode in ("correct", "missing", "wrong_binding", "misclassification"):
        setattr(NumericTests, f"test_numeric_probe_{_index+1:02d}_{_mode}", probe_test(_index, _mode))


def write_browser_fixture(destination):
    """Extend the existing real-DOM page with new D1 presentation cases."""
    from pathlib import Path
    result = b3.write_browser_fixture(destination)
    page = Path(result["path"])
    source = page.read_text(encoding="utf-8")
    addition = r'''
        current={reportMd:'🎮很多认可玩法。',selectedVersion:1,reportAudit:{protocol:'postwrite-target-v1.3',
          protocol_contract:{version:'target-rules-v1.3.3'},body_hash:B4_HASH,status:'ended',registration_complete:true,items:[{
            id:'scope',original:'很多认可玩法。',importance:'core',state:'completed',results:[],
            locations:[{start:1,end:8,offset_unit:'unicode_codepoints'}],
            quantifier_mentions:[{text:'很多',range_rule_state:'rule_not_covered'}]}]}};
        PostwriteReview.renderTargetMarkdown(content,current.reportMd,text=>'<p>'+text+'</p>');
        renderPostwriteAudit(current);await new Promise(resolve=>setTimeout(resolve,25));
        model=PostwriteReview.build(current);
        check(document.querySelector('#report-postwrite-audit').textContent.includes('范围规则未覆盖'),'uncovered quantifier renders in real DOM');
        check(model.counts.high===0,'uncovered rule creates no high-risk verdict');
        await PostwriteReview.decorateTarget(content,model,()=>{});
        check(model.issues[0].canLocate&&PostwriteReview.locate(content,model.issues[0]),'new quantifier notice locates after emoji');
        check(content.textContent===current.reportMd,'new notice preserves full body');
        current.reportAudit.protocol_contract.version='target-rules-v1.3.2';
        renderPostwriteAudit(current);await new Promise(resolve=>setTimeout(resolve,25));
        check(!document.querySelector('#report-postwrite-audit').textContent.includes('范围规则未覆盖'),'old frozen contract ignores new quantifier field');
    '''
    marker = 'window.M1_DOM_RESULT={passed:true,checks};'
    if source.count(marker) != 1:
        raise ValueError('browser extension must target one reviewed completion point')
    addition = addition.replace('B4_HASH', json.dumps(fingerprint('🎮很多认可玩法。')))
    page.write_text(source.replace(marker, addition + marker), encoding='utf-8')
    return result
