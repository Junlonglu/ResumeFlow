# AI 对话改简历（pending-change）链路详解

> 补充 [`ai-call-flows.md`](./ai-call-flows.md) 的深入篇：对话链路中前后端与 ai-service 的数据流、校验与落库时机。
>
> **本文不写行号**：定位一律用符号名（函数 / 类 / 端点）加文件名，代码移动后仍然有效。旧版标过 30 余处行号，2026-12 核对时几乎全部漂移。

## 1. 全链路时序

```
前端 ResumeEditor (sendChatMessage)
  │  fetch + ReadableStream 读 SSE（ai.ts postAiStream）
  ▼
backend /api/ai/resume-chat/{id}/messages/stream (ai.py resume_chat_send_stream)
  │  ① 会话/用户消息落库（先落库，AI 挂了消息也不丢）
  │  ② build_ai_service_context 拼上下文 → ③ 余额预检
  ▼
ai-service POST /v1/chat (server.ts)
  │  runChat (agent.ts)：选模型 → pi-agent 流式推理
  │
  │  ┌─ 工具回调（模型要改简历时）────────────────┐
  │  │ update_resume（tools/resume.ts）           │ ──POST──▶ backend /service/tool/
  │  │   changes[] + from_library[]               │ ◀──响应── 校验结果（不落库）
  │  │ 校验后 payload 存入 state.pendingChange    │
  │  └───────────────────────────────────────────┘
  ▼
result 事件（回合终点，agent.ts sendResult）
  │  result 里携带 toolState.pendingChange（确定性 echo）
  ▼
backend 收到 result（ai_chat_service.py _stream_ai_service_reply）
  │  ④ 助手消息 + optimized_resume_data 落库（pending 状态）
  │  改写 result 事件：pending_change → DB 行（带 message_id）
  ▼
前端渲染确认卡片 → 用户点确认/拒绝
  │  POST /resume-chat/{id}/messages/{message_id}/decision (ai.py resume_chat_decision)
  ▼
backend resolve_chat_change（ai_chat_service.py）
  │  ⑤ 纯本地操作：抢占 pending → 存 ResumeVersion 备份 → 条件写入 resumes 表
  │  （确认请求只带 expect_revision，不带简历正文，也不再经过 ai-service）
```

## 2. /v1/chat payload 字段分流

核心区分：**给模型看的** vs **给程序用的**。

| 字段 | AgentInput 键 | 消费点 | 模型可见 |
|---|---|---|---|
| `message` | `message` | `session.prompt()`（agent.ts） | ✅ 用户消息 |
| `context` | —（在 server.ts 折叠成提示词） | 渲染进 systemPrompt 后即丢弃 | ✅（经转写） |
| `system_prompt` | `systemPrompt` | systemPromptOverride（agent.ts） | ✅ |
| `images` | `images` | 多模态内容块（agent.ts） | ✅（非文本通道） |
| `model` | `modelRef` | `resolveRealModel` 选模型，推理前用掉 | ❌ |
| `user_id`/`resume_id` | `userId`/`resumeId` | 工具 deps，回调 backend 时带回 | ❌ |

`context` 生命周期在 server.ts 就结束：`buildContextPrompt` 把它渲染成系统提示词
（简历全文 JSON + 字段清单一行的模块表 + history + pending 摘要）。**简历正文进 prompt**，
因此模型改简历前不需要再读一遍；`get_resume_context` 已从工具白名单移除。

## 3. SSE 流与 emit

- SSE = `Content-Type: text/event-stream; charset=utf-8`，普通 HTTP POST + Bearer 鉴权响应，每条事件以 `event: <type>\ndata: <json>\n\n` 输出（含定时 `: keepalive\n\n` 心跳）
- 事件类型：`start / delta / phase / thinking / tool / result / error`
- `emit`（agent.ts）是注入的输出回调：`(event) => sendEvent(res, event)`（server.ts，
  即写 `event: ...\ndata: ...\n\n`）
