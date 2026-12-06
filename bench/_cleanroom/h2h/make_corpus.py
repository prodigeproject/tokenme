"""Build a fixed corpus of realistic tool outputs + must-survive facts for an
offline head-to-head of token-output compressors.

Each corpus item: corpus/<id>.txt plus an entry in corpus/manifest.json:
  {id, command (what an agent would have run), kind, facts: [regex,...]}
Facts are regexes that a faithful compression must still contain (failing
test ids, error messages, file:line, changed file names, ERROR lines...).
"""
import json, os, random, re, subprocess, sys
from pathlib import Path

H = Path(__file__).resolve().parent
C = H / "corpus"
COMP = H.parent / "competitors"
REPO = Path(r"C:\Users\Pc\Downloads\Prodigeproject\tokenme")
PY = sys.executable
C.mkdir(exist_ok=True)
manifest = []


def run(cmd, cwd, shell=False):
    p = subprocess.run(cmd, cwd=cwd, shell=shell, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.stdout + p.stderr


def add(id_, command, kind, text, facts):
    (C / f"{id_}.txt").write_text(text, encoding="utf-8", newline="\n")
    for f in facts:
        assert re.search(f, text), (id_, f)
    manifest.append({"id": id_, "command": command, "kind": kind, "facts": facts})


# 1-2 pytest failures (verbose and default)
pyproj = H / "fixtures" / "pyproj"
for mode, args in (("verbose", ["-v"]), ("default", [])):
    out = run([PY, "-m", "pytest", *args, "tests"], pyproj)
    add(f"pytest_fail_{mode}", "pytest " + " ".join(args + ["tests"]).strip(), "test",
        out, [r"test_split_invoice_sums_to_total", r"test_parse_amount_european",
              r"Decimal\('1\.23456'\)", r"test_billing\.py:15", r"test_billing\.py:18",
              r"2 failed"])

# 3 cargo test (pass-only, from TokenMe's own bench input)
cargo = (REPO / "benchmark" / "bench_inputs" / "cargo_test_output.txt").read_text(encoding="utf-8")
add("cargo_test_pass", "cargo test", "test", cargo, [r"test result: ok"])

# 4 git log --stat on rtk
log = run(["git", "log", "-n", "25", "--stat"], COMP / "rtk")
first = re.findall(r"^commit ([0-9a-f]{40})", log, re.M)
add("git_log_stat", "git log -n 25 --stat", "vcs", log,
    [first[0][:12], first[-1][:12]])

# 5 git diff over several commits on rtk src (capped)
diff = run(["git", "diff", "HEAD~8", "--", "src"], COMP / "rtk")
files = re.findall(r"^diff --git a/(\S+)", diff, re.M)
if len(diff) > 120_000:
    keep, size = [], 0
    for chunk in re.split(r"(?=^diff --git )", diff, flags=re.M):
        if size + len(chunk) > 120_000:
            break
        keep.append(chunk); size += len(chunk)
    diff = "".join(keep)
    files = re.findall(r"^diff --git a/(\S+)", diff, re.M)
add("git_diff_rtk", "git diff HEAD~8 -- src", "vcs", diff,
    [re.escape(f) for f in files[:6]])

# 6 git status in a synthetic dirty repo
gs = H / "fixtures" / "dirtyrepo"
if not (gs / ".git").exists():
    gs.mkdir(parents=True, exist_ok=True)
    run(["git", "init", "-q"], gs)
    for i in range(40):
        (gs / f"mod_{i:02d}.py").write_text(f"x = {i}\n")
    run(["git", "add", "."], gs)
    run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"], gs)
    for i in range(0, 40, 3):
        (gs / f"mod_{i:02d}.py").write_text(f"x = {i + 1}\n")
    for i in range(12):
        (gs / f"new_{i:02d}.txt").write_text("n\n")
    os.remove(gs / "mod_05.py")
st = run(["git", "status"], gs)
add("git_status", "git status", "vcs", st, [r"mod_00\.py", r"mod_39\.py", r"deleted:\s+mod_05\.py", r"new_11\.txt"])

# 7 ripgrep results
rg = run(["rg", "-n", "fn filter", "src"], COMP / "rtk")
hits = re.findall(r"^(\S+?):(\d+):", rg, re.M)
add("rg_search", 'rg -n "fn filter" src', "search", rg,
    [re.escape(f"{a}:{b}:") for a, b in hits[:5]] + [re.escape(f"{a}:{b}:") for a, b in hits[-3:]])

# 8 directory listing
ls = run(["ls", "-la", "src", "src/core", "src/cmds"], COMP / "rtk") if (COMP / "rtk" / "src" / "core").exists() else run(["ls", "-laR", "src"], COMP / "squeez")
add("ls_listing", "ls -la src ...", "fs", ls, [r"total \d+"])

# 9 python traceback, deep stack
tb_script = H / "fixtures" / "crash.py"
tb_script.write_text(
    "import json\n"
    "def load(p):\n    return parse(open(p).read())\n"
    "def parse(s):\n    return walk(json.loads(s), 0)\n"
    "def walk(o, d):\n    if d > 25: return o['missing_key']\n    return walk(o, d + 1)\n"
    "open('cfg.json','w').write(json.dumps({'a': 1}))\nload('cfg.json')\n")
tb = run([PY, str(tb_script)], tb_script.parent)
add("python_traceback", "python crash.py", "error", tb, [r"KeyError: 'missing_key'", r"crash\.py\", line 7", r"Traceback"])

# 10 noisy service log with a few real errors
rnd = random.Random(7)
lines = []
for i in range(900):
    ts = f"2026-11-03T10:{i // 60:02d}:{i % 60:02d}.{rnd.randint(0, 999):03d}Z"
    if i in (211, 512, 777):
        msg = {211: "ERROR db.pool: connection refused host=10.0.3.17:5432 retry=3",
               512: "ERROR api.orders: OrderTotalMismatch order_id=88412 expected=129.90 got=119.90",
               777: "WARN  auth.jwt: token expired kid=k-2026-10 sub=user_5521"}[i]
    else:
        msg = rnd.choice(["INFO  http: GET /healthz 200 1ms", "INFO  http: GET /api/v1/items 200 14ms",
                          "DEBUG cache: hit key=items:page:1", "INFO  worker: heartbeat ok queue=default depth=0"])
    lines.append(f"{ts} {msg}")
add("service_log", "tail -n 900 service.log", "log", "\n".join(lines) + "\n",
    [r"connection refused host=10\.0\.3\.17:5432", r"OrderTotalMismatch order_id=88412", r"token expired kid=k-2026-10"])

# 11 pip list json (structured data)
pj = run([PY, "-m", "pip", "list", "--format=json"], H)
add("pip_list_json", "pip list --format=json", "data", pj, [r'"name": "pytest"|"name":"pytest"'])

# 12 a large source-file read
src = (COMP / "rtk" / "src" / "core" / "runner.rs")
if src.exists():
    text = src.read_text(encoding="utf-8", errors="replace")[:40_000]
    fns = re.findall(r"^\s*(?:pub )?fn (\w+)", text, re.M)
    add("read_runner_rs", "cat src/core/runner.rs", "read", text, [rf"fn {re.escape(f)}\b" for f in fns[:4]])

# 13-14 TokenMe's own diff + prose inputs
gd = (REPO / "benchmark" / "bench_inputs" / "git_diff_full.txt").read_text(encoding="utf-8")
add("git_diff_ts", "git diff", "vcs", gd, [r"src/auth/middleware\.ts"])
pr = (REPO / "benchmark" / "bench_inputs" / "verbose_prose.txt").read_text(encoding="utf-8")
add("verbose_prose", "(assistant prose)", "prose", pr, [r"(?i)pool"])

(C / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print(f"{len(manifest)} items")
for m in manifest:
    print(m["id"], (C / f"{m['id']}.txt").stat().st_size)
