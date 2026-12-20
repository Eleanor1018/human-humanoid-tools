package org.roboparty.hhtools

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class RemoteContractTest {
    private val server = "https://lab.example:8010"
    private val catalogJson = """{
      "project":"alpha","subject":"mobile","rtc":true,"replay":true,
      "downloads":["motion.npz"], "backends":["frax","newton","plugin"],
      "tasks":[{"kind":"inspect","assets":["dance"]},{"kind":"retarget","assets":["dance"]},
               {"kind":"train","assets":["walk"]},{"kind":"evaluate","assets":["walk"]}]
    }"""
    private val catalog get() = Catalog.parse(JSONObject(catalogJson))
    private val file = Artifact("motion.npz", 3, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    private val jobJson = """{
        "id":"j1","asset_id":"dance","kind":"retarget","options":{"backend":"frax"},
        "status":"succeeded","worker_id":"mac","resource":"cpu:0","progress":1,
        "stage":null,"error_code":null,"metrics":{"frames":48},"created_at":1.0,
        "updated_at":1.5,"cancel_requested":false,
        "artifacts":[{"id":"motion.npz","size_bytes":3,"sha256":"${file.sha256}"}]
    }"""

    private fun api(
        expired: () -> Unit = {},
        respond: (Request) -> Pair<Int, String>,
    ): Remote {
        val fake = OkHttpClient.Builder().addInterceptor {
            val request = it.request()
            val (status, body) = respond(request)
            Response.Builder().request(request).protocol(Protocol.HTTP_1_1)
                .message("test").code(status).body(body.toResponseBody()).build()
        }.build()
        return Remote(server, "x".repeat(40), expired, fake)
    }

    @Test fun httpsOriginOnly() {
        assertEquals(server, originOf("$server/"))
        for (bad in listOf("http://lab.example", "https://x@lab.example", "$server/abc",
            "$server?a=1", "$server#token", "https://lab.example\\other", "https://a b")) {
            assertThrows(IllegalArgumentException::class.java) { originOf(bad) }
        }
    }

    @Test fun optionsFollowCatalogAndBackend() {
        fun options(d: Draft) = JSONObject(d.submission(catalog)).getJSONObject("options")
        assertEquals(0, options(Draft("inspect", "dance")).length())
        val d = Draft("retarget", "dance", "newton", "48")
        assertEquals(48, options(d).getInt("limit_frames"))
        assertFalse(options(d.copy(backend = "plugin")).has("limit_frames"))
        assertThrows(IllegalArgumentException::class.java) { options(d.copy(backend = "hidden")) }
        assertThrows(IllegalArgumentException::class.java) { options(d.copy(asset = "walk")) }
        assertThrows(IllegalArgumentException::class.java) { options(d.copy(frameLimit = "0")) }
        val train = Draft("train", "walk", checkpoint = "step-1")
        assertEquals("step-1", options(train).getString("resume"))
        assertEquals(1500, options(train).getInt("iterations"))
        assertEquals(2048, options(train).getInt("num_envs"))
        assertThrows(IllegalArgumentException::class.java) { options(train.copy(envs = "1048577")) }
        assertThrows(IllegalArgumentException::class.java) { options(train.copy(seed = "-1")) }
        val eval = options(train.copy(kind = "evaluate", record = true))
        assertEquals("step-1", eval.getString("checkpoint"))
        assertTrue(eval.getBoolean("record"))
        assertEquals(3, eval.length())
    }

    @Test fun replayAndCancelAreGatedByJobAndProject() {
        val job = RemoteJob.parse(JSONObject(jobJson))
        assertNull(job.stage)
        assertEquals("job-j1", job.scene(catalog))
        assertNull(job.scene(catalog.copy(replay = false)))
        assertNull(job.copy(files = emptyList()).scene(catalog))
        assertFalse(job.cancellable)
        assertTrue(job.copy(status = "queued").cancellable)
        val waiting = RemoteJob.parse(JSONObject(jobJson).put("status", "running").put("cancel_requested", true))
        assertFalse(waiting.cancellable)
        assertTrue(waiting.active)
        assertNull(waiting.scene(catalog))
    }

    @Test fun verifiesBothLengthAndSha256() {
        val output = ByteArrayOutputStream()
        verifyFile("abc".byteInputStream(), output, file)
        assertEquals("abc", output.toString())
        for (bad in listOf("ab", "abcd", "abd")) {
            assertThrows(IntegrityFailure::class.java) { verifyFile(bad.byteInputStream(), output, file) }
        }
    }

    @Test fun idempotencySurvivesLostReceiptAndResetsAfterRecovery() = runBlocking {
        val keys = mutableListOf<String?>()
        val submissions = mutableListOf<String>()
        val client = api { request ->
            if (request.url.encodedPath.endsWith("/catalog")) 200 to catalogJson else {
                keys.add(request.header("Idempotency-Key"))
                submissions += Buffer().apply { request.body!!.writeTo(this) }.readUtf8()
                if (keys.size == 1) throw IOException()
                202 to jobJson
            }
        }
        client.connect()
        val draft = Draft("retarget", "dance", "frax")
        assertTrue(runCatching { client.submit(draft) }.isFailure)
        client.submit(draft)
        client.submit(draft)
        assertEquals(1, submissions.toSet().size)
        assertNotNull(keys.first())
        assertEquals(keys[0], keys[1])
        assertNotEquals(keys[1], keys[2])
        client.close()
    }

    @Test fun requestsAndVerifiedDownload() = runBlocking {
        val seen = mutableListOf<Request>()
        val client = api { request ->
            seen += request
            when {
                request.url.encodedPath.endsWith("catalog") -> 200 to catalogJson
                request.url.encodedPath.endsWith("/jobs") -> 200 to """{"jobs":[$jobJson]}"""
                request.url.encodedPath.endsWith(".npz") -> 200 to "abc"
                else -> 200 to jobJson
            }
        }
        val dir = Files.createTempDirectory("artifacts").toFile()
        try {
            client.connect()
            client.list(2)
            val job = client.detail("j1")
            client.cancel("j1")
            val destination = client.download(job, file, dir)
            assertEquals("abc", destination.readText())
            assertTrue(runCatching { client.download(job, file.copy(id = "secret"), dir) }.isFailure)
            assertEquals(5, seen.size)
            assertEquals("limit=21&offset=40", seen[1].url.query)
            assertEquals("/api/remote/v1/jobs/j1/cancel", seen[3].url.encodedPath)
            assertEquals("POST", seen[3].method)
            assertTrue(seen.all { it.url.toString().startsWith("$server/api/remote/v1/") })
            assertTrue(seen.all { it.header("Authorization") == "Bearer " + "x".repeat(40) })
        } finally {
            dir.deleteRecursively()
            client.close()
        }
    }

    @Test fun rejectsChangedArtifactAndCleansCache() = runBlocking {
        val api = api { request ->
            if (request.url.encodedPath.endsWith("catalog")) 200 to catalogJson else 200 to "abcX"
        }
        val dir = Files.createTempDirectory("integrity").toFile()
        try {
            api.connect()
            val job = RemoteJob.parse(JSONObject(jobJson))
            assertTrue(runCatching { api.download(job, file, dir) }.exceptionOrNull() is IntegrityFailure)
            assertTrue(dir.listFiles()!!.isEmpty())
        } finally {
            dir.deleteRecursively()
            api.close()
        }
    }

    @Test fun unclaimedDownloadIsDiscardedOnCancellation() = runBlocking {
        val api = api { request ->
            if (request.url.encodedPath.endsWith("catalog")) 200 to catalogJson else 200 to "abc"
        }
        val dir = Files.createTempDirectory("cancelled").toFile()
        try {
            api.connect()
            val job = RemoteJob.parse(JSONObject(jobJson))
            val transfer = launch(start = CoroutineStart.UNDISPATCHED) { api.download(job, file, dir) }
            // Hold the UI dispatcher while OkHttp writes the private temporary file.
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(3)
            while (dir.listFiles()!!.none { it.length() == file.bytes } && System.nanoTime() < deadline) {
                Thread.sleep(5)
            }
            assertTrue(dir.listFiles()!!.isNotEmpty())
            transfer.cancelAndJoin()
            withTimeout(3000) { while (dir.listFiles()!!.isNotEmpty()) delay(5) }
        } finally {
            dir.deleteRecursively()
            api.close()
        }
    }

    @Test fun expiryAndDelayedOfferCleanup() = runBlocking {
        val expired = AtomicInteger()
        val api = api({ expired.incrementAndGet() }) { 401 to "{}" }
        assertTrue(runCatching { api.connect() }.isFailure)
        assertEquals(1, expired.get())
        val started = CountDownLatch(1)
        val respond = CountDownLatch(1)
        val removed = CountDownLatch(1)
        val client = api { request ->
            if (request.method == "DELETE" && request.url.encodedPath.endsWith("/sessions/s1")) {
                removed.countDown()
                204 to ""
            } else {
                started.countDown()
                respond.await(3, TimeUnit.SECONDS)
                200 to """{"id":"s1","type":"answer","sdp":"v=0"}"""
            }
        }
        val pending = launch(start = CoroutineStart.UNDISPATCHED) { client.offer("demo", "v=0") }
        assertTrue(started.await(3, TimeUnit.SECONDS))
        pending.cancelAndJoin()
        client.close()
        respond.countDown()
        assertTrue(removed.await(3, TimeUnit.SECONDS))
    }

    @Test fun poseBounds() {
        val pose = """{"frame":0,"frames":1,"fps":30,"paused":true,"azimuth":115,"elevation":-12,"zoom":1}"""
        assertTrue(Pose.parse(pose).paused)
        assertThrows(IllegalArgumentException::class.java) {
            Pose.parse(JSONObject(pose).put("frame", 1).toString())
        }
    }
}
