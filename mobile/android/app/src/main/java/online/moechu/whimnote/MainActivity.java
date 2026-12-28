package online.moechu.whimnote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlarmManager;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.Settings;
import android.util.Log;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.SslErrorHandler;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

/**
 * WhimNote Android shell（HarmonyOS 4.2 兼容）。
 * Web 界面与登录来自公网 https://moechu.online/whimnote/；原生层负责本地提醒闹钟、
 * 通知权限/精确闹钟、文件上传/下载、外链、返回键与断网友好页——不是纯 WebView 壳。
 */
public class MainActivity extends Activity {
    private static final String TAG = "WhimNoteMain";
    public static final String START_URL = "https://moechu.online/whimnote/";
    private static final String ALLOWED_HOST = "moechu.online";
    private static final int REQ_FILE_CHOOSER = 4101;
    private static final int REQ_NOTIFICATION = 4102;

    private WebView webView;
    private ValueCallback<Uri[]> filePathCallback;
    private WhimBridge bridge;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        configureWindow();

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.whim_bg));
        webView = new WebView(this);
        webView.setBackgroundColor(getColor(R.color.whim_bg));
        webView.setLayoutParams(new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(webView);
        setContentView(root);

        configureWebView();
        bridge = new WhimBridge(this);
        webView.addJavascriptInterface(bridge, "WhimNative");
        webView.loadUrl(START_URL);
    }

    @SuppressWarnings("deprecation")
    private void configureWindow() {
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_DRAWS_SYSTEM_BAR_BACKGROUNDS);
        getWindow().setStatusBarColor(getColor(R.color.whim_bg));
        getWindow().setNavigationBarColor(getColor(R.color.whim_accent));
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        ReminderScheduler.createChannel(this);
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void configureWebView() {
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        if (Build.VERSION.SDK_INT >= 21) cookies.setAcceptThirdPartyCookies(webView, false);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setLoadsImagesAutomatically(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setSupportMultipleWindows(false);
        settings.setUserAgentString(settings.getUserAgentString() + " WhimNoteAndroid/0.6.0");

        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return request != null && handleUri(request.getUrl());
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                CookieManager.getInstance().flush();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) showOfflinePage(view);
            }

            @Override
            public void onReceivedSslError(WebView view, SslErrorHandler handler, android.net.http.SslError error) {
                handler.cancel();
                Toast.makeText(MainActivity.this, "证书校验失败，已取消加载", Toast.LENGTH_LONG).show();
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) { filePathCallback.onReceiveValue(null); }
                filePathCallback = callback;
                Intent intent = null;
                try { intent = params.createIntent(); } catch (Exception ignored) {}
                if (intent == null) {
                    intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.setType("*/*");
                }
                intent.addCategory(Intent.CATEGORY_OPENABLE);
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(Intent.createChooser(intent, "选择文件"), REQ_FILE_CHOOSER);
                    return true;
                } catch (ActivityNotFoundException e) {
                    filePathCallback = null;
                    callback.onReceiveValue(null);
                    Toast.makeText(MainActivity.this, "没有可用的文件选择器", Toast.LENGTH_SHORT).show();
                    return false;
                }
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            if (url == null) return;
            if (url.startsWith("http://") || url.startsWith("https://")) {
                enqueueSystemDownload(url, userAgent, contentDisposition, mimetype);
            }
        });
    }

    /** moechu.online 内页留在 App；外部链接交给系统浏览器/其他 App。 */
    private boolean handleUri(Uri uri) {
        if (uri == null) return false;
        String scheme = uri.getScheme();
        String host = uri.getHost();
        boolean http = "http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme);
        if (http) {
            boolean own = ALLOWED_HOST.equalsIgnoreCase(host) || ("www." + ALLOWED_HOST).equalsIgnoreCase(host);
            if (own) {
                if ("http".equalsIgnoreCase(scheme)) {
                    String path = uri.getEncodedPath();
                    String query = uri.getEncodedQuery();
                    String fragment = uri.getEncodedFragment();
                    webView.loadUrl("https://" + ALLOWED_HOST + (path == null ? "/" : path)
                            + (query == null ? "" : "?" + query) + (fragment == null ? "" : "#" + fragment));
                    return true;
                }
                return false;
            }
            openExternal(uri);
            return true;
        }
        if ("javascript".equalsIgnoreCase(scheme) || "about".equalsIgnoreCase(scheme) || "data".equalsIgnoreCase(scheme)) return false;
        openExternal(uri);
        return true;
    }

    private void openExternal(Uri uri) {
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "没有可打开此链接的应用", Toast.LENGTH_SHORT).show();
        }
    }

    private void showOfflinePage(WebView view) {
        String html = "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
                + "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>暂时连不上</title>"
                + "<style>body{margin:0;background:#f4f2ed;color:#23211d;font-family:'Microsoft YaHei',sans-serif;display:flex;min-height:100vh;align-items:center;justify-content:center}"
                + ".box{padding:28px;text-align:center;max-width:340px}.logo{width:64px;height:64px;border-radius:20px;background:#2f6b57;color:#fff;display:flex;align-items:center;justify-content:center;font-size:30px;font-weight:800;margin:0 auto 16px}"
                + "h1{font-size:22px;margin:0 0 8px}p{font-size:14px;line-height:1.7;color:#57524a;margin:0 0 20px}"
                + "button{background:#2f6b57;color:#fff;border:0;border-radius:12px;padding:12px 26px;font-size:15px}</style></head>"
                + "<body><div class=\"box\"><div class=\"logo\">W</div><h1>暂时连不上 WhimNote</h1>"
                + "<p>请检查网络后重试。你的记录与提醒仍保存在远端服务器，不会因为这里断开而丢失。</p>"
                + "<button onclick=\"location.href='https://moechu.online/whimnote/'\">重新加载</button></div></body></html>";
        view.loadDataWithBaseURL("https://moechu.online/whimnote/", html, "text/html", "utf-8", null);
    }

    private void enqueueSystemDownload(String url, String userAgent, String contentDisposition, String mimetype) {
        try {
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null) request.addRequestHeader("Cookie", cookie);
            String name = URLUtil.guessFileName(url, contentDisposition, mimetype);
            if (name == null || name.trim().isEmpty()) name = "whimnote-download";
            request.setTitle(name);
            request.setDescription("WhimNote 下载");
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "WhimNote/" + name);
            DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
            if (manager != null) {
                manager.enqueue(request);
                Toast.makeText(this, "已开始下载", Toast.LENGTH_SHORT).show();
            }
        } catch (Exception e) {
            Log.w(TAG, "download failed: " + e.getMessage());
            Toast.makeText(this, "下载失败，请重试", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == REQ_FILE_CHOOSER) {
            if (filePathCallback == null) { super.onActivityResult(requestCode, resultCode, data); return; }
            Uri[] results = null;
            if (resultCode == RESULT_OK && data != null) {
                ClipData clip = data.getClipData();
                if (clip != null) {
                    List<Uri> list = new ArrayList<>();
                    for (int i = 0; i < clip.getItemCount(); i++) {
                        Uri uri = clip.getItemAt(i).getUri();
                        if (uri != null) list.add(uri);
                    }
                    if (!list.isEmpty()) results = list.toArray(new Uri[0]);
                } else if (data.getData() != null) {
                    results = new Uri[]{data.getData()};
                } else if (data.getDataString() != null) {
                    results = new Uri[]{Uri.parse(data.getDataString())};
                }
            }
            filePathCallback.onReceiveValue(results);
            filePathCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    public void ensureNotificationPermission() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFICATION);
        }
    }

    public void openExactAlarmPromptIfNeeded() {
        if (Build.VERSION.SDK_INT < 31) return;
        try {
            AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (am == null || am.canScheduleExactAlarms()) return;
            SharedPreferences prefs = getSharedPreferences(ReminderScheduler.PREFS, MODE_PRIVATE);
            if (prefs.getBoolean("exact_prompted", false)) return;
            prefs.edit().putBoolean("exact_prompted", true).apply();
            startActivity(new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM, Uri.parse("package:" + getPackageName())));
        } catch (Exception e) {
            Log.w(TAG, "exact alarm settings unavailable: " + e.getMessage());
            try {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:" + getPackageName())));
            } catch (Exception ignored) {}
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_NOTIFICATION) openExactAlarmPromptIfNeeded();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) {
            webView.onResume();
            webView.evaluateJavascript("window.dispatchEvent(new Event('whimnote-mobile-resume'))", null);
        }
    }

    @Override
    protected void onPause() {
        if (webView != null) {
            webView.onPause();
            CookieManager.getInstance().flush();
        }
        super.onPause();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) { webView.goBack(); }
        else { super.onBackPressed(); }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (webView != null) webView.evaluateJavascript("window.dispatchEvent(new Event('whimnote-mobile-resume'))", null);
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}
