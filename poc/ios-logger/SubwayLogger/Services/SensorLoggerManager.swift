import AlarmKit
import AudioToolbox
import CoreLocation
import CoreMotion
import Foundation
import Network
import os
import SwiftUI
import UIKit
import UserNotifications

@MainActor
final class SensorLoggerManager: NSObject, ObservableObject {
    static let shared = SensorLoggerManager()

    // MARK: - Persistent Keys
    private enum PrefKey {
        static let line = "subwaylogger.pref.line"
        static let origin = "subwaylogger.pref.origin"
        static let destination = "subwaylogger.pref.destination"
        static let posture = "subwaylogger.pref.posture"
        static let period = "subwaylogger.pref.period"
        static let trainType = "subwaylogger.pref.trainType"
        static let accuracyStartTier = "subwaylogger.pref.accuracyStartTier"
        static let keepScreenAwake = "subwaylogger.pref.keepScreenAwake"
    }
    private var isRestoringPrefs = false

    // MARK: - Trip Configuration
    @Published var mode: CollectionMode = .modeA {
        didSet {
            if mode == .modeA {
                imuTargetHz = .hz100
                if accuracyPolicy != .rotate3St {
                    accuracyPolicy = .rotate3St
                }
            } else if mode == .modeBDark {
                if accuracyPolicy == .rotate3St {
                    accuracyPolicy = .tenM
                }
            } else if mode == .modeBVideo {
                if accuracyPolicy == .rotate3St {
                    accuracyPolicy = .tenM
                }
                if deadmanMode == .off {
                    deadmanMode = .alarmKitRolling
                }
            }
        }
    }
    @Published var dataset: DatasetSplit = .dev
    @Published var line: MetroLinePreset = .l1 {
        didSet {
            guard !isRestoringPrefs else { return }
            let def = line.defaultOriginDestination
            originStation = def.origin
            destinationStation = def.destination
            syncRouteFromEndpoints()
            UserDefaults.standard.set(line.rawValue, forKey: PrefKey.line)
        }
    }
    @Published var originStation: String = "彭浦新村" {
        didSet {
            syncRouteFromEndpoints()
            if !isRestoringPrefs {
                UserDefaults.standard.set(originStation, forKey: PrefKey.origin)
            }
        }
    }
    @Published var destinationStation: String = "上海火车站" {
        didSet {
            syncRouteFromEndpoints()
            if !isRestoringPrefs {
                UserDefaults.standard.set(destinationStation, forKey: PrefKey.destination)
            }
        }
    }
    var direction: String { "\(originStation)→\(destinationStation)" }
    @Published var period: TrafficPeriod = .peak {
        didSet {
            if !isRestoringPrefs {
                UserDefaults.standard.set(period.rawValue, forKey: PrefKey.period)
            }
        }
    }
    @Published var posture: DevicePosture = .hand {
        didSet {
            if !isRestoringPrefs {
                UserDefaults.standard.set(posture.rawValue, forKey: PrefKey.posture)
            }
            if isRecording {
                logSysEvent(event: "metaUpdated", value: "posture=\(posture.rawValue)")
            }
        }
    }
    @Published var trainType: TrainType = .new {
        didSet {
            if !isRestoringPrefs {
                UserDefaults.standard.set(trainType.rawValue, forKey: PrefKey.trainType)
            }
            if isRecording {
                logSysEvent(event: "metaUpdated", value: "trainType=\(trainType.rawValue)")
            }
        }
    }
    @Published var imuTargetHz: IMUSampleRate = .hz100
    @Published var accuracyPolicy: AccuracyPolicy = .rotate3St
    @Published var accuracyStartTier: AccuracyTier = .best {
        didSet {
            if !isRestoringPrefs {
                UserDefaults.standard.set(accuracyStartTier.rawValue, forKey: PrefKey.accuracyStartTier)
            }
        }
    }
    @Published var keepScreenAwakeDuringRecording: Bool = false {
        didSet {
            if !isRestoringPrefs {
                UserDefaults.standard.set(keepScreenAwakeDuringRecording, forKey: PrefKey.keepScreenAwake)
            }
            updateIdleTimerPolicy()
        }
    }
    @Published var rotationIntervalSeconds: Int = 360 // fallback timer (~3 stations)
    @Published var deadmanMode: DeadmanMode = .alarmKitRolling
    @Published var deadmanHorizonSeconds: Int = 90
    @Published var deadmanRefreshIntervalSeconds: Int = 25
    @Published var carrier: String = "ChinaUnicom"
    @Published var ntpSyncNote: String = "auto_network"
    @Published var notes: String = ""

    // MARK: - Permission & Live Telemetry
    @Published var locationAuthText: String = "未检查"
    @Published var motionAuthText: String = "未检查"
    @Published var alarmAuthText: String = "未检查"
    @Published var notifAuthText: String = "未检查"

    @Published var isRecording: Bool = false
    @Published var currentTripId: String = ""
    @Published var currentFileURL: URL?
    @Published var elapsedSeconds: Int = 0
    @Published var activeAccuracyTier: AccuracyTier = .best
    @Published var rotationCycleIndex: Int = 0

    @Published var lastImuHz: Int = 0
    @Published var totalImuCount: Int = 0
    @Published var totalBaroCount: Int = 0
    @Published var totalLocCount: Int = 0
    @Published var totalMotionCount: Int = 0
    @Published var heartbeatSeq: Int64 = 0
    @Published var maxHeartbeatGapMs: Int64 = 0
    @Published var writtenBytes: Int64 = 0
    @Published var lastLocSummary: String = "等待定位回调..."
    @Published var lastBaroSummary: String = "—"
    @Published var deadmanStatus: String = "未启动"
    @Published var lastSavedURL: URL?
    @Published var statusMessage: String = "就绪（WGS-84 / 模式 A 锁定 100 Hz）"

    // MARK: - Single-Device Inline GT State (Same JSONL, Zero Clock Skew)
    @Published var gtStationList: [String] = MetroLinePreset.l1.routeStations(from: "彭浦新村", to: "上海火车站")
    @Published var gtStationIndex: Int = 1
    @Published var gtStationName: String = "彭浦新村"
    @Published var gtNextPhaseIsStop: Bool = true
    @Published var gtTunnelStopped: Bool = false
    @Published var gtHistory: [GTEventRecord] = []
    @Published var gtUndoneIds: Set<Int64> = []
    @Published var lastGtFeedback: String = "尚未打标（页内一键点击，状态实时回显）"
    @Published var lastGtEventType: GTEventType? = nil
    @Published var lastGtStationName: String = ""
    @Published var lastGtTimeString: String = ""
    @Published var lastGtElapsedSeconds: Int? = nil
    private var nextInlineGtId: Int64 = 1
    private var lastGtMonoNs: Int64? = nil
    private var lastToggleMonoNs: Int64 = 0
    private var departsSinceTierSwitch: Int = 0
    private static let gtClockFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    var nextStationNamePreview: String? {
        let nextIdx = gtStationIndex // 1-based gtStationIndex -> 0-based next index
        if nextIdx >= 0 && nextIdx < gtStationList.count {
            return gtStationList[nextIdx]
        }
        return nil
    }

    // MARK: - Private Services & Queues
    private let writer = JSONLFileWriter()
    private let deadmanController = DeadmanAlarmController()
    private let locationManager = CLLocationManager()
    private var backgroundSession: CLBackgroundActivitySession?

    private let motionManager = CMMotionManager()
    private let altimeter = CMAltimeter()
    private let activityManager = CMMotionActivityManager()
    private let pedometer = CMPedometer()
    private let pathMonitor = NWPathMonitor()

    private let imuQueue: OperationQueue = {
        let q = OperationQueue()
        q.name = "com.subwaylogger.imu"
        q.maxConcurrentOperationCount = 1
        q.qualityOfService = .userInteractive
        return q
    }()
    private let auxSensorQueue: OperationQueue = {
        let q = OperationQueue()
        q.name = "com.subwaylogger.aux"
        q.maxConcurrentOperationCount = 1
        q.qualityOfService = .utility
        return q
    }()
    private let heartbeatQueue = DispatchQueue(label: "com.subwaylogger.heartbeat", qos: .utility)
    private let networkQueue = DispatchQueue(label: "com.subwaylogger.network", qos: .utility)

    private var heartbeatTimer: DispatchSourceTimer?
    private var rotationTimer: DispatchSourceTimer?
    private var startMonoNs: Int64 = 0
    private var lastHbMonoNs: Int64 = 0

    // Thread-safe shared state accessed from 100 Hz background queues
    private struct AtomicState {
        var imuWindowCount: Int = 0
        var imuTotalCount: Int = 0
        var baroTotalCount: Int = 0
        var motionTotalCount: Int = 0
        var lastStepTotal: Int = 0
        var lastActivityType: String = "unknown"
        var lastActivityConfidence: String = "n/a"
        var screenLocked: Bool = false
        var activeTier: AccuracyTier = .best
        var appStateString: String = "active"
        var batteryPct: Double = -1.0
        var isCharging: Bool = false
    }
    private let stateLock = OSAllocatedUnfairLock(initialState: AtomicState())

    private static let gravitySI: Double = 9.80665

    override init() {
        super.init()
        restorePreferences()
        UIDevice.current.isBatteryMonitoringEnabled = true
        syncBatterySnapshot()

        locationManager.delegate = self
        locationManager.activityType = .otherNavigation
        locationManager.pausesLocationUpdatesAutomatically = false
        locationManager.showsBackgroundLocationIndicator = true
        locationManager.distanceFilter = kCLDistanceFilterNone

        setupSystemObservers()
        startNetworkMonitor()
        refreshPermissions()
    }

    private func restorePreferences() {
        isRestoringPrefs = true
        defer { isRestoringPrefs = false }
        let ud = UserDefaults.standard
        if let rawLine = ud.string(forKey: PrefKey.line), let savedLine = MetroLinePreset(rawValue: rawLine) {
            line = savedLine
        }
        let def = line.defaultOriginDestination
        let savedOrigin = ud.string(forKey: PrefKey.origin)
        let savedDest = ud.string(forKey: PrefKey.destination)
        if let o = savedOrigin, line.sampleStations.contains(o) {
            originStation = o
        } else {
            originStation = def.origin
        }
        if let d = savedDest, line.sampleStations.contains(d) {
            destinationStation = d
        } else {
            destinationStation = def.destination
        }
        if let rawPosture = ud.string(forKey: PrefKey.posture), let savedPosture = DevicePosture(rawValue: rawPosture) {
            posture = savedPosture
        }
        if let rawPeriod = ud.string(forKey: PrefKey.period), let savedPeriod = TrafficPeriod(rawValue: rawPeriod) {
            period = savedPeriod
        }
        if let rawTrain = ud.string(forKey: PrefKey.trainType), let savedTrain = TrainType(rawValue: rawTrain) {
            trainType = savedTrain
        }
        if let rawTier = ud.string(forKey: PrefKey.accuracyStartTier), let savedTier = AccuracyTier(rawValue: rawTier) {
            accuracyStartTier = savedTier
        }
        keepScreenAwakeDuringRecording = ud.bool(forKey: PrefKey.keepScreenAwake)
        syncRouteFromEndpoints()
    }

    private func updateIdleTimerPolicy() {
        UIApplication.shared.isIdleTimerDisabled = isRecording && keepScreenAwakeDuringRecording
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
        pathMonitor.cancel()
    }

    // MARK: - Permissions
    func refreshPermissions() {
        locationAuthText = Self.formatLocationAuth(locationManager.authorizationStatus)
        motionAuthText = Self.formatMotionAuth(CMMotionActivityManager.authorizationStatus())
        alarmAuthText = Self.formatAlarmAuth(AlarmManager.shared.authorizationState)
        Task {
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            self.notifAuthText = Self.formatNotifAuth(settings.authorizationStatus)
        }
    }

