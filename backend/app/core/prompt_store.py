from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional
import json
import os
import re
from pathlib import Path

import yaml  # pip install pyyaml


def _prompts_dir() -> str:
    """
    현재 파일: backend/app/core/prompt_store.py
    실제 프롬프트 위치: backend/app/prompts/prompts.yaml
    """
    here = Path(__file__).resolve()
    return str((here.parents[1] / "prompts").resolve())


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
        yp = _yaml_path()
        if os.path.isfile(yp):
            with open(yp, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if isinstance(data, dict):
                return data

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

    def reload(self) -> None:
        self._cache = self._load_raw()

    def _root(self) -> Dict[str, Any]:
        self._ensure_loaded()
        return self._cache or {}

    def _agents(self) -> Dict[str, Any]:
        root = self._root()
        agents = root.get("agents")
        return agents if isinstance(agents, dict) else {}

    def _globals(self) -> Dict[str, Any]:
        root = self._root()
        g = root.get("globals")
        return g if isinstance(g, dict) else {}

    def _agent_dict(self, agent_key: str) -> Dict[str, Any]:
        agents = self._agents()
        agent = agents.get(agent_key)
        return agent if isinstance(agent, dict) else {}

    def _pick_agent(self, agent_key: str, default_key: str = "requestor") -> Dict[str, Any]:
        agent = self._agent_dict(agent_key)
        if agent:
            return agent
        return self._agent_dict(default_key)

    def _safe_str(self, value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, (dict, list, tuple)):
            return json.dumps(value, ensure_ascii=False, indent=2)
        return str(value)

    def _lookup(self, vars_map: Dict[str, Any], key: str) -> Any:
        cur: Any = vars_map
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return ""
        return cur

    def _render_template(self, text: str, variables: Optional[Dict[str, Any]] = None) -> str:
        if not text:
            return ""

        vars_map = variables or {}

        def repl(match: re.Match[str]) -> str:
            key = match.group(1).strip()
            return self._safe_str(self._lookup(vars_map, key))

        return re.sub(r"\{\{\s*([a-zA-Z0-9_\.]+)\s*\}\}", repl, text)

    def _join_parts(self, *parts: str) -> str:
        cleaned = [p.strip() for p in parts if isinstance(p, str) and p.strip()]
        return "\n\n".join(cleaned)

    def get_bundle(
        self,
        agent_key: str,
        *,
        stage: Optional[str] = None,
        default_key: str = "requestor",
        variables: Optional[Dict[str, Any]] = None,
    ) -> PromptBundle:
        """
        prompts.yaml 예시 구조:

        globals:
          system_prefix: "..."
          system_suffix: "..."

        agents:
          requestor:
            system: "..."
            stages:
              request:
                system: "..."

          payable:
            system: "..."
            stages:
              payment:
                system: "..."
        """
        g = self._globals()
        agent = self._pick_agent(agent_key, default_key=default_key)
        default_agent = self._agent_dict(default_key)

        global_prefix = self._safe_str(g.get("system_prefix"))
        global_suffix = self._safe_str(g.get("system_suffix"))

        agent_system = self._safe_str(agent.get("system"))
        default_system = self._safe_str(default_agent.get("system"))

        selected_base_system = agent_system or default_system

        stage_system = ""
        if stage:
            stage = str(stage).strip()

            stages = agent.get("stages")
            if isinstance(stages, dict):
                stage_cfg = stages.get(stage)
                if isinstance(stage_cfg, dict):
                    stage_system = self._safe_str(stage_cfg.get("system"))
                elif isinstance(stage_cfg, str):
                    stage_system = stage_cfg

            if not stage_system:
                default_stages = default_agent.get("stages")
                if isinstance(default_stages, dict):
                    stage_cfg = default_stages.get(stage)
                    if isinstance(stage_cfg, dict):
                        stage_system = self._safe_str(stage_cfg.get("system"))
                    elif isinstance(stage_cfg, str):
                        stage_system = stage_cfg

        merged_system = self._join_parts(
            global_prefix,
            selected_base_system,
            stage_system,
            global_suffix,
        )

        rendered_system = self._render_template(merged_system, variables=variables)

        return PromptBundle(system=rendered_system)

    def get_system(
        self,
        agent_key: str,
        default_key: str = "requestor",
        *,
        stage: Optional[str] = None,
        variables: Optional[Dict[str, Any]] = None,
    ) -> str:
        bundle = self.get_bundle(
            agent_key,
            stage=stage,
            default_key=default_key,
            variables=variables,
        )
        return bundle.system