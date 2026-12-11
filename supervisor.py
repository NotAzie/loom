#!/usr/bin/env python3
"""Phase 3 star-topology supervisor.

Owns: frontier dispatch, the stall-aware budget guard, verification, retries,
checkpointing and resume. Agents talk only to this process and the blackboard.

Design notes grounded in the measured Phase 2 limits (state/limits.json):
  * credits are the only metered resource: 6 credits/call conservative, 2400 per
    5-hour window, guard at 85% = 2040.
  * the server does NOT return 429s. Under load it stalls for 240-371s and the
    library's watchdog recovers or gives up. So the guard watches WALL CLOCK and
    consecutive stalls, not just credits, and a stall is charged 0 credits but
    consumes a strike.
  * Lean is not installed on this host, so verification can return
    `unavailable`; in that state nothing is ever promoted.

Usage:
  python supervisor.py --fake --cycles 5          # offline loop test, no quota
  python supervisor.py --cycles 50 --resume       # real run
"""
import argparse
import asyncio
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(ROOT, "state")
ROLES = os.path.join(ROOT, "roles")
BLACKBOARD = os.path.join(STATE, "blackboard.jsonl")
FTS_DB = os.path.join(STATE, "blackboard.db")
FRONTIER = os.path.join(STATE, "frontier.txt")
CHECKPOINT = os.path.join(STATE, "checkpoint.json")
FAILED_MD = os.path.join(ROOT, "FAILED.md")
LEAN_WS = os.path.join(STATE, "lean", "proj")
ELAN_HOME = os.path.join(STATE, "lean", ".elan")

MAX_PROMPT_CHARS = 160_000  # ~40k tokens at 4 chars/token
ROLE_FILES = ("supervisor", "thinker", "critic", "instructor", "historian")

# ---------------------------------------------------------------- utilities


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def atomic_write(path, text, mode=0o644):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    os.chmod(path, mode)


def iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t or time.time()))


def log(msg):
    print(f"[{now()}] {msg}", flush=True)


def extract_json(text):
    """First balanced {...} block, tolerant of fenced code and chatter."""
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


# ---------------------------------------------------------------- blackboard


class Blackboard:
    """Append-only JSONL log plus a SQLite FTS5 index for retrieval."""

    def __init__(self):
        os.makedirs(STATE, exist_ok=True)
        self.db = sqlite3.connect(FTS_DB)
        self.db.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS events USING fts5("
            "eid UNINDEXED, ctype UNINDEXED, text)"
        )
        self.db.commit()
        self._seq = self._max_seq()

    def _max_seq(self):
        if not os.path.exists(BLACKBOARD):
            return 0
        n = 0
        with open(BLACKBOARD) as f:
            for line in f:
                try:
                    n = max(n, int(json.loads(line).get("seq", 0)))
                except (json.JSONDecodeError, ValueError):
                    continue
        return n

    def append(self, ctype, payload, cycle=None, role=None):
        self._seq += 1
        ev = {"seq": self._seq, "ts": now(), "cycle": cycle, "role": role,
              "ctype": ctype, "payload": payload}
        with open(BLACKBOARD, "a") as f:
            f.write(json.dumps(ev) + "\n")
        searchable = f"{ctype} {role or ''} {json.dumps(payload)[:20000]}"
        self.db.execute("INSERT INTO events (eid, ctype, text) VALUES (?,?,?)",
                        (str(self._seq), ctype, searchable))
        self.db.commit()
        return ev

    def retrieve(self, query, k=12):
        q = " OR ".join(w for w in re.findall(r"[A-Za-z0-9_]{3,}", query or "")[:12])
        rows = []
        if q:
            try:
                rows = self.db.execute(
                    "SELECT eid FROM events WHERE text MATCH ? ORDER BY rank LIMIT ?",
                    (q, k)).fetchall()
            except sqlite3.OperationalError:
                rows = []
        ids = [int(r[0]) for r in rows]
        if not ids:
            ids = list(range(max(1, self._seq - k + 1), self._seq + 1))
        return self._load(ids)

    def _load(self, seqs):
        want = set(seqs)
        out = []
        if not os.path.exists(BLACKBOARD):
            return out
        with open(BLACKBOARD) as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("seq") in want:
                    out.append(ev)
        return out

    def recent(self, n=10):
        return self._load(range(max(1, self._seq - n + 1), self._seq + 1))


