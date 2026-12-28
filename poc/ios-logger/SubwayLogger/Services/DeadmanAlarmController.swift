import ActivityKit
import AlarmKit
import Foundation
import SwiftUI
import UserNotifications

struct LoggerDeadmanMetadata: AlarmMetadata {
    var tripId: String = ""
    var refreshIndex: Int = 0
}

enum DeadmanMode: String, CaseIterable, Identifiable {
    case alarmKitRolling = "alarmkit_rolling"
    case localNotifRolling = "local_notif_rolling"
    case off = "off"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .alarmKitRolling: return "AlarmKit 滚动预约（静音CAF，防杀主力）"
        case .localNotifRolling: return "本地通知滚动预约（兼容辅助）"
        case .off: return "关闭"
        }
    }
}

/// Verified M0.5 rolling dead-man's switch using AlarmKit + silent_vibrate_only.caf
/// (survives Focus Mode + Jetsam/user force-kill).
@MainActor
final class DeadmanAlarmController {
    private var timer: Timer?
    private var currentAlarmID: UUID?
    private var refreshCount: Int = 0
    private let localNotifID = "subway.logger.deadman.switch"

    private(set) var lastFireDate: Date?
    private(set) var lastStatus: String = "未启动"
    private(set) var isRunning: Bool = false

    func start(
        mode: DeadmanMode,
        tripId: String,
        horizonSeconds: Int,
        refreshIntervalSeconds: Int,
        onRefresh: @escaping (_ fireDate: Date, _ count: Int, _ ok: Bool, _ message: String?) -> Void
    ) {
        stop()
        guard mode != .off else {
            lastStatus = "已关闭"
            return
        }
        isRunning = true
        refreshCount = 0

        triggerRefresh(mode: mode, tripId: tripId, horizonSeconds: horizonSeconds, onRefresh: onRefresh)

        timer = Timer.scheduledTimer(withTimeInterval: TimeInterval(max(10, refreshIntervalSeconds)), repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.triggerRefresh(mode: mode, tripId: tripId, horizonSeconds: horizonSeconds, onRefresh: onRefresh)
            }
        }
    }

    func stop() {
        timer?.invalidate()
        timer = nil
        isRunning = false
        lastFireDate = nil

        if let id = currentAlarmID {
            try? AlarmManager.shared.cancel(id: id)
            currentAlarmID = nil
        }
        // Clean up any stray alarms created by this app
        if let existing = try? AlarmManager.shared.alarms {
            for alarm in existing {
                try? AlarmManager.shared.cancel(id: alarm.id)
            }
        }
        UNUserNotificationCenter.current().removePendingNotificationRequests(withIdentifiers: [localNotifID])
        lastStatus = "已停止并清理"
    }

    private func triggerRefresh(
        mode: DeadmanMode,
        tripId: String,
        horizonSeconds: Int,
        onRefresh: @escaping (_ fireDate: Date, _ count: Int, _ ok: Bool, _ message: String?) -> Void
    ) {
        refreshCount += 1
        let count = refreshCount
        let fireDate = Date().addingTimeInterval(TimeInterval(max(30, horizonSeconds)))
        lastFireDate = fireDate

        switch mode {
        case .alarmKitRolling:
            Task {
                await scheduleRollingAlarmKit(
                    tripId: tripId,
                    fireDate: fireDate,
                    count: count,
                    onRefresh: onRefresh
                )
            }
        case .localNotifRolling:
            scheduleRollingLocalNotif(
                tripId: tripId,
                horizonSeconds: max(30, horizonSeconds),
                fireDate: fireDate,
                count: count,
                onRefresh: onRefresh
            )
        case .off:
            break
        }
    }

    private func scheduleRollingAlarmKit(
        tripId: String,
        fireDate: Date,
        count: Int,
        onRefresh: @escaping (_ fireDate: Date, _ count: Int, _ ok: Bool, _ message: String?) -> Void
    ) async {
        guard AlarmManager.shared.authorizationState == .authorized else {
            lastStatus = "AlarmKit 未授权，跳过"
            onRefresh(fireDate, count, false, "AlarmKit not authorized")
            return
        }

        let alertPresentation: AlarmPresentation.Alert
        if #available(iOS 26.1, *) {
            alertPresentation = AlarmPresentation.Alert(
                title: "⚠️ 采集进程可能已被系统回收，请核对"
            )
        } else {
            alertPresentation = AlarmPresentation.Alert(
                title: "⚠️ 采集进程可能已被系统回收，请核对",
                stopButton: AlarmButton(text: "知道了", textColor: .white, systemImageName: "checkmark.circle.fill")
            )
        }

        let presentation = AlarmPresentation(alert: alertPresentation, countdown: nil)
        let attributes = AlarmAttributes<LoggerDeadmanMetadata>(
            presentation: presentation,
            metadata: LoggerDeadmanMetadata(tripId: tripId, refreshIndex: count),
            tintColor: .orange
        )
        let config: AlarmManager.AlarmConfiguration<LoggerDeadmanMetadata> = .alarm(
            schedule: .fixed(fireDate),
            attributes: attributes,
            sound: .named("silent_vibrate_only.caf")
        )

        let newID = UUID()
        let previousID = currentAlarmID

        do {
            _ = try await AlarmManager.shared.schedule(id: newID, configuration: config)
            currentAlarmID = newID
            if let previousID {
                try? AlarmManager.shared.cancel(id: previousID)
            }
            lastStatus = "AlarmKit 续期 #\(count) 成功"
            onRefresh(fireDate, count, true, nil)
        } catch {
            lastStatus = "AlarmKit 续期失败：\(error.localizedDescription)"
            onRefresh(fireDate, count, false, error.localizedDescription)
        }
    }

    private func scheduleRollingLocalNotif(
        tripId: String,
        horizonSeconds: Int,
        fireDate: Date,
        count: Int,
        onRefresh: @escaping (_ fireDate: Date, _ count: Int, _ ok: Bool, _ message: String?) -> Void
    ) {
        let content = UNMutableNotificationContent()
        content.title = "⚠️ 后台采集可能已中断"
        content.body = "Trip \(tripId) 第 \(count) 次滚动防杀兜底触发，请核对后台状态。"
        content.interruptionLevel = .timeSensitive
        content.sound = .default

        let trigger = UNTimeIntervalNotificationTrigger(timeInterval: TimeInterval(horizonSeconds), repeats: false)
        let req = UNNotificationRequest(identifier: localNotifID, content: content, trigger: trigger)
        UNUserNotificationCenter.current().add(req) { [weak self] error in
            Task { @MainActor [weak self] in
                if let error {
                    self?.lastStatus = "本地通知续期失败：\(error.localizedDescription)"
                    onRefresh(fireDate, count, false, error.localizedDescription)
                } else {
                    self?.lastStatus = "本地通知续期 #\(count) 成功"
                    onRefresh(fireDate, count, true, nil)
                }
            }
        }
    }
}
