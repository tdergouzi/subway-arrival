import AppIntents
import Foundation

/// Bind this intent to iPhone 15 Pro Max's physical Action Button (Settings -> Action Button -> Shortcut)
/// to blind-tag station_stop <-> station_depart while locked inside a pants pocket (zero dialog, zero screen tap).
struct ToggleStationPhaseIntent: AppIntent {
    static var title: LocalizedStringResource = "地铁停稳/发车切换"
    static var description = IntentDescription("锁屏静默盲按操作按钮交替记录 station_stop（1下短震）与 station_depart（2下短震），无弹窗直接写入日志。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult {
        _ = SensorLoggerManager.shared.toggleStationPhaseFromIntent()
        return .result()
    }
}

struct ToggleTunnelStopIntent: AppIntent {
    static var title: LocalizedStringResource = "地铁隧道临停切换"
    static var description = IntentDescription("静默交替记录 tunnel_stop_start（隧道临停开始）与 tunnel_stop_end（恢复行驶），无弹窗。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult {
        _ = SensorLoggerManager.shared.toggleTunnelStopFromIntent()
        return .result()
    }
}

struct RecordAmapAlertIntent: AppIntent {
    static var title: LocalizedStringResource = "记录高德到站提醒"
    static var description = IntentDescription("在当前采集日志中静默写入一条 amap_alert 竞品对照时间戳，无弹窗。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult {
        _ = SensorLoggerManager.shared.recordInlineGT(.amapAlert, source: "action_button")
        return .result()
    }
}

struct UndoLastGTIntent: AppIntent {
    static var title: LocalizedStringResource = "撤回上一条地铁打标"
    static var description = IntentDescription("静默撤回当前采集日志中最近一条有效真值标记，无弹窗。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult {
        _ = SensorLoggerManager.shared.undoInlineGT(source: "action_button")
        return .result()
    }
}

struct SubwayLoggerShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: ToggleStationPhaseIntent(),
            phrases: [
                "用\(.applicationName)标记停稳或发车",
                "在\(.applicationName)切换停稳发车"
            ],
            shortTitle: "地铁停稳/发车切换",
            systemImageName: "tram.fill"
        )
        AppShortcut(
            intent: ToggleTunnelStopIntent(),
            phrases: [
                "用\(.applicationName)标记隧道临停"
            ],
            shortTitle: "隧道临停切换",
            systemImageName: "exclamationmark.octagon.fill"
        )
        AppShortcut(
            intent: RecordAmapAlertIntent(),
            phrases: [
                "用\(.applicationName)记录高德提醒"
            ],
            shortTitle: "记录高德提醒",
            systemImageName: "bell.badge.fill"
        )
    }
}
