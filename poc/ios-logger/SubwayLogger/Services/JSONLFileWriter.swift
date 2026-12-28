import Foundation

/// High-throughput serial buffered JSONL writer designed for 100 Hz IMU zero-drop logging.
final class JSONLFileWriter: @unchecked Sendable {
    private let queue = DispatchQueue(label: "com.subwaylogger.jsonl.writer", qos: .utility)
    private let encoder: JSONEncoder = {
        let enc = JSONEncoder()
        enc.outputFormatting = [.withoutEscapingSlashes]
        return enc
    }()

    private var fileHandle: FileHandle?
    private var fileURL: URL?
    private var buffer = Data()
    private var bufferedLineCount: Int = 0
    private var flushTimer: DispatchSourceTimer?
    private var eventCounts: [String: Int] = [:]
    private var totalBytesWritten: Int64 = 0
    private var isOpen = false

    private let maxBufferedLines = 200 // ~2s at 100 Hz
    private let flushIntervalSeconds: Double = 1.0

    func open(url: URL) throws {
        var openError: Error?
        queue.sync {
            do {
                let fm = FileManager.default
                if !fm.fileExists(atPath: url.path) {
                    fm.createFile(atPath: url.path, contents: nil)
                }
                let handle = try FileHandle(forWritingTo: url)
                try handle.seekToEnd()
                self.fileHandle = handle
                self.fileURL = url
                self.buffer.removeAll(keepingCapacity: true)
                self.buffer.reserveCapacity(65_536)
                self.bufferedLineCount = 0
                self.eventCounts = [:]
                self.totalBytesWritten = 0
                self.isOpen = true
                self.startFlushTimerLocked()
            } catch {
                openError = error
            }
        }
        if let openError {
            throw openError
        }
    }

    /// Appends a pre-built Encodable event asynchronously on the serial writer queue.
    func append<T: Encodable>(_ record: T, eventType: String) {
        queue.async { [weak self] in
            guard let self, self.isOpen else { return }
            do {
                let encoded = try self.encoder.encode(record)
                self.buffer.append(encoded)
                self.buffer.append(0x0A) // '\n'
                self.bufferedLineCount += 1
                self.eventCounts[eventType, default: 0] += 1
                if self.bufferedLineCount >= self.maxBufferedLines {
                    self.flushLocked()
                }
            } catch {
                // Keep writer resilient; individual encoding failure shouldn't crash session.
            }
        }
    }

    /// Appends a raw pre-formatted JSON line (fast path for 100 Hz IMU to minimize JSONEncoder overhead).
    func appendRawLine(_ line: String, eventType: String) {
        queue.async { [weak self] in
            guard let self, self.isOpen else { return }
            if let data = line.data(using: .utf8) {
                self.buffer.append(data)
                self.buffer.append(0x0A)
                self.bufferedLineCount += 1
                self.eventCounts[eventType, default: 0] += 1
                if self.bufferedLineCount >= self.maxBufferedLines {
                    self.flushLocked()
                }
            }
        }
    }

    /// Synchronously flushes current buffer (useful for immediate ground-truth durability).
    func flushNow() {
        queue.sync {
            self.flushLocked()
        }
    }

    func snapshotStats() -> (counts: [String: Int], bytes: Int64) {
        queue.sync {
            (self.eventCounts, self.totalBytesWritten + Int64(self.buffer.count))
        }
    }

    func close(finalRecord: (([String: Int]) -> MetaEvent)? = nil) -> (url: URL?, counts: [String: Int], bytes: Int64) {
        queue.sync {
            if let finalRecord, self.isOpen {
                var finalCounts = self.eventCounts
                finalCounts["meta", default: 0] += 1
                let record = finalRecord(finalCounts)
                if let encoded = try? self.encoder.encode(record) {
                    self.buffer.append(encoded)
                    self.buffer.append(0x0A)
                    self.bufferedLineCount += 1
                    self.eventCounts["meta", default: 0] += 1
                }
            }
            self.flushLocked()
            self.flushTimer?.cancel()
            self.flushTimer = nil
            try? self.fileHandle?.synchronize()
            try? self.fileHandle?.close()
            self.fileHandle = nil
            self.isOpen = false
            let result = (self.fileURL, self.eventCounts, self.totalBytesWritten)
            self.fileURL = nil
            return result
        }
    }

    private func startFlushTimerLocked() {
        flushTimer?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + flushIntervalSeconds, repeating: flushIntervalSeconds)
        timer.setEventHandler { [weak self] in
            self?.flushLocked()
        }
        timer.resume()
        flushTimer = timer
    }

    private func flushLocked() {
        guard isOpen, !buffer.isEmpty, let handle = fileHandle else { return }
        do {
            try handle.write(contentsOf: buffer)
            totalBytesWritten += Int64(buffer.count)
            buffer.removeAll(keepingCapacity: true)
            bufferedLineCount = 0
        } catch {
            // Preserve buffer for next retry if transient error occurs.
        }
    }
}
