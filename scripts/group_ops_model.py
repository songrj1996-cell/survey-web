"""Opt-in bridge for a loopback-only group sandbox. Never starts the platform app."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys


def enable_translation(app, env_file):
    """Only the server operator specifies a configuration file, never the client."""
    from app.core import config
    path = Path(env_file).resolve(strict=True)
    if not config.GROUP_OPS_SANDBOX or not path.is_file():
        raise ValueError("请在隔离的群组工作台指定平台模型配置")
    # No credential, report, user login or network permission enters the RAM server.
    async def complete(messages, **options):
        timeout = min(config.GROUP_RUN_TIMEOUT_SECONDS, options.get("timeout_seconds") or 120)
        payload = {"messages": messages, "options": options}
        return await asyncio.to_thread(_invoke, path, payload, timeout)

    app.state.group_ops_translator = complete


def _invoke(path, payload, timeout):
    # Pass masked copy via pipes, never process arguments, logs or files.
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    try:
        worker = Path(__file__).resolve()
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(worker), str(path)],
            input=json.dumps(payload, ensure_ascii=False).encode(), stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, shell=False, timeout=timeout, env=env, cwd=worker.parent,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError from None
    if result.returncode or not result.stdout:
        raise RuntimeError("平台公告翻译未返回结果")
    return result.stdout.decode("utf-8")


def _no_file_output(event, args):
    if event == "open" and args[2] & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_TRUNC):
        raise PermissionError("翻译进程不写入文件")


def _worker(path):
    sys.addaudithook(_no_file_output)
    from dotenv import dotenv_values
    root = Path(__file__).resolve().parents[1]
    if (root / ".env").exists():
        raise ValueError("请使用独立测试工作树")
    # Load only the platform connector. Model selection comes from the isolated server.
    settings = dotenv_values(path, interpolate=False)
    for name in ("LLM_API_BASE", "LLM_API_KEY"):
        if settings.get(name):
            os.environ[name] = settings[name]
    if not os.environ.get("LLM_API_KEY", "").strip() or not os.environ.get("LLM_API_BASE", "").startswith("https://"):
        raise ValueError("平台模型尚未配置")
    os.environ.update(DATA_DIR=str(Path.cwd()), GROUP_OPS_SANDBOX="true",
                      FEISHU_LOGIN_REQUIRED="false", LLM_MODEL_CATALOG_SYNC_ENABLED="false")
    sys.path.insert(0, str(root))
    from app.core import config
    from app.core.llm_context import bind_llm_api_key
    from app.integrations.group_ops_model import platform_completion

    payload = json.loads(sys.stdin.buffer.read())
    with bind_llm_api_key(config.LLM_API_KEY):
        answer = asyncio.run(platform_completion(payload["messages"], **payload["options"]))
    sys.stdout.buffer.write(answer.encode("utf-8"))


if __name__ == "__main__":
    _worker(sys.argv[1])
