package online.moechu.whimnote;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.util.Base64;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;

/** 把页面里的 Blob（导出 HTML / Markdown / ICS / JSONL 备份）保存到手机「下载」目录。 */
final class FileSaver {
    private static final String TAG = "WhimNoteFile";
    private static final String FOLDER = "WhimNote";

    private FileSaver() {}

    static String saveBase64(Context context, String filename, String mime, String base64) {
        if (base64 == null || base64.isEmpty()) return null;
        if (base64.startsWith("data:")) {
            int comma = base64.indexOf(',');
            if (comma >= 0) base64 = base64.substring(comma + 1);
        }
        final byte[] bytes;
        try { bytes = Base64.decode(base64, Base64.DEFAULT); } catch (Exception e) { Log.w(TAG, "bad base64: " + e.getMessage()); return null; }
        String safe = sanitize(filename);
        String type = (mime == null || mime.trim().isEmpty()) ? "application/octet-stream" : mime.trim();
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                ContentResolver resolver = context.getContentResolver();
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, safe);
                values.put(MediaStore.Downloads.MIME_TYPE, type);
                values.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/" + FOLDER);
                values.put(MediaStore.Downloads.IS_PENDING, 1);
                Uri uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) return null;
                try (OutputStream out = resolver.openOutputStream(uri)) {
                    if (out == null) return null;
                    out.write(bytes);
                    out.flush();
                }
                ContentValues done = new ContentValues();
                done.put(MediaStore.Downloads.IS_PENDING, 0);
                resolver.update(uri, done, null, null);
                return "下载/" + FOLDER + "/" + safe;
            }
            File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), FOLDER);
            if (!dir.exists() && !dir.mkdirs()) throw new IllegalStateException("mkdir failed");
            File target = new File(dir, safe);
            try (FileOutputStream out = new FileOutputStream(target)) { out.write(bytes); out.flush(); }
            return target.getAbsolutePath();
        } catch (Exception e) {
            Log.w(TAG, "media save failed, fallback: " + e.getMessage());
            try {
                File dir = new File(context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), FOLDER);
                if (!dir.exists() && !dir.mkdirs()) throw new IllegalStateException("mkdir failed");
                File target = new File(dir, safe);
                try (FileOutputStream out = new FileOutputStream(target)) { out.write(bytes); out.flush(); }
                return target.getAbsolutePath();
            } catch (Exception fallback) {
                Log.w(TAG, "fallback save failed: " + fallback.getMessage());
                return null;
            }
        }
    }

    private static String sanitize(String name) {
        String value = name == null ? "" : name.trim();
        if (value.isEmpty()) value = "whimnote-file";
        value = value.replaceAll("[\\\\/:*?\"<>|\\p{Cntrl}]", "_");
        value = value.replaceAll("^\\.+", "_");
        if (value.length() > 120) value = value.substring(0, 120);
        return value;
    }
}
