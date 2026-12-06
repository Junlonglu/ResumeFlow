# 标识体系与数据隔离约定

> 说明本仓库的实体 ID 关系、跨服务关联键（特别是 `turn_id` 与 `trace_id`）、唯一键防重契约，以及用户级数据隔离的实现边界。
> 架构全貌见 [`../PROJECT-OVERVIEW.md`](../PROJECT-OVERVIEW.md)；简历 JSON 字段契约见 [`./resume-schema.md`](./resume-schema.md)；Agent 轨迹格式见 [`../ai/ai-trajectory.md`](../ai/ai-trajectory.md)。

## 1. 隔离模型定位

ResumeFlow 目前是面向个人用户的 **单用户级逻辑隔离**，不是 B2B 企业/组织级多租户：

- 代码与库表中没有 `tenant_id` / `org_id`，也没有分库分表；所有用户共享同一套 MySQL 实例、Redis 与对象存储桶。
- 每个用户即一个独立边界，全部通过业务字段 `user_id` 做行级隔离。
- MySQL 表约定**不建物理外键**，且不依赖数据库层 RLS，归属校验与关联完整性统一由后端代码在各入口边界显式保证。

---

## 2. AI 对话链路中的 ID 层级与关系

一次完整对话涉及的 ID 按从属粒度从大到小如下：

```text
user_id（用户，users.id）
 └── resume_id（单份简历，resumes.id）
      └── session_id（该简历下的一个对话窗口，ai_chat_sessions.id）
           ├── message_id = 1001（用户发出的消息，role="user"） ◄── 本回合的 turn_id
           │    ├── 第 1 次生成：
           │    │    ├── trace_id = "uuid-T1"（ai-service 本次执行的唯一轨迹 ID）
           │    │    │    └── call_id（本次轨迹内单次工具调用的临时 ID）
           │    │    └── message_id = 1002（AI 第 1 次回复，turn_id=1001, trace_id=T1）
           │    │
           │    └── 点击「重新生成」后（1002 被删除，1001 保留并复用）：
           │         ├── trace_id = "uuid-T2"（新生成的唯一轨迹 ID）
           │         └── message_id = 1005（AI 新回复，turn_id=1001, trace_id=T2）
           │
           └── message_id = 1006（用户的下一条消息）...
```

### 2.1 各 ID 的来源与职责

| ID | 生成位置 / 对应列 | 作用域 | 核心作用 |
| --- | --- | --- | --- |
| `user_id` | FastAPI / `users.id` | 全局 | 唯一租户边界；所有查询、写操作、计费、轨迹与限频均以此隔离 |
| `resume_id` | FastAPI / `resumes.id` | 用户内 | 标识当前编辑的简历主体 |
| `session_id` | FastAPI / `ai_chat_sessions.id` | 简历内 | 区分同一份简历下的多条独立对话窗口 |
| `message_id` | FastAPI / `ai_chat_messages.id` | 对话流 | 标识单条气泡（用户消息与助手回复各占一行）；前端触发点赞/点踩、应用/放弃、重新生成时传入 |
| `turn_id` | FastAPI / 等于触发本轮的用户消息 `id` | 单次用户提问回合 | 串联用户消息、`ai_tasks` 计费防重、`ai_agent_traces` 轨迹以及助手回复的业务回合键 |
| `trace_id` | `ai-service`（`createTurnTrace` 生成 UUID v4） / `ai_agent_traces.trace_id` | 单次 AI 执行 | 唯一标识 `ai-service` 的一次完整执行过程，用于轨迹幂等落库与精准挂接 `feedback` 事件 |
| `call_id` | `ai-service` 运行时（`toolCallId`） | 单条轨迹内 | 将轨迹内的 `tool_call` 与 `tool_result` 事件一一配对 |
| `turn_slot` | FastAPI / `ai_tasks.turn_slot`（从 0 起） | 单回合计费内 | 区分同一回合因路由组切换产生的多个模型计费条目（单模型回合恒为 0） |
| `request_id` | HTTP 头 `X-Request-ID` / 写请求幂等字段 | 单次 HTTP 请求 | 用于串联 FastAPI 与 `ai-service` 日志排障；部分写接口另作客户端防重幂等键 |

### 2.2 为什么同时需要 `turn_id` 和 `trace_id`

1. **为什么早期关联键是 `turn_id`（用户消息 ID），而不是助手回复的 `message_id`**：
   - FastAPI 发起流式请求时，用户消息已落库并拿到主键 `id`，但助手回复尚未生成，此时还不存在 `assistant` 行的 `id`。因此 `turn_id` 是 FastAPI 与 `ai-service` 从回合一开始就共同持有的稳定键（参见 `backend/app/services/ai_chat_service.py` 的 `_stream_ai_service_reply`）。
2. **为什么仍需在 `ai_chat_messages` 上额外落库 `trace_id`**：
   - 正常发送时，`1 个 turn_id` 对应 `1 次执行（1 个 trace_id）` 和 `1 条助手回复`。
   - 一旦触发「重新生成」（`_regenerate_turn`），后端复用原用户消息（**`turn_id` 不变**）、删除旧助手回复，再重新调用 `ai-service` 产出新的 **`trace_id`**。此时 `ai_agent_traces` 中同一 `turn_id` 下会存在多条轨迹（被替换的旧轨迹 `T1` 与新轨迹 `T2`）。
   - 只有将 `trace_id` 持久化到对应助手回复行上，后续的决策（`apply`/`reject`）与显式点赞/点踩才能精确回写到对应那一次执行，而不会串写到同 `turn_id` 的其他尝试。

---

## 3. 唯一标识与防重契约

系统按用途分为四类唯一标识策略：

