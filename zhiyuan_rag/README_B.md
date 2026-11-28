# 成员 B 模块说明

对应立项报告 5.3 第（1）（2）条、5.4 接口约定、表 9 模块划分与表 14 分工，负责
「结构化解析、底层索引与采集」。

## 目录

```
zhiyuan_rag/
├─ core/
│  ├─ interfaces.py       公共数据结构与 10 个 Protocol（由成员 A 维护，这里是并行开发用的最小实现）
│  ├─ parser.py           PDF / DOCX / Markdown / TXT -> Block
│  ├─ table_extractor.py  PDF 表格还原成 Markdown + 结构摘要
│  ├─ splitter.py         200 字子块 + 800 字父块，父块不跨章节
│  ├─ embedder.py         bge-small-zh ONNX 推理 + 哈希降级
│  ├─ ivf_index.py        NumPy K-Means IVF，nlist≈√N，增量入桶与重训
│  └─ bm25.py             jieba / 兜底分词的 BM25，输出词项贡献
├─ pipeline/
│  ├─ crawler.py          robots、限流、指数退避、来源元数据
│  └─ data_cleaner.py     清洗、去重、JSONL
├─ services/
│  └─ ingest_service.py   解析 -> 切分 -> 向量化 -> 建索引 -> 落库 的编排
├─ tests/                 28 个单测
└─ requirements.txt
```

## 各模块要点

**parser.py**
- PDF：pdfplumber 取字符并按行聚类；上下边缘、多页重复的行按页眉页脚剔除；
  表格优先用 PDF 框线识别，无框时退回字符坐标聚类；标题按字号分档 + 编号深度定层级
  （封面页不判标题）。字符偏移落进 `Block.char_start/char_end`。
- DOCX：按正文顺序读段落与表格，标题层级来自 Heading 样式或大纲级别。
- Markdown：`#` 标题、管道表格单独成块。
- 统一产出 `Block`：doc_id、page_no、heading_path、char 区间、text、kind。

**table_extractor.py**
- 按 y 聚类成行、按 x 覆盖区间投影切列；阈值用当前页字符间距的中位数，不写死像素。
- 输出 Markdown 表格 + 一条结构摘要（表名、行列数、列名、首行），写入块 meta。
- 无框表格只能启发式，失败时降级成文本行并标 `degraded_table`（报告里按“可度量、可降级”写）。

**splitter.py**
- 段内切约 200 字子块，连续子块合成约 800 字父块；父块不跨 heading_path。
- 表格块不切开；子块带 `parent_id` 与 char 区间，命中后可回父块再裁相邻段落。

**ivf_index.py**
- k-means++ 初始化 + Lloyd 迭代，空簇用最远点重播；`nlist` 默认 √N。
- 检索只扫 `nprobe` 个桶，`search_bruteforce` 留作 Recall@5 / 加速比基线；
  支持增量 `add`、定期 `retrain`、`save/load`。

**bm25.py**
- 有 jieba 用 `cut_for_search`，没有则中文按字 + 相邻双字兜底。
- 输出每个词项的增益，白盒漏斗直接用；k1 默认 1.5、b 默认 0.75。

**crawler.py**
- 有 aiohttp 走异步并发，没有则线程 + urllib，接口不变。
- 按站点限流、失败指数退避、429/5xx 不硬重试；robots 不可用时保守放行公开页；
  每条记录带 URL、抓取时间、站点、UA。

**ingest_service.py**
- 串起解析 -> 切分 -> 向量化 -> 向量索引/关键词索引 -> 存储；
- 存储通过 `ChunkStore` 协议注入，`MemoryChunkStore` 只用于单测，
  成员 D 的 `infra/db.py` 实现同样三个方法即可接上。

## 跑测试

```bash
python -m unittest discover -s zhiyuan_rag/tests -t .
# Ran 28 tests ... OK
```

不需要模型文件和网络；PDF 相关测试用构造字符，真实 PDF 用报告本身验证过。

## 依赖与降级

正式依赖见 `requirements.txt`。缺依赖时的行为：

| 缺什么 | 影响 |
|---|---|
| pdfplumber | 使用 pypdf 提取 PDF 正文和页码，表格坐标还原需要 pdfplumber |
| jieba | BM25 用字 + 双字兜底分词，能跑，效果差一些 |
| aiohttp | 采集退回线程 + urllib，功能不变、并发低 |
| onnxruntime / 模型文件 | 用 `HashingEmbedder` 顶替，仅用于测试与演示，不能当正式向量 |

## 和其他成员的边界

- `core/interfaces.py` 由成员 A 维护：字段和 Protocol 名保持不变就能直接替换。
- `ChunkStore` 由成员 D 的 db 层实现；`MemoryChunkStore` 只是测试替身。
- 切块大小、`nprobe`、并发数这些参数目前是构造参数默认值，等 E 的 `infra/config.py`
  落地后从配置读，不用改内部逻辑。
- 检索侧（A）只消费 `Chunk`/`Hit`，不反向依赖解析实现。

## 已知限制

- 不做扫描件 OCR，加密 PDF 直接抛错并跳过。
- 无框表格是启发式，合并单元格还原成 Markdown 时会退化成空格占位。
- PDF 标题靠字号和编号判断，同级同字号且无编号的标题可能漏判。
- `HashingEmbedder` 只为单测存在，正式环境必须换 bge ONNX。
