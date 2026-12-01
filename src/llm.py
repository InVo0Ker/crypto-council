"""Единый клиент к моделям: CLI на подписках (Claude Code, Codex) + бесплатные OpenAI-совместимые API."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time

import httpx

API = {
    "github": ("https://models.github.ai/inference/chat/completions", "GITHUB_MODELS_TOKEN"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions", "GEMINI_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
}
# лимиты входа у бесплатных тарифов (символы, грубо ~4 симв/токен)
MAX_CHARS = {"github": 28000, "groq": 9000}


class LLMError(Exception):
    pass


def available(provider: str) -> bool:
    if provider == "claude_cli":
        return bool(shutil.which("claude")) and os.getenv("DISABLE_CLAUDE") != "1"
    if provider == "codex_cli":
        return bool(shutil.which("codex")) and os.getenv("DISABLE_CODEX") != "1"
    env = API[provider][1]
    if provider == "github":
        return bool(os.getenv(env) or os.getenv("GITHUB_TOKEN"))
    return bool(os.getenv(env))


def _claude(system: str, user: str, model: str, web: bool) -> str:
    cmd = ["claude", "-p", "--model", model, "--output-format", "text",
           "--append-system-prompt", system]
    if web:
        cmd += ["--tools", "WebSearch,WebFetch", "--allowedTools", "WebSearch,WebFetch"]
    else:
        cmd += ["--tools", ""]
    r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=900,
                       cwd=tempfile.gettempdir())
    if r.returncode != 0 or not r.stdout.strip():
        raise LLMError(f"claude: {r.stderr[-500:] or r.stdout[-500:]}")
    return r.stdout


def _codex(system: str, user: str, model: str) -> str:
    with tempfile.NamedTemporaryFile("r", suffix=".txt", delete=False) as out:
        path = out.name
    cmd = ["codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only", "-o", path]
    if model != "default":
        cmd += ["-m", model]
    cmd.append("-")
    r = subprocess.run(cmd, input=f"{system}\n\n{user}", capture_output=True, text=True,
                       timeout=900, cwd=tempfile.gettempdir())
    text = open(path).read() if os.path.exists(path) else ""
    os.unlink(path)
    if not text.strip():
        text = r.stdout
    if r.returncode != 0 and not text.strip():
        raise LLMError(f"codex: {r.stderr[-500:]}")
    return text


def _api(provider: str, system: str, user: str, model: str) -> str:
    url, env = API[provider]
    key = os.getenv(env) or (os.getenv("GITHUB_TOKEN") if provider == "github" else None)
    lim = MAX_CHARS.get(provider)
    if lim and len(user) > lim:
        user = user[:lim] + "\n...[данные обрезаны из-за лимита]"
    body = {"model": model, "temperature": 0.3,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if provider != "openrouter":
        body["response_format"] = {"type": "json_object"}
    if provider == "groq" and "gpt-oss" in model:
        # рассуждающая модель: без лимита она тратит весь бюджет на «мысли» и отдаёт пустой ответ
        body.update(reasoning_effort="low", max_completion_tokens=3500)
    for i in range(3):
        r = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=300)
        if r.status_code in (429, 500, 502, 503) and i < 2:
            time.sleep(62 if r.status_code == 429 and provider in ("groq", "openrouter") else 10 * (i + 1))
            continue
        if r.status_code == 400 and "response_format" in body and "json" in r.text.lower():
            body.pop("response_format")  # модель не уложилась в строгий JSON-режим — пробуем без него, парсер разберёт
            continue
        if r.status_code >= 400:
            raise LLMError(f"{provider}/{model}: {r.status_code} {r.text[:300]}")
        try:
            out = r.json()["choices"][0]["message"]["content"]
            if not (out or "").strip():
                raise LLMError(f"{provider}/{model}: пустой ответ")
            return out
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError(f"{provider}/{model}: неожиданный ответ {r.text[:200]}")
    raise LLMError(f"{provider}/{model}: rate limited")


def complete(provider: str, models: list[str], system: str, user: str, web: bool = False) -> tuple[str, str]:
    """Возвращает (текст, модель). Перебирает модели-фолбэки."""
    errs = []
    for m in models:
        try:
            if provider == "claude_cli":
                return _claude(system, user, m, web), m
            if provider == "codex_cli":
                return _codex(system, user, m), m
            return _api(provider, system, user, m), m
        except (LLMError, httpx.HTTPError, subprocess.TimeoutExpired) as e:
            errs.append(str(e)[:300])
    raise LLMError(" | ".join(errs))


def parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    raw = m.group(1) if m else text[text.find("{"): text.rfind("}") + 1]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raw = re.sub(r",\s*([}\]])", r"\1", raw)  # висячие запятые
        return json.loads(raw)
