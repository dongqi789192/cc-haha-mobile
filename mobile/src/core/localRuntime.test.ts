import { describe, expect, test } from 'bun:test'
import {
  createLocalRuntimeController,
  LOCAL_HOST_ID,
  LOCAL_HOST_NAME,
  localHostFromConnection,
  localRuntimeBuildAbi,
  type LocalRuntimeConnection,
  type LocalRuntimeNative,
} from './localRuntime'

const connection: LocalRuntimeConnection = {
  baseUrl: 'http://127.0.0.1:3456',
  token: 'fixture-loopback-token',
  port: 3456,
  runtimeVersion: 'cc-haha-0.1.11-arm64-v8a-fixture',
}

describe('local runtime build metadata', () => {
  test('reads only the Expo config marker written by the local runtime plugin', () => {
    expect(localRuntimeBuildAbi(undefined)).toBeNull()
    expect(localRuntimeBuildAbi({})).toBeNull()
    expect(localRuntimeBuildAbi({ ccHahaLocalRuntime: {} })).toBeNull()
    expect(localRuntimeBuildAbi({ ccHahaLocalRuntime: { abi: '' } })).toBeNull()
    expect(localRuntimeBuildAbi({ ccHahaLocalRuntime: { abi: 'arm64-v8a' } })).toBe('arm64-v8a')
  })

  test('models the phone itself as a fixed-id loopback LAN host', () => {
    expect(localHostFromConnection(connection)).toEqual({
      id: LOCAL_HOST_ID,
      name: LOCAL_HOST_NAME,
      url: connection.baseUrl,
      auth: 'lan',
    })
  })
})

describe('local runtime controller', () => {
  test('stays unavailable without the build marker or native module', async () => {
    const noMarker = createLocalRuntimeController({
      module: () => ({ start: async () => connection }),
      extra: () => ({}),
    })
    expect(noMarker.available()).toBe(false)
    await expect(noMarker.start()).rejects.toThrow('不包含本机运行时')
    expect(await noMarker.ensure()).toBeNull()

    const noModule = createLocalRuntimeController({
      module: () => null,
      extra: () => ({ ccHahaLocalRuntime: { abi: 'arm64-v8a' } }),
    })
    expect(noModule.available()).toBe(false)
    expect(await noModule.ensure()).toBeNull()
  })

  test('starts the native runtime and shares one in-flight ensure', async () => {
    let starts = 0
    let release!: (value: LocalRuntimeConnection) => void
    const native: LocalRuntimeNative = {
      start: () => {
        starts += 1
        if (starts > 1) return Promise.resolve(connection)
        return new Promise((resolve) => {
          release = resolve
        })
      },
    }
    const controller = createLocalRuntimeController({
      module: () => native,
      extra: () => ({ ccHahaLocalRuntime: { abi: 'arm64-v8a' } }),
    })
    expect(controller.available()).toBe(true)
    const first = controller.ensure()
    const second = controller.ensure()
    expect(starts).toBe(1)
    release(connection)
    expect(await first).toEqual(connection)
    expect(await second).toEqual(connection)
    await controller.ensure()
    expect(starts).toBe(2)
  })

  test('keeps background failures offline and retries on the next ensure', async () => {
    let attempts = 0
    const native: LocalRuntimeNative = {
      start: async () => {
        attempts += 1
        if (attempts === 1) throw new Error('runtime unavailable')
        return connection
      },
    }
    const controller = createLocalRuntimeController({
      module: () => native,
      extra: () => ({ ccHahaLocalRuntime: { abi: 'arm64-v8a' } }),
    })
    expect(await controller.ensure()).toBeNull()
    expect(await controller.ensure()).toEqual(connection)
    expect(attempts).toBe(2)
  })
})
