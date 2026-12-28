package online.moechu.whimnote;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** 重启或应用升级后按上次同步的提醒列表恢复本地闹钟。 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) return;
        String action = intent.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            ReminderScheduler.rescheduleStored(context);
        }
    }
}