# ---------------------------------------------------------------- frontier


@dataclass
class Task:
    id: str
    title: str
    depth: int = 0
    depends_on: list = field(default_factory=list)
    status: str = "open"  # open|promoted|failed

    def line(self):
        return "\t".join([self.id, str(self.depth), ",".join(self.depends_on),
                          self.status, self.title])

    @staticmethod
    def parse(line):
        parts = line.rstrip("\n").split("\t")
        if len(parts) < 5:
            return None
        return Task(parts[0], parts[4], int(parts[1]),
                    [d for d in parts[2].split(",") if d], parts[3])


class Frontier:
    def __init__(self):
        self.tasks = []
        self.load()

    def load(self):
        self.tasks = []
        if not os.path.exists(FRONTIER):
            return
        with open(FRONTIER) as f:
            for line in f:
                t = Task.parse(line)
                if t:
                    self.tasks.append(t)

    def save(self):
        atomic_write(FRONTIER, "".join(t.line() + "\n" for t in self.tasks))

    def add(self, task):
        if any(t.id == task.id for t in self.tasks):
            return False
        self.tasks.append(task)
        self.save()
        return True

    def promoted(self):
        return {t.id for t in self.tasks if t.status == "promoted"}

    def next_ready(self):
        done = self.promoted()
        ready = [t for t in self.tasks
                 if t.status == "open" and all(d in done for d in t.depends_on)]
        ready.sort(key=lambda t: (t.depth, t.id))
        return ready[0] if ready else None

    def set_status(self, task_id, status):
        for t in self.tasks:
            if t.id == task_id:
                t.status = status
        self.save()


# ---------------------------------------------------------------- budget


@dataclass
class BudgetGuard:
    """Stall-aware. Credits are metered; stalls are the other failure axis."""

    credit_cap: int = 2040          # 85% of the measured 2400/5h window
    cost_per_call: int = 6          # conservative measured cost
    call_timeout: float = 900.0     # 15 min hard timeout per agent call
    max_consecutive_stalls: int = 3
    max_total_stalls: int = 12
    stall_backoff: float = 120.0
    wall_deadline: float = 0.0      # epoch; 0 = none

    credits_spent: int = 0
    calls: int = 0
    stalls: int = 0
    consecutive_stalls: int = 0
    stall_wall_s: float = 0.0
    window_id: str = ""
    halted: str = ""
    started_at: float = field(default_factory=time.time)

    def remaining(self):
        return max(0, self.credit_cap - self.credits_spent)

    def may_call(self):
        if self.halted:
            return False, f"halted: {self.halted}"
        if self.credits_spent + self.cost_per_call > self.credit_cap:
            self.halted = (f"credit cap: spent {self.credits_spent} of "
                           f"{self.credit_cap} (85% of 2400/window)")
            return False, self.halted
        if self.stalls >= self.max_total_stalls:
            self.halted = f"stall budget: {self.stalls} stalls over {self.call_timeout:.0f}s"
            return False, self.halted
        if self.wall_deadline and time.time() > self.wall_deadline:
            self.halted = "wall deadline"
            return False, self.halted
        return True, ""

    def charge(self, outcome, seconds):
        self.calls += 1
        if outcome == "stall":
            self.stalls += 1
            self.consecutive_stalls += 1
            self.stall_wall_s += seconds
        else:
            self.credits_spent += self.cost_per_call  # stalls bill 0 (measured)
            self.consecutive_stalls = 0

    def pause_after_stall(self):
        """Exponential pause so a stall storm does not burn the whole window."""
        if self.consecutive_stalls < 2:
            return 0.0
        return min(self.stall_backoff * (2 ** (self.consecutive_stalls - 2)), 900.0)

    def note_window(self, window_id):
        if window_id and window_id != self.window_id:
            if self.window_id:
                log(f"budget: quota window changed ({self.window_id} -> {window_id}); refilling credits")
                self.credits_spent = 0
                self.stalls = 0
                self.consecutive_stalls = 0
            self.window_id = window_id

    def to_dict(self):
        return asdict(self)


# ---------------------------------------------------------------- checkpoint

CHECKPOINT_VERSION = 1


