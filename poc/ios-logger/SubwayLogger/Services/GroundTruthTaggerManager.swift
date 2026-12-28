import CoreMotion
import Foundation
import SwiftUI
import UIKit

@MainActor
final class GroundTruthTaggerManager: ObservableObject {
    // MARK: - Session Configuration
    @Published var line: MetroLinePreset = .l8 {
        didSet {
            let def = line.defaultOriginDestination
            originStation = def.origin
            destinationStation = def.destination
            syncRouteFromEndpoints()
        }
    }
    @Published var originStation: String = "虹口足球场" {
        didSet { syncRouteFromEndpoints() }
    }
    @Published var destinationStation: String = "人民广场" {
        didSet { syncRouteFromEndpoints() }
    }
    var direction: String { "\(originStation)→\(destinationStation)" }
    @Published var dataset: DatasetSplit = .dev
    @Published var posture: DevicePosture = .pocket
    @Published var period: TrafficPeriod = .peak
    @Published var trainType: TrainType = .new
    @Published var ntpSyncNote: String = "auto_network"

    // MARK: - Live Tagging State
    @Published var isSessionActive: Bool = false
    @Published var currentTripId: String = ""
    @Published var currentFileURL: URL?
    @Published var stationList: [String] = MetroLinePreset.l8.routeStations(from: "虹口足球场", to: "人民广场")
    @Published var currentStationIndex: Int = 1 // 1-based index
    @Published var customStationName: String = "虹口足球场"
    @Published var noteText: String = ""

    @Published var history: [GTEventRecord] = []
    @Published var undoneEventIds: Set<Int64> = []
    @Published var liveEpochMs: Int64 = ClockUtil.epochMs()
    @Published var statusText: String = "副机打标就绪（点击开始打标生成 _gt.jsonl）"

    private let writer = JSONLFileWriter()
    private var nextEventId: Int64 = 1
    private var startMonoNs: Int64 = 0
    private var clockTimer: Timer?
    private let impactGenerator = UIImpactFeedbackGenerator(style: .medium)
    private let notifGenerator = UINotificationFeedbackGenerator()

