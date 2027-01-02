# Phase 0 离线回放与评估引擎（`poc/offline-eval/`）

严格对齐 [LOG_SCHEMA_V1.md](../schema/LOG_SCHEMA_V1.md)、[02-tech-architecture.md](../../docs/02-tech-architecture.md)（v0.6）、[04-phase0-poc-plan.md](../../docs/04-phase0-poc-plan.md)（v0.6）与 [M4-A 标定与冻结报告](../../docs/reports/2026-12-31-m4a-calibration-freeze.md)。所有核心模块保持**零第三方依赖**（原生 macOS Python 3.9+ 直接运行），参数与算法逻辑解耦，便于 Phase 1 1:1 翻译为 Swift。

---

## 模块清单（T4.1 ~ T4.4 / M4-A 已冻结）

### 1. 静态拓扑与几何（T4.1 / v1.4）
- [topology_shanghai_poc.json](./topology_shanghai_poc.json)（`v1.4`）：上海实测线 **WGS-84** 静态拓扑种子
  - 覆盖 **1 号线（常熟路 ↔ 彭浦新村，12 站）**、**2 号线（中山公园 ↔ 人民广场，5 站）**、**3/4 号线（中山公园 ↔ 虹口足球场，9 站，含共线与弯道折线 `waypoints`）**、**8 号线（虹口足球场 ↔ 人民广场，5 站）**、**12 号线（天潼路 ↔ 陕西南路，5 站）**，预留 `L9 / L16` 扩展结构；
  - **`v1.3`（M4-A）**：按普通站/换乘站/核心枢纽三档保守校准平峰停站先验；**`v1.4`（M3-B）**：扩展 1 号线南段 3 站与 12 号线 5 站，经 `verify_topology_coords.py` 10 组跨线换乘校验全绿通过。
- [geo_topology.py](./geo_topology.py)：零依赖 WGS-84 几何、GCJ-02 偏移检测、支持 `waypoints` 折线的 1D 轨道投影以及双向有向路线视图 `DirectedRoute`。
- [verify_topology_coords.py](./verify_topology_coords.py)：坐标系、直线/折线比例、6 组跨线换乘一致性与 P5 实测 WGS-84 校验脚本。

### 2. 单趟日志质检（T4.2）
- [inspect_trip.py](./inspect_trip.py)：单趟日志自动质检与地下信号诊断脚本（单机/双机 GT 合并、`undo` 撤回、`10s` 切档过渡态剔除、`0.8–30 Hz` 多频带与干净帧分离度、终到站停稳锚点评估、三档精度拆分与 `--json-out` 导出）。

### 3. 正式 1D HSMM 离线引擎、批量消融与 8 折 LOTO-CV 标定（T4.3 + M4-A）
- [hsmm_engine.py](./hsmm_engine.py)：参数驱动的确定性 1D 网格 HSMM 核心算法（`AT_STATION / RUNNING / CREEPING / TUNNEL_STOPPED`），内置 **5 项通用物理工程升级**：
  1. **双频带 IMU + `hVec` 单调特征融合**：`0.8–8 Hz`（裤兜主力+平静手持双向判据）+ `12–30 Hz`（手持抗干扰单向正互补）+ 1s 矢量平均水平加速度 `hVec`；内置抗混叠 Butterworth 低通 + 降采样支持 `100 / 50 / 25 Hz` 消融；
  2. **严格非对称陀螺仪干扰门控**：人动（`gyro > 0.15 rad/s` 或计步）时仅平滑降权，`AT_STATION` / `TUNNEL_STOPPED` 惩罚封顶 `0.03 nats/s`，绝不用人手晃动证伪停站；
  3. **防新车平滑滑行误冻结**：引入因果刹车减速检测与持续静置校验，平顺滑行期间优先走 `CREEPING`（`0.55×` 慢速推进）而非直接冻死在 `TUNNEL_STOPPED`，并采用保均值高斯生存风险率与前 2 格停站硬保护杜绝跳站隧穿；
  4. **地下 Wi-Fi 定位抗滞后倒拉 + 站台空间展宽**：`10s` 切档过渡态 + `15s` 时效门控 + **1s 同秒去重 + 地下无速度点 `sigma ≥ 120m` 保底 + 禁止单向倒拉约束 + 站台 `±90m` 空间展宽 + GNSS 速度一致性与 `4s` 时间去相关**；
  5. **纯因果在线自适应怠速底噪死区 + Parseval 高频带宽归一化（M4-A Upgrade #5）**：仅利用低 `gyro`、无计步、低 `hVec`（`≤ 0.075`）且低 `0.8–2 Hz` 车体晃动（`≤ 0.045`）的平静静止帧在 `step(t)` 之后更新滑窗怠速估计（零未来泄露），仅抬升运动判据中点形成中性死区，通吃新/老车型空调风泵怠速底噪与 `50/100 Hz` 采样尺度。
