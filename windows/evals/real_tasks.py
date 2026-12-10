"""Real bug fixes from open-source projects, SWE-bench style.

Each task starts from the commit before a real fix (exported without git history), the prompt describes the bug
like an issue report, and the check drops in the test files from the real fix and requires the tests that the fix
made pass (and those that already passed) to pass. Tasks are listed in real_tasks.json; the project clones and a
venv with pytest live in SWE_ROOT (default %USERPROFILE%\\local-ai\\swe, made by real_mine.py).
"""
import io
import json
import os
import subprocess
import tarfile
import xml.etree.ElementTree as ET
from pathlib import Path

SWE_ROOT = Path(os.environ.get("SWE_ROOT") or Path.home() / "local-ai" / "swe")
VENV_PY = SWE_ROOT / "venv" / "Scripts" / "python.exe"
LIMIT = 1800


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout


def export(repo, commit, dest):
    with tarfile.open(fileobj=io.BytesIO(git(repo, "archive", "--format=tar", commit))) as tar:
        tar.extractall(dest, filter="data")


def overlay(repo, commit, dest, paths):
    for rel in paths:
        try:
            blob = git(repo, "show", f"{commit}:{rel}")
        except subprocess.CalledProcessError:
            continue
        (Path(dest) / rel).parent.mkdir(parents=True, exist_ok=True)
        (Path(dest) / rel).write_bytes(blob)


def outcomes(folder, tests):
    xml = Path(folder) / "_hidden_junit.xml"
    xml.unlink(missing_ok=True)
    try:
        subprocess.run([str(VENV_PY), "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", *tests],
                       cwd=folder, capture_output=True, timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {}
    if not xml.exists():
        return {}
    result = {}
    for case in ET.parse(xml).iter("testcase"):
        bad = any(child.tag in ("failure", "error") for child in case)
        result[f"{case.get('classname')}::{case.get('name')}"] = "fail" if bad else "pass"
    return result


def make(spec):
    repo = SWE_ROOT / "repos" / spec["repo"]

    def setup(folder):
        export(repo, spec["commit"] + "^", folder)

    def check(folder):
        overlay(repo, spec["commit"], folder, spec["tests"])
        got = outcomes(folder, [t for t in spec["tests"] if t.endswith(".py") and not t.endswith("conftest.py")])
        broken = [t for t in spec["fail_to_pass"] if got.get(t) != "pass"]
        regressed = [t for t in spec["pass_to_pass"] if got.get(t) != "pass"]
        ok = not broken and not regressed
        why = (f"{len(broken)}/{len(spec['fail_to_pass'])} target tests fail"
               + (f", {len(regressed)} old tests broke" if regressed else "")
               + (f": {broken[0]}" if broken else ""))
        return ok, why

    prompt = (spec["prompt"] + f"\n\nThis is the {spec['repo']} project. Its tests run with "
              f"`{VENV_PY} -m pytest` (pytest is installed there).")
    return dict(name=spec["name"], prompt=prompt, files={}, setup=setup, check=check, limit=LIMIT)


TASKS = [make(spec) for spec in json.loads((Path(__file__).with_name("real_tasks.json")).read_text(encoding="utf-8"))] \
    if Path(__file__).with_name("real_tasks.json").exists() else []
