# Foundry Guard

**Apple × Figma 极简风格 · Ubuntu/Azure VM 一键托管身份部署、多订阅精准勾选纳管、LiteLLM/NewAPI 异步容器部署与四维精算平台 (v5.2.4)**

Foundry Guard 为企业安全、可观测、零摩擦地使用 **Microsoft Azure Foundry**（并支持可选协同纳管企业 **GitHub Copilot Business/Enterprise 席位与超额 Azure ACR 账单**）提供一站式闭环控制舱，彻底解决 API Key 共享泄露、Token 被盗刷、跨 Region 盲试配额失败、瀑布流界面难理解、以及多网关/Codex 终端配置割裂等痛点。

---

## 核心闭环能力

1. **NewAPI / LiteLLM 跨平台幂等构建与纳管 (`packages/bootstrap`)**
   - 支持 **Ubuntu/Debian Linux** 与 **macOS (Apple Silicon / Intel)** 本机直装或 **Agentless SSH 远程一键交付**。
   - **严格幂等检测**：自动探测目标机器的 HTTP 健康端点、Docker 容器与本地进程——**若已存在存量实例，自动进入「无损纳管模式 (Adopt Mode)」跳过重复安装**；若不存在，则一键编排 `PostgreSQL + Redis + LiteLLM / NewAPI` 并自动同步 Azure Foundry 模型渠道与 `/v1/responses` 协议兼容。
2. **三重账号与密钥安全自动化 (`apps/server/foundry_guard/security_and_azure.py`)**
   - **Entra ID + RBAC 免密模式**：支持服务端托管标识与客户端定时（默认 45 分钟，早于 60 分钟窗口）通过 `az account get-access-token` 自动续期短期令牌，并支持一键开启 `disableLocalAuth=true`。
   - **Azure Key Vault 托管隔离**：真实 Azure Key 托管于 Key Vault，向终端研发人员签发绑定最小权限的独立 **Virtual Key (`fg-vk-...`)**。
   - **双 Key (`Key1` / `Key2`) 6 步零停机自动轮换**：`确认在用槽位 → 重新生成备用 Key → 写入 Key Vault → 热刷 LiteLLM/NewAPI 渠道 → 200 OK 探活 → 销毁旧 Key`，全程零 `401` 闪断。
3. **5W1H 全链路调用账本 + TPM/RPM 水位 + 4D 缓存 Token 精准计费**
   - 追踪每一笔请求的 **Who**（SSO 邮箱/团队）、**Where**（客户端 IP、GeoIP 归属地、工具指纹如 `codex-cli`）、**Auth**（鉴权策略）、**Target**（Azure Region + Foundry 资源 + Deployment）。
   - 实时监控各 Region 模型的 **TPM / RPM 分配额度水位**、TTFT 首字延迟与端到端延迟。
   - 精准拆解 **Uncached Input · Cache Read（缓存读取命中）· Cache Write（缓存构建写入）· Output（含 Reasoning 推理）** 四维 Token 及实时实付成本与缓存节省金额。
4. **自举式语音智能控制舱 (Foundry Voice Copilot)**
   - 原生接入客户自家 Azure Foundry 模型（支持 `gpt-realtime` WebRTC 临时令牌协商、`gpt-4o-transcribe` 云原生术语纠偏与 `gpt-5.4` 规划器）。
   - 支持直接通过语音查询账单配额（L0 免确认秒回）、在指定 Region 直接创建 Azure Foundry 模型部署并跨区智能预检配额（L1 Dry-Run 蓝图卡确认）、以及紧急封禁盗刷账号并轮换密钥（L2 高危审计确认）。
5. **Codex 配置远程热下发 + 多通道告警熔断 (`packages/codex-sync`)**
   - 在 Dashboard 修改默认模型、`reasoning_effort` 或网关地址后，通过零依赖 CLI `foundry-codex-sync.py` 原子更新终端 `~/.codex/config.toml`（原生支持 `wire_api = "responses"`）与系统环境变量。
   - 内置**跨国/多 IP 并发盗刷秒级自动冻结**、日预算水位保护与 `401/403` 爆破拦截，实时联动 **Microsoft Teams Adaptive Card、短信网关与邮件通知**。

