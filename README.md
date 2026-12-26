# 知源 · 本地多模态知识库问答

基于 PySide6 的桌面知识库工具，当前多模态模型为 Qwen3-VL-8B-Instruct，使用官方 Q8_0 GGUF 权重与 F16 视觉投影，通过本地 llama.cpp 运行。

## 模型对比

在 Windows 上双击 `start-compare.cmd`，或在左侧选择「模型对比」。新电脑请先安装 Python 3.13 x64 并运行一次 `setup-compare.cmd`，它会准备基础环境和本地 CPU 推理库。模型权重由使用者提供。

1. 将两份 GGUF 文本模型分别拖到左边「原本」和右边「对比」，也可点击选择或粘贴路径。
2. 输入一个问题，或选择 UTF-8 JSONL 题集。点击「开始对比」，选择 JSON 报告的保存位置。两边按顺序运行，知识库有文档时均使用深度检索，空库时均由模型直答。
3. 单题直接并排显示回答。题集默认取前 30 题，先显示指标，再到「逐题回答」按题切换。点击指标可查看图表并导出 PNG。「打开报告」支持旧版多模型报告，可自行选择其中两条记录。

只想观察知识库对同一个模型的影响时，在「设置与工具」配置本地模型，重启后进入「同题对比」。左边显示模型直答，右边显示结合知识库的回答，可按需查看引用原文、人工核对和保存记录。

## 团队协作

双击 `start-team.cmd` 直接打开协作页，也可以从主窗口左侧选择「团队协作」。首次在新电脑部署时，安装 Python 3.13 x64 后运行 `setup.cmd`。文件读写和审核无需下载模型。

1. 注册后创建小组，在「小组成员」复制邀请码。其他人使用同一团队库，注册时填码或登录后加入。
2. 从「添加文档」新建正文、导入电脑文件或选择知识库资料，提交给组管理员审核。
3. 管理员打开「文档权限」，按成员勾选可见、读取和写入。默认对其他普通成员隐藏，审核发布后授权生效。

详见[团队协作使用说明](团队协作使用说明.md)，包括局域网连接、角色变更、权限范围和版本处理。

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
- 邀请码入组、多组切换、组内角色、逐人逐文档授权、修订审核与个人问答记录。
- TLS 团队节点、证书指纹核对、图文传输和接收端附件校验。
- 知识图谱、网页采集、双模型对比、同题对比、多模态评测、反馈、备份恢复和运行诊断。

团队入口位于左侧「团队协作」，左下角「设置与工具」也可打开团队页和冲突分析。首个本机账号管理本机节点，各组创建者管理自己的小组。跨电脑连接需先启动服务端节点，客户端填写地址、端口与服务端显示的证书指纹，使用节点账号登录或凭邀请码注册。问答由连接端的本地模型执行。单次同步请求受现有 8 MiB 协议帧限制。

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
