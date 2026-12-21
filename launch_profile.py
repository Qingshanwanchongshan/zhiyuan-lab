"""Launch a comparison profile from any checkout location; select missing resources."""
import json
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
ROOT = Path(__file__).resolve().parent

def main():
    profile = sys.argv[1] if len(sys.argv) > 1 else "v2"
    app = QApplication.instance() or QApplication([])
    path = ROOT / "data" / (profile + ".json")
    config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"model": {}}
    model = config["model"]
    resources = [("path", "选择当前模型 GGUF", "GGUF (*.gguf)"),
                 ("projector", "选择当前模型视觉投影 GGUF", "GGUF (*.gguf)"),
                 ("server", "选择 llama-server.exe", "Executable (*.exe)"),
                 ("pretrain_path", "选择原始 Qwen3-VL 基座 GGUF", "GGUF (*.gguf)"),
                 ("pretrain_projector", "选择原始 Qwen3-VL 视觉投影 GGUF", "GGUF (*.gguf)")]
    if profile in {"v2", "i1"}:
        resources.append(("vision_lora", "选择 V2 或 I1 的 GGUF 适配器", "GGUF (*.gguf)"))
    for key, title, filt in resources:
        if not model.get(key) or not Path(model[key]).is_file():
            value, _ = QFileDialog.getOpenFileName(None, title, str(ROOT), filt)
            if not value: return 1
            model[key] = value
    model.update(backend="vision_server", pretrain_backend="vision_server", context=8192,
                 vision_gpu_layers=0, vision_cache_ram_mib=0)
    if profile == "onethinker": model["vision_lora"] = ""
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding="utf-8")
    from zhiyuan_rag.main import main as start
    return start(["--config", str(path), "--data-dir", str(ROOT / "data")])

if __name__ == "__main__":
    try: sys.exit(main())
    except (OSError, ValueError) as exc:
        print("启动配置失败：", exc)
        sys.exit(1)