| 层次 | 标识方案 | 代表表 / 符号 | 保障目标 |
| --- | --- | --- | --- |
| **业务表主键** | 单库 `BIGINT` 自增主键 `id`（SQLite 单测通过 `BIGINT_PK` 映射为 `INTEGER` 自增） | `users`、`resumes`、`ai_chat_sessions`、`ai_chat_messages`、`ai_tasks`、`ai_agent_traces` 等 | 表内记录全局递增唯一 |
| **跨服务执行主键** | UUID v4 + 数据库 `UNIQUE` 约束 | `ai_agent_traces.trace_id`（`record_agent_trace`） | `ai-service` 上报重试幂等覆盖；覆盖前校验 `user_id` 一致性防跨用户篡改 |
| **业务防重复合唯一键** | 业务维度 `UniqueConstraint` | `ai_tasks(turn_id, turn_slot)`（`uq_ai_tasks_turn_slot`）<br>`resumes(user_id, request_id)`（`uq_resumes_user_request`）<br>`user_feedbacks(user_id, request_id)`（`uq_user_feedbacks_user_request`）<br>`user_skills(user_id, slug)`（`uq_user_skills_user_slug`）<br>`flow_point_redeems(code_id, user_id)`（`uq_flow_point_redeem_user`）<br>`announcement_reads(announcement_id, user_id)`（`uq_announcement_read`） | 防止网络重试重复扣点、弱网连点重复建简历/提交工单、同用户内技能名冲突或重复兑换/已读 |
| **简历 JSON 内部条目 ID** | 模块前缀 + 序号（如 `work_1`、`project_2`） | `backend/app/services/ai_chat/changes.py` 的 `_section_item_id` / `_merge_list_section` | 仅在**单份简历的单个列表模块内**唯一，用于 AI 局部增量合并与删除定位 |

---

## 4. 四条数据隔离边界

### 4.1 浏览器 → FastAPI（用户态鉴权）

- 入口位于 `backend/app/core/security.py` 的 `get_current_user`（普通用户）、`get_current_admin`（管理员）与 `user_from_token`（`<img>` 等无法带 `Authorization` 头的场景）。
- JWT 载荷携带 `sub`（`user_id`）与 `tv`（`users.token_version`）；用户改密或重置密码时自增 `token_version`，所有历史 token 立即失效，无需 Redis 黑名单。
- 业务路由与 service 层**严禁信任请求参数里的 `user_id`**，所有读写必须绑定 `current_user.id`：例如简历访问统一经 `get_resume(db, current_user.id, resume_id)`，消息操作（决策、重新生成、反馈）同时校验 `message.user_id == user.id` 与 `message.resume_id == resume.id`，轨迹追写（`append_trace_feedback`）必带 `AiAgentTrace.user_id == user_id`。

### 4.2 FastAPI ↔ `ai-service`（服务间双证与作用域守卫）

仅靠静态服务密钥只能证明调用方是 `ai-service`，无法约束它“只能替当前用户办这一轮事”。因此内部回调采用**双证校验**（`backend/app/api/ai/service_auth.py` 与 `backend/app/core/service_ticket.py`）：

1. **服务令牌**：请求头 `X-AI-Service-Token` 通过 `require_ai_service_token` 做常量时间比对，缺失或错误返回 `401`。
2. **短期回合票据**：FastAPI 发起回合前调用 `issue_ticket` 签发短期 HMAC-SHA256 票据（密钥由 `JWT_SECRET_KEY` 派生），格式为：
   ```text
   v1.<user_id>.<resume_id>.<turn_id>.<exp>.<hmac-sha256>
   ```
   `ai-service` 在调用工具回调、用量结算与轨迹上报时通过请求头 `X-Turn-Ticket` 原样带回。
3. **作用域核对**：`require_turn_ticket` 与 `guard_turn_scope` 校验请求体/查询串声称的 `user_id`、`resume_id`、`turn_id` 必须与票据完全一致（且防 query 与 JSON body 参数走私），不匹配一律返回 `403`。

### 4.3 文件与对象存储隔离

- 私有上传文件（如对话图片附件）在访问与转发给 `ai-service` 前，统一经 `backend/app/services/storage/storage_service.py` 的 `owned_object_names`、`is_allowed_object_name`、`is_private_object_name` 做路径校验与归属过滤，防止猜对象名或路径穿越读取他人文件。

### 4.4 Redis 限频与缓存隔离

- 限频通过 `backend/app/core/throttle.py` 的 `enforce_rate_limit` 执行，key 按固定业务前缀 + `user_id`（或 IP）划分并设置 TTL，避免用户之间互相影响配额。

---

## 5. 开发纪律与演进边界

- **新增表或接口必带 `user_id` 条件**：由于没有租户中间件或数据库 RLS，任何面向用户资源的查询、更新、删除都必须在 SQL 条件中显式限定 `user_id`，并在单测覆盖未登录（`401`）与跨用户访问（`403`/`404`）路径。
- **有 `trace_id` 时不误用 `turn_id` 跨轨迹兜底**：重新生成会让同一个 `turn_id` 对应多条轨迹；关联已有 `trace_id` 的助手消息时应以 `trace_id` 为唯一键，仅对历史无 `trace_id` 数据才考虑按 `turn_id` 兜底。
- **隐私分离**：`ai_agent_traces` 为 L1 无 PII 分析资产，删除简历或注销用户后仍可留存，故不建物理外键、也不在轨迹中存入简历正文或自由文本原因。
- **未来若演进为 B2B 团队/组织版**：单 `user_id` 隔离不再覆盖“同组织多成员共享简历/额度”的需求，届时需新增 `workspace_id` / `tenant_id` 与成员角色关系表，并将资源归属校验从 `user_id` 升级为 `(workspace_id, role)` 授权判定。
