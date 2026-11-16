"""M1/B3 business assertions use existing coordinator APIs, including on parent."""
import asyncio
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from app.core import config
from app.schemas.report_audit import TARGET_PROTOCOL_V13, AuditActionRequest
from app.services import report_audit_jobs as jobs
from app.services.report_audit_registration import fragments, REGISTRATION_CONTRACT
from app.services.report_postwrite_inputs import fingerprint, target_rule_contract
from app.storage.report_audit_jobs import JobStore
from tests.test_report_audit_target_contracts import frozen_fixture, capabilities


def frozen(version=None):
    result = frozen_fixture()
    labels = {p: {"source_row": int(p[1:]), "report_label": f"R{int(p[1:]):03d}"} for p in result["postwrite_packet"]["players"]}
    contract = target_rule_contract(version or "target-rules-v1.3.2")
    result.update(writer_target_protocol=TARGET_PROTOCOL_V13, writer_label_contract="player-report-labels-v1",
                  writer_player_labels=labels, writer_player_labels_fingerprint=fingerprint(labels),
                  target_protocol_contract=contract, target_protocol_contract_hash=fingerprint(contract))
    return result


def receipt(body):
    items, coverage = [], []
    for block in fragments(body):
        if block["text"].startswith("#"):
            coverage.append({"fragment_id": block["id"], "disposition": "no_claim", "item_ids": [], "reason": "标题"})
            continue
        local = "C" + str(len(items) + 1)
        items.append({"item_id": local, "original": block["text"], "fragment_ids": [block["id"]], "target": block["text"],
                      "kind": "fact", "importance": "core", "business_role": "合成核心观点", "supports_core_ids": [],
                      "original_citations": [{"raw_citation": "R2", "source_refs": ["q1/r2"]}],
                      "report_internal_links": [], "required_source_refs": ["q1/r2"], "required_checks": ["source", "meaning"],
                      "required_context_fragment_ids": [], "context_complete": True, "gaps": [], "quantity": None})
        coverage.append({"fragment_id": block["id"], "disposition": "registered", "item_ids": [local]})
    return {"registration_contract": REGISTRATION_CONTRACT, "items": items, "coverage": coverage, "context_requests": {}}


BODY = "# 合成报告\n\n" + "\n\n".join("R2认为合成观点" + c + "。" for c in "甲乙丙丁戊")


