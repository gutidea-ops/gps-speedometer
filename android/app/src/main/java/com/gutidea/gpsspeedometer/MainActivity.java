package com.gutidea.gpsspeedometer;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.graphics.Insets;
import android.location.Location;
import android.net.ConnectivityManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.util.Locale;

/**
 * The app's only screen: the live site in a WebView, kept running when the app is in the background.
 *
 * The page (index.html) sees window.AndroidApp and then takes its GPS from {@link LocationService}
 * (a foreground service, so fixes keep coming during calls, with the screen off or in other apps) and
 * plays beeps and speech through {@link Sounds}. Camera and speed-limit data stay on the website, so
 * weekly updates reach the app without a new APK.
 */
public class MainActivity extends Activity {
    static final String HOME = "https://gps-speedometer.onrender.com/";
    static final String HOST = "gps-speedometer.onrender.com";
    private static final int REQ_LOCATION = 1, REQ_NOTIFICATIONS = 2;

    private WebView web;
    private Sounds sounds;
    private SharedPreferences prefs;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences("app", MODE_PRIVATE);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        // Test builds only (debuggable): let the emulator test drive the page through DevTools.
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) WebView.setWebContentsDebuggingEnabled(true);
        web = new WebView(this);
        web.setBackgroundColor(0xFF0B0D10);
        setContentView(web);
        if (Build.VERSION.SDK_INT >= 35) {
            // Android 15 draws apps edge to edge: keep the page clear of the status and navigation bars.
            web.setOnApplyWindowInsetsListener((View v, WindowInsets in) -> {
                Insets b = in.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                v.setPadding(b.left, b.top, b.right, b.bottom);
                return WindowInsets.CONSUMED;
            });
        }

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUserAgentString(s.getUserAgentString() + " GPSSpeedometerAndroid");
        s.setCacheMode(isOnline() ? WebSettings.LOAD_DEFAULT : WebSettings.LOAD_CACHE_ELSE_NETWORK);
        // Keep the page's renderer at full priority when the app isn't on screen, so alerts still run.
        web.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);
        web.addJavascriptInterface(new Bridge(), "AndroidApp");
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                if (HOST.equals(u.getHost())) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); } catch (Exception ignored) { }
                return true; // other sites open in the browser, never in the app
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) showOffline();
            }

            @Override
            public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
                recreate(); // the page's process was stopped by the system: start the screen again
                return true;
            }
        });

        sounds = new Sounds(this);
        LocationService.listener = this::sendLocation;
        LocationService.onStopTapped = () -> runOnUiThread(this::finishAndRemoveTask);
        web.loadUrl(HOME);
    }

    private boolean isOnline() {
        ConnectivityManager cm = getSystemService(ConnectivityManager.class);
        return cm == null || cm.getActiveNetwork() != null;
    }

    private void showOffline() {
        String html = "<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'>"
                + "<body style='background:#0b0d10;color:#e7e7e3;font:17px system-ui,sans-serif;padding:32px 24px'>"
                + "<p>" + getString(R.string.offline) + "</p>"
                + "<button onclick='AndroidApp.reload()' style='font:inherit;font-weight:600;padding:12px 20px;"
                + "border-radius:12px;border:1px solid #e7e7e3;background:none;color:inherit'>"
                + getString(R.string.retry) + "</button></body>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void js(String code) {
        if (web != null) web.evaluateJavascript(code, null);
    }

    private void sendLocation(Location l) {
        String code = String.format(Locale.US,
                "window.__androidLoc&&__androidLoc({lat:%.7f,lon:%.7f,acc:%.1f,alt:%s,spd:%s,hd:%s,t:%d})",
                l.getLatitude(), l.getLongitude(), l.hasAccuracy() ? l.getAccuracy() : 50f,
                l.hasAltitude() ? String.format(Locale.US, "%.1f", l.getAltitude()) : "null",
                l.hasSpeed() ? String.format(Locale.US, "%.2f", l.getSpeed()) : "null",
                l.hasBearing() && l.hasSpeed() && l.getSpeed() > 0.5f ? String.format(Locale.US, "%.1f", l.getBearing()) : "null",
                l.getTime());
        runOnUiThread(() -> js(code));
    }

    private void locationError(int code) {
        runOnUiThread(() -> js("window.__androidLocErr&&__androidLocErr(" + code + ")"));
    }

    /** The page asked for GPS: get permission if needed, then start the location service. */
    private void startLocation() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
            askNotifications();
            LocationService.start(this);
            return;
        }
        boolean askedBefore = prefs.getBoolean("askedLocation", false);
        if (askedBefore && !shouldShowRequestPermissionRationale(Manifest.permission.ACCESS_FINE_LOCATION)) {
            // Refused for good: Android won't ask again, so open the app's settings page.
            try {
                startActivity(new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.fromParts("package", getPackageName(), null)));
            } catch (Exception ignored) { }
            locationError(1);
            return;
        }
        prefs.edit().putBoolean("askedLocation", true).apply();
        requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_LOCATION);
    }

    private void askNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && !prefs.getBoolean("askedNotifications", false)
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            prefs.edit().putBoolean("askedNotifications", true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIFICATIONS);
        }
    }

    @Override
    public void onRequestPermissionsResult(int req, String[] perms, int[] results) {
        if (req != REQ_LOCATION) return;
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
            askNotifications();
            LocationService.start(this);
        } else {
            locationError(1); // the page shows "GPS off" and Try again
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else moveTaskToBack(true); // like Home: GPS and alerts keep going; Stop is in the notification
    }

    @Override
    protected void onDestroy() {
        LocationService.listener = null;
        LocationService.onStopTapped = null;
        LocationService.stop(this);
        if (sounds != null) sounds.shutdown();
        if (web != null) {
            web.removeJavascriptInterface("AndroidApp");
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }

    /** What the page can call, as window.AndroidApp. Only this app's own site is ever loaded. */
    private class Bridge {
        @JavascriptInterface
        public void startLocation() {
            runOnUiThread(MainActivity.this::startLocation);
        }

        @JavascriptInterface
        public void stopLocation() {
            runOnUiThread(() -> LocationService.stop(MainActivity.this));
        }

        @JavascriptInterface
        public void beep(int count, double hz) {
            sounds.beep(count, hz);
        }

        @JavascriptInterface
        public void say(String text, String lang) {
            sounds.say(text, lang);
        }

        @JavascriptInterface
        public void reload() {
            runOnUiThread(() -> {
                web.getSettings().setCacheMode(isOnline() ? WebSettings.LOAD_DEFAULT : WebSettings.LOAD_CACHE_ELSE_NETWORK);
                web.loadUrl(HOME);
            });
        }
    }
}
