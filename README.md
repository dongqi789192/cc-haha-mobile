# cc-haha 手机版

在 Android 手机上**本地运行 cc-haha 服务**，并用同一款 App 连接这台手机上的 `127.0.0.1`。不需要先在电脑上启动服务，也不依赖局域网或公网穿透。

这个仓库在 cc-haha 移动端的基础上增加了「内置 Linux 运行时 + 本地启动服务」的完整链路，同时保留原本连接其他电脑的远程客户端能力。

## 手机版功能

- **一键在本机运行**：欢迎页点击「在这台手机上运行」，App 会准备运行时、启动本地 cc-haha 服务、校验连接并自动进入首页。
- **单机闭环**：手机既是客户端也是服务端，本机主机固定标识为 `local`，通过回环地址访问，不暴露到局域网。
- **内置运行时**：APK 可选打包 Ubuntu Base 24.04.5、Bun 1.4.3、裁剪后的 cc-haha 服务端、目标架构生产依赖（sharp、ripgrep、git、tzdata）以及 Termux `proot` / `libtalloc` / `libandroid-shmem`。
- **首次安装、后续秒开**：首次启动校验归档 SHA-256 并解压 rootfs；运行时版本未变化时直接复用，不再重复解压。
- **升级保留数据**：重建并升级运行时时，会保留旧 rootfs 中的 `/root` 目录（会话、配置等本机数据），再切换新运行时。
- **稳定的本机连接**：自动选择可用回环端口（默认 `3456`），首次生成持久化访问令牌；端口或令牌变化时自动刷新已保存的 `local` 主机记录。
- **前台自动恢复**：App 从后台回到前台或进程重建后，会尝试重新拉起之前保存的本机服务；启动失败时保持离线状态，不阻塞其他远程主机。
- **两种连接方式并存**：除本机模式外，仍可通过扫码或手动地址连接其他 cc-haha 电脑。
- **普通构建不受影响**：只有设置 `CC_HAHA_LOCAL_RUNTIME=1` 的 Android 构建会打入运行时并展示本机入口；iOS、H5 与普通 APK 保持原行为。

## 架构

```text
┌──────────────────────────────────────────────────────────────┐
│ Expo / React Native 界面层                                   │
│  Welcome / index.tsx → AppContext → HostRepository           │
│  core/localRuntime.ts → state/localRuntime.ts                │
└──────────────────────────┬───────────────────────────────────┘
                           │ status() / start() / stop()
┌──────────────────────────▼───────────────────────────────────┐
│ 本地 Expo 原生模块 cchaha-local-runtime（Kotlin）             │
│  ├─ RuntimeInstaller：清单校验、SHA-256、xz/tar 解压、目录切换 │
│  └─ RuntimeManager：端口/令牌/DNS、proot 进程、健康检查、停止  │
└──────────────────────────┬───────────────────────────────────┘
                           │ ProcessBuilder + manifest 启动模板
┌──────────────────────────▼───────────────────────────────────┐
│ Termux proot（APK jniLibs）                                  │
│  └─ Ubuntu rootfs（filesDir/local-runtime/rootfs）           │
│      └─ Bun → /opt/cc-haha/bin/claude-haha server            │
│          └─ cc-haha server @ http://127.0.0.1:<port>         │
└──────────────────────────────────────────────────────────────┘
```

### 启动流程

1. 用户在欢迎页点击「在这台手机上运行」，JS 控制器调用原生模块 `start()`。
2. `RuntimeInstaller` 读取 APK 内的 `assets/runtime/manifest.json`，按 `runtimeVersion` 判断是否需要解压。
3. 首次启动或升级时，校验 `rootfs-<abi>.tar.xz` 的 SHA-256，解压到临时 staging 目录，完整后再切换到正式 rootfs，并保留旧 `/root`。
4. `RuntimeManager` 读取 Android 当前网络的 DNS 写入 rootfs，选择回环端口，读取或生成持久化令牌。
5. 按 `manifest.json` 中的参数与占位符，通过 `ProcessBuilder` 启动 `libproot.so`，进入 Ubuntu rootfs 并以 Bun 启动：
   `claude-haha server start --host 127.0.0.1 --port <port> --no-adapters`。
6. 轮询 `/health`，再通过 `/api/h5-access/enable` 换取移动端 H5 访问令牌，并用 `/api/h5-access/verify` 校验后返回 `{ baseUrl, token, port }`。
7. JS 将 `local` 主机（`http://127.0.0.1:<port>`）与凭据写入主机仓库并进入首页；后续连接复用同一主机标识。

### 构建链路

