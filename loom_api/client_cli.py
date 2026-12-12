from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .sdk import LoomClient, LoomSDKError


def config_dir() -> Path:
    override = os.getenv("LOOM_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    appdata = os.getenv("APPDATA")
    if appdata:
        return Path(appdata) / "loom"
    xdg = os.getenv("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "loom"
    return Path.home() / ".config" / "loom"


class LoomConfig:
    def __init__(self, path: Path | None = None):
        self.path = path or (config_dir() / "config.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            value = json.loads(self.path.read_text())
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}

    def save(self, value: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def get(self, key: str, default: Any = None) -> Any:
        env = {
            "url": "LOOM_URL",
            "api_key": "LOOM_API_KEY",
            "model": "LOOM_MODEL",
        }.get(key)
        if env and os.getenv(env):
            return os.getenv(env)
        return self.load().get(key, default)


class CliError(Exception):
    pass


def eprint(message: str) -> None:
    print(f"loom: {message}", file=sys.stderr)


def print_json(value: Any) -> None:
    compact = os.getenv("LOOM_COMPACT_OUTPUT") == "1"
    print(json.dumps(value, ensure_ascii=False, sort_keys=not compact, separators=(',', ':') if compact else None))


def compact_project(project: dict[str, Any]) -> str:
    progress = project.get("progress") or {}
    confidence = progress.get("confidence")
    conf = f" confidence={confidence:.2f}" if isinstance(confidence, (int, float)) else ""
    return f"{project.get('id','')}\t{project.get('status','')}\t{project.get('objective','')}{conf}"


def make_client(config: LoomConfig) -> LoomClient:
    url = config.get("url", os.getenv("LOOM_URL", "http://127.0.0.1:8765"))
    key = config.get("api_key")
    timeout = float(config.get("timeout", os.getenv("LOOM_TIMEOUT", "300")))
    return LoomClient(str(url).rstrip("/"), api_key=key, timeout=timeout)


def retry_loop(operation, *, attempts: int = 3, delay: float = 0.5):
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return operation()
        except LoomSDKError as exc:
            if exc.status < 500 and exc.status not in (429, 408):
                raise
            last = exc
        except urllib.error.URLError as exc:
            last = exc
        except TimeoutError as exc:
            last = exc
        if attempt + 1 < attempts:
            time.sleep(delay * (2 ** attempt))
    raise last or CliError("operation failed")


def poll_job(client: LoomClient, job_id: str, interval: float, json_output: bool) -> dict[str, Any]:
    terminal = {"succeeded", "failed", "cancelled"}
    while True:
        job = retry_loop(lambda: client.job(job_id))
        status = job.get("status", "unknown")
        if not json_output:
            print(f"\r{job_id}\t{status}", end="", flush=True)
        if status in terminal:
            if not json_output:
                print()
            return job
        time.sleep(interval)


def poll_project(client: LoomClient, project_id: str, interval: float, json_output: bool) -> dict[str, Any]:
    terminal = {"completed", "needs_review", "cancelled", "failed"}
    while True:
        project = retry_loop(lambda: client.research_project(project_id))
        status = project.get("status", "unknown")
        progress = project.get("progress") or {}
        if not json_output:
            print(
                f"\r{project_id}\t{status}\tnodes={progress.get('nodes', 0)}"
                f"\tcompleted={progress.get('completed', 0)}"
                f"\tconfidence={progress.get('confidence', 0)}",
                end="",
                flush=True,
            )
        if status in terminal:
            if not json_output:
                print()
            return project
        time.sleep(interval)


def cmd_config(args: argparse.Namespace, config: LoomConfig) -> int:
    if args.action == "path":
        print(config.path)
        return 0
    value = config.load()
    if args.action == "get":
        print(config.get(args.key, ""))
        return 0
    if args.action == "set":
        value[args.key] = args.value
        config.save(value)
        print(args.key)
        return 0
    if args.action == "unset":
        value.pop(args.key, None)
        config.save(value)
        print(args.key)
        return 0
    print_json(value)
    return 0


def cmd_auth(args: argparse.Namespace, config: LoomConfig) -> int:
    if args.action == "login":
        key = args.api_key or os.getenv("LOOM_API_KEY")
        if not key:
            key = input("API key: ").strip()
        if not key:
            raise CliError("API key is required")
        value = config.load()
        value["api_key"] = key
        config.save(value)
        print("authenticated")
        return 0
    if args.action == "logout":
        value = config.load()
        value.pop("api_key", None)
        config.save(value)
        print("logged out")
        return 0
    value = config.load()
    print("authenticated" if value.get("api_key") or os.getenv("LOOM_API_KEY") else "anonymous")
    return 0


def terminal_rich_output() -> bool:
    return (
        sys.stdout.isatty()
        and not os.getenv("NO_COLOR")
        and os.getenv("TERM") != "dumb"
    )


def render_table(headers: list[str], rows: list[list[Any]], *, title: str | None = None) -> None:
    if not terminal_rich_output():
        if title:
            print(title)
        for row in rows:
            print("\t".join("" if value is None else str(value) for value in row))
        return
    try:
        from rich.console import Console
        from rich.table import Table

        table = Table(title=title, show_header=True, header_style="bold cyan", border_style="dim")
        for header in headers:
            table.add_column(header)
        for row in rows:
            table.add_row(*("" if value is None else str(value) for value in row))
        Console().print(table)
    except Exception:
        for row in rows:
            print("\t".join("" if value is None else str(value) for value in row))


def render_markdown(text: str) -> None:
    if not terminal_rich_output():
        print(text)
        return
    try:
        from rich.console import Console
        from rich.markdown import Markdown

        Console().print(Markdown(text))
    except Exception:
        print(text)


def confirm_action(summary: str) -> bool:
    if os.getenv("LOOM_ASSUME_YES") == "1":
        return True
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{summary}\nApprove? [y/N]: ").strip().lower()
        return answer in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def cmd_status(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    health = retry_loop(client.health)
    if args.json:
        print_json(health)
    else:
        status = health.get("status", "unknown")
        provider = health.get("provider", "unknown")
        ready = health.get("provider_ready", False)
        if terminal_rich_output():
            try:
                from rich.console import Console
                from rich.text import Text

                console = Console()
                console.print(Text("Server ", style="bold") + Text(status, style="bold green" if status == "ok" else "bold yellow"))
                console.print(Text("Provider ", style="bold") + Text(provider, style="cyan"))
                console.print(Text("Ready ", style="bold") + Text("yes" if ready else "no", style="green" if ready else "red"))
                return 0
            except Exception:
                pass
        print(f"{status}\tprovider={provider}\tready={ready}")
    return 0


def cmd_chat(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    session_file = config.path.with_name("current-session")
    session_id = args.session
    if args.resume:
        if session_file.exists():
            session_id = session_file.read_text().strip() or session_id
    model = args.model or config.get("model", "gemini-auto")

    def run_once(prompt: str) -> int:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": bool(args.stream),
            "temporary": False,
        }
        if session_id:
            body["session_id"] = session_id
        elif args.new or args.resume:
            body["session"] = {"new": True, "title": args.title or prompt[:80]}

        if not args.stream:
            completion = retry_loop(lambda: client.chat(**body))
            choice = completion.get("choices", [{}])[0]
            message = choice.get("message", {})
            if args.json:
                print_json(completion)
            else:
                content = message.get("content") or ""
                render_markdown(content)
            loom = completion.get("loom") or {}
            if loom.get("session_id"):
                session_file.write_text(loom["session_id"])
                if args.verbose:
                    eprint(f"session: {loom['session_id']}")
            return 0

        import hashlib

        stable_material = json.dumps(body, sort_keys=True, ensure_ascii=False)
        body["idempotency_key"] = "loom-cli-" + hashlib.sha256(stable_material.encode()).hexdigest()[:32]
        text_seen = False
        rendered_text = ""
        for attempt in range(3):
            retry_text = ""
            retry_tail_printed = 0
            retry_base = rendered_text
            try:
                for chunk in client.stream(**body):
                    choices = chunk.get("choices") or []
                    if choices:
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if text:
                            if attempt:
                                retry_text += text
                                if retry_text.startswith(retry_base):
                                    tail = retry_text[len(retry_base):]
                                    if len(tail) > retry_tail_printed:
                                        print(tail[retry_tail_printed:], end="", flush=True)
                                        retry_tail_printed = len(tail)
                                else:
                                    print(text, end="", flush=True)
                                    rendered_text += text
                            else:
                                print(text, end="", flush=True)
                                rendered_text += text
                            text_seen = True
                    loom = chunk.get("loom") or {}
                    if loom.get("session_id"):
                        session_file.write_text(loom["session_id"])
                if attempt and retry_text.startswith(retry_base):
                    rendered_text = retry_base + retry_text[len(retry_base):]
                break
            except KeyboardInterrupt:
                eprint("response interrupted")
                return 130
            except (LoomSDKError, urllib.error.URLError, TimeoutError) as exc:
                if attempt == 2:
                    raise
                if not args.json:
                    eprint(f"connection interrupted; reconnecting ({attempt + 1}/2)")
                time.sleep(0.5 * (2 ** attempt))
        if text_seen:
            print()
        return 0

    if args.prompt:
        prompt = " ".join(args.prompt)
        return run_once(prompt)

    print("loom chat (Ctrl-D to exit)")
    while True:
        try:
            prompt = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not prompt:
            continue
        if prompt in {"exit", "quit", ":q"}:
            return 0
        run_once(prompt)


def cmd_session(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    if args.action == "list":
        sessions = retry_loop(lambda: client.sessions(args.limit, args.offset))
        if args.json:
            print_json({"object": "list", "data": sessions})
        else:
            render_table(
                ["ID", "Title", "Messages"],
                [[session.get("id", ""), session.get("title") or "", session.get("message_count", 0)] for session in sessions],
                title="Sessions",
            )
        return 0
    if args.action == "show":
        session = retry_loop(lambda: client.session(args.session_id))
        print_json(session) if args.json else print(f"{session.get('id','')}\t{session.get('title') or ''}")
        return 0
    if args.action == "use":
        session = retry_loop(lambda: client.session(args.session_id))
        config.path.with_name("current-session").write_text(session["id"])
        print(session["id"])
        return 0
    if args.action == "delete":
        if not confirm_action(f"Delete session {args.session_id}?" ):
            print("not deleted")
            return 0
        result = retry_loop(lambda: client.delete_session(args.session_id))
        print_json(result) if args.json else print("deleted")
        return 0
    raise CliError("unknown session action")


def cmd_project(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    if args.action == "list":
        projects = retry_loop(lambda: client.research_projects(args.limit))
        if args.json:
            print_json({"object": "list", "data": projects})
        else:
            render_table(
                ["ID", "Status", "Objective", "Confidence"],
                [[project.get("id", ""), project.get("status", ""), project.get("objective", ""),
                  (project.get("progress") or {}).get("confidence", "")]
                 for project in projects],
                title="Research Projects",
            )
        return 0
    if args.action == "create":
        objective = " ".join(args.objective)
        budget: dict[str, Any] = {}
        if args.budget:
            budget = json.loads(args.budget)
        if args.background:
            created = retry_loop(lambda: client.create_research_project_background(objective, budget=budget))
        else:
            created = retry_loop(lambda: client.create_research_project(objective, budget=budget))
        if args.json:
            print_json(created)
            return 0
        if args.background:
            print(created.get("job_id", ""))
        else:
            print(created.get("id", ""))
        if args.watch and not args.background:
            poll_project(client, created["id"], args.interval, args.json)
        return 0
    if args.action == "show":
        project = retry_loop(lambda: client.research_project(args.project_id))
        print_json(project) if args.json else print(compact_project(project))
        return 0
    if args.action == "watch":
        project = poll_project(client, args.project_id, args.interval, args.json)
        print_json(project) if args.json else print(compact_project(project))
        return 0
    if args.action == "run":
        project = retry_loop(lambda: client.run_research_project(args.project_id))
        print_json(project) if args.json else print(compact_project(project))
        return 0
    if args.action == "cancel":
        if not confirm_action(f"Cancel research project {args.project_id}?"):
            print("not cancelled")
            return 0
        result = retry_loop(lambda: client.cancel_research_project(args.project_id))
        print_json(result) if args.json else print("cancelled")
        return 0
    raise CliError("unknown project action")


def cmd_job(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    if args.action == "list":
        jobs = retry_loop(lambda: client.jobs(args.limit, args.status))
        if args.json:
            print_json({"object": "list", "data": jobs})
        else:
            render_table(
                ["ID", "Status", "Kind"],
                [[job.get("id", ""), job.get("status", ""), job.get("kind", "")] for job in jobs],
                title="Jobs",
            )
        return 0
    if args.action == "show":
        job = retry_loop(lambda: client.job(args.job_id))
        print_json(job) if args.json else print(f"{job.get('id')}\t{job.get('status')}\t{job.get('kind')}")
        return 0
    if args.action == "watch":
        job = poll_job(client, args.job_id, args.interval, args.json)
        print_json(job) if args.json else print(f"{job.get('id')}\t{job.get('status')}")
        return 0
    if args.action == "cancel":
        if not confirm_action(f"Cancel job {args.job_id}?" ):
            print("not cancelled")
            return 0
        result = retry_loop(lambda: client.cancel_job(args.job_id))
        print_json(result) if args.json else print("cancelled")
        return 0
    raise CliError("unknown job action")


def cmd_file(args: argparse.Namespace, config: LoomConfig) -> int:
    client = make_client(config)
    if args.action == "list":
        files = retry_loop(lambda: client.files(args.limit, args.purpose))
        if args.json:
            print_json({"object": "list", "data": files})
        else:
            render_table(
                ["ID", "Bytes", "Filename"],
                [[record.get("id", ""), record.get("bytes", 0), record.get("filename", "")] for record in files],
                title="Files",
            )
        return 0
    if args.action == "upload":
        record = retry_loop(lambda: client.upload_file(args.path, args.purpose))
        print_json(record) if args.json else print(record.get("id", ""))
        return 0
    if args.action == "download":
        target = retry_loop(lambda: client.download_file(args.file_id, args.destination))
        print(target)
        return 0
    raise CliError("unknown file action")


def cmd_completion(args: argparse.Namespace, config: LoomConfig) -> int:
    shell = args.shell.lower()
    commands = "config auth status chat project session job file update completion"
    if shell == "bash":
        print("complete -W '" + commands + "' loom")
    elif shell == "zsh":
        print("compdef _gnu_generic loom")
    elif shell == "fish":
        print("complete -c loom -f -a '" + commands.replace(" ", " ") + "'")
    elif shell in {"powershell", "pwsh"}:
        print("Register-ArgumentCompleter -Native -CommandName loom -ScriptBlock {")
        print("    param($wordToComplete)")
        print("    'config','auth','status','chat','project','session','job','file','update','completion' | Where-Object { $_ -like \"$wordToComplete*\" }")
        print("}")
    else:
        raise CliError("supported shells: bash, zsh, fish, powershell")
    return 0


def cmd_update(args: argparse.Namespace, config: LoomConfig) -> int:
    import json
    import subprocess
    import urllib.request

    import shutil

    if shutil.which("pipx"):
        command = ["pipx", "upgrade", "loom-api"]
    else:
        command = [sys.executable, "-m", "pip", "install", "--upgrade", "loom-api"]
    if args.check:
        try:
            with urllib.request.urlopen("https://pypi.org/pypi/loom-api/json", timeout=10) as response:
                latest = json.loads(response.read()).get("info", {}).get("version", "unknown")
        except Exception as exc:
            raise CliError(f"update check failed: {exc}") from exc
        print(f"installed={__version__}\tlatest={latest}")
        return 0
    subprocess.run(command, check=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="loom",
        description="Control a remote Loom Research Operating System",
        epilog="Examples:\n  loom status\n  loom chat \"Analyze this design\"\n  loom project create \"Study migration safety\" --watch\n  loom session list\n  loom project list --json",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--quiet", action="store_true", help="suppress human progress output")
    parser.add_argument("--version", action="version", version=f"loom {__version__}")
    sub = parser.add_subparsers(dest="command", required=False)

    config = sub.add_parser("config", help="manage local CLI configuration")
    config.add_argument("action", choices=["get", "set", "unset", "path", "show"])
    config.add_argument("key", nargs="?")
    config.add_argument("value", nargs="?")
    config.set_defaults(handler=cmd_config)

    auth = sub.add_parser("auth", help="manage authentication")
    auth.add_argument("action", choices=["login", "logout", "status"])
    auth.add_argument("--api-key")
    auth.set_defaults(handler=cmd_auth)

    status = sub.add_parser("status", help="check server and provider status")
    status.add_argument("--json", action="store_true")
    status.set_defaults(handler=cmd_status)

    chat = sub.add_parser("chat", help="chat with the remote system")
    chat.add_argument("prompt", nargs="*")
    chat.add_argument("-m", "--model")
    chat.add_argument("-s", "--session")
    chat.add_argument("--resume", action="store_true")
    chat.add_argument("--new", action="store_true")
    chat.add_argument("--title")
    chat.add_argument("--stream", action="store_true", default=True)
    chat.add_argument("--no-stream", dest="stream", action="store_false")
    chat.add_argument("--json", action="store_true")
    chat.add_argument("--verbose", action="store_true")
    chat.set_defaults(handler=cmd_chat)

    project = sub.add_parser("project", help="manage research projects")
    project_sub = project.add_subparsers(dest="action", required=True)
    create = project_sub.add_parser("create")
    create.add_argument("objective", nargs="+")
    create.add_argument("--background", action="store_true")
    create.add_argument("--watch", action="store_true")
    create.add_argument("--budget")
    create.add_argument("--interval", type=float, default=2.0)
    create.add_argument("--json", action="store_true")
    list_project = project_sub.add_parser("list")
    list_project.add_argument("--limit", type=int, default=100)
    list_project.add_argument("--json", action="store_true")
    for name in ("show", "watch", "run", "cancel"):
        item = project_sub.add_parser(name)
        item.add_argument("project_id")
        item.add_argument("--interval", type=float, default=2.0)
    for name in ("show", "watch", "run", "cancel"):
        project_sub.choices[name].add_argument("--json", action="store_true")
    project.set_defaults(handler=cmd_project)

    session = sub.add_parser("session", help="manage remote chat sessions")
    session_sub = session.add_subparsers(dest="action", required=True)
    list_session = session_sub.add_parser("list")
    list_session.add_argument("--limit", type=int, default=100)
    list_session.add_argument("--offset", type=int, default=0)
    list_session.add_argument("--json", action="store_true")
    for name in ("show", "use", "delete"):
        item = session_sub.add_parser(name)
        item.add_argument("session_id")
        item.add_argument("--json", action="store_true")
    session.set_defaults(handler=cmd_session)

    job = sub.add_parser("job", help="manage background jobs")
    job_sub = job.add_subparsers(dest="action", required=True)
    list_job = job_sub.add_parser("list")
    list_job.add_argument("--limit", type=int, default=100)
    list_job.add_argument("--status")
    list_job.add_argument("--json", action="store_true")
    for name in ("show", "watch", "cancel"):
        item = job_sub.add_parser(name)
        item.add_argument("job_id")
        item.add_argument("--interval", type=float, default=2.0)
        item.add_argument("--json", action="store_true")
    job.set_defaults(handler=cmd_job)

    files = sub.add_parser("file", help="upload and download files")
    file_sub = files.add_subparsers(dest="action", required=True)
    upload = file_sub.add_parser("upload")
    upload.add_argument("path")
    upload.add_argument("--purpose", default="assistants")
    upload.add_argument("--json", action="store_true")
    download = file_sub.add_parser("download")
    download.add_argument("file_id")
    download.add_argument("destination")
    download.add_argument("--json", action="store_true")
    listing = file_sub.add_parser("list")
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--purpose")
    listing.add_argument("--json", action="store_true")
    files.set_defaults(handler=cmd_file)

    completion = sub.add_parser("completion", help="print shell completion instructions")
    completion.add_argument("shell", choices=["bash", "zsh", "fish", "powershell"])
    completion.set_defaults(handler=cmd_completion)

    update = sub.add_parser("update", help="update the Loom CLI")
    update.add_argument("--check", action="store_true")
    update.set_defaults(handler=cmd_update)

    return parser


FRIENDLY_DEFAULTS = {
    "session": ["session", "list"],
    "project": ["project", "list"],
    "job": ["job", "list"],
    "file": ["file", "list"],
    "auth": ["auth", "status"],
    "config": ["config", "show"],
}


def _interactive_shell(config: LoomConfig) -> int:
    import shlex

    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.history import FileHistory
        from prompt_toolkit.formatted_text import HTML
    except ImportError:
        eprint("interactive shell dependencies are missing")
        return 2

    history_dir = config.path.parent
    history_dir.mkdir(parents=True, exist_ok=True)
    history = FileHistory(str(history_dir / "history"))
    words = [
        "status", "chat", "project", "project list", "project create", "project watch",
        "project show", "project run", "project cancel", "session", "session list",
        "session use", "session show", "session delete", "job", "job list", "job watch",
        "job cancel", "file", "file list", "file upload", "file download", "auth",
        "auth status", "auth login", "auth logout", "config", "update", "help", "exit", "quit",
    ]
    completer = WordCompleter(words, ignore_case=True)
    session = PromptSession(history=history, completer=completer)

    print("loom 0.2.0")
    print("Type /help for commands or describe a research task in plain text. Ctrl-D to exit.")

    while True:
        try:
            line = session.prompt(HTML("<ansicyan><b>loom</b></ansicyan> <ansigreen>›</ansigreen> "))
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print("^C")
            continue

        line = line.strip()
        if not line:
            continue
        if line in {"exit", "quit", "/exit", "/quit", "q"}:
            return 0
        if line in {"clear", "/clear"}:
            os.system("cls" if os.name == "nt" else "clear")
            continue
        if line in {"help", "/help", "?"}:
            print("Commands: status, chat, project, session, job, file, auth, config, update")
            print("Prefix slash commands are accepted: /help, /status, /exit, /clear")
            continue

        try:
            if line.startswith("/"):
                line = line[1:].strip()
            argv = shlex.split(line)
        except ValueError as exc:
            eprint(str(exc))
            continue

        if argv[0] in {"status", "auth", "chat", "project", "session", "job", "file", "config", "update"}:
            if len(argv) == 1 and argv[0] in FRIENDLY_DEFAULTS:
                argv = FRIENDLY_DEFAULTS[argv[0]].copy()
            try:
                args = build_parser().parse_args(argv)
                args.handler(args, config)
            except SystemExit:
                eprint("try '<command> --help' or '/help' for available actions")
            except LoomSDKError as exc:
                eprint(str(exc))
            except (CliError, json.JSONDecodeError, ValueError, urllib.error.URLError) as exc:
                eprint(str(exc))
            continue

        args = argparse.Namespace(
            prompt=argv,
            model=None,
            session=None,
            resume=True,
            new=False,
            title=None,
            stream=True,
            json=False,
            verbose=False,
        )
        try:
            cmd_chat(args, config)
        except LoomSDKError as exc:
            eprint(str(exc))
        except (CliError, urllib.error.URLError, TimeoutError) as exc:
            eprint(str(exc))


def main(argv: Iterable[str] | None = None) -> int:
    parser = build_parser()
    raw_argv = list(argv) if argv is not None else None
    args = parser.parse_args(raw_argv)
    if getattr(args, "json", False):
        os.environ["LOOM_JSON_OUTPUT"] = "1"
    config = LoomConfig()
    try:
        if getattr(args, "handler", None) is None:
            return _interactive_shell(config)
        return int(args.handler(args, config) or 0)
    except LoomSDKError as exc:
        eprint(str(exc))
        return exc.status if exc.status in range(1, 128) else 1
    except (CliError, json.JSONDecodeError, ValueError, urllib.error.URLError) as exc:
        eprint(str(exc))
        return 2
    except KeyboardInterrupt:
        eprint("cancelled")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
