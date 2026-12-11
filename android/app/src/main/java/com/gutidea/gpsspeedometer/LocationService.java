package com.gutidea.gpsspeedometer;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Build;
import android.os.Bundle;
import android.os.IBinder;
import android.os.Looper;
import android.util.Log;

import java.util.function.Consumer;

/**
 * Foreground location service: GPS fixes every second, also while the app is in the background
 * (a call, the screen off, another app). Shows the ongoing "Speed and camera alerts are on" notification
 * with a Stop button, which closes the app.
 */
public class LocationService extends Service implements LocationListener {
    static final String CHANNEL = "driving";
    static final String ACTION_STOP = "com.gutidea.gpsspeedometer.STOP";
    static volatile Consumer<Location> listener;
    static volatile Runnable onStopTapped;

    private LocationManager lm;

    static void start(Context c) {
        c.startForegroundService(new Intent(c, LocationService.class));
    }

    static void stop(Context c) {
        c.stopService(new Intent(c, LocationService.class));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && ACTION_STOP.equals(intent.getAction())) {
            Runnable r = onStopTapped;
            stopSelf();
            if (r != null) r.run();
            return START_NOT_STICKY;
        }
        Notification n = notification();
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
        else startForeground(1, n);
        if (lm == null) {
            Log.i(Sounds.TAG, "location service started");
            lm = getSystemService(LocationManager.class);
            try {
                lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 1000L, 0f, this, Looper.getMainLooper());
            } catch (SecurityException | IllegalArgumentException e) {
                lm = null;
                stopSelf();
            }
        }
        return START_NOT_STICKY;
    }

    private Notification notification() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        NotificationChannel ch = new NotificationChannel(CHANNEL, getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW);
        ch.setShowBadge(false);
        nm.createNotificationChannel(ch);
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class).setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, LocationService.class).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder b = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_stat_speed)
                .setContentTitle(getString(R.string.app_name))
                .setContentText(getString(R.string.notif_text))
                .setContentIntent(open)
                .setOngoing(true)
                .setCategory(Notification.CATEGORY_NAVIGATION)
                .addAction(new Notification.Action.Builder(null, getString(R.string.stop), stop).build());
        if (Build.VERSION.SDK_INT >= 31) b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        return b.build();
    }

    @Override
    public void onLocationChanged(Location l) {
        Consumer<Location> c = listener;
        if (c != null) c.accept(l);
    }

    // Older Android versions call these without default implementations.
    @Override
    public void onStatusChanged(String provider, int status, Bundle extras) { }

    @Override
    public void onProviderEnabled(String provider) { }

    @Override
    public void onProviderDisabled(String provider) { }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        stopSelf(); // app swiped away from recents: stop GPS
    }

    @Override
    public void onDestroy() {
        Log.i(Sounds.TAG, "location service stopped");
        if (lm != null) lm.removeUpdates(this);
        lm = null;
        stopForeground(STOP_FOREGROUND_REMOVE);
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