    func requestAllPermissions() {
        locationManager.requestWhenInUseAuthorization()

        // Trigger Motion & Fitness permission prompt via a short pedometer query
        if CMPedometer.isStepCountingAvailable() {
            let now = Date()
            pedometer.queryPedometerData(from: now.addingTimeInterval(-60), to: now) { [weak self] _, _ in
                Task { @MainActor [weak self] in
                    self?.refreshPermissions()
                }
            }
        }

        Task {
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
            _ = try? await AlarmManager.shared.requestAuthorization()
            refreshPermissions()
        }
    }

    // MARK: - Start / Stop Recording
    func startRecording() {
        guard !isRecording else { return }

        // Enforce Mode A 100 Hz constraint
        if mode == .modeA {
            imuTargetHz = .hz100
        }

        syncBatterySnapshot()
        let nowDate = Date()
        let ts = ClockUtil.fileTimestamp(nowDate)
        let tripId = "trip_\(ts)_ios_\(line.rawValue)_\(mode.rawValue)_\(posture.rawValue)"
        let url = LogStorage.logsDirectory.appendingPathComponent("\(tripId).jsonl")

        do {
            try writer.open(url: url)
        } catch {
            statusMessage = "无法创建日志文件：\(error.localizedDescription)"
            return
        }

        let initialTier = accuracyPolicy.lockedTier ?? accuracyStartTier
        activeAccuracyTier = initialTier
        rotationCycleIndex = 0
        startMonoNs = ClockUtil.monotonicNs()
        lastHbMonoNs = startMonoNs
        heartbeatSeq = 0
        maxHeartbeatGapMs = 0
        elapsedSeconds = 0
        lastImuHz = 0
        totalImuCount = 0
        totalBaroCount = 0
        totalLocCount = 0
        totalMotionCount = 0
        writtenBytes = 0
        currentTripId = tripId
        currentFileURL = url
        nextInlineGtId = 1
        gtHistory = []
        gtUndoneIds = []
        gtNextPhaseIsStop = true
        gtTunnelStopped = false
        lastGtEventType = nil
        lastGtStationName = ""
        lastGtTimeString = ""
        lastGtElapsedSeconds = nil
        lastGtMonoNs = nil
        lastToggleMonoNs = 0
        departsSinceTierSwitch = 0
        syncRouteFromEndpoints()
        lastGtFeedback = "已就绪：若已在车上，可直接点「发车/关门」（\(gtStationName)）"

        let initialAppState = Self.formatAppState(UIApplication.shared.applicationState)
        stateLock.withLock { st in
            st.imuWindowCount = 0
            st.imuTotalCount = 0
            st.baroTotalCount = 0
            st.motionTotalCount = 0
            st.lastStepTotal = 0
            st.lastActivityType = "unknown"
            st.lastActivityConfidence = "n/a"
            st.activeTier = initialTier
            st.appStateString = initialAppState
        }

        let hasBaro = CMAltimeter.isRelativeAltitudeAvailable()
        let snap = stateLock.withLock { $0 }
        let startMeta = MetaEvent(
            monotonic_ns: startMonoNs,
            epoch_ms: ClockUtil.epochMs(nowDate),
            phase: "start",
            tripId: tripId,
            role: mode == .modeA ? "collector_and_tagger" : "collector",
            mode: mode.rawValue,
            dataset: dataset.rawValue,
            deviceModel: ClockUtil.deviceModelIdentifier(),
            osVersion: "iOS \(UIDevice.current.systemVersion)",
            carrier: carrier.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "Unknown" : carrier,
            posture: posture.rawValue,
            line: line.rawValue,
            direction: direction,
            period: period.rawValue,
            trainType: trainType.rawValue,
            hasBarometer: hasBaro,
            imuTargetHz: imuTargetHz.rawValue,
            accuracyPolicy: accuracyPolicy.rawValue,
            accuracyStartTier: initialTier.rawValue,
            deadmanMode: deadmanMode.rawValue,
            batteryPct: snap.batteryPct,
            battery_uAh: nil,
            isCharging: snap.isCharging,
            ntpSyncNote: ntpSyncNote,
            notes: notes,
            duration_s: nil,
            actualImuHz: nil,
            eventCounts: nil
        )
        writer.append(startMeta, eventType: "meta")

        // 1. CoreLocation keep-alive + raw stream
        locationManager.desiredAccuracy = initialTier.clAccuracy
        locationManager.allowsBackgroundLocationUpdates = true
        locationManager.pausesLocationUpdatesAutomatically = false
        locationManager.activityType = .otherNavigation
        locationManager.showsBackgroundLocationIndicator = true
        locationManager.startUpdatingLocation()
        backgroundSession = CLBackgroundActivitySession()

        // 2. 100 Hz (or Mode B target) CoreMotion IMU
        startIMU(targetHz: imuTargetHz.rawValue)

        // 3. Barometer (CMAltimeter)
        if hasBaro {
            startBarometer()
        }

        // 4. Activity & Pedometer
        startActivityAndPedometer(from: nowDate)

        // 5. 1 Hz Heartbeat
        startHeartbeatTimer()

        // 6. Mode A 3-station accuracy rotation timer (if policy == rotate_3st)
        if accuracyPolicy == .rotate3St {
            startAccuracyRotationTimer()
        }

        // 7. Rolling AlarmKit dead-man's switch
        deadmanController.start(
            mode: deadmanMode,
            tripId: tripId,
            horizonSeconds: deadmanHorizonSeconds,
            refreshIntervalSeconds: deadmanRefreshIntervalSeconds
        ) { [weak self] fireDate, count, ok, message in
            guard let self else { return }
            self.deadmanStatus = self.deadmanController.lastStatus
            let evt = SysEvent(
                monotonic_ns: ClockUtil.monotonicNs(),
                epoch_ms: ClockUtil.epochMs(),
                event: "deadmanRefreshed",
                value: nil,
                code: nil,
                message: message,
                from: nil,
                to: nil,
                reason: nil,
                cycleIndex: nil,
                mode: self.deadmanMode.rawValue,
                fireEpoch_ms: ClockUtil.epochMs(fireDate),
                refreshCount: count,
                ok: ok,
                gap_ms: nil,
                source: nil,
                batteryPct: nil,
                isCharging: nil
            )
            self.writer.append(evt, eventType: "sys")
        }

        // Log initial thermal / lowPower state
        logSysEvent(event: "lowPowerMode", boolValue: ProcessInfo.processInfo.isLowPowerModeEnabled)
        logSysEvent(event: "thermalState", value: Self.formatThermal(ProcessInfo.processInfo.thermalState))

        isRecording = true
        updateIdleTimerPolicy()
        statusMessage = "采集中：\(tripId)"
    }

