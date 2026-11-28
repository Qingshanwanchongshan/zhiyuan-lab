"""Text-only QLoRA for local citation-aware question answering."""

import argparse
import hashlib
import json
import math
import sys
import time
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

from ..core.context_builder import SYSTEM
from .training_run import atomic_directory, event, supervise


def load_examples(path):
    examples = []
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            messages = json.loads(line)["messages"]
            if [message["role"] for message in messages] != ["system", "user", "assistant"]:
                raise ValueError("需要依次提供 system、user、assistant")
            if any(not isinstance(m["content"], str) or not m["content"].strip() for m in messages):
                raise ValueError("每条消息需要非空文本")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path}:{number}: {exc}") from exc
        examples.append(messages)
    if not examples:
        raise ValueError("训练文件没有样本")
    return examples


def smoke_examples():
    """Two examples grounded in ui/demo_notice.md."""
    demo = Path(__file__).resolve().parents[1] / "ui" / "demo_notice.md"
    section = demo.read_text(encoding="utf-8").split("## 报名安排\n", 1)[1].split("## ", 1)[0].strip()
    for question, answer in (
        ("报名截止日期是哪天？", "报名截止日期为 12 月 6 日。[1]"),
        ("报名费是多少？", "资料没有提供报名费。"),
    ):
        yield [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"问题：{question}\n\n资料：\n[1]\n{section}"},
            {"role": "assistant", "content": answer},
        ]


def encode_example(tokenizer, messages, max_length):
    prompt = tokenizer.apply_chat_template(
        messages[:-1], tokenize=False, add_generation_prompt=True, enable_thinking=False,
    )
    prompt_ids = tokenizer.encode(prompt, add_special_tokens=False)
    answer_ids = tokenizer.encode(messages[-1]["content"], add_special_tokens=False)
    inputs = prompt_ids + answer_ids + [tokenizer.eos_token_id]
    if len(inputs) > max_length:
        raise ValueError(f"样本需要 {len(inputs)} tokens，超过 {max_length}，请缩短证据或提高长度")
    return inputs, [-100] * len(prompt_ids) + inputs[len(prompt_ids):]


def parse_arguments(arguments):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="本地 Qwen3-8B 原始权重目录")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--data", type=Path, help="UTF-8 messages JSONL")
    source.add_argument("--smoke", action="store_true", help="使用演示文档做 2 步试训")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, help="本轮的日志和检查点目录，必须是新目录")
    parser.add_argument("--steps", type=int, default=2, help="总训练步数，恢复时包含已完成步数")
    parser.add_argument("--max-length", type=int, default=256)
    parser.add_argument("--lr", type=float, help="AdamW 学习率，默认 1e-4，恢复时沿用检查点设置")
    start = parser.add_mutually_exclusive_group()
    start.add_argument("--start-adapter", type=Path, help="从已有 LoRA 权重继续，重新初始化优化器")
    start.add_argument("--resume", type=Path, help="恢复包含 checkpoint.json 和 optimizer.pt 的检查点")
    parser.add_argument("--compact-loss", action=argparse.BooleanOptionalAction, default=True,
                        help="仅计算答案所需的 logits，默认开启")
    parser.add_argument("--preflight", action=argparse.BooleanOptionalAction, default=True,
                        help="用最长样本做前向和反向预检，默认开启")
    parser.add_argument("--checkpoint-every", type=int, default=50)
    parser.add_argument("--monitor-interval", type=int, default=5, help="资源采样间隔，单位秒")
    parser.add_argument("--warn-vram-mib", type=int, default=1024)
    parser.add_argument("--min-vram-mib", type=int, default=512)
    parser.add_argument("--min-ram-gib", type=float, default=4.0)
    parser.add_argument("--min-commit-gib", type=float, default=2.0, help="Windows 提交内存停训阈值，单位 GiB")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--candidate", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    if args.steps <= 0 or args.max_length <= 0:
        parser.error("训练步数和样本长度必须为正数")
    if args.lr is not None and (not math.isfinite(args.lr) or args.lr <= 0):
        parser.error("学习率必须是有限的正数")
    if args.checkpoint_every <= 0 or args.monitor_interval <= 0:
        parser.error("检查点间隔和资源采样间隔必须为正数")
    if not 0 < args.min_vram_mib <= args.warn_vram_mib or not math.isfinite(args.min_ram_gib) or args.min_ram_gib <= 0:
        parser.error("资源阈值必须为正数，显存停训阈值不得高于提醒阈值")
    if not math.isfinite(args.min_commit_gib) or args.min_commit_gib <= 0:
        parser.error("提交内存阈值必须是有限的正数")
    for key in ("model", "data", "output", "start_adapter", "resume", "run_dir", "candidate"):
        value = getattr(args, key)
        if value is not None:
            setattr(args, key, value.resolve())
    args.run_dir = args.run_dir or args.output.with_name(f"{args.output.name}-run")
    if args.output.exists():
        parser.error("输出路径已存在，请使用新目录")
    if args.run_dir.is_relative_to(args.output):
        parser.error("日志目录不能放在待发布的适配器目录内")
    if args.worker:
        if not args.run_dir.is_dir() or args.candidate is None:
            parser.error("子进程缺少日志目录或暂存路径")
    elif args.run_dir.exists():
        parser.error("日志目录已存在，请使用新目录")
    if not args.model.is_dir():
        parser.error("找不到模型目录")
    if args.data and not args.data.is_file():
        parser.error("找不到训练数据文件")
    adapter = args.resume or args.start_adapter
    if adapter and (not (adapter / "adapter_config.json").is_file() or
                    not any((adapter / f"adapter_model.{suffix}").is_file() for suffix in ("safetensors", "bin"))):
        parser.error("适配器目录缺少配置或权重")
    if args.resume and not all((args.resume / file).is_file() for file in ("checkpoint.json", "optimizer.pt")):
        parser.error("检查点缺少恢复信息。若仅继续使用已有权重，请用 --start-adapter")
    return args


