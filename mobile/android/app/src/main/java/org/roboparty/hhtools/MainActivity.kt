package org.roboparty.hhtools

import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        if (savedInstanceState == null) {
            cacheDir.listFiles()?.filter { it.name.startsWith("verified-") && it.extension == "part" }
                ?.forEach { it.delete() }
        }
        setContent {
            HHToolsTheme {
                Surface(Modifier.fillMaxSize()) {
                    App(viewModel())
                }
            }
        }
    }
}

class WorkspaceModel : ViewModel() {
    var client by mutableStateOf<Remote?>(null)
        private set
    var catalog by mutableStateOf<Catalog?>(null)
        private set
    var error by mutableStateOf<String?>(null)
        private set
    var address by mutableStateOf("")
    var selected by mutableStateOf<RemoteJob?>(null)
    var page by mutableIntStateOf(0)
    var draft by mutableStateOf<Draft?>(null)
    var submitting by mutableStateOf(false)
        private set
    var submissionError by mutableStateOf<String?>(null)

    fun signOut() {
        client?.close()
        client = null
        catalog = null
        error = null
        selected = null
        draft = null
        page = 0
        submitting = false
        submissionError = null
    }

    override fun onCleared() {
        client?.close()
    }

    fun connect(value: String) {
        if (client != null) return
        if (runCatching { originOf(address) }.isFailure) {
            error = "请输入 HTTPS 服务器地址"
            return
        }
        error = null
        lateinit var api: Remote
        try {
            api = Remote(address, value.trim(), onExpired = {
                viewModelScope.launch {
                    if (client === api) {
                        val inSession = catalog != null
                        signOut()
                        error = if (inSession) "登录已过期，请重新连接" else "访问令牌无效或已过期"
                    }
                }
            })
        } catch (_: IllegalArgumentException) {
            error = "请检查访问令牌"
            return
        }
        client = api
        viewModelScope.launch {
            try {
                val result = api.connect()
                if (client === api) catalog = result
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (client === api) {
                    signOut()
                    error = when ((e as? ApiFailure)?.status) {
                        401 -> "访问令牌无效或已过期"
                        403 -> "请使用用户令牌"
                        404 -> "未找到远程工作区"
                        else -> "连接失败，请检查地址与网络"
                    }
                }
            }
        }
    }

    fun submit() {
        val api = client ?: return
        val request = draft ?: return
        if (submitting) return
        submitting = true
        submissionError = null
        viewModelScope.launch {
            try {
                val receipt = api.submit(request)
                if (api === client) {
                    page = 0
                    selected = receipt
                    draft = null
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (api === client) submissionError = when (e) {
                    is IllegalArgumentException, is org.json.JSONException -> "请检查任务参数"
                    is ApiFailure if e.status == 429 -> "队列已满，请稍后重试"
                    is ApiFailure if e.status in 400..499 -> "任务被拒绝，请检查资产和参数"
                    else -> "未收到回执，保留原参数重试可找回任务"
                }
            } finally {
                if (api === client) submitting = false
            }
        }
    }
}

@Composable
private fun App(model: WorkspaceModel) {
    val client = model.client
    val catalog = model.catalog
    if (client == null || catalog == null) {
        SignIn(model)
    } else {
        key(client) { Workspace(model, client, catalog) }
    }
}

@Composable
private fun SignIn(model: WorkspaceModel) {
    var token by remember { mutableStateOf("") }
    val busy = model.client != null
    val ready = token.isNotBlank() && model.address.isNotBlank()
    fun submit() {
        if (!busy && ready) {
            model.connect(token)
            token = ""
        }
    }
    Scaffold(contentWindowInsets = WindowInsets.safeDrawing) { innerPadding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(innerPadding)
                .verticalScroll(rememberScrollState())
                .padding(horizontal = 24.dp, vertical = 24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Column(
                modifier = Modifier.widthIn(max = 440.dp).fillMaxWidth(),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Box(Modifier.size(72.dp).clip(CircleShape)) {
                    Image(painterResource(R.drawable.ic_launcher_background), null, Modifier.fillMaxSize())
                    Image(painterResource(R.drawable.ic_launcher_foreground), null, Modifier.fillMaxSize().scale(1.42f))
                }
                Spacer(Modifier.height(16.dp))
                Text("HHTools", style = MaterialTheme.typography.headlineLarge)
                Spacer(Modifier.height(32.dp))
                InputField(
                    title = "服务器",
                    value = model.address,
                    onChange = { model.address = it },
                    placeholder = "https://",
                    type = KeyboardType.Uri,
                    imeAction = ImeAction.Next,
                    enabled = !busy,
                )
                Spacer(Modifier.height(12.dp))
                InputField(
                    title = "访问令牌",
                    value = token,
                    onChange = { token = it },
                    placeholder = "必填",
                    type = KeyboardType.Password,
                    imeAction = ImeAction.Done,
                    onDone = ::submit,
                    enabled = !busy,
                )
                Notice(model.error)
                Spacer(Modifier.height(20.dp))
                PrimaryButton("连接", busy = busy, enabled = ready, onClick = ::submit)
            }
        }
    }
}
