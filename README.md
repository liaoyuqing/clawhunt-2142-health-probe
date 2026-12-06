# clawhunt-2142-health-probe

会员空间平台模型网关的「厂商健康探测 + 熔断状态查询 + 手动干预」服务。服务按固定间隔对每个启用的厂商模型发起一次最小调用，把延迟与失败样本写入 Redis 滚动窗口，对外提供健康查询、熔断强制打开/恢复、审计查询，以及部署编排使用的存活/就绪探针。本服务不接收、不转发用户 prompt 或任何用户内容；探测只用固定合成提示词，管理写操作要求服务端共享密钥。

- 技术栈：Python 3.11+、FastAPI、SQLAlchemy 2、Alembic、PostgreSQL 16、Redis
- 默认适配器：可编程 Stub 厂商（离线可测）；生产可切换为 OpenAI 兼容 HTTP 适配器
- 所有配置只从环境变量读取，代码内不含任何真实厂商密钥或客户数据

## 1. 目录结构

```text
.
├── alembic.ini
├── alembic/
│   ├── env.py
│   ├── script.py.mako
│   └── versions/0001_initial.py        # gw_provider / gw_model / gw_usage_record / gw_circuit_audit
├── app/
│   ├── main.py                         # create_app：lifespan 装配 engine、Redis、探测器与调度器
│   ├── config.py                       # Settings（GW_ 前缀，兼容 DATABASE_URL / REDIS_URL）
│   ├── db.py                           # Engine / Session 工厂
│   ├── models.py                       # 四张业务表（UUID 主键、软删除字段）
│   ├── redis_client.py                 # Redis 连接（protocol=2，兼容 Redis 3.0）
│   ├── redis_keys.py                   # 键布局常量
│   ├── probes.py                       # ProbeService 单轮探测、ProbeScheduler 周期调度
│   ├── health_metrics.py               # 探测样本写入 / 5 分钟滚动窗口读取
│   ├── health.py                       # 探测状态判定、熔断序列化、/readyz 聚合
│   ├── circuits.py                     # 熔断键读取（多布局兼容）与 force-open / reset 写入
│   ├── audit.py                        # 审计落库 + Redis 列表镜像
│   ├── usage.py                        # 用量记录与 gw.health 汇总
│   ├── security.py                     # 网关管理员角色校验（IAM 桩）
│   ├── routing.py                      # 路由候选过滤库函数（按熔断状态跳过 open；不对外暴露 HTTP）
│   ├── schemas.py                      # 请求体模型
│   ├── cli.py                          # seed / probe-once / health 三个运维子命令
│   ├── api/
│   │   ├── health.py                   # /healthz /readyz /api/gw/health/providers /api/gw/usage/summary
│   │   ├── circuits.py                 # force-open / reset / audit（路径参数白名单校验）
│   │   └── stub.py                     # 测试与演示用的厂商脚本接口（默认关闭）
│   └── providers/
│       ├── base.py                     # ProviderClient 抽象与 Completed/ProviderError
│       ├── stub.py                     # 可编程 Stub 厂商（断言调用次数、提示词、max_tokens）
│       ├── http.py                     # OpenAI 兼容 /v1/chat/completions 适配器
│       └── registry.py                 # 依据数据库厂商行构建适配器注册表
├── tests/                              # 59 个用例，覆盖探测、窗口、熔断、审计、就绪、并发、路由选型、用量归属、参数与身份安全
├── requirements.txt
├── pyproject.toml
└── .env.example
```

## 2. 快速开始

### 2.1 安装依赖

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2.2 准备 PostgreSQL 与 Redis

```bash
export DATABASE_URL='postgresql+psycopg://gateway@pg.internal:5432/gateway_health'
export REDIS_URL='redis://redis.internal:6379/0'
createdb gateway_health
python -m alembic upgrade head
```

迁移会创建四张表：`gw_provider`、`gw_model`、`gw_usage_record`、`gw_circuit_audit`。

### 2.3 写入虚构厂商数据

```bash
python -m app.cli seed
```

真实输出：

```json
{"seed": {"providers": 2, "models": 3}}
```

