# Phase 0 统一原始日志协议规范（JSONL Schema v1.0）

- **协议版本**：`1.0`（冻结日期：2026-12-28）
- **适用范围**：`poc/ios-logger`（主采集 / 单机合流打标 / 副机打标）、`poc/offline-eval`（Python 离线质检与回放评估）；`cell`/`wifi` 字段为 Phase 2 Android 预留
- **关联文档**：[04-phase0-poc-plan.md](../../docs/04-phase0-poc-plan.md)｜[02-tech-architecture.md](../../docs/02-tech-architecture.md)

---

## 1. 全局强制约束

1. **文件编码与格式**：UTF-8 无 BOM，JSON Lines（`.jsonl`，每行一个独立 JSON 对象，`\n` 结尾，无多行缩进）。
2. **双时钟强制字段**：**每一行事件**都必须包含：
   - `type` (`string`)：事件类型（固定 10 类之一）；
   - `monotonic_ns` (`int64`)：设备单调递增时钟纳秒数，不受 NTP 校时或手动改表跳变影响，用于计算单机相对间隔、采样率与心跳断流：
     - iOS：`clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)`（锁屏休眠期间仍连续递增）；
     - Android：`SystemClock.elapsedRealtimeNanos()`（含休眠时间连续递增）；
   - `epoch_ms` (`int64`)：UTC 毫秒时间戳（Unix Epoch ms），用于模式 A 主采集机与副机 `_gt.jsonl` 跨机对齐。
3. **显式坐标系约束**：
   - 所有 `loc` 定位点与离线静态拓扑**强制统一使用 `WGS-84`**；
   - `meta` 中必须显式写入 `"coord_sys": "WGS-84"`；
   - 严禁混用高德/腾讯/苹果国内地图 SDK 转换后的 `GCJ-02` 坐标（上海偏移约 `480m`）。iOS `CLLocationManager` 与 Android `FusedLocationProviderClient` 原生回调均为 `WGS-84`。
4. **物理量单位双端统一（SI 国际单位）**：
   - IMU 线性加速度 `ax, ay, az` 与重力向量 `gx, gy, gz`：**统一为 `m/s²`**（iOS `CMDeviceMotion` 原生单位为 `g`，落盘前必须乘以 `9.80665`）；
   - IMU 角速度 `rx, ry, rz`：**统一为 `rad/s`**；
   - 气压 `pressure_kPa`：**统一为 `kPa`**（Android `TYPE_PRESSURE` 原生为 `hPa`，落盘前除以 `10.0`）；
   - 经纬度：`WGS-84` 十进制度；距离/精度：`m`；速度：`m/s`；航向：`deg`（`0~360`）。
5. **采样率硬约束**：
   - **模式 A（`modeA`）** 默认且强制要求 IMU 采样率为 **`100 Hz`**（iOS `deviceMotionUpdateInterval = 0.01`，Android `samplingPeriodUs = 10_000`）；
   - **模式 B（`modeB_dark` / `modeB_video`）** 可选 `100` / `50` / `25 Hz`。

---

## 2. 文件命名规范

### 2.1 主采集机原始日志
```text
trip_{YYYYMMDD}_{HHMM}_{platform}_{line}_{mode}_{posture}.jsonl
```

### 2.2 独立副机真值打标日志（模式 A）
```text
trip_{YYYYMMDD}_{HHMM}_{platform}_{line}_{mode}_{posture}_gt.jsonl
```

### 2.3 字段枚举值
| 占位符 | 允许值 | 示例 |
| :--- | :--- | :--- |
| `{YYYYMMDD}` | 本地日期（UTC+8） | `20261229` |
| `{HHMM}` | 开始采集本地时刻 | `0815` |
| `{platform}` | `ios` \| `android` | `ios` |
| `{line}` | `L1` \| `L2` \| `L3` \| `L4` \| `L8` \| `L9` \| `L10` \| `L11` \| `L16` \| `L34` \| `preflight` \| `other` | `L2` |
| `{mode}` | `modeA` \| `modeB_dark` \| `modeB_video` | `modeA` |
| `{posture}` | `hand` \| `pocket` \| `bag` | `pocket` |

> **命名示例**：
> - 主采集机：`trip_20261229_0815_ios_L2_modeA_pocket.jsonl`
> - 副机真值：`trip_20261229_0815_android_L2_modeA_pocket_gt.jsonl`
> - 预检 P1：`trip_20261228_1400_ios_preflight_modeA_pocket.jsonl`

