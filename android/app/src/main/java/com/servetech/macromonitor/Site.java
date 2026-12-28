package com.servetech.macromonitor;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** 웹 대시보드 주소, 내려받기, 여는 키 저장. */
final class Site {
    static final String HOST = "servetech67-gif.github.io";
    static final String PAGE = "https://" + HOST + "/macro-dashboard/";
    static final String LIVE = PAGE + "live.html";
    private static final String STATUS = PAGE + "status.json";

    private Site() {}

    static String get(String url) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(15000);
        c.setReadTimeout(20000);
        try {
            if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[8192];
                for (int n; (n = in.read(buf)) > 0; ) out.write(buf, 0, n);
                return new String(out.toByteArray(), StandardCharsets.UTF_8);
            }
        } finally {
            c.disconnect();
        }
    }

    /** 마지막 정상 갱신 시각(updated)만 들어 있다. */
    static JSONObject status() throws IOException, JSONException {
        return new JSONObject(get(STATUS));
    }

    /** 비밀번호 자체가 아니라 비밀번호에서 만든 키다. 앱 전용 저장소에 두고 백업하지 않는다(allowBackup=false). */
    static String key(Context c) {
        return prefs(c).getString("key", "");
    }

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("state", Context.MODE_PRIVATE);
    }
}
