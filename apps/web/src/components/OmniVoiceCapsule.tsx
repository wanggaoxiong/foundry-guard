import React, { useEffect, useRef, useState } from "react";
import { Check, Command, Loader2, Mic, MicOff, Sparkles, Volume2, X } from "lucide-react";
import { apiFetch } from "../lib/api";
import type { TabId, VoiceCommandResponse } from "../types/api";

interface Props {
  onNavigateTab: (tab: TabId) => void;
  onRefreshAll: () => Promise<void>;
}

interface SpeechRecognitionInstance {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((event: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

export const OmniVoiceCapsule: React.FC<Props> = ({ onNavigateTab, onRefreshAll }) => {
  const [query, setQuery] = useState("");
  const [listening, setListening] = useState(false);
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<VoiceCommandResponse | null>(null);
  const [execSuccess, setExecSuccess] = useState<string | null>(null);
  const [speakEnabled, setSpeakEnabled] = useState(true);
  const inputRef = useRef<HTMLInputElement>(null);
  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        inputRef.current?.focus();
      }
      if (e.key === "Escape") {
        setResponse(null);
        setExecSuccess(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const speakFeedback = (text: string) => {
    if (!speakEnabled || typeof window === "undefined" || !("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = "zh-CN";
    utter.rate = 1.08;
    window.speechSynthesis.speak(utter);
  };

  const toggleVoiceRecording = async () => {
    if (listening) {
      recognitionRef.current?.stop();
      setListening(false);
      return;
    }

    // Negotiate Foundry Realtime / Transcribe session metadata first
    await apiFetch("/api/v1/voice/realtime-session", { method: "POST" }).catch(() => null);

    const SpeechCtor =
      (window as unknown as { SpeechRecognition?: new () => SpeechRecognitionInstance; webkitSpeechRecognition?: new () => SpeechRecognitionInstance })
        .SpeechRecognition ||
      (window as unknown as { webkitSpeechRecognition?: new () => SpeechRecognitionInstance }).webkitSpeechRecognition;

    if (!SpeechCtor) {
      const sample = "在瑞典中部部署一个 gpt-5.4，150K TPM，走 Entra 模式并同步到 Codex";
      setQuery(sample);
      await submitCommand(sample);
      return;
    }

    const rec = new SpeechCtor();
    rec.lang = "zh-CN";
    rec.continuous = false;
    rec.interimResults = true;
    rec.onresult = (event) => {
      let text = "";
      for (let i = 0; i < event.results.length; i++) {
        text += event.results[i][0].transcript;
      }
      setQuery(text);
    };
    rec.onerror = () => setListening(false);
    rec.onend = () => {
      setListening(false);
    };
    recognitionRef.current = rec;
    setListening(true);
    rec.start();
  };

  const submitCommand = async (overrideText?: string) => {
    const text = (overrideText ?? query).trim();
    if (!text) return;
    setLoading(true);
    setExecSuccess(null);
    try {
      const res = await apiFetch<VoiceCommandResponse>("/api/v1/voice/command", {
        method: "POST",
        body: JSON.stringify({ transcript: text }),
      });
      setResponse(res);
      speakFeedback(res.spoken_reply);
      if (res.navigate_tab) {
        onNavigateTab(res.navigate_tab);
      }
    } finally {
      setLoading(false);
    }
  };

  const confirmBlueprint = async () => {
    if (!response?.blueprint) return;
    setLoading(true);
    try {
      await apiFetch("/api/v1/voice/execute-plan", {
        method: "POST",
        body: JSON.stringify({
          blueprint_id: response.blueprint.id,
          confirmed_by: "admin@contoso.com",
        }),
      });
      setExecSuccess(`已执行完成：${response.blueprint.summary}`);
      speakFeedback("蓝图已执行完成，Azure Foundry 与网关配置已同步。");
      setResponse(null);
      setQuery("");
      await onRefreshAll();
    } finally {
      setLoading(false);
    }
  };

  const quickExamples = [
    "在瑞典中部部署 gpt-5.4，150K TPM，同步到 Codex",
    "查一下各区域模型剩余 TPM 配额",
    "立刻冻结 bob@contoso.com 并紧急轮换密钥",
  ];

  return (
    <div className="relative w-full max-w-2xl">
      <div
        className={`flex items-center gap-2.5 rounded-full px-4 py-2 transition-all duration-200 ${
          listening
            ? "bg-white ring-2 ring-[#0071E3] shadow-lg"
            : "bg-[#F5F5F7]/90 hover:bg-white border border-black/[0.07] focus-within:bg-white focus-within:ring-2 focus-within:ring-black/10 focus-within:shadow-md"
        }`}
      >
        <button
          type="button"
          onClick={toggleVoiceRecording}
          title="点击使用语音控制 Azure Foundry"
          className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition ${
            listening ? "bg-[#0071E3] text-white" : "bg-black/[0.05] text-[#1D1D1F] hover:bg-black/10"
          }`}
        >
          {listening ? <MicOff className="h-3.5 w-3.5" /> : <Mic className="h-3.5 w-3.5" />}
        </button>

        {listening && (
          <div className="flex items-center gap-0.5 px-1" aria-label="Voice waveform">
            <span className="voice-bar h-3 w-0.5 rounded-full bg-[#0071E3]" style={{ animationDelay: "0ms" }} />
            <span className="voice-bar h-4 w-0.5 rounded-full bg-[#0071E3]" style={{ animationDelay: "150ms" }} />
            <span className="voice-bar h-2.5 w-0.5 rounded-full bg-[#0071E3]" style={{ animationDelay: "300ms" }} />
          </div>
        )}

        <input
          ref={inputRef}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") void submitCommand();
          }}
          placeholder="语音或输入指令：在瑞典部署 gpt-5.4 150K TPM / 查询缓存节省 / 冻结异常账号..."
          className="w-full bg-transparent text-[13px] text-[#1D1D1F] placeholder:text-[#86868B] focus:outline-none"
        />

        {loading ? (
          <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[#86868B]" />
        ) : query ? (
          <button
            type="button"
            onClick={() => void submitCommand()}
            className="shrink-0 rounded-full bg-[#1D1D1F] px-3 py-1 text-[11px] font-medium text-white hover:bg-black"
          >
            执行
          </button>
        ) : (
          <span className="hidden shrink-0 items-center gap-0.5 rounded-md border border-black/[0.08] bg-white px-1.5 py-0.5 text-[11px] text-[#86868B] sm:inline-flex font-mono-tabular">
            <Command className="h-3 w-3" />K
          </span>
        )}
      </div>

      {/* Floating Apple-Pay Style Execution Blueprint / Insight Popover */}
      {(response || execSuccess) && (
        <div className="absolute left-0 right-0 top-13 z-50 rounded-2xl border border-black/[0.08] bg-white/95 p-5 shadow-2xl backdrop-blur-2xl">
          {execSuccess ? (
            <div className="flex items-center justify-between text-[13px] text-emerald-700">
              <div className="flex items-center gap-2 font-medium">
                <span className="flex h-5 w-5 items-center justify-center rounded-full bg-emerald-500/15 text-emerald-600">
                  <Check className="h-3.5 w-3.5" />
                </span>
                {execSuccess}
              </div>
              <button type="button" onClick={() => setExecSuccess(null)} className="text-[#86868B] hover:text-[#1D1D1F]">
                <X className="h-4 w-4" />
              </button>
            </div>
          ) : response ? (
            <div className="space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div className="flex items-center gap-2">
                  <Sparkles className="h-4 w-4 text-[#0071E3]" />
                  <span className="text-[12px] font-semibold uppercase tracking-wider text-[#86868B]">
                    Foundry Voice Copilot · {response.risk_tier}
                  </span>
                  {response.estimated_pricing && (
                    <span className="rounded-full bg-[#F5F5F7] px-2.5 py-0.5 text-[11px] font-mono-tabular text-[#1D1D1F]">
                      In ${response.estimated_pricing.input_per_1m}/1M · Cache ${response.estimated_pricing.cache_read_per_1m}/1M
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => setSpeakEnabled(!speakEnabled)}
                    className={`rounded-full p-1 ${speakEnabled ? "text-[#0071E3]" : "text-[#86868B]"}`}
                    title="切换语音播报"
                  >
                    <Volume2 className="h-4 w-4" />
                  </button>
                  <button type="button" onClick={() => setResponse(null)} className="text-[#86868B] hover:text-[#1D1D1F]">
                    <X className="h-4 w-4" />
                  </button>
                </div>
              </div>

              <p className="text-[14px] leading-relaxed text-[#1D1D1F]">{response.spoken_reply}</p>

              {response.blueprint && (
                <div
                  className={`rounded-xl border p-4 space-y-2.5 ${
                    response.risk_tier === "L2_CRITICAL"
                      ? "border-red-500/25 bg-red-50/50"
                      : "border-black/[0.06] bg-[#F5F5F7]/70"
                  }`}
                >
                  <div className="text-[13px] font-semibold text-[#1D1D1F]">
                    Execution Blueprint · {response.blueprint.summary}
                  </div>
                  <ul className="space-y-1.5">
                    {response.blueprint.steps.map((step, idx) => (
                      <li key={idx} className="flex items-start gap-2 text-[12px] text-[#515154]">
                        <span className="mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-white text-[10px] font-mono-tabular border border-black/10">
                          {idx + 1}
                        </span>
                        <span>{step}</span>
                      </li>
                    ))}
                  </ul>
                  <div className="flex items-center justify-end gap-2.5 pt-2">
                    <button
                      type="button"
                      onClick={() => setResponse(null)}
                      className="rounded-full px-3.5 py-1.5 text-[12px] font-medium text-[#515154] hover:bg-black/5"
                    >
                      取消 (Esc)
                    </button>
                    <button
                      type="button"
                      onClick={() => void confirmBlueprint()}
                      className={`rounded-full px-4 py-1.5 text-[12px] font-medium text-white shadow-sm transition ${
                        response.risk_tier === "L2_CRITICAL"
                          ? "bg-red-600 hover:bg-red-700"
                          : "bg-[#1D1D1F] hover:bg-black"
                      }`}
                    >
                      确认执行蓝图
                    </button>
                  </div>
                </div>
              )}

              {!response.blueprint && (
                <div className="flex flex-wrap items-center gap-1.5 pt-1">
                  <span className="text-[11px] text-[#86868B]">快捷指令：</span>
                  {quickExamples.map((ex) => (
                    <button
                      key={ex}
                      type="button"
                      onClick={() => {
                        setQuery(ex);
                        void submitCommand(ex);
                      }}
                      className="rounded-full bg-[#F5F5F7] px-2.5 py-1 text-[11px] text-[#515154] hover:bg-black/[0.07]"
                    >
                      {ex}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
};