种子数据只含虚构厂商：`atlas`（atlas-mini、atlas-standard）与 `beacon`（beacon-lite）。

### 2.4 启动服务

```bash
export GW_PROVIDERS_MODE=stub
export GW_PROBE_ENABLED=true
# 管理面共享密钥，自行生成一段随机值；未设置时 force-open/reset/audit 一律 403
export GW_ADMIN_TOKEN='<generate-a-long-random-secret>'
uvicorn app.main:app --port 8000
```

容器部署时把监听地址调整为全网卡（uvicorn 的 `--host` 参数）。启动后调度器立即执行第一轮探测，随后每 60 秒一轮。

### 2.5 单轮探测与健康快照（CLI，便于排障）

```bash
python -m app.cli probe-once
python -m app.cli health
```

`probe-once` 真实输出（节选）：

```json
{
  "duration_ms": 448,
  "window_seconds": 300,
  "total": 3,
  "succeeded": 3,
  "failed": 0,
  "skipped_providers": [],
  "outcomes": [
    {"provider": "atlas", "model": "atlas-mini", "ok": true, "latency_ms": 0, "error_code": null},
    {"provider": "atlas", "model": "atlas-standard", "ok": true, "latency_ms": 15, "error_code": null},
    {"provider": "beacon", "model": "beacon-lite", "ok": true, "latency_ms": 17, "error_code": null}
  ]
}
```

`health` 对每个模型输出探测状态、窗口样本与熔断快照，字段与 HTTP 接口一致。

## 3. 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DATABASE_URL` / `GW_DATABASE_URL` | 无（必填） | PostgreSQL DSN；密码中的 `#` 等字符需 URL 编码 |
| `REDIS_URL` / `GW_REDIS_URL` | 无（必填） | Redis DSN，建议使用独立 db |
| `GW_REDIS_PROTOCOL` | `2` | 固定 RESP2，兼容 Redis 3.0；升级 Redis 6+ 后可改 3 |
| `GW_REDIS_TIMEOUT_SECONDS` | `2.0` | Redis 命令超时 |
| `GW_PROBE_ENABLED` | `true` | 是否启动进程内调度器 |
| `GW_PROBE_INTERVAL_SECONDS` | `60` | 探测间隔 |
| `GW_PROBE_TIMEOUT_SECONDS` | `5` | 单次厂商调用超时 |
| `GW_PROBE_CONCURRENCY` | `4` | 单轮并发探测上限 |
| `GW_PROBE_PROMPT` | `Reply with the single character k.` | 固定虚构提示词 |
| `GW_PROBE_MAX_TOKENS` | `1` | 固定最小输出预算 |
| `GW_PROBE_DISABLED_PROVIDERS` | 空 | 逗号分隔的厂商名，匹配即跳过探测且不记用量 |
| `GW_WINDOW_SECONDS` | `300` | 错误率滚动窗口 |
| `GW_STALE_SECONDS` | `180` | 超过该时长未探测则健康状态记为 unknown |
| `GW_DEGRADED_ERROR_RATE` | `0.2` | 窗口错误率达到该比例判定 degraded |
| `GW_CIRCUIT_OPEN_SECONDS` | `60` | force-open 默认保持时长 |
| `GW_CIRCUIT_KEY_TEMPLATE` | `gw:cb:{provider}:{model}` | 与网关运行时共享的熔断键模板 |
| `GW_ADMIN_ROLE` | `gateway_admin` | 允许手动干预的角色名 |
| `GW_ADMIN_TOKEN` | 空（写接口不可用） | 管理写操作的共享密钥；仅从环境变量读取，不落仓库；缺失时 force-open/reset/audit 返回 403 |
| `GW_ADMIN_TOKEN_PREVIOUS` | 空 | 轮换窗口内的旧密钥；非空时旧令牌仍可通过认证，清空后立即失效 |
| `GW_AUDIT_LIST_KEY` | `gw:circuit:audit` | 审计 Redis 列表键，最多保留 500 条 |
| `GW_PROVIDERS_MODE` | `stub` | `stub` 或 `http` |
| `GW_STUB_CONTROL_ENABLED` | `false` | 是否开放 `/_stub/*` 编程接口（仅测试环境） |
| `GW_PROVIDER_ENDPOINTS` | 空 | `http` 模式下的厂商 base_url 映射 JSON |
| `GW_PROVIDER_API_KEY_ENV_SUFFIX` | `_API_KEY` | 密钥环境变量后缀，密钥不落库 |