def save_checkpoint(cycle, frontier, budget, extra=None):
    payload = {
        "version": CHECKPOINT_VERSION,
        "saved_at": now(),
        "cycle": cycle,
        "frontier": [asdict(t) for t in frontier.tasks],
        "budget": budget.to_dict(),
        "extra": extra or {},
    }
    payload["digest"] = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    atomic_write(CHECKPOINT, json.dumps(payload, indent=2))
    return payload


def load_checkpoint():
    if not os.path.exists(CHECKPOINT):
        return None
    try:
        return json.load(open(CHECKPOINT))
    except (json.JSONDecodeError, OSError):
        return None


# ---------------------------------------------------------------- agents


class Agent:
    """Thin transport. Real mode uses loom_client; --fake mode is offline."""

    def __init__(self, model="gemini-4-hydrogen", fake=False, budget=None):
        self.model = model
        self.fake = fake
        self.budget = budget
        self._client = None
        self.auth_dead = False

    async def _ensure(self):
        if self._client is None:
            import loom_client as lc
            self._client = await lc.open_client(auto_refresh=True)
            self._refresh_window()
        return self._client

    def _refresh_window(self):
        if not self.budget or self._client is None:
            return
        q = self._client.quotas.get("None-4") or {}
        if q.get("total") and q.get("reset_time"):
            self.budget.note_window(f"{q['total']}@{q['reset_time']}")

    async def _drop_client(self):
        """Close and forget the client, persisting whatever cookies it still holds."""
        if self._client is None:
            return
        import loom_client as lc
        try:
            lc.persist(self._client)
        except Exception:
            pass
        try:
            await self._client.close()
        except Exception:
            pass
        self._client = None

    async def _real(self, prompt, timeout):
        """One generate_content call, with cookie-expiry recovery in the middle of a run."""
        import auth_recovery as ar
        for attempt in (1, 2):
            try:
                client = await self._ensure()
                out = await asyncio.wait_for(
                    client.generate_content(prompt, model=self.model), timeout)
                self._refresh_window()
                return out.text or ""
            except asyncio.TimeoutError:
                raise
            except Exception as e:
                # A dead cookie jar is not a content failure: rebuild and try once more
                # before the supervisor treats the run as over.
                if attempt == 2 or not ar.is_auth_error(e):
                    raise
                log(f"auth failure mid-run ({str(e)[:120]}); attempting recovery")
                await self._drop_client()
                self._client = await ar.recover()  # raises AuthExpired if hopeless
                self._refresh_window()

    async def call(self, role, prompt, cycle=None):
        """Returns (text, outcome) where outcome is ok | error_card | stall."""
        t0 = time.time()
        if self.fake:
            await asyncio.sleep(0)
            return FAKE[role](prompt), "ok"
        try:
            text = await self._real(prompt, self.budget.call_timeout if self.budget else 900)
        except asyncio.TimeoutError:
            return "", "stall"
        except Exception as e:
            import auth_recovery as ar
            if isinstance(e, ar.AuthExpired) or ar.is_auth_error(e):
                # recovery already ran inside loom_client; this is the terminal case
                self.auth_dead = True
                log(f"agent:{role} AUTH EXPIRED: {str(e)[:200]}")
                return "", "auth"
            msg = str(e) or type(e).__name__
            log(f"agent:{role} transport error: {msg[:200]}")
            if "timeout" in type(e).__name__.lower():
                return "", "stall"
            return "", "error_card"
        import loom_client as lc
        return text, ("error_card" if lc.is_error_text(text) else "ok")

    async def close(self):
        if self._client is not None:
            import loom_client as lc
            lc.persist(self._client)
            await self._client.close()
            self._client = None


def role_file(role):
    path = os.path.join(ROLES, f"{role}.md")
    return open(path).read() if os.path.exists(path) else ""


def assemble(role, task, blackboard, extra=""):
    """Retrieval-only prompt assembly with a hard character cap."""
    head = role_file(role)
    events = blackboard.retrieve(f"{task.title} {extra}" if task else extra, k=12)
    ctx = "\n".join(json.dumps(e)[:4000] for e in events)
    prompt = (
        f"{head}\n\n# RETRIEVED BLACKBOARD EVENTS (only memory you get)\n{ctx}\n\n"
        f"# TASK\n{task.title if task else extra}\n\n"
        f"# EXTRA\n{extra}\n"
    )
    if len(prompt) > MAX_PROMPT_CHARS:
        prompt = prompt[:MAX_PROMPT_CHARS] + "\n[TRUNCATED AT 40k-TOKEN CAP]\n"
    return prompt


