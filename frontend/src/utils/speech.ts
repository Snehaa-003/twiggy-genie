export type VoiceLang = 'en-IN' | 'hi-IN';

export interface SpeechRecognitionResultLike {
  readonly isFinal: boolean;
  readonly length: number;
  readonly [index: number]: { readonly transcript: string; readonly confidence: number };
}

export interface SpeechRecognitionEventLike extends Event {
  readonly resultIndex: number;
  readonly results: {
    readonly length: number;
    readonly [index: number]: SpeechRecognitionResultLike;
  };
}

export interface SpeechRecognitionErrorEventLike extends Event {
  readonly error: string;
  readonly message?: string;
}

export interface SpeechRecognitionLike extends EventTarget {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  maxAlternatives: number;
  onstart: ((this: SpeechRecognitionLike, ev: Event) => void) | null;
  onend: ((this: SpeechRecognitionLike, ev: Event) => void) | null;
  onerror: ((this: SpeechRecognitionLike, ev: SpeechRecognitionErrorEventLike) => void) | null;
  onresult: ((this: SpeechRecognitionLike, ev: SpeechRecognitionEventLike) => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

function getSpeechRecognitionCtor(): SpeechRecognitionCtor | null {
  if (typeof window === 'undefined') return null;
  const w = window as unknown as {
    SpeechRecognition?: SpeechRecognitionCtor;
    webkitSpeechRecognition?: SpeechRecognitionCtor;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function isSpeechRecognitionSupported(): boolean {
  return getSpeechRecognitionCtor() !== null;
}

export function createSpeechRecognition(): SpeechRecognitionLike | null {
  const Ctor = getSpeechRecognitionCtor();
  return Ctor ? new Ctor() : null;
}

export function isSpeechSynthesisSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.speechSynthesis !== 'undefined' &&
    typeof window.SpeechSynthesisUtterance !== 'undefined'
  );
}

/** Detect Devanagari script for selecting a Hindi voice; otherwise use fallback (default en-IN). */
export function detectSpeechLang(text: string, fallback: VoiceLang = 'en-IN'): VoiceLang {
  if (/[\u0900-\u097F]/.test(text || '')) {
    return 'hi-IN';
  }
  return fallback === 'hi-IN' ? 'en-IN' : fallback;
}

/** Pick the best available browser voice matching the target language. */
export function pickBestVoice(
  voices: SpeechSynthesisVoice[],
  lang: VoiceLang,
): SpeechSynthesisVoice | null {
  if (!voices.length) return null;
  const target = lang.toLowerCase();
  const prefix = target.split('-')[0];

  const exact = voices.find((v) => v.lang.toLowerCase() === target);
  if (exact) return exact;

  if (prefix === 'en') {
    const indianEn = voices.find((v) => v.lang.toLowerCase().startsWith('en-in'));
    if (indianEn) return indianEn;
  }

  const samePrefix = voices.find((v) => v.lang.toLowerCase().startsWith(prefix));
  if (samePrefix) return samePrefix;

  return voices.find((v) => v.default) ?? voices[0] ?? null;
}

/**
 * Clean assistant Markdown before speaking aloud:
 * - Strips internal IDs (R001, D0001, UUIDs, "(ID: ...)"), code formatting, URLs, and emojis.
 * - Converts ₹ prices to spoken "rupees" so TTS reads naturally in English/Hindi.
 * - Preserves natural sentences, dish names, quantities, and safety warnings.
 */
export function sanitizeTextForSpeech(rawText: string): string {
  if (!rawText) return '';

  let cleaned = rawText
    // Remove URLs
    .replace(/https?:\/\/\S+/gi, '')
    // Remove fenced code blocks completely (never read raw JSON/debug dumps)
    .replace(/```[\s\S]*?```/g, ' ')
    // Remove parenthetical ID tags like "(ID: R001)", "(R001)", "(D0933)"
    .replace(/\(\s*(?:id\s*:\s*)?`?[RD]\d{2,5}`?\s*\)/gi, '')
    // Remove standalone dataset IDs & UUIDs & order codes inside prose/backticks
    .replace(/`?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`?/gi, '')
    .replace(/\bID\s*:\s*`?[RD]\d{2,5}`?/gi, '')
    .replace(/`[RD]\d{2,5}`/gi, '')
    .replace(/\b[RD]\d{3,4}\b/g, '')
    // Remove Markdown formatting tokens
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/^\s*[-*•]\s+/gm, '')
    .replace(/^\s*\d+[.)]\s+/gm, '')
    // Replace INR symbol with spoken currency word
    .replace(/₹\s*(\d[\d,]*(?:\.\d+)?)/g, '$1 rupees')
    // Remove common decorative symbols/emojis
    .replace(/[⭐🌶️✨🍽️✅❌⚠️]/g, '')
    // Clean dangling punctuation left by removed IDs
    .replace(/\s*\(\s*\)/g, '')
    .replace(/\s*[:—–-]\s*$/gm, '')
    // Collapse whitespace/newlines into calm sentence pauses
    .replace(/\r?\n+/g, '. ')
    .replace(/\.{2,}/g, '.')
    .replace(/\s{2,}/g, ' ')
    .trim();

  // Safety cap for very long replies so TTS doesn't drone endlessly
  if (cleaned.length > 900) {
    cleaned = `${cleaned.slice(0, 900).replace(/\s+\S*$/, '')}.`;
  }
  return cleaned;
}

export function mapRecognitionError(code: string): string {
  switch (code) {
    case 'not-allowed':
    case 'service-not-allowed':
      return 'Microphone permission was denied. Allow mic access in your browser settings, or type your message below.';
    case 'no-speech':
      return 'No speech was detected. Please try speaking again.';
    case 'audio-capture':
      return 'No working microphone was found. Check your audio device or type your message.';
    case 'network':
      return 'Speech recognition network error. Please check your connection or type your message.';
    case 'aborted':
      return '';
    default:
      return 'Voice recognition encountered an error. You can try again or type your message.';
  }
}
