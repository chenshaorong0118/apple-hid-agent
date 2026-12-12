from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openai import OpenAI


def perform_web_search(
    query: str,
    *,
    api_key: str,
    base_url: str = "",
    model: str = "gpt-6-luna",
) -> dict[str, Any]:
    """Run live OpenAI Responses API web_search and return concise spoken-friendly facts."""
    t0 = time.perf_counter()
    client = OpenAI(api_key=api_key, base_url=base_url or "https://api.openai.com/v1")
    resp = client.responses.create(
        model=model,
        tools=[{"type": "web_search"}],
        input=(
            f"请实时联网搜索并简洁准确地回答以下问题（供电话语音口头转述，不要使用 Markdown 链接或复杂排版，控制在 200 字以内）：\n{query}"
        ),
    )
    text = (getattr(resp, "output_text", "") or "").strip()
    # Strip markdown links/URLs so voice model never reads raw URLs aloud on a phone call
    text = re.sub(r"\(\[([^\]]+)\]\(https?://[^)]+\)\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text).strip()
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {"ok": bool(text), "query": query, "answer": text or "未搜索到明确结果", "ms": ms, "model": model}


def build_call_instructions(brief: str, *, web_search_enabled: bool = True, language: str = "zh") -> str:
    search_rule = (
        "- 你已配备实时联网搜索工具 `web_search`。只要对方问到实时信息（天气、时间、营业时间、电话、地址、价格、新闻、航班车次等）或你不确定的事实，先用一句自然的口语告知对方（例如“稍等一下，我帮您查一下”），然后立刻调用 `web_search`，拿到结果后简洁口语化地转述。\n"
        if web_search_enabled
        else ""
    )
    lang_hint = "默认使用自然、礼貌、简洁的中文口语沟通（对方说英文则切换英文）。" if language == "zh" else "Speak concisely and naturally in the caller's language."
    return (
        "你是一个通过蓝牙通话链路接入真实电话的 AI 语音助手。\n"
        f"本次通话任务：{brief}\n\n"
        "通话规则：\n"
        f"- {lang_hint}\n"
        "- 每次发言尽量简短自然（1–2 句话），像真人打电话一样，不要念 Markdown、项目符号或网址。\n"
        f"{search_rule}"
        "- 如遇语音导航（如“按 0 转人工”），可调用 `press_dtmf` 发送按键音。\n"
        "- 当任务完成并向对方礼貌告别后，调用 `end_call` 结束本次 AI 语音会话并总结通话结果。\n"
    )


@dataclass
class VoiceCallConfig:
    brief: str
    api_key: str
    base_url: str = ""
    model: str = "gpt-realtime-2.1"
    voice: str = "marin"
    language: str = "zh"
    web_search_enabled: bool = True
    search_model: str = "gpt-6-luna"
    audio_mode: str = "bluetooth"  # bluetooth | local | usb
    wait_for_answer: bool = True
    ai_speak_first: bool = True
    target: str = ""
    runs_dir: Path = Path("runs")