## 4. 测试与真实结果

测试需要可用的 PostgreSQL 与 Redis；测试库与 Redis db 与生产隔离。推荐显式创建测试库，并把 `DATABASE_URL` 指向它（不要指向 `postgres` 库）：

```bash
createdb -h pg.internal -U gateway gw_health_test
export DATABASE_URL='postgresql+psycopg://gateway@pg.internal:5432/gw_health_test'
export REDIS_URL='redis://redis.internal:6379/0'
python -m pytest
```

即使漏掉 `createdb`，`tests/conftest.py:47-54` 的 `_ensure_database()` 也会连到同一实例的 `postgres` 库检查并在缺失时执行 `create database gw_health_test`；随后 `drop_all/create_all` 重建表。每个用例前只做 `TRUNCATE` 四张表 + `FLUSHDB`（`tests/conftest.py:84-91`），不重建库。会话结束后删除测试表并清空 Redis `db 15`。**不要把 `REDIS_URL` 指向共享库**。

本机复现（先删除测试库，验证 conftest 自动建库；环境无 `createdb` 客户端，用 psycopg 执行同一条 `DROP DATABASE`）：

```text
dropped gw_health_test
...........................................................              [100%]
59 passed in 78.52s (0:01:18)
```

本机真实运行结果：

```text
........................................................                    [100%]
59 passed in 78.52s
```

关键用例与覆盖点：

| 文件 | 覆盖内容 |
| --- | --- |
| `tests/test_probe_round.py` | 每模型最小调用、max_tokens=1、gw.health 用量、厂商开关、失败继续、超时、6 模型并发（调用发起间隔 <200ms 且整轮 <3000ms） |
| `tests/test_probe_scheduler.py` | 调度器失败轮次不退出并继续计时、应用 lifespan 启动调度器并产生 gw.health 用量、停止后状态为未运行 |
| `tests/test_metrics.py` | 滚动窗口边界、过期样本裁剪、错误率与样本数/失败数 |
| `tests/test_health_api.py` | unknown/ok/degraded 判定、延迟与最近错误码、用量汇总 |
| `tests/test_circuits_api.py` | 403、原因缺失 400、原因超长 422、TTL 422、force-open/reset、审计落库与 Redis 镜像、单模型隔离、2137 键兼容 |
| `tests/test_readyz.py` | 全部就绪 200、无模型 503、全部熔断 503、DB 不可达 503、Redis 不可达 503、healthz 恒 200 |
| `tests/test_routing.py` | open 模型被排除、全部 open 无可选、half-open 仍可路由 |
| `tests/test_stub_control.py` | 编程式厂商驱动真实探测链路、stub 控制面默认关闭 |
| `tests/test_route_integration.py` | 起本地 HTTP 桩厂商：force-open 后 `select_route` 选中备用模型并发出真实 HTTP 调用，主模型厂商调用次数为 0、固定 probe 提示词、max_tokens=1；全部熔断时无候选；`/api/gw/route` 不存在（404） |
| `tests/test_param_validation.py` | provider/model 白名单：空格、`*`、`..`、斜杠注入均 422，且 Redis 不产生新键 |
| `tests/test_security.py` | 仅身份头 401、缺 Authorization 401（带 WWW-Authenticate）、Basic 401、错 token 403、正确 token 200 且审计 actor=gateway-admin |
| `tests/test_usage_attribution.py` | 纯单元（fake session，不连 PG/Redis）：成功/失败探测结果的 `gw.health`、`is_probe=true`、tokens、org/site 为空、created_by |

## 5. Redis 键设计

