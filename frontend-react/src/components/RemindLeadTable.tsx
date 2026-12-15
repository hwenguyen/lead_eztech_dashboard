import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import {
  Clock,
  Search,
  ArrowUpDown,
  Phone,
  Copy,
  Check,
  Calendar,
  AlertTriangle,
  Flame,
  CheckCircle2,
  RefreshCw,
  ExternalLink,
  Lock,
  Send,
  FileText,
  MessageSquare,
  RotateCcw,
  Loader2,
  X,
  Sparkles,
  Image as ImageIcon,
  ChevronLeft,
  ChevronRight,
  CalendarClock,
  Trash2
} from 'lucide-react';
import {
  fetchRemindLeads,
  fetchRemindRecentMessages,
  fetchMessageTemplates,
  executeCopilotAction,
  suggestCopilotReply,
  getTemplateImageUrl,
  createScheduledMessage,
  fetchScheduledMessages,
  cancelScheduledMessage,
  dispatchDueScheduledMessagesNow,
  clearClientApiCache,
  isAbortError,
  getStoredAuth,
  type RemindLeadItem,
  type RemindSummary,
  type MessageTemplateItem,
  type TemplateImageMeta,
  type CopilotReplySuggestion,
  type RecentConversationMessage,
  type ScheduledMessageItem
} from '../services/api';
import { getTabDataScope } from '../config/permissions';
import { safeFormatDate, toSafeHttpUrl, copyToClipboard, getVnTodayStr } from '../utils/format';
import { detectCustomerPronoun } from '../utils/pronoun';
import { ErrorBanner } from './ErrorBanner';
import { AccessibleModal } from './AccessibleModal';
import { PRONOUN_OPTIONS, applyPronounAndVars, type CustomerPronoun } from './MessageTemplatesDashboard';
import { showAppToast } from '../utils/toast';

interface RemindLeadTableProps {
  pagesList: string[];
  zaloPages: string[];
}

