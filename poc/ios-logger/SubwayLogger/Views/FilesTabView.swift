import SwiftUI

struct FilesTabView: View {
    @EnvironmentObject var logger: SensorLoggerManager
    @State private var files: [URL] = []
    @State private var showClearConfirm: Bool = false

    private var totalBytes: Int64 {
        files.reduce(0) { sum, url in
            let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
            return sum + Int64(size)
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if files.isEmpty {
                    ContentUnavailableView(
                        "暂无日志文件",
                        systemImage: "doc.text",
                        description: Text("在「主采集」或「副机打标」完成采集后，.jsonl 文件会出现在此处，支持 AirDrop 或 iOS 文件 App 导出。")
                    )
                } else {
                    Section {
                        HStack {
                            Text("共 \(files.count) 个文件")
                                .font(.subheadline)
                            Spacer()
                            Text("总占用 \(formatBytes(totalBytes))")
                                .font(.system(.subheadline, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                    }

                    Section("日志文件（左滑可单条删除）") {
                        ForEach(files, id: \.self) { url in
                            let isActiveFile = logger.isRecording && logger.currentFileURL == url
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(spacing: 6) {
                                        if isActiveFile {
                                            Text("采集中")
                                                .font(.caption2)
                                                .padding(.horizontal, 5)
                                                .padding(.vertical, 1)
                                                .background(Color.red.opacity(0.15))
                                                .foregroundStyle(.red)
                                                .clipShape(Capsule())
                                        }
                                        Text(url.lastPathComponent)
                                            .font(.system(.footnote, design: .monospaced))
                                            .lineLimit(2)
                                    }
                                    Text(fileMetaText(url))
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                ShareLink(item: url) {
                                    Image(systemName: "square.and.arrow.up")
                                        .font(.title3)
                                }
                                .buttonStyle(.borderless)
                                .disabled(isActiveFile)

                                Button(role: .destructive) {
                                    deleteFile(url)
                                } label: {
                                    Image(systemName: "trash")
                                        .font(.body)
                                }
                                .buttonStyle(.borderless)
                                .disabled(isActiveFile)
                            }
                        }
                        .onDelete(perform: deleteFiles)
                    }
                }
            }
            .navigationTitle("日志导出与清理")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    if !files.isEmpty {
                        Button("清空", role: .destructive) {
                            showClearConfirm = true
                        }
                    }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        refresh()
                    } label: {
                        Image(systemName: "arrow.clockwise")
                    }
                }
            }
            .confirmationDialog(
                "确认清空本地日志文件？",
                isPresented: $showClearConfirm,
                titleVisibility: .visible
            ) {
                Button("清空全部已完成日志（释放 \(formatBytes(totalBytes))）", role: .destructive) {
                    clearAllCompletedFiles()
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("删除后不可恢复，请确认已将需要的日志 AirDrop 到 Mac。正在采集中的文件会自动跳过。")
            }
            .onAppear {
                refresh()
            }
        }
    }

    private func refresh() {
        files = LogStorage.listLogFiles()
    }

    private func deleteFile(_ url: URL) {
        if logger.isRecording && logger.currentFileURL == url { return }
        try? FileManager.default.removeItem(at: url)
        if logger.lastSavedURL == url {
            logger.lastSavedURL = nil
        }
        refresh()
    }

    private func deleteFiles(at offsets: IndexSet) {
        for idx in offsets {
            let url = files[idx]
            if logger.isRecording && logger.currentFileURL == url { continue }
            try? FileManager.default.removeItem(at: url)
            if logger.lastSavedURL == url {
                logger.lastSavedURL = nil
            }
        }
        refresh()
    }

    private func clearAllCompletedFiles() {
        for url in files {
            if logger.isRecording && logger.currentFileURL == url { continue }
            try? FileManager.default.removeItem(at: url)
            if logger.lastSavedURL == url {
                logger.lastSavedURL = nil
            }
        }
        refresh()
    }

    private func formatBytes(_ bytes: Int64) -> String {
        let kb = Double(bytes) / 1024.0
        if kb >= 1024.0 {
            return String(format: "%.2f MB", kb / 1024.0)
        }
        return String(format: "%.1f KB", kb)
    }

    private func fileMetaText(_ url: URL) -> String {
        let vals = try? url.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
        let size = Int64(vals?.fileSize ?? 0)
        let dateStr: String
        if let d = vals?.contentModificationDate {
            let f = DateFormatter()
            f.dateFormat = "MM-dd HH:mm:ss"
            dateStr = f.string(from: d)
        } else {
            dateStr = ""
        }
        return "\(formatBytes(size)) · \(dateStr)"
    }
}
