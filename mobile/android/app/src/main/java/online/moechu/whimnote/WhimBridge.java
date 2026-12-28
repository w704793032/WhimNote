package online.moechu.whimnote;

import android.content.Context;
import android.util.Log;
import android.webkit.JavascriptInterface;
import android.widget.Toast;

/** JS bridge exposed to the authenticated WhimNote page as window.WhimNative. */
public final class WhimBridge {
    private static final String TAG = "WhimNoteBridge";
    private final MainActivity activity;

    WhimBridge(MainActivity activity) { this.activity = activity; }

    @JavascriptInterface
    public String platform() { return "android"; }

    @JavascriptInterface
    public String appVersion() { return "0.6.0"; }

    /** Ask for notification permission (Android 13+); safe to call repeatedly. */
    @JavascriptInterface
    public void ensurePermissions() {
        try { activity.runOnUiThread(activity::ensureNotificationPermission); } catch (Exception e) { Log.w(TAG, e.getMessage()); }
    }

    /** Replace the native alarm schedule with the server's current scheduled reminders. */
    @JavascriptInterface
    public void syncReminders(String payload) {
        try {
            Context app = activity.getApplicationContext();
            boolean any = ReminderScheduler.syncFromJson(app, payload);
            if (any) {
                try { activity.runOnUiThread(activity::openExactAlarmPromptIfNeeded); } catch (Exception ignored) {}
            }
        } catch (Throwable e) { Log.w(TAG, "syncReminders failed: " + e.getMessage()); }
    }

    /** Save a Blob (base64) to the phone Downloads directory; returns display path or null. */
    @JavascriptInterface
    public String saveBase64File(String filename, String mime, String base64) {
        Context app = activity.getApplicationContext();
        String path = FileSaver.saveBase64(app, filename, mime, base64);
        if (path != null) {
            final String shown = path;
            activity.runOnUiThread(() -> Toast.makeText(activity, "已保存到 " + shown, Toast.LENGTH_LONG).show());
        } else {
            activity.runOnUiThread(() -> Toast.makeText(activity, "保存失败，请重试", Toast.LENGTH_SHORT).show());
        }
        return path;
    }

    @JavascriptInterface
    public void toast(String message) {
        if (message == null) return;
        activity.runOnUiThread(() -> Toast.makeText(activity, message, Toast.LENGTH_SHORT).show());
    }
}
