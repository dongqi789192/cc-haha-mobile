package app.cchaha.localruntime

import android.content.Context
import android.net.ConnectivityManager
import android.os.Build
import android.os.Process as AndroidProcess
import android.system.Os
import android.system.OsConstants
import android.util.Base64
import android.util.Log
import java.io.File
import java.io.InputStream
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.SecureRandom
import java.util.ArrayDeque
import java.util.TimeZone
import org.json.JSONObject

/** Owns the proot process that serves cc-haha on 127.0.0.1 inside the phone. */
class RuntimeManager(context: Context) {
  private val appContext = context.applicationContext
  private val installer = RuntimeInstaller(appContext)
  private val outputLock = Any()
  private val outputLines = ArrayDeque<String>()

  @Volatile
  private var process: Process? = null

  @Volatile
  private var runningPort: Int? = null

  @Volatile
  private var runningToken: String? = null

  @Volatile
  private var runningVersion: String? = null

  @Volatile
  private var lastError: String? = null

  fun status(): Map<String, Any?> {
    val manifest = try {
      installer.loadManifest()
    } catch (error: Exception) {
      lastError = error.message
      null
    }
    val current = process
    val alive = current?.isAlive == true
    val port = runningPort
    val installed = manifest != null && installer.isCurrent(manifest)
    return mapOf(
      "supported" to true,
      "bundled" to (manifest != null),
      "installed" to installed,
      "running" to (alive && port != null),
      "version" to (manifest?.runtimeVersion ?: installer.installedVersion()),
      "baseUrl" to if (alive && port != null) "http://127.0.0.1:$port" else null,
      "port" to if (alive) port else null,
      "error" to lastError,
    )
  }

  @Synchronized
  fun start(): Map<String, Any?> {
    val manifest = installer.loadManifest()
    if (manifest.abi.isNotBlank() && !Build.SUPPORTED_ABIS.contains(manifest.abi)) {
      throw LocalRuntimeException(
        "内置运行时架构为 ${manifest.abi}，当前设备不支持（${Build.SUPPORTED_ABIS.joinToString()}）"
      )
    }
    val existingPort = runningPort
    val existingLocalToken = readLocalAccessToken()
    if (process?.isAlive == true &&
      runningVersion == manifest.runtimeVersion &&
      existingPort != null &&
      existingLocalToken != null
    ) {
      val h5Token = enableH5Access(existingPort, existingLocalToken)
      if (h5Token != null && httpStatus(existingPort, manifest.verifyPath, "POST", h5Token) == 200) {
        runningToken = h5Token
        lastError = null
        return connection(manifest, existingPort, h5Token)
      }
    }
    stopLocked()
    installer.ensureInstalled(manifest)
    writeResolvConf()

    val port = pickPort()
    val localAccessToken = loadOrCreateToken()
    val tmp = File(appContext.cacheDir, "local-runtime-tmp").apply { mkdirs() }
    val variables = mapOf(
      "{NATIVE_LIB_DIR}" to appContext.applicationInfo.nativeLibraryDir,
      "{ROOTFS}" to installer.rootfs.canonicalPath,
      "{TMP}" to tmp.canonicalPath,
      "{PORT}" to port.toString(),
    )
    val guestEnv = listOf(
      "${manifest.tokenEnv}=$localAccessToken",
      "TZ=${TimeZone.getDefault().id}",
    )
    val argv = ArrayList<String>()
    var envPlaced = false
    for (raw in manifest.launchArgv) {
      if (raw == "{GUEST_ENV}") {
        argv.addAll(guestEnv)
        envPlaced = true
      } else {
        argv.add(expandPlaceholders(raw, variables))
      }
    }
    if (!envPlaced) {
      throw LocalRuntimeException("运行时启动清单缺少 {GUEST_ENV} 占位符")
    }

    val builder = ProcessBuilder(argv).directory(appContext.filesDir)
    val env = builder.environment()
    env.clear()
    env["PATH"] = "/system/bin:/system/xbin"
    env["HOME"] = appContext.filesDir.absolutePath
    env["TMPDIR"] = tmp.absolutePath
    env["ANDROID_ROOT"] = System.getenv("ANDROID_ROOT") ?: "/system"
    env["ANDROID_DATA"] = System.getenv("ANDROID_DATA") ?: "/data"
    env["PROOT_TMP_DIR"] = tmp.absolutePath
    for ((key, value) in manifest.launchEnv) {
      env[key] = expandPlaceholders(value, variables)
    }

    Log.i(TAG, "starting local cc-haha server on 127.0.0.1:$port")
    val started = try {
      builder.start()
    } catch (error: Exception) {
      lastError = error.message
      throw LocalRuntimeException("无法启动本机运行时：${error.message ?: error.javaClass.simpleName}", error)
    }
    process = started
    runningPort = port
    runningToken = null
    runningVersion = manifest.runtimeVersion
    lastError = null
    synchronized(outputLock) { outputLines.clear() }
    pump(started.inputStream, "stdout")
    pump(started.errorStream, "stderr")

    val h5Token = try {
      waitUntilReady(started, port, localAccessToken, manifest)
    } catch (error: Exception) {
      lastError = error.message
      stopLocked()
      throw error
    }
    runningToken = h5Token
    return connection(manifest, port, h5Token)
  }

