# 知源部署说明（成员 E）

本文覆盖环境准备、配置、日志、打包与故障排查，对应立项报告表 14 中“成员 E / 配置监控、测试与打包交付”的验收内容。命令均以 Windows PowerShell、项目根目录 `python-知源\` 为准。

## 1. 交付物

| 交付物 | 路径 | 说明 |
| --- | --- | --- |
| 配置模块 | `zhiyuan_rag/infra/config.py`、`zhiyuan_rag/config/` | 三层合并、jsonschema 风格校验、坏文件隔离、原子热重载、重启标记 |
| 日志与审计 | `zhiyuan_rag/infra/logger.py` | `app.log` + `app.jsonl` + `audit.jsonl` 三通道，正则脱敏与固定字段 |
| 可观测性 | `zhiyuan_rag/infra/telemetry.py` | contextvars 埋点、耗时装饰器、RSS 线性拟合斜率、指标聚合 |
| 路径与资源 | `zhiyuan_rag/infra/resource.py` | 双路径解析、便携模式、模型候选探测、环境自检 |
| 启动装配 | `zhiyuan_rag/main.py` | 高 DPI、异常兜底、缺模型向导、配置/日志注入 |
| 测试体系 | `zhiyuan_rag/tests/unit/`、`zhiyuan_rag/tests/eval/` | 确定性单测与统计评测分离 |
| 稳定性压测 | `zhiyuan_rag/optimizer/stability.py` | 30 分钟问答 + RSS 斜率判定，输出 JSON |
| 打包 | `zhiyuan_rag/build/zhiyuan.spec`、`build/entry.py`、`scripts/build_exe.ps1` | PyInstaller onedir、模块瘦身、模型外置 |
| 运维脚本 | `scripts/setup_env.ps1`、`offline_wheels.ps1`、`smoke_test.ps1`、`run.bat` | 建环境、离线 wheel、冒烟、双击启动 |

## 2. 环境要求

- Windows 10/11 x64；Linux/macOS 可运行源码但未做打包验证。
- Python 3.10–3.12（推荐 3.11；本项目在 3.10.18 与 3.11.9 上验证）。
- 内存 16 GB 可流畅运行 1.5B Q4 模型；无模型时仅用原文摘录模式，约 300 MB。
- 可选：本地 GGUF 模型（≥ 100 MB 才被视为完整）、bge-small-zh ONNX + vocab、bge-reranker 目录。

## 3. 安装

### 3.1 在线安装（推荐）

```powershell
cd C:\Users\ASUS\Desktop\python-知源
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r .\zhiyuan_rag\requirements.txt
.\.venv\Scripts\python -m zhiyuan_rag.main --check
.\.venv\Scripts\python -m zhiyuan_rag.main
```

也可以直接运行 `scripts\setup_env.ps1`，它会建虚拟环境、装依赖并执行自检。

> 当前这台电脑已经建好 `.venv`（复用本机已安装的 Python 3.10 依赖，含 PySide6 6.8.3），直接双击 `run.bat` 或执行 `.\run.bat --check` 即可，不需要再联网安装。

### 3.2 离线安装

```powershell
# 有网机器
powershell -ExecutionPolicy Bypass -File scripts\offline_wheels.ps1 -OutDir wheels
# 把 wheels 目录拷到目标机器后
.\.venv\Scripts\python -m pip install --no-index --find-links=wheels -r zhiyuan_rag\requirements.txt
```

`requirements-lock.txt` 记录了已验证的版本组合；`requirements-build.txt` 只包含 PyInstaller。

> 团队机器实测：Python 3.10.18 + PySide6-Essentials 6.8.3 + numpy/pandas/matplotlib/psutil 已可直接运行。缺 `pdfplumber` 时 PDF 解析退回 `pypdf` 纯文本（表格坐标还原能力下降）；缺 `jieba` 时 BM25 退回字 + 双字分词，功能不受影响。

## 4. 启动参数

```text
python -m zhiyuan_rag.main [--model GGUF] [--embedding-model ONNX --vocab VOCAB]
    [--reranker DIR] [--keyword bm25|fts5] [--confidence 0.012]
    [--workspace PATH] [--config PATH] [--data-dir PATH] [--portable]
    [--reset-config] [--check] [--log-level DEBUG|INFO|WARNING|ERROR] [--console]
