# `poc/ios-logger` — iOS 100 Hz 原始日志采集器 & 单机无污染打标端

严格遵循 [LOG_SCHEMA_V1.md](../schema/LOG_SCHEMA_V1.md)，面向单台 `iPhone 15 Pro Max` 完成 Phase 0 原始流采数与真值打标（不包含任何推理算法或产品 UI）。

## 打开与真机运行
1. 用 Xcode 26.6 打开 `poc/ios-logger/SubwayLogger.xcodeproj`；
2. Target `SubwayLogger` 已预填个人签名 Team ID `HVCYN6CHWG`（Bundle ID：`com.tdergouzi.subwayarrival.logger`）；
3. 连接 iPhone 15 Pro Max（iOS 26.5）编译运行；
4. 首次进入点击 **「一键请求全部所需权限」**（定位 WhenInUse、运动与健身、AlarmKit、通知）。

## 单机三姿态无污染打标（Action Button 配置）
为在**仅 1 台 iPhone** 的情况下做到裤兜姿态不掏手机、不污染启停 IMU，本工程内置了原生 `AppIntents`（`openAppWhenRun = false` + `authenticationPolicy = .alwaysAllowed`）：
1. 在 iPhone 上打开 **「设置 → 操作按钮（Action Button）」**；
2. 滑动选择 **「快捷指令」** → 选择 **「地铁采集器 → 地铁停稳/发车切换」**；
3. 跑测时：
   - **裤兜姿态（`pocket`）**：开始采集后锁屏放进裤兜；列车停稳开门时隔着裤兜**长按操作按钮 1 次**（轻震 1 下，自动记 `station_stop`），关门启动时再**长按 1 次**（明显短震 1 下，自动记 `station_depart` 并自动站序 +1）；全程不掏手机、不亮屏、0 IMU 污染、0 双机时钟误差；
   - **手持姿态（`hand`）**：直接在「主采集」页内的**单机真值快捷打标区**点击 7 大按钮 / `高德响` / `撤回`；
   - **副机模式（预留）**：若日后有第二台 iPhone，可切到「副机打标」Tab 独立输出 `_gt.jsonl`。
