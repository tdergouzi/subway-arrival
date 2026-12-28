import SwiftUI

struct CollectorTabView: View {
    @EnvironmentObject var logger: SensorLoggerManager

    var body: some View {
        NavigationStack {
            Form {
                Section("状态与控制") {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Circle()
                                .fill(logger.isRecording ? Color.red : Color.green)
                                .frame(width: 10, height: 10)
                            Text(logger.isRecording ? "正在采集中（可锁屏放裤兜/背包）" : "待机就绪")
                                .font(.headline)
                            Spacer()
                            if logger.isRecording {
                                Text(formatDuration(logger.elapsedSeconds))
                                    .font(.system(.headline, design: .monospaced))
                                    .foregroundStyle(.red)
                            }
                        }
                        Text(logger.statusMessage)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }

                    Button {
                        if logger.isRecording {
                            logger.stopRecording()
                        } else {
                            logger.startRecording()
                        }
                    } label: {
                        HStack {
                            Spacer()
                            Image(systemName: logger.isRecording ? "stop.circle.fill" : "record.circle.fill")
                            Text(logger.isRecording ? "停止采集并落盘" : "开始采集原始日志")
                                .fontWeight(.semibold)
                            Spacer()
                        }
                        .padding(.vertical, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(logger.isRecording ? .red : .blue)

                    if let savedURL = logger.lastSavedURL, !logger.isRecording {
                        ShareLink(item: savedURL) {
                            Label("AirDrop / 分享最近一次日志", systemImage: "square.and.arrow.up")
                        }
                    }
                }

                if logger.isRecording {
                    inlineGTSection
                    Section("实时遥测（WGS-84）") {
                        HStack {
                            Text("IMU 实时 / 累计")
                            Spacer()
                            Text("\(logger.lastImuHz) Hz（目标 \(logger.imuTargetHz.rawValue) Hz）| \(logger.totalImuCount)")
                                .font(.system(.caption, design: .monospaced))
                        }
                        HStack {
                            Text("1Hz 心跳 / 最大间隔")
                            Spacer()
                            Text("#\(logger.heartbeatSeq) | max \(logger.maxHeartbeatGapMs) ms")
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(logger.maxHeartbeatGapMs > 2000 ? .red : .primary)
                        }
                        HStack {
                            Text("Baro / Motion / Loc")
                            Spacer()
                            Text("\(logger.totalBaroCount) / \(logger.totalMotionCount) / \(logger.totalLocCount)")
                                .font(.system(.caption, design: .monospaced))
                        }
                        VStack(alignment: .leading, spacing: 2) {
                            Text("最新定位（WGS-84）")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(logger.lastLocSummary)
                                .font(.system(.caption, design: .monospaced))
                        }
                        HStack {
                            Text("气压计")
                            Spacer()
                            Text(logger.lastBaroSummary)
                                .font(.system(.caption, design: .monospaced))
                        }
                        HStack {
                            Text("当前精度档位")
                            Spacer()
                            Text("\(logger.activeAccuracyTier.displayName) (轮次 #\(logger.rotationCycleIndex))")
                                .font(.system(.caption, design: .monospaced))
                        }
                        if logger.accuracyPolicy == .rotate3St {
                            Button("手动切换下一精度档位（每3站切档）") {
                                logger.advanceAccuracyTier(reason: "manual_3st_step")
                            }
                            .buttonStyle(.bordered)
                        }
                        HStack {
                            Text("AlarmKit 防杀保险丝")
                            Spacer()
                            Text(logger.deadmanStatus)
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        HStack {
                            Text("已写入大小")
                            Spacer()
                            Text(String(format: "%.1f KB", Double(logger.writtenBytes) / 1024.0))
                                .font(.system(.caption, design: .monospaced))
                        }
                    }
                }

                Section("行程元信息（meta）") {
                    Picker("测试模式", selection: $logger.mode) {
                        ForEach(CollectionMode.allCases) { m in
                            Text(m.displayName).tag(m)
                        }
                    }
                    .disabled(logger.isRecording)

                    Picker("数据集标签", selection: $logger.dataset) {
                        ForEach(DatasetSplit.allCases) { d in
                            Text(d.displayName).tag(d)
                        }
                    }
                    .disabled(logger.isRecording)

                    Picker("线路", selection: $logger.line) {
                        ForEach(MetroLinePreset.allCases) { l in
                            Text("\(l.rawValue) \(l.displayName)").tag(l)
                        }
                    }
                    .disabled(logger.isRecording)

                    Picker("出发站", selection: $logger.originStation) {
                        ForEach(logger.line.sampleStations, id: \.self) { st in
                            Text(st).tag(st)
                        }
                    }
                    .disabled(logger.isRecording)

                    Picker("终点站", selection: $logger.destinationStation) {
                        ForEach(logger.line.sampleStations, id: \.self) { st in
                            Text(st).tag(st)
                        }
                    }
                    .disabled(logger.isRecording)

                    HStack {
                        Text("自动匹配：\(logger.direction)（共 \(logger.gtStationList.count) 站）")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("起终互换") {
                            logger.swapOriginAndDestination()
                        }
                        .font(.caption)
                        .buttonStyle(.bordered)
                        .disabled(logger.isRecording)
                    }

                    Picker("持机姿态", selection: $logger.posture) {
                        ForEach(DevicePosture.allCases) { p in
                            Text(p.displayName).tag(p)
                        }
                    }
                    .pickerStyle(.segmented)
                    .disabled(logger.isRecording)

                    Picker("时段", selection: $logger.period) {
                        ForEach(TrafficPeriod.allCases) { p in
                            Text(p.displayName).tag(p)
                        }
                    }
                    .pickerStyle(.segmented)
                    .disabled(logger.isRecording)

                    Picker("车型", selection: $logger.trainType) {
                        ForEach(TrainType.allCases) { t in
                            Text(t.displayName).tag(t)
                        }
                    }
                    .disabled(logger.isRecording)

                    TextField("运营商（如 ChinaUnicom）", text: $logger.carrier)
                        .disabled(logger.isRecording)
                    TextField("备注（选填）", text: $logger.notes)
                        .disabled(logger.isRecording)
                }

                Section("采样率、定位精度与防杀兜底") {
                    Picker("IMU 采样率", selection: $logger.imuTargetHz) {
                        ForEach(IMUSampleRate.allCases) { rate in
                            Text(rate.label).tag(rate)
                        }
                    }
                    .pickerStyle(.segmented)
                    .disabled(logger.isRecording || logger.mode == .modeA)

                    if logger.mode == .modeA {
                        Text("模式 A 强制锁定 100 Hz 原始 IMU（满足高频轮轨振谱分析）")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }

                    Picker("desiredAccuracy 策略", selection: $logger.accuracyPolicy) {
                        ForEach(AccuracyPolicy.allCases) { p in
                            Text(p.displayName).tag(p)
                        }
                    }
                    .disabled(logger.isRecording)

                    if logger.accuracyPolicy == .rotate3St {
                        Picker("轮换起始档位", selection: $logger.accuracyStartTier) {
                            ForEach(AccuracyTier.allCases) { t in
                                Text(t.displayName).tag(t)
                            }
                        }
                        .disabled(logger.isRecording)

                        Stepper("自动轮换周期：\(logger.rotationIntervalSeconds) 秒", value: $logger.rotationIntervalSeconds, in: 120...600, step: 60)
                            .disabled(logger.isRecording)
                    }

                    Picker("防杀保险丝", selection: $logger.deadmanMode) {
                        ForEach(DeadmanMode.allCases) { dm in
                            Text(dm.displayName).tag(dm)
                        }
                    }
                    .disabled(logger.isRecording)

                    if logger.deadmanMode != .off {
                        Stepper("兜底窗口：\(logger.deadmanHorizonSeconds) 秒", value: $logger.deadmanHorizonSeconds, in: 45...300, step: 15)
                            .disabled(logger.isRecording)
                        Stepper("续期间隔：\(logger.deadmanRefreshIntervalSeconds) 秒", value: $logger.deadmanRefreshIntervalSeconds, in: 15...60, step: 5)
                            .disabled(logger.isRecording)
                    }
                }

                Section("权限检查（使用前点一键授权）") {
                    HStack {
                        Text("定位权限 (WhenInUse)")
                        Spacer()
                        Text(logger.locationAuthText).foregroundStyle(.secondary)
                    }
                    HStack {
                        Text("运动与健身 (Motion)")
                        Spacer()
                        Text(logger.motionAuthText).foregroundStyle(.secondary)
                    }
                    HStack {
                        Text("AlarmKit 闹钟权限")
                        Spacer()
                        Text(logger.alarmAuthText).foregroundStyle(.secondary)
                    }
                    HStack {
                        Text("通知权限")
                        Spacer()
                        Text(logger.notifAuthText).foregroundStyle(.secondary)
                    }
                    Button("一键请求全部所需权限") {
                        logger.requestAllPermissions()
                    }
                }
            }
            .navigationTitle("Phase 0 主采集 (iOS)")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    @ViewBuilder
    private var inlineGTSection: some View {
        Section("单机真值打标（同文件合流 · 0 时钟偏差）") {
            VStack(alignment: .leading, spacing: 4) {
                Text(logger.lastGtFeedback)
                    .font(.caption)
                    .fontWeight(.semibold)
                Text("裤兜盲打：iOS 设置 → 操作按钮 → 快捷指令 → 选「地铁停稳/发车切换」（下次将记 \(logger.gtNextPhaseIsStop ? "station_stop" : "station_depart")）")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }

            HStack {
                Button {
                    logger.stepInlineStation(delta: -1)
                } label: {
                    Image(systemName: "minus.circle.fill")
                }
                .buttonStyle(.borderless)

                TextField("当前站名", text: $logger.gtStationName)
                    .multilineTextAlignment(.center)
                    .font(.headline)
                    .textFieldStyle(.roundedBorder)

                Text("#\(logger.gtStationIndex)")
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)

                Button {
                    logger.stepInlineStation(delta: 1)
                } label: {
                    Image(systemName: "plus.circle.fill")
                }
                .buttonStyle(.borderless)
            }

            HStack(spacing: 8) {
                Button("停稳/开门") {
                    logger.recordInlineGT(.stationStop)
                }
                .buttonStyle(.borderedProminent)
                .tint(.green)
                .frame(maxWidth: .infinity)

                Button("发车/关门") {
                    logger.recordInlineGT(.stationDepart)
                }
                .buttonStyle(.borderedProminent)
                .tint(.blue)
                .frame(maxWidth: .infinity)
            }

            HStack(spacing: 8) {
                Button("隧道临停") {
                    logger.recordInlineGT(.tunnelStopStart)
                }
                .buttonStyle(.borderedProminent)
                .tint(.orange)
                .frame(maxWidth: .infinity)

                Button("恢复行驶") {
                    logger.recordInlineGT(.tunnelStopEnd)
                }
                .buttonStyle(.borderedProminent)
                .tint(.teal)
                .frame(maxWidth: .infinity)
            }

            HStack(spacing: 8) {
                Button("进站") { logger.recordInlineGT(.enterGate) }
                    .buttonStyle(.bordered)
                Button("出站") { logger.recordInlineGT(.exitGate) }
                    .buttonStyle(.bordered)
                Button("换乘") { logger.recordInlineGT(.transferMark) }
                    .buttonStyle(.bordered)
                Button("高德响") { logger.recordInlineGT(.amapAlert) }
                    .buttonStyle(.borderedProminent)
                    .tint(.yellow)
                    .foregroundStyle(.black)
                Button("撤回") { logger.undoInlineGT() }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
            }
            .font(.caption)

            if !logger.gtHistory.isEmpty {
                ForEach(logger.gtHistory.prefix(5)) { rec in
                    let undone = logger.gtUndoneIds.contains(rec.eventId)
                    HStack {
                        Text("#\(rec.eventId) \(rec.gtEvent)")
                            .font(.system(.caption2, design: .monospaced))
                            .strikethrough(undone)
                        Text("\(rec.stationName)(#\(rec.stationIndex))")
                            .font(.caption2)
                            .strikethrough(undone)
                        Spacer()
                        Text(rec.source)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    private func formatDuration(_ sec: Int) -> String {
        let m = sec / 60
        let s = sec % 60
        return String(format: "%02d:%02d", m, s)
    }
}
