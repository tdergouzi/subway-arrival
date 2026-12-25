import ActivityKit
import AlarmKit
import AVFAudio
import AudioToolbox
import CoreLocation
import Foundation
import SwiftUI
import UIKit
import UserNotifications

struct SubwayAlarmMetadata: AlarmMetadata {
    var stationName: String = "人民广场"
}

enum AlarmSoundMode: String, CaseIterable, Identifiable {
    case systemDefault = "系统默认铃声"
    case silentCAF = "静音 CAF（纯震动实验）"
    case gentleChimeCAF = "柔和提示音 CAF"

    var id: String { rawValue }

    var alertSound: AlertConfiguration.AlertSound {
        switch self {
        case .systemDefault:
            return .default
        case .silentCAF:
            return .named("silent_vibrate_only.caf")
        case .gentleChimeCAF:
            return .named("gentle_chime.caf")
        }
    }
}

enum AlarmScheduleKind: String, CaseIterable, Identifiable {
    case fixedAlarm = "Fixed 闹钟"
    case countdownTimer = "Timer 倒计时"

    var id: String { rawValue }
}

@MainActor
final class AlertTestManager: NSObject, ObservableObject {
    // MARK: - Published State
    @Published var notificationStatus: String = "未检查"
    @Published var alarmAuthStatus: String = "未检查"
    @Published var locationStatus: String = "未检查"
    @Published var audioRouteDescription: String = "检测中..."
    @Published var isHeadphonesConnected: Bool = false

    @Published var delaySeconds: Int = 30
    @Published var isKeepAliveActive: Bool = false
    @Published var headphonesOnlyForVoice: Bool = false
    @Published var useTimeSensitiveNotification: Bool = true
    @Published var useNotificationSound: Bool = true
    @Published var alarmSoundMode: AlarmSoundMode = .silentCAF
    @Published var alarmScheduleKind: AlarmScheduleKind = .fixedAlarm

    @Published var isDeadmanActive: Bool = false
    @Published var deadmanHorizonSeconds: Int = 60
    @Published var deadmanRefreshCount: Int = 0
    @Published var deadmanNextFireTime: Date?

    @Published var activeAlarmCount: Int = 0
    @Published var logs: [String] = []

    // MARK: - Private Services
    private let locationManager = CLLocationManager()
    private var backgroundSession: CLBackgroundActivitySession?
    private let synthesizer = AVSpeechSynthesizer()

    private var voiceDelayTimer: Timer?
    private var vibrateDelayTimer: Timer?
    private var vibratePulseTimer: Timer?
    private var vibratePulsesRemaining: Int = 0
    private var deadmanRefreshTimer: Timer?

