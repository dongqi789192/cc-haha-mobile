package app.cchaha.localruntime

import android.content.Context
import android.system.Os
import android.util.Log
import org.apache.commons.compress.archivers.tar.TarArchiveEntry
import org.apache.commons.compress.archivers.tar.TarArchiveInputStream
import org.tukaani.xz.XZInputStream
import java.io.BufferedInputStream
import java.io.File
import java.nio.file.Files
import java.nio.file.Paths
import java.security.MessageDigest

/**
 * Unpacks assets/runtime/rootfs-<abi>.tar.xz into filesDir/local-runtime/rootfs.
 *
 * Layout:
 *   rootfs/          Linux root used by proot
 *   rootfs.version   manifest.runtimeVersion of the installed tree
 *   staging/         extraction in progress; swapped in only after it is complete
 *   home.carry/      the previous /root while an update swaps the tree
 *   token            stable loopback bearer token (mode 0600)
 */
class RuntimeInstaller(private val context: Context) {
  val baseDir = File(context.filesDir, "local-runtime")
  val rootfs = File(baseDir, "rootfs")
  private val versionFile = File(baseDir, "rootfs.version")
  private val stagingDir = File(baseDir, "staging")
  private val homeCarry = File(baseDir, "home.carry")
  val tokenFile = File(baseDir, "token")

  fun loadManifest(): LocalRuntimeManifest {
    val raw = try {
      context.assets.open("runtime/manifest.json").bufferedReader(Charsets.UTF_8).use { it.readText() }
    } catch (error: Exception) {
      throw LocalRuntimeException("当前安装包未内置本机运行时，请使用本地运行时构建脚本重新打包", error)
    }
    return try {
      LocalRuntimeManifest.parse(raw)
    } catch (error: LocalRuntimeException) {
      throw error
    } catch (error: Exception) {
      throw LocalRuntimeException("本机运行时清单无法解析", error)
    }
  }

  fun installedVersion(): String? {
    if (!rootfs.isDirectory || !versionFile.isFile) return null
    return versionFile.readText().trim().ifEmpty { null }
  }

  fun isCurrent(manifest: LocalRuntimeManifest): Boolean =
    rootfs.isDirectory && installedVersion() == manifest.runtimeVersion

  /** Returns true when the rootfs was unpacked or replaced. */
  fun ensureInstalled(manifest: LocalRuntimeManifest): Boolean {
    if (isCurrent(manifest)) {
      ensureRuntimeDirs()
      return false
    }
    baseDir.mkdirs()
    val required = if (manifest.uncompressedBytes > 0L) {
      manifest.uncompressedBytes * 115L / 100L
    } else {
      600L * 1024L * 1024L
    }
    val free = try {
      context.filesDir.usableSpace
    } catch (_: Exception) {
      Long.MAX_VALUE
    }
    if (free < required) {
      val needMb = required / (1024 * 1024)
      val freeMb = free / (1024 * 1024)
      throw LocalRuntimeException("存储空间不足：首次启动需要约 ${needMb}MB，当前可用 ${freeMb}MB")
    }
    val archivePath = "runtime/${manifest.archive}"
    verifyArchive(archivePath, manifest.archiveSha256)
    safeDelete(stagingDir)
    if (!stagingDir.mkdirs()) {
      throw LocalRuntimeException("无法创建运行时解压目录")
    }
    Log.i(TAG, "unpacking $archivePath (${manifest.runtimeVersion})")
    try {
      context.assets.open(archivePath).use { raw ->
        XZInputStream(BufferedInputStream(raw, 64 * 1024)).use { xz ->
          TarArchiveInputStream(xz).use { tar ->
            extract(tar)
          }
        }
      }
      if (!File(stagingDir, "etc").isDirectory ||
        !File(stagingDir, "usr/local/bin/bun").isFile ||
        !File(stagingDir, "opt/cc-haha/bin/claude-haha").isFile
      ) {
        throw LocalRuntimeException("运行时归档内容不完整")
      }
      activate(manifest.runtimeVersion)
    } catch (error: LocalRuntimeException) {
      safeDelete(stagingDir)
      throw error
    } catch (error: Exception) {
      safeDelete(stagingDir)
      throw LocalRuntimeException("运行时解压失败：${error.message ?: error.javaClass.simpleName}", error)
    }
    return true
  }

  private fun verifyArchive(assetPath: String, expected: String) {
    if (expected.isBlank()) return
    val digest = MessageDigest.getInstance("SHA-256")
    val buffer = ByteArray(64 * 1024)
    try {
      context.assets.open(assetPath).use { input ->
        while (true) {
          val read = input.read(buffer)
          if (read <= 0) break
          digest.update(buffer, 0, read)
        }
      }
    } catch (error: Exception) {
      throw LocalRuntimeException("找不到内置运行时归档 $assetPath", error)
    }
    val actual = digest.digest().joinToString("") { "%02x".format(it) }
    if (!actual.equals(expected, ignoreCase = true)) {
      throw LocalRuntimeException("内置运行时归档校验失败，请重新安装应用")
    }
  }