- 设计动机：runChat 与 HTTP 解耦（可测、可复用于 /v1/chat 与 /v1/task）

```
pi-agent 事件 → session.subscribe 回调 ──▶ emit ──▶ sendEvent ──▶ SSE 帧
                                                    │
backend 逐帧解析（ai_service_client.py ai_service_chat_events）── 逐帧转发 SSE ──▶ 前端
```

## 4. 数据库写入时刻（backend 独占，ai-service 全程无库）

| # | 时刻 | 写什么 |
|---|---|---|
| ① | 调 ai-service 之前 | `ai_chat_sessions` + `ai_chat_messages`（用户消息） |
| ② | 流式过程中 | **不写**（delta 只累积在内存） |
| ③ | result 事件到达 | `ai_chat_messages`（助手消息 + optimized_resume_data，action_status=pending） |
| ④ | 工具回调期间 | **只读不写**（校验即返回，落库统一推迟到 result） |
| ⑤ | 用户确认/拒绝 | apply：`resumes` 表 + `ResumeVersion` 备份 + 消息状态 applied（同一事务） |
| ⑥ | 异步计费 | `/ai/service/usage`（`api/ai/service_callbacks.py`）→ `ai_tasks` + `flow_point_transactions` |

## 5. toolState 确定性 echo（防模型篡改）

```
模型提议 ──▶ 工具 POST backend 校验 ──▶ 校验后 payload 作为 HTTP 响应发回
                                              │
              toolState.pendingChange ◀──────┘（只有工具函数能写它）
                                              │
result 事件 ────────────── data.pending_change = toolState.pendingChange
```

- 发回 ai-service 的响应 = agent 循环必需的 tool result（推理依赖）
- result 事件带回 = 数据"跟着流走"，零关联成本，backend 无需维护回合状态表
- 关键保证：落库的 JSON 与校验通过的那份**逐字节相同**，模型无法二次加工
  （模型输出只能变成 text 展示内容，没有写 toolState 的通道）

## 6. 简历正文为什么直接进 prompt

早期版本只给模型简历**元信息**（姓名、方向、模块名列表），要看内容必须回调
`get_resume_context`。代价是每轮多一次工具往返、多一份 JSON 输入，模型还常忘记先读。

现在 `build_ai_service_context()` 直接下发 `resume.data`（全文）与 `resume_fields`
（一行一模块的字段清单），于是：

- 省掉一次工具往返，也省掉「模型读了旧快照再改」的时序问题；
- 字段名仍然只有 Python 一份（`schema_compact()` 从 `SECTIONS` 生成），模型不自造字段；
- 代价是每轮多带一份简历 JSON——比起原始的整份 `schema_prompt()`（约 1500 tokens）仍然更省。

## 7. 跨轮暂存叠加与三方 Rebase 流程

在实际改简历时，用户常常连续多轮让 AI 分别改不同模块而不急着每轮都点「应用」，期间还会在左侧表单里顺手修改某些字段。若新回合直接从数据库里的原简历起算，上一轮未应用的改动就会丢失；若直接拿旧快照覆盖写回，用户期间的手改又会被静默冲掉。为此，pending-change 链路引入了**跨轮暂存叠加**与**三方 Rebase**两套协同机制。

下面用一个统一的例子串起各种常见场景，说明系统各自怎么处理。

> **示例初始简历（`revision = 1`）**：
> `basics.location = "广州"`、`summary.content = "3年后端开发"`、`work_1.position = "后端工程师"`。

