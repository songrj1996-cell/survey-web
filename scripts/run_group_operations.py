"""Start a fresh, loopback-only acceptance instance. Never use an existing data directory."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def _offline(event, args):
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in {"127.0.0.1", "::1"}:
        raise PermissionError("独立测试实例禁止外部连接")
    if event == "socket.getaddrinfo" and args[0] not in (None, "localhost", "::1", "127.0.0.1"):
        raise PermissionError("独立测试实例禁止外部解析")


def isolate():
    if (ROOT / ".env").exists():
        raise SystemExit("请在不含 .env 的独立测试工作树运行。")
    folder = Path(tempfile.mkdtemp(prefix="survey-group-ops-")).resolve()
    os.chdir(folder)
    sys.path.insert(0, str(ROOT))
    for key in list(os.environ):
        if key == "GROUP_OPS_TEST_BROWSER":
            continue
        if key.startswith(("LLM_", "FEISHU_", "GOOGLE_FORMS_", "INTERVIEW_", "RESEARCH_ASSET_", "GROUP_OPS_")):
            del os.environ[key]
    os.environ.update(DATA_DIR=str(folder / "data"), FEISHU_LOGIN_REQUIRED="false",
                      GROUP_OPS_SANDBOX="true", LLM_MODEL_CATALOG_SYNC_ENABLED="false",
                      GOOGLE_FORMS_QUALITATIVE_ENABLED="false", FEISHU_WIKI_AUTO_UPDATE_ENABLED="false")
    sys.addaudithook(_offline)
    from app.core import config
    if not config.GROUP_OPS_SANDBOX or Path(config.DATA_DIR).resolve() != folder / "data":
        raise SystemExit("未能隔离测试数据")
    return folder


def initialize_sample():
    from app.core.time_utils import beijing_now
    from app.services import group_operations as service
    from app.services.group_ops_validation import validate_state, SECTIONS
    from app.storage import group_workflow as store
    from group_operations_sample import sample_state

    sample = sample_state(beijing_now().date())
    validate_state(service.empty_state(), sample, {key: sample[key] for key in SECTIONS})
    doc = service._fresh()
    doc.update(state=sample, version=1)
    store.create("operations", service.SHARED_ID, doc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8896, type=int)
    parser.add_argument("--empty", action="store_true", help="从空名单开始")
    parser.add_argument("--local-contacts", action="store_true", help="使用本机飞书 CLI 账号按姓名搜索内部联系人")
    parser.add_argument("--translation-env", type=Path, help="仅在手动点击公告翻译时使用指定的平台模型配置文件")
    parser.add_argument("--check", choices=("workspace", "tasks", "crew"), help="运行对应无头浏览器验收后退出")
    args = parser.parse_args()
    if args.check and (args.local_contacts or args.translation_env):
        parser.error("自动验收仅使用模拟联系人和模拟翻译")
    if args.translation_env:
        args.translation_env = args.translation_env.resolve(strict=True)
    folder = isolate()
    if not args.empty and args.check != "workspace":
        initialize_sample()
    from app.main import app
    app.state.allow_local_contacts = args.local_contacts
    if args.translation_env:
        from group_ops_model import enable_translation
        enable_translation(app, args.translation_env)
    import uvicorn
    print(f"Test directory: {folder}", flush=True)
    print(f"http://127.0.0.1:{args.port}/#group/home", flush=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, access_log=False))
    if not args.check:
        server.run()
        return
    import subprocess
    import threading
    import time
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(150):
            if server.started or not thread.is_alive():
                break
            time.sleep(.1)
        if not server.started:
            raise SystemExit("独立测试实例启动失败，请核对端口")
        subprocess.run(["node", str(ROOT / "tests" / f"group_operations_{args.check}_ui.cjs"),
                        str(args.port)], check=True, timeout=180)
    finally:
        server.should_exit = True
        thread.join(timeout=10)


if __name__ == "__main__":
    main()
