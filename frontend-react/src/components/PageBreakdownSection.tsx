import React, { useMemo, useState } from 'react';
import {
  BarChart,
  Bar,
  Cell,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from 'recharts';
import {
  BarChart3,
  Layers,
  Check,
  X,
  ChevronDown,
  ChevronRight,
} from 'lucide-react';
import type { PageMetricItem } from '../services/api';

type ChartMode = 'leads' | 'tags';
type SortKey = 'total' | 'new' | 'phone' | 'rate' | 'tag_dt' | 'tag_lo' | 'tag_b2c';

interface PageBreakdownSectionProps {
  pages?: PageMetricItem[];
  selectedPageId: string;
  onSelectPage: (pageName: string) => void;
  selectedTagCategory?: string | null;
  onSelectTagCategory?: (tag: string | null) => void;
  colorMap: Record<string, string>;
  sanitizeBreakdown?: (
    raw?: Record<string, Record<string, number>>
  ) => Record<string, Record<string, number>> | undefined;
}

const TAG_BUCKETS = ['Đào tạo', 'Lead Other', 'B2C', 'Other'] as const;

const BUCKET_TO_SERIES_KEY: Record<(typeof TAG_BUCKETS)[number], string> = {
  'Đào tạo': 'tag_dt',
  'Lead Other': 'tag_lo',
  B2C: 'tag_b2c',
  Other: 'tag_other',
};

const SERIES_META = {
  leads: [
    { key: 'new_leads', label: 'Lead Mới', color: '#1E5BD6', stackId: 'leads' },
    { key: 'recontact_leads', label: 'Contact Lại', color: 'var(--ez-chart-navy)', stackId: 'leads' },
    { key: 'phone_leads', label: 'SĐT thu được', color: '#F5B400', stackId: undefined },
  ],
  tags: [
    { key: 'tag_dt', label: 'Đào tạo', color: 'var(--ez-chart-navy)', stackId: 'tags' },
    { key: 'tag_lo', label: 'Lead Other', color: '#1E5BD6', stackId: 'tags' },
    { key: 'tag_b2c', label: 'B2C', color: '#10B981', stackId: 'tags' },
    { key: 'tag_other', label: 'Other', color: '#F5B400', stackId: 'tags' },
  ],
} as const;

const ALL_LEAD_KEYS = SERIES_META.leads.map((s) => s.key);
const ALL_TAG_KEYS = SERIES_META.tags.map((s) => s.key);

interface EnrichedPageRow extends PageMetricItem {
  shortName: string;
  tag_dt: number;
  tag_lo: number;
  tag_b2c: number;
  tag_other: number;
}

const truncateLabel = (name: string, maxLen = 28) =>
  name.length > maxLen ? `${name.slice(0, maxLen - 1)}…` : name;

const PageChartTooltip = ({ active, payload, selectedPageSet }: any) => {
  if (!active || !payload || !payload.length) return null;
  const row: EnrichedPageRow = payload[0]?.payload;
  if (!row) return null;
  const isSelected = selectedPageSet?.has(row.page_id);

  return (
    <div
      className="backdrop-blur-md border rounded-xl shadow-card-hover p-3 text-xs min-w-[230px] max-w-[290px]"
      style={{
        backgroundColor: 'var(--ez-tooltip-bg)',
        borderColor: 'var(--ez-tooltip-border)',
        color: 'var(--ez-text)',
      }}
    >
      <div className="flex items-center justify-between gap-2 mb-2 pb-1.5 border-b border-slate-200/70">
        <span className="font-semibold text-navy truncate">{row.page_id}</span>
        {isSelected && (
          <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-eztech-light text-eztech border border-eztech-border shrink-0">
            Đang lọc
          </span>
        )}
      </div>

      <div className="space-y-1">
        <div className="flex items-center justify-between gap-4 pb-1 border-b border-slate-100/70">
          <span className="font-semibold text-navy">Tổng Lead</span>
          <span className="font-mono font-bold text-navy tabular-nums">{row.total_leads.toLocaleString()}</span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-slate-500">
            <span className="w-2 h-2 rounded-full bg-eztech shrink-0" />
            Lead Mới
          </span>
          <span className="font-mono font-semibold text-navy tabular-nums">{row.new_leads.toLocaleString()}</span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-slate-500">
            <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: 'var(--ez-chart-navy)' }} />
            Contact Lại
          </span>
          <span className="font-mono font-semibold text-navy tabular-nums">{row.recontact_leads.toLocaleString()}</span>
        </div>
        <div className="flex items-center justify-between gap-4">
          <span className="flex items-center gap-1.5 text-slate-500">
            <span className="w-2 h-2 rounded-full bg-gold shrink-0" />
            SĐT (SĐT/Mới)
          </span>
          <span className="font-mono font-semibold text-gold-dark tabular-nums">
            {row.phone_leads.toLocaleString()}
            <span className="text-slate-400 font-normal ml-1">({row.phone_rate.toFixed(1)}%)</span>
          </span>
        </div>
      </div>

      <div className="mt-2 pt-2 border-t border-slate-100/70">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 mb-1">
          Phân loại Tag
        </div>
        <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[11px]">
          <span className="flex items-center justify-between gap-1 text-slate-600">
            <span className="flex items-center gap-1 truncate">
              <span className="w-1.5 h-1.5 rounded-full shrink-0" style={{ backgroundColor: 'var(--ez-chart-navy)' }} />
              Đào tạo
            </span>
            <span className="font-mono font-semibold text-navy tabular-nums">{row.tag_dt.toLocaleString()}</span>
          </span>
          <span className="flex items-center justify-between gap-1 text-slate-600">
            <span className="flex items-center gap-1 truncate">
              <span className="w-1.5 h-1.5 rounded-full bg-eztech shrink-0" />
              Lead Other
            </span>
            <span className="font-mono font-semibold text-navy tabular-nums">{row.tag_lo.toLocaleString()}</span>
          </span>
          <span className="flex items-center justify-between gap-1 text-slate-600">
            <span className="flex items-center gap-1 truncate">
              <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" />
              B2C
            </span>
            <span className="font-mono font-semibold text-navy tabular-nums">{row.tag_b2c.toLocaleString()}</span>
          </span>
          <span className="flex items-center justify-between gap-1 text-slate-600">
            <span className="flex items-center gap-1 truncate">
              <span className="w-1.5 h-1.5 rounded-full bg-gold shrink-0" />
              Other
            </span>
            <span className="font-mono font-semibold text-navy tabular-nums">{row.tag_other.toLocaleString()}</span>
          </span>
        </div>
      </div>

      <div className="mt-2 pt-1.5 border-t border-slate-100/70 text-[10px] text-slate-400">
        {isSelected ? 'Nhấn lại để bỏ lọc page này' : 'Nhấn để lọc toàn trang theo page này'}
      </div>
    </div>
  );
};

