from __future__ import annotations
import json
from pathlib import Path
from typing import Any, Dict

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

PROMPTS_PATH = DATA_DIR / "prompts.json"

DEFAULT_PROMPT = {
  "prompt_id": "p2p_single_agent_v1",
  "name": "P2P Demo Prompt (Editable)",
  "version": 1,
  "locked": {"system": True},
  "prompts": {
    "system": "You are an enterprise procurement agent. Use tools only. Output JSON only.",
    "policy": "- Approval threshold rules\n- 3-way match rules\n- Payment gate rules",
    "behavior": "Be conservative. If missing fields, ask user and stop. If unsure, retrieve docs."
  },
  "tool_whitelist": [
    "validate_required_fields",
    "retrieve_docs",
    "create_requisition",
    "submit_approval",
    "create_po",
    "record_gr",
    "three_way_match",
    "create_payment",
    "raise_to_human"
  ],
  "tags": ["demo", "p2p"],
}

def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))

def _write_json(path: Path, obj: Dict[str, Any]) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")

def load_prompts() -> Dict[str, Any]:
    data = _read_json(PROMPTS_PATH)
    if not data:
        data = {DEFAULT_PROMPT["prompt_id"]: DEFAULT_PROMPT}
        _write_json(PROMPTS_PATH, data)
    return data

def get_prompt(prompt_id: str) -> Dict[str, Any]:
    data = load_prompts()
    if prompt_id not in data:
        data[prompt_id] = DEFAULT_PROMPT | {"prompt_id": prompt_id, "name": prompt_id}
        _write_json(PROMPTS_PATH, data)
    return data[prompt_id]

def upsert_prompt(prompt_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    data = load_prompts()
    current = data.get(prompt_id, DEFAULT_PROMPT | {"prompt_id": prompt_id, "name": prompt_id})
    # lock system prompt unless explicitly allowed in patch (we keep it locked in demo)
    if "prompts" in patch and "system" in patch["prompts"]:
        # ignore system updates for safety
        patch["prompts"] = dict(patch["prompts"])
        patch["prompts"].pop("system", None)

    merged = current | patch
    if "prompts" in patch:
        merged["prompts"] = current.get("prompts", {}) | patch["prompts"]
    merged["version"] = int(current.get("version", 1)) + 1
    data[prompt_id] = merged
    _write_json(PROMPTS_PATH, data)
    return merged
