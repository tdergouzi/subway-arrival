# 方案评审意见

- **评审对象**：`docs/` 下的 5 份文档，版本 [`6151ff8`][commit]
- **评审日期**：2026-12-24
- **评审方式**：通读文档，核对公开资料和上海地铁官网时刻，并做了几项估算。没有做实地或真机测试
- **阅读说明**：这里只提意见，没有改动原文档。`01:98` 这类写法表示 01 号文档第 98 行，点击可以跳到原文

---

## 1. 结论

**定位思路可行，值得做 Phase 0，但建议先改验证计划再开工。** 按现在的验收门槛，Phase 0 即使全部达标，也只能证明离线算得出该提醒的时刻，还证明不了用户能被叫到。

| 部分                                           | 判断                                                                                                              |
| :--------------------------------------------- | :---------------------------------------------------------------------------------------------------------------- |
| 定位方法（站间耗时、IMU 和稀疏锚点做概率滤波） | 可行，但“0 漏报”很难。[SubwayPS][subwayps] 在科隆地铁实测 50 趟，整趟全对 39 趟（78%），只按时刻表是 21 趟（42%） |
| 把人叫到                                       | 风险最大：没有实现设计，Phase 0 也不测                                                                            |
| Phase 0 验证计划                               | 先采原始数据、再离线回放的顺序很好，验收口径有漏洞                                                                |
| MVP 范围                                       | 偏大，和现有的两台手机不匹配                                                                                      |
| 与现有产品的差异                               | 依据不足                                                                                                          |

这几个判断很好，建议保留：先采数再写 App；砍掉声学和 BLE；明确写出纯 IMU 分不清临停和到站、iOS 在地下会连续几站没有锚点。

---

## 2. 开工前建议先改的 8 处

其中 2.6 会影响原始数据，最好在上车采集之前定下来，否则可能要重跑。

### 2.1 先测能不能叫到人

- **现状**：没戴耳机时要求“闹钟级强节奏持续震动”（[01:98][p98]），但 Phase 0 明确不做提醒交互（[04:31][q31]）。
- **问题**：
  - Apple 文档里的系统震动接口[只说会触发一次短震][vibrate]。没有查到第三方 App 可以在锁屏或后台持续震动的说明。
  - 耳机语音播报（[01:97][p97]）要在后台出声，需要[声明 `audio` 后台模式][playback]，现在只声明了 `location`（[02:181][a181]）。
  - iOS 26 起的 [AlarmKit][alarmkit] 可以突破静音和专注模式，文档没有提到。它会响铃，没有查到只震不响的选项，和“绝不外放”有冲突，需要提前取舍。
- **建议**：把提醒送达测试放到最前面，它不用坐地铁就能做。逐项记录用户能不能察觉：锁屏或正在用别的 App、裤兜或背包或手持、静音或专注模式、有没有戴耳机。

### 2.2 漏报率只认强提醒

- **现状**：给出“强提醒或兜底轻提醒”都不算漏报（[02:252][a252]），而轻提醒是“短震 + 文案”（[03:133][g133]）。
- **问题**：睡着或正入迷的人很可能感觉不到。[一项 28 人的实验][lund]里，走路时放在裤兜的手机一共震了 347 次，只有 132 次（38%）被察觉。坐着时可能好一些，但睡着的人更难。用户没醒、坐过了站，报表仍会记成“未漏报”。
- **建议**：漏报率只统计强提醒，“只发了轻提醒”单独列一项。轻提醒若干秒没有回应，就自动升级成强提醒。

### 2.3 调参和验收用两批数据

- **现状**：先在“锁定 `0%` 漏报”的前提下选参数（[04:181][q181]），再验收漏报率是否为 `0%`（[04:192][q192]），两步用的是同一批 16–20 趟行程。03 提到了交叉验证（[03:82][g82]），但 04 的任务里没有安排。
- **问题**：
  - 这样几乎必然通过，不能说明换一天还能做到。
  - 样本也不够。20 趟零漏报，只能说明真实漏报率大概率低于 14%；要说低于 1%，约需 300 趟。
