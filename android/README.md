# JARVIS Ultimate Android companion

Native Android client for the optional PC ↔ phone channel. It is independent of
OpenUltron's Android/Tauri code and does not attempt to run Windows Pilot on the
phone.

## What is implemented

- `jarvis://pair` deep-link and manual pairing payload entry.
- AndroidX Security encrypted storage for the pairing token and offline queue.
- HKDF-SHA256 + AES-256-GCM wire format compatible with `jarvis.devices`.
- Authenticated registration, encrypted `chat` and read-only `status` commands,
  sync pull/push, emergency stop, and an ordered encrypted offline retry queue.
- Cleartext HTTP is permitted only for `127.0.0.1`/`localhost` during local
  development (for example through `adb reverse`). Remote pairing requires HTTPS
  or a trusted TLS VPN/reverse proxy.

The app is a companion/read channel. PC screen control, PC camera capture and
Windows functions remain on the PC. No accessibility service, notification
listener, VPN bypass, rooted exploit, or hidden system permission is used.

## Build an APK (not included in this repository)

Requirements: JDK 17, Android SDK Platform 35, and Gradle 8.7+ (or Android Studio
Ladybug or newer). From this directory:

```bash
gradle testDebugUnitTest assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk
```

Or open `android/` in Android Studio, select the `app` configuration, and choose
**Build → Build APK(s)**. `DeviceCryptoTest` contains a Python-generated
HKDF/AES-GCM known-answer vector and tamper tests. The sandbox used for the
Python changes has no Java, Android SDK or emulator, so no APK build, JVM test
execution or on-device test is claimed here.

## Pair with the PC

Start the PC channel before registering the phone. For a direct VPN/TLS listener:

```bash
uv run jarvis devices serve --host <vpn-interface-ip> \
  --ssl-cert /path/fullchain.pem --ssl-key /path/private-key.pem
uv run jarvis devices pair --base-url https://<vpn-or-tls-host>
```

For a local adb reverse tunnel, use `adb reverse tcp:8765 tcp:8765`, start the
server on `127.0.0.1`, and pair with `http://127.0.0.1:8765`. Do not use a phone's
own localhost as a substitute for the PC.

A TLS reverse proxy can instead front a loopback-only server. Set
`JARVIS_DEVICE_TRUST_PROXY=1` for that server process. By default only a loopback
proxy is trusted; for a remote proxy also set a comma-separated
`JARVIS_DEVICE_TRUSTED_PROXIES` allowlist. Never trust forwarding headers from
an arbitrary client.

Copy the displayed `jarvis://pair?...` payload into the Android app, or open it
as a deep link. The payload contains a secret; do not publish it. Then run:

```bash
uv run jarvis devices status
uv run jarvis devices permissions phone-... --commands --no-memory
```

Replace `phone-...` with the id shown by `devices status`. Read-only PC status
and emergency stop are available before command permission is granted. Chat and
other commands require `--commands`. Memory export is separately disabled until
`--memory`, and each fact additionally needs `jarvis devices grant`.

## Test limits

The Android sources have not been compiled or run on an emulator/device in this
environment. The Python device API, encryption round-trip, transport checks,
permission gates and idempotency have pytest coverage; Android UI, deep-link
behavior, JVM tests and APK install still require the build/test steps above.
