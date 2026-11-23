import React, { useEffect, useRef, useState } from "react";
import { Check, Command, Copy, Loader2, Mic, MicOff, Sparkles, Terminal, Volume2, Wand2, X } from "lucide-react";
import { apiFetch } from "../lib/api";
import type { SecurityMode, TabId, VoiceCommandResponse } from "../types/api";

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
  const [execCliResult, setExecCliResult] = useState<string | null>(null);
  const [speakEnabled, setSpeakEnabled] = useState(true);
  const [showCliPreview, setShowCliPreview] = useState(false);

  // Interactive Menu Spec Sheet editable form states
  const [menuRegion, setMenuRegion] = useState("eastus");
  const [menuResource, setMenuResource] = useState("");
  const [menuModel, setMenuModel] = useState("gpt-6.2-sol");
  const [menuVersion, setMenuVersion] = useState("2026-11-17");
  const [menuDeploymentName, setMenuDeploymentName] = useState("gpt-6.2-sol");
  const [menuSku, setMenuSku] = useState("GlobalStandard");
  const [menuCapacityK, setMenuCapacityK] = useState(150);
  const [menuSecMode, setMenuSecMode] = useState<SecurityMode>("entra_rbac");
  const [menuSyncCodex, setMenuSyncCodex] = useState(false);
  const [menuExecLive, setMenuExecLive] = useState(false);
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
    setExecCliResult(null);
    try {
      const res = await apiFetch<VoiceCommandResponse>("/api/v1/voice/command", {
        method: "POST",
        body: JSON.stringify({ transcript: text }),
      });
      setResponse(res);
      if (res.blueprint?.intent === "provision_foundry_deployment") {
        const p = res.blueprint.params;
        setMenuRegion(String(p.region || "eastus"));
        setMenuResource(String(p.resource_name || ""));
        setMenuModel(String(p.model_name || "gpt-6.2-sol"));
        setMenuVersion(String(p.model_version || "2026-11-17"));
        setMenuDeploymentName(String(p.deployment_name || p.model_name || "gpt-6.2-sol"));
        setMenuSku(String(p.sku || "GlobalStandard"));
        setMenuCapacityK(Number(p.capacity_tpm_k || 150));
        setMenuSecMode((p.security_mode as SecurityMode) || "entra_rbac");
        setMenuSyncCodex(Boolean(p.sync_codex));
        setMenuExecLive(false);
      }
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
      const isDeploy = response.blueprint.intent === "provision_foundry_deployment";
      const matchedRes = response.menu_options?.resources.find((r) => r.name === menuResource);
      const overrideParams = isDeploy
        ? {
            region: menuRegion,
            resource_name: menuResource || `foundry-${menuRegion}-prod`,
            resource_group: matchedRes?.resource_group || undefined,
            subscription_id: matchedRes?.subscription_id || undefined,
            model_name: menuModel,
            model_version: menuVersion,
            deployment_name: menuDeploymentName || menuModel,
            sku: menuSku,
            capacity_tpm_k: menuCapacityK,
            security_mode: menuSecMode,
            sync_codex: menuSyncCodex,
            execute_live_azure: menuExecLive,
          }
        : undefined;

      const execRes = await apiFetch<{ deployment?: { equivalent_az_cli?: string; region?: string; deployment_name?: string; resource_name?: string } }>(
        "/api/v1/voice/execute-plan",
        {
          method: "POST",
          body: JSON.stringify({
            blueprint_id: response.blueprint.id,
            confirmed_by: "admin@contoso.com",
            override_params: overrideParams,
          }),
        }
      );
      if (isDeploy && execRes.deployment) {
        setExecSuccess(
          `已完成创建：${execRes.deployment.region} / ${execRes.deployment.resource_name} → ${execRes.deployment.deployment_name} (${menuCapacityK}K TPM)`
        );
        setExecCliResult(execRes.deployment.equivalent_az_cli || null);
      } else {
        setExecSuccess(`已执行完成：${response.blueprint.summary}`);
      }
      speakFeedback("已按菜单参数执行完成，Azure Foundry 与网关配置已同步。");
      setResponse(null);
      setQuery("");
      await onRefreshAll();
    } catch (err) {
      setExecSuccess(`执行提示：${(err as Error).message}`);
    } finally {
      setLoading(false);
    }
  };

  const quickExamples = [
    "帮我在美东地区创建gpt 6.242的模型。",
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

      {/* Floating Apple-Style Interactive Menu Spec Sheet / Insight Popover */}
      {(response || execSuccess) && (
        <div className="absolute left-0 right-0 top-13 z-50 rounded-2xl border border-black/[0.08] bg-white/98 p-5 shadow-2xl backdrop-blur-2xl max-h-[82vh] overflow-y-auto">
          {execSuccess ? (
            <div className="space-y-2">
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
              {execCliResult && (
                <div className="rounded-xl bg-[#1D1D1F] px-3 py-2 text-[11px] text-white/90 font-mono-tabular flex items-center justify-between gap-2">
                  <span className="truncate">{execCliResult}</span>
                  <button
                    type="button"
                    onClick={() => void navigator.clipboard?.writeText(execCliResult)}
                    className="shrink-0 text-emerald-400 hover:underline inline-flex items-center gap-1"
                  >
                    <Copy className="h-3 w-3" /> 复制 CLI
                  </button>
                </div>
              )}
            </div>
          ) : response ? (
            <div className="space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Sparkles className="h-4 w-4 text-[#0071E3]" />
                  <span className="text-[12px] font-semibold uppercase tracking-wider text-[#86868B]">
                    Foundry Voice Copilot · {response.risk_tier}
                  </span>
                  {response.disambiguation && (
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium ${
                        response.disambiguation.was_corrected
                          ? "bg-amber-500/15 text-amber-800"
                          : "bg-emerald-500/15 text-emerald-700"
                      }`}
                    >
                      {response.disambiguation.was_corrected
                        ? `AI 语义纠偏 (${Math.round(response.disambiguation.confidence * 100)}%)`
                        : "目录精准匹配"}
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

              {/* AI Disambiguation Highlight Banner */}
              {response.disambiguation?.was_corrected && (
                <div className="rounded-xl border border-amber-500/25 bg-amber-50/70 p-3 space-y-2">
                  <div className="flex items-center gap-1.5 text-[12px] font-semibold text-amber-900">
                    <Wand2 className="h-3.5 w-3.5 text-amber-600" />
                    <span>
                      识别原词 <code className="rounded bg-white px-1.5 py-0.5 font-mono-tabular">{response.disambiguation.raw_model_mention}</code> → 已结合目录纠偏为{" "}
                      <code className="rounded bg-white px-1.5 py-0.5 font-mono-tabular text-[#0071E3]">{menuModel}</code>
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="text-amber-800/80">音近候选秒切：</span>
                    {response.disambiguation.alternatives.map((alt) => (
                      <button
                        key={alt}
                        type="button"
                        onClick={() => {
                          setMenuModel(alt);
                          setMenuDeploymentName(alt);
                          const mInfo = response.menu_options?.models.find((m) => m.model_name === alt);
                          if (mInfo?.versions?.[0]) setMenuVersion(mInfo.versions[0]);
                        }}
                        className={`rounded-full px-2.5 py-0.5 font-mono-tabular transition ${
                          menuModel === alt
                            ? "bg-[#1D1D1F] text-white"
                            : "bg-white text-[#1D1D1F] border border-black/10 hover:bg-black/5"
                        }`}
                      >
                        {alt}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {!response.disambiguation?.was_corrected && (
                <p className="text-[14px] leading-relaxed text-[#1D1D1F]">{response.spoken_reply}</p>
              )}

              {/* Interactive Editable Menu Spec Sheet for Model Provisioning */}
              {response.blueprint?.intent === "provision_foundry_deployment" && response.menu_options ? (
                <div className="rounded-2xl border border-black/[0.07] bg-[#F5F5F7]/75 p-4 space-y-3.5">
                  <div className="flex items-center justify-between">
                    <span className="text-[13px] font-semibold text-[#1D1D1F]">菜单式创建确认单（可下拉修改任意项）</span>
                    {response.estimated_pricing && (
                      <span className="text-[11px] font-mono-tabular text-[#515154]">
                        In ${response.estimated_pricing.input_per_1m}/1M · Cache ${response.estimated_pricing.cache_read_per_1m}/1M
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 text-[12px]">
                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-1">1. 部署区域 (Region)</label>
                      <select
                        value={menuRegion}
                        onChange={(e) => {
                          const reg = e.target.value;
                          setMenuRegion(reg);
                          const resInReg = response.menu_options?.resources.find((r) => r.region === reg);
                          if (resInReg) setMenuResource(resInReg.name);
                        }}
                        className="w-full rounded-xl border border-black/10 bg-white px-3 py-2 font-mono-tabular"
                      >
                        {response.menu_options.regions.map((reg) => (
                          <option key={reg} value={reg}>{reg}</option>
                        ))}
                      </select>
                    </div>

                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-1">2. 目标 Foundry 资源 / Project</label>
                      <select
                        value={menuResource}
                        onChange={(e) => {
                          setMenuResource(e.target.value);
                          const r = response.menu_options?.resources.find((x) => x.name === e.target.value);
                          if (r) setMenuRegion(r.region);
                        }}
                        className="w-full rounded-xl border border-black/10 bg-white px-3 py-2 font-mono-tabular"
                      >
                        {response.menu_options.resources.map((r) => {
                          const proj = response.menu_options?.projects.find((p) => p.resource_name === r.name);
                          return (
                            <option key={r.name} value={r.name}>
                              {r.name} ({r.region}{proj ? ` · ${proj.project_name}` : ""})
                            </option>
                          );
                        })}
                        <option value={`foundry-${menuRegion}-new`}>+ 新建资源 (foundry-{menuRegion}-new)</option>
                      </select>
                    </div>

                    <div>
                      <label className="block text-[11px] text-[#86868B] mb-1">3. 目标模型 (Foundry Catalog)</label>
                      <select
                        value={menuModel}
                        onChange={(e) => {
                          const m = e.target.value;
                          setMenuModel(m);
                          setMenuDeploymentName(m);
                          const mInfo = response.menu_options?.models.find((x) => x.model_name === m);
                          if (mInfo?.versions?.[0]) setMenuVersion(mInfo.versions[0]);
                        }}
                        className="w-full rounded-xl border border-black/10 bg-white px-3 py-2 font-mono-tabular font-medium text-[#0071E3]"
                      >
                        {response.menu_options.models.map((m) => (
                          <option key={m.model_name} value={m.model_name}>
                            {m.model_name} ({m.versions[0] || "latest"})
                          </option>
                        ))}
                      </select>
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                      <div>
                        <label className="block text-[11px] text-[#86868B] mb-1">4. 部署 SKU</label>
                        <select
                          value={menuSku}
                          onChange={(e) => setMenuSku(e.target.value)}
                          className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-2 text-[11px]"
                        >
                          {response.menu_options.skus.map((s) => (
                            <option key={s} value={s}>{s}</option>
                          ))}
                        </select>
                      </div>
                      <div>
                        <label className="block text-[11px] text-[#86868B] mb-1">Deployment 名</label>
                        <input
                          value={menuDeploymentName}
                          onChange={(e) => setMenuDeploymentName(e.target.value)}
                          className="w-full rounded-xl border border-black/10 bg-white px-2.5 py-2 font-mono-tabular text-[11px]"
                        />
                      </div>
                    </div>
                  </div>

                  {/* Capacity Preset Pills */}
                  <div>
                    <div className="flex items-center justify-between text-[11px] text-[#86868B] mb-1.5">
                      <span>5. 选择 TPM 容量档位</span>
                      <span className="font-mono-tabular font-semibold text-[#1D1D1F]">{menuCapacityK}K TPM ({menuCapacityK * 6} RPM)</span>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {response.menu_options.capacity_presets.map((cap) => (
                        <button
                          key={cap}
                          type="button"
                          onClick={() => setMenuCapacityK(cap)}
                          className={`rounded-full px-3 py-1 text-[11px] font-mono-tabular transition ${
                            menuCapacityK === cap ? "bg-[#1D1D1F] text-white" : "bg-white border border-black/10 text-[#515154]"
                          }`}
                        >
                          {cap}K
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 items-center pt-1">
                    <select
                      value={menuSecMode}
                      onChange={(e) => setMenuSecMode(e.target.value as SecurityMode)}
                      className="rounded-xl border border-black/10 bg-white px-3 py-1.5 text-[12px]"
                    >
                      {response.menu_options.security_modes.map((sm) => (
                        <option key={sm.value} value={sm.value}>{sm.label}</option>
                      ))}
                    </select>

                    <div className="flex flex-col gap-1 text-[11px] text-[#515154]">
                      <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={menuSyncCodex} onChange={(e) => setMenuSyncCodex(e.target.checked)} />
                        同步更新受管 Codex 默认模型
                      </label>
                      {response.menu_options.can_execute_live_azure && (
                        <label className="flex items-center gap-1.5 text-[#0071E3] font-medium">
                          <input type="checkbox" checked={menuExecLive} onChange={(e) => setMenuExecLive(e.target.checked)} />
                          同步调用真实 Azure CLI / ARM 创建云端部署
                        </label>
                      )}
                    </div>
                  </div>

                  {/* Equivalent Azure CLI Transparency Drawer */}
                  <div>
                    <button
                      type="button"
                      onClick={() => setShowCliPreview(!showCliPreview)}
                      className="inline-flex items-center gap-1 text-[11px] font-mono-tabular text-[#515154] hover:text-[#1D1D1F]"
                    >
                      <Terminal className="h-3 w-3" /> {showCliPreview ? "收起等效 Azure CLI 命令" : ">_ 查看等效 Azure CLI 命令"}
                    </button>
                    {showCliPreview && (
                      <pre className="mt-1.5 rounded-xl bg-[#1D1D1F] p-3 text-[11px] text-white/90 font-mono-tabular overflow-x-auto">
                        {`az cognitiveservices account deployment create -n ${menuResource || "foundry-prod"} --deployment-name ${menuDeploymentName} --model-name ${menuModel} --model-version ${menuVersion} --model-format OpenAI --sku-name ${menuSku} --sku-capacity ${menuCapacityK}`}
                      </pre>
                    )}
                  </div>

                  <div className="flex items-center justify-end gap-2.5 pt-1">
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
                      className="rounded-full bg-[#1D1D1F] px-5 py-1.5 text-[12px] font-medium text-white shadow-sm hover:bg-black"
                    >
                      确认按菜单参数创建
                    </button>
                  </div>
                </div>
              ) : response.blueprint ? (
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
              ) : null}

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
