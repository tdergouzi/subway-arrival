# Phase 0 离线回放与评估引擎（M4 阶段实现）

本目录将在 M4 阶段落地以下模块（严格对齐 `poc/schema/LOG_SCHEMA_V1.md`）：
- `topology_shanghai_poc.json`：上海 5 组实测线 WGS-84 静态拓扑种子
- 日志质检、双机 `epoch_ms` 合并、P1~P5 预检自动验证脚本
- 100/50/25 Hz IMU 降采样消融与 1D HSMM + 尾风险触发离线引擎
- 开发集 LOTO-CV 标定与独立盲测集终评脚本
