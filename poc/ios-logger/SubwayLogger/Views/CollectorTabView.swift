import SwiftUI

struct CollectorTabView: View {
    @EnvironmentObject var logger: SensorLoggerManager
    @State private var showStopConfirmation: Bool = false

    var body: some View {
        NavigationStack {
            Form {
                if logger.isRecording {
                    recordingStatusStrip
                    heroInAppTaggingSection
                    midTripEditableMetaSection
                    liveTelemetrySection
                    stopRecordingSection
                } else {
                    idleStartSection
                    tripMetaConfigSection
                    samplingAndKeepAliveSection
                    permissionsSection
                }
            }
            .navigationTitle("Phase 0 主采集 (iOS)")
            .navigationBarTitleDisplayMode(.inline)
            .confirmationDialog(
                "确定结束本次采集并落盘？",
                isPresented: $showStopConfirmation,
                titleVisibility: .visible
            ) {
                Button("停止采集并保存日志", role: .destructive) {
                    logger.stopRecording()
                }
                Button("继续采集", role: .cancel) {}
            } message: {
                Text("当前已采集 \(formatDuration(logger.elapsedSeconds))，已打标 \(logger.gtHistory.count) 条。确认到达终到站并停留 15~30s 后再停止。")
            }
        }
    }

    // MARK: - Recording Mode: Compact Top Status Strip
    @ViewBuilder
    private var recordingStatusStrip: some View {
        Section {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    Circle()
                        .fill(Color.red)
                        .frame(width: 10, height: 10)
                    Text("\(logger.line.rawValue) \(logger.direction)")
                        .font(.headline)
                        .lineLimit(1)
                    Spacer()
                    Text(formatDuration(logger.elapsedSeconds))
                        .font(.system(.title3, design: .monospaced).weight(.bold))
                        .foregroundStyle(.red)
                }
                HStack(spacing: 12) {
                    Label("\(logger.lastImuHz)Hz", systemImage: "waveform.path.ecg")
                    Label("Loc \(logger.totalLocCount)", systemImage: "location.fill")
                    Label(logger.activeAccuracyTier.displayName, systemImage: "scope")
                    Spacer()
                    Text(logger.posture.displayName)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.secondary.opacity(0.15))
                        .clipShape(Capsule())
                }
                .font(.system(.caption2, design: .monospaced))
                .foregroundStyle(.secondary)
            }
            .padding(.vertical, 2)
        }
    }

    // MARK: - Recording Mode: Hero In-App Tagging Card (Primary Workflow)
    @ViewBuilder
    private var heroInAppTaggingSection: some View {
        Section("页内真值打标（0 时钟偏差 · 实时确认）") {
            // 1. High-visibility live state banner + elapsed timer
            livePhaseBanner

            // 2. Current station selector + next station preview
            VStack(spacing: 4) {
                HStack {
                    Button {
                        logger.stepInlineStation(delta: -1)
                    } label: {
                        Image(systemName: "minus.circle.fill")
                            .font(.title2)
                    }
                    .buttonStyle(.borderless)

                    TextField("当前站名", text: $logger.gtStationName)
                        .multilineTextAlignment(.center)
                        .font(.title3.weight(.bold))
                        .textFieldStyle(.roundedBorder)

                    Text("#\(logger.gtStationIndex)/\(max(1, logger.gtStationList.count))")
                        .font(.system(.caption, design: .monospaced))
                        .foregroundStyle(.secondary)

                    Button {
                        logger.stepInlineStation(delta: 1)
                    } label: {
                        Image(systemName: "plus.circle.fill")
                            .font(.title2)
                    }
                    .buttonStyle(.borderless)
                }

                if let nextSt = logger.nextStationNamePreview {
                    Text("下一站预览：\(nextSt)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.vertical, 2)

            // 3. HUGE primary thumb-friendly action button (next expected phase)
            Button {
                logger.toggleStationPhaseInApp()
            } label: {
                VStack(spacing: 4) {
                    HStack(spacing: 8) {
                        Image(systemName: logger.gtNextPhaseIsStop ? "door.left.hand.open" : "tram.fill")
                            .font(.title2)
                        Text(logger.gtNextPhaseIsStop ? "进站停稳 / 开门" : "发车启动 / 关门")
                            .font(.title3.weight(.bold))
                    }
                    Text("记入：\(logger.gtStationName)（#\(logger.gtStationIndex)）")
                        .font(.subheadline)
                        .opacity(0.92)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 14)
            }
            .buttonStyle(.borderedProminent)
            .tint(logger.gtNextPhaseIsStop ? .green : .blue)

            // 4. Direct phase override & Undo row (for boarding mid-station or instant correction)
            HStack(spacing: 8) {
                Button {
                    logger.recordInlineGT(.stationStop)
                } label: {
                    Text("直接记停稳")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .tint(.green)

                Button {
                    logger.recordInlineGT(.stationDepart)
                } label: {
                    Text("直接记发车")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .tint(.blue)

                Button {
                    logger.undoInlineGT()
                } label: {
                    Label("撤回", systemImage: "arrow.uturn.backward")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(.red)
            }
            .font(.subheadline.weight(.medium))

            // 5. Tunnel stop controls
            HStack(spacing: 8) {
                Button {
                    logger.recordInlineGT(.tunnelStopStart)
                } label: {
                    Label("隧道临停开始", systemImage: "pause.circle.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(logger.gtTunnelStopped ? .orange : .orange.opacity(0.75))

                Button {
                    logger.recordInlineGT(.tunnelStopEnd)
                } label: {
                    Label("临停恢复行驶", systemImage: "play.circle.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(logger.gtTunnelStopped ? .teal : .gray)
            }
            .font(.subheadline)

            // 6. Auxiliary gate/transfer markers
            HStack(spacing: 8) {
                Button("进站") { logger.recordInlineGT(.enterGate) }
                    .buttonStyle(.bordered)
                Button("出站") { logger.recordInlineGT(.exitGate) }
                    .buttonStyle(.bordered)
                Button("换乘") { logger.recordInlineGT(.transferMark) }
                    .buttonStyle(.bordered)
                Spacer()
                Toggle("常亮", isOn: $logger.keepScreenAwakeDuringRecording)
                    .labelsHidden()
                Text("防息屏")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            .font(.caption)

            // 7. Recent 5 GT records with instant visual audit
            if !logger.gtHistory.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("最近打标记录")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    ForEach(logger.gtHistory.prefix(5)) { rec in
                        let undone = logger.gtUndoneIds.contains(rec.eventId)
                        HStack(spacing: 6) {
                            Text("#\(rec.eventId)")
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(.secondary)
                            Text(GTEventType(rawValue: rec.gtEvent)?.shortLabel ?? rec.gtEvent)
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(badgeColor(for: rec.gtEvent))
                                .strikethrough(undone)
                            Text("\(rec.stationName)(#\(rec.stationIndex))")
                                .font(.caption2)
                                .strikethrough(undone)
                            Spacer()
                            Text(formatEpochTime(rec.epoch_ms))
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                .padding(.top, 2)
            }
        }
    }

    @ViewBuilder
    private var livePhaseBanner: some View {
        let bannerInfo = currentBannerInfo()
        HStack(spacing: 10) {
            Image(systemName: bannerInfo.icon)
                .font(.title3)
                .foregroundStyle(bannerInfo.color)
            VStack(alignment: .leading, spacing: 2) {
                Text(bannerInfo.title)
                    .font(.subheadline.weight(.bold))
                    .foregroundStyle(bannerInfo.color)
                Text(bannerInfo.subtitle)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            if let elapsed = logger.lastGtElapsedSeconds {
                Text(formatDuration(elapsed))
                    .font(.system(.headline, design: .monospaced).weight(.bold))
                    .foregroundStyle(bannerInfo.color)
            }
        }
        .padding(10)
        .background(bannerInfo.color.opacity(0.12))
        .clipShape(RoundedRectangle(cornerRadius: 10))
    }

    private func currentBannerInfo() -> (icon: String, title: String, subtitle: String, color: Color) {
        if logger.gtTunnelStopped {
            return (
                "exclamationmark.octagon.fill",
                "隧道临停中 · 临近 \(logger.lastGtStationName)",
                "记于 \(logger.lastGtTimeString) · 恢复启动后请点「临停恢复行驶」",
                .orange
            )
        }
        switch logger.lastGtEventType {
        case .stationStop:
            return (
                "checkmark.circle.fill",
                "已停靠 · \(logger.lastGtStationName)",
                "停稳记于 \(logger.lastGtTimeString) · 车体滑动瞬间点下方蓝色发车",
                .green
            )
        case .stationDepart:
            return (
                "tram.fill",
                "行驶中 · 离开 \(logger.lastGtStationName) → \(logger.gtStationName)",
                "发车记于 \(logger.lastGtTimeString) · 到站开门叮咚瞬间点下方绿色停稳",
                .blue
            )
        case .tunnelStopEnd:
            return (
                "play.circle.fill",
                "临停已恢复行驶 · 前往 \(logger.gtStationName)",
                "恢复记于 \(logger.lastGtTimeString)",
                .teal
            )
        default:
            return (
                "hand.tap.fill",
                "等待首条打标 · \(logger.gtStationName)",
                "若已在始发站车厢内，发车瞬间可直接点「直接记发车」",
                .secondary
            )
        }
    }

    // MARK: - Recording Mode: Mid-Trip Editable Metadata
    @ViewBuilder
    private var midTripEditableMetaSection: some View {
        Section("采集中可随时补改（同步写入 end meta）") {
            Picker("车型", selection: $logger.trainType) {
                ForEach(TrainType.allCases) { t in
                    Text(t.displayName).tag(t)
                }
            }
            Picker("实际姿态", selection: $logger.posture) {
                ForEach(DevicePosture.allCases) { p in
                    Text(p.displayName).tag(p)
                }
            }
            .pickerStyle(.segmented)
            TextField("备注（如：早高峰临停 / 换乘通道）", text: $logger.notes)
        }
    }

    // MARK: - Recording Mode: Live Telemetry
    @ViewBuilder
    private var liveTelemetrySection: some View {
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
                Button("手动切换下一精度档位") {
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

    // MARK: - Recording Mode: Guarded Stop Section (Bottom, Prevents Accidental Tap)
    @ViewBuilder
    private var stopRecordingSection: some View {
        Section {
            Button(role: .destructive) {
                if logger.elapsedSeconds >= 10 {
                    showStopConfirmation = true
                } else {
                    logger.stopRecording()
                }
            } label: {
                HStack {
                    Spacer()
                    Image(systemName: "stop.circle.fill")
                    Text("停止采集并落盘")
                        .fontWeight(.semibold)
                    Spacer()
                }
                .padding(.vertical, 8)
            }
            .buttonStyle(.borderedProminent)
            .tint(.red)
        } footer: {
            Text("到达目的站停稳后建议多留 15~30 秒再停止，确保终到站停靠窗口锚点完整落盘。")
        }
    }

    // MARK: - Idle Mode Sections
    @ViewBuilder
    private var idleStartSection: some View {
        Section("状态与开始采集") {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Circle()
                        .fill(Color.green)
                        .frame(width: 10, height: 10)
                    Text("待机就绪")
                        .font(.headline)
                    Spacer()
                    if logger.accuracyPolicy == .rotate3St {
                        Text("起始档位: \(logger.accuracyStartTier.displayName)")
                            .font(.system(.caption2, design: .monospaced))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 3)
                            .background(Color.blue.opacity(0.12))
                            .foregroundStyle(.blue)
                            .clipShape(Capsule())
                    }
                }
                Text(logger.statusMessage)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Button {
                logger.startRecording()
            } label: {
                HStack {
                    Spacer()
                    Image(systemName: "record.circle.fill")
                    Text("开始采集原始日志")
                        .fontWeight(.semibold)
                    Spacer()
                }
                .padding(.vertical, 10)
            }
            .buttonStyle(.borderedProminent)
            .tint(.blue)

            if let savedURL = logger.lastSavedURL {
                ShareLink(item: savedURL) {
                    Label("AirDrop / 分享最近一次日志", systemImage: "square.and.arrow.up")
                }
            }
        }
    }

    @ViewBuilder
    private var tripMetaConfigSection: some View {
        Section("行程元信息（已自动记住上次配置）") {
            Picker("测试模式", selection: $logger.mode) {
                ForEach(CollectionMode.allCases) { m in
                    Text(m.displayName).tag(m)
                }
            }

            Picker("数据集标签", selection: $logger.dataset) {
                ForEach(DatasetSplit.allCases) { d in
                    Text(d.displayName).tag(d)
                }
            }

            Picker("线路", selection: $logger.line) {
                ForEach(MetroLinePreset.allCases) { l in
                    Text("\(l.rawValue) \(l.displayName)").tag(l)
                }
            }

            Picker("出发站", selection: $logger.originStation) {
                ForEach(logger.line.sampleStations, id: \.self) { st in
                    Text(st).tag(st)
                }
            }

            Picker("终点站", selection: $logger.destinationStation) {
                ForEach(logger.line.sampleStations, id: \.self) { st in
                    Text(st).tag(st)
                }
            }

            HStack {
                Text("路线：\(logger.direction)（共 \(logger.gtStationList.count) 站）")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                Button("起终互换") {
                    logger.swapOriginAndDestination()
                }
                .font(.caption)
                .buttonStyle(.bordered)
            }

            Picker("持机姿态", selection: $logger.posture) {
                ForEach(DevicePosture.allCases) { p in
                    Text(p.displayName).tag(p)
                }
            }
            .pickerStyle(.segmented)

            Picker("时段", selection: $logger.period) {
                ForEach(TrafficPeriod.allCases) { p in
                    Text(p.displayName).tag(p)
                }
            }
            .pickerStyle(.segmented)

            Picker("车型（上车后也可随时改）", selection: $logger.trainType) {
                ForEach(TrainType.allCases) { t in
                    Text(t.displayName).tag(t)
                }
            }

            TextField("运营商（如 ChinaUnicom）", text: $logger.carrier)
            TextField("备注（选填）", text: $logger.notes)
        }
    }

    @ViewBuilder
    private var samplingAndKeepAliveSection: some View {
        Section("采样率、定位精度与防杀兜底") {
            Picker("IMU 采样率", selection: $logger.imuTargetHz) {
                ForEach(IMUSampleRate.allCases) { rate in
                    Text(rate.label).tag(rate)
                }
            }
            .pickerStyle(.segmented)
            .disabled(logger.mode == .modeA)

            if logger.mode == .modeA {
                Text("模式 A 强制锁定 100 Hz 原始 IMU；每录完一趟自动顺移下次轮换起始档位")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Picker("desiredAccuracy 策略", selection: $logger.accuracyPolicy) {
                ForEach(AccuracyPolicy.allCases) { p in
                    Text(p.displayName).tag(p)
                }
            }

            if logger.accuracyPolicy == .rotate3St {
                Picker("本趟轮换起始档位", selection: $logger.accuracyStartTier) {
                    ForEach(AccuracyTier.allCases) { t in
                        Text(t.displayName).tag(t)
                    }
                }

                Text("有发车打标时每满 3 站离站自动切档；无打标时按 \(logger.rotationIntervalSeconds)s 定时兜底")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Toggle("页内打标时保持屏幕常亮（防息屏）", isOn: $logger.keepScreenAwakeDuringRecording)
            if logger.keepScreenAwakeDuringRecording {
                Text("已开启防息屏：适合模式 A 手持免解锁一键打标；测锁屏保活/模式 B 耗时请关闭")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Picker("防杀保险丝", selection: $logger.deadmanMode) {
                ForEach(DeadmanMode.allCases) { dm in
                    Text(dm.displayName).tag(dm)
                }
            }

            if logger.deadmanMode != .off {
                Stepper("兜底窗口：\(logger.deadmanHorizonSeconds) 秒", value: $logger.deadmanHorizonSeconds, in: 45...300, step: 15)
                Stepper("续期间隔：\(logger.deadmanRefreshIntervalSeconds) 秒", value: $logger.deadmanRefreshIntervalSeconds, in: 15...60, step: 5)
            }
        }
    }

    @ViewBuilder
    private var permissionsSection: some View {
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

    // MARK: - Formatting Helpers
    private func badgeColor(for event: String) -> Color {
        switch event {
        case GTEventType.stationStop.rawValue: return .green
        case GTEventType.stationDepart.rawValue: return .blue
        case GTEventType.tunnelStopStart.rawValue: return .orange
        case GTEventType.tunnelStopEnd.rawValue: return .teal
        case GTEventType.undo.rawValue: return .red
        default: return .secondary
        }
    }

    private func formatEpochTime(_ epochMs: Int64) -> String {
        let d = Date(timeIntervalSince1970: Double(epochMs) / 1000.0)
        return Self.timeFormatter.string(from: d)
    }

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    private func formatDuration(_ sec: Int) -> String {
        let m = sec / 60
        let s = sec % 60
        return String(format: "%02d:%02d", m, s)
    }
}
