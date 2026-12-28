import CoreLocation
import Darwin
import Foundation
import UIKit

// MARK: - Dual Clock Utilities (Schema v1.0)

enum ClockUtil {
    /// Continuous monotonic clock in nanoseconds (advances during device sleep).
    static func monotonicNs() -> Int64 {
        Int64(bitPattern: clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW))
    }

    /// UTC epoch milliseconds for cross-device alignment.
    static func epochMs(_ date: Date = Date()) -> Int64 {
        Int64((date.timeIntervalSince1970 * 1000.0).rounded())
    }

    static func fileTimestamp(_ date: Date = Date()) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyyMMdd_HHmm"
        return formatter.string(from: date)
    }

    static func deviceModelIdentifier() -> String {
        var systemInfo = utsname()
        uname(&systemInfo)
        return withUnsafePointer(to: &systemInfo.machine) {
            $0.withMemoryRebound(to: CChar.self, capacity: 1) { ptr in
                String(cString: ptr)
            }
        }
    }
}

// MARK: - Enums & Presets

enum CollectionMode: String, CaseIterable, Identifiable {
    case modeA = "modeA"
    case modeBDark = "modeB_dark"
    case modeBVideo = "modeB_video"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .modeA: return "模式 A（真值标定 100Hz）"
        case .modeBDark: return "模式 B1（黑屏长跑压测）"
        case .modeBVideo: return "模式 B2（刷视频抗杀压测）"
        }
    }

    var shortName: String {
        switch self {
        case .modeA: return "模式A"
        case .modeBDark: return "B1黑屏"
        case .modeBVideo: return "B2刷视频"
        }
    }
}

enum DatasetSplit: String, CaseIterable, Identifiable {
    case dev = "dev"
    case holdout = "holdout"

    var id: String { rawValue }
    var displayName: String { self == .dev ? "dev（开发调参集）" : "holdout（独立盲测集）" }
}

enum DevicePosture: String, CaseIterable, Identifiable {
    case hand = "hand"
    case pocket = "pocket"
    case bag = "bag"

    var id: String { rawValue }
    var displayName: String {
        switch self {
        case .hand: return "手持刷手机"
        case .pocket: return "裤兜"
        case .bag: return "背包"
        }
    }
}

enum TrafficPeriod: String, CaseIterable, Identifiable {
    case peak = "peak"
    case offpeak = "offpeak"

    var id: String { rawValue }
    var displayName: String { self == .peak ? "高峰 (peak)" : "平峰 (offpeak)" }
}

enum TrainType: String, CaseIterable, Identifiable {
    case old = "old"
    case new = "new"
    case express = "express"
    case unknown = "unknown"

    var id: String { rawValue }
    var displayName: String {
        switch self {
        case .old: return "老车型"
        case .new: return "新车型"
        case .express: return "16号线大站车"
        case .unknown: return "未知"
        }
    }
}

enum IMUSampleRate: Int, CaseIterable, Identifiable {
    case hz100 = 100
    case hz50 = 50
    case hz25 = 25

    var id: Int { rawValue }
    var label: String { "\(rawValue) Hz" }
}

enum AccuracyTier: String, CaseIterable, Identifiable {
    case best = "best"
    case tenM = "ten_m"
    case hundredM = "hundred_m"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .best: return "Best"
        case .tenM: return "NearestTenMeters"
        case .hundredM: return "HundredMeters"
        }
    }

    var clAccuracy: CLLocationAccuracy {
        switch self {
        case .best: return kCLLocationAccuracyBest
        case .tenM: return kCLLocationAccuracyNearestTenMeters
        case .hundredM: return kCLLocationAccuracyHundredMeters
        }
    }

    var nextTier: AccuracyTier {
        switch self {
        case .best: return .tenM
        case .tenM: return .hundredM
        case .hundredM: return .best
        }
    }
}

enum AccuracyPolicy: String, CaseIterable, Identifiable {
    case rotate3St = "rotate_3st"
    case best = "best"
    case tenM = "ten_m"
    case hundredM = "hundred_m"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .rotate3St: return "每3站三档轮换（模式A）"
        case .best: return "锁定 Best"
        case .tenM: return "锁定 10m"
        case .hundredM: return "锁定 100m"
        }
    }

    var lockedTier: AccuracyTier? {
        switch self {
        case .rotate3St: return nil
        case .best: return .best
        case .tenM: return .tenM
        case .hundredM: return .hundredM
        }
    }
}

