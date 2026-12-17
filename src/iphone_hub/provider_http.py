"""Small JSON transport for Gemini REST and Jev. Never follow credentialed redirects."""

from __future__ import annotations

import base64
import json
import re
from http.client import HTTPConnection, HTTPSConnection
from urllib.parse import urlsplit

from .config import Config, GEMINI_URL, THINKING_LEVELS


def endpoint(url: str):
    parsed = urlsplit(url)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
            or parsed.port == 0 or "\\" in url or any(c.isspace() for c in url)):
        raise ValueError("Invalid HTTP(S) endpoint")
    return parsed


class JsonClient:
    def __init__(self, url: str, headers: dict[str, str], timeout: float):
        parsed = endpoint(url)
        connection = HTTPSConnection if parsed.scheme == "https" else HTTPConnection
        self.http = connection(parsed.hostname, parsed.port, timeout=timeout)
        self.path = parsed.path
        self.query = "?" + parsed.query if parsed.query else ""
        self.headers = {"Content-Type": "application/json", **headers}

    def post(self, payload: dict, suffix: str = "") -> dict:
        path = self.path.rstrip("/") + suffix if suffix else self.path or "/"
        try:
            self.http.request("POST", path + self.query, json.dumps(payload), self.headers)
            response = self.http.getresponse()
            raw = response.read()
            if response.status != 200:
                raise RuntimeError(f"Provider HTTP {response.status}")
            return json.loads(raw)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self.http.close()


def validate_model(model: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9._~:-]+(?:/[a-zA-Z0-9._~:-]+)*", model) or any(
        part in {".", ".."} for part in model.split("/")
    ):
        raise ValueError("Bad model name")


class GeminiContent(JsonClient):
    def __init__(self, cfg: Config, timeout: float = 30):
        if not cfg.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is required for Gemini vision")
        self.level = cfg.gemini_thinking_level.upper()
        if self.level not in THINKING_LEVELS:
            raise ValueError("Invalid GEMINI_THINKING_LEVEL")
        super().__init__(cfg.gemini_base_url or GEMINI_URL, {"x-goog-api-key": cfg.gemini_api_key}, timeout)

    def generate(self, model: str, system: str, text: str, jpeg: bytes, tool: dict | None = None):
        validate_model(model)
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode()}},
                {"text": text}]}],
        }
        level = self.level or ("MINIMAL" if "flash-lite" in model.lower() else "")
        if level:
            payload["generationConfig"] = {"thinkingConfig": {"thinkingLevel": level}}
        if tool:
            payload["tools"] = [{"functionDeclarations": [tool]}]
            payload["toolConfig"] = {"functionCallingConfig": {"mode": "ANY"}}
        body = self.post(payload, f"/v1beta/models/{model}:generateContent")
        usage = body.get("usageMetadata", {})
        return (body["candidates"][0]["content"]["parts"], usage.get("promptTokenCount", 0),
                usage.get("candidatesTokenCount", 0))
