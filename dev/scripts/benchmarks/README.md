# v1.70 基准与可观测性设施

本目录是 v1.70 M0 的性能/回归基线工具，对应验收门槛（`docs/v1.70-optimization-plan.md` §2.3）：

| 指标 | 门槛 |
|---|---|
| scheduler tick p95 | < 50 ms（200 runs / 1k steps 种子库） |
| 关键读接口 p95 | < 100 ms |
| 唤醒投递延迟 p95 | < 1 s（不含模型推理） |
| 前端首屏 / 请求数 | < 1.5 s；请求数按页签记录（helper，见下） |

所有脚本从 `dev/` 目录运行（`pytest.ini` 的 `pythonpath` 相对该目录）：

```bash
cd dev
```

## 1. 种子库（200 runs / 1k steps）

```bash
python -m scripts.benchmarks.seed --output /tmp/anvil-bench.db --force
python -m scripts.benchmarks.seed --output /tmp/anvil-bench.db --runs 50 --steps 250
```

- 默认生成 **200 tasks / 200 workflows / 200 runs / 1000 workflow_steps**；逻辑内容确定性：相同参数两次构建的 `digest` 相同。
- 数据形态：50% done、20% in_progress、10% in_review、10% todo、10% closed；每个 run 附带 activities / audit / token_usage / events，读接口与调度查询的压力接近真实库。
- `--force` 覆盖已有文件；不加时脚本拒绝覆盖。
- `--json` 输出 manifest（含 `digest`），可用于比对两台机器/两次生成是否同一基线。
- 种子库不含真实进程、租约过期、system_restart run，因此 tick 不会 spawn 或复活 run；`in_progress` 的最后一个 step 处于 running（run 无 native session），monitor/nudge 不产生副作用。

> `--seed` 参数目前仅写入 manifest，内容由 `--runs/--steps` 完全决定；保留给后续加入扰动分布时使用。

## 2. 计时基准

```bash
python -m scripts.benchmarks.timing \
  --seed-db /tmp/anvil-bench.db --samples 20 --warmup 2 \
  --output /tmp/anvil-bench.json
```

输出 JSON 结构：

```jsonc
{
  "meta": {"generated_at": "...", "python": "...", "platform": "...",
           "seed": {"digest": "...", "runs": 200, "steps": 1000, "counts": {...}}},
  "scheduler_tick": {
    "tick": {"count": 20, "p50_ms": 12.3, "p95_ms": 18.7, "max_ms": 24.0, ...},
    "phases": {"advance.advance_workflows": {...}, "reconcile.reconcile": {...}}
  },
  "read_apis": {
    "apis": {
      "/api/v1/tasks": {...},
      "/api/v1/tasks/{id}": {...},
      "/api/v1/runs": {...},
      "/api/v1/workflows/{id}/slices": {...}
    },
    "overall": {...}
  },
  "wake_delivery": {"wake_delivery": {"p95_ms": 0.4, ...}, "delivered": 20},
  "thresholds": {"scheduler_tick_p95_ms": 50.0, ...},
  "gate": {"scheduler_tick": true, "read_apis": true, "wake_delivery": true}
}
```

- **每个 tick / 唤醒样本都使用种子库的独立副本**，避免 tick 间的状态写入影响后续样本；`--workdir` 可保留这些副本便于排查。
- 读接口通过真实 ASGI app + `TestClient`（`test_auth` 旁路）发起，衡量的是端点完整处理时间。
- 唤醒投递从 `wake_service.enqueue` 到 scheduler 把 `wake_requests.status` 写成 `done`（DB + dispatch）；**不含** daemon stdin 写入和模型推理。
- `p95` 使用线性插值；样本少时 p95 接近 max。
- 进程退出码：全部 gate 通过为 0，否则为 1（便于 CI/本地脚本使用）。阈值常量在 `timing.THRESHOLDS`。
- 计时会受机器负载影响；比较回归时固定机器、先 warmup，并看多次运行的中位数而非单次 p95。
- **M0 阶段先记录基线**：若 gate 未通过，说明对应 P1 优化尚未落地，应原样记录并用同一脚本复测；不要通过放松阈值或裁剪种子来“通过” gate。

### 调度 phase 计时与 >500ms 告警