def training_identity(args, examples):
    normalized = json.dumps(examples, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"base_model": str(args.model), "examples_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
            "max_length": args.max_length, "compact_loss": args.compact_loss}


def resume_settings(args, identity):
    if not args.resume:
        return 0, args.lr if args.lr is not None else 1e-4
    data = json.loads((args.resume / "checkpoint.json").read_text(encoding="utf-8"))
    for key, value in identity.items():
        if data.get(key) != value:
            raise ValueError(f"检查点与本次运行的 {key} 不一致")
    step, lr = data["step"], data["lr"]
    if not isinstance(step, int) or not 0 < step < args.steps:
        raise ValueError(f"--steps 必须大于检查点已完成的 {step} 步")
    if args.lr is not None and args.lr != lr:
        raise ValueError("断点恢复需沿用原学习率。若要改学习率，请使用 --start-adapter")
    return step, lr


def cuda_memory(torch):
    return {"gpu_allocated_mib": round(torch.cuda.memory_allocated() / 1024**2, 1),
            "gpu_reserved_mib": round(torch.cuda.memory_reserved() / 1024**2, 1),
            "gpu_peak_allocated_mib": round(torch.cuda.max_memory_allocated() / 1024**2, 1),
            "gpu_peak_reserved_mib": round(torch.cuda.max_memory_reserved() / 1024**2, 1)}


def forward_loss(torch, model, inputs, labels, compact, device="cuda"):
    options = {}
    if compact:
        # The causal loss shifts the targets by one position.
        keep = sum(label != -100 for label in labels) + 1
        labels = labels[-keep:]
        options["logits_to_keep"] = keep
    with torch.autocast(device, dtype=torch.bfloat16):
        return model(input_ids=torch.tensor([inputs], device=device),
                     labels=torch.tensor([labels], device=device), **options).loss


def run_preflight(torch, model, optimizer, encoded, args, events):
    longest = max(range(len(encoded)), key=lambda i: len(encoded[i][0]))
    longest_answer = max(range(len(encoded)), key=lambda i: sum(label != -100 for label in encoded[i][1]))
    with torch.random.fork_rng(devices=[0]):
        for index in dict.fromkeys((longest, longest_answer)):
            inputs, labels = encoded[index]
            event(events, "preflight_start", sample=index + 1, tokens=len(inputs))
            loss = forward_loss(torch, model, inputs, labels, args.compact_loss)
            value = loss.item()
            if not math.isfinite(value):
                raise RuntimeError(f"预检样本 {index + 1} 的 loss 无效")
            loss.backward()
            torch.cuda.synchronize()
            free, _ = torch.cuda.mem_get_info()
            event(events, "preflight", sample=index + 1, tokens=len(inputs), loss=value,
                  gpu_free_mib=round(free / 1024**2, 1), **cuda_memory(torch))
            optimizer.zero_grad(set_to_none=True)
            del loss
            if free / 1024**2 < args.min_vram_mib:
                raise RuntimeError(f"预检显存余量仅 {free / 1024**2:.0f} MiB，低于停训阈值")


