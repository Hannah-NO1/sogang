# backend/app/prompts/prompt_store.py
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
import json
import os

import yaml  # pip install pyyaml


def _prompts_dir() -> str:
    here = os.path.dirname(__file__)
    return os.path.normpath(here)


def _yaml_path() -> str:
    return os.path.join(_prompts_dir(), "prompts.yaml")


def _json_path() -> str:
    return os.path.join(_prompts_dir(), "prompts.json")


@dataclass
class PromptBundle:
    system: str


class PromptStore:
    def __init__(self) -> None:
        self._cache: Optional[Dict[str, Any]] = None

    def _load_raw(self) -> Dict[str, Any]:
        # 1) YAML 우선
        yp = _yaml_path()
        if os.path.isfile(yp):
            with open(yp, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if isinstance(data, dict):
                return data

        # 2) JSON fallback
        jp = _json_path()
        if os.path.isfile(jp):
            with open(jp, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            if isinstance(data, dict):
                return data

        return {}

    def _ensure_loaded(self) -> None:
        if self._cache is None:
            self._cache = self._load_raw()

    def get_system(self, agent_key: str, default_key: str = "default") -> str:
        self._ensure_loaded()
        root = self._cache or {}
        agents = root.get("agents") if isinstance(root, dict) else None
        if not isinstance(agents, dict):
            return ""

        def _pick(k: str) -> str:
            a = agents.get(k)
            if not isinstance(a, dict):
                return ""
            s = a.get("system")
            return s if isinstance(s, str) else ""

        # agent_key 먼저, 없으면 default
        return _pick(agent_key) or _pick(default_key) or ""
