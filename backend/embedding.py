"""Local embedding providers. Importing this module never downloads a model."""
import os
import threading
from pathlib import Path
from typing import Protocol

import numpy as np

MODEL_ID = "mlx-community/embeddinggemma-2-4bit"
REVISION = "8ab839e127cb8cb305edd71fb7a02c82f2d49ab3"
IMPLEMENTATION = "952d4f6bc65bd5095e74abe71c78038764ee08aa"
SIGNATURE = f"{MODEL_ID}@{REVISION}:mlx-{IMPLEMENTATION}:d768:vision280:segments-v1"
MODEL_SPECS = {
    "4bit": (MODEL_ID, REVISION),
    "bf16": ("mlx-community/embeddinggemma-2-bf16", "1a4ffddb7905d3f63486748deabe091a01fb6201"),
}


def model_cache_path(variant):
    """Validate an installed checkpoint without any network requests."""
    if variant not in MODEL_SPECS:
        raise ValueError("対応していないモデルです")
    from huggingface_hub import snapshot_download
    model_id, revision = MODEL_SPECS[variant]
    path = Path(snapshot_download(model_id, revision=revision, local_files_only=True))
    if not all((path / name).is_file() for name in ["model.safetensors", "config.json", "tokenizer.json", "processor_config.json"]):
        raise FileNotFoundError("モデルの取得が未完了です。Setup.commandを実行してください")
    return path


class EmbeddingBackend(Protocol):
    signature: str
    def text(self, value: str, query: bool = False) -> np.ndarray: ...
    def image(self, image) -> np.ndarray: ...
    def video(self, frames) -> np.ndarray: ...
    def audio(self, waveform) -> np.ndarray: ...


class GemmaMLX:
    signature = SIGNATURE

    def __init__(self, variant="4bit"):
        if variant not in MODEL_SPECS:
            raise ValueError("対応していないモデルです")
        self.variant = variant
        self.model_id, self.revision = MODEL_SPECS[variant]
        self.signature = f"{self.model_id}@{self.revision}:mlx-{IMPLEMENTATION}:d768:vision280:segments-v1"
        self.lock = threading.RLock()
        self.model = None
        self.processor = None
        self.state = "未読込"
        self.error = None
        self.audio_enabled = False

    def load(self):
        with self.lock:
            if self.model is not None:
                return
            self.state = "モデル読込中"
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            os.environ["TOKENIZERS_PARALLELISM"] = "false"
            try:
                import mlx.core as mx
                from mlx_vlm.embedding_loader import load_embedding_model
                from mlx_vlm.models.embedding_gemma2.processing_embedding_gemma2 import EmbeddingGemma2Processor
                from mlx_vlm.utils import load_config
                path = model_cache_path(self.variant)
                config = load_config(path)
                # Image/video MVP does not allocate the 300M audio tower.
                if not self.audio_enabled:
                    config["audio_config"] = None
                mx.set_cache_limit(128 * 1024 * 1024)
                mx.set_memory_limit(3 * 1024**3)
                model = load_embedding_model(path, config=config)
                # AutoProcessor masks the useful failure under Transformers 5.19.
                # Use the pinned, local NumPy processor without remote code.
                processor = EmbeddingGemma2Processor.from_pretrained(path, local_files_only=True, trust_remote_code=False)
                self.model, self.processor = model, processor
                self.state = f"利用可能（{self.variant.upper()}・ローカル）"
                self.error = None
            except Exception as exc:
                self.state = "読込失敗"
                self.error = str(exc)
                raise RuntimeError(f"モデルを読み込めません。セットアップを実行してください: {exc}") from exc

    def _encode(self, **kwargs):
        with self.lock:
            self.load()
            import mlx.core as mx
            inputs = self.processor(return_tensors="mlx", **kwargs)
            vectors = self.model(**inputs).text_embeds
            mx.eval(vectors)
            result = np.array(vectors[0], dtype=np.float32)
            if result.shape != (768,) or not np.isfinite(result).all():
                raise ValueError("モデルが無効なベクトルを返しました")
            norm = np.linalg.norm(result)
            if norm < 1e-8:
                raise ValueError("空のEmbeddingです")
            result /= norm
            del inputs, vectors
            mx.clear_cache()
            return result

    def text(self, value, query=False):
        prompt = "task: search result | query: " if query else "title: none | text: "
        return self._encode(text=[prompt + value], truncation=True, max_length=2048)

    def image(self, image):
        return self._encode(images=[image], max_soft_tokens=280)

    def video(self, frames):
        return self._encode(videos=[frames], max_frames=len(frames), fps=None,
                            add_timestamps=False, max_soft_tokens=70)

    def audio(self, waveform):
        with self.lock:
            if not self.audio_enabled:
                # Load the audio tower only when a registered audio file is encountered.
                import mlx.core as mx
                self.model = None
                self.processor = None
                self.audio_enabled = True
                mx.clear_cache()
            return self._encode(audio=[waveform], sampling_rate=16000)
