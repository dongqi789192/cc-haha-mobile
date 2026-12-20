# cc-haha Mobile

Run the cc-haha server **locally on an Android phone** and connect the same app to `127.0.0.1` on that device. No desktop computer needs to be online first, and no LAN or tunnel is required.

This repository adds a complete on-device runtime pipeline to the cc-haha mobile client while keeping the original remote-client workflow for connecting to another computer.

## Mobile Features

- **One-tap local launch**: tap “Run on this phone” on the welcome screen. The app prepares the runtime, starts the local cc-haha server, verifies the connection, and enters the home screen.
- **Self-contained loopback setup**: the phone is both client and server. The local host uses the fixed id `local` and talks over loopback only.
- **Bundled Linux runtime**: optional APK builds include Ubuntu Base 24.04.5, Bun 1.4.3, a pruned cc-haha server tree, target-architecture production dependencies (sharp, ripgrep, git, tzdata), and Termux `proot` / `libtalloc` / `libandroid-shmem`.
- **Install once, reuse afterwards**: the first launch verifies the archive SHA-256 and unpacks the rootfs; later launches reuse it while the runtime version is unchanged.
- **Preserve data across upgrades**: when a new runtime replaces the old one, the previous `/root` directory is carried over.
- **Stable local connection**: picks an available loopback port (default `3456`) and persists a bearer token. If the port or token changes, the saved `local` host record is refreshed automatically.
- **Foreground recovery**: after returning to the foreground or process recreation, the app tries to restart the saved local server. Failures leave the local host offline without blocking other hosts.
- **Remote hosts still supported**: scanning a QR code or entering a URL for another computer continues to work.
- **Normal builds unchanged**: only Android builds with `CC_HAHA_LOCAL_RUNTIME=1` bundle the runtime and expose the local entry. iOS, H5, and regular APKs keep their previous behavior.

## Architecture

```text
┌──────────────────────────────────────────────────────────────┐
│ Expo / React Native UI                                      │
│  Welcome / index.tsx → AppContext → HostRepository           │
│  core/localRuntime.ts → state/localRuntime.ts                │
└──────────────────────────┬───────────────────────────────────┘
                           │ status() / start() / stop()
┌──────────────────────────▼───────────────────────────────────┐
│ Local Expo native module cchaha-local-runtime (Kotlin)       │
│  ├─ RuntimeInstaller: manifest, SHA-256, xz/tar, tree swap   │
│  └─ RuntimeManager: port/token/DNS, proot, health, stop      │
└──────────────────────────┬───────────────────────────────────┘
                           │ ProcessBuilder + manifest template
┌──────────────────────────▼───────────────────────────────────┐
│ Termux proot (APK jniLibs)                                   │
│  └─ Ubuntu rootfs (filesDir/local-runtime/rootfs)            │
│      └─ Bun → /opt/cc-haha/bin/claude-haha server            │
│          └─ cc-haha server @ http://127.0.0.1:<port>         │
└──────────────────────────────────────────────────────────────┘
```

### Launch Flow

1. The user taps “Run on this phone”; the JS controller calls the native `start()` function.
2. `RuntimeInstaller` reads `assets/runtime/manifest.json` and checks `runtimeVersion` to decide whether extraction is needed.
3. On first install or upgrade, it verifies the SHA-256 of `rootfs-<abi>.tar.xz`, extracts into a staging directory, swaps the tree in after completion, and preserves the previous `/root`.
4. `RuntimeManager` writes the current Android network DNS into the rootfs, selects a loopback port, and loads or creates the persistent token.
5. Using the launch template and placeholder expansion from `manifest.json`, it starts `libproot.so` through `ProcessBuilder`, enters the Ubuntu rootfs, and runs:
   `claude-haha server start --host 127.0.0.1 --port <port> --no-adapters`.
6. It polls `/health`, enables an H5 access token via `/api/h5-access/enable`, verifies it through `/api/h5-access/verify`, and returns `{ baseUrl, token, port }`.
7. JS saves the `local` host (`http://127.0.0.1:<port>`) and credential, then opens the home screen.

### Build Pipeline

