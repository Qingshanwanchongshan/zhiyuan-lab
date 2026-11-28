# 知源测试指导（成员 E）

本指导用于“配置、日志、可观测、测试与打包”部分的验收，也可作为全链路回归脚本。原则是**确定性单测证明“代码对不对”，统计评测证明“效果好不好”，手工用例证明“在别人电脑上能不能用”**，三类分开记录，不混用覆盖率或单题结果下结论。

## 1. 测试范围

| 层级 | 对象 | 判据 | 是否依赖模型 |
| --- | --- | --- | --- |
| 单元测试 | 配置、日志、埋点、路径、启动自检 | 精确断言，必须全绿 | 否 |
| 评测测试 | 固定小语料的 Recall@5 / MRR / 延迟 | 阈值断言 + 汇总报告 | 否（哈希向量 + BM25） |
| 手工验收 | GUI、热重载、降级、打包、便携 | 步骤可复现、结果可截图 | 部分 |
| 稳定性压测 | 30 分钟问答 + RSS 斜率 | 无失败且 `leak=false` | 可选 |
| 打包验收 | 无 Python 的干净 Windows | 双击可启动并完成问答 | 是（或降级模式） |

## 2. 环境准备

```powershell
cd C:\Users\ASUS\Desktop\python-知源
py -3.11 -m venv .venv
.\.venv\Scripts\python -m pip install -r .\zhiyuan_rag\requirements.txt
.\.venv\Scripts\python -m zhiyuan_rag.main --check
```

自检输出应包含 `"ok": true`、`"writable": true`、`"missing_packages": []`。若只想验证核心逻辑，可不装 GUI 依赖；此时 `--check` 会把 `PySide6` 列入缺失项并以退出码 1 结束。

建议每次测试使用独立的 `--data-dir`，避免污染正式知识库：

```powershell
$env:ZHIYUAN_DATA_DIR = "$env:TEMP\zhiyuan-test"
```

## 3. 自动化测试

### 3.1 单元测试

```powershell
.\.venv\Scripts\python -m unittest discover -s .\zhiyuan_rag\tests\unit -t . -v
```

| 文件 | 用例数 | 覆盖点 |
| --- | --- | --- |
| `tests/unit/test_config.py` | 20 | 默认值、嵌套合并、字符串转数字、非法类型回退、越界收敛、枚举回退、未知字段、环境变量、原子更新、只写差异、无效更新不落盘、重启标记、订阅通知与异常隔离、恢复默认、外部改动重载、坏文件隔离、导出 |
| `tests/unit/test_logger.py` | 8 | 双通道写入、contextvars 字段、JSON 结构、敏感信息脱敏、审计固定字段与落库回调、按大小轮转、重复初始化不叠加 handler、非法级别回退、异常钩子 |
| `tests/unit/test_telemetry.py` | 13 | 最小二乘斜率、泄漏/稳定/样本不足/噪声四类判据、后台采样、上下文绑定与恢复、同步与生成器耗时、异常传播、指标分位、问答日志字段、幂等包装 |
| `tests/unit/test_resource.py` | 12 | 源码/打包双路径、`_MEIPASS`、数据目录覆盖、便携标记、模型显式路径/候选目录/空文件/其它 GGUF、环境报告 |
| `tests/unit/test_main_check.py` | 3 | `--check` JSON、`--version`、坏配置仍可自检 |
| `tests/unit/test_service_config.py` | 2 | 配置真实注入问答服务（预算、top_k、核验阈值、生成温度与 max_tokens） |

预期：`Ran 58 tests ... OK`（数量随新增用例变化，以全绿为准）。

### 3.2 评测测试

```powershell
.\.venv\Scripts\python -m unittest discover -s .\zhiyuan_rag\tests\eval -t . -v
```

- 固定 3 份小文档、6 道题，断言 `Recall@5 ≥ 0.8`、`MRR ≥ 0.6`，并校验逐题 JSONL 与汇总 JSON 的字段。
- 稳定性压测用注入时钟和合成 RSS，3 秒内验证“泄漏 / 失败计数 / 报告字段”，不真的跑 30 分钟。

