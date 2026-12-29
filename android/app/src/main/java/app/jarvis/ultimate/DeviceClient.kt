package app.jarvis.ultimate

import android.content.Context
import android.net.Uri
import android.os.Handler
import android.os.Looper
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URL
import java.net.URLEncoder
import java.util.UUID
import java.util.concurrent.Executors

/** Native Android companion client; it never tries to control the phone as a PC. */
class DeviceClient internal constructor(
    private val baseUrl: String,
    private val token: String,
    val deviceId: String,
    private val store: SecureStore,
) {
    companion object {
        private const val QUEUE = "offline_queue"
        private const val TOKEN = "pairing_token"
        private const val URL_KEY = "pairing_url"
        private const val DEVICE_ID = "device_id"

        fun fromPairing(payload: String, context: Context): DeviceClient {
            require(payload.length <= 4000) { "Pairing payload is too large" }
            val uri = Uri.parse(payload)
            require(uri.scheme == "jarvis" && uri.host == "pair") { "Invalid JARVIS pairing link" }
            val target = uri.getQueryParameter("url") ?: throw IllegalArgumentException("Missing PC URL")
            val pairingToken = uri.getQueryParameter("token")
                ?: throw IllegalArgumentException("Missing pairing token")
            require(pairingToken.length in 20..200) { "Invalid pairing token" }
            validateTarget(target)
            val store = SecureStore(context)
            val id = store.get(DEVICE_ID) ?: "phone-" + UUID.randomUUID().toString().replace("-", "").take(12)
            require(Regex("^[A-Za-z0-9_-]{4,64}$").matches(id))
            store.put(TOKEN, pairingToken)
            store.put(URL_KEY, target.trimEnd('/'))
            store.put(DEVICE_ID, id)
            return DeviceClient(target.trimEnd('/'), pairingToken, id, store)
        }

        fun fromSaved(context: Context): DeviceClient? {
            val store = SecureStore(context)
            val target = store.get(URL_KEY) ?: return null
            val pairingToken = store.get(TOKEN) ?: return null
            val id = store.get(DEVICE_ID) ?: return null
            return DeviceClient(target, pairingToken, id, store)
        }

        private fun validateTarget(value: String) {
            require(value.length <= 2000)
            val uri = URI(value)
            require(uri.scheme in setOf("http", "https") && !uri.host.isNullOrEmpty())
            require(uri.userInfo == null && uri.query == null && uri.fragment == null)
            if (uri.scheme == "http") {
                val host = uri.host.removePrefix("[").removeSuffix("]")
                require(host in setOf("localhost", "127.0.0.1", "::1")) {
                    "Remote pairing requires HTTPS/VPN"
                }
            }
        }
    }

    private class OfflineException(message: String) : IOException(message)
    private val executor = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())

    private fun succeed(callback: (Result<String>) -> Unit, value: String) {
        mainHandler.post { callback(Result.success(value)) }
    }

    private fun fail(callback: (Result<String>) -> Unit, error: Throwable) {
        mainHandler.post { callback(Result.failure(error)) }
    }

    private fun headers(encrypted: Boolean): Map<String, String> = buildMap {
        put("Authorization", "Bearer $token")
        put("X-Jarvis-Device", deviceId)
        if (encrypted) put("X-Jarvis-Encrypted", "1")
    }

    private fun request(
        method: String,
        path: String,
        body: JSONObject? = null,
        encrypted: Boolean = false,
        query: Map<String, String> = emptyMap(),
    ): String {
        val queryString = query.entries.joinToString("&") { (key, value) ->
            URLEncoder.encode(key, "UTF-8") + "=" + URLEncoder.encode(value, "UTF-8")
        }
        val connection = URL(baseUrl + path + if (queryString.isEmpty()) "" else "?$queryString")
            .openConnection() as HttpURLConnection
        try {
            connection.requestMethod = method
            connection.connectTimeout = 15_000
            connection.readTimeout = 20_000
            headers(encrypted).forEach { (key, value) -> connection.setRequestProperty(key, value) }
            if (body != null) {
                connection.doOutput = true
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
                connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            }
            val status = connection.responseCode
            val stream = if (status >= 400) connection.errorStream else connection.inputStream
            val response = stream?.bufferedReader()?.use { it.readText() } ?: ""
            if (status == 429 || status >= 500) throw OfflineException("HTTP $status")
            if (status >= 400) throw SecurityException("Server rejected request: HTTP $status")
            return response
        } finally {
            connection.disconnect()
        }
    }

    private fun envelope(payload: JSONObject): JSONObject =
        JSONObject().put("payload", DeviceCrypto.encrypt(payload.toString(), token, deviceId))

    private fun decodeResponse(response: String): JSONObject {
        val envelope = JSONObject(response)
        val decrypted = DeviceCrypto.decrypt(envelope.getString("payload"), token, deviceId)
        return JSONObject(decrypted)
    }

    fun register(callback: (Result<String>) -> Unit) {
        executor.execute {
            try {
                val body = JSONObject()
                    .put("token", token)
                    .put("device_id", deviceId)
                succeed(callback, request("POST", "/api/devices/register", body))
            } catch (error: Exception) {
                fail(callback, error)
            }
        }
    }

    private fun loadQueue(): JSONArray {
        val value = store.get(QUEUE) ?: return JSONArray()
        return try {
            val array = JSONArray(value)
            val valid = JSONArray()
            for (index in 0 until array.length()) {
                val item = array.getJSONObject(index)
                val path = item.getString("path")
                val body = item.optJSONObject("body")
                val allowed = path == "/api/devices/command" || path == "/api/devices/sync"
                if (allowed && body != null && body.optString("payload").isNotEmpty()) {
                    valid.put(item)
                }
            }
            valid
        } catch (_: Exception) {
            JSONArray()
        }
    }

    @Synchronized
    private fun enqueue(path: String, body: JSONObject) {
        val queue = loadQueue()
        if (queue.length() >= 100) throw IllegalStateException("Offline queue is full")
        queue.put(JSONObject().put("path", path).put("body", body))
        store.put(QUEUE, queue.toString())
    }

    private fun sendEncrypted(path: String, payload: JSONObject, callback: (Result<String>) -> Unit) {
        executor.execute {
            val body = try {
                envelope(payload)
            } catch (error: Exception) {
                fail(callback, error)
                return@execute
            }
            try {
                val response = request("POST", path, body, encrypted = true)
                succeed(callback, decodeResponse(response).toString())
            } catch (error: Exception) {
                if (error is IOException) {
                    try {
                        enqueue(path, body)
                        succeed(callback, JSONObject().put("status", "queued").toString())
                    } catch (queueError: Exception) {
                        fail(callback, queueError)
                    }
                } else {
                    fail(callback, error)
                }
            }
        }
    }

    fun sendCommand(command: String, callback: (Result<String>) -> Unit) {
        require(command.isNotBlank() && command.length <= 4000)
        val payload = JSONObject()
            .put("command", "chat")
            .put("text", command.trim())
            .put("event_id", UUID.randomUUID().toString())
        sendEncrypted("/api/devices/command", payload, callback)
    }

    fun status(callback: (Result<String>) -> Unit) {
        val payload = JSONObject()
            .put("command", "status")
            .put("event_id", UUID.randomUUID().toString())
        sendEncrypted("/api/devices/command", payload, callback)
    }

    fun pushSync(history: JSONArray = JSONArray(), memory: JSONArray = JSONArray(), callback: (Result<String>) -> Unit) {
        val payload = JSONObject().put("history", history).put("memory", memory)
        sendEncrypted("/api/devices/sync", payload, callback)
    }

    fun pull(kind: String = "history", since: Int = 0, callback: (Result<String>) -> Unit) {
        require(kind == "history" || kind == "memory")
        executor.execute {
            try {
                val response = request(
                    "GET", "/api/devices/sync", encrypted = false,
                    query = mapOf("kind" to kind, "since" to since.toString()),
                )
                succeed(callback, decodeResponse(response).toString())
            } catch (error: Exception) {
                fail(callback, error)
            }
        }
    }

    fun stop(callback: (Result<String>) -> Unit) {
        executor.execute {
            try {
                succeed(callback, request("POST", "/api/devices/stop"))
            } catch (error: Exception) {
                fail(callback, error)
            }
        }
    }

    fun flush(callback: (Result<String>) -> Unit) {
        executor.execute {
            try {
                val queue = loadQueue()
                val remaining = JSONArray()
                var flushed = 0
                var errorMessage: String? = null
                for (index in 0 until queue.length()) {
                    val item = queue.getJSONObject(index)
                    try {
                        request("POST", item.getString("path"), item.getJSONObject("body"), encrypted = true)
                        flushed++
                    } catch (error: Exception) {
                        for (later in index until queue.length()) {
                            remaining.put(queue.getJSONObject(later))
                        }
                        errorMessage = error.javaClass.simpleName + ": " + error.message
                        break
                    }
                }
                store.put(QUEUE, remaining.toString())
                val result = JSONObject()
                    .put("flushed", flushed)
                    .put("pending", remaining.length())
                if (errorMessage != null) result.put("error", errorMessage)
                succeed(callback, result.toString())
            } catch (error: Exception) {
                fail(callback, error)
            }
        }
    }

    fun close() {
        executor.shutdown()
    }
}
