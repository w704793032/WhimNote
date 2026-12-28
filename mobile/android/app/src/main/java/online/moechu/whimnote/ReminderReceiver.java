package online.moechu.whimnote;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

public class ReminderReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !ReminderScheduler.ACTION_REMINDER.equals(intent.getAction())) return;
        String id = intent.getStringExtra(ReminderScheduler.EXTRA_ID);
        String text = intent.getStringExtra(ReminderScheduler.EXTRA_TEXT);
        ReminderScheduler.showNotification(context, id, text);
        if (id != null) ReminderScheduler.removeFired(context, id);
    }
}