- [calibrated_params.json](./calibrated_params.json)：**M4-A 正式冻结参数包**（`status: "frozen_m4a_v1"`，锁定生产采样率 `50 Hz` 与定位档位 `NearestTenMeters`，内嵌 8 折 LOTO-CV 折外成绩元数据；严禁在 M3-B 盲测前修改）。
- [calibrate_loto.py](./calibrate_loto.py)：严格 **8 折留一趟交叉验证（LOTO-CV）**与尾风险帕累托标定器，支持 `--freeze-out` 参数冻结与 `--golden-out` 导出 Phase 1 黄金回归快照。
- [trips_manifest.json](./trips_manifest.json)：行程清单管理（划分 `dev / holdout`、隔离 `preflight` / 换乘 / 单区间探针、维护 `effective_posture` 与 `train_type`）。
- [eval_suite.py](./eval_suite.py)：批量逐目标站评测器（对比 **1D HSMM 融合**、**纯 IMU 盲跑**、**纯时刻表基线**）、`50 / 100 / 25 Hz` **分姿态（`hand / pocket`）× 分车型（`new / old`）双维度消融**，以及确定性 **`90s` 地下零锚点隧道临停 + `0%/50%/80%/100%` 晃动**回归压力测试。
- [out/golden_regression_m4a.json](./out/golden_regression_m4a.json)：轻量确定性黄金回归基线（`369 KB`，含 8 趟行程关键时间戳后验概率与 31 目标站精确触发时刻，供 Phase 1 Swift 1:1 数值对齐单测用）。

---

## 快速运行命令

```bash
# 1. 核验 WGS-84 静态拓扑（v1.3）、弯道折线与 P5 实测投影
python3 poc/offline-eval/verify_topology_coords.py

# 2. 单趟通勤日志质检与地下信号诊断
python3 poc/offline-eval/inspect_trip.py poc/data/raw/<你的日志>.jsonl

# 3. 复现 M4-A 严格 8 折 LOTO-CV 标定与帕累托扫描
python3 poc/offline-eval/calibrate_loto.py \
  --params poc/offline-eval/calibrated_params.json \
  --rates 50,100,25 \
  --json-out poc/offline-eval/out/m4a_loto_summary.json

# 4. 使用冻结参数运行全量双维度（姿态×车型）消融 + 90s 临停压测
python3 poc/offline-eval/eval_suite.py \
  --params poc/offline-eval/calibrated_params.json \
  --split dev \
  --rates 50,100,25 \
  --json-out poc/offline-eval/out/m4a_eval_summary.json \
  --md-out poc/offline-eval/out/m4a_eval_report.md

# 5. 后续 M4-B 独立盲测集终评（冻结参数严禁修改，仅跑一次）
python3 poc/offline-eval/eval_suite.py \
  --params poc/offline-eval/calibrated_params.json \
  --split holdout \
  --rates 50
```

---

## Phase 0 结项速览（M4-A 开发集 31 站 + M4-B 独立盲测 22 站）

详见终评报告 [05-phase0-poc-report.md](../../docs/05-phase0-poc-report.md)、[M4-A 报告](../../docs/reports/2026-12-31-m4a-calibration-freeze.md) 与机器报表 [out/m4a_eval_report.md](./out/m4a_eval_report.md) / [out/m4b_holdout_report.md](./out/m4b_holdout_report.md)：
- **强提醒漏报率**：全集 13 趟 / 53 目标站（`dev` 31 + `holdout` 22）严格 **`0.0%`（0/53）**；
- **`T_lead` 达标率**（常规 ≥ 60s / 极短 ≥ 45s）：全集 **`100.0%`（53/53，`dev` min `79.4s` / `holdout` min `76.1s`）**；
- **M4-A 8 折 LOTO-CV OOF（`50 Hz`）**：节点 B 命中 **`54.8%`（17/31）**、延迟 P50 / P95 **`-0.3s / +17.8s`**、提前 ≥2 站泛滥 **`0.0%`**；冻结版全集命中 **`58.1%`（18/31）**；
- **M4-B 独立盲测（`50 Hz` 零改参）**：全新未见 12 号线（`0102_1614_L12`，全地下 0 锚点）达成 **`3/3（100%）`** 精准命中（P95 `+6.5s`）；2 趟极端晚高峰重延误+真实临停老车（`1231_1852_L1`, `0102_1820_L1`）暴露「无锚点短区间穿站与临停重起步致站序前滑」机理（总命中 `22.7%`、P95 `+23.2s`、泛滥 `22.7%`），已明确列为 **Phase 1 Sprint 0 必改项**，Phase 0 正式以 **Conditional Go** 结项；
- **锁定传感器策略与功耗实测**：生产端锁定 **`50 Hz IMU + NearestTenMeters`**，模式 B1 黑屏 `110.2 min` 耗电 **`2.72%/h`**、`0` 断流、`AlarmKit 266/266`；模式 B2 刷视频 `56.6 min` **`0` Jetsam 被杀**、`AlarmKit 137/137`。
