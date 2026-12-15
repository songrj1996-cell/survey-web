from __future__ import annotations

import unittest

from app.core.research_assets import structured_sha256
from app.integrations.google_forms_client import GoogleFormCapture
from app.integrations.google_forms_responses_client import (
    GoogleFileUploadAnswer,
    GoogleFormResponse,
    GoogleFormResponsesCapture,
    GoogleResponseAnswer,
)
from app.schemas.questionnaire import CanonicalQuestionType, QuestionnaireSnapshot
from app.schemas.questionnaire_families import QuestionnaireFamily, QuestionnaireFamilyStatus
from app.services.google_forms_family_binding import (
    bind_google_forms_family_responses,
)
from app.services.google_forms_questionnaire_mapping import map_google_form_capture
from app.services.questionnaire_family_mapping import (
    FamilyVariantSnapshot,
    build_questionnaire_family,
)
from tests.test_questionnaire_family_mapping import (
    NOW,
    OWNER,
    REGISTRATION_TITLE,
    TITLE,
    _question,
    semantics,
    snapshot,
)


def _response(
    response_id: str, prefix: str, choice: str, open_text: str, *,
    registration_name: str | None = None,
):
    registration_answers = ()
    if registration_name is not None:
        registration_answers = (GoogleResponseAnswer(
            question_id=f"{prefix}-provider-registration",
            text_values=(registration_name,),
        ),)
    return GoogleFormResponse(
        response_id=response_id,
        create_time="2026-08-25T00:00:00Z",
        last_submitted_time="2026-08-25T00:01:00Z",
        respondent_email=None,
        answers=(
            GoogleResponseAnswer(
                question_id=f"{prefix}-provider-choice",
                text_values=(choice,),
            ),
            GoogleResponseAnswer(
                question_id=f"{prefix}-provider-open",
                text_values=(open_text,),
            ),
            GoogleResponseAnswer(
                question_id=f"{prefix}-row-a",
                text_values=(("Good" if prefix == "en" else "Baik"),),
            ),
            GoogleResponseAnswer(
                question_id=f"{prefix}-row-b",
                text_values=(("Bad" if prefix == "en" else "Buruk"),),
            ),
            *registration_answers,
        ),
    )


