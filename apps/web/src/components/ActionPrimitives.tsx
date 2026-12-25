import React, { useEffect, useState } from "react";
import { AlertCircle, Check, Eye, EyeOff, HelpCircle, Loader2, RefreshCw, RotateCcw, X } from "lucide-react";
import type { CacheMeta } from "../types/api";

interface ActionButtonProps {
  onClick: () => Promise<void | boolean> | void | boolean;
  label: string;
  busyLabel?: string;
  doneLabel?: string;
  actionHint?: string;
  variant?: "primary" | "blue" | "secondary" | "danger" | "amber";
  size?: "sm" | "md" | "full";
  icon?: React.ReactNode;
  disabled?: boolean;
  cooldownMs?: number;
  className?: string;
  type?: "button" | "submit";
}

/**
 * Production 4-State Cooldown Button:
 * Idle -> Running (locked + spinner) -> Cooldown Done (Emerald #10B981 + Checkmark for 2s) -> Idle
 */
export const ActionButton: React.FC<ActionButtonProps> = ({
  onClick,
  label,
  busyLabel = "正在执行...",
  doneLabel = "已生效",
  actionHint,
  variant = "primary",
  size = "md",
  icon,
  disabled = false,
  cooldownMs = 2000,
  className = "",
  type = "button",
}) => {
  const [phase, setPhase] = useState<"idle" | "running" | "done" | "error">("idle");
  const [errMsg, setErrMsg] = useState("");

  useEffect(() => {
    if (phase === "done" || phase === "error") {
      const timer = window.setTimeout(() => setPhase("idle"), cooldownMs);
      return () => window.clearTimeout(timer);
    }
  }, [phase, cooldownMs]);

  const handleClick = async (e: React.MouseEvent<HTMLButtonElement>) => {
    if (type === "submit") {
      e.preventDefault();
    }
    if (phase === "running" || phase === "done" || disabled) return;
    setPhase("running");
    setErrMsg("");
    try {
      const outcome = await onClick();
      if (outcome === false) {
        setPhase("idle");
        return;
      }
      setPhase("done");
    } catch (err) {
      setErrMsg((err as Error).message || "失败");
      setPhase("error");
    }
  };

  const sizeCls =
    size === "sm"
      ? "px-3 py-1 text-[11px]"
      : size === "full"
      ? "w-full px-4 py-2.5 text-[13px]"
      : "px-4 py-1.5 text-[12px]";

  let colorCls = "bg-[#1D1D1F] text-white hover:bg-black";
  if (phase === "running") {
    colorCls = "bg-[#E8E8ED] text-[#515154] cursor-wait";
  } else if (phase === "done") {
    colorCls = "bg-emerald-600 text-white shadow-xs cursor-default";
  } else if (phase === "error") {
    colorCls = "bg-red-600 text-white";
  } else if (variant === "blue") {
    colorCls = "bg-[#0071E3] text-white hover:bg-[#0062C4]";
  } else if (variant === "secondary") {
    colorCls = "border border-black/12 bg-white text-[#1D1D1F] hover:bg-[#F5F5F7]";
  } else if (variant === "danger") {
    colorCls = "border border-red-500/25 bg-red-50/80 text-red-700 hover:bg-red-100";
  } else if (variant === "amber") {
    colorCls = "border border-amber-500/30 bg-amber-50/80 text-amber-900 hover:bg-amber-100";
  }

  return (
    <button
      type={type}
      disabled={disabled || phase === "running"}
      onClick={(e) => void handleClick(e)}
      title={actionHint}
      className={`inline-flex items-center justify-center gap-1.5 rounded-full font-medium transition-all duration-200 disabled:opacity-60 ${sizeCls} ${colorCls} ${className}`}
    >
      {phase === "running" ? (
        <>
          <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
          <span>{busyLabel}</span>
        </>
      ) : phase === "done" ? (
        <>
          <Check className="h-3.5 w-3.5 shrink-0" />
          <span>{doneLabel}</span>
        </>
      ) : phase === "error" ? (
        <>
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          <span className="truncate max-w-44">{errMsg}</span>
        </>
      ) : (
        <>
          {icon}
          <span>{label}</span>
        </>
      )}
    </button>
  );
};

/**
 * Contextual Explainability Popover (`?`) for metrics, parameters & architecture terms.
 * Replaces verbose prose paragraphs with a restrained Apple-style `?` badge.
 */
