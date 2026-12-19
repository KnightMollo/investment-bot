from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Protocol

from openai import OpenAI

from .config import Settings

logger = logging.getLogger(__name__)


class LLMBackend(Protocol):
    name: str

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        working_dir: Path | None = None,
    ) -> str: ...


class CopilotCLIBackend:
    """Runs GitHub Copilot CLI in non-interactive, write-denied mode."""

    name = "copilot_cli"

    def __init__(self, settings: Settings) -> None:
        self.bin_path = settings.copilot_bin
        self.model = settings.copilot_model
        self.timeout_sec = settings.copilot_timeout_sec
        self.default_cwd = settings.investment_root

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        working_dir: Path | None = None,
    ) -> str:
        cwd = working_dir or self.default_cwd
        parts = [f"[System Instructions]\n{system_prompt.strip()}"]
        if history:
            formatted = []
            for msg in history:
                role = "User" if msg["role"] == "user" else "Assistant"
                formatted.append(f"{role}: {msg['content']}")
            parts.append("[Recent Conversation]\n" + "\n\n".join(formatted))
        parts.append(f"[Current Request]\n{user_prompt.strip()}")
        full_prompt = "\n\n---\n\n".join(parts)

        cmd = [
            self.bin_path,
            "-C",
            str(cwd),
            "-p",
            full_prompt,
            "-s",
            "--trust-folder",
            "--allow-all-tools",
            "--deny-tool=write",
            "--deny-tool=shell(rm:*)",
            "--deny-tool=shell(git push:*)",
        ]
        if self.model:
            cmd.extend(["--model", self.model])

        logger.info("Invoking Copilot CLI (cwd=%s, prompt_len=%d)", cwd, len(full_prompt))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"Copilot CLI failed (exit {proc.returncode}): {err[:500]}")
        output = proc.stdout.strip()
        if not output:
            raise RuntimeError("Copilot CLI returned empty output.")
        return output


class DeepSeekBackend:
    """Calls DeepSeek (or any OpenAI-compatible) HTTP API."""

    name = "deepseek"

    def __init__(self, settings: Settings) -> None:
        if not settings.deepseek_api_key:
            raise ValueError("DEEPSEEK_API_KEY is not configured in .env")
        self.model = settings.deepseek_model
        self.client = OpenAI(
            api_key=settings.deepseek_api_key,
            base_url=settings.deepseek_base_url,
            timeout=120.0,
        )

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
        working_dir: Path | None = None,
    ) -> str:
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_prompt})

        logger.info("Calling DeepSeek API (model=%s, messages=%d)", self.model, len(messages))
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=0.2,
        )
        content = resp.choices[0].message.content or ""
        return content.strip()


def build_llm(settings: Settings, provider_override: str | None = None) -> LLMBackend:
    provider = (provider_override or settings.llm_provider).strip().lower()
    if provider == "copilot_cli":
        return CopilotCLIBackend(settings)
    if provider == "deepseek":
        return DeepSeekBackend(settings)
    raise ValueError(f"Unsupported LLM_PROVIDER: {provider!r} (expected 'copilot_cli' or 'deepseek')")
