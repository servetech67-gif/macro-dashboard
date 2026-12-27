package com.servetech.macromonitor;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

import androidx.annotation.NonNull;
import androidx.work.BackoffPolicy;
import androidx.work.Constraints;
import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.NetworkType;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

import org.json.JSONException;

import java.io.IOException;
import java.time.Duration;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Locale;
import java.util.concurrent.TimeUnit;

/** 매일 09:00 KST 무렵 확인하고, 마지막 갱신이 2일을 넘으면 알린다. 갱신 시각은 잠겨 있지 않아 비밀번호가 필요 없다. */
public class StaleWorker extends Worker {
    private static final ZoneId KST = ZoneId.of("Asia/Seoul");
    private static final String NAME = "stale";
    private static final String CHANNEL = "stale";
    private static final Duration STALE = Duration.ofDays(2);
    private static final int MAX_RETRY = 4; // 30, 60, 90, 120분 뒤

    public StaleWorker(@NonNull Context c, @NonNull WorkerParameters p) {
        super(c, p);
    }

    static void schedule(Context c) {
        // 1.0.10까지 있던 판정 확인 작업, 알림 설정, 저장한 판정을 치운다
        WorkManager.getInstance(c).cancelUniqueWork("verdict");
        c.getSystemService(NotificationManager.class).deleteNotificationChannel("verdict");
        Site.prefs(c).edit().remove("verdict").apply();
        enqueue(c, ExistingPeriodicWorkPolicy.KEEP);
    }

    private static void enqueue(Context c, ExistingPeriodicWorkPolicy policy) {
        ZonedDateTime now = ZonedDateTime.now(KST);
        ZonedDateTime next = now.toLocalDate().atTime(9, 0).atZone(KST);
        if (!next.isAfter(now)) next = next.plusDays(1);
        WorkManager.getInstance(c).enqueueUniquePeriodicWork(NAME, policy,
                new PeriodicWorkRequest.Builder(StaleWorker.class, 24, TimeUnit.HOURS)
                        .setNextScheduleTimeOverride(next.toInstant().toEpochMilli())
                        .setConstraints(new Constraints.Builder()
                                .setRequiredNetworkType(NetworkType.CONNECTED).build())
                        .setBackoffCriteria(BackoffPolicy.LINEAR, 30, TimeUnit.MINUTES)
                        .build());
    }

    @NonNull
    @Override
    public Result doWork() {
        boolean fresh = false;
        try {
            ZonedDateTime updated = OffsetDateTime.parse(Site.status().getString("updated")).atZoneSameInstant(KST);
            fresh = updated.toLocalDate().equals(LocalDate.now(KST));
            Site.prefs(getApplicationContext()).edit().putString("updated", updated.toOffsetDateTime().toString()).commit();
            Log.i("MacroMonitor", "갱신 시각 확인");
        } catch (IOException | JSONException | RuntimeException e) {
            Log.w("MacroMonitor", "갱신 시각 확인 실패", e); // 아래에서 재시도한다.
        }
        checkStale(); // 받지 못했으면 마지막으로 확인된 갱신 시각으로 본다
        // 웹 갱신이 늦어 아직 어제 자료면 나중에 다시 본다.
        if (!fresh && getRunAttemptCount() < MAX_RETRY) return Result.retry();
        enqueue(getApplicationContext(), ExistingPeriodicWorkPolicy.UPDATE); // 다음 09:00로 고정(밀림 방지)
        return Result.success();
    }

    private void checkStale() {
        Context c = getApplicationContext();
        String saved = Site.prefs(c).getString("updated", null);
        if (saved == null) return;
        ZonedDateTime updated = OffsetDateTime.parse(saved).atZoneSameInstant(KST);
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (Duration.between(updated, ZonedDateTime.now(KST)).compareTo(STALE) <= 0) {
            nm.cancel(2);
            return;
        }
        String today = LocalDate.now(KST).toString();
        if (today.equals(Site.prefs(c).getString("staleNotified", null))) return; // 하루 한 번만
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "갱신 지연", NotificationManager.IMPORTANCE_DEFAULT));
        String text = "마지막 정상 갱신: " + updated.format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm", Locale.US));
        PendingIntent open = PendingIntent.getActivity(c, 0,
                new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        nm.notify(2, new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("갱신이 2일 넘게 멈췄습니다")
                .setContentText(text)
                .setContentIntent(open)
                .setAutoCancel(true)
                .build());
        Site.prefs(c).edit().putString("staleNotified", today).commit();
    }
}