`Scheduler.tick_once` 会为每个 phase 记录耗时到 `Scheduler.last_phase_timings_ms`（`<domain>.<phase>`，例如 `reconcile.reconcile`），并记录 `last_tick_ms`。

超过阈值时写 warning：

```
scheduler phase reconcile.reconcile took 812.4ms (threshold 500.0ms)
```

阈值由环境变量控制：

```bash
ANVIL_SCHEDULER_PHASE_WARN_MS=500 python backend/run_server.py   # 0 关闭告警
```

## 3. 慢 SQL 开关（dev-only）

默认关闭。开启后，SQLite trace 回调会估算每条语句的耗时，超过阈值写 warning：

```bash
ANVIL_SLOW_SQL_MS=50 python backend/run_server.py
# 或配合基准脚本
ANVIL_SLOW_SQL_MS=50 python -m scripts.benchmarks.timing --seed-db /tmp/anvil-bench.db
```

```
slow SQL 63.2ms: SELECT ... FROM activities WHERE ...
```

- 实现：`anvil.db.install_slow_sql_tracer`；每条连接独立安装（`ANVIL_SLOW_SQL_MS > 0` 时）。
- 计时是相邻 trace 回调之间的墙钟差，近似**上一条**语句耗时；包含 Python/SQLite 调度开销，不是精确 profiler。
- 只在本地/基准环境使用；生产默认 0（关闭）。

## 4. 覆盖率快照

需要可选依赖 `coverage`：

```bash
python -m pip install -r scripts/benchmarks/requirements.txt
```

生成快照并保存为基线：

```bash
cd dev
python -m scripts.benchmarks.coverage_snapshot \
  --targets tests/api tests/graph \
  --output /tmp/coverage.json \
  --baseline scripts/benchmarks/baselines/coverage.json --save-baseline
```

与基线比较（列出回退文件；`--tolerance` 为允许的百分点下降）：

```bash
python -m scripts.benchmarks.coverage_snapshot \
  --from-json /tmp/coverage.json \
  --baseline scripts/benchmarks/baselines/coverage.json \
  --compare --tolerance 0.5
```

快照 JSON 只保留 `totals`（总体百分比/语句数/缺失行）与 `files`（每文件百分比），便于 diff 与长期保存。比较结果为 `{ok, overall_delta, regressions[]}`；有回退时退出码为 1。

> 基线文件由评审后显式 `--save-baseline` 更新；不要用每次 CI 的随机结果直接覆盖基线。
>
> v1.70 评审修复的基线已提交在 `scripts/benchmarks/baselines/coverage.json`
> （在最终 HEAD 上跑全量 `tests` 生成）。更新流程：先跑一次不带
> `--save-baseline` 的快照并与现有基线比较（应无回退），确认后再
> `--save-baseline` 覆盖。

## 5. 前端请求数与首屏计时

`dev/frontend/src/api/requestTiming.ts` 提供纯函数 helper；`client.ts` 的 `authFetch` 在启用时记录每个请求（按路径/方法聚合，有界内存），只统计到响应头返回，不含 body 读取时间。

- 仅开发构建自动暴露并启用 `window.__anvilPerf`；生产构建不安装、不计数。首屏计时起点在 `main.tsx` 加载时记录。
- 在浏览器控制台：

```js
// 首屏数据渲染完成后标记终点；stats 给出首屏耗时与本次启动以来的请求数
__anvilPerf.markFirstLoadReady();
__anvilPerf.stats();          // { total, byPath, byMethod, errorCount, firstLoadMs, ... }

// 读取并开始新的统计窗口（适合比较页签/频道切换前后的请求数）
__anvilPerf.stats({ reset: true });

// 需要时手动关闭/重新开启
__anvilPerf.enable(false);
__anvilPerf.enable();
__anvilPerf.reset();
```

- 典型用法：刷新页面后等待首屏渲染，执行 `markFirstLoadReady()` + `stats()` 得到首屏计时与首屏请求数；切换页签/频道前后各取一次 `stats({reset: true})` 即可比较增量请求数。
- 该 helper 目标是请求数与首屏计时，不引入 E2E/浏览器自动化依赖；需要更细的渲染 timeline 时用浏览器 Performance 面板配合。

## 6. 建议的回归流程

