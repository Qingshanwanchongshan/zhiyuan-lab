"""Supervise the local training process and publish only completed adapters."""

import contextlib
import csv
import ctypes
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def timestamp():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="milliseconds")


def event(log_file, name, /, **values):
    with log_file.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps({"time": timestamp(), "event": name, **values}, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def write_status(path, **values):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps({"time": timestamp(), **values}, ensure_ascii=False, indent=2) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def atomic_directory(target, write):
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".training-", dir=target.parent) as temporary:
        staged = Path(temporary) / "output"
        staged.mkdir()
        write(staged)
        for file in staged.rglob("*"):
            if file.is_file():
                with file.open("r+b") as stream:
                    os.fsync(stream.fileno())
        if target.exists():
            raise FileExistsError(target)
        staged.rename(target)


def gpu_snapshot():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        raw = subprocess.check_output(
            ["nvidia-smi", "-i", "0",
             "--query-gpu=name,driver_version,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            text=True, encoding="utf-8", errors="replace", timeout=4, creationflags=flags,
            stderr=subprocess.STDOUT,
        )
        name, driver, total, used, free, utilization, temperature = next(csv.reader(raw.splitlines(), skipinitialspace=True))
        return {"gpu": name, "driver": driver, "gpu_total_mib": int(total), "gpu_used_mib": int(used),
                "gpu_free_mib": int(free), "gpu_utilization_pct": int(utilization), "gpu_temperature_c": int(temperature)}
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError) as error:
        return {"gpu_sample_error": str(error)}


def windows_commit_available_gib():
    if os.name != "nt":
        return None

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
            ("total_physical", ctypes.c_ulonglong), ("available_physical", ctypes.c_ulonglong),
            ("commit_limit", ctypes.c_ulonglong), ("commit_available", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong), ("available_virtual", ctypes.c_ulonglong),
            ("available_extended_virtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return round(status.commit_available / 1024**3, 3)
    return None


def stop_process_tree(process, psutil):
    # Windows can refuse to enumerate the process tree under commit pressure.
    with contextlib.suppress(OSError, psutil.Error):
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
        for child in [*reversed(children), parent]:
            with contextlib.suppress(psutil.NoSuchProcess):
                child.terminate()
        _, remaining = psutil.wait_procs([parent, *children], timeout=4)
        for child in remaining:
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()
    if process.poll() is None:
        process.kill()
    process.wait(timeout=4)


def latest_checkpoint(run_dir):
    root = run_dir / "checkpoints"
    complete = [entry for entry in root.glob("step-*") if (entry / "checkpoint.json").is_file()]
    return max(complete, key=lambda entry: int(entry.name.split("-")[-1]), default=None)


def tail(path, limit=5):
    if path.is_file():
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:])
    return ""


