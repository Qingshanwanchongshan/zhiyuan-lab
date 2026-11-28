# 成员 E 模块说明

对应立项报告表 8/14“配置、监控与交付”：`infra/config.py`、`logger.py`、`telemetry.py`、`resource.py`、`tests/unit/*`、`tests/eval/*`、`build/zhiyuan.spec`、`main.py`。

## 目录

```
zhiyuan_rag/
├─ config/
│  ├─ default_config.json     内置默认值（随包发布，只读）
│  └─ config_schema.json      类型/范围/枚举 + x-reload 重启标记
├─ infra/
│  ├─ config.py               三层合并、校验回退、原子替换、变更订阅
│  ├─ logger.py               轮转日志 + JSONL + 审计，脱敏
│  ├─ telemetry.py            contextvars、trace、RSS 斜率、指标
│  └─ resource.py             _MEIPASS/程序目录双路径、便携模式、模型探测
├─ tests/
│  ├─ unit/                   配置/日志/埋点/路径/启动自检（58 例）
│  └─ eval/                   固定语料 Recall@k、短时稳定性
├─ optimizer/stability.py     30 分钟问答 + RSS 报告
├─ build/
│  ├─ zhiyuan.spec            PyInstaller onedir
│  ├─ entry.py                打包入口
│  └─ version_info.txt        exe 版本信息
└─ docs/
   ├─ deployment.md           部署说明
   ├─ testing_guide.md        测试指导
   ├─ 知源测试指导_成员E.docx  可直接提交的测试指导
   └─ 知源使用说明_用户版.docx 给最终用户看的图文操作手册

项目根目录另有 scripts/（setup_env、offline_wheels、build_exe、smoke_test、eval_charts）、
run.bat、dist/（打包产物）与 .venv/（本机已验证的虚拟环境）。
```

## 关键设计

**配置（config.py）**
- 三层：内置默认 → 用户 `%LOCALAPPDATA%\Zhiyuan\config.json` → 环境变量/命令行。
- 校验：类型转换（`"6"`→`6`）、越界收敛（温度 3→1.5）、枚举回退、未知字段丢弃；全部修正写入 `ConfigSnapshot.issues`。
- 坏文件：改名 `config.json.bad-<时间>` 后按默认启动，不崩。
- 热重载：`update` 先构造/校验新快照，落盘成功再整体替换引用；订阅者在替换后收到 `ConfigChange`。
- 落盘只写“与默认不同的键”，避免升级后被旧默认值锁死。
- `x-reload: false` 的字段改动由 `ConfigChange.needs_restart()` 标出，界面据此提示重启。

**日志（logger.py）**
- `app.log`（人读，5 MB×3）、`app.jsonl`（机读，10 MB×3）、`audit.jsonl`（按天，30 天）。
- `dictConfig` 一次配完，重复初始化不叠加 handler。
- contextvars 自动注入 `request_id/session_id/stage`。
- 脱敏覆盖密码、令牌、Bearer、API Key、手机号、邮箱、身份证；审计字段固定并可镜像到工作区 `audit` 表。
- `install_exception_hooks` 捕获主线程与子线程异常并弹窗，不让窗口静默退出。

**可观测性（telemetry.py）**
- `trace` 支持同步函数与生成器；`span` 支持代码块与分阶段 mark。
- `RSSMonitor` 采样后做最小二乘拟合：斜率低于阈值得 `leak=false`；超过阈值但 R² < 0.5 得 `leak=null`（结论未知）；样本不足同样不硬判。
- `ObservedService` 代理 `events/session_events`，写一条问答日志（首字延迟、总耗时、命中块、token、引用数、状态），UI 无改动。
- `Metrics` 提供 count/mean/p50/p95，诊断页直接展示。

**路径（resource.py）**
- 只读资源走 `_MEIPASS`，可写数据走 `LOCALAPPDATA` 或便携 `data/`；绝不写临时解压目录。
- 模型探测：显式路径 → 候选目录同名文件 → 列出其它 gguf 让用户选；0 字节文件判为不完整。
- `describe_environment` 供 `--check` 与诊断页共用。

**启动（main.py）**
- 先设 DPI/数据目录环境变量，再导入 Qt；`--check` 完全不导入 Qt。
- 配置/日志/异常钩子先行；缺模型时降级为原文摘录模式并弹一次性向导。
- 退出时停止 RSS 监控、写“退出”审计、关闭日志。

## 跑测试

```powershell
# 单元测试（不依赖模型与网络）
python -m unittest discover -s zhiyuan_rag\tests\unit -t . -v

# 评测（固定小语料，断言 Recall@5）
python -m unittest discover -s zhiyuan_rag\tests\eval -t . -v

# 全量
python -m unittest discover -s zhiyuan_rag\tests -t .
```

## 环境自检

```powershell
python -m zhiyuan_rag.main --check
```

输出包含 Python 版本、源码/打包路径、数据/配置/日志/知识库路径、可写性、缺失依赖、模型解析结果、配置修正项。退出码 0 表示可以启动。

## 打包

```powershell
python -m PyInstaller zhiyuan_rag\build\zhiyuan.spec --noconfirm --clean
```

产物 `dist\zhiyuan\zhiyuan.exe`（约 180–190 MB）。模型、ONNX、知识库全部外置；`--check` 验证 `_internal` 路径与用户数据目录。

## 与其他成员的边界

- 只通过 `QuestionService(..., runtime_config=snapshot)` 注入配置；检索/生成参数立即生效，A 的算法内部不改。
- 日志/埋点通过代理包装，不要求 C 的 UI 改代码；设置与诊断入口只是新增“工具”菜单。
- 审计镜像调用 D 的 `WorkspaceStore.record_action`，没有改其表结构。
- 测试目录独立，不移动原有 `tests/test_*.py`。

## 已知限制

- 未引入 `jsonschema` 第三方库，校验器覆盖本项目 schema 用到的关键字（type/enum/min/max/required/additionalProperties）；新增高级关键字需扩展 `_validate`。
- 配置热重载以“保存/重载”为触发点，没有做文件系统监听；外部手改文件后可在诊断页或重启生效。
- RSS 斜率是统计判据，短时间压测可能得到 `leak=null`，需按测试指导延长时长。
- PyInstaller 产物未做代码签名，个别杀软可能误报；交付时以源码运行作为兜底。

