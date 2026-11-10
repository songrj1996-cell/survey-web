"""Prepare isolated evidence or serve a synthetic UI. No live calls are authorized.

Real sample answers, route calibration and call plan must be reviewed before a
later explicit live acceptance. This launcher cannot silently enable live mode.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import sys


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def configure(output, repo, env_file=None):
    output = output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError("验收输出目录须为空，避免覆盖已有证据")
    output.mkdir(parents=True, exist_ok=True)
    if env_file:
        from dotenv import load_dotenv
        load_dotenv(env_file)
    values = {"DATA_DIR": str(output / "data"), "TEMP": str(output / "tmp"), "TMP": str(output / "tmp"),
              "PYTHONPYCACHEPREFIX": str(output / "pycache"), "FEISHU_LOGIN_REQUIRED": "false",
              "FEISHU_WIKI_AUTO_UPDATE_ENABLED": "false", "GOOGLE_FORMS_QUALITATIVE_ENABLED": "false",
              "INTERVIEW_V2_DATA_DIR": str(output / "data" / "interview_v2"),
              "RESEARCH_ASSET_STORAGE_DIR": str(output / "data" / "research_assets")}
    os.environ.update(values)
    for directory in (output / "data", output / "tmp", output / "pycache", output / "screenshots", output / "downloads"):
        directory.mkdir(parents=True, exist_ok=True)
    sys.pycache_prefix = values["PYTHONPYCACHEPREFIX"]
    sys.path.insert(0, str(repo))
    # Sessions have an existing relative data path. The working directory is
    # deliberately isolated as well as DATA_DIR, including before app import.
    os.chdir(output)
    write_json(output / "isolation.json", {"paths": values, "cwd": str(output), "live_model_calls_allowed": False})


def redact(value, changes):
    if isinstance(value, dict):
        return {key: redact(child, changes) for key, child in value.items()
                if key not in {"owner_key", "owner_email", "owner_open_id", "owner_login", "email", "open_id", "ids"}}
    if isinstance(value, list):
        return [redact(child, changes) for child in value]
    if isinstance(value, str):
        result, count = re.subn(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[邮箱已脱敏]", value)
        changes["email"] += count
        result, count = re.subn(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)", "[电话已脱敏]", result)
        changes["phone"] += count
        return result
    return value


def prepare_history(history_file, output, prompts_file=None):
    entries = json.loads(history_file.read_text(encoding="utf-8"))
    samples, seen = [], set()
    for entry in entries:
        versions = entry.get("report_versions") or [entry]
        for version in sorted(versions, key=lambda row: row.get("version", 1), reverse=True):
            frozen = version.get("input_snapshot") or {}
            packet = frozen.get("postwrite_packet")
            body = version.get("report_md")
            if version.get("report_mode") != "insight" or frozen.get("report_engine") != "postwrite-v1" or not packet or not body:
                continue
            identity = (digest(body), digest(packet))
            if identity in seen:
                continue
            seen.add(identity)
            identifier = "S" + str(len(samples) + 1).zfill(3)
            changes = {"email": 0, "phone": 0}
            clean_body, clean_packet = redact(body, changes), redact(packet, changes)
            sample = {"id": identifier, "report_md": clean_body,
                      "frozen": {"report_engine": "postwrite-v1", "postwrite_packet": clean_packet, "packet_fingerprint": digest(clean_packet)},
                      "source_body_hash": identity[0], "source_packet_hash": identity[1],
                      "body_hash": digest(clean_body), "redaction_changes": changes,
                      "privacy_review_status": "pending", "human_registration_answer_status": "pending",
                      "representative_tags": [], "model_results_viewed": False}
            write_json(output / "samples" / (identifier + ".json"), sample)
            samples.append({"id": identifier, "body_hash": sample["body_hash"], "packet_hash": digest(clean_packet),
                            "body_chars": len(clean_body), "source_units": len(clean_packet["source_units"])})
    writer = None
    if prompts_file:
        prompts = json.loads(prompts_file.read_text(encoding="utf-8"))
        value = prompts.get("postwrite_writer_system") or {}
        writer = {"current": value.get("current"), "version": value.get("version"), "hash": digest(value.get("current"))}
        write_json(output / "writer-baseline.json", writer)
    manifest = {"protocol": "postwrite-target-v1.2", "samples": samples, "complete_report_requirement": 5,
                "additional_reports_needed": max(0, 5 - len(samples)), "explicit_controls_requirement": {"wrong": 20, "correct": 20},
                "ambiguous_and_fault_cases_separate": True, "human_answers_locked": False, "holdout_ids": [],
                "privacy_reviewed": False, "live_authorized": False, "writer_prompt_hash": (writer or {}).get("hash"),
                "status": "preparation_only_not_acceptance"}
    write_json(output / "sample-manifest.json", manifest)
    return manifest


def prepare_writer_requests(plan_file, baseline_file, output):
    """Freeze reviewable A requests offline. This function has no live executor.

    Use exactly the existing writer's message builder and effective configuration;
    never substitute a smaller input, generated report, C prompt or new protocol.
    A later paid run still requires explicit authorization and this plan's hashes.
    """
    from app.core import config
    from app.integrations.llm_client import _protocol_order
    from app.services.report_postwrite_inputs import validate_frozen
    from app.services.report_postwrite_pipeline import BoundedCaller, messages

    plan_file, baseline_file = plan_file.resolve(), baseline_file.resolve()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    baseline = json.loads(baseline_file.read_text(encoding="utf-8"))
    expected = plan.get("baseline") or {}
    policy = baseline.get("current")
    if (not isinstance(policy, str) or not policy.strip()
            or digest(policy) != baseline.get("hash")
            or digest(policy) != expected.get("stored_prompt_hash")):
        raise ValueError("已冻结写作提示词指纹不符，不能准备请求")
    if not policy.endswith(config.POSTWRITE_OPENING_REQUIREMENTS):
        policy += "\n\n" + config.POSTWRITE_OPENING_REQUIREMENTS
    if (digest(policy) != expected.get("writer_prompt_hash")
            or digest(config.POSTWRITE_OPENING_REQUIREMENTS) != expected.get("opening_requirements_hash")):
        raise ValueError("现有写作要求已变化，需重新核对审批稿")
    # Merely constructing the caller never invokes its collector. Do not call
    # write_target_body here: even a mocked response could look like a real body.
    caller = BoundedCaller(max_calls=0, max_tokens=0, max_seconds=0)
    parameters = {"model": caller.model, "reasoning": caller.reasoning,
                  "max_output_tokens": caller.writer_output_tokens, "max_http_attempts": 1}
    if any(parameters[key] != expected.get(key) for key in parameters):
        raise ValueError("当前A模型、推理、上限或尝试次数与审批稿不一致")
    inputs = plan.get("inputs")
    if (not isinstance(inputs, list) or not 1 <= len(inputs) <= 3
            or plan.get("maximum_upstream_writer_requests") != len(inputs)
            or plan.get("c_a_supplement_b_calls_in_this_phase") != 0):
        raise ValueError("写作预备阶段须有1至3份明确输入，不含C/A补充/B")
    requests, seen = [], set()
    for row in inputs:
        sample_id = row.get("sample")
        if not isinstance(sample_id, str) or not re.fullmatch(r"S\d{3}", sample_id) or sample_id in seen:
            raise ValueError("样本编号无效或重复")
        seen.add(sample_id)
        relative = row.get("file")
        if not isinstance(relative, str) or not relative:
            raise ValueError("缺少冻结输入路径")
        source = (plan_file.parent / relative).resolve()
        if not source.is_relative_to(plan_file.parent):
            raise ValueError("冻结输入必须位于已审查计划目录内")
        value = json.loads(source.read_text(encoding="utf-8"))
        if value.get("id") != sample_id or value.get("model_calls") != 0 or row.get("status") != "not_started":
            raise ValueError("只准备尚未执行的指定样本，已有调用不得重新准备成首次请求")
        packet = validate_frozen(value["frozen"])
        if digest(packet) != row.get("packet_hash"):
            raise ValueError("冻结材料指纹变化，不能以新材料替换已审查输入")
        instruction = value.get("instruction", "")
        if not isinstance(instruction, str):
            raise ValueError("写作补充要求格式无效")
        request = messages(policy, {**packet, "instruction": instruction}, "")
        record = {"sample": sample_id, "packet_hash": digest(packet),
                  "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                  "writer_request_hash": digest(request), "messages": request,
                  "parameters": parameters,
                  "initial_protocol": _protocol_order(caller.model)[0],
                  "call_timeout_seconds": caller.call_seconds,
                  "gateway_fingerprint": hashlib.sha256(config.LLM_API_BASE.encode()).hexdigest(),
                  "message_utf8_bytes": len(json.dumps(request, ensure_ascii=False).encode()),
                  "live_authorized": False, "generation_requests": 0,
                  "result": "not_started", "actual_usage": None, "elapsed_seconds": None}
        requests.append(record)
    # Validate the whole set before writing any prospective request. The output
    # directory is isolated and new; it is never a business history/checkpoint.
    summaries = []
    for request in requests:
        relative = f"writer-requests/{request['sample']}.json"
        write_json(output / relative, request)
        summaries.append({key: value for key, value in request.items() if key != "messages"} | {"request_file": relative})
    manifest = {"status": "offline_prepared_not_authorization_not_acceptance", "live_authorized": False,
                "generation_requests": 0, "plan_sha256": hashlib.sha256(plan_file.read_bytes()).hexdigest(),
                "writer_prompt_hash": digest(policy), "requests": summaries,
                "maximum_upstream_writer_requests": len(requests), "c_a_supplement_b_calls": 0,
                "capacity_confirmed": False,
                "limitations": ["字节数不是实际tokens或容量证明", "没有正文、真实usage或生成耗时", "不具备付费执行入口"]}
    write_json(output / "writer-request-manifest.json", manifest)
    return manifest


def synthetic_demo(output):
    from app.core import config
    from app.services.report_audit_jobs import create_job, job_view
    from app.services.report_audit_registration import fragments
    from app.services.report_versions import append_report_version, update_report_version, sync_active_report_version
    from app.storage.report_audit_jobs import JobStore
    body = ("# 目标模式合成演示\n\n## 核心结论\n\nR2玩家不喜欢**玩法**，也不愿继续参与。\n\n"
            "## 体验分析\n\nR2玩家不喜欢**玩法**，也不愿继续参与。\n\n"
            "| 玩家 | 反馈 |\n| --- | --- |\n| R3 | 奖励足够，绝不继续。 |\n\n"
            "以下为不可信标签示例：<script>window.auditUnsafeExecuted=true</script>正文保持可读。"
            '<a href="javascript:alert(1)" onclick="window.auditUnsafeExecuted=true">不可信链接</a>')
    packet = {"questions": [{"key": "1", "title": "玩法评价", "type": "open_text", "selected": True}],
              "players": ["P00002", "P00003"], "statistics": {}, "statistics_markdown": "", "research_task": {},
              "source_units": [{"ref": "q1/r2", "player": "P00002", "source_row": 2, "question_key": "1", "original": "我喜欢玩法，也愿意继续参与。", "question": {"original": "玩法评价"}},
                               {"ref": "q1/r3", "player": "P00003", "source_row": 3, "question_key": "1", "original": "奖励不足，但我仍愿继续。", "question": {"original": "玩法评价"}}]}
    frozen = {"report_engine": "postwrite-v1", "postwrite_packet": packet, "packet_fingerprint": digest(packet)}
    entry = {"id": "a" * 32, "title": "目标模式合成演示", "mode": "standard", "owner_key": "local:anonymous", "filename": "合成演示"}
    version = append_report_version(entry, {"report_md": body, "report_mode": "insight", "input_snapshot": frozen,
        "report_audit": {"protocol": "postwrite-target-v1.2"}, "qa_messages": []})
    store = JobStore()
    job = create_job(version, history_id=entry["id"], login=None, prompts={"registration": "合成", "supplement": "合成", "verifier": "合成"},
                     writer_state={"draft": body, "calls": []}, store=store)
    def seed(record):
        record.update(state="ended", reason="此页仅验证前端合成场景，未调用真实模型")
        for block in fragments(body):
            record["coverage"][block["id"]] = {"fragment_id": block["id"], "disposition": "no_claim", "reason": "合成展示"}
        for parent in record["registrations"].values():
            parent["state"] = "completed"
        for block in fragments(body):
            if "R2玩家" not in block["text"]:
                continue
            for suffix in ("原意", "意愿"):
                key = block["id"] + suffix
                record["items"][key] = {"id": key, "original": block["text"], "target": suffix, "importance": "core", "business_role": "合成保护用例",
                    "state": "completed", "frozen_at": "synthetic", "frozen_task_ids": [],
                    "locations": [{"start": block["start"], "end": block["end"]}], "source_records": [{"provenance": "original_citation", "source_refs": ["q1/r2"]}],
                    "local_results": [{"kind": "quantity", "result": {"issues": ["合成：" + suffix + "与原回答相反"]}}]}
        for key, original, reason in (("overlap", "不喜欢**玩法**", "合成：重叠范围问题"),
                                      ("table", "奖励足够，绝不继续。", "合成：表格内原句问题")):
            start = body.index(original)
            record["items"][key] = {"id": key, "original": original, "target": reason, "importance": "core",
                "business_role": "合成定位边界", "state": "completed", "frozen_at": "synthetic", "frozen_task_ids": [],
                "locations": [{"start": start, "end": start + len(original)}], "source_records": [],
                "local_results": [{"kind": "quantity", "result": {"issues": [reason]}}]}
    record, _ = store.mutate(job["id"], seed)
    update_report_version(entry, version["version"], report_audit=job_view(record))
    clean_body = "# 第二版合成报告\n\nR2玩家喜欢**玩法**，愿继续参与。\n\n此版本没有合成问题。"
    clean_version = append_report_version(entry, {"report_md": clean_body, "report_mode": "insight", "input_snapshot": frozen,
        "report_audit": {"protocol": "postwrite-target-v1.2"}, "qa_messages": []})
    clean_job = create_job(clean_version, history_id=entry["id"], login=None,
        prompts={"registration": "合成", "supplement": "合成", "verifier": "合成"}, writer_state={"draft": clean_body}, store=store)
    def clean_seed(row):
        row.update(state="ended", reason="此版本用于验证无旧标记泄漏；不是语义验收结果")
        for block in fragments(clean_body):
            row["coverage"][block["id"]] = {"fragment_id": block["id"], "disposition": "no_claim", "reason": "合成展示"}
        for parent in row["registrations"].values():
            parent["state"] = "completed"
    clean_record, _ = store.mutate(clean_job["id"], clean_seed)
    update_report_version(entry, clean_version["version"], report_audit=job_view(clean_record))
    entry["active_report_version"] = 1
    sync_active_report_version(entry)
    write_json(output / "data" / "history.json", [entry])
    write_json(output / "demo.json", {"history_id": entry["id"], "job_id": job["id"], "synthetic": True, "model_calls": 0,
                                      "versions": [1, 2], "body_hashes": [digest(body), digest(clean_body)]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--history-file", type=Path)
    parser.add_argument("--prompts-file", type=Path)
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--prepare-writer-plan", type=Path, help="仅离线冻结指定A请求，不执行模型调用")
    parser.add_argument("--writer-baseline", type=Path, help="已核对的原有写作提示词快照")
    parser.add_argument("--serve-demo", action="store_true")
    parser.add_argument("--port", type=int, default=8849)
    args = parser.parse_args()
    if bool(args.prepare_writer_plan) != bool(args.writer_baseline):
        parser.error("--prepare-writer-plan和--writer-baseline须同时提供")
    if args.prepare_writer_plan and (args.history_file or args.prompts_file or args.serve_demo):
        parser.error("离线写作请求准备不得与样本抽取或合成服务混用")
    repo = Path(__file__).resolve().parents[1]
    output = args.output_dir.resolve()
    history = args.history_file.resolve() if args.history_file else None
    prompts = args.prompts_file.resolve() if args.prompts_file else None
    writer_plan = args.prepare_writer_plan.resolve() if args.prepare_writer_plan else None
    writer_baseline = args.writer_baseline.resolve() if args.writer_baseline else None
    configure(output, repo, args.env_file)
    if writer_plan:
        manifest = prepare_writer_requests(writer_plan, writer_baseline, output)
        print(json.dumps({"prepared_writer_requests": len(manifest["requests"]), "generation_requests": 0,
                          "live_authorized": False}))
    if history:
        manifest = prepare_history(history, output, prompts)
        print(json.dumps({"prepared_samples": len(manifest["samples"]), "additional_reports_needed": manifest["additional_reports_needed"], "model_calls": 0}))
    if args.serve_demo:
        from app.integrations import llm_client
        async def no_live_calls(*args, **kwargs):
            raise RuntimeError("本次合成前端验证未授权真实模型请求")
        llm_client.collect_chat_completion = no_live_calls
        synthetic_demo(output)
        from app.main import app
        from fastapi.responses import HTMLResponse
        @app.get("/_audit-target-demo", response_class=HTMLResponse)
        async def demo_entry():
            # A visible test-only opener avoids depending on the platform's
            # desktop sidebar when validating this report at narrow widths.
            html = (repo / "static" / "index.html").read_text(encoding="utf-8")
            opener = '''<div id="audit-demo-entry" style="position:fixed;z-index:9999;top:4px;left:8px;background:white;padding:8px;border:1px solid #ccc;color:#333">
<button id="audit-demo-open" type="button">查看合成核验报告</button><span>仅合成页面验证，真实模型请求已禁用</span></div>
<script>document.getElementById('audit-demo-open').onclick=async function(){await openHistoryEntry('aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa');document.getElementById('audit-demo-entry').remove();if(new URLSearchParams(location.search).has('review'))document.getElementById('btn-report-postwrite-review').click();if(window.parent!==window)requestAnimationFrame(()=>requestAnimationFrame(()=>{const drawer=document.getElementById('postwrite-review-drawer'),r=drawer.getBoundingClientRect();window.parent.postMessage({type:'audit-demo-layout',width:document.documentElement.clientWidth,scrollWidth:document.documentElement.scrollWidth,drawerHidden:drawer.hidden,drawer:{left:r.left,right:r.right,width:r.width},reportWidth:document.getElementById('report-content').getBoundingClientRect().width,scriptCount:document.querySelectorAll('#report-content script').length},location.origin);}));};if(new URLSearchParams(location.search).has('auto'))document.getElementById('audit-demo-open').click();</script>'''
            return html.replace("</body>", opener + "</body>")
        @app.get("/_audit-target-viewport/{width}", response_class=HTMLResponse)
        async def demo_viewport(width: int, review: bool = False):
            if width not in {390, 1280}:
                return HTMLResponse("仅提供390和1280两种合成验收视口", status_code=400)
            src = "/_audit-target-demo?auto=1" + ("&review=1" if review else "")
            scale = ".45" if width == 1280 else "1"
            return ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>合成视口验收</title>'
                '<body style="margin:0;background:#eee"><p style="margin:8px">仅合成页面：'
                f'{width}px实际子页面视口，预览缩放{scale}；模型调用已禁用。</p>'
                '<pre id="viewport-evidence" style="white-space:pre-wrap;font-size:12px;margin:8px">正在读取布局证据</pre>'
                f'<iframe id="audit-frame" title="{width}px合成验收视口" src="{src}" width="{width}" height="1000" '
                f'style="border:0;display:block;transform:scale({scale});transform-origin:top left"></iframe>'
                '<script>addEventListener("message",e=>{if(e.origin===location.origin&&e.source===document.getElementById("audit-frame").contentWindow&&e.data?.type==="audit-demo-layout")document.getElementById("viewport-evidence").textContent=JSON.stringify(e.data,null,2);});</script></body></html>')
        import uvicorn
        print(json.dumps({"ready": True, "synthetic": True, "model_calls_allowed": False, "port": args.port}), flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
