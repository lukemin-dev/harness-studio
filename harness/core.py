"""Persistence, isolated execution, review gates, and cancellation.

Only explicitly registered local repositories and argv test commands run here.
This application is a local operator tool, not a multi-tenant execution service.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager


def now():
    return datetime.now(timezone.utc).isoformat()


def ident():
    return uuid.uuid4().hex


AI_NAMES = {"codex": "Codex", "claude": "Claude"}
AI_LINE_LIMIT = 8 * 1024 * 1024  # one JSON event per line; a cut line could not be parsed
REVIEW_DIFF_LIMIT = 200000


class Problem(ValueError):
    pass


class Halt(Exception):
    pass


class Cancelled(Halt):
    pass


OWN_FILES = {"instance.lock", "studio.sqlite3", "studio.sqlite3-journal", "sample-repository", "workspaces", "runs"}


def data_folder(root):
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # Started inside a user's repository, this folder must not count as a change or be committed.
    # Anything else in it, including a .gitignore, belongs to the user, so the folder is left alone.
    if {p.name for p in root.iterdir()} <= OWN_FILES:
        (root / ".gitignore").write_text("*\n", encoding="utf-8")
    return root


class Store:
    def __init__(self, root):
        self.root = data_folder(root)
        self.db = self.root / "studio.sqlite3"
        with self.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS projects (
              id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
              config TEXT NOT NULL, created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks (
              id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
              prompt TEXT NOT NULL, acceptance TEXT NOT NULL, status TEXT NOT NULL,
              created TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS runs (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, status TEXT NOT NULL,
              mode TEXT NOT NULL, stage TEXT NOT NULL, attempt INTEGER NOT NULL,
              workspace TEXT, base TEXT, summary TEXT, result TEXT NOT NULL,
              created TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
              seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
              kind TEXT NOT NULL, message TEXT NOT NULL, created TEXT NOT NULL);
            """)

    @contextmanager
    def connect(self):
        c = sqlite3.connect(self.db, timeout=15)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def rows(self, sql, args=()):
        with self.connect() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def one(self, table, key):
        if table not in {"tasks", "runs", "projects"}:
            raise Problem("잘못된 데이터 종류입니다.")
        rows = self.rows(f"SELECT * FROM {table} WHERE id=?", (key,))
        if not rows:
            raise Problem("항목을 찾을 수 없습니다.")
        item = rows[0]
        for field in ("config", "result"):
            if field in item:
                item[field] = json.loads(item[field])
        return item

    def execute(self, sql, args=()):
        with self.connect() as c:
            c.execute(sql, args)

    def event(self, run, kind, message):
        # Large output is bounded, not presented as a complete transcript.
        self.execute("INSERT INTO events(run_id,kind,message,created) VALUES(?,?,?,?)",
                     (run, kind, str(message)[:12000], now()))

    def state(self):
        projects = self.rows("SELECT * FROM projects ORDER BY created DESC")
        for p in projects:
            p["config"] = json.loads(p["config"])
        return {
            "projects": projects,
            "tasks": self.rows("SELECT * FROM tasks ORDER BY created DESC"),
            "runs": self.rows("SELECT id,task_id,status,mode,stage,attempt,workspace,summary,created,updated FROM runs ORDER BY created DESC LIMIT 100"),
        }

    def recover(self):
        with self.connect() as c:
            c.execute("""UPDATE tasks SET status='interrupted', updated=?
                WHERE id IN (SELECT task_id FROM runs WHERE status='running')""", (now(),))
            c.execute("""UPDATE runs SET status='interrupted',stage='interrupted',
                summary='관리 프로그램이 종료되어 중단되었습니다. 자동 재실행하지 않습니다.',updated=?
                WHERE status='running'""", (now(),))