def supervise(args, arguments):
    import psutil

    run = args.run_dir
    run.mkdir(parents=True, exist_ok=False)
    supervisor = run / "supervisor.jsonl"
    state_path = run / "status.json"
    stdout_path = run / "training.log"
    stderr_path = run / "training.stderr.log"
    candidate = args.output.with_name(f".{args.output.name}.partial-{uuid4().hex[:8]}")
    settings = {key: str(value) if isinstance(value, Path) else value
                for key, value in vars(args).items() if key not in {"worker", "candidate"}}
    initial_gpu = gpu_snapshot()
    write_status(run / "manifest.json", python=sys.executable, settings=settings, sys_argv=arguments,
                 initial_gpu=initial_gpu, starting_weights=str(args.resume or args.start_adapter or args.model))
    write_status(state_path, state="running")
    command = [sys.executable, "-B", "-u", "-m", "zhiyuan_rag.optimizer.train_lora", *arguments,
               "--run-dir", str(run), "--worker", "--candidate", str(candidate)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    print(f"运行目录：{run}", flush=True)
    process = None
    consecutive_low = 0
    consecutive_unavailable = 0
    gpu_observed = "gpu_free_mib" in initial_gpu
    try:
        with stdout_path.open("x", encoding="utf-8") as out, stderr_path.open("x", encoding="utf-8") as err, \
             stdout_path.open("rb") as progress:
            process = subprocess.Popen(command, stdout=out, stderr=err, creationflags=flags,
                                       env={**os.environ, "PYTHONUTF8": "1"})
            event(supervisor, "worker_started", pid=process.pid)
            while process.poll() is None:
                console_progress(progress)
                memory = psutil.virtual_memory()
                sample = gpu_snapshot()
                available_ram = round(memory.available / 1024**3, 3)
                sample["ram_available_gib"] = available_ram
                available_commit = windows_commit_available_gib()
                if available_commit is not None:
                    sample["commit_available_gib"] = available_commit
                with contextlib.suppress(psutil.NoSuchProcess):
                    worker = psutil.Process(process.pid)
                    sample["worker_tree_rss_mib"] = round(sum(
                        child.memory_info().rss for child in [worker, *worker.children(recursive=True)]
                    ) / 1024**2, 1)
                event(run / "resources.jsonl", "resource_sample", **sample)
                free = sample.get("gpu_free_mib")
                gpu_observed |= free is not None
                consecutive_unavailable = consecutive_unavailable + 1 if gpu_observed and free is None else 0
                if free is not None and free < args.warn_vram_mib:
                    event(supervisor, "low_vram_warning", free_mib=free)
                critical = (free is not None and free < args.min_vram_mib) or available_ram < args.min_ram_gib
                critical |= available_commit is not None and available_commit < args.min_commit_gib
                consecutive_low = consecutive_low + 1 if critical else 0
                if consecutive_low >= 2 and process.poll() is None:
                    commit_info = f"，提交余量 {available_commit:.2f} GiB" if available_commit is not None else ""
                    raise RuntimeError(f"连续两次资源不足，剩余显存 {free} MiB，可用内存 {available_ram:.2f} GiB{commit_info}")
                if consecutive_unavailable >= 2 and process.poll() is None:
                    raise RuntimeError("GPU 监控连续两次失联，训练已停止。请查看 resources.jsonl 和 Windows 系统日志")
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=args.monitor_interval)
            console_progress(progress)
        if process.returncode:
            raise RuntimeError(f"训练进程退出，退出码 {process.returncode}。详见 {stderr_path.name}")
        if not (candidate / "adapter_model.safetensors").is_file():
            raise RuntimeError("训练结束后未找到待发布的适配器")
        if args.output.exists():
            raise FileExistsError(args.output)
        candidate.rename(args.output)
        write_status(state_path, state="complete", output=str(args.output))
        event(supervisor, "complete", output=str(args.output))
        print(f"训练完成：{args.output}", flush=True)
        return 0
    except (KeyboardInterrupt, OSError, RuntimeError) as error:
        if process is not None and process.poll() is None:
            try:
                stop_process_tree(process, psutil)
            except (OSError, subprocess.TimeoutExpired) as cleanup_error:
                event(supervisor, "cleanup_error", reason=str(cleanup_error))
        checkpoint = latest_checkpoint(run)
        message = str(error) or "用户中止训练"
        stopped = (isinstance(error, KeyboardInterrupt) or getattr(error, "winerror", None) == 1455
                   or max(consecutive_low, consecutive_unavailable) >= 2)
        state = {"state": "stopped" if stopped else "failed",
                 "reason": message, "checkpoint": str(checkpoint) if checkpoint else None,
                 "fallback_weights": str(args.resume or args.start_adapter or args.model)}
        write_status(state_path, **state)
        event(supervisor, "interrupted", **state)
        print(message, file=sys.stderr)
        if checkpoint:
            print(f"可恢复检查点：{checkpoint}", file=sys.stderr)
        recent = tail(stderr_path)
        if recent:
            print(recent, file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1


def console_progress(stream):
    for line in stream:
        if not line.endswith(b"\n"):
            stream.seek(-len(line), os.SEEK_CUR)
            break
        print(line.decode("utf-8", errors="replace").rstrip("\r\n"), flush=True)