---

## 3. 10 类事件详细定义与示例

### 3.1 `meta` — 行程元数据（起止各写 1 条）

每次开始采集写入一条 `phase: "start"`，结束采集写入一条 `phase: "end"`（追加写入，无需回改文件首行）。

| 字段 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `type` | string | 是 | 固定 `"meta"` |
| `monotonic_ns` | int64 | 是 | 单调时钟（ns） |
| `epoch_ms` | int64 | 是 | UTC 毫秒时间戳 |
| `schemaVersion` | string | 是 | 固定 `"1.0"` |
| `phase` | string | 是 | `"start"` \| `"end"` |
| `tripId` | string | 是 | 与文件名主干一致（不含 `.jsonl` / `_gt.jsonl`） |
| `role` | string | 是 | `"collector"`（主采集机） \| `"collector_and_tagger"`（单机主采集 + 同文件打标） \| `"tagger"`（独立副机打标） |
| `platform` | string | 是 | `"ios"` \| `"android"` |
| `mode` | string | 是 | `"modeA"` \| `"modeB_dark"` \| `"modeB_video"` |
| `dataset` | string | 是 | `"dev"`（开发调参集） \| `"holdout"`（冻结参数后独立盲测集） |
| `coord_sys` | string | 是 | 固定 `"WGS-84"` |
| `deviceModel` | string | 是 | 设备型号标识（如 `"iPhone16,2"`、`"Xiaomi 14"`） |
| `osVersion` | string | 是 | 系统版本（如 `"iOS 26.5"`、`"Android 15 (API 35)"`） |
| `carrier` | string | 是 | 运营商或 SIM 卡状态（如 `"ChinaUnicom"`、`"NoSIM"`） |
| `posture` | string | 是 | `"hand"` \| `"pocket"` \| `"bag"` |
| `line` | string | 是 | 线路标识（`L1`、`L2`、`L9`、`L16`、`L34`、`preflight` 等） |
| `direction` | string | 是 | 方向说明（如 `"上行/浦东国际机场方向"`、`"下行/徐泾东方向"`） |
| `period` | string | 是 | `"peak"`（高峰） \| `"offpeak"`（平峰） |
| `trainType` | string | 是 | `"old"`（老车型） \| `"new"`（新车型） \| `"express"`（16号线大站车） \| `"unknown"` |
| `hasBarometer` | bool | 是 | 硬件是否具备气压计（Android 无气压计时为 `false` 并跳过 `baro`） |
| `imuTargetHz` | int | 是 | IMU 设定采样率：`100` \| `50` \| `25` |
| `accuracyPolicy` | string | 是 | `"rotate_3st"`（iOS 模式 A 每 3 站循环轮换） \| `"best"` \| `"ten_m"` \| `"hundred_m"` \| `"android_high_accuracy"` |
| `accuracyStartTier` | string | 是 | 起始精度档位：`"best"` \| `"ten_m"` \| `"hundred_m"` \| `"n/a"` |
| `deadmanMode` | string | 是 | `"alarmkit_rolling"` \| `"local_notif_rolling"` \| `"alarm_manager_rolling"` \| `"off"` |
| `batteryPct` | double | 是 | 当前电量百分比 `0.0~100.0`（未知为 `-1`） |
| `battery_uAh` | int64? | 否 | Android `BATTERY_PROPERTY_CHARGE_COUNTER` 微安时精确电量；iOS 为 `null` |
| `isCharging` | bool | 是 | 是否处于充电状态 |
| `ntpSyncNote` | string | 是 | 对时说明（`"auto_network"` \| `"hotspot_synced"` \| `"unverified"`） |
| `notes` | string | 否 | 可选备注 |
| `duration_s` | double | 仅 `end` | 本趟总时长（秒） |
| `actualImuHz` | double | 仅 `end` | 实测平均 IMU 采样率（Hz） |
| `eventCounts` | object | 仅 `end` | 各 `type` 落盘条数统计 |