1. **跨轮连续改不同模块（默认叠加，不丢前轮）**
   - **发生的事**：第 1 轮你说「把城市改成深圳」，没点「应用」，生成待确认消息 M1（`action_status = pending`，记录 `base_revision = 1` 与 `base_resume_data = rev1 快照`）。第 2 轮你接着说「顺便把个人简介改成 5 年高并发后端」。
   - **怎么解决**：下发给模型的 `# 当前简历` 仍传真实简历以保持前缀缓存命中，同时在 `# 待确认的修改` 附上 `extract_pending_draft_diff()` 抽出的局部差异（`{"basics": {"location": "深圳"}}`）。第 2 轮调用 `update_resume` 时，后端先通过 `effective_pending_snapshot()` 取出 M1 的有效暂存作为起算底稿，再叠入新简介，落库同时包含「深圳 + 新简介」的 M2（`pending`），并把 M1 标为 `superseded`（同一会话只保留一条激活待确认卡）。最后点一次「应用」，两轮改动一并生效。

2. **期间手改了其他字段，甚至还没自动保存就点「应用」（三方 Rebase 保手改）**
   - **发生的事**：M1（基于 `rev1`）把 `summary` 改成了「5 年高并发后端」，`location` 保持原样 `"广州"`。你在点「应用」前，顺手把左侧表单里的 `location` 改成了 `"北京"`，甚至在自动保存防抖还没触发时就立刻点了 M1 的「应用」。
   - **怎么解决**：
     - 前端 `useResumeChatStream.decide()` 在点击「应用」前先执行 `beforeRequest()`，把防抖中的 `"北京"` 立刻刷盘落库（简历升至 `revision = 2`），再不传 `merged_resume_data`、携带 `expect_revision = 2` 调后端 `resolve_chat_change`。
     - 后端看到 `M1.base_revision (1) != resume.revision (2)`，调用 `rebase_pending_snapshot(base=rev1, pending=M1, current=rev2)` 逐字段比对：`summary` 只有 AI 改了 → **采纳 AI**；`basics.location` 只有用户改了 → **保留手改 `"北京"`**（不会用 M1 里的旧 `"广州"` 覆盖回去）。
     - 合并结果再经 `_normalize_keeping_section_titles()` 做一次 Schema 规范化（补齐自定义模块 `id`、注册进 `layout.section_order`、清洗字段类型）后写入数据库。

3. **用户和 AI 改了同一个字段（部分冲突 & 全部撞车归零）**
   - **部分冲突**：M1（基于 `rev1`）同时改了 `location = "深圳"` 和 `work_1.position = "高级后端"`；期间用户把 `location` 手改成 `"杭州"`（`rev2`）。
     - **怎么解决**：三方 Rebase 按**用户手改胜出**裁决——`location` 双方都相对 `rev1` 改过，保留用户的 `"杭州"`；`work_1.position` 未冲突，保留 AI 的 `"高级后端"`。列表读取（`list_chat_messages`）与点击「应用」复用同一套计算，看到即写入。
   - **全部撞车归零**：M1 只改了 `location = "深圳"`，用户手改成 `"杭州"` 后未刷新页面直接点「应用」。
     - **怎么解决**：Rebase 结果与当前简历完全一致（`effective == current`），`effective_pending_snapshot()` 返回 `(None, [])`。后端跳过写库（避免生成空版本），纯简历提案直接标 `rejected` 并返回 `resume_data = None`；前端识别 `action_status === "rejected"` 后提示「AI 修改与你刚手改的内容重叠，已保留你的修改」，不误报「已保存到信息库」。

4. **流式回复中途或同轮两次工具调用之间发生手改（同源基线防 TOCTOU）**
   - **发生的事**：你发消息让 AI 同时改工作经历和简介。AI 第 1 次调 `update_resume` 改 `work_1` 时库里是 `rev1`（`location = "广州"`）；趁模型继续思考或准备第 2 次调 `update_resume` 改 `summary` 的几秒间隙，你把 `location` 改成 `"北京"` 保存了（`rev2`）。
   - **怎么解决**：
     - 每次 `service_update_resume` 都把起算时刻的 `(base_revision, base_resume_data)` 成对返回，经 `result` 事件传回 `_save_assistant_message` 原子落库，绝不会把 `rev1` 的版本号错配成流结束时的 `rev2` 内容。
     - 同轮第 2 次调用会带上第 1 次的 `(origin_revision=1, origin_resume_data=rev1)`；后端发现库里已升至 `rev2`，先对第 1 次暂存执行 `rebase_pending_snapshot(rev1, draft1, rev2)` 保住 `"北京"`，再叠加第 2 次改动并返回最新的 `(base_revision=2, base_resume_data=rev2)`。