export function RemindLeadTable({ pagesList, zaloPages }: RemindLeadTableProps) {
  const authUser = getStoredAuth().user;
  const isPersonalScope = getTabDataScope(authUser, 'remind') === 'personal';
  const personalEmployeeName = (authUser?.full_name || authUser?.username || '').trim();

  const [employee, setEmployee] = useState(() => (isPersonalScope ? personalEmployeeName : ''));
  const [pageId, setPageId] = useState('');
  const [tag, setTag] = useState('all');
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [daysBucket, setDaysBucket] = useState('all');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('asc');
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(15);

  const [items, setItems] = useState<RemindLeadItem[]>([]);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [summary, setSummary] = useState<RemindSummary | null>(null);
  const [employeesList, setEmployeesList] = useState<string[]>([]);
  const [tagsList, setTagsList] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedPhone, setCopiedPhone] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  // State modal gửi tin nhắn từ Kho tin nhắn Remind
  const [templates, setTemplates] = useState<MessageTemplateItem[]>([]);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [templatesError, setTemplatesError] = useState<string | null>(null);
  const [sendLead, setSendLead] = useState<RemindLeadItem | null>(null);
  const [templateScope, setTemplateScope] = useState<'remind' | 'all' | 'recent'>('remind');
  const [templateSearch, setTemplateSearch] = useState('');
  const [selectedTplId, setSelectedTplId] = useState('');
  const [sendPronoun, setSendPronoun] = useState<CustomerPronoun>('Anh/Chị');
  const [pronounHint, setPronounHint] = useState('');
  const [manualPronounOverride, setManualPronounOverride] = useState(false);
  const [customerNameInput, setCustomerNameInput] = useState('');
  const [draftMessage, setDraftMessage] = useState('');
  const [selectedImages, setSelectedImages] = useState<TemplateImageMeta[]>([]);
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const [sentLeadIds, setSentLeadIds] = useState<Record<number, boolean>>({});
  const [aiSuggestLoading, setAiSuggestLoading] = useState(false);
  const [aiInstruction, setAiInstruction] = useState('');
  const [aiContextSummary, setAiContextSummary] = useState('');
  const [aiSuggestions, setAiSuggestions] = useState<CopilotReplySuggestion[]>([]);

  // Hẹn giờ gửi tin 1-1
  const [scheduleEnabled, setScheduleEnabled] = useState(false);
  const [scheduleAt, setScheduleAt] = useState(() => `${getVnTodayStr(1)}T08:30`);
  const [scheduledModalOpen, setScheduledModalOpen] = useState(false);
  const [scheduledList, setScheduledList] = useState<ScheduledMessageItem[]>([]);
  const [scheduledPendingCount, setScheduledPendingCount] = useState(0);
  const [scheduledLoading, setScheduledLoading] = useState(false);
  const [scheduledError, setScheduledError] = useState<string | null>(null);
  const [dispatchingDue, setDispatchingDue] = useState(false);
  const sendFormRef = useRef<HTMLFormElement | null>(null);
  const [recentMsgsByConv, setRecentMsgsByConv] = useState<
    Record<string, { messages: RecentConversationMessage[]; source: 'db' | 'pancake' }>
  >({});
  const [recentMsgsLoading, setRecentMsgsLoading] = useState(false);
  const [recentMsgsError, setRecentMsgsError] = useState<string | null>(null);
  const recentAbortRef = useRef<AbortController | null>(null);

  const copyTimerRef = useRef<number | null>(null);
  const skipCacheNextRef = useRef(false);

  // Debounce từ khóa tìm kiếm 350ms để tránh spam API & Neon Egress theo từng phím gõ
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(search.trim());
    }, 350);
    return () => window.clearTimeout(timer);
  }, [search]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
      recentAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const skipCache = skipCacheNextRef.current;
    skipCacheNextRef.current = false;

    const loadData = async () => {
      setLoading(true);
      setErrorMsg(null);
      try {
        const res = await fetchRemindLeads(
          employee || undefined,
          pageId || undefined,
          tag || undefined,
          debouncedSearch || undefined,
          daysBucket,
          sortOrder,
          page,
          pageSize,
          { signal: controller.signal, skipCache }
        );
        if (controller.signal.aborted) return;
        setItems(res.items || []);
        setTotal(res.total || 0);
        setTotalPages(Math.max(1, res.total_pages || 1));
        setSummary(res.summary);
        if (res.employees && res.employees.length > 0) {
          setEmployeesList(res.employees);
        }
        if (res.tags && res.tags.length > 0) {
          setTagsList(res.tags);
        }
      } catch (err) {
        if (isAbortError(err) || controller.signal.aborted) return;
        console.error('Error fetching remind leads:', err);
        setErrorMsg('Không thể tải danh sách chăm sóc Lead. Vui lòng thử lại.');
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    };

    loadData();
    return () => controller.abort();
  }, [employee, pageId, tag, debouncedSearch, daysBucket, sortOrder, page, pageSize, refreshTick]);

  const handleRefresh = useCallback(() => {
    clearClientApiCache('/leads/remind');
    skipCacheNextRef.current = true;
    setRefreshTick(t => t + 1);
  }, []);

  const handleFilterChange = <T,>(setter: (val: T) => void, val: T) => {
    setter(val);
    setPage(1);
  };

  const handleCopy = async (text: string) => {
    const ok = await copyToClipboard(text);
    if (!ok) return;
    setCopiedPhone(text);
    if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => setCopiedPhone(null), 2000);
  };

  const loadTemplatesIfNeeded = useCallback(async (force = false) => {
    if (!force && templates.length > 0) return;
    setTemplatesLoading(true);
    setTemplatesError(null);
    try {
      const res = await fetchMessageTemplates();
      setTemplates(res.templates || []);
    } catch (err: any) {
      setTemplatesError(err?.response?.data?.detail || 'Không thể tải Kho tin nhắn Remind.');
    } finally {
      setTemplatesLoading(false);
    }
  }, [templates.length]);

  const remindTemplates = useMemo(
    () => templates.filter(t => (t.category || '').toLowerCase().includes('remind')),
    [templates]
  );

  const visibleTemplates = useMemo(() => {
    const base = templateScope === 'remind' ? remindTemplates : templates;
    const q = templateSearch.trim().toLowerCase();
    if (!q) return base;
    return base.filter(
      t =>
        t.title.toLowerCase().includes(q) ||
        t.content.toLowerCase().includes(q) ||
        (t.category || '').toLowerCase().includes(q)
    );
  }, [templateScope, remindTemplates, templates, templateSearch]);

  const selectedTemplate = useMemo(
    () => templates.find(t => t.id === selectedTplId) || null,
    [templates, selectedTplId]
  );

  const loadRecentMessages = useCallback(
    async (convId?: string, refresh = false) => {
      const cleanId = (convId || '').trim();
      if (!cleanId) {
        setRecentMsgsError('Hội thoại này chưa có mã conversation_id.');
        return;
      }
      if (!refresh && recentMsgsByConv[cleanId]) {
        setRecentMsgsError(null);
        return;
      }
      recentAbortRef.current?.abort();
      const ctrl = new AbortController();
      recentAbortRef.current = ctrl;
      setRecentMsgsLoading(true);
      setRecentMsgsError(null);
      try {
        const res = await fetchRemindRecentMessages(cleanId, { limit: 5, refresh, signal: ctrl.signal });
        if (ctrl.signal.aborted) return;
        setRecentMsgsByConv(prev => ({
          ...prev,
          [cleanId]: { messages: res.messages || [], source: res.source || 'db' },
        }));
      } catch (err: any) {
        if (isAbortError(err) || ctrl.signal.aborted) return;
        setRecentMsgsError(err?.response?.data?.detail || 'Không thể tải 5 tin nhắn cuối.');
      } finally {
        if (!ctrl.signal.aborted) {
          setRecentMsgsLoading(false);
        }
      }
    },
    [recentMsgsByConv]
  );

  const handleSwitchModalTab = (nextTab: 'remind' | 'all' | 'recent') => {
    setTemplateScope(nextTab);
    if (nextTab === 'recent' && sendLead) {
      loadRecentMessages(sendLead.conversation_id, false);
    }
  };

  const loadScheduledQueue = useCallback(async () => {
    setScheduledLoading(true);
    setScheduledError(null);
    try {
      const res = await fetchScheduledMessages('all', 50);
      setScheduledList(res.items || []);
      setScheduledPendingCount(res.pending_count || 0);
    } catch (err: any) {
      setScheduledError(err?.response?.data?.detail || 'Không thể tải danh sách tin nhắn hẹn giờ. Vui lòng thử lại.');
    } finally {
      setScheduledLoading(false);
    }
  }, []);

  useEffect(() => {
    const refreshPendingCount = () => {
      fetchScheduledMessages('pending', 10)
        .then(res => setScheduledPendingCount(res.pending_count || 0))
        .catch(() => {});
    };
    refreshPendingCount();
    window.addEventListener('eztech-scheduled-updated', refreshPendingCount);
    return () => window.removeEventListener('eztech-scheduled-updated', refreshPendingCount);
  }, []);

  const handleOpenSendModal = useCallback((lead: RemindLeadItem) => {
    recentAbortRef.current?.abort();
    const rawName = (lead.name || '').trim();
    const isPlaceholder = !rawName || rawName === 'Khách hàng chưa đặt tên' || rawName === '(Khách hàng)';
    const cachedMsgs = lead.conversation_id ? recentMsgsByConv[lead.conversation_id.trim()]?.messages : undefined;
    const detected = detectCustomerPronoun({ name: isPlaceholder ? '' : rawName, messages: cachedMsgs });
    setSendLead(lead);
    setTemplateScope('remind');
    setTemplateSearch('');
    setSelectedTplId('');
    setSendPronoun(detected.pronoun);
    setPronounHint(detected.reason);
    setManualPronounOverride(false);
    setCustomerNameInput(isPlaceholder ? '' : rawName);
    setDraftMessage('');
    setSelectedImages([]);
    setAiInstruction('');
    setAiContextSummary('');
    setAiSuggestions([]);
    setScheduleEnabled(false);
    setScheduleAt(`${getVnTodayStr(1)}T08:30`);
    setSendError(null);
    setRecentMsgsError(null);
    setRecentMsgsLoading(false);
    loadTemplatesIfNeeded();
  }, [recentMsgsByConv, loadTemplatesIfNeeded]);

  // Tinh chỉnh ngôi xưng tự động sau khi tải xong 5 tin nhắn gần nhất (nếu Sale chưa tự bấm đổi)
  useEffect(() => {
    if (!sendLead || manualPronounOverride) return;
    const cid = (sendLead.conversation_id || '').trim();
    const entry = cid ? recentMsgsByConv[cid] : undefined;
    if (!entry?.messages?.length) return;
    const detected = detectCustomerPronoun({ name: customerNameInput || sendLead.name, messages: entry.messages });
    if (detected.pronoun !== sendPronoun || detected.reason !== pronounHint) {
      setSendPronoun(detected.pronoun);
      setPronounHint(detected.reason);
      if (selectedTemplate) {
        setDraftMessage(applyPronounAndVars(selectedTemplate.content, detected.pronoun, customerNameInput));
      }
    }
  }, [recentMsgsByConv, sendLead, manualPronounOverride, customerNameInput, selectedTemplate, sendPronoun, pronounHint]);

  const currentSendLeadIndex = useMemo(() => {
    if (!sendLead) return -1;
    return items.findIndex(it => it.lead_id === sendLead.lead_id);
  }, [sendLead, items]);

  const handleNavigateSendLead = useCallback(
    (delta: -1 | 1) => {
      if (sending || currentSendLeadIndex < 0) return;
      const nextIdx = currentSendLeadIndex + delta;
      if (nextIdx >= 0 && nextIdx < items.length) {
        handleOpenSendModal(items[nextIdx]);
      }
    },
    [sending, currentSendLeadIndex, items, handleOpenSendModal]
  );

  // Phím tắt tăng tốc trong Modal gửi tin: Ctrl+Enter gửi/hẹn giờ, Alt+←/→ (hoặc ←/→ ngoài ô nhập) chuyển khách trước/sau
  useEffect(() => {
    if (!sendLead) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
        e.preventDefault();
        sendFormRef.current?.requestSubmit();
        return;
      }
      const tagName = (e.target as HTMLElement | null)?.tagName?.toLowerCase() || '';
      const inEditable = tagName === 'input' || tagName === 'textarea' || tagName === 'select';
      if ((e.altKey && e.key === 'ArrowLeft') || (!inEditable && e.key === 'ArrowLeft')) {
        e.preventDefault();
        handleNavigateSendLead(-1);
      } else if ((e.altKey && e.key === 'ArrowRight') || (!inEditable && e.key === 'ArrowRight')) {
        e.preventDefault();
        handleNavigateSendLead(1);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [sendLead, handleNavigateSendLead]);

  const handleCloseSendModal = () => {
    if (sending) return;
    recentAbortRef.current?.abort();
    setSendLead(null);
    setSendError(null);
  };

  const handleSelectTemplate = (tpl: MessageTemplateItem) => {
    setSelectedTplId(tpl.id);
    setDraftMessage(applyPronounAndVars(tpl.content, sendPronoun, customerNameInput));
    setSelectedImages(tpl.images || []);
    setSendError(null);
  };

  const handleAiSuggestReply = async () => {
    if (!sendLead || aiSuggestLoading) return;
    setAiSuggestLoading(true);
    setAiContextSummary('');
    setAiSuggestions([]);
    setSendError(null);
    try {
      const res = await suggestCopilotReply({
        conversation_id: sendLead.conversation_id || undefined,
        sdt: sendLead.phone_number || undefined,
        page_id: sendLead.page_id,
        customer_name: customerNameInput.trim() || sendLead.name || undefined,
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

  const handleChangeSendPronoun = (nextPronoun: CustomerPronoun) => {
    setManualPronounOverride(true);
    setPronounHint('Đã chọn thủ công');
    setSendPronoun(nextPronoun);
    if (selectedTemplate) {
      setDraftMessage(applyPronounAndVars(selectedTemplate.content, nextPronoun, customerNameInput));
    }
  };

  const handleChangeCustomerName = (nextName: string) => {
    setCustomerNameInput(nextName);
    if (selectedTemplate) {
      setDraftMessage(applyPronounAndVars(selectedTemplate.content, sendPronoun, nextName));
    }
  };

  const handleSendSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!sendLead || (!draftMessage.trim() && selectedImages.length === 0) || sending) return;
    setSending(true);
    setSendError(null);
    try {
      if (scheduleEnabled) {
        if (!scheduleAt.trim()) {
          setSendError('Vui lòng chọn thời gian hẹn gửi.');
          setSending(false);
          return;
        }
        const res = await createScheduledMessage({
          conversation_id: sendLead.conversation_id,
          page_id: sendLead.page_id,
          sdt: sendLead.phone_number || undefined,
          message: draftMessage.trim(),
          image_ids: selectedImages.map(img => img.id),
          scheduled_at: scheduleAt.trim(),
        });
        if (res.item) {
          setScheduledList(prev => [res.item, ...prev.filter(it => it.id !== res.item.id)]);
        }
        setScheduledPendingCount(c => c + 1);
        showAppToast(res.message || 'Đã lên lịch gửi tin nhắn!', 'success');
        setSendLead(null);
        return;
      }

      const res = await executeCopilotAction({
        action_type: 'send_pancake_message',
        payload: {
          conversation_id: sendLead.conversation_id,
          page_id: sendLead.page_id,
          sdt: sendLead.phone_number || undefined,
          message: draftMessage.trim(),
          image_ids: selectedImages.map(img => img.id),
        },
      });
      clearClientApiCache('/leads/remind');
      const vnNowDate = new Date(Date.now() + 7 * 3600 * 1000);
      const vnNowStr = vnNowDate.toISOString().slice(0, 19);
      const sentTimeLabel = `${vnNowStr.slice(8, 10)}/${vnNowStr.slice(5, 7)}/${vnNowStr.slice(0, 4)} ${vnNowStr.slice(11, 16)}`;
      const targetLeadId = sendLead.lead_id;
      const targetConvId = (sendLead.conversation_id || '').trim();
      if (targetConvId) {
        setRecentMsgsByConv(prev => {
          const existing = prev[targetConvId];
          if (!existing) return prev;
          const appended: RecentConversationMessage = {
            is_customer: false,
            sender_name: 'Bạn (vừa gửi)',
            message:
              [draftMessage.trim(), selectedImages.length > 0 ? `[Đính kèm ${selectedImages.length} ảnh]` : '']
                .filter(Boolean)
                .join('\n') || '[Đã gửi tin nhắn]',
            sent_at: sentTimeLabel,
          };
          return {
            ...prev,
            [targetConvId]: {
              ...existing,
              messages: [...existing.messages, appended].slice(-5),
            },
          };
        });
      }
      setItems(prev =>
        prev.map(row =>
          row.lead_id === targetLeadId
            ? {
                ...row,
                contacted_at: vnNowStr,
                days_since_last_contact: 0,
                days_int: 0,
              }
            : row
        )
      );
      setSentLeadIds(prev => ({ ...prev, [targetLeadId]: true }));
      showAppToast(res.message || 'Đã gửi tin nhắn qua Pancake!', 'success');
      setSendLead(null);
    } catch (err: any) {
      const msg = err?.response?.data?.detail || 'Không thể gửi tin nhắn qua Pancake.';
      setSendError(msg);
      showAppToast(msg, 'error');
    } finally {
      setSending(false);
    }
  };

  const getDaysBadge = (daysFloat: number, daysInt: number) => {
    const safeFloat = Number.isFinite(daysFloat) ? Math.max(0, daysFloat) : 0;
    const safeInt = Number.isFinite(daysInt) ? Math.max(0, daysInt) : 0;

    if (safeInt === 0) {
      const hours = Math.round(safeFloat * 24);
      return {
        label: `Hôm nay (${hours}h)`,
        bg: 'bg-emerald-50/80 text-emerald-700 border-emerald-200/70',
        dot: 'bg-emerald-500'
      };
    }
    if (safeInt <= 3) {
      return {
        label: `${safeFloat} ngày`,
        bg: 'bg-gold-light text-gold-dark border-gold-border/80',
        dot: 'bg-gold'
      };
    }
    if (safeInt <= 7) {
      return {
        label: `${safeFloat} ngày`,
        bg: 'bg-orange-50/80 text-orange-700 border-orange-200/70',
        dot: 'bg-orange-500'
      };
    }
    return {
      label: `${safeFloat} ngày (Quá hạn)`,
      bg: 'bg-rose-50/80 text-rose-700 border-rose-200/70',
      dot: 'bg-rose-500'
    };
  };

  const safeTotalPages = Math.max(1, totalPages);

  return (
    <div className="space-y-4">
      {errorMsg && <ErrorBanner message={errorMsg} onRetry={handleRefresh} />}

      {/* Cards thống kê nhanh Remind */}
      <div className="ez-kpi-grid grid grid-cols-2 sm:grid-cols-2 lg:grid-cols-5 gap-3.5">
        <button
          type="button"
          aria-pressed={daysBucket === 'all'}
          onClick={() => handleFilterChange(setDaysBucket, 'all')}
          className={`text-left w-full cursor-pointer bg-white p-4 rounded-xl border transition-all shadow-card hover:shadow-card-hover ${
            daysBucket === 'all' ? 'border-eztech ring-2 ring-eztech/10' : 'border-slate-200/80'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-slate-500">Tổng Remind</span>
            <span className="p-1.5 rounded-lg bg-eztech-light text-eztech">
              <Clock className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy mt-2 tabular-nums">
            {(summary?.total || 0).toLocaleString()}
          </div>
        </button>

        <button
          type="button"
          aria-pressed={daysBucket === 'today'}
          onClick={() => handleFilterChange(setDaysBucket, 'today')}
          className={`text-left w-full cursor-pointer bg-white p-4 rounded-xl border transition-all shadow-card hover:shadow-card-hover ${
            daysBucket === 'today' ? 'border-emerald-500 ring-2 ring-emerald-500/10' : 'border-slate-200/80'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-slate-500">Hôm nay</span>
            <span className="p-1.5 rounded-lg bg-emerald-50 text-emerald-600">
              <CheckCircle2 className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy mt-2 tabular-nums">
            {(summary?.under_1_day || 0).toLocaleString()}
          </div>
        </button>

        <button
          type="button"
          aria-pressed={daysBucket === '1_to_3'}
          onClick={() => handleFilterChange(setDaysBucket, '1_to_3')}
          className={`text-left w-full cursor-pointer bg-white p-4 rounded-xl border transition-all shadow-card hover:shadow-card-hover ${
            daysBucket === '1_to_3' ? 'border-gold ring-2 ring-gold/15' : 'border-slate-200/80'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-slate-500">1 – 3 ngày</span>
            <span className="p-1.5 rounded-lg bg-gold-light text-gold-dark">
              <Calendar className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy mt-2 tabular-nums">
            {(summary?.days_1_to_3 || 0).toLocaleString()}
          </div>
        </button>

        <button
          type="button"
          aria-pressed={daysBucket === '3_to_7'}
          onClick={() => handleFilterChange(setDaysBucket, '3_to_7')}
          className={`text-left w-full cursor-pointer bg-white p-4 rounded-xl border transition-all shadow-card hover:shadow-card-hover ${
            daysBucket === '3_to_7' ? 'border-orange-500 ring-2 ring-orange-500/10' : 'border-slate-200/80'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-slate-500">3 – 7 ngày</span>
            <span className="p-1.5 rounded-lg bg-orange-50 text-orange-600">
              <AlertTriangle className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy mt-2 tabular-nums">
            {(summary?.days_3_to_7 || 0).toLocaleString()}
          </div>
        </button>

        <button
          type="button"
          aria-pressed={daysBucket === 'over_7'}
          onClick={() => handleFilterChange(setDaysBucket, 'over_7')}
          className={`col-span-2 lg:col-span-1 text-left w-full cursor-pointer bg-white p-4 rounded-xl border transition-all shadow-card hover:shadow-card-hover ${
            daysBucket === 'over_7' ? 'border-rose-500 ring-2 ring-rose-500/10' : 'border-slate-200/80'
          }`}
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-[0.05em] text-slate-500">&gt; 7 ngày</span>
            <span className="p-1.5 rounded-lg bg-rose-50 text-rose-600">
              <Flame className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy mt-2 tabular-nums">
            {(summary?.over_7_days || 0).toLocaleString()}
          </div>
        </button>
      </div>

      {/* Bộ lọc bảng Remind */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-[15px] font-semibold text-navy tracking-[-0.01em]">
            {tag === 'remind'
              ? 'Danh sách Remind Lead (Thẻ Remind)'
              : tag === 'all'
              ? 'Danh sách Chăm Sóc Lead (Toàn Bộ)'
              : `Danh sách Chăm Sóc Lead (${tag})`}
          </h2>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setScheduledModalOpen(true);
                void loadScheduledQueue();
              }}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-lg border border-amber-200 bg-amber-50 text-amber-800 hover:bg-amber-100 transition-colors cursor-pointer"
              title="Xem & quản lý danh sách tin nhắn 1-1 đang hẹn giờ gửi"
            >
              <CalendarClock className="w-3.5 h-3.5" />
              <span>Tin hẹn giờ{scheduledPendingCount > 0 ? ` (${scheduledPendingCount})` : ''}</span>
            </button>

            <button
              type="button"
              onClick={() => handleFilterChange(setSortOrder, sortOrder === 'asc' ? 'desc' : 'asc')}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-slate-200/90 hover:bg-slate-50 text-navy transition-colors"
              title="Nhấn để đổi chiều sắp xếp"
            >
              <ArrowUpDown className="w-3.5 h-3.5 text-eztech" />
              <span>
                {sortOrder === 'asc' ? 'Gần nhất → Xa nhất' : 'Xa nhất → Gần nhất'}
              </span>
            </button>

            <button
              type="button"
              onClick={handleRefresh}
              disabled={loading}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-eztech bg-eztech-light hover:bg-eztech-border/50 rounded-lg transition-colors disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              Làm mới
            </button>
          </div>
        </div>

        {/* Filter Controls Row */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-3 border-t border-slate-100">
          <div className="flex flex-col gap-1">
            <label htmlFor="remind-emp" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Nhân Viên Phụ Trách</label>
            {isPersonalScope ? (
              <div className="px-3 py-1.5 border border-slate-200 bg-slate-50 rounded-lg text-xs font-semibold text-navy flex items-center gap-1.5" title="Tài khoản chỉ xem dữ liệu cá nhân">
                <Lock className="w-3.5 h-3.5 text-eztech shrink-0" />
                <span className="truncate">{personalEmployeeName}</span>
              </div>
            ) : (
              <select
                id="remind-emp"
                value={employee}
                onChange={e => handleFilterChange(setEmployee, e.target.value)}
                className="px-3 py-1.5 border border-slate-200/90 rounded-lg text-xs font-medium bg-white focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech transition-all text-navy cursor-pointer"
              >
                <option value="">Tất cả nhân viên</option>
                {employeesList.map(emp => (
                  <option key={emp} value={emp}>{emp}</option>
                ))}
              </select>
            )}
          </div>

          <div className="flex flex-col gap-1">
            <label htmlFor="remind-page" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Page Nguồn Lead</label>
            <select
              id="remind-page"
              value={pageId}
              onChange={e => handleFilterChange(setPageId, e.target.value)}
              className="px-3 py-1.5 border border-slate-200/90 rounded-lg text-xs font-medium bg-white focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech transition-all text-navy cursor-pointer"
            >
              <option value="">Tất cả Page</option>
              <optgroup label="Nguồn lead">
                {pagesList
                  .filter(pg => !zaloPages.includes(pg))
                  .map(pg => (
                    <option key={pg} value={pg}>{pg}</option>
                  ))}
              </optgroup>
              {zaloPages.length > 0 && (
                <optgroup label="Zalo (chăm sóc)">
                  {zaloPages.map(pg => (
                    <option key={pg} value={pg}>{pg}</option>
                  ))}
                </optgroup>
              )}
            </select>
          </div>

          <div className="flex flex-col gap-1">
            <label htmlFor="remind-tag" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Thẻ Phân Loại (Tag)</label>
            <select
              id="remind-tag"
              value={tag}
              onChange={e => handleFilterChange(setTag, e.target.value)}
              className="px-3 py-1.5 border border-slate-200/90 rounded-lg text-xs font-medium bg-white focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech transition-all text-navy cursor-pointer"
            >
              <option value="all">Tất cả thẻ (Mọi Lead)</option>
              <option value="remind">⭐ Chỉ tag Remind</option>
              {tagsList
                .filter(t => t.toLowerCase() !== 'remind')
                .map((t, idx) => (
                  <option key={idx} value={t}>{t}</option>
                ))}
            </select>
          </div>

          <div className="flex flex-col gap-1">
            <label htmlFor="remind-search" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Tìm Tên / Số Điện Thoại</label>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-2 pointer-events-none" />
              <input
                id="remind-search"
                type="text"
                placeholder="Nhập tên hoặc SĐT..."
                value={search}
                onChange={e => handleFilterChange(setSearch, e.target.value)}
                className="w-full pl-8 pr-7 py-1.5 border border-slate-200/90 rounded-lg text-xs bg-white focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech transition-all text-navy"
              />
              {search && (
                <button
                  type="button"
                  onClick={() => handleFilterChange(setSearch, '')}
                  aria-label="Xóa từ khóa tìm kiếm"
                  className="absolute right-2 top-1.5 p-0.5 text-slate-400 hover:text-navy rounded"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Bảng Dữ Liệu Remind */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card overflow-hidden">
        {loading ? (
          <div className="flex flex-col items-center justify-center py-20 gap-3">
            <div className="animate-spin rounded-full h-8 w-8 border-2 border-slate-200 border-t-eztech" />
            <p className="text-xs text-slate-400">Đang nạp danh sách Remind lead...</p>
          </div>
        ) : items.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 text-center px-4">
            <Clock className="w-10 h-10 text-slate-300 mb-2" />
            <p className="text-sm font-semibold text-navy">
              {errorMsg ? 'Chưa tải được dữ liệu' : 'Không có lead Remind nào phù hợp'}
            </p>
            <p className="text-xs text-slate-400 mt-1">
              {errorMsg
                ? 'Vui lòng nhấn Thử lại ở thông báo lỗi phía trên'
                : 'Thử thay đổi bộ lọc nhân viên hoặc từ khóa tìm kiếm'}
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-slate-50/70 border-b border-slate-100 text-[11px] font-semibold text-slate-400 uppercase tracking-[0.06em]">
                  <th className="px-5 py-3">Khách Hàng</th>
                  <th className="px-5 py-3">Kênh / Page</th>
                  <th className="px-5 py-3">Nhân Viên</th>
                  <th className="px-5 py-3">Thẻ (Tag)</th>
                  <th className="px-5 py-3">Tương Tác Cuối</th>
                  <th className="px-5 py-3 text-right">Khoảng Cách</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-[13px]">
                {items.map(item => {
                  const badge = getDaysBadge(item.days_since_last_contact, item.days_int);
                  const safePancakeUrl = toSafeHttpUrl(item.pancake_url);
                  const rawTags = (item.status_tag || '')
                    .split(',')
                    .map(t => t.trim())
                    .filter(Boolean);
                  const remindTags = rawTags.filter(t => t.toLowerCase().includes('remind'));
                  const otherTags = rawTags.filter(t => !t.toLowerCase().includes('remind'));
                  const visibleOtherTags = otherTags.slice(0, 3);
                  const extraTagCount = Math.max(0, otherTags.length - visibleOtherTags.length);

                  return (
                    <tr key={item.lead_id} className="hover:bg-slate-50/70 transition-colors">
                      {/* Khách hàng */}
                      <td className="px-5 py-3.5 align-top">
                        <div className="font-semibold text-navy">
                          {item.name || 'Khách hàng chưa đặt tên'}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5 mt-1.5 text-xs">
                          {item.phone_number ? (
                            <span className="inline-flex items-center gap-1 font-mono text-xs text-eztech font-medium bg-eztech-light/60 px-2 py-0.5 rounded-md border border-eztech-border/60 tabular-nums">
                              <Phone className="w-3 h-3" />
                              {item.phone_number}
                              <button
                                type="button"
                                onClick={() => handleCopy(item.phone_number!)}
                                className="ml-1 hover:text-navy text-eztech/70"
                                title="Sao chép SĐT"
                                aria-label={`Sao chép số điện thoại ${item.phone_number}`}
                              >
                                {copiedPhone === item.phone_number ? (
                                  <Check className="w-3 h-3 text-emerald-600" />
                                ) : (
                                  <Copy className="w-3 h-3" />
                                )}
                              </button>
                            </span>
                          ) : (
                            <span className="text-slate-300 text-xs italic">Chưa có SĐT</span>
                          )}

                          {safePancakeUrl && (
                            <a
                              href={safePancakeUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-600 hover:text-eztech bg-white hover:bg-eztech-light px-2 py-0.5 rounded-md border border-slate-200 hover:border-eztech-border transition-colors"
                              title={`Mở Pancake: ${safePancakeUrl}`}
                            >
                              <ExternalLink className="w-3 h-3" />
                              <span>Pancake</span>
                            </a>
                          )}

                          {(item.conversation_id || item.phone_number) && (
                            <button
                              type="button"
                              onClick={() => handleOpenSendModal(item)}
                              className={`inline-flex items-center gap-1 text-[11px] font-semibold px-2 py-0.5 rounded-md border transition-colors cursor-pointer ${
                                sentLeadIds[item.lead_id]
                                  ? 'text-emerald-700 bg-emerald-50 border-emerald-200 hover:bg-emerald-100'
                                  : 'text-eztech bg-eztech-light/80 hover:bg-eztech hover:text-white border-eztech-border'
                              }`}
                              title="Chọn mẫu từ Kho tin nhắn Remind và gửi qua Pancake"
                            >
                              <Send className="w-3 h-3" />
                              <span>{sentLeadIds[item.lead_id] ? 'Đã gửi • Gửi lại' : 'Gửi tin nhắn'}</span>
                            </button>
                          )}
                        </div>
                      </td>

                      {/* Fanpage */}
                      <td className="px-5 py-3.5 align-top text-xs">
                        <span className="inline-block bg-slate-50 text-slate-600 border border-slate-200/80 px-2 py-1 rounded-md font-medium">
                          {item.page_id}
                        </span>
                      </td>

                      {/* Nhân viên phụ trách */}
                      <td className="px-5 py-3.5 align-top">
                        <span className="inline-flex items-center px-2.5 py-1 rounded-lg text-xs font-medium bg-eztech-light/60 text-navy border border-eztech-border/60">
                          {item.assigned_users || 'Chưa phân công'}
                        </span>
                      </td>

                      {/* Thẻ Tag */}
                      <td className="px-5 py-3.5 align-top">
                        <div className="flex flex-wrap gap-1">
                          {rawTags.length === 0 ? (
                            <span className="text-slate-300 italic text-xs">—</span>
                          ) : (
                            <>
                              {remindTags.map((rTag, idx) => (
                                <span
                                  key={`rem-${idx}`}
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs font-semibold bg-gold-light text-gold-dark border border-gold-border"
                                  title={
                                    item.remind_tagged_at
                                      ? `Gắn tag Remind lúc: ${item.remind_tagged_at}`
                                      : rTag
                                  }
                                >
                                  <Clock className="w-3 h-3" />
                                  {rTag}
                                </span>
                              ))}
                              {visibleOtherTags.map((tName, idx) => (
                                <span
                                  key={`tag-${idx}`}
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-xs text-slate-600 bg-slate-50 border border-slate-200/80"
                                >
                                  <span className="w-1.5 h-1.5 rounded-full bg-eztech" />
                                  {tName}
                                </span>
                              ))}
                              {extraTagCount > 0 && (
                                <span
                                  className="inline-flex items-center px-1.5 py-0.5 rounded-md text-[11px] font-medium text-slate-500 bg-slate-100 border border-slate-200/80"
                                  title={otherTags.slice(3).join(', ')}
                                >
                                  +{extraTagCount}
                                </span>
                              )}
                            </>
                          )}
                        </div>
                      </td>

                      {/* Tin nhắn cuối */}
                      <td className="px-5 py-3.5 align-top text-xs font-mono text-slate-600 tabular-nums">
                        {safeFormatDate(item.contacted_at, 'dd/MM/yyyy HH:mm', 'Chưa rõ')}
                      </td>

                      {/* Khoảng cách ngày */}
                      <td className="px-5 py-3.5 align-top text-right whitespace-nowrap">
                        <span
                          className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-semibold border tabular-nums ${badge.bg}`}
                        >
                          <span className={`w-1.5 h-1.5 rounded-full ${badge.dot}`} />
                          {badge.label}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {/* Phân trang */}
        <div className="px-5 py-3.5 bg-slate-50/50 border-t border-slate-100 flex flex-wrap items-center justify-between gap-3 text-xs text-slate-500">
          <div className="tabular-nums">
            Hiển thị{' '}
            <span className="font-mono font-semibold text-navy">
              {total > 0 ? (page - 1) * pageSize + 1 : 0}
            </span>
            –
            <span className="font-mono font-semibold text-navy">
              {Math.min(page * pageSize, total)}
            </span>{' '}
            / <span className="font-mono font-semibold text-navy">{total.toLocaleString()}</span> lead
          </div>

          <div className="flex items-center gap-3">
            <div className="flex items-center gap-1.5">
              <label htmlFor="remind-page-size">Hiển thị:</label>
              <select
                id="remind-page-size"
                aria-label="Số dòng mỗi trang"
                value={pageSize}
                onChange={e => {
                  setPageSize(Number(e.target.value));
                  setPage(1);
                }}
                className="px-2 py-1 bg-white border border-slate-200 rounded-lg text-xs font-mono text-navy focus:outline-none"
              >
                <option value={15}>15</option>
                <option value={20}>20</option>
                <option value={50}>50</option>
                <option value={100}>100</option>
              </select>
            </div>

            <div className="flex items-center gap-1">
              <button
                type="button"
                disabled={page <= 1 || loading}
                onClick={() => {
                  skipCacheNextRef.current = true;
                  setPage(p => Math.max(1, p - 1));
                }}
                className="px-2.5 py-1 bg-white border border-slate-200 rounded-lg text-navy disabled:opacity-40 disabled:pointer-events-none hover:border-eztech/40 hover:text-eztech transition-colors"
              >
                Trước
              </button>
              <span className="px-2 font-mono font-medium text-navy tabular-nums">
                {page} / {safeTotalPages}
              </span>
              <button
                type="button"
                disabled={page >= safeTotalPages || loading}
                onClick={() => {
                  skipCacheNextRef.current = true;
                  setPage(p => Math.min(safeTotalPages, p + 1));
                }}
                className="px-2.5 py-1 bg-white border border-slate-200 rounded-lg text-navy disabled:opacity-40 disabled:pointer-events-none hover:border-eztech/40 hover:text-eztech transition-colors"
              >
                Sau
              </button>
            </div>
          </div>
        </div>
      </div>

      {/* Modal chọn mẫu từ Kho tin nhắn Remind & gửi trực tiếp qua Pancake */}
      <AccessibleModal
        isOpen={Boolean(sendLead)}
        onClose={handleCloseSendModal}
        closeOnBackdrop={!sending}
        labelledBy="remind-send-modal-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-card-hover w-full max-w-2xl p-5 space-y-4 max-h-[92vh] overflow-y-auto custom-scrollbar"
      >
        {sendLead && (() => {
          const leadPancakeUrl = toSafeHttpUrl(sendLead.pancake_url);
          return (
            <>
              <div className="flex items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-eztech-light text-eztech text-[10.5px] font-semibold">
                      <FileText className="w-3 h-3" />
                      Kho tin nhắn Remind
                    </span>
                    <span className="inline-flex items-center px-2 py-0.5 rounded-md bg-slate-100 text-slate-600 text-[10.5px] font-medium">
                      {sendLead.page_id}
                    </span>
                  </div>
                  <h4 id="remind-send-modal-heading" className="text-sm font-bold text-navy truncate">
                    Gửi tin nhắn: {sendLead.name || 'Khách hàng chưa đặt tên'}
                  </h4>
                  <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                    <span className="font-mono">
                      {sendLead.phone_number ? `SĐT: ${sendLead.phone_number}` : 'Chưa có SĐT (gửi theo hội thoại Pancake)'}
                    </span>
                    {leadPancakeUrl && (
                      <a
                        href={leadPancakeUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 text-[11px] font-medium text-eztech hover:underline"
                      >
                        <span>Mở Pancake</span>
                        <ExternalLink className="w-3 h-3" />
                      </a>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <button
                    type="button"
                    disabled={sending || currentSendLeadIndex <= 0}
                    onClick={() => handleNavigateSendLead(-1)}
                    title="Khách trước (Alt + ←)"
                    className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:text-eztech hover:bg-eztech-light disabled:opacity-35 cursor-pointer"
                    aria-label="Khách trước"
                  >
                    <ChevronLeft className="w-4 h-4" />
                  </button>
                  <button
                    type="button"
                    disabled={sending || currentSendLeadIndex < 0 || currentSendLeadIndex >= items.length - 1}
                    onClick={() => handleNavigateSendLead(1)}
                    title="Khách tiếp theo (Alt + →)"
                    className="p-1.5 rounded-lg border border-slate-200 text-slate-600 hover:text-eztech hover:bg-eztech-light disabled:opacity-35 cursor-pointer"
                    aria-label="Khách tiếp theo"
                  >
                    <ChevronRight className="w-4 h-4" />
                  </button>
                  <button
                    type="button"
                    onClick={handleCloseSendModal}
                    disabled={sending}
                    className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 disabled:opacity-40 cursor-pointer shrink-0"
                    aria-label="Đóng"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>
              </div>

              {/* Bước 1: Danh sách mẫu từ Kho tin nhắn Remind hoặc 5 tin nhắn cuối */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-navy">
                    {templateScope === 'recent'
                      ? '1. Lịch sử 5 tin nhắn cuối'
                      : '1. Chọn mẫu từ Kho tin nhắn Remind'}
                  </span>
                  <div className="inline-flex flex-wrap items-center gap-1 p-0.5 rounded-lg bg-slate-100 border border-slate-200/70">
                    <button
                      type="button"
                      onClick={() => handleSwitchModalTab('remind')}
                      className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                        templateScope === 'remind'
                          ? 'gradient-brand text-white shadow-xs'
                          : 'text-slate-600 hover:text-navy'
                      }`}
                    >
                      Kho Remind ({remindTemplates.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => handleSwitchModalTab('all')}
                      className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                        templateScope === 'all'
                          ? 'gradient-brand text-white shadow-xs'
                          : 'text-slate-600 hover:text-navy'
                      }`}
                    >
                      Tất cả mẫu ({templates.length})
                    </button>
                    <button
                      type="button"
                      onClick={() => handleSwitchModalTab('recent')}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                        templateScope === 'recent'
                          ? 'gradient-brand text-white shadow-xs'
                          : 'text-slate-600 hover:text-navy'
                      }`}
                    >
                      <MessageSquare className="w-3 h-3" />
                      <span>5 tin nhắn cuối</span>
                    </button>
                  </div>
                </div>

                {templateScope === 'recent' ? (() => {
                  const convKey = (sendLead.conversation_id || '').trim();
                  const recentEntry = convKey ? recentMsgsByConv[convKey] : undefined;
                  const recentList = recentEntry?.messages || [];
                  return (
                    <div className="rounded-xl border border-slate-200/80 bg-slate-50/70 p-2.5 space-y-2">
                      <div className="flex items-center justify-between gap-2 text-[11px] text-slate-500">
                        <span>
                          {recentEntry
                            ? recentEntry.source === 'pancake'
                              ? 'Nguồn: Trực tiếp từ Pancake (tối đa 5 tin gần nhất)'
                              : 'Nguồn: Dữ liệu hệ thống đã đồng bộ (tối đa 5 tin gần nhất)'
                            : 'Tin nhắn sắp xếp từ cũ đến mới'}
                        </span>
                        {convKey && (
                          <button
                            type="button"
                            disabled={recentMsgsLoading}
                            onClick={() => loadRecentMessages(convKey, true)}
                            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-white border border-slate-200 text-eztech font-semibold hover:bg-eztech-light disabled:opacity-50 cursor-pointer shrink-0"
                            title="Tải tin nhắn mới nhất trực tiếp từ Pancake"
                          >
                            <RefreshCw className={`w-3 h-3 ${recentMsgsLoading ? 'animate-spin' : ''}`} />
                            <span>Tải từ Pancake</span>
                          </button>
                        )}
                      </div>

                      {recentMsgsLoading && !recentEntry ? (
                        <div className="flex items-center justify-center gap-2 py-8 text-xs text-slate-400">
                          <Loader2 className="w-4 h-4 animate-spin text-eztech" />
                          <span>Đang tải 5 tin nhắn cuối...</span>
                        </div>
                      ) : recentMsgsError && !recentEntry ? (
                        <div className="flex items-center justify-between gap-2 p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
                          <span>{recentMsgsError}</span>
                          {convKey && (
                            <button
                              type="button"
                              onClick={() => loadRecentMessages(convKey, false)}
                              className="px-2.5 py-1 rounded-lg bg-white border border-rose-200 font-semibold hover:bg-rose-100 cursor-pointer shrink-0"
                            >
                              Thử lại
                            </button>
                          )}
                        </div>
                      ) : recentList.length === 0 ? (
                        <div className="py-6 px-3 text-center text-xs text-slate-500 space-y-2">
                          <p>Chưa có lịch sử tin nhắn nào trong hệ thống cho hội thoại này.</p>
                          {convKey && (
                            <button
                              type="button"
                              disabled={recentMsgsLoading}
                              onClick={() => loadRecentMessages(convKey, true)}
                              className="px-3 py-1 rounded-lg bg-eztech-light text-eztech font-semibold hover:bg-eztech-border/50 disabled:opacity-50 cursor-pointer"
                            >
                              Tải thử từ Pancake
                            </button>
                          )}
                        </div>
                      ) : (
                        <>
                          {recentMsgsError && (
                            <div className="px-2.5 py-1.5 rounded-lg bg-rose-50 border border-rose-200 text-[11px] text-rose-700">
                              {recentMsgsError}
                            </div>
                          )}
                          <div className="max-h-48 overflow-y-auto space-y-2 pr-1 custom-scrollbar">
                            {recentList.map((msg, idx) => (
                              <div
                                key={`${convKey}-${idx}`}
                                className={`flex flex-col ${msg.is_customer ? 'items-start' : 'items-end'}`}
                              >
                                <div
                                  className={`max-w-[88%] rounded-xl px-3 py-2 border text-xs leading-relaxed ${
                                    msg.is_customer
                                      ? 'bg-white border-slate-200 text-navy'
                                      : 'bg-eztech-light/70 border-eztech-border/80 text-navy'
                                  }`}
                                >
                                  <div className="flex items-center justify-between gap-3 mb-1 text-[10.5px]">
                                    <span
                                      className={`font-semibold ${
                                        msg.is_customer ? 'text-slate-600' : 'text-eztech'
                                      }`}
                                    >
                                      {msg.is_customer ? `Khách (${msg.sender_name})` : msg.sender_name}
                                    </span>
                                    {msg.sent_at && (
                                      <span className="text-slate-400 font-mono tabular-nums shrink-0">
                                        {msg.sent_at}
                                      </span>
                                    )}
                                  </div>
                                  <p className="whitespace-pre-wrap break-words">{msg.message}</p>
                                </div>
                              </div>
                            ))}
                          </div>
                        </>
                      )}
                    </div>
                  );
                })() : (
                  <>
                    {(templateScope === 'remind' ? remindTemplates.length : templates.length) > 4 && (
                      <div className="relative">
                        <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2 pointer-events-none" />
                        <input
                          type="text"
                          value={templateSearch}
                          onChange={e => setTemplateSearch(e.target.value)}
                          placeholder="Tìm nhanh mẫu tin nhắn..."
                          className="w-full pl-8 pr-3 py-1.5 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
                        />
                      </div>
                    )}

                    {templatesLoading ? (
                      <div className="flex items-center justify-center gap-2 py-6 text-xs text-slate-400 border border-dashed border-slate-200 rounded-xl">
                        <Loader2 className="w-4 h-4 animate-spin text-eztech" />
                        <span>Đang tải danh sách mẫu Remind...</span>
                      </div>
                    ) : templatesError ? (
                      <div className="flex items-center justify-between gap-2 p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
                        <span>{templatesError}</span>
                        <button
                          type="button"
                          onClick={() => loadTemplatesIfNeeded(true)}
                          className="px-2.5 py-1 rounded-lg bg-white border border-rose-200 font-semibold hover:bg-rose-100 cursor-pointer shrink-0"
                        >
                          Thử lại
                        </button>
                      </div>
                    ) : visibleTemplates.length === 0 ? (
                      <div className="py-5 px-3 text-center rounded-xl border border-dashed border-slate-200 text-xs text-slate-500 space-y-2">
                        <p>
                          {templateSearch.trim()
                            ? 'Không tìm thấy mẫu nào khớp từ khóa.'
                            : 'Chưa có mẫu nào trong danh mục Remind Lead.'}
                        </p>
                        {templateScope === 'remind' && templates.length > 0 && !templateSearch.trim() && (
                          <button
                            type="button"
                            onClick={() => handleSwitchModalTab('all')}
                            className="px-3 py-1 rounded-lg bg-eztech-light text-eztech font-semibold hover:bg-eztech-border/50 cursor-pointer"
                          >
                            Xem tất cả mẫu ({templates.length})
                          </button>
                        )}
                      </div>
                    ) : (
                      <div
                        role="radiogroup"
                        aria-label="Danh sách mẫu tin nhắn Remind"
                        className="max-h-44 overflow-y-auto space-y-1.5 pr-1 custom-scrollbar"
                      >
                        {visibleTemplates.map(tpl => {
                          const isSelected = tpl.id === selectedTplId;
                          return (
                            <button
                              key={tpl.id}
                              type="button"
                              role="radio"
                              aria-checked={isSelected}
                              onClick={() => handleSelectTemplate(tpl)}
                              className={`w-full text-left px-3 py-2 rounded-xl border transition-all cursor-pointer flex items-start justify-between gap-2 ${
                                isSelected
                                  ? 'border-eztech bg-eztech-light/60 ring-2 ring-eztech/15'
                                  : 'border-slate-200/80 bg-slate-50/70 hover:bg-white hover:border-eztech/40'
                              }`}
                            >
                              <div className="min-w-0 space-y-0.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-xs font-semibold text-navy">{tpl.title}</span>
                                  {tpl.images && tpl.images.length > 0 && (
                                    <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-amber-50 border border-amber-200 text-[10px] font-semibold text-amber-800">
                                      <ImageIcon className="w-2.5 h-2.5" />
                                      {tpl.images.length} ảnh
                                    </span>
                                  )}
                                  {templateScope === 'all' && (
                                    <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-[10px] font-medium text-slate-500">
                                      {tpl.category}
                                    </span>
                                  )}
                                </div>
                                <p className="text-[11px] text-slate-500 truncate">
                                  {tpl.content.replace(/\s+/g, ' ').trim()}
                                </p>
                              </div>
                              <span
                                className={`mt-0.5 w-4 h-4 rounded-full border flex items-center justify-center shrink-0 ${
                                  isSelected
                                    ? 'bg-eztech border-eztech text-white'
                                    : 'border-slate-300 bg-white'
                                }`}
                              >
                                {isSelected && <Check className="w-2.5 h-2.5" />}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </>
                )}
              </div>

              {/* Bước 2: Ngôi xưng & Tên khách (tự đoán theo tên & lịch sử chat) */}
              <form ref={sendFormRef} onSubmit={handleSendSubmit} className="space-y-3">
                <div className="flex flex-wrap items-center gap-3 p-3 rounded-xl bg-slate-50 border border-slate-200/80">
                  <div className="space-y-1">
                    <div className="flex items-center gap-1.5">
                      <span className="block text-[11px] font-semibold text-slate-600">
                        Ngôi xưng khách:
                      </span>
                      {pronounHint && (
                        <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-eztech-light text-eztech">
                          {pronounHint}
                        </span>
                      )}
                    </div>
                    <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-white border border-slate-200">
                      {PRONOUN_OPTIONS.map(p => (
                        <button
                          key={p}
                          type="button"
                          onClick={() => handleChangeSendPronoun(p)}
                          className={`px-2.5 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
                            sendPronoun === p
                              ? 'gradient-brand text-white shadow-xs'
                              : 'text-slate-600 hover:text-navy hover:bg-slate-100'
                          }`}
                        >
                          {p}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="flex-1 min-w-[180px] space-y-1">
                    <label
                      htmlFor="remind-send-customer-name"
                      className="block text-[11px] font-semibold text-slate-600"
                    >
                      Tên khách hàng (điền vào {'{name}'}):
                    </label>
                    <input
                      id="remind-send-customer-name"
                      type="text"
                      value={customerNameInput}
                      onChange={e => handleChangeCustomerName(e.target.value)}
                      placeholder="VD: Minh, Lan... (để trống nếu không cần tên)"
                      className="w-full px-3 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
                    />
                  </div>
                </div>

                {/* Bước 3: AI gợi ý theo ngữ cảnh chat + Nội dung tin nhắn */}
                <div className="p-2.5 rounded-xl bg-eztech-light/45 border border-eztech-border/80 space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      value={aiInstruction}
                      onChange={e => setAiInstruction(e.target.value)}
                      placeholder="Hướng rep cho AI (tuỳ chọn: vd báo giá combo, hỏi lịch rảnh...)"
                      className="flex-1 min-w-[180px] px-3 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
                    />
                    <button
                      type="button"
                      disabled={aiSuggestLoading}
                      onClick={handleAiSuggestReply}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg gradient-brand text-white text-xs font-semibold hover:opacity-95 disabled:opacity-50 cursor-pointer shrink-0"
                    >
                      {aiSuggestLoading ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="w-3.5 h-3.5 text-gold-400" />
                      )}
                      <span>{aiSuggestLoading ? 'AI đang đọc chat...' : 'AI gợi ý trả lời'}</span>
                    </button>
                  </div>
                  {aiContextSummary && (
                    <p className="text-[11px] text-navy bg-white/90 rounded-lg px-2.5 py-1.5 border border-eztech-border/60">
                      <span className="font-semibold text-eztech">Tóm tắt ngữ cảnh: </span>
                      {aiContextSummary}
                    </p>
                  )}
                  {aiSuggestions.length > 0 && (
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                      {aiSuggestions.map((sug, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => {
                            setDraftMessage(sug.reply);
                            if (sug.template_id) {
                              const matched = templates.find(t => t.id === sug.template_id);
                              if (matched) {
                                setSelectedTplId(matched.id);
                                if (matched.images && matched.images.length > 0) {
                                  setSelectedImages(matched.images);
                                }
                              }
                            }
                          }}
                          className="text-left p-2.5 rounded-xl bg-white hover:bg-eztech-light border border-slate-200 hover:border-eztech transition-all cursor-pointer space-y-1"
                        >
                          <div className="text-[11px] font-bold text-eztech">{sug.label}</div>
                          <div className="text-[11px] text-slate-600 line-clamp-3 leading-relaxed">
                            {sug.reply}
                          </div>
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1.5">
                    <label htmlFor="remind-send-textarea" className="text-xs font-semibold text-navy">
                      2. Nội dung tin nhắn (có thể chỉnh sửa trước khi gửi) *
                    </label>
                    <span className="text-[11px] text-slate-400 font-mono tabular-nums">
                      {draftMessage.length} ký tự
                    </span>
                  </div>
                  <textarea
                    id="remind-send-textarea"
                    rows={6}
                    required={selectedImages.length === 0}
                    value={draftMessage}
                    onChange={e => setDraftMessage(e.target.value)}
                    placeholder="Chọn 1 mẫu tin nhắn Remind ở trên, bấm AI gợi ý trả lời, hoặc tự nhập nội dung cần gửi..."
                    className="w-full px-3.5 py-2.5 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed custom-scrollbar"
                  />
                </div>

                {selectedImages.length > 0 && (
                  <div className="p-2.5 rounded-xl bg-slate-50 border border-slate-200/80 space-y-1.5">
                    <div className="flex items-center justify-between text-[11px] font-semibold text-navy">
                      <span className="inline-flex items-center gap-1.5">
                        <ImageIcon className="w-3.5 h-3.5 text-eztech" />
                        Ảnh đính kèm từ mẫu sẽ gửi kèm ({selectedImages.length} ảnh)
                      </span>
                      <button
                        type="button"
                        onClick={() => setSelectedImages([])}
                        className="text-rose-600 hover:underline cursor-pointer"
                      >
                        Bỏ tất cả ảnh
                      </button>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {selectedImages.map(img => (
                        <div key={img.id} className="relative w-14 h-14 rounded-lg border border-slate-200 overflow-hidden bg-white">
                          <img src={getTemplateImageUrl(img.id)} alt={img.filename} className="w-full h-full object-cover" />
                          <button
                            type="button"
                            onClick={() => setSelectedImages(prev => prev.filter(x => x.id !== img.id))}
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

                {/* Tuỳ chọn hẹn giờ gửi tin 1-1 */}
                <div className="p-2.5 rounded-xl bg-amber-50/55 border border-amber-200/80 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <label className="inline-flex items-center gap-2 text-xs font-semibold text-navy cursor-pointer">
                      <input
                        type="checkbox"
                        checked={scheduleEnabled}
                        onChange={e => setScheduleEnabled(e.target.checked)}
                        className="rounded border-amber-400 text-amber-600 focus:ring-amber-500"
                      />
                      <CalendarClock className="w-3.5 h-3.5 text-amber-600" />
                      <span>Hẹn giờ gửi sau (tự gửi qua Pancake theo khung 08:00–21:45)</span>
                    </label>
                    <span className="text-[10.5px] text-slate-400 font-mono">
                      Ctrl+Enter: {scheduleEnabled ? 'Hẹn gửi' : 'Gửi'} • Alt+←/→: Đổi khách
                    </span>
                  </div>
                  {scheduleEnabled && (
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        type="datetime-local"
                        value={scheduleAt}
                        onChange={e => setScheduleAt(e.target.value)}
                        className="px-2.5 py-1.5 text-xs font-mono bg-white border border-amber-300 rounded-lg text-navy"
                      />
                      <button
                        type="button"
                        onClick={() => setScheduleAt(`${getVnTodayStr(1)}T08:30`)}
                        className="px-2 py-1 rounded-md text-[11px] font-semibold bg-white border border-amber-200 text-amber-800 hover:bg-amber-100 cursor-pointer"
                      >
                        08:30 sáng mai
                      </button>
                      <button
                        type="button"
                        onClick={() => setScheduleAt(`${getVnTodayStr(0)}T14:00`)}
                        className="px-2 py-1 rounded-md text-[11px] font-semibold bg-white border border-amber-200 text-amber-800 hover:bg-amber-100 cursor-pointer"
                      >
                        14:00 hôm nay
                      </button>
                      <button
                        type="button"
                        onClick={() => setScheduleAt(`${getVnTodayStr(0)}T20:00`)}
                        className="px-2 py-1 rounded-md text-[11px] font-semibold bg-white border border-amber-200 text-amber-800 hover:bg-amber-100 cursor-pointer"
                      >
                        20:00 tối nay
                      </button>
                    </div>
                  )}
                </div>

                {sendError && (
                  <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700">
                    {sendError}
                  </div>
                )}

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <div>
                    {selectedTemplate && (
                      <button
                        type="button"
                        onClick={() => {
                          setDraftMessage(
                            applyPronounAndVars(selectedTemplate.content, sendPronoun, customerNameInput)
                          );
                          setSelectedImages(selectedTemplate.images || []);
                        }}
                        className="px-3 py-2 rounded-xl text-xs font-medium text-slate-500 hover:text-navy hover:bg-slate-100 flex items-center gap-1.5 cursor-pointer"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                        <span>Đặt lại theo mẫu</span>
                      </button>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={handleCloseSendModal}
                      disabled={sending}
                      className="px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 disabled:opacity-50 cursor-pointer"
                    >
                      Hủy
                    </button>
                    <button
                      type="submit"
                      disabled={sending || (!draftMessage.trim() && selectedImages.length === 0)}
                      className="px-4 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-sm hover:opacity-95 disabled:opacity-45 flex items-center gap-1.5 cursor-pointer"
                    >
                      {sending ? (
                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      ) : scheduleEnabled ? (
                        <CalendarClock className="w-3.5 h-3.5" />
                      ) : (
                        <Send className="w-3.5 h-3.5" />
                      )}
                      <span>
                        {sending
                          ? scheduleEnabled
                            ? 'Đang lưu lịch gửi...'
                            : 'Đang gửi qua Pancake...'
                          : scheduleEnabled
                          ? 'Hẹn giờ gửi tin'
                          : 'Gửi tin nhắn ngay'}
                      </span>
                    </button>
                  </div>
                </div>
              </form>
            </>
          );
        })()}
      </AccessibleModal>

      {/* Modal quản lý danh sách Tin nhắn hẹn giờ 1-1 */}
      <AccessibleModal
        isOpen={scheduledModalOpen}
        onClose={() => setScheduledModalOpen(false)}
        labelledBy="scheduled-msgs-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-card-hover w-full max-w-2xl p-5 space-y-4 max-h-[88vh] overflow-y-auto custom-scrollbar"
      >
        <div className="flex items-center justify-between gap-2">
          <div>
            <h4 id="scheduled-msgs-heading" className="text-sm font-bold text-navy flex items-center gap-2">
              <CalendarClock className="w-4 h-4 text-amber-600" />
              <span>Hàng Đợi Tin Nhắn Hẹn Giờ 1-1 ({scheduledPendingCount} đang chờ)</span>
            </h4>
            <p className="text-[11px] text-slate-500">
              Hệ thống tự đẩy các tin đến hạn mỗi 15 phút (08:00–21:45 T2–T7), hoặc bấm gửi ngay các tin đã đến giờ.
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={dispatchingDue}
              onClick={async () => {
                setDispatchingDue(true);
                try {
                  const res = await dispatchDueScheduledMessagesNow();
                  showAppToast(`Đã kiểm tra ${res.checked} tin đến hạn: gửi ${res.sent}, lỗi ${res.failed}.`, 'success');
                  await loadScheduledQueue();
                } catch (err: any) {
                  showAppToast(err?.response?.data?.detail || 'Không thể chạy gửi tin đến hạn.', 'error');
                } finally {
                  setDispatchingDue(false);
                }
              }}
              className="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-eztech-light text-eztech hover:bg-eztech-border/50 disabled:opacity-50 cursor-pointer"
            >
              {dispatchingDue ? 'Đang gửi...' : 'Gửi tin đến hạn ngay'}
            </button>
            <button
              type="button"
              onClick={() => setScheduledModalOpen(false)}
              className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 cursor-pointer"
              aria-label="Đóng"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        {scheduledLoading ? (
          <div className="py-10 flex items-center justify-center gap-2 text-xs text-slate-400">
            <Loader2 className="w-4 h-4 animate-spin text-eztech" />
            <span>Đang tải danh sách lịch gửi...</span>
          </div>
        ) : scheduledError ? (
          <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-xs text-rose-700 flex items-center justify-between gap-3">
            <span>{scheduledError}</span>
            <button
              type="button"
              onClick={() => void loadScheduledQueue()}
              className="px-3 py-1.5 rounded-lg bg-white border border-rose-200 font-semibold hover:bg-rose-100 cursor-pointer shrink-0"
            >
              Thử lại
            </button>
          </div>
        ) : scheduledList.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-500 border border-dashed border-slate-200 rounded-xl">
            Chưa có tin nhắn hẹn giờ nào. Mở hộp gửi tin của 1 khách và tick &ldquo;Hẹn giờ gửi sau&rdquo; để lên lịch.
          </div>
        ) : (
          <div className="space-y-2">
            {scheduledList.map(item => (
              <div
                key={item.id}
                className="p-3 rounded-xl border border-slate-200 bg-slate-50/70 flex items-start justify-between gap-3"
              >
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="font-bold text-navy">{item.customer_name || item.phone_number || item.conversation_id}</span>
                    {item.phone_number && <span className="font-mono text-[11px] text-eztech">{item.phone_number}</span>}
                    <span className="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-[10.5px] text-slate-600">
                      {item.page_name}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded text-[10.5px] font-semibold ${
                        item.status === 'pending'
                          ? 'bg-amber-100 text-amber-800'
                          : item.status === 'sent'
                          ? 'bg-emerald-100 text-emerald-700'
                          : item.status === 'failed'
                          ? 'bg-rose-100 text-rose-700'
                          : 'bg-slate-200 text-slate-600'
                      }`}
                    >
                      {item.status === 'pending'
                        ? `Hẹn lúc ${item.scheduled_at}`
                        : item.status === 'sent'
                        ? `Đã gửi ${item.sent_at || ''}`
                        : item.status === 'failed'
                        ? 'Thất bại'
                        : 'Đã hủy'}
                    </span>
                  </div>
                  <p className="text-xs text-slate-700 whitespace-pre-wrap line-clamp-2">{item.message_text || '(Chỉ gửi ảnh)'}</p>
                  {item.image_ids?.length > 0 && (
                    <span className="inline-block text-[10.5px] text-amber-700 font-medium">
                      + Đính kèm {item.image_ids.length} ảnh
                    </span>
                  )}
                  {item.error_message && (
                    <p className="text-[11px] text-rose-600">{item.error_message}</p>
                  )}
                </div>
                {item.status === 'pending' && (
                  <button
                    type="button"
                    onClick={async () => {
                      try {
                        await cancelScheduledMessage(item.id);
                        showAppToast('Đã hủy lịch gửi tin nhắn.', 'success');
                        await loadScheduledQueue();
                      } catch (err: any) {
                        showAppToast(err?.response?.data?.detail || 'Không thể hủy lịch gửi.', 'error');
                      }
                    }}
                    className="shrink-0 p-1.5 rounded-lg text-rose-600 hover:bg-rose-50 border border-rose-200 cursor-pointer"
                    title="Hủy lịch gửi này"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </AccessibleModal>
    </div>
  );
}
