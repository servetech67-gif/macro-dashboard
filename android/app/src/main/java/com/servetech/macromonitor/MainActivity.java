package com.servetech.macromonitor;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.Log;
import android.view.MotionEvent;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;
import android.window.OnBackInvokedDispatcher;

import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.GeneralSecurityException;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private static final long RELOAD_AFTER_MS = 60 * 60 * 1000;
    private static final long PROBE_MS = 10 * 1000;

    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private WebView web;
    private SwipeRefreshLayout refresh;
    private boolean failed;
    private boolean innerScroll;
    private long loadedAt;

    private boolean started;

    /** 사본을 보여 주는 동안 뒤에서 접속을 확인하고, 되면 최신 화면을 불러온다. */
    private final Runnable probe = () -> io.execute(() -> {
        boolean ok;
        try {
            Site.get(Site.PAGE);
            ok = true;
        } catch (IOException e) {
            ok = false;
        }
        boolean online = ok;
        runOnUiThread(() -> {
            if (!started || !failed) return;
            if (online) load();
            else probeLater();
        });
    });

    @Override
    @SuppressLint({"SetJavaScriptEnabled", "ClickableViewAccessibility"})
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.addJavascriptInterface(new Bridge(), "MMApp"); // 이 WebView는 Site.HOST 밖으로 나가지 않는다
        // 온라인이면 항상 새로 받는다. 오프라인 화면은 따로 저장한 사본을 쓴다.
        web.getSettings().setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setBackgroundColor(getColor(R.color.page));
        web.setWebViewClient(new Client());

        refresh = new SwipeRefreshLayout(this);
        // 크기를 적지 않으면 wrap_content가 되고, 그러면 WebView가 화면 높이(vh)를 0으로 계산해 창이 접힌다
        refresh.addView(web, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        refresh.setOnRefreshListener(this::load);
        // 페이지 안의 표를 위로 되감는 동작이 새로고침으로 잡히지 않게 한다.
        web.setOnTouchListener((v, e) -> {
            if (e.getActionMasked() == MotionEvent.ACTION_DOWN) {
                innerScroll = false;
                float d = getResources().getDisplayMetrics().density;
                web.evaluateJavascript(String.format(Locale.US,
                        "(function(){var e=document.elementFromPoint(%f,%f);return !!(e&&e.closest('.scroll'))})()",
                        e.getX() / d, e.getY() / d), r -> innerScroll = "true".equals(r));
            }
            return false;
        });
        refresh.setOnChildScrollUpCallback((p, c) -> innerScroll || web.getScrollY() > 0);

        FrameLayout root = new FrameLayout(this);
        root.addView(refresh, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        if (Build.VERSION.SDK_INT >= 30) {
            root.setOnApplyWindowInsetsListener((v, i) -> {
                Insets b = i.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(b.left, b.top, b.right, b.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        setContentView(root);

        if (Build.VERSION.SDK_INT >= 33) { // 안드로이드 16부터는 onBackPressed가 불리지 않는다
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, this::back);
        }

        StaleWorker.schedule(this);
        if (Build.VERSION.SDK_INT >= 33 && state == null
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    @Override
    @SuppressLint("GestureBackNavigation") // 안드로이드 12 이하용. 13부터는 위에서 등록한 back()이 불린다
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        back();
    }

    /** 페이지에 열린 창이 있으면 그 창만 닫고, 없으면 앱을 뒤로 보낸다. */
    private void back() {
        web.evaluateJavascript("!!(window.mmBack&&mmBack())", closed -> {
            if (!"true".equals(closed)) moveTaskToBack(true);
        });
    }

    @Override
    protected void onStart() {
        super.onStart();
        started = true;
        if (loadedAt == 0 || SystemClock.elapsedRealtime() - loadedAt > RELOAD_AFTER_MS) load();
    }

    @Override
    protected void onStop() {
        started = false;
        web.removeCallbacks(probe);
        super.onStop();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        load();
    }

    @Override
    protected void onDestroy() {
        io.shutdown();
        web.destroy();
        super.onDestroy();
    }

    private void probeLater() {
        web.removeCallbacks(probe);
        if (started) web.postDelayed(probe, PROBE_MS);
    }

    private void load() {
        web.removeCallbacks(probe);
        failed = false;
        loadedAt = SystemClock.elapsedRealtime();
        web.loadUrl(Site.PAGE);
    }

    private File saved() {
        return new File(getFilesDir(), "last.html");
    }

    /** 방금 본 화면을 잠긴 그대로 저장한다. */
    private void remember() {
        io.execute(() -> {
            try {
                File tmp = new File(getFilesDir(), "last.html.tmp");
                Files.write(tmp.toPath(), Site.get(Site.PAGE).getBytes(StandardCharsets.UTF_8));
                Files.move(tmp.toPath(), saved().toPath(), StandardCopyOption.REPLACE_EXISTING);
                Log.i("MacroMonitor", "온라인 화면 저장");
            } catch (Exception ignored) {
                // 다음에 열 때 다시 저장한다.
            }
        });
    }

    private void showSaved() {
        if (failed) return;
        failed = true;
        loadedAt = 0; // 다시 열면 바로 재시도
        String html;
        try {
            html = new String(Files.readAllBytes(saved().toPath()), StandardCharsets.UTF_8);
            Toast.makeText(this, "연결할 수 없어 마지막으로 본 화면을 표시합니다", Toast.LENGTH_LONG).show();
        } catch (IOException e) {
            html = "<meta name=viewport content='width=device-width'><p style='padding:24px;font-size:17px'>"
                    + "인터넷에 연결한 뒤 아래로 당겨 새로고침하세요.</p>";
        }
        web.loadDataWithBaseURL(Site.PAGE, html, "text/html", "utf-8", null);
        probeLater();
    }

    /** 잠금 화면(lock.html)이 부른다. 키를 앱에 두어 다음부터 바로 연다. */
    private class Bridge {
        @JavascriptInterface
        public String key() {
            return Site.key(MainActivity.this);
        }

        @JavascriptInterface
        public void save(String key) {
            Site.prefs(MainActivity.this).edit().putString("key", key).commit();
        }

        /** 실시간 시세 창을 연다. 키가 없는 별도 프로세스다. */
        @JavascriptInterface
        public void live() {
            runOnUiThread(() -> startActivity(new Intent(MainActivity.this, LiveActivity.class)));
        }

        /** 화면에서 WebCrypto를 쓸 수 없을 때(오프라인 사본 등) 대신 연다. 열지 못하면 빈 글. */
        @JavascriptInterface
        public String open(String box, String use) {
            try {
                return Vault.open(Site.key(MainActivity.this), box, use);
            } catch (GeneralSecurityException | IOException | RuntimeException e) {
                return "";
            }
        }
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            return !Site.HOST.equals(r.getUrl().getHost()); // 대시보드 밖으로 나가지 않는다
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (!r.isForMainFrame()) return;
            Log.w("MacroMonitor", "연결 실패 " + e.getErrorCode() + " " + e.getDescription());
            showSaved();
        }

        @Override
        public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
            if (!r.isForMainFrame()) return;
            Log.w("MacroMonitor", "HTTP " + e.getStatusCode());
            showSaved();
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            refresh.setRefreshing(false);
            if (!failed && !io.isShutdown()) remember();
        }
    }
}