    func stopRecording() {
        guard isRecording else { return }

        heartbeatTimer?.cancel()
        heartbeatTimer = nil
        rotationTimer?.cancel()
        rotationTimer = nil

        motionManager.stopDeviceMotionUpdates()
        altimeter.stopRelativeAltitudeUpdates()
        activityManager.stopActivityUpdates()
        pedometer.stopUpdates()

        locationManager.stopUpdatingLocation()
        backgroundSession?.invalidate()
        backgroundSession = nil

        deadmanController.stop()
        deadmanStatus = deadmanController.lastStatus

        syncBatterySnapshot()
        let endMono = ClockUtil.monotonicNs()
        let endEpoch = ClockUtil.epochMs()
        let durationSec = max(0.001, Double(endMono - startMonoNs) / 1_000_000_000.0)
        let snap = stateLock.withLock { $0 }
        let actualHz = Double(snap.imuTotalCount) / durationSec
        let hasBaro = CMAltimeter.isRelativeAltitudeAvailable()

        let closed = writer.close { counts in
            MetaEvent(
                monotonic_ns: endMono,
                epoch_ms: endEpoch,
                phase: "end",
                tripId: self.currentTripId,
                role: (self.mode == .modeA || !self.gtHistory.isEmpty) ? "collector_and_tagger" : "collector",
                mode: self.mode.rawValue,
                dataset: self.dataset.rawValue,
                deviceModel: ClockUtil.deviceModelIdentifier(),
                osVersion: "iOS \(UIDevice.current.systemVersion)",
                carrier: self.carrier.isEmpty ? "Unknown" : self.carrier,
                posture: self.posture.rawValue,
                line: self.line.rawValue,
                direction: self.direction,
                period: self.period.rawValue,
                trainType: self.trainType.rawValue,
                hasBarometer: hasBaro,
                imuTargetHz: self.imuTargetHz.rawValue,
                accuracyPolicy: self.accuracyPolicy.rawValue,
                accuracyStartTier: (self.accuracyPolicy.lockedTier ?? self.accuracyStartTier).rawValue,
                deadmanMode: self.deadmanMode.rawValue,
                batteryPct: snap.batteryPct,
                battery_uAh: nil,
                isCharging: snap.isCharging,
                ntpSyncNote: self.ntpSyncNote,
                notes: self.notes,
                duration_s: (durationSec * 100.0).rounded() / 100.0,
                actualImuHz: (actualHz * 100.0).rounded() / 100.0,
                eventCounts: counts
            )
        }

        isRecording = false
        updateIdleTimerPolicy()
        lastSavedURL = closed.url
        writtenBytes = closed.bytes

        // Auto-advance Mode A starting accuracy tier for fair 3-tier coverage across trips
        var tierNote = ""
        if mode == .modeA && accuracyPolicy == .rotate3St && durationSec >= 60.0 {
            accuracyStartTier = accuracyStartTier.nextTier
            tierNote = " · 下次起始档位已自动顺移为 \(accuracyStartTier.displayName)"
        }
        statusMessage = String(format: "已落盘：%.1f Hz，共 %.1f KB%@", actualHz, Double(closed.bytes) / 1024.0, tierNote)
    }

    /// Manual 3-station accuracy tier advance (also invoked automatically by timer in rotate_3st mode).
    func advanceAccuracyTier(reason: String = "manual_3st_step") {
        guard isRecording else { return }
        let fromTier = activeAccuracyTier
        let toTier = fromTier.nextTier
        rotationCycleIndex += 1
        departsSinceTierSwitch = 0
        activeAccuracyTier = toTier
        stateLock.withLock { $0.activeTier = toTier }
        locationManager.desiredAccuracy = toTier.clAccuracy

        let evt = SysEvent(
            monotonic_ns: ClockUtil.monotonicNs(),
            epoch_ms: ClockUtil.epochMs(),
            event: "accuracySwitched",
            value: nil,
            code: nil,
            message: nil,
            from: fromTier.rawValue,
            to: toTier.rawValue,
            reason: reason,
            cycleIndex: rotationCycleIndex,
            mode: nil,
            fireEpoch_ms: nil,
            refreshCount: nil,
            ok: nil,
            gap_ms: nil,
            source: nil,
            batteryPct: nil,
            isCharging: nil
        )
        writer.append(evt, eventType: "sys")
    }

    // MARK: - Single-Device Inline GT Tagging & Action Button Intents
    func syncRouteFromEndpoints() {
        gtStationList = line.routeStations(from: originStation, to: destinationStation)
        gtStationIndex = 1
        syncInlineStationName()
    }

    func swapOriginAndDestination() {
        guard !isRecording else { return }
        let oldOrigin = originStation
        originStation = destinationStation
        destinationStation = oldOrigin
    }

    func stepInlineStation(delta: Int) {
        gtStationIndex = max(1, gtStationIndex + delta)
        syncInlineStationName()
    }

    private func syncInlineStationName() {
        let idx = gtStationIndex - 1
        if idx >= 0 && idx < gtStationList.count {
            gtStationName = gtStationList[idx]
        } else {
            gtStationName = "第\(gtStationIndex)站"
        }
    }

    @discardableResult
    func toggleStationPhaseFromIntent() -> String {
        guard isRecording else {
            AudioServicesPlaySystemSound(1521) // Triple error buzz if not recording
            return "未在采集中，请先在地铁采集器点击开始采集。"
        }
        return toggleStationPhase(source: "action_button")
    }

    @discardableResult
    func toggleStationPhaseInApp() -> String {
        toggleStationPhase(source: "in_app")
    }

