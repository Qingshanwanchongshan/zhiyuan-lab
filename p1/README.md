# P1 v1.1 执行记录

## 判分与解码

从仓库根目录运行 `python -m unittest p1.test_scoring -v`。

扫描题只收单个数字及标准单位。允许 Unicode NFKC、Unicode 负号、正确的三位千分组、等值的小数尾零和数值与单位之间的空格。表格题的行列别名只读取该题预先登记的 `row_aliases` 和 `column_aliases`。缺字段以“无法确定”为标准格式。缺字段组的其他输出统一标记为 unsupported，审核真实猜值时仍需检查原始输出。

评测命令为 `python -m p1.evaluate DATASET OUTPUT CONFIG`。配置样例只用于接线。正式配置需登记实际 GGUF 量化、视觉 token、上下文、输出上限和复核策略。当前入口支持单遍。表格题设置 `response_format: table`。每题包含 id、question、images、kind，以及扫描或表格题所需的 gold。图像路径相对题集目录。表格 gold 需要 row、column、value、unit。扫描 gold 需要 value、unit。value 与 unit 均为字符串，无单位以空字符串登记。

## 分区和五篇产率探测

`python -m p1.sources REGISTRY --history training-runs` 校验来源。其他历史来源目录用额外的 `--history` 登记。每行需要 pdf、url、school_id、partition。使用统一学校 ID，先检查相同 PDF 和封存学校交叉，再逐页筛查历史近重复。文档若在同一分区承担多个题型，登记一次。

五篇来源按最终标准审核后，在登记行补 pilot，其中包含 review_status、review_record、scan_candidates、scan_accepted、table_candidates、table_accepted、missing_tested、real_guesses、annotation_minutes，再加 `--pilot` 汇总。通过 SHA-256 可以发现文件级重复。重编码 PDF、页面和裁图的近重复仍需证据审核。

## 执行状态

判分单测已通过。正式解码配置、来源产率和发布判定待实跑。缺字段猜值只采纳冻结参考模型的真实猜值。产率与审核工时核实前，800 与 680 版本均保持待定。封存双人复标需要独立完成证据、答案和同一匿名作答的对错标注。P2 等 P0 输入质量和资源验收通过。

## 全量交付与复标检查

包含 `sealed.jsonl`、`dev.jsonl`、`train.jsonl` 的目录可运行
`python -m p1.validate_delivery DATA_DIR --scan-pairs 420`。经产率决策冻结 680 对时传入
`--scan-pairs 300`。工具检查配额、封存学校隔离、PDF 和图片哈希跨区重复、来源上限及机动样本的审核字段。
开发和封存用 kind 登记题型。训练用 bucket 登记 scan、table、replay 或 hard。
各行登记 id、school_id、url、pdf_sha256、pdf_page、image_sha256。hard 额外登记
error_type、raw_output、chosen、evidence、review_record。实际猜值还需 reference_run 和 real_guess。
页面近重复及证据仍需人工复核。

仲裁前将两份独立判读按题目 id 对齐，运行
`python -m p1.review_agreement paired.jsonl`。每行含 id、kind、a 和 b，后两项各含布尔 correct
和字符串 error_type。输出包含二分 Cohen’s κ、按题型分层的配对百分位 bootstrap 95% CI、原始一致率
及错误类型一致率。错误类型一致率分母为至少一位复标者判错的题目。选用 κ 点估计 0.70 作为主门。

复标材料生成命令为
`python -m p1.review_packet QUESTIONS.jsonl ANONYMOUS_ANSWERS.jsonl PACKET_DIR --seed 42`。
两位复标者分别填写同一份 `review-packet.jsonl`，并查看配套 `images`。题包仅含匿名编号、题面、图片和同一份匿名作答。
题集负责人保留 `private-id-map.jsonl`，用
`python -m p1.review_agreement PACKET_DIR/private-id-map.jsonl --review-files A.jsonl B.jsonl`
进行仲裁前统计。若需用另一批题复标，生成新题包时传入 `--exclude-map` 指向上一批的私有映射。

## P2 开训与验收

先运行 `python -m p1.readiness DATA_DIR --p0-report P0_REPORT --scan-pairs 420`。
P0 报告需确认独立输入验收并绑定 frozen `input-config.json` 的 SHA-256。
`seal.json` 的 sha256 映射覆盖三个 JSONL、review-summary.json、preregistration.md、
p1/scoring.py 和 p1/test_scoring.py。复标摘要由实际双人标注产生。

正式训练前可用历史样本运行训练入口的梯度冒烟。设置 PYTHONPATH 为仓库根目录后，
使用训练虚拟环境执行 `training-runs/dpo-vision-hard-20261207/run_vision.py train-preflight`。
该阶段检查显式多模态 mask 和有限梯度，不更新权重。

所有前置通过后，用训练虚拟环境运行
`python -m p1.run_p2 DATA_DIR OUTPUT_DIR --p0-report P0_REPORT --scan-pairs 420`。
680 对使用 `--scan-pairs 300`。启动器检查训练数据已审核、每条单图哈希正确，以及训练输入配置
中的 training.image_tokens、training.context、training.pilot_sha256 和 training.base_shards_sha256。
后两个映射以相对文件名为键，值为对应字节的 SHA-256。训练产物写到隔离目录，包括
training-spec.json、三 seed 的指定步 checkpoint、恢复计数、reference 缓存和资源日志。
恢复沿用相同输出目录，从最近的指定步 checkpoint 接续。

导出并评测 checkpoint 后，用 p1.paired_results 的开发集选择和封存门槛函数汇总。
只有已冻结候选才进入封存评测。选择或评测失败的产物保留对应日志。

## Qwen3-VL 加权 DPO 适配

默认按原计划运行普通 DPO。另立加权实验时，在锁定的输入配置中登记
`training.token_weights_sha256`，并在交付目录放入 `token-weights.json`。
JSON 对象以训练样本 id 为键，每项含 `chosen` 和 `rejected` 两个权重数组。
数组必须分别覆盖 Qwen3-VL 实际分词的回答 token 和末尾 EOS。文件哈希、样本覆盖、
数值和数组长度错误都会停止训练。加权实验使用新的输出目录。

这个适配复用官方实现的 token logprob 加权思路。当前入口使用本地流式 NF4 后端，
训练端仍待接入官方 Trainer 的逐 token KL。

### 自动生成视觉奖励

训练虚拟环境中使用原 P2 命令并加 `--rewards-only`。给它一个独立的输出目录，
生成 `token-weights.json` 和 `reward-manifest.json`。这一步使用冻结的 pilot 前向，
输出生成完毕即停止。随后为加权实验登记奖励文件的 SHA-256 并使用新输出目录启动。
历史单条训练样本可用视觉训练入口的 `reward-preflight` 阶段测试。

生成器按论文式 (2)–(7) 实现。Qwen3-VL 适配使用最后一个文本层的头均值、
投影到文本空间的图像 patch 及输入词嵌入。使用 α=0.5 和基准权重 1，
余弦保留符号，EOS 使用中性权重 1。输出仅在训练模型和 tokenizer 下适用。
