import React, { useState, useEffect, useCallback, useRef } from 'react';
import { format, subDays, startOfMonth } from 'date-fns';
import {
  TrendingUp,
  Users,
  AlertTriangle,
  Ghost,
  Award,
  RefreshCw,
  Search,
  ExternalLink,
  Copy,
  Check,
  Calendar,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  Layers,
  Filter,
} from 'lucide-react';
import {
  fetchConversionFunnelSummary,
  fetchConversionFunnelLeads,
  isAbortError,
  type ConversionFunnelSummaryResponse,
  type ConversionFunnelLeadItem,
  type ConversionFunnelBreakdownRow,
} from '../services/api';
import { copyToClipboard, safeFormatDate, toSafeHttpUrl } from '../utils/format';
import { showAppToast } from '../utils/toast';
import { ErrorBanner } from './ErrorBanner';

interface ConversionFunnelDashboardProps {
  pagesList: string[];
  zaloPages: string[];
}

const STAGE_BAR_COLORS = [
  'bg-slate-600',
  'bg-eztech',
  'bg-amber-500',
  'bg-indigo-600',
  'bg-emerald-600',
];

const STAGE_BADGE_COLORS: Record<string, string> = {
  co_thong_tin: 'bg-slate-100 text-slate-700 border-slate-200',
  da_gui_tt: 'bg-blue-50 text-blue-700 border-blue-200',
  remind_qts: 'bg-amber-50 text-amber-800 border-amber-200',
  dong_y_hoc: 'bg-indigo-50 text-indigo-700 border-indigo-200',
  da_la_hoc_vien: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  untagged: 'bg-slate-50 text-slate-500 border-slate-200',
};

const getRatePillClass = (rate: number | null | undefined) => {
  if (rate === null || rate === undefined) return 'text-slate-300 bg-transparent';
  if (rate >= 50) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (rate >= 25) return 'bg-amber-50 text-amber-800 border-amber-200';
  return 'bg-rose-50 text-rose-700 border-rose-200';
};