  @Synchronized
  fun stop() {
    stopLocked()
  }

  private fun stopLocked() {
    val current = process
    val pid = readPidFile()
    if (current != null) {
      if (pid != null && pid > 0 && pid != AndroidProcess.myPid() && ownedByApp(pid)) {
        runCatching { Os.kill(pid, OsConstants.SIGTERM) }
      }
      if (!waitExit(current, 4000)) {
        val prootPid = processPid(current)
        if (prootPid != null && prootPid > 0) {
          runCatching { Os.kill(prootPid, OsConstants.SIGQUIT) }
        }
        if (!waitExit(current, 2000)) {
          current.destroyForcibly()
          waitExit(current, 1000)
        }
      }
    }
    if (pid != null && pid > 0 && pid != AndroidProcess.myPid() && ownedByApp(pid) && looksLikeRuntime(pid)) {
      runCatching { Os.kill(pid, OsConstants.SIGTERM) }
      Thread.sleep(250)
      if (ownedByApp(pid)) runCatching { Os.kill(pid, OsConstants.SIGKILL) }
    }
    process = null
    runningPort = null
    runningToken = null
    runningVersion = null
    lastError = null
  }

  private fun connection(
    manifest: LocalRuntimeManifest,
    port: Int,
    token: String,
  ): Map<String, Any?> = mapOf(
    "baseUrl" to "http://127.0.0.1:$port",
    "token" to token,
    "port" to port,
    "runtimeVersion" to manifest.runtimeVersion,
  )

  private fun waitUntilReady(
    started: Process,
    port: Int,
    localAccessToken: String,
    manifest: LocalRuntimeManifest,
  ): String {
    val deadline = System.currentTimeMillis() + STARTUP_TIMEOUT_MS
    var lastHealth = 0
    var lastVerify = 0
    var h5Token: String? = null
    while (System.currentTimeMillis() < deadline) {
      if (!started.isAlive) {
        val code = try { started.exitValue() } catch (_: Exception) { -1 }
        val detail = tailOutput().let { if (it.isBlank()) "" else "：$it" }
        throw LocalRuntimeException("本机服务启动失败（退出码 $code）$detail")
      }
      lastHealth = httpStatus(port, manifest.healthPath)
      if (lastHealth == 200) {
        if (h5Token == null) {
          h5Token = enableH5Access(port, localAccessToken)
        }
        if (h5Token != null) {
          lastVerify = httpStatus(port, manifest.verifyPath, "POST", h5Token)
          if (lastVerify == 200) return h5Token
        }
      }
      Thread.sleep(250)
    }
    val detail = tailOutput().let { if (it.isBlank()) "" else "：$it" }
    throw LocalRuntimeException(
      "本机服务启动超时（health=$lastHealth, verify=$lastVerify）$detail"
    )
  }

  /**
   * The mobile client's LAN flow verifies and talks with an H5 access token, so
   * turn on local H5 access with the local process credential and reuse it.
   */
  private fun enableH5Access(port: Int, localAccessToken: String): String? {
    val (status, body) = httpRequest(port, "/api/h5-access/enable", "POST", localAccessToken)
    if (status != 200) return null
    return try {
      val token = JSONObject(body).optString("token").trim()
      token.ifEmpty { null }
    } catch (_: Exception) {
      null
    }
  }

  private fun httpStatus(
    port: Int,
    path: String,
    method: String = "GET",
    token: String? = null,
  ): Int = httpRequest(port, path, method, token).first

  private fun httpRequest(
    port: Int,
    path: String,
    method: String = "GET",
    token: String? = null,
  ): Pair<Int, String> {
    return try {
      Socket().use { socket ->
        socket.connect(InetSocketAddress("127.0.0.1", port), 500)
        socket.soTimeout = 5000
        val request = buildString {
          append("$method $path HTTP/1.0\r\n")
          append("Host: 127.0.0.1:$port\r\n")
          append("Connection: close\r\n")
          if (token != null) append("Authorization: Bearer $token\r\n")
          if (method == "POST") append("Content-Length: 0\r\n")
          append("\r\n")
        }
        socket.getOutputStream().apply {
          write(request.toByteArray(Charsets.US_ASCII))
          flush()
        }
        val raw = socket.getInputStream().bufferedReader(Charsets.UTF_8).readText()
        val statusLine = raw.lineSequence().firstOrNull() ?: ""
        val status = statusLine.split(' ').getOrNull(1)?.toIntOrNull() ?: 0
        val body = when {
          raw.contains("\r\n\r\n") -> raw.substringAfter("\r\n\r\n")
          raw.contains("\n\n") -> raw.substringAfter("\n\n")
          else -> ""
        }
        status to body
      }
    } catch (_: Exception) {
      0 to ""
    }
  }