- **建议**：
  - 前一批行程只用来调参，冻结参数后再采一批，只用来验收。
  - 回放时让每一站轮流当目标站，同样的行程能多出很多次检验。同一趟的数据彼此相关，不能完全当成独立样本。
  - 加两条对照：只按时刻表推算的结果，以及同一趟里高德的提醒时刻。

### 2.4 “手持刷手机”单独验收

- **现状**：三种姿态只规定了各占 `≥ 25%`（[02:271][a271]），验收指标不分姿态。手机晃动较大时，IMU 更新会被冻结（[02:91][a91]）。
- **问题**：“专注刷手机”是 PRD 的主要场景之一（[01:18][p18]），却可能是最弱的一环，合在一起统计会被另外两种姿态掩盖。如果传感器一直被判为干扰、又没有锚点，就只剩时间推算。按文档给的参数估算，连续两站之后，最多约 40%–50% 的提醒能落进要求的 20 秒窗口，而门槛是 90%（算法见第 5 节）。
- **建议**：按姿态分别出指标，并记录每趟被标为 `NOISY` 的时间占比。信号差时降低权重，不要整段冻结。

### 2.5 App 被系统关掉后要有兜底

- **现状**：Android 的心跳看门狗要等 App 被唤醒后才起作用（[02:208][a208]），iOS 没有看到对应的兜底。
- **问题**：进程一旦被系统关掉，到站时不会有任何动静，用户也不知道追踪已经停了。
- **建议**：开始追踪时就向系统预约一次提醒，App 活着就不断更新它的时间。iOS 的本地通知[在 App 没有运行时也会由系统发出][localnotif]。模式 B 除了黑屏静置，再加一组“边刷视频边追踪”。

### 2.6 原始数据至少按 50 Hz 采，最好 100 Hz

- **现状**：IMU 按 25 Hz 落盘（[04:68][q68]），备选方案要对比 `12~18 Hz` 子频带（[04:204][q204]）。
- **问题**：
  - 采样只能还原采样率一半以内的频率。25 Hz 最高看到 12.5 Hz，`12~18 Hz` 没有数据可用；按 20 Hz 采时，连 `5~12 Hz`（[02:85][a85]）也不完整。真要换频带，只能重新坐车采集。
  - 采样率也影响准确率。SubTrack 论文（Liu 等，_SubTrack: Enabling Real-time Tracking of Subway Riding on Mobile Devices_，表 II）里，停车识别准确率从 20 Hz 的 91.1% 升到 100 Hz 的 98.1%。
- **建议**：Phase 0 的原始数据按 100 Hz 采，离线降采样后再决定上线频率。功耗另外按上线频率测。

### 2.7 蠕行时不要冻结进度

- **现状**：IMU 判定“停稳或低速蠕行”时，都会冻结区间进度（[02:169][a169]）。
- **问题**：车还在往前走，进度却不动。真正进站停稳时，系统可能以为还在隧道里，把它当成又一次临停，于是少数一站。03 里用来分辨临停和到站的，正是临停之后低速进站的这段行驶（[03:35][g35] 起），冻结进度会丢掉这段信息。
- **建议**：只在完全停稳时冻结。蠕行时按“慢速前进、速度不确定”继续推进。

### 2.8 补上坐标系转换

- **现状**：文档没有提到坐标系。站点经纬度要从公开地图录入（[03:67][g67]、[04:168][q168]）。
- **问题**：iPhone 定位返回 WGS-84，国内地图多用 GCJ-02（[一个实际案例][stikdebug]）。两者在上海相差约 480 米，而锚点可用的标准是投影误差 `< 150m`（[02:258][a258]），偏离线路还会被强降权（[02:48][a48]）。如果混用，所有锚点都会显得不可用，容易误判成“iOS 地下定位不行”。
- **建议**：在日志规范里写明坐标系，站点坐标统一换算到 WGS-84，并在地面站用两台手机各核对一次。