    init() {
        syncRouteFromEndpoints()
        clockTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.liveEpochMs = ClockUtil.epochMs()
            }
        }
    }

    deinit {
        clockTimer?.invalidate()
    }

    func syncRouteFromEndpoints() {
        stationList = line.routeStations(from: originStation, to: destinationStation)
        currentStationIndex = 1
        syncStationNameFromIndex()
    }

    func stepStation(delta: Int) {
        let next = max(1, currentStationIndex + delta)
        currentStationIndex = next
        syncStationNameFromIndex()
    }

    private func syncStationNameFromIndex() {
        let zeroIdx = currentStationIndex - 1
        if zeroIdx >= 0 && zeroIdx < stationList.count {
            customStationName = stationList[zeroIdx]
        } else {
            customStationName = "第\(currentStationIndex)站"
        }
    }

    // MARK: - Start / Stop GT Session
    func startSession() {
        guard !isSessionActive else { return }

        let now = Date()
        let ts = ClockUtil.fileTimestamp(now)
        let tripId = "trip_\(ts)_ios_\(line.rawValue)_modeA_\(posture.rawValue)"
        let url = LogStorage.logsDirectory.appendingPathComponent("\(tripId)_gt.jsonl")

        do {
            try writer.open(url: url)
        } catch {
            statusText = "无法创建 _gt.jsonl：\(error.localizedDescription)"
            return
        }

        startMonoNs = ClockUtil.monotonicNs()
        nextEventId = 1
        history = []
        undoneEventIds = []
        currentTripId = tripId
        currentFileURL = url

        UIDevice.current.isBatteryMonitoringEnabled = true
        let bLvl = UIDevice.current.batteryLevel
        let bPct = bLvl >= 0 ? Double((bLvl * 100.0).rounded()) : -1.0
        let charging = UIDevice.current.batteryState == .charging || UIDevice.current.batteryState == .full

        let startMeta = MetaEvent(
            monotonic_ns: startMonoNs,
            epoch_ms: ClockUtil.epochMs(now),
            phase: "start",
            tripId: tripId,
            role: "tagger",
            mode: CollectionMode.modeA.rawValue,
            dataset: dataset.rawValue,
            deviceModel: ClockUtil.deviceModelIdentifier(),
            osVersion: "iOS \(UIDevice.current.systemVersion)",
            carrier: "TaggerDevice",
            posture: posture.rawValue,
            line: line.rawValue,
            direction: direction,
            period: period.rawValue,
            trainType: trainType.rawValue,
            hasBarometer: CMAltimeter.isRelativeAltitudeAvailable(),
            imuTargetHz: 0,
            accuracyPolicy: "n/a",
            accuracyStartTier: "n/a",
            deadmanMode: "off",
            batteryPct: bPct,
            battery_uAh: nil,
            isCharging: charging,
            ntpSyncNote: ntpSyncNote,
            notes: "GroundTruth Tagger",
            duration_s: nil,
            actualImuHz: nil,
            eventCounts: nil
        )
        writer.append(startMeta, eventType: "meta")
        writer.flushNow()

        isSessionActive = true
        impactGenerator.prepare()
        statusText = "打标中：\(tripId)_gt.jsonl"
    }

    func stopSession() {
        guard isSessionActive else { return }
        let endMono = ClockUtil.monotonicNs()
        let endEpoch = ClockUtil.epochMs()
        let dur = max(0.001, Double(endMono - startMonoNs) / 1_000_000_000.0)

        let bLvl = UIDevice.current.batteryLevel
        let bPct = bLvl >= 0 ? Double((bLvl * 100.0).rounded()) : -1.0
        let charging = UIDevice.current.batteryState == .charging || UIDevice.current.batteryState == .full

        let closed = writer.close { counts in
            MetaEvent(
                monotonic_ns: endMono,
                epoch_ms: endEpoch,
                phase: "end",
                tripId: self.currentTripId,
                role: "tagger",
                mode: CollectionMode.modeA.rawValue,
                dataset: self.dataset.rawValue,
                deviceModel: ClockUtil.deviceModelIdentifier(),
                osVersion: "iOS \(UIDevice.current.systemVersion)",
                carrier: "TaggerDevice",
                posture: self.posture.rawValue,
                line: self.line.rawValue,
                direction: self.direction,
                period: self.period.rawValue,
                trainType: self.trainType.rawValue,
                hasBarometer: CMAltimeter.isRelativeAltitudeAvailable(),
                imuTargetHz: 0,
                accuracyPolicy: "n/a",
                accuracyStartTier: "n/a",
                deadmanMode: "off",
                batteryPct: bPct,
                battery_uAh: nil,
                isCharging: charging,
                ntpSyncNote: self.ntpSyncNote,
                notes: "GroundTruth Tagger",
                duration_s: (dur * 100.0).rounded() / 100.0,
                actualImuHz: nil,
                eventCounts: counts
            )
        }

        isSessionActive = false
        statusText = "已结束并保存：\(closed.url?.lastPathComponent ?? "")（共 \(history.count) 条）"
    }

    // MARK: - Record GT Events
    func recordEvent(_ event: GTEventType) {
        guard isSessionActive else { return }
        guard event != .undo else {
            undoLastEvent()
            return
        }

        let mono = ClockUtil.monotonicNs()
        let epoch = ClockUtil.epochMs()
        let eid = nextEventId
        nextEventId += 1

        let stationName = customStationName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "第\(currentStationIndex)站"
            : customStationName

        let rec = GTEventRecord(
            monotonic_ns: mono,
            epoch_ms: epoch,
            eventId: eid,
            gtEvent: event.rawValue,
            stationIndex: currentStationIndex,
            stationName: stationName,
            line: line.rawValue,
            undoTargetId: nil,
            source: "tagger_device",
            note: noteText.trimmingCharacters(in: .whitespacesAndNewlines)
        )

        writer.append(rec, eventType: "gt")
        writer.flushNow()
        history.insert(rec, at: 0)
        noteText = ""

        if event == .amapAlert {
            notifGenerator.notificationOccurred(.warning)
        } else {
            impactGenerator.impactOccurred()
        }

        // Auto-increment station index right after recording station_depart
        if event == .stationDepart {
            stepStation(delta: 1)
        }
    }

    func undoLastEvent() {
        guard isSessionActive else { return }
        // Find most recent non-undo event that hasn't already been undone
        guard let target = history.first(where: { $0.gtEvent != GTEventType.undo.rawValue && !undoneEventIds.contains($0.eventId) }) else {
            statusText = "没有可撤回的记录"
            return
        }

        let mono = ClockUtil.monotonicNs()
        let epoch = ClockUtil.epochMs()
        let eid = nextEventId
        nextEventId += 1

        let undoRec = GTEventRecord(
            monotonic_ns: mono,
            epoch_ms: epoch,
            eventId: eid,
            gtEvent: GTEventType.undo.rawValue,
            stationIndex: target.stationIndex,
            stationName: target.stationName,
            line: line.rawValue,
            undoTargetId: target.eventId,
            source: "tagger_device",
            note: "undo #\(target.eventId) \(target.gtEvent)"
        )

        undoneEventIds.insert(target.eventId)
        writer.append(undoRec, eventType: "gt")
        writer.flushNow()
        history.insert(undoRec, at: 0)
        notifGenerator.notificationOccurred(.error)

        // If we undid a station_depart, roll station index back by 1
        if target.gtEvent == GTEventType.stationDepart.rawValue && currentStationIndex > 1 {
            stepStation(delta: -1)
        }
    }
}