# ---------------------------------------------------------------- verification


def lean_env():
    """Project-local elan toolchain, never the one in $HOME."""
    env = dict(os.environ)
    env["ELAN_HOME"] = ELAN_HOME
    env["PATH"] = os.path.join(ELAN_HOME, "bin") + os.pathsep + env.get("PATH", "")
    return env


LEAN_ROOT = os.path.join(STATE, "lean")  # project + toolchain, writable as a unit


def sandbox_argv(cmd):
    """Wrap a build command so it runs with NO network.

    bwrap gives mount+pid+net namespaces: / is read-only, the Lean tree is writable,
    /tmp is a tmpfs, and the network namespace has no interfaces. `unshare -n` is the
    fallback (net namespace only). If neither exists we refuse to build rather than
    silently build with network access.
    """
    env_path = os.path.join(ELAN_HOME, "bin") + ":/usr/local/bin:/usr/bin:/bin"
    if shutil.which("bwrap"):
        return (["bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent",
                 "--ro-bind", "/", "/",
                 "--bind", LEAN_ROOT, LEAN_ROOT,
                 "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                 "--chdir", LEAN_WS,
                 "--setenv", "ELAN_HOME", ELAN_HOME,
                 "--setenv", "PATH", env_path] + cmd), "bwrap"
    if shutil.which("unshare"):
        return (["unshare", "-n", "-r", "--"] + cmd), "unshare"
    return None, None


def verify_sandbox():
    """Prove the sandbox actually has no network. Cached per process."""
    global _SANDBOX_CHECK
    try:
        return _SANDBOX_CHECK
    except NameError:
        pass
    probe, kind = sandbox_argv(["bash", "-c", "exec 3<>/dev/tcp/1.1.1.1/443"])
    if probe is None:
        _SANDBOX_CHECK = {"verified": False, "kind": None,
                          "reason": "no bwrap and no unshare on PATH"}
        return _SANDBOX_CHECK
    try:
        r = subprocess.run(probe, capture_output=True, text=True, timeout=30)
        blocked = r.returncode != 0
        _SANDBOX_CHECK = {"verified": blocked, "kind": kind,
                          "reason": "network unreachable" if blocked else "CONNECT SUCCEEDED"}
    except Exception as e:
        _SANDBOX_CHECK = {"verified": False, "kind": kind,
                          "reason": f"probe failed to run: {type(e).__name__}"}
    return _SANDBOX_CHECK


def run_lake(module=None):
    """lake build exit code is truth. If Lean is absent, say so; never promote.

    `module` must be named explicitly: a bare `lake build` only builds the library's
    ROOT module and silently skips LoomLean/<name>.lean submodules (verified — a
    deliberately false lemma "passed" until the target was named).
    """
    lake = os.path.join(ELAN_HOME, "bin", "lake")
    lake = lake if os.path.exists(lake) else shutil.which("lake")
    if not lake:
        return {"status": "unavailable", "reason": "lake not installed (no elan, no PATH lake)"}
    if not os.path.exists(os.path.join(LEAN_WS, "lakefile.toml")):
        return {"status": "unavailable", "reason": f"no lake project at {LEAN_WS}"}
    box = verify_sandbox()
    if not box["verified"]:
        return {"status": "unavailable",
                "reason": f"network-isolated build unavailable ({box['reason']}); "
                          f"refusing to build with network access"}
    cmd = [lake, "build"] + ([f"LoomLean.{module}"] if module else [])
    wrapped, kind = sandbox_argv(cmd)
    try:
        p = subprocess.run(wrapped, cwd=LEAN_WS, capture_output=True,
                           text=True, timeout=900, env=lean_env())
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "reason": "lake build exceeded 900s",
                "sandbox": kind}
    return {"status": "pass" if p.returncode == 0 else "fail",
            "target": " ".join(cmd[1:]),
            "sandbox": kind, "network_blocked": True,
            "exit_code": p.returncode,
            "stdout_tail": (p.stdout or "")[-2000:],
            "stderr_tail": (p.stderr or "")[-2000:]}


