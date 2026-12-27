package com.othienofelix.strima

import android.Manifest
import android.app.DownloadManager
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Environment
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    private var permissionResult: MethodChannel.Result? = null
    private val requestCode = 3174

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, "strima/native_downloads")
            .setMethodCallHandler { call, result ->
                try {
                    val dm = getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager
                    when (call.method) {
                        "permission" -> {
                            if (Build.VERSION.SDK_INT >= 29 ||
                                checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED) {
                                result.success(true)
                            } else if (permissionResult != null) {
                                result.error("BUSY", "Storage permission request already open", null)
                            } else {
                                permissionResult = result
                                requestPermissions(arrayOf(Manifest.permission.WRITE_EXTERNAL_STORAGE), requestCode)
                            }
                        }
                        "enqueue" -> {
                            val url = call.argument<String>("url") ?: throw IllegalArgumentException("Missing URL")
                            val title = call.argument<String>("title") ?: "STRIMA video"
                            val name = call.argument<String>("fileName") ?: throw IllegalArgumentException("Missing filename")
                            val uri = Uri.parse(url)
                            require(uri.scheme == "https" && !uri.host.isNullOrEmpty()) { "Invalid download URL" }
                            require(name.matches(Regex("[A-Za-z0-9._-]{1,180}")) && name != "." && name != "..") { "Invalid filename" }
                            val request = DownloadManager.Request(uri)
                                .setTitle(title.take(100))
                                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                                .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "STRIMA/$name")
                            result.success(dm.enqueue(request))
                        }
                        "query" -> {
                            val ids = call.argument<List<Number>>("ids")?.map { it.toLong() } ?: emptyList()
                            val rows = mutableListOf<Map<String, Any?>>()
                            if (ids.isNotEmpty()) {
                                dm.query(DownloadManager.Query().setFilterById(*ids.toLongArray())).use { cursor ->
                                    while (cursor.moveToNext()) {
                                        val id = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_ID))
                                        val status = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
                                        val downloaded = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
                                        val total = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
                                        val reason = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
                                        val path = if (status == DownloadManager.STATUS_SUCCESSFUL) dm.getUriForDownloadedFile(id)?.toString() else null
                                        rows.add(mapOf("id" to id, "status" to status, "downloaded" to downloaded,
                                            "total" to total, "reason" to reason, "path" to path))
                                    }
                                }
                            }
                            result.success(rows)
                        }
                        "cancel" -> {
                            val id = call.argument<Number>("id")?.toLong() ?: throw IllegalArgumentException("Missing task ID")
                            result.success(dm.remove(id))
                        }
                        "removeUri" -> {
                            val path = call.argument<String>("uri") ?: throw IllegalArgumentException("Missing URI")
                            var deleted = false
                            dm.query(DownloadManager.Query()).use { cursor ->
                                while (cursor.moveToNext()) {
                                    val id = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_ID))
                                    if (dm.getUriForDownloadedFile(id)?.toString() == path) {
                                        deleted = dm.remove(id) > 0
                                        break
                                    }
                                }
                            }
                            result.success(deleted)
                        }
                        else -> result.notImplemented()
                    }
                } catch (e: Exception) {
                    result.error("DOWNLOAD_ERROR", e.message ?: "Download failed", null)
                }
            }
    }

    @Suppress("DEPRECATION")
    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == this.requestCode) {
            permissionResult?.success(grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED)
            permissionResult = null
        }
    }
}