class GoogleFormsFamilyBindingTests(unittest.TestCase):
    def test_forms_scale_ranges_survive_mapping_storage_and_binding(self):
        form = {
            "formId": "FORM_SCALE", "info": {"title": TITLE},
            "items": [
                {"itemId": f"item-{i}", "title": f"评分 {i}",
                 "questionItem": {"question": {"questionId": f"q{i}", **definition}}}
                for i, definition in enumerate([
                    {"scaleQuestion": {"low": 0, "high": 10}},
                    {"ratingQuestion": {"ratingScaleLevel": 7}},
                    {"scaleQuestion": {"low": 5, "high": 5}},
                    {"scaleQuestion": {"low": False, "high": 5}},
                    {"ratingQuestion": {"ratingScaleLevel": 1}},
                    {"ratingQuestion": {"ratingScaleLevel": 3.5}},
                ])
            ],
        }
        mapped = map_google_form_capture(
            GoogleFormCapture("FORM_SCALE", form, ()), owner_ref=OWNER, retrieved_at=NOW,
        ).bundle.snapshot
        legacy_id = "qsn_" + structured_sha256([mapped.document_id, mapped.content_hash])[:24]
        self.assertNotEqual(mapped.snapshot_id, legacy_id)
        self.assertNotIn("scale_min", mapped.canonical_questions[2].model_dump(mode="json"))
        source = QuestionnaireSnapshot.model_validate_json(mapped.model_dump_json())
        self.assertEqual([q.canonical_type for q in source.canonical_questions[:2]],
                         [CanonicalQuestionType.SCALE, CanonicalQuestionType.RATING])
        expected = [(0, 10), (1, 7)] + [(None, None)] * 4
        self.assertEqual([(q.scale_min, q.scale_max) for q in source.canonical_questions], expected)
        family = build_questionnaire_family(
            owner_ref=OWNER, title=TITLE, now=NOW,
            variants=[FamilyVariantSnapshot(language="zh", snapshot=source)],
        )
        family = QuestionnaireFamily.model_validate_json(family.model_dump_json())
        self.assertEqual([(q.scale_min, q.scale_max) for q in family.canonical_questions], expected)
        capture = GoogleFormResponsesCapture("FORM_SCALE", (), page_count=1)
        binding = bind_google_forms_family_responses(family, [capture])
        scales = [c for c in binding.session_columns() if c["role"] == "scale"]
        self.assertEqual([(c.get("scale_min"), c.get("scale_max")) for c in scales], expected)

        # 显式量程优先。旧版题目没有量程字段时，仍可使用数值选项。
        payload = family.model_dump(mode="json")
        self.assertNotIn("scale_max", payload["canonical_questions"][2])
        for question in payload["canonical_questions"][:2]:
            question["options"] = [
                {"canonical_option_key": f"opt-{n}", "label": str(n)} for n in (2, 4)
            ]
        payload["canonical_questions"][1].pop("scale_min")
        payload["canonical_questions"][1].pop("scale_max")
        restored = QuestionnaireFamily.model_validate(payload)
        columns = bind_google_forms_family_responses(restored, [capture]).columns_detected
        self.assertEqual([(c.scale_min, c.scale_max) for c in columns[:2]], [(0, 10), (2, 4)])

    def test_family_uses_later_declared_range_but_does_not_merge_conflicting_scales(self):
        def variant(language, high):
            form_id = f"FORM_{language}"
            question = _question("score", "score-id", "评分", CanonicalQuestionType.SCALE)
            if high is not None:
                question.scale_min, question.scale_max = 1, high
            source = snapshot(form_id, language).model_copy(update={
                "canonical_questions": [question], "question_count": 1,
            })
            return FamilyVariantSnapshot(language=language, snapshot=source)

        family = build_questionnaire_family(
            owner_ref=OWNER, title=TITLE, now=NOW,
            variants=[variant("en", None), variant("id", 10)],
        )
        self.assertEqual(family.status, QuestionnaireFamilyStatus.READY)
        question, = family.canonical_questions
        self.assertEqual((question.scale_min, question.scale_max), (1, 10))
        conflicting = build_questionnaire_family(
            owner_ref=OWNER, title=TITLE, now=NOW,
            variants=[variant("en", 5), variant("id", 10)],
        )
        self.assertEqual(conflicting.status, QuestionnaireFamilyStatus.NEEDS_REVIEW)

    def test_provider_declared_other_exposes_only_unmatched_response_candidates(self):
        en = snapshot("FORM_EN", "en", include_other=True)
        declared = [("en", "FORM_EN", en)]
        family = build_questionnaire_family(
            owner_ref=OWNER,
            title=TITLE,
            variants=[FamilyVariantSnapshot(language="en", snapshot=en)],
            semantic_questions=semantics(declared),
            now=NOW,
        )
        capture = GoogleFormResponsesCapture(
            form_id="FORM_EN",
            responses=(
                _response("standard", "en", "Ranked", "Standard response"),
                _response("custom-1", "en", "Custom mode", "First custom"),
                _response("custom-2", "en", "Custom mode", "Second custom"),
            ),
            page_count=1,
        )

        binding = bind_google_forms_family_responses(family, [capture])

        choice = next(
            item
            for item in binding.columns_detected
            if item.role == "single_choice"
        )
        session_choice = choice.to_session_value()
        self.assertEqual(session_choice["options"], ["排位", "经典", "Other / 其他"])
        self.assertEqual(session_choice["other_text"], {
            "enabled": True,
            "option": "Other / 其他",
            "provider_declared": True,
            "count": 2,
            "examples": ["Custom mode"],
            "values": ["Custom mode"],
        })
        self.assertEqual(binding.rows[1][0], "排位")
        self.assertEqual(binding.rows[2][0], "Custom mode")

    def test_multilingual_merge_only_guards_same_response_id_within_form(self):
        en = snapshot("FORM_EN", "en", include_discord=True)
        id_form = snapshot("FORM_ID", "id", reorder=True, include_registration=True)
        declared = [("en", "FORM_EN", en), ("id", "FORM_ID", id_form)]
        family = build_questionnaire_family(
            owner_ref=OWNER,
            title=TITLE,
            variants=[
                FamilyVariantSnapshot(language=language, snapshot=source)
                for language, _, source in declared
            ],
            semantic_questions=semantics(declared),
            now=NOW,
        )
        self.assertEqual(family.status, QuestionnaireFamilyStatus.READY)
        captures = [
            GoogleFormResponsesCapture(
                form_id="FORM_EN",
                responses=(
                    _response("same-id", "en", "Ranked", "Original English"),
                    _response("same-id", "en", "Ranked", "Duplicate"),
                ),
                page_count=1,
            ),
            GoogleFormResponsesCapture(
                form_id="FORM_ID",
                responses=(
                    _response(
                        "same-id", "id", "Peringkat", "Jawaban asli",
                        registration_name="Synthetic registration name",
                    ),
                ),
                page_count=1,
            ),
        ]

        binding = bind_google_forms_family_responses(family, captures)

        self.assertEqual(binding.duplicate_response_count, 1)
        self.assertEqual(len(binding.rows), 3)
        self.assertEqual(binding.unmatched_answer_count, 0)
        self.assertEqual(binding.blocking_issue_count, 0)
        self.assertEqual(
            [item.language for item in binding.response_provenance],
            ["en", "id"],
        )
        self.assertEqual(
            binding.response_provenance[1].answers[1].original_values,
            ["Jawaban asli"],
        )
        self.assertNotIn("来源语言", binding.rows[0])
        session_columns = {item["name_zh"]: item for item in binding.session_columns()}
        self.assertNotIn("来源语言", session_columns)
        self.assertEqual(session_columns["Google 回答来源"]["role"], "id")
        for question, source in (("Discord ID", "仅 en"), (REGISTRATION_TITLE, "仅 id")):
            self.assertIs(session_columns[question]["default_selected"], False)
            self.assertEqual(session_columns[question]["partial_source_label"], source)
        for question in ("偏好模式", "原因", "功能评价", "Google 回答来源"):
            self.assertNotIn("default_selected", session_columns[question])
            self.assertNotIn("partial_source_label", session_columns[question])
        self.assertIn("排位", binding.rows[1])
        self.assertIn("排位", binding.rows[2])
        registration_index = binding.rows[0].index(REGISTRATION_TITLE)
        self.assertEqual(binding.rows[1][registration_index], "")
        self.assertEqual(binding.rows[2][registration_index], "Synthetic registration name")
        registration_evidence = next(
            answer for answer in binding.response_provenance[1].answers
            if answer.original_question_id == "id-provider-registration"
        )
        self.assertEqual(registration_evidence.original_values, ["Synthetic registration name"])

    def test_same_answers_with_distinct_response_ids_are_all_preserved(self):
        en = snapshot("FORM_EN", "en")
        family = build_questionnaire_family(
            owner_ref=OWNER,
            title=TITLE,
            variants=[FamilyVariantSnapshot(language="en", snapshot=en)],
            semantic_questions={},
            now=NOW,
        )
        capture = GoogleFormResponsesCapture(
            form_id="FORM_EN",
            responses=(
                _response("response-1", "en", "Ranked", "Same answer"),
                _response("response-2", "en", "Ranked", "Same answer"),
            ),
            page_count=1,
        )

        binding = bind_google_forms_family_responses(family, [capture])

        self.assertEqual(binding.duplicate_response_count, 0)
        self.assertEqual(len(binding.rows), 3)
        self.assertEqual(
            [item.response_id for item in binding.response_provenance],
            ["response-1", "response-2"],
        )
        self.assertEqual(binding.rows[1][1], "Same answer")
        self.assertEqual(binding.rows[2][1], "Same answer")

    def test_partial_multiselect_matrix_and_file_metadata_are_preserved(self):
        questions = [
            _question(
                "en-multi",
                "en-provider-multi",
                "Choices",
                CanonicalQuestionType.MULTI_CHOICE,
                options=("Alpha", "Beta"),
            ),
            _question(
                "en-matrix-multi",
                None,
                "Matrix",
                CanonicalQuestionType.MATRIX_MULTI,
                options=("On", "Off"),
                rows=(
                    ("en-row-a", "Speed"),
                    ("en-row-b", "Stability"),
                ),
            ),
            _question(
                "en-file",
                "en-provider-file",
                "Upload",
                CanonicalQuestionType.FILE_UPLOAD,
            ),
            _question(
                "en-open",
                "en-provider-open",
                "Why",
                CanonicalQuestionType.OPEN_TEXT,
            ),
        ]
        source = snapshot("FORM_EN", "en").model_copy(update={
            "canonical_questions": questions,
            "question_count": len(questions),
        })
        family = build_questionnaire_family(
            owner_ref=OWNER,
            title=TITLE,
            variants=[FamilyVariantSnapshot(language="en", snapshot=source)],
            semantic_questions={},
            now=NOW,
        )
        capture = GoogleFormResponsesCapture(
            form_id="FORM_EN",
            responses=(
                GoogleFormResponse(
                    response_id="complete",
                    create_time="2026-08-25T00:00:00Z",
                    last_submitted_time="2026-08-25T00:01:00Z",
                    respondent_email=None,
                    answers=(
                        GoogleResponseAnswer(
                            question_id="en-provider-multi",
                            text_values=("Alpha", "Beta"),
                        ),
                        GoogleResponseAnswer(
                            question_id="en-row-a",
                            text_values=("On", "Off"),
                        ),
                        GoogleResponseAnswer(
                            question_id="en-row-b",
                            text_values=("On",),
                        ),
                        GoogleResponseAnswer(
                            question_id="en-provider-file",
                            file_uploads=(
                                GoogleFileUploadAnswer(
                                    file_id="file-1",
                                    file_name="one.png",
                                    mime_type="image/png",
                                ),
                                GoogleFileUploadAnswer(
                                    file_id="file-2",
                                    file_name="two.pdf",
                                    mime_type="application/pdf",
                                ),
                            ),
                        ),
                        GoogleResponseAnswer(
                            question_id="en-provider-open",
                            text_values=("Complete response",),
                        ),
                    ),
                ),
                GoogleFormResponse(
                    response_id="partial",
                    create_time="2026-08-25T00:02:00Z",
                    last_submitted_time="2026-08-25T00:03:00Z",
                    respondent_email=None,
                    answers=(GoogleResponseAnswer(
                        question_id="en-provider-open",
                        text_values=("Partial response",),
                    ),),
                ),
            ),
            page_count=1,
        )

        binding = bind_google_forms_family_responses(family, [capture])

        self.assertEqual(binding.rows[0][:5], (
            "Choices",
            "Matrix [Speed]",
            "Matrix [Stability]",
            "Upload",
            "Why",
        ))
        self.assertEqual(binding.rows[1][:5], (
            "Alpha\nBeta",
            "On\nOff",
            "On",
            "",
            "Complete response",
        ))
        self.assertEqual(binding.rows[2][:5], (
            "",
            "",
            "",
            "",
            "Partial response",
        ))
        self.assertEqual(binding.file_upload_answer_count, 2)
        file_evidence = next(
            item
            for item in binding.response_provenance[0].answers
            if item.original_question_id == "en-provider-file"
        )
        self.assertEqual(file_evidence.original_values, [])
        self.assertEqual(file_evidence.file_ids, ["file-1", "file-2"])
        self.assertNotIn("one.png", repr(binding))
        self.assertNotIn("two.pdf", repr(binding))

    def test_unmatched_provider_answer_is_counted_and_blocks_session(self):
        en = snapshot("FORM_EN", "en")
        family = build_questionnaire_family(
            owner_ref=OWNER,
            title=TITLE,
            variants=[FamilyVariantSnapshot(language="en", snapshot=en)],
            semantic_questions={},
            now=NOW,
        )
        capture = GoogleFormResponsesCapture(
            form_id="FORM_EN",
            responses=(GoogleFormResponse(
                response_id="response-1",
                create_time="2026-08-25T00:00:00Z",
                last_submitted_time="2026-08-25T00:01:00Z",
                respondent_email=None,
                answers=(GoogleResponseAnswer(
                    question_id="removed-question-id",
                    text_values=("orphan answer",),
                ),),
            ),),
            page_count=1,
        )
        binding = bind_google_forms_family_responses(family, [capture])
        self.assertEqual(binding.unmatched_answer_count, 1)
        self.assertEqual(binding.blocking_issue_count, 1)


if __name__ == "__main__":
    unittest.main()