```json
{"type":"meta","monotonic_ns":18492031120000,"epoch_ms":1798503300120,"schemaVersion":"1.0","phase":"start","tripId":"trip_20261229_0815_ios_L2_modeA_pocket","role":"collector","platform":"ios","mode":"modeA","dataset":"dev","coord_sys":"WGS-84","deviceModel":"iPhone16,2","osVersion":"iOS 26.5","carrier":"ChinaUnicom","posture":"pocket","line":"L2","direction":"龙阳路→中山公园","period":"peak","trainType":"new","hasBarometer":true,"imuTargetHz":100,"accuracyPolicy":"rotate_3st","accuracyStartTier":"best","deadmanMode":"alarmkit_rolling","batteryPct":85.0,"battery_uAh":null,"isCharging":false,"ntpSyncNote":"auto_network","notes":""}
```

---

### 3.2 `imu` — 原始惯性测量流（模式 A `100 Hz`）

| 字段 | 类型 | 单位 | 说明 |
| :--- | :--- | :--- | :--- |
| `ax`, `ay`, `az` | double | `m/s²` | 线性加速度（已剔除重力） |
| `gx`, `gy`, `gz` | double | `m/s²` | 重力加速度分量 |
| `rx`, `ry`, `rz` | double | `rad/s` | 三轴角速度 |
| `sensorTs_ns` | int64 | `ns` | 传感器硬件时间戳（用于评估硬件节拍抖动与丢帧） |

```json
{"type":"imu","monotonic_ns":18492041120400,"epoch_ms":1798503300130,"ax":0.142,"ay":-0.088,"az":0.031,"gx":-0.214,"gy":-9.761,"gz":0.912,"rx":0.004,"ry":-0.011,"rz":0.002,"sensorTs_ns":18492040980000}
```

---

### 3.3 `baro` — 气压计流（1~2 Hz，硬件可选）

无气压计的 Android 机型在 `meta.hasBarometer` 记为 `false`，不产生 `baro` 记录。

| 字段 | 类型 | 单位 | 说明 |
| :--- | :--- | :--- | :--- |
| `pressure_kPa` | double | `kPa` | 绝对大气压（例：`101.325`） |
| `relAlt_m` | double? | `m` | 相对采集起点的海拔变化量 |

```json
{"type":"baro","monotonic_ns":18493041120000,"epoch_ms":1798503301130,"pressure_kPa":101.482,"relAlt_m":-0.42}
```

---

### 3.4 `motion` — 系统运动状态与计步流

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `activityType` | string | `"stationary"` \| `"walking"` \| `"running"` \| `"automotive"` \| `"cycling"` \| `"unknown"` |
| `confidence` | string | `"low"` \| `"medium"` \| `"high"` \| `"n/a"` |
| `stepDelta` | int | 自上一条 `motion` 记录以来的步数增量 |
| `stepTotal` | int | 本趟累计步数 |

```json
{"type":"motion","monotonic_ns":18495041120000,"epoch_ms":1798503303130,"activityType":"walking","confidence":"high","stepDelta":4,"stepTotal":18}
```

---

### 3.5 `loc` — 原始全量定位流（无前端过滤，`WGS-84`）

记录每一次系统定位回调，**禁止**按精度、速度或时效在手机端丢弃。

| 字段 | 类型 | 单位 | 说明 |
| :--- | :--- | :--- | :--- |
| `lat`, `lon` | double | `deg` | `WGS-84` 纬度、经度 |
| `hAcc` | double | `m` | 水平精度半径（68% 置信圆） |
| `vAcc` | double? | `m` | 垂直精度半径（无效时为 `null`） |
| `speed` | double? | `m/s` | 对地速度（无效 `< 0` 时为 `null`） |
| `course` | double? | `deg` | 航向角 `0~360`（无效 `< 0` 时为 `null`） |
| `locTs_ms` | int64 | `ms` | 定位点自身生成时间戳（UTC ms） |
| `recvTs_ms` | int64 | `ms` | App 收到回调时间戳（UTC ms），`recvTs_ms - locTs_ms` 即定位滞后 |
| `accuracyMode` | string | — | 当前生效的精度档位：`best` \| `ten_m` \| `hundred_m` \| `android_high_accuracy` |

```json
{"type":"loc","monotonic_ns":18496041120000,"epoch_ms":1798503304130,"lat":31.233712,"lon":121.474821,"hAcc":65.0,"vAcc":18.5,"speed":0.42,"course":278.5,"locTs_ms":1798503301800,"recvTs_ms":1798503304130,"accuracyMode":"ten_m"}
```

---

### 3.6 `cell` — Android 蜂窝小区扫描流（Phase 2 Android 预留）

