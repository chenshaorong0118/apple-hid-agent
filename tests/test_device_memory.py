"""Linux device notes: use only throwaway local directories and synthetic content."""
import json
import os
import stat
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from iphone_hub.config import Config
from iphone_hub.device_memory import DeviceMemory

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Device notes require POSIX fcntl and dir_fd")


@pytest.fixture
def base(monkeypatch):
    # CI can put TMPDIR inside the worktree, where device notes must never go.
    with tempfile.TemporaryDirectory(dir=os.path.realpath("/tmp")) as tmp:
        path = Path(tmp) / "data"
        monkeypatch.setenv("XDG_DATA_HOME", str(path))
        yield path


def _root(base):
    return base / "iphone-hub/device-memory/default"


def _memory():
    return DeviceMemory(Config(memory_enabled=True))


def _create(memory, page="wechat", *, owner=False, **fields):
    fields.setdefault("lines", [{"text": "从设置查看通知"}])
    return memory.handle("write", {"page": page, "revision": "new", **fields}, owner=owner)


def _read(memory, page="wechat"):
    return memory.handle("read", {"page": page})


def test_default_disabled_and_disabling_never_touches_disk(base, monkeypatch):
    monkeypatch.delenv("IPHONE_HUB_MEMORY_ENABLED", raising=False)
    cfg = Config.load(env_path=base / "absent")
    assert cfg.memory_enabled is Config().memory_enabled is False
    for op in ("list", "read", "write"):
        assert DeviceMemory(cfg).handle(op, {}) == {"ok": False, "error": "disabled"}
    assert not base.exists()
    monkeypatch.setenv("IPHONE_HUB_MEMORY_ENABLED", "1")
    cfg = Config.load(env_path=base / "absent")
    assert _create(DeviceMemory(cfg))["ok"]
    page = _root(base) / "wechat.json"
    saved = page.read_bytes()
    monkeypatch.setenv("IPHONE_HUB_MEMORY_ENABLED", "not-a-bool")
    disabled = DeviceMemory(Config.load(env_path=base / "absent"))
    assert _read(disabled)["error"] == "disabled"
    assert _create(disabled)["error"] == "disabled"
    assert page.read_bytes() == saved


def test_permissions_revision_and_atomic_replace_failure(base, monkeypatch):
    memory = _memory()
    result = _create(memory)
    root = _root(base)
    path = root / "wechat.json"
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    old = path.read_bytes()

    def fail(*args, **kwargs):
        assert len(list(root.iterdir())) == 2
        assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in root.iterdir())
        raise OSError("synthetic I/O error")

    monkeypatch.setattr(os, "replace", fail)
    update = {"page": "wechat", "revision": result["revision"], "summary": "新摘要"}
    assert memory.handle("write", update) == {"ok": False, "error": "unavailable"}
    assert path.read_bytes() == old and list(root.iterdir()) == [path]


def test_locked_lines_and_owner_metadata_survive_replace_and_append(base):
    memory = _memory()
    _create(memory, owner=True, lines=[{"text": "固定一", "locked": True}, {"text": "替换本行"},
                                      {"text": "固定二", "locked": True}])
    old = _read(memory)
    fixed = old["lines"][::2]
    assert all(r["author"] == "owner" for r in fixed)
    request = {"page": "wechat", "revision": old["revision"], "mode": "replace"}
    for attempt in ({"id": fixed[0]["id"], "text": "修改"},
                    {"id": fixed[0]["id"], "text": fixed[0]["text"], "locked": False},
                    {"text": "伪造", "author": "owner"},
                    {"text": "伪造", "updated_at": "yesterday"}):
        assert not memory.handle("write", {**request, "lines": [attempt]})["ok"]
        assert _read(memory) == old
    assert not memory.handle("write", {**request, "lines": [], "locked": False})["ok"]
    result = memory.handle("write", {**request, "lines": [{"text": "新内容"}]})
    assert result["preserved_locked_ids"] == [r["id"] for r in fixed]
    new = _read(memory)
    assert new["lines"][::2] == fixed and new["lines"][1]["author"] == "agent"
    first = memory.handle("write", {**request, "revision": new["revision"], "lines": []})
    assert _read(memory)["lines"] == fixed
    lock_page = memory.handle("write", {"page": "wechat", "revision": first["revision"], "locked": True}, owner=True)
    assert memory.handle("write", {"page": "wechat", "revision": lock_page["revision"],
                                   "summary": "改摘要"})["error"] == "locked"
    assert _read(memory)["lines"] == fixed


def test_owner_locks_while_agent_holds_stale_revision(base):
    owner, agent = _memory(), _memory()
    _create(owner)
    old = _read(agent)
    lock = {"page": "wechat", "revision": old["revision"], "mode": "update",
            "lines": [{"id": old["lines"][0]["id"], "locked": True}]}
    newer = owner.handle("write", lock, owner=True)
    assert newer["ok"]
    held = _read(owner)
    assert held["lines"][0]["locked"] and held["lines"][0]["text"] == old["lines"][0]["text"]
    stale = {**lock, "lines": [{"id": old["lines"][0]["id"], "text": "Agent update"}]}
    assert agent.handle("write", stale) == {"ok": False, "error": "conflict"}
    assert _read(owner) == held
    assert agent.handle("write", {**stale, "revision": newer["revision"]})["error"] == "locked"


