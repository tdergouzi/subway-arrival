# Phase 0 离线回放与评估引擎（`poc/offline-eval/`）

严格对齐 [LOG_SCHEMA_V1.md](../schema/LOG_SCHEMA_V1.md)、[02-tech-architecture.md](../../docs/02-tech-architecture.md)（v0.6）、[04-phase0-poc-plan.md](../../docs/04-phase0-poc-plan.md)（v0.5）与 [M3-A 首批诊断报告](../../docs/reports/2026-12-29-m3a-batch1-analysis.md)。所有核心模块保持**零第三方依赖**（原生 macOS Python 3.9+ 直接运行），参数与算法逻辑解耦，便于 Phase 1 1:1 翻译为 Swift。

---

## 模块清单（T4.1 / T4.1-b + T4.2 + T4.3）

### 1. 静态拓扑与几何（T4.1 + T4.1-b）
- [topology_shanghai_poc.json](./topology_shanghai_poc.json)（v1.1）：上海实测线 **WGS-84** 静态拓扑种子
  - 覆盖 **1 号线（人民广场 ↔ 彭浦新村）**、**3/4 号线（上海火车站 ↔ 虹口足球场，含 3/4 共线与宝山路分叉标注）**、**8 号线（虹口足球场 ↔ 人民广场）**，预留 `L2` / `L9` / `L16` 扩展结构；
  - **T4.1-b 增强**：为 3 号线高架弯道补齐可选 `waypoints` 折点（L34 弯道 `cross_track` 误差由 `445m / 285m` 降至 `p50=9.6m / p95=33.6m`，`best` 档 GNSS 可用率由 `38.0%` 恢复至 `92.2%`）；微调 `L34 虹口足球场 / 上海火车站 / 东宝兴路` 站台 WGS-84 坐标；保守修正 8 号线高峰区间耗时先验并放宽 `peak_std`。
- [geo_topology.py](./geo_topology.py)：零依赖 WGS-84 几何、GCJ-02 偏移检测、支持 `waypoints` 折线的 1D 轨道投影以及双向有向路线视图 `DirectedRoute`。
- [verify_topology_coords.py](./verify_topology_coords.py)：坐标系、直线/折线比例、换乘站一致性与 P5 实测 WGS-84 校验脚本。

### 2. 单趟日志质检（T4.2）
- [inspect_trip.py](./inspect_trip.py)：单趟日志自动质检与地下信号诊断脚本（单机/双机 GT 合并、`undo` 撤回、`10s` 切档过渡态剔除、`0.8–30 Hz` 多频带与干净帧分离度、终到站停稳锚点评估、可选 `--plot` 与 `--json-out`）。

### 3. 正式 1D HSMM 离线引擎与批量消融评测（T4.3）
- [hsmm_engine.py](./hsmm_engine.py)：参数驱动的确定性 1D 网格 HSMM 核心算法（`AT_STATION / RUNNING / CREEPING / TUNNEL_STOPPED`），内置首批 5 趟实测暴露的 **4 项关键工程升级**：
  1. **双频带 IMU + `hVec` 单调特征融合**：`0.8–8 Hz`（裤兜主力+平静手持双向判据）+ `12–30 Hz`（手持抗干扰单向正互补，避免裤兜高频衰减误判停站）+ 1s 矢量平均水平加速度 `hVec`；内置抗混叠 Butterworth 低通 + 降采样支持 `100 / 50 / 25 Hz` 消融；
  2. **严格非对称陀螺仪干扰门控**：人动（`gyro > 0.15 rad/s` 或计步）时仅平滑降权，`AT_STATION` / `TUNNEL_STOPPED` 惩罚封顶 `0.03 nats/s`，绝不用人手晃动证伪停站；
  3. **防新车平滑滑行误冻结**：引入因果刹车减速检测与持续静置校验，平顺滑行期间优先走 `CREEPING`（`0.55×` 慢速推进）而非直接冻死在 `TUNNEL_STOPPED`，并采用保均值 Erlang / 高斯生存风险率与前 2 格停站硬保护杜绝跳站隧穿；
  4. **地下 Wi-Fi 定位抗滞后倒拉 + 站台空间展宽**：保留 `10s` 切档过渡态与 `15s` 时效门控，新增 **1s 同秒去重 + 地下无速度点 `sigma ≥ 120m` 保底 + 禁止单向倒拉约束 + 站台 `±90m` 空间展宽 + GNSS 速度一致性与 `4s` 时间去相关**；
  5. **统一节点 B 强提醒 + 尾风险轻提醒 `18s`（15~20s）超时自动升级强提醒模拟**。