1. 生成/复用固定种子库并记录 `digest`。
2. 运行 `scripts.benchmarks.timing`，保存 JSON。
3. 与上一次基线 JSON 对比三个 p95；gate 失败时先看 `scheduler_tick.phases` 定位 phase。
4. 需要 SQL 细节时设置 `ANVIL_SLOW_SQL_MS` 重跑。
5. 结构/测试治理后生成覆盖率快照并与基线比较。
6. 发布/大改前跑 P0 soak（见 §7），确认没有永久 `suspended` 堆积或终态复活。

## 7. P0 soak（正确性门禁，#149）

`soak.py` 是 v1.70 P0 出口门禁的可重复混沌脚本：在隔离 workdir 中初始化独立数据库，循环执行重启恢复、suspend/resume、并发取消、对账 report→repair、终态守卫与 `waiting_human` 保持，并用真实 `Scheduler.tick_once` 驱动多个 tick。

```bash
# 短跑（本地快速验证）
python -m scripts.benchmarks.soak --minutes 1

# 门禁要求的 1 小时 soak，输出 JSON 存档
python -m scripts.benchmarks.soak --minutes 60 --output /tmp/soak-p0.json

# 加确定性基准数据量（可选；默认只建 schema + 受控场景行）
python -m scripts.benchmarks.soak --minutes 60 --seed-runs 200 --seed-steps 1000
```

- 每轮覆盖：忙碌角色导致 tick 1 跳过、后续 tick 必须恢复的 restart run；普通 `suspended/system_restart`；suspend→resume→complete；并发取消（CAS 获胜）与取消后的 submit 尝试；对账报告后 run 完成/转 waiting_human 的跳过；终态种子 + 复活尝试；独立的 `waiting_human` 保持。
- 两个断言（任一失败退出码为 1）：无永久 `suspended`（`waiting_human` 与 `recovery_exhausted` 的 environment 状态除外）；无终态 run 被复活。
- 输出 `stuck_suspended_count` / `revived_terminal_count` / `hard_anomaly_count` / `checks`，`--output` 保存完整 JSON。
- 默认 workdir 为临时目录，成功且未指定 `--workdir` 时自动删除；数据目录通过 `ANVIL_DATA_DIR`/`ANVIL_SQLITE_PATH` 固定到该 workdir，不触碰真实实例。

## 8. P1 出口门禁（#163）

`p1_gate.py` 把上面的种子库、计时基准、P0 soak 组合成一份归档 JSON，并补上
计时脚本缺的那一项：**空闲 CPU**（按生产 `ANVIL_SCHEDULER_INTERVAL` 节奏驱动
`Scheduler.tick_once`，采样 `time.process_time()` 得到单核占比；≥60 秒窗口）。

> **空闲 CPU 定义（#163 人工裁定）**：空闲指**没有 active/running run**。种子库为
> 压测 tick 故意保留 60 个 `running` 状态 workflow，因此采样前先把副本
> terminalize（tasks/workflows/runs/steps 改成终态，行数不变），确保
> `active_runs_remaining == 0`。报告里的 `idle_cpu.ruling` / `idle_cpu.terminalized`
> 记录该裁定与改写行数。备用口径（schema-only、无数据）也可用，但默认用保留行数的
> terminalized 种子副本，更接近“有历史数据但无活跃 run”的真实空闲实例。

```bash
cd dev
# 一次跑完并归档（生成种子库、20 样本计时、90 秒空闲 CPU、5 分钟 soak）
python -m scripts.benchmarks.p1_gate \
  --output scripts/benchmarks/results/p1-gate.json \
  --samples 20 --warmup 2 --idle-seconds 90 --soak-minutes 5
```

- 门禁标准（`docs/v1.70-optimization-plan.md` §2.3）：tick p95 < 50 ms、读接口
  p95 < 100 ms、唤醒投递 p95 < 1 s、空闲 CPU < 1%（单核）。
- `criteria` 逐项给出 `value/threshold/pass/measured`；**`gate.measured_all_pass`
  只覆盖 `measured: true` 的项**（tick/读接口/唤醒/空闲 CPU，及可选 P0 soak）。
- 报告显式区分两类：
  - `gate.measured_criteria`：参与通过判定的可测项；
  - `gate.manual_pending_criteria` + 顶层 `manual_pending`：未测项，逐项说明
    `status`（`manual-only` / `static`）与可复现 helper，**不参与 pass，也不填数字**。
