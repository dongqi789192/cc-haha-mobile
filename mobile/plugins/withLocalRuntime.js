const { existsSync, readFileSync } = require('node:fs')
const { join, resolve } = require('node:path')
const { withAppBuildGradle } = require('expo/config-plugins')

const BEGIN = '// cc-haha: local runtime (begin)'
const END = '// cc-haha: local runtime (end)'
const DEFAULT_ABI = 'arm64-v8a'
const SUPPORTED_ABIS = ['arm64-v8a', 'x86_64']
const JNI_LIBS = [
  'libproot.so',
  'libproot-loader.so',
  'libtalloc.so',
  'libandroid-shmem.so',
]

function runtimeLayout(root, abi) {
  const dir = join(root, 'runtime', 'out', abi)
  const assets = join(dir, 'assets')
  const runtimeAssets = join(assets, 'runtime')
  const jniLibs = join(dir, 'jniLibs', abi)
  return { dir, assets, runtimeAssets, jniLibs }
}

function assertRuntimeBuilt(root, abi) {
  if (!SUPPORTED_ABIS.includes(abi)) {
    throw new Error(`withLocalRuntime: unsupported ABI ${abi}`)
  }
  const layout = runtimeLayout(root, abi)
  const manifestPath = join(layout.runtimeAssets, 'manifest.json')
  if (!existsSync(manifestPath)) {
    throw new Error(
      `本地运行时尚未构建（缺少 runtime/out/${abi}/assets/runtime/manifest.json）。` +
        `请先在 mobile/ 运行 bash runtime/build-runtime.sh ${abi}`
    )
  }
  let manifest
  try {
    manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
  } catch {
    throw new Error(`withLocalRuntime: ${manifestPath} 不是有效的 JSON`)
  }
  const archive = join(layout.runtimeAssets, manifest.archive || '')
  if (!manifest.archive || !existsSync(archive)) {
    throw new Error(
      `本地运行时归档缺失：${archive}。请重新运行 bash runtime/build-runtime.sh ${abi}`
    )
  }
  for (const name of JNI_LIBS) {
    if (!existsSync(join(layout.jniLibs, name))) {
      throw new Error(
        `本地运行时缺少 ${name}（${layout.jniLibs}）。请重新运行 bash runtime/build-runtime.sh ${abi}`
      )
    }
  }
  return { abi, manifest, layout }
}

function localRuntimeGradleBlock(abi) {
  return `${BEGIN}
android {
  defaultConfig {
    minSdk = 26
    targetSdk = 28
    ndk {
      abiFilters.clear()
      abiFilters.add("${abi}")
    }
  }
  sourceSets {
    getByName("main") {
      assets.srcDir(rootProject.file("../runtime/out/${abi}/assets"))
      jniLibs.srcDir(rootProject.file("../runtime/out/${abi}/jniLibs"))
    }
  }
  packaging {
    jniLibs {
      useLegacyPackaging = true
      keepDebugSymbols.addAll([
        "**/libproot.so",
        "**/libproot-loader.so",
        "**/libtalloc.so",
        "**/libandroid-shmem.so"
      ])
    }
  }
  androidResources {
    noCompress.addAll(["xz", "tar"])
  }
}
${END}`
}

function stripLocalRuntimeBlock(source) {
  const pattern = /\n?\/\/ cc-haha: local runtime \(begin\)[\s\S]*?\/\/ cc-haha: local runtime \(end\)\n?/g
  return source.replace(pattern, '\n')
}

function injectLocalRuntime(source, abi) {
  if (typeof source !== 'string' || !source.trim()) {
    throw new Error('withLocalRuntime: Android app build.gradle is empty')
  }
  const appliesAndroidApp =
    /id\s*\(?\s*['"]com\.android\.application['"]\s*\)?/.test(source) ||
    /apply\s+plugin\s*:\s*['"]com\.android\.application['"]/.test(source)
  if (!appliesAndroidApp) {
    throw new Error('withLocalRuntime: unrecognized Expo Android build.gradle template')
  }
  const base = stripLocalRuntimeBlock(source).replace(/\s*$/, '')
  return `${base}\n\n${localRuntimeGradleBlock(abi)}\n`
}

function withLocalRuntime(config, options = {}) {
  const environment = options.environment ?? process.env
  if (environment.CC_HAHA_LOCAL_RUNTIME !== '1') return config
  const root = options.root ?? resolve(__dirname, '..')
  const abi = options.abi ?? environment.CC_HAHA_LOCAL_RUNTIME_ABI ?? DEFAULT_ABI
  assertRuntimeBuilt(root, abi)
  const configured = {
    ...config,
    extra: {
      ...config.extra,
      ccHahaLocalRuntime: { abi },
    },
  }
  return withAppBuildGradle(configured, (mod) => {
    if (mod.modResults.language !== 'groovy') {
      throw new Error(
        `withLocalRuntime: only the Expo Groovy Android template is supported (got ${mod.modResults.language})`
      )
    }
    mod.modResults.contents = injectLocalRuntime(mod.modResults.contents, abi)
    return mod
  })
}

module.exports = withLocalRuntime
module.exports.DEFAULT_ABI = DEFAULT_ABI
module.exports.SUPPORTED_ABIS = SUPPORTED_ABIS
module.exports.runtimeLayout = runtimeLayout
module.exports.assertRuntimeBuilt = assertRuntimeBuilt
module.exports.localRuntimeGradleBlock = localRuntimeGradleBlock
module.exports.injectLocalRuntime = injectLocalRuntime
module.exports.stripLocalRuntimeBlock = stripLocalRuntimeBlock
