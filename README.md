# 知源 · 本地多模态知识库问答

基于 PySide6 的桌面知识库工具，当前多模态模型为 Qwen3-VL-8B-Instruct，使用官方 Q8_0 GGUF 权重与 F16 视觉投影，通过本地 llama.cpp 运行。

## 启动多模态版本

在 Windows 上安装 Python 3.13 x64，然后在项目目录运行以下命令。

```cmd
setup.cmd
start-multimodal.cmd
```

首次运行会下载模型、视觉投影和 Windows CUDA 推理运行时，并验证 SHA256。全部文件准备完成后，脚本会保存便携模式配置并打开问答工作台。后续可运行 `start.cmd`，模型在首次请求时加载。

仓库包含源码、测试和准备脚本。虚拟环境、模型权重、训练检查点、本地账号与会话数据库、原始资料及运行日志由各自环境生成。

## 当前功能

- 文档与图片导入、扫描 PDF 识别、多图提问和结合知识库问答。
- 混合检索、引用原文查看、原图区域定位、识别校正和持久化导入队列。
- 分类搜索、版本对比、表格汇总、跨表核对、条件分析和办事清单。
- 文档冲突与变化影响分析，带逐字原文引文的报告保存与导出。
- 团队账号、文档权限、修订审核发布、共享问答与个人历史。
- TLS 团队节点、证书指纹核对、图文传输和接收端附件校验。
- 知识图谱、网页采集、多模态评测、反馈、备份恢复和运行诊断。量化评测可从命令行运行。
- 办事清单按段落和表格行分批提取通知要求，保存逐项匹配及勾选进度。
- 获奖加分支持上传证书、校对识别字段，并从所选制度的表格或明确条款计算分值、定位原文。

导入 `zhiyuan_rag/demos/campus/` 中的两份 Markdown 后即可试用这两个页面。使用同目录的演示证书并选择竞赛加分制度，结果应为 6 分。证书识别使用本项目已有的本地多模态模型。

团队与冲突分析入口位于左下角的“设置与工具”。首次注册的团队账号为管理员。跨机器连接需要先在服务端启动节点，再在客户端填写地址、端口与服务端显示的证书指纹，并使用服务端账号登录。问答由连接端的本地模型执行。单次同步请求受现有 8 MiB 协议帧限制。

## 联网问答

在问答页点击「网站范围」，填写已启用 JSON 输出的 SearXNG 搜索接口（例如你自己的实例的 `https://search.example.org/search`），再填写允许读取的完整网站域名。若网站使用多个子域名，请逐个填写。设置保存在本机，联网搜索默认关闭。

勾选「联网搜索」后发送问题，应用会将问题和站点限定发送给所配置的搜索服务。搜索结果和重定向地址都会按域名再次检查，通过后才会读取公开 HTTPS 网页正文。回答仍由本地模型生成，点击网页引用可查看采集的段落并打开原页面。网页证据随问答记录保存，可以通过已有的网页采集页面单独入库。当前联网问答支持网页正文，PDF 附件可通过原页面下载后导入。

## 工具 Agent

在问答页勾选「工具 Agent」后发送文本问题。Agent 可以调用知识库混合检索、限定域名网页搜索、制度分值计算、工作区状态查询和文档版本差异。联网工具需要同时启用「联网搜索」，搜索服务接收的是本轮原问题。工作区查询支持入库文档、文档版本和已保存清单进度。

例如，输入“对比报名通知最近两个版本，再查看清单完成进度”。制度计算时，请写明已入库的制度标题，以及本次要核对的赛事级别、奖项、个人排名等已知条件。默认比较最近两版，也可指定两个版本编号。单轮最多执行五步，工具调用和失败原因显示在「处理过程」，随回答保存。缺少本地模型时，常见问题按规则选择工具并显示带出处的结果。

Agent 验收用例可运行 `python -B -m unittest -v zhiyuan_rag.tests.test_agent`。

## 当前验证范围

已有基础图片文字与颜色识别、图片问答保存和清单生成的真实模型验证。合并表头扫描样例在识别为独立文字区域后，可以通过网格与坐标重建表格。联网功能完成了同机独立客户端与服务端验证，两台真实电脑之间的联调仍待完成。复杂流程图中的箭头关系、无边框和跨页表格需要继续验证，视觉回答与模型分析应结合原文复核。

## 测试

```cmd
.venv\Scripts\python.exe -m unittest discover -s zhiyuan_rag\tests -t .
```

`verify_multimodal.py` 可进行真实模型的图片读数、颜色识别和问答历史保存检查。`setup_multimodal.py` 负责模型与推理运行时准备。

## 训练结果工作台

项目运行压缩包中的知源桌面源码，在「训练结果」页集中查看 100、300、500 条阶段的训练曲线、独立验证集交叉熵和两版逐题回答。

## 打开界面

在项目目录双击 `start.cmd`。重建桌面 Python 环境时先运行 `setup.cmd`。桌面环境在 `.venv`，本机训练和评测复用上一级目录的 `.zhiyuan-training`。权重、训练日志和数据文件路径在 `config.json`。

界面中的「实答对比」读取评测保存的回答。「训练曲线与验证 loss」分别读取训练日志和独立验证集的交叉熵。结果中断时，界面显示已配对的题数，待评测题仍可查看题目、参考答案和原文。

## 文件位置

