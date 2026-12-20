package app.cchaha.localruntime

import org.json.JSONObject

/** Launch description stored in assets/runtime/manifest.json by runtime/build-runtime.sh. */
class LocalRuntimeManifest(
  val schema: Int,
  val runtimeVersion: String,
  val abi: String,
  val archive: String,
  val archiveSha256: String,
  val uncompressedBytes: Long,
  val launchArgv: List<String>,
  val launchEnv: Map<String, String>,
  val healthPath: String,
  val verifyPath: String,
  val tokenEnv: String,
) {
  companion object {
    fun parse(raw: String): LocalRuntimeManifest {
      val json = JSONObject(raw)
      val launch = json.getJSONObject("launch")
      val health = json.optJSONObject("health")
      val argv = launch.getJSONArray("argv")
      val launchArgv = ArrayList<String>(argv.length())
      for (index in 0 until argv.length()) {
        launchArgv.add(argv.getString(index))
      }
      val envJson = launch.getJSONObject("env")
      val launchEnv = LinkedHashMap<String, String>()
      for (key in envJson.keys()) {
        launchEnv[key] = envJson.getString(key)
      }
      val schema = json.optInt("schema", 1)
      if (schema != 1) throw LocalRuntimeException("本机运行时清单版本不受支持：$schema")
      val runtimeVersion = json.optString("runtimeVersion").trim()
      val archive = json.optString("archive").trim()
      if (runtimeVersion.isEmpty() || archive.isEmpty() || launchArgv.isEmpty()) {
        throw LocalRuntimeException("本机运行时清单不完整")
      }
      return LocalRuntimeManifest(
        schema = schema,
        runtimeVersion = runtimeVersion,
        abi = json.optString("abi").trim(),
        archive = archive,
        archiveSha256 = json.optString("archiveSha256").trim(),
        uncompressedBytes = json.optLong("uncompressedBytes", 0L),
        launchArgv = launchArgv,
        launchEnv = launchEnv,
        healthPath = health?.optString("path")?.takeIf { it.isNotBlank() } ?: "/health",
        verifyPath = health?.optString("verifyPath")?.takeIf { it.isNotBlank() } ?: "/api/h5-access/verify",
        tokenEnv = health?.optString("tokenEnv")?.takeIf { it.isNotBlank() } ?: "CC_HAHA_LOCAL_ACCESS_TOKEN",
      )
    }
  }
}

class LocalRuntimeException(message: String, cause: Throwable? = null) : Exception(message, cause)

internal fun expandPlaceholders(value: String, variables: Map<String, String>): String {
  var result = value
  for ((key, replacement) in variables) {
    result = result.replace(key, replacement)
  }
  return result
}