### 3.3 全量回归

```powershell
.\.venv\Scripts\python -m unittest discover -s .\zhiyuan_rag\tests -t .
```

或运行 `scripts\smoke_test.ps1`，依次执行单测、评测、环境自检。

## 4. 手工验收用例

### TC-E-01 冷启动与自检

**前置**：已安装依赖，使用全新 `--data-dir`。
**步骤**：

1. 执行 `--check`，记录退出码与 JSON；
2. 执行 `run.bat` 或 `python -m zhiyuan_rag.main`；
3. 观察窗口出现时间、标题、右上角模式（“本地模型已加载”或“原文摘录模式”）；
4. 打开“工具 → 运行诊断”。

**预期**：`--check` 退出码 0；窗口 10 秒内出现；诊断页显示 Python 版本、数据/配置/日志路径、缺失依赖“无”；`%LOCALAPPDATA%\Zhiyuan\logs\app.log` 出现“启动”记录。

### TC-E-02 配置热更新（立即生效）

**前置**：已导入一份含明确数字的文档（可用 `ui/demo_notice.md`）。
**步骤**：

1. 提问“报名截止日期是哪天？”，展开“检索过程”，记录最终引用条数；
2. 打开“工具 → 设置与配置”，把 `top_k` 从 8 改为 3，保存；
3. 再问同一问题；
4. 查看 `%LOCALAPPDATA%\Zhiyuan\config.json`。

**预期**：状态栏提示“已保存并立即生效”；`config.json` 只包含 `retrieval.top_k` 一项；第二次回答的引用/证据不超过 3 条；无需重启。

### TC-E-03 配置校验与回退

**步骤**（每项改完重启并观察诊断页）：

1. 把 `generation.temperature` 改成 `3`；
2. 把 `retrieval.top_k` 改成 `"6"`（字符串）；
3. 把 `log.level` 改成 `"VERBOSE"`；
4. 把 `retrieval.top_k` 改成 `"abc"`。

**预期**：1 收敛为 1.5 并记“超过上限”；2 自动转为 6 并记“已自动转换”；3 回退 INFO；4 回退 8 并记“已回退默认值”。程序不崩溃，诊断页能逐条看到修正原因。

### TC-E-04 坏配置隔离

**步骤**：

1. 关闭程序；
2. 把 `config.json` 内容改成 `{broken`；
3. 重新启动；
4. 查看配置目录。

**预期**：程序以默认配置启动；原文件被改名为 `config.json.bad-<时间>`；诊断页/日志出现“解析失败…已备份”；删除坏文件后一切恢复。

### TC-E-05 重启标记

**步骤**：

1. 在设置页把“上下文 token 预算”改为 1024 并保存；
2. 观察提示与字段标签；
3. 重启后查看诊断页生效值。

**预期**：保存后提示“重启后生效：context.budget”，字段标签带“（重启生效）”；重启后生效值为 1024。

### TC-E-06 日志双通道与脱敏

**步骤**：

1. 完成两次问答（一次有答案、一次无依据）；
2. 打开 `app.log` 与 `app.jsonl`；
3. 在设置页把日志级别改 DEBUG，再问答一次；
4. 搜索日志中是否出现手机号、邮箱、`password=`、`token=`。

**预期**：`app.log` 可读且带 request_id；`app.jsonl` 每行可被 JSON 解析，含 `top_k`、`hit_ids`、`first_token_ms`、`total_ms`、`tokens_out`、`citations`、`status`；敏感串被替换为 `***`；两次问答的 request_id 不同。

### TC-E-07 审计记录与导出

**步骤**：

1. 在“知识库管理”页创建快照、回滚一次；
2. 导入/替换/移除一份文档；
3. 打开 `audit.jsonl`；
4. 在管理页按“操作/结果/时间”筛选。

**预期**：每条审计含 `ts/actor/action/target/result/machine/app_version/detail`；密码、令牌、文档正文不出现；管理页筛选结果与 JSONL 一致。

### TC-E-08 模型缺失向导与降级

**步骤**：