5. **明确放弃前轮暂存，或把暂存改回原样（`reset_pending` 与 `reverted`）**
   - **放弃前轮**：第 1 轮改了 `location = "深圳"`，第 2 轮你说「前面城市别改了，只帮我改个人简介」。模型传 `reset_pending: true`，后端跳过 M1 直接从真实简历起算，产出只改简介的 M2，M1 标 `superseded`。
   - **改回原样（净变化归零）**：第 1 轮改了 `location = "深圳"`，第 2 轮你说「城市还是改回广州吧」。叠加后 `merged == real_resume_data`，后端不报「没有实际内容变化」的错，而是返回 `reverted = true`：
     - 若 M1 没有待保存的信息库条目：`_save_assistant_message(reverted=True)` 把 M1 标 `rejected` 并清空基线，本轮不挂空卡片；
     - 同时 `ai-service` 把本轮状态 `state.resetPending` 置为 `true`（sticky）——即使模型在同一轮紧接着又调一次 `update_resume` 改 `summary`，也会自动传 `reset_pending: true`，防止后端再去库里把刚撤销的 `"深圳"` 捞出来复活。

6. **同时存在「改简历」与「存信息库」（双通道互不误伤）**
   - **发生的事**：第 1 轮 M1 既把 `location` 改成 `"深圳"`，又提取了一条「蓝桥杯国奖」挂在 `pending_info_fragments`。
   - **怎么解决**：
     - 第 2 轮如果只改 `summary`，`_save_assistant_message` 通过 `merge_pending_info_fragments()` 自动把「蓝桥杯国奖」去重继承到 M2；
     - 第 2 轮如果把 `location` 改回 `"广州"` 触发 `reverted = true`，只撤销简历改动：M1 标 `superseded`，M2 继承「蓝桥杯国奖」并继续保持 `pending`（卡片退化为仅显示「保存到信息库」），不会连带销毁未入库素材；
     - 反之，若第 2 轮只调 `save_library` 新增一条素材，也会自动继承 M1 仍有效的简历暂存。

7. **刷新页面后对第 2 轮点「重新生成」（`superseded` 自动恢复为 `pending`）**
   - **发生的事**：接情况 1（M1 改城市被 M2 取代为 `superseded`）。你刷新页面后看到 M1 灰色显示「已被更新的修改方案取代」；此时你对第 2 轮用户消息点「重新生成」，改成一句纯提问「为什么这么改？」。
   - **怎么解决**：`_regenerate_turn` 删除 M2 时发现删掉了 `pending`，向前找到紧邻的 `superseded` 消息 M1（`superseded` 状态刻意保留 `base_resume_data` 就是为此准备），将其恢复为 `pending`，并在流式结束的 `result` 事件中把 M1 最新状态放进 `resolved_message` 推回前端。前端 `settleTurn()` 原地更新该气泡，**不用刷新页面**，M1 的「应用」按钮立刻重新亮起。

### 7.1 `update_resume` 叠加、同轮二次调用与落库闭环