def test_concurrent_writers_share_revision_boundary(base):
    rev = _create(_memory())["revision"]
    start = threading.Barrier(2)

    def writer(text):
        connection = _memory()
        start.wait(timeout=3)
        return connection.handle("write", {"page": "wechat", "revision": rev, "lines": [{"text": text}]})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, ("one", "two")))
    assert sum(reply["ok"] for reply in results) == 1
    assert {"ok": False, "error": "conflict"} in results
    assert len(_read(_memory())["lines"]) == 2


@pytest.mark.parametrize("line", [
    "密码", "ＰａｓｓＷＯＲＤ", "验证码: 2456", "OTP", "CVV=123", "api_key", "信用卡", "身分證",
    "1234567", "１２３－４５ ６７", "123.456.789", "+1 (555) 123-4567", "sk-synthetic",
    "line\nbreak", "x" * 301, "验\u200b证码",
])
def test_sensitive_or_invalid_text_rejected_before_publish(base, line):
    memory = _memory()
    assert not _create(memory, lines=[{"text": "first"}, {"text": line}])["ok"]
    assert not _create(memory, summary=line)["ok"]
    assert not list(_root(base).iterdir())


def test_secret_and_slug_rejection_without_echo(base):
    secret = "demo-value-not-public"
    memory = DeviceMemory(Config(memory_enabled=True, web_api_token=secret))
    assert _create(memory, summary=secret) == {"ok": False, "error": "sensitive"}
    assert _create(memory, page=secret) == {"ok": False, "error": "sensitive"}
    assert _create(memory, page="app-12345678")["error"] == "sensitive"
    assert not list(_root(base).iterdir())


def test_index_bigrams_topic_boost_and_isolation(base):
    memory = _memory()
    for page in ("about-you", "wechat", "settings"):
        assert _create(memory, page, summary="布局")["ok"]
    assert memory.handle("list", {})["pages"] == [
        {"page": name, "summary": "布局"} for name in ("about-you", "settings", "wechat")
    ]
    result = memory.handle("read", {"query": "wechat 通知"})
    assert result["matches"][0]["page"] == "wechat"
    assert result["matches"][0]["score"] == pytest.approx(result["matches"][1]["score"] + 0.5)
    assert memory.handle("read", {"query": "无关词汇"})["matches"] == []
    other = DeviceMemory(Config(memory_enabled=True, memory_device="second"))
    assert other.handle("list", {})["pages"] == []
    assert _read(other)["error"] == "not_found"


@pytest.mark.parametrize("slug", ["../page", "/page", ".", "app/page", "a\\b", "a--b", "A", "a" * 49])
def test_reject_bad_paths(base, slug):
    assert _create(_memory(), slug)["error"] == "invalid"
    assert _create(DeviceMemory(Config(memory_enabled=True, memory_device=slug)))["error"] == "invalid"


def test_deny_git_directory_and_symlink_paths(base, monkeypatch):
    repo = base.parent / "repo"
    repo.mkdir()
    (repo / ".git").touch()  # linked worktree
    monkeypatch.setenv("XDG_DATA_HOME", str(repo / "data"))
    assert _create(_memory())["error"] == "unavailable"
    assert not (repo / "data").exists()
    base.symlink_to(repo, target_is_directory=True)
    monkeypatch.setenv("XDG_DATA_HOME", str(base))
    assert _create(_memory())["error"] == "unavailable"
    assert not (repo / "iphone-hub").exists()


def test_bad_page_fails_closed(base):
    memory = _memory()
    _create(memory)
    root = _root(base)
    link = root / "alias.json"
    link.symlink_to(root / "wechat.json")
    assert _read(memory, "alias")["error"] == "unavailable"
    assert _create(memory, "alias")["error"] == "unavailable"
    page = root / "wechat.json"
    raw = json.loads(page.read_text())
    raw["lines"][0]["text"] = "verification code"
    page.write_text(json.dumps(raw))
    assert _read(memory) == {"ok": False, "error": "sensitive"}
    page.chmod(0o644)
    assert _read(memory)["error"] == "unavailable"


def test_row_limit_exact_length_and_rejected_update_preserve_page(base):
    memory = _memory()
    request = _create(memory, lines=[{"text": "a" * 300}] * 64)
    assert request["ok"]
    assert len(_read(memory)["lines"]) == 64
    path = _root(base) / "wechat.json"
    before = path.read_bytes()
    body = {"page": "wechat", "revision": request["revision"]}
    assert memory.handle("write", {**body, "lines": [{"text": "overflow"}]})["error"] == "limit"
    assert memory.handle("write", {**body, "mode": "replace",
                                   "lines": [{"text": "valid"}, {"text": "OTP"}]})["error"] == "sensitive"
    assert path.read_bytes() == before


def test_page_quota_and_count_limited_recall(base):
    memory = _memory()
    for index in range(64):
        assert _create(memory, page=f"topic-{index}")["ok"]
    assert _create(memory, page="overflow")["error"] == "limit"
    assert len(memory.handle("read", {"query": "通知"})["matches"]) == 10


def test_refuse_normal_git_checkout_and_bad_device(base, monkeypatch):
    repo = base.parent / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git/HEAD").write_text("ref: refs/heads/main\n")
    monkeypatch.setenv("XDG_DATA_HOME", str(repo / "data"))
    assert _create(_memory())["error"] == "unavailable"
    assert not (repo / "data").exists()
    monkeypatch.setenv("XDG_DATA_HOME", "relative-dir")
    assert _create(_memory())["error"] == "unavailable"
