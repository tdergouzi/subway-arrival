import SwiftUI

@main
struct SubwayLoggerApp: App {
    @StateObject private var logger = SensorLoggerManager.shared

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(logger)
        }
    }
}