---

## 3. MVP 范围

- **先做 iPhone、单线直达。** 后台提醒和地下定位的未知数主要在 iPhone 上，先把它跑通，再决定 Android 的投入。
- **换乘放第二期。** 自动识别的门槛是召回率 `≥ 85%`（[02:259][a259]）。没识别到、用户也没点“我已上车”时，第二段就没有提醒，和“0 漏报”冲突。
- **差异化用数据说话。** 文档说现有工具“频繁漂移、卡死或漏报”（[01:23][p23]），但没有给依据。[高德已能提前两站提醒][amap]，[OPPO 已能自动识别线路，并支持上海][oppo]。每趟跑测时用副机同时开高德，就能得到对比数据。
- **通勤一键开始提前到第一期。** 文档认为现有工具“交互过重”（[01:22][p22]），自己的快捷入口却排在 Phase 2（[01:198][p198]）。
- **补上支线。** 5、10、11 号线有支线，方向对也可能坐上开往另一条支线的车。文档目前只把 4 号线环线列为例外（[02:131][a131]）。
- **补上用户授权。** 众包回传的基站和位置数据（[01:133][p133]）可能构成行踪轨迹。这属于敏感个人信息，需要取得[单独同意][pipl]（《个人信息保护法》第二十八、二十九条）。

---

## 4. README 里的四个评审问题

### 4.1 HSMM 是否过度设计，`< 100s` 区间改到节点 A 是否合理

HSMM 不算过度设计，公开实测也支持用模型，而不是只按时刻表。不过短区间不建议默认改到节点 A：

- 这类区间并不少见。按官网时刻估算，约占全网 34%–45%。
- 节点 A 时车门正开着，没戴耳机的用户只感到强震，容易提前下错站。验收指标里也没有误下车率。
- 按文档自己的数字，节点 B 已经够用。纯行车 70–85 秒，减去确认发车的 6–10 秒（[02:17][a17]），到停稳还有 60–79 秒，高于 45 秒的门槛（[02:255][a255]）。

建议统一在节点 B 强提醒，另外提前两站轻提醒一次。

### 4.2 砍掉声学和 BLE 是否稳妥，双端还有没有遗漏

砍掉是对的。Android 的基站信息有两点要在 Phase 0 实测：

- 锁屏后，[AOSP 限制最快 10 秒][aosp]才向基带请求一次新的基站信息，不是文中的 2–5 秒（[02:100][a100]）。各厂商可能不同，预检 P3（[04:121][q121]）建议在锁屏状态下测。
- 一份[江苏省地方标准][db32]（DB32/T 4686—2024，7.7.1）允许车站和旁边一段隧道划为同一个小区。上海的划分方式没有查到；如果也是这样，基站就分不清“已到站”和“停在站外 200 米”。

iOS 的遗漏见 2.1 和 2.5。

### 4.3 Phase 0 的拆分和样本是否足够

拆分方式是高效的，样本和工期偏紧。iOS 三档精度对照要求同线路、同方向、同时段每档 2–3 趟，合计 6–9 趟（[04:159][q159]），而 iOS 的最低配额只有 8–10 趟（[04:150][q150]），留给其他四组线路的很少。

建议在同一趟里每隔几站换一档，这样也能排除不同趟列车之间的差异。

### 4.4 没戴耳机又静音时，要不要响铃兜底

建议采用“15 秒未确认就渐强响铃”（[01:184][p184]），默认开启，首次使用时说明，并允许关闭。理由是 PRD 自己把“不漏报”排在“防社死”前面（[01:32][p32]）。

---

## 5. 估算方法

