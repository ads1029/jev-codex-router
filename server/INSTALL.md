# 运维手册

`jev_server.py` 默认监听 `127.0.0.1:4321`，接收 Codex Router 为 `jev/auto` 转来的 Responses 请求。它只做路由和原生请求转发，不创建 Sub-Agent。

## 常用命令

| 操作 | 命令 |
|---|---|
| 健康检查 | `curl -s http://127.0.0.1:4321/health` |
| 决策日志 | `tail -f ~/.codex/codex-router/jev-router-live.jsonl` |
| 路由状态库 | `~/.codex/codex-router/jev-router-state.sqlite3` |
| 安装/重装服务 | `bash server/install-service.sh` |
| 服务状态 | `launchctl print gui/$(id -u)/com.minjiehuang.jev-router` |
| 重启服务 | `launchctl kickstart -k gui/$(id -u)/com.minjiehuang.jev-router` |
| 路由器诊断 | `~/.local/share/codex-router/bin/model-router codex doctor` |
| 路由器状态 | `~/.local/share/codex-router/bin/model-router codex status` |

可视化策略测试面板位于 `http://127.0.0.1:4321/test-suite`。它会消耗少量 TypeSafe 分类额度，但不会执行语料中的任务，也不会把 TypeSafe key 暴露给前端。

路由标题默认为每个 Main 用户回合一次。切换模式后无需修改提示词：

```sh
printf 'per_turn\n' > ~/.codex/codex-router/jev-router.signature   # 推荐
printf 'per_message\n' > ~/.codex/codex-router/jev-router.signature # 旧行为
printf 'off\n' > ~/.codex/codex-router/jev-router.signature
chmod 600 ~/.codex/codex-router/jev-router.signature
```

`per_turn` 使用 SQLite 原子 claim；工具调用没有产生文本时会释放 claim。Sub-Agent 路由只进入父回合的最终 `Delegation` 摘要，不会冒充 Main 路由。严格 JSON、后台调用和 compaction 不注入展示文本。

`JEV_ROUTER_PORT` 可覆盖 4321，`CODEX_ROUTER_PORT` 可覆盖 Codex Router 的 4202。launchd plist 位于 `~/Library/LaunchAgents/com.minjiehuang.jev-router.plist`。

## 密钥

TypeSafe key 只从 `~/.jev.env` 读取，并且文件权限必须正好为 `0600`。权限不符、缺少 key、超时、402 或无效输出都不会改变已有锁定路由：Main thread 沿用前一 effort，新任务/Sub-Agent 使用 `Sol medium`。

```sh
chmod 600 ~/.jev.env
```

## 状态与恢复

- Main thread 以 `thread-id + root_turn_id` 缓存每个用户回合的 effort。
- Sub-Agent 以自己的 `thread-id` 永久锁定首次模型/effort，并保存父任务 ID。
- 并发写入使用 SQLite WAL 和立即事务。
- 数据库损坏时，原文件及 sidecar 会改名为 `.corrupt-<timestamp>*`，随后创建新库；新任务回退 `Sol medium`。
- 删除状态库会清除所有锁定信息，应只在明确接受重新路由时操作。

## 失败语义

- TypeSafe/Jev 失败：保持已有路由；没有历史时 `Sol medium`。
- 原生模型 429、额度耗尽或其他上游错误：原样返回，不重试到其他模型或外部 provider。
- `jev-router.off`：跳过 Jev，仍遵守 Sol main 与安全回退；它不是外部 fallback。
- SSE 会保留 Responses 事件并统一终止 response ID；非流式调用由最终 SSE 组装为 JSON。

## 升级 Codex Router 后

```sh
cd ~/.local/share/codex-router
~/Code/jev-router-with-codex/integration/apply-codex-router-patch.sh "$PWD"
./bin/model-router codex providers generic list --json
./bin/refresh-catalog
./bin/control picker set jev/auto show
./bin/control router-default set jev/auto
./bin/control service restart
./bin/model-router codex doctor
```

确认 generic provider `jev` 指向 `http://127.0.0.1:4321/v1`，catalog 包含 `jev/auto`，且 status 显示 `model` 和 `router_default_model` 都是 `jev/auto`。

## 已知验收边界

没有有效 TypeSafe key 时，可验证代理、持久化、回退、原生 Responses/SSE 和 Codex resume 配置，但不能验证真实 Jev 的分类质量。修改 Codex 全局配置后需要完全退出并重新打开 Codex Desktop。
