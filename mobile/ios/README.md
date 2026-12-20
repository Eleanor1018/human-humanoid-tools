# HHTools for iOS

原生 SwiftUI 客户端，支持 iOS 17 及以上版本。使用 Xcode 16 或更高版本打开 `HHTools.xcodeproj`，选择 HHTools 和一台 iPhone 或 iPad。首次构建由 Swift Package Manager 下载 [WebRTC M159](https://github.com/stasel/WebRTC/tree/159.0.0)。真机运行需在 Signing & Capabilities 中选择签名团队。

```sh
cd mobile/ios
xcodebuild -project HHTools.xcodeproj -scheme HHTools -destination 'generic/platform=iOS Simulator' build
xcodebuild -project HHTools.xcodeproj -scheme HHTools -destination 'platform=iOS Simulator,name=iPhone 17' test
```

测试命令中的设备名可替换为本机已安装的模拟器。

输入远程工作区的 HTTPS 根地址与用户令牌。仅 Debug 模拟器额外允许回环 HTTP，例如 `http://127.0.0.1:8080`。令牌仅用于当前内存会话，登录请求不跟随重定向。任务、资产、后端、文件下载和回放按工作区目录授权显示。

任务详情可保存经字节数和 SHA-256 校验的文件。回放使用只接收视频的 WebRTC 连接，支持拖动旋转、双指缩放、暂停、逐帧定位与重置视角。离开回放、切至后台或退出登录时释放回放会话。
