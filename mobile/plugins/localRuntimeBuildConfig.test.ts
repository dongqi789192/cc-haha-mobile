import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, expect, test } from 'bun:test'

const plugin = require('./withLocalRuntime')
const buildGradle = `
plugins {
  id("com.android.application")
}

android {
  namespace "app.cchaha.mobile"
}
`

function fakeRuntime(root: string, abi: string) {
  const runtimeAssets = join(root, 'runtime', 'out', abi, 'assets', 'runtime')
  const jniLibs = join(root, 'runtime', 'out', abi, 'jniLibs', abi)
  mkdirSync(runtimeAssets, { recursive: true })
  mkdirSync(jniLibs, { recursive: true })
  writeFileSync(
    join(runtimeAssets, 'manifest.json'),
    JSON.stringify({ runtimeVersion: 'fixture', archive: `rootfs-${abi}.tar.xz` })
  )
  writeFileSync(join(runtimeAssets, `rootfs-${abi}.tar.xz`), 'fixture')
  for (const name of ['libproot.so', 'libproot-loader.so', 'libtalloc.so', 'libandroid-shmem.so']) {
    writeFileSync(join(jniLibs, name), 'fixture')
  }
}

describe('local runtime config plugin', () => {
  test('is a no-op unless CC_HAHA_LOCAL_RUNTIME=1', () => {
    const config = { name: 'cc-haha', slug: 'cc-haha' }
    expect(plugin(config, { environment: {} })).toBe(config)
    expect(
      plugin(config, {
        environment: { CC_HAHA_LOCAL_RUNTIME: '0' },
        root: '/nonexistent',
      })
    ).toBe(config)
  })

  test('fails clearly when the runtime bundle has not been built', () => {
    const root = mkdtempSync(join(tmpdir(), 'mobile-local-runtime-missing-'))
    try {
      expect(() => plugin.assertRuntimeBuilt(root, 'arm64-v8a')).toThrow(
        'bash runtime/build-runtime.sh arm64-v8a'
      )
      expect(() => plugin.assertRuntimeBuilt(root, 'riscv64')).toThrow('unsupported ABI')
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  test('validates the manifest, archive and all proot jniLibs', () => {
    const root = mkdtempSync(join(tmpdir(), 'mobile-local-runtime-'))
    try {
      fakeRuntime(root, 'arm64-v8a')
      const resolved = plugin.assertRuntimeBuilt(root, 'arm64-v8a')
      expect(resolved.manifest.runtimeVersion).toBe('fixture')
      expect(resolved.layout.jniLibs).toBe(
        join(root, 'runtime', 'out', 'arm64-v8a', 'jniLibs', 'arm64-v8a')
      )
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  test('injects a single idempotent Gradle block for the bundled runtime', () => {
    const once = plugin.injectLocalRuntime(buildGradle, 'arm64-v8a')
    const twice = plugin.injectLocalRuntime(once, 'arm64-v8a')
    expect(twice).toBe(once)
    expect(once).toContain('// cc-haha: local runtime (begin)')
    expect(once).toContain('minSdk = 26')
    expect(once).toContain('targetSdk = 28')
    expect(once).toContain('abiFilters.add("arm64-v8a")')
    expect(once).toContain('assets.srcDir(rootProject.file("../runtime/out/arm64-v8a/assets"))')
    expect(once).toContain('jniLibs.srcDir(rootProject.file("../runtime/out/arm64-v8a/jniLibs"))')
    expect(once).toContain('useLegacyPackaging = true')
    expect(once).toContain('noCompress.addAll(["xz", "tar"])')
    expect(once).toContain('"**/libproot.so"')
    expect(once).toContain('"**/libandroid-shmem.so"')
    expect(plugin.stripLocalRuntimeBlock(twice).trim()).toBe(buildGradle.trim())
  })

  test('runs the Android mod and records the ABI in Expo extra when enabled', () => {
    const root = mkdtempSync(join(tmpdir(), 'mobile-local-runtime-enabled-'))
    try {
      fakeRuntime(root, 'arm64-v8a')
      const result = plugin(
        { name: 'cc-haha', slug: 'cc-haha' },
        {
          environment: { CC_HAHA_LOCAL_RUNTIME: '1' },
          root,
        }
      )
      expect(result.extra.ccHahaLocalRuntime).toEqual({ abi: 'arm64-v8a' })
      expect(result.mods).toBeDefined()
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })
})