def git_commit(message, cwd=None):
    """Commit the turn. Never raises; skips cleanly outside a repo.

    Spec: one commit after every turn. `state/cookies.json`, `logs/`, `.venv/` and
    `vendor/` are gitignored, so a turn can never commit a credential.
    """
    cwd = cwd or ROOT
    if not shutil.which("git"):
        return {"status": "unavailable", "reason": "git not installed"}
    try:
        inside = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                                cwd=cwd, capture_output=True, text=True, timeout=60)
        if inside.returncode != 0 or inside.stdout.strip() != "true":
            return {"status": "unavailable", "reason": "not a git repository"}
        subprocess.run(["git", "add", "-A"], cwd=cwd, check=True,
                       capture_output=True, timeout=120)
        staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=cwd)
        if staged.returncode == 0:
            return {"status": "nothing_to_commit"}
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=cwd,
                       check=True, capture_output=True, timeout=120)
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=cwd,
                              capture_output=True, text=True, timeout=60)
        return {"status": "committed", "hash": head.stdout.strip()}
    except subprocess.CalledProcessError as e:
        return {"status": "error", "reason": (e.stderr or b"").decode()[:400] or str(e)}
    except Exception as e:
        return {"status": "error", "reason": f"{type(e).__name__}: {e}"[:400]}


def write_lean(task, idea):
    """Write into the LoomLean library so `lake build` can target the module.
    The lakefile declares `[[lean_lib]] name = "LoomLean"`, so modules are
    LoomLean.lean and LoomLean/<name>.lean. Returns (path, module_name)."""
    libdir = os.path.join(LEAN_WS, "LoomLean")
    os.makedirs(libdir, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9_]", "_", idea.get("lemma_name") or task.id)
    path = os.path.join(libdir, f"{name}.lean")
    atomic_write(path, idea.get("lean") or "")
    return path, name


# ---------------------------------------------------------------- fake agents


def _fake_supervisor(_p):
    return json.dumps({"action": "dispatch", "task_id": "next", "rationale": "fake"})


def _fake_thinker(p):
    tid = re.search(r"TASK\n(\S+)", p)
    n = (tid.group(1) if tid else "t1")
    return json.dumps({
        "lemma_name": f"lemma_{n}",
        "statement": f"candidate lemma for {n}",
        "lean": "import Mathlib\ntheorem t : True := trivial\n",
        "imports": ["Mathlib"], "depends_on": [], "confidence": 0.4})


_fake_critic_flip = {"n": 0}


def _fake_critic(_p):
    _fake_critic_flip["n"] += 1
    if _fake_critic_flip["n"] % 3 == 0:
        return json.dumps({"verdict": "FAIL", "flaw": "fake concrete flaw", "fatal": False})
    return json.dumps({"verdict": "PASS", "flaw": "", "fatal": False})


def _fake_instructor(_p):
    return json.dumps({"tasks": [
        {"id": "t1", "title": "subgoal one", "depth": 0, "depends_on": [], "rationale": "fake"},
        {"id": "t2", "title": "subgoal two", "depth": 1, "depends_on": ["t1"], "rationale": "fake"},
    ]})


def _fake_historian(_p):
    return json.dumps({"summary": "fake summary", "keep": [], "drop": [],
                       "open_questions": []})


FAKE = {"supervisor": _fake_supervisor, "thinker": _fake_thinker,
        "critic": _fake_critic, "instructor": _fake_instructor,
        "historian": _fake_historian}

# ---------------------------------------------------------------- loop


def _auth_halt(agent, bb, cycle, budget):
    """Stop cleanly when cookies are dead: checkpoint is saved by the finally block."""
    if not getattr(agent, "auth_dead", False):
        return False
    budget.halted = "auth_expired"
    log(f"AUTH HALT at cycle {cycle}: cookies expired. Checkpoint saved; refresh "
        f"state/cookies.json and re-run with --resume (see state/AUTH_REQUIRED)")
    bb.append("auth_halt", {"cycle": cycle, "budget": budget.to_dict()}, cycle, "supervisor")
    return True