enum MetroLinePreset: String, CaseIterable, Identifiable {
    case l1 = "L1"
    case l2 = "L2"
    case l8 = "L8"
    case l9 = "L9"
    case l16 = "L16"
    case l34 = "L34"
    case l10 = "L10"
    case l11 = "L11"
    case preflight = "preflight"
    case other = "other"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .l1: return "1号线"
        case .l2: return "2号线"
        case .l8: return "8号线"
        case .l9: return "9号线"
        case .l16: return "16号线"
        case .l34: return "3/4号线共线"
        case .l10: return "10号线"
        case .l11: return "11号线"
        case .preflight: return "室内/地面预检"
        case .other: return "其他线路"
        }
    }

    var defaultOriginDestination: (origin: String, destination: String) {
        switch self {
        case .l1: return ("彭浦新村", "上海火车站")
        case .l2: return ("龙阳路", "中山公园")
        case .l8: return ("虹口足球场", "人民广场")
        case .l9: return ("九亭", "世纪大道")
        case .l16: return ("龙阳路", "滴水湖")
        case .l34: return ("上海火车站", "虹口足球场")
        case .l10: return ("虹桥火车站", "南京东路")
        case .l11: return ("嘉定新城", "徐家汇")
        case .preflight: return ("预检点1", "预检点3")
        case .other: return ("第1站", "第5站")
        }
    }

    /// Computes ordered station slice from origin to destination automatically.
    func routeStations(from origin: String, to destination: String) -> [String] {
        let all = sampleStations
        guard let i = all.firstIndex(of: origin), let j = all.firstIndex(of: destination) else {
            return all
        }
        if i <= j {
            return Array(all[i...j])
        } else {
            return Array(all[j...i].reversed())
        }
    }

    var sampleStations: [String] {
        switch self {
        case .l1:
            return ["莘庄", "外环路", "莲花路", "锦江乐园", "上海南站", "漕宝路", "上海体育馆", "徐家汇", "衡山路", "常熟路", "陕西南路", "一大会址·黄陂南路", "人民广场", "新闸路", "汉中路", "上海火车站", "中山北路", "延长路", "上海马戏城", "汶水路", "彭浦新村", "共康路", "通河新村", "呼兰路", "共富新村", "宝安公路", "友谊西路", "富锦路"]
        case .l2:
            return ["龙阳路", "世纪公园", "上海科技馆", "世纪大道", "东昌路", "陆家嘴", "南京东路", "人民广场", "南京西路", "静安寺", "江苏路", "中山公园"]
        case .l8:
            return ["市光路", "嫩江路", "翔殷路", "黄兴公园", "延吉中路", "黄兴路", "江浦路", "鞍山新村", "四平路", "曲阳路", "虹口足球场", "西藏北路", "中兴路", "曲阜路", "人民广场", "大世界", "老西门", "陆家浜路", "西藏南路"]
        case .l9:
            return ["九亭", "中春路", "七宝", "星中路", "合川路", "漕河泾开发区", "桂林路", "宜山路", "徐家汇", "肇嘉浜路", "嘉善路", "打浦桥", "马当路", "陆家浜路", "小南门", "商城路", "世纪大道"]
        case .l16:
            return ["龙阳路", "华夏中路", "罗山路", "周浦东", "鹤沙航城", "航头东", "新场", "野生动物园", "惠南", "惠南东", "书院", "临港大道", "滴水湖"]
        case .l34:
            return ["虹桥路", "延安西路", "中山公园", "金沙江路", "曹杨路", "镇坪路", "中潭路", "上海火车站", "宝山路", "东宝兴路", "虹口足球场"]
        case .l10:
            return ["虹桥火车站", "虹桥2号航站楼", "虹桥1号航站楼", "上海动物园", "龙溪路", "水城路", "伊犁路", "宋园路", "虹桥路", "交通大学", "上海图书馆", "陕西南路", "一大会址·新天地", "老西门", "豫园", "南京东路", "天潼路"]
        case .l11:
            return ["嘉定新城", "马陆", "陈翔公路", "南翔", "桃浦新村", "武威路", "祁连山路", "李子园", "上海西站", "真如", "枫桥路", "曹杨路", "隆德路", "江苏路", "交通大学", "徐家汇"]
        case .preflight:
            return ["预检点1", "预检点2", "预检点3"]
        case .other:
            return ["第1站", "第2站", "第3站", "第4站", "第5站"]
        }
    }
}

enum GTEventType: String, CaseIterable, Identifiable {
    case enterGate = "enter_gate"
    case exitGate = "exit_gate"
    case stationStop = "station_stop"
    case stationDepart = "station_depart"
    case tunnelStopStart = "tunnel_stop_start"
    case tunnelStopEnd = "tunnel_stop_end"
    case transferMark = "transfer_mark"
    case amapAlert = "amap_alert"
    case undo = "undo"

    var id: String { rawValue }