export const HelpTip: React.FC<{
  term: string;
  what: string;
  basis?: string;
  tip?: string;
}> = ({ term, what, basis, tip }) => {
  const [open, setOpen] = useState(false);
  const [alignRight, setAlignRight] = useState(false);

  const updateAlignment = (el: HTMLElement | null) => {
    if (!el || typeof window === "undefined") return;
    const rect = el.getBoundingClientRect();
    setAlignRight(rect.left > window.innerWidth * 0.52);
  };

  return (
    <span
      className="relative inline-flex items-center align-middle ml-1.5"
      onMouseEnter={(e) => {
        updateAlignment(e.currentTarget);
        setOpen(true);
      }}
      onMouseLeave={() => setOpen(false)}
    >
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          updateAlignment(e.currentTarget);
          setOpen((v) => !v);
        }}
        aria-label={`了解 ${term}`}
        className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-black/[0.05] text-[#515154] hover:bg-[#0071E3]/15 hover:text-[#0071E3] transition text-[11px] font-semibold"
      >
        ?
      </button>

      {open && (
        <div
          onClick={(e) => e.stopPropagation()}
          className={`max-sm:fixed max-sm:left-4 max-sm:right-4 max-sm:top-24 max-sm:w-auto max-sm:translate-x-0 sm:absolute sm:top-full z-50 mt-2 sm:w-72 ${
            alignRight ? "sm:right-0 sm:left-auto sm:translate-x-0" : "sm:left-1/2 sm:-translate-x-1/2"
          } rounded-2xl border border-black/10 bg-white p-3.5 text-left shadow-xl space-y-1.5 font-sans font-normal normal-case tracking-normal whitespace-normal break-words`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[12px] font-semibold text-[#1D1D1F]">{term}</span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="rounded-full p-0.5 text-[#86868B] hover:text-[#1D1D1F]"
            >
              <X className="h-3 w-3" />
            </button>
          </div>
          <p className="text-[11px] leading-relaxed text-[#515154]">{what}</p>
          {basis && (
            <div className="rounded-lg bg-[#F5F5F7] px-2.5 py-1.5 text-[11px] text-[#515154]">
              <span className="font-semibold text-[#1D1D1F]">依据：</span>
              {basis}
            </div>
          )}
          {tip && (
            <div className="text-[11px] text-[#0071E3]">
              <span className="font-semibold">建议：</span>
              {tip}
            </div>
          )}
        </div>
      )}
    </span>
  );
};

/**
 * Zero-Clutter Page Header + `?` Popover Guide:
 * Eliminates horizontal banner clutter; explanations stay hidden inside `?` until explicitly opened.
 */
export const ModuleGuideBanner: React.FC<{
  storageKey: string;
  title: string;
  summary: string;
  steps: Array<{ label: string; detail: string }>;
}> = ({ title, summary, steps }) => {
  const [open, setOpen] = useState(false);

  return (
    <div className="relative flex items-center justify-between gap-3 px-0.5">
      <div className="flex items-center gap-2 min-w-0">
        <h2 className="text-[16px] font-semibold tracking-tight text-[#1D1D1F] truncate">{title}</h2>
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          title="查看本页功能原理与操作指引"
          aria-label={`查看 ${title} 说明`}
          className={`inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold transition ${
            open
              ? "border-[#0071E3] bg-[#0071E3] text-white"
              : "border-black/12 bg-white text-[#515154] hover:border-[#0071E3]/40 hover:text-[#0071E3]"
          }`}
        >
          ?
        </button>
      </div>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute top-full left-0 z-50 mt-2 w-[min(100cqw,calc(100vw-2rem),42rem)] rounded-2xl border border-black/10 bg-white p-4 shadow-2xl space-y-3 whitespace-normal break-words">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-2">
                <HelpCircle className="h-4 w-4 text-[#0071E3] shrink-0" />
                <div>
                  <div className="text-[13px] font-semibold text-[#1D1D1F]">{title}</div>
                  <div className="text-[12px] text-[#515154] mt-0.5">{summary}</div>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="rounded-full p-1 text-[#86868B] hover:bg-[#F5F5F7] hover:text-[#1D1D1F]"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {steps.map((s, idx) => (
                <div key={idx} className="rounded-xl bg-[#F5F5F7]/85 px-3 py-2 text-[11px]">
                  <div className="font-semibold text-[#1D1D1F]">{s.label}</div>
                  <div className="mt-0.5 text-[#515154] leading-relaxed">{s.detail}</div>
                </div>
              ))}
            </div>
          </div>
        </>
      )}
    </div>
  );
};

/**
 * Shared "估算" marker for every Foundry cost value computed by Foundry Guard from its price sheet
 * (as opposed to Azure Cost Management / GitHub billing actuals). Keep it subtle and consistent.
 */
export const ESTIMATE_TOOLTIP = "由 Foundry Guard 按价目表估算，非 Azure 账单";

