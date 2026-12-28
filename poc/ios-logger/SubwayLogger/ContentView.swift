import SwiftUI

struct ContentView: View {
    var body: some View {
        TabView {
            CollectorTabView()
                .tabItem {
                    Label("主采集", systemImage: "waveform.path.ecg")
                }

            FilesTabView()
                .tabItem {
                    Label("日志导出", systemImage: "folder")
                }
        }
    }
}
