import React, { useEffect, useRef, useState } from 'react';
import {
  Sparkles,
  X,
  Send,
  RotateCcw,
  CheckSquare,
  Bell,
  UserCheck,
  Check,
  Copy,
  AlertCircle,
  Loader2,
  ArrowRight,
  Image as ImageIcon,
  CalendarClock,
} from 'lucide-react';
import {
  sendCopilotChat,
  executeCopilotAction,
  clearClientApiCache,
  lookupCopilotConversations,
  fetchMessageTemplates,
  suggestCopilotReply,
  getTemplateImageUrl,
  createScheduledMessage,
  type CopilotProposedAction,
  type CopilotConversationOption,
  type CopilotReplySuggestion,
  type MessageTemplateItem,
  type TemplateImageMeta,
} from '../services/api';
import { getVnTodayStr } from '../utils/format';
import { detectCustomerPronoun } from '../utils/pronoun';
import {
  applyPronounAndVars,
  PRONOUN_OPTIONS,
  type CustomerPronoun,
} from './MessageTemplatesDashboard';
import { showAppToast } from '../utils/toast';

interface FloatingAiCopilotProps {
  activeTab: string;
  activeTabLabel: string;
}

interface CopilotTurn {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  proposedAction?: CopilotProposedAction | null;
  actionStatus?: 'pending' | 'executing' | 'done' | 'cancelled' | 'error';
  actionResultMsg?: string;
}

const QUICK_PROMPTS = [
  'Sáng nay tôi cần xử lý những việc gì?',
  'Lên checklist hôm nay: kiểm tra lead mới, gọi lại khách nóng, cập nhật công nợ',
  'Lớp K18 hiện có những ai, ai đang còn nợ học phí?',
];