    var buttonTitle: String {
        switch self {
        case .enterGate: return "地面进站 / 下楼梯"
        case .exitGate: return "出站上地面"
        case .stationStop: return "进站停稳 / 开门"
        case .stationDepart: return "发车启动 / 关门"
        case .tunnelStopStart: return "隧道临停开始"
        case .tunnelStopEnd: return "临停恢复行驶"
        case .transferMark: return "换乘下车 / 上车"
        case .amapAlert: return "高德提醒已响 (amap_alert)"
        case .undo: return "撤回上一条"
        }
    }

    var shortLabel: String {
        switch self {
        case .enterGate: return "进站"
        case .exitGate: return "出站"
        case .stationStop: return "停稳开门"
        case .stationDepart: return "发车关门"
        case .tunnelStopStart: return "隧道临停"
        case .tunnelStopEnd: return "恢复行驶"
        case .transferMark: return "换乘标记"
        case .amapAlert: return "高德提醒"
        case .undo: return "撤回"
        }
    }
}

// MARK: - JSONL Records (Schema v1.0)

struct MetaEvent: Encodable {
    let type = "meta"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let schemaVersion = "1.0"
    let phase: String
    let tripId: String
    let role: String
    let platform = "ios"
    let mode: String
    let dataset: String
    let coord_sys = "WGS-84"
    let deviceModel: String
    let osVersion: String
    let carrier: String
    let posture: String
    let line: String
    let direction: String
    let period: String
    let trainType: String
    let hasBarometer: Bool
    let imuTargetHz: Int
    let accuracyPolicy: String
    let accuracyStartTier: String
    let deadmanMode: String
    let batteryPct: Double
    let battery_uAh: Int64?
    let isCharging: Bool
    let ntpSyncNote: String
    let notes: String
    let duration_s: Double?
    let actualImuHz: Double?
    let eventCounts: [String: Int]?
}

struct IMUEvent: Encodable {
    let type = "imu"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let ax: Double
    let ay: Double
    let az: Double
    let gx: Double
    let gy: Double
    let gz: Double
    let rx: Double
    let ry: Double
    let rz: Double
    let sensorTs_ns: Int64
}

struct BaroEvent: Encodable {
    let type = "baro"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let pressure_kPa: Double
    let relAlt_m: Double
}

struct MotionEvent: Encodable {
    let type = "motion"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let activityType: String
    let confidence: String
    let stepDelta: Int
    let stepTotal: Int
}

struct LocationEvent: Encodable {
    let type = "loc"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let lat: Double
    let lon: Double
    let hAcc: Double
    let vAcc: Double?
    let speed: Double?
    let course: Double?
    let locTs_ms: Int64
    let recvTs_ms: Int64
    let accuracyMode: String
}

struct HeartbeatEvent: Encodable {
    let type = "hb"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let seq: Int64
    let gap_ms: Int64
    let imuWindowCount: Int
    let screenLocked: Bool
    let appState: String
    let batteryPct: Double
    let battery_uAh: Int64?
}

enum SysValue: Encodable {
    case string(String)
    case bool(Bool)

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let s): try container.encode(s)
        case .bool(let b): try container.encode(b)
        }
    }
}

struct SysEvent: Encodable {
    let type = "sys"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let event: String
    let value: SysValue?
    let code: Int?
    let message: String?
    let from: String?
    let to: String?
    let reason: String?
    let cycleIndex: Int?
    let mode: String?
    let fireEpoch_ms: Int64?
    let refreshCount: Int?
    let ok: Bool?
    let gap_ms: Int64?
    let source: String?
    let batteryPct: Double?
    let isCharging: Bool?
}

struct GTEventRecord: Encodable, Identifiable {
    let type = "gt"
    let monotonic_ns: Int64
    let epoch_ms: Int64
    let eventId: Int64
    let gtEvent: String
    let stationIndex: Int
    let stationName: String
    let line: String
    let undoTargetId: Int64?
    let source: String
    let note: String

    var id: Int64 { eventId }
}

// MARK: - Log Directory Helper

enum LogStorage {
    static var logsDirectory: URL {
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dir = docs.appendingPathComponent("Logs", isDirectory: true)
        if !FileManager.default.fileExists(atPath: dir.path) {
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        }
        return dir
    }

    static func listLogFiles() -> [URL] {
        let fm = FileManager.default
        guard let urls = try? fm.contentsOfDirectory(
            at: logsDirectory,
            includingPropertiesForKeys: [.fileSizeKey, .contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else {
            return []
        }
        return urls
            .filter { $0.pathExtension == "jsonl" }
            .sorted { a, b in
                let da = (try? a.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                let db = (try? b.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                return da > db
            }
    }
}
