# WhimNote Android 混合 App（HarmonyOS 4.2 / Android）

> 2026-12-28 设计 & 第一版。目标设备：华为 HarmonyOS 4.2（兼容 Android APK）。
> 本文档描述工程、已实现的原生能力、构建/安装方式与当前边界。

## 这不是「纯 WebView 壳」

页面、登录与业务 API 仍复用 `https://moechu.online/whimnote/`（统一登录、仅管理员、数据在远端服务器），
但原生 Android 层不是简单套壳：

| 能力 | 实现 |
|---|---|
| **本地提醒（App 关闭也响）** | `ReminderScheduler` 用 `AlarmManager.setExactAndAllowWhileIdle` 为每条 `scheduled` 提醒安排本地闹钟；`ReminderReceiver` 发高优先级通知；点击通知打开 App。 |
| **开机/更新后恢复** | `BootReceiver` 接收 `BOOT_COMPLETED` / `MY_PACKAGE_REPLACED`，按上次同步的提醒列表重排闹钟。 |
| **JS 桥** | `window.WhimNative`（`WhimBridge`）：`syncReminders(json)`、`ensurePermissions()`、`saveBase64File(...)`、`platform()`、`appVersion()`、`toast()`。 |
| **前端集成** | `frontend/src/lib/mobileBridge.ts` + `components/MobileBridge.tsx`（仅在 `window.WhimNative` 存在时生效）：打开/恢复/SSE 数据变化/每 60s 可见时同步待触发提醒；`api.ts::triggerDownload` 在 App 内把导出文件（HTML/MD/ICS/JSONL）交给原生层保存到「下载/WhimNote」。 |
| **通知权限 / 精确闹钟** | Android 13+ 请求 `POST_NOTIFICATIONS`；Android 12+ 首次有待同步提醒时引导打开「闹钟和提醒」特殊权限（`SCHEDULE_EXACT_ALARM`），拒绝则退化为近似闹钟。 |
| **文件上传** | `WebChromeClient.onShowFileChooser`：选择单个/多个文件并回传 URI 给网页（`<input type=file>`）。 |
| **下载** | 导出 Blob → JS 读取 base64 → 原生写入系统公共「下载/WhimNote」（API 29+ 走 MediaStore，无需存储权限）；HTTP 直接下载走 `DownloadManager` 并带登录 Cookie。 |
| **外链 / 返回键 / 安全** | 仅 `moechu.online`（含 www）留在 App，其他链接系统浏览器；返回键先回退网页历史再退出；禁止 cleartext，HTTPS 证书错误直接取消；关闭 WebView 调试；不存密码。 |
| **断网** | 主文档错误时展示原生离线页（重试按钮），数据在远端不会丢。 |

## 当前没有做（诚实边界）

- **真正的服务端推送**：在电脑上新建/修改提醒、而手机 App 处于关闭且从未同步到这条新提醒时，手机不会收到通知。要覆盖它需要接华为 Push Kit（需要你的华为开发者账号/AGC 应用、签名 SHA-256 绑定、服务端凭据）——或前台常驻服务长连接兜底；本版先交付本地闹钟路线。
- 重复提醒（`recurrence_rule`）：本地只排 `next_fire_at` 这一轮；到点后要等 App 再次打开/前台/SSE 同步，才会排下一轮。
- 只面向 Android APK；HarmonyOS NEXT（不能装 APK）与 iOS 不在本目录范围。
- App 加载远端页面：断网时只能显示离线页，没有完整离线业务；页面更新随远端发布自动生效（不用重新装 APK）。

## 构建

工具链（本机 `D:\AndroidTools`，未入库/未提交）：

```powershell
$env:JAVA_HOME = 'D:\AndroidTools\jdk\jdk-17.0.21.1+2'
$env:ANDROID_HOME = 'D:\AndroidTools\android-sdk'
$env:ANDROID_SDK_ROOT = $env:ANDROID_HOME
$env:PATH = "$env:JAVA_HOME\bin;$env:PATH"
Set-Location D:\project\gitcode\WhimNote\mobile\android
& 'D:\AndroidTools\gradle\gradle-8.9\bin\gradle.bat' --no-daemon --console=plain assembleRelease
```

- 签名：`mobile/android/keystore/whimnote-release.jks` + `keystore.properties`（均 gitignored，**勿提交/勿外传**；丢失后无法覆盖安装升级，只能卸载重装）。
- 输出：`mobile/android/app/build/outputs/apk/release/app-release.apk`（发布 APK）；构建日志：`mobile/gradle-build.log`。
- 修改前端 `frontend/` 后要重新 `npm run build` 并部署到远端（同一份 dist 同时兼容本机根路径与 `/whimnote/`）；APK 加载远端页面，不需要因前端变化重打（除非改 JS 桥接口）。
- SDK/工具链未装在本仓库；换机可按 `D:\AndroidTools` 方式安装 JDK 17 + Android cmdline-tools (platform 35 / build-tools 35) + Gradle 8.9。

