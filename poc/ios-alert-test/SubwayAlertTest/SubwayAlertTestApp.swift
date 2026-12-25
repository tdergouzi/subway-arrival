import SwiftUI

@main
struct SubwayAlertTestApp: App {
    @StateObject private var manager = AlertTestManager()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(manager)
        }
    }
}