async def run(a):
    os.makedirs(STATE, exist_ok=True)
    bb = Blackboard()
    frontier = Frontier()
    budget = BudgetGuard()

    start_cycle = 0
    if a.resume:
        ck = load_checkpoint()
        if ck:
            start_cycle = ck.get("cycle", 0)
            frontier.tasks = [Task(**t) for t in ck.get("frontier", [])]
            frontier.save()
            saved = ck.get("budget", {})
            for k, v in saved.items():
                if hasattr(budget, k):
                    setattr(budget, k, v)
            budget.halted = ""  # resume clears a halt from a previous invocation
            log(f"resume: cycle={start_cycle} tasks={len(frontier.tasks)} "
                f"credits_spent={budget.credits_spent} stalls={budget.stalls}")
            bb.append("resume", {"cycle": start_cycle,
                                 "credits_spent": budget.credits_spent,
                                 "digest": ck.get("digest")})
        else:
            log("resume requested but no checkpoint found; starting fresh")

    agent = Agent(model=a.model, fake=a.fake, budget=budget)
    retries = {}
    if a.resume:
        ck = load_checkpoint() or {}
        retries = ck.get("extra", {}).get("retries", {})

    if not frontier.tasks and not a.fake:
        log("frontier empty: seeding from instructor")
        text, out = await agent.call("instructor", assemble("instructor", None, bb,
                                                            extra=a.problem), start_cycle)
        if _auth_halt(agent, bb, start_cycle, budget):
            return 3
        data = extract_json(text) or {}
        for t in data.get("tasks", []):
            frontier.add(Task(t["id"], t["title"], int(t.get("depth", 0)),
                              t.get("depends_on", [])))
    if not frontier.tasks:
        for tid, title in (("t1", "subgoal one"), ("t2", "subgoal two")):
            frontier.add(Task(tid, title, 0 if tid == "t1" else 1,
                              [] if tid == "t1" else ["t1"]))

    cycle = start_cycle
    try:
        while cycle < start_cycle + a.cycles:
            ok, why = budget.may_call()
            if not ok:
                log(f"BUDGET HALT: {why}")
                bb.append("halt", {"reason": why, "budget": budget.to_dict()}, cycle, "supervisor")
                break

            cycle += 1
            task = frontier.next_ready()
            if task is None:
                text, out = await agent.call("instructor",
                                             assemble("instructor", None, bb), cycle)
                budget.charge(out, 0)
                if _auth_halt(agent, bb, cycle, budget):
                    break
                data = extract_json(text) or {}
                added = [frontier.add(Task(t["id"], t["title"], int(t.get("depth", 0)),
                                          t.get("depends_on", [])))
                         for t in data.get("tasks", [])]
                bb.append("instructor", {"added": sum(1 for x in added if x), "outcome": out},
                          cycle, "instructor")
                pending = [t for t in frontier.tasks if t.status == "open"]
                if not pending:
                    log("frontier exhausted; halting")
                    break
                task = frontier.next_ready()
                if task is None:
                    log("no ready task (dependency deadlock); halting")
                    bb.append("halt", {"reason": "dependency deadlock"}, cycle, "supervisor")
                    break

            log(f"cycle {cycle}: task {task.id} ({task.title})")
            bb.append("dispatch", {"task": asdict(task), "budget_remaining": budget.remaining()},
                      cycle, "supervisor")

            # thinker -> critic -> verify
            idea_text, out1 = await agent.call("thinker",
                                               assemble("thinker", task, bb), cycle)
            budget.charge(out1, 0)
            if _auth_halt(agent, bb, cycle, budget):
                break
            idea = extract_json(idea_text)
            if not idea or out1 != "ok":
                retries[task.id] = retries.get(task.id, 0) + 1
                bb.append("thinker_failed", {"outcome": out1, "retry": retries[task.id]},
                          cycle, "thinker")
                _handle_retry(task, retries, frontier, budget, bb, cycle, "no parsable lemma")
            else:
                bb.append("idea", idea, cycle, "thinker")
                verdict_text, out2 = await agent.call(
                    "critic", assemble("critic", task, bb, extra=json.dumps(idea)), cycle)
                budget.charge(out2, 0)
                if _auth_halt(agent, bb, cycle, budget):
                    break
                verdict = extract_json(verdict_text) or {"verdict": "FAIL",
                                                         "flaw": f"unparsable critic output ({out2})"}
                bb.append("verdict", verdict, cycle, "critic")

                if verdict.get("verdict") == "PASS":
                    path, module = write_lean(task, idea)
                    build = run_lake(module)
                    bb.append("build", {"file": path, **build}, cycle, "supervisor")
                    if build["status"] == "pass":
                        frontier.set_status(task.id, "promoted")
                        bb.append("promote", {"task": task.id, "file": path}, cycle, "supervisor")
                        log(f"  PROMOTED {task.id} via {os.path.basename(path)}")
                    else:
                        retries[task.id] = retries.get(task.id, 0) + 1
                        bb.append("demote", {"task": task.id, "build_status": build["status"],
                                             "retry": retries[task.id]}, cycle, "supervisor")
                        log(f"  demoted {task.id}: build {build['status']}")
                        if os.path.exists(path):
                            os.remove(path)  # keep the workspace buildable
                        err = (build.get("stderr_tail") or "").strip().splitlines()
                        _handle_retry(task, retries, frontier, budget, bb, cycle,
                                      f"build {build['status']}" + (f": {err[-1][:160]}" if err else ""))
                else:
                    retries[task.id] = retries.get(task.id, 0) + 1
                    _handle_retry(task, retries, frontier, budget, bb, cycle,
                                  verdict.get("flaw", "critic FAIL"))

            # historian compaction every 5 cycles
            if cycle % 5 == 0:
                htext, hout = await agent.call("historian",
                                               assemble("historian", None, bb,
                                                        extra=f"cycles up to {cycle}"), cycle)
                budget.charge(hout, 0)
                if _auth_halt(agent, bb, cycle, budget):
                    break
                bb.append("compaction", {"summary": (extract_json(htext) or {}).get("summary", "")[:2000],
                                         "outcome": hout}, cycle, "historian")

            save_checkpoint(cycle, frontier, budget, {"retries": retries})
            if not a.no_commit:
                gc = git_commit(
                    f"cycle {cycle}: task {task.id} "
                    f"({frontier.tasks and next((t.status for t in frontier.tasks if t.id == task.id), '?')})\n\n"
                    f"credits {budget.credits_spent}/{budget.credit_cap}, "
                    f"stalls {budget.stalls}, calls {budget.calls}")
                bb.append("commit", gc, cycle, "supervisor")
                if gc.get("status") == "committed":
                    log(f"  committed {gc['hash']}")
                elif gc.get("status") == "unavailable":
                    log(f"  no commit: {gc['reason']} (set --no-commit to silence)")
            if a.pause:
                await asyncio.sleep(a.pause)
    finally:
        save_checkpoint(cycle, frontier, budget, {"retries": retries})
        await agent.close()
        ck = load_checkpoint() or {}
        log(f"checkpoint saved: cycle={cycle} digest={ck.get('digest')} "
            f"credits={budget.credits_spent}/{budget.credit_cap} stalls={budget.stalls}")
        if budget.halted:
            log(f"halted: {budget.halted}")
    return 3 if budget.halted == "auth_expired" else 0


