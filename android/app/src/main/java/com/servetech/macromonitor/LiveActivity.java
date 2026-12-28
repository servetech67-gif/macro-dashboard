package com.servetech.macromonitor;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

/**
 * 실시간 시세 창. 트레이딩뷰 위젯(다른 회사의 코드)이 도는 곳이라 원래 화면과 완전히 떼어 놓는다.
 * 별도 프로세스(:live)와 별도 WebView 저장소를 쓰고, 여는 키를 꺼내는 다리(MMApp)를 붙이지 않는다. live.html 밖의 주소는 이 창에서 열지 않는다.
 */
public class LiveActivity extends Activity {
    private static boolean separated;
    private WebView web;

    @Override
    @SuppressLint("SetJavaScriptEnabled")
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!separated && Build.VERSION.SDK_INT >= 28) WebView.setDataDirectorySuffix("live"); // 이 프로세스에서 WebView를 만들기 전에 한 번만
        separated = true;
        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        web.setBackgroundColor(getColor(R.color.live));
        web.setWebViewClient(new Client());

        FrameLayout root = new FrameLayout(this);
        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        if (Build.VERSION.SDK_INT >= 30) {
            root.setOnApplyWindowInsetsListener((v, i) -> {
                Insets b = i.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(b.left, b.top, b.right, b.bottom);
                return WindowInsets.CONSUMED;
            });
        }
        setContentView(root);
        web.loadUrl(Site.LIVE);
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        ((ViewGroup) web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }

    private void offline() {
        web.loadDataWithBaseURL(null, "<meta name=viewport content='width=device-width'><body style='background:#0b1424;color:#e8eefb'>"
                + "<p style='padding:24px;font-size:17px'>연결할 수 없습니다. 인터넷에 연결한 뒤 다시 열어 주세요.</p>", "text/html", "utf-8", null);
    }

    private class Client extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            if (!r.isForMainFrame()) return false; // 위젯 틀. 어디를 띄울지는 live.html의 CSP가 정한다
            Uri u = r.getUrl();
            if (Site.LIVE.equals(u.buildUpon().fragment(null).build().toString())) return false;
            if (Site.HOST.equals(u.getHost())) {
                finish(); // "뒤로". 원래 화면은 이 창에서 열지 않는다
            } else if ("https".equals(u.getScheme()) && r.hasGesture()) {
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u).addCategory(Intent.CATEGORY_BROWSABLE)); // 트레이딩뷰 링크는 브라우저로
                } catch (ActivityNotFoundException ignored) {
                    // 브라우저가 없으면 아무것도 하지 않는다
                }
            }
            return true;
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (r.isForMainFrame()) offline();
        }

        @Override
        public void onReceivedHttpError(WebView v, WebResourceRequest r, WebResourceResponse e) {
            if (r.isForMainFrame()) offline();
        }
    }
}
