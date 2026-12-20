package org.roboparty.hhtools

import org.json.JSONArray
import org.json.JSONObject

const val PAGE_SIZE = 20
private val identifier = Regex("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
internal fun String.asId() = apply { require(identifier.matches(this)) }

internal fun JSONArray.strings() = List(length()) { getString(it) }
internal fun <T> JSONArray.mapObjects(transform: (JSONObject) -> T) =
    List(length()) { transform(getJSONObject(it)) }

private fun JSONObject.optional(name: String) = if (isNull(name)) null else getString(name)

data class Task(val kind: String, val assets: List<String>)

data class Catalog(
    val project: String, val subject: String,
    val rtc: Boolean, val replay: Boolean, val tasks: List<Task>,
    val downloads: List<String>, val backends: List<String>,
) {
    companion object {
        fun parse(json: JSONObject) = Catalog(
            json.getString("project"), json.getString("subject"),
            json.getBoolean("rtc"), json.getBoolean("replay"),
            json.getJSONArray("tasks").mapObjects {
                Task(it.getString("kind"), it.getJSONArray("assets").strings())
            }.filter { it.assets.isNotEmpty() },
            json.getJSONArray("downloads").strings(),
            json.optJSONArray("backends")?.strings().orEmpty(),
        )
    }
}

data class Artifact(val id: String, val bytes: Long, val sha256: String)

data class RemoteJob(
    val id: String, val kind: String, val asset: String,
    val status: String, val stage: String?, val progress: Float,
    val worker: String?, val resource: String?, val error: String?,
    val metrics: Map<String, Double>, val options: String?,
    val created: Long, val updated: Long, val files: List<Artifact>, val cancelRequested: Boolean,
) {
    val cancellable get() = !cancelRequested && (status == "queued" || status == "running")
    val active get() = status == "queued" || status == "running" || status == "cancelling"

    fun scene(catalog: Catalog) = if (
        catalog.rtc && catalog.replay && status == "succeeded" && files.any { it.id == "motion.npz" }
    ) "job-$id" else null

    companion object {
        fun parse(json: JSONObject) = with(json) {
            val metrics = optJSONObject("metrics") ?: JSONObject()
            RemoteJob(
                getString("id").asId(), getString("kind"), getString("asset_id"),
                getString("status"), optional("stage"), getDouble("progress").toFloat().coerceIn(0f, 1f),
                optional("worker_id"), optional("resource"), optional("error_code"),
                metrics.keys().asSequence().associateWith { metrics.getDouble(it) },
                optJSONObject("options")?.takeIf { it.length() > 0 }?.toString(2),
                (getDouble("created_at") * 1000).toLong(), (getDouble("updated_at") * 1000).toLong(),
                getJSONArray("artifacts").mapObjects {
                    Artifact(it.getString("id").asId(), it.getLong("size_bytes"), it.getString("sha256"))
                },
                getBoolean("cancel_requested"),
            )
        }
    }
}

fun allowsFrameLimit(backend: String) = backend in listOf("", "frax", "newton")

data class Draft(
    val kind: String, val asset: String, val backend: String = "",
    val frameLimit: String = "", val iterations: String = "1500", val envs: String = "2048",
    val seed: String = "0", val checkpoint: String = "", val record: Boolean = false,
    val custom: String = "{}",
) {
    fun submission(catalog: Catalog): String {
        require(catalog.tasks.any { it.kind == kind && asset in it.assets })
        val options = JSONObject()
        when (kind) {
            "inspect", "prepare" -> Unit
            "retarget" -> {
                require(if (catalog.backends.isEmpty()) backend.isEmpty() else backend in catalog.backends)
                if (backend.isNotEmpty()) options.put("backend", backend)
                if (allowsFrameLimit(backend) && frameLimit.isNotBlank()) {
                    options.put("limit_frames", frameLimit.toInt().also { require(it > 0) })
                }
            }
            "train", "evaluate" -> {
                options.put("seed", seed.toInt().also { require(it >= 0) })
                if (kind == "train") {
                    options.put("iterations", iterations.toInt().also { require(it > 0) })
                    options.put("num_envs", envs.toInt().also { require(it in 1..1048576) })
                    if (checkpoint.isNotBlank()) options.put("resume", checkpoint.trim().asId())
                } else {
                    options.put("checkpoint", checkpoint.trim().asId())
                    options.put("record", record)
                }
            }
            else -> {
                val extra = JSONObject(custom)
                extra.keys().forEach { options.put(it, extra.get(it)) }
            }
        }
        return JSONObject().put("kind", kind).put("asset_id", asset.asId())
            .put("options", options).toString()
    }
}
