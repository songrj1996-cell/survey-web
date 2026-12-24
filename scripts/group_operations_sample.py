"""Generate fictional data for independent group-operations acceptance. No roster reads."""
from datetime import timedelta

from app.services.group_operations import empty_state
from app.services.group_ops_validation import GROUPS


def sample_state(today):
    def day(delta):
        return (today + timedelta(days=delta)).isoformat()

    state = empty_state()
    state["crewBaseCounts"] = dict(zip(GROUPS, (117, 118, 96, 110)))
    for k, (gid, count) in enumerate(state["crewBaseCounts"].items()):
        state["rules"][k].update(chatMin=None if gid == "wa" else 10, monthly=10)
        for n in range(count + 127):
            i = len(state["players"]) + 1
            active = n < count
            chat = n % 18 if n % 19 else None
            uid = f"{8000000 + i}(3018)"
            channel = ("WA-" if gid == "wa" else "DC-") + f"{i:04}"
            history = []
            if active and n % 13:
                for period in range(3):
                    ago = 6 + 14 * period
                    for part in range(2 + int(n % 3 == 1)):
                        if (n + period + part) % 7 == 0:
                            continue
                        valid = (n + period + part) % 5 != 0
                        excellent = valid and (n + period + part) % 4 == 1
                        title = ["英雄手感反馈", "排位体验", "活动意见"][part]
                        entry = dict(date=day(-ago), title=title, groups=[gid], tid=f"past{period*3+part+1}")
                        history.append(dict(entry, kind="task", valid=valid, excellent=excellent, amount=0))
                        if valid:
                            history.append(dict(entry, kind="reward", valid=None, excellent=None,
                                                amount=150 if excellent else 50))
            state["players"].append(dict(
                id=f"P{i:04}", name=f"测试玩家 {i:04}", active=active, groups=[gid],
                joined=day(-190 - n) if n else day(-5), channel=channel, ori=uid,
                chat=chat, groupChats={gid: chat}, count=n % 4, history=history, changes=[],
                batch="", updated=n % 6 != 0, device=("安卓", "iOS")[n % 2],
                adv=n % 5 != 0, test=str(9000000 + i) if n % 5 else "",
                region=("PH", "MY", "ID", "SG")[n % 4], lane=("打野", "对抗路", "游走")[n % 3],
                rank=("传奇", "神话", "史诗")[n % 3], heroes="测试英雄", note="",
                gender=("男", "女", "")[n % 3], ageBand=("18–24", "25–34")[n % 2]))
        for step, status in enumerate(("待筛选", "待邀请", "已邀请")):
            state["recruits"].append(dict(id=f"RD{k}{step}", gid=gid, status=status, date=day(-1),
                                          note="游戏内招募", channel=f"sample-{k}{step}", region="ID",
                                          ori=f"71000{k}{step}(3018)", name=f"测试候选人 {k}{step}"))
        p = next(p for p in state["players"] if gid in p["groups"])
        state["cases"].append(dict(id=f"C00{k+1}", gid=gid, pid=p["id"], date=day(-k),
                                   reason="任务重复提交，核对参与记录", status="待处理" if k < 2 else "已警告"))
        state["notes"].setdefault(day(-6), {})[gid] = {
            "topic": "部分玩家希望调整截止时间。", "focus": "核查首周活跃情况。",
            "plan": "提前发布下期排期。", "action": "", "private": "", "player": "", "profile": ""}
        for offset in range(5):
            state["weekly"].setdefault(day(-6 - 7 * offset), {"chatLimit": 10})[gid] = [
                {"pid": p["id"], "valid": (j + offset) % 5, "chat": (j * 3 + offset) % 27}
                for j, p in enumerate(state["players"]) if p["active"] and gid in p["groups"]]
    ue = ["g1", "g2", "wa"]
    for no, title, typ, gs, start, end, status, labels in [
        (1, "S43 英雄手感反馈", "长期反馈", list(GROUPS), -1, 7, "进行中", ["英雄手感"]),
        (2, "悟空与新英雄体验", "体验测试", ["hero"], -6, 0, "待标注", ["悟空", "新英雄"]),
        (3, "双玩法体验", "体验测试", ue, -6, -1, "待结算", ["玩法 A", "玩法 B"]),
        (4, "新人 5v5 友谊赛", "社群活动", ["g1", "wa"], -2, 2, "进行中", ["报名并参赛"]),
        (5, "新赛季排位体验调研", "问卷调研", ue, 1, 5, "待发布", ["首周排位体验"]),
    ]:
        eligible = [p for p in state["players"] if p["active"] and p["groups"][0] in gs]
        if no == 4:
            eligible = eligible[:30]
        audience = [p["id"] for p in eligible]
        parts = [dict(name=name, min=1, base=50, bonus=100) for name in labels]
        rows = []
        if no != 5:
            for j, p in enumerate(eligible[:len(eligible)*2//3]):
                for index, part in enumerate(parts):
                    grade = "待复核" if no == 2 and j == 0 else ("优秀" if j % 3 else "有效")
                    rows.append(dict(pid=p["id"], part=index, count=1 + j % 5, grade=grade,
                                     text="入口提示有点小，希望能更容易找到。" if j % 2 else "连续对局时切换顺畅。"))
                if no == 3:
                    p["history"].insert(0, dict(kind="task", tid="T003", title=title, groups=p["groups"][:],
                                                date=day(1), valid=True, excellent=bool(j % 3), amount=0))
        state["tasks"].append(dict(id=f"T00{no}", title=title, type=typ, groups=gs, owner="测试运营",
                                   line="社群" if no == 4 else "战场", start=day(start), end=day(end),
                                   remind=day(end - 1), payout=day(max(1, end + 1)), status=status,
                                   parts=parts, audience=audience, exempt=[], responses=rows, archive=False,
                                   groupSnapshot={p["id"]: p["groups"][:] for p in eligible},
                                   notices={gid: title + " · 请于 " + day(end) + " 前提交反馈。" for gid in gs},
                                   note="独立验收用合成任务"))
    for i in range(44):
        stamp = day(-6 - (i // 3 * 14 if i < 9 else 45 + i))
        title = ["英雄手感反馈", "排位体验", "活动意见"][i % 3]
        state["tasks"].append(dict(id=f"H{i+1}", title=title, line="战场", type="问卷调研",
                                   owner="测试运营", groups=list(GROUPS), start=stamp, end=stamp, remind="",
                                   payout="", status="已完成", parts=[], audience=[], exempt=[], responses=[],
                                   notices={}, archive=True, note="历史排期示例"))
    return state