| 数字                                         | 算法                                                                                                                                                                                     |
| :------------------------------------------- | :--------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 20 趟零漏报对应低于 14%；低于 1% 约需 300 趟 | 零次失败时的 95% 置信上限：`1 - 0.05^(1/n)`                                                                                                                                              |
| 只靠时间推算，最多 40%–50% 准时              | 用 [03:68][g68] 的参数模拟：站间耗时标准差取 11%，停站在 25–45 秒之间均匀分布，连续两站没有可用信号。站间行车取 115 秒时为 39%，取 80 秒时为 50%。窗口是 [02:253][a253] 的 `[-5s, +15s]` |
| 短区间约占 34%–45%                           | 用[上海地铁官网][shmetro]的逐站首末班车时刻，相邻站相减，1–18 号线共 498 个区间，分别扣除 25、35、45 秒停站。官网时刻只精确到分钟，所以是估算                                            |
| 坐标偏差约 480 米                            | 用公开的 GCJ-02 换算公式计算：人民广场 482 米、龙阳路 472 米、莘庄 490 米                                                                                                                |

---

## 6. 尚未核实

- AlarmKit 和后台震动的真机表现，包括用户正在用别的 App、戴着耳机时的表现。
- 上海地铁的基站小区划分。
- 短区间的真实占比，需要跑测时用秒级数据确认。

[commit]: https://github.com/tdergouzi/subway-arrival/tree/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs
[p18]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L18
[p22]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L22
[p23]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L23
[p32]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L32
[p97]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L97
[p98]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L98
[p133]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L133
[p184]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L184
[p198]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/01-prd.md?plain=1#L198
[a17]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L17
[a48]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L48
[a85]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L85
[a91]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L91
[a100]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L100
[a131]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L131
[a169]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L169
[a181]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L181
[a208]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L208
[a252]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L252
[a253]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L253
[a255]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L255
[a258]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L258
[a259]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L259
[a271]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/02-tech-architecture.md?plain=1#L271
[g35]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/03-fusion-engine-guide.md?plain=1#L35
[g67]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/03-fusion-engine-guide.md?plain=1#L67
[g68]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/03-fusion-engine-guide.md?plain=1#L68
[g82]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/03-fusion-engine-guide.md?plain=1#L82
[g133]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/03-fusion-engine-guide.md?plain=1#L133
[q31]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L31
[q68]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L68
[q121]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L121
[q150]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L150
[q159]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L159
[q168]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L168
[q181]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L181
[q192]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L192
[q204]: https://github.com/tdergouzi/subway-arrival/blob/6151ff82470003ec3b1a280d81aa9adda0c3a4f8/docs/04-phase0-poc-plan.md?plain=1#L204
[subwayps]: https://arxiv.org/pdf/1904.01675
[vibrate]: https://developer.apple.com/documentation/audiotoolbox/ksystemsoundid_vibrate
[playback]: https://developer.apple.com/documentation/avfaudio/avaudiosession/category-swift.struct/playback
[alarmkit]: https://developer.apple.com/documentation/alarmkit/scheduling-an-alarm-with-alarmkit
[localnotif]: https://developer.apple.com/documentation/usernotifications/scheduling-a-notification-locally-from-your-app
[lund]: https://lup.lub.lu.se/luur/download?func=downloadFile&recordOId=1979993&fileOId=1979994
[stikdebug]: https://github.com/StikDebug/StikDebug/issues/500
[amap]: https://news.mydrivers.com/1/1068/1068580.htm
[oppo]: https://finance.sina.com.cn/tech/roll/2026-08-17/doc-ininqxus9142852.shtml
[aosp]: https://android.googlesource.com/platform/frameworks/opt/telephony/+/refs/heads/main/src/java/com/android/internal/telephony/DeviceStateMonitor.java
[db32]: https://dbba.sacinfo.org.cn/portal/raw/ecd09953efdd385e0cf62ce3ad40f70dfaebb09fd39d317282f88220d16d3b7d
[pipl]: https://xxzx.bjmu.edu.cn/gzzd/gjfg/14871e0a20fc4b578e6391ab31e9620e.htm
[shmetro]: https://m.shmetro.com/
