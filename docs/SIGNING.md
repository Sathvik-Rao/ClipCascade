# Release signing

This document describes how to sign ClipCascade release artifacts for self-hosted and public builds.

## Server (JAR / Docker)

- Prefer publishing Docker images by **digest** (`repo/image@sha256:…`) rather than mutable tags.
- For JAR distribution, create a detached signature:

```bash
# Example with cosign (keyless OIDC or local key)
cosign sign-blob --yes ClipCascade-Server-JRE_21.jar > ClipCascade-Server-JRE_21.jar.sig
cosign verify-blob --signature ClipCascade-Server-JRE_21.jar.sig ClipCascade-Server-JRE_21.jar
```

- Optionally attach an SBOM produced in CI (`sbom-server.cdx.json`) next to the artifact.

## Desktop (Windows / macOS / Linux)

### Windows
- Use an Authenticode certificate (EV recommended for SmartScreen).
- Sign the PyInstaller/exe output with `signtool` after the build.
- Timestamp with a trusted TSA.

### macOS
- Sign with a Developer ID Application certificate.
- Notarize with Apple Notary Service.
- Staple the notarization ticket to the `.app` / `.dmg`.

### Linux
- Publish a detached `sha256sum` and optionally a GPG signature of the wheel/tarball:

```bash
sha256sum clipcascade-*.whl > SHA256SUMS
gpg --detach-sign --armor SHA256SUMS
```

## Android

- Use a dedicated upload keystore (never commit keystores).
- Local builds read the signing settings as Gradle properties, under the names
  `android/app/build.gradle` uses. Put them in `~/.gradle/gradle.properties`, never in the
  repository, then run `./gradlew assembleRelease` in `ClipCascade_Mobile/src/android`:

```properties
MYAPP_UPLOAD_STORE_FILE=/absolute/path/to/upload.keystore
MYAPP_UPLOAD_STORE_PASSWORD=...
MYAPP_UPLOAD_KEY_ALIAS=...
MYAPP_UPLOAD_KEY_PASSWORD=...
```

- Without these properties the release APK is not signed. `./gradlew assembleRelease
  -PsignReleaseWithDebugKey=true` signs it with the debug key instead, which is what CI checks.
  That key is React Native's template debug key, which is public: anyone could sign an "update"
  with it that Android would install over such an APK, keeping the app's data and stored
  secrets. Use such an APK only for testing; never hand it to anyone.
- For Play Store, enroll in Play App Signing and upload an AAB.
- For sideload APKs, publish the APK + SHA-256 checksum.

## iOS

- Sign with an Apple Distribution certificate and provisioning profile.
- Archive via Xcode / `xcodebuild` and notarize if distributing outside the App Store.

## Provenance

CI can emit:

- CycloneDX SBOM for the server JAR (`syft` / Maven CycloneDX plugin)
- GitHub Actions provenance via `actions/attest-build-provenance` on release tags

Operators should verify digests before deploying production self-host instances.
