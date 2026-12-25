import SwiftUI

struct ContentView: View {
    @EnvironmentObject var manager: AlertTestManager

    var body: some View {
        NavigationStack {
            List {
                Section("0. 权限与实时环境") {
                    LabeledContent("通知权限", value: manager.notificationStatus)
                    LabeledContent("AlarmKit 权限", value: manager.alarmAuthStatus)
                    LabeledContent("定位权限（保活用）", value: manager.locationStatus)
                    LabeledContent("音频路由") {
                        Text(manager.audioRouteDescription)
                            .foregroundStyle(manager.isHeadphonesConnected ? .green : .secondary)
                            .multilineTextAlignment(.trailing)
                    }
                    LabeledContent("后台保活状态") {
                        Text(manager.isKeepAliveActive ? "运行中（蓝色定位指示）" : "未开启")
                            .foregroundStyle(manager.isKeepAliveActive ? .blue : .secondary)
                    }

                    HStack {
                        Button("一键请求权限") {
                            manager.requestAllPermissions()
                        }
                        .buttonStyle(.borderedProminent)

                        Spacer()

                        Button("刷新状态") {
                            manager.refreshAllStatuses()
                            manager.refreshAudioRoute()
                        }
                        .buttonStyle(.bordered)
                    }

                    Picker("延迟触发时间", selection: $manager.delaySeconds) {
                        Text("10 秒").tag(10)
                        Text("30 秒").tag(30)
                        Text("60 秒").tag(60)
                    }
                    .pickerStyle(.segmented)
                }

                Section {
                    Toggle("仅连接耳机时播报（防外放）", isOn: $manager.headphonesOnlyForVoice)
                    Button("预约 \(manager.delaySeconds)s 后后台语音播报（Audio Ducking）") {
                        manager.scheduleBackgroundVoiceTest()
                    }
                    .buttonStyle(.borderedProminent)
                } header: {
                    Text("通道 1：耳机后台语音播报")
                } footer: {
                    Text("自动开启后台定位保活；点完后请戴耳机播放音乐/刷视频并锁屏，验证压低媒体音与播报清晰度。")
                }

                Section {
                    Toggle("使用 Time Sensitive（时效性通知）", isOn: $manager.useTimeSensitiveNotification)
                    Toggle("携带默认提示音", isOn: $manager.useNotificationSound)

                    Button("2A：预约 \(manager.delaySeconds)s 后本地通知") {
                        manager.scheduleLocalNotificationTest()
                    }
                    .buttonStyle(.bordered)

                    Button("2B：预约 \(manager.delaySeconds)s 后后台连震 10 次（kSystemSoundID_Vibrate）") {
                        manager.scheduleBackgroundVibrateLoopTest()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.indigo)
                } header: {
                    Text("通道 2：系统通知 & 后台连续震动上限")
                } footer: {
                    Text("2B 用于实测 iOS 锁屏/静音状态下，后台循环调用系统震动到底能震几次、会不会被系统吞掉。")
                }

                Section {
                    Picker("调度类型", selection: $manager.alarmScheduleKind) {
                        ForEach(AlarmScheduleKind.allCases) { kind in
                            Text(kind.rawValue).tag(kind)
                        }
                    }
                    .pickerStyle(.segmented)

                    Picker("提示音模式", selection: $manager.alarmSoundMode) {
                        ForEach(AlarmSoundMode.allCases) { mode in
                            Text(mode.rawValue).tag(mode)
                        }
                    }

                    HStack {
                        Button("预约 \(manager.delaySeconds)s 后 AlarmKit 闹钟") {
                            manager.scheduleAlarmKitTest()
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.orange)

                        Spacer()

                        Button("取消全部(\(manager.activeAlarmCount))") {
                            manager.cancelAllAlarmKitAlarms()
                        }
                        .buttonStyle(.bordered)
                    }
                } header: {
                    Text("通道 3：AlarmKit（系统闹钟级 + 静音纯震实验）")
                } footer: {
                    Text("重点实测：静音 + 专注模式下，选「静音 CAF」能否触发闹钟级持续强震且完全不出声。")
                }

                Section {
                    Picker("兜底倒计时窗口", selection: $manager.deadmanHorizonSeconds) {
                        Text("30 秒").tag(30)
                        Text("60 秒").tag(60)
                    }
                    .pickerStyle(.segmented)

                    if manager.isDeadmanActive {
                        LabeledContent("已续期次数", value: "\(manager.deadmanRefreshCount) 次")
                        if let next = manager.deadmanNextFireTime {
                            LabeledContent("当前兜底触发点", value: next.formatted(date: .omitted, time: .standard))
                        }
                    }

                    HStack {
                        Button(manager.isDeadmanActive ? "重新开启防杀保险丝" : "开启防杀保险丝（每 15s 续期）") {
                            manager.startDeadmanSwitch()
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.red)

                        Spacer()

                        if manager.isDeadmanActive {
                            Button("停止") {
                                manager.stopDeadmanSwitch()
                            }
                            .buttonStyle(.bordered)
                        }
                    }
                } header: {
                    Text("通道 4：滚动本地通知防杀兜底")
                } footer: {
                    Text("点击开启后，看到续期 1 次即可上滑彻底杀掉 App（模拟系统强杀），等待窗口到期确认系统仍弹出提醒。")
                }

                Section("实时事件日志") {
                    if manager.logs.isEmpty {
                        Text("暂无日志")
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(Array(manager.logs.enumerated()), id: \.offset) { _, line in
                            Text(line)
                                .font(.caption2.monospaced())
                                .textSelection(.enabled)
                        }
                    }
                }
            }
            .navigationTitle("M0.5 提醒送达实测")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("全部停止", role: .destructive) {
                        manager.stopAllTests()
                    }
                }
            }
        }
    }
}