1. 把 `model.path` 改成一个不存在的文件名；
2. 重启；
3. 点击向导中的“打开配置目录”；
4. 继续使用，提一个问题。

**预期**：弹出“未找到本地模型”，详细文本列出配置路径、候选与配置文件位置；程序不崩溃，以原文摘录模式回答；`app.log` 记录“模型不可用”；放回模型并重启后右上角变为“本地模型已加载”。

### TC-E-09 RSS 斜率判定

**步骤**：

1. 运行短时压测（验证判据链路）：

```powershell
.\.venv\Scripts\python -m zhiyuan_rag.optimizer.stability --minutes 2 --interval 2 --documents zhiyuan_rag\ui\demo_notice.md --output stability-short.json
```

2. 现场验收时改为 `--minutes 30 --interval 5`，保持窗口不关；
3. 打开生成的 JSON。

**预期**：短时报告含 `turns`、`failures`、`latency_ms.p50/p95`、`memory.slope_mb_per_min`、`leak`、`verdict`；30 分钟报告 `failures=0`、`leak=false`、`slope_mb_per_min` 低于 0.5；若 `leak=null`，说明样本不足或 R² 太低，应延长时长而不是直接判失败。

### TC-E-10 打包与干净机器验收

**步骤**：

1. `powershell -ExecutionPolicy Bypass -File scripts\build_exe.ps1`；
2. 检查 `dist\zhiyuan` 体积（不含模型 ≤ 200 MB）；
3. 运行 `dist\zhiyuan\zhiyuan.exe --check`（无控制台时读取 `%LOCALAPPDATA%\Zhiyuan\check-report.json`）；
4. 把 `dist\zhiyuan` 拷到无 Python 的 Windows 虚拟机；
5. 双击 `zhiyuan.exe`，导入文档、提问、查看日志。

**预期**：打包无报错；`--check` 输出资源路径指向 `dist\zhiyuan\_internal`，数据目录为 `%LOCALAPPDATA%`；干净机器可启动并完成一次问答；不出现 Python 缺失；日志写在用户目录而非安装目录。

### TC-E-11 便携模式与中文路径

**步骤**：

1. 在 `dist\zhiyuan` 下新建 `data` 目录与 `portable.flag`；
2. 放到含中文与空格的目录（如 `D:\课程 项目\知源\`）运行；
3. 导入一份文档并提问；
4. 检查 `data\` 下是否生成 `workspace.sqlite3`、`config.json`（保存设置后）、`logs\`。

**预期**：数据全部写在程序同级 `data\`；中文路径下导入、检索、日志均正常；把整个目录拷到另一台机器仍可读。

### TC-E-12 全链路回归

**步骤**：

1. 依次导入 PDF、DOCX、Markdown、TXT 各一份；
2. 用“载入演示文档”发一个示例问题；
3. 点击右侧引用跳转，确认原文高亮；
4. 切换“深度模式”，观察“检索过程”四阶段；
5. 打开“知识图谱”，按文档/章节筛选；
6. 导入 `zhiyuan_rag/demos/campus` 的两份 Markdown，分别在“办事清单”和“获奖加分”核对清单引用、证书识别和制度原表行；
7. 切到“网页采集”，断网后尝试采集。

**预期**：四类文档均可入库并显示块数，回答带 `[n]` 引用且可跳转，深度模式多出 rerank 阶段，图谱筛选联动问答范围。清单显示逐项状态和原文，获奖加分显示 6 分并高亮制度原表行。断网时页面提示错误且保留输入。

## 5. 30 分钟稳定性压测

```powershell
.\.venv\Scripts\python -m zhiyuan_rag.optimizer.stability `
  --minutes 30 --interval 5 `
  --documents zhiyuan_rag\ui\demo_notice.md `
  --questions questions.jsonl `
  --workspace "$env:TEMP\zhiyuan-stability.sqlite3" `
  --output stability-30min.json
```

- 题集为 UTF-8 JSONL，每行含 `question`；不传则使用内置 4 个短问题。
- 判据：`failures=0` 且 `leak=false` 且 `slope_mb_per_min < 0.5`。`leak=null` 时先看 `memory.reason`，通常是样本不足或 R² 低，不得直接宣称“无泄漏”。
- 报告中的 `series` 是“相对秒数 / MB”，可直接贴进报告或画折线。
- 压测期间可同时用任务管理器观察内存；结束前不要关闭窗口（窗口关闭会停止采样）。

