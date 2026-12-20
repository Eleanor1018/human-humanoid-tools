# HHTools for Android

原生 Kotlin 和 Jetpack Compose 客户端，支持 Android 8.0 及以上版本。用 Android Studio 打开本目录，选择内置 JDK，安装 Android SDK Platform 37 和 Build Tools 36.0.0。命令行构建需配置 `ANDROID_HOME` 或使用 Android Studio 的本地 SDK 配置。

```sh
cd mobile/android
./gradlew assembleDebug testDebugUnitTest lintDebug
./gradlew installDebug
```

调试包位于 `app/build/outputs/apk/debug/app-debug.apk`。安装命令需要已连接的测试设备或模拟器。正式发布时单独配置签名。

输入[远程工作区](../README.md)的 HTTPS 根地址和用户令牌。令牌仅保留在内存中，应用进程退出后需重新登录。请求禁止重定向。任务类型、资产、后端和可下载文件由项目目录决定。下载时先在应用私有缓存中校验字节数和 SHA-256，通过后才打开系统文件选择器创建文档。

回放使用 [WebRTC Android SDK](https://github.com/webrtc-sdk/android) 接收视频，无需摄像头和麦克风权限。拖动画面旋转视角，双指缩放，拖动进度条暂停在指定帧。退出回放或将应用切至后台会释放服务端会话。

调试包和正式包均包含[第三方许可声明](app/src/main/assets/licenses/NOTICE.txt)与对应的许可证文本。