```

| 参数 | 作用 |
| --- | --- |
| `--check` | 不启动窗口，输出环境/配置/模型/日志路径 JSON；退出码 0 表示可运行。打包为无控制台程序时结果同时写到数据目录的 `check-report.json` |
| `--config` | 指定用户配置文件，便于测试多套配置 |
| `--data-dir` | 指定数据根目录，等价于 `ZHIYUAN_DATA_DIR` |
| `--portable` | 便携模式，数据写到程序同级 `data\`（需可写） |
| `--reset-config` | 删除用户配置并恢复内置默认（旧文件自动备份） |
| `--model` 等 | 覆盖配置文件中的对应字段，不写回配置文件 |

双击 `run.bat` 会优先使用 `.venv`，其次 `py -3.11`，最后 `python`。

## 5. 目录与数据位置

| 内容 | 源码运行 | 打包运行 |
| --- | --- | --- |
| 只读资源（config、qss） | `zhiyuan_rag\config\`、`zhiyuan_rag\ui\` | `_internal\config\`、`_internal\ui\`（`sys._MEIPASS`） |
| 用户配置 | `%LOCALAPPDATA%\Zhiyuan\config.json` | 同左 |
| 日志/审计 | `%LOCALAPPDATA%\Zhiyuan\logs\` | 同左 |
| 知识库 | `%LOCALAPPDATA%\Zhiyuan\workspace.sqlite3` | 同左 |
| 模型 | 配置路径 / exe 同级 `models\` / 数据目录 `models\` / `D:\models` | 同左（模型永远外置） |

便携模式的判定顺序：`ZHIYUAN_PORTABLE` 环境变量 → 程序目录 `portable.flag` → 配置 `app.portable`。程序**不会**把数据库写进 `_MEIPASS`（退出即删）或 `Program Files`（普通用户无权限）。

## 6. 配置

### 6.1 三层合并

1. 内置默认：`zhiyuan_rag/config/default_config.json`（随包发布，只读）。
2. 用户配置：`%LOCALAPPDATA%\Zhiyuan\config.json`（可选，不存在则全部用默认）。
3. 环境变量 / 命令行：如 `ZHIYUAN_RETRIEVAL_TOP_K=6`、`--model D:\m.gguf`（优先级最高，不落盘）。

用户配置只需写改动项，嵌套字典按字段递归合并，不会整段覆盖。保存时也只写“与默认不同的键”，升级默认值不会被旧配置挡住。

### 6.2 校验与回退

- 类型不对：尝试安全转换（如 `"6"` → `6`）；失败则回退默认值并记录一条 `error`。
- 数值越界：按 schema 的 `minimum/maximum` 收敛（如温度 3 → 1.5）。
- 枚举非法：回退默认（如日志级别 `VERBOSE` → `INFO`）。
- 未知字段：忽略并记录 `warning`。
- 文件损坏：改名为 `config.json.bad-<时间>` 后按默认值启动，界面诊断页与日志都会提示。
- 所有修正可在“工具 → 运行诊断”或 `--check` 输出中查看。

### 6.3 热重载与重启标记

打开“工具 → 设置与配置”，修改后点“保存并应用”：

- `retrieval.top_k / rrf_k / score_threshold / candidate_pool / deep`、`generation.*`、`context.history_turns`、`verification.overlap / similarity`、`log.*`、`monitor.*` **立即生效**（下一轮问答即使用新值）。
- `model.*`、`embedding.*`、`reranker.path`、`context.budget`、`app.portable`、`app.workspace`、`retrieval.keyword`、`verification.max_rounds` **需重启**，保存后界面对应字段带“（重启生效）”提示。

实现方式是“构造新不可变快照 + 原子替换引用”：读方永远拿到完整快照，不会读到半更新字典；订阅回调在替换之后触发。

### 6.4 主要配置项

| 键 | 默认 | 约束 | 生效 |
| --- | --- | --- | --- |
| `model.path` | `models/qwen2.5-1.5b-instruct-q4_k_m.gguf` | 文件存在且 > 0 字节 | 重启 |
| `model.context` | 4096 | 512–32768 | 重启 |
| `generation.temperature` | 0.2 | 0–1.5 | 立即 |
| `generation.max_tokens` | 512 | 64–2048 | 立即 |
| `retrieval.top_k` | 8 | 1–20 | 立即 |
| `retrieval.candidate_pool` | 20 | 10–100 | 立即 |
| `retrieval.rrf_k` | 60 | 10–100 | 立即 |
| `retrieval.score_threshold` | 0.0 | 0–1 | 立即 |
| `retrieval.confidence` | 空 | 0–1 | 立即 |
| `context.budget` | 2048 | 512–4096 | 重启 |
| `log.level` | INFO | DEBUG/INFO/WARNING/ERROR | 立即 |
| `monitor.leak_slope_mb_per_min` | 0.5 | 0.01–100 | 立即 |

## 7. 日志与审计

三份文件都在 `%LOCALAPPDATA%\Zhiyuan\logs\`：

| 文件 | 内容 | 轮转 |
| --- | --- | --- |
| `app.log` | 人读：时间、级别、request_id、模块:行号、消息 | 5 MB × 3 份 |
| `app.jsonl` | 机读：一行一条 JSON，含 `fields`（top_k、hit_ids、首字延迟、总耗时、token、引用数、status） | 10 MB × 3 份 |
| `audit.jsonl` | 审计：ts/actor/action/target/result/machine/app_version/detail | 按天，保留 30 天 |

- 密码、令牌、API Key、手机号、邮箱、身份证号在写入前脱敏；审计正文截断 500 字，不记录密码和文档正文。
- 审计同时写入工作区 `audit` 表，“知识库管理”页可按操作/结果/时间筛选。
- “工具 → 打开日志目录”直接定位文件；“运行诊断”显示文件大小和 RSS 斜率。

**现场定位一次失败的建议**：把模型路径故意改错 → 启动 → 看到缺失向导 → 打开 `app.log` 找到 “模型不可用” 与配置来源 → 诊断页复制信息 → 改回后重启。这条链路比只讲成功更有说服力。

## 8. 打包（PyInstaller onedir）

```powershell
.\.venv\Scripts\python -m pip install -r zhiyuan_rag\requirements-build.txt
powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1
```

产物 `dist\zhiyuan\zhiyuan.exe`（约 180–190 MB，不含模型）。要点：

- `onedir` 而非 `onefile`：启动不解压、路径短、杀软误报少。
- 排除 tkinter、QtWebEngine、QtQuick/Qml、Qt3D、QtMultimedia 等未使用模块；Qt 只保留 Core/Gui/Widgets。
- 入口 `build/entry.py` 把包父目录加入 `pathex`；`resource.py` 用 `sys._MEIPASS` 与 `sys.executable` 双基准解析路径。
- 模型、ONNX、reranker 一律外置：放到 `dist\zhiyuan\models\`，或在配置里写绝对路径。
- 打包后先跑 `dist\zhiyuan\zhiyuan.exe --check`（无控制台时查看 `%LOCALAPPDATA%\Zhiyuan\check-report.json`），再双击启动做一次完整问答。

**杀软误报**：不要加 UPX；onedir + 版本信息可降低误报。答辩优先用源码运行，打包产物作为“无 Python 环境可运行”的证据。

## 9. 便携模式

```powershell
mkdir dist\zhiyuan\data
type nul > dist\zhiyuan\portable.flag
dist\zhiyuan\zhiyuan.exe
```

数据写到 `dist\zhiyuan\data\{config.json,logs,workspace.sqlite3}`，可整体拷到 U 盘。若目录不可写，自动退回 `%LOCALAPPDATA%`。

## 10. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `ModuleNotFoundError: PySide6` | 未装依赖或用了别的解释器 | 用 `.venv\Scripts\python`；`--check` 查看缺失项 |
| 启动即报配置错误 | 默认配置或 schema 损坏 | 确认 `zhiyuan_rag/config/` 完整；删除用户 `config.json` 重试 |
| 提示“未找到本地模型” | 路径不对/文件未下完 | 按向导放 `models\`，或把 `model.path` 改成绝对路径；0 字节文件会被判为不完整 |
| 界面正常但回答是原文摘录 | 未装 `llama-cpp-python` 或模型缺失 | 这是设计好的降级；装依赖并配置 GGUF 后重启 |
| 双击 exe 被杀软删除 | PyInstaller 误报 | 用 onedir、不加 UPX、加信任；答辩用源码 |
| 装到 `Program Files` 后无法保存配置 | 目录只读 | 程序已默认写 `%LOCALAPPDATA%`；不要手动改到安装目录 |
| 中文用户名路径异常 | 个别第三方库按本地编码处理路径 | 已统一 `pathlib`；仍异常时用 `--data-dir` 指到短英文路径 |
| PDF 表格还原差 | 缺 `pdfplumber` 或无框表 | 安装 `pdfplumber`；无框表会降级为文本并标注 |
| `QFontDatabase: Cannot find font directory` | Qt 精简包不带字体 | 仅告警，系统字体可用；打包机无需处理 |
| 日志没有 request_id | 未经过问答链路 | 正常；只有问答事件会绑定 request_id |

## 11. 成员 E 验收对照

| 报告条目 | 落地位置 | 验证方式 |
| --- | --- | --- |
| FR-16 配置热重载与损坏回退 | `infra/config.py` | `tests/unit/test_config.py`；设置页保存后立即问答观察 top_k 生效 |
| FR-17 双通道日志 + contextvars + RSS 斜率 | `infra/logger.py`、`infra/telemetry.py` | `tests/unit/test_logger.py`、`test_telemetry.py`；`optimizer/stability.py` |
| FR-25 双路径打包与缺失向导 | `main.py`、`infra/resource.py`、`build/zhiyuan.spec` | `dist\zhiyuan\zhiyuan.exe --check`；断网/改错模型路径观察向导 |
| G6 冷启动 ≤ 10 s、30 分钟无泄漏 | 启动链路 + RSS 监控 | 秒表 + `stability.py` 报告 `leak=false` |
| 交付文档 | 本文件、`docs/testing_guide.md`、`README_E.md` | 现场按文档复现 |

## 12. 本机验证记录（2026-11-25）

| 项目 | 结果 |
| --- | --- |
| 解释器 | Python 3.10.18 + PySide6-Essentials 6.8.3（项目 .venv 复用本机依赖） |
| 全量测试 | `python -m unittest discover -s zhiyuan_rag\tests -t .` → 102 个用例 OK |
| 源码自检 | `run.bat --check` → 退出码 0，`writable=true`，`missing_packages=[]` |
| 源码启动 | 三栏窗口、工具菜单、设置页保存热更新、诊断页、日志/审计均实测通过 |
| 打包产物 | `dist\zhiyuan` 共 186.5 MB；`zhiyuan.exe --check` 退出码 0；双击启动无 CRITICAL |
| 降级路径 | 未配置 GGUF 时以原文摘录模式运行，缺失向导与日志提示正常 |