"""Opt-in device notes. The daemon owns storage and assigns authors, IDs and timestamps."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .config import Config

_MAX_PAGES, _MAX_LINES, _MAX_BYTES = 64, 64, 128 * 1024
_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_SENSITIVE = re.compile(
    r"密码|密碼|口令|验证码|驗證碼|安全[码碼]|密钥|金鑰|令牌|私钥|私鑰|身份证|身份證|身分證|证件号|證件號"
    r"|银行|銀行|信用卡|卡号|卡號|账号|帳號|帐号|戶口|账户|帳戶|手机[号號]|手機[号號]|电话|電話"
    r"|password|passwd|passcode|verification[ _-]*code|one[ _-]*time|secret|api[ _-]*key|token"
    r"|private[ _-]*key|bearer|authorization|cookie|bank[ _-]*(?:card|account)|card[ _-]*(?:number|no)"
    r"|(?:id|account|phone)[ _-]*(?:number|no)|(?<![a-z])(?:pin|otp|cvv|cvc|2fa|ssn|iban)(?![a-z])"
    r"|(?<![a-z])sk[-_]|gh[pousr]_|github_pat_|akia[a-z0-9]{16}|[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+"
    r"|(?=[a-z0-9_+/=-]*[0-9_+/=])[a-z0-9_+/=-]{32,}"
    r"|\d[\d -]{5,}\d|\d(?:[\W_]*\d){6,}",
    re.IGNORECASE,
)


class _Refused(Exception):
    """Only fixed error codes are safe to return."""


def _slug(value: str) -> str:
    if not isinstance(value, str) or len(value) > 48 or not _SLUG.fullmatch(value):
        raise _Refused("invalid")
    if _SENSITIVE.search(value):
        raise _Refused("sensitive")
    return value


def _check_directory(fd: int) -> None:
    try:
        marker = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(marker.st_mode):
            # A worktree uses a .git file or a populated .git directory.
            # An empty .git mount point alone isn't a repository.
            os.stat(".git/HEAD", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise _Refused("unavailable")


@contextmanager
def _directory(device: str) -> Iterator[int]:
    # Linux: use anchored descriptors throughout, including temp file and rename.
    # A new open per operation makes the directory lock work across handler threads
    # and separate local daemons. Direct file editors should only edit when stopped.
    import fcntl

    root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not root.is_absolute() or ".." in root.parts or ".git" in root.parts:
        raise _Refused("unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in (*root.parts[1:], "iphone-hub", "device-memory", device):
            _check_directory(fd)
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass  # Concurrent directory creation.
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _Refused("unavailable")
        fcntl.flock(fd, fcntl.LOCK_EX)
        _check_directory(fd)
        yield fd
    finally:
        os.close(fd)


def _save(fd: int, name: str, document: dict) -> str:
    data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode()
    if len(data) > _MAX_BYTES:
        raise _Refused("limit")
    tmp = "." + secrets.token_hex(16) + ".tmp"
    out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(out, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=fd)
        except FileNotFoundError:
            pass
    return hashlib.sha256(data).hexdigest()


def _grams(text: str) -> set[str]:
    s = unicodedata.normalize("NFKC", text).casefold()
    return {s[i:i + 2] for i in range(max(1, len(s) - 1))}


def _unique(pairs: list[tuple[str, Any]]) -> dict:
    if len(dict(pairs)) != len(pairs):
        raise _Refused("invalid")
    return dict(pairs)


class DeviceMemory:
    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg

    def _text(self, value: str, limit: int = 300, *, empty: bool = False) -> None:
        if not isinstance(value, str) or len(value) > limit or not value.isprintable():
            raise _Refused("invalid")
        if not empty and not value.strip():
            raise _Refused("invalid")
        normalized = unicodedata.normalize("NFKC", value)
        keys = (self._cfg.web_api_token, self._cfg.mcp_bearer_token, self._cfg.openai_api_key)
        if _SENSITIVE.search(normalized) or any(k and k in normalized for k in keys):
            raise _Refused("sensitive")

    def _load(self, fd: int, page: str) -> tuple[dict, str]:
        try:
            raw_fd = os.open(page + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return {"page": page, "summary": "", "locked": False, "lines": []}, "new"
        with os.fdopen(raw_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1):
                raise _Refused("unavailable")
            data = stream.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise _Refused("limit")
        doc = json.loads(data.decode(), object_pairs_hook=_unique)
        if (not isinstance(doc, dict) or set(doc) != {"page", "summary", "locked", "lines"}
                or doc["page"] != page or type(doc["locked"]) is not bool
                or not isinstance(doc["lines"], list) or len(doc["lines"]) > _MAX_LINES):
            raise _Refused("invalid")
        self._text(doc["summary"], 120, empty=True)
        seen = set()
        for row in doc["lines"]:
            if (not isinstance(row, dict) or set(row) != {"id", "text", "author", "locked", "updated_at"}
                    or row["author"] not in ("agent", "owner") or type(row["locked"]) is not bool
                    or not re.fullmatch(r"[a-f0-9]{32}", row["id"]) or row["id"] in seen):
                raise _Refused("invalid")
            seen.add(row["id"])
            datetime.fromisoformat(row["updated_at"])
            self._text(row["text"])
        return doc, hashlib.sha256(data).hexdigest()

    def _index(self, fd: int, query: str | None) -> dict:
        rows = []
        if query is not None:
            self._text(query, 120)
            terms = _grams(query)
        names = sorted(name for name in os.listdir(fd) if name.endswith(".json"))
        if len(names) > _MAX_PAGES:
            raise _Refused("limit")
        for name in names:
            page = _slug(name[:-5])
            self._text(page)
            doc, revision = self._load(fd, page)
            if revision == "new":
                continue
            if query is None:
                rows.append({"page": page, "summary": doc["summary"]})
                continue
            bonus = 0.5 if page in unicodedata.normalize("NFKC", query).casefold() else 0.0
            for line in doc["lines"]:
                grams = _grams(line["text"])
                score = 2 * len(terms & grams) / (len(terms) + len(grams)) + bonus
                if score:
                    rows.append({"page": page, "id": line["id"], "text": line["text"], "score": round(score, 6)})
        if query is None:
            return {"ok": True, "pages": rows}
        return {"ok": True, "matches": sorted(rows, key=lambda x: -x["score"])[:10]}

    def _write(self, fd: int, payload: dict, owner: bool) -> dict:
        allowed = {"page", "revision", "summary", "mode", "lines"} | ({"locked"} if owner else set())
        mode = payload.get("mode", "append")
        proposed = payload.get("lines", [])
        if (payload.keys() - allowed or mode not in ("append", "update", "replace")
                or not isinstance(proposed, list) or len(proposed) > _MAX_LINES
                or not (payload.keys() & {"summary", "locked", "lines"})
                or (mode == "replace" and "lines" not in payload)):
            raise _Refused("invalid")
        page = _slug(payload["page"])
        self._text(page)
        doc, revision = self._load(fd, page)
        if payload["revision"] != revision:
            raise _Refused("conflict")
        if doc["locked"] and not owner:
            raise _Refused("locked")
        if revision == "new" and sum(n.endswith(".json") for n in os.listdir(fd)) >= _MAX_PAGES:
            raise _Refused("limit")
        if "summary" in payload:
            self._text(payload["summary"], 120, empty=True)
            doc["summary"] = payload["summary"]
        if "locked" in payload:
            if type(payload["locked"]) is not bool:
                raise _Refused("invalid")
            doc["locked"] = payload["locked"]

        old = {line["id"]: line for line in doc["lines"]}
        preserved = [line["id"] for line in doc["lines"] if not owner and line["locked"]]
        lines = [] if mode == "replace" else list(doc["lines"])
        seen = set()
        for item in proposed:
            if not isinstance(item, dict) or item.keys() - ({"text", "id", "locked"} if owner else {"text", "id"}):
                raise _Refused("invalid")
            if "id" in item:
                key = item["id"]
                if mode == "append" or key not in old or key in seen:
                    raise _Refused("invalid")
                seen.add(key)
                row = old[key]
                if key in preserved:
                    if item.get("text") != row["text"]:
                        raise _Refused("locked")
                    continue
                if not owner and "text" not in item:
                    raise _Refused("invalid")
            else:
                if mode == "update":
                    raise _Refused("invalid")
                row = {"id": secrets.token_hex(16), "locked": False}
            if "text" in item:
                self._text(item["text"])
                if row.get("text") != item["text"]:
                    row.update(text=item["text"], author="owner" if owner else "agent")
            if "text" not in row or type(item.get("locked", False)) is not bool:
                raise _Refused("invalid")
            if "locked" in item:
                row["locked"] = item["locked"]
            row["updated_at"] = datetime.now(timezone.utc).isoformat()
            if mode != "update":
                lines.append(row)
        if mode == "replace":
            # Omitted locked rows survive replacement in their original order,
            # even when the submitted list is empty or rearranges unlocked rows.
            for pos, row in enumerate(doc["lines"]):
                if row["id"] in preserved:
                    lines.insert(pos, row)
        if len(lines) > _MAX_LINES:
            raise _Refused("limit")
        doc["lines"] = lines
        revision = _save(fd, page + ".json", doc)
        return {"ok": True, "page": page, "revision": revision, "preserved_locked_ids": preserved}

    def handle(self, op: str, payload: dict, *, owner: bool = False) -> dict:
        # No path lookup, mkdir, or cleanup at all when disabled.
        if self._cfg.memory_enabled is not True:
            return {"ok": False, "error": "disabled"}
        try:
            if not isinstance(payload, dict):
                raise _Refused("invalid")
            with _directory(_slug(self._cfg.memory_device)) as fd:
                if op == "list" and not payload:
                    return self._index(fd, None)
                if op == "read" and set(payload) == {"query"} and isinstance(payload["query"], str):
                    return self._index(fd, payload["query"])
                if op == "read" and set(payload) == {"page"}:
                    page = _slug(payload["page"])
                    self._text(page)
                    doc, revision = self._load(fd, page)
                    if revision == "new":
                        raise _Refused("not_found")
                    return {"ok": True, **doc, "revision": revision}
                if op == "write":
                    return self._write(fd, payload, owner)
                raise _Refused("invalid")
        except _Refused as exc:
            return {"ok": False, "error": str(exc)}
        except (ValueError, KeyError, TypeError, RecursionError):
            return {"ok": False, "error": "invalid"}
        except (OSError, ImportError):
            return {"ok": False, "error": "unavailable"}