export const ConversionFunnelDashboard: React.FC<ConversionFunnelDashboardProps> = ({
  pagesList,
  zaloPages,
}) => {
  const [startDate, setStartDate] = useState(() => format(subDays(new Date(), 29), 'yyyy-MM-dd'));
  const [endDate, setEndDate] = useState(() => format(new Date(), 'yyyy-MM-dd'));
  const [channelScope, setChannelScope] = useState<string>('zalo_all');
  const [cohortMode, setCohortMode] = useState<'active' | 'created'>('active');
  const [employee, setEmployee] = useState<string>('');
  const [ghostDays, setGhostDays] = useState<number>(7);

  const [summary, setSummary] = useState<ConversionFunnelSummaryResponse | null>(null);
  const [loadingSummary, setLoadingSummary] = useState<boolean>(true);
  const [summaryError, setSummaryError] = useState<string | null>(null);

  const [breakdownTab, setBreakdownTab] = useState<'employee' | 'channel'>('employee');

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

  const handleApplyPreset = (preset: '7d' | '30d' | 'month' | '90d') => {
    const now = new Date();
    const today = format(now, 'yyyy-MM-dd');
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
  const breakdownRows: ConversionFunnelBreakdownRow[] =
    breakdownTab === 'employee' ? summary?.by_employee || [] : summary?.by_channel || [];
  const maxReached = Math.max(1, ...(stages.map((s) => s.reached_count)));

  return (
    <div className="space-y-4">
      {/* 1. Inline Filter Toolbar */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-navy mr-1">
              <Calendar className="w-3.5 h-3.5 text-eztech" />
              <span>Kỳ phân tích</span>
            </div>
            <div className="flex items-center gap-1.5 bg-slate-50 border border-slate-200/80 rounded-lg px-2.5 py-1">
              <input
                type="date"
                aria-label="Từ ngày"
                value={startDate}
                max={endDate}
                onChange={(e) => {
                  setStartDate(e.target.value);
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
                  setPage(1);
                }}
                className="bg-transparent text-xs font-mono font-medium text-navy focus:outline-none cursor-pointer tabular-nums"
              />
            </div>
            <div className="inline-flex items-center gap-1 p-0.5 rounded-lg bg-slate-100">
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
                  className="px-2.5 py-1 rounded-md text-[11px] font-semibold text-slate-600 hover:text-navy hover:bg-white transition-colors cursor-pointer"
                >
                  {lbl}
                </button>
              ))}
            </div>
          </div>

          <button
            type="button"
            onClick={handleRefresh}
            disabled={loadingSummary}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold text-eztech bg-eztech-light hover:bg-eztech-border/50 disabled:opacity-50 cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingSummary ? 'animate-spin' : ''}`} />
            <span>Làm mới</span>
          </button>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 pt-2 border-t border-slate-100">
          <div className="flex flex-col gap-1">
            <label htmlFor="cf-scope" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Phạm vi kênh
            </label>
            <select
              id="cf-scope"
              value={channelScope}
              onChange={(e) => {
                setChannelScope(e.target.value);
                setPage(1);
              }}
              className="px-2.5 py-1.5 rounded-lg border border-slate-200/90 text-xs font-medium bg-white text-navy focus:outline-none focus:border-eztech cursor-pointer"
            >
              <option value="zalo_all">Tất cả kênh Zalo (gộp chung)</option>
              <option value="all_channels">Tất cả kênh (Nguồn + Zalo)</option>
              <option value="source_only">Chỉ page nguồn lead (trừ Zalo)</option>
              {zaloPages.length > 0 && (
                <optgroup label="Zalo (chăm sóc lẻ)">
                  {zaloPages.map((pg) => (
                    <option key={pg} value={pg}>
                      {pg}
                    </option>
                  ))}
                </optgroup>
              )}
              <optgroup label="Nguồn lead lẻ">
                {pagesList
                  .filter((pg) => !zaloPages.includes(pg))
                  .map((pg) => (
                    <option key={pg} value={pg}>
                      {pg}
                    </option>
                  ))}
              </optgroup>
            </select>
          </div>

          <div className="flex flex-col gap-1">
            <label htmlFor="cf-emp" className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Nhân viên phụ trách
            </label>
            <select
              id="cf-emp"
              value={employee}
              onChange={(e) => {
                setEmployee(e.target.value);
                setPage(1);
              }}
              className="px-2.5 py-1.5 rounded-lg border border-slate-200/90 text-xs font-medium bg-white text-navy focus:outline-none focus:border-eztech cursor-pointer"
            >
              <option value="">Tất cả nhân sự</option>
              {(summary?.employees || []).map((emp) => (
                <option key={emp} value={emp}>
                  {emp}
                </option>
              ))}
            </select>
          </div>

          <div className="flex flex-col gap-1">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Cách tính khách vào kỳ
            </span>
            <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/60">
              <button
                type="button"
                onClick={() => {
                  setCohortMode('active');
                  setPage(1);
                }}
                className={`flex-1 px-2 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                  cohortMode === 'active' ? 'bg-white text-navy shadow-xs' : 'text-slate-500 hover:text-navy'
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
                className={`flex-1 px-2 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                  cohortMode === 'created' ? 'bg-white text-navy shadow-xs' : 'text-slate-500 hover:text-navy'
                }`}
              >
                Lead mới (Cohort)
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-1">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Ngưỡng tính bị Ghost
            </span>
            <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/60">
              {[3, 7, 14].map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => {
                    setGhostDays(d);
                    setPage(1);
                  }}
                  className={`flex-1 px-2 py-1 rounded-md text-[11px] font-semibold transition-all cursor-pointer ${
                    ghostDays === d ? 'bg-white text-rose-700 shadow-xs' : 'text-slate-500 hover:text-navy'
                  }`}
                >
                  &ge; {d} ngày
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      <ErrorBanner message={summaryError} onRetry={() => void loadSummary()} />

      {/* 2. Diagnostic KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              Khách vào phễu CRM
            </span>
            <span className="p-1.5 rounded-lg bg-eztech-light text-eztech">
              <Users className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-navy tabular-nums">
            {loadingSummary ? '...' : (kpis?.total_in_funnel || 0).toLocaleString()}
          </div>
          <button
            type="button"
            onClick={() => handleSelectStageAndScroll('untagged', false)}
            className="mt-auto text-left text-[11px] font-medium text-slate-500 hover:text-eztech transition-colors cursor-pointer"
          >
            Chưa gắn tag quy trình:{' '}
            <span className="font-semibold text-navy tabular-nums">
              {(kpis?.total_untagged || 0).toLocaleString()}
            </span>
          </button>
        </div>

        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              Tỷ lệ chốt toàn phễu
            </span>
            <span className="p-1.5 rounded-lg bg-emerald-50 text-emerald-600">
              <Award className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-emerald-700 tabular-nums">
            {loadingSummary ? '...' : `${kpis?.overall_conversion_pct || 0}%`}
          </div>
          <div className="mt-auto text-[11px] font-medium text-slate-500 tabular-nums">
            Đã là học viên:{' '}
            <span className="font-semibold text-navy">{(kpis?.won_count || 0).toLocaleString()}</span> khách
          </div>
        </div>

        <div className="bg-white rounded-xl border border-rose-200/80 shadow-card p-4 flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-rose-600">
              Điểm nghẽn lớn nhất
            </span>
            <span className="p-1.5 rounded-lg bg-rose-50 text-rose-600">
              <AlertTriangle className="w-4 h-4" />
            </span>
          </div>
          {loadingSummary ? (
            <div className="text-2xl font-bold text-slate-300">...</div>
          ) : kpis?.biggest_dropoff ? (
            <>
              <div className="text-2xl font-bold text-rose-600 tabular-nums">
                Rớt {kpis.biggest_dropoff.drop_off_pct}%
              </div>
              <div className="mt-auto text-[11px] font-medium text-slate-600 leading-snug">
                {kpis.biggest_dropoff.from_label} → {kpis.biggest_dropoff.to_label} (
                <span className="font-semibold tabular-nums">
                  {kpis.biggest_dropoff.drop_off_count.toLocaleString()}
                </span>{' '}
                khách)
              </div>
            </>
          ) : (
            <>
              <div className="text-lg font-bold text-slate-400">Chưa đủ dữ liệu</div>
              <div className="mt-auto text-[11px] text-slate-400">Cần tối thiểu 5 khách ở chặng trước</div>
            </>
          )}
        </div>

        <button
          type="button"
          onClick={() => handleSelectStageAndScroll(kpis?.top_ghost_stage?.key || 'all', true)}
          className="text-left bg-white rounded-xl border border-amber-200/80 shadow-card hover:shadow-card-hover transition-all p-4 flex flex-col gap-2 cursor-pointer"
        >
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-amber-700">
              Đang bị Ghost (&ge; {ghostDays}d)
            </span>
            <span className="p-1.5 rounded-lg bg-amber-50 text-amber-700">
              <Ghost className="w-4 h-4" />
            </span>
          </div>
          <div className="text-2xl font-bold text-amber-700 tabular-nums">
            {loadingSummary ? '...' : (kpis?.total_ghosted || 0).toLocaleString()}
          </div>
          <div className="mt-auto text-[11px] font-medium text-slate-600 truncate">
            {kpis?.top_ghost_stage
              ? `Nhiều nhất: ${kpis.top_ghost_stage.label} (${kpis.top_ghost_stage.ghosted_count})`
              : 'Chưa có khách quá hạn ghost'}
          </div>
        </button>
      </div>

      {/* 3. Interactive Visual Funnel (5 Stages) */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <TrendingUp className="w-4 h-4 text-eztech" />
            <h3 className="text-[15px] font-semibold text-navy">
              Hành trình chuyển đổi 5 chặng (bấm vào từng chặng để xem khách bị kẹt)
            </h3>
          </div>
          <span className="text-[11px] text-slate-500">
            Tính lũy kế theo tag hiện tại + lịch sử <code className="px-1 py-0.5 bg-slate-100 rounded text-[10.5px]">tag_timeline</code> + Deal Win
          </span>
        </div>

        <div className="space-y-2">
          {stages.map((st, idx) => {
            const widthPct = maxReached > 0 ? Math.max(4, Math.round((st.reached_count / maxReached) * 100)) : 4;
            const isSelected = selectedStageKey === st.key;
            const isBiggestDrop = kpis?.biggest_dropoff?.to_key === st.key;
            return (
              <div key={st.key} className="space-y-1.5">
                {idx > 0 && (
                  <div className="flex flex-wrap items-center gap-2 pl-3 sm:pl-44 text-[11px]">
                    <ArrowRight className="w-3 h-3 text-slate-400" />
                    <span className={`px-2 py-0.5 rounded-md border font-semibold tabular-nums ${getRatePillClass(st.step_conversion_pct)}`}>
                      Chuyển tiếp: {st.step_conversion_pct}%
                    </span>
                    <span
                      className={`px-2 py-0.5 rounded-md border font-semibold tabular-nums ${
                        isBiggestDrop
                          ? 'bg-rose-600 text-white border-rose-600'
                          : 'bg-slate-50 text-slate-600 border-slate-200'
                      }`}
                    >
                      Rớt: {st.drop_off_pct}% ({st.drop_off_count.toLocaleString()} khách)
                      {isBiggestDrop ? ' • Nghẽn nhất' : ''}
                    </span>
                  </div>
                )}

                <button
                  type="button"
                  onClick={() => handleSelectStageAndScroll(st.key, st.key !== 'da_la_hoc_vien')}
                  className={`w-full text-left flex flex-col sm:flex-row sm:items-center gap-3 p-3 rounded-xl border transition-all cursor-pointer ${
                    isSelected
                      ? 'border-eztech bg-eztech-light/50 ring-2 ring-eztech/15'
                      : 'border-slate-200/80 bg-slate-50/40 hover:bg-slate-50 hover:border-slate-300'
                  }`}
                >
                  <div className="sm:w-44 shrink-0">
                    <div className="flex items-center gap-2">
                      <span className="w-5 h-5 rounded-md bg-navy text-white text-[10.5px] font-bold flex items-center justify-center tabular-nums">
                        {idx + 1}
                      </span>
                      <span className="text-xs font-bold text-navy">{st.label}</span>
                    </div>
                  </div>

                  <div className="flex-1 min-w-0">
                    <div className="h-7 w-full bg-slate-200/60 rounded-lg overflow-hidden relative">
                      <div
                        className={`h-full ${STAGE_BAR_COLORS[idx] || 'bg-eztech'} transition-all duration-500 rounded-lg`}
                        style={{ width: `${st.reached_count > 0 ? widthPct : 0}%` }}
                      />
                      <span className="absolute inset-y-0 left-2.5 flex items-center text-[11px] font-bold text-white drop-shadow-sm tabular-nums">
                        {st.reached_count.toLocaleString()} khách ({st.pct_of_top}%)
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 sm:w-72 sm:justify-end shrink-0 text-[11px] tabular-nums">
                    {st.key !== 'da_la_hoc_vien' ? (
                      <>
                        <span className="px-2 py-0.5 rounded-md bg-white border border-slate-200 text-slate-600">
                          Đang dừng: <b className="text-navy">{st.stuck_current_count.toLocaleString()}</b>
                        </span>
                        <span
                          className={`px-2 py-0.5 rounded-md border font-semibold ${
                            st.ghosted_count > 0
                              ? 'bg-rose-50 text-rose-700 border-rose-200'
                              : 'bg-slate-50 text-slate-400 border-slate-200'
                          }`}
                        >
                          Ghost: {st.ghosted_count.toLocaleString()}
                        </span>
                        {st.avg_days_stuck > 0 && (
                          <span className="text-slate-400 font-mono">{st.avg_days_stuck}d TB</span>
                        )}
                      </>
                    ) : (
                      <span className="px-2.5 py-0.5 rounded-md bg-emerald-50 text-emerald-700 border border-emerald-200 font-semibold">
                        Hoàn tất chuyển đổi
                      </span>
                    )}
                  </div>
                </button>
              </div>
            );
          })}
        </div>
      </div>

      {/* 4. Bottleneck Heatmap Matrix */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Layers className="w-4 h-4 text-eztech" />
            <h3 className="text-[15px] font-semibold text-navy">
              Ma trận tỷ lệ chuyển đổi &amp; Điểm vướng
            </h3>
          </div>
          <div className="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200/70">
            <button
              type="button"
              onClick={() => setBreakdownTab('employee')}
              className={`px-3 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
                breakdownTab === 'employee' ? 'gradient-brand text-white shadow-xs' : 'text-slate-600 hover:text-navy'
              }`}
            >
              Theo Nhân viên (Sale)
            </button>
            <button
              type="button"
              onClick={() => setBreakdownTab('channel')}
              className={`px-3 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
                breakdownTab === 'channel' ? 'gradient-brand text-white shadow-xs' : 'text-slate-600 hover:text-navy'
              }`}
            >
              Theo Kênh Zalo / Page
            </button>
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-slate-50/80 text-slate-500 text-[11px] uppercase tracking-wider border-b border-slate-200/70">
                <th className="py-2.5 px-4 font-semibold">
                  {breakdownTab === 'employee' ? 'Nhân viên' : 'Kênh / Page'}
                </th>
                <th className="py-2.5 px-3 text-right font-semibold">Vào phễu</th>
                <th className="py-2.5 px-3 text-center font-semibold">Có TT → Gửi TT</th>
                <th className="py-2.5 px-3 text-center font-semibold">Gửi TT → Remind/QTS</th>
                <th className="py-2.5 px-3 text-center font-semibold">Remind/QTS → Đồng ý</th>
                <th className="py-2.5 px-3 text-center font-semibold">Đồng ý → HV</th>
                <th className="py-2.5 px-3 text-center font-semibold">Chốt tổng</th>
                <th className="py-2.5 px-3 text-right font-semibold">Ghost (&ge;{ghostDays}d)</th>
                <th className="py-2.5 px-4 font-semibold">Chặng vướng nhất</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {breakdownRows.length === 0 ? (
                <tr>
                  <td colSpan={9} className="py-8 text-center text-slate-400">
                    {loadingSummary ? 'Đang tải...' : 'Không có dữ liệu trong kỳ lọc.'}
                  </td>
                </tr>
              ) : (
                breakdownRows.map((row) => (
                  <tr key={row.name} className="hover:bg-slate-50/70 transition-colors">
                    <td className="py-2.5 px-4 font-semibold text-navy whitespace-nowrap">{row.name}</td>
                    <td className="py-2.5 px-3 text-right font-mono font-semibold text-navy tabular-nums">
                      {row.in_funnel.toLocaleString()}
                    </td>
                    {(['ctt_to_dgtt', 'dgtt_to_rqts', 'rqts_to_dyh', 'dyh_to_hv'] as const).map((k) => {
                      const val = row.step_rates[k];
                      return (
                        <td key={k} className="py-2.5 px-3 text-center tabular-nums">
                          {val === null || val === undefined ? (
                            <span className="text-slate-300">—</span>
                          ) : (
                            <span className={`inline-block px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getRatePillClass(val)}`}>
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
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-rose-50 border border-rose-200 text-rose-700 text-[11px] font-semibold">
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

      {/* 5. Drill-down Stuck / Ghosted Customers */}
      <div ref={drillRef} className="bg-white rounded-2xl border border-slate-200/80 shadow-card overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-100 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              <Filter className="w-4 h-4 text-eztech" />
              <h3 className="text-[15px] font-semibold text-navy">
                Danh sách khách đang vướng / bị Ghost ({leadsTotal.toLocaleString()})
              </h3>
            </div>

            <div className="flex flex-wrap items-center gap-3">
              <label className="inline-flex items-center gap-2 text-xs font-semibold text-navy cursor-pointer">
                <input
                  type="checkbox"
                  checked={onlyGhosted}
                  onChange={(e) => {
                    setOnlyGhosted(e.target.checked);
                    setPage(1);
                  }}
                  className="rounded border-slate-300 text-rose-600 focus:ring-rose-500"
                />
                <span>Chỉ xem khách bị Ghost (&ge; {ghostDays} ngày)</span>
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
              { key: 'co_thong_tin', label: '1. Có thông tin' },
              { key: 'da_gui_tt', label: '2. Đã gửi TT' },
              { key: 'remind_qts', label: '3. Remind / QTS' },
              { key: 'dong_y_hoc', label: '4. Đồng ý học' },
              { key: 'da_la_hoc_vien', label: '5. Đã là học viên' },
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
                className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition-colors cursor-pointer ${
                  selectedStageKey === pill.key
                    ? 'gradient-brand text-white border-transparent'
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
                            +{item.merged_channels_count - 1} kênh
                          </span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-navy whitespace-nowrap">{item.assigned_users}</td>
                      <td className="py-2.5 px-3 whitespace-nowrap">
                        <span
                          className={`inline-block px-2 py-0.5 rounded-md border text-[11px] font-semibold ${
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
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold bg-eztech-light text-eztech hover:bg-eztech hover:text-white border border-eztech-border transition-colors"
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