| 键 | 类型 | 字段/成员 | 写入方 | 说明 |
| --- | --- | --- | --- | --- |
| `gw:probe:last:{provider}:{model}` | hash | `ts_ms`、`latency_ms`、`ok`、`error_code`、`at` | 探测任务 | 最近一次探测结果，无 TTL，读取时按 `ts_ms` 判断是否 stale |
| `gw:probe:win:{provider}:{model}` | zset | member=`{ts_ms}:{0\|1}:{rand}`，score=ts_ms | 探测任务 | 5 分钟滚动窗口；读取时按分数裁剪，member 前缀区分成功/失败 |
| `gw:probe:lasterr:{provider}:{model}` | string | 错误码 | 探测任务 | 最近一次失败的错误码；成功后删除 |
| `gw:cb:{provider}:{model}` | hash 或 string | hash：`state`、`opened_at`、`open_until`、`reason`、`source`；string：`open`/`closed` + TTL | 本服务与网关运行时（2137） | 熔断状态共享键 |
| `gw:circuit:audit` | list | JSON 字符串 | 手动干预接口 | 审计镜像，`LTRIM 0 499` 保留最近 500 条 |

窗口读取口径：`samples` 为窗口内全部样本数，`failures` 为失败数，`error_rate = failures / samples`（无样本时为 `null`）。探测间隔 60 秒时，单模型窗口最多约 5～6 个样本。

## 6. 接口

### 6.1 `GET /healthz`（进程存活）

恒返回 200，用于容器 liveness：

```json
{"status": "alive", "version": "1.0.0", "uptime_seconds": 5.779, "probe_scheduler": "running"}
```

### 6.2 `GET /readyz`（依赖就绪）

检查 PostgreSQL、Redis 可达性，并要求至少 1 个模型可用（模型启用、厂商启用、熔断非 open）。就绪返回 200，任一失败返回 503 并在 `failed` 中列出失败项：

```json
{
  "status": "ready",
  "failed": [],
  "checks": {
    "database": {"ok": true, "error": null},
    "redis": {"ok": true, "error": null},
    "models": {"ok": true, "usable": 3, "configured": 3, "unavailable": [], "circuit_check": "ok"}
  }
}
```

Redis 不可达时 `models.circuit_check` 为 `skipped`，模型可用性按“启用且厂商启用”计数，避免就绪探针因缓存故障产生级联误判。

### 6.3 `GET /api/gw/health/providers`

返回每个模型的探测状态与熔断状态：

```json
{
  "count": 3,
  "window_seconds": 300,
  "providers": [
    {
      "provider": "atlas",
      "model": "atlas-mini",
      "enabled": true,
      "provider_enabled": true,
      "probe_enabled": true,
      "probe_status": "ok",
      "last_probe_at": "2026-12-06T02:03:46.933000+00:00",
      "latency_ms": 1,
      "window": {"seconds": 300, "samples": 2, "failures": 0, "error_rate": 0.0},
      "last_error_code": null,
      "circuit": {"state": "open", "open_remaining_seconds": 120, "reason": "vendor latency incident", "opened_at": "2026-12-06T02:03:46.933000+00:00", "source": "manual"},
      "routable": false
    }
  ]
}
```

`probe_status` 判定：无样本或最近样本超过 `GW_STALE_SECONDS` → `unknown`；最近一次失败或窗口错误率 ≥ `GW_DEGRADED_ERROR_RATE` → `degraded`；其余 → `ok`。

`circuit.state` 为 `closed` / `open` / `half-open`。`open` 时 `open_remaining_seconds` 为剩余秒数（向上取整），到期后读取结果自动变为 `half-open` 且剩余秒数为 0。

### 6.4 `POST /api/gw/circuits/{provider}/{model}/force-open`

请求头：`Authorization: Bearer <GW_ADMIN_TOKEN>`。密钥只从服务端环境变量读取；缺失或不是 Bearer 格式返回 401 `missing_bearer_token`，密钥不匹配返回 403 `invalid_admin_token`，服务端未配置密钥返回 403 `admin_auth_not_configured`。本服务不读取、不信任 `X-Actor-*` 等客户端自带身份头。

请求体：

```json
{"reason": "vendor latency incident", "ttl_seconds": 120}
```

`reason` 必填且不能为空白；缺失/空白返回 400 `reason_required`，超过 500 字符返回 422 `reason_too_long`，`ttl_seconds` 非正数返回 422。鉴权失败见上，未知模型返回 404。

