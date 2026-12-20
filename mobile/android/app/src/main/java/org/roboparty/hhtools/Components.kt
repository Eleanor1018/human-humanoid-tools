package org.roboparty.hhtools

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowLeft
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

val Blue = Color(0xFF006FE8)
val Ink = Color(0xFF16191F)
val Muted = Color(0xFF727985)
val Pale = Color(0xFFB2BAC5)
val Fog = Color(0xFFF4F6F9)
val Red = Color(0xFFD6323B)
val Green = Color(0xFF13855B)

fun taskTitle(kind: String) = when (kind) {
    "inspect" -> "检查"
    "retarget" -> "重映射"
    "prepare" -> "预处理"
    "train" -> "训练"
    "evaluate" -> "评测"
    else -> kind
}

@Composable
fun Group(content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(19.dp))
        .background(Fog).padding(horizontal = 16.dp, vertical = 3.dp), content = content)
}

@Composable
fun DividerLine() = HorizontalDivider(color = Color(0xFFE4E8EE), thickness = 0.7.dp)

@Composable
fun Section(name: String) {
    Text(name, fontWeight = FontWeight.SemiBold, fontSize = 18.sp,
        modifier = Modifier.padding(top = 24.dp, bottom = 10.dp))
}

@Composable
fun Notice(message: String?, color: Color = Red) {
    if (message != null) Text(message, color = color, fontSize = 14.sp,
        modifier = Modifier.padding(top = 12.dp))
}

@Composable
fun Primary(label: String, busy: Boolean = false, enabled: Boolean = true, onClick: () -> Unit) {
    Button(onClick, Modifier.fillMaxWidth().heightIn(min = 54.dp), enabled = enabled && !busy,
        shape = RoundedCornerShape(17.dp), colors = ButtonDefaults.buttonColors(
            disabledContainerColor = Color(0xFFE0EDFF), disabledContentColor = Color(0xFF4972A6))) {
        if (busy) CircularProgressIndicator(Modifier.size(21.dp), strokeWidth = 2.dp)
        else Text(label, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
fun RoundAction(icon: ImageVector, label: String, primary: Boolean = false, onClick: () -> Unit) {
    IconButton(onClick) {
        Box(Modifier.size(39.dp).background(if (primary) Blue else Fog, CircleShape),
            contentAlignment = Alignment.Center) {
            Icon(icon, label, tint = if (primary) Color.White else Ink,
                modifier = Modifier.size(24.dp))
        }
    }
}

@Composable
fun TopBar(title: String, onBack: () -> Unit, trailing: @Composable () -> Unit = {}) {
    Box(Modifier.fillMaxWidth().heightIn(min = 62.dp), contentAlignment = Alignment.Center) {
        Box(Modifier.align(Alignment.CenterStart)) {
            RoundAction(Icons.AutoMirrored.Outlined.KeyboardArrowLeft, "返回", onClick = onBack)
        }
        Text(title, Modifier.padding(horizontal = 55.dp), fontWeight = FontWeight.SemiBold,
            fontSize = 18.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Box(Modifier.align(Alignment.CenterEnd)) { trailing() }
    }
}

@Composable
fun Entry(
    title: String, value: String, onChange: (String) -> Unit,
    placeholder: String = "", type: KeyboardType = KeyboardType.Text, enabled: Boolean = true,
) {
    val secure = type == KeyboardType.Password
    Row(Modifier.fillMaxWidth().heightIn(min = 56.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(title, fontSize = 16.sp, modifier = Modifier.widthIn(min = 86.dp))
        BasicTextField(value, onChange,
            Modifier.weight(1f).semantics { contentDescription = title },
            enabled = enabled, singleLine = true,
            textStyle = TextStyle(color = Ink, fontSize = 16.sp),
            keyboardOptions = KeyboardOptions(keyboardType = type, autoCorrectEnabled = false),
            visualTransformation = if (secure) PasswordVisualTransformation() else VisualTransformation.None,
            cursorBrush = SolidColor(Blue),
            decorationBox = { input ->
                Box(Modifier.fillMaxWidth().heightIn(min = 48.dp).padding(start = 6.dp),
                    contentAlignment = Alignment.CenterStart) {
                    if (value.isEmpty()) Text(placeholder, fontSize = 16.sp, color = Muted,
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                    input()
                }
            })
    }
}

@Composable
fun Fact(name: String, value: String, onClick: (() -> Unit)? = null) {
    val click = if (onClick == null) Modifier else Modifier.clickable(onClick = onClick)
    Row(Modifier.fillMaxWidth().then(click).heightIn(min = 52.dp).padding(vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text(name, fontSize = 15.sp, color = if (onClick == null) Muted else Ink)
        Spacer(Modifier.width(12.dp))
        Text(value, Modifier.weight(1f), textAlign = TextAlign.End, fontSize = 15.sp,
            color = if (onClick == null) Ink else Muted,
            maxLines = if (onClick == null) Int.MAX_VALUE else 2, overflow = TextOverflow.Ellipsis)
        if (onClick != null) Icon(Icons.AutoMirrored.Outlined.KeyboardArrowRight, null, tint = Pale)
    }
}
