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
  Search,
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

interface EnrichedPageRow extends PageMetricItem {
  shortName: string;
  tag_dt: number;
  tag_lo: number;
  tag_b2c: number;
  tag_other: number;
}

const truncateLabel = (name: string, maxLen = 20) =>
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
  const [search, setSearch] = useState('');
  const [showAllBars, setShowAllBars] = useState(false);
  const [hoveredPage, setHoveredPage] = useState<string | null>(null);
  const [expandedPages, setExpandedPages] = useState<Set<string>>(() => new Set());
  const [hiddenLeadSeries, setHiddenLeadSeries] = useState<Set<string>>(() => new Set());
  const [hiddenTagSeries, setHiddenTagSeries] = useState<Set<string>>(() => new Set());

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
      shortName: truncateLabel(pg.page_id, 20),
      tag_dt: pg.tag_stats?.['Đào tạo'] || 0,
      tag_lo: pg.tag_stats?.['Lead Other'] || 0,
      tag_b2c: pg.tag_stats?.['B2C'] || 0,
      tag_other: pg.tag_stats?.['Other'] || 0,
    }));
  }, [pages]);

  const filteredPages = useMemo(() => {
    const q = search.trim().toLowerCase();
    const list = q
      ? enrichedPages.filter((p) => p.page_id.toLowerCase().includes(q))
      : [...enrichedPages];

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
  }, [enrichedPages, search, sortBy]);

  const maxTotal = useMemo(
    () => Math.max(1, ...filteredPages.map((p) => p.total_leads)),
    [filteredPages]
  );

  const chartPages = useMemo(
    () => (showAllBars ? filteredPages : filteredPages.slice(0, 12)),
    [filteredPages, showAllBars]
  );

  const activeSeriesList = SERIES_META[mode];
  const hiddenSet = mode === 'leads' ? hiddenLeadSeries : hiddenTagSeries;

  const toggleSeries = (key: string) => {
    const setter = mode === 'leads' ? setHiddenLeadSeries : setHiddenTagSeries;
    setter((prev) => {
      const next = new Set(prev);
      if (next.has(key)) {
        next.delete(key);
      } else {
        const visibleCount = activeSeriesList.length - prev.size;
        if (visibleCount <= 1) return prev; // giữ tối thiểu 1 chuỗi dữ liệu
        next.add(key);
      }
      return next;
    });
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

  const chartHeight = Math.max(260, chartPages.length * 40 + 36);

  return (
    <section
      aria-label="Hiệu suất và phân loại Tag theo từng Page"
      className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4"
    >
      {/* Controls Header */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="text-[15px] font-semibold tracking-[-0.01em] text-navy">
              Hiệu suất &amp; Phân loại Tag theo từng Page
            </h3>
            <span className="px-2 py-0.5 rounded-full text-[11px] font-mono font-semibold bg-eztech-light text-eztech border border-eztech-border tabular-nums">
              {filteredPages.length === enrichedPages.length
                ? `${enrichedPages.length} page`
                : `${filteredPages.length}/${enrichedPages.length} page`}
            </span>
          </div>
          <p className="text-xs text-slate-500 mt-0.5">
            Di chuột để đối chiếu giữa biểu đồ &amp; danh sách • Nhấn vào Page để lọc toàn trang
          </p>
        </div>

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
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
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
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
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

          {/* Compact Search */}
          <div className="relative min-w-[170px] flex-1 sm:flex-initial">
            <Search
              className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
              aria-hidden="true"
            />
            <input
              type="text"
              aria-label="Tìm kiếm tên Page"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Tìm tên page..."
              className="w-full pl-8 pr-7 py-1.5 text-xs bg-slate-50 text-navy placeholder:text-slate-400 border border-slate-200/90 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech"
            />
            {search && (
              <button
                type="button"
                aria-label="Xoá tìm kiếm page"
                onClick={() => setSearch('')}
                className="p-0.5 text-slate-400 hover:text-navy absolute right-2 top-1/2 -translate-y-1/2 cursor-pointer"
              >
                <X className="w-3 h-3" aria-hidden="true" />
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Interactive Legend Series Toggles */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-100">
        <div className="flex flex-wrap items-center gap-1.5">
          {activeSeriesList.map((s) => {
            const isHidden = hiddenSet.has(s.key);
            return (
              <button
                key={s.key}
                type="button"
                aria-pressed={!isHidden}
                onClick={() => toggleSeries(s.key)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border transition-all cursor-pointer active:scale-[0.97] ${
                  isHidden
                    ? 'bg-slate-50 text-slate-400 border-slate-200/70 line-through opacity-70'
                    : 'bg-white text-slate-600 border-slate-200 hover:border-eztech-border hover:text-navy shadow-xs'
                }`}
                title={isHidden ? `Hiện chuỗi ${s.label}` : `Ẩn chuỗi ${s.label}`}
              >
                <span
                  className="w-2 h-2 rounded-full shrink-0 transition-opacity"
                  style={{ backgroundColor: s.color, opacity: isHidden ? 0.35 : 1 }}
                />
                <span>{s.label}</span>
              </button>
            );
          })}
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
      {filteredPages.length === 0 ? (
        <div className="flex flex-col items-center justify-center py-12 text-slate-400 text-xs gap-2">
          <p>{search ? `Không tìm thấy page nào khớp "${search}"` : 'Chưa có dữ liệu theo từng page trong kỳ này'}</p>
          {search && (
            <button
              type="button"
              onClick={() => setSearch('')}
              className="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-navy font-medium cursor-pointer"
            >
              Xoá từ khoá tìm kiếm
            </button>
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
          {/* Left: Interactive Horizontal BarChart */}
          <div className="xl:col-span-6 min-w-0">
            <div className="max-h-[480px] overflow-y-auto pr-1 custom-scrollbar">
              <ResponsiveContainer width="100%" height={chartHeight}>
                <BarChart
                  data={chartPages}
                  layout="vertical"
                  margin={{ top: 4, right: 16, left: 6, bottom: 4 }}
                  barSize={mode === 'leads' ? 12 : 16}
                  barGap={3}
                  onMouseMove={(state: any) => {
                    const pg = state?.activePayload?.[0]?.payload?.page_id;
                    if (pg) setHoveredPage(String(pg));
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
                    width={132}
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
                    if (hiddenSet.has(series.key)) return null;
                    return (
                      <Bar
                        key={series.key}
                        dataKey={series.key}
                        name={series.label}
                        stackId={series.stackId}
                        fill={series.color}
                        radius={series.stackId ? [0, 3, 3, 0] : [0, 3, 3, 0]}
                        animationDuration={450}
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

            {filteredPages.length > 12 && (
              <div className="mt-2 pt-2 border-t border-slate-100 flex justify-center">
                <button
                  type="button"
                  onClick={() => setShowAllBars((prev) => !prev)}
                  className="inline-flex items-center gap-1 px-3 py-1 rounded-lg text-xs font-semibold text-eztech bg-eztech-light hover:bg-eztech-border/50 border border-eztech-border transition-colors cursor-pointer"
                >
                  {showAllBars ? 'Thu gọn Top 12' : `Xem tất cả (${filteredPages.length} page)`}
                  <ChevronDown
                    className={`w-3.5 h-3.5 transition-transform duration-200 ${showAllBars ? 'rotate-180' : ''}`}
                    aria-hidden="true"
                  />
                </button>
              </div>
            )}
          </div>

          {/* Right: Interactive Ranked List with Expandable Tag Drilldown */}
          <div className="xl:col-span-6 min-w-0 max-h-[480px] overflow-y-auto pr-1 space-y-2 custom-scrollbar">
            {filteredPages.map((pg, idx) => {
              const isSelected = selectedPageSet.has(pg.page_id);
              const isHovered = hoveredPage === pg.page_id;
              const isExpanded = expandedPages.has(pg.page_id);
              const progressPct = Math.max(2, (pg.total_leads / maxTotal) * 100);
              const tagTotal = Math.max(
                1,
                pg.tag_dt + pg.tag_lo + pg.tag_b2c + pg.tag_other
              );
              const sanitizedSub = sanitizeBreakdown
                ? sanitizeBreakdown(pg.tag_breakdown)
                : pg.tag_breakdown;

              return (
                <div
                  key={pg.page_id}
                  onMouseEnter={() => setHoveredPage(pg.page_id)}
                  onMouseLeave={() => setHoveredPage(null)}
                  className={`rounded-xl border transition-all duration-150 ${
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

                        {/* Proportional Total Progress Bar */}
                        <div className="h-1.5 w-full rounded-full bg-slate-100 overflow-hidden">
                          <div
                            className="h-full rounded-full transition-all duration-300 ease-out"
                            style={{
                              width: `${progressPct}%`,
                              background: isSelected
                                ? 'linear-gradient(90deg, #1E5BD6 0%, #FFC107 100%)'
                                : 'linear-gradient(90deg, #1E5BD6 0%, #5A8DEE 100%)',
                            }}
                          />
                        </div>

                        {/* Numeric KPI Row */}
                        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[11px] font-mono tabular-nums">
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                            <span className="text-slate-500">
                              Tổng <strong className="text-navy">{pg.total_leads.toLocaleString()}</strong>
                            </span>
                            <span className="text-slate-500">
                              Mới <strong className="text-eztech">{pg.new_leads.toLocaleString()}</strong>
                              {' / '}
                              Lại <strong className="text-navy">{pg.recontact_leads.toLocaleString()}</strong>
                            </span>
                            <span className="text-slate-500">
                              SĐT <strong className="text-gold-dark">{pg.phone_leads.toLocaleString()}</strong>
                            </span>
                          </div>
                          <span
                            className={`px-1.5 py-0.5 rounded-md border text-[10px] font-bold ${getRateBadgeClass(pg.phone_rate)}`}
                            title="Tỉ lệ SĐT mới / Lead mới"
                          >
                            {pg.phone_rate.toFixed(1)}%
                          </span>
                        </div>

                        {/* Inline 4-Segment Stacked Tag Composition Bar */}
                        <div
                          className="h-1.5 w-full rounded-full overflow-hidden flex bg-slate-100"
                          title={`Đào tạo: ${pg.tag_dt} • Lead Other: ${pg.tag_lo} • B2C: ${pg.tag_b2c} • Other: ${pg.tag_other}`}
                        >
                          {TAG_BUCKETS.map((bucket) => {
                            const val = pg.tag_stats?.[bucket] || 0;
                            if (val <= 0) return null;
                            const pctVal = (val / tagTotal) * 100;
                            return (
                              <span
                                key={bucket}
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
                        {isExpanded ? (
                          <ChevronDown className="w-4 h-4" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="w-4 h-4" aria-hidden="true" />
                        )}
                      </button>
                    </div>
                  </div>

                  {/* Expanded Tag Drilldown Drawer */}
                  {isExpanded && (
                    <div className="ez-tab-panel px-3 pb-3 pt-2 border-t border-slate-100 space-y-2.5">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {TAG_BUCKETS.map((bucket) => {
                          const cnt = pg.tag_stats?.[bucket] || 0;
                          const isTagSelected = selectedTagCategory === bucket;
                          const pctVal = pg.total_leads > 0 ? ((cnt / pg.total_leads) * 100).toFixed(1) : '0.0';
                          return (
                            <button
                              key={bucket}
                              type="button"
                              disabled={!onSelectTagCategory || cnt === 0}
                              onClick={() => {
                                if (!onSelectTagCategory) return;
                                onSelectTagCategory(isTagSelected ? null : bucket);
                              }}
                              className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg border text-[11px] font-medium transition-all ${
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
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
});
