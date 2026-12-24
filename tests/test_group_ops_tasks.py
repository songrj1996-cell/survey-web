"""Isolated task transitions with synthetic IDs. No application startup or storage."""

from copy import deepcopy
import unittest

from app.services.group_ops_tasks import validate_tasks


DAY = "2026-12-17"


def person(pid="P1", ori="100001(3018)"):
    return dict(id=pid, name=pid, groups=["g1"], ori=ori, history=[], active=True)


def draft():
    return dict(id="T1", title="测试任务", type="问卷调研", owner="QA", start=DAY, end=DAY, payout=DAY,
                reminders=[], audience=["P1"], groups=["g1"], notices={"g1": "发布公告"}, exempt=[],
                parts=[dict(name="反馈", min=2, base=50, bonus=25)], responses=[], status="待发布", archive=False)


def answer():
    return dict(pid="P1", part=0, count=2, text="合成反馈", grade="待复核", receivedOn=DAY)


def item():
    return dict(pid="P1", amount=75, expected=75, base=50, bonus=25, other=0, skip=False, reason="", fail="",
                title="测试任务", ori="100001(3018)",
                breakdown=[dict(tid="T1", name="测试任务 · 反馈", reason="优秀", amount=75)])


def history():
    return dict(tid="T1", title="测试任务", kind="task", date=DAY, amount=0,
                excellent=True, valid=True, groups=["g1"], completedOn=DAY)


