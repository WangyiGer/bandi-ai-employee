from __future__ import annotations

from pathlib import Path

from bandi.worker.tools.executor import ToolExecutor


def make_executor(tmp_path: Path, **kwargs):
    (tmp_path / "allowed").mkdir()
    (tmp_path / "denied").mkdir()
    (tmp_path / "allowed" / "a.txt").write_text("hello", encoding="utf-8")
    return ToolExecutor(tmp_path, allow=["allowed", "denied"], deny=["denied"],
                        allow_unsafe_tests=True, **kwargs)


def test_fs_read_and_list(tmp_path):
    executor = make_executor(tmp_path)
    read = executor.execute("fs.read", {"path": "allowed/a.txt"})
    assert read.ok and read.output == "hello"
    listing = executor.execute("fs.list", {"path": "allowed"})
    assert listing.ok and "a.txt" in listing.output


def test_fs_read_paginates_large_file(tmp_path):
    executor = make_executor(tmp_path)
    content = "".join(str(index % 10) for index in range(4500))
    (tmp_path / "allowed" / "large.txt").write_text(content, encoding="utf-8")

    first = executor.execute("fs.read", {"path": "allowed/large.txt"})
    assert first.ok
    assert len(first.output) == 2000
    assert first.metadata["truncated"] is True
    assert first.metadata["next_offset"] == 2000

    second = executor.execute("fs.read", {"path": "allowed/large.txt",
                                          "offset": first.metadata["next_offset"]})
    assert second.ok
    assert second.metadata["next_offset"] == 4000

    last = executor.execute("fs.read", {"path": "allowed/large.txt",
                                        "offset": second.metadata["next_offset"]})
    assert last.ok
    assert "truncated" not in last.metadata
    assert first.output + second.output + last.output == content


def test_shell_test_is_disabled_without_explicit_opt_in(tmp_path):
    executor = ToolExecutor(tmp_path, allow=["allowed"])
    result = executor.execute("shell.test", {"command": "python -m pytest --version"})
    assert not result.ok
    assert "disabled" in result.error


def test_fs_write(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("fs.write", {"path": "allowed/b.txt", "content": "世界"})
    assert result.ok
    assert (tmp_path / "allowed" / "b.txt").read_text(encoding="utf-8") == "世界"


def test_path_traversal_blocked(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("fs.read", {"path": "../outside.txt"})
    assert not result.ok
    assert "escapes" in result.error


def test_deny_boundary(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("fs.read", {"path": "denied/x.txt"})
    assert not result.ok
    assert "denied" in result.error


def test_fs_delete_requires_approval(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("fs.delete", {"path": "allowed/a.txt"})
    assert not result.ok
    assert "approval" in result.error
    approved = executor.execute("fs.delete", {"path": "allowed/a.txt"}, approval_id="apv-1")
    assert approved.ok
    assert not (tmp_path / "allowed" / "a.txt").exists()


def test_shell_test_allowed_and_output(tmp_path):
    import sys
    executor = make_executor(tmp_path)
    result = executor.execute("shell.test", {"command": [sys.executable, "-m", "pytest", "--version"]})
    assert result.ok
    assert "pytest" in result.output.lower()


def test_shell_test_rejects_python_eval(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("shell.test", {"command": ["python", "-c", "print(42)"]})
    assert not result.ok
    assert "python -m pytest" in result.error


def test_shell_metacharacters_blocked(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("shell.test", {"command": "python -c \"print(1)\"; echo hacked"})
    assert not result.ok
    assert "metacharacters" in result.error


def test_shell_exec_requires_approval(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("shell.exec", {"command": "python -c \"print(1)\""})
    assert not result.ok
    assert "approval" in result.error


def test_http_requires_allowlist(tmp_path):
    executor = make_executor(tmp_path)
    result = executor.execute("http.get", {"url": "https://example.com"})
    assert not result.ok
    assert "allowlisted" in result.error


def test_http_private_host_blocked(tmp_path):
    executor = make_executor(tmp_path, http_allow=["127.0.0.1"])
    result = executor.execute("http.get", {"url": "http://127.0.0.1:1"})
    assert not result.ok
    assert "private" in result.error


def test_http_dns_to_private_blocked(tmp_path, monkeypatch):
    import socket
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                  ("10.0.0.5", 0))])
    executor = make_executor(tmp_path, http_allow=["example.com"])
    result = executor.execute("http.get", {"url": "https://example.com"})
    assert not result.ok
    assert "private" in result.error


def test_mail_and_db_are_stubs_with_approval(tmp_path):
    executor = make_executor(tmp_path)
    mail = executor.execute("mail.send", {"to": "x"}, approval_id="apv-1")
    db = executor.execute("db.drop", {"name": "x"}, approval_id="apv-2")
    assert mail.ok and mail.metadata["stub"] is True
    assert db.ok and db.metadata["stub"] is True


def test_unknown_tool(tmp_path):
    result = make_executor(tmp_path).execute("nope", {})
    assert not result.ok
    assert "unknown tool" in result.error

def test_allow_dot_covers_whole_workspace_but_not_deny(tmp_path):
    (tmp_path / "README.md").write_text("hello", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("secret", encoding="utf-8")
    executor = ToolExecutor(tmp_path, allow=["."], deny=[".git"])
    assert executor.execute("fs.read", {"path": "README.md"}).ok
    denied = executor.execute("fs.read", {"path": ".git/config"})
    assert not denied.ok and "denied" in denied.error
