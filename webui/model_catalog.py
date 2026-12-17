"""Published checkpoints supported by the web UI (Kronos + Amazon Chronos)."""

from typing import Literal


ModelKey = Literal["kronos-mini", "kronos-small", "kronos-base", "chronos-3-base", "chronos-3-small"]
DEFAULT_MODEL: ModelKey = "kronos-small"
WEB_DEFAULT_MODEL: ModelKey = "kronos-mini"
BASE_TOKENIZER_REVISION = "0e0117387f39004a9016484a186a908917e22426"

KRONOS_MODELS = {
    "kronos-mini": {
        "name": "Kronos-mini",
        "model_id": "NeoQuasar/Kronos-mini",
        "model_revision": "f4e68697d9d5aed55cef5c96aabc3376bcad9f81",
        "tokenizer_id": "NeoQuasar/Kronos-Tokenizer-2k",
        "tokenizer_revision": "26966d0035065a0cae0ebad7af8ece35bc1fb51c",
        "context_length": 2048,
        "params": "4.1M",
        "description": "Smallest checkpoint with the longest context window",
        "provider": "kronos",
    },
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
        "description": "Largest available checkpoint",
        "provider": "kronos",
    },
}

CHRONOS_MODELS = {
    "chronos-3-base": {
        "name": "Amazon Chronos-3 Base",
        "model_id": "amazon/chronos-3-base",
        "model_revision": "82143e8cca0640097599f53020829e66423e1f20",
        "context_length": 512,
        "params": "Base",
        "description": "Amazon Chronos-3 foundation model",
        "provider": "chronos",
    },
    "chronos-3-small": {
        "name": "Amazon Chronos-3 Small",
        "model_id": "amazon/chronos-3-small",
        "model_revision": "807c03969daac1d7048aa2af2b7dadcee11d4747",
        "context_length": 512,
        "params": "Small",
        "description": "Amazon Chronos-3 foundation model",
        "provider": "chronos",
    },
}

AVAILABLE_MODELS = {**KRONOS_MODELS, **CHRONOS_MODELS}
