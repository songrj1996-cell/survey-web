# survey-web 项目规则

## 必读文件

开始任何任务前，必须先阅读并遵守：

- `harness-workbench/RULES.md`
- `harness-workbench/ARCHITECTURE.md`

`RULES.md` 是本项目的行为准则，`ARCHITECTURE.md` 是理解系统运行方式和模块边界的参考。

**本文件只是入口摘要。若本文件与 `RULES.md` 的表述不一致，一律以 `RULES.md` 为准。**

---

## 群组协作分支补充规则（仅在 collab/group-management 及其子分支生效）

1. 开始任务前必须额外阅读并遵守 `docs/群组模块协作说明.md`。
2. 仅修改群组管理专属模块文件，禁止修改或删除问卷分析、访谈报告、评论分析等其他业务模块；共享底座文件（`app/main.py`、`static/index.html`、`static/js/features/nav.js`、`static/style.css`、`app/core/config.py`、`app/core/feature_permissions.py`、`app/services/auth.py`、`requirements.txt`、`deploy.sh`）默认不动，确需修改须先明确说明并获同意。
3. 所有改动保留在 `collab/group-management` 协作线内，禁止尝试推送、重置或合入 `main`（不适用 `RULES.md` 第十五节的本地合入主干步骤）；阶段完成后通过 GitHub Pull Request 提交仓库管理员审批。
4. 本地启动调试优先使用 `python scripts/run_group_operations.py`（隔离沙箱、目录无 `.env`），不触碰真实 `data/`；提 PR 前运行 `python scripts/check_boundaries.py`、`python -m compileall app` 与 `python scripts/verify_group_workflow.py`。

---

## 执行摘要

- **先看授权的结果和边界。** 只读请求不进入开发；只启动就仅做隔离核查、启动和可访问性检查，交付地址即停。不要找问卷、上传或代跑模型。
- **一批授权只确认一次。** 用户明确指出的行动，以及已批准的操作类别，依其边界执行，不逐文件、逐测试或换轮重问；未批准的类别或目标不能自行加入。见 `RULES.md` 第一至四节。
- **无关事项不做、不追加待办。** 只有不扩大范围就无法交付时，才把必要决策合并问一次；并继续其他已授权事项。共享文件只改目标组件，交付前逐块复核差异。
- **保留高风险操作的单独授权。** 真实数据操作、破坏性清理、新依赖、受控 Git 写操作、部署等，按 `RULES.md` 对应条款；不要把普通开发或清理指令当作真实数据授权。
- **开始、恢复和结束都核对状态。** 开发继续使用项目规定的独立分支与工作树；压缩或中断不改变授权。报告已做的验证，影响报告链路时分别说明质量和生成速度。详见 `RULES.md` 第七、十一、十五节。

---

## Python 环境与验证

本机可用的 Python 环境：

- `python`：可用，当前为 Python 3.14.3。
- `uv`：可用。

不要使用：

- `python3`
- `conda`
- `.venv/`：该虚拟环境已废弃，指向的 Python 3.10 已不存在。

验证约定：

- 后端边界检查命令固定为：`python scripts/check_boundaries.py`
- Python 语法检查优先使用：`python -m compileall app`
- 如果 Codex 沙箱里 `python` 无法运行，不要反复尝试 `.venv`、`python3`、`conda` 或下载新的解释器；改为做静态检查（例如 diff/read-back/语法层面的人工检查），并在最终说明中明确写出“未运行 Python 验证”的原因。