class TaskValidationTest(unittest.TestCase):
    def setUp(self):
        self.saved = {"players": [person()], "tasks": [], "batches": []}
        self.state = deepcopy(self.saved)
        self.state["tasks"].append(draft())
        self.advance()

    @property
    def task(self):
        return self.state["tasks"][0]

    @property
    def batch(self):
        return self.state["batches"][0]

    def advance(self):
        validate_tasks(self.saved, self.state)
        self.saved = deepcopy(self.state)

    def reject(self):
        with self.assertRaises(ValueError):
            validate_tasks(self.saved, self.state)
        self.state = deepcopy(self.saved)

    def publish(self):
        self.task.update(status="进行中", groupSnapshot={"P1": ["g1"]}, publishedOn=DAY)
        self.advance()

    def review(self, count=2):
        self.publish()
        self.task["responses"].append({**answer(), "count": count})
        self.advance()
        self.task.update(status="待标注", closedOn=DAY)
        self.advance()
        self.task["responses"][0].update(grade="优秀", qrBy="QA")
        self.advance()

    def settle(self, count=2):
        self.review(count)
        self.task.update(status="待结算", reviewedOn=DAY)
        row = history()
        if count < 2:
            row.update(excellent=False, valid=False)
        self.state["players"][0]["history"].append(row)
        self.advance()

    def prepare(self, bid="B0001"):
        self.task.update(status="待发放")
        self.state["batches"].insert(0, dict(id=bid, tids=["T1"], items=[item()],
                                             excluded=[], date=DAY, status="待发放"))

    def pay(self):
        self.task.update(status="已完成")
        self.batch.update(status="已发放", paidOn=DAY)
        self.state["players"][0]["history"].insert(
            0, dict(tid="T1", title="测试任务", kind="reward", date=DAY, amount=75,
                    excellent=None, valid=None, groups=["g1"], bid=self.batch["id"]))

    def test_happy_path_claim_locks_and_duplicate_payment(self):
        self.settle()
        self.prepare()
        self.advance()
        self.batch["items"][0].update(amount=9999)
        self.reject()
        self.state["batches"].append({**self.batch, "id": "B0002"})
        self.reject()
        self.pay()
        self.advance()
        self.batch["status"] = "已作废"
        self.reject()
        self.state["players"][0]["history"][0]["amount"] += 1
        self.reject()
        self.state["batches"] = []
        self.reject()

    def test_empty_and_partial_drafts_must_be_complete_when_published(self):
        self.task.update(owner="", note="", line="", start="", end="", groups=[], audience=[], notices={},
                         title="", type="社群活动", payout="")
        self.advance()
        self.task.update(start=DAY)
        self.advance()
        self.task.update(start="", end=DAY)
        self.advance()
        self.task.update(start=DAY, groups=["g1"], audience=["P1"], title="活动", notices={"g1": "公告"})
        self.advance()
        for fields in ({"title": ""}, {"title": "未命名任务"}, {"start": ""}, {"end": ""}, {"groups": []},
                       {"audience": []}, {"notices": {}}, {"notices": {"g1": " "}}, {"groupSnapshot": {}}):
            with self.subTest(fields=fields):
                self.task.update(status="进行中", groupSnapshot={"P1": ["g1"]}, publishedOn=DAY)
                self.task.update(fields)
                self.reject()
        self.publish()

    def test_publish_rejects_fallback_title_and_unresolved_final_notices_only(self):
        self.task.update(type="社群活动", title="未命名活动")
        self.advance()
        with self.assertRaisesRegex(ValueError, "名称"):
            self.publish()
        self.state = deepcopy(self.saved)
        for marker in ("【问卷链接】", "[问卷链接]"):
            self.task.update(type="问卷调研", title="新手问卷", notices={"g1": "Survey " + marker},
                             localizations={"en": {"text": "Survey " + marker, "link": ""}})
            self.advance()
            with self.assertRaisesRegex(ValueError, "问卷链接"):
                self.publish()
            self.state = deepcopy(self.saved)
        self.task["notices"]["g1"] = "Survey https://example.test/answer"
        self.advance()
        self.publish()

    def test_existing_live_task_with_legacy_notice_still_accepts_feedback(self):
        self.publish()
        # Simulate an already published snapshot from before the stricter checks.
        self.task.update(title="未命名活动", type="社群活动", notices={"g1": "旧公告 [问卷链接]"})
        self.saved = deepcopy(self.state)
        self.task["responses"].append(answer())
        self.advance()

    def test_draft_metadata_and_group_links_are_checked_before_publication(self):
        self.task.update(urgent=True, line="体验", requesterId="ou_test", owner="测试人",
                         surveyLinks={"g1": "https://example.test/?lang=en"})
        self.advance()
        for fields in ({"urgent": 1}, {"type": "社群活动"}, {"owner": 42}, {"line": {}},
                       {"end": "2026-12-12"}, {"start": "2026-12-35"}, {"groups": ["unknown"]},
                       {"notices": {"g1": 1}}, {"requesterId": "<invalid>"}, {"parts": []},
                       {"surveyLinks": {"g1": ""}}, {"surveyLinks": {"g2": "https://example.test"}},
                       {"surveyLinks": {"g1": "javascript:bad"}}, {"surveyLinks": None}):
            with self.subTest(fields=fields):
                self.task.update(fields)
                self.reject()
        self.publish()
        self.task["surveyLinks"] = {}
        self.reject()

    def test_delete_is_a_single_irreversible_change_that_preserves_history(self):
        self.settle()
        for fields in ({"deleted": 1}, {"deleted": True, "responses": []}, {"deleted": True, "title": "改名"}):
            self.task.update(fields)
            self.reject()
        self.task.update(deleted=True)
        self.state["players"][0]["history"][0]["date"] = "2026-12-19"
        self.reject()
        self.task["deleted"] = True
        self.advance()
        self.task["deleted"] = False
        self.reject()
        del self.task["deleted"]
        self.reject()
        self.task["responses"][0]["text"] = "改动"
        self.reject()
        self.prepare()
        self.reject()
        self.state["tasks"].append({**draft(), "id": "T2", "deleted": True})
        self.reject()

    def test_pending_batch_can_pay_deleted_source_but_cannot_edit_it(self):
        self.settle()
        self.prepare()
        self.advance()
        self.task["deleted"] = True
        self.advance()
        self.task["status"] = "已完成"
        self.reject()
        self.pay()
        self.task["deleted"] = False
        self.reject()
        self.pay()
        self.advance()
        self.assertTrue(self.task["deleted"])
        self.assertEqual(self.state["players"][0]["history"][0]["amount"], 75)
        self.state["players"][0]["history"][0]["amount"] = 99
        self.reject()

    def test_pending_batch_can_void_deleted_source_but_no_new_claim(self):
        self.settle()
        self.prepare()
        self.advance()
        self.task["deleted"] = True
        self.advance()
        self.batch["status"] = "已作废"
        self.task["status"] = "待结算"
        self.advance()
        self.prepare("B0002")
        self.reject()

    def test_can_hide_a_completed_task_without_erasing_a_payment(self):
        self.settle()
        self.prepare()
        self.advance()
        self.pay()
        self.advance()
        self.task["deleted"] = True
        self.advance()
        self.state["players"][0]["history"].pop(0)
        self.reject()
        self.state["tasks"] = []
        self.reject()

    def test_localizations_are_optional_and_locked_on_publication(self):
        self.task["localizations"] = {
            "zh": {"text": "内部原文", "link": ""},
            "en": {"text": "Survey", "link": "https://example.test/en?task=1#start"},
            "id": {"text": "Survei", "link": "https://example.test/id"},
        }
        self.advance()
        self.task["localizations"]["id"]["text"] = "Survei pemain"
        self.advance()
        self.publish()
        self.task["localizations"]["en"]["link"] = "https://example.test/new"
        self.reject()
        del self.task["localizations"]
        self.reject()

    def test_invalid_task_localizations(self):
        row = {"text": "测试", "link": ""}
        for copies in (None, [], {"fr": row}, {"en": {}}, {"id": "text"}, {"zh": {**row, "extra": "x"}},
                       {"en": {**row, "text": 2}}, {"en": {**row, "text": "长"*8001}}):
            with self.subTest(locales=type(copies).__name__):
                self.task["localizations"] = copies
                self.reject()
        for link in (None, "javascript:alert(1)", "https:", "https://", "//example.test/a",
                     "https://example.test/a b", "https://[invalid", "https://example.test:65536",
                     "https://example.test/"+"a"*2048):
            with self.subTest(link=str(link)[:40]):
                self.task["localizations"] = {"id": {**row, "link": link}}
                self.reject()

    def test_controlled_void_reopens_sources_only_once(self):
        self.settle()
        self.prepare()
        self.advance()
        self.batch.update(status="已作废")
        self.reject()
        self.batch.update(status="已作废")
        self.task.update(status="待结算")
        self.advance()
        self.prepare("B0002")
        self.advance()
        self.pay()
        self.advance()

    def test_forged_amount_fails_before_lock(self):
        self.settle()
        for change in ({"amount": 123}, {"ori": "9(2)"}, {"base": True}, {"other": 1},
                       {"breakdown": []}, {"amount": -1}, {"expected": 10}):
            with self.subTest(change=change):
                self.prepare()
                self.batch["items"][0].update(change)
                self.reject()
        self.task.update(status="已完成")
        self.reject()

    def test_live_task_deadline_can_move_without_changing_collection(self):
        self.task.update(end="2026-12-23", remind="2026-12-21", payout="2026-12-25")
        self.publish()
        self.task["responses"].append(answer())
        self.advance()
        published = deepcopy(self.task)
        self.task.update(end="2026-12-24")
        self.advance()
        self.task.update(end=DAY, remind=DAY)
        self.advance()
        self.assertEqual(self.task, {**published, "end": DAY, "remind": DAY})
        self.task.update(status="待标注", closedOn=DAY)
        self.advance()
        self.task.update(end="2026-12-22")
        self.reject()

    def test_deadline_edit_is_isolated_and_respects_date_constraints(self):
        self.task.update(end="2026-12-23", remind="2026-12-21", payout="2026-12-25")
        self.publish()
        for fields in ({"end": "2026-12-26"}, {"end": "2026-12-16", "remind": "2026-12-16"},
                       {"end": "2026-12-20"}, {"end": "2026-12-20", "remind": DAY},
                       {"end": "2026-12-22", "remind": "2026-12-22"},
                       {"end": "2026-12-22", "responses": [answer()]},
                       {"end": "2026-12-22", "exempt": ["P1"], "excuses": {"P1": "请假"}},
                       {"end": "2026-12-22", "start": "2026-12-18"},
                       {"end": "2026-12-22", "notices": {"g1": "替换公告"}}):
            with self.subTest(fields=fields):
                self.task.update(fields)
                self.reject()
        self.task["responses"].append(answer())
        self.advance()
        self.task.update(end="2026-12-22", status="待标注", closedOn=DAY)
        self.reject()

    def test_deadline_edit_excludes_events_and_operations(self):
        for kind in ("社群活动", "运营事务"):
            with self.subTest(kind=kind):
                self.task.update(type=kind, status="进行中", end="2026-12-23", payout="")
                self.saved = deepcopy(self.state)
                self.task.update(end="2026-12-22")
                self.reject()

    def test_feedback_integrity_and_lock(self):
        self.publish()
        self.task["responses"] = [answer(), answer()]
        self.reject()
        self.task["responses"] = [{**answer(), "part": True}]
        self.reject()
        self.task["responses"] = [{**answer(), "pid": "P2"}]
        self.reject()
        self.task.update(exempt=["P1"], excuses={"P1": "请假"}, responses=[answer()])
        self.reject()
        self.task.update(parts=[dict(name="反馈", min=1, base=5000, bonus=500)])
        self.reject()
        self.task["responses"] = [answer()]
        self.advance()
        self.task.update(status="待标注")
        self.advance()
        self.task.update(status="待结算")
        self.reject()
        self.task["responses"][0]["text"] = "替换原文"
        self.reject()

    def test_fails_when_missing_history_or_payment_identity_changed(self):
        self.settle()
        self.prepare()
        self.advance()
        self.pay()
        self.state["players"][0]["history"].pop(0)
        self.reject()
        self.state["players"][0]["active"] = False
        self.advance()
        self.pay()
        self.reject()
        self.state["players"][0].update(active=True, ori="100002(3019)")
        self.advance()
        self.pay()
        self.reject()

    def test_no_payout_below_threshold(self):
        self.settle(1)
        self.prepare()
        self.reject()
        self.task.update(status="已完成")
        self.advance()

    def test_explicit_extra_and_manual_exclusion(self):
        self.settle()
        self.state["players"].append(person("P2", "202(5001)"))
        self.advance()
        self.prepare()
        row = self.batch["items"].pop()
        row.update(reason="人工排除", skip=True, amount=0)
        self.batch["excluded"].append(row)
        self.batch["items"].append(
            dict(pid="P2", base=0, bonus=0, other=25, note="协助", skip=False, expected=25,
                 amount=25, ori="202(5001)", title="协助", fail="", reason="",
                 breakdown=[dict(name="其他奖励", amount=25, reason="协助")]))
        self.advance()
        self.task.update(status="已完成")
        self.batch.update(status="已发放", paidOn=DAY)
        self.state["players"][1]["history"].append(
            dict(tid="", bid="B0001", date=DAY, amount=25, title="协助", kind="reward", groups=["g1"]))
        self.advance()

    def test_cannot_forge_or_omit_review_history(self):
        self.review()
        self.task.update(status="待结算")
        self.reject()
        self.task.update(status="待结算", reviewedOn=DAY)
        self.reject()
        self.task.update(status="待结算", reviewedOn=DAY)
        self.state["players"][0]["history"].append({**history(), "groups": ["wa"]})
        self.reject()

    def test_history_preserves_account_and_source(self):
        self.settle()
        self.prepare()
        self.advance()
        for field, value in [("title", "其他事项"), ("amount", 76), ("groups", ["wa"]), ("demo", True)]:
            with self.subTest(field=field):
                self.pay()
                self.state["players"][0]["history"][0][field] = value
                self.reject()

    def test_can_import_read_only_schedule_but_cannot_inject_a_live_task(self):
        archive = dict(id="H1", title="旧排期", groups=["g1"], status="已完成", start=DAY, end=DAY,
                       archive=True, responses=[], parts=[], audience=[])
        self.state["tasks"].append(archive)
        self.state["players"][0]["history"] = [
            dict(tid="H1", kind="task", date=DAY, valid=True, title="旧排期", amount=0),
            dict(tid="H1", kind="reward", date=DAY, title="旧排期", amount=25),
        ]
        self.advance()
        self.state["tasks"][-1]["deleted"] = True
        self.reject()
        self.state["tasks"][-1]["title"] = "伪造"
        self.reject()
        self.state["tasks"].append({**draft(), "id": "T9", "status": "已完成"})
        self.reject()


if __name__ == "__main__":
    unittest.main()