记录每一次 `TelephonyManager.requestCellInfoUpdate` 的**真实回调到达时刻**，显式附带 `screenLocked` 与 `callbackGap_ms`，直接服务预检 P3（锁屏 ~10s 节流实测）与站/隧同小区边界分析。

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `trigger` | string | `"requestCellInfoUpdate"` \| `"telephonyCallback"` \| `"watchdog"` |
| `screenLocked` | bool | 回调到达瞬间屏幕是否处于锁屏状态 |
| `callbackGap_ms` | int64? | 距上一次真实 `cell` 回调的单调时间间隔（ms） |
| `cells` | array | 服务小区与邻区列表，每项含 `rat` (`LTE`/`NR`/`WCDMA`/`GSM`/`OTHER`)、`ci_nci`、`pci`、`tac`、`rsrp` (dBm)、`isRegistered` |

```json
{"type":"cell","monotonic_ns":18506041120000,"epoch_ms":1798503314130,"trigger":"requestCellInfoUpdate","screenLocked":true,"callbackGap_ms":10120,"cells":[{"rat":"LTE","ci_nci":123456789,"pci":214,"tac":12345,"rsrp":-92,"isRegistered":true},{"rat":"NR","ci_nci":9876543210,"pci":401,"tac":12345,"rsrp":-96,"isRegistered":false}]}
```

---

### 3.7 `wifi` — Android Wi-Fi 扫描流（Phase 2 Android 预留）

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `scanTriggered` | bool | 本次 `WifiManager.startScan()` 是否未被系统节流拒绝 |
| `screenLocked` | bool | 回调瞬间是否锁屏 |
| `aps` | array | AP 列表，每项含 `bssid`（小写冒号格式）、`rssi`（dBm）、`freq`（MHz）、`isLAA`（`bool`，首字节 `& 0x02 != 0` 随机 MAC 标记） |

```json
{"type":"wifi","monotonic_ns":18522041120000,"epoch_ms":1798503330130,"scanTriggered":true,"screenLocked":true,"aps":[{"bssid":"00:1a:2b:3c:4d:5e","rssi":-67,"freq":5180,"isLAA":false},{"bssid":"da:91:04:aa:bb:cc","rssi":-52,"freq":2437,"isLAA":true}]}
```

---

### 3.8 `sys` — 系统状态、异常与切档事件流

| `event` 取值 | 附加字段说明 |
| :--- | :--- |
| `screenLocked` | `value: bool`（锁屏 `true` / 解锁 `false`） |
| `lifecycle` | `value`: `"active"` \| `"inactive"` \| `"background"` \| `"foreground"` \| `"willTerminate"` \| `"serviceStarted"` \| `"serviceDestroyed"` |
| `lowPowerMode` | `value: bool` |
| `thermalState` | `value`: `"nominal"` \| `"fair"` \| `"serious"` \| `"critical"` \| `"unknown"` |
| `network` | `value`: `"wifi"` \| `"cellular"` \| `"none"` \| `"other"` |
| `locError` | `code: int`, `message: string` |
| `accuracySwitched` | `from: string`, `to: string`, `reason`: `"auto_3st_timer"` \| `"manual_3st_step"` \| `"manual_lock"`, `cycleIndex: int` |
| `deadmanRefreshed` | `mode: string`, `fireEpoch_ms: int64`, `refreshCount: int`, `ok: bool`, `message: string?` |
| `batterySample` | `batteryPct: double`, `battery_uAh: int64?`, `isCharging: bool` |
| `watchdogGap` | `gap_ms: int64`, `source: string`（检测挂起后恢复重扫） |

```json
{"type":"sys","monotonic_ns":18672041120000,"epoch_ms":1798503480130,"event":"accuracySwitched","from":"best","to":"ten_m","reason":"auto_3st_timer","cycleIndex":1}
```

---

### 3.9 `hb` — 后台保活 1 Hz 心跳流

用于量化后台存活、锁屏是否被挂起断流以及 100 Hz IMU 实际落盘帧率。

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `seq` | int64 | 从 1 开始递增的心跳序号 |
| `gap_ms` | int64 | 与上一条 `hb` 的单调时间间隔（正常 ~1000 ms，预检 P1/P2 要求全程 `≤ 2000 ms`） |
| `imuWindowCount` | int | 自上一条 `hb` 以来的 IMU 样本数（100 Hz 正常约 `95~105`） |
| `screenLocked` | bool | 当前是否锁屏 |
| `appState` | string | `"active"` \| `"inactive"` \| `"background"` \| `"service"` |
| `batteryPct` | double | 当前电量百分比 |
| `battery_uAh` | int64? | Android 精确 `μAh` 电量（iOS 为 `null`） |

