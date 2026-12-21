"""Published checkpoints supported by the web UI (Kronos + Amazon Chronos)."""

import subprocess
from pathlib import Path
from typing import Literal

import yaml


ModelKey = Literal[
    "kronos-small",
    "kronos-base",
    "chronos-3-small",
    "chronos-3-base",
    "timesfm-3.0",
    "tuned-[a-f0-9]{32}",
]
DEFAULT_MODEL: ModelKey = "kronos-small"
WEB_DEFAULT_MODEL: ModelKey = "timesfm-3.0"
BASE_TOKENIZER_REVISION = "0e0117387f39004a9016484a186a908917e22426"

# Path to the persisted default-model selection config.
DEFAULT_MODELS_DIR = Path("models")
DEFAULT_MODELS_PATH = DEFAULT_MODELS_DIR / "models-config.yaml"

# Recommended default models when a GPU is detected.
GPU_DEFAULT_MODELS: list[str] = [
    "chronos-3-base",
    "timesfm-3.0",
]

# Recommended default models when no GPU is available.
CPU_DEFAULT_MODELS: list[str] = [
    "chronos-3-small",
    "chronos-3-base",
    "kronos-small",
    "kronos-base",
    "timesfm-3.0",
]


KRONOS_MODELS = {
    "kronos-small": {
        "name": "Kronos-small",
        "model_id": "NeoQuasar/Kronos-small",
        "model_revision": "901c26c1332695a2a8f243eb2f37243a37bea320",
        "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-base",
        "tokenizer_revision": BASE_TOKENIZER_REVISION,
        "context_length": 512,
        "params": "24.7M",
        "description": "Mid-sized checkpoint",
        "provider": "kronos",
    },
    "kronos-base": {
        "name": "Kronos-base",
        "model_id": "NeoQuasar/Kronos-base",
        "model_revision": "2b554741eca47781b64468546e77fef3e85130e6",
        "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-base",
        "tokenizer_revision": BASE_TOKENIZER_REVISION,
        "context_length": 512,
        "params": "102.3M",
        "description": "Largest Kronos checkpoint",
        "provider": "kronos",
    },
}

CHRONOS_MODELS = {
    "chronos-3-small": {
        "name": "Amazon Chronos-3 Small",
        "model_id": "amazon/chronos-3-small",
        "model_revision": "807c03969daac1d7048aa2af2b7dadcee11d4747",
        "context_length": 512,
        "params": "Small",
        "description": "Amazon Chronos-3 foundation model",
        "provider": "chronos",
    },
    "chronos-3-base": {
        "name": "Amazon Chronos-3 Base",
        "model_id": "amazon/chronos-3-base",
        "model_revision": "82143e8cca0640097599f53020829e66423e1f20",
        "context_length": 512,
        "params": "Base",
        "description": "Amazon Chronos-3 foundation model",
        "provider": "chronos",
    },
}

# TimesFM is registered separately in series_model_catalog and resolved by
# webui/research.py, but it is part of the available model catalog for the
# stock research dashboard.
TIMESFM_MODEL_ENTRY = {
    "name": "Google TimesFM 3.0",
    "model_id": "google/timesfm-3.0-pytorch",
    "context_length": 2048,
    "params": "200M",
    "description": "Google TimesFM 3.0 foundation model",
    "provider": "timesfm",
}

AVAILABLE_MODELS = {**KRONOS_MODELS, **CHRONOS_MODELS}


def detect_gpu() -> bool:
    """Return True if an NVIDIA GPU is detectable via nvidia-smi."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "-L"],
            capture_output=True, text=True, timeout=5,
        )
        return result.returncode == 0 and "GPU" in result.stdout
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def recommended_default_models(gpu_available: bool | None = None) -> list[str]:
    """Return the recommended default model keys for the current hardware."""
    if gpu_available is None:
        gpu_available = detect_gpu()
    return GPU_DEFAULT_MODELS if gpu_available else CPU_DEFAULT_MODELS


def load_default_models() -> list[str]:
    """Load the persisted default model keys from models-config.yaml.

    Falls back to the hardware-recommended defaults when the file is missing,
    unreadable, or contains invalid model keys.
    """
    valid_keys = set(AVAILABLE_MODELS.keys()) | {"timesfm-3.0"}
    try:
        if not DEFAULT_MODELS_PATH.is_file():
            return recommended_default_models()
        data = yaml.safe_load(DEFAULT_MODELS_PATH.read_text(encoding="utf-8")) or {}
        models = data.get("default_models", [])
        if not isinstance(models, list):
            return recommended_default_models()
        cleaned = [str(key) for key in models if str(key) in valid_keys]
        if not cleaned:
            return recommended_default_models()
        return cleaned
    except (OSError, yaml.YAMLError, ValueError):
        return recommended_default_models()


def save_default_models(models: list[str]) -> None:
    """Persist the default model keys to models-config.yaml."""
    DEFAULT_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"default_models": list(models)}
    DEFAULT_MODELS_PATH.write_text(
        yaml.safe_dump(payload, sort_keys=False), encoding="utf-8"
    )


def default_models_config() -> dict:
    """Return the full default-model config: keys, gpu status, and recommendations."""
    gpu_available = detect_gpu()
    current = load_default_models()
    recommended = recommended_default_models(gpu_available)
    return {
        "default_models": current,
        "gpu_available": gpu_available,
        "recommended_default_models": recommended,
        "models": {key: AVAILABLE_MODELS[key] for key in current if key in AVAILABLE_MODELS}
        | ({"timesfm-3.0": TIMESFM_MODEL_ENTRY} if "timesfm-3.0" in current else {}),
    }