## 安装（HarmonyOS 4.2）

1. 把 `app-release.apk` 传到手机（微信/QQ/数据线均可）；在「文件管理」点开 APK，按提示允许「安装未知应用」；
2. 安装后桌面出现 **WhimNote** 图标（墨绿底白色 W）；
3. 首次打开会进入 `https://moechu.online/whimnote/` 的统一登录页：用管理员账号 `w-j-y1995@163.com` + 原密码登录（Cookie 保存在 WebView，30 天）；
4. 登录后 App 会请求通知权限（如系统弹出）；第一次有提醒时可能跳到「闹钟和提醒」权限页，请允许精确闹钟；
5. 建议在华为「设置 → 应用 → WhimNote → 电池」关闭省电限制 / 允许后台活动（本地闹钟一般不受影响，但有助于保持 WebView 与同步）；
6. 在 WhimNote 里新建一条 1–2 分钟后的提醒，锁屏/杀掉 App 等待通知；点击通知应回到 App。

## 密钥与安全

- APK 为**自签名发布包**（未上架应用商店）；只面向上管理员个人安装，不要外传 APK（内含公开的地址与你自己的签名，但更重要是别让别人拿到入口；入口仍由统一登录管理员鉴权）。
- 密码只在官方 `/auth/login` 页面输入；App 不保存密码明文，仅 WebView 保存 30 天会话 Cookie。
- `allowBackup=false`，禁止 HTTP 明文；`whimnote-release.jks` 与 `keystore.properties` 保存在本机 `mobile/android/`（gitignored）。
- 若要换签名或升级：保留同一 keystore 才能覆盖安装；否则卸载旧版再装。

## 后续（第二阶段）

- **华为 Push Kit**：AGC 创建 Android 应用（包名 `online.moechu.whimnote`、签名指纹绑定）→ 下载 `agconnect-services.json` 与服务端 OAuth 凭据 → App 集成 HMS Push SDK 并在登录后上报 push token → 服务端 `reminder_due` 时调用 Push Kit REST 发通知（含 App 关闭/提醒来自电脑的场景）。
- 或（不想注册华为开发者）**前台服务 + WebSocket/轮询守护**：常驻通知、耗电与厂商后台白名单，体验略打折。
- 服务端设备注册/推送发件与移动端通知点击深链（打开 Tonight/对应提醒）也在第二阶段。

## 本机构建结果（2026-12-28）

- APK：`mobile/dist/whimnote-android-v0.6.0.apk`（40,456 bytes）
- SHA-256：`44e7d23a1e2bafc47fe15e8c0aef8c212ba58659c22db98f5be75e67e74dc96a`
- 签名：v2 true（v1 false；minSdk 24 = Android 7.0 起支持 v2）；Signer `CN=WhimNote, OU=Personal, O=WhimNote`；证书 SHA-256 `55a21eb98fcbae9603696cd723a56f2ab61e02e948db2811db96932713d0d7cd`（同一 key 存 `mobile/android/keystore/whimnote-release.jks`，已 gitignore）
- 包名/版本：`online.moechu.whimnote` / versionName `0.6.0` / versionCode 1 / minSdk 24 / targetSdk 33 / compileSdk 35；入口 `MainActivity`。
- APK 已通过 `apksigner verify`、`aapt2 dump badging`。构建：Gradle 8.9 + AGP 8.7.3 + JDK 17 + Android platform/build-tools 35；`assembleRelease` 成功。

### 已验证（本机，无真机）

- 前端 `mobileBridge` 用模拟的 `window.WhimNative` 验证：页面挂载调用 `ensurePermissions()` 1 次、`syncReminders([])` 1 次；点击「备份 JSONL」后 `saveBase64File('...jsonl','application/x-ndjson',479804)` 被调用；0 console error。
- 远端 `/whimnote/` 已更新为含 `MobileBridge` 的新 dist（`index-CEA9_iEu.js`），服务 active；匿名 302、管理员入口此前已实测。
- 本机无连接的 Android/HarmonyOS 真机（`adb devices` 为空），因此**尚未做真机安装、通知到点、精确闹钟授权、文件选择/保存的实机验证**；请安装后按下面「安装」步骤先测一条提醒并反馈。
