"""Sarvam AI: message padh ke decide karta hai ki book hai ya nahi, aur naam nikalta hai."""

from __future__ import annotations

import json
import logging
import os
import re

import requests

log = logging.getLogger(__name__)

API_URL = os.getenv("AI_URL", "https://api.sarvam.ai/v2/chat/completions")
API_KEY = os.getenv("AI_KEY", "").strip()
# sarvam-105b reasoning karta hai aur token kha jata hai; conversations variant me reasoning off hai
MODEL = os.getenv("AI_MODEL", "sarvam-105b-conversations")
FALLBACK_MODEL = os.getenv("AI_FALLBACK_MODEL", "sarvam-105b")
TIMEOUT = int(os.getenv("AI_TIMEOUT", "90"))
MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "400"))

SYSTEM = (
    "You read Telegram channel posts about study material and reply with JSON only, "
    "no explanation, no markdown."
)

PROMPT = """Neeche ek Telegram channel post hai. Isko padh ke batao:

1. Kya is post me koi book/PDF/study material hai jise download kiya ja sakta hai?
2. Agar haan, to us book/PDF ka saaf naam (jaise "CBSE Class 10 Maths", "Super Problems in Inorganic Chemistry").
   - Sirf book/material ka naam rakho: class, subject, edition ho to rakh lo.
   - "CLICK HERE", "SHARE", "JOIN", "TUTORIAL", emoji, channel naam hata do.
3. Class level (jaise "10", "12", "NEET") aur subject, agar pata chale.
4. Post me diye gaye download links (jaise vplink.in/..., bit.ly/..., koi bhi http link jo download ke liye ho).
   Tutorial/YouTube/channel links ko chhod do.

Sirf yahi JSON lautao:
{"is_book": true/false, "book_name": "", "class_level": "", "subject": "", "links": ["..."]}

Post:
---
{text}
---"""


def _ask(payload: dict, session) -> dict:
    return session.post(
        API_URL,
        json=payload,
        headers={"api-subscription-key": API_KEY, "Content-Type": "application/json"},
        timeout=TIMEOUT,
    )


def _extract_json(raw: str) -> dict:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            pass
    return {}


def classify(text: str, session: requests.Session | None = None) -> dict:
    """{'is_book': bool, 'book_name': str, 'class_level': str, 'subject': str, 'links': [...]}"""
    result = {"is_book": False, "book_name": "", "class_level": "", "subject": "", "links": [], "error": ""}
    if not text or not text.strip():
        return result
    if not API_KEY:
        result["error"] = "AI_KEY set nahi hai"
        return result

    sess = session or requests
    try:
        data: dict = {}
        content = ""
        finish = ""
        plan = [(MODEL, MAX_TOKENS), (MODEL, MAX_TOKENS * 2), (FALLBACK_MODEL, MAX_TOKENS * 3)]
        for attempt, (model, budget) in enumerate(plan, start=1):
            payload = {
                "model": model,
                "temperature": 0.1,
                "max_tokens": budget,
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": PROMPT.replace("{text}", text[:6000])},
                ],
            }
            r = _ask(payload, sess)
            if r.status_code != 200:
                result["error"] = f"AI {r.status_code} ({model}): {r.text[:200]}"
                if attempt == len(plan):
                    return result
                continue
            body = r.json()
            choice = (body.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            finish = choice.get("finish_reason") or ""
            content = (message.get("content") or "").strip()
            reasoning = (message.get("reasoning_content") or "").strip()
            # sarvam-105b pehle reasoning_content deta hai; JSON wahan bhi ho sakta hai
            data = _extract_json(content) or _extract_json(reasoning)
            if data:
                break
            log.warning(
                "AI ne JSON nahi diya (model=%s finish=%s budget=%s), agla try", model, finish, budget
            )
        if not data:
            result["error"] = f"AI ne JSON nahi diya (finish={finish or '?'}): {(content or '')[:160]}"
            return result
        result.update(
            {
                "is_book": bool(data.get("is_book")),
                "book_name": str(data.get("book_name") or "").strip(),
                "class_level": str(data.get("class_level") or "").strip(),
                "subject": str(data.get("subject") or "").strip(),
                "links": [str(l).strip() for l in (data.get("links") or []) if str(l).strip()],
            }
        )
    except requests.RequestException as exc:
        result["error"] = f"AI network: {exc}"
    except (ValueError, KeyError, TypeError) as exc:
        result["error"] = f"AI reply samajh nahi aaya: {exc}"
    return result
