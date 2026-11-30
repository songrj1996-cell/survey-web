"""Offline unittest entry point for the quick report replacement."""
import argparse
import hashlib
import importlib.abc
import json
import os
from pathlib import Path
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
import unittest


ROOT = Path(__file__).resolve().parents[1]
RUN_ROOT = ROOT / ".verification" / "quick-postwrite-replacement"


class RejectProductionEntrypoint(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"app.main", "server"}:
            raise ImportError(f"Production startup is disabled in offline verification: {fullname}")


def is_under(path, root):
    return path == root or root in path.parents


def install_guard(run):
    """Limit Python writes to the run folder and reject outbound connections."""
    repo_data = ROOT / "data"
    workspace_roots = tuple(
        Path(p).resolve() for p in (ROOT.parents[2], ROOT.parents[3] / "Desktop")
    )

    def check(path, *, write=False):
        if isinstance(path, int) or path is None:
            return
        resolved = Path(str(Path(os.fsdecode(path)).resolve()).removeprefix("\\\\?\\"))
        if is_under(resolved, run):
            return
        if write:
            if resolved == Path(os.devnull).resolve():
                return
            raise RuntimeError(f"Write outside validation root: {resolved}")
        if is_under(resolved, repo_data) or (
            any(is_under(resolved, root) for root in workspace_roots)
            and any(part.casefold() == "data" or part.casefold() == ".env"
                    for part in resolved.parts)
        ):
            raise PermissionError(f"Real app data or environment is unavailable: {resolved}")

    def audit(event, args):
        if event == "open":
            path, mode, flags = args
            writes = flags is not None and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            check(path, write=writes)
        elif event in {"os.listdir", "os.scandir"}:
            check(args[0])
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.utime"}:
            check(args[0], write=True)
        elif event in {"os.rename", "shutil.copyfile", "os.link", "os.symlink"}:
            check(args[0], write=event != "shutil.copyfile")
            check(args[1], write=True)
        elif event in {"socket.connect", "socket.bind"}:
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in {"127.0.0.1", "::1"}:
                raise PermissionError("Offline verification allows loopback only")
        elif event == "socket.getaddrinfo" and args[0] not in {None, "127.0.0.1", "::1", "localhost"}:
            raise PermissionError("External DNS is disabled for offline verification")

    sys.addaudithook(audit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="+", help="unittest module, class or method names")
    args = parser.parse_args()
    if any(not name.startswith("tests.") for name in args.tests):
        parser.error("Only explicitly named project tests may run here")
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=RUN_ROOT)).resolve()
    cwd, data, temporary = (run / name for name in ("cwd", "data", "tmp"))
    for folder in (cwd, data, temporary):
        folder.mkdir()
    for key in tuple(os.environ):
        normalized = key.upper()
        if normalized.startswith(("LLM_", "POSTWRITE_", "FEISHU_", "GOOGLE_FORMS_", "INTERVIEW_V2_", "RESEARCH_ASSET_")) or normalized.endswith(("_API_KEY", "_TOKEN", "_SECRET")):
            os.environ.pop(key)
    os.environ.update(DATA_DIR=str(data), TMPDIR=str(temporary), TEMP=str(temporary),
                      TMP=str(temporary), PYTHON_DOTENV_DISABLED="1", PYTHONDONTWRITEBYTECODE="1",
                      PYTHONUTF8="1", QUICK_VERIFICATION_ROOT=str(run))
    sys.dont_write_bytecode = True
    tempfile.tempdir = str(temporary)
    sys.path.insert(0, str(ROOT))
    sys.meta_path.insert(0, RejectProductionEntrypoint())
    os.chdir(cwd)
    import dotenv
    dotenv.load_dotenv = lambda *args, **kwargs: False
    install_guard(run)
    hashes = {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for folder in ("app", "static")
        for path in sorted((ROOT / folder).rglob("*"))
        if path.is_file() and path.suffix in {".py", ".js", ".html", ".css"}
    }
    output = run / "unittest.log"
    with output.open("w", encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
        suite = unittest.defaultTestLoader.loadTestsFromNames(args.tests)
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    manifest = {
        "requested": args.tests, "test_count": result.testsRun, "failures": len(result.failures),
        "errors": len(result.errors), "skipped": len(result.skipped),
        "source_sha256": hashes, "data_dir": str(data), "working_directory": str(cwd),
        "outputs": sorted(str(path.relative_to(run)) for path in run.rglob("*") if path.is_file()),
    }
    (run / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    print(f"{result.testsRun} tests, {len(result.failures)} failures, {len(result.errors)} errors, {len(result.skipped)} skipped")
    print(output)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
