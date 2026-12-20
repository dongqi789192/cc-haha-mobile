import Constants from 'expo-constants'
import { Platform } from 'react-native'
import NativeRuntime from '../../modules/cchaha-local-runtime'
import { createLocalRuntimeController } from '../core/localRuntime'

export const localRuntime = createLocalRuntimeController({
  module: () => (Platform.OS === 'android' ? NativeRuntime : null),
  extra: () => Constants.expoConfig?.extra,
})

export type { LocalRuntimeConnection } from '../core/localRuntime'
export { LOCAL_HOST_ID, LOCAL_HOST_NAME, localHostFromConnection } from '../core/localRuntime'
