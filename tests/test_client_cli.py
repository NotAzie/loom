import json
import io
import os

from loom_api.client_cli import terminal_rich_output, confirm_action, render_table, print_json

from loom_api.client_cli import LoomConfig, build_parser, main


def test_terminal_rich_output_honors_no_color(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    assert terminal_rich_output() is False


def test_confirm_action_requires_tty(monkeypatch):
    monkeypatch.delenv("LOOM_ASSUME_YES", raising=False)
    assert confirm_action("Delete?") is False


def test_plain_table_fallback(monkeypatch, capsys):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    render_table(["ID", "Status"], [["one", "ok"]])
    assert "one\tok" in capsys.readouterr().out


def test_compact_json(monkeypatch, capsys):
    monkeypatch.setenv("LOOM_COMPACT_OUTPUT", "1")
    print_json({"ok": True, "count": 2})
    output = capsys.readouterr().out.strip()
    assert json.loads(output) == {"ok": True, "count": 2}
    assert " " not in output


def test_help_has_examples():
    help_text = build_parser().format_help()
    assert "loom status" in help_text
    assert "loom project create" in help_text


def test_terminal_rich_output_honors_dumb_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert terminal_rich_output() is False


def test_client_config_roundtrip(tmp_path):
    config = LoomConfig(tmp_path / "loom" / "config.json")
    config.save({"url": "http://example.test", "api_key": "secret"})
    assert config.get("url") == "http://example.test"


def test_no_argument_launches_interactive(monkeypatch, tmp_path):
    from loom_api import client_cli

    monkeypatch.setenv("LOOM_CONFIG_DIR", str(tmp_path / "loom"))
    monkeypatch.setattr(client_cli, "_interactive_shell", lambda config: 17)
    assert client_cli.main([]) == 17


def test_bare_parent_command_defaults_are_defined():
    from loom_api.client_cli import FRIENDLY_DEFAULTS

    assert FRIENDLY_DEFAULTS["session"] == ["session", "list"]
    assert FRIENDLY_DEFAULTS["project"] == ["project", "list"]
    assert FRIENDLY_DEFAULTS["auth"] == ["auth", "status"]


def test_client_parser_commands():
    parser = build_parser()
    args = parser.parse_args(["project", "create", "investigate", "the", "problem", "--json"])
    assert args.command == "project"
    assert args.action == "create"


def test_client_config_set(tmp_path, monkeypatch):
    config_dir = tmp_path / "loom"
    monkeypatch.setenv("LOOM_CONFIG_DIR", str(config_dir))
    assert main(["config", "set", "url", "https://remote.example"]) == 0
    config = LoomConfig()
    assert config.get("url") == "https://remote.example"


def test_client_session_and_completion_parser():
    parser = build_parser()
    assert parser.parse_args(["session", "use", "ses_test"]).action == "use"
    assert parser.parse_args(["completion", "bash"]).shell == "bash"


def test_client_auth_logout(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_CONFIG_DIR", str(tmp_path / "loom"))
    assert main(["auth", "login", "--api-key", "loom_test_key"]) == 0
    assert main(["auth", "logout"]) == 0
    assert "loom_test_key" not in (tmp_path / "loom" / "config.json").read_text()
