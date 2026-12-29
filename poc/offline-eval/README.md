# Phase 0 离线回放与评估引擎（`poc/offline-eval/`）

严格对齐 [LOG_SCHEMA_V1.md](../schema/LOG_SCHEMA_V1.md) 与 [02-tech-architecture.md](../../docs/02-tech-architecture.md)（v0.6），核心脚本**零第三方依赖**（原生 macOS Python 3.9+ 直接运行），安装 `numpy`/`matplotlib` 后自动解锁加速与 PNG 诊断图导出。

## 已完成模块（T4.1 + T4.2）

- [topology_shanghai_poc.json](./topology_shanghai_poc.json)：上海通勤实测线 **WGS-84** 静态拓扑种子
  - 已完整录入 **1 号线（人民广场 ↔ 彭浦新村）**、**3/4 号线（上海火车站 ↔ 虹口足球场，含 3/4 共线与宝山路分叉标注）**、**8 号线（虹口足球场 ↔ 人民广场）** 的站台 WGS-84 坐标、官方站间距、区段形态（`underground`/`elevated`/`ground` + 洞口过渡标注）、高峰/平峰行车与停站耗时、极短区间（`< 100s`）标签及换乘大站 `90s` 停站上限；
  - 已预留 `L2` / `L9` / `L16`（含 Express 边）扩展结构。
- [geo_topology.py](./geo_topology.py)：零依赖 WGS-84 几何计算、GCJ-02 偏移检测与 1D 轨道投影模块。
- [verify_topology_coords.py](./verify_topology_coords.py)：坐标系与几何一致性核验脚本（默认自动加载 P5 虹口足球场 8 号线实测日志核验无 ~480m GCJ-02 偏移）。
- [inspect_trip.py](./inspect_trip.py)：单趟日志自动质检与地下信号诊断脚本（兼容单机同文件 `gt` 与独立 `*_gt.jsonl` 合并、自动处理 `undo` 与 `amap_alert`、切档后 10s 过渡态剔除、`100 Hz` 水平低频包络与轮轨三频带能量诊断、可选 `--plot` 与 `--json-out`）。

## 快速运行命令

```bash
# 1. 核验 WGS-84 静态拓扑与 P5 实测投影距离
python3 poc/offline-eval/verify_topology_coords.py

# 2. 单趟通勤日志质检与地下信号诊断（导出后单行直跑）
python3 poc/offline-eval/inspect_trip.py poc/data/raw/<你的日志>.jsonl

# 3. 如需强制指定线路、导出 JSON 报告或 PNG 诊断图（需 matplotlib）
python3 poc/offline-eval/inspect_trip.py poc/data/raw/<你的日志>.jsonl --line L1 --json-out /tmp/report.json --plot /tmp/diag.png
```

## 待实现模块（首批通勤真值日志回流后进入）
- T4.3：100/50/25 Hz IMU 降采样消融、1D HSMM + 尾风险触发离线引擎与双基线（纯时刻表 / 同趟高德）
- T4.4：开发集 LOTO-CV 标定冻结（`calibrated_params.json`）与独立盲测集终评
