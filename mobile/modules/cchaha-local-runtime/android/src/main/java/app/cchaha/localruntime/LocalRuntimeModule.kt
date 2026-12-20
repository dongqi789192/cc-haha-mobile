package app.cchaha.localruntime

import android.content.Context
import expo.modules.kotlin.exception.CodedException
import expo.modules.kotlin.exception.Exceptions
import expo.modules.kotlin.functions.Coroutine
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

class LocalRuntimeModule : Module() {
  private val context: Context
    get() = appContext.reactContext?.applicationContext ?: throw Exceptions.ReactContextLost()

  private val manager: RuntimeManager by lazy { RuntimeManager(context) }

  override fun definition() = ModuleDefinition {
    Name("CCHahaLocalRuntime")

    AsyncFunction("status") Coroutine { ->
      withContext(Dispatchers.IO) {
        manager.status()
      }
    }

    AsyncFunction("start") Coroutine { ->
      withContext(Dispatchers.IO) {
        try {
          manager.start()
        } catch (error: LocalRuntimeException) {
          throw CodedException("LOCAL_RUNTIME_FAILED", error.message, error)
        } catch (error: Exception) {
          throw CodedException(
            "LOCAL_RUNTIME_FAILED",
            error.message ?: "本机运行时启动失败",
            error
          )
        }
      }
    }

    AsyncFunction("stop") Coroutine { ->
      withContext(Dispatchers.IO) {
        manager.stop()
      }
    }
  }
}