def restart_registration_step(root, identifier, token, parent, raw):
    """Spawn entry: reload code and JSON in a genuinely separate interpreter."""
    async def collect(messages, **options):
        event = options["on_attempt_event"]; call_id = uuid.uuid4().hex
        await event({"status": "started", "call_id": call_id, "protocol": "messages"})
        await event({"status": "completed", "call_id": call_id, "protocol": "messages", "finish_reason": "end_turn",
                     "usage_complete": True, "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}})
        return json.dumps(raw, ensure_ascii=False), options["models"][0]
    with patch.object(jobs, "_require_binding", lambda *a, **kw: None), patch.object(config, "FEISHU_LOGIN_REQUIRED", False), \
            patch.object(config, "REPORT_AUDIT_CAPABILITIES", capabilities()), patch.object(config, "REPORT_AUDIT_RETRY_SECONDS", 0):
        asyncio.run(jobs._registration_step(identifier, token, parent, store=JobStore(root), collect=collect, get_key=lambda _: "synthetic"))


class ItemAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for obj, name, value in ((jobs, "_require_binding", lambda *a, **kw: None),
                                 (config, "FEISHU_LOGIN_REQUIRED", False),
                                 (config, "REPORT_AUDIT_CAPABILITIES", capabilities()),
                                 (config, "REPORT_AUDIT_RETRY_SECONDS", 0), (config, "REPORT_AUDIT_MAX_ATTEMPTS", 3)):
            switch = patch.object(obj, name, value); switch.start(); self.addCleanup(switch.stop)
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.store = JobStore(Path(folder.name) / "jobs")
        self.sent = []

    def create(self, body=BODY, version=None, *, claim=True):
        result = jobs.create_job({"report_md": body, "input_snapshot": frozen(version), "version": 1},
            history_id="synthetic-m1", login=None, prompts={"registration": "C", "supplement": "A", "verifier": "B"},
            writer_state={"draft": body, "calls": []}, store=self.store)
        return result, jobs.claim_job(result["id"], store=self.store) if claim else None, next(iter(result["registrations"]))

    async def step(self, job, token, parent, raw):
        async def collect(messages, **options):
            self.assertEqual(options["max_http_attempts"], 1)
            self.sent.append(deepcopy(messages))
            event = options["on_attempt_event"]; call_id = uuid.uuid4().hex
            await event({"status": "started", "call_id": call_id, "protocol": "messages"})
            await event({"status": "completed", "call_id": call_id, "protocol": "messages", "finish_reason": "end_turn",
                         "usage_complete": True, "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}})
            return json.dumps(raw, ensure_ascii=False), options["models"][0]
        await jobs._registration_step(job["id"], token, parent, store=self.store, collect=collect, get_key=lambda _: "synthetic")
        return self.store.read(job["id"])

    async def test_REG_ITEM_01_five_rows_keep_three_and_correct_only_failed_two(self):
        job, token, parent = self.create(); raw = receipt(BODY)
        raw["items"][1].pop("target"); raw["items"][3]["importance"] = "invalid"
        first = await self.step(job, token, parent, raw)
        self.assertEqual({r["item_id"] for r in first["items"].values()}, {"C1", "C3", "C5"})
        retained = deepcopy(first["items"])
        deliveries = {key: jobs._accepted_item_delivery(first, item) for key, item in retained.items()}
        correction = receipt(BODY); correction["items"] = [correction["items"][1], correction["items"][3]]
        correction["coverage"] = [r for r in correction["coverage"] if set(r.get("item_ids", [])) & {"C2", "C4"}]
        done = await self.step(job, token, parent, correction)
        self.assertEqual(len(done["items"]), 5)
        self.assertTrue(all(done["items"][k] == v for k, v in retained.items()))
        self.assertEqual({key: jobs._accepted_item_delivery(done, done["items"][key]) for key in retained}, deliveries)
        self.assertTrue(jobs.job_view(done)["registration_complete"])
        from app.services.report_audit_registration import decode_registration_context
        payload = decode_registration_context(json.loads(self.sent[-1][1]["content"]))
        self.assertEqual({r["block_id"] for r in payload["correction_targets"]}, {"F0003", "F0005"})
        self.assertEqual(len(done["ledger"]), 2)
        self.assertEqual(len(done["calls"]), 2)

    async def test_accepted_rewrite_even_with_new_id_does_not_overwrite_or_revalidate(self):
        job, token, parent = self.create(); raw = receipt(BODY); raw["items"][1].pop("target")
        first = await self.step(job, token, parent, raw)
        original = deepcopy(first["items"])
        correction = receipt(BODY)
        bad = deepcopy(correction["items"][0]); bad.update(item_id="renamed", target="偷偷改写已接收项")
        correction["items"] = [correction["items"][1], bad]
        correction["coverage"] = [r for r in correction["coverage"] if "C2" in r.get("item_ids", [])]
        done = await self.step(job, token, parent, correction)
        self.assertTrue(all(done["items"][k] == v for k, v in original.items()))
        self.assertEqual(len(done["items"]), 5)
        self.assertTrue(done["calls"][-1].get("readonly_rejections"))

    async def test_REG_ITEM_02_missing_entire_numeric_row_keeps_key_and_quota_across_restart_and_rebatch(self):
        body = "# 合成报告\n\nR2认为合成观点甲。\n\n23人认可玩法。"
        job, token, parent = self.create(body); raw = receipt(body)
        raw["items"] = raw["items"][:1]; raw["coverage"][-1] = {"fragment_id": "F0003", "disposition": "no_claim", "item_ids": [], "reason": "故意漏登"}
        first = await self.step(job, token, parent, raw)
        self.assertEqual(len(first["items"]), 1)
        entries = [r for r in first.get("registration_item_budgets", {}).values() if r["registration_type"] == "numeric" and r["text"] == "23"]
        self.assertEqual(len(entries), 1, "platform must persist an omitted numeric anchor without any C item")
        key = entries[0]["key"]; self.assertEqual(entries[0]["total_attempts"], 1)
        self.assertEqual((entries[0]["block_id"], entries[0]["start"], entries[0]["end"]), ("F0003", body.index("23"), body.index("23") + 2))
        self.assertEqual(key, fingerprint({"body_hash": fingerprint(body), "start": body.index("23"), "end": body.index("23") + 2,
                                           "registration_type": "numeric", "block_id": "F0003"}))
        kept = deepcopy(first["items"])
        # Move the SAME fixed fragment into a different parent; no source/data
        # structure change, and never derive a correction key from its batch ID.
        owners = ["F0003"]; other = fingerprint(owners)[:24]
        def rebatch(current):
            current["registrations"][parent]["state"] = "completed"
            current["registrations"][other] = {**deepcopy(current["registrations"][parent]), "id": other, "owner_ids": owners,
                "state": "queued", "attempts": 0, "cycle_attempts": 0, "previous": None, "revisions": [], "accepted_deliveries": {}}
        self.store.mutate(job["id"], rebatch)
        omitted = {"items": [], "coverage": [raw["coverage"][-1]], "context_requests": {}}
        second = await self.step(job, token, other, omitted)
        self.assertEqual(second["registration_item_budgets"][key]["total_attempts"], 2)
        self.store = JobStore(self.store.root)  # Real JSON reload, no in-memory quota.
        self.store.mutate(job["id"], lambda row: row.update(cycle=row["cycle"] + 1))
        process = multiprocessing.get_context("spawn").Process(target=restart_registration_step,
            args=(str(self.store.root), job["id"], token, other, omitted))
        process.start(); process.join(30)
        self.assertEqual(process.exitcode, 0, "separate interpreter must retain the persisted correction quota")
        third = self.store.read(job["id"])
        self.assertEqual(third["registration_item_budgets"][key]["total_attempts"], 3)
        fourth = await self.step(job, token, other, omitted)
        self.assertEqual(len(self.sent), 2)  # Third dispatch happened in the child.
        self.assertEqual(len(fourth["calls"]), 3)
        self.assertEqual(len(fourth["ledger"]), 3)
        self.assertEqual(fourth["items"], kept)
        self.assertEqual(fourth["registration_item_budgets"][key]["total_attempts"], 3)
        self.assertFalse(jobs.job_view(fourth)["registration_complete"])
        self.assertTrue(all(a in {c["logical_id"] for c in fourth["calls"]} for a in fourth["registration_item_budgets"][key]["attempt_ids"]))

    async def test_changed_item_id_keeps_failed_position_attempts_and_success_attempt_is_counted(self):
        job, token, parent = self.create(); bad = receipt(BODY); bad["items"][1].pop("target")
        first = await self.step(job, token, parent, bad)
        gaps = [r for r in first.get("registration_item_budgets", {}).values() if r["registration_type"] == "item"]
        self.assertEqual(len(gaps), 1)
        key = gaps[0]["key"]
        correction = receipt(BODY); row = correction["items"][1]; row["item_id"] = "different-C-id"
        correction["items"] = [row]; correction["coverage"] = [{"fragment_id": "F0003", "disposition": "registered", "item_ids": [row["item_id"]]}]
        done = await self.step(job, token, parent, correction)
        self.assertEqual(done["registration_item_budgets"][key]["total_attempts"], 2)
        self.assertEqual(done["registration_item_budgets"][key]["state"], "resolved")
        self.assertEqual(len(done["ledger"]), 2)

    async def test_S2_ambiguous_row_keeps_other_item_then_accepts_explicit_location(self):
        body = "# 🎮合成报告\n\nR2认为重复。随后再次记录：R2认为重复。\n\nR2认为另一个观点。"
        job, token, parent = self.create(body); raw = receipt(body)
        raw["items"][0]["original"] = "R2认为重复。"
        first = await self.step(job, token, parent, raw)
        self.assertEqual({r["item_id"] for r in first["items"].values()}, {"C2"})
        correction = deepcopy(raw); correction["items"] = correction["items"][:1]
        at = body.rfind("R2认为重复。")
        correction["items"][0]["original_span"] = {"start": at, "end": at + len("R2认为重复。"), "offset_unit": "unicode_codepoints"}
        correction["coverage"] = [r for r in raw["coverage"] if r["fragment_id"] == "F0002"]
        second = await self.step(job, token, parent, correction)
        self.assertEqual(len(second["items"]), 2)
        self.assertEqual(next(r for r in second["items"].values() if r["item_id"] == "C1")["locations"][0]["start"], at)
        self.assertTrue(jobs.job_view(second)["registration_gaps"])  # first occurrence still lacks registration

    async def test_manifest_saved_before_dispatch_and_cannot_be_changed(self):
        job, token, parent = self.create()
        self.assertIsInstance(job.get("registration_manifest"), dict)
        self.assertEqual(job["registration_manifest"]["blocks"], fragments(BODY))
        with self.assertRaises(ValueError):
            jobs._mutate(self.store, job["id"], lambda row: row["registration_manifest"]["blocks"][1].update(id="OTHER"), token=token)

    async def test_original_v131_still_rejects_whole_batch_and_has_no_item_registry(self):
        job, token, parent = self.create(version="target-rules-v1.3.1"); raw = receipt(BODY); raw["items"][1].pop("target")
        result = await self.step(job, token, parent, raw)
        self.assertEqual(result["items"], {})
        self.assertNotIn("registration_item_budgets", result)
        self.assertEqual(next(iter(result["attempt_budgets"].values()))["total_attempts"], 1)

    async def test_no_progress_stops_automatic_retry_without_resetting_lifetime_budget(self):
        job, token, parent = self.create(); raw = receipt(BODY); raw["items"][1].pop("target")
        await self.step(job, token, parent, raw)
        raw["items"] = [raw["items"][1]]; raw["coverage"] = [r for r in raw["coverage"] if r["fragment_id"] == "F0003"]
        second = await self.step(job, token, parent, raw)
        self.assertEqual(second["registrations"][parent]["state"], "interrupted")
        self.assertTrue(all(r["total_attempts"] == 2 for r in second["registration_item_budgets"].values() if r["state"] == "pending"))

    async def test_bad_global_material_request_does_not_discard_independently_valid_rows(self):
        job, token, parent = self.create(); raw = receipt(BODY)
        raw["context_requests"] = {"source_refs": ["outside-frozen-material"]}
        first = await self.step(job, token, parent, raw)
        self.assertEqual(len(first["items"]), 5)
        self.assertTrue(jobs.job_view(first)["registration_gaps"])
        self.assertFalse(first["registrations"][parent]["requested"].get("source_refs"))

    async def test_saved_lifetime_attempts_cannot_be_deleted_on_continue(self):
        job, token, parent = self.create(); raw = receipt(BODY); raw["items"][1].pop("target")
        first = await self.step(job, token, parent, raw)
        self.assertTrue(first.get("registration_item_budgets"))
        with self.assertRaises(ValueError):
            jobs._mutate(self.store, job["id"], lambda row: row.update(registration_item_budgets={}), token=token)
        self.assertEqual(self.store.read(job["id"])["registration_item_budgets"], first["registration_item_budgets"])

    async def test_local_C_ids_may_repeat_in_independent_parents_without_overwriting(self):
        cap = json.loads(capabilities()); cap["registration"]["max_owner_fragments"] = 1
        with patch.object(config, "REPORT_AUDIT_CAPABILITIES", json.dumps(cap)):
            body = "# 合成报告\n\nR2认为合成观点甲。\n\nR2认为合成观点乙。"
            job, token, _ = self.create(body)
            for parent_id, parent in job["registrations"].items():
                raw = receipt(body)
                raw["items"] = [r for r in raw["items"] if set(r["fragment_ids"]).intersection(parent["owner_ids"])]
                raw["coverage"] = [r for r in raw["coverage"] if r["fragment_id"] in parent["owner_ids"]]
                for row in raw["items"]: row["item_id"] = "C1"
                for row in raw["coverage"]:
                    if row["disposition"] == "registered": row["item_ids"] = ["C1"]
                done = await self.step(job, token, parent_id, raw)
            self.assertEqual(len(done["items"]), 2)
            self.assertEqual({r["item_id"] for r in done["items"].values()}, {"C1"})
            self.assertTrue(jobs.job_view(done)["registration_complete"])

    async def test_new_C_default_is_versioned_and_does_not_replace_custom_or_legacy_catalog(self):
        from app.storage import prompts
        key = "audit_target_registration_v132_system"
        self.assertIn(key, prompts.VERSIONED_POSTWRITE_PROMPTS)
        self.assertNotIn(key, prompts.DEFAULT_PROMPTS)
        with patch.object(prompts, "_load_prompts", return_value={}):
            self.assertEqual(prompts._get_prompt_text(key), config.DEFAULT_AUDIT_TARGET_REGISTRATION_V132)
        stored = {key: {"current": "合成用户自定义"}, "audit_target_registration_system": {"current": "旧C自定义"}}
        with patch.object(prompts, "_load_prompts", return_value=stored):
            self.assertEqual(prompts._get_prompt_text(key), "合成用户自定义")
            self.assertEqual(prompts._get_prompt_text("audit_target_registration_system"), "旧C自定义")
        self.assertEqual(stored[key]["current"], "合成用户自定义")

    async def test_independent_delivery_proof_keeps_A_disclosure_and_only_reopens_its_C_item(self):
        job, token, parent = self.create(); raw = receipt(BODY)
        raw["items"][0]["gaps"] = [{"gap_id": "source", "kind": "core_source_unclear", "detail": "材料已读但实际用据尚未明确"}]
        raw["items"][1].pop("target")
        first = await self.step(job, token, parent, raw)
        self.assertEqual(len(first["items"]), 4)
        supplement_id, = first["supplements"]
        self.assertEqual(first["supplements"][supplement_id]["dispatch_gate"], "ready")
        correction = receipt(BODY); correction["items"] = [correction["items"][1]]
        correction["coverage"] = [r for r in correction["coverage"] if r["fragment_id"] == "F0003"]
        second = await self.step(job, token, parent, correction)
        core = next(r for r in second["items"].values() if r["item_id"] == "C1")
        self.assertEqual(core["registration_delivery_revision"], 1)
        self.assertTrue(jobs._supplement_gate(second, supplement_id))
        async def disclose(messages, **options):
            payload = json.loads(messages[1]["content"]); call_id = uuid.uuid4().hex; event = options["on_attempt_event"]
            await event({"status": "started", "call_id": call_id, "protocol": "messages"})
            await event({"status": "completed", "call_id": call_id, "protocol": "messages", "finish_reason": "end_turn",
                         "usage_complete": True, "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}})
            return json.dumps({"supplement_id": payload["supplement_id"], "known_scope": payload["known_scope"],
                "disclosure_status": "provided", "source_refs": ["q2/r2"], "relationship": "合成事后用据说明"}), options["models"][0]
        await jobs._supplement_step(job["id"], token, supplement_id, store=self.store, collect=disclose, get_key=lambda _: "synthetic")
        disclosed = self.store.read(job["id"])
        pending = jobs.job_view(disclosed)["registration_gaps"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["block_id"], "F0002")
        self.assertEqual(pending[0]["total_attempts"], 1)
        followup = receipt(BODY); followup["items"] = followup["items"][:1]
        followup["items"][0]["item_id"] = "renamed-after-disclosure"
        followup["items"][0]["required_source_refs"] = ["q1/r2", "q2/r2"]
        followup["coverage"] = [r for r in followup["coverage"] if r["fragment_id"] == "F0002"]
        followup["coverage"][0]["item_ids"] = ["renamed-after-disclosure"]
        done = await self.step(job, token, parent, followup)
        self.assertEqual(jobs.job_view(done)["registration_gaps"], [])
        current = next(r for r in done["items"].values() if r["item_id"] == "C1")
        self.assertTrue(current.get("frozen_at"))
        self.assertTrue(current["a_supplements"])
        self.assertEqual(len(done["items"]), 5)
        self.assertEqual(done["registration_item_budgets"][pending[0]["key"]]["total_attempts"], 2)

    async def test_same_block_coverage_keeps_accepted_siblings_across_correction_subsets(self):
        body = "# 合成报告\n\nR2认为合成观点甲。R2认为合成观点乙。"
        job, token, parent = self.create(body); base = receipt(body); one = base["items"][0]
        one["original"] = one["target"] = "R2认为合成观点甲。"
        two = deepcopy(one); two.update(item_id="C2", original="R2认为合成观点乙。", target="R2认为合成观点乙。")
        base["items"] = [one, two]; base["coverage"][-1]["item_ids"] = ["C1", "C2"]
        bad = deepcopy(base); bad["items"][1].pop("target")
        first = await self.step(job, token, parent, bad)
        self.assertEqual(len(first["items"]), 1)
        self.assertEqual(first["coverage"]["F0002"]["item_ids"], ["C1"])
        base["items"] = [two]; base["coverage"] = [base["coverage"][-1]]; base["coverage"][0]["item_ids"] = ["C2"]
        done = await self.step(job, token, parent, base)
        self.assertEqual(done["coverage"]["F0002"]["item_ids"], ["C1", "C2"])
        self.assertTrue(jobs.job_view(done)["registration_complete"])

    async def test_coordinator_completes_partial_C_and_B_without_repeating_finished_work(self):
        job, _, parent = self.create(claim=False); calls = []; c_payloads = []; c_calls = 0
        async def collect(messages, **options):
            nonlocal c_calls
            from app.services.report_audit_registration import decode_registration_context
            payload = decode_registration_context(json.loads(messages[1]["content"]))
            event = options["on_attempt_event"]; call_id = uuid.uuid4().hex
            await event({"status": "started", "call_id": call_id, "protocol": "messages"})
            if "owner_fragments" in payload:
                c_calls += 1; calls.append("C"); c_payloads.append(payload); value = receipt(BODY)
                if c_calls == 1: value["items"][1].pop("target")
                else:
                    value["items"] = [value["items"][1]]
                    value["coverage"] = [r for r in value["coverage"] if r["fragment_id"] == "F0003"]
            else:
                calls.append("B")
                value = {"results": [{"task_id": task["task_id"], "task_snapshot_hash": task["task_snapshot_hash"],
                    "execution_status": "completed", "verdict": "supported", "risk": "none", "reason": "合成材料支持",
                    "source_refs": task["allowed_source_refs"], "precision": task["precision"], "citation_issues": []}
                    for task in payload["tasks"]]}
            await event({"status": "completed", "call_id": call_id, "protocol": "messages", "finish_reason": "end_turn",
                         "usage_complete": True, "usage": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}})
            return json.dumps(value, ensure_ascii=False), options["models"][0]
        await jobs.run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic")
        done = self.store.read(job["id"])
        self.assertEqual(done["state"], "ended")
        self.assertEqual(c_calls, 2)
        self.assertEqual({r["block_id"] for r in c_payloads[1].get("correction_targets", [])}, {"F0003"})
        self.assertEqual(jobs.job_view(done)["tiers"]["core"]["completed"], 5)
        self.assertEqual(len(done["ledger"]), len(calls))
        before = deepcopy(done["calls"])
        await jobs.run_job(job["id"], store=self.store, collect=collect, get_key=lambda _: "synthetic")
        self.assertEqual(self.store.read(job["id"])["calls"], before)


def write_browser_fixture(destination):
    """Real DOM with synthetic plaintext lexer; no CDN, app server or data."""
    import re
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard = ensure_offline_environment(); destination = Path(destination).resolve()
    if not destination.is_relative_to(guard.root): raise ValueError("browser fixture must be isolated")
    destination.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[1]
    review_source = (repo / "static/js/features/report-postwrite-review.js").read_text(encoding="utf-8")
    report_source = (repo / "static/js/features/report.js").read_text(encoding="utf-8")
    render = re.search(r'^function renderPostwriteAudit\(.*?^}', report_source, re.M | re.S)
    if not render: raise ValueError("actual report render function missing")
    body = "🎮23人认可玩法。"
    script = r'''(async()=>{
      const checks=[], check=(value,name)=>{if(!value)throw Error(name);checks.push(name)};
      const body=BODY, content=document.querySelector('#report-content');
      const state={viewMode:'history'}, activeVersionNumber=()=>1, activeReportCtx=()=>current;
      const $=id=>document.getElementById(id), observeTargetAudit=()=>{}, setPostwriteReviewOpen=()=>{}, reportInteractionBusy=()=>false;
      const targetAuditAction=()=>{}, runStats=()=>{}, showToast=()=>{};
      const decorateTargetAudit=(ctx,model,done)=>PostwriteReview.decorateTarget(content,model,()=>{}).then(done);
      window.marked={lexer:text=>[{type:'paragraph',raw:text,text,tokens:[{type:'text',raw:text,text}]}]};
      let current={id:'synthetic',reportMd:body,selectedVersion:1,reportAudit:{protocol:'postwrite-target-v1.3',
        body_hash:BODY_HASH,version:1,job_id:'synthetic',revision:1,status:'interrupted',registration_complete:false,items:[],
        registration_gaps:[{key:'fixed-key',start:1,end:3,offset_unit:'unicode_codepoints',text:'23',registration_type:'numeric',block_id:'F0001',reason:'数字完全漏登记',total_attempts:3}]}};
      RENDER
      try {
        PostwriteReview.renderTargetMarkdown(content,body,text=>'<p>'+text+'</p>');
        renderPostwriteAudit(current); await new Promise(resolve=>setTimeout(resolve,25));
        let model=PostwriteReview.build(current); await PostwriteReview.decorateTarget(content,model,()=>{});
        check(document.querySelector('#report-postwrite-audit').textContent.includes('数字完全漏登记'),'missing row renders in real DOM');
        check(document.querySelector('#report-audit-live-status').textContent.includes('1处登记缺口'),'actual report banner shows gap count');
        check(model.issues[0].risk==='uncertain'&&model.counts.high===0,'gap is not a high risk verdict');
        check(model.issues[0].canLocate&&PostwriteReview.locate(content,model.issues[0]),'unicode gap locates after emoji');
        check(content.textContent===body,'locating preserves body text');
        current.reportAudit={...current.reportAudit,protocol:'postwrite-target-v1.2'};
        renderPostwriteAudit(current); await new Promise(resolve=>setTimeout(resolve,25));
        check(!document.querySelector('#report-audit-live-status').textContent.includes('登记缺口'),'legacy banner unchanged');
        check(PostwriteReview.build(current).issues.length===0,'legacy ignores new gap field');
        current.reportAudit={...current.reportAudit,protocol:'postwrite-target-v1.3',registration_gaps:[]};
        renderPostwriteAudit(current); await new Promise(resolve=>setTimeout(resolve,25));
        check(!document.querySelector('#report-postwrite-audit').textContent.includes('数字完全漏登记'),'resolved gap disappears');
        window.M1_DOM_RESULT={passed:true,checks};
      } catch(error){window.M1_DOM_RESULT={passed:false,checks,error:String(error)}}
      document.querySelector('#status').textContent=JSON.stringify(window.M1_DOM_RESULT);
    })();'''
    script = script.replace("BODY_HASH", json.dumps(fingerprint(body))).replace("BODY", json.dumps(body, ensure_ascii=False)).replace("RENDER", render.group())
    html = '<!doctype html><meta charset="utf-8"><title>M1逐条登记合成验收</title><h1>M1逐条登记</h1><pre id="status">运行中</pre><div id="report-audit-live-status"></div><section id="report-content"></section><section id="report-postwrite-audit"></section>'
    for code in (review_source, script): html += '<script>' + code.replace('</script', '<\\/script') + '</script>'
    (destination / "index.html").write_text(html, encoding="utf-8")
    (destination / "fixture-source-sha256.json").write_text(json.dumps({"review": fingerprint(review_source), "report": fingerprint(report_source)}, indent=2), encoding="utf-8")
    return {"path": str(destination / "index.html"), "real_model_calls": 0, "lexer": "synthetic plaintext"}
