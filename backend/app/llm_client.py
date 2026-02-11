# backend/app/llm_client.py
import json
import os
from typing import Any, Dict, Optional

import httpx

class LLMError(RuntimeError):
    pass

async def call_llm_json(
    *,
    system: str,
    user: str,
    model: Optional[str] = None,
    temperature: float = 0.2,
) -> Dict[str, Any]:
    """
    OpenAI-compatible Chat Completions endpoint를 호출해서
    JSON(dict)만 반환하도록 강제.
    """
    api_key = os.getenv("OPENAI_API_KEY")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model = model or os.getenv("OPENAI_MODEL", "gpt-4.1-mini")  # 예시 기본값

    if not api_key:
        raise LLMError("OPENAI_API_KEY is not set")

    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        # 모델이 지원하면 JSON 강제(지원 안 해도 프롬프트로 강제)
        "response_format": {"type": "json_object"},
    }

    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, headers=headers, json=payload)
        if r.status_code >= 400:
            raise LLMError(f"LLM HTTP {r.status_code}: {r.text}")

        data = r.json()
        content = data["choices"][0]["message"]["content"]

    try:
        return json.loads(content)
    except Exception as e:
        raise LLMError(f"LLM returned non-JSON. content={content[:500]} err={e}")
