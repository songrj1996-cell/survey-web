"""Persist completed report stages within the session that owns them."""

from copy import deepcopy
import hashlib
import json

LABELS = {
    "stats": "计算统计数据",
    "themes": "逐题主题分析",
    "synthesis": "跨题观点归纳",
}
STATS_FIELDS = ("stats_md", "stats_blocks", "scale_distributions", "stats_source", "open_text")
_CONFIG_FIELDS = (
    "mode", "report_mode", "analysis_mode", "report_focus", "pending_report_style",
    "confirmed_columns", "selected_question_keys", "plan", "qualitative_context",
    "branch_rules", "rows", "stats_source", "crosstab_md", "crosstab_parsed",
    "questionnaire_text", "research_materials", "rerun_target_history_id",
    "rerun_base_version", "rerun_supplement",
)
_THEME_FIELDS = {
    "clustered_themes": dict, "open_text_cluster_diagnostics": dict, "open_text_cluster_metrics": dict,
}
_SYNTHESIS_FIELDS = {"viewpoints": list, "viewpoint_stats_md": str, "viewpoint_diagnostics": dict}


def _stage_payload(value, required):
    return isinstance(value, dict) and all(isinstance(value.get(key), kind) for key, kind in required.items())


def checkpoint_info(session, job_id=""):
    checkpoint = session.get("report_checkpoints")
    if not isinstance(checkpoint, dict):
        checkpoint = {}
    stages = checkpoint.get("stages") or {}
    phases = [
        phase for phase in LABELS if isinstance(stages.get(phase), dict)
    ] if isinstance(stages, dict) and checkpoint.get("job_id", "") == job_id else []
    phase = phases[-1] if phases else ""
    return {
        "checkpoint_phase": phase, "checkpoint_label": LABELS.get(phase, ""),
        "checkpoint_phases": phases, "can_resume": bool(phase),
    }


class ReportCheckpoints:
    def __init__(self, session, *, resume, job_id, engine, generation, base, instruction, model_hash):
        self.job_id = job_id
        config = [
            1, engine, generation, base, instruction, model_hash,
            {key: session.get(key) for key in _CONFIG_FIELDS},
        ]
        signature = hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
        saved = session.get("report_checkpoints")
        stages = {}
        if resume and isinstance(saved, dict) and saved.get("signature") == signature:
            prior = saved.get("stages")
            if isinstance(prior, dict):
                stats_fields = {"input_snapshot": dict} if engine == "postwrite" else {"stats_md": str, "open_text": dict}
                if _stage_payload(prior.get("stats"), stats_fields):
                    stages["stats"] = prior["stats"]
                    if engine == "full" and _stage_payload(prior.get("themes"), _THEME_FIELDS):
                        stages["themes"] = prior["themes"]
                        if _stage_payload(prior.get("synthesis"), _SYNTHESIS_FIELDS):
                            stages["synthesis"] = prior["synthesis"]
        self.record = {"signature": signature, "job_id": job_id, "stages": stages}
        self.needs_update = saved is not None and saved != self.record

    def get(self, phase):
        payload = deepcopy(self.record["stages"].get(phase))
        if phase == "stats" and payload and isinstance(payload.get("open_text"), dict):
            payload["open_text"] = {int(k): v for k, v in payload["open_text"].items()}
        if phase == "themes" and payload:
            payload["clustered_themes"] = {
                int(key) if str(key).isdigit() else key: value
                for key, value in payload["clustered_themes"].items()
            }
        return payload

    def put(self, phase, payload):
        self.record["stages"][phase] = deepcopy(payload)

    def apply(self, session):
        if self.record["stages"]:
            session["report_checkpoints"] = self.record
        else:
            session.pop("report_checkpoints", None)

    def info(self):
        return checkpoint_info({"report_checkpoints": self.record}, self.job_id)

    def event(self, phase, *, reused=False, status="completed", message="", **extra):
        return {
            "type": "analysis_progress", "phase": phase, "status": status, "reused": reused,
            "message": message or (f"{LABELS[phase]}：已复用已完成产物" if reused else f"{LABELS[phase]}已完成"),
            **self.info(), **extra,
        }
