package online.moechu.whimnote;

import android.Manifest;
import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/**
 * 本地提醒调度器（纯 Android SDK，不依赖推送账号）。
 * 页面在 App 打开/恢复/数据变化时把「待触发提醒」同步进来，这里用 AlarmManager
 * 为每条提醒安排本地闹钟；到时由 ReminderReceiver 发系统通知，App 关闭或重启后仍生效。
 */
public final class ReminderScheduler {
    static final String PREFS = "whimnote_native";
    static final String KEY = "reminders_json";
    static final String CHANNEL_ID = "whimnote_reminders";
    static final String ACTION_REMINDER = "online.moechu.whimnote.action.REMINDER";
    static final String EXTRA_ID = "reminder_id";
    static final String EXTRA_TEXT = "reminder_text";
    private static final String TAG = "WhimNoteReminder";

    static final class Item {
        final String id;
        final String text;
        final long next; // epoch seconds
        Item(String id, String text, long next) { this.id = id; this.text = text; this.next = next; }
    }

    private ReminderScheduler() {}

    /** 前端同步：用最新列表替换之前所有本地提醒（已触发/完成/删除的会被取消）。 */
    public static synchronized boolean syncFromJson(Context context, String payload) {
        Context app = context.getApplicationContext();
        List<Item> previous = parse(readPrefsString(app, KEY));
        List<Item> incoming = parse(payload);
        for (Item item : previous) cancelAlarm(app, item);
        long now = System.currentTimeMillis();
        List<Item> future = new ArrayList<>();
        for (Item item : incoming) {
            if (item.next * 1000L > now + 500L) future.add(item);
        }
        writePrefsString(app, KEY, serialize(future));
        for (Item item : future) scheduleAlarm(app, item);
        createChannel(app);
        Log.i(TAG, "synced local reminders: " + future.size());
        return !future.isEmpty();
    }

    /** 开机 / 应用更新后，按上次同步的列表恢复闹钟（AlarmManager 的闹钟在重启后会丢失）。 */
    static synchronized void rescheduleStored(Context context) {
        Context app = context.getApplicationContext();
        List<Item> stored = parse(readPrefsString(app, KEY));
        long now = System.currentTimeMillis();
        List<Item> future = new ArrayList<>();
        for (Item item : stored) { cancelAlarm(app, item); if (item.next * 1000L > now + 500L) future.add(item); }
        writePrefsString(app, KEY, serialize(future));
        for (Item item : future) scheduleAlarm(app, item);
        createChannel(app);
    }

    static synchronized void removeFired(Context context, String id) {
        if (id == null || id.isEmpty()) return;
        Context app = context.getApplicationContext();
        List<Item> stored = parse(readPrefsString(app, KEY));
        List<Item> remaining = new ArrayList<>();
        for (Item item : stored) { if (!id.equals(item.id)) remaining.add(item); }
        writePrefsString(app, KEY, serialize(remaining));
    }

