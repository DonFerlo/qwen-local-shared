"""Find real bug fixes in small pure-Python projects that make good agent tasks.

A good fix: changes 1-2 source files (at most 40 lines), comes with tests, and those tests fail on the parent
commit and pass on the fix commit. Writes candidates.json next to this script.
Usage: copy to SWE_ROOT (default %USERPROFILE%\\local-ai\\swe), make venv there with pytest, run it.
Then hand-pick candidates and write their bug reports into real_tasks.json.
"""
import io, json, re, subprocess, sys, tarfile, tempfile, shutil, xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PY = ROOT / "venv" / "Scripts" / "python.exe"
REPOS = {
    "sqlparse": "https://github.com/andialbrecht/sqlparse",
    "more-itertools": "https://github.com/more-itertools/more-itertools",
    "boltons": "https://github.com/mahmoud/boltons",
    "markdown": "https://github.com/Python-Markdown/markdown",
    "click": "https://github.com/pallets/click",
}
PER_REPO = 30
GOOD = re.compile(r"\b(fix|fixes|fixed|bug|issue|correct|handle|crash|error|wrong|regression)\b|#\d", re.I)
BAD = re.compile(r"typo|docs?\b|lint|flake|deprecat|version|bump|\bci\b|changelog|refactor|revert|style|format", re.I)
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)


def git(repo, *args, binary=False):
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
    return out.stdout if binary else out.stdout.decode("utf-8", "replace")


def is_test(path):
    return bool(re.search(r"(^|/)tests?/|(^|/)test_|_test\.py$|conftest\.py$", path))


def export(repo, commit, dest):
    data = git(repo, "archive", "--format=tar", commit, binary=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")


def overlay(repo, commit, dest, paths):
    for rel in paths:
        try:
            blob = git(repo, "show", f"{commit}:{rel}", binary=True)
        except subprocess.CalledProcessError:
            (dest / rel).unlink(missing_ok=True)
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        (dest / rel).write_bytes(blob)


def outcomes(folder, tests):
    xml = folder / "_junit.xml"
    xml.unlink(missing_ok=True)
    try:
        subprocess.run([str(VENV_PY), "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={xml}", *tests],
                       cwd=folder, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None
    if not xml.exists():
        return None
    result = {}
    for case in ET.parse(xml).iter("testcase"):
        name = f"{case.get('classname')}::{case.get('name')}"
        bad = any(child.tag in ("failure", "error") for child in case)
        skipped = any(child.tag == "skipped" for child in case)
        result[name] = "skip" if skipped else ("fail" if bad else "pass")
    return result


def candidates(name, url):
    repo = ROOT / "repos" / name
    if not repo.exists():
        subprocess.run(["git", "clone", "-q", url, str(repo)], check=True)
    found = []
    log = git(repo, "log", "--no-merges", "--since=2021-01-01", "--format=%H%x09%s").splitlines()
    for line in log:
        if len(found) >= PER_REPO:
            break
        commit, subject = line.split("\t", 1)
        if not GOOD.search(subject) or BAD.search(subject):
            continue
        stats = [l.split("\t") for l in git(repo, "show", "--numstat", "--format=", commit).splitlines() if l.strip()]
        files = [(a, d, p) for a, d, p in stats if a != "-"]
        tests = [p for _, _, p in files if is_test(p) and p.endswith(".py")]
        src = [(int(a) + int(d), p) for a, d, p in files if p.endswith(".py") and not is_test(p)
               and not p.startswith(("docs/", "examples/", "scripts/"))]
        if not tests or not 1 <= len(src) <= 2 or not 1 <= sum(n for n, _ in src) <= 40:
            continue
        found.append(dict(repo=name, commit=commit, subject=subject, tests=tests,
                          changed=[p for _, _, p in files], src=[p for _, p in src]))
    return found


def verify(c):
    repo = ROOT / "repos" / c["repo"]
    tmp = Path(tempfile.mkdtemp(prefix="swe-"))
    try:
        export(repo, c["commit"] + "^", tmp)
        overlay(repo, c["commit"], tmp, c["tests"])
        before = outcomes(tmp, [t for t in c["tests"] if not t.endswith("conftest.py")])
        overlay(repo, c["commit"], tmp, [p for p in c["changed"] if p not in c["tests"]])
        after = outcomes(tmp, [t for t in c["tests"] if not t.endswith("conftest.py")])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if not before or not after:
        return None
    f2p = sorted(t for t, o in after.items() if o == "pass" and before.get(t) == "fail")
    p2p = sorted(t for t, o in after.items() if o == "pass" and before.get(t) == "pass")
    return f2p, p2p


def main():
    good = []
    for name, url in REPOS.items():
        found = candidates(name, url)
        print(f"{name}: {len(found)} candidates", flush=True)
        for c in found:
            result = verify(c)
            if not result or not result[0]:
                continue
            c["fail_to_pass"], c["pass_to_pass"] = result
            c["diff"] = git(ROOT / "repos" / name, "show", "--format=%B", c["commit"], "--", *c["src"])[:4000]
            good.append(c)
            print(f"  OK {c['commit'][:9]} {c['subject'][:70]}  f2p={len(c['fail_to_pass'])}", flush=True)
            (ROOT / "candidates.json").write_text(json.dumps(good, indent=1), encoding="utf-8")
    print(f"total {len(good)}")


if __name__ == "__main__":
    main()