## 6. 评测与出图

题集格式：

```json
{"id":"notice-date","question":"报名截止日期是哪天？","answerable":true,"answers":["12月6日"],"evidence":["报名截止日期为12月6日"]}
{"id":"notice-fee","question":"报名费是多少？","answerable":false}
```

```powershell
.\.venv\Scripts\python -m zhiyuan_rag.tests.eval.eval_runner `
  --documents zhiyuan_rag\ui\demo_notice.md `
  --questions questions.jsonl `
  --output eval.json --k 5

.\.venv\Scripts\python scripts\eval_charts.py eval.json --outdir charts
```
产出：`eval.json`（汇总）、`eval.jsonl`（逐题）、`charts\retrieval_metrics.png`、`charts\latency_hist.png`。图注必须写清“题数、日期、模型/向量配置、代码版本”。

## 7. 故障注入清单

| 注入 | 期望行为 | 检查点 |
| --- | --- | --- |
| 删除/改坏 `config.json` | 回退默认并隔离坏文件 | 日志 WARNING、诊断页 issues |
| 配置温度设 3 | 收敛到 1.5 | 诊断页文案、问答不出现乱码重复 |
| 模型路径指向空文件 | 判为不完整，不进加载 | 向导提示、`--check` model.message |
| 模型路径指向不存在文件 | 原文摘录模式 + 向导 | 右上角模式、日志 |
| 断网 | 采集页报错，主问答不受影响 | 错误码、输入保留 |
| 只读数据目录 | 启动时报“不可写” | `--check` `writable=false` |
| 日志目录只读 | 启动失败并给出路径 | stderr、异常钩子 |
| 子线程抛异常 | 记 CRITICAL，不静默退出 | `app.log`、审计“异常” |

## 8. 结果记录模板

| 用例 | 执行人 | 日期 | 环境（Python/模型/打包） | 结果 | 证据（截图/日志行） |
| --- | --- | --- | --- | --- | --- |
| TC-E-01 |  |  |  | 通过/失败 |  |
| TC-E-02 |  |  |  |  |  |
| … |  |  |  |  |  |

自动化结果直接附命令输出末尾的 `Ran N tests ... OK` 或 `smoke_test.ps1` 的“冒烟通过”。

## 9. 常见问题

1. **单测里 PDF 用例被跳过/报缺 pdfplumber**：安装 `pdfplumber`；不影响核心单测。
2. **--check 退出码 1**：看 `missing_packages` 与 `writable`，通常是没装 PySide6 或数据目录不可写。
3. **设置保存报错**：说明新值未通过校验，旧配置保持不变；按弹窗提示修正字段。
4. **压测 `leak=null`**：样本数 < 5 或跨度 < 60 秒，或 RSS 波动不呈线性；延长压测时间。
5. **打包后找不到 config**：确认 `datas` 里包含 `config` 与 `ui`；`--check` 的 `bundle_dir` 应指向 `_internal`。
6. **窗口能开但问答无引用**：先确认文档已入库、知识库列表非空；再看 `app.jsonl` 的 `status` 是 `no_evidence` 还是 `error`。

## 10. 五分钟演示脚本（建议）

1. 双击启动，展示右上角模式与三栏界面（20 秒）；
2. 导入演示文档，提一个有答案的问题，点引用高亮原文（60 秒）；
3. 打开“检索过程”，说明双路召回与引用（30 秒）；
4. 打开设置，把 `top_k` 改为 3，保存后再问，指出立即生效（40 秒）；
5. 故意把模型路径改错并重启，展示缺失向导与日志定位（60 秒）；
6. 打开 `app.jsonl`/审计，说明字段与脱敏（40 秒）；
7. 展示 `stability-30min.json` 的斜率结论与打包产物 `--check`（40 秒）；
8. 收尾：说明降级策略与“无 Python 可运行”的证据（30 秒）。


