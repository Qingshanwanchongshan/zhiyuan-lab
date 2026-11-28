# 成员 D：账号、持久化与网络验收说明

## 实现状态

本目录对应立项报告中的成员 D 边界。原仓库的 `services/workspace_store.py` 是面向 GUI 的早期 7 表工作区，保留用于兼容现有问答界面；新增的 `infra/db.py` 是按立项设计实现的核心数据库。两者不能指向同一个 SQLite 文件。

已实现：

- 14 张普通业务表 + 1 张 FTS5 虚拟表，连接启用 WAL、外键、`busy_timeout`。
- `PRAGMA user_version` 顺序迁移，当前 schema version 为 2，拒绝打开更高版本数据库。
- `chunks_fts` 外部内容表，INSERT / DELETE / UPDATE 三触发器同步；提供 `rebuild` 和完整性检查失败后的 rebuild 兜底。
- 文档修订不可变、活动清单可切换的类 Git 快照；清单、索引版本、审计记录在同一事务提交。
- PBKDF2-HMAC-SHA256 随机盐密码，账号注册、登录、改密、停用。
- `@require_role` 角色拦截和 `@scope_to_owner` 水平越权拦截；后者同时检查入参与返回值，缺少 owner 字段时失败关闭。
- 正则脱敏和显式白名单保护。
- mtime + size 快速判定、SHA256 内容判定的增量 ZIP，支持备份链恢复、删除传播、路径穿越防护和恢复后哈希复核。
- HTTP Range 续传、If-Range、服务端忽略 Range 时安全重下、流式 SHA256、原子改名。
- 4 字节大端长度前缀 + UTF-8 JSON 帧，8 MiB 帧上限、请求 ID、版本号、共享令牌、错误帧和线程化服务端。

## 15 表 ER 草案

`chunks_fts` 的 `rowid` 与 `chunks.id` 一一对应。FTS5 自己生成的 shadow tables 属于 SQLite 内部结构，不计入业务表数量。

```mermaid
flowchart LR
    users -->|owner_id| knowledge_bases
    users -->|owner_id| documents
    knowledge_bases -->|kb_id| documents
    documents -->|document_id| tables
    documents -->|document_id| chunks
    chunks -->|chunk_id| vectors
    knowledge_bases -->|kb_id| ivf_buckets
    users -->|owner_id| sessions
    knowledge_bases -->|kb_id| sessions
    sessions -->|session_id| messages
    messages -->|message_id| citations
    chunks -->|chunk_id| citations
    users -->|owner_id| memories
    knowledge_bases -->|kb_id| snapshots
    users -->|owner_id| snapshots
    snapshots -->|parent_id| snapshots
    users -->|actor_id| audit_logs
    chunks -. external content .-> chunks_fts
    settings -->|schema/index version| knowledge_bases
```

表的职责如下：

| # | 表 | 存储边界 |
|---:|---|---|
| 1 | `users` | 本地账号、PBKDF2 摘要、角色、停用状态 |
| 2 | `knowledge_bases` | owner 级知识库元数据 |
| 3 | `documents` | 不可变文档修订；同一 logical_id 仅一个 active |
| 4 | `tables` | 表格 Markdown、摘要、页码 |
| 5 | `chunks` | 父子块正文、定位区间和标题路径 |
| 6 | `vectors` | chunk 一对一向量及桶号 |
| 7 | `ivf_buckets` | 知识库各索引版本的质心 |
| 8 | `chunks_fts` | 以 chunks 为外部内容的全文倒排 |
| 9 | `sessions` | owner 与知识库作用域内的会话 |
| 10 | `messages` | 消息、耗时、token 和拒答状态 |
| 11 | `citations` | 助手消息到 chunk 的引用及置信度 |
| 12 | `memories` | 用户长期事实和偏好 |
| 13 | `snapshots` | 活动修订清单、父快照、索引版本 |
| 14 | `audit_logs` | 鉴权、管理、回滚等安全审计 |
| 15 | `settings` | schema 与各知识库索引版本 |

## 快照与备份边界

快照不是数据库备份。快照只记录某知识库的 `(logical_id, revision, content_hash)` 清单和 IVF index version。文档修订、块和向量保持不可变，回滚只切换 `documents.active`，因此数据量与文档大小无关。回滚事务内依次完成清单验证、活动修订切换、索引版本切换、FTS 完整性检查和审计写入；任一步异常都会整体回滚。

ZIP 备份面向灾难恢复。首次备份写全部文件，后续备份先比较 mtime_ns + size，变化后再计算 SHA256；只有内容哈希变化的文件进入增量 ZIP。恢复按 base 链顺序应用变更和删除，并逐文件复核 SHA256。

## 权限粒度

- `@require_role("admin")`：用于停用账号、全局审计、跨 owner 管理。
- `@scope_to_owner("owner_id")`：用于用户、知识库、会话、记忆等数据访问。普通用户显式传其他 owner 时立即拒绝；未传时强制注入当前用户；返回对象 owner 缺失或不匹配同样拒绝。
- 管理员可显式指定 owner，不使用隐式全库返回。
- 装饰器使用 `ContextVar` 保存当前 principal，线程与异步上下文之间不会共享可变全局账号。

## 网络协议

请求与响应均为 `4-byte unsigned big-endian length + JSON UTF-8 payload`。单帧最大 8 MiB。

请求字段：`v`、`id`、`type=request`、`token`、`payload`。响应回显 `id`，成功时为 `ok=true,result`，失败时为 `ok=false,error.code,error.message`。当前版本 `v=1`。远程适配器每次请求使用独立 TCP 连接；服务端支持多客户端线程并发并设置读超时。

## 验收命令

从仓库父目录执行：

```powershell
python -m unittest zhiyuan_rag.tests.test_member_d zhiyuan_rag.tests.test_network -v
python -m zhiyuan_rag.demos.download_demo URL OUTPUT --sha256 EXPECTED_SHA256
python -m zhiyuan_rag.demos.lan_remote_demo server --workspace remote.sqlite3
python -m zhiyuan_rag.demos.lan_remote_demo client --question "报名截止日期是哪天？"
```

自动化用例覆盖：15 表与迁移、WAL、FTS 三触发器和 rebuild、水平/角色越权、脱敏、快照回滚故障注入、增量 ZIP、真实本地 HTTP Range 续传、SHA256、Socket 中文 JSON 与令牌拒绝。
