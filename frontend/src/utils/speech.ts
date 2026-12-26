export interface SynthesizedAudio {
  audio_base64: string;
  mime_type: string;
  provider?: string;
}

interface SpeechRecognitionAlternativeLike {
  transcript: string;
}

interface SpeechRecognitionResultLike {
  0: SpeechRecognitionAlternativeLike;
  isFinal: boolean;
}

interface SpeechRecognitionEventLike {
  results: ArrayLike<SpeechRecognitionResultLike>;
}

interface SpeechRecognitionErrorEventLike {
  error: string;
}

export interface SpeechRecognitionHandle {
  stop: () => void;
}

interface SpeechRecognitionInstance {
  lang: string;
  interimResults: boolean;
  maxAlternatives: number;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: SpeechRecognitionErrorEventLike) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

const BCP47_MAP: Record<string, string> = {
  en: 'en-IN',
  'en-in': 'en-IN',
  hinglish: 'en-IN',
  hi: 'hi-IN',
  'hi-in': 'hi-IN',
  ta: 'ta-IN',
  'ta-in': 'ta-IN',
};

let currentAudio: HTMLAudioElement | null = null;

export function toBcp47Lang(language: string): string {
  const key = (language || '').trim().toLowerCase();
  return BCP47_MAP[key] || 'en-IN';
}

export function stopAllAudio(): void {
  if (currentAudio) {
    currentAudio.onended = null;
    currentAudio.onerror = null;
    currentAudio.pause();
    currentAudio.currentTime = 0;
    currentAudio = null;
  }
  if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
    window.speechSynthesis.cancel();
  }
}

export function playAudioOrFallback(
  audio: SynthesizedAudio | null | undefined,
  text: string,
  language: string,
  onEnd?: () => void
): void {
  stopAllAudio();

  const speakViaBrowser = () => {
    if (
      typeof window === 'undefined' ||
      !('speechSynthesis' in window) ||
      !text.trim()
    ) {
      onEnd?.();
      return;
    }
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = toBcp47Lang(language);
    utterance.onend = () => onEnd?.();
    utterance.onerror = () => onEnd?.();
    window.speechSynthesis.speak(utterance);
  };

  if (audio?.audio_base64) {
    const mime = audio.mime_type || 'audio/wav';
    const el = new Audio(`data:${mime};base64,${audio.audio_base64}`);
    currentAudio = el;

    el.onended = () => {
      if (currentAudio === el) currentAudio = null;
      onEnd?.();
    };
    el.onerror = () => {
      if (currentAudio === el) currentAudio = null;
      speakViaBrowser();
    };

    const playPromise = el.play();
    if (playPromise && typeof playPromise.catch === 'function') {
      playPromise.catch(() => {
        if (currentAudio === el) currentAudio = null;
        speakViaBrowser();
      });
    }
    return;
  }

  speakViaBrowser();
}

function getSpeechRecognitionCtor(): (new () => SpeechRecognitionInstance) | null {
  if (typeof window === 'undefined') return null;
  const win = window as unknown as {
    SpeechRecognition?: new () => SpeechRecognitionInstance;
    webkitSpeechRecognition?: new () => SpeechRecognitionInstance;
  };
  return win.SpeechRecognition || win.webkitSpeechRecognition || null;
}

export function isBrowserSttSupported(): boolean {
  return getSpeechRecognitionCtor() !== null;
}

export function isMediaRecorderSupported(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof MediaRecorder !== 'undefined' &&
    Boolean(navigator.mediaDevices?.getUserMedia)
  );
}

export function startBrowserSpeechRecognition(
  language: string,
  onTranscript: (transcript: string) => void,
  onError: (message: string) => void,
  onEnd?: () => void
): SpeechRecognitionHandle | null {
  const Ctor = getSpeechRecognitionCtor();
  if (!Ctor) {
    onError('Browser speech recognition is unavailable.');
    onEnd?.();
    return null;
  }

  const rec = new Ctor();
  rec.lang = toBcp47Lang(language);
  rec.interimResults = false;
  rec.maxAlternatives = 1;

  let handledResult = false;
  rec.onresult = (ev) => {
    const first = ev.results?.[0]?.[0]?.transcript?.trim() || '';
    if (first && !handledResult) {
      handledResult = true;
      onTranscript(first);
    }
  };
  rec.onerror = (ev) => {
    onError(ev.error === 'not-allowed' ? 'Microphone permission denied.' : `Speech error: ${ev.error}`);
  };
  rec.onend = () => {
    onEnd?.();
  };

  rec.start();
  return {
    stop: () => {
      try {
        rec.stop();
      } catch {
        // Ignore stop calls after recognition already ended
      }
    },
  };
}