```text
mobile/runtime/build-runtime.sh
        │
        ├─ 下载并校验 Ubuntu Base / Bun / Termux 软件包 / ripgrep / Ubuntu extras
        ├─ 以目标架构安装生产依赖并裁剪 sharp 平台包
        ├─ 组装 rootfs 与 /opt/cc-haha 服务端
        ├─ 修补 libproot / libtalloc 动态依赖
        └─ 输出 runtime/out/<abi>/
             ├─ assets/runtime/manifest.json
             ├─ assets/runtime/rootfs-<abi>.tar.xz
             └─ jniLibs/<abi>/libproot*.so 等

mobile/runtime/build-apk.sh
        │
        ├─ 导出 CC_HAHA_LOCAL_RUNTIME=1
        ├─ expo prebuild --platform android --clean
        │    └─ plugins/withLocalRuntime.js 注入 assets / jniLibs /
        │       minSdk 26 / targetSdk 28 / useLegacyPackaging / noCompress
        └─ Gradle :app:assembleRelease（仅目标 ABI）
```

配置插件 `plugins/withLocalRuntime.js` 只在 `CC_HAHA_LOCAL_RUNTIME=1` 时生效，并把 ABI 写入 Expo `extra.ccHahaLocalRuntime`。界面通过该标记与原生模块是否存在决定是否展示本机入口，因此普通 APK 即使链接了原生模块也不会暴露本机运行按钮。`build-apk.sh` 会在 prebuild 和 Gradle 阶段都注入该环境变量，确保 Gradle 内重新读取 `app.config.ts` 时能保留标记与资源注入。

## 目录结构

```text
mobile/
├─ runtime/
│  ├─ build-runtime.sh              # 构建手机端 Linux 运行时
│  ├─ build-apk.sh                  # 构建包含运行时的 Android APK
│  ├─ lib/build_runtime.py          # 跨架构打包、校验与 manifest 生成
│  ├─ tests/test_build_runtime.py   # 运行时脚本单元测试
│  └─ out/<abi>/                    # 构建产物（不入库）
├─ plugins/
│  ├─ withLocalRuntime.js           # Expo 配置插件：Gradle 与 extra 注入
│  └─ localRuntimeBuildConfig.test.ts
├─ modules/cchaha-local-runtime/
│  ├─ index.ts                      # JS 侧原生模块类型与导出
│  └─ android/.../localruntime/
│     ├─ LocalRuntimeModule.kt      # Expo Module 入口
│     ├─ LocalRuntimeManifest.kt    # 启动清单解析与占位符展开
│     ├─ RuntimeInstaller.kt        # 运行时校验、解压、升级与数据保留
│     └─ RuntimeManager.kt          # proot 进程、端口、令牌、健康检查
└─ src/
   ├─ core/localRuntime.ts          # 本机控制器与主机模型（可测试）
   ├─ core/localRuntime.test.ts
   ├─ state/localRuntime.ts         # Expo/平台环境绑定
   ├─ state/AppContext.tsx          # 主机状态与前台自动恢复
   ├─ state/storage.ts              # HostRepository.put（新增或更新本机主机）
   ├─ app/index.tsx                 # 本机启动、验证并进入首页
   └─ ui/home/Welcome.tsx           # 「在这台手机上运行」入口
```

## 快速构建

环境要求：Bun、Python 3.10+、`zstd`、网络（下载固定版本的运行时组件）；构建 APK 另需 JDK 与 Android SDK（`ANDROID_HOME` 或 `ANDROID_SDK_ROOT`）。

```bash
cd mobile

# 1. 只构建运行时（默认 arm64-v8a，也支持 x86_64）
bash runtime/build-runtime.sh arm64-v8a

# 2. 构建包含运行时的 Release APK（复用已构建运行时）
bash runtime/build-apk.sh --skip-runtime

# 一步完成构建运行时 + APK
bash runtime/build-apk.sh

# 其他选项
bash runtime/build-apk.sh --rebuild-runtime
bash runtime/build-apk.sh --abi x86_64 --skip-runtime
bash runtime/build-apk.sh --debug
```

也可以使用 `package.json` 中的脚本：

```bash
cd mobile
bun run runtime:build
bun run apk:local -- --skip-runtime
```

运行时产物位于 `mobile/runtime/out/<abi>/`，包含 `manifest.json`、`rootfs-<abi>.tar.xz` 和 `jniLibs`，默认不提交到 Git。

## 测试

```bash
# 移动端单元测试
cd mobile && bun test src/core/localRuntime.test.ts plugins/localRuntimeBuildConfig.test.ts src/state/storage.test.ts

# 运行时构建脚本单元测试
python3 -m unittest discover -s mobile/runtime/tests
```

## 当前限制

- 仅支持 Android 本地运行（`arm64-v8a` / `x86_64`）；iOS、H5、Expo Go 与普通 APK 只作为远程客户端或网页端使用。
- 首次启动需要解压约 400MB 内容，建议预留约 600MB 可用空间。
- 运行时随 APK 分发，不做 OTA 热更新；升级运行时版本会重新解压并保留 `/root` 数据。
- 设置页暂未提供模型 API Key / 登录入口，需要先在 rootfs 的 `/root/.claude` 或启动环境中完成凭据配置，再派发任务。
- 本机服务当前随 App 进程存活，没有独立前台服务；App 被系统完全杀掉后重新打开会尝试自动拉起，长时间后台执行任务时需保持 App 在前台或由系统保留进程。
- 本机服务仅监听 `127.0.0.1`，卸载 App 会同时删除 rootfs 与本地访问令牌。