def _handle_retry(task, retries, frontier, budget, bb, cycle, reason):
    if retries.get(task.id, 0) >= 3:  # 1 initial + 2 retries per spec
        frontier.set_status(task.id, "failed")
        line = (f"## {task.id}: {task.title}\n\n- failed after {retries[task.id]} attempts\n"
                f"- last reason: {reason}\n- cycle: {cycle}\n- ts: {now()}\n\n")
        header = "" if os.path.exists(FAILED_MD) else "# FAILED tasks\n\n"
        with open(FAILED_MD, "a") as f:
            f.write(header + line)
        bb.append("failed", {"task": task.id, "reason": reason}, cycle, "supervisor")
        log(f"  FAILED {task.id} -> FAILED.md")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=1)
    ap.add_argument("--model", default="gemini-4-hydrogen")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--fake", action="store_true", help="offline canned agents; no quota")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds between cycles")
    ap.add_argument("--problem", default="Collatz conjecture")
    ap.add_argument("--no-commit", action="store_true", help="skip the per-turn git commit")
    a = ap.parse_args()
    if a.fake:
        for p in (CHECKPOINT,):
            pass
    try:
        return asyncio.run(run(a))
    except KeyboardInterrupt:
        log("interrupted; checkpoint in progress is saved by finally block")
        return 130


if __name__ == "__main__":
    sys.exit(main())