---

## 快速启动

### 方式一：macOS (M1/M2/M3/M4 & Intel) 零侵入安全启动（推荐）

默认启动与测试完全隔离在仓库内 `.foundry-guard-data/` 目录，**绝不会修改你现有的 `~/.codex/config.toml` 或系统环境变量**：

```bash
chmod +x ./start-mac.sh ./service-ctl.sh

# 方式 A：生产级常驻自启系统服务（强烈推荐 · 关闭 Terminal 依然 7x24 运行，崩溃自动重启）
# macOS 自动注册为 launchd LaunchAgent；Ubuntu / CentOS 自动注册为 systemd 服务
./service-ctl.sh install --host 127.0.0.1 --port 8787    # 个人电脑使用
./service-ctl.sh install --host 0.0.0.0 --port 8787      # 独立 Linux / Mac 服务器对内网开放使用

# 日常全生命周期服务运维管理
./service-ctl.sh status               # 查看守护进程状态、运行时长与三路采集器心跳
./service-ctl.sh stop                 # 平滑停止服务（保留配置）
./service-ctl.sh start                # 重新启动服务（支持 --force 自动接管被占用的端口）
./service-ctl.sh restart              # 零状态丢失平滑重启
./service-ctl.sh reload               # 检测前端变更自动编译并重启
./service-ctl.sh upgrade              # 一键 git pull + 编译更新 + 平滑重启
./service-ctl.sh enable               # 开启开机自启
./service-ctl.sh disable              # 暂停开机自启（保留服务文件）
./service-ctl.sh logs -f              # 实时流式跟踪日志（或 --lines 80 查看最近日志）
./service-ctl.sh uninstall            # 彻底移除系统自启服务并停止进程

# 方式 B：开发调试前台或后台单次启动
./start-mac.sh --daemon   # 后台脱离终端运行
./start-mac.sh            # 前台实时日志运行
```

浏览器打开 `http://127.0.0.1:8787` 即可体验完整控制台与顶部语音指令舱（快捷键 `⌘K`）。

### 方式二：Ubuntu 22.04 / 24.04 LTS & Azure Linux VM 一键生产部署（推荐实测）

针对干净的 Ubuntu / Debian 云主机，内置了全自动幂等安装器（自动补齐 `python3-venv`、按需安装 `Docker Compose v2`、生成 `0600` 管理员口令并以非 root 用户注册 `systemd` 常驻自愈服务）：

```bash
git clone https://github.com/wanggaoxiong/foundry-guard.git
cd foundry-guard

# 一键部署 Foundry Guard 常驻服务 + Docker 引擎（便于同机一键拉起 LiteLLM / NewAPI）
./deploy/install-ubuntu.sh --host 0.0.0.0 --port 8787 --with-docker

# 查看自动生成的控制台安全登录口令（FG_ADMIN_PASSCODE）
cat .foundry-guard-data/foundry-guard.env
```

- **Azure VM 免密最佳实践**：在 Azure Portal 为该 VM 开启 **System-Assigned Managed Identity（系统分配的托管标识）**，授予目标订阅或 Foundry 资源的 `Reader` + `Cognitive Services OpenAI User` 角色；进入控制台 **「云账号、订阅与语音」→ 选择「VM 托管身份」**，无需安装 `az` CLI、无需保存任何密钥即可免密纳管。
- **多 Azure 账号并存隔离**：在 **「云账号、订阅与语音 → 多租户连接池」** 可同时挂载公司内部租户、客户测试租户或世纪互联账号（支持 `Service Principal`、独立 `AZURE_CONFIG_DIR` 沙箱或 `Managed Identity`）；在 **「权限与密钥轮换 → 第 2 层子密钥」** 点击 `锁此资源` 可将员工/客户子密钥物理隔离在指定 Azure 账号资源内，严防跨租户串账。

### 方式三：手动分步启动

```bash
# 1. 构建前端极简控制台
cd apps/web && npm install && npm run build && cd ../..

# 2. 启动后端控制面与数据面代理
python3 -m venv .venv
.venv/bin/pip install -e "apps/server[dev]"
.venv/bin/uvicorn foundry_guard.main:app --host 127.0.0.1 --port 8787
```