```json
{"type":"hb","monotonic_ns":18493031120000,"epoch_ms":1798503301120,"seq":1,"gap_ms":1000,"imuWindowCount":100,"screenLocked":true,"appState":"background","batteryPct":85.0,"battery_uAh":null}
```

---

### 3.10 `gt` — 地面真值打标流（单机同文件写入，或独立副机写入 `*_gt.jsonl`）

支持两种采集方式（离线引擎统一按 `type == "gt"` 解析）：
- **单机模式（当前 Phase 0 主力，单台 iPhone 15 Pro Max）**：主采集运行期间，通过 App 内快捷打标条或锁屏实体 **Action Button（`AppIntent`，不亮屏不掏手机）** 直接写入当前 `.jsonl`，与 IMU/定位天然共享同一 `monotonic_ns`（0 对时误差）；
- **独立副机模式（预留）**：副机切到「副机打标」Tab 写入独立 `*_gt.jsonl`，离线按 `epoch_ms` 对齐。

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `eventId` | int64 | 递增事件编号（`1, 2, 3...`），供 `undo` 精确指向 |
| `gtEvent` | string | **7 类标准真值**：`enter_gate`、`exit_gate`、`station_stop`、`station_depart`、`tunnel_stop_start`、`tunnel_stop_end`、`transfer_mark`<br>**竞品对照**：`amap_alert`（同趟高德地图到站提醒响起时刻）<br>**撤回修正**：`undo`（撤销前一条有效事件） |
| `stationIndex` | int | 当前预期站序（从 1 开始；每次点击 `station_depart` 后自动 +1，亦支持手动 +/- 微调） |
| `stationName` | string | 当前站名（支持预设 5 组线路站名列表自动填充或自定义） |
| `line` | string | 当前线路标识 |
| `undoTargetId` | int64? | 仅当 `gtEvent == "undo"` 时有值，指向被撤回事件的 `eventId` |
| `source` | string | 打标来源：`"in_app"`（单机页内点击） \| `"action_button"`（锁屏操作按钮 / 快捷指令 `AppIntent` 盲打） \| `"tagger_device"`（独立副机） |
| `note` | string | 可选备注 |

```json
{"type":"gt","monotonic_ns":18592031120000,"epoch_ms":1798503400120,"eventId":3,"gtEvent":"station_stop","stationIndex":2,"stationName":"世纪大道","line":"L2","undoTargetId":null,"source":"action_button","note":""}
{"type":"gt","monotonic_ns":18625031120000,"epoch_ms":1798503433120,"eventId":4,"gtEvent":"station_depart","stationIndex":2,"stationName":"世纪大道","line":"L2","undoTargetId":null,"source":"action_button","note":""}
{"type":"gt","monotonic_ns":18641031120000,"epoch_ms":1798503449120,"eventId":5,"gtEvent":"amap_alert","stationIndex":3,"stationName":"陆家嘴","line":"L2","undoTargetId":null,"source":"in_app","note":"高德播报下一站陆家嘴"}
{"type":"gt","monotonic_ns":18644031120000,"epoch_ms":1798503452120,"eventId":6,"gtEvent":"undo","stationIndex":3,"stationName":"陆家嘴","line":"L2","undoTargetId":5,"source":"in_app","note":"误点撤回"}
```

---

## 4. 离线合并与质检规则摘要（供 `poc/offline-eval` 遵循）

1. **双机对齐**：主采集机日志与 `_gt.jsonl` 按 `epoch_ms` 对齐（预检 P4 保证偏差 `< 1s`），单机内部所有耗时/频谱/延迟计算一律基于 `monotonic_ns`。
2. **撤回处理**：离线解析 `_gt.jsonl` 时，按顺序读取 `gtEvent == "undo"` 并剔除对应 `undoTargetId` 的记录（支持连续多次撤回）。
3. **三档轮换过渡态剔除**：iOS 模式 A 使用 `rotate_3st` 时，离线分析定位命中率前须自动剔除每条 `accuracySwitched` 之后 `10s` 内的 `loc` 过渡态回调。
4. **高德对照**：`amap_alert` 作为独立基线时间戳，不参与状态机真值切分，用于 M4/M5 计算高德提醒的漏报率、误报率与 `T_lead`。
