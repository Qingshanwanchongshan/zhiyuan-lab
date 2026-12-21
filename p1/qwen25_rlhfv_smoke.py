"""Small RLHF-V DPO smoke on the original Qwen2.5-VL-3B weights."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from zhiyuan_rag.optimizer.training_run import event, stop_process_tree, windows_commit_available_gib


def smoke(model_path, pairs, output):
    import torch
    from PIL import Image
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from torch.nn import functional as F
    from transformers import AutoProcessor, BitsAndBytesConfig, Qwen2_5_VLForConditionalGeneration

    torch.manual_seed(42)
    processor = AutoProcessor.from_pretrained(
        model_path, local_files_only=True, min_pixels=32 * 28**2, max_pixels=192 * 28**2
    )
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                               bnb_4bit_compute_dtype=torch.bfloat16, llm_int8_skip_modules=["visual", "lm_head"])
    base = Qwen2_5_VLForConditionalGeneration.from_pretrained(
        model_path, local_files_only=True, quantization_config=quant, dtype=torch.bfloat16, device_map={"": 0},
        attn_implementation="sdpa",
    )
    base.config.use_cache = False
    base = prepare_model_for_kbit_training(base, gradient_checkpointing_kwargs={"use_reentrant": False})
    # Keep frozen matrices at their original inference precision on this 8 GiB GPU.
    with torch.no_grad():
        for weight in base.parameters():
            if not weight.requires_grad and weight.ndim >= 2 and weight.dtype == torch.float32:
                weight.data = weight.data.to(torch.bfloat16)
    model = get_peft_model(base, LoraConfig(r=8, lora_alpha=16, target_modules=["q_proj", "v_proj"],
                                          lora_dropout=0.0, task_type="CAUSAL_LM"))
    # Keep dropout disabled in both scoring passes so the recomputed gradients match.
    model.eval()
    trainable = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(trainable, lr=1e-5, foreach=False)
    tokenizer = processor.tokenizer
    beta = 0.1

    def logprob(inputs, response):
        ids = torch.cat((inputs["input_ids"], response[:, :-1]), dim=1)
        logit = model(input_ids=ids, attention_mask=torch.ones_like(ids), pixel_values=inputs["pixel_values"],
                      image_grid_thw=inputs["image_grid_thw"], use_cache=False,
                      logits_to_keep=response.size(1)).logits[0]
        return -F.cross_entropy(logit.float(), response[0], reduction="sum")

    for step, line in enumerate(pairs.read_text(encoding="utf-8-sig").splitlines(), 1):
        row = json.loads(line)
        messages = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": row["question"]}]}]
        prompt = processor.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        with Image.open(pairs.parent / row["image"]) as im:
            inputs = processor(text=[prompt], images=[im.convert("RGB")], return_tensors="pt").to("cuda")
        eos = tokenizer.eos_token_id
        responses = [torch.tensor([tokenizer.encode(row[key], add_special_tokens=False) + [eos]], device="cuda")
                     for key in ("chosen", "rejected")]
        with torch.no_grad():
            with model.disable_adapter():
                ref = logprob(inputs, responses[0]) - logprob(inputs, responses[1])
            policy = logprob(inputs, responses[0]) - logprob(inputs, responses[1])
            delta = beta * (policy - ref)
            loss = -F.logsigmoid(delta)
            factor = -beta * torch.sigmoid(-delta)
        if not torch.isfinite(loss):
            raise RuntimeError(f"Nonfinite loss on row {row['id']}")
        opt.zero_grad(set_to_none=True)
        # Recompute one completion at a time to avoid keeping two forward graphs live.
        for sign, response in zip((1, -1), responses, strict=True):
            (sign * factor * logprob(inputs, response)).backward()
        norm = torch.nn.utils.clip_grad_norm_(trainable, 1.0, error_if_nonfinite=True)
        opt.step()
        event(output / "events.jsonl", "dpo_smoke_step", step=step, data_id=row["id"], loss=loss.item(),
              grad_norm=norm.item(), vram_mib=round(torch.cuda.max_memory_reserved() / 2**20),
              commit_gib=windows_commit_available_gib())
        print(f"step={step} loss={loss.item():.5f} grad={norm.item():.4f}", flush=True)
    model.save_pretrained(output / "adapter")
    event(output / "events.jsonl", "dpo_smoke_complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "pairs", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if args.worker:
        smoke(args.model, args.pairs, args.output)
        return
    import psutil

    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "worker.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-u", str(Path(__file__).resolve()), str(args.model),
                                    str(args.pairs), str(args.output), "--worker"], stdout=log, stderr=subprocess.STDOUT)
        low = 0
        try:
            while process.poll() is None:
                commit = windows_commit_available_gib()
                low = low + 1 if commit is not None and commit < 1.25 else 0
                if low >= 2:
                    event(args.output / "events.jsonl", "resource_stop", commit_gib=commit)
                    raise RuntimeError(f"Windows commit guard: {commit} GiB")
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise RuntimeError(f"Smoke worker exited {process.returncode}; see {args.output / 'worker.log'}")
        finally:
            if process.poll() is None:
                stop_process_tree(process, psutil)


if __name__ == "__main__":
    main()
