import yaml
from pathlib import Path

def load_policy():
    path = Path(__file__).resolve().parents[1] / "config" / "policy.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))
