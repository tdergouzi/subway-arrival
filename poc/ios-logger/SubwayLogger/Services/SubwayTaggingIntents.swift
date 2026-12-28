import AppIntents
import Foundation

/// Bind this intent to iPhone 15 Pro Max's physical Action Button (Settings -> Action Button -> Shortcut)
/// to blind-tag station_stop <-> station_depart while locked inside a pants pocket (zero IMU contamination).
struct ToggleStationPhaseIntent: AppIntent {
    static var title: LocalizedStringResource = "地铁停稳/发车切换"
    static var description = IntentDescription("锁屏盲按操作按钮交替记录 station_stop（进站停稳）与 station_depart（发车启动），直接写入当前采集日志。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let msg = SensorLoggerManager.shared.toggleStationPhaseFromIntent()
        return .result(dialog: IntentDialog(stringLiteral: msg))
    }
}

struct ToggleTunnelStopIntent: AppIntent {
    static var title: LocalizedStringResource = "地铁隧道临停切换"
    static var description = IntentDescription("交替记录 tunnel_stop_start（隧道临停开始）与 tunnel_stop_end（恢复行驶）。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let msg = SensorLoggerManager.shared.toggleTunnelStopFromIntent()
        return .result(dialog: IntentDialog(stringLiteral: msg))
    }
}

struct RecordAmapAlertIntent: AppIntent {
    static var title: LocalizedStringResource = "记录高德到站提醒"
    static var description = IntentDescription("在当前采集日志中写入一条 amap_alert 竞品对照时间戳。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let msg = SensorLoggerManager.shared.recordInlineGT(.amapAlert, source: "action_button")
        return .result(dialog: IntentDialog(stringLiteral: msg))
    }
}

struct UndoLastGTIntent: AppIntent {
    static var title: LocalizedStringResource = "撤回上一条地铁打标"
    static var description = IntentDescription("撤回当前采集日志中最近一条有效真值标记。")
    static var openAppWhenRun: Bool = false
    static var authenticationPolicy: IntentAuthenticationPolicy = .alwaysAllowed

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let msg = SensorLoggerManager.shared.undoInlineGT(source: "action_button")
        return .result(dialog: IntentDialog(stringLiteral: msg))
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