```text
mobile/runtime/build-runtime.sh
        │
        ├─ download & verify Ubuntu Base / Bun / Termux packages / ripgrep
        ├─ install production deps for the target ABI and prune sharp
        ├─ assemble rootfs and /opt/cc-haha
        ├─ patch dynamic dependencies of libproot / libtalloc
        └─ write runtime/out/<abi>/
             ├─ assets/runtime/manifest.json
             ├─ assets/runtime/rootfs-<abi>.tar.xz
             └─ jniLibs/<abi>/libproot*.so

mobile/runtime/build-apk.sh
        │
        ├─ export CC_HAHA_LOCAL_RUNTIME=1
        ├─ expo prebuild --platform android --clean
        │    └─ plugins/withLocalRuntime.js injects assets / jniLibs /
        │       minSdk 26 / targetSdk 28 / useLegacyPackaging / noCompress
        └─ Gradle :app:assembleRelease (single target ABI)
```

`plugins/withLocalRuntime.js` is a no-op unless `CC_HAHA_LOCAL_RUNTIME=1`. When enabled, it records the ABI in Expo `extra.ccHahaLocalRuntime`. The UI combines that flag with the presence of the native module, so a regular APK never shows the local-run entry. `build-apk.sh` exports the flag for both prebuild and Gradle because `expo-constants` re-evaluates `app.config.ts` during the Gradle build.

## Layout

```text
mobile/
├─ runtime/
│  ├─ build-runtime.sh              # build the phone Linux runtime
│  ├─ build-apk.sh                  # build the Android APK with runtime assets
│  ├─ lib/build_runtime.py          # cross-ABI assembly, hashes, manifest
│  ├─ tests/test_build_runtime.py   # runtime builder unit tests
│  └─ out/<abi>/                    # generated artifacts (gitignored)
├─ plugins/
│  ├─ withLocalRuntime.js           # Expo config plugin
│  └─ localRuntimeBuildConfig.test.ts
├─ modules/cchaha-local-runtime/
│  ├─ index.ts                      # JS exports and native types
│  └─ android/.../localruntime/
│     ├─ LocalRuntimeModule.kt      # Expo Module entry
│     ├─ LocalRuntimeManifest.kt    # manifest parsing and placeholders
│     ├─ RuntimeInstaller.kt        # verify, unpack, upgrade, keep /root
│     └─ RuntimeManager.kt          # proot process, port, token, probes
└─ src/
   ├─ core/localRuntime.ts          # pure controller and host model
   ├─ core/localRuntime.test.ts
   ├─ state/localRuntime.ts         # Expo/platform binding
   ├─ state/AppContext.tsx          # host state and foreground recovery
   ├─ state/storage.ts              # HostRepository.put
   ├─ app/index.tsx                 # local launch, verify, navigate
   └─ ui/home/Welcome.tsx           # "Run on this phone" entry
```

## Build

Requirements: Bun, Python 3.10+, `zstd`, network access for pinned runtime artifacts; building the APK additionally needs JDK and Android SDK (`ANDROID_HOME` or `ANDROID_SDK_ROOT`).

```bash
cd mobile

# 1. Build only the runtime (arm64-v8a by default; x86_64 is also supported)
bash runtime/build-runtime.sh arm64-v8a

# 2. Build a release APK using the existing runtime
bash runtime/build-apk.sh --skip-runtime

# Or build runtime and APK in one command
bash runtime/build-apk.sh

# Options
bash runtime/build-apk.sh --rebuild-runtime
bash runtime/build-apk.sh --abi x86_64 --skip-runtime
bash runtime/build-apk.sh --debug
```

Package scripts are also available:

```bash
cd mobile
bun run runtime:build
bun run apk:local -- --skip-runtime
```

Generated runtime files live under `mobile/runtime/out/<abi>/` and are not committed.

## Tests

```bash
cd mobile && bun test src/core/localRuntime.test.ts plugins/localRuntimeBuildConfig.test.ts src/state/storage.test.ts
python3 -m unittest discover -s mobile/runtime/tests
```

## Limitations

- Local execution is Android-only (`arm64-v8a` / `x86_64`); iOS, H5, Expo Go, and regular APKs remain remote clients or web clients.
- The first launch extracts about 400 MB of files; reserve around 600 MB of free storage.
- The runtime ships inside the APK and is not updated over the air. Replacing it re-extracts the rootfs and keeps `/root`.
- Settings currently has no model API key / login UI; configure credentials in `/root/.claude` inside the rootfs or via the launch environment before dispatching tasks.
- The local server lives with the app process and has no separate foreground service. Reopening the app restarts it when possible; long-running background tasks need the app to remain alive.
- The local server listens only on `127.0.0.1`; uninstalling the app removes both the rootfs and the local token.