def save_checkpoint(torch, directory, model, optimizer, identity, step, lr):
    def save(staged):
        model.save_pretrained(staged)
        state = {"optimizer": optimizer.state_dict(), "cpu_rng": torch.get_rng_state(),
                 "cuda_rng": torch.cuda.get_rng_state()}
        torch.save(state, staged / "optimizer.pt")
        (staged / "checkpoint.json").write_text(
            json.dumps({**identity, "step": step, "lr": lr}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    atomic_directory(directory, save)


def train(args):
    events = args.run_dir / "trainer-events.jsonl"
    examples = list(smoke_examples()) if args.smoke else load_examples(args.data)
    identity = training_identity(args, examples)
    step_offset, lr = resume_settings(args, identity)

    import torch
    from peft import LoraConfig, PeftModel, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from transformers import modeling_utils

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise RuntimeError("需要支持 BF16 的 CUDA PyTorch")
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    encoded = []
    for index, example in enumerate(examples, 1):
        try:
            encoded.append(encode_example(tokenizer, example, args.max_length))
        except ValueError as error:
            raise ValueError(f"训练样本 {index}：{error}") from error
    event(events, "training_settings", **identity, samples=len(encoded), steps=args.steps, lr=lr,
          step_offset=step_offset, max_observed_tokens=max(len(inputs) for inputs, _ in encoded),
          torch=str(torch.__version__), cuda=torch.version.cuda, gpu=torch.cuda.get_device_name(),
          transformers=metadata.version("transformers"), peft=metadata.version("peft"),
          bitsandbytes=metadata.version("bitsandbytes"), micro_batch=1, precision="bfloat16", quantization="NF4")
    print(
        f"training_samples={len(encoded)} steps={args.steps} max_length={args.max_length} "
        f"lr={lr:g} compact_loss={args.compact_loss} data={str(args.data) if args.data else 'smoke'} "
        f"start_adapter={args.resume or args.start_adapter} step_offset={step_offset}",
        flush=True,
    )
    torch.manual_seed(42)
    torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    event(events, "model_load_start")
    # Transformers 4.x reserves a large contiguous buffer before loading shards.
    # Let the CUDA allocator grow on demand on the 8 GiB card.
    with patch.object(modeling_utils, "caching_allocator_warmup", return_value=None):
        model = AutoModelForCausalLM.from_pretrained(
            args.model, local_files_only=True, device_map={"": 0}, dtype=torch.bfloat16,
            quantization_config=BitsAndBytesConfig(
                load_in_4bit=True, bnb_4bit_quant_type="nf4",
                bnb_4bit_use_double_quant=True, bnb_4bit_compute_dtype=torch.bfloat16,
            ),
        )
    model.config.use_cache = False
    model.requires_grad_(False)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    adapter = args.resume or args.start_adapter
    if adapter:
        model = PeftModel.from_pretrained(
            model, adapter, is_trainable=True, local_files_only=True,
        )
    else:
        model = get_peft_model(
            model, LoraConfig(r=8, lora_alpha=16, task_type="CAUSAL_LM",
                              target_modules=["q_proj", "v_proj"]),
        )
    model.train()
    trainable = [parameter for parameter in model.parameters() if parameter.requires_grad]
    optimizer = torch.optim.AdamW(trainable, lr=lr)
    if args.resume:
        saved = torch.load(args.resume / "optimizer.pt", map_location="cpu", weights_only=True)
        optimizer.load_state_dict(saved["optimizer"])
        torch.set_rng_state(saved["cpu_rng"])
        torch.cuda.set_rng_state(saved["cuda_rng"])
        del saved
    event(events, "model_ready", load_seconds=round(time.perf_counter() - start, 3),
          trainable_parameters=sum(p.numel() for p in trainable), **cuda_memory(torch))
    if args.preflight:
        run_preflight(torch, model, optimizer, encoded, args, events)
    for index in range(step_offset, args.steps):
        step = index + 1
        sample = index % len(encoded)
        inputs, labels = encoded[sample]
        answer_tokens = sum(label != -100 for label in labels)
        event(events, "step_start", step=step, sample=sample + 1, tokens=len(inputs), answer_tokens=answer_tokens)
        started = time.perf_counter()
        optimizer.zero_grad(set_to_none=True)
        loss = forward_loss(torch, model, inputs, labels, args.compact_loss)
        value = loss.item()
        if not math.isfinite(value):
            raise RuntimeError(f"第 {step} 步的损失值无效")
        loss.backward()
        optimizer.step()
        event(events, "step", step=step, sample=sample + 1, tokens=len(inputs),
              answer_tokens=answer_tokens, loss=value, lr=lr,
              host_seconds=round(time.perf_counter() - started, 3), **cuda_memory(torch))
        print(f"step={step} tokens={len(inputs)} loss={value:.4f}", flush=True)
        del loss
        if step % args.checkpoint_every == 0 or step == args.steps:
            checkpoint = args.run_dir / "checkpoints" / f"step-{step:06d}"
            save_checkpoint(torch, checkpoint, model, optimizer, identity, step, lr)
            event(events, "checkpoint_saved", step=step, path=str(checkpoint))

    def save_final(staged):
        model.save_pretrained(staged)
        tokenizer.save_pretrained(staged)
    atomic_directory(args.candidate, save_final)
    event(events, "candidate_saved", step=args.steps, path=str(args.candidate), **cuda_memory(torch))
    print(f"peak_reserved_gib={torch.cuda.max_memory_reserved() / 1024**3:.2f}", flush=True)


def main():
    arguments = sys.argv[1:]
    args = parse_arguments(arguments)
    if not args.worker:
        return supervise(args, arguments)
    try:
        train(args)
    except Exception as error:
        event(args.run_dir / "trainer-events.jsonl", "training_error", error_type=type(error).__name__, reason=str(error))
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
