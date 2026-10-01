# Codex 升级后验收

Codex Desktop 或 Codex Router 更新后，在本仓库执行一个命令：

```sh
./integration/post-upgrade-check.sh
```

脚本会重新应用或确认 Jev 身份透传及流停顿补丁、重装 Jev launchd 服务、刷新模型目录、恢复 `jev/auto` 的可见性和默认值、重启 Codex Router，然后执行单元测试、语义语料、健康检查、配置检查、Router doctor，以及一次真实的临时 Codex 对话。

脚本不会输出 TypeSafe key、Router caller secret 或 ChatGPT token。真实对话会使用一次 Jev 分类和一次原生模型调用。若只需要不消耗模型额度的本地检查：

```sh
./integration/post-upgrade-check.sh --no-live
```

`--no-live` 成功只会输出 `RESULT=PASS_PARTIAL` 并返回退出码 `3`，不能证明新版 Codex 的真实请求头、Responses/SSE 和路由提示仍然端到端兼容。缺少可用 TypeSafe key 时，它仍可验证 fallback 和本地合同；默认 live 模式则会失败。

若使用了 `JEV_ROUTER_PORT`，脚本会以该端口验证 Provider 与 health URL。单步默认超时 120 秒，live 对话默认超时 300 秒；可分别用 `JEV_UPGRADE_STEP_TIMEOUT` 和 `JEV_UPGRADE_LIVE_TIMEOUT` 覆盖。

## 成功边界

完整验收成功必须同时满足：

1. 脚本退出码为 `0`，末行包含 `RESULT=PASS full post-upgrade acceptance succeeded`。
2. Jev 身份及专用流停顿补丁已应用，且安装代码保留 `jev/auto` 已开始输出后 240 秒的停顿上限；首次响应仍为 30 秒，其他 provider 不变。
3. Generic provider `jev` 必须启用，并严格指向 `http://127.0.0.1:<JEV_ROUTER_PORT>/v1`（默认端口 4321），adapter 为 `openai-responses`。
4. `jev/auto` 同时存在于合并目录、模型选择器 visible 列表和 Router 默认模型中。
5. Jev 与 Codex Router 服务均为 running，健康响应为 `ok=true`，Router 没有 degraded 项。
6. 展示模式为 `per_turn`；模式文件、`~/.jev.env` 以及存在时的独立路由配置权限均为 `0600`，health 必须返回 policy version 与 revision。
7. 全部 Python 单元测试、dry semantic corpus 和 `model-router codex doctor` 退出码均为 `0`。
8. 真实 Codex 临时任务退出码为 `0`，最终文本同时包含合法的 `Jev route · Main · Sol <effort>` 标题和 `JEV_UPGRADE_OK`。

Doctor 输出中的 `WARN` 在 doctor 自身退出码为 `0` 时不构成失败；任何 `FAIL` 或非零退出码都构成失败。脚本不以“页面能打开”或“服务进程存在”单独判断成功。

## 失败边界

下列任一情况都属于验收失败：

- 退出码 `1`：一个或多个必要检查失败。查看相邻的 `[FAIL]` 项；即使其他项目通过，也不能发布为成功。
- 退出码 `2`：任一 Jev 补丁与新版 Codex Router 源码不兼容。脚本会停止，不会强行应用旧补丁；需要人工迁移补丁并重新完成验收。
- 退出码 `3`：所有可执行的本地检查通过，但调用者使用了 `--no-live`，因此只能认定为 partial，不能作为完整升级验收。
- 退出码 `10`：参数错误、缺少必要命令或基础运行环境不可用。
- `~/.jev.env` 缺失或权限不是 `0600`。
- Provider 地址、adapter、私网允许标志、catalog、picker 或默认模型任一不符合合同。
- 单元测试、dry corpus、health、status、doctor 或真实 Codex 对话任一返回非零。
- 真实对话成功返回，但缺少 Main 路由标题或固定哨兵文本；这代表展示/流式重写或真实传输链路可能失效。

脚本会尽量执行剩余检查并在结尾汇总失败数，只有补丁明确不兼容或缺少前置环境时会提前退出。每个可能挂起的外部步骤都有超时边界。

## 备份与日志安全

第一次修改前，脚本会在 `~/.codex/codex-router/backups/post-upgrade-<timestamp>-<pid>/` 建立权限受限的备份，包含用户级 Codex 配置、AGENTS、用户维护的 provider/model/picker/default 状态、独立 Jev 路由策略及 Jev launchd plist，并生成 `MANIFEST.sha256`。生成的 `litellm.yaml` 和 managed TOML 不作为恢复源。

脚本只在终端输出步骤名、退出码和白名单化状态，不回显 Router、doctor 或 Codex 原始诊断流，避免未来版本把 secret 带入终端或 CI 日志。失败时保留脚本自身的 `[FAIL]` 检查名；备份路径会显示在 `[PASS] backup created` 中。

## 更新后的操作顺序

1. 完成 Codex Desktop 或 Codex Router 更新。
2. 执行 `./integration/post-upgrade-check.sh`。
3. 只有得到完整 `RESULT=PASS` 才把升级视为验收通过。
4. 完整退出并重新打开 Codex Desktop，使其重新读取刷新后的模型目录。
5. 若失败，保留完整输出；不要反复覆盖配置或手工编辑生成的 `litellm.yaml`/managed TOML。

当前主机通过 NVM 默认使用 Node.js 24 LTS。若未来 `model-router codex doctor` 再次报告 Node 版本过低，应先确认全新登录 shell 的 `node -v`，因为已经运行的 Codex Desktop 会继续继承启动时的旧 PATH，直到应用完全重启。
