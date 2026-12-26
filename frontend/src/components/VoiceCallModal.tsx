import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type VoiceTurnResponse } from '../api';
import {
  isBrowserSttSupported,
  isMediaRecorderSupported,
  playAudioOrFallback,
  startBrowserSpeechRecognition,
  stopAllAudio,
  toBcp47Lang,
  type SpeechRecognitionHandle,
} from '../utils/speech';

export interface VoiceCallMessage {
  id?: number | string;
  sender: string;
  text: string;
}

type CallStatus = 'AI Speaking' | 'Tap Mic to Speak' | 'Listening...' | 'AI Thinking...';
type CallLang = 'en-IN' | 'hi-IN' | 'ta-IN';

interface Props {
  isOpen: boolean;
  onClose: () => void;
  onRefresh?: () => void | Promise<void>;
  awb: string;
  brand: string;
  convId: string;
  convMode: string;
  initialLanguage?: string;
  initialMessages: VoiceCallMessage[];
  initialGreeting?: string;
  channel: 'ops' | 'chat';
  chatToken?: string | null;
  onAuthRequired?: () => void;
}

export default function VoiceCallModal({
  isOpen,
  onClose,
  onRefresh,
  awb,
  brand,
  convId,
  convMode,
  initialLanguage,
  initialMessages,
  initialGreeting,
  channel,
  chatToken,
  onAuthRequired,
}: Props) {
  const [status, setStatus] = useState<CallStatus>('Tap Mic to Speak');
  const [callLang, setCallLang] = useState<CallLang>(() => toBcp47Lang(initialLanguage || 'en') as CallLang);
  const [localMode, setLocalMode] = useState<string>(convMode || 'bot');
  const [callMessages, setCallMessages] = useState<VoiceCallMessage[]>(initialMessages);
  const [error, setError] = useState('');
  const [typedReply, setTypedReply] = useState('');
  const [releasing, setReleasing] = useState(false);
  const [engineLabel, setEngineLabel] = useState<'Whisper + Gemini TTS' | 'Browser Fallback' | null>(null);

  const callActiveRef = useRef(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const recognitionRef = useRef<SpeechRecognitionHandle | null>(null);
  const preferBrowserSttRef = useRef(false);
  const transcriptEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setLocalMode(convMode || 'bot');
  }, [convMode]);

  useEffect(() => {
    transcriptEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [callMessages]);

  const stopCaptureOnly = useCallback(() => {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore stop errors
      }
    }
    mediaRecorderRef.current = null;
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }
    if (recognitionRef.current) {
      recognitionRef.current.stop();
      recognitionRef.current = null;
    }
  }, []);

  const speakGreeting = useCallback(
    async (text: string, lang: CallLang) => {
      if (!text.trim() || !callActiveRef.current) return;
      setStatus('AI Speaking');
      let ttsAudio = null;
      try {
        const res =
          channel === 'ops'
            ? await api.speakOpsScript(awb, text, lang)
            : await api.speakChatReply(convId, text, lang, chatToken);
        ttsAudio = res.audio;
      } catch {
        ttsAudio = null;
      }
      if (!callActiveRef.current) return;
      setEngineLabel(ttsAudio?.provider === 'gemini_tts' ? 'Whisper + Gemini TTS' : 'Browser Fallback');
      playAudioOrFallback(ttsAudio, text, lang, () => {
        if (callActiveRef.current) {
          setStatus('Tap Mic to Speak');
        }
      });
    },
    [awb, channel, chatToken, convId]
  );

  useEffect(() => {
    if (!isOpen) return;
    callActiveRef.current = true;

    const seeded: VoiceCallMessage[] = [...initialMessages];
    const latestBot = [...seeded].reverse().find((m) => m.sender === 'bot')?.text || '';
    const greeting = (initialGreeting || latestBot).trim();
    if (initialGreeting && !seeded.some((m) => m.text === initialGreeting)) {
      seeded.push({ id: `greeting-${Date.now()}`, sender: 'bot', text: initialGreeting });
    }
    setCallMessages(seeded);
    setError('');
    setLocalMode(convMode || 'bot');
    setCallLang(toBcp47Lang(initialLanguage || 'en') as CallLang);

    if ((convMode || 'bot') !== 'human' && greeting) {
      void speakGreeting(greeting, toBcp47Lang(initialLanguage || 'en') as CallLang);
    } else {
      setStatus('Tap Mic to Speak');
    }

    return () => {
      callActiveRef.current = false;
      stopCaptureOnly();
      stopAllAudio();
    };
    // Run lifecycle setup only when modal opens/closes or conversation changes
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen, convId]);

  if (!isOpen) return null;

  const submitVoiceTurn = async (payload: { audio?: Blob; transcript?: string }) => {
    if (!callActiveRef.current) return;
    setStatus('AI Thinking...');
    setError('');

    try {
      const res: VoiceTurnResponse =
        channel === 'ops'
          ? await api.sendOpsVoiceTurn(convId, { ...payload, language: callLang })
          : await api.sendChatVoiceTurn(convId, { ...payload, language: callLang }, chatToken);

      if (!callActiveRef.current) return;

      const added: VoiceCallMessage[] = [
        { id: `call-cust-${Date.now()}`, sender: 'customer', text: res.transcript },
      ];
      if (res.messages?.length) {
        res.messages.forEach((m, i) => {
          added.push({ id: `call-bot-${Date.now()}-${i}`, sender: 'bot', text: m.text });
        });
      }
      setCallMessages((prev) => [...prev, ...added]);
      if (res.mode) setLocalMode(res.mode);
      void onRefresh?.();

      const usedPrimaryTts = res.audio?.provider === 'gemini_tts';
      setEngineLabel(usedPrimaryTts ? 'Whisper + Gemini TTS' : 'Browser Fallback');

      if (res.messages?.length) {
        const replyText = res.messages.map((m) => m.text).join(' ').trim();
        setStatus('AI Speaking');
        playAudioOrFallback(res.audio, replyText, callLang, () => {
          if (callActiveRef.current) {
            setStatus('Tap Mic to Speak');
          }
        });
      } else {
        setStatus('Tap Mic to Speak');
      }
    } catch (err: any) {
      if (!callActiveRef.current) return;
      if (err?.status === 401) {
        onAuthRequired?.();
      }
      if (err?.status === 409) {
        setLocalMode('human');
      }

      const isServerOrNetworkError = !err?.status || err.status >= 500;
      if (payload.audio && isServerOrNetworkError && isBrowserSttSupported()) {
        preferBrowserSttRef.current = true;
        setError('Cloud Whisper STT unavailable—switched to browser SpeechRecognition. Tap mic or speak below.');
        launchBrowserStt();
        return;
      }

      setError(err?.message || 'Voice turn failed');
      setStatus('Tap Mic to Speak');
    }
  };

  const launchBrowserStt = () => {
    if (!isBrowserSttSupported()) {
      setError('Speech recognition is not supported in this browser. Type your reply below.');
      setStatus('Tap Mic to Speak');
      return;
    }
    setStatus('Listening...');
    setEngineLabel('Browser Fallback');
    recognitionRef.current = startBrowserSpeechRecognition(
      callLang,
      (transcript) => {
        recognitionRef.current = null;
        void submitVoiceTurn({ transcript });
      },
      (errMsg) => {
        recognitionRef.current = null;
        setError(errMsg);
        setStatus('Tap Mic to Speak');
      },
      () => {
        recognitionRef.current = null;
        if (callActiveRef.current) {
          setStatus((curr) => (curr === 'Listening...' ? 'Tap Mic to Speak' : curr));
        }
      }
    );
  };

  const handleMicToggle = async () => {
    if (localMode === 'human' || status === 'AI Thinking...') return;

    if (status === 'Listening...') {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
        mediaRecorderRef.current.stop();
        return;
      }
      if (recognitionRef.current) {
        recognitionRef.current.stop();
        recognitionRef.current = null;
        setStatus('Tap Mic to Speak');
        return;
      }
    }

    stopAllAudio();
    setError('');

    if (!isMediaRecorderSupported() || preferBrowserSttRef.current) {
      launchBrowserStt();
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!callActiveRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      mediaStreamRef.current = stream;
      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : MediaRecorder.isTypeSupported('audio/webm')
        ? 'audio/webm'
        : '';
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      const chunks: BlobPart[] = [];

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };

      recorder.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        if (mediaStreamRef.current === stream) mediaStreamRef.current = null;
        if (mediaRecorderRef.current === recorder) mediaRecorderRef.current = null;

        if (!callActiveRef.current) return;
        const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
        if (blob.size === 0) {
          setStatus('Tap Mic to Speak');
          return;
        }
        void submitVoiceTurn({ audio: blob });
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setStatus('Listening...');
    } catch (err: any) {
      const name = err?.name || '';
      if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
        setError('Microphone permission denied. Allow mic access or type your reply below.');
        setStatus('Tap Mic to Speak');
        return;
      }
      preferBrowserSttRef.current = true;
      launchBrowserStt();
    }
  };

  const handleReleaseAndTalk = async () => {
    setReleasing(true);
    setError('');
    try {
      await api.release(convId);
      setLocalMode('bot');
      await onRefresh?.();
      const latestBot = [...callMessages].reverse().find((m) => m.sender === 'bot')?.text;
      if (latestBot) {
        void speakGreeting(latestBot, callLang);
      }
    } catch (err: any) {
      if (err?.status === 401) onAuthRequired?.();
      setError(err?.message || 'Failed to release thread to bot');
    } finally {
      setReleasing(false);
    }
  };

  const handleTypedSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const text = typedReply.trim();
    if (!text || localMode === 'human' || status === 'AI Thinking...') return;
    stopAllAudio();
    setTypedReply('');
    void submitVoiceTurn({ transcript: text });
  };

  const handleEndCall = () => {
    callActiveRef.current = false;
    stopCaptureOnly();
    stopAllAudio();
    void onRefresh?.();
    onClose();
  };

  const statusColors: Record<CallStatus, string> = {
    'AI Speaking': 'bg-amber-400 text-slate-900',
    'Tap Mic to Speak': 'bg-emerald-500/20 text-emerald-200 border border-emerald-400/40',
    'Listening...': 'bg-rose-500 text-white animate-pulse',
    'AI Thinking...': 'bg-indigo-500 text-white',
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-sm">
      <div className="w-full max-w-xl bg-white rounded-2xl shadow-2xl border border-slate-200 overflow-hidden flex flex-col max-h-[90vh]">
        {/* Header */}
        <div className="bg-slate-900 text-white px-5 py-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <span className="font-mono font-bold text-sm">{awb}</span>
              <span className="text-xs text-slate-300">• {brand}</span>
            </div>
            <div className="flex items-center gap-2 mt-1.5">
              <span className={`text-[11px] font-semibold px-2.5 py-0.5 rounded-full ${statusColors[status]}`}>
                {status}
              </span>
              {engineLabel && (
                <span className="text-[11px] bg-slate-800 text-slate-300 px-2 py-0.5 rounded-full">
                  {engineLabel}
                </span>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2">
            <select
              aria-label="Call Language"
              value={callLang}
              onChange={(e) => setCallLang(e.target.value as CallLang)}
              className="text-xs bg-slate-800 text-white border border-slate-700 rounded-lg px-2.5 py-1.5"
            >
              <option value="en-IN">en-IN</option>
              <option value="hi-IN">hi-IN</option>
              <option value="ta-IN">ta-IN</option>
            </select>
            <button
              type="button"
              onClick={handleEndCall}
              className="px-3.5 py-1.5 rounded-lg bg-rose-600 text-white text-xs font-semibold hover:bg-rose-700"
            >
              End Call
            </button>
          </div>
        </div>

        {/* Human Takeover Banner */}
        {localMode === 'human' && (
          <div className="bg-purple-50 border-b border-purple-200 px-5 py-3 flex flex-wrap items-center justify-between gap-3">
            <span className="text-xs font-medium text-purple-900">
              {channel === 'ops'
                ? 'Conversation is currently in Human Takeover mode.'
                : 'An Ops agent has taken over this conversation.'}
            </span>
            {channel === 'ops' && (
              <button
                type="button"
                onClick={handleReleaseAndTalk}
                disabled={releasing}
                className="px-3 py-1.5 rounded-lg bg-emerald-600 text-white text-xs font-semibold hover:bg-emerald-700 disabled:opacity-50"
              >
                {releasing ? 'Releasing...' : 'Release to Bot & Start Talking'}
              </button>
            )}
          </div>
        )}

        {/* Live Scrolling Call Transcript */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3 bg-[#efeae2] min-h-[240px]">
          {callMessages.length === 0 ? (
            <div className="text-xs text-slate-500 text-center py-8">
              Tap the microphone below to speak with the delivery assistant.
            </div>
          ) : (
            callMessages.map((m, idx) => (
              <div
                key={m.id ?? idx}
                className={`flex ${m.sender === 'customer' ? 'justify-end' : 'justify-start'}`}
              >
                <div
                  className={`max-w-[80%] rounded-xl px-3.5 py-2 text-sm shadow-sm ${
                    m.sender === 'customer'
                      ? 'bg-[#d9fdd3] text-slate-900'
                      : m.sender === 'human_ops'
                      ? 'bg-purple-50 text-slate-900 border border-purple-200'
                      : 'bg-white text-slate-900'
                  }`}
                >
                  <div className="text-[10px] uppercase font-semibold opacity-60 mb-0.5">
                    {m.sender === 'customer' ? 'You (Customer)' : m.sender === 'human_ops' ? 'Ops Agent' : 'AI Assistant'}
                  </div>
                  <div>{m.text}</div>
                </div>
              </div>
            ))
          )}
          <div ref={transcriptEndRef} />
        </div>

        {/* Inline Error */}
        {error && (
          <div className="px-4 py-2 bg-rose-50 border-t border-rose-200 text-xs text-rose-700">
            {error}
          </div>
        )}

        {/* Central Microphone Button + Type Reply Fallback */}
        <div className="p-4 bg-slate-50 border-t border-slate-200 space-y-3">
          <div className="flex justify-center">
            <button
              type="button"
              onClick={handleMicToggle}
              disabled={localMode === 'human' || status === 'AI Thinking...'}
              className={`px-7 py-3.5 rounded-full font-semibold text-sm shadow-md transition disabled:opacity-40 ${
                status === 'Listening...'
                  ? 'bg-rose-600 text-white hover:bg-rose-700 ring-4 ring-rose-200'
                  : 'bg-emerald-600 text-white hover:bg-emerald-700'
              }`}
            >
              {status === 'Listening...'
                ? 'Stop & Send'
                : status === 'AI Thinking...'
                ? 'AI Thinking...'
                : 'Start Speaking'}
            </button>
          </div>

          <form onSubmit={handleTypedSubmit} className="flex gap-2">
            <input
              value={typedReply}
              onChange={(e) => setTypedReply(e.target.value)}
              disabled={localMode === 'human' || status === 'AI Thinking...'}
              placeholder="Type reply instead..."
              className="flex-1 bg-white border border-slate-300 rounded-lg px-3 py-1.5 text-xs"
            />
            <button
              type="submit"
              disabled={localMode === 'human' || status === 'AI Thinking...' || !typedReply.trim()}
              className="px-3.5 py-1.5 rounded-lg bg-slate-900 text-white text-xs font-medium hover:bg-slate-700 disabled:opacity-40"
            >
              Send
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