| 文件 | 用途 |
|---|---|
| `zhiyuan_rag/optimizer/train_lora.py` | 使用本机 CUDA Python 运行的 QLoRA 训练入口 |
| `config.json` | 关联基座、训练集、适配器和验证数据 |
| `artifacts/current/answers.jsonl` | 已落盘的逐题生成结果 |
| `artifacts/current/status.json` | 实答评测进度和状态 |
| `artifacts/current/eval.log` | 实答评测日志 |

## 运行训练

用本机训练环境从项目根目录启动。下面的命令复用 300 条版适配器和原有 500 条数据，用同一设置复跑一轮，便于对照显存记录。

```powershell
Set-Location 'D:\py\zhiyuan-lab'
$python = 'D:\py\.zhiyuan-training\Scripts\python.exe'
$data = 'D:\py\zhiyuan-rag\zhiyuan-train-500.jsonl'
$base = 'D:\models\Qwen3-8B-small-shards'
$startAdapter = 'D:\py\zhiyuan-rag\training-runs\20261125-300-977d1db1\lora-300'
$run = Join-Path (Get-Location).Path ('training-runs\manual-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))

& $python -B -u -m zhiyuan_rag.optimizer.train_lora `
  --model $base --data $data --start-adapter $startAdapter `
  --steps 500 --lr 1e-4 --checkpoint-every 50 `
  --run-dir $run --output (Join-Path $run 'adapter')
```

默认按最长 256 token、单条样本、BF16 AMP 和仅计算答案所需 logits 运行。训练前会用最长输入和最长答案做前向、反向预检。监控每 5 秒记录整卡状态，剩余显存低于 1,024 MiB 时记提醒。连续两次剩余显存低于 512 MiB、可用系统内存低于 4 GiB，或已经可读的 GPU 遥测连续两次读取失败时，监控会停止当前进程。Windows 驱动级故障仍以系统事件为准。

启动时指定一个新运行目录。结束或中断后，从该目录取日志。

| 文件 | 记录 |
|---|---|
| `manifest.json` 和 `status.json` | 参数、启动显卡信息、最终状态、停训原因和最新检查点 |
| `training.log` 和 `training.stderr.log` | 每步 loss、模型加载进度和完整报错 |
| `trainer-events.jsonl` | 数据摘要、库版本、预检、每步样本序号和 PyTorch 显存 |
| `resources.jsonl` 和 `supervisor.jsonl` | 整卡剩余显存、温度、系统内存和守卫事件 |
| `checkpoints/step-*` | LoRA 权重、优化器、随机数状态和已完成步数 |

从中断恢复时，使用同一基座、训练数据和长度设置。将命令中的 `--start-adapter` 换成 `--resume`，指向上一轮 `status.json` 中记录的检查点，使用新的 `--run-dir` 和 `--output`。例如检查点已经完成 150 步，继续计划中的一轮仍写 `--steps 500`，从第 151 步开始。恢复时可以省略 `--lr`，沿用检查点学习率。需要变更数据或学习率时，用 `--start-adapter` 开一个新的训练阶段。

如果电脑直接重启，状态可能停在 `running`。此时可检查 `trainer-events.jsonl` 的最后几行，并在 `checkpoints` 下选步数最高、同时含有 `checkpoint.json`、`optimizer.pt` 和 `adapter_model.safetensors` 的目录恢复。

## 读取新结果

界面右上角的「选择结果」可以加载其他评测目录。目录内的 `answers.jsonl` 每行记录 `id`、`version`（`300` 或 `500`）和 `answer`，题目 ID 与验证集对应。同一题两版均有记录时计为已配对。

本次 CUDA 实答评测遇到显卡故障，保存了中断前的结果。故障排查完成后，可用下面的命令将一次新的评测写入独立目录。

```powershell
Set-Location 'D:\py\zhiyuan-lab'
& 'D:\py\.zhiyuan-training\Scripts\python.exe' -B -u .\evaluate.py --output .\artifacts\next-evaluation
```

实答评测直接提供验证题附带的编号证据。自动评分检查参考答案、引用编号与拒答表述，界面提供原文和完整回答供复核。


## 1221 更新

- 对比页支持训练前、V2 简短回答、训练后三栏，按顺序加载本地模型。
- 问答工作台可选择当前模型或 V2 简短回答。
- 本地登录、注册、密码修改；管理员专用用户管理支持提升角色、封禁与恢复。
- 工具菜单新增配置、资源与数据入口，支持资源检查、配置导入导出和工作区备份恢复。

首次启动须注册本地账号，首个账号为管理员。工作区备份不包含账号库或模型权重。
`start-i1-1000-test.cmd`、`start-v2-compare.cmd` 和 `start-onethinker-compare.cmd`
是开发机启动脚本，引用本机绝对路径和未随仓库提交的模型/运行环境；在其他机器使用时需修改路径并准备对应资源。
新增 V2 入口默认寻找 `training-runs/text-v2/v2-f16.gguf`，模型文件不提交到 Git。


## 新电脑首次使用（1221）

安装 Python 3.13 后运行 setup.cmd，再准备模型 GGUF、对应视觉投影及完整 llama-server 运行目录。
start-*-compare.cmd 首次运行会提示选择资源，本机配置保存在 data/。
V2 另需 training-runs/text-v2/v2-f16.gguf，或配置 model.short_adapter。
首次启动注册本地账号并导入文档。模型、账号库、原始资料不会通过 Git 分发。
仅 pull 源码不能立即进行模型推理，需先准备上述依赖和资源。