```mermaid
flowchart TD
    Start["模型调用 update_resume"] --> ResetQ{"reset_pending == true?"}
    ResetQ -- "是（含同轮撤销后 sticky）" --> BaseReal["底稿 = 当前真实简历 real_resume_data"]
    ResetQ -- "否" --> InTurnQ{"同轮已有暂存快照 base_resume_data?"}

    InTurnQ -- "是（同轮二次调用）" --> InTurnRev{"origin_revision != resume.revision?"}
    InTurnRev -- "是（调用间用户手改过）" --> RebaseInTurn["先 rebase(origin, base, real) 再叠加"]
    InTurnRev -- "否" --> UseInTurn["直接沿用本轮前次暂存快照"]

    InTurnQ -- "否（跨轮首次调用）" --> LoadPrev["查本会话最新 pending"]
    LoadPrev --> EffCheck["effective_pending_snapshot"]
    EffCheck --> HasEff{"存在有效暂存?"}
    HasEff -- "是" --> UseCross["底稿 = effective_pending"]
    HasEff -- "否（无暂存或全撞车归零）" --> BaseReal

    BaseReal --> Merge["from_library 导入 + validate_propose_change 按 id 合并"]
    RebaseInTurn --> Merge
    UseInTurn --> Merge
    UseCross --> Merge

    Merge --> NoOpQ{"合并后 == 起算底稿且无导入?"}
    NoOpQ -- "是" --> ErrNoOp["返回 ok=false（无实际内容变化）"]
    NoOpQ -- "否" --> RevertQ{"合并后 == 真实简历 real_resume_data?"}

    RevertQ -- "是（例：广州→深圳→改回广州）" --> RetRevert["返回 reverted=true；ai-service 置位 resetPending=true"]
    RevertQ -- "否" --> RetOk["相对真实简历算全量累计 suggestions；同源带回 base_revision + base_resume_data"]

    RetRevert --> SaveRevert["_save_assistant_message(reverted=True)"]
    SaveRevert --> RevFragQ{"前轮或本轮有未保存 pending_info_fragments?"}
    RevFragQ -- "是" --> KeepFrag["继承去重 fragments；旧 pending 标 superseded；仅落信息库待确认卡"]
    RevFragQ -- "否" --> RejectOld["旧 pending 标 rejected 并清空基线；本轮 action_status=none"]

    RetOk --> SaveOk["_save_assistant_message 落库新 pending"]
    SaveOk --> Inherit["未 reset 时：跨通道继承旧 pending_info_fragments（若仅存信息库也继承有效简历暂存）"]
    Inherit --> PersistNew["同源落库 base_revision + base_resume_data；旧 pending 标 superseded（保留基线供重生成恢复）"]
```

### 7.2 三方 Rebase 规则（`rebase_pending_snapshot`）

```mermaid
flowchart TD
    Entry["effective_pending_snapshot(pending, resume)"] --> FastQ{"base_revision == resume.revision?"}
    FastQ -- "是（期间无手改）" --> FastRet["快速路径：直接返回 pending.optimized_resume_data"]
    FastQ -- "否（期间用户手改过）" --> HasBase{"存在 base_resume_data?"}
    HasBase -- "否" --> Fallback["兼容无 base_revision 桩返回原快照，否则归零 None"]
    HasBase -- "是" --> ThreeWay["rebase_pending_snapshot(base, pending, current)"]

    ThreeWay --> DictRule["对象模块 basics / summary / layout：逐字段对比，冲突时用户手改胜出；layout.section_titles 与 field_labels 支持二级嵌套合并"]
    ThreeWay --> ListRule["列表模块 education / skills / work / projects / awards：按条目 id 合并；AI 删除仅在用户未改时生效；AI 新增若撞 id 自动顺延新 id"]
    ThreeWay --> CustomRule["custom_sections：外层按模块 id 合并，内层 items 递归执行条目级三方合并"]

    DictRule --> ZeroQ{"合并结果 == current?"}
    ListRule --> ZeroQ
    CustomRule --> ZeroQ
    ZeroQ -- "是（全部改动与手改撞车）" --> ZeroRet["返回 (None, [])：不注入待确认上下文；列表隐藏空变更"]
    ZeroQ -- "否" --> DiffRet["返回 (effective, _actual_change_suggestions)"]
```

### 7.3 backend 校验流水线（`service_update_resume` 关卡速览）