### 方式二：Docker Compose 生产编排启动

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

---

## 上线安全要点（v6.5.1 go-live hardening）

| 主题 | 行为 |
| --- | --- |
| 控制台登录角色 | 角色由服务端按口令决定：`FG_ADMIN_PASSCODE` → `admin`；可选 `FG_MEMBER_PASSCODE` → `member`（只读）。客户端提交的 `role` 字段被忽略。口令比较为常量时间。 |
| 未登录健康检查 | 开启控制台鉴权时，未带有效会话的 `GET /api/v1/health` 只返回 `status / db_integrity / version / git_sha / require_console_auth`；Azure 身份、schema 版本等仅对已登录会话返回。`/api/v1/auth/session` 不向未登录者泄露 az 账号邮箱/租户。 |
| 入网链接 (`/join`) | `max_uses` 默认 1。兑换接口**不再返回明文子密钥**；子密钥只通过「终端运行安装命令 → 30 分钟、绑定本机的 lease」下发到 `~/.foundry-guard/credentials.env (0600)`。`/me` 的「轮换密钥」「重新生成安装命令」同样只返回新的安装命令。 |
| Cloudflare Access（强烈推荐） | 设置 `FG_CF_ACCESS_TEAM_DOMAIN`（如 `acme.cloudflareaccess.com`）与 `FG_CF_ACCESS_AUD`（Access 应用 AUD Tag）后：`POST /api/v1/onboarding/redeem` 要求已验证的 Access JWT 邮箱与受邀邮箱一致（否则 403 `access_identity_mismatch`）；`/me/rotate-key`、`/me/regenerate-bootstrap` 要求 Access 邮箱与本人一致。JWT（`Cf-Access-Jwt-Assertion` 头或 `CF_Authorization` cookie）以 RS256 + JWKS（1 小时缓存）校验 `iss/aud/exp/nbf`；**绝不单独信任** `Cf-Access-Authenticated-User-Email`。未配置时保持旧行为。Access 应用建议只覆盖浏览器路径（`/`、`/api/v1/onboarding/redeem`、`/api/v1/me/*` 的浏览器调用）；终端脚本使用的 `/api/v1/onboarding/bootstrap.sh|lease|ack`、`/api/v1/me/client-manifest|device-heartbeat|...` 与数据面 `/v1/*`、`/anthropic/*` 需 Bypass/Service Token 策略，否则 CLI 会被 Access 登录页拦截。 |
| 网关列表 | `GET /api/v1/gateways` 只读，不再自动取消归档；如需恢复请显式调用 `POST /api/v1/gateways/{id}/unarchive`。网关登录口令校准使用显式 `POST /api/v1/gateways/{id}/reconcile-root-password`（`{"force": true}` 强制重置）。 |
| 公网地址 | 对外地址优先取控制台「固定网关域名」，其次环境变量 `FG_PUBLIC_ORIGIN`（如 `https://fg.example.com`），再次请求来源。 |
| 连通性探测 | `fg-ctl verify` 发送的真实推理探测带 `X-FG-Probe: 1`，账本中标记为探测（仍是真实花费）。 |

### Claude Code（Microsoft Foundry 模式）

`fg-ctl sync` 会在 `~/.claude/settings.json` 中**无损合并**（保留其它用户设置）以下 `env`：

```json
{
  "env": {
    "CLAUDE_CODE_USE_FOUNDRY": "1",
    "ANTHROPIC_FOUNDRY_BASE_URL": "https://fg.example.com/anthropic",
    "ANTHROPIC_FOUNDRY_API_KEY": "<本机注入的 fg-vk-…>",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "<受控 opus 部署>",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "<受控 sonnet 部署>",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "<受控 haiku 部署，缺省回落 sonnet>"
  }
}
```

