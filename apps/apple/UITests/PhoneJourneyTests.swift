import XCTest

/// The real phone journey in the simulator, against a real local backend and PC worker (mock
/// adapter, no accounts): pair → add project → run a task and watch it live → stop it → approve a
/// push → chat → come back from the background → revoke this phone. Started by
/// `scripts/ui_smoke.py`, which passes a fresh pairing code in PAIR_CODE.
final class PhoneJourneyTests: XCTestCase {
    @MainActor private lazy var app = XCUIApplication()

    @MainActor private func shot(_ name: String) {
        let a = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        a.name = name; a.lifetime = .keepAlways
        add(a)
    }

    @MainActor private func field(_ text: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(
            format: "(elementType == %lu OR elementType == %lu) AND (placeholderValue == %@ OR label == %@)",
            XCUIElement.ElementType.textField.rawValue, XCUIElement.ElementType.textView.rawValue, text, text)).firstMatch
    }

    @MainActor private func type(_ text: String, into name: String) {
        let f = field(name)
        XCTAssertTrue(f.waitForExistence(timeout: 15), "no field \(name)")
        f.tap(); f.typeText(text)
    }

    @MainActor private func text(_ part: String) -> XCUIElement {
        app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", part)).firstMatch
    }

    @MainActor private func see(_ part: String, _ seconds: TimeInterval = 30) {
        let found = text(part).waitForExistence(timeout: seconds)
        if !found { shot("missing \(part)") }
        XCTAssertTrue(found, "never saw: \(part)")
    }

    @MainActor private func drag(_ from: Double, _ to: Double) {
        app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: from))
            .press(forDuration: 0.05, thenDragTo: app.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: to)))
    }

    /// Scrolling must put the keyboard away; it covers the tab bar and half of every form.
    @MainActor private func dismissKeyboard() {
        for _ in 0..<3 where app.keyboards.firstMatch.exists { drag(0.42, 0.25); _ = app.keyboards.firstMatch.waitForNonExistence(timeout: 2) }
        XCTAssertFalse(app.keyboards.firstMatch.exists, "scrolling did not dismiss the keyboard")
    }

    /// Scrolls until the element is clear of the tab bar (`isHittable` ignores what floats above).
    @MainActor private func reveal(_ e: XCUIElement) {
        for _ in 0..<10 where !(e.exists && e.frame.maxY < app.frame.height * 0.86) { drag(0.6, 0.35) }
        XCTAssertTrue(e.exists, "could not scroll to \(e)")
    }

    @MainActor private func turnOn(_ capability: String) {
        let toggle = app.switches.matching(NSPredicate(format: "label CONTAINS %@", capability)).firstMatch
        reveal(toggle)
        toggle.coordinate(withNormalizedOffset: CGVector(dx: 0.93, dy: 0.5)).tap()
        XCTAssertEqual(toggle.value as? String, "1", "\(capability) did not switch on")
    }

    @MainActor private func newTask(_ instruction: String, extra: [String] = []) {
        app.navigationBars.buttons["New task"].firstMatch.tap()
        see("Runs on")
        type(instruction, into: "Task instruction")
        dismissKeyboard()
        for capability in extra { turnOn(capability) }
        app.navigationBars.buttons["Create"].tap()
    }

    @MainActor
    func testPairRunApproveChatReopenRevoke() throws {
        continueAfterFailure = false
        let code = try XCTUnwrap(ProcessInfo.processInfo.environment["PAIR_CODE"], "run through scripts/ui_smoke.py")
        app.launch()

        // Pair (the build's default server is the local backend).
        XCTAssertTrue(app.buttons["Continue"].waitForExistence(timeout: 30))
        shot("01-first-start")
        app.buttons["Continue"].tap()
        type(code, into: "Pairing code (xxxx-xxxx-xxxx)")
        shot("02-code")
        app.buttons["Pair this iPhone"].tap()
        XCTAssertTrue(app.tabBars.buttons["Home"].waitForExistence(timeout: 30))
        see("Online ·")
        shot("03-home")

        // Project.
        app.tabBars.buttons["Projects"].tap()
        app.navigationBars.buttons["Add project"].firstMatch.tap()
        type("Demo", into: "Project display name")
        type("demo", into: "Path key")
        app.navigationBars.buttons["Create"].tap()
        see("path key: demo")
        shot("04-project")

        // Live timeline and Stop. This mock task runs until it is stopped, so everything after
        // "Queued" can only have come over the open stream.
        app.tabBars.buttons["Tasks"].tap()
        newTask("[mock:timeout] Keep running until I stop you")
        see("Analyzing the repository")
        see("Running")
        shot("05-running-live")
        app.navigationBars.buttons["Stop"].tap()
        see("Canceled")
        shot("06-stopped")
        app.navigationBars.buttons.firstMatch.tap()

        // Approval appears by itself on the open screen; approving finishes the push.
        newTask("Add a note, commit and push it", extra: ["Git commit", "Git push"])
        see("git push origin", 60)
        shot("07-approval")
        app.buttons["Approve"].firstMatch.tap()
        see("Verified result", 60)
        see("Pushed")
        shot("08-pushed")

        // Chat, then leave the tab and return: the conversation is still there.
        app.tabBars.buttons["Assistant"].tap()
        type("what is 2+2", into: "Ask or instruct…")
        app.buttons["Send"].tap()
        see("Assistant: ")
        dismissKeyboard()
        app.tabBars.buttons["Home"].tap()
        app.tabBars.buttons["Assistant"].tap()
        see("You: what is 2+2")
        shot("09-chat")

        // Background and back.
        XCUIDevice.shared.press(.home)
        app.activate()
        app.tabBars.buttons["Home"].tap()
        see("Online ·")
        shot("10-reopened")

        // Tapping a device's name must not revoke it; the button asks, then the app returns to pairing.
        app.tabBars.buttons["More"].tap()
        shot("11-more")
        text("Connections").tap()
        let revoke = app.buttons["Revoke"].firstMatch
        XCTAssertTrue(revoke.waitForExistence(timeout: 15))
        reveal(revoke)
        shot("12-connections")
        text("Key ").tap()
        XCTAssertFalse(text("Revoke this device?").waitForExistence(timeout: 2), "tapping the row must do nothing")
        revoke.tap()
        see("Revoke this device?")
        shot("13-revoke-question")
        app.buttons.matching(NSPredicate(format: "label BEGINSWITH 'Revoke ' AND label != 'Revoke this device?'")).firstMatch.tap()
        XCTAssertTrue(app.buttons["Continue"].waitForExistence(timeout: 30), "a revoked phone must return to pairing")
        shot("14-back-to-pairing")
    }
}
