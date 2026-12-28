import SwiftUI

struct TaggerTabView: View {
    @EnvironmentObject var tagger: GroundTruthTaggerManager

    private let columns = [
        GridItem(.flexible(), spacing: 10),
        GridItem(.flexible(), spacing: 10)
    ]

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(spacing: 12) {
                    // Live Sync Clock & Session Banner
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Circle()
                                .fill(tagger.isSessionActive ? Color.red : Color.gray)
                                .frame(width: 10, height: 10)
                            Text(tagger.isSessionActive ? "副机打标进行中" : "副机打标待机")
                                .font(.headline)
                            Spacer()
                            Text("epoch_ms: \(tagger.liveEpochMs)")
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(.secondary)
                        }
                        Text(tagger.statusText)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .padding(12)
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 12))

                    // Line & Station Selector
                    VStack(spacing: 8) {
                        HStack {
                            Picker("线路", selection: $tagger.line) {
                                ForEach(MetroLinePreset.allCases) { l in
                                    Text("\(l.rawValue) \(l.displayName)").tag(l)
                                }
                            }
                            .pickerStyle(.menu)
                            .disabled(tagger.isSessionActive)

                            Picker("出发", selection: $tagger.originStation) {
                                ForEach(tagger.line.sampleStations, id: \.self) { st in
                                    Text(st).tag(st)
                                }
                            }
                            .pickerStyle(.menu)
                            .disabled(tagger.isSessionActive)

                            Text("→")
                                .font(.caption)
                                .foregroundStyle(.secondary)

                            Picker("终点", selection: $tagger.destinationStation) {
                                ForEach(tagger.line.sampleStations, id: \.self) { st in
                                    Text(st).tag(st)
                                }
                            }
                            .pickerStyle(.menu)
                            .disabled(tagger.isSessionActive)
                        }

                        HStack(spacing: 8) {
                            Button {
                                tagger.stepStation(delta: -1)
                            } label: {
                                Image(systemName: "minus.circle.fill")
                                    .font(.title2)
                            }
                            .buttonStyle(.bordered)

                            VStack(spacing: 2) {
                                Text("当前预期站 (#\(tagger.currentStationIndex))")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                                TextField("站名", text: $tagger.customStationName)
                                    .multilineTextAlignment(.center)
                                    .font(.headline)
                                    .textFieldStyle(.roundedBorder)
                            }

                            Button {
                                tagger.stepStation(delta: 1)
                            } label: {
                                Image(systemName: "plus.circle.fill")
                                    .font(.title2)
                            }
                            .buttonStyle(.bordered)
                        }

                        HStack {
                            Picker("主采集姿态", selection: $tagger.posture) {
                                ForEach(DevicePosture.allCases) { p in
                                    Text(p.displayName).tag(p)
                                }
                            }
                            .pickerStyle(.segmented)
                            .disabled(tagger.isSessionActive)

                            Picker("数据集", selection: $tagger.dataset) {
                                ForEach(DatasetSplit.allCases) { d in
                                    Text(d.rawValue).tag(d)
                                }
                            }
                            .pickerStyle(.segmented)
                            .frame(width: 130)
                            .disabled(tagger.isSessionActive)
                        }

                        Button {
                            if tagger.isSessionActive {
                                tagger.stopSession()
                            } else {
                                tagger.startSession()
                            }
                        } label: {
                            HStack {
                                Spacer()
                                Image(systemName: tagger.isSessionActive ? "stop.fill" : "play.fill")
                                Text(tagger.isSessionActive ? "结束打标并保存 _gt.jsonl" : "开始副机打标会话")
                                    .fontWeight(.semibold)
                                Spacer()
                            }
                            .padding(.vertical, 8)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(tagger.isSessionActive ? .red : .blue)
                    }
                    .padding(12)
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 12))

                    // 7 Core Ground-Truth Big Buttons
                    LazyVGrid(columns: columns, spacing: 10) {
                        gtButton(.stationStop, color: .green, icon: "door.left.hand.open")
                        gtButton(.stationDepart, color: .blue, icon: "tram.fill")
                        gtButton(.tunnelStopStart, color: .orange, icon: "exclamationmark.octagon.fill")
                        gtButton(.tunnelStopEnd, color: .teal, icon: "play.circle.fill")
                        gtButton(.enterGate, color: .indigo, icon: "arrow.down.to.line")
                        gtButton(.exitGate, color: .purple, icon: "arrow.up.to.line")
                    }

                    gtButton(.transferMark, color: .cyan, icon: "arrow.triangle.swap")

                    // Competitor Amap Alert & Undo
                    HStack(spacing: 10) {
                        Button {
                            tagger.recordEvent(.amapAlert)
                        } label: {
                            HStack {
                                Image(systemName: "bell.badge.fill")
                                Text("高德提醒已响")
                                    .fontWeight(.bold)
                            }
                            .frame(maxWidth: .infinity, minHeight: 54)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.yellow)
                        .foregroundStyle(.black)
                        .disabled(!tagger.isSessionActive)

                        Button {
                            tagger.undoLastEvent()
                        } label: {
                            HStack {
                                Image(systemName: "arrow.uturn.backward")
                                Text("撤回上一条")
                                    .fontWeight(.bold)
                            }
                            .frame(maxWidth: .infinity, minHeight: 54)
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(.red)
                        .disabled(!tagger.isSessionActive || tagger.history.isEmpty)
                    }

                    // Recent History
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("最近打标记录（共 \(tagger.history.count) 条）")
                                .font(.subheadline)
                                .fontWeight(.semibold)
                            Spacer()
                            if let url = tagger.currentFileURL, !tagger.isSessionActive {
                                ShareLink(item: url) {
                                    Label("分享 _gt", systemImage: "square.and.arrow.up")
                                        .font(.caption)
                                }
                            }
                        }

                        if tagger.history.isEmpty {
                            Text("尚无记录。点击上方「开始副机打标会话」后，按事件触发大按钮。")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .padding(.vertical, 8)
                        } else {
                            ForEach(tagger.history.prefix(20)) { rec in
                                historyRow(rec)
                            }
                        }
                    }
                    .padding(12)
                    .background(Color(.secondarySystemBackground))
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                }
                .padding(12)
            }
            .navigationTitle("副机打标模式 (_gt)")
            .navigationBarTitleDisplayMode(.inline)
        }
    }

    @ViewBuilder
    private func historyRow(_ rec: GTEventRecord) -> some View {
        let isUndone = tagger.undoneEventIds.contains(rec.eventId)
        let eventColor: Color = isUndone ? .secondary : (rec.gtEvent == "amap_alert" ? .orange : .primary)
        VStack(spacing: 2) {
            HStack {
                Text("#\(rec.eventId)")
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)
                Text(rec.gtEvent)
                    .font(.system(.caption, design: .monospaced))
                    .fontWeight(.semibold)
                    .strikethrough(isUndone)
                    .foregroundStyle(eventColor)
                Text("\(rec.stationName)(#\(rec.stationIndex))")
                    .font(.caption)
                    .strikethrough(isUndone)
                Spacer()
                Text("\(rec.epoch_ms % 100_000)ms")
                    .font(.system(.caption2, design: .monospaced))
                    .foregroundStyle(.secondary)
            }
            .padding(.vertical, 2)
            Divider()
        }
    }

    @ViewBuilder
    private func gtButton(_ event: GTEventType, color: Color, icon: String) -> some View {
        Button {
            tagger.recordEvent(event)
        } label: {
            VStack(spacing: 4) {
                Image(systemName: icon)
                    .font(.title3)
                Text(event.buttonTitle)
                    .font(.subheadline)
                    .fontWeight(.semibold)
                    .multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity, minHeight: 62)
            .padding(.horizontal, 4)
        }
        .buttonStyle(.borderedProminent)
        .tint(color)
        .disabled(!tagger.isSessionActive)
    }
}
