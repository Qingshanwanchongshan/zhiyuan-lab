# 知源本地知识库问答

从包含 `zhiyuan_rag` 包目录的父目录执行。Windows 建议使用独立虚拟环境，避免 Anaconda 自带的 Qt DLL 与 PySide6 冲突。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r .\zhiyuan_rag\requirements.txt
.\.venv\Scripts\python -m zhiyuan_rag.main
```

启动后导入 PDF、DOCX、Markdown 或 TXT，再提问。也可以点击「载入演示文档」，直接发送自动填入的示例问题。左侧文档可预览，右侧引用可跳到回答用到的原文并高亮。「检索过程」面板显示各路名次、核验与补查记录。知识图谱支持按文档、章节或高频词筛选，网页采集页可预览采集结果并保存正文与来源 JSONL。

在知识库列表选中文档后，可以点击「替换」或「移除」。替换会在新文件解析与索引成功后启用新版本。移除后，本地文件和历史回答的引用原文都会保留。导入按文件内容识别重复，在「查看导入明细」中列出跳过的文件和失败原因。

Windows 默认工作区为 `%LOCALAPPDATA%\Zhiyuan\workspace.sqlite3`，可用 `--workspace path\workspace.sqlite3` 指定独立工作区。文档解析结果、向量、会话和历史引用保存在该数据库中。切换向量模型后，启动时会按新模型重新向量化。知识库管理页可查看操作记录、创建快照并回滚。回滚前自动保存当前版本。会话记录及其历史引用可独立查看。

### 本地模型

默认使用哈希向量和原文摘录，适合验证导入、检索和溯源。配置本地 GGUF 以后可使用生成问答和同题对比。深度模式调用精排与 MMR，核验失败时最多补查一次并逐段重生成两次。没有配置交叉编码器时，精排使用向量相似度。

```powershell
.\.venv\Scripts\python -m pip install llama-cpp-python sentence-transformers
.\.venv\Scripts\python -m zhiyuan_rag.main --model path\model.gguf --embedding-model path\model.onnx --vocab path\vocab.txt --reranker path\local-reranker
```

`--keyword fts5` 可改用 SQLite FTS5。只有加载本地模型时才需要安装 `llama-cpp-python`。只有加载交叉编码器时才需要安装 `sentence-transformers`。ONNX 文件和词表必须配对。

### 模型对比

Windows 可运行 `setup-compare.cmd` 准备本地推理库，再双击 `start-compare.cmd`。将 GGUF 文件拖入「原本」「对比」两栏，用同一个问题或同一份题集运行。单题直接并排显示回答，批量评测可切换「指标对比」与「逐题回答」。旧版报告可选取任意两条记录查看。

题集采用 UTF-8 JSONL。每行包含 `id`、`question`，可包含 `answerable`、`answers`（期望答案短语）和 `evidence`（允许引用的原文短语）。

```json
{"id":"notice-date","question":"报名截止日期是哪天？","answerable":true,"answers":["12月6日"],"evidence":["报名截止日期为12月6日"]}
{"id":"notice-fee","question":"报名费是多少？","answerable":false}
```

```powershell
.\.venv\Scripts\python -m zhiyuan_rag.optimizer.quant_bench --documents notice.md --questions questions.jsonl --original base.gguf --comparison tuned.gguf --output benchmark.json
```

默认取前 30 题，按原本、对比的顺序各评测一次。桌面端共用当前知识库，命令行用 `--documents` 指定文档。有文档时两边均使用深度检索，空库时均由模型直答。停止后可打开已保存的部分报告。

首字延迟从请求开始计到收到首段非空模型草稿。生成速率用草稿重新分词估计，峰值内存为进程 RSS 采样值。Recall@5 和引用准确率按给定证据短语计算。没有有效数据的指标显示为「—」。命令行可用 `--annotations` 提供幻觉率人工标注 JSONL，每行提供 `side`（`original` 或 `comparison`）、`mode`（`deep` 或 `direct`）、`question_id`、实际 `answer` 和布尔值 `hallucination`。用同一检索配置生成的正确样本 RRF P10 可以通过 `--confidence` 应用到问答。

### IVF 与全量扫描对照

```powershell
.\.venv\Scripts\python -m zhiyuan_rag.optimizer.ivf_bench --documents notice.md --questions questions.jsonl --probes 4 8 12 16 --output ivf.json
```

对照按照全量扫描返回的 Top-K 计算 IVF 召回率，同时输出各档的逐题延迟、中位延迟和加速比。

### 账号、权限、15 表与网络

成员 D 的独立验收实现位于 `infra/`、`services/auth_service.py` 和 `services/remote_node.py`。包含 SQLite WAL 15 表与迁移、FTS5 外部内容触发器、类 Git 快照、增量 ZIP、RBAC/owner 越权拦截、HTTP Range 下载及长度前缀 JSON Socket 节点。ER 草案、存储边界、协议和演示命令见 [docs/member_d_acceptance.md](docs/member_d_acceptance.md)。

注意：现有 GUI 仍使用兼容工作区 `services/workspace_store.py`；新核心数据库应使用独立文件，不能与 GUI 工作区共用同一路径。

### 配置、日志与诊断

配置分三层：`config/default_config.json` 内置默认 → `%LOCALAPPDATA%\Zhiyuan\config.json` 用户覆盖 → `ZHIYUAN_*` 环境变量与命令行。所有字段按 `config/config_schema.json` 校验：类型错误回退默认、数值越界收敛、未知字段忽略，坏 JSON 会备份为 `config.json.bad-<时间>` 后按默认启动。

桌面端「工具 → 设置与配置」可修改检索/生成/日志参数，保存后检索类参数立即生效，模型类参数提示重启；「工具 → 运行诊断」展示路径、依赖、模型、配置修正、日志大小与 RSS 斜率。配置文件也可手改，重启或调用 `ConfigManager.reload()` 生效。

运行日志与审计写入 `%LOCALAPPDATA%\Zhiyuan\logs\`：`app.log`（人读，按 5 MB×3 轮转）、`app.jsonl`（问答字段，按 10 MB×3）、`audit.jsonl`（按天保留 30 天）。密码、令牌、手机号、邮箱在写入前脱敏。

```powershell
python -m zhiyuan_rag.main --check          # 不开窗口，输出环境/配置/模型/日志 JSON
python -m zhiyuan_rag.main --portable       # 便携模式，数据写到程序同级 data/
python -m zhiyuan_rag.main --reset-config   # 恢复默认配置（旧文件自动备份）
```

### 测试与打包

```powershell
python -m unittest discover -s zhiyuan_rag\tests\unit -t .   # 确定性单测
python -m unittest discover -s zhiyuan_rag\tests\eval -t .   # 固定语料评测
python -m unittest discover -s zhiyuan_rag\tests -t .        # 全量
```

30 分钟稳定性压测（RSS 线性拟合斜率判泄漏）：

```powershell
python -m zhiyuan_rag.optimizer.stability --minutes 30 --interval 5 --output stability.json
```

PyInstaller onedir 打包，模型外置，支持 `--check` 验证双路径：

```powershell
python -m PyInstaller zhiyuan_rag\build\zhiyuan.spec --noconfirm --clean
```

详细步骤见 [docs/deployment.md](docs/deployment.md) 与 [docs/testing_guide.md](docs/testing_guide.md)；成员 E 模块说明见 [README_E.md](README_E.md)。
