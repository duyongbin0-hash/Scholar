package com.duyongbin.scholar;

import android.app.Activity;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.ContentValues;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.view.View;
import android.view.Window;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import java.io.OutputStream;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** A window onto the cloud Scholar. Pages, design and data all live on the server. */
public class MainActivity extends Activity {
    private static final String HOST = "example.com";
    private static final String HOME = "https://" + HOST + "/scholar/";
    private static final int PICK_FILES = 1;
    private static final Pattern UTF8_NAME = Pattern.compile("filename\\*\\s*=\\s*utf-8''([^;]+)", Pattern.CASE_INSENSITIVE);

    private WebView web;
    private ValueCallback<Uri[]> pendingFiles;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getPreferences(MODE_PRIVATE);
        paintFrame(prefs.getInt("background", 0xffffffff), prefs.getBoolean("dark", false));
        createWebView();
        if (state == null || web.restoreState(state) == null) {
            web.loadUrl(HOME);
        }
    }

    private static boolean isScholar(Uri uri) {
        return "https".equals(uri.getScheme()) && HOST.equals(uri.getHost())
                && uri.getPath() != null && uri.getPath().startsWith("/scholar/");
    }

    private void createWebView() {
        web = new WebView(this);
        web.setBackgroundColor(getPreferences(MODE_PRIVATE).getInt("background", 0xffffffff));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setTextZoom(100);
        s.setUserAgentString(s.getUserAgentString() + " ScholarApp/1.0");
        // The view only ever shows pages from HOME (see shouldOverrideUrlLoading).
        web.addJavascriptInterface(new Bridge(), "ScholarApp");

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                if (isScholar(uri)) {
                    return false;
                }
                String scheme = uri.getScheme();
                if ("https".equals(scheme) || "http".equals(scheme) || "mailto".equals(scheme)) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE));
                    } catch (ActivityNotFoundException e) {
                        toast("没有可以打开这个链接的应用");
                    }
                }
                return true;
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    view.loadDataWithBaseURL(HOME, offlinePage(), "text/html", "utf-8", HOME);
                }
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                // Android stopped the page to free memory: build a new one instead of crashing.
                createWebView();
                web.loadUrl(HOME);
                view.destroy();
                return true;
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (pendingFiles != null) {
                    pendingFiles.onReceiveValue(null);
                }
                pendingFiles = callback;
                Intent pick = new Intent(Intent.ACTION_GET_CONTENT)
                        .addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("*/*")
                        .putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                try {
                    startActivityForResult(Intent.createChooser(pick, "选择文件"), PICK_FILES);
                } catch (ActivityNotFoundException e) {
                    pendingFiles = null;
                    toast("没有可以选择文件的应用");
                    return false;
                }
                return true;
            }
        });

        web.setDownloadListener((url, agent, disposition, mime, length) -> download(url, agent, disposition, mime));
        setContentView(web);
    }

    private void download(String url, String agent, String disposition, String mime) {
        Uri uri = Uri.parse(url);
        if (!isScholar(uri)) {
            return;
        }
        String name = fileName(url, disposition, mime);
        try {
            DownloadManager.Request r = new DownloadManager.Request(uri)
                    .setTitle(name)
                    .setMimeType(mime)
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name)
                    .addRequestHeader("User-Agent", agent);
            String cookie = CookieManager.getInstance().getCookie(url);
            if (cookie != null) {
                r.addRequestHeader("Cookie", cookie);
            }
            ((DownloadManager) getSystemService(DOWNLOAD_SERVICE)).enqueue(r);
            toast("正在下载到「下载」文件夹：" + name);
        } catch (RuntimeException e) {
            toast("下载失败，请重试");
        }
    }

    static String fileName(String url, String disposition, String mime) {
        String name = null;
        Matcher m = UTF8_NAME.matcher(disposition == null ? "" : disposition);
        if (m.find()) {
            try {
                name = URLDecoder.decode(m.group(1).trim().replace("+", "%2B"), "UTF-8");
            } catch (Exception ignored) {
                // fall through to Android's own guess
            }
        }
        if (name == null || name.isEmpty()) {
            name = URLUtil.guessFileName(url, disposition, mime);
        }
        return name.replaceAll("[\\\\/:*?\"<>|\\x00-\\x1f]", "_");
    }

    private final class Bridge {
        /** The page reports its colors so that the system bars match it. */
        @JavascriptInterface
        public void setColors(String background, boolean dark) {
            final int color;
            try {
                color = Color.parseColor(background);
            } catch (IllegalArgumentException e) {
                return;
            }
            getPreferences(MODE_PRIVATE).edit().putInt("background", color).putBoolean("dark", dark).apply();
            runOnUiThread(() -> {
                paintFrame(color, dark);
                if (Build.VERSION.SDK_INT >= 31) {
                    // Android shows this before the app runs; it remembers the theme for the next start.
                    getSplashScreen().setSplashScreenTheme(dark ? R.style.App_Dark : R.style.App);
                }
            });
        }

        /** Saves text that exists only in the page, such as a drawn SVG figure. */
        @JavascriptInterface
        public void saveText(String name, String mime, String text) {
            ContentValues v = new ContentValues();
            v.put("_display_name", name.replaceAll("[\\\\/:*?\"<>|]", "_"));
            v.put("mime_type", mime);
            v.put("relative_path", Environment.DIRECTORY_DOWNLOADS);
            String result = "已保存到「下载」文件夹：" + name;
            try {
                Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                try (OutputStream out = getContentResolver().openOutputStream(uri)) {
                    out.write(text.getBytes(StandardCharsets.UTF_8));
                }
            } catch (Exception e) {
                result = "保存失败，请重试";
            }
            final String message = result;
            runOnUiThread(() -> toast(message));
        }
    }

    private void paintFrame(int color, boolean dark) {
        Window w = getWindow();
        w.setStatusBarColor(color);
        w.setNavigationBarColor(color);
        w.getDecorView().setBackgroundColor(color);
        int light = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        w.getDecorView().setSystemUiVisibility(dark ? 0 : light);
    }

    private String offlinePage() {
        boolean dark = getPreferences(MODE_PRIVATE).getBoolean("dark", false);
        return "<!DOCTYPE html><meta name=viewport content='width=device-width'><style>body{margin:0;height:100vh;display:flex;"
                + "flex-direction:column;align-items:center;justify-content:center;gap:16px;" + (dark ? "background:#161b24;color:#e6ecf5;" : "background:#ffffff;color:#1f2430;")
                + "font:16px sans-serif}a{padding:12px 28px;border-radius:8px;background:#7ba3ff;color:#0b1020;"
                + "text-decoration:none;font-weight:bold}</style><div>连接不上云端 Scholar，请检查网络</div>"
                + "<a href='" + HOME + "'>重试</a>";
    }

    private void toast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request != PICK_FILES || pendingFiles == null) {
            return;
        }
        Uri[] files = null;
        if (result == RESULT_OK && data != null) {
            if (data.getClipData() != null) {
                files = new Uri[data.getClipData().getItemCount()];
                for (int i = 0; i < files.length; i++) {
                    files[i] = data.getClipData().getItemAt(i).getUri();
                }
            } else if (data.getData() != null) {
                files = new Uri[] {data.getData()};
            }
        }
        pendingFiles.onReceiveValue(files);
        pendingFiles = null;
    }

    @Override
    public void onBackPressed() {
        // Close an open panel first; otherwise leave the app but keep the page alive.
        web.evaluateJavascript("window.scholarBack ? window.scholarBack() : null", handled -> {
            if ("null".equals(handled) && web.canGoBack()) {
                web.goBack(); // on the download page
            } else if (!"true".equals(handled)) {
                moveTaskToBack(true);
            }
        });
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onPause() {
        super.onPause();
        web.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
    }

    @Override
    protected void onDestroy() {
        web.destroy();
        super.onDestroy();
    }
}