    @discardableResult
    private func toggleStationPhase(source: String) -> String {
        let nowMono = ClockUtil.monotonicNs()
        // 1.2s accidental double-tap debounce on toggle button
        if lastToggleMonoNs > 0 && (nowMono - lastToggleMonoNs) < 1_200_000_000 {
            AudioServicesPlaySystemSound(1521)
            lastGtFeedback = "忽略 1.2s 内误连击（如需强制修改请用下方独立按钮）"
            return lastGtFeedback
        }
        lastToggleMonoNs = nowMono
        let nextEvent: GTEventType = gtNextPhaseIsStop ? .stationStop : .stationDepart
        return recordInlineGT(nextEvent, source: source)
    }

    @discardableResult
    func toggleTunnelStopFromIntent() -> String {
        guard isRecording else {
            AudioServicesPlaySystemSound(1521)
            return "未在采集中，请先开始采集。"
        }
        let nextEvent: GTEventType = gtTunnelStopped ? .tunnelStopEnd : .tunnelStopStart
        return recordInlineGT(nextEvent, source: "action_button")
    }

    @discardableResult
    func recordInlineGT(_ event: GTEventType, source: String = "in_app", note: String = "") -> String {
        guard isRecording else {
            return "未在采集中，跳过打标。"
        }
        if event == .undo {
            return undoInlineGT(source: source)
        }

        let mono = ClockUtil.monotonicNs()
        let epoch = ClockUtil.epochMs()
        let eid = nextInlineGtId
        nextInlineGtId += 1

        let station = gtStationName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "第\(gtStationIndex)站"
            : gtStationName
        let stIdx = gtStationIndex

        let rec = GTEventRecord(
            monotonic_ns: mono,
            epoch_ms: epoch,
            eventId: eid,
            gtEvent: event.rawValue,
            stationIndex: stIdx,
            stationName: station,
            line: line.rawValue,
            undoTargetId: nil,
            source: source,
            note: note
        )
        writer.append(rec, eventType: "gt")
        writer.flushNow()
        gtHistory.insert(rec, at: 0)

        // Haptic feedback + phase advancement
        if source == "in_app" {
            let gen = UIImpactFeedbackGenerator(style: event == .stationDepart ? .heavy : .medium)
            gen.impactOccurred()
        }
        switch event {
        case .stationStop:
            if source != "in_app" { AudioServicesPlaySystemSound(1520) }
            gtNextPhaseIsStop = false
        case .stationDepart:
            if source != "in_app" {
                AudioServicesPlaySystemSound(1520)
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) {
                    AudioServicesPlaySystemSound(1520)
                }
            }
            gtNextPhaseIsStop = true
            stepInlineStation(delta: 1)
            // In Mode A rotate_3st: rotate cleanly right after every 3rd station departure
            // (avoids switching tier mid-dwell; 360s timer stays as fallback when no GT is tapped)
            if accuracyPolicy == .rotate3St {
                departsSinceTierSwitch += 1
                if departsSinceTierSwitch >= 3 {
                    departsSinceTierSwitch = 0
                    advanceAccuracyTier(reason: "gt_3st_depart")
                    startAccuracyRotationTimer()
                }
            }
        case .tunnelStopStart:
            AudioServicesPlaySystemSound(1521)
            gtTunnelStopped = true
        case .tunnelStopEnd:
            if source != "in_app" { AudioServicesPlaySystemSound(1520) }
            gtTunnelStopped = false
        default:
            if source != "in_app" { AudioServicesPlaySystemSound(1519) }
        }

        let timeStr = Self.gtClockFormatter.string(from: Date())
        lastGtEventType = event
        lastGtStationName = station
        lastGtTimeString = timeStr
        lastGtMonoNs = mono
        lastGtElapsedSeconds = 0

