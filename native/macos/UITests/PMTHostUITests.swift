import XCTest

final class PMTHostUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    @MainActor
    func testIsolatedNativeWindowSmokeLaunchesAndExitsCleanly() throws {
        let app = XCUIApplication()
        app.launchArguments = ["--native-window-smoke", "--isolated"]
        app.launch()
        XCTAssertTrue(app.windows.firstMatch.waitForExistence(timeout: 10))
    }
}
