"""OFFLINE-MEASURE-01: read saved fixtures; never run a model or product flow.

This is a measurement-only draft of literal coverage, not a v1.3 validator.
Invoke through run_report_audit_offline_tests.py --measure-v13-source PATH.
"""
from __future__ import annotations

import ast
from collections import Counter
from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
import re


UNIT_VERSION = "respondent-units-v1.3.1"
RANK_VERSION = "ranking-mentions-v1.3.1"
UNITS = ("人", "名", "位", "个玩家", "名玩家", "位玩家", "个受访者", "名受访者", "位受访者",
         "玩家", "受访者", "%的玩家", "%的受访者", "％的玩家", "％的受访者")
RANK_GROUPS = {"极值/排名": ("最", "最常见", "最普遍", "最多", "最少", "最主要", "首要"),
               "主次": ("主要", "主要原因", "主要问题", "主要理由"),
               "群体比较": ("更普遍", "更常见", "更明显", "更受认可")}
TIME_WORDS = ("最近", "最后", "最终", "最初")
QUANTIFIERS = ("全部", "所有", "过半", "绝大多数", "大多数", "多数", "少数")
# Provisional measurement grammar, NOT a production/approved Chinese-number
# specification. Maximal literal runs include ambiguous 一/两 etc.; review them.
NUMBER = re.compile(r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?|[零〇一二两三四五六七八九十百千万亿]+")
IDENTITY = re.compile(r"R[0-9０-９]+|玩家\s*[0-9０-９]+", re.I)
NUMERIC_CATEGORIES = {"respondent_count", "respondent_percent", "denominator", "game_value",
                      "proposed_change", "personal_report", "identity_number", "other"}
SKIP_DIRS = {"data", "sandbox", "pycache", "cache", "__pycache__", ".git", "node_modules"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def estimate_tokens(text):
    """One fixed proxy for both sides; no tokenizer, download or billing claim."""
    return math.ceil(len(text.encode("utf-8")) / 4)


def longest_hits(text, words):
    pattern = re.compile("|".join(re.escape(word) for word in sorted(words, key=lambda x: (-len(x), x))))
    return [{"start": m.start(), "end": m.end(), "text": m.group()} for m in pattern.finditer(text)]


def numeric_hits(text):
    return [{"start": m.start(), "end": m.end(), "text": m.group(),
             "grammar": "arabic/fullwidth" if m.group()[0].isdigit() else "provisional_chinese_literal"}
            for m in NUMBER.finditer(text)]


def unit_hits(text):
    hits = []
    for number in numeric_hits(text):
        end = number["end"]
        start = end + len(text[end:]) - len(text[end:].lstrip())
        candidates = [(word, start, start + len(word)) for word in UNITS
                      if not word.startswith(("%", "％")) and text.startswith(word, start)]
        if number["text"].endswith(("%", "％")):
            percent = number["text"][-1]
            for word in UNITS:
                if word.startswith(percent) and text.startswith(word[1:], start):
                    candidates.append((word, end - 1, start + len(word) - 1))
        if candidates:
            word, lo, hi = max(candidates, key=lambda x: (len(x[0]), x[2]))
            hits.append({"unit": word, "start": lo, "end": hi, "text": text[lo:hi], "numeric": number})
    return hits


def ranking_hits(text):
    groups = {word: group for group, words in RANK_GROUPS.items() for word in words}
    hits, excluded = [], []
    for hit in longest_hits(text, [*groups, *TIME_WORDS]):
        if hit["text"] in TIME_WORDS:
            excluded.append(hit)
            continue
        lexeme = hit["text"]
        if lexeme == "最" and text[hit["start"]:hit["start"] + 2] in {"最低", "最大", "最高", "最佳"}:
            lexeme = text[hit["start"]:hit["start"] + 2]
        hits.append({**hit, "group": groups[hit["text"]], "lexeme": lexeme})
    return hits, excluded


def context(text, start, end):
    left = max(text.rfind(c, 0, start) for c in "\n。！？!?；") + 1
    stops = [pos for c in "\n。！？!?；" if (pos := text.find(c, end)) >= 0]
    right = min(stops) + 1 if stops else len(text)
    return text[max(left, start - 80):min(right, end + 100)]


def decode_object(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text).removesuffix("```").strip()
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("not_object")
    return value


def deduplicate_reports(reports):
    unique = {}
    for row in reports:
        key = (row["origin"], digest(row["body"]))
        if key not in unique:
            unique[key] = {**row, "report_id": key[1], "sources": []}
        unique[key]["sources"].append(row["source"])
    return list(unique.values())


def load_corpus(repo, source_root):
    """Read only explicit response/request names; never descend into data/cache."""
    repo, source_root = Path(repo).resolve(), Path(source_root).resolve()
    if source_root.name != "report-audit-target-v12" or source_root.parent.name != ".verification":
        raise ValueError("source must be the saved .verification/report-audit-target-v12 directory")
    manifest, excluded, reports, receipts = {}, [], [], []

    def read(path):
        path = path.resolve()
        if not (path.is_relative_to(source_root) or path.is_relative_to(repo / "tests")):
            raise ValueError("source escaped approved fixture roots")
        if "data" in path.relative_to(source_root if path.is_relative_to(source_root) else repo).parts:
            raise ValueError("runtime data cannot be a fixture")
        data = path.read_bytes()
        manifest[str(path)] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        return data.decode("utf-8-sig")

    candidates = []
    for directory, dirs, files in os.walk(source_root, followlinks=False):
        dirs[:] = [name for name in sorted(dirs) if name not in SKIP_DIRS
                   and not (Path(directory) / name).is_symlink()]
        if Path(directory) == source_root:
            dirs[:] = [name for name in dirs if name.startswith("C")]
        if "received-response.json" in files:
            candidates.append(Path(directory) / "received-response.json")
    seen = set()
    for path in sorted(candidates):
        try:
            value = json.loads(read(path))
            raw_text = value.get("text")
            if not isinstance(raw_text, str):
                raise ValueError("no_response_text")
            raw = decode_object(raw_text)
            if not isinstance(raw.get("items"), list) or not isinstance(raw.get("coverage"), list):
                raise ValueError("not_C_registration_shape")
            request_path = path.with_name("request.json")
            if not request_path.is_file():
                raise ValueError("missing_paired_request")
            request = json.loads(read(request_path))
            payload = None
            for msg in request.get("messages", []):
                if msg.get("role") != "user" or not isinstance(msg.get("content"), str):
                    continue
                try:
                    obj = decode_object(msg["content"])
                except ValueError:
                    continue
                if isinstance(obj.get("readonly_report"), str):
                    payload = obj
            if payload is None:
                raise ValueError("missing_readonly_report_payload")
            body = payload["readonly_report"]
            key = digest(canonical([body, raw_text]))
            if key in seen:
                raise ValueError("duplicate_body_and_response_text")
            seen.add(key)
            source = str(path)
            reports.append({"body": body, "origin": "historical_saved_C", "source": source})
            receipts.append({"body": body, "raw": raw, "received_text": raw_text,
                             "origin": "historical_saved_C", "source": source, "receipt_id": key,
                             "fragments": payload.get("readonly_report_fragments", []),
                             "request_body_hash": payload.get("body_hash"),
                             "body_hash_matches_payload": payload.get("body_hash") == digest(json.dumps(body, ensure_ascii=False, separators=(",", ":")))})
        except (ValueError, KeyError, TypeError) as exc:
            # Do not embed exception strings, which can contain source material.
            reason = str(exc) if type(exc) is ValueError and str(exc) in {
                "not_C_registration_shape", "no_response_text", "missing_paired_request",
                "missing_readonly_report_payload", "duplicate_body_and_response_text", "not_object"} else type(exc).__name__
            excluded.append({"source": str(path), "reason": reason})
    # Existing test literals only. Do not execute test modules or fixture builders.
    for name in ("test_report_audit_target_contracts.py", "test_report_audit_target_packing.py",
                 "test_report_audit_target_jobs.py"):
        path = repo / "tests" / name
        tree = ast.parse(read(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("# ") and len(node.value) >= 15:
                reports.append({"body": node.value, "origin": "synthetic_test_literal", "source": str(path) + ":" + str(node.lineno)})
    synthetic_hashes = {digest(r["body"]) for r in reports if r["origin"] == "synthetic_test_literal"}
    for row in [*reports, *receipts]:
        if row["origin"] == "historical_saved_C" and digest(row["body"]) in synthetic_hashes:
            row["origin"] = "historical_synthetic_control"
    return deduplicate_reports(reports), receipts, manifest, excluded, len(candidates)


def item_span(body, item, fragments=()):
    original = item.get("original")
    if not isinstance(original, str) or not original:
        return None
    span = item.get("original_span")
    if isinstance(span, dict) and type(span.get("start")) is int and type(span.get("end")) is int:
        start, end = span["start"], span["end"]
        if 0 <= start < end <= len(body) and body[start:end] == original:
            return start, end
        return None
    bounds = [(row.get("start"), row.get("end")) for row in fragments
              if isinstance(row, dict) and row.get("id") in item.get("fragment_ids", [])]
    if not bounds:
        bounds = [(0, len(body))]
    positions = set()
    for lo, hi in bounds:
        if type(lo) is not int or type(hi) is not int or not 0 <= lo < hi <= len(body):
            continue
        at = body.find(original, lo, hi)
        while at >= 0:
            positions.add(at)
            at = body.find(original, at + 1, hi)
    return (next(iter(positions)), next(iter(positions)) + len(original)) if len(positions) == 1 else None


def replay_receipt(body, raw, fragments=()):
    """Separate missing protocol from observable mechanical faults, never semantics."""
    results = []
    for index, item in enumerate(raw.get("items", [])):
        missing, mechanical = [], []
        if not isinstance(item, dict):
            results.append({"index": index, "missing": [], "mechanical": ["item_not_object"]})
            continue
        if item.get("reuse_frozen_registration") is True:
            results.append({"index": index, "reference": True, "missing": [], "mechanical": []})
            continue
        span = item_span(body, item, fragments)
        for field in ("numeric_mentions", "quantifier_mentions", "ranking_mentions"):
            if field not in item:
                missing.append(field)
                continue
            rows = item[field]
            if not isinstance(rows, list):
                mechanical.append(field + ":not_list")
                continue
            if span is None:
                continue
            hits = (numeric_hits(item["original"]) if field == "numeric_mentions" else
                    longest_hits(item["original"], QUANTIFIERS) if field == "quantifier_mentions" else ranking_hits(item["original"])[0])
            expected = {(span[0] + hit["start"], span[0] + hit["end"]) for hit in hits}
            observed = Counter()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("span"), dict):
                    mechanical.append(field + ":invalid_span")
                    continue
                lo, hi = row["span"].get("start"), row["span"].get("end")
                if type(lo) is not int or type(hi) is not int or not span[0] <= lo < hi <= span[1] or body[lo:hi] != row.get("text"):
                    mechanical.append(field + ":span_text_mismatch")
                    continue
                observed[(lo, hi)] += 1
                category = row.get("category")
                if field == "numeric_mentions":
                    if category not in NUMERIC_CATEGORIES:
                        missing.append("numeric_mentions:category")
                    if category == "other" and not row.get("category_reason"):
                        missing.append("numeric_mentions:category_reason")
                elif field == "ranking_mentions":
                    if category not in {"group_ranking", "non_group_usage"}:
                        missing.append("ranking_mentions:category")
                    elif category == "non_group_usage" and not row.get("reason"):
                        missing.append("ranking_mentions:reason")
            if any(observed[key] != 1 for key in expected) or set(observed) != expected:
                mechanical.append(field + ":coverage_or_duplicate")
        results.append({"index": index, "missing": sorted(set(missing)), "mechanical": sorted(set(mechanical)),
                        "measurement_unavailable": "original_span_not_resolved" if span is None else None})
    return results


def augment_structural_example(body, raw, fragments=()):
    """Deliberately UNCLASSIFIED placeholders; not valid C output or pass evidence."""
    result = deepcopy(raw)
    for item in result.get("items", []):
        if not isinstance(item, dict) or item.get("reuse_frozen_registration") is True:
            continue
        span = item_span(body, item, fragments)
        if span is None:
            continue
        for field, hits in (("numeric_mentions", numeric_hits(item["original"])),
                            ("quantifier_mentions", longest_hits(item["original"], QUANTIFIERS)),
                            ("ranking_mentions", ranking_hits(item["original"])[0])):
            rows = []
            for index, hit in enumerate(hits):
                row = {"mention_id": field + str(index), "span": {"start": span[0] + hit["start"], "end": span[0] + hit["end"]},
                       "text": hit["text"], "category": "UNCLASSIFIED"}
                if field == "numeric_mentions":
                    row.update(quantity_item_id="", category_label="", population_id="", role="", category_reason="", non_respondent_reason="")
                elif field == "ranking_mentions":
                    row.update(reason="")
                rows.append(row)
            item[field] = rows
    return result


def occurrence_rows(reports):
    result = []
    for report in reports:
        body = report["body"]
        ranks, excluded = ranking_hits(body)
        for kind, hits in (("unit", unit_hits(body)), ("ranking", ranks), ("time_exclusion", excluded)):
            for hit in hits:
                record = {**hit, "kind": kind, "report_id": report["report_id"], "origin": report["origin"],
                          "source": report["sources"][0], "context": context(body, hit["start"], hit["end"])}
                record["id"] = digest(canonical([record["origin"], record["report_id"], kind, hit["start"], hit["end"]]))[:24]
                if kind == "unit":
                    original = record["context"]
                    record["sentence_pattern"] = re.sub(r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]?", "<数字>", original)
                    number_start = hit["numeric"]["start"]
                    record["R_identity_syntax"] = number_start > 0 and body[number_start - 1] in "Rr"
                result.append(record)
    return result


def summarize(reports, receipts, occurrences):
    strata = {}
    for origin in sorted({row["origin"] for row in reports}):
        subset = [r for r in reports if r["origin"] == origin]
        rows = [r for r in occurrences if r["origin"] == origin]
        counts = {r["report_id"]: sum(x["kind"] == "ranking" and x["report_id"] == r["report_id"] for x in rows) for r in subset}
        strata[origin] = {"report_denominator": len(subset), "unit_counts": {u: sum(x.get("unit") == u for x in rows) for u in UNITS},
                          "ranking_groups": dict(Counter(x["group"] for x in rows if x["kind"] == "ranking")),
                          "ranking_trigger_counts": dict(Counter(x["text"] for x in rows if x["kind"] == "ranking")),
                          "ranking_actual_lexemes": dict(Counter(x["lexeme"] for x in rows if x["kind"] == "ranking")),
                          "R_identity_unit_counts": dict(Counter(x["unit"] for x in rows if x.get("R_identity_syntax"))),
                          "unit_sentence_patterns": {unit: dict(Counter(x["sentence_pattern"] for x in rows if x.get("unit") == unit)) for unit in UNITS},
                          "time_exclusions": dict(Counter(x["text"] for x in rows if x["kind"] == "time_exclusion")),
                          "ranking_per_report": counts,
                          "ranking_mean_per_report": sum(counts.values()) / len(subset) if subset else None}
    replay, sizes = [], []
    for receipt in receipts:
        items = replay_receipt(receipt["body"], receipt["raw"], receipt.get("fragments", []))
        replay.append({"receipt_id": receipt["receipt_id"], "source": receipt["source"], "items": items,
                       "origin": receipt["origin"],
                       "reused_reference_rows": sum(bool(x.get("reference")) for x in items),
                       "measurement_unavailable_rows": sum(bool(x.get("measurement_unavailable")) for x in items),
                       "item_count": len(items), "failed_items": sum(bool(x["missing"] or x["mechanical"]) for x in items),
                       "missing_protocol_items": sum(bool(x["missing"]) for x in items),
                       "mechanical_items": sum(bool(x["mechanical"]) for x in items)})
        old = canonical(receipt["raw"])
        new = canonical(augment_structural_example(receipt["body"], receipt["raw"], receipt.get("fragments", [])))
        sizes.append({"receipt_id": receipt["receipt_id"], "received_chars": len(receipt["received_text"]),
                      "origin": receipt["origin"],
                      "structurally_augmented_items": sum(not x.get("reference") and not x.get("measurement_unavailable") for x in items),
                      "old_canonical_chars": len(old), "synthetic_canonical_chars": len(new),
                      "old_estimated_tokens": estimate_tokens(old), "synthetic_estimated_tokens": estimate_tokens(new),
                      "synthetic_kind": "unclassified structural placeholders, not C output"})
    item_count = sum(x["item_count"] for x in replay)
    failed = sum(x["failed_items"] for x in replay)
    references = sum(x["reused_reference_rows"] for x in replay)
    eligible = item_count - references
    return {"strata": strata, "receipt_denominator": len(receipts), "item_denominator": item_count,
            "reused_reference_rows": references, "new_item_denominator": eligible,
            "measurement_unavailable_rows": sum(x["measurement_unavailable_rows"] for x in replay),
            "failed_items": failed, "failed_item_ratio": failed / eligible if eligible else None,
            "failed_batches": sum(x["failed_items"] > 0 for x in replay),
            "missing_protocol_items": sum(x["missing_protocol_items"] for x in replay),
            "mechanical_items": sum(x["mechanical_items"] for x in replay),
            "semantic_error_rate": None, "replay_scope": "D1/D3 field presence and literal span/coverage ONLY; no production v1.3 validator or semantic judgments",
            "failure_reasons": dict(Counter(reason for batch in replay for item in batch["items"] for reason in item["missing"] + item["mechanical"])),
            "replay_batches": replay, "size_rows": sizes,
            "receipt_strata": {origin: {"receipts": sum(x["origin"] == origin for x in replay),
                "total_rows": sum(x["item_count"] for x in replay if x["origin"] == origin),
                "new_rows": sum(x["item_count"] - x["reused_reference_rows"] for x in replay if x["origin"] == origin),
                "failed_new_rows": sum(x["failed_items"] for x in replay if x["origin"] == origin)}
                for origin in sorted({x["origin"] for x in replay})},
            "size_totals_by_origin": {origin: {key: sum(x[key] for x in sizes if x["origin"] == origin)
                for key in ("received_chars", "old_canonical_chars", "synthetic_canonical_chars", "old_estimated_tokens", "synthetic_estimated_tokens", "structurally_augmented_items")}
                for origin in sorted({x["origin"] for x in sizes})},
            "size_totals": {key: sum(x[key] for x in sizes) for key in ("received_chars", "old_canonical_chars", "synthetic_canonical_chars", "old_estimated_tokens", "synthetic_estimated_tokens")}}


def select_review(occurrences, per_stratum=12):
    # Hash-order stratification: stable seed, not a hand-picked list of examples.
    groups = {}
    for row in occurrences:
        if row["origin"] != "historical_saved_C" or row["kind"] == "time_exclusion":
            continue
        label = row.get("unit") if row["kind"] == "unit" else row["lexeme"]
        groups.setdefault(row["kind"] + ":" + label, []).append(row)
    return [{**row, "review_stratum": key, "stratum_population": len(rows)}
            for key, rows in sorted(groups.items())
            for row in sorted(rows, key=lambda r: digest("OFFLINE-MEASURE-01:" + r["id"]))[:per_stratum]]


def run_measurement(repo, source_root, destination, review_path=None):
    from scripts.run_report_audit_offline_tests import ensure_offline_environment
    guard = ensure_offline_environment()
    destination = Path(destination).resolve()
    if not destination.is_relative_to(guard.root):
        raise ValueError("measurement outputs must stay inside this guarded run")
    destination.mkdir(parents=True, exist_ok=False)
    reports, receipts, manifest, excluded, candidates = load_corpus(repo, source_root)
    occurrences = occurrence_rows(reports)
    stats = summarize(reports, receipts, occurrences)
    review_sample = select_review(occurrences)
    annotations = json.loads(Path(review_path).read_text(encoding="utf-8")) if review_path else {}
    annotated = [{**row, "review": annotations.get(row["id"])} for row in review_sample]
    if set(annotations) - {row["id"] for row in review_sample}:
        raise ValueError("review annotations do not match the frozen sample")
    valid_labels = {"respondent_quantity", "non_respondent_usage", "group_ranking", "non_group_usage", "ambiguous"}
    for row in annotated:
        review = row["review"]
        if review is not None and (not isinstance(review, dict) or review.get("label") not in valid_labels or not review.get("reason")):
            raise ValueError("invalid review annotation")
    review_summary = {}
    for key in sorted({row["review_stratum"] for row in annotated}):
        rows = [r for r in annotated if r["review_stratum"] == key]
        labels = Counter((r["review"] or {}).get("label", "unreviewed") for r in rows)
        review_summary[key] = {"population": rows[0]["stratum_population"], "sample_denominator": len(rows), "labels": dict(labels)}
    weighted = {}
    for kind, label in (("ranking", "non_group_usage"), ("unit", "non_respondent_usage")):
        strata = [value for key, value in review_summary.items() if key.startswith(kind + ":")]
        denominator = sum(value["population"] for value in strata)
        unreviewed = sum(value["labels"].get("unreviewed", 0) for value in strata)
        estimate = sum(value["population"] * value["labels"].get(label, 0) / value["sample_denominator"] for value in strata)
        ambiguous = sum(value["population"] * value["labels"].get("ambiguous", 0) / value["sample_denominator"] for value in strata)
        weighted[kind] = {"population_denominator": denominator, "sample_denominator": sum(value["sample_denominator"] for value in strata),
                          "unreviewed": unreviewed, "target_label": label,
                          "weighted_target_ratio": estimate / denominator if denominator and not unreviewed else None,
                          "weighted_ambiguous_ratio": ambiguous / denominator if denominator and not unreviewed else None,
                          "method": "sum(stratum population * labelled fraction) / total population; not a confidence interval"}
    manifest_after = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in manifest}
    unchanged = all(value["sha256"] == manifest_after[path] for path, value in manifest.items())
    result = {"measurement": "OFFLINE-MEASURE-01", "unit_version": UNIT_VERSION, "ranking_version": RANK_VERSION,
              "token_method": "ceil(UTF8 bytes / 4) on identical sorted compact JSON; proxy only, no tokenizer/model call",
              "Chinese_numeric_grammar": "PROVISIONAL maximal runs 零〇一二两三四五六七八九十百千万亿; includes ambiguous lexical uses; NOT a production specification",
              "fixture_manifest": manifest, "candidate_responses": candidates, "excluded": excluded,
              "reports": [{k: v for k, v in r.items() if k != "body"} for r in reports],
              "review_method": "Codex offline per-example review; deterministic hash-order <=12 per literal stratum; estimates are not C output or independent human ground truth",
              "review_summary": review_summary, "weighted_review_estimates": weighted, "source_unchanged": unchanged,
              "receipt_body_hash_checks": [{"receipt_id": r["receipt_id"], "matches_payload": r["body_hash_matches_payload"]} for r in receipts],
              "stats": stats, "new_model_calls": 0, "new_model_tokens": 0,
              "limits": ["D1/D3 draft field names for measurement only; no complete v1.3 validator", "Unclassified structural size examples exclude real semantic explanation length and correction cost", "Historical experiments are not representative production reports", "Zero new calls does not settle historical billing or unknown usage"]}
    if not unchanged:
        raise ValueError("fixture changed during measurement")
    for name, value in (("measurement.json", result), ("occurrences.json", occurrences), ("review-sample.json", annotated)):
        (destination / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output": str(destination), "reports": len(reports), "receipts": len(receipts),
            "items": stats["item_denominator"], "source_unchanged": unchanged, "review_samples": len(annotated)}


if __name__ == "__main__":
    raise SystemExit("Use the guarded offline runner --measure-v13-source PATH; no standalone live mode exists.")