- [calibrated_params.json](./calibrated_params.json)：结构化通用物理参数配置（当前标记为 `initial_physics_prior_t43`，严禁针对首批 4 趟写死站点特判，预留 M4-A LOTO-CV 标定冻结接口）。
- [trips_manifest.json](./trips_manifest.json)：行程清单管理（划分 `dev / holdout`、自动隔离 `preflight` 与 `0923_L1` 换乘样本、覆写 `effective_posture` 真实姿态）。
- [eval_suite.py](./eval_suite.py)：批量逐目标站评测器（同步对比 **1D HSMM 融合**、**纯 IMU 盲跑**、**纯时刻表基线**）、`100 / 50 / 25 Hz` 分姿态降采样消融，以及内置 **`90s` 地下零锚点隧道临停 + `0%/50%/80%/100%` 用户晃动**回归压力测试。

---

## 快速运行命令

```bash
# 1. 核验 WGS-84 静态拓扑、弯道折线与 P5 实测投影
python3 poc/offline-eval/verify_topology_coords.py

# 2. 单趟通勤日志质检与地下信号诊断
python3 poc/offline-eval/inspect_trip.py poc/data/raw/<你的日志>.jsonl

# 3. 运行 T4.3 全量批量评测 + 100/50/25 Hz 分姿态消融 + 90s 临停压测
python3 poc/offline-eval/eval_suite.py \
  --params poc/offline-eval/calibrated_params.json \
  --split dev \
  --rates 100,50,25 \
  --json-out poc/offline-eval/out/t43_eval_summary.json \
  --md-out poc/offline-eval/out/t43_eval_report.md

# 4. 后续 M4-B 独立盲测集终评（冻结参数后只跑一次）
python3 poc/offline-eval/eval_suite.py \
  --params poc/offline-eval/calibrated_params.json \
  --split holdout \
  --rates 50
```

---

## 首批 4 趟（16 目标站）T4.3 基准速览

详见最新导出报表 [out/t43_eval_report.md](./out/t43_eval_report.md)（通用物理参数，零过拟合）：
- **强提醒漏报率**：`100 / 50 / 25 Hz` 全为 **`0.0%`（0/16）**；
- **`T_lead` 达标率**（常规 ≥ 60s / 极短 ≥ 45s）：全为 **`100.0%`（16/16，最小 `79.4s`）**；
- **延迟 P50 / P95**：`100 Hz` 为 **`-0.7s / +18.5s`**，`50 Hz` 为 **`+2.5s / +18.0s`**（均满足 P95 `≤ 20s`）；
- **提前 ≥ 2 站轻提醒泛滥率**：全为 **`0.0%`（0/16）**；
- **`0908_L1 中山北路`**（原滑行误冻结 `+74.4s`）修复至 **`+1.7s`**；**`1852_L1 延长路`**（原滞后 Wi-Fi 倒拉 `+54.8s`）修复至 **`+12.9s`**（防倒拉精准拦截 1 次）；
- **降采样消融趋势**：`50 Hz` 在 `hand` 姿态下与 `100 Hz` 持平（节点 B 命中 `58.3%`），而 `25 Hz` 因奈奎斯特 `12.5 Hz` 截断 `12–30 Hz` 手持频带导致 `hand` 命中率下滑至 `50.0%`；生产候选采样率继续锁定 `50 Hz / 100 Hz`，待补齐 `8–12` 趟进入 M4-A LOTO-CV 冻结。