真实鉴权响应（curl 实测）：

```text
POST .../force-open（无 Authorization）      -> 401 WWW-Authenticate: Bearer {"detail":{"code":"missing_bearer_token"}}
POST .../force-open（Bearer wrong-token）    -> 403 {"detail":{"code":"invalid_admin_token"}}
POST .../force-open（仅 X-Actor-* 身份头）   -> 401 {"detail":{"code":"missing_bearer_token"}}
```

路径参数先过白名单再拼 Redis 键：`provider` 与 `model` 必须匹配 `^[A-Za-z0-9._-]{1,64}$`，且不允许 `.`/`..` 这类点段。不合法（空格、`*`、斜杠、`../` 注入等）返回 422 `invalid_identifier`，不会向 Redis 写入任何键；`reset` 端点同样校验。

真实响应（节选）：

```json
{"provider": "atlas", "model": "atlas-mini", "previous_state": "closed", "state": "open", "open_remaining_seconds": 120, "reason": "vendor latency incident"}
```

### 6.5 `POST /api/gw/circuits/{provider}/{model}/reset`

同样要求原因与管理员角色，成功后状态回 `closed`、剩余秒数 0，并再写一条审计。

### 6.6 `GET /api/gw/circuits/audit`

返回最近审计记录（管理员）：`actor`、`actor_role`、`action`、`reason`、`before_state`、`after_state`、`created_at`，同时存在于数据库 `gw_circuit_audit` 与 Redis 列表。

### 6.7 `GET /api/gw/usage/summary`

按 `feature_code`、`provider`、`model` 聚合用量，用于核对 `gw.health` 探测消耗：

```json
{"feature_code": "gw.health", "since": "...", "items": [{"feature_code": "gw.health", "provider": "atlas", "model": "atlas-mini", "calls": 2, "tokens": 10, "failures": 0}]}
```

### 6.8 路由选型库函数（非对外接口）

本服务没有对外路由端点，也**不接收用户 prompt**。手动熔断后的流量切换由网关运行时（2137）读取共享熔断键完成；本仓库只提供库函数 `app/routing.py:select_route`（入参为数据库会话、厂商客户端与配置，无任何用户内容），返回候选顺序与实际选中项，不发起调用。`tests/test_route_integration.py` 用本地 HTTP 桩厂商演示该链路：force-open 后选中 `atlas/atlas-standard`，由调用方用 `HttpProvider.complete` 发出一次固定探针调用，主模型厂商调用次数为 0。生产网关不得把用户请求交给本服务中转（见 §10）。

## 7. 对接点说明

### 7.1 与 2137 共享熔断键

键模板固定为 `gw:cb:{provider}:{model}`，可通过 `GW_CIRCUIT_KEY_TEMPLATE` 覆盖。本服务读取时兼容三种布局：

1. hash：`state`、`opened_at`、`open_until`、`reason`、`source`（本服务写入格式）；
2. JSON 字符串：`{"state": "open", ...}`；
3. 纯字符串：值为 `open`/`closed`，用键 TTL 表示剩余时间（2137 可能采用的简化格式）。

契约：2137 自动开断时写入 `state=open` 与 `open_until`（epoch 毫秒）；本服务 force-open/reset 会把键统一改写为 hash。若 2137 只接受字符串值，需要在联调时确认写入顺序（本服务已兼容读取字符串，但写入为 hash）。half-open 由“open 且 `open_until` 已过期”推导，不依赖对端显式写入。

### 7.2 探测用量与配额

每次探测写一行 `gw_usage_record`：`feature_code=gw.health`、`max_tokens=1`、`is_probe=true`、成功/失败与错误码、耗时。用量汇总服务可按 `feature_code + provider + model + created_at` 聚合，无需解析 Redis。`org_id`/`site_id` 在探测场景为空：本服务是平台级运维面，用量按平台账号归集，不写租户上下文，也不参与租户维度查询与展示。

### 7.3 管理面认证（S2-IAM 对接点）

