package org.roboparty.hhtools

import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resumeWithException
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.ConnectionPool
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject

private const val PREFIX = "/api/remote/v1"
private val jsonType = "application/json".toMediaType()
private val defaultTransport = OkHttpClient.Builder()
    .followRedirects(false).followSslRedirects(false)
    .callTimeout(30, TimeUnit.SECONDS).readTimeout(30, TimeUnit.SECONDS)
    .retryOnConnectionFailure(true).build()

internal fun originOf(address: String): String {
    val value = address.trim()
    require(Regex("https://[^/?#@\\\\\\s]+/?", RegexOption.IGNORE_CASE).matches(value))
    val url = value.toHttpUrl()
    require(url.isHttps && url.username.isEmpty() && url.password.isEmpty())
    return url.toString().removeSuffix("/")
}

class ApiFailure(val status: Int) : IOException()
class IntegrityFailure : IOException()

internal fun verifyFile(source: InputStream, destination: OutputStream, artifact: Artifact) {
    val digest = MessageDigest.getInstance("SHA-256")
    val block = ByteArray(64 * 1024)
    var total = 0L
    while (true) {
        val count = source.read(block)
        if (count < 0) break
        total += count
        if (total > artifact.bytes) throw IntegrityFailure()
        digest.update(block, 0, count)
        destination.write(block, 0, count)
    }
    val hash = digest.digest().joinToString("") { "%02x".format(it) }
    if (total != artifact.bytes || hash != artifact.sha256) throw IntegrityFailure()
}

/** A bearer belongs to a single HTTPS origin and never enters persistent state. */
class Remote(
    address: String,
    private val token: String,
    private val onExpired: () -> Unit,
    private val transport: OkHttpClient = defaultTransport,
) : AutoCloseable {
    val origin = originOf(address)
    init {
        require(Regex("[A-Za-z0-9_-]{32,256}").matches(token))
    }

    private val attempts = ConcurrentHashMap<String, String>()
    private val pending = ConcurrentHashMap.newKeySet<Call>()
    @Volatile private var closed = false
    private lateinit var catalog: Catalog

    override fun close() {
        closed = true
        pending.forEach { it.cancel() }
        attempts.clear()
    }

    private fun request(path: String) = Request.Builder()
        .url(origin + PREFIX + path)
        .header("Authorization", "Bearer $token")
        .header("Cache-Control", "no-store")

    // Once an offer has left, retain its response just long enough to release a
    // server session even if the user closed the viewer during negotiation.
    private suspend fun <T> execute(
        builder: Request.Builder,
        transfer: Boolean = false,
        negotiating: Boolean = false,
        abandoned: ((T) -> Unit)? = null,
        read: (Response) -> T,
    ): T = suspendCancellableCoroutine { continuation ->
        // Offers create a remote viewer and do not carry an idempotency key.
        // Use a fresh socket and never transparently repeat an offer. Other
        // requests can recover when the server retires an idle connection.
        val http = if (negotiating) transport.newBuilder()
            .connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS))
            .retryOnConnectionFailure(false).build() else transport
        val call = http.newCall(builder.build())
        if (transfer) call.timeout().timeout(10, TimeUnit.MINUTES)
        if (!negotiating) {
            pending.add(call)
            continuation.invokeOnCancellation { call.cancel() }
        }
        if (closed) {
            pending.remove(call)
            continuation.cancel()
            return@suspendCancellableCoroutine
        }
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                pending.remove(call)
                continuation.resumeWithException(e)
            }

            override fun onResponse(call: Call, response: Response) {
                try {
                    val result = response.use {
                        if (it.code == 401 && !closed) onExpired()
                        if (!it.isSuccessful) throw ApiFailure(it.code)
                        read(it)
                    }
                    continuation.resume(result) { _, dropped, _ -> abandoned?.invoke(dropped) }
                } catch (e: Exception) {
                    continuation.resumeWithException(e)
                } finally {
                    pending.remove(call)
                }
            }
        })
    }

    private suspend fun json(builder: Request.Builder, offer: Boolean = false): JSONObject =
        execute(builder, negotiating = offer, abandoned = if (offer) { result: JSONObject ->
            release(result.optString("id"))
        } else null) {
            val source = it.body.source()
            if (source.request(16L * 1024 * 1024 + 1)) throw IOException()
            JSONObject(source.readUtf8())
        }

    suspend fun connect(): Catalog = Catalog.parse(json(request("/catalog"))).also { catalog = it }

    suspend fun list(page: Int) = json(request("/jobs?limit=${PAGE_SIZE + 1}&offset=${PAGE_SIZE * page}"))
        .getJSONArray("jobs").mapObjects(RemoteJob::parse)

    suspend fun detail(id: String) = RemoteJob.parse(json(request("/jobs/${id.asId()}")))

    suspend fun cancel(id: String) = RemoteJob.parse(
        json(request("/jobs/${id.asId()}/cancel").post(ByteArray(0).toRequestBody()))
    )

    suspend fun submit(draft: Draft): RemoteJob {
        val body = draft.submission(catalog)
        val key = attempts.computeIfAbsent(body) { UUID.randomUUID().toString() }
        val result = json(request("/jobs").header("Idempotency-Key", key).post(body.toRequestBody(jsonType)))
        return RemoteJob.parse(result).also { attempts.remove(body, key) }
    }

    suspend fun download(job: RemoteJob, artifact: Artifact, dir: File): File {
        require(job.status == "succeeded" && artifact in job.files && artifact.id in catalog.downloads)
        if (artifact.bytes !in 0..dir.usableSpace) throw IOException()
        return execute(
            request("/jobs/${job.id.asId()}/artifacts/${artifact.id.asId()}"),
            transfer = true, abandoned = { it.delete() },
        ) { response ->
            val output = File.createTempFile("verified-", ".part", dir)
            try {
                output.outputStream().use { verifyFile(response.body.byteStream(), it, artifact) }
                output
            } catch (e: Exception) {
                output.delete()
                throw e
            }
        }
    }

    suspend fun scenes() = json(request("/rtc/config"))

    suspend fun offer(scene: String, sdp: String): JSONObject {
        val body = JSONObject().put("scene", scene).put("type", "offer").put("sdp", sdp)
        return json(request("/rtc/offer").post(body.toString().toRequestBody(jsonType)), offer = true)
    }

    fun release(id: String) {
        if (runCatching { id.asId() }.isFailure) return
        val call = transport.newCall(request("/rtc/sessions/$id").delete().build())
        call.enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = Unit
            override fun onResponse(call: Call, response: Response) = response.close()
        })
    }
}