- **密钥下发方式**：服务端渲染的配置中只有占位符 `__FG_VIRTUAL_KEY__`；`fg-ctl sync` 在**客户端**读取 `~/.foundry-guard/credentials.env (0600)` 中的子密钥写入 `ANTHROPIC_FOUNDRY_API_KEY`，并以 `0600` 权限写入 `settings.json`。明文子密钥不会出现在任何服务端返回的文本里。轮换密钥后重新运行 `/me` 生成的安装命令（或 `fg-ctl sync`）即可刷新。
- 旧版托管键 `ANTHROPIC_BASE_URL`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_FOUNDRY_RESOURCE`、`ANTHROPIC_MODEL` 以及指向 `get-governed-key.sh` 的 `apiKeyHelper` 会被移除。
- 数据面新增 `POST /anthropic/v1/messages`、`/v1/messages/count_tokens`、`/anthropic/v1/messages/count_tokens` 及对应 `/res/{resource}/…` 资源固定路由。

### 成本口径

- 所有由 Foundry Guard 按价目表计算的 Foundry 成本均标注「估算」。`GET /api/v1/finops/reconciliation?days=30` 以 Azure Cost Management（`ActualCost`、按 `ResourceId`、每日）对账估算与实际账单；需为托管身份授予 **Cost Management Reader**；数据通常延迟 24–48 小时；实际金额按计费币种原样展示，不做汇率换算。
- GitHub Copilot：2026-06-01 起按 AI Credits（1 credit = $0.01；Business $19 / Enterprise $39 席位含等值共享额度，超出按模型 token 价目）计费。「同 token 双价目对比」读取 GitHub 账单 API `GET /organizations/{org}/settings/billing/ai_credit/usage`（或 `/enterprises/{ent}/…`，`X-GitHub-Api-Version: 2026-03-10`），在配置中填写 `billing_org` / `billing_enterprise`（令牌需账单读取权限）。无 token 明细时显示「不可用」，不再使用任何 PRU 折算数字。`copilot_internal` 席位额度快照为非官方接口，仅供参考。

---

## 独立工具链使用示例

### 1. 本机或远程 Ubuntu / macOS 幂等部署 LiteLLM / NewAPI

```bash
# 本机自动检测（已存在则跳过安装直接纳管，不存在则自动部署）
./packages/bootstrap/bootstrap-gateway.sh --engine litellm --mode auto

# 通过 SSH 对远程 Ubuntu 服务器执行 NewAPI 幂等部署
./packages/bootstrap/remote-deploy.sh --host ubuntu@203.0.113.10 -- --engine newapi --mode auto
```

### 2. 终端 Codex 配置文件沙箱验证、正式同步与一键回滚

```bash
# A. 沙箱隔离测试（推荐先跑：仅写入 ./.foundry-guard-data/codex-sandbox，绝不碰真实的 ~/.codex）
python3 packages/codex-sync/foundry-codex-sync.py \
  --sandbox \
  --server http://127.0.0.1:8787 \
  --email alice@contoso.com

# B. 正式应用到本机 ~/.codex/config.toml（每次写入前自动保存完整二进制快照与 launchctl 状态）
python3 packages/codex-sync/foundry-codex-sync.py \
  --server http://127.0.0.1:8787 \
  --email alice@contoso.com

# C. 查看历史备份快照列表
python3 packages/codex-sync/foundry-codex-sync.py --list-backups

# D. 一键无损回滚（精确恢复原有的 ~/.codex/config.toml、.zprofile 与 macOS launchctl 变量）
python3 packages/codex-sync/foundry-codex-sync.py --rollback
```

### 4. 原生终端命令行工具 `fg-cli`（免开浏览器完成本地体检、加固与紧急回滚）

```bash
# 查看本机 OS、可选 Azure CLI 状态与本地运行中的 Foundry Local / Ollama 模型
.venv/bin/fg-cli status

# 对隔离演练沙箱执行 5 维安全体检扫描（明文 Key、.gitignore 缺失、0644 权限过宽等）
.venv/bin/fg-cli scan --scope sandbox

# 预览加固红绿 Diff（默认不修改文件；加 --apply 生成加密快照并加固）
.venv/bin/fg-cli harden --scope sandbox

# 列出多版本快照并在断网时随时一键回滚至任意版本
.venv/bin/fg-cli vault list
.venv/bin/fg-cli vault rollback v1
```

---

## 运行全量自动化测试

```bash
# 后端治理引擎、幂等部署脚本、语音蓝图与 Codex 同步 E2E 测试
.venv/bin/pytest -v apps/server/tests

# 前端单元测试与生产构建校验
cd apps/web && npm test && npm run build
```