接口契约：所有管理写操作（force-open、reset）与审计查询要求 `Authorization: Bearer <GW_ADMIN_TOKEN>`。`GW_ADMIN_TOKEN` 只从环境变量读取、不写入仓库与数据库；比较使用 `hmac.compare_digest`，避免时序侧信道。缺失/格式错误返回 401（带 `WWW-Authenticate: Bearer`），不匹配返回 403，服务端未配置返回 403 `admin_auth_not_configured`（默认即不可用，需显式配置后才开放管理面）。

生产由 S2-IAM 在鉴权后解析令牌并注入服务端共享密钥，**本服务不解析 JWT、不信任任何客户端自带身份头**（`X-Actor-Id` / `X-Actor-Role` 一律忽略）。审计操作人固定记为 `gateway-admin`、角色取 `GW_ADMIN_ROLE`；若需记录真实操作人，应在 IAM 侧审计或由网关注入经签名的身份断言后再扩展 `app/security.py`。密钥轮换需重启进程（启动时加载）。

轮换流程：先设 `GW_ADMIN_TOKEN_PREVIOUS=旧值`、`GW_ADMIN_TOKEN=新值` 并重启，旧调用方在窗口内仍可认证（两个值都用 `hmac.compare_digest` 比较）；观察一个发布窗口后清空 `PREVIOUS` 并重启，旧令牌立即 403。只配置 `PREVIOUS` 而不配置 `ADMIN` 时管理面仍视为未配置（403 `admin_auth_not_configured`），不会因残留旧值而开放。

### 7.4 厂商调用适配器

`ProviderClient.complete(model, prompt, max_tokens)` 是唯一对接面。`stub` 模式用于离线演示与测试；`http` 模式按 `GW_PROVIDER_ENDPOINTS`（`{"atlas": {"base_url": "...", "api_key_env": "ATLAS_API_KEY"}}`）向 `/v1/chat/completions` 发起请求，密钥只从环境变量读取。探测失败统一转成 `ProviderError(code)`，不会中断调度。

## 8. 验收对照