- **前端首屏 / SSE→UI 在仓库内没有浏览器/DOM 测试缝**，标为 `manual-only` 并记录
  可用 helper（`window.__anvilPerf`、`GET /api/v1/events/stats`），不会填入未测数字。
  任务详情每页签请求数由 `frontend/src/pages/taskDetail/taskRefreshPlan.ts` 的纯函数
  与 vitest 覆盖，因此在 `manual_pending` 中标为 `static`（不是实测通过）。
- 退出码：可测项全部通过为 0，否则为 1；`--soak-minutes` 未给了就不计 P0 回归项。

## 9. 跨任务生命周期锁基线（#185）

`lock_benchmark.py` 测量 workflow 生命周期锁
（`workflows.workflow_lifecycle_lock`：进程内锁 + 每任务 DB lease）下，
N 个互不相关任务的完成时间与 tick 成本。生命周期锁作用域可配置
（`ANVIL_WORKFLOW_LOCK_SCOPE`，默认 `task`；`global` 为 v1.70 回退路径），
`--lock-scope {global,task}` 可直接选择要测量的模式，报告会把生效值写进
`configuration.lock_scope`。它自建确定性种子库（每个任务独立角色、固定
`--steps-per-task` 条串行步骤），不调用 agent/模型、不绑定端口、不碰真实
`data/`。每个 tick 通过有界 worker 池并发推进所有仍 running 的 workflow，再模拟
agent 完成（把刚启动的步骤置为 approved、run 置为 completed），无需真实执行。

```bash
cd dev
# 默认作用域（config 当前值，v1.71 默认 task）
python -m scripts.benchmarks.lock_benchmark \
  --tasks 24 --steps-per-task 6 --tick-interval-ms 0 --workers 4 \
  --output /tmp/lock-baseline.json
# 显式指定作用域，分别复现 global / task 基线
python -m scripts.benchmarks.lock_benchmark --lock-scope global \
  --tasks 24 --steps-per-task 6 --tick-interval-ms 0 --workers 4 \
  --output /tmp/lock-global.json
python -m scripts.benchmarks.lock_benchmark --lock-scope task \
  --tasks 24 --steps-per-task 6 --tick-interval-ms 0 --workers 4 \
  --output /tmp/lock-task.json
```

- 输出：`result.total_completion_ms`（N 个任务全部完成的墙钟时间）、
  `result.tick_cost`（每 tick 的 mean/p50/p95/max）、
  `result.tasks_advanced_per_tick`（逐 tick 推进任务数及 mean/min/max/total）；
  报告同时嵌入**精确命令**与配置、版本、种子 digest。
- `advance` 在锁被占用时返回 `busy`；worker 重试直到拿到锁，因此度量的是锁的
  串行临界路径，而不是跳过竞态。worker 数有界（默认 4）是因为大量忙等线程的
  GIL  convoy 会污染测量；种子库同时把 runtime/system 并发闸门放宽到 `--tasks`，
  避免治理上限掩盖锁本身。
- 全部数值仅用于同一环境的相对比较：固定机器、相同参数多次运行。一次默认运行
  约 1 秒，远低于 60 秒上限。

## 10. 全局锁 vs per-task 锁对比与默认切换（#187）

v1.71 起 `WORKFLOW_LOCK_SCOPE` 默认是 **`task`**：无关任务可并行推进，同一任务
仍串行；跨进程 per-task DB lease 不变。`global` 保留一个 release 作为显式回退。

作用域通过 `ANVIL_WORKFLOW_LOCK_SCOPE` 选择（启动前设置，需重启服务）：

| 值 | 作用域 |
|---|---|
| 未设置 / `task` | per-task（默认） |
| `global` | 进程级全局锁（v1.70 行为，回退用） |
| 其他任意值 | 确定性回退到默认 `task`（不报错；避免 typo 静默回退到全局锁） |

### 对比数字（#185 基准，同机同种子同配置）

命令（每个模式各跑 5 次；`cd dev`）：

