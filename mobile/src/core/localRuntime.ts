import type { Host } from './types'

export type LocalRuntimeConnection = {
  baseUrl: string
  token: string
  port: number
  runtimeVersion: string
}

export type LocalRuntimeNative = {
  start(): Promise<LocalRuntimeConnection>
}

export const LOCAL_HOST_ID = 'local'
export const LOCAL_HOST_NAME = '这台手机'

/** The Expo config plugin writes `ccHahaLocalRuntime` only for local-runtime builds. */
export function localRuntimeBuildAbi(extra: unknown): string | null {
  if (!extra || typeof extra !== 'object') return null
  const value = (extra as { ccHahaLocalRuntime?: unknown }).ccHahaLocalRuntime
  if (!value || typeof value !== 'object') return null
  const abi = (value as { abi?: unknown }).abi
  return typeof abi === 'string' && abi ? abi : null
}

export function localHostFromConnection(connection: { baseUrl: string }): Host {
  return {
    id: LOCAL_HOST_ID,
    name: LOCAL_HOST_NAME,
    url: connection.baseUrl,
    auth: 'lan',
  }
}

/** Pure controller so tests can inject the native module and Expo extra. */
export function createLocalRuntimeController(options: {
  module: () => LocalRuntimeNative | null
  extra: () => unknown
}) {
  let pending: Promise<LocalRuntimeConnection | null> | null = null

  const available = () => Boolean(localRuntimeBuildAbi(options.extra()) && options.module())

  const start = async () => {
    const native = options.module()
    if (!available() || !native) {
      throw new Error('这个安装包不包含本机运行时，请使用本地运行时构建脚本重新打包。')
    }
    return native.start()
  }

  /** Best-effort start for an already-saved local host; failures stay offline. */
  const ensure = () => {
    if (!available()) return Promise.resolve(null)
    if (!pending) {
      pending = start()
        .catch(() => null)
        .finally(() => {
          pending = null
        })
    }
    return pending
  }

  return { available, start, ensure }
}