export const PageBreakdownSection = React.memo(function PageBreakdownSection({
  pages,
  selectedPageId,
  onSelectPage,
  selectedTagCategory,
  onSelectTagCategory,
  colorMap,
  sanitizeBreakdown,
}: PageBreakdownSectionProps) {
  const [mode, setMode] = useState<ChartMode>('leads');
  const [sortBy, setSortBy] = useState<SortKey>('total');
  const [showAllBars, setShowAllBars] = useState(false);
  const [hoveredPage, setHoveredPage] = useState<string | null>(null);
  const [expandedPages, setExpandedPages] = useState<Set<string>>(() => new Set());
  const [selectedLeadSeries, setSelectedLeadSeries] = useState<Set<string>>(() => new Set(ALL_LEAD_KEYS));
  const [selectedTagSeries, setSelectedTagSeries] = useState<Set<string>>(() => new Set(ALL_TAG_KEYS));

  const selectedPageSet = useMemo(() => {
    const tokens = selectedPageId
      ? selectedPageId.split(',').map((s) => s.trim()).filter(Boolean)
      : [];
    return new Set(tokens);
  }, [selectedPageId]);

  const enrichedPages = useMemo<EnrichedPageRow[]>(() => {
    if (!pages || pages.length === 0) return [];
    return pages.map((pg) => ({
      ...pg,
      shortName: truncateLabel(pg.page_id, 28),
      tag_dt: pg.tag_stats?.['Đào tạo'] || 0,
      tag_lo: pg.tag_stats?.['Lead Other'] || 0,
      tag_b2c: pg.tag_stats?.['B2C'] || 0,
      tag_other: pg.tag_stats?.['Other'] || 0,
    }));
  }, [pages]);

  const sortedPages = useMemo(() => {
    const list = [...enrichedPages];
    list.sort((a, b) => {
      switch (sortBy) {
        case 'new':
          return b.new_leads - a.new_leads || b.total_leads - a.total_leads;
        case 'phone':
          return b.phone_leads - a.phone_leads || b.total_leads - a.total_leads;
        case 'rate':
          return b.phone_rate - a.phone_rate || b.new_phone_leads - a.new_phone_leads;
        case 'tag_dt':
          return b.tag_dt - a.tag_dt || b.total_leads - a.total_leads;
        case 'tag_lo':
          return b.tag_lo - a.tag_lo || b.total_leads - a.total_leads;
        case 'tag_b2c':
          return b.tag_b2c - a.tag_b2c || b.total_leads - a.total_leads;
        case 'total':
        default:
          return b.total_leads - a.total_leads || b.phone_leads - a.phone_leads;
      }
    });
    return list;
  }, [enrichedPages, sortBy]);

  const activeSeriesList = SERIES_META[mode];
  const checkedSet = mode === 'leads' ? selectedLeadSeries : selectedTagSeries;
  const allChecked = checkedSet.size === activeSeriesList.length;

  const getDisplayMetricValue = useMemo(() => {
    return (pg: EnrichedPageRow) => {
      if (mode === 'tags') {
        let sum = 0;
        if (selectedTagSeries.has('tag_dt')) sum += pg.tag_dt;
        if (selectedTagSeries.has('tag_lo')) sum += pg.tag_lo;
        if (selectedTagSeries.has('tag_b2c')) sum += pg.tag_b2c;
        if (selectedTagSeries.has('tag_other')) sum += pg.tag_other;
        return sum;
      }
      const hasNew = selectedLeadSeries.has('new_leads');
      const hasRecontact = selectedLeadSeries.has('recontact_leads');
      const hasPhone = selectedLeadSeries.has('phone_leads');
      if (hasNew || hasRecontact) {
        return (hasNew ? pg.new_leads : 0) + (hasRecontact ? pg.recontact_leads : 0);
      }
      return hasPhone ? pg.phone_leads : pg.total_leads;
    };
  }, [mode, selectedLeadSeries, selectedTagSeries]);

  const maxDisplayValue = useMemo(
    () => Math.max(1, ...sortedPages.map((p) => getDisplayMetricValue(p))),
    [sortedPages, getDisplayMetricValue]
  );

  const chartPages = useMemo(
    () => (showAllBars ? sortedPages : sortedPages.slice(0, 12)),
    [sortedPages, showAllBars]
  );

  const toggleSeries = (key: string) => {
    const setter = mode === 'leads' ? setSelectedLeadSeries : setSelectedTagSeries;
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        if (next.size <= 1) return prev; // giữ tối thiểu 1 mục được chọn
        next.delete(key);
      } else {
        next.add(key);
      }
      return next;
    });
  };

  const selectAllSeries = () => {
    if (mode === 'leads') {
      setSelectedLeadSeries(new Set(ALL_LEAD_KEYS));
    } else {
      setSelectedTagSeries(new Set(ALL_TAG_KEYS));
    }
  };

  const toggleExpandPage = (pgId: string) => {
    setExpandedPages((prev) => {
      const next = new Set(prev);
      if (next.has(pgId)) next.delete(pgId);
      else next.add(pgId);
      return next;
    });
  };

  const getRankBadgeClass = (idx: number) => {
    if (idx === 0) return 'bg-gold-light text-gold-dark border border-gold-border';
    if (idx === 1) return 'bg-eztech-light text-eztech border border-eztech-border';
    if (idx === 2) return 'bg-slate-200 text-navy border border-slate-300';
    return 'bg-slate-100 text-slate-500 border border-slate-200/80';
  };

  const getRateBadgeClass = (rate: number) => {
    if (rate >= 45) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
    if (rate >= 25) return 'bg-gold-light text-gold-dark border-gold-border';
    return 'bg-slate-100 text-slate-600 border-slate-200';
  };

  const chartHeight = Math.max(280, chartPages.length * 76 + 24);
  const visibleTagsForList: readonly (typeof TAG_BUCKETS)[number][] = mode === 'tags'
    ? TAG_BUCKETS.filter((b) => selectedTagSeries.has(BUCKET_TO_SERIES_KEY[b]))
    : TAG_BUCKETS;

  const isLeadNewChecked = mode !== 'leads' || selectedLeadSeries.has('new_leads');
  const isLeadRecontactChecked = mode !== 'leads' || selectedLeadSeries.has('recontact_leads');
  const isLeadPhoneChecked = mode !== 'leads' || selectedLeadSeries.has('phone_leads');

  return (
    <section
      aria-label="Hiệu suất và phân loại Tag theo từng Page"
      className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4"
    >
      {/* Controls Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <h3 className="text-[15px] font-semibold tracking-[-0.01em] text-navy">
          Hiệu suất &amp; Phân loại Tag theo từng Page
        </h3>

        <div className="flex flex-wrap items-center gap-2">
          {/* Mode Switcher */}
          <div
            role="tablist"
            aria-label="Chế độ biểu đồ Page"
            className="inline-flex items-center bg-slate-100 border border-slate-200/80 rounded-lg p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'leads'}
              onClick={() => setMode('leads')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-semibold transition-all duration-150 cursor-pointer ${
                mode === 'leads'
                  ? 'bg-white text-navy shadow-sm'
                  : 'text-slate-500 hover:text-navy'
              }`}
            >
              <BarChart3 className="w-3.5 h-3.5" aria-hidden="true" />
              Lead &amp; SĐT
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={mode === 'tags'}
              onClick={() => setMode('tags')}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-semibold transition-all duration-150 cursor-pointer ${
                mode === 'tags'
                  ? 'bg-white text-navy shadow-sm'
                  : 'text-slate-500 hover:text-navy'
              }`}
            >
              <Layers className="w-3.5 h-3.5" aria-hidden="true" />
              Loại Tag
            </button>
          </div>

          {/* Sort Selector */}
          <select
            aria-label="Sắp xếp danh sách Page"
            value={sortBy}
            onChange={(e) => setSortBy(e.target.value as SortKey)}
            className="px-2.5 py-1.5 text-xs font-medium bg-white text-navy border border-slate-200/90 rounded-lg hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech cursor-pointer"
          >
            <option value="total">Sắp xếp: Tổng Lead</option>
            <option value="new">Sắp xếp: Lead Mới</option>
            <option value="phone">Sắp xếp: SĐT thu được</option>
            <option value="rate">Sắp xếp: Tỉ lệ SĐT/Mới %</option>
            <option value="tag_dt">Sắp xếp: Tag Đào tạo</option>
            <option value="tag_lo">Sắp xếp: Tag Lead Other</option>
            <option value="tag_b2c">Sắp xếp: Tag B2C</option>
          </select>
        </div>
      </div>

      {/* Multi-Select Checkbox Filter Pills (filters BOTH chart & list) */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-100">
        <div className="flex flex-wrap items-center gap-1.5">
          {activeSeriesList.map((s) => {
            const isChecked = checkedSet.has(s.key);
            return (
              <button
                key={s.key}
                type="button"
                role="checkbox"
                aria-checked={isChecked}
                onClick={() => toggleSeries(s.key)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-[11px] border transition-all duration-150 cursor-pointer active:scale-[0.97] ${
                  isChecked
                    ? 'bg-white text-navy font-semibold border-slate-300 shadow-xs hover:border-eztech-border'
                    : 'bg-slate-50 text-slate-400 font-medium border-slate-200/80 hover:text-slate-600 hover:border-slate-300'
                }`}
              >
                <span
                  className={`w-3.5 h-3.5 rounded flex items-center justify-center shrink-0 border transition-colors duration-150 ${
                    isChecked ? 'border-transparent text-white' : 'border-slate-300 bg-white'
                  }`}
                  style={isChecked ? { backgroundColor: s.color } : undefined}
                  aria-hidden="true"
                >
                  {isChecked && <Check className="w-2.5 h-2.5 stroke-[3]" />}
                </span>
                <span
                  className="w-2 h-2 rounded-full shrink-0"
                  style={{ backgroundColor: s.color, opacity: isChecked ? 1 : 0.4 }}
                  aria-hidden="true"
                />
                <span>{s.label}</span>
              </button>
            );
          })}

          {!allChecked && (
            <button
              type="button"
              onClick={selectAllSeries}
              className="px-2 py-1 text-[11px] font-semibold text-eztech hover:bg-eztech-light rounded-lg transition-colors cursor-pointer"
            >
              Chọn tất cả
            </button>
          )}
        </div>

        {selectedPageSet.size > 0 && (
          <button
            type="button"
            onClick={() => onSelectPage('')}
            className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-semibold text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
          >
            <X className="w-3 h-3" aria-hidden="true" />
            Bỏ lọc page ({selectedPageSet.size})
          </button>
        )}
      </div>

      {/* Main 2-Column Body */}
      {sortedPages.length === 0 ? (
        <div className="flex items-center justify-center py-12 text-slate-400 text-xs">
          Chưa có dữ liệu theo từng page trong kỳ này
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-stretch">
          {/* Left: Interactive Horizontal BarChart */}
          <div className="xl:col-span-6 min-w-0 flex flex-col justify-center">
            <div className="max-h-[480px] overflow-y-auto pr-1 custom-scrollbar">
              <ResponsiveContainer width="100%" height={chartHeight}>
                <BarChart
                  data={chartPages}
                  layout="vertical"
                  margin={{ top: 8, right: 16, left: 4, bottom: 8 }}
                  barSize={mode === 'leads' ? 16 : 22}
                  barGap={4}
                  barCategoryGap="24%"
                  onMouseMove={(state: any) => {
                    const pg = state?.activePayload?.[0]?.payload?.page_id;
                    const nextPg = pg ? String(pg) : null;
                    setHoveredPage((prev) => (prev === nextPg ? prev : nextPg));
                  }}
                  onMouseLeave={() => setHoveredPage(null)}
                  onClick={(state: any) => {
                    const pg = state?.activePayload?.[0]?.payload?.page_id;
                    if (pg) onSelectPage(String(pg));
                  }}
                  style={{ cursor: 'pointer' }}
                >
                  <CartesianGrid strokeDasharray="3 3" horizontal={false} stroke="var(--ez-chart-grid)" />
                  <XAxis
                    type="number"
                    allowDecimals={false}
                    stroke="var(--ez-chart-axis)"
                    fontSize={11}
                    tickLine={false}
                    axisLine={false}
                  />
                  <YAxis
                    type="category"
                    dataKey="shortName"
                    width={176}
                    stroke="var(--ez-chart-axis)"
                    fontSize={11}
                    tickLine={false}
                    axisLine={false}
                  />
                  <Tooltip
                    content={<PageChartTooltip selectedPageSet={selectedPageSet} />}
                    cursor={{ fill: 'var(--ez-brand-tint)', opacity: 0.35 }}
                  />
                  {activeSeriesList.map((series) => {
                    if (!checkedSet.has(series.key)) return null;
                    return (
                      <Bar
                        key={series.key}
                        dataKey={series.key}
                        name={series.label}
                        stackId={series.stackId}
                        fill={series.color}
                        radius={[0, 3, 3, 0]}
                        isAnimationActive={true}
                        animationDuration={300}
                        animationEasing="ease-out"
                      >
                        {chartPages.map((entry) => {
                          const isDimmed =
                            (hoveredPage && hoveredPage !== entry.page_id) ||
                            (selectedPageSet.size > 0 && !selectedPageSet.has(entry.page_id) && hoveredPage !== entry.page_id);
                          return (
                            <Cell
                              key={`${series.key}-${entry.page_id}`}
                              fill={series.color}
                              fillOpacity={isDimmed ? 0.32 : 1}
                              style={{ transition: 'fill-opacity 180ms ease' }}
                            />
                          );
                        })}
                      </Bar>
                    );
                  })}
                </BarChart>
              </ResponsiveContainer>
            </div>

            {sortedPages.length > 12 && (
              <div className="mt-2 pt-2 border-t border-slate-100 flex justify-center">
                <button
                  type="button"
                  onClick={() => setShowAllBars((prev) => !prev)}
                  className="inline-flex items-center gap-1 px-3 py-1 rounded-lg text-xs font-semibold text-eztech bg-eztech-light hover:bg-eztech-border/50 border border-eztech-border transition-colors cursor-pointer"
                >
                  {showAllBars ? 'Thu gọn Top 12' : `Xem tất cả (${sortedPages.length} page)`}
                  <ChevronDown
                    className={`w-3.5 h-3.5 transition-transform duration-200 motion-reduce:transition-none ${showAllBars ? 'rotate-180' : ''}`}
                    aria-hidden="true"
                  />
                </button>
              </div>
            )}
          </div>

          {/* Right: Interactive Ranked List with Expandable Tag Drilldown */}
          <div className="xl:col-span-6 min-w-0 max-h-[480px] overflow-y-auto pr-1 space-y-2 custom-scrollbar">
            {sortedPages.map((pg, idx) => {
              const isSelected = selectedPageSet.has(pg.page_id);
              const isHovered = hoveredPage === pg.page_id;
              const isExpanded = expandedPages.has(pg.page_id);
              const displayValue = getDisplayMetricValue(pg);
              const progressPct = displayValue > 0 ? Math.max(2, (displayValue / maxDisplayValue) * 100) : 0;
              const visibleTagSum = Math.max(
                1,
                visibleTagsForList.reduce((acc, b) => acc + (pg.tag_stats?.[b] || 0), 0)
              );
              const sanitizedSub = sanitizeBreakdown
                ? sanitizeBreakdown(pg.tag_breakdown)
                : pg.tag_breakdown;

              return (
                <div
                  key={pg.page_id}
                  onMouseEnter={() => setHoveredPage((prev) => (prev === pg.page_id ? prev : pg.page_id))}
                  onMouseLeave={() => setHoveredPage(null)}
                  className={`rounded-xl border transition-colors duration-150 ${
                    isSelected
                      ? 'border-eztech-border bg-eztech-light/50 shadow-sm'
                      : isHovered
                      ? 'border-eztech-border/70 bg-slate-50 shadow-sm'
                      : 'border-slate-200/80 bg-white hover:border-slate-300'
                  }`}
                >
                  <div className="p-3">
                    <div className="flex items-start justify-between gap-2">
                      {/* Clickable main area to filter by page */}
                      <button
                        type="button"
                        onClick={() => onSelectPage(pg.page_id)}
                        className="flex-1 min-w-0 text-left cursor-pointer space-y-2"
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className={`px-1.5 py-0.5 rounded-md text-[10px] font-mono font-bold shrink-0 tabular-nums ${getRankBadgeClass(idx)}`}
                          >
                            #{idx + 1}
                          </span>
                          <span className="text-xs font-semibold text-navy truncate" title={pg.page_id}>
                            {pg.page_id}
                          </span>
                          {isSelected && (
                            <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-eztech-light text-eztech border border-eztech-border shrink-0">
                              Đang lọc
                            </span>
                          )}
                        </div>

                        {/* Proportional Progress Bar */}
                        <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                          <div
                            className="h-full rounded-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                            style={{
                              width: `${progressPct}%`,
                              background: isSelected
                                ? 'linear-gradient(90deg, #1E5BD6 0%, #FFC107 100%)'
                                : mode === 'tags'
                                ? 'linear-gradient(90deg, #0A1F44 0%, #1E5BD6 100%)'
                                : 'linear-gradient(90deg, #1E5BD6 0%, #5A8DEE 100%)',
                            }}
                          />
                        </div>

                        {/* Numeric KPI Row */}
                        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[11px] font-mono tabular-nums">
                          {mode === 'leads' ? (
                            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                              <span className="text-slate-500">
                                Tổng <strong className="text-navy">{pg.total_leads.toLocaleString()}</strong>
                              </span>
                              <span className={isLeadNewChecked ? 'text-slate-500' : 'text-slate-300 opacity-55'}>
                                Mới <strong className={isLeadNewChecked ? 'text-eztech' : 'text-slate-400'}>{pg.new_leads.toLocaleString()}</strong>
                              </span>
                              <span className={isLeadRecontactChecked ? 'text-slate-500' : 'text-slate-300 opacity-55'}>
                                Lại <strong className={isLeadRecontactChecked ? 'text-navy' : 'text-slate-400'}>{pg.recontact_leads.toLocaleString()}</strong>
                              </span>
                              <span className={isLeadPhoneChecked ? 'text-slate-500' : 'text-slate-300 opacity-55'}>
                                SĐT <strong className={isLeadPhoneChecked ? 'text-gold-dark' : 'text-slate-400'}>{pg.phone_leads.toLocaleString()}</strong>
                              </span>
                            </div>
                          ) : (
                            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                              {TAG_BUCKETS.map((bucket) => {
                                const isBucketChecked = selectedTagSeries.has(BUCKET_TO_SERIES_KEY[bucket]);
                                const val = pg.tag_stats?.[bucket] || 0;
                                return (
                                  <span
                                    key={bucket}
                                    className={isBucketChecked ? 'text-slate-500' : 'text-slate-300 opacity-55'}
                                  >
                                    {bucket}{' '}
                                    <strong className={isBucketChecked ? 'text-navy' : 'text-slate-400'}>
                                      {val.toLocaleString()}
                                    </strong>
                                  </span>
                                );
                              })}
                            </div>
                          )}
                          <span
                            className={`px-1.5 py-0.5 rounded-md border text-[10px] font-bold ${getRateBadgeClass(pg.phone_rate)}`}
                            title="Tỉ lệ SĐT mới / Lead mới"
                          >
                            {pg.phone_rate.toFixed(1)}%
                          </span>
                        </div>

                        {/* Inline Stacked Tag Composition Bar */}
                        <div
                          className="h-1.5 w-full rounded-full overflow-hidden flex bg-slate-100"
                          title={`Đào tạo: ${pg.tag_dt} • Lead Other: ${pg.tag_lo} • B2C: ${pg.tag_b2c} • Other: ${pg.tag_other}`}
                        >
                          {visibleTagsForList.map((bucket) => {
                            const val = pg.tag_stats?.[bucket] || 0;
                            if (val <= 0) return null;
                            const pctVal = (val / visibleTagSum) * 100;
                            return (
                              <span
                                key={bucket}
                                className="transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                style={{
                                  width: `${pctVal}%`,
                                  backgroundColor: colorMap[bucket] || '#64748B',
                                }}
                                title={`${bucket}: ${val.toLocaleString()} (${pctVal.toFixed(1)}%)`}
                              />
                            );
                          })}
                        </div>
                      </button>

                      {/* Expand/Collapse Drilldown Button */}
                      <button
                        type="button"
                        aria-expanded={isExpanded}
                        aria-label={`${isExpanded ? 'Thu gọn' : 'Mở chi tiết'} tag của ${pg.page_id}`}
                        onClick={() => toggleExpandPage(pg.page_id)}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 transition-colors cursor-pointer shrink-0 mt-0.5"
                      >
                        <ChevronRight
                          className={`w-4 h-4 transition-transform duration-200 motion-reduce:transition-none ${
                            isExpanded ? 'rotate-90' : ''
                          }`}
                          aria-hidden="true"
                        />
                      </button>
                    </div>
                  </div>

                  {/* Smooth CSS Grid Accordion Drilldown Drawer */}
                  <div
                    className={`grid transition-[grid-template-rows,opacity] duration-200 ease-out motion-reduce:transition-none ${
                      isExpanded ? 'grid-rows-[1fr] opacity-100' : 'grid-rows-[0fr] opacity-0 pointer-events-none'
                    }`}
                  >
                    <div className="overflow-hidden">
                      <div className="px-3 pb-3 pt-2 border-t border-slate-100 space-y-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {TAG_BUCKETS.map((bucket) => {
                            const cnt = pg.tag_stats?.[bucket] || 0;
                            const isTagSelected = selectedTagCategory === bucket;
                            const pctVal = pg.total_leads > 0 ? ((cnt / pg.total_leads) * 100).toFixed(1) : '0.0';
                            return (
                              <button
                                key={bucket}
                                type="button"
                                tabIndex={isExpanded ? undefined : -1}
                                disabled={!onSelectTagCategory || cnt === 0}
                                onClick={() => {
                                  if (!onSelectTagCategory) return;
                                  onSelectTagCategory(isTagSelected ? null : bucket);
                                }}
                                className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg border text-[11px] font-medium transition-colors ${
                                  onSelectTagCategory && cnt > 0 ? 'cursor-pointer hover:border-eztech-border' : 'cursor-default opacity-60'
                                } ${
                                  isTagSelected
                                    ? 'bg-eztech-light text-eztech border-eztech-border font-semibold'
                                    : 'bg-slate-50 text-slate-600 border-slate-200/80'
                                }`}
                              >
                                <span
                                  className="w-2 h-2 rounded-full shrink-0"
                                  style={{ backgroundColor: colorMap[bucket] || '#64748B' }}
                                />
                                <span>{bucket}:</span>
                                <span className="font-mono font-bold text-navy tabular-nums">
                                  {cnt.toLocaleString()}
                                </span>
                                <span className="text-[10px] text-slate-400 font-mono">({pctVal}%)</span>
                              </button>
                            );
                          })}
                        </div>

                        {sanitizedSub && Object.keys(sanitizedSub).length > 0 && (
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            {TAG_BUCKETS.map((bucket) => {
                              const subEntries = Object.entries(sanitizedSub[bucket] || {})
                                .filter(([, v]) => v > 0)
                                .sort((a, b) => b[1] - a[1])
                                .slice(0, 5);
                              if (subEntries.length === 0) return null;
                              return (
                                <div
                                  key={bucket}
                                  className="p-2 rounded-lg bg-slate-50 border border-slate-200/70 space-y-1"
                                >
                                  <div className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                                    <span
                                      className="w-1.5 h-1.5 rounded-full shrink-0"
                                      style={{ backgroundColor: colorMap[bucket] || '#64748B' }}
                                    />
                                    <span>{bucket}</span>
                                  </div>
                                  {subEntries.map(([subTag, cnt]) => (
                                    <div key={subTag} className="flex items-center justify-between gap-2 text-[11px]">
                                      <span className="text-slate-600 truncate" title={subTag}>
                                        {subTag}
                                      </span>
                                      <span className="font-mono font-semibold text-navy shrink-0 tabular-nums">
                                        {cnt.toLocaleString()}
                                      </span>
                                    </div>
                                  ))}
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
});
