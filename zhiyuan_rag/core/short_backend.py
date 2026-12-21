"""Resolve V2 resources without a developer-specific checkout path."""
from pathlib import Path
from .vision_backend import VisionBackend

def build_short_backend(service):
    root = Path(__file__).resolve().parents[2]
    config = getattr(service, "runtime_config", None)
    def setting(key, default=""):
        return config.get(key, default) if config else default
    adapter = Path(setting("model.short_adapter") or str(root / "training-runs/text-v2/v2-f16.gguf"))
    if not adapter.is_file():
        raise FileNotFoundError("请将 V2 GGUF 适配器放入 training-runs/text-v2/v2-f16.gguf，或配置 model.short_adapter")
    base = setting("model.pretrain_path") or setting("model.path")
    projector = setting("model.pretrain_projector") or setting("model.projector")
    return VisionBackend(base, projector, setting("model.server"), lora_path=adapter,
                         context=8192, gpu_layers=0, cache_ram_mib=0)
