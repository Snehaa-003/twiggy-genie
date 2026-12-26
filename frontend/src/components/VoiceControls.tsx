import type { VoiceLang } from '../utils/speech';

interface VoiceHeaderControlsProps {
  lang: VoiceLang;
  onLangChange: (lang: VoiceLang) => void;
  ttsSupported: boolean;
  muted: boolean;
  onToggleMute: () => void;
  speaking: boolean;
  paused: boolean;
  onPause: () => void;
  onResume: () => void;
  onStopSpeaking: () => void;
  disabled?: boolean;
}

/** Header toolbar for speech recognition language, mute toggle, and TTS playback controls. */
export function VoiceHeaderControls({
  lang,
  onLangChange,
  ttsSupported,
  muted,
  onToggleMute,
  speaking,
  paused,
  onPause,
  onResume,
  onStopSpeaking,
  disabled = false,
}: VoiceHeaderControlsProps) {
  return (
    <div className="voice-header-controls" aria-label="Voice controls">
      <label className="sr-only" htmlFor="voice-lang-select">
        Voice recognition language
      </label>
      <select
        id="voice-lang-select"
        className="select voice-lang-select"
        value={lang}
        onChange={(e) => onLangChange(e.target.value as VoiceLang)}
        disabled={disabled}
        aria-label="Voice language"
        title="Choose speech recognition language"
      >
        <option value="en-IN">English (en-IN)</option>
        <option value="hi-IN">हिन्दी (hi-IN)</option>
      </select>

      {ttsSupported && (
        <button
          type="button"
          className={`btn btn-sm ${muted ? 'btn-ghost' : 'btn-secondary'}`}
          onClick={onToggleMute}
          aria-pressed={!muted}
          title={muted ? 'Unmute Genie voice replies' : 'Mute Genie voice replies'}
        >
          {muted ? '🔇 Muted' : '🔊 Voice On'}
        </button>
      )}

      {speaking && (
        <div className="voice-speaking-pill" role="status" aria-live="polite">
          <span className="voice-dot speaking" aria-hidden="true" />
          <span>{paused ? 'Paused' : 'Speaking…'}</span>
          <button
            type="button"
            className="btn btn-ghost btn-sm voice-mini-btn"
            onClick={paused ? onResume : onPause}
            aria-label={paused ? 'Resume speaking' : 'Pause speaking'}
          >
            {paused ? 'Resume' : 'Pause'}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm voice-mini-btn"
            onClick={onStopSpeaking}
            aria-label="Stop speaking"
          >
            Stop
          </button>
        </div>
      )}
    </div>
  );
}

interface VoiceComposerBarProps {
  sttSupported: boolean;
  listening: boolean;
  interimTranscript: string;
  voiceError: string | null;
  lang: VoiceLang;
  onDismissError: () => void;
  onStopListening: () => void;
  onCancelListening: () => void;
}

/** Inline listening status, live transcript preview, and graceful voice error banner. */
export function VoiceStatusBanner({
  sttSupported,
  listening,
  interimTranscript,
  voiceError,
  lang,
  onDismissError,
  onStopListening,
  onCancelListening,
}: VoiceComposerBarProps) {
  if (!listening && !voiceError && sttSupported) {
    return null;
  }

  if (listening) {
    return (
      <div className="voice-banner listening" role="status" aria-live="polite">
        <div className="voice-banner-left">
          <span className="voice-dot recording" aria-hidden="true" />
          <div>
            <strong>Listening ({lang === 'hi-IN' ? 'हिन्दी' : 'English / Hinglish'})…</strong>
            <div className="muted" style={{ fontSize: '0.8rem' }}>
              {interimTranscript
                ? `“${interimTranscript}”`
                : 'Speak clearly — your transcript will appear below so you can edit before sending.'}
            </div>
          </div>
        </div>
        <div style={{ display: 'flex', gap: '0.35rem', flexShrink: 0 }}>
          <button type="button" className="btn btn-primary btn-sm" onClick={onStopListening}>
            Done
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onCancelListening}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  if (voiceError) {
    return (
      <div className="voice-banner error" role="alert">
        <span>{voiceError}</span>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          onClick={onDismissError}
          aria-label="Dismiss voice error"
        >
          ×
        </button>
      </div>
    );
  }

  return (
    <div className="voice-banner unsupported" role="note">
      <span>
        Voice input isn&apos;t supported in this browser (try Chrome or Edge). Typed chat works normally.
      </span>
    </div>
  );
}