  private fun pickPort(): Int {
    for (candidate in DEFAULT_PORT..DEFAULT_PORT + 20) {
      try {
        ServerSocket(candidate, 1, InetAddress.getByName("127.0.0.1")).close()
        return candidate
      } catch (_: Exception) {
      }
    }
    return ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { it.localPort }
  }

  private fun readLocalAccessToken(): String? {
    if (!installer.tokenFile.isFile) return null
    val existing = installer.tokenFile.readText().trim()
    return existing.takeIf { TOKEN_PATTERN.matches(it) }
  }

  private fun loadOrCreateToken(): String {
    installer.baseDir.mkdirs()
    val existing = readLocalAccessToken()
    if (existing != null) return existing
    val bytes = ByteArray(32)
    SecureRandom().nextBytes(bytes)
    val token = Base64.encodeToString(
      bytes,
      Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING
    )
    val temporary = File(installer.baseDir, "token.tmp")
    temporary.writeText(token + "\n")
    runCatching { Os.chmod(temporary.absolutePath, 0x180) }
    if (installer.tokenFile.exists()) installer.tokenFile.delete()
    if (!temporary.renameTo(installer.tokenFile)) {
      installer.tokenFile.writeText(token + "\n")
      temporary.delete()
    }
    runCatching { Os.chmod(installer.tokenFile.absolutePath, 0x180) }
    return token
  }

  private fun writeResolvConf() {
    val servers = LinkedHashSet<String>()
    try {
      val connectivity = appContext.getSystemService(ConnectivityManager::class.java)
      val network = connectivity?.activeNetwork
      val properties = if (connectivity != null && network != null) {
        connectivity.getLinkProperties(network)
      } else {
        null
      }
      properties?.dnsServers?.forEach { address ->
        val host = address.hostAddress?.substringBefore('%') ?: return@forEach
        if (host.isNotBlank() && host != "127.0.0.1" && host != "::1") {
          servers.add(host)
        }
      }
    } catch (_: Exception) {
    }
    if (servers.isEmpty()) {
      servers.add("1.1.1.1")
      servers.add("8.8.8.8")
    }
    val resolv = File(installer.rootfs, "etc/resolv.conf")
    resolv.parentFile?.mkdirs()
    RuntimeInstaller.safeDelete(resolv)
    resolv.writeText(servers.take(4).joinToString("\n") { "nameserver $it" } + "\n")
    runCatching { Os.chmod(resolv.absolutePath, 0x1A4) }
  }

  private fun pump(stream: InputStream, name: String) {
    Thread({
      try {
        stream.bufferedReader().useLines { lines ->
          lines.forEach { line ->
            val safe = redact(line)
            Log.i(TAG, "[$name] $safe")
            synchronized(outputLock) {
              if (outputLines.size >= 40) outputLines.removeFirst()
              outputLines.addLast(safe)
            }
          }
        }
      } catch (_: Exception) {
      }
    }, "cchaha-runtime-$name").apply {
      isDaemon = true
      start()
    }
  }

  private fun tailOutput(): String = synchronized(outputLock) {
    outputLines.toList().takeLast(8).joinToString(" | ")
  }

  private fun redact(line: String): String =
    line.replace(Regex("""(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+""")) {
      it.groupValues[1] + "***"
    }.replace(
      Regex("""(?i)((?:token|secret|password|api[_-]?key)\s*[:=]\s*)[^\s'"]+""")
    ) {
      it.groupValues[1] + "***"
    }

  private fun readPidFile(): Int? {
    val file = File(installer.rootfs, "tmp/cc-haha-server.pid")
    if (!file.isFile) return null
    return file.readText().trim().toIntOrNull()
  }

  private fun ownedByApp(pid: Int): Boolean {
    return try {
      Os.stat("/proc/$pid").st_uid == AndroidProcess.myUid()
    } catch (_: Exception) {
      false
    }
  }

  private fun looksLikeRuntime(pid: Int): Boolean {
    return try {
      val command = File("/proc/$pid/cmdline").readText().replace('\u0000', ' ')
      command.contains("bun") || command.contains("cc-haha") || command.contains("claude-haha")
    } catch (_: Exception) {
      false
    }
  }

  private fun processPid(current: Process): Int? {
    return try {
      when (val value = current.javaClass.getMethod("pid").invoke(current)) {
        is Number -> value.toInt()
        else -> null
      }
    } catch (_: Exception) {
      null
    }
  }

  private fun waitExit(current: Process, timeoutMs: Long): Boolean {
    val deadline = System.currentTimeMillis() + timeoutMs
    while (current.isAlive && System.currentTimeMillis() < deadline) {
      Thread.sleep(100)
    }
    return !current.isAlive
  }

  companion object {
    private const val TAG = "CCHahaLocalRuntime"
    private const val DEFAULT_PORT = 3456
    private const val STARTUP_TIMEOUT_MS = 180_000L
    private val TOKEN_PATTERN = Regex("""^[A-Za-z0-9_-]{20,256}$""")
  }
}