```
提案 {updates[], from_library[], reset_pending?, base_resume_data?, origin_revision?, origin_resume_data?}
  │
  ▼
┌─ 关卡 0：基线选择与三方 Rebase ────────────────────────┐
│ · reset_pending=true → 真实简历                        │
│ · 同轮二次调用且 origin_revision ≠ cur_rev → 先 rebase │
│ · 跨轮未重置 → effective_pending_snapshot              │
└──────────────────┬────────────────────────────────────┘
                   ▼
┌─ 关卡 1：结构与字段白名单 ─────────────────────────────┐
│ section ∈ 9 个已知模块；列表条目字段在白名单内；非空    │
└──────────────────┬────────────────────────────────────┘
                   ▼
┌─ 关卡 2：白名单式合并（merge_section_update）─────────┐
│ dict 模块：字段级合并，未提及字段保留                  │
│ list 模块：按条目 id 合并（_merge_list_section）      │
│   · id 匹配 → 原地修补，位置不动                      │
│   · 未提及 → 原样保留                                │
│   · removed_ids → 删除                              │
│   · 陌生/缺失 id → 强制当新条目追加（防重排/重编号）    │
└──────────────────┬────────────────────────────────────┘
                   ▼
┌─ 关卡 3：空变化与还原检测 ─────────────────────────────┐
│ merged == base_data 且无导入 → 拒"没有实际内容变化"    │
│ merged == real_resume → 返回 reverted=true 撤销旧暂存 │
└──────────────────┬────────────────────────────────────┘
                   ▼
       关卡 4：_actual_change_suggestions
       相对真实简历生成累计 diff 摘要（不信模型自述）
       → 同源返回完整合并简历 + suggestions + base_revision + base_resume_data（不落库）
```

设计思想：backend **不接受模型给的整份简历，只接受改动声明**，在白名单框架内自己算结果；上下文注入 `# 待确认的修改` 时只带 `extract_pending_draft_diff` 抽出的局部 `draft_diff`（受 `MAX_PENDING_DRAFT_DIFF_CHARS` 6000 字符上限保护，超长退回纯摘要），`# 当前简历` 仍传真实简历以保持前缀缓存命中。

## 8. 确认（decision）、列表读取与重新生成闭环

```mermaid
flowchart TD
    subgraph Read["列表读取 list_chat_messages"]
        L1["读会话消息并传入当前 resume"] --> L2{"pending 且 base_revision != resume.revision?"}
        L2 -- "否" --> L3["原样返回"]
        L2 -- "是" --> L4["effective_pending_snapshot 动态 rebase"]
        L4 --> L5{"effective 是否归零?"}
        L5 -- "否" --> L6["返回 rebase 后的 optimized_resume_data 与 suggestions"]
        L5 -- "是" --> L7["视图置 optimized_resume_data=None；保留 pending_info_fragments 标题"]
    end

    subgraph Apply["用户点应用或拒绝 resolve_chat_change"]
        A0["前端点应用先 beforeRequest 刷盘防抖编辑并取最新 revision"] --> A1["POST decision"]
        A1 --> A2["归属/状态/最新 pending 校验 + _claim_pending_message 条件抢占"]
        A2 --> A3{"action == apply?"}
        A3 -- "reject" --> ARej["置 rejected 并清空 base_resume_data / fragments"]
        A3 -- "apply" --> A4["若有 pending_info_fragments 先 apply_proposals(commit=False)"]
        A4 --> A5{"前端是否显式传 merged_resume_data?"}
        A5 -- "是（审阅台逐条勾选）" --> ANorm["按 section_titles 归一化后写入"]
        A5 -- "否（主按钮直接应用）" --> AReb["effective_pending_snapshot 三方 rebase + 归一化"]
        AReb --> AZero{"rebase 后 == 当前简历?"}
        AZero -- "是（全部与手改撞车）" --> ANoWrite["不覆盖简历：有 fragments 标 applied，否则标 rejected；前端提示已保留手改"]
        AZero -- "否" --> APersist["stage_version 备份 + persist_resume_data(expect_revision)"]
        ANorm --> APersist
        APersist --> ACommit["同简历其他会话 pending 标 superseded + _release_claim(applied) 同事务提交"]
    end

    subgraph Regen["重新生成 _regenerate_turn"]
        R1["检查 id > user_message.id 是否含 pending"] --> R2["删除后续消息"]
        R2 --> R3{"删除了 pending 且前一条带提案消息为 superseded?"}
        R3 -- "是" --> R4["恢复该消息为 pending 并记录 restored_message_id"]
        R3 -- "否" --> R5["直接进入流式重新生成"]
        R4 --> R5
        R5 --> R6["result 事件携带 resolved_message；前端 settleTurn 原地同步卡片状态"]
    end
```