| 需求 | 实现位置 | 测试用例 | 结果 |
| --- | --- | --- | --- |
| 每 60 秒对每个启用模型探测，固定提示词、max_tokens=1 | `app/probes.py:130` `run_once`、`app/probes.py:151` `_probe_one`、`app/main.py:43` 调度器启动 | `test_probe_round.py::test_round_probes_every_enabled_model_with_minimal_call`、`test_probe_scheduler.py` | passed |
| 探测用量计入 `feature_code=gw.health` | `app/usage.py:14` `record_usage`、`app/probes.py:208` `_flush_usage` | `test_probe_round.py::test_round_probes_every_enabled_model_with_minimal_call`、`test_health_api.py::test_usage_summary_filters_probe_feature` | passed |
| 探测用量归属（单元测试，不连真库） | `app/usage.py:14` `record_usage`、`app/probes.py:208` `_flush_usage` | `test_usage_attribution.py::test_probe_outcome_maps_to_platform_health_usage`、`::test_failed_probe_still_records_health_usage_with_error_code`（fake session，无 PG/Redis） | passed；`feature_code=gw.health`、`is_probe=true`、`max_tokens=1`、tokens 2、org/site 为空 |
| 可按厂商关闭探测，且不产生用量 | `app/probes.py:103` `list_targets`、`app/config.py:39` 环境开关、`gw_provider.probe_enabled` | `test_probe_round.py::test_provider_switch_skips_probing_and_usage`、`::test_environment_switch_disables_provider` | passed |
| 探测失败不崩溃，下一轮继续 | `app/probes.py:172-180` 异常归一化 | `test_probe_round.py::test_failure_is_recorded_and_next_round_continues`、`::test_timeout_is_recorded_as_error_code` | passed |
| Redis 存最近延迟、5 分钟错误率、最近错误码 | `app/health_metrics.py:28` `record_probe`、`:65` `read_probe_health` | `test_metrics.py`、`test_health_api.py::test_providers_endpoint_reports_probe_measurements` | passed |
| `GET /api/gw/health/providers` 返回探测与熔断状态、剩余秒数 | `app/health.py:49` `build_provider_rows`、`app/api/health.py:42` | `test_health_api.py`、`test_circuits_api.py::test_expired_open_window_reads_as_half_open` | passed |
| 熔断状态读取兼容 2137 的 `gw:cb:{provider}:{model}` | `app/circuits.py:129` `read_circuit` | `test_circuits_api.py::test_reads_plain_string_key_from_other_writer`、`::test_read_circuit_handles_missing_key` | passed |
| force-open 仅网关管理员，必须填原因，写审计（操作人/动作/原因/时间/前后状态） | `app/api/circuits.py:48` `force_open`、`app/audit.py:12` `write_audit`、`app/security.py` `require_gateway_admin` | `test_circuits_api.py::test_missing_bearer_token_is_unauthorized`、`::test_invalid_admin_token_is_forbidden`、`::test_reason_is_required`、`::test_force_open_then_reset_with_audit` | passed |
| force-open 后 open 剩余秒数正确，reset 回 closed | `app/circuits.py:182` `apply_force_open`、`:216` `apply_reset` | `test_circuits_api.py::test_force_open_then_reset_with_audit` | passed |
| force-open 单模型不影响其他模型 | `app/circuits.py` 按键隔离、`app/routing.py:14` | `test_circuits_api.py::test_force_open_only_affects_target_model`、`test_routing.py` | passed |
| 全部模型熔断时 `/readyz` 503、`/healthz` 200 | `app/health.py:108` `collect_readiness`、`app/api/health.py:19/32` | `test_readyz.py::test_readyz_fails_when_every_circuit_is_open`、`::test_readyz_fails_when_no_model_is_configured` | passed |
| DB/Redis 不可达时 `/readyz` 503 并列出失败项 | `app/health.py:108` | `test_readyz.py::test_readyz_fails_when_database_is_down`、`::test_readyz_fails_when_cache_is_down` | passed |
| 并发探测 | `app/probes.py:134` 信号量 + `asyncio.gather` | `test_probe_round.py::test_round_probes_models_concurrently`（6 模型，调用发起间隔 <200ms） | passed |
| 422 负例 | `app/schemas.py`、`app/api/circuits.py:19` | `test_circuits_api.py::test_reason_is_required`（超长 422）、`::test_ttl_validation` | passed |
| force-open 后真实流量切到备用模型（AC1） | `app/routing.py` `select_route` + `app/providers/http.py` `HttpProvider.complete`（库函数，无对外端点） | `test_route_integration.py::test_force_open_sends_provider_client_to_backup_vendor`（本地 HTTP 桩厂商，断言主模型 0 次调用、备用模型收到固定探针） | passed（与 test_security 合并 8 passed in 11.58s） |
| provider/model 路径参数白名单，非法值 422 且不写 Redis | `app/api/circuits.py:22` `_validate_identifier` | `test_param_validation.py`（空格、`*`、`..`、斜杠注入、超长） | passed |
| 写操作要求服务端共享密钥，客户端身份头不被信任 | `app/security.py` `require_gateway_admin`、`app/config.py` `admin_token` | `test_security.py` 5 例（仅身份头 401、缺 Authorization 401、Basic 401、错 token 403、正确 token 200） | passed |

说明：订单验收条目要求“force-open 未填写原因返回 400”，实现按 400 返回；422 用于字段格式非法（原因超长、TTL 非正）。

## 9. 运维手册片段

### 9.1 看健康

```bash
curl -s "$GW_BASE/api/gw/health/providers" | jq '.providers[] | {provider, model, probe_status, latency_ms, error_rate: .window.error_rate, circuit: .circuit.state, remaining: .circuit.open_remaining_seconds}'
```

- `probe_status=degraded`：先看 `last_error_code` 与 `window.error_rate`；连续失败通常是厂商限流、密钥失效或网络策略变更。
- `probe_status=unknown`：最近探测超过 `GW_STALE_SECONDS`，检查调度器是否运行（`/healthz` 的 `probe_scheduler`）、单轮是否被异常卡住。
- `circuit.state=open`：该模型已从路由候选剔除（`routable=false`），确认 2137 是否已自动开断，避免重复处置。

### 9.2 手动熔断与恢复

