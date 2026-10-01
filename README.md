# Jev Codex Router

Jev 为 Codex 的 Main thread 选择推理强度，并为已经创建的 Sub-Agent 选择固定模型/强度。代理保持原生 Responses 历史、工具调用和 SSE，不注入 `configuration_update`。

## 路由合同

### Main thread

新 Main 会话模型为 `gpt-6.1-sol`；升级前已锁定为 `gpt-6-sol` 或 `gpt-5.6-sol` 的会话继续沿用原模型。每个新的 `root_turn_id` 选择一次 effort，同一回合的工具续调用和重试复用该选择。

| effort | 使用范围 |
|---|---|
| `low` | 路径已确定、可逆且验证便宜的执行、汇总、分派、格式处理和确认 |
| `medium` | 常规判断、简单计划和普通代码分析 |
| `high` | 多步骤规划、复杂调试、边界分析和严格验证 |
| `xhigh` | 高风险、跨系统或存在竞争方案的深入推理 |

控制型短消息会连同最近助手意图、工具结果和继承的下一步动作一起判断，不按文本长度自动降到 `low`。Jev 失败时沿用上一档；没有历史状态时使用 `Sol medium`。Main thread 不提供 `max`。

### Sub-Agent

每个 Sub-Agent 在首次请求时从六个模板中选择，随后按独立 `thread-id` 锁定：

| 路由 | 使用范围 |
|---|---|
| `Luna high` | 狭窄但需要认真推理、检查或归纳 |
| `Luna xhigh` | 范围明确且推理较深；也承接原 Terra 的代码探索、资料阅读和并行调查 |
| `Sol medium` | 多步骤实现或自主判断 |
| `Sol high` | 复杂调试、严格验证和安全审查 |
| `Astra low` | 已有明确诊断路径的聚焦升级或独立检查 |
| `Astra medium` | 卡点诊断、架构判断、第二意见和最高级复核 |

`extra high` 统一写作 `xhigh`。新 Sub-Agent 的 Jev 路由失败时回退 `Sol medium`。confidence 只记录，不改写有效选择。

Astra 仅用于升级 Sub-Agent：两次不同修复仍同样失败、证据与假设矛盾、Sol 无法判断根因、不可逆/高风险/跨系统架构决定，或需要独立复核。Main thread 仍由 Sol 负责决策、执行和最终验证。

### 路由可见性

默认安装启用 `per_turn` 显示模式。每个 Main `root_turn_id` 的第一条非空助手文本会由 Router 添加：

```text
Jev route · Main · Sol high
```

工具优先的响应不会消耗标题；标题会等待同回合下一条可见文本。进度消息可能先消耗这个标题，因此最终答案末尾也会重复实际 Main 模型与强度。Sub-Agent 内容不会被加进 Main 标题，其锁定路由按 `parent_thread_id + parent root_turn_id` 记录，并在 Main 最终答案末尾聚合：

```text
Jev route · Main · Sol high
Delegation · Luna xhigh ×2 · Astra medium
```

显示模式由 `~/.codex/codex-router/jev-router.signature` 的内容控制：`off`、`per_turn` 或兼容旧行为的 `per_message`。标题、最终路由及委派摘要在历史重新分类或转发前会被剥离；明确要求只回复精确文本、结构化 JSON、后台调用和 compaction 的请求只写日志，不修改正文。日志中的 `model/effort` 表示 Router 实际发给上游的请求，`route_footer_emitted` 表示最终路由确实写入回答，`response_model` 仅在上游明确报告时记录。

Codex Router 使用 `/responses/compact` 标记远程上下文压缩，使 Jev 能保留任务身份并关闭展示注入；Jev 转发原生模型前会将其还原为 `/v1/responses`。compact 保持非流式 JSON 调用语义，但本地 caller edge 可返回 SSE，Jev 会重组为单个 JSON 响应。

### 可编辑路由配置

内置默认值位于 [`config/routing-policy.json`](config/routing-policy.json)。在 `http://127.0.0.1:4321/test-suite` 保存后，会原子写入权限为 `0600` 的用户配置：

```text
~/.codex/codex-router/jev-routing-policy.json
```

用户配置优先于仓库默认值，保存时自动生成同目录备份并立即热加载。新 Main 模型硬锁为 `gpt-6.1-sol`；可编辑 Main efforts、Sub-Agent 候选模板与职责描述，但只允许代码内分角色白名单认可的原生组合：Main 为 Sol 6.1 `low|medium|high|xhigh`，新 Sub-Agent 仅为 Luna 6 `high|xhigh`、Sol 6.1 `medium|high`、Astra 6 `low|medium`。原 Terra 任务改由 Luna 6 `xhigh` 承接；新任务不提供 Terra。变更仅影响新会话与新 Sub-Agent；已有 Main 会话保留原模型，仅下一用户回合的 effort 可变化，已有 Sub-Agent（包括 Terra）锁定不变。历史日志和回测结果不会重写。