def git(path, *args):
    try:
        p = subprocess.run(["git", "-C", str(path), *args], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=30, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise Problem("Git을 찾지 못했습니다. Git을 설치하고 Harness Studio를 다시 켜 주세요.")
    if p.returncode:
        raise Problem(p.stderr.strip()[:2000] or "Git 작업에 실패했습니다.")
    return p.stdout if "-z" in args else p.stdout.rstrip("\r\n")


def validate_config(data):
    if not isinstance(data.get("path"), str) or not data["path"].strip():
        raise Problem("저장소 경로를 입력해 주세요.")
    path = Path(data["path"].strip()).expanduser().resolve()
    if not path.is_dir():
        raise Problem("실제 Git 저장소 폴더를 입력해 주세요.")
    top = Path(git(path, "rev-parse", "--show-toplevel")).resolve()
    if top != path:
        raise Problem(f"저장소 최상위 폴더를 지정해 주세요: {top}")
    git(path, "rev-parse", "HEAD")
    if not isinstance(data.get("name"), str):
        raise Problem("프로젝트 이름은 문자열이어야 합니다.")
    name = data["name"].strip()
    if not name or len(name) > 100:
        raise Problem("프로젝트 이름은 1~100자로 입력해 주세요.")
    allowed = data.get("allowed", [])
    if not isinstance(allowed, list) or not allowed or len(allowed) > 200 or any(
        not isinstance(x, str) or not x.strip() or len(x) > 1000 or
        x != x.strip() or any(ord(c) < 32 for c in x) or x.startswith(("/", "\\")) or
        ".." in x.split("/") or "\\" in x or ":" in x or
        any(part in {".git", ".harness"} for part in x.split("/")) for x in allowed
    ):
        raise Problem("수정 허용 파일을 저장소 기준 상대 경로 패턴으로 입력해 주세요.")
    commands = data.get("commands", [])
    if not isinstance(commands, list) or len(commands) > 12:
        raise Problem("검사 명령은 최대 12개입니다.")
    for cmd in commands:
        if not isinstance(cmd, list) or not cmd or len(cmd) > 128 or any(
            not isinstance(x, str) or not x or "\0" in x or len(x) > 16000 for x in cmd
        ):
            raise Problem('검사 명령은 [["python", "-m", "unittest"]] 형태입니다.')
    try:
        values = [data.get("retries", 1), data.get("timeout", 900)]
        if any(type(v) not in (int, str) or (isinstance(v, str) and not v.isdecimal()) for v in values):
            raise ValueError()
        retries, timeout = map(int, values)
    except (TypeError, ValueError):
        raise Problem("재시도·제한시간은 정수로 입력해 주세요.")
    if not 0 <= retries <= 3 or not 10 <= timeout <= 7200:
        raise Problem("재시도는 0~3회, 전체 제한시간은 10~7200초입니다.")
    models = {}
    for key in ("model", "claude_model"):
        value = data.get(key, "")
        if not isinstance(value, str):
            raise Problem("모델 이름은 문자열이어야 합니다.")
        models[key] = value.strip()
        if len(models[key]) > 100 or any(c.isspace() for c in models[key]) or models[key].startswith("-"):
            raise Problem("모델 이름은 공백 없이 100자 이하로 입력해 주세요.")
    roles = {key: data.get(key, "codex") for key in ("editor", "reviewer")}
    if any(not isinstance(v, str) or v not in AI_NAMES for v in roles.values()):
        raise Problem("수정 담당과 검수 담당은 Codex나 Claude 중에서 골라 주세요.")
    rules = data.get("rules", "")
    if not isinstance(rules, str) or len(rules) > 12000 or "\0" in rules:
        raise Problem("프로젝트 규칙은 12000자 이하의 문자열이어야 합니다.")
    return name, str(path), {
        "allowed": list(dict.fromkeys(allowed)), "commands": commands, "retries": retries, "timeout": timeout,
        "rules": rules, **models, **roles,
    }


def role_ai(config, role):
    # Projects saved before Claude was supported have no role settings.
    return config.get(role, "codex")


def allowed_path(path, patterns):
    if any(part in {".git", ".harness"} for part in path.split("/")):
        return False
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def changed_files(workspace):
    # Includes tracked, staged, deleted and untracked files, with NUL-safe paths.
    tracked = git(workspace, "diff", "--name-only", "-z", "HEAD")
    untracked = git(workspace, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(set(x for x in (tracked + "\0" + untracked).split("\0") if x))


def fingerprint(workspace):
    result = {}
    for name in changed_files(workspace):
        path = Path(workspace) / name
        if path.is_symlink():
            result[name] = "link:" + os.readlink(path)
        elif path.is_file():
            h = hashlib.sha256()
            with path.open("rb") as f:
                for part in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(part)
            result[name] = h.hexdigest()
        else:
            result[name] = "<deleted>"
    return result


def review_diff(workspace):
    """The whole change as text, for a reviewer that has no command to run git with."""
    parts = [git(workspace, "diff", "--no-ext-diff", "--no-color", "HEAD")]
    new = git(workspace, "ls-files", "--others", "--exclude-standard", "-z")
    for name in (x for x in new.split("\0") if x):
        path = Path(workspace) / name
        if path.is_symlink():
            body = "심볼릭 링크 -> " + os.readlink(path)
        elif path.stat().st_size > REVIEW_DIFF_LIMIT:
            body = None
        else:
            raw = path.read_bytes()
            body = None if b"\0" in raw else raw.decode("utf-8", errors="replace")
        if body is None:
            raise Halt(f"검수 담당에게 보여 줄 수 없는 새 파일이 있습니다: {name}")
        parts.append(f"새 파일: {name}\n{body}")
    text = "\n\n".join(x for x in parts if x)
    # Reviewing a part of the change must not count as reviewing it.
    if len(text) > REVIEW_DIFF_LIMIT:
        raise Halt("변경 내용이 너무 길어 Claude에게 한 번에 보여 줄 수 없습니다. 작업을 나누거나 검수 담당을 Codex로 바꿔 주세요.")
    return text


REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["passed", "summary", "findings"], "additionalProperties": False,
}


def parse_review(path):
    try:
        result = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise Halt("검수 결과 JSON을 읽을 수 없습니다.") from e
    if (not isinstance(result, dict) or set(result) != {"passed", "summary", "findings"} or
        type(result.get("passed")) is not bool or
        not isinstance(result.get("summary"), str) or
        not result.get("summary", "").strip() or
        not isinstance(result.get("findings"), list) or
        any(not isinstance(x, str) for x in result["findings"])):
        raise Halt("검수 결과 형식이 잘못되어 완료 처리하지 않습니다.")
    if result["passed"] and result["findings"]:
        raise Halt("검수 통과 표시와 지적 사항이 충돌합니다.")
    return result


def demo_stages(config):
    editor, reviewer = (role_ai(config, x) for x in ("editor", "reviewer"))
    other = "다른 " if editor == reviewer else ""
    return (
        ("preflight", "데모: 실제 실행에서는 저장소 상태와 기준 커밋을 확인합니다."),
        ("worker", f"데모: 실제 실행에서는 따로 만든 작업 폴더에서 {AI_NAMES[editor]}가 코드를 고칩니다."),
        ("tests", "데모: 실제 실행에서는 등록한 검사 명령을 돌립니다."),
        ("reviewer", f"데모: 실제 실행에서는 읽기 전용으로 띄운 {other}{AI_NAMES[reviewer]}가 바뀐 코드를 검수합니다."),
    )


class Manager:
    def __init__(self, store, codex=None, claude=None):
        self.store = store
        self.codex = codex or shutil.which("codex")
        self.claude = claude or shutil.which("claude")
        self.lock = threading.Lock()
        self.active = None
        self.stop_flag = threading.Event()
        self.process = None
        self.command_error = ""
        self.command_result = None
        self.thread = None
        self.store.recover()

    def project(self, data):
        name, path, config = validate_config(data)
        key = ident()
        try:
            self.store.execute("INSERT INTO projects VALUES(?,?,?,?,?)",
                               (key, name, path, json.dumps(config, ensure_ascii=False), now()))
        except sqlite3.IntegrityError:
            raise Problem("이미 등록된 저장소입니다.")
        return self.store.one("projects", key)

    def task(self, data):
        project = self.store.one("projects", data.get("project_id"))
        if any(not isinstance(data.get(k), str) or "\0" in data[k] for k in ("title", "prompt", "acceptance")):
            raise Problem("제목·작업 지시·완료 기준은 문자열이어야 합니다.")
        title, prompt = data["title"].strip(), data["prompt"].strip()
        acceptance = data["acceptance"].strip()
        if not title or not prompt or not acceptance or len(title) > 200 or len(prompt) > 20000 or len(acceptance) > 12000:
            raise Problem("제목·작업 지시·완료 기준을 입력해 주세요. 입력 길이도 확인해 주세요.")
        key = ident()
        self.store.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?)",
                           (key, project["id"], title, prompt, acceptance, "todo", now(), now()))
        return self.store.one("tasks", key)

    def preflight(self, project_id):
        """Read-only readiness report; never executes user test commands."""
        project = self.store.one("projects", project_id)
        checks = []
        def add(name, status, message):
            checks.append(dict(name=name, status=status, message=message))
        try:
            git(project["path"], "rev-parse", "HEAD")
            dirty = bool(git(project["path"], "status", "--porcelain"))
            add("repository", "fail" if dirty else "pass",
                "미커밋 변경이 있습니다." if dirty else "기준 커밋과 깨끗한 저장소를 확인했습니다.")
        except (Problem, OSError, subprocess.SubprocessError) as exc:
            add("repository", "fail", str(exc))
        for ai in dict.fromkeys(role_ai(project["config"], x) for x in ("editor", "reviewer")):
            self.preflight_ai(ai, add)
        for index, command in enumerate(project["config"]["commands"], 1):
            program = command[0].replace("{python}", sys.executable)
            candidate = Path(project["path"]) / program
            found = candidate.is_file() if ("/" in program or "\\" in program) else bool(shutil.which(program))
            add(f"check_{index}", "pass" if found else "fail",
                "검사 실행 파일 확인" if found else "검사 실행 파일을 찾지 못했습니다.")
        if not project["config"]["commands"]:
            add("tests", "unknown", "검사 명령이 없어 독립 소스 검수만 수행합니다.")
        add("availability", "unknown", "모델 이용 가능 여부·남은 사용량은 실제 호출 전 확정하지 않습니다.")
        return {"project_id": project_id, "ready": not any(c["status"] == "fail" for c in checks),
                "checks": checks, "scope": "실행 전 확인만 수행. AI 수정·검사 명령·DB 작업은 실행하지 않았습니다."}

    def preflight_ai(self, ai, add):
        name = {"codex": "Codex CLI", "claude": "Claude Code"}[ai]
        command = getattr(self, ai)
        executable = shutil.which(command) if command else None
        add(ai, "pass" if executable else "fail", f"{name} 설치 확인" if executable else f"{name}를 찾지 못했습니다.")
        if not executable:
            return
        login, args = {"codex": ("login", ["login", "status"]), "claude": ("claude_login", ["auth", "status"])}[ai]
        try:
            # The output can hold an email address, so only the exit code is used.
            auth = subprocess.run([executable, *args], stdin=subprocess.DEVNULL, capture_output=True,
                timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            add(login, "pass" if auth.returncode == 0 else "fail",
                "로그인 상태 확인" if auth.returncode == 0 else f"{AI_NAMES[ai]} 로그인이 필요합니다.")
        except (OSError, subprocess.SubprocessError):
            add(login, "unknown", "로그인 상태를 확인하지 못했습니다.")

    def start(self, task_id, mode="run"):
        if mode not in {"run", "demo"}:
            raise Problem("실행 모드가 올바르지 않습니다.")
        with self.lock:
            if self.active:
                raise Problem("다른 작업이 실행 중입니다. 종료 후 실행해 주세요.")
            task = self.store.one("tasks", task_id)
            project = self.store.one("projects", task["project_id"])
            if mode == "run":
                roles = [role_ai(project["config"], x) for x in ("editor", "reviewer")]
                for ai, name in (("codex", "Codex CLI"), ("claude", "Claude Code")):
                    if ai in roles and not getattr(self, ai):
                        raise Problem(f"{name}를 찾지 못했습니다. 설치하고 Harness Studio를 다시 켜 주세요.")
                if git(project["path"], "status", "--porcelain"):
                    raise Problem("원본 저장소에 미커밋 변경이 있습니다. 먼저 보존·정리해 주세요. 실행은 HEAD 커밋을 기준으로 합니다.")
                mode = "/".join(roles)  # kept with the run: the project can be changed later
            key = ident()
            self.store.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                               (key, task_id, "running", mode, "queued", 0, None, None, "",
                                "{}", now(), now()))
            self.store.execute("UPDATE tasks SET status='running',updated=? WHERE id=?", (now(), task_id))
            self.active = key
            self.stop_flag.clear()
            self.thread = threading.Thread(target=self._run, args=(key, task, project, mode), daemon=True)
            self.thread.start()
            return self.store.one("runs", key)

    def stop(self, run_id):
        with self.lock:
            if self.active != run_id:
                raise Problem("실행 중인 작업이 아닙니다.")
            self.stop_flag.set()
            process = self.process
        if process:
            self._kill(process)
        self.store.event(run_id, "stop", "사용자가 중단을 요청했습니다.")

    @staticmethod
    def _kill(p):
        if p.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
        else:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def check(self, deadline):
        if self.stop_flag.is_set():
            raise Cancelled("사용자 요청으로 중단했습니다.")
        if time.monotonic() > deadline:
            raise Halt("전체 실행 제한시간을 초과했습니다.")

    def stage(self, run, stage, message):
        self.store.execute("UPDATE runs SET stage=?,updated=? WHERE id=?", (stage, now(), run))
        self.store.event(run, stage, message)

    def command(self, run, argv, cwd, deadline, input_text=None, line_limit=16384):
        self.check(deadline)
        self.command_error = ""
        self.command_result = None
        # No shell interpolation; no elevated or bypass flags.
        flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {"start_new_session": True}
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **flags)
        with self.lock:
            self.process = p
        lines = queue.Queue()
        def read():
            try:
                while True:
                    raw = p.stdout.readline(line_limit)
                    if not raw:
                        break
                    lines.put(raw.decode("utf-8", errors="replace"))
            finally:
                lines.put(None)
        threading.Thread(target=read, daemon=True).start()
        def write_input():
            try:
                if input_text:
                    p.stdin.write(input_text.encode("utf-8"))
            except (BrokenPipeError, OSError):
                pass
            finally:
                p.stdin.close()
        writer = threading.Thread(target=write_input, daemon=True)
        writer.start()
        try:
            ended = False
            count = 0
            while not ended or p.poll() is None:
                self.check(deadline)
                try:
                    line = lines.get(timeout=.15)
                    if line is None:
                        ended = True
                    else:
                        try:
                            entry = json.loads(line)
                            if isinstance(entry, dict) and entry.get("type") in {"error", "turn.failed"}:
                                detail = entry.get("error", {})
                                message = entry.get("message") or (detail.get("message") if isinstance(detail, dict) else detail)
                                if message:
                                    self.command_error = str(message)[:1500]
                            elif isinstance(entry, dict) and entry.get("type") == "result":
                                self.command_result = entry
                                if entry.get("is_error"):
                                    self.command_error = str(entry.get("result") or entry.get("errors") or entry.get("subtype"))[:1500]
                        except ValueError:
                            if line.startswith("error:"):
                                self.command_error = line.strip()[:1500]
                        count += 1
                        if count <= 1500:
                            self.store.event(run, "output", line.rstrip())
                        elif count == 1501:
                            self.store.event(run, "output", "출력 한도를 초과하여 이후 로그를 생략합니다.")
                except queue.Empty:
                    pass
            self.check(deadline)
            return p.wait()
        finally:
            self._kill(p)
            p.wait(timeout=15)
            writer.join(timeout=2)
            with self.lock:
                self.process = None
            if p.stdout:
                p.stdout.close()

    def _run(self, run, task, project, mode):
        deadline = time.monotonic() + project["config"]["timeout"]
        result = {"checks": [], "review": None, "changed_files": [],
                  "db_verified": False, "ui_verified": False,
                  "config_snapshot": project["config"]}
        status, summary = "failed", ""
        try:
            if mode == "demo":
                # Exercises lifecycle without touching the registered source or calling AI.
                for stage, message in demo_stages(project["config"]):
                    self.stage(run, stage, message)
                    for _ in range(15):  # 1.5 seconds, long enough to read each step
                        self.check(deadline)
                        time.sleep(.1)
                result["simulation"] = True
                status, summary = "demo_done", "시뮬레이션 완료. 실제 코드·AI·DB 테스트는 실행하지 않았습니다."
            else:
                status, summary = self.real_run(run, task, project, deadline, result)
            self.check(deadline)
        except Cancelled as e:
            status, summary = "cancelled", str(e)
        except (Problem, Halt, OSError, subprocess.SubprocessError) as e:
            status, summary = "blocked", str(e)
        except Exception as e:
            status, summary = "failed", f"{type(e).__name__}: {e}"
        finally:
            with self.lock:
                if self.stop_flag.is_set():
                    status, summary = "cancelled", "사용자 요청으로 중단했습니다."
                result["summary"] = summary
                try:
                    with self.store.connect() as c:
                        c.execute("UPDATE runs SET status=?,stage=?,summary=?,result=?,updated=? WHERE id=?",
                                  (status, status, summary, json.dumps(result, ensure_ascii=False), now(), run))
                        c.execute("UPDATE tasks SET status=?,updated=? WHERE id=?", (status, now(), task["id"]))
                        c.execute("INSERT INTO events(run_id,kind,message,created) VALUES(?,?,?,?)",
                                  (run, status, summary[:12000], now()))
                finally:
                    self.active = None

    def real_run(self, run, task, project, deadline, result):
        config = project["config"]
        editor, reviewer = role_ai(config, "editor"), role_ai(config, "reviewer")
        self.stage(run, "preflight", "저장소 상태와 기준 커밋 확인")
        base = git(project["path"], "rev-parse", "HEAD")
        workspace = self.store.root / "workspaces" / run
        workspace.parent.mkdir(exist_ok=True)
        if self.command(run, ["git", "-C", project["path"], "worktree", "add", "--detach", str(workspace), base],
                        project["path"], deadline):
            raise Halt("별도 작업 폴더를 만들지 못했습니다.")
        self.store.execute("UPDATE runs SET workspace=?,base=? WHERE id=?", (str(workspace), base, run))
        artifact = self.store.root / "runs" / run
        artifact.mkdir(parents=True)
        feedback = ""
        for attempt in range(config["retries"] + 1):
            self.check(deadline)
            result.update(checks=[], review=None, changed_files=[], attempt=attempt + 1)
            self.store.execute("UPDATE runs SET attempt=? WHERE id=?", (attempt + 1, run))
            self.stage(run, "worker", f"{AI_NAMES[editor]}로 수정 담당 실행 ({attempt + 1}/{config['retries'] + 1})")
            prompt = (
                f"작업: {task['title']}\n{task['prompt']}\n완료 기준:\n{task['acceptance']}\n"
                f"프로젝트 규칙:\n{config['rules']}\n허용 파일 패턴: {config['allowed']}\n"
                f"등록된 검사 명령: {json.dumps(config['commands'], ensure_ascii=False)}\n"
                f"실행 가능한 Python: {sys.executable} (검사 명령의 {{python}}에 사용)\n"
                "저장소에 AGENTS.md나 CLAUDE.md가 있으면 읽고 따르세요. 허용 파일 외 수정 금지. Git commit/push/reset 금지. "
                "DB/외부 시스템에 쓰기 금지. 자격 증명을 출력하지 마세요. "
                "검사 규칙·테스트를 통과 목적으로 약화하지 마세요. 마지막에 변경과 미검증 항목을 보고하세요.\n"
                f"이전 검수 지적:\n{feedback}"
            )
            self.edit(run, editor, config, workspace, deadline, prompt)
            self.guard(workspace, base, config["allowed"])
            before = fingerprint(workspace)
            result["changed_files"] = list(before)
            if not before:
                return "no_changes", "변경 파일이 없습니다. 작업 범위와 필요 여부를 확인해 주세요."
            self.stage(run, "tests", "등록된 검사 명령 실행")
            checks = []
            for argv in config["commands"]:
                resolved = [sys.executable if x == "{python}" else x for x in argv]
                code = self.command(run, resolved, workspace, deadline)
                checks.append({"command": argv, "exit_code": code})
            result["checks"] = checks
            # Tests cannot silently alter the candidate under review.
            self.guard(workspace, base, config["allowed"])
            if fingerprint(workspace) != before:
                raise Halt("검사 명령이 소스 파일을 변경했습니다. 변경 내역을 확인해 주세요.")
            if any(c["exit_code"] != 0 for c in checks):
                feedback = "검사 실패: " + json.dumps(checks, ensure_ascii=False)
                self.store.event(run, "retry", feedback)
                if attempt == config["retries"]:
                    return "failed", "검사가 실패했고 재시도 한도에 도달했습니다."
                continue
            self.stage(run, "reviewer", f"{AI_NAMES[reviewer]}로 별도 읽기 전용 검수 담당 실행")
            review_file = artifact / f"review-{attempt + 1}.json"
            review_prompt = (
                f"독립 검수 담당입니다. 기준 커밋 {base} 대비 현재 변경을 검수하세요. 파일 수정 금지.\n"
                f"작업:\n{task['prompt']}\n완료 기준:\n{task['acceptance']}\n규칙:\n{config['rules']}\n"
                f"수정 허용 패턴:{config['allowed']}\n검사 결과:{json.dumps(checks, ensure_ascii=False)}\n"
                f"실행 가능한 Python: {sys.executable}\n"
                "작업자의 완료 주장에 의존하지 말고 직접 diff와 관련 소스를 확인하세요. "
                "문법 오류, 동작 변경, 누락, 구조 변경, 검사 약화를 찾으세요. "
                "passed는 지적 사항이 없을 때만 true. 미실행 DB/화면 검증을 통과했다고 쓰지 마세요."
            )
            self.review(run, reviewer, config, workspace, deadline, review_prompt, review_file)
            self.guard(workspace, base, config["allowed"])
            if fingerprint(workspace) != before:
                raise Halt("검수 중 파일이 변경되어 결과를 인정하지 않습니다.")
            review = parse_review(review_file)
            result["review"] = review
            if review["passed"]:
                return ("verified" if checks else "reviewed",
                        "소스 검수와 등록된 검사 통과. DB·화면 검증 여부는 별도 확인입니다."
                        if checks else "소스 검수 통과. 검사 명령이 없어 실행 검증은 대기입니다.")
            feedback = json.dumps(review, ensure_ascii=False)
            self.store.event(run, "retry", feedback)
        return "failed", "독립 검수를 통과하지 못했고 재시도 한도에 도달했습니다."

    def codex_args(self, sandbox, workspace, config, *extra):
        model = ["--model", config["model"]] if config.get("model") else []
        return [self.codex, "-a", "never", "exec", "--sandbox", sandbox, "-C", str(workspace), "--json", *extra, *model, "-"]

    def claude_args(self, tools, config, *extra):
        # Claude Code has no sandbox on every platform, so it gets file tools only.
        # --restricted keeps those inside the working folder and skips the user's own settings and hooks.
        model = ["--model", config["claude_model"]] if config.get("claude_model") else []
        return [self.claude, "-p", "--output-format", "stream-json", "--verbose", "--restricted", "--strict-mcp-config",
                "--no-session-persistence", "--permission-prompts", "none", "--tools", tools, *extra, *model]

    def edit(self, run, ai, config, workspace, deadline, prompt):
        if ai == "claude":
            prompt += "\n명령은 실행할 수 없습니다. 검사 명령은 수정이 끝난 뒤 프로그램이 실행합니다."
            argv, limit = self.claude_args("Read,Grep,Glob,Edit,Write", config, "--permission-mode", "acceptEdits"), AI_LINE_LIMIT
        else:
            argv, limit = self.codex_args("workspace-write", workspace, config), 16384
        self.run_ai(run, ai, "수정", argv, workspace, deadline, prompt, limit)

    def review(self, run, ai, config, workspace, deadline, prompt, output):
        if ai == "claude":
            prompt += "\ngit을 실행할 수 없으므로 변경 내용 전체를 아래에 적습니다. 관련 소스는 파일을 열어 확인하세요.\n\n" + review_diff(workspace)
            argv = self.claude_args("Read,Grep,Glob", config, "--json-schema", json.dumps(REVIEW_SCHEMA))
            self.run_ai(run, ai, "검수", argv, workspace, deadline, prompt, AI_LINE_LIMIT)
            # Without an answer in the schema the CLI still ends with exit code 0.
            answer = (self.command_result or {}).get("structured_output")
            if answer is None:
                raise Halt("Claude가 정해진 형식으로 검수 결과를 내지 않아 완료 처리하지 않습니다.")
            output.write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
            return
        schema = output.with_name("review-schema.json")
        schema.write_text(json.dumps(REVIEW_SCHEMA), encoding="utf-8")
        argv = self.codex_args("read-only", workspace, config, "--output-schema", str(schema), "-o", str(output))
        self.run_ai(run, ai, "검수", argv, workspace, deadline, prompt, 16384)

    def run_ai(self, run, ai, role, argv, workspace, deadline, prompt, line_limit):
        code = self.command(run, argv, workspace, deadline, prompt, line_limit)
        if code or (self.command_result or {}).get("is_error"):
            raise Halt(self.ai_failure(ai, role, code))

    def ai_failure(self, ai, role, code):
        name, error = AI_NAMES[ai], self.command_error.lower()
        if "out of credits" in error or "credit balance" in error:
            reason = "크레딧이 부족합니다. 계정 사용량 또는 관리자 설정을 확인해 주세요."
        elif "not logged in" in error or "/login" in error:
            command = {"codex": "codex login", "claude": "claude auth login"}[ai]
            reason = f"로그인이 필요합니다. 터미널에서 {command}을 실행해 주세요."
        elif "unknown option" in error:
            reason = "설치된 버전이 오래되어 필요한 옵션이 없습니다. 최신 버전으로 올려 주세요."
        elif "model" in error and any(x in error for x in ("not supported", "not exist", "not have access", "not_found")):
            reason = f"현재 계정에서 쓸 수 없는 모델입니다. 프로젝트의 {name} 모델 설정을 확인해 주세요."
        elif any(x in error for x in ("rate limit", "usage limit", "hit your limit", "limit reached")):
            reason = "계정 사용량 제한에 도달했습니다. 사용 가능 시점을 확인해 주세요."
        else:
            reason = "실행 로그에서 인증·사용량·실행 오류를 확인해 주세요."
        return f"{name} {role} 담당 종료 코드 {code}. {reason}"

    @staticmethod
    def guard(workspace, base, patterns):
        if git(workspace, "rev-parse", "HEAD") != base:
            raise Halt("작업 중 기준 커밋이 변경되었습니다. 자동 통합하지 않습니다.")
        invalid = [p for p in changed_files(workspace) if not allowed_path(p, patterns)]
        if invalid:
            raise Halt("허용 범위 밖의 파일 변경: " + ", ".join(invalid))

    def detail(self, key, after=0):
        run = self.store.one("runs", key)
        run["events"] = self.store.rows("SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 300",
                                       (key, after))
        return run

    def diff(self, key):
        run = self.store.one("runs", key)
        if not run["workspace"]:
            return "작업 폴더가 없습니다. 데모는 소스를 변경하지 않습니다."
        text = git(run["workspace"], "diff", "--no-ext-diff", "--stat", "HEAD")
        text += "\n\n" + git(run["workspace"], "diff", "--no-ext-diff", "--no-color", "HEAD")
        untracked = git(run["workspace"], "ls-files", "--others", "--exclude-standard")
        return (text + "\n\n새 파일 목록 (내용은 작업 폴더에서 확인):\n" + untracked)[:200000]

    def report(self, key):
        r = self.store.one("runs", key)
        t = self.store.one("tasks", r["task_id"])
        return (f"# {t['title']}\n\n상태: {r['status']}\n모드: {r['mode']}\n"
                f"기준 커밋: {r['base'] or '-'}\n작업 폴더: {r['workspace'] or '-'}\n\n"
                f"{r['summary']}\n\n## 작업 지시\n{t['prompt']}\n\n## 완료 기준\n{t['acceptance']}\n\n"
                "## 검사 증거\n```json\n" + json.dumps(r["result"], ensure_ascii=False, indent=2) + "\n```\n")
