// Inactive shadow signer. Run only as the console owner, never as root.
// The parent holds the exact request in memory and verifies our digest.
import CryptoKit
import Foundation
import LocalAuthentication

let request = FileHandle.standardInput.readDataToEndOfFile()
guard getuid() != 0, getuid() == geteuid(), !request.isEmpty, request.count <= 8192 else {
    exit(1)
}
let digest = SHA256.hash(data: request).map { String(format: "%02x", $0) }.joined()
let auth = LAContext()
auth.touchIDAuthenticationAllowableReuseDuration = 0
let reason = "Confirm the shadow Factory request shown in your terminal (SHA-256 \(digest))."
auth.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) { ok, _ in
    guard ok else { exit(1) }
    FileHandle.standardOutput.write(Data(digest.utf8))
    exit(0)
}
dispatchMain()