Codex 界面的“选择强度”只是进入 Jev Router 前的客户端偏好。Jev 做出决策后会覆盖请求的 `model`、`reasoning.effort` 和 Fast tier，因此它不会映射为 Sol 的实际强度；真实值以回答中的 `Jev route` 标题和结构化日志为准。

## 架构

```text
Codex -> Codex Router :4202 -> jev/auto -> Jev proxy :4321
                                      |-> TypeSafe System One (route only)
                                      `-> Codex Router caller edge -> native GPT model
```

- `thread-id`、`root_turn_id`、`x-openai-subagent` 和父任务 ID 区分任务、回合与父子关系。
- SQLite 保存 Main thread effort、Sub-Agent 锁定路由和父子关系，支持服务重启与 Codex resume；损坏数据库会隔离后重建。
- 仅转发 `session-id`、`thread-id`、`x-client-request-id`、`x-codex-*`、`x-openai-subagent` 及必要追踪头，不转发客户端 Authorization。
- 统一覆盖请求级 `reasoning.effort` 和 `service_tier=default`。
- 原生 429/额度错误原样返回，不切换模型，也不启用外部替补。

## 本机安装

1. 安装 [Codex Router](https://github.com/duolahypercho/codex-router) 到 `~/.local/share/codex-router`，启用本机 ChatGPT session sharing。
2. 应用 `integration/apply-codex-router-patch.sh`。身份补丁仅对 `jev` provider 绕过 LiteLLM，并按白名单保留 Codex 身份头；流停顿补丁仅把 Jev 已开始输出后的静默上限提高到 240 秒（首次响应仍为 30 秒），避免长时间原生推理被误判为断流。超过 240 秒仍会失败，不会无限等待。
3. 注册 generic provider `jev`，base URL 为 `http://127.0.0.1:4321/v1`，Responses adapter，允许私有回环地址。
4. 在 `~/.codex/codex-router/user-models.json` 注册 `jev/auto`，刷新 catalog，并将 router default 设为 `jev/auto`。
5. 把 TypeSafe key 写入权限为 `0600` 的 `~/.jev.env`：

   ```sh
   (umask 077; printf 'TYPESAFE_API_KEY=%s\n' 'YOUR_KEY' > ~/.jev.env)
   ```

   服务不会从其他 dotenv 文件或进程环境读取该密钥。缺少 key 时路由路径仍可验证，但新任务使用安全回退。

6. 安装服务：

   ```sh
   bash server/install-service.sh
   curl -s http://127.0.0.1:4321/health
   ```

默认监听 `127.0.0.1:4321`；用 `JEV_ROUTER_PORT` 覆盖。Codex Router 默认是 `127.0.0.1:4202`；用 `CODEX_ROUTER_PORT` 覆盖。完成后需要完全退出并重新打开 Codex，使 Desktop 载入新配置。

Codex Desktop 或 Codex Router 更新后，运行统一修复与验收命令：

```sh
./integration/post-upgrade-check.sh
```

严格成功/失败边界和退出码见 [`UPGRADE_CHECK.md`](UPGRADE_CHECK.md)。

## 测试

```sh
python3 -m unittest discover -s server -p 'test_*.py'
python3 poc/route_poc.py --dry
```

单元测试覆盖四档 Main effort、六个 Sub-Agent 模板、非法组合、同回合复用、子任务锁定、父子隔离、每回合标题、委派聚合、Jev 失败回退、SQLite 重启/损坏恢复、身份头转发和 SSE 行为。`poc/tasks.json` 是同时覆盖 Main 与 Sub-Agent 的人工金标语料；真实 Jev 验收需要有效 TypeSafe key。

策略准确性的测试原则、发布门槛和影子测试流程见 [`ROUTING_TESTS.md`](ROUTING_TESTS.md)。

### 可视化测试面板

Jev 服务同时提供仅限本机访问的测试面板：

```text
http://127.0.0.1:4321/test-suite
```

面板读取 `poc/tasks.json`，支持 1–3 轮真实 Jev 分类，并流式显示完整路由命中率、延迟、稳定性、逐条偏差和路由分布。测试只执行分类，不执行测试任务；TypeSafe key 不会发送到浏览器。后端拒绝未知测试 ID，并限制同一时间只能运行一个测试批次。

运行与故障排查见 [`server/INSTALL.md`](server/INSTALL.md)。
