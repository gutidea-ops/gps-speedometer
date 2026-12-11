package com.gutidea.gpsspeedometer;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.Log;

import java.util.Locale;

/**
 * Alert beeps and spoken warnings, played by the phone (not the web page) so they work in the background.
 * Both use Android's navigation-guidance sound channel, like sat-nav apps: music is turned down while they
 * play. Whether they can be heard during a phone call depends on the phone.
 */
class Sounds implements TextToSpeech.OnInitListener {
    private static final int RATE = 22050;
    static final String TAG = "GPSSpeedometer";
    private final AudioManager am;
    private final AudioAttributes speech = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build();
    private final AudioAttributes tone = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build();
    private final AudioFocusRequest focus;
    private TextToSpeech tts;
    private volatile boolean ready;
    private int focusUsers;

    Sounds(Context c) {
        am = c.getSystemService(AudioManager.class);
        focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(speech).build();
        tts = new TextToSpeech(c.getApplicationContext(), this);
    }

    @Override
    public void onInit(int status) {
        if (status != TextToSpeech.SUCCESS || tts == null) return;
        tts.setAudioAttributes(speech);
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) { }
            @Override public void onDone(String id) { release(); }
            @Override public void onError(String id) { release(); }
            @Override public void onStop(String id, boolean interrupted) { release(); }
        });
        ready = true;
    }

    private synchronized void hold() {
        if (focusUsers++ == 0) am.requestAudioFocus(focus);
    }

    private synchronized void release() {
        if (focusUsers > 0 && --focusUsers == 0) am.abandonAudioFocusRequest(focus);
    }

    void say(String text, String lang) {
        Log.i(TAG, "say [" + lang + "] " + text + (ready ? "" : " (speech engine not ready)"));
        if (!ready || text == null || text.isEmpty()) return;
        try {
            Locale loc = Locale.forLanguageTag(lang == null ? "en-GB" : lang);
            if (tts.isLanguageAvailable(loc) >= TextToSpeech.LANG_AVAILABLE) tts.setLanguage(loc);
            tts.setSpeechRate(1.05f);
            hold();
            if (tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "alert") != TextToSpeech.SUCCESS) release();
        } catch (Exception e) {
            release();
        }
    }

    /** count short tones at hz, 0.22 s apart, like the web version. */
    void beep(int count, double hz) {
        final int n = Math.max(1, Math.min(count, 5));
        Log.i(TAG, "beep " + n + " x " + Math.round(hz) + " Hz");
        new Thread(() -> {
            int step = (int) (RATE * 0.22), len = (int) (RATE * 0.16), total = step * (n - 1) + len;
            short[] pcm = new short[total];
            for (int b = 0; b < n; b++) {
                for (int i = 0; i < len; i++) {
                    double t = (double) i / RATE;
                    double env = Math.min(1.0, i / (RATE * 0.015)) * Math.min(1.0, (len - i) / (RATE * 0.03));
                    double sq = Math.sin(2 * Math.PI * hz * t) >= 0 ? 1 : -1; // square wave, as on the web
                    pcm[b * step + i] = (short) (sq * env * 0.30 * Short.MAX_VALUE);
                }
            }
            AudioTrack track = null;
            hold();
            try {
                track = new AudioTrack.Builder()
                        .setAudioAttributes(tone)
                        .setAudioFormat(new AudioFormat.Builder().setSampleRate(RATE)
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
                        .setTransferMode(AudioTrack.MODE_STATIC)
                        .setBufferSizeInBytes(total * 2).build();
                track.write(pcm, 0, total);
                track.play();
                Thread.sleep(total * 1000L / RATE + 120);
            } catch (Exception ignored) {
            } finally {
                if (track != null) track.release();
                release();
            }
        }, "beep").start();
    }

    void shutdown() {
        ready = false;
        if (tts != null) tts.shutdown();
        tts = null;
    }
}