```bash
# 全局锁（回退路径）
ANVIL_WORKFLOW_LOCK_SCOPE=global python -m scripts.benchmarks.lock_benchmark \
  --db /tmp/lock-bench-global.db --output /tmp/lock-global-N.json

# per-task 锁（v1.71 默认；也可直接不设该环境变量）
ANVIL_WORKFLOW_LOCK_SCOPE=task python -m scripts.benchmarks.lock_benchmark \
  --db /tmp/lock-bench-task.db --output /tmp/lock-task-N.json
```

固定配置：`--tasks 24 --steps-per-task 6 --tick-interval-ms 0 --workers 4`，
seed 185，种子 digest `1f6b9923ef30217e1fe60e73b93e8ff6af3cbb15c317dbf5e2c629578bba6332`，
7 tick，每 tick 推进 24 个任务（共 144 步），无 agent/模型调用。
环境：macOS 27.2.1 arm64，Python 3.14.5；每模式 5 次运行。

| 指标（5 次聚合） | global | task | 变化 |
|---|---|---|---|
| 总完成时间 mean | 882.4 ms | 639.3 ms | **-27.5%** |
| 总完成时间 sd / 范围 | 8.6 ms / 869.0–889.8 | 24.3 ms / 609.6–669.3 | 变异系数 1.0% → 3.8% |
| tick 成本 mean | 123.5 ms | 88.6 ms | **-28.3%** |
| tick 成本 p50 | 122.3 ms | 87.4 ms | -28.5% |
| tick 成本 p95 | 130.0 ms | 98.3 ms | -24.4% |
| tick 成本 max | 131.1 ms | 99.7 ms | -24.0% |
| tasks advanced / tick (mean/min/max) | 20.57 / 0 / 24 | 20.57 / 0 / 24 | 相同 |

> tick 的 mean/p50/p95/max 为 5 次运行各自摘要值的平均。两模式完成的任务数、
> tick 数、每 tick 推进数一致，差异来自进程内锁的串行临界路径：global 下 4 个
> worker 全部排队，task 下互不相关任务可并行。task 模式运行间波动略大
> （cv 3.8% vs 1.0%），但每次仍明显快于 global 的所有运行。

### 回退

```bash
# 在启动 backend 的进程环境中设置，然后重启服务
ANVIL_WORKFLOW_LOCK_SCOPE=global
```

回退后行为与 v1.70 一致（单个进程级 `RLock`）；DB lease、CAS、状态转换均不变。
v1.72 再评估是否删除 global 路径。

## 11. v1.8x 性能与隔离门禁（#241）

`scripts/benchmarks/v18x_perf.py` 构造一个固定的 **200-Slice** fixture（50 个
cycle × 4 个逻辑步骤；无网络、无真实模型），测量并输出 JSON 报告：

| 指标 | 口径 | 预算（p95） |
|---|---|---|
| `cold_packet` | 每个 Slice 的完整 Context Packet | 25 ms |
| `warm_packet` | 热唤醒增量包（wake note + 未读 + 状态） | 20 ms |
| `spawn` | 无 Slot 时 `decide(fresh)` + `bind` | 15 ms |
| `resume` | 有效 Slot 的 `decide(resume)` | 10 ms |
| `recovery` | 原生会话丢失后降级 `fresh_with_handoff` | 10 ms |
| `rework` | Slice 重做后的冷包重建 | 25 ms |
| `isolation` | 跨 Slice raw 泄漏数 | **必须 = 0（独立门禁）** |

固定采样口径（报告 `meta` 中记录）：fixture 内容确定性、单个 warm SQLite
连接、1 轮 warm-up、5 轮测量；p95 取线性插值。预算约为本机 p95 的 50–1000 倍，
足以容忍共享 CI runner 抖动，同时仍能拦住 N+1 / 二次方级别的数量级回归。
**性能通过不能抵消隔离失败**：`gate.isolation` 是独立键，单独断言。

#483 起报告还包含 `context_packet` 段：在固定 200-Slice fixture 上测量每个
Slice 冷包的字符数、估算 token 数（`memory_tiers.estimate_tokens`）与 SQL
语句数（trace callback），并与固定基线比较：

| 指标 | 基线（#500 契约块压缩后） | 约定目标 | gate 键 |
|---|---|---|---|
| `packet_chars` mean | 687.2 chars | ≤ 721.5（≤ +5%） | `packet_size` |
| `packet_tokens` mean | 262.2 tokens | ≤ 275.0（≤ +5%） | `token_cost` |
| `assembly_queries` mean | 82.0 SQL/packet | ≤ 53.0（≥ 35% 更少） | `assembly_queries` |
| `cold_packet` p95 | 0.635 ms（#492 基线） | ≤ 25 ms 硬预算或 ≤1.10× 基线 | `assembly_time` |

