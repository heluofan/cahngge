from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def validate_rvc_hubert_config(config_path: Path) -> dict[str, Any]:
    """Validate the RVC ContentVec 500-class HuBERT config, not generic Facebook HuBERT."""
    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"RVC HuBERT config not found: {path}")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot parse RVC HuBERT config: {path}") from exc

    problems = []
    if "HubertModelWithFinalProj" not in config.get("architectures", []):
        problems.append("architectures must include HubertModelWithFinalProj")
    if config.get("model_type") != "hubert":
        problems.append("model_type must be hubert")
    if config.get("hidden_size") != 768:
        problems.append("hidden_size must be 768")
    if config.get("num_hidden_layers") != 12:
        problems.append("num_hidden_layers must be 12")
    if config.get("classifier_proj_size") != 256:
        problems.append("classifier_proj_size must be 256 (ContentVec/RVC config)")

    if problems:
        raise ValueError(
            "HuBERT config is not the RVC ContentVec 500-class checkpoint: "
            + "; ".join(problems)
        )
    return config