  private fun extract(tar: TarArchiveInputStream) {
    var count = 0
    while (true) {
      val entry = tar.nextEntry ?: break
      if (entry !is TarArchiveEntry) continue
      val relative = normalizeEntryName(entry.name) ?: continue
      val target = File(stagingDir, relative)
      when {
        entry.isDirectory -> {
          if (Files.isSymbolicLink(target.toPath()) || target.isFile) safeDelete(target)
          target.mkdirs()
          applyMode(target, entry.mode, isDirectory = true)
        }
        entry.isSymbolicLink -> {
          target.parentFile?.mkdirs()
          if (target.exists() || Files.isSymbolicLink(target.toPath())) safeDelete(target)
          Files.createSymbolicLink(target.toPath(), Paths.get(entry.linkName))
        }
        entry.isLink -> {
          val linkRelative = normalizeEntryName(entry.linkName)
          if (linkRelative == null) continue
          val source = File(stagingDir, linkRelative)
          target.parentFile?.mkdirs()
          if (target.exists() || Files.isSymbolicLink(target.toPath())) safeDelete(target)
          if (!source.exists() || !source.isFile) {
            throw LocalRuntimeException("运行时硬链接目标不存在：${entry.linkName}")
          }
          try {
            Files.createLink(target.toPath(), source.toPath())
          } catch (_: Exception) {
            source.copyTo(target, overwrite = true)
          }
          applyMode(target, entry.mode, isDirectory = false)
        }
        entry.isFile -> {
          target.parentFile?.mkdirs()
          if (Files.isSymbolicLink(target.toPath()) || target.isDirectory) safeDelete(target)
          target.outputStream().use { output ->
            tar.copyTo(output, 64 * 1024)
          }
          applyMode(target, entry.mode, isDirectory = false)
        }
      }
      count += 1
      if (count % 5000 == 0) Log.i(TAG, "unpacked $count entries")
    }
    Log.i(TAG, "unpacked $count entries total")
  }

  private fun activate(version: String) {
    if (rootfs.exists() || Files.isSymbolicLink(rootfs.toPath())) {
      val oldHome = File(rootfs, "root")
      if (oldHome.isDirectory && !Files.isSymbolicLink(oldHome.toPath())) {
        safeDelete(homeCarry)
        if (!oldHome.renameTo(homeCarry)) {
          throw LocalRuntimeException("无法保留原有的本机数据目录")
        }
      }
      safeDelete(rootfs)
    }
    if (!stagingDir.renameTo(rootfs)) {
      throw LocalRuntimeException("无法启用新的运行时目录")
    }
    if (homeCarry.isDirectory) {
      val freshHome = File(rootfs, "root")
      safeDelete(freshHome)
      if (!homeCarry.renameTo(freshHome)) {
        throw LocalRuntimeException("无法恢复原有的本机数据目录")
      }
    }
    ensureRuntimeDirs()
    versionFile.writeText(version + "\n")
    safeDelete(stagingDir)
  }

  private fun ensureRuntimeDirs() {
    for (relative in listOf(
      "root",
      "root/.l2s",
      "root/.cc-haha",
      "root/.claude",
      "tmp",
      "var/lib/cc-haha/empty",
      "var/lib/cc-haha/shm",
    )) {
      File(rootfs, relative).mkdirs()
    }
    applyMode(File(rootfs, "root"), 0x1C0, isDirectory = true)
    applyMode(File(rootfs, "root/.l2s"), 0x1C0, isDirectory = true)
    applyMode(File(rootfs, "root/.cc-haha"), 0x1C0, isDirectory = true)
    applyMode(File(rootfs, "tmp"), 0x3FF, isDirectory = true)
    applyMode(File(rootfs, "var/lib/cc-haha/shm"), 0x3FF, isDirectory = true)
  }

  private fun applyMode(file: File, mode: Int, isDirectory: Boolean) {
    val permissions = mode and 0x1FF
    val adjusted = if (isDirectory) permissions or 0x1C0 else permissions or 0x180
    try {
      Os.chmod(file.absolutePath, adjusted)
    } catch (_: Exception) {
    }
  }

  private fun normalizeEntryName(raw: String): String? {
    var name = raw.replace('\\', '/')
    while (name.startsWith("./")) name = name.substring(2)
    name = name.trimStart('/')
    if (name.isEmpty() || name == ".") return null
    val parts = name.split('/').filter { it.isNotEmpty() && it != "." }
    if (parts.isEmpty() || parts.any { it == ".." }) {
      throw LocalRuntimeException("运行时归档包含非法路径：$raw")
    }
    return parts.joinToString("/")
  }

  companion object {
    private const val TAG = "CCHahaLocalRuntime"

    fun safeDelete(file: File) {
      try {
        val path = file.toPath()
        if (Files.isSymbolicLink(path)) {
          Files.deleteIfExists(path)
          return
        }
        if (file.isDirectory) {
          file.listFiles()?.forEach { safeDelete(it) }
        }
        file.delete()
      } catch (_: Exception) {
      }
    }
  }
}
