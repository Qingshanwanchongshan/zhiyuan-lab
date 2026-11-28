# 成员 D 有效交互记录（12 次）

本记录把需求讨论转为可复核的工程决策，便于结项报告说明“为什么这样划分”，不是虚构聊天逐字稿。

| 次数 | 交互焦点 | 关键问题 | 决策与产出 |
|---:|---|---|---|
| 1 | 15 表边界 | FTS5 虚拟表是否计入 15 表，压测结果是否入库 | 14 张普通业务表 + `chunks_fts`；压测继续使用 JSONL，不污染业务库 |
| 2 | 用户与 owner | 角色权限能否替代行级隔离 | 角色只控制动作，owner 控制数据范围；两者使用不同装饰器 |
| 3 | 文档版本 | 更新文档是原地覆盖还是新增版本 | 文档修订不可变；`logical_id + revision` 唯一，partial unique index 保证只有一个 active |
| 4 | FTS 外部内容 | FTS 自存正文还是引用 chunks | 使用 external content，`rowid=chunks.id`，正文只在 `chunks` 保存一份 |
| 5 | FTS 同步 | 仅靠业务代码同步是否可靠 | INSERT/DELETE/UPDATE 三触发器为主，`rebuild` 与 integrity-check 为恢复兜底 |
| 6 | 快照边界 | 快照是否复制原文、块和向量 | 仅保存活动修订清单与 index version；数据对象不可变，回滚只切引用 |
| 7 | 回滚一致性 | FTS、索引版本、审计能否出现半回滚 | 全部置于同一 `BEGIN IMMEDIATE` 事务，故障注入用例验证整体回滚 |
| 8 | 备份增量 | mtime 快但不可靠，哈希准确但昂贵 | mtime_ns + size 未变时复用旧哈希，变化时计算 SHA256；ZIP 只写内容变化文件 |
| 9 | 装饰器粒度 | 普通用户不传 owner 时如何处理 | 自动注入当前 user id；显式请求其他 owner 立即拒绝；返回对象再次校验 owner |
| 10 | 脱敏白名单 | 正则脱敏如何避免误伤公开测试地址 | 先把白名单命中替换为不可碰占位符，脱敏后恢复；默认覆盖口令、token、手机、身份证、邮箱 |
| 11 | 断点续传 | 服务端忽略 Range 或资源改变怎么办 | Range + If-Range；只有 206 且起点一致才追加，否则清空重下；结束后流式 SHA256 和原子改名 |
| 12 | Socket 帧 | TCP 粘包、半包、越权和超大报文如何处理 | 4 字节大端长度前缀、精确读取、8 MiB 上限、UTF-8 JSON、request id、v1、共享令牌和结构化错误帧 |

对应产物：

- ER 与存储边界：`docs/member_d_acceptance.md`
- 数据库、FTS、迁移：`infra/db.py`、`infra/fts_store.py`
- 快照和备份：`infra/snapshot.py`、`infra/backup.py`
- 账号、权限、脱敏：`infra/security.py`、`services/auth_service.py`
- 下载与远程节点：`infra/downloader.py`、`services/remote_node.py`
- 越权和回滚用例：`tests/test_member_d.py`
- 网络验收用例：`tests/test_network.py`
- 联机演示：`demos/download_demo.py`、`demos/lan_remote_demo.py`