const renderInline = (text: string): React.ReactNode[] => {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`|https?:\/\/[^\s)]+)/g);
  return parts.map((p, idx) => {
    if (p.startsWith('**') && p.endsWith('**') && p.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-navy">
          {p.slice(2, -2)}
        </strong>
      );
    }
    if (p.startsWith('`') && p.endsWith('`') && p.length > 2) {
      return (
        <code key={idx} className="px-1 py-0.5 rounded bg-slate-200/70 text-[11px] font-mono text-navy">
          {p.slice(1, -1)}
        </code>
      );
    }
    if (/^https?:\/\//.test(p)) {
      return (
        <a
          key={idx}
          href={p}
          target="_blank"
          rel="noopener noreferrer"
          className="text-eztech hover:underline font-medium break-all"
        >
          {p}
        </a>
      );
    }
    return <React.Fragment key={idx}>{p}</React.Fragment>;
  });
};

const CopilotText: React.FC<{ content: string }> = ({ content }) => {
  const lines = content.split('\n');
  return (
    <div className="space-y-1.5 text-[12.5px] leading-relaxed text-navy">
      {lines.map((line, i) => {
        const t = line.trim();
        if (!t) return <div key={i} className="h-1" />;
        const ul = t.match(/^[-*•]\s+(.*)$/);
        if (ul) {
          return (
            <div key={i} className="flex items-start gap-1.5 pl-1">
              <span className="w-1.5 h-1.5 rounded-full bg-eztech mt-[7px] shrink-0" />
              <span className="flex-1">{renderInline(ul[1])}</span>
            </div>
          );
        }
        return <p key={i}>{renderInline(t)}</p>;
      })}
    </div>
  );
};

export const FloatingAiCopilot: React.FC<FloatingAiCopilotProps> = ({
  activeTab,
  activeTabLabel,
}) => {
  const [isOpen, setIsOpen] = useState(false);
  const [panelMode, setPanelMode] = useState<'chat' | 'send'>('chat');
  const [turns, setTurns] = useState<CopilotTurn[]>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // State cho chế độ Nhắn tin nhanh (SĐT học viên + Page nhắn tin + Tin nhắn mẫu / Nội dung)
  const [sendPhone, setSendPhone] = useState('');
  const [lookupLoading, setLookupLoading] = useState(false);
  const [lookupStudentName, setLookupStudentName] = useState('');
  const [lookupLop, setLookupLop] = useState('');
  const [lookupError, setLookupError] = useState('');
  const [convOptions, setConvOptions] = useState<CopilotConversationOption[]>([]);
  const [selectedConvId, setSelectedConvId] = useState('');
  const [sendTemplates, setSendTemplates] = useState<MessageTemplateItem[]>([]);
  const [selectedTplId, setSelectedTplId] = useState('');
  const [sendPronoun, setSendPronoun] = useState<CustomerPronoun>('Anh/Chị');
  const [sendMessage, setSendMessage] = useState('');
  const [sendImages, setSendImages] = useState<TemplateImageMeta[]>([]);
  const [sendingDirect, setSendingDirect] = useState(false);
  const [sendScheduleEnabled, setSendScheduleEnabled] = useState(false);
  const [sendScheduleAt, setSendScheduleAt] = useState(() => `${getVnTodayStr(1)}T08:30`);
  const [aiSuggestLoading, setAiSuggestLoading] = useState(false);
  const [aiInstruction, setAiInstruction] = useState('');
  const [aiContextSummary, setAiContextSummary] = useState('');
  const [aiSuggestions, setAiSuggestions] = useState<CopilotReplySuggestion[]>([]);
  const directSendFormRef = useRef<HTMLFormElement | null>(null);

  const handleCopy = async (text: string, id: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      window.setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 1600);
    } catch {
      showAppToast('Không thể sao chép tự động.', 'error');
    }
  };

  const formRef = useRef<HTMLFormElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, [turns, loading, isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIsOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen]);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 120)}px`;
  }, [input, isOpen]);

  useEffect(() => {
    const onPrefill = (e: Event) => {
      const detail = (e as CustomEvent<{
        message?: string;
        mode?: 'chat' | 'send';
        templateId?: string;
        rawContent?: string;
        templateImages?: TemplateImageMeta[];
      }>).detail;
      if (!detail) return;
      setIsOpen(true);
      if (detail.mode === 'send') {
        setPanelMode('send');
        if (detail.templateId) setSelectedTplId(detail.templateId);
        if (detail.message) setSendMessage(detail.message);
        if (Array.isArray(detail.templateImages)) setSendImages(detail.templateImages);
        return;
      }
      if (detail.message) {
        setPanelMode('chat');
        setInput(detail.message);
        window.requestAnimationFrame(() => inputRef.current?.focus());
      }
    };
    window.addEventListener('eztech-copilot-prefill', onPrefill);
    return () => window.removeEventListener('eztech-copilot-prefill', onPrefill);
  }, []);

  useEffect(() => {
    if (!isOpen || panelMode !== 'send' || sendTemplates.length > 0) return;
    fetchMessageTemplates()
      .then((res) => setSendTemplates(res.templates || []))
      .catch(() => {});
  }, [isOpen, panelMode, sendTemplates.length]);

  const runPhoneLookup = async (rawPhone: string) => {
    const digits = rawPhone.replace(/\D/g, '');
    if (digits.length < 9) {
      setConvOptions([]);
      setSelectedConvId('');
      setLookupStudentName('');
      setLookupLop('');
      setLookupError('');
      return;
    }
    setLookupLoading(true);
    setLookupError('');
    try {
      const res = await lookupCopilotConversations(rawPhone);
      setConvOptions(res.conversations || []);
      setSelectedConvId(res.conversations?.[0]?.conversation_id || '');
      const resolvedName = res.student_name || res.conversations?.[0]?.customer_name || '';
      setLookupStudentName(res.student_name || '');
      setLookupLop(res.lop || '');
      const detected = detectCustomerPronoun({ name: resolvedName });
      setSendPronoun(detected.pronoun);
      if (selectedTplId) {
        applySelectedTemplate(selectedTplId, detected.pronoun, resolvedName, false);
      }
      setAiContextSummary('');
      setAiSuggestions([]);
      setLookupError(res.error || (res.conversations?.length ? '' : 'Chưa tìm thấy hội thoại Pancake của SĐT này.'));
    } catch (err: any) {
      setLookupError(err?.response?.data?.detail || 'Không thể tra cứu SĐT lúc này.');
    } finally {
      setLookupLoading(false);
    }
  };

  const applySelectedTemplate = (tplId: string, pronoun: CustomerPronoun, cusName: string, updateImages = true) => {
    const picked = sendTemplates.find((t) => t.id === tplId);
    if (!picked) return;
    setSendMessage(applyPronounAndVars(picked.content, pronoun, cusName));
    if (updateImages) {
      setSendImages(picked.images || []);
    }
  };

  const handleAiSuggestReply = async () => {
    const chosenConv = convOptions.find((c) => c.conversation_id === selectedConvId);
    if (!chosenConv || aiSuggestLoading) return;
    setAiSuggestLoading(true);
    setAiContextSummary('');
    setAiSuggestions([]);
    try {
      const res = await suggestCopilotReply({
        conversation_id: chosenConv.conversation_id,
        sdt: chosenConv.phone || sendPhone.trim() || undefined,
        page_id: chosenConv.page_id,
        customer_name: lookupStudentName || chosenConv.customer_name || undefined,
        pronoun: sendPronoun,
        instruction: aiInstruction.trim() || undefined,
      });
      setAiContextSummary(res.context_summary || '');
      setAiSuggestions(res.suggestions || []);
      if (!res.suggestions?.length) {
        showAppToast('AI chưa tạo được gợi ý phù hợp, bạn thử nhập thêm hướng dẫn nhé.', 'info');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể lấy gợi ý trả lời từ AI.', 'error');
    } finally {
      setAiSuggestLoading(false);
    }
  };

  const handleDirectSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const chosenConv = convOptions.find((c) => c.conversation_id === selectedConvId);
    if (!chosenConv || (!sendMessage.trim() && sendImages.length === 0) || sendingDirect) return;
    setSendingDirect(true);
    try {
      if (sendScheduleEnabled) {
        const res = await createScheduledMessage({
          conversation_id: chosenConv.conversation_id,
          page_id: chosenConv.page_id,
          sdt: chosenConv.phone || sendPhone.trim(),
          message: sendMessage.trim(),
          image_ids: sendImages.map((img) => img.id),
          scheduled_at: sendScheduleAt,
        });
        showAppToast(res.message || 'Đã hẹn giờ gửi tin nhắn!', 'success');
        window.dispatchEvent(new CustomEvent('eztech-scheduled-updated'));
        setSendMessage('');
        setSendImages([]);
        setSelectedTplId('');
        setSendScheduleEnabled(false);
        return;
      }

      const res = await executeCopilotAction({
        action_type: 'send_pancake_message',
        payload: {
          conversation_id: chosenConv.conversation_id,
          page_id: chosenConv.page_id,
          sdt: chosenConv.phone || sendPhone.trim(),
          message: sendMessage.trim(),
          image_ids: sendImages.map((img) => img.id),
        },
      });
      clearClientApiCache('/leads/remind');
      showAppToast(res.message || 'Đã gửi tin nhắn qua Pancake!', 'success');
      setSendMessage('');
      setSendImages([]);
      setSelectedTplId('');
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể gửi tin nhắn.', 'error');
    } finally {
      setSendingDirect(false);
    }
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed || loading) return;

    setErrorMsg('');
    const historyPayload = turns.slice(-6).map((t) => ({ role: t.role, content: t.content }));
    const userTurn: CopilotTurn = {
      id: `u-${Date.now()}`,
      role: 'user',
      content: trimmed,
    };
    setTurns((prev) => [...prev, userTurn]);
    setInput('');
    setLoading(true);

    try {
      const res = await sendCopilotChat({
        message: trimmed,
        history: historyPayload,
        active_tab: activeTab,
      });
      setTurns((prev) => [
        ...prev,
        {
          id: `a-${Date.now()}`,
          role: 'assistant',
          content: res.reply,
          proposedAction: res.proposed_action,
          actionStatus: res.proposed_action ? 'pending' : undefined,
        },
      ]);
    } catch (err: any) {
      setErrorMsg(err?.response?.data?.detail || 'Không thể kết nối Trợ lý AI lúc này.');
    } finally {
      setLoading(false);
    }
  };

  const handleExecuteAction = async (turnId: string, action: CopilotProposedAction) => {
    setTurns((prev) =>
      prev.map((t) => (t.id === turnId ? { ...t, actionStatus: 'executing', actionResultMsg: undefined } : t))
    );
    try {
      const res = await executeCopilotAction({
        action_type: action.type,
        payload: action.payload,
      });
      clearClientApiCache();
      window.dispatchEvent(
        new CustomEvent('eztech-copilot-executed', { detail: { actionType: action.type } })
      );
      showAppToast(res.message || 'Đã thực hiện thành công!', 'success');
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId
            ? { ...t, actionStatus: 'done', actionResultMsg: res.message }
            : t
        )
      );
    } catch (err: any) {
      const msg = err?.response?.data?.detail || 'Không thể thực hiện thao tác.';
      showAppToast(msg, 'error');
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId ? { ...t, actionStatus: 'error', actionResultMsg: msg } : t
        )
      );
    }
  };

  const handleCancelAction = (turnId: string) => {
    setTurns((prev) =>
      prev.map((t) => (t.id === turnId ? { ...t, actionStatus: 'cancelled' } : t))
    );
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      if (e.nativeEvent.isComposing || e.keyCode === 229) return;
      formRef.current?.requestSubmit();
    }
  };

  const renderActionIcon = (type: CopilotProposedAction['type']) => {
    if (type === 'create_checklist' || type === 'update_checklist') {
      return <CheckSquare className="w-3.5 h-3.5 text-eztech shrink-0" />;
    }
    if (type === 'create_reminder' || type === 'complete_reminder') {
      return <Bell className="w-3.5 h-3.5 text-amber-600 shrink-0" />;
    }
    if (type === 'send_pancake_message') {
      return <Send className="w-3.5 h-3.5 text-eztech shrink-0" />;
    }
    return <UserCheck className="w-3.5 h-3.5 text-emerald-600 shrink-0" />;
  };

  const updateActionMessage = (turnId: string, nextMsg: string) => {
    setTurns((prev) =>
      prev.map((t) =>
        t.id === turnId && t.proposedAction
          ? {
              ...t,
              proposedAction: {
                ...t.proposedAction,
                payload: { ...t.proposedAction.payload, message: nextMsg },
              },
            }
          : t
      )
    );
  };

  const updateActionConversation = (turnId: string, opt: CopilotConversationOption) => {
    setTurns((prev) =>
      prev.map((t) =>
        t.id === turnId && t.proposedAction
          ? {
              ...t,
              proposedAction: {
                ...t.proposedAction,
                payload: {
                  ...t.proposedAction.payload,
                  conversation_id: opt.conversation_id,
                  page_id: opt.page_id,
                },
                preview: {
                  ...t.proposedAction.preview,
                  page_name: opt.page_name,
                  conversation_id: opt.conversation_id,
                  pancake_url: opt.pancake_url,
                  has_token: opt.has_token,
                },
              },
            }
          : t
      )
    );
  };

  return (
    <>
      {/* Khung chat nổi */}
      {isOpen && (
        <section
          aria-label="Trợ lý AI Copilot"
          className="ai-animate-panel fixed bottom-20 right-4 sm:right-5 z-40 w-[calc(100vw-2rem)] sm:w-[400px] h-[560px] max-h-[78vh] bg-white rounded-2xl border border-slate-200/80 shadow-card-hover flex flex-col overflow-hidden"
        >
          {/* Thanh ánh sáng đỉnh */}
          <div className={`h-[2.5px] w-full shrink-0 ${loading ? 'ai-shimmer-bar' : 'gradient-brand'}`} />

          {/* Header */}
          <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between gap-2 bg-white shrink-0">
            <div className="flex items-center gap-2.5 min-w-0">
              <div className="w-8 h-8 rounded-xl gradient-brand text-white flex items-center justify-center shadow-xs shrink-0">
                <Sparkles className="w-4 h-4 text-gold-400" />
              </div>
              <div className="min-w-0">
                <h3 className="text-xs font-bold text-navy leading-tight truncate">
                  Trợ lý AI EzTech
                </h3>
                <p className="text-[10.5px] text-slate-400 truncate">
                  Đang ở: {activeTabLabel}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-1 shrink-0">
              <div className="inline-flex items-center p-0.5 rounded-lg bg-slate-100 mr-1">
                <button
                  type="button"
                  onClick={() => setPanelMode('chat')}
                  className={`px-2 py-1 rounded-md text-[10.5px] font-semibold transition-all cursor-pointer ${
                    panelMode === 'chat' ? 'gradient-brand text-white shadow-xs' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  Chat AI
                </button>
                <button
                  type="button"
                  onClick={() => setPanelMode('send')}
                  className={`px-2 py-1 rounded-md text-[10.5px] font-semibold transition-all cursor-pointer ${
                    panelMode === 'send' ? 'gradient-brand text-white shadow-xs' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  Nhắn tin
                </button>
              </div>
              {panelMode === 'chat' && turns.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setTurns([]);
                    setErrorMsg('');
                  }}
                  title="Hội thoại mới"
                  className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
                >
                  <RotateCcw className="w-3.5 h-3.5" />
                </button>
              )}
              <button
                type="button"
                onClick={() => setIsOpen(false)}
                title="Thu gọn (Esc)"
                aria-label="Thu gọn trợ lý AI"
                className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 transition-colors cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Nội dung: chế độ Nhắn tin (SĐT + Page + Tin nhắn mẫu/Nội dung) hoặc Chat AI */}
          {panelMode === 'send' ? (
            <form
              ref={directSendFormRef}
              onSubmit={handleDirectSend}
              className="flex-1 overflow-y-auto px-4 py-3.5 space-y-3 custom-scrollbar"
            >
              <div>
                <label htmlFor="copilot-send-phone" className="block text-[11px] font-semibold text-navy mb-1">
                  1. SĐT học viên / khách hàng *
                </label>
                <div className="flex items-center gap-1.5">
                  <input
                    id="copilot-send-phone"
                    type="text"
                    required
                    value={sendPhone}
                    onChange={(e) => {
                      const val = e.target.value;
                      setSendPhone(val);
                      if (val.replace(/\D/g, '').length >= 10) {
                        runPhoneLookup(val);
                      }
                    }}
                    placeholder="Nhập SĐT (VD: 0912345678)..."
                    className="flex-1 px-3 py-1.5 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
                  />
                  <button
                    type="button"
                    onClick={() => runPhoneLookup(sendPhone)}
                    disabled={lookupLoading}
                    className="px-2.5 py-1.5 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-semibold text-navy cursor-pointer shrink-0"
                  >
                    {lookupLoading ? '...' : 'Tìm Page'}
                  </button>
                </div>
                {lookupStudentName && (
                  <p className="text-[11px] text-emerald-700 font-medium mt-1">
                    Học viên: {lookupStudentName}
                    {lookupLop ? ` • Lớp: ${lookupLop}` : ''}
                  </p>
                )}
                {lookupError && <p className="text-[11px] text-rose-600 mt-1">{lookupError}</p>}
              </div>

              <div>
                <label htmlFor="copilot-send-page" className="block text-[11px] font-semibold text-navy mb-1">
                  2. Page nhắn tin *
                </label>
                <select
                  id="copilot-send-page"
                  required
                  value={selectedConvId}
                  onChange={(e) => setSelectedConvId(e.target.value)}
                  disabled={convOptions.length === 0}
                  className="w-full px-3 py-1.5 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy disabled:opacity-60"
                >
                  {convOptions.length === 0 ? (
                    <option value="">Nhập SĐT để tải các Page của khách...</option>
                  ) : (
                    convOptions.map((c) => (
                      <option key={c.conversation_id} value={c.conversation_id}>
                        {c.page_name} {!c.has_token ? '(Chưa có Token)' : ''}
                      </option>
                    ))
                  )}
                </select>
                {(() => {
                  const chosen = convOptions.find((c) => c.conversation_id === selectedConvId);
                  if (!chosen) return null;
                  return (
                    <div className="flex items-center justify-between gap-2 mt-1">
                      {!chosen.has_token ? (
                        <span className="text-[10.5px] text-amber-700">
                          Kênh này chưa có Pancake Token.
                        </span>
                      ) : (
                        <span className="text-[10.5px] text-slate-400">Sẵn sàng gửi qua Pancake</span>
                      )}
                      {chosen.pancake_url && (
                        <a
                          href={chosen.pancake_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-[10.5px] text-eztech hover:underline"
                        >
                          Mở Pancake ↗
                        </a>
                      )}
                    </div>
                  );
                })()}
              </div>

              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <label htmlFor="copilot-send-tpl" className="text-[11px] font-semibold text-navy">
                    3. Tin nhắn mẫu &amp; Nội dung *
                  </label>
                  <div className="inline-flex items-center gap-0.5 p-0.5 rounded-md bg-slate-100">
                    {PRONOUN_OPTIONS.map((p) => (
                      <button
                        key={p}
                        type="button"
                        onClick={() => {
                          setSendPronoun(p);
                          if (selectedTplId) applySelectedTemplate(selectedTplId, p, lookupStudentName, false);
                        }}
                        className={`px-1.5 py-0.5 rounded text-[10px] font-semibold cursor-pointer ${
                          sendPronoun === p ? 'gradient-brand text-white' : 'text-slate-600 hover:text-navy'
                        }`}
                      >
                        {p}
                      </button>
                    ))}
                  </div>
                </div>
                <select
                  id="copilot-send-tpl"
                  value={selectedTplId}
                  onChange={(e) => {
                    const id = e.target.value;
                    setSelectedTplId(id);
                    if (id) {
                      applySelectedTemplate(id, sendPronoun, lookupStudentName, true);
                    } else {
                      setSendImages([]);
                    }
                  }}
                  className="w-full px-3 py-1.5 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
                >
                  <option value="">-- Chọn từ Kho tin nhắn mẫu (tuỳ chọn) --</option>
                  {sendTemplates.map((t) => (
                    <option key={t.id} value={t.id}>
                      [{t.category}] {t.title}{t.images && t.images.length > 0 ? ` (${t.images.length} ảnh)` : ''}
                    </option>
                  ))}
                </select>

                {/* AI gợi ý trả lời theo ngữ cảnh chat + RAG */}
                {selectedConvId && (
                  <div className="p-2 rounded-xl bg-eztech-light/50 border border-eztech-border/80 space-y-2">
                    <div className="flex items-center gap-1.5">
                      <input
                        type="text"
                        value={aiInstruction}
                        onChange={(e) => setAiInstruction(e.target.value)}
                        placeholder="Hướng rep (vd: báo giá, chốt học thử...)"
                        className="flex-1 min-w-0 px-2.5 py-1 text-[11px] bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-1 focus:ring-eztech text-navy"
                      />
                      <button
                        type="button"
                        disabled={aiSuggestLoading}
                        onClick={handleAiSuggestReply}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg gradient-brand text-white text-[11px] font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer shrink-0"
                      >
                        {aiSuggestLoading ? (
                          <Loader2 className="w-3 h-3 animate-spin" />
                        ) : (
                          <Sparkles className="w-3 h-3 text-gold-400" />
                        )}
                        <span>{aiSuggestLoading ? 'Đang đọc chat...' : 'AI gợi ý'}</span>
                      </button>
                    </div>
                    {aiContextSummary && (
                      <p className="text-[11px] text-navy bg-white/80 rounded-lg px-2 py-1 border border-eztech-border/50">
                        <span className="font-semibold text-eztech">Ngữ cảnh: </span>
                        {aiContextSummary}
                      </p>
                    )}
                    {aiSuggestions.length > 0 && (
                      <div className="space-y-1.5 max-h-40 overflow-y-auto custom-scrollbar">
                        {aiSuggestions.map((sug, idx) => (
                          <button
                            key={idx}
                            type="button"
                            onClick={() => {
                              setSendMessage(sug.reply);
                              if (sug.template_id) {
                                const matched = sendTemplates.find((t) => t.id === sug.template_id);
                                if (matched) {
                                  setSelectedTplId(matched.id);
                                  if (matched.images && matched.images.length > 0) {
                                    setSendImages(matched.images);
                                  }
                                }
                              }
                            }}
                            className="w-full text-left p-2 rounded-lg bg-white hover:bg-eztech-light border border-slate-200 hover:border-eztech transition-colors cursor-pointer space-y-0.5"
                          >
                            <div className="text-[10.5px] font-bold text-eztech">{sug.label}</div>
                            <div className="text-[11px] text-slate-600 line-clamp-2">{sug.reply}</div>
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                <textarea
                  rows={5}
                  required={sendImages.length === 0}
                  value={sendMessage}
                  onChange={(e) => setSendMessage(e.target.value)}
                  onKeyDown={(e) => {
                    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                      e.preventDefault();
                      directSendFormRef.current?.requestSubmit();
                    }
                  }}
                  placeholder="Nhập nội dung tin nhắn gửi tới khách (Ctrl+Enter để gửi nhanh)..."
                  className="w-full px-3 py-2 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed custom-scrollbar"
                />

                <div className="p-2 rounded-xl bg-amber-50/60 border border-amber-200/80 space-y-1.5">
                  <label className="inline-flex items-center gap-1.5 text-[11px] font-semibold text-navy cursor-pointer">
                    <input
                      type="checkbox"
                      checked={sendScheduleEnabled}
                      onChange={(e) => setSendScheduleEnabled(e.target.checked)}
                      className="rounded border-amber-400 text-amber-600"
                    />
                    <CalendarClock className="w-3.5 h-3.5 text-amber-600" />
                    <span>Hẹn giờ gửi sau</span>
                  </label>
                  {sendScheduleEnabled && (
                    <div className="flex flex-wrap items-center gap-1.5">
                      <input
                        type="datetime-local"
                        value={sendScheduleAt}
                        onChange={(e) => setSendScheduleAt(e.target.value)}
                        className="flex-1 min-w-[140px] px-2 py-1 text-[11px] font-mono bg-white border border-amber-300 rounded-lg text-navy"
                      />
                      <button
                        type="button"
                        onClick={() => setSendScheduleAt(`${getVnTodayStr(1)}T08:30`)}
                        className="px-2 py-1 rounded text-[10px] font-semibold bg-white border border-amber-200 text-amber-800 hover:bg-amber-100 cursor-pointer"
                      >
                        08:30 mai
                      </button>
                    </div>
                  )}
                </div>

                {sendImages.length > 0 && (
                  <div className="p-2 rounded-xl bg-slate-50 border border-slate-200/80 space-y-1.5">
                    <div className="flex items-center justify-between text-[10.5px] font-semibold text-navy">
                      <span className="inline-flex items-center gap-1">
                        <ImageIcon className="w-3 h-3 text-eztech" />
                        Ảnh đính kèm từ mẫu ({sendImages.length})
                      </span>
                      <button
                        type="button"
                        onClick={() => setSendImages([])}
                        className="text-rose-600 hover:underline cursor-pointer"
                      >
                        Bỏ tất cả ảnh
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {sendImages.map((img) => (
                        <div key={img.id} className="relative w-12 h-12 rounded-lg border border-slate-200 overflow-hidden bg-white">
                          <img src={getTemplateImageUrl(img.id)} alt={img.filename} className="w-full h-full object-cover" />
                          <button
                            type="button"
                            onClick={() => setSendImages((prev) => prev.filter((x) => x.id !== img.id))}
                            className="absolute top-0.5 right-0.5 w-4 h-4 rounded-full bg-slate-900/75 text-white flex items-center justify-center hover:bg-rose-600 cursor-pointer"
                            aria-label="Gỡ ảnh"
                          >
                            <X className="w-2.5 h-2.5" />
                          </button>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>

              <button
                type="submit"
                disabled={sendingDirect || !selectedConvId || (!sendMessage.trim() && sendImages.length === 0)}
                className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl gradient-brand text-white text-xs font-semibold shadow-sm hover:opacity-95 disabled:opacity-45 cursor-pointer"
              >
                {sendingDirect ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : sendScheduleEnabled ? (
                  <CalendarClock className="w-3.5 h-3.5" />
                ) : (
                  <Send className="w-3.5 h-3.5" />
                )}
                <span>
                  {sendingDirect
                    ? sendScheduleEnabled
                      ? 'Đang lưu lịch gửi...'
                      : 'Đang gửi qua Pancake...'
                    : sendScheduleEnabled
                    ? 'Hẹn giờ gửi tin (Ctrl+Enter)'
                    : 'Gửi tin nhắn ngay (Ctrl+Enter)'}
                </span>
              </button>
            </form>
          ) : (
          <>
          {/* Nội dung hội thoại */}
          <div className="flex-1 overflow-y-auto px-3.5 py-3.5 space-y-3 custom-scrollbar">
            {turns.length === 0 ? (
              <div className="py-5 text-center space-y-4">
                <div className="w-11 h-11 rounded-2xl gradient-brand text-white flex items-center justify-center mx-auto shadow-brand">
                  <Sparkles className="w-5 h-5 text-gold-400" />
                </div>
                <div className="space-y-1 px-2">
                  <p className="text-xs font-bold text-navy">Hỏi đáp, lên checklist &amp; cập nhật nhanh</p>
                  <p className="text-[11.5px] text-slate-500">
                    Mọi thay đổi dữ liệu đều hiển thị xem trước để bạn xác nhận trước khi lưu.
                  </p>
                </div>
                <div className="space-y-2 text-left">
                  {QUICK_PROMPTS.map((q, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => {
                        setInput(q);
                        window.requestAnimationFrame(() => inputRef.current?.focus());
                      }}
                      className="w-full px-3 py-2 rounded-xl border border-slate-200/80 bg-slate-50/70 hover:bg-white hover:border-eztech-border text-[12px] text-navy text-left transition-all cursor-pointer"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              turns.map((turn) => {
                const isUser = turn.role === 'user';
                const act = turn.proposedAction;
                return (
                  <div
                    key={turn.id}
                    className={`ai-animate-fade-up flex flex-col ${isUser ? 'items-end' : 'items-start'} gap-2`}
                  >
                    <div
                      className={`max-w-[88%] rounded-2xl px-3.5 py-2.5 ${
                        isUser
                          ? 'gradient-brand text-white rounded-br-md text-[12.5px] leading-relaxed whitespace-pre-wrap'
                          : 'bg-slate-50 border border-slate-200/80 rounded-tl-md'
                      }`}
                    >
                      {isUser ? (
                        turn.content
                      ) : (
                        <>
                          <CopilotText content={turn.content} />
                          <div className="mt-2 pt-1.5 border-t border-slate-200/70 flex justify-end">
                            <button
                              type="button"
                              onClick={() => handleCopy(turn.content, turn.id)}
                              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[10.5px] font-medium transition-colors cursor-pointer ${
                                copiedId === turn.id
                                  ? 'text-emerald-700 bg-emerald-50'
                                  : 'text-slate-400 hover:text-navy hover:bg-slate-200/70'
                              }`}
                            >
                              {copiedId === turn.id ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                              <span>{copiedId === turn.id ? 'Đã chép' : 'Sao chép'}</span>
                            </button>
                          </div>
                        </>
                      )}
                    </div>

                    {/* Thẻ xác nhận hành động (Human-in-the-loop) */}
                    {act && (
                      <div className="w-[92%] rounded-xl border border-eztech-border bg-white p-3 space-y-2.5 shadow-xs">
                        <div className="flex items-center gap-2">
                          {renderActionIcon(act.type)}
                          <span className="text-xs font-bold text-navy leading-snug">{act.title}</span>
                        </div>

                        {act.type === 'create_checklist' && act.preview?.items && (
                          <div className="space-y-1 text-[11.5px] text-slate-600 bg-slate-50 rounded-lg p-2.5">
                            <div className="flex flex-wrap items-center gap-2 text-[11px] font-semibold text-eztech mb-1">
                              {act.preview.date && <span>Ngày: {act.preview.date}</span>}
                              {act.preview.assignee_name && <span>• Giao cho: {act.preview.assignee_name}</span>}
                            </div>
                            {act.preview.items.map((it, idx) => (
                              <div key={idx} className="flex items-start gap-1.5">
                                <span className="text-eztech font-bold">•</span>
                                <span>{it}</span>
                              </div>
                            ))}
                          </div>
                        )}

                        {act.type === 'update_checklist' && act.preview && (
                          <div className="space-y-1 text-[11.5px] text-slate-600 bg-slate-50 rounded-lg p-2.5">
                            {act.preview.done_items && act.preview.done_items.length > 0 && (
                              <div className="space-y-0.5">
                                <div className="text-[11px] font-semibold text-emerald-700">Đánh dấu hoàn thành:</div>
                                {act.preview.done_items.map((it, idx) => (
                                  <div key={idx} className="flex items-center gap-1.5">
                                    <Check className="w-3 h-3 text-emerald-600 shrink-0" />
                                    <span>{it}</span>
                                  </div>
                                ))}
                              </div>
                            )}
                            {act.preview.add_items && act.preview.add_items.length > 0 && (
                              <div className="space-y-0.5 pt-1">
                                <div className="text-[11px] font-semibold text-eztech">Thêm đầu việc:</div>
                                {act.preview.add_items.map((it, idx) => (
                                  <div key={idx} className="flex items-start gap-1.5">
                                    <span className="text-eztech font-bold">+</span>
                                    <span>{it}</span>
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        )}

                        {(act.type === 'create_reminder' || act.type === 'complete_reminder') && act.preview && (
                          <div className="text-[11.5px] text-slate-600 bg-slate-50 rounded-lg p-2.5 space-y-1">
                            {act.preview.assignee_name && (
                              <div className="text-[11px] font-semibold text-eztech">
                                Giao cho: {act.preview.assignee_name}
                              </div>
                            )}
                            <div>
                              <span className="font-semibold text-navy">Thời gian:</span> {act.preview.remind_at}
                            </div>
                            {act.preview.description && <div>{act.preview.description}</div>}
                          </div>
                        )}

                        {act.type === 'update_student' && act.preview?.changes && (
                          <div className="text-[11.5px] bg-slate-50 rounded-lg p-2.5 space-y-1.5">
                            <div className="text-[11px] font-semibold text-navy">
                              {act.preview.student_name} • {act.preview.phone}
                            </div>
                            {act.preview.changes.map((ch) => (
                              <div key={ch.field} className="flex flex-wrap items-center gap-1 text-[11px]">
                                <span className="font-semibold text-slate-600">{ch.label}:</span>
                                <span className="text-slate-400 line-through">{ch.old_value}</span>
                                <ArrowRight className="w-3 h-3 text-eztech shrink-0" />
                                <span className="font-semibold text-emerald-700">{ch.new_value}</span>
                              </div>
                            ))}
                          </div>
                        )}

                        {act.type === 'send_pancake_message' && act.preview && (
                          <div className="text-[11.5px] bg-slate-50 rounded-lg p-2.5 space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-1 text-[11px]">
                              <span className="font-semibold text-navy">
                                {act.preview.student_name}
                                {act.preview.phone ? ` • ${act.preview.phone}` : ''}
                              </span>
                              {act.preview.available_conversations && act.preview.available_conversations.length > 1 ? (
                                <select
                                  aria-label="Chọn Page nhắn tin"
                                  disabled={turn.actionStatus === 'done' || turn.actionStatus === 'executing'}
                                  value={String(act.payload.conversation_id || '')}
                                  onChange={(e) => {
                                    const opt = act.preview?.available_conversations?.find(
                                      (c) => c.conversation_id === e.target.value
                                    );
                                    if (opt) updateActionConversation(turn.id, opt);
                                  }}
                                  className="px-2 py-0.5 rounded bg-eztech-light text-eztech font-semibold text-[10.5px] border border-eztech-border"
                                >
                                  {act.preview.available_conversations.map((c) => (
                                    <option key={c.conversation_id} value={c.conversation_id}>
                                      {c.page_name}
                                    </option>
                                  ))}
                                </select>
                              ) : (
                                <span className="px-1.5 py-0.5 rounded bg-eztech-light text-eztech font-semibold text-[10px]">
                                  {act.preview.page_name}
                                </span>
                              )}
                            </div>
                            {act.preview.has_token === false && (
                              <div className="text-[10.5px] text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1">
                                Kênh này chưa có Pancake Token (cấu hình trong Bot Gửi Tin).
                              </div>
                            )}
                            <textarea
                              rows={5}
                              disabled={turn.actionStatus === 'done' || turn.actionStatus === 'executing'}
                              value={String(act.payload.message ?? act.preview.message ?? '')}
                              onChange={(e) => updateActionMessage(turn.id, e.target.value)}
                              className="w-full px-2.5 py-1.5 text-[11.5px] bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed"
                            />
                            {act.preview.pancake_url && (
                              <a
                                href={act.preview.pancake_url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-block text-[10.5px] text-eztech hover:underline"
                              >
                                Mở hội thoại trên Pancake ↗
                              </a>
                            )}
                          </div>
                        )}

                        {turn.actionStatus === 'done' ? (
                          <div className="flex items-center gap-1.5 text-[11.5px] font-semibold text-emerald-700 bg-emerald-50 border border-emerald-200 rounded-lg px-2.5 py-1.5">
                            <Check className="w-3.5 h-3.5 shrink-0" />
                            <span>{turn.actionResultMsg || 'Đã thực hiện thành công.'}</span>
                          </div>
                        ) : turn.actionStatus === 'cancelled' ? (
                          <div className="text-[11px] text-slate-400 italic">Đã hủy thao tác này.</div>
                        ) : (
                          <>
                            {turn.actionStatus === 'error' && turn.actionResultMsg && (
                              <div className="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-2.5 py-1.5">
                                {turn.actionResultMsg}
                              </div>
                            )}
                            <div className="flex items-center gap-2 pt-0.5">
                              <button
                                type="button"
                                disabled={turn.actionStatus === 'executing'}
                                onClick={() => handleExecuteAction(turn.id, act)}
                                className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg gradient-brand text-white text-xs font-semibold hover:opacity-95 disabled:opacity-50 transition-all cursor-pointer"
                              >
                                {turn.actionStatus === 'executing' ? (
                                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                ) : (
                                  <Check className="w-3.5 h-3.5" />
                                )}
                                <span>
                                  {turn.actionStatus === 'executing'
                                    ? act.type === 'send_pancake_message'
                                      ? 'Đang gửi...'
                                      : 'Đang lưu...'
                                    : act.type === 'send_pancake_message'
                                      ? 'Xác nhận gửi'
                                      : 'Xác nhận'}
                                </span>
                              </button>
                              <button
                                type="button"
                                disabled={turn.actionStatus === 'executing'}
                                onClick={() => handleCancelAction(turn.id)}
                                className="px-3 py-1.5 rounded-lg border border-slate-200 text-xs font-medium text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
                              >
                                Hủy
                              </button>
                            </div>
                          </>
                        )}
                      </div>
                    )}
                  </div>
                );
              })
            )}

            {loading && (
              <div className="flex items-center gap-2.5 bg-slate-50 border border-slate-200/80 rounded-2xl rounded-tl-md px-3.5 py-2.5 w-fit">
                <div className="flex items-center gap-1">
                  <span className="ai-dot w-1.5 h-1.5 rounded-full bg-brand-500" style={{ animationDelay: '0ms' }} />
                  <span className="ai-dot w-1.5 h-1.5 rounded-full bg-gold-500" style={{ animationDelay: '160ms' }} />
                  <span className="ai-dot w-1.5 h-1.5 rounded-full bg-brand-400" style={{ animationDelay: '320ms' }} />
                </div>
                <span className="text-[11.5px] text-slate-500">Đang xử lý...</span>
              </div>
            )}

            {errorMsg && (
              <div role="alert" className="flex items-center gap-2 px-3 py-2 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 text-[11.5px]">
                <AlertCircle className="w-3.5 h-3.5 shrink-0" />
                <span>{errorMsg}</span>
              </div>
            )}
            <div ref={endRef} />
          </div>

          {/* Ô nhập liệu */}
          <form
            ref={formRef}
            onSubmit={handleSend}
            className="p-3 border-t border-slate-100 bg-white shrink-0"
          >
            <div className="ai-composer rounded-xl border p-2 pl-3 flex items-end gap-2">
              <textarea
                ref={inputRef}
                rows={1}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Hỏi nhanh, tạo checklist, cập nhật HV..."
                aria-label="Nhập yêu cầu cho Trợ lý AI"
                className="flex-1 min-h-[28px] max-h-[120px] bg-transparent text-[12.5px] text-navy placeholder:text-slate-400 focus:outline-none resize-none custom-scrollbar"
              />
              <button
                type="submit"
                disabled={loading || !input.trim()}
                aria-label="Gửi yêu cầu"
                className="w-8 h-8 rounded-lg gradient-brand text-white flex items-center justify-center shadow-xs hover:opacity-95 disabled:opacity-40 transition-all cursor-pointer shrink-0 active:scale-[0.96]"
              >
                <Send className="w-3.5 h-3.5" />
              </button>
            </div>
          </form>
          </>
          )}
        </section>
      )}

      {/* Nút nổi góc màn hình (FAB) */}
      <button
        type="button"
        onClick={() => setIsOpen((v) => !v)}
        aria-label={isOpen ? 'Đóng trợ lý AI' : 'Mở trợ lý AI'}
        title="Trợ lý AI EzTech"
        className="fixed bottom-5 right-5 z-40 h-12 px-4 rounded-full gradient-brand text-white shadow-brand hover:opacity-95 active:scale-[0.96] transition-all flex items-center gap-2 cursor-pointer"
      >
        {isOpen ? (
          <X className="w-5 h-5" />
        ) : (
          <>
            <Sparkles className="w-4 h-4 text-gold-400" />
            <span className="text-xs font-bold tracking-tight hidden sm:inline">Trợ lý AI</span>
          </>
        )}
      </button>
    </>
  );
};