        let msg = "✓ 已记 #\(eid) \(event.shortLabel) · \(station)(#\(stIdx)) · \(timeStr)"
        lastGtFeedback = msg
        return msg
    }

    @discardableResult
    func undoInlineGT(source: String = "in_app") -> String {
        guard isRecording else {
            return "未在采集中。"
        }
        guard let target = gtHistory.first(where: { $0.gtEvent != GTEventType.undo.rawValue && !gtUndoneIds.contains($0.eventId) }) else {
            return "没有可撤回的记录。"
        }

        let mono = ClockUtil.monotonicNs()
        let epoch = ClockUtil.epochMs()
        let eid = nextInlineGtId
        nextInlineGtId += 1

        let undoRec = GTEventRecord(
            monotonic_ns: mono,
            epoch_ms: epoch,
            eventId: eid,
            gtEvent: GTEventType.undo.rawValue,
            stationIndex: target.stationIndex,
            stationName: target.stationName,
            line: line.rawValue,
            undoTargetId: target.eventId,
            source: source,
            note: "undo #\(target.eventId) \(target.gtEvent)"
        )
        gtUndoneIds.insert(target.eventId)
        writer.append(undoRec, eventType: "gt")
        writer.flushNow()
        gtHistory.insert(undoRec, at: 0)
        AudioServicesPlaySystemSound(1521)

        if target.gtEvent == GTEventType.stationDepart.rawValue {
            if gtStationIndex > 1 {
                stepInlineStation(delta: -1)
            }
            gtNextPhaseIsStop = false
            departsSinceTierSwitch = max(0, departsSinceTierSwitch - 1)
        } else if target.gtEvent == GTEventType.stationStop.rawValue {
            gtNextPhaseIsStop = true
        } else if target.gtEvent == GTEventType.tunnelStopStart.rawValue {
            gtTunnelStopped = false
        } else if target.gtEvent == GTEventType.tunnelStopEnd.rawValue {
            gtTunnelStopped = true
        }

        // Sync live status banner back to the latest remaining active GT event
        if let prevActive = gtHistory.first(where: { $0.gtEvent != GTEventType.undo.rawValue && !gtUndoneIds.contains($0.eventId) }),
           let prevType = GTEventType(rawValue: prevActive.gtEvent) {
            lastGtEventType = prevType
            lastGtStationName = prevActive.stationName
            lastGtMonoNs = prevActive.monotonic_ns
            lastGtElapsedSeconds = max(0, Int((mono - prevActive.monotonic_ns) / 1_000_000_000))
            lastGtTimeString = Self.gtClockFormatter.string(from: Date(timeIntervalSince1970: Double(prevActive.epoch_ms) / 1000.0))
        } else {
            lastGtEventType = nil
            lastGtStationName = ""
            lastGtMonoNs = nil
            lastGtElapsedSeconds = nil
            lastGtTimeString = ""
        }

        let msg = "已撤回 #\(target.eventId) \(target.gtEvent)"
        lastGtFeedback = msg
        return msg
    }

    // MARK: - Sensor Pipelines
    private func startIMU(targetHz: Int) {
        guard motionManager.isDeviceMotionAvailable else { return }
        motionManager.deviceMotionUpdateInterval = 1.0 / Double(targetHz)
        let lock = stateLock
        let writerRef = writer
        let g = Self.gravitySI

        motionManager.startDeviceMotionUpdates(using: .xArbitraryZVertical, to: imuQueue) { motion, error in
            guard error == nil, let motion else { return }
            let mono = ClockUtil.monotonicNs()
            let epoch = ClockUtil.epochMs()
            let sensorTsNs = Int64((motion.timestamp * 1_000_000_000.0).rounded())

            let ax = motion.userAcceleration.x * g
            let ay = motion.userAcceleration.y * g
            let az = motion.userAcceleration.z * g
            let gx = motion.gravity.x * g
            let gy = motion.gravity.y * g
            let gz = motion.gravity.z * g
            let rx = motion.rotationRate.x
            let ry = motion.rotationRate.y
            let rz = motion.rotationRate.z

            lock.withLock { st in
                st.imuWindowCount += 1
                st.imuTotalCount += 1
            }

            let line = String(
                format: "{\"type\":\"imu\",\"monotonic_ns\":%lld,\"epoch_ms\":%lld,\"ax\":%.5f,\"ay\":%.5f,\"az\":%.5f,\"gx\":%.5f,\"gy\":%.5f,\"gz\":%.5f,\"rx\":%.5f,\"ry\":%.5f,\"rz\":%.5f,\"sensorTs_ns\":%lld}",
                mono, epoch, ax, ay, az, gx, gy, gz, rx, ry, rz, sensorTsNs
            )
            writerRef.appendRawLine(line, eventType: "imu")
        }
    }

    private func startBarometer() {
        let lock = stateLock
        let writerRef = writer
        altimeter.startRelativeAltitudeUpdates(to: auxSensorQueue) { [weak self] data, error in
            guard error == nil, let data else { return }
            let mono = ClockUtil.monotonicNs()
            let epoch = ClockUtil.epochMs()
            let pressureKPa = data.pressure.doubleValue
            let relAltM = data.relativeAltitude.doubleValue

            let total = lock.withLock { st -> Int in
                st.baroTotalCount += 1
                return st.baroTotalCount
            }
            let evt = BaroEvent(
                monotonic_ns: mono,
                epoch_ms: epoch,
                pressure_kPa: (pressureKPa * 10000.0).rounded() / 10000.0,
                relAlt_m: (relAltM * 1000.0).rounded() / 1000.0
            )
            writerRef.append(evt, eventType: "baro")
            Task { @MainActor [weak self] in
                self?.totalBaroCount = total
                self?.lastBaroSummary = String(format: "%.3f kPa (Δ%.2fm)", pressureKPa, relAltM)
            }
        }
    }

    private func startActivityAndPedometer(from startDate: Date) {
        let lock = stateLock
        let writerRef = writer

        if CMMotionActivityManager.isActivityAvailable() {
            activityManager.startActivityUpdates(to: auxSensorQueue) { [weak self] activity in
                guard let activity else { return }
                let actType = Self.formatActivity(activity)
                let conf = Self.formatActivityConfidence(activity.confidence)
                let (stepTotal, motionTotal) = lock.withLock { st -> (Int, Int) in
                    st.lastActivityType = actType
                    st.lastActivityConfidence = conf
                    st.motionTotalCount += 1
                    return (st.lastStepTotal, st.motionTotalCount)
                }
                let evt = MotionEvent(
                    monotonic_ns: ClockUtil.monotonicNs(),
                    epoch_ms: ClockUtil.epochMs(),
                    activityType: actType,
                    confidence: conf,
                    stepDelta: 0,
                    stepTotal: stepTotal
                )
                writerRef.append(evt, eventType: "motion")
                Task { @MainActor [weak self] in
                    self?.totalMotionCount = motionTotal
                }
            }
        }

        if CMPedometer.isStepCountingAvailable() {
            pedometer.startUpdates(from: startDate) { [weak self] data, error in
                guard error == nil, let data else { return }
                let newTotal = data.numberOfSteps.intValue
                let (delta, actType, conf, motionTotal) = lock.withLock { st -> (Int, String, String, Int) in
                    let d = max(0, newTotal - st.lastStepTotal)
                    st.lastStepTotal = newTotal
                    st.motionTotalCount += 1
                    return (d, st.lastActivityType, st.lastActivityConfidence, st.motionTotalCount)
                }
                let evt = MotionEvent(
                    monotonic_ns: ClockUtil.monotonicNs(),
                    epoch_ms: ClockUtil.epochMs(),
                    activityType: actType,
                    confidence: conf,
                    stepDelta: delta,
                    stepTotal: newTotal
                )
                writerRef.append(evt, eventType: "motion")
                Task { @MainActor [weak self] in
                    self?.totalMotionCount = motionTotal
                }
            }
        }
    }

    private func startHeartbeatTimer() {
        heartbeatTimer?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: heartbeatQueue)
        timer.schedule(deadline: .now() + 1.0, repeating: 1.0)
        timer.setEventHandler { [weak self] in
            Task { @MainActor [weak self] in
                self?.emitHeartbeat()
            }
        }
        timer.resume()
        heartbeatTimer = timer
    }

    private func emitHeartbeat() {
        guard isRecording else { return }
        syncBatterySnapshot()
        let mono = ClockUtil.monotonicNs()
        let epoch = ClockUtil.epochMs()
        let gapMs = (mono - lastHbMonoNs) / 1_000_000
        lastHbMonoNs = mono
        heartbeatSeq += 1
        if heartbeatSeq > 1 && gapMs > maxHeartbeatGapMs {
            maxHeartbeatGapMs = gapMs
        }

        let currentAppState = Self.formatAppState(UIApplication.shared.applicationState)
        let (windowImu, totalImu, locked, appState, battPct) = stateLock.withLock { st -> (Int, Int, Bool, String, Double) in
            let w = st.imuWindowCount
            st.imuWindowCount = 0
            st.appStateString = currentAppState
            return (w, st.imuTotalCount, st.screenLocked, st.appStateString, st.batteryPct)
        }

        let hb = HeartbeatEvent(
            monotonic_ns: mono,
            epoch_ms: epoch,
            seq: heartbeatSeq,
            gap_ms: gapMs,
            imuWindowCount: windowImu,
            screenLocked: locked,
            appState: appState,
            batteryPct: battPct,
            battery_uAh: nil
        )
        writer.append(hb, eventType: "hb")

        if heartbeatSeq > 1 && gapMs > 2500 {
            let wd = SysEvent(
                monotonic_ns: mono,
                epoch_ms: epoch,
                event: "watchdogGap",
                value: nil,
                code: nil,
                message: "Heartbeat gap exceeded 2500ms",
                from: nil,
                to: nil,
                reason: nil,
                cycleIndex: nil,
                mode: nil,
                fireEpoch_ms: nil,
                refreshCount: nil,
                ok: nil,
                gap_ms: gapMs,
                source: "hb",
                batteryPct: nil,
                isCharging: nil
            )
            writer.append(wd, eventType: "sys")
        }

        elapsedSeconds = Int((mono - startMonoNs) / 1_000_000_000)
        if let gtMono = lastGtMonoNs {
            lastGtElapsedSeconds = max(0, Int((mono - gtMono) / 1_000_000_000))
        }
        lastImuHz = windowImu
        totalImuCount = totalImu
        writtenBytes = writer.snapshotStats().bytes
    }

    private func startAccuracyRotationTimer() {
        rotationTimer?.cancel()
        let interval = Double(max(60, rotationIntervalSeconds))
        let timer = DispatchSource.makeTimerSource(queue: heartbeatQueue)
        timer.schedule(deadline: .now() + interval, repeating: interval)
        timer.setEventHandler { [weak self] in
            Task { @MainActor [weak self] in
                self?.advanceAccuracyTier(reason: "auto_3st_timer")
            }
        }
        timer.resume()
        rotationTimer = timer
    }

    // MARK: - System Observers
    private func setupSystemObservers() {
        let nc = NotificationCenter.default
        nc.addObserver(self, selector: #selector(onProtectedDataUnavailable), name: UIApplication.protectedDataWillBecomeUnavailableNotification, object: nil)
        nc.addObserver(self, selector: #selector(onProtectedDataAvailable), name: UIApplication.protectedDataDidBecomeAvailableNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLifecycleChange(_:)), name: UIApplication.didEnterBackgroundNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLifecycleChange(_:)), name: UIApplication.willEnterForegroundNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLifecycleChange(_:)), name: UIApplication.didBecomeActiveNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLifecycleChange(_:)), name: UIApplication.willResignActiveNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLifecycleChange(_:)), name: UIApplication.willTerminateNotification, object: nil)
        nc.addObserver(self, selector: #selector(onLowPowerModeChanged), name: .NSProcessInfoPowerStateDidChange, object: nil)
        nc.addObserver(self, selector: #selector(onThermalStateChanged), name: ProcessInfo.thermalStateDidChangeNotification, object: nil)
        nc.addObserver(self, selector: #selector(onBatteryChanged), name: UIDevice.batteryLevelDidChangeNotification, object: nil)
        nc.addObserver(self, selector: #selector(onBatteryChanged), name: UIDevice.batteryStateDidChangeNotification, object: nil)
    }

    private func startNetworkMonitor() {
        pathMonitor.pathUpdateHandler = { [weak self] path in
            let netType: String
            if path.status != .satisfied {
                netType = "none"
            } else if path.usesInterfaceType(.wifi) {
                netType = "wifi"
            } else if path.usesInterfaceType(.cellular) {
                netType = "cellular"
            } else {
                netType = "other"
            }
            Task { @MainActor [weak self] in
                guard let self, self.isRecording else { return }
                self.logSysEvent(event: "network", value: netType)
            }
        }
        pathMonitor.start(queue: networkQueue)
    }

    @objc private func onProtectedDataUnavailable() {
        stateLock.withLock { $0.screenLocked = true }
        if isRecording { logSysEvent(event: "screenLocked", boolValue: true) }
    }

    @objc private func onProtectedDataAvailable() {
        stateLock.withLock { $0.screenLocked = false }
        if isRecording { logSysEvent(event: "screenLocked", boolValue: false) }
    }

    @objc private func onLifecycleChange(_ note: Notification) {
        let label: String
        switch note.name {
        case UIApplication.didEnterBackgroundNotification: label = "background"
        case UIApplication.willEnterForegroundNotification: label = "foreground"
        case UIApplication.didBecomeActiveNotification: label = "active"
        case UIApplication.willResignActiveNotification: label = "inactive"
        case UIApplication.willTerminateNotification: label = "willTerminate"
        default: label = "unknown"
        }
        stateLock.withLock { $0.appStateString = label }
        if isRecording {
            logSysEvent(event: "lifecycle", value: label)
            if note.name == UIApplication.willTerminateNotification {
                writer.flushNow()
            }
        }
    }

    @objc private func onLowPowerModeChanged() {
        if isRecording {
            logSysEvent(event: "lowPowerMode", boolValue: ProcessInfo.processInfo.isLowPowerModeEnabled)
        }
    }

    @objc private func onThermalStateChanged() {
        if isRecording {
            logSysEvent(event: "thermalState", value: Self.formatThermal(ProcessInfo.processInfo.thermalState))
        }
    }

    @objc private func onBatteryChanged() {
        syncBatterySnapshot()
        guard isRecording else { return }
        let snap = stateLock.withLock { $0 }
        let evt = SysEvent(
            monotonic_ns: ClockUtil.monotonicNs(),
            epoch_ms: ClockUtil.epochMs(),
            event: "batterySample",
            value: nil,
            code: nil,
            message: nil,
            from: nil,
            to: nil,
            reason: nil,
            cycleIndex: nil,
            mode: nil,
            fireEpoch_ms: nil,
            refreshCount: nil,
            ok: nil,
            gap_ms: nil,
            source: nil,
            batteryPct: snap.batteryPct,
            isCharging: snap.isCharging
        )
        writer.append(evt, eventType: "sys")
    }

    private func syncBatterySnapshot() {
        let level = UIDevice.current.batteryLevel
        let pct = level >= 0 ? Double((level * 100.0).rounded()) : -1.0
        let charging = UIDevice.current.batteryState == .charging || UIDevice.current.batteryState == .full
        stateLock.withLock { st in
            st.batteryPct = pct
            st.isCharging = charging
        }
    }

    private func logSysEvent(event: String, value: String? = nil, boolValue: Bool? = nil, code: Int? = nil, message: String? = nil) {
        let sysVal: SysValue? = if let boolValue {
            .bool(boolValue)
        } else if let value {
            .string(value)
        } else {
            nil
        }
        let evt = SysEvent(
            monotonic_ns: ClockUtil.monotonicNs(),
            epoch_ms: ClockUtil.epochMs(),
            event: event,
            value: sysVal,
            code: code,
            message: message,
            from: nil,
            to: nil,
            reason: nil,
            cycleIndex: nil,
            mode: nil,
            fireEpoch_ms: nil,
            refreshCount: nil,
            ok: nil,
            gap_ms: nil,
            source: nil,
            batteryPct: nil,
            isCharging: nil
        )
        writer.append(evt, eventType: "sys")
    }

    // MARK: - Formatting Helpers
    private static func formatLocationAuth(_ status: CLAuthorizationStatus) -> String {
        switch status {
        case .authorizedAlways: return "始终允许"
        case .authorizedWhenInUse: return "使用期间允许"
        case .denied: return "已拒绝"
        case .restricted: return "受限"
        case .notDetermined: return "未请求"
        @unknown default: return "未知"
        }
    }

    private static func formatMotionAuth(_ status: CMAuthorizationStatus) -> String {
        switch status {
        case .authorized: return "已允许"
        case .denied: return "已拒绝"
        case .restricted: return "受限"
        case .notDetermined: return "未请求"
        @unknown default: return "未知"
        }
    }

    private static func formatAlarmAuth(_ state: AlarmManager.AuthorizationState) -> String {
        switch state {
        case .authorized: return "已允许"
        case .denied: return "已拒绝"
        case .notDetermined: return "未请求"
        @unknown default: return "未知"
        }
    }

    private static func formatNotifAuth(_ status: UNAuthorizationStatus) -> String {
        switch status {
        case .authorized: return "已允许"
        case .denied: return "已拒绝"
        case .notDetermined: return "未请求"
        case .provisional: return "临时"
        case .ephemeral: return "短暂"
        @unknown default: return "未知"
        }
    }

    private static func formatAppState(_ state: UIApplication.State) -> String {
        switch state {
        case .active: return "active"
        case .inactive: return "inactive"
        case .background: return "background"
        @unknown default: return "unknown"
        }
    }

    private static func formatThermal(_ state: ProcessInfo.ThermalState) -> String {
        switch state {
        case .nominal: return "nominal"
        case .fair: return "fair"
        case .serious: return "serious"
        case .critical: return "critical"
        @unknown default: return "unknown"
        }
    }

    private static func formatActivity(_ activity: CMMotionActivity) -> String {
        if activity.walking { return "walking" }
        if activity.running { return "running" }
        if activity.automotive { return "automotive" }
        if activity.cycling { return "cycling" }
        if activity.stationary { return "stationary" }
        return "unknown"
    }

    private static func formatActivityConfidence(_ conf: CMMotionActivityConfidence) -> String {
        switch conf {
        case .low: return "low"
        case .medium: return "medium"
        case .high: return "high"
        @unknown default: return "n/a"
        }
    }
}

// MARK: - CLLocationManagerDelegate
extension SensorLoggerManager: CLLocationManagerDelegate {
    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor [weak self] in
            self?.refreshPermissions()
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard !locations.isEmpty else { return }
        let recvMono = ClockUtil.monotonicNs()
        let recvEpoch = ClockUtil.epochMs()

        Task { @MainActor [weak self] in
            guard let self, self.isRecording else { return }
            let tierName = self.stateLock.withLock { $0.activeTier.rawValue }
            for loc in locations {
                let locTs = ClockUtil.epochMs(loc.timestamp)
                let evt = LocationEvent(
                    monotonic_ns: recvMono,
                    epoch_ms: recvEpoch,
                    lat: loc.coordinate.latitude,
                    lon: loc.coordinate.longitude,
                    hAcc: loc.horizontalAccuracy,
                    vAcc: loc.verticalAccuracy >= 0 ? loc.verticalAccuracy : nil,
                    speed: loc.speed >= 0 ? loc.speed : nil,
                    course: loc.course >= 0 ? loc.course : nil,
                    locTs_ms: locTs,
                    recvTs_ms: recvEpoch,
                    accuracyMode: tierName
                )
                self.writer.append(evt, eventType: "loc")
                self.totalLocCount += 1
            }
            if let last = locations.last {
                let lagMs = recvEpoch - ClockUtil.epochMs(last.timestamp)
                self.lastLocSummary = String(
                    format: "WGS-84 %.5f, %.5f | ±%.0fm | lag %lldms",
                    last.coordinate.latitude,
                    last.coordinate.longitude,
                    last.horizontalAccuracy,
                    lagMs
                )
            }
        }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let nsErr = error as NSError
        Task { @MainActor [weak self] in
            guard let self, self.isRecording else { return }
            self.logSysEvent(event: "locError", code: nsErr.code, message: nsErr.localizedDescription)
        }
    }
}
