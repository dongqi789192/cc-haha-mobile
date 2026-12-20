import { requireOptionalNativeModule } from 'expo'

export type LocalRuntimeStatus = {
  supported: boolean
  /** The current APK contains the bundled rootfs assets. */
  bundled: boolean
  installed: boolean
  running: boolean
  version: string | null
  baseUrl: string | null
  port: number | null
  error: string | null
}

export type LocalRuntimeConnection = {
  baseUrl: string
  token: string
  port: number
  runtimeVersion: string
}

export type CCHahaLocalRuntimeModule = {
  status(): Promise<LocalRuntimeStatus>
  start(): Promise<LocalRuntimeConnection>
  stop(): Promise<void>
}

/**
 * Android only; `null` on iOS, web/H5 and builds where the module is not linked.
 * A linked module can still report `bundled: false` when the APK was built
 * without the runtime assets.
 */
export default requireOptionalNativeModule<CCHahaLocalRuntimeModule>('CCHahaLocalRuntime')