    private let deadmanNotificationID = "subway.m05.deadman.switch"
    private let logFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss.S"
        return f
    }()

    override init() {
        super.init()
        locationManager.delegate = self
        locationManager.desiredAccuracy = kCLLocationAccuracyHundredMeters
        locationManager.activityType = .otherNavigation
        locationManager.pausesLocationUpdatesAutomatically = false
        locationManager.showsBackgroundLocationIndicator = true

        synthesizer.delegate = self
        UNUserNotificationCenter.current().delegate = self

        NotificationCenter.default.addObserver(
            self,
            selector: #selector(handleAudioRouteChange(_:)),
            name: AVAudioSession.routeChangeNotification,
            object: nil
        )

        refreshAllStatuses()
        refreshAudioRoute()
        appendLog("M0.5 提醒测试启动完成（iOS \(UIDevice.current.systemVersion)）")
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }

    // MARK: - Permissions & Status
    func refreshAllStatuses() {
        Task {
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            self.notificationStatus = Self.formatNotificationStatus(settings.authorizationStatus)
        }
        alarmAuthStatus = Self.formatAlarmStatus(AlarmManager.shared.authorizationState)
        locationStatus = Self.formatLocationStatus(locationManager.authorizationStatus)
        refreshActiveAlarms()
    }

    func requestAllPermissions() {
        appendLog("开始请求通知 / AlarmKit / 定位权限...")
        Task {
            do {
                let granted = try await UNUserNotificationCenter.current().requestAuthorization(
                    options: [.alert, .sound, .badge]
                )
                appendLog("通知权限请求结果：\(granted ? "已允许" : "被拒绝")")
            } catch {
                appendLog("通知权限请求失败：\(error.localizedDescription)")
            }

            do {
                let state = try await AlarmManager.shared.requestAuthorization()
                alarmAuthStatus = Self.formatAlarmStatus(state)
                appendLog("AlarmKit 权限请求结果：\(alarmAuthStatus)")
            } catch {
                appendLog("AlarmKit 权限请求失败：\(error.localizedDescription)")
            }

            locationManager.requestWhenInUseAuthorization()
            refreshAllStatuses()
        }
    }

    func refreshAudioRoute() {
        let outputs = AVAudioSession.sharedInstance().currentRoute.outputs
        let headphonePorts: Set<AVAudioSession.Port> = [
            .bluetoothA2DP, .bluetoothHFP, .bluetoothLE, .headphones, .usbAudio
        ]
        let connectedHeadphones = outputs.filter { headphonePorts.contains($0.portType) }
        isHeadphonesConnected = !connectedHeadphones.isEmpty
        if let first = connectedHeadphones.first {
            audioRouteDescription = "已连耳机：\(first.portName) (\(first.portType.rawValue))"
        } else if let out = outputs.first {
            audioRouteDescription = "未连耳机：\(out.portName) (\(out.portType.rawValue))"
        } else {
            audioRouteDescription = "未检测到音频输出"
        }
    }

    @objc private func handleAudioRouteChange(_ notification: Notification) {
        Task { @MainActor in
            refreshAudioRoute()
            appendLog("音频路由变更 → \(audioRouteDescription)")
        }
    }

    // MARK: - Background Keep-Alive (Simulated Ride)
    func startBackgroundKeepAlive() {
        guard !isKeepAliveActive else { return }
        let auth = locationManager.authorizationStatus
        if auth == .notDetermined {
            locationManager.requestWhenInUseAuthorization()
        }
        locationManager.allowsBackgroundLocationUpdates = true
        locationManager.startUpdatingLocation()
        backgroundSession = CLBackgroundActivitySession()
        isKeepAliveActive = true
        appendLog("已开启后台定位保活（模拟乘车锁屏运行）")
    }

    func stopBackgroundKeepAlive() {
        locationManager.stopUpdatingLocation()
        backgroundSession?.invalidate()
        backgroundSession = nil
        isKeepAliveActive = false
        appendLog("已停止后台定位保活")
    }

    // MARK: - Channel 1: Background Voice Announcement (Audio Ducking)
    func scheduleBackgroundVoiceTest() {
        voiceDelayTimer?.invalidate()
        startBackgroundKeepAlive()

        let delay = TimeInterval(delaySeconds)
        appendLog("[通道1] 已预约 \(delaySeconds)s 后后台语音播报（仅耳机=\(headphonesOnlyForVoice ? "开" : "关")），请立刻锁屏或切去刷视频")

        voiceDelayTimer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            Task { @MainActor in
                self?.triggerVoiceAnnouncement()
            }
        }
    }

    func triggerVoiceAnnouncement() {
        refreshAudioRoute()
        let appState = Self.formatAppState(UIApplication.shared.applicationState)
        if headphonesOnlyForVoice && !isHeadphonesConnected {
            appendLog("[通道1] 到点触发（\(appState)），因未连耳机且已勾选“仅耳机播报”，已跳过外放")
            return
        }

        let session = AVAudioSession.sharedInstance()
        do {
            try session.setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
            try session.setActive(true)
            let utterance = AVSpeechUtterance(string: "下一站，人民广场，请准备下车。下一站，人民广场，请准备下车。")
            utterance.voice = AVSpeechSynthesisVoice(language: "zh-CN")
            utterance.rate = 0.50
            synthesizer.speak(utterance)
            appendLog("[通道1] 开始播报（状态=\(appState)，路由=\(audioRouteDescription)）")
        } catch {
            appendLog("[通道1] 激活 AVAudioSession 失败：\(error.localizedDescription)")
        }
    }

    // MARK: - Channel 2A: Local Notification
    func scheduleLocalNotificationTest() {
        let content = UNMutableNotificationContent()
        content.title = "下一站：人民广场"
        content.body = "M0.5 通道2A 测试（\(useTimeSensitiveNotification ? "TimeSensitive" : "Active")，声音=\(useNotificationSound ? "开" : "关")）"
        content.interruptionLevel = useTimeSensitiveNotification ? .timeSensitive : .active
        if useNotificationSound {
            content.sound = .default
        }

        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: TimeInterval(delaySeconds), repeats: false)
        let request = UNNotificationRequest(identifier: "subway.m05.local.\(UUID().uuidString)", content: content, trigger: trigger)

        UNUserNotificationCenter.current().add(request) { [weak self] error in
            Task { @MainActor in
                if let error {
                    self?.appendLog("[通道2A] 预约本地通知失败：\(error.localizedDescription)")
                } else {
                    self?.appendLog("[通道2A] 已预约 \(self?.delaySeconds ?? 0)s 后本地通知，请立刻锁屏/放入裤兜测试")
                }
            }
        }
    }

    // MARK: - Channel 2B: Background Repeated System Vibrate Experiment
    func scheduleBackgroundVibrateLoopTest() {
        vibrateDelayTimer?.invalidate()
        vibratePulseTimer?.invalidate()
        startBackgroundKeepAlive()

        let delay = TimeInterval(delaySeconds)
        appendLog("[通道2B] 已预约 \(delaySeconds)s 后在后台连续调用 10 次系统震动（间隔 1.5s），请立刻锁屏并观察手机到底震几次")

        vibrateDelayTimer = Timer.scheduledTimer(withTimeInterval: delay, repeats: false) { [weak self] _ in
            Task { @MainActor in
                self?.startVibrateBurst()
            }
        }
    }

    private func startVibrateBurst() {
        vibratePulsesRemaining = 10
        fireOneVibratePulse()
        vibratePulseTimer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] timer in
            Task { @MainActor in
                guard let self else {
                    timer.invalidate()
                    return
                }
                if self.vibratePulsesRemaining <= 0 {
                    timer.invalidate()
                    self.appendLog("[通道2B] 10 次系统震动调用循环结束")
                    return
                }
                self.fireOneVibratePulse()
            }
        }
    }

    private func fireOneVibratePulse() {
        let index = 11 - vibratePulsesRemaining
        vibratePulsesRemaining -= 1
        let appState = Self.formatAppState(UIApplication.shared.applicationState)
        AudioServicesPlaySystemSound(kSystemSoundID_Vibrate)
        appendLog("[通道2B] 第 \(index)/10 次调用 kSystemSoundID_Vibrate（状态=\(appState)）")
    }

    // MARK: - Channel 3: AlarmKit (iOS 26+)
    func scheduleAlarmKitTest() {
        Task {
            if AlarmManager.shared.authorizationState != .authorized {
                do {
                    let state = try await AlarmManager.shared.requestAuthorization()
                    alarmAuthStatus = Self.formatAlarmStatus(state)
                    guard state == .authorized else {
                        appendLog("[通道3] AlarmKit 未授权（\(alarmAuthStatus)），无法调度")
                        return
                    }
                } catch {
                    appendLog("[通道3] 请求 AlarmKit 授权失败：\(error.localizedDescription)")
                    return
                }
            }

            let alertPresentation: AlarmPresentation.Alert
            if #available(iOS 26.1, *) {
                alertPresentation = AlarmPresentation.Alert(
                    title: "下一站：人民广场，准备下车"
                )
            } else {
                alertPresentation = AlarmPresentation.Alert(
                    title: "下一站：人民广场，准备下车",
                    stopButton: AlarmButton(text: "知道了", textColor: .white, systemImageName: "checkmark.circle.fill")
                )
            }

            let countdownPresentation = AlarmPresentation.Countdown(
                title: "M0.5 AlarmKit 倒计时中"
            )
            let presentation = AlarmPresentation(
                alert: alertPresentation,
                countdown: alarmScheduleKind == .countdownTimer ? countdownPresentation : nil
            )
            let attributes = AlarmAttributes<SubwayAlarmMetadata>(
                presentation: presentation,
                metadata: SubwayAlarmMetadata(stationName: "人民广场"),
                tintColor: .orange
            )

            let delay = TimeInterval(delaySeconds)
            let sound = alarmSoundMode.alertSound
            let config: AlarmManager.AlarmConfiguration<SubwayAlarmMetadata>
            switch alarmScheduleKind {
            case .fixedAlarm:
                let fireDate = Date().addingTimeInterval(delay)
                config = .alarm(
                    schedule: .fixed(fireDate),
                    attributes: attributes,
                    sound: sound
                )
            case .countdownTimer:
                config = .timer(
                    duration: delay,
                    attributes: attributes,
                    sound: sound
                )
            }

            let alarmID = UUID()
            do {
                let alarm = try await AlarmManager.shared.schedule(id: alarmID, configuration: config)
                refreshActiveAlarms()
                appendLog("[通道3] AlarmKit 预约成功（\(alarmScheduleKind.rawValue)，声音=\(alarmSoundMode.rawValue)，\(delaySeconds)s 后触发，id=\(alarm.id.uuidString.prefix(8))）")
            } catch {
                appendLog("[通道3] AlarmKit 预约失败：\(error.localizedDescription)")
            }
        }
    }

    func cancelAllAlarmKitAlarms() {
        do {
            let current = try AlarmManager.shared.alarms
            for alarm in current {
                try? AlarmManager.shared.cancel(id: alarm.id)
            }
            refreshActiveAlarms()
            appendLog("[通道3] 已取消全部 \(current.count) 个 AlarmKit 闹钟")
        } catch {
            appendLog("[通道3] 读取/取消 AlarmKit 闹钟失败：\(error.localizedDescription)")
        }
    }

    func refreshActiveAlarms() {
        let count = (try? AlarmManager.shared.alarms.count) ?? 0
        activeAlarmCount = count
    }

    // MARK: - Channel 4: Rolling Local Notification Dead-man's Switch
    func startDeadmanSwitch() {
        stopDeadmanSwitch(logMessage: false)
        isDeadmanActive = true
        deadmanRefreshCount = 0
        pushDeadmanNotification()

        deadmanRefreshTimer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in
                self?.pushDeadmanNotification()
            }
        }
        appendLog("[通道4] 已开启滚动防杀保险丝（窗口=\(deadmanHorizonSeconds)s，每 15s 续期）。请观察续期 1 次后立刻上滑彻底杀掉 App，等 \(deadmanHorizonSeconds)s 验证系统是否仍弹出兜底提醒")
    }

    func stopDeadmanSwitch(logMessage: Bool = true) {
        deadmanRefreshTimer?.invalidate()
        deadmanRefreshTimer = nil
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: [deadmanNotificationID])
        isDeadmanActive = false
        deadmanNextFireTime = nil
        if logMessage {
            appendLog("[通道4] 已关闭并清除滚动防杀兜底通知")
        }
    }

    private func pushDeadmanNotification() {
        let horizon = TimeInterval(deadmanHorizonSeconds)
        let fireDate = Date().addingTimeInterval(horizon)
        deadmanRefreshCount += 1
        deadmanNextFireTime = fireDate

        let content = UNMutableNotificationContent()
        content.title = "⚠️ 后台追踪可能已中断"
        content.body = "M0.5 通道4 兜底提醒（第 \(deadmanRefreshCount) 次续期）：预计已临近目标站，请立即核对当前站点！"
        content.interruptionLevel = .timeSensitive
        content.sound = .default

        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: horizon, repeats: false)
        let request = UNNotificationRequest(identifier: deadmanNotificationID, content: content, trigger: trigger)
        UNUserNotificationCenter.current().add(request) { [weak self] error in
            Task { @MainActor in
                guard let self else { return }
                if let error {
                    self.appendLog("[通道4] 续期失败：\(error.localizedDescription)")
                } else {
                    self.appendLog("[通道4] 第 \(self.deadmanRefreshCount) 次续期成功，兜底触发已推迟至 \(self.logFormatter.string(from: fireDate))")
                }
            }
        }
    }

    // MARK: - Stop Everything & Logging
    func stopAllTests() {
        voiceDelayTimer?.invalidate()
        vibrateDelayTimer?.invalidate()
        vibratePulseTimer?.invalidate()
        synthesizer.stopSpeaking(at: .immediate)
        stopDeadmanSwitch(logMessage: false)
        stopBackgroundKeepAlive()
        cancelAllAlarmKitAlarms()
        UNUserNotificationCenter.current().removeAllPendingNotificationRequests()
        appendLog("已停止所有测试并清理预约")
    }

    func appendLog(_ message: String) {
        let line = "[\(logFormatter.string(from: Date()))] \(message)"
        logs.insert(line, at: 0)
        if logs.count > 120 {
            logs.removeLast(logs.count - 120)
        }
    }

    // MARK: - Helpers
    private static func formatNotificationStatus(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .authorized: return "已允许"
        case .denied: return "已拒绝"
        case .notDetermined: return "未请求"
        case .provisional: return "临时允许"
        case .ephemeral: return "短暂允许"
        @unknown default: return "未知"
        }
    }

    private static func formatAlarmStatus(_ state: AlarmManager.AuthorizationState) -> String {
        switch state {
        case .authorized: return "已允许"
        case .denied: return "已拒绝"
        case .notDetermined: return "未请求"
        @unknown default: return "未知"
        }
    }

    private static func formatLocationStatus(_ status: CLAuthorizationStatus) -> String {
        switch status {
        case .authorizedAlways: return "始终允许"
        case .authorizedWhenInUse: return "使用期间允许"
        case .denied: return "已拒绝"
        case .restricted: return "受限制"
        case .notDetermined: return "未请求"
        @unknown default: return "未知"
        }
    }

    private static func formatAppState(_ state: UIApplication.State) -> String {
        switch state {
        case .active: return "前台Active"
        case .inactive: return "非活跃Inactive"
        case .background: return "后台Background"
        @unknown default: return "未知"
        }
    }
}

// MARK: - Delegates
extension AlertTestManager: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        let status = manager.authorizationStatus
        Task { @MainActor in
            self.locationStatus = Self.formatLocationStatus(status)
            self.appendLog("定位权限状态变更：\(self.locationStatus)")
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        Task { @MainActor in
            self.appendLog("定位回调错误：\(error.localizedDescription)")
        }
    }
}

extension AlertTestManager: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in
            do {
                try AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
                self.appendLog("[通道1] 播报结束，已释放音频会话并恢复背景媒体音量")
            } catch {
                self.appendLog("[通道1] 释放音频会话失败：\(error.localizedDescription)")
            }
        }
    }
}

extension AlertTestManager: UNUserNotificationCenterDelegate {
    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        completionHandler([.banner, .list, .sound])
    }
}