    private static List<Item> parse(String json) {
        List<Item> out = new ArrayList<>();
        if (json == null || json.trim().isEmpty()) return out;
        try {
            JSONArray arr = new JSONArray(json);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject obj = arr.optJSONObject(i);
                if (obj == null) continue;
                String id = obj.optString("id", "").trim();
                String text = obj.optString("text", "");
                long next = obj.optLong("next", 0L);
                if (id.isEmpty() || next <= 0L) continue;
                if (text.trim().isEmpty()) text = "提醒时间到了";
                out.add(new Item(id, text, next));
            }
        } catch (Exception e) {
            Log.w(TAG, "bad reminder payload: " + e.getMessage());
        }
        return out;
    }

    private static String serialize(List<Item> items) {
        JSONArray arr = new JSONArray();
        try {
            for (Item item : items) {
                JSONObject obj = new JSONObject();
                obj.put("id", item.id);
                obj.put("text", item.text);
                obj.put("next", item.next);
                arr.put(obj);
            }
        } catch (Exception e) { Log.w(TAG, "serialize failed: " + e.getMessage()); }
        return arr.toString();
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static String readPrefsString(Context context, String key) {
        return prefs(context).getString(key, "[]");
    }

    private static void writePrefsString(Context context, String key, String value) {
        prefs(context).edit().putString(key, value).apply();
    }

    private static int stableId(String id) {
        return id == null ? 0 : (id.hashCode() & 0x7fffffff);
    }

    private static PendingIntent alarmPendingIntent(Context context, Item item, int flags) {
        Intent intent = new Intent(context, ReminderReceiver.class);
        intent.setAction(ACTION_REMINDER);
        intent.setData(Uri.parse("whimnote://reminder/" + Uri.encode(item.id)));
        intent.putExtra(EXTRA_ID, item.id);
        intent.putExtra(EXTRA_TEXT, item.text);
        return PendingIntent.getBroadcast(context, stableId(item.id), intent, flags | PendingIntent.FLAG_IMMUTABLE);
    }

    /** 取消某条提醒的本地闹钟（不存在的 PendingIntent 直接跳过）。 */
    private static void cancelAlarm(Context context, Item item) {
        AlarmManager am = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        try {
            PendingIntent pi = alarmPendingIntent(context, item, PendingIntent.FLAG_NO_CREATE);
            if (pi != null) { am.cancel(pi); pi.cancel(); }
        } catch (Exception e) { Log.w(TAG, "cancel alarm failed: " + e.getMessage()); }
    }

    private static void scheduleAlarm(Context context, Item item) {
        AlarmManager am = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (am == null) return;
        long trigger = item.next * 1000L;
        if (trigger <= System.currentTimeMillis() + 300L) return;
        PendingIntent pi = alarmPendingIntent(context, item, PendingIntent.FLAG_UPDATE_CURRENT);
        try {
            if (Build.VERSION.SDK_INT >= 31 && !am.canScheduleExactAlarms()) {
                // 未授予「闹钟和提醒」时退化为近似精确：会在 Doze 窗口内延迟。
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, trigger, pi);
            } else if (Build.VERSION.SDK_INT >= 23) {
                am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, trigger, pi);
            } else {
                am.setExact(AlarmManager.RTC_WAKEUP, trigger, pi);
            }
        } catch (SecurityException e) {
            Log.w(TAG, "exact alarm denied; falling back: " + e.getMessage());
            try { am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, trigger, pi); } catch (Exception ignored) {}
        }
    }

    static void createChannel(Context context) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = (NotificationManager) context.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null || nm.getNotificationChannel(CHANNEL_ID) != null) return;
        NotificationChannel channel = new NotificationChannel(CHANNEL_ID, "WhimNote 提醒", NotificationManager.IMPORTANCE_HIGH);
        channel.setDescription("任务与日程到点提醒；即使 WhimNote 未打开也会通知。");
        channel.enableVibration(true);
        channel.setShowBadge(true);
        channel.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        nm.createNotificationChannel(channel);
    }

    static void showNotification(Context context, String id, String text) {
        Context app = context.getApplicationContext();
        if (Build.VERSION.SDK_INT >= 33
                && app.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            Log.w(TAG, "notification permission not granted");
            return;
        }
        createChannel(app);
        NotificationManager nm = (NotificationManager) app.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) return;
        if (text == null || text.trim().isEmpty()) text = "提醒时间到了";
        int nid = stableId(id == null ? "whimnote" : id);
        Intent open = new Intent(app, MainActivity.class);
        open.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_NEW_TASK);
        if (id != null) open.putExtra(EXTRA_ID, id);
        PendingIntent content = PendingIntent.getActivity(app, nid, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(app, CHANNEL_ID)
                : new Notification.Builder(app);
        builder.setSmallIcon(R.drawable.ic_stat_whimnote)
                .setContentTitle("WhimNote 提醒")
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true)
                .setCategory(Notification.CATEGORY_REMINDER)
                .setPriority(Notification.PRIORITY_HIGH)
                .setDefaults(Notification.DEFAULT_ALL)
                .setWhen(System.currentTimeMillis())
                .setShowWhen(true)
                .setContentIntent(content);
        if (Build.VERSION.SDK_INT < 26) builder.setVibrate(new long[]{0L, 300L, 150L, 300L});
        try { nm.notify(nid, builder.build()); } catch (Exception e) { Log.w(TAG, "notify failed: " + e.getMessage()); }
    }
}
