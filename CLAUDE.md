# survey-web 项目规则

## 完整规则

完整的行为准则在 [harness-workbench/RULES.md](harness-workbench/RULES.md)，开始任何任务前必须先读这个文件。

**本文件只是入口摘要。若本文件与 `RULES.md` 的表述不一致，一律以 `RULES.md` 为准。**

---

## 群组协作分支补充规则（仅在 collab/group-management 及其子分支生效）

1. 开始任务前必须额外阅读并遵守 `docs/群组模块协作说明.md`。
2. 仅修改群组管理专属模块文件，禁止修改或删除问卷分析、访谈报告、评论分析等其他业务模块；共享底座文件（`app/main.py`、`static/index.html`、`static/js/features/nav.js`、`static/style.css`、`app/core/config.py`、`app/core/feature_permissions.py`、`app/services/auth.py`、`requirements.txt`、`deploy.sh`）默认不动，确需修改须先明确说明并获同意。
3. 所有改动保留在 `collab/group-management` 协作线内，禁止尝试推送、重置或合入 `main`（不适用 `RULES.md` 第十五节的本地合入主干步骤）；阶段完成后通过 GitHub Pull Request 提交仓库管理员审批。
4. 本地启动调试优先使用 `python scripts/run_group_operations.py`（隔离沙箱、目录无 `.env`），不触碰真实 `data/`；提 PR 前运行 `python scripts/check_boundaries.py`、`python -m compileall app` 与 `python scripts/verify_group_workflow.py`。

---

## 最关键的几条（必须记住）

### 1. 改动前必须确认

新增、编辑、删除或重命名任何文件前，按 [harness-workbench/RULES.md](harness-workbench/RULES.md) 第一节的要求向用户说明并取得明确同意；同一方案批准后，在方案范围内不重复确认。授权分档（0 档免审批 / 1 档方案一次批准 / 2 档每次单独批准）也见该节。

### 2. 发现问题只报告，不擅自修改

阅读或修改代码时发现的任何额外问题（bug、不一致、可优化之处），只能告知用户，不能自行修改。

### 3. 改动范围严格等于用户要求

用户说改 A，只改 A。不做任何未被要求的额外改动，无论理由多充分。

### 4. data/ 目录禁止删除、清空或覆盖

`data/` 下存放运行时真实数据，任何情况下不得删除、清空或覆盖其中的文件和目录。

### 5. 密钥和配置只走 .env + config.py

不在任何代码文件中硬编码 API Key、服务地址或敏感配置。

---

## 项目架构参考

系统全景图见 [harness-workbench/ARCHITECTURE.md](harness-workbench/ARCHITECTURE.md)。