export const EstimateBadge: React.FC<{ className?: string; title?: string }> = ({ className = "", title = ESTIMATE_TOOLTIP }) => (
  <span
    title={title}
    aria-label={`估算：${title}`}
    className={`ml-1 inline-flex shrink-0 items-center whitespace-nowrap rounded-full bg-black/[0.05] px-1.5 py-px align-middle font-sans text-[11px] font-medium leading-4 text-[#86868B] ${className}`}
  >
    估算
  </span>
);

/**
 * Data Provenance & SWR Cache Freshness Pill with Cooldown Force-Sync Button.
 */
export const FreshnessBadge: React.FC<{
  cacheMeta?: CacheMeta;
  provenanceLabel?: string;
  onForceSync?: () => Promise<void>;
}> = ({ cacheMeta, provenanceLabel = "5m 只读缓存", onForceSync }) => {
  const age = cacheMeta?.age_seconds ?? 0;
  const ageText = age < 10 ? "刚刚同步" : age < 60 ? `${age}s 前` : `${Math.floor(age / 60)}m 前`;

  return (
    <div className="inline-flex flex-wrap items-center gap-2 text-[11px]">
      <span className="rounded-full bg-[#F5F5F7] px-2.5 py-1 font-mono-tabular text-[#515154]">
        {provenanceLabel} · {cacheMeta?.syncing_in_background ? "后台只读同步中..." : ageText}
      </span>
      {onForceSync && (
        <ActionButton
          size="sm"
          variant="secondary"
          label="只读刷新云端资产"
          busyLabel="只读拉取中..."
          doneLabel="资产已对齐"
          actionHint="100% 纯只读 GET：仅同步订阅名、Foundry 资源安全状态、模型部署列表、TPM 配额上限与 Monitor 聚合计数；绝不修改云端配置、绝不读取对话内容"
          icon={<RefreshCw className="h-3 w-3" />}
          onClick={onForceSync}
        />
      )}
    </div>
  );
};

/**
 * Browser-Autofill-Safe Masked Secret Input (Zero raw password-type inputs on non-login tool forms!).
 * Prevents Chrome/Safari/1Password from polluting adjacent SSH Host or Client ID fields.
 */
export const MaskedSecretInput: React.FC<{
  value: string;
  onChange: (nextVal: string) => void;
  placeholder?: string;
  className?: string;
  ariaLabel?: string;
}> = ({ value, onChange, placeholder = "", className = "", ariaLabel = "密钥输入" }) => {
  const [revealed, setRevealed] = useState(false);

  return (
    <div className="relative flex items-center w-full">
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        aria-label={ariaLabel}
        autoComplete="off"
        spellCheck={false}
        data-1p-ignore="true"
        data-lpignore="true"
        data-form-type="other"
        className={`w-full pr-8 font-mono-tabular ${revealed ? "" : "masked-secret-disc"} ${className}`}
      />
      <button
        type="button"
        onClick={() => setRevealed((v) => !v)}
        aria-label={revealed ? "隐藏掩码" : "显示明文"}
        className="absolute right-2 rounded-full p-1 text-[#86868B] hover:text-[#1D1D1F]"
      >
        {revealed ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
      </button>
    </div>
  );
};

/**
 * Apple HIG 3.5-Second Reversible Undo Capsule Bar for High-Impact Actions.
 */
export const UndoToastBar: React.FC<{
  message: string | null;
  onUndo: () => Promise<void> | void;
  onDismiss: () => void;
  durationMs?: number;
}> = ({ message, onUndo, onDismiss, durationMs = 3500 }) => {
  useEffect(() => {
    if (!message) return;
    const t = window.setTimeout(() => onDismiss(), durationMs);
    return () => window.clearTimeout(t);
  }, [message, onDismiss, durationMs]);

  if (!message) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="fixed bottom-5 left-1/2 z-50 -translate-x-1/2 flex items-center gap-3 rounded-full bg-[#1D1D1F] px-4 py-2.5 text-[12px] text-white shadow-xl border border-white/10"
    >
      <span>{message}</span>
      <button
        type="button"
        onClick={() => {
          void onUndo();
          onDismiss();
        }}
        className="inline-flex items-center gap-1 rounded-full bg-[#0071E3] px-3 py-1 text-[11px] font-semibold text-white hover:bg-[#0062C4]"
      >
        <RotateCcw className="h-3 w-3" /> 撤回 (3.5s)
      </button>
      <button type="button" onClick={onDismiss} aria-label="关闭通知" className="text-white/60 hover:text-white">
        <X className="h-3.5 w-3.5" />
      </button>
    </div>
  );
};