基线、目标与理由在 `v18x_perf.CONTEXT_PACKET_BASELINE` /
`CONTEXT_PACKET_TARGETS` / `CONTEXT_PACKET_TARGET_RATIONALE`，报告中的
`context_packet.comparison` 给出比值与查询数下降百分比。字符/token/查询数是
确定性的，故门禁严格；冷包耗时遵循 spec Appendix I（硬预算或 ≤1.10× 基线）。
本地实测（2026-12-18）查询数从 82.0 降至 48.75（-40.6%），冷包 p95 从
0.73 ms 降至 0.60 ms；包大小与 token 成本保持不变。#503 为每个 Slice 增加
必需证据契约块后，先压缩契约渲染（去掉重复字段/示例与长来源文案），再将
200-Slice fixture 的确定性基线更新为 687.2 chars / 262.2 tokens（约
130 chars/Slice 为必需契约块的最小内容；仍按 +5% 上限门禁，避免掩盖回归）。

运行：

```bash
cd dev
# 打印报告（退出码 0=全部通过，1=有门禁失败）
python -m scripts.benchmarks.v18x_perf

# 归档 JSON，便于 nightly 对比
python -m scripts.benchmarks.v18x_perf --output /tmp/v18x-perf.json

# pytest 门禁（默认套件会跳过，保持快速）
ANVIL_PERF=1 python3 -m pytest -m perf \
  tests/test_v18x_perf.py tests/test_v18x_isolation_gate.py
```

pytest marker `perf` 已在 `dev/pytest.ini` 注册；`ANVIL_PERF=1` 未设置时两个
测量用例 skip，仅保留毫秒级的 fixture/门禁形状单测。完整运行约 2–3 秒。

## 12. 历史数据夹具与性能基线门禁（#443 / #455）

`historical_perf.py` 构造一个固定“历史数据”合成库（默认 120 个历史任务 +
20 个归档任务 + 3 个重时间线任务 × 600 activities/人类 mention + 8 个排队
`projecting` run + 437 个历史/排队 run；固定时钟 2026-01-01，无网络/无真实
模型），用于性能硬化的可持续回归验收：

- 读接口：`/tasks`、任务详情、`/timeline`、`/runs`（全量/按任务）、工作流
  历史与 slices 的响应字节与延迟；
- 读路径 SQL 数：任务列表、timeline、按任务 runs、工作流历史、任务详情；
- 调度 tick：tick 耗时、各 phase 耗时与每 tick 重复 `pump(wake)` 的排队 run 数；
- 并发读连接内存：12 条并发 worker 经有界 SQLite 连接池（8）扫描重时间线的
  子进程 RSS 增量与等待计数；
- 系统指标出口：隔离 app 内请求 `GET /api/v1/system/metrics`（人类身份），
  校验 RSS/连接池/请求、scheduler 最近 tick 与 phase 耗时、SSE 计数、角色队列
  深度/背压/重试、主库与检查点库 + WAL 大小全部存在且类型/数值有效。

```bash
cd dev
# 只验证夹具确定性（同参数两次构建 digest 相同）
python -m scripts.benchmarks.historical_perf --verify-fixture

# 运行并归档基线（当前改造后基线已记录在 results/historical-baseline.json）
python -m scripts.benchmarks.historical_perf \
  --output scripts/benchmarks/results/historical-baseline.json

# opt-in 性能门禁（默认套件 skip，不做机器相关断言）
ANVIL_PERF=1 dev/scripts/test.sh -q -m perf tests/test_historical_fixture.py
```

门禁预算与理由在 `historical_perf.BUDGETS` / `BUDGET_RATIONALE`：#455 在
#444–#454 改造后收紧读接口载荷/SQL 数、调度 tick、排队重投（0.5）、并发读
RSS（≤256 MiB），并新增指标完整性 `metrics_completeness` 门禁；`gate_values`
包含 `read_response_bytes_max`、`read_api_p95_ms`、`read_sql_count_max`、
`task_list_sql_count`、`timeline_sql_count`、`scheduler_tick_p95_ms`、
`queued_run_repumps_per_tick`、`connection_rss_delta_mib`、
`metrics_completeness`。基线 JSON 的 `meta.fixture.digest` 与固定夹具内容绑定；
修改夹具后需重新生成基线并由 `tests/test_historical_fixture.py` 校验。

