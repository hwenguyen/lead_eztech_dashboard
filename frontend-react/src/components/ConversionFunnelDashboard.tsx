import React, { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import { format, subDays, startOfMonth } from 'date-fns';
import {
  RefreshCw,
  Search,
  ExternalLink,
  Copy,
  Check,
  Calendar,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Sparkles,
  Loader2,
  AlertCircle,
  MessageSquare,
} from 'lucide-react';
import {
  ResponsiveContainer,
  BarChart,
  Bar,
  LineChart,
  Line,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  Legend,
  ReferenceLine,
  Cell,
} from 'recharts';
import {
  fetchConversionFunnelSummary,
  fetchConversionFunnelLeads,
  analyzeConversionFunnelWhy,
  isAbortError,
  type ConversionFunnelSummaryResponse,
  type ConversionFunnelLeadItem,
  type ConversionFunnelBreakdownRow,
  type ConversionFunnelAiWhyResponse,
} from '../services/api';
import { copyToClipboard, safeFormatDate, toSafeHttpUrl } from '../utils/format';
import { showAppToast } from '../utils/toast';
import { ErrorBanner } from './ErrorBanner';
import { MultiPageSelect } from './MultiPageSelect';

interface ConversionFunnelDashboardProps {
  zaloPages: string[];
}

// Cohesive Navy → EzTech Blue tonal progression (amber for optional Remind branch, emerald for won)
const STAGE_BAR_HEX = ['#0A1F44', '#163A7A', '#D97706', '#1E5BD6', '#4F7BE8', '#059669'];

const STAGE_BADGE_COLORS: Record<string, string> = {
  co_thong_tin: 'bg-slate-100 text-slate-700 border-slate-200',
  da_gui_tt: 'bg-blue-50 text-blue-700 border-blue-200',
  remind: 'bg-amber-50 text-amber-800 border-amber-200',
  quan_tam_sau: 'bg-sky-50 text-sky-700 border-sky-200',
  dong_y_hoc: 'bg-indigo-50 text-indigo-700 border-indigo-200',
  da_la_hoc_vien: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  untagged: 'bg-slate-50 text-slate-500 border-slate-200',
};

const SHORT_STAGE_LABELS: Record<string, string> = {
  co_thong_tin: 'Có TT',
  da_gui_tt: 'Gửi TT',
  remind: 'Remind',
  quan_tam_sau: 'QTS',
  dong_y_hoc: 'Đồng ý',
};

const getRateTextClass = (rate: number | null | undefined) => {
  if (rate === null || rate === undefined) return 'text-slate-300';
  if (rate >= 50) return 'text-emerald-700 bg-emerald-50/80 border-emerald-200/80';
  if (rate >= 25) return 'text-amber-800 bg-amber-50/80 border-amber-200/80';
  return 'text-rose-700 bg-rose-50/80 border-rose-200/80';
};

const TAG_TREND_SERIES: Array<{ key: 'co_thong_tin' | 'da_gui_tt' | 'remind' | 'quan_tam_sau' | 'dong_y_hoc' | 'da_la_hoc_vien'; label: string; color: string; dashed?: boolean }> = [
  { key: 'co_thong_tin', label: 'Có thông tin', color: '#0A1F44' },
  { key: 'da_gui_tt', label: 'Đã gửi TT', color: '#1E5BD6' },
  { key: 'remind', label: 'Remind', color: '#D97706', dashed: true },
  { key: 'quan_tam_sau', label: 'Quan tâm sâu', color: '#0284C7' },
  { key: 'dong_y_hoc', label: 'Đồng ý học', color: '#4F46E5' },
  { key: 'da_la_hoc_vien', label: 'Đã là học viên', color: '#059669' },
];

const SEVERITY_DOT: Record<string, string> = {
  high: 'bg-rose-500',
  medium: 'bg-amber-500',
  info: 'bg-eztech',
};

export const ConversionFunnelDashboard: React.FC<ConversionFunnelDashboardProps> = ({
  zaloPages,
}) => {
  const [startDate, setStartDate] = useState(() => format(subDays(new Date(), 29), 'yyyy-MM-dd'));
  const [endDate, setEndDate] = useState(() => format(new Date(), 'yyyy-MM-dd'));
  const [activeDatePreset, setActiveDatePreset] = useState<'7d' | '30d' | 'month' | '90d' | 'custom'>('30d');

  // Filter order: Page/Kênh FIRST (default: zalo_all) -> Nhân viên SECOND
  const [channelScope, setChannelScope] = useState<string>('zalo_all');
  const [employee, setEmployee] = useState<string>('');
  const [cohortMode, setCohortMode] = useState<'active' | 'created'>('active');
  const [ghostDays, setGhostDays] = useState<number>(7);

  const [summary, setSummary] = useState<ConversionFunnelSummaryResponse | null>(null);
  const [loadingSummary, setLoadingSummary] = useState<boolean>(true);
  const [summaryError, setSummaryError] = useState<string | null>(null);

  // Breakdown order: Page/Kênh FIRST -> Nhân viên SECOND
  const [breakdownTab, setBreakdownTab] = useState<'channel' | 'employee'>('channel');

  // Single-select tag trend filter ('all' shows all lines; picking a tag isolates only that tag)
  const [selectedTrendTag, setSelectedTrendTag] = useState<string>('all');

  // Inline stage transition expansion on funnel (does NOT scroll to bottom table)
  const [expandedFunnelStage, setExpandedFunnelStage] = useState<string | null>(null);

  // AI Root-cause state
  const [aiStageKey, setAiStageKey] = useState<string>('');
  const [aiInsight, setAiInsight] = useState<ConversionFunnelAiWhyResponse | null>(null);
  const [loadingAi, setLoadingAi] = useState<boolean>(false);
  const [aiError, setAiError] = useState<string | null>(null);

  // Drill-down leads state
  const [selectedStageKey, setSelectedStageKey] = useState<string>('all');
  const [onlyGhosted, setOnlyGhosted] = useState<boolean>(true);
  const [searchInput, setSearchInput] = useState<string>('');
  const [debouncedSearch, setDebouncedSearch] = useState<string>('');
  const [page, setPage] = useState<number>(1);
  const [leads, setLeads] = useState<ConversionFunnelLeadItem[]>([]);
  const [leadsTotal, setLeadsTotal] = useState<number>(0);
  const [leadsTotalPages, setLeadsTotalPages] = useState<number>(1);
  const [loadingLeads, setLoadingLeads] = useState<boolean>(false);
  const [copiedPhone, setCopiedPhone] = useState<string | null>(null);

  const drillRef = useRef<HTMLDivElement | null>(null);
  const bypassNextRef = useRef<boolean>(false);

  useEffect(() => {
    const t = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setPage(1);
    }, 300);
    return () => window.clearTimeout(t);
  }, [searchInput]);

  const loadSummary = useCallback(
    async (signal?: AbortSignal) => {
      setLoadingSummary(true);
      setSummaryError(null);
      const bypass = bypassNextRef.current;
      bypassNextRef.current = false;
      try {
        const res = await fetchConversionFunnelSummary(
          {
            start_date: startDate,
            end_date: endDate,
            channel_scope: channelScope,
            cohort_mode: cohortMode,
            employee: employee || undefined,
            ghost_days: ghostDays,
            bypass_cache: bypass,
          },
          { signal, skipCache: bypass }
        );
        if (signal?.aborted) return;
        setSummary(res);
        if (res.saved_ai_why) {
          setAiInsight((prev) => prev || res.saved_ai_why || null);
        }
        setAiStageKey((prev) => {
          if (prev && ['co_thong_tin', 'da_gui_tt', 'remind', 'quan_tam_sau', 'dong_y_hoc'].includes(prev)) return prev;
          return res.kpis.biggest_dropoff?.from_key || res.kpis.top_ghost_stage?.key || 'da_gui_tt';
        });
      } catch (err: any) {
        if (isAbortError(err) || signal?.aborted) return;
        setSummaryError(err?.response?.data?.detail || 'Không thể tải dữ liệu phễu chuyển đổi.');
      } finally {
        if (!signal?.aborted) setLoadingSummary(false);
      }
    },
    [startDate, endDate, channelScope, cohortMode, employee, ghostDays]
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void loadSummary(ctrl.signal);
    return () => ctrl.abort();
  }, [loadSummary]);

  const loadLeads = useCallback(
    async (signal?: AbortSignal) => {
      setLoadingLeads(true);
      try {
        const res = await fetchConversionFunnelLeads(
          {
            start_date: startDate,
            end_date: endDate,
            channel_scope: channelScope,
            cohort_mode: cohortMode,
            employee: employee || undefined,
            ghost_days: ghostDays,
            stage_key: selectedStageKey,
            only_ghosted: onlyGhosted,
            search: debouncedSearch || undefined,
            page,
            size: 20,
          },
          { signal }
        );
        if (signal?.aborted) return;
        setLeads(res.items || []);
        setLeadsTotal(res.total || 0);
        setLeadsTotalPages(Math.max(1, res.total_pages || 1));
      } catch (err: any) {
        if (isAbortError(err) || signal?.aborted) return;
        showAppToast(err?.response?.data?.detail || 'Không thể tải danh sách khách theo chặng.', 'error');
      } finally {
        if (!signal?.aborted) setLoadingLeads(false);
      }
    },
    [startDate, endDate, channelScope, cohortMode, employee, ghostDays, selectedStageKey, onlyGhosted, debouncedSearch, page]
  );

  useEffect(() => {
    const ctrl = new AbortController();
    void loadLeads(ctrl.signal);
    return () => ctrl.abort();
  }, [loadLeads]);

  const handleRunAiWhy = async (forceRefresh = false) => {
    setLoadingAi(true);
    setAiError(null);
    try {
      const res = await analyzeConversionFunnelWhy({
        start_date: startDate,
        end_date: endDate,
        channel_scope: channelScope,
        cohort_mode: cohortMode,
        employee: employee || undefined,
        ghost_days: ghostDays,
        stage_key: aiStageKey || undefined,
        bypass_cache: forceRefresh,
      });
      setAiInsight(res);
    } catch (err: any) {
      setAiError(err?.response?.data?.detail || 'Không thể phân tích nguyên nhân lúc này.');
    } finally {
      setLoadingAi(false);
    }
  };

  const handleApplyPreset = (preset: '7d' | '30d' | 'month' | '90d') => {
    const now = new Date();
    const today = format(now, 'yyyy-MM-dd');
    setActiveDatePreset(preset);
    if (preset === '7d') {
      setStartDate(format(subDays(now, 6), 'yyyy-MM-dd'));
      setEndDate(today);
    } else if (preset === '30d') {
      setStartDate(format(subDays(now, 29), 'yyyy-MM-dd'));
      setEndDate(today);
    } else if (preset === 'month') {
      setStartDate(format(startOfMonth(now), 'yyyy-MM-dd'));
      setEndDate(today);
    } else {
      setStartDate(format(subDays(now, 89), 'yyyy-MM-dd'));
      setEndDate(today);
    }
    setPage(1);
  };

  const handleSelectStageAndScroll = (stageKey: string, ghostOnly?: boolean) => {
    setSelectedStageKey(stageKey);
    if (typeof ghostOnly === 'boolean') setOnlyGhosted(ghostOnly);
    setPage(1);
    window.requestAnimationFrame(() => {
      drillRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  };

  const handleRefresh = () => {
    bypassNextRef.current = true;
    void loadSummary();
    void loadLeads();
  };

  const handleCopyPhone = async (phone: string) => {
    const ok = await copyToClipboard(phone);
    if (ok) {
      setCopiedPhone(phone);
      window.setTimeout(() => setCopiedPhone((p) => (p === phone ? null : p)), 1500);
    }
  };

  const kpis = summary?.kpis;
  const stages = summary?.stages || [];
  const branch = summary?.branch_transitions;
  const why = summary?.why_insights;
  const freshUpper = why?.fresh_upper_days ?? Math.max(ghostDays + 7, 14);

  const breakdownRows: ConversionFunnelBreakdownRow[] =
    breakdownTab === 'channel' ? summary?.by_channel || [] : summary?.by_employee || [];

  const maxReached = Math.max(1, ...stages.map((s) => s.reached_count));

  const ghostAgingData = useMemo(
    () =>
      (summary?.ghost_aging_by_stage || []).map((item) => ({
        ...item,
        short_label: SHORT_STAGE_LABELS[item.stage_key] || item.stage_label,
      })),
    [summary?.ghost_aging_by_stage]
  );

  const hasMidGhost = useMemo(
    () => ghostAgingData.some((d) => d.mid_ghost > 0),
    [ghostAgingData]
  );
  const hasColdGhost = useMemo(
    () => ghostAgingData.some((d) => d.cold_ghost > 0),
    [ghostAgingData]
  );

  const availableZaloPages = useMemo(() => {
    const merged = zaloPages.length > 0 ? zaloPages : (summary?.zalo_channels || []);
    return Array.from(new Set(merged)).filter(Boolean);
  }, [zaloPages, summary?.zalo_channels]);

  const tagTrendData = useMemo(
    () =>
      (summary?.tag_trend || []).map((pt) => ({
        ...pt,
        label: pt.date.slice(5).split('-').reverse().join('/'),
        fullDate: pt.date.split('-').reverse().join('/'),
      })),
    [summary?.tag_trend]
  );

  const tagTrendTotals = useMemo(() => {
    const totals: Record<string, number> = {};
    for (const s of TAG_TREND_SERIES) totals[s.key] = 0;
    for (const pt of summary?.tag_trend || []) {
      for (const s of TAG_TREND_SERIES) {
        totals[s.key] += pt[s.key] || 0;
      }
    }
    return totals;
  }, [summary?.tag_trend]);

  const benchmarkChartData = useMemo(() => {
    return breakdownRows
      .filter((r) => r.in_funnel >= 3)
      .slice(0, 8)
      .map((r) => ({
        name: r.name.length > 22 ? `${r.name.slice(0, 21)}…` : r.name,
        fullName: r.name,
        cr: r.overall_cr_pct,
        in_funnel: r.in_funnel,
        ghosted: r.ghosted_count,
      }));
  }, [breakdownRows]);

  const avgCr = why?.avg_overall_cr ?? (kpis?.overall_conversion_pct || 0);

  const selectedScopeTokens = useMemo(() => {
    if (!channelScope || channelScope === 'zalo_all') {
      return [];
    }
    return channelScope.split(',').map((s) => s.trim()).filter(Boolean);
  }, [channelScope]);

  const scopePresets = useMemo(
    () => [
      { label: 'Tất cả kênh Zalo', value: ['zalo_all'], active: channelScope === 'zalo_all' },
    ],
    [channelScope]
  );

  return (
    <div className="space-y-5">
      {/* 1. Structured Filter Bar — Zalo Page FIRST -> Nhân viên SECOND */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 space-y-3">
        <div className="flex flex-col lg:flex-row lg:items-end gap-3">
          {/* Primary Filter #1: Zalo Page */}
          <div className="flex flex-col gap-1 flex-1 min-w-[230px]">
            <label htmlFor="cf-scope" className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              1. Kênh Zalo
            </label>
            <MultiPageSelect
              id="cf-scope"
              pagesList={availableZaloPages}
              zaloPages={[]}
              selected={selectedScopeTokens}
              onChange={(next) => {
                setChannelScope(next.length > 0 ? next.join(',') : 'zalo_all');
                setPage(1);
              }}
              defaultLabel="Tất cả kênh Zalo"
              presets={scopePresets}
            />
          </div>

          {/* Primary Filter #2: Nhân viên */}
          <div className="flex flex-col gap-1 sm:w-64 shrink-0">
            <label htmlFor="cf-emp" className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              2. Nhân viên phụ trách
            </label>
            <select
              id="cf-emp"
              value={employee}
              onChange={(e) => {
                setEmployee(e.target.value);
                setPage(1);
              }}
              className="px-2.5 py-1.5 rounded-lg border border-slate-200/90 text-xs font-medium bg-white text-navy hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech cursor-pointer"
            >
              <option value="">Tất cả nhân sự</option>
              {(summary?.employees || []).map((emp) => (
                <option key={emp} value={emp}>
                  {emp}
                </option>
              ))}
            </select>
          </div>

          <button
            type="button"
            onClick={handleRefresh}
            disabled={loadingSummary}
            className="inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-navy bg-slate-50 hover:bg-slate-100 border border-slate-200/90 disabled:opacity-50 cursor-pointer shrink-0 transition-colors"
          >
            <RefreshCw className={`w-3.5 h-3.5 text-eztech ${loadingSummary ? 'animate-spin' : ''}`} />
            <span>Làm mới</span>
          </button>
        </div>

        {/* Secondary Controls Row */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2.5 border-t border-slate-100">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5 bg-slate-50 border border-slate-200/80 rounded-lg px-2.5 py-1">
              <Calendar className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <input
                type="date"
                aria-label="Từ ngày"
                value={startDate}
                max={endDate}
                onChange={(e) => {
                  setStartDate(e.target.value);
                  setActiveDatePreset('custom');
                  setPage(1);
                }}
                className="bg-transparent text-xs font-mono font-medium text-navy focus:outline-none cursor-pointer tabular-nums"
              />
              <span className="text-slate-400 text-xs">→</span>
              <input
                type="date"
                aria-label="Đến ngày"
                value={endDate}
                min={startDate}
                onChange={(e) => {
                  setEndDate(e.target.value);
                  setActiveDatePreset('custom');
                  setPage(1);
                }}
                className="bg-transparent text-xs font-mono font-medium text-navy focus:outline-none cursor-pointer tabular-nums"
              />
            </div>

            <div className="inline-flex items-center gap-0.5 p-0.5 rounded-lg bg-slate-100">
              {(
                [
                  ['7d', '7 ngày'],
                  ['30d', '30 ngày'],
                  ['month', 'Tháng này'],
                  ['90d', '90 ngày'],
                ] as const
              ).map(([k, lbl]) => (
                <button
                  key={k}
                  type="button"
                  onClick={() => handleApplyPreset(k)}
                  className={`px-2 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer ${
                    activeDatePreset === k ? 'bg-white text-navy shadow-sm' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/60">
              <button
                type="button"
                onClick={() => {
                  setCohortMode('active');
                  setPage(1);
                }}
                className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer ${
                  cohortMode === 'active' ? 'bg-white text-navy shadow-sm' : 'text-slate-500 hover:text-navy'
                }`}
              >
                Hoạt động trong kỳ
              </button>
              <button
                type="button"
                onClick={() => {
                  setCohortMode('created');
                  setPage(1);
                }}
                className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer ${
                  cohortMode === 'created' ? 'bg-white text-navy shadow-sm' : 'text-slate-500 hover:text-navy'
                }`}
              >
                Lead mới (Cohort)
              </button>
            </div>

            <div className="inline-flex items-center gap-1.5">
              <span className="text-[11px] font-medium text-slate-500">Ghost:</span>
              <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/60">
                {[3, 7, 14].map((d) => (
                  <button
                    key={d}
                    type="button"
                    onClick={() => {
                      setGhostDays(d);
                      setPage(1);
                    }}
                    className={`px-2 py-1 rounded-md text-[11px] font-semibold tabular-nums transition-colors cursor-pointer ${
                      ghostDays === d ? 'bg-white text-rose-700 shadow-sm' : 'text-slate-500 hover:text-navy'
                    }`}
                  >
                    &ge;{d}d
                  </button>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>

      <ErrorBanner message={summaryError} onRetry={() => void loadSummary()} />

      {/* 2. Unified Executive Metric Strip (Anti-Slop: crisp single container with hairlines) */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-slate-200/80">
        <div className="p-4 flex flex-col gap-1">
          <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500">Khách vào phễu CRM</span>
          <div className="text-2xl font-bold text-navy tabular-nums">
            {loadingSummary ? '—' : (kpis?.total_in_funnel || 0).toLocaleString()}
          </div>
          <button
            type="button"
            onClick={() => handleSelectStageAndScroll('untagged', false)}
            className="text-left text-[11px] text-slate-500 hover:text-eztech transition-colors cursor-pointer tabular-nums mt-0.5"
          >
            Chưa gắn tag: <span className="font-semibold text-navy">{(kpis?.total_untagged || 0).toLocaleString()}</span>
            {why && why.untagged_pct > 0 ? ` (${why.untagged_pct}%)` : ''}
          </button>
        </div>

        <div className="p-4 flex flex-col gap-1">
          <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500">Tỷ lệ chốt toàn phễu</span>
          <div className="text-2xl font-bold text-navy tabular-nums">
            {loadingSummary ? '—' : `${kpis?.overall_conversion_pct || 0}%`}
          </div>
          <div className="text-[11px] text-slate-500 tabular-nums mt-0.5">
            Học viên chốt: <span className="font-semibold text-emerald-700">{(kpis?.won_count || 0).toLocaleString()}</span> khách
          </div>
        </div>

        <div className="p-4 flex flex-col gap-1">
          <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500">Điểm rơi lớn nhất</span>
          {loadingSummary ? (
            <div className="text-2xl font-bold text-slate-300">—</div>
          ) : kpis?.biggest_dropoff ? (
            <>
              <div className="text-2xl font-bold text-rose-600 tabular-nums">
                -{kpis.biggest_dropoff.drop_off_pct}%
              </div>
              <div className="text-[11px] text-slate-600 truncate mt-0.5" title={`${kpis.biggest_dropoff.from_label} → ${kpis.biggest_dropoff.to_label}`}>
                {kpis.biggest_dropoff.from_label} → {kpis.biggest_dropoff.to_label} ({kpis.biggest_dropoff.drop_off_count.toLocaleString()})
              </div>
            </>
          ) : (
            <>
              <div className="text-lg font-semibold text-slate-400">Chưa đủ mẫu</div>
              <div className="text-[11px] text-slate-400">Cần tối thiểu 5 khách</div>
            </>
          )}
        </div>

        <button
          type="button"
          onClick={() => handleSelectStageAndScroll(kpis?.top_ghost_stage?.key || 'all', true)}
          className="text-left p-4 flex flex-col gap-1 hover:bg-slate-50/80 transition-colors cursor-pointer"
        >
          <span className="text-[11px] font-medium uppercase tracking-wider text-slate-500">
            Đang bị Ghost (&ge;{ghostDays}d)
          </span>
          <div className="text-2xl font-bold text-amber-700 tabular-nums">
            {loadingSummary ? '—' : (kpis?.total_ghosted || 0).toLocaleString()}
          </div>
          <div className="text-[11px] text-slate-600 truncate mt-0.5 tabular-nums">
            {why?.salvageable_ghost_count
              ? `${why.salvageable_ghost_count} khách còn cứu ngay (${ghostDays}–${freshUpper}d)`
              : kpis?.top_ghost_stage
              ? `Nhiều nhất: ${kpis.top_ghost_stage.label}`
              : 'Không có khách quá hạn'}
          </div>
        </button>
      </div>

      {/* 3. Visual Row 1: Branching 6-Stage Funnel (7 cols) + Recharts Ghost Aging Stacked BarChart (5 cols) */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        <div className="xl:col-span-7 bg-white rounded-xl border border-slate-200/80 shadow-card p-5 space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-navy">Phễu chuyển đổi</h3>
          </div>

          <div className="space-y-1.5">
            {stages.map((st, idx) => {
              const widthPct = maxReached > 0 ? Math.max(st.reached_count > 0 ? 5 : 0, Math.round((st.reached_count / maxReached) * 100)) : 0;
              const isBranch = Boolean(st.is_branch);
              const isBiggestDrop = !isBranch && kpis?.biggest_dropoff?.to_key === st.key;
              return (
                <div key={st.key} className="space-y-1">
                  {idx === 1 && (
                    <div className="flex flex-wrap items-center gap-2 pl-2 sm:pl-40 text-[11px] tabular-nums">
                      <ArrowRight className="w-3 h-3 text-slate-400" />
                      <span className="text-slate-600">
                        <b className="text-navy">{st.step_conversion_pct}%</b>
                      </span>
                      <span className="text-slate-300">|</span>
                      <span className={isBiggestDrop ? 'font-semibold text-rose-600' : 'text-slate-500'}>
                        Rớt {st.drop_off_pct}% ({st.drop_off_count.toLocaleString()})
                      </span>
                    </div>
                  )}

                  {st.key === 'remind' && (
                    <div className="flex flex-wrap items-center gap-2 pl-6 sm:pl-44 text-[11px] tabular-nums text-amber-700">
                      <ArrowRight className="w-3 h-3" />
                      <span>
                        Nhánh từ Đã gửi TT: <b>{st.step_conversion_pct}%</b> ({st.reached_count.toLocaleString()} khách)
                      </span>
                    </div>
                  )}

                  {st.key === 'quan_tam_sau' && branch && (
                    <div className="flex flex-wrap items-center gap-2 pl-2 sm:pl-40 text-[11px] tabular-nums">
                      <ArrowRight className="w-3 h-3 text-slate-400" />
                      <span className="text-slate-700">
                        Trực tiếp: <b className="text-navy">{branch.dgtt_to_qts_direct_pct}%</b> ({branch.to_qts_direct_count.toLocaleString()})
                      </span>
                      <span className="text-slate-300">·</span>
                      <span className="text-amber-700">
                        Từ Remind: <b>{branch.remind_to_qts_pct}%</b> ({branch.remind_to_qts_count.toLocaleString()})
                      </span>
                      <span className="text-slate-300">·</span>
                      <span className={isBiggestDrop ? 'font-semibold text-rose-600' : 'text-slate-500'}>
                        Tổng {branch.dgtt_to_qts_total_pct}%
                      </span>
                    </div>
                  )}

                  {(st.key === 'dong_y_hoc' || st.key === 'da_la_hoc_vien') && (
                    <div className="flex flex-wrap items-center gap-2 pl-2 sm:pl-40 text-[11px] tabular-nums">
                      <ArrowRight className="w-3 h-3 text-slate-400" />
                      <span className="text-slate-600">
                        <b className="text-navy">{st.step_conversion_pct}%</b>
                      </span>
                      <span className="text-slate-300">|</span>
                      <span className={isBiggestDrop ? 'font-semibold text-rose-600' : 'text-slate-500'}>
                        Rớt {st.drop_off_pct}% ({st.drop_off_count.toLocaleString()})
                      </span>
                    </div>
                  )}

                  <button
                    type="button"
                    aria-expanded={expandedFunnelStage === st.key}
                    onClick={() => {
                      if (st.key === 'da_la_hoc_vien') return;
                      setExpandedFunnelStage((prev) => (prev === st.key ? null : st.key));
                    }}
                    className={`w-full text-left flex flex-col sm:flex-row sm:items-center gap-2.5 py-2.5 rounded-lg border transition-colors ${
                      st.key === 'da_la_hoc_vien' ? 'cursor-default' : 'cursor-pointer'
                    } ${
                      isBranch ? 'pl-6 pr-3 border-dashed border-amber-300/80 bg-amber-50/30 hover:bg-amber-50/60' : 'px-3'
                    } ${
                      expandedFunnelStage === st.key
                        ? 'border-eztech bg-eztech-light/50'
                        : isBranch
                        ? ''
                        : 'border-slate-200/70 hover:border-slate-300 hover:bg-slate-50/70'
                    }`}
                  >
                    <div className="sm:w-40 shrink-0 flex items-center gap-2 min-w-0">
                      <span className={`text-[11px] font-mono font-bold w-4 tabular-nums ${isBranch ? 'text-amber-600' : 'text-slate-400'}`}>
                        {isBranch ? '↳' : `0${idx > 2 ? idx : idx + 1}`}
                      </span>
                      <span className="text-xs font-semibold text-navy truncate">{st.label}</span>
                    </div>

                    <div className="flex-1 min-w-0">
                      <div className="h-6 w-full bg-slate-100 rounded overflow-hidden flex items-center">
                        <div
                          className="h-full rounded transition-all duration-300"
                          style={{
                            width: `${widthPct}%`,
                            backgroundColor: STAGE_BAR_HEX[idx] || '#1E5BD6',
                          }}
                        />
                        <span className="ml-2 text-[11px] font-semibold text-navy whitespace-nowrap tabular-nums">
                          {st.reached_count.toLocaleString()} ({st.pct_of_top}%)
                        </span>
                      </div>
                    </div>

                    <div className="sm:w-36 sm:text-right shrink-0 text-[11px] tabular-nums">
                      {st.key !== 'da_la_hoc_vien' ? (
                        <span className={st.ghosted_count > 0 ? 'font-semibold text-rose-600' : 'text-slate-400'}>
                          Ghost {st.ghosted_count.toLocaleString()} / {st.stuck_current_count.toLocaleString()}
                        </span>
                      ) : (
                        <span className="font-semibold text-emerald-700">Hoàn tất</span>
                      )}
                    </div>
                  </button>

                  {expandedFunnelStage === st.key && summary?.stage_transitions?.[st.key] && (() => {
                    const tr = summary.stage_transitions[st.key];
                    return (
                      <div className="ml-2 sm:ml-6 p-3 rounded-lg bg-slate-50/90 border border-slate-200/80 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <span className="font-semibold text-navy tabular-nums">
                            Từ <span className="text-eztech">{st.label}</span> ({tr.base_count.toLocaleString()} khách)
                          </span>
                          <button
                            type="button"
                            onClick={() => handleSelectStageAndScroll(st.key, true)}
                            className="text-[11px] font-semibold text-eztech hover:underline cursor-pointer"
                          >
                            Xem danh sách dưới →
                          </button>
                        </div>

                        <div className="space-y-1.5">
                          <div className="text-[10.5px] font-semibold text-slate-500">
                            Nhảy thẳng sang tag tiếp theo (tổng 100%)
                          </div>
                          <div className="flex flex-wrap items-center gap-1.5 tabular-nums">
                            {tr.targets.map((tgt) => (
                              <span
                                key={`direct-${tgt.to_key}`}
                                className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-slate-200 text-[11px] text-slate-700"
                              >
                                <ArrowRight className="w-3 h-3 text-slate-400" />
                                <span className="font-medium">{tgt.to_label}:</span>
                                <b className="text-navy">{tgt.rate_pct}%</b>
                                <span className="text-slate-400">({tgt.count.toLocaleString()})</span>
                              </span>
                            ))}
                            <span className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-rose-50 border border-rose-200/80 text-[11px] text-rose-700">
                              Dừng tại đây: <b>{tr.stuck_pct}%</b> ({tr.stuck_count.toLocaleString()} · {tr.ghosted_count.toLocaleString()} ghost)
                            </span>
                          </div>
                        </div>

                        {tr.cumulative_targets && tr.cumulative_targets.length > 0 && (
                          <div className="space-y-1.5 pt-2 border-t border-slate-200/70">
                            <div className="text-[10.5px] font-semibold text-slate-500">
                              Tỷ lệ theo chặng (lũy kế đạt được)
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5 tabular-nums">
                              {tr.cumulative_targets.map((tgt) => (
                                <span
                                  key={`cum-${tgt.to_key}`}
                                  className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-eztech-light/50 border border-eztech-border/70 text-[11px] text-slate-700"
                                >
                                  <ArrowRight className="w-3 h-3 text-eztech/70" />
                                  <span className="font-medium">{tgt.to_label}:</span>
                                  <b className="text-eztech">{tgt.rate_pct}%</b>
                                  <span className="text-slate-500">({tgt.count.toLocaleString()})</span>
                                </span>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    );
                  })()}
                </div>
              );
            })}
          </div>
        </div>

        {/* Right: Recharts Stacked BarChart — Ghost Aging by Stage */}
        <div className="xl:col-span-5 bg-white rounded-xl border border-slate-200/80 shadow-card p-5 flex flex-col gap-3">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-navy">Phân bổ tuổi Ghost theo chặng</h3>
            <span className="text-xs font-mono font-bold text-amber-700 tabular-nums">
              {ghostAgingData.reduce((s, d) => s + (d.total_ghost || 0), 0).toLocaleString()} ghost
            </span>
          </div>

          {ghostAgingData.every((d) => (d.total_ghost || 0) === 0) ? (
            <div className="flex-1 min-h-[280px] flex items-center justify-center text-xs text-slate-400">
              {loadingSummary ? 'Đang tải...' : 'Không có khách bị ghost trong kỳ lọc.'}
            </div>
          ) : (
            <>
              <div className="flex-1 min-h-[280px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={ghostAgingData}
                    margin={{ top: 12, right: 12, left: -12, bottom: 4 }}
                    maxBarSize={48}
                    onClick={(state: any) => {
                      const stageKey = state?.activePayload?.[0]?.payload?.stage_key;
                      if (stageKey) handleSelectStageAndScroll(stageKey, true);
                    }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                    <XAxis dataKey="short_label" tick={{ fontSize: 11, fill: '#475569' }} axisLine={false} tickLine={false} />
                    <YAxis tick={{ fontSize: 11, fill: '#64748B' }} axisLine={false} tickLine={false} allowDecimals={false} />
                    <Tooltip
                      cursor={{ fill: '#F8FAFC' }}
                      content={({ active, payload }) => {
                        if (!active || !payload || payload.length === 0) return null;
                        const row = payload[0]?.payload;
                        if (!row) return null;
                        return (
                          <div className="bg-white border border-slate-200 rounded-lg shadow-lg p-2.5 text-xs space-y-1 tabular-nums">
                            <div className="font-semibold text-navy flex items-center justify-between gap-4 pb-1 border-b border-slate-100">
                              <span>{row.stage_label}</span>
                              <span className="font-mono">{(row.total_ghost || 0).toLocaleString()}</span>
                            </div>
                            <div className="flex items-center justify-between gap-4 text-slate-600">
                              <span className="inline-flex items-center gap-1.5">
                                <span className="w-2 h-2 rounded-full bg-amber-500" />
                                {ghostDays}–{freshUpper}d (Cứu ngay)
                              </span>
                              <b className="text-navy">{(row.fresh_ghost || 0).toLocaleString()}</b>
                            </div>
                            {hasMidGhost && (
                              <div className="flex items-center justify-between gap-4 text-slate-600">
                                <span className="inline-flex items-center gap-1.5">
                                  <span className="w-2 h-2 rounded-full bg-orange-600" />
                                  {freshUpper + 1}–30d (Nguy cơ)
                                </span>
                                <b className="text-navy">{(row.mid_ghost || 0).toLocaleString()}</b>
                              </div>
                            )}
                            {hasColdGhost && (
                              <div className="flex items-center justify-between gap-4 text-slate-600">
                                <span className="inline-flex items-center gap-1.5">
                                  <span className="w-2 h-2 rounded-full bg-rose-600" />
                                  &gt;30d (Nguội sâu)
                                </span>
                                <b className="text-navy">{(row.cold_ghost || 0).toLocaleString()}</b>
                              </div>
                            )}
                          </div>
                        );
                      }}
                    />
                    <Legend wrapperStyle={{ fontSize: 11, paddingTop: 6 }} />
                    <Bar
                      dataKey="fresh_ghost"
                      name={`${ghostDays}–${freshUpper}d (Cứu ngay)`}
                      stackId="a"
                      fill="#F59E0B"
                      stroke="#FFFFFF"
                      strokeWidth={1}
                      radius={!hasMidGhost && !hasColdGhost ? [4, 4, 0, 0] : [0, 0, 0, 0]}
                      className="cursor-pointer"
                    />
                    {hasMidGhost && (
                      <Bar
                        dataKey="mid_ghost"
                        name={`${freshUpper + 1}–30d (Nguy cơ)`}
                        stackId="a"
                        fill="#EA580C"
                        stroke="#FFFFFF"
                        strokeWidth={1}
                        radius={!hasColdGhost ? [4, 4, 0, 0] : [0, 0, 0, 0]}
                        className="cursor-pointer"
                      />
                    )}
                    {hasColdGhost && (
                      <Bar
                        dataKey="cold_ghost"
                        name=">30d (Nguội sâu)"
                        stackId="a"
                        fill="#E11D48"
                        stroke="#FFFFFF"
                        strokeWidth={1}
                        radius={[4, 4, 0, 0]}
                        className="cursor-pointer"
                      />
                    )}
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <div className="grid grid-cols-5 gap-1 pt-2 border-t border-slate-100 text-center tabular-nums">
                {ghostAgingData.map((d) => (
                  <button
                    key={d.stage_key}
                    type="button"
                    onClick={() => handleSelectStageAndScroll(d.stage_key, true)}
                    className="rounded-md py-1 hover:bg-slate-50 transition-colors cursor-pointer"
                  >
                    <div className="text-[10px] text-slate-500 truncate">{d.short_label}</div>
                    <div className="text-[11px] font-mono font-bold text-navy">{(d.total_ghost || 0).toLocaleString()}</div>
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      </div>

      {/* 3b. Daily Tag Trend LineChart (exact first-tagged date per customer) */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-navy">Xu hướng gắn tag theo ngày</h3>
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setSelectedTrendTag('all')}
              className={`inline-flex items-center px-2.5 py-1 rounded-md border text-[11px] font-semibold transition-colors cursor-pointer ${
                selectedTrendTag === 'all'
                  ? 'bg-navy border-navy text-white'
                  : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
              }`}
            >
              Tất cả
            </button>
            {TAG_TREND_SERIES.map((s) => {
              const active = selectedTrendTag === s.key;
              return (
                <button
                  key={s.key}
                  type="button"
                  onClick={() => setSelectedTrendTag((prev) => (prev === s.key ? 'all' : s.key))}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border text-[11px] font-medium transition-colors cursor-pointer tabular-nums ${
                    active
                      ? 'bg-eztech-light border-eztech text-navy font-semibold'
                      : selectedTrendTag === 'all'
                      ? 'bg-white border-slate-300 text-navy hover:bg-slate-50'
                      : 'bg-slate-50 border-slate-200 text-slate-400 hover:text-navy'
                  }`}
                >
                  <span
                    className="w-2.5 h-2.5 rounded-full shrink-0"
                    style={{ backgroundColor: s.color }}
                  />
                  <span>{s.label}</span>
                  <span className="font-mono font-semibold text-slate-500">
                    {(tagTrendTotals[s.key] || 0).toLocaleString()}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {tagTrendData.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-400">
            {loadingSummary ? 'Đang tải...' : 'Không có dữ liệu gắn tag trong kỳ lọc.'}
          </div>
        ) : (
          <div className="h-[260px]">
            <ResponsiveContainer width="100%" height={260}>
              <LineChart data={tagTrendData} margin={{ top: 8, right: 16, left: -12, bottom: 4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                <XAxis
                  dataKey="label"
                  tick={{ fontSize: 11, fill: '#64748B' }}
                  axisLine={false}
                  tickLine={false}
                  minTickGap={16}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: '#64748B' }}
                  axisLine={false}
                  tickLine={false}
                  allowDecimals={false}
                />
                <Tooltip
                  labelFormatter={(_lbl: any, payload: any) => payload?.[0]?.payload?.fullDate || ''}
                  contentStyle={{ borderRadius: 10, border: '1px solid #E2E8F0', fontSize: 12 }}
                />
                {TAG_TREND_SERIES.map((s) =>
                  selectedTrendTag === 'all' || selectedTrendTag === s.key ? (
                    <Line
                      key={s.key}
                      type="monotone"
                      dataKey={s.key}
                      name={s.label}
                      stroke={s.color}
                      strokeWidth={2}
                      strokeDasharray={s.dashed ? '4 3' : undefined}
                      dot={false}
                      activeDot={{ r: 4 }}
                    />
                  ) : null
                )}
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      {/* 4. Root-Cause Insights ("Tại sao?"): Left Quantitative + Benchmark BarChart, Right AI Analyzer */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        {/* Left: Quantitative Signals + Recharts Benchmark Chart */}
        <div className="xl:col-span-6 space-y-5">
          <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-5 space-y-3">
            <h3 className="text-sm font-semibold text-navy">Chẩn đoán nguyên nhân</h3>

            {loadingSummary ? (
              <p className="text-xs text-slate-400 py-4">Đang phân tích...</p>
            ) : !why || why.diagnostics.length === 0 ? (
              <p className="text-xs text-slate-500 py-4">Chưa phát hiện bất thường rõ rệt trong kỳ lọc này.</p>
            ) : (
              <div className="divide-y divide-slate-100">
                {why.diagnostics.map((d) => (
                  <div key={d.id} className="py-2.5 first:pt-0 last:pb-0 flex items-start justify-between gap-3">
                    <div className="flex items-start gap-2.5 min-w-0">
                      <span className={`w-2 h-2 rounded-full mt-1.5 shrink-0 ${SEVERITY_DOT[d.severity] || 'bg-eztech'}`} />
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-navy">{d.title}</div>
                        <div className="text-[11px] text-slate-500 leading-relaxed mt-0.5">{d.detail}</div>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleSelectStageAndScroll(d.filter_stage_key, d.filter_only_ghosted)}
                      className="shrink-0 px-2.5 py-1 rounded-md text-[11px] font-semibold text-eztech bg-eztech-light hover:bg-eztech hover:text-white transition-colors cursor-pointer"
                    >
                      {d.action_label}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-navy">
                So sánh tỷ lệ chốt ({breakdownTab === 'channel' ? 'Theo Zalo' : 'Theo Nhân viên'})
              </h3>
              <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/70">
                <button
                  type="button"
                  onClick={() => setBreakdownTab('channel')}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer ${
                    breakdownTab === 'channel' ? 'bg-white text-navy shadow-sm' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  Theo Zalo
                </button>
                <button
                  type="button"
                  onClick={() => setBreakdownTab('employee')}
                  className={`px-2.5 py-1 rounded-md text-[11px] font-semibold transition-colors cursor-pointer ${
                    breakdownTab === 'employee' ? 'bg-white text-navy shadow-sm' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  Nhân viên
                </button>
              </div>
            </div>

            {benchmarkChartData.length === 0 ? (
              <p className="text-xs text-slate-400 py-8 text-center">Chưa đủ dữ liệu (&ge;3 khách/nhóm) để vẽ biểu đồ.</p>
            ) : (
              <div className="h-[240px]">
                <ResponsiveContainer width="100%" height={240}>
                  <BarChart
                    data={benchmarkChartData}
                    layout="vertical"
                    margin={{ top: 4, right: 24, left: 8, bottom: 4 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" horizontal={false} />
                    <XAxis
                      type="number"
                      tick={{ fontSize: 11, fill: '#64748B' }}
                      tickFormatter={(v) => `${v}%`}
                      axisLine={false}
                      tickLine={false}
                    />
                    <YAxis
                      type="category"
                      dataKey="name"
                      width={130}
                      tick={{ fontSize: 11, fill: '#334155' }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <Tooltip
                      formatter={(val: any, _name: any, props: any) => [
                        `${val}% (${props?.payload?.in_funnel || 0} khách, ${props?.payload?.ghosted || 0} ghost)`,
                        'Tỷ lệ chốt',
                      ]}
                      labelFormatter={(_label: any, payload: any) => payload?.[0]?.payload?.fullName || ''}
                      contentStyle={{ borderRadius: 10, border: '1px solid #E2E8F0', fontSize: 12 }}
                    />
                    <ReferenceLine
                      x={avgCr}
                      stroke="#0A1F44"
                      strokeDasharray="4 4"
                      strokeWidth={1.5}
                      label={{ value: `TB ${avgCr}%`, position: 'top', fill: '#0A1F44', fontSize: 10 }}
                    />
                    <Bar dataKey="cr" radius={[0, 4, 4, 0]} barSize={16}>
                      {benchmarkChartData.map((entry) => (
                        <Cell
                          key={entry.fullName}
                          fill={entry.cr >= avgCr ? '#1E5BD6' : '#E11D48'}
                        />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>
        </div>

        {/* Right: On-demand AI Root-Cause Analyzer */}
        <div className="xl:col-span-6 bg-white rounded-xl border border-slate-200/80 shadow-card p-5 flex flex-col gap-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-semibold text-navy flex items-center gap-1.5">
              <Sparkles className="w-4 h-4 text-eztech" />
              <span>AI Giải mã nguyên nhân</span>
            </h3>
            <div className="flex items-center gap-2">
              <select
                aria-label="Chọn chặng phân tích AI"
                value={aiStageKey}
                onChange={(e) => setAiStageKey(e.target.value)}
                className="px-2.5 py-1.5 rounded-lg border border-slate-200 text-xs font-medium bg-white text-navy focus:outline-none focus:border-eztech cursor-pointer"
              >
                <option value="co_thong_tin">Có thông tin</option>
                <option value="da_gui_tt">Đã gửi TT</option>
                <option value="remind">Remind</option>
                <option value="quan_tam_sau">Quan tâm sâu</option>
                <option value="dong_y_hoc">Đồng ý học</option>
              </select>
              <button
                type="button"
                disabled={loadingAi}
                onClick={() => void handleRunAiWhy(Boolean(aiInsight))}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-navy hover:bg-eztech text-white disabled:opacity-50 transition-colors cursor-pointer shrink-0"
              >
                {loadingAi ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                <span>{aiInsight ? 'Phân tích lại' : 'Phân tích với AI'}</span>
              </button>
            </div>
          </div>

          {aiError && (
            <div className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-700 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" />
              <span>{aiError}</span>
            </div>
          )}

          {!aiInsight && !loadingAi && !aiError && (
            <div className="flex-1 rounded-lg border border-dashed border-slate-200 bg-slate-50/50 p-6 flex flex-col items-center justify-center text-center gap-2 min-h-[260px]">
              <MessageSquare className="w-6 h-6 text-slate-300" />
              <div className="text-xs font-semibold text-slate-600">Chưa chạy phân tích cho bộ lọc này</div>
              <p className="text-[11px] text-slate-400 max-w-sm">
                Chọn chặng đang nghẽn và bấm <b>Phân tích với AI</b> để xem ai nhắn tin cuối cùng, Top lý do khách dừng lại kèm trích dẫn thật và cách khắc phục.
              </p>
            </div>
          )}

          {loadingAi && (
            <div className="flex-1 rounded-lg border border-slate-100 bg-slate-50/40 p-8 flex flex-col items-center justify-center gap-2 min-h-[260px]">
              <Loader2 className="w-5 h-5 animate-spin text-eztech" />
              <p className="text-xs text-slate-500">Đang đọc mẫu hội thoại &amp; tổng hợp nguyên nhân...</p>
            </div>
          )}

          {aiInsight && !loadingAi && (
            <div className="space-y-4">
              {/* Deterministic Last-Sender Split */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between text-[11px] tabular-nums">
                  <span className="font-semibold text-rose-700">
                    Khách nhắn cuối (Sale chưa rep): {aiInsight.last_sender_stats.customer_last_count} ca ({aiInsight.last_sender_stats.customer_last_pct}%)
                  </span>
                  <span className="font-semibold text-slate-600">
                    Sale nhắn cuối: {aiInsight.last_sender_stats.sale_last_count} ca ({aiInsight.last_sender_stats.sale_last_pct}%)
                  </span>
                </div>
                <div className="h-2.5 w-full rounded-full bg-slate-100 overflow-hidden flex">
                  <div
                    className="h-full bg-rose-500 transition-all"
                    style={{ width: `${aiInsight.last_sender_stats.customer_last_pct}%` }}
                  />
                  <div
                    className="h-full bg-eztech transition-all"
                    style={{ width: `${aiInsight.last_sender_stats.sale_last_pct}%` }}
                  />
                </div>
                <div className="text-[10.5px] text-slate-400">
                  Chặng: <b>{aiInsight.stage_label}</b> · Mẫu: {aiInsight.sample_size} hội thoại · {aiInsight.analyzed_at}
                  {aiInsight.filter_summary ? ` · ${aiInsight.filter_summary.start_date} → ${aiInsight.filter_summary.end_date}` : ''}
                </div>
              </div>

              <div className="p-3 rounded-lg bg-slate-50 border border-slate-200/80 text-xs text-navy leading-relaxed">
                {aiInsight.summary}
              </div>

              {aiInsight.root_causes.length > 0 && (
                <div className="space-y-2">
                  {aiInsight.root_causes.map((rc, i) => (
                    <div key={`${rc.reason}-${i}`} className="p-3 rounded-lg border border-slate-200/80 space-y-1.5">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-navy">{rc.reason}</span>
                        <span className="text-[11px] font-mono font-bold text-eztech tabular-nums shrink-0">
                          ~{rc.share_pct}%
                        </span>
                      </div>
                      {rc.quote && (
                        <blockquote className="text-[11px] text-slate-600 italic border-l-2 border-slate-300 pl-2.5">
                          “{rc.quote}”
                        </blockquote>
                      )}
                      {rc.action && (
                        <div className="text-[11px] text-slate-700">
                          <span className="font-semibold text-navy">Đề xuất:</span> {rc.action}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {aiInsight.quick_wins.length > 0 && (
                <div className="pt-2 border-t border-slate-100">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-500 mb-1.5">
                    Việc nên làm ngay hôm nay
                  </div>
                  <ul className="space-y-1 text-xs text-slate-700 list-disc pl-4">
                    {aiInsight.quick_wins.map((w, i) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 5. Breakdown Matrix — Default: Theo Zalo FIRST -> Theo Nhân viên SECOND */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-navy">Ma trận chuyển đổi</h3>
          <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/70">
            <button
              type="button"
              onClick={() => setBreakdownTab('channel')}
              className={`px-3 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                breakdownTab === 'channel' ? 'bg-navy text-white shadow-sm' : 'text-slate-600 hover:text-navy'
              }`}
            >
              Theo Zalo
            </button>
            <button
              type="button"
              onClick={() => setBreakdownTab('employee')}
              className={`px-3 py-1 rounded-md text-xs font-semibold transition-colors cursor-pointer ${
                breakdownTab === 'employee' ? 'bg-navy text-white shadow-sm' : 'text-slate-600 hover:text-navy'
              }`}
            >
              Theo Nhân viên
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-slate-50/80 text-slate-500 text-[11px] uppercase tracking-wider border-b border-slate-200/70">
                <th className="py-2.5 px-4 font-semibold">
                  {breakdownTab === 'channel' ? 'Kênh Zalo' : 'Nhân viên'}
                </th>
                <th className="py-2.5 px-3 text-right font-semibold">Vào phễu</th>
                <th className="py-2.5 px-3 text-center font-semibold">Có TT → Gửi TT</th>
                <th className="py-2.5 px-3 text-center font-semibold">Gửi TT → Remind</th>
                <th className="py-2.5 px-3 text-center font-semibold">Gửi TT → QTS</th>
                <th className="py-2.5 px-3 text-center font-semibold">Remind → QTS</th>
                <th className="py-2.5 px-3 text-center font-semibold">QTS → Đồng ý</th>
                <th className="py-2.5 px-3 text-center font-semibold">Đồng ý → HV</th>
                <th className="py-2.5 px-3 text-center font-semibold">Chốt tổng</th>
                <th className="py-2.5 px-3 text-right font-semibold">Ghost (&ge;{ghostDays}d)</th>
                <th className="py-2.5 px-4 font-semibold">Chặng vướng nhất</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {breakdownRows.length === 0 ? (
                <tr>
                  <td colSpan={11} className="py-8 text-center text-slate-400">
                    {loadingSummary ? 'Đang tải...' : 'Không có dữ liệu trong kỳ lọc.'}
                  </td>
                </tr>
              ) : (
                breakdownRows.map((row) => (
                  <tr key={row.name} className="hover:bg-slate-50/70 transition-colors">
                    <td className="py-2.5 px-4 whitespace-nowrap">
                      <button
                        type="button"
                        onClick={() => {
                          if (breakdownTab === 'channel') {
                            setChannelScope(row.name);
                          } else {
                            setEmployee(row.name);
                          }
                          setPage(1);
                        }}
                        className="font-semibold text-navy hover:text-eztech hover:underline cursor-pointer"
                      >
                        {row.name}
                      </button>
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono font-semibold text-navy tabular-nums">
                      {row.in_funnel.toLocaleString()}
                    </td>
                    {(['ctt_to_dgtt', 'dgtt_to_remind', 'dgtt_to_qts', 'remind_to_qts', 'qts_to_dyh', 'dyh_to_hv'] as const).map((k) => {
                      const val = row.step_rates[k];
                      return (
                        <td key={k} className="py-2.5 px-3 text-center tabular-nums">
                          {val === null || val === undefined ? (
                            <span className="text-slate-300">—</span>
                          ) : (
                            <span className={`inline-block px-2 py-0.5 rounded border text-[11px] font-semibold ${getRateTextClass(val)}`}>
                              {val}%
                            </span>
                          )}
                        </td>
                      );
                    })}
                    <td className="py-2.5 px-3 text-center tabular-nums">
                      <span className="font-mono font-bold text-navy">{row.overall_cr_pct}%</span>
                    </td>
                    <td className="py-2.5 px-3 text-right tabular-nums">
                      <span className={row.ghosted_count > 0 ? 'font-bold text-rose-600' : 'text-slate-400'}>
                        {row.ghosted_count.toLocaleString()}
                      </span>
                    </td>
                    <td className="py-2.5 px-4 whitespace-nowrap">
                      {row.weakest_transition ? (
                        <span className="text-[11px] font-medium text-rose-700 tabular-nums">
                          {row.weakest_transition.label} ({row.weakest_transition.rate}%)
                        </span>
                      ) : (
                        <span className="text-slate-400">—</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      {/* 6. Drill-down Stuck / Ghosted Customers */}
      <div ref={drillRef} className="bg-white rounded-xl border border-slate-200/80 shadow-card overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-sm font-semibold text-navy">
              Danh sách khách đang vướng / bị Ghost ({leadsTotal.toLocaleString()})
            </h3>

            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-xs font-medium text-navy cursor-pointer">
                <input
                  type="checkbox"
                  checked={onlyGhosted}
                  onChange={(e) => {
                    setOnlyGhosted(e.target.checked);
                    setPage(1);
                  }}
                  className="rounded border-slate-300 text-rose-600 focus:ring-rose-500"
                />
                <span>Chỉ khách Ghost (&ge;{ghostDays}d)</span>
              </label>

              <div className="relative">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-2 pointer-events-none" />
                <input
                  type="text"
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                  placeholder="Tìm tên / SĐT..."
                  className="pl-8 pr-3 py-1.5 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech/20 text-navy w-48"
                />
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            {[
              { key: 'all', label: 'Tất cả chặng' },
              { key: 'co_thong_tin', label: 'Có thông tin' },
              { key: 'da_gui_tt', label: 'Đã gửi TT' },
              { key: 'remind', label: 'Remind' },
              { key: 'quan_tam_sau', label: 'Quan tâm sâu' },
              { key: 'dong_y_hoc', label: 'Đồng ý học' },
              { key: 'da_la_hoc_vien', label: 'Đã là học viên' },
              { key: 'untagged', label: 'Chưa gắn tag CRM' },
            ].map((pill) => (
              <button
                key={pill.key}
                type="button"
                onClick={() => {
                  setSelectedStageKey(pill.key);
                  if (pill.key === 'da_la_hoc_vien' || pill.key === 'untagged') {
                    setOnlyGhosted(false);
                  }
                  setPage(1);
                }}
                className={`px-2.5 py-1 rounded-md text-[11px] font-semibold border transition-colors cursor-pointer ${
                  selectedStageKey === pill.key
                    ? 'bg-navy text-white border-navy'
                    : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-50'
                }`}
              >
                {pill.label}
              </button>
            ))}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-slate-50/80 text-slate-500 text-[11px] uppercase tracking-wider border-b border-slate-200/70">
                <th className="py-2.5 px-4 font-semibold">Khách hàng</th>
                <th className="py-2.5 px-3 font-semibold">Kênh chính</th>
                <th className="py-2.5 px-3 font-semibold">Nhân viên</th>
                <th className="py-2.5 px-3 font-semibold">Chặng hiện tại</th>
                <th className="py-2.5 px-3 font-semibold">Tag đầy đủ</th>
                <th className="py-2.5 px-3 font-semibold">Tương tác cuối</th>
                <th className="py-2.5 px-4 text-right font-semibold">Thao tác</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loadingLeads ? (
                <tr>
                  <td colSpan={7} className="py-10 text-center text-slate-400">
                    Đang tải danh sách khách hàng...
                  </td>
                </tr>
              ) : leads.length === 0 ? (
                <tr>
                  <td colSpan={7} className="py-10 text-center text-slate-400">
                    Không có khách hàng phù hợp với bộ lọc hiện tại.
                  </td>
                </tr>
              ) : (
                leads.map((item) => {
                  const safeUrl = toSafeHttpUrl(item.pancake_url);
                  const isCopied = copiedPhone === item.phone_number;
                  return (
                    <tr key={`${item.conversation_id}-${item.lead_id}`} className="hover:bg-slate-50/70">
                      <td className="py-2.5 px-4">
                        <div className="font-semibold text-navy">{item.name}</div>
                        <div className="flex items-center gap-1.5 text-[11px] font-mono text-eztech">
                          <span>{item.phone_number || 'Chưa có SĐT'}</span>
                          {item.phone_number && (
                            <button
                              type="button"
                              onClick={() => void handleCopyPhone(item.phone_number)}
                              className="text-slate-400 hover:text-navy cursor-pointer"
                              aria-label="Sao chép SĐT"
                            >
                              {isCopied ? <Check className="w-3 h-3 text-emerald-600" /> : <Copy className="w-3 h-3" />}
                            </button>
                          )}
                        </div>
                      </td>
                      <td className="py-2.5 px-3 whitespace-nowrap">
                        <span className="inline-block px-2 py-0.5 rounded bg-slate-50 border border-slate-200 text-slate-700 font-medium">
                          {item.page_name}
                        </span>
                        {item.merged_channels_count > 1 && (
                          <span className="ml-1 px-1.5 py-0.5 rounded bg-eztech-light text-eztech text-[10px] font-semibold">
                            +{item.merged_channels_count - 1}
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-navy whitespace-nowrap">{item.assigned_users}</td>
                      <td className="py-2.5 px-3 whitespace-nowrap">
                        <span
                          className={`inline-block px-2 py-0.5 rounded border text-[11px] font-semibold ${
                            STAGE_BADGE_COLORS[item.stage_key] || STAGE_BADGE_COLORS.untagged
                          }`}
                        >
                          {item.stage_label}
                        </span>
                      </td>
                      <td className="py-2.5 px-3 max-w-[220px]">
                        <div className="text-[11px] text-slate-600 truncate" title={item.status_tag}>
                          {item.status_tag || '—'}
                        </div>
                      </td>
                      <td className="py-2.5 px-3 whitespace-nowrap">
                        <div className="font-mono text-[11px] text-slate-600 tabular-nums">
                          {safeFormatDate(item.last_contact_at, 'dd/MM/yyyy HH:mm', 'Chưa rõ')}
                        </div>
                        <span
                          className={`inline-block mt-0.5 px-1.5 py-0.5 rounded text-[10.5px] font-semibold tabular-nums ${
                            item.is_ghosted
                              ? 'bg-rose-50 text-rose-700 border border-rose-200'
                              : 'bg-slate-100 text-slate-600'
                          }`}
                        >
                          {item.days_since_last_contact} ngày trước
                        </span>
                      </td>
                      <td className="py-2.5 px-4 text-right whitespace-nowrap">
                        {safeUrl && (
                          <a
                            href={safeUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-[11px] font-semibold bg-eztech-light text-eztech hover:bg-eztech hover:text-white border border-eztech-border transition-colors"
                          >
                            <ExternalLink className="w-3 h-3" />
                            <span>Mở Pancake</span>
                          </a>
                        )}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className="px-5 py-3 bg-slate-50/50 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
          <span className="tabular-nums">
            Trang <b className="text-navy">{page}</b> / <b className="text-navy">{leadsTotalPages}</b> ({leadsTotal.toLocaleString()} khách)
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={page <= 1 || loadingLeads}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-slate-200 text-navy disabled:opacity-40 cursor-pointer"
            >
              <ChevronLeft className="w-3.5 h-3.5" />
              <span>Trước</span>
            </button>
            <button
              type="button"
              disabled={page >= leadsTotalPages || loadingLeads}
              onClick={() => setPage((p) => Math.min(leadsTotalPages, p + 1))}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-slate-200 text-navy disabled:opacity-40 cursor-pointer"
            >
              <span>Sau</span>
              <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