- **revision 冲突**：`persist_resume_data` 的 `WHERE id=? AND revision=?` 打不中即回滚并返回 409（带 `latest_revision`），前端提示「载入最新版 / 保留我的版本」，不会静默覆盖。
- **主按钮 vs 审阅台**：主按钮直接点「应用」前先执行 `beforeRequest()` 刷盘本地未保存编辑，不传 `merged_resume_data`，由后端按 `base_revision + base_resume_data` 执行权威三方 rebase；审阅台逐条勾选微调时仍显式传 `merged_resume_data`。
- **终态清理**：消息进入 `applied` 或 `rejected` 终态时统一清空 `base_resume_data` 与 `pending_info_fragments`，仅 `pending` / `superseded` 期间留存基线（`superseded` 留存供重新生成恢复）。

## 9. 校验辅助函数速查（`services/ai_chat/changes.py` 与 `services/ai_chat_service.py`）

| 函数 | 职责 |
|---|---|
| `validate_propose_change` | 工具端点入口（`services/ai_chat/changes.py`）：白名单 → 合并 → 空变化 → 累计 suggestions |
| `merge_section_update` | 提案→完整快照（id-bounded；由工具端点与单元测试调用） |
| `rebase_pending_snapshot` | 字段/条目级三方合并（含 `layout.section_titles/field_labels` 嵌套合并、`custom_sections.items` 两层递归、新增条目撞 `id` 自动顺延），用户手改胜出、未冲突 AI 改动保留 |
| `effective_pending_snapshot` | `base_revision` 快速路径 + 三方 rebase + 全撞车归零判定 |
| `extract_pending_draft_diff` | 抽取暂存快照相对真实简历的局部差异，供下一轮 `# 待确认的修改` 注入（受 6000 字符上限保护） |
| `merge_pending_info_fragments` | 去重合并跨轮未保存的信息库提案，防止新改简历或撤销简历暂存时误伤旧信息库提案 |
| `_unwrap_resume_data` | 剥掉模型可能包的外壳（resume_data/data/result/…） |
| `_actual_change_suggestions` | 新旧 diff → 人读变更摘要（存 suggestions，三处消费：工具转述/确认卡片/下轮上下文） |
| `build_ai_service_context` | 简历全文 + `schema_compact()` 字段清单 + history + pending 摘要与 `draft_diff`（`services/ai_chat_service.py`） |
| `_save_assistant_message` | 助手消息落库：处理 `reverted` 信息库保护、跨通道继承、同源 `base_revision + base_resume_data` 写入与旧提案标 `superseded`/`rejected` |
| `_regenerate_turn` | 重新生成：删除 `pending` 时恢复紧邻前一条 `superseded` 提案，并通过 `result.resolved_message` 同步前端 |
| `resolve_chat_change` | 确认 / 拒绝的唯一入口（抢占 → 整包三方 rebase / 审阅台归一化 → 同事务落库、清跨会话旧提案与置终态） |
| `_persist_resume_change` | 备份快照 + 条件写入，返回写入后的简历 JSON |