人类可见的 `GET /api/v1/system/metrics`（`anvil.perf_metrics`）只对人类 token
开放，返回同一组进程/数据库读数，供治理页和性能排查使用。

## 13. 执行不变量审计与基线快照（#468）

`execution_baseline.py` 在确定性种子库上采集执行内核基线，并把快照保存到
`scripts/benchmarks/results/execution-baseline.json`：

- `scheduler_tick.tick`：`Scheduler.tick_once` 耗时（每个样本使用独立副本）；
  `scheduler_tick.queries`：每个 tick 在调度连接上执行的 SQL 条数；`phases`：
  各 phase 耗时；
- `context_assembly`：`context_assembler.build_wake_packet` 耗时、SQL 查询数与
  渲染字符数；
- `read_apis`：`/tasks`、任务详情、`/runs`、工作流 slices 与
  `GET /api/v1/system/invariants` 的真实 ASGI 延迟；
- `invariant_audit`：只读不变量审计服务耗时、SQL 查询数与结果（种子库应为 0 违规）。

```bash
cd dev
# 采集并覆盖基线快照
python -m scripts.benchmarks.execution_baseline \
  --output scripts/benchmarks/results/execution-baseline.json

# 与已保存基线对比（超过 1 + tolerance 倍记为回归，退出码 1）
python -m scripts.benchmarks.execution_baseline \
  --compare-baseline scripts/benchmarks/results/execution-baseline.json
```

对应的只读审计入口为 `anvil invariants`（CLI）与
`GET /api/v1/system/invariants`（API，human-only）；确定性场景测试基座位于
`dev/tests/runtime_model/`（假时钟、假角色执行器、假运行时、故障注入与
Loop/Cycle 失败重放），测试见 `tests/test_invariant_audit.py`、
`tests/api/test_system_invariants_api.py`、`tests/cli/test_invariant_audit_cli.py`、
`tests/runtime_model/test_harness.py` 与 `tests/test_execution_baseline.py`。

## 14. 固定性能/soak CI 门禁与质量基线（#492）

`dev/scripts/check_perf_gate.py` 按 `dev/contracts/perf_soak_gate.json` 运行固定门禁：

- `v18x_perf`：200-Slice fixture 的 p95 预算（25/20/15/10/10/25 ms）、独立隔离门禁（leaks=0）
  以及 Context Packet 大小/token/查询数/耗时目标（`packet_size`、`token_cost`、
  `assembly_queries`、`assembly_time`）；
- `execution`：20 runs / 80 steps / 3 samples 的调度 tick、Context 组装、读接口、只读审计
  基线比较（相对容差；查询数单独 1.25x 上限；seed digest 必须一致；invariant audit 必须为 0 违规）；
- `slo`：20 runs / 80 steps / 3 samples 的 #491 SLO 基线比较；零基线指标严格（lease fence、
  phase failures、queue depth 等出现正值即失败）；Context Packet chars/tokens 偏差超 25% 失败；
- `soak`：`--max-rounds 2 --ticks-per-round 3 --interval 0` 的短 soak，要求 `passed=true`、
  stuck/revived/hard anomaly/orchestrator error 全为 0。

```bash
cd dev
python scripts/check_perf_gate.py --validate-only       # 快速校验配置与源基线哈希
python scripts/check_perf_gate.py --output /tmp/perf-soak-gate.json
python scripts/check_perf_gate.py --write-baseline      # 刷新 baselines/quality-gate.json
```

基线文件：`scripts/benchmarks/baselines/quality-gate.json` 记录源基线文件 sha256/seed digest
与审查过的记录值；`--validate-only` 会拦截源基线更新但未刷新基线的漂移。每个子基准在独立
子进程中运行，避免 `execution` 的 app shutdown 状态污染后续 SLO 采样。CI 的 `quality` job
运行完整门禁；本地 `dev/scripts/check-contracts.sh` 与 `dev/scripts/quality-gate.sh` 也会执行。
