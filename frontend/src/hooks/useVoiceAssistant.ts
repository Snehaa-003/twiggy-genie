import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createSpeechRecognition,
  detectSpeechLang,
  isSpeechRecognitionSupported,
  isSpeechSynthesisSupported,
  mapRecognitionError,
  pickBestVoice,
  sanitizeTextForSpeech,
  type SpeechRecognitionLike,
  type VoiceLang,
} from '../utils/speech';

const MUTE_STORAGE_KEY = 'twiggy_genie_voice_muted';

interface UseVoiceAssistantOptions {
  /** Called with recognized final text so the user can review/edit it before sending. */
  onTranscriptCommit: (transcript: string, isFinal: boolean) => void;
}

export function useVoiceAssistant({ onTranscriptCommit }: UseVoiceAssistantOptions) {
  const sttSupported = isSpeechRecognitionSupported();
  const ttsSupported = isSpeechSynthesisSupported();

  const [lang, setLang] = useState<VoiceLang>('en-IN');
  const [listening, setListening] = useState(false);
  const [interimTranscript, setInterimTranscript] = useState('');
  const [voiceError, setVoiceError] = useState<string | null>(null);

  const [muted, setMuted] = useState<boolean>(() => {
    try {
      return localStorage.getItem(MUTE_STORAGE_KEY) === '1';
    } catch {
      return false;
    }
  });
  const [speaking, setSpeaking] = useState(false);
  const [paused, setPaused] = useState(false);
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);

  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  const cancelledRef = useRef(false);
  const finalBufferRef = useRef('');
  const lastSpokenMessageIdRef = useRef<string | null>(null);
  const onTranscriptCommitRef = useRef(onTranscriptCommit);
  onTranscriptCommitRef.current = onTranscriptCommit;

  // Load browser voices (Chrome populates them asynchronously via voiceschanged).
  useEffect(() => {
    if (!ttsSupported) return;
    const loadVoices = () => {
      setVoices(window.speechSynthesis.getVoices());
    };
    loadVoices();
    window.speechSynthesis.addEventListener('voiceschanged', loadVoices);
    return () => {
      window.speechSynthesis.removeEventListener('voiceschanged', loadVoices);
    };
  }, [ttsSupported]);

  const stopSpeaking = useCallback(() => {
    if (!ttsSupported) return;
    try {
      window.speechSynthesis.cancel();
    } catch {
      // Ignore synthesis cancel errors across browsers.
    }
    setSpeaking(false);
    setPaused(false);
  }, [ttsSupported]);

  const pauseSpeaking = useCallback(() => {
    if (!ttsSupported) return;
    try {
      if (window.speechSynthesis.speaking && !window.speechSynthesis.paused) {
        window.speechSynthesis.pause();
        setPaused(true);
      }
    } catch {
      // Ignore unsupported pause states.
    }
  }, [ttsSupported]);

  const resumeSpeaking = useCallback(() => {
    if (!ttsSupported) return;
    try {
      if (window.speechSynthesis.paused) {
        window.speechSynthesis.resume();
        setPaused(false);
      }
    } catch {
      // Ignore unsupported resume states.
    }
  }, [ttsSupported]);

  const toggleMute = useCallback(() => {
    setMuted((prev) => {
      const next = !prev;
      try {
        localStorage.setItem(MUTE_STORAGE_KEY, next ? '1' : '0');
      } catch {
        // Ignore storage errors in private mode.
      }
      if (next) {
        stopSpeaking();
      }
      return next;
    });
  }, [stopSpeaking]);

  const speak = useCallback(
    (rawText: string, messageId?: string) => {
      if (!ttsSupported || muted) return;
      if (messageId && lastSpokenMessageIdRef.current === messageId) {
        return; // Prevent duplicate narration of the same reply.
      }
      const clean = sanitizeTextForSpeech(rawText);
      if (!clean) return;

      stopSpeaking();
      if (messageId) {
        lastSpokenMessageIdRef.current = messageId;
      }

      const targetLang = detectSpeechLang(clean, lang);
      const utterance = new SpeechSynthesisUtterance(clean);
      utterance.lang = targetLang;
      utterance.rate = 1.0;
      const chosenVoice = pickBestVoice(voices, targetLang);
      if (chosenVoice) {
        utterance.voice = chosenVoice;
      }

      utterance.onstart = () => {
        setSpeaking(true);
        setPaused(false);
      };
      utterance.onend = () => {
        setSpeaking(false);
        setPaused(false);
      };
      utterance.onerror = () => {
        setSpeaking(false);
        setPaused(false);
      };

      try {
        window.speechSynthesis.speak(utterance);
      } catch {
        setSpeaking(false);
        setPaused(false);
      }
    },
    [ttsSupported, muted, lang, voices, stopSpeaking],
  );

  const stopListening = useCallback(() => {
    const rec = recognitionRef.current;
    if (!rec) return;
    cancelledRef.current = false;
    try {
      rec.stop();
    } catch {
      setListening(false);
    }
  }, []);

  const cancelListening = useCallback(() => {
    const rec = recognitionRef.current;
    cancelledRef.current = true;
    finalBufferRef.current = '';
    setInterimTranscript('');
    setVoiceError(null);
    if (!rec) {
      setListening(false);
      return;
    }
    try {
      rec.abort();
    } catch {
      // Ignore abort errors.
    }
    setListening(false);
  }, []);

  const startListening = useCallback(() => {
    if (!sttSupported) {
      setVoiceError('Voice input is not supported in this browser. Please use Chrome, Edge, or type your message.');
      return;
    }

    // Always cancel ongoing TTS before listening so mic does not capture Genie's voice.
    stopSpeaking();
    setVoiceError(null);
    setInterimTranscript('');
    finalBufferRef.current = '';
    cancelledRef.current = false;

    const rec = createSpeechRecognition();
    if (!rec) {
      setVoiceError('Voice input could not be initialized in this browser.');
      return;
    }

    rec.lang = lang;
    rec.continuous = false;
    rec.interimResults = true;
    rec.maxAlternatives = 1;

    rec.onstart = () => {
      setListening(true);
    };

    rec.onresult = (event) => {
      if (cancelledRef.current) return;
      let interim = '';
      let finalChunk = '';
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const res = event.results[i];
        const transcript = res[0]?.transcript ?? '';
        if (res.isFinal) {
          finalChunk += transcript;
        } else {
          interim += transcript;
        }
      }
      if (finalChunk.trim()) {
        finalBufferRef.current = `${finalBufferRef.current} ${finalChunk}`.trim();
        onTranscriptCommitRef.current(finalBufferRef.current, true);
      }
      setInterimTranscript(interim.trim());
    };

    rec.onerror = (event) => {
      if (cancelledRef.current) return;
      const friendly = mapRecognitionError(event.error);
      if (friendly) {
        setVoiceError(friendly);
      }
      setListening(false);
      setInterimTranscript('');
    };

    rec.onend = () => {
      setListening(false);
      setInterimTranscript('');
      recognitionRef.current = null;
    };

    recognitionRef.current = rec;
    try {
      rec.start();
    } catch {
      setListening(false);
      recognitionRef.current = null;
      setVoiceError('Could not start microphone recording. Please try again.');
    }
  }, [sttSupported, lang, stopSpeaking]);

  // Cleanup active mic & speech on unmount.
  useEffect(() => {
    return () => {
      cancelledRef.current = true;
      try {
        recognitionRef.current?.abort();
      } catch {
        // Ignore cleanup errors.
      }
      if (isSpeechSynthesisSupported()) {
        try {
          window.speechSynthesis.cancel();
        } catch {
          // Ignore cleanup errors.
        }
      }
    };
  }, []);

  return {
    lang,
    setLang,
    sttSupported,
    ttsSupported,
    listening,
    interimTranscript,
    voiceError,
    clearVoiceError: () => setVoiceError(null),
    startListening,
    stopListening,
    cancelListening,
    muted,
    toggleMute,
    speaking,
    paused,
    speak,
    pauseSpeaking,
    resumeSpeaking,
    stopSpeaking,
  };
}