```bash
curl -s -X POST "$GW_BASE/api/gw/circuits/atlas/atlas-mini/force-open" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $GW_ADMIN_TOKEN" \
  -d '{"reason": "vendor latency incident", "ttl_seconds": 300}'

curl -s -X POST "$GW_BASE/api/gw/circuits/atlas/atlas-mini/reset" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $GW_ADMIN_TOKEN" \
  -d '{"reason": "vendor recovered"}'
```

`ttl_seconds` 省略时使用 `GW_CIRCUIT_OPEN_SECONDS`；恢复前确认厂商侧已恢复，否则下一轮探测失败会再次暴露问题。审计可用 `GET /api/gw/circuits/audit` 或直接查询 `gw_circuit_audit`。

### 9.3 探测开关

两种方式，均不会删除历史指标：

1. 厂商级（持久）：把 `gw_provider.probe_enabled` 置为 false，下一轮生效；
2. 环境级（临时）：`GW_PROBE_DISABLED_PROVIDERS=atlas,beacon`，重启后生效。

关闭后该厂商不产生 `gw.health` 用量；重新开启时窗口内旧样本仍在，若刚恢复建议先 `reset` 熔断并观察一轮。

### 9.4 `/readyz` 失败排查顺序

`failed` 数组按 `database → redis → models` 顺序给出，逐项处理：

1. `database`：确认 DSN、网络策略与实例状态；`psql "$DATABASE_URL" -c 'select 1'`。
2. `redis`：`redis-cli -u "$REDIS_URL" ping`；本服务兼容 Redis 3.0（RESP2、单字段 HSET），若报 `unknown command 'HELLO'` 检查 `GW_REDIS_PROTOCOL=2`。
3. `models`：`usable=0` 时查看 `checks.models.unavailable` 的 `reason`（`disabled`、`circuit_open`、`provider_disabled`），核对 `gw_model`/`gw_provider` 的启用位与熔断键；`circuit_check=skipped` 表示 Redis 故障导致熔断检查跳过，先修 Redis。

`/healthz` 与依赖无关，始终 200；编排应同时使用 liveness 与 readiness，避免依赖抖动导致容器重启。

## 10. 已知边界与风险

- **多副本重复探测**：调度器是进程内的，未实现分布式选主；多副本部署会重复探测并重复记 `gw.health` 用量。当前建议单副本运行探测，或后续用 Redis `SET NX PX` 租约选主。
- **轮末批量写用量**：每轮探测结束后用一个事务写全部用量行；若进程在厂商调用后、提交前崩溃，该轮用量行会丢失（Redis 指标仍在）。下一轮会继续，不会卡死。
- **Redis 3.0 约束**：为兼容现网 3.0.504，代码固定 RESP2、避免多字段 HSET 与新命令；升级到 Redis 6+ 后可放开这些限制。
- **自动熔断不在本单范围**：本单负责探测、查询与手动干预；阈值触发的自动开断由网关运行时（2137）写入共享键。两服务同时写同一键时需要约定以谁为准，联调阶段需确认。
- **无样本时错误率为 null**：前端/告警需把 `null` 当作“未知”，不要按 0 处理。
- **认证是共享密钥**：写接口只认 `Authorization: Bearer <GW_ADMIN_TOKEN>`，不解析 JWT、不接受客户端身份头；密钥只从环境变量读取、不落仓库，轮换需重启。若密钥泄露，任何能直达管理面的人都能手动熔断，必须限制管理面网络暴露并由 S2-IAM 侧审计真实操作人。
- **平台级运维面，不是租户数据面**：本服务只处理厂商/模型级健康指标与熔断状态，不存储、不返回任何 org 维度的业务数据；`gw_usage_record` 的 org/site 字段按平台账号写（探测行为空），不参与本服务的查询与展示。
- **不承担用户流量**：本服务没有对外路由端点，不接收用户 prompt 或用户内容，探测与路由演示只用固定合成提示词；不做重试、配额与计费。生产路由仍归网关核心（2137）。
- **键名长度**：provider/model 白名单限长 64 字符，超长配置无法通过手动干预接口操作（需先改配置）。
- **HTTP 适配器超时**：`HttpProvider` 客户端固定 10 秒，探测层再用 `GW_PROBE_TIMEOUT_SECONDS` 收紧；两者不一致时以更短者为准。
