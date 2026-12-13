import { useRef, useState } from "react";
import { fetchTTS } from "../services/api";

// Mirrors voice/tts.py EMOTION_STYLES (rate %, pitch Hz) so the offline
// fallback voice keeps the same personality (playful = a bit faster/higher).
// Only used when the server voice (Neerja, via /tts) is unavailable.
const FALLBACK_STYLES = {
  EXCITED:   { rate: 20,  pitch: 15 },
  PLAYFUL:   { rate: 10,  pitch: 10 },
  CARING:    { rate: -10, pitch: -5 },
  SAD:       { rate: -20, pitch: -10 },
  ANGRY:     { rate: 15,  pitch: 20 },
  SHY:       { rate: -15, pitch: 5 },
  SURPRISED: { rate: 25,  pitch: 15 },
  CALM:      { rate: 0,   pitch: 0 },
};

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Closest built-in voice to the server's en-IN-NeerjaNeural (female, Indian English).
function pickFallbackVoice() {
  const voices = window.speechSynthesis?.getVoices?.() || [];
  const byName = (re) => voices.find((v) => re.test(v.name));
  return (
    byName(/neerja/i) ||
    byName(/heera|veena|neerja|swara/i) ||
    voices.find((v) => /^en[-_]IN/i.test(v.lang)) ||
    voices.find((v) => /^en/i.test(v.lang)) ||
    null
  );
}

/**
 * useAudioPlayer
 *
 * Manages TTS audio playback:
 *  - Fetches audio from /tts
 *  - Plays it and waits for it to finish (resolves when playback ends, not
 *    just when it starts - so callers can reliably sequence mic start after
 *    speech end)
 *  - Handles abort / interruption cleanly
 *  - Exposes isSpeaking state
 *
 * Returns { isSpeaking, play, stop }
 */
export default function useAudioPlayer({ onSpeakingChange, loadingRef, onAudioElement } = {}) {
  const [isSpeaking, setIsSpeaking] = useState(false);

  const currentAudioRef = useRef(null);
  const abortControllerRef = useRef(null);
  const pendingResolveRef = useRef(null);
  const cancelledRef = useRef(false);

  const _setSpeaking = (val) => {
    setIsSpeaking(val);
    onSpeakingChange?.(val);
    // Broadcast to useWakeWord so it doesn't fire on Prerna's own voice
    window.dispatchEvent(new Event(val ? "speakingStart" : "speakingEnd"));
  };

  const _resolveAny = () => {
    if (pendingResolveRef.current) {
      pendingResolveRef.current();
      pendingResolveRef.current = null;
    }
  };

  // Offline fallback for when the /tts backend can't produce audio (e.g. the
  // Edge TTS service rejecting the request): the browser/Electron's built-in
  // voice, styled like the requested emotion. Resolves true if it spoke,
  // false if it isn't available or failed.
  const speakWithBrowserVoice = (text, emotion) =>
    new Promise((resolve) => {
      const synth = window.speechSynthesis;
      if (!synth || typeof SpeechSynthesisUtterance === "undefined") {
        resolve(false);
        return;
      }
      const style = FALLBACK_STYLES[String(emotion).toUpperCase()] || FALLBACK_STYLES.CALM;
      const utterance = new SpeechSynthesisUtterance(text);
      const voice = pickFallbackVoice();
      if (voice) utterance.voice = voice;
      utterance.lang = voice?.lang || "en-IN";
      utterance.rate = clamp(1 + style.rate / 100, 0.5, 2);
      utterance.pitch = clamp(1 + style.pitch / 200, 0.5, 2);
      const done = (ok) => {
        pendingResolveRef.current = null;
        resolve(ok);
      };
      pendingResolveRef.current = () => done(true); // lets stop()/play() release us
      utterance.onend = () => done(true);
      utterance.onerror = () => done(false);
      synth.cancel();
      synth.speak(utterance);
    });

  const stop = () => {
    cancelledRef.current = true;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    window.speechSynthesis?.cancel();

    if (currentAudioRef.current) {
      currentAudioRef.current.pause();
      currentAudioRef.current.currentTime = 0;
      const src = currentAudioRef.current.src;
      if (src?.startsWith("blob:")) URL.revokeObjectURL(src);
      currentAudioRef.current = null;
    }

    _resolveAny();
    _setSpeaking(false);
  };

  const play = async (text, emotion = "CALM") => {
    if (!text) return;

    cancelledRef.current = false;

    // Abort any in-flight fetch and stop current audio first.
    abortControllerRef.current?.abort();
    _resolveAny();
    if (currentAudioRef.current) {
      currentAudioRef.current.pause();
      currentAudioRef.current.currentTime = 0;
      currentAudioRef.current = null;
    }

    const controller = new AbortController();
    abortControllerRef.current = controller;

    _setSpeaking(true);

    try {
      const blob = await fetchTTS(text, emotion);

      if (controller.signal.aborted || cancelledRef.current) return;

      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      currentAudioRef.current = audio;
      onAudioElement?.(audio);  // let caller connect the FFT analyser

      console.log("Playing:", text);

      await new Promise((resolve) => {
        pendingResolveRef.current = resolve;

        const finish = () => {
          URL.revokeObjectURL(url);
          currentAudioRef.current = null;
          _setSpeaking(false);
          pendingResolveRef.current = null;
          resolve();
        };

        audio.onended = () => { console.log("Finished:", text); finish(); };
        audio.onerror = finish;
        audio.play().catch((err) => {
          console.error("Audio play() failed:", err);
          finish();
        });
      });

    } catch (error) {
      if (error.name !== "AbortError") {
        console.error("Prerna Voice Error:", error);
        const interrupted = controller.signal.aborted || cancelledRef.current;
        if (!interrupted && (await speakWithBrowserVoice(text, emotion))) {
          _setSpeaking(false);
          return;
        }
        window.dispatchEvent(new Event("resumeWake"));
      }
      _setSpeaking(false);
    }
  };

  return { isSpeaking, play, stop };
}
