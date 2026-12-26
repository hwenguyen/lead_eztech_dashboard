import React, { useId, useMemo, useRef, useState } from 'react';
import {
  Users,
  PhoneCall,
  Tags,
  Search,
  X,
  ChevronDown,
} from 'lucide-react';
import type { PageMetricItem } from '../services/api';

type MainTab = 'leads' | 'phones' | 'tags';
type LeadBarMode = 'type' | 'tag';
type LeadSortKey = 'total' | 'new' | 'recontact';
type PhoneSegment = 'all' | 'new' | 'recontact';
type PhoneSortKey = 'phones' | 'rate';
type TagSortKey = 'leads' | 'phones' | 'rate';
type TagViewMode = 'by_page' | 'by_tag';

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
type TagBucket = (typeof TAG_BUCKETS)[number];

const TAB_ITEMS: Array<{ id: MainTab; label: string; icon: React.ComponentType<{ className?: string }> }> = [
  { id: 'leads', label: 'Lead', icon: Users },
  { id: 'phones', label: 'SĐT', icon: PhoneCall },
  { id: 'tags', label: 'Bảng loại Tag', icon: Tags },
];

const NEW_LEAD_COLOR = '#1E5BD6';
const RECONTACT_COLOR = 'var(--ez-chart-navy)';
const NEW_PHONE_COLOR = '#F5B400';

const DEFAULT_TAG_COLORS: Record<TagBucket, string> = {
  'Đào tạo': 'var(--ez-chart-navy)',
  'Lead Other': '#1E5BD6',
  B2C: '#10B981',
  Other: '#F5B400',
};

const fmtPct = (part: number, total: number) =>
  total > 0 ? ((part / total) * 100).toFixed(1) : '0.0';

const hasAnyStats = (stats?: Record<string, number>) =>
  Boolean(stats && Object.values(stats).some((v) => v > 0));

const getRateBadgeClass = (rate: number) => {
  if (rate >= 35) return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  if (rate >= 20) return 'bg-gold-light text-gold-dark border-gold-border';
  return 'bg-slate-100 text-slate-600 border-slate-200';
};

interface HoverTooltipRow {
  label: string;
  value: string;
  color?: string;
}

interface HoverTooltipData {
  title: string;
  subtitle?: string;
  rows: HoverTooltipRow[];
  footer?: string;
  x: number;
  y: number;
}

interface AggregatedTagRow {
  key: string;
  bucket: TagBucket;
  tag: string;
  totalLeads: number;
  newLeads: number;
  recontactLeads: number;
  phones: number;
  hasSplit: boolean;
  hasPhones: boolean;
  pages: Array<{ pageId: string; leads: number }>;
}

export const PageBreakdownSection = React.memo(function PageBreakdownSection({
  pages,
  selectedPageId,
  onSelectPage,
  selectedTagCategory,
  onSelectTagCategory,
  colorMap,
  sanitizeBreakdown,
}: PageBreakdownSectionProps) {
  const baseId = useId();
  const tabRefs = useRef<Partial<Record<MainTab, HTMLButtonElement | null>>>({});

  const [activeTab, setActiveTab] = useState<MainTab>('leads');
  const [leadBarMode, setLeadBarMode] = useState<LeadBarMode>('type');
  const [leadTypeFilter, setLeadTypeFilter] = useState<'all' | 'new' | 'recontact'>('all');
  const [leadTagFilter, setLeadTagFilter] = useState<TagBucket | null>(null);
  const [leadSort, setLeadSort] = useState<LeadSortKey>('total');
  const [showAllLeadPages, setShowAllLeadPages] = useState(false);

  const [phoneSegment, setPhoneSegment] = useState<PhoneSegment>('all');
  const [phoneSort, setPhoneSort] = useState<PhoneSortKey>('phones');
  const [showAllPhonePages, setShowAllPhonePages] = useState(false);

  const [tagSearch, setTagSearch] = useState('');
  const [tagGroupFilter, setTagGroupFilter] = useState<'all' | TagBucket>('all');
  const [tagSort, setTagSort] = useState<TagSortKey>('leads');
  const [tagViewMode, setTagViewMode] = useState<TagViewMode>('by_page');
  const [collapsedTagPages, setCollapsedTagPages] = useState<Set<string>>(() => new Set());
  const [tooltip, setTooltip] = useState<HoverTooltipData | null>(null);

  const toggleTagPageCollapse = (pgId: string) => {
    setCollapsedTagPages((prev) => {
      const next = new Set(prev);
      if (next.has(pgId)) next.delete(pgId);
      else next.add(pgId);
      return next;
    });
  };

  const showTooltip = (e: React.MouseEvent, data: Omit<HoverTooltipData, 'x' | 'y'>) => {
    setTooltip({ ...data, x: e.clientX, y: e.clientY });
  };

  const moveTooltip = (e: React.MouseEvent) => {
    setTooltip((prev) => (prev ? { ...prev, x: e.clientX, y: e.clientY } : null));
  };

  const hideTooltip = () => setTooltip(null);

  const safePages = useMemo(() => pages ?? [], [pages]);

  const selectedPageSet = useMemo(() => {
    const tokens = selectedPageId
      ? selectedPageId.split(',').map((s) => s.trim()).filter(Boolean)
      : [];
    return new Set(tokens);
  }, [selectedPageId]);

  const getTagColor = (bucket: TagBucket) => colorMap[bucket] || DEFAULT_TAG_COLORS[bucket];

  // Aggregate per-bucket totals across all visible pages
  const bucketTotals = useMemo(() => {
    const totals: Record<
      TagBucket,
      {
        totalLeads: number;
        newLeads: number;
        recontactLeads: number;
        phones: number;
        newPhones: number;
        recontactPhones: number;
      }
    > = {
      'Đào tạo': { totalLeads: 0, newLeads: 0, recontactLeads: 0, phones: 0, newPhones: 0, recontactPhones: 0 },
      'Lead Other': { totalLeads: 0, newLeads: 0, recontactLeads: 0, phones: 0, newPhones: 0, recontactPhones: 0 },
      B2C: { totalLeads: 0, newLeads: 0, recontactLeads: 0, phones: 0, newPhones: 0, recontactPhones: 0 },
      Other: { totalLeads: 0, newLeads: 0, recontactLeads: 0, phones: 0, newPhones: 0, recontactPhones: 0 },
    };

    let hasLeadSplit = false;
    let hasPhoneBucketStats = false;

    for (const pg of safePages) {
      if (hasAnyStats(pg.new_tag_stats) || hasAnyStats(pg.recontact_tag_stats)) {
        hasLeadSplit = true;
      }
      if (
        hasAnyStats(pg.phone_tag_stats) ||
        hasAnyStats(pg.new_phone_tag_stats) ||
        hasAnyStats(pg.recontact_phone_tag_stats)
      ) {
        hasPhoneBucketStats = true;
      }
      for (const b of TAG_BUCKETS) {
        totals[b].totalLeads += pg.tag_stats?.[b] || 0;
        totals[b].newLeads += pg.new_tag_stats?.[b] || 0;
        totals[b].recontactLeads += pg.recontact_tag_stats?.[b] || 0;
        totals[b].phones += pg.phone_tag_stats?.[b] || 0;
        totals[b].newPhones += pg.new_phone_tag_stats?.[b] || 0;
        totals[b].recontactPhones += pg.recontact_phone_tag_stats?.[b] || 0;
      }
    }

    const totalLeadsAll = TAG_BUCKETS.reduce((s, b) => s + totals[b].totalLeads, 0);
    const totalPhonesAll = TAG_BUCKETS.reduce((s, b) => s + totals[b].phones, 0);
    const totalNewPhonesAll = TAG_BUCKETS.reduce((s, b) => s + totals[b].newPhones, 0);
    const totalRecontactPhonesAll = TAG_BUCKETS.reduce((s, b) => s + totals[b].recontactPhones, 0);

    return {
      byBucket: totals,
      hasLeadSplit,
      hasPhoneBucketStats,
      totalLeadsAll,
      totalPhonesAll,
      totalNewPhonesAll,
      totalRecontactPhonesAll,
    };
  }, [safePages]);

  // Tab 1: Sorted pages for Lead tab
  const getLeadPageMetric = useMemo(() => {
    return (pg: PageMetricItem) => {
      if (leadBarMode === 'tag' && leadTagFilter) {
        return pg.tag_stats?.[leadTagFilter] || 0;
      }
      if (leadTypeFilter === 'new') return pg.new_leads;
      if (leadTypeFilter === 'recontact') return pg.recontact_leads;
      return pg.total_leads;
    };
  }, [leadBarMode, leadTagFilter, leadTypeFilter]);

  const sortedLeadPages = useMemo(() => {
    const list = [...safePages];
    list.sort((a, b) => {
      if (leadBarMode === 'tag' && leadTagFilter) {
        return (b.tag_stats?.[leadTagFilter] || 0) - (a.tag_stats?.[leadTagFilter] || 0) || b.total_leads - a.total_leads;
      }
      if (leadSort === 'new') return b.new_leads - a.new_leads || b.total_leads - a.total_leads;
      if (leadSort === 'recontact') return b.recontact_leads - a.recontact_leads || b.total_leads - a.total_leads;
      return b.total_leads - a.total_leads || b.new_leads - a.new_leads;
    });
    return list;
  }, [safePages, leadSort, leadBarMode, leadTagFilter]);

  const maxLeadPageTotal = useMemo(
    () => Math.max(1, ...sortedLeadPages.map((pg) => getLeadPageMetric(pg))),
    [sortedLeadPages, getLeadPageMetric]
  );

  const visibleLeadPages = showAllLeadPages ? sortedLeadPages : sortedLeadPages.slice(0, 8);

  // Tab 2: Sorted pages for Phone tab
  const phoneRows = useMemo(() => {
    const rows = safePages.map((pg) => {
      const phones =
        phoneSegment === 'new'
          ? pg.new_phone_leads
          : phoneSegment === 'recontact'
          ? pg.recontact_phone_leads
          : pg.phone_leads;
      const denom =
        phoneSegment === 'new'
          ? pg.new_leads
          : phoneSegment === 'recontact'
          ? pg.recontact_leads
          : pg.total_leads;
      const rate =
        phoneSegment === 'new' && typeof pg.phone_rate === 'number'
          ? pg.phone_rate
          : denom > 0
          ? Number(((phones / denom) * 100).toFixed(1))
          : 0;
      return { pg, phones, denom, rate };
    });

    rows.sort((a, b) => {
      if (phoneSort === 'rate') return b.rate - a.rate || b.phones - a.phones;
      return b.phones - a.phones || b.rate - a.rate;
    });
    return rows;
  }, [safePages, phoneSegment, phoneSort]);

  const maxPhoneVal = useMemo(
    () => Math.max(1, ...phoneRows.map((r) => r.phones)),
    [phoneRows]
  );

  const visiblePhoneRows = showAllPhonePages ? phoneRows : phoneRows.slice(0, 8);

  // Tab 3: Aggregated Tag Dictionary rows across all pages
  const tagDictionaryRows = useMemo<AggregatedTagRow[]>(() => {
    const map = new Map<string, AggregatedTagRow>();
    const cleanMap = (raw?: Record<string, Record<string, number>>) =>
      sanitizeBreakdown ? sanitizeBreakdown(raw) : raw;

    for (const pg of safePages) {
      const totalBd = cleanMap(pg.tag_breakdown) || {};
      const newBd = cleanMap(pg.new_tag_breakdown) || {};
      const reBd = cleanMap(pg.recontact_tag_breakdown) || {};
      const phoneBd = cleanMap(pg.phone_tag_breakdown) || {};
      const pgHasSplit = Boolean(pg.new_tag_breakdown || pg.recontact_tag_breakdown);
      const pgHasPhones = Boolean(pg.phone_tag_breakdown);

      for (const bucket of TAG_BUCKETS) {
        const entries = totalBd[bucket] || {};
        for (const [tag, count] of Object.entries(entries)) {
          if (count <= 0) continue;
          const mapKey = `${bucket}::${tag}`;
          let row = map.get(mapKey);
          if (!row) {
            row = {
              key: mapKey,
              bucket,
              tag,
              totalLeads: 0,
              newLeads: 0,
              recontactLeads: 0,
              phones: 0,
              hasSplit: false,
              hasPhones: false,
              pages: [],
            };
            map.set(mapKey, row);
          }
          row.totalLeads += count;
          if (pgHasSplit) {
            row.hasSplit = true;
            row.newLeads += newBd[bucket]?.[tag] || 0;
            row.recontactLeads += reBd[bucket]?.[tag] || 0;
          }
          if (pgHasPhones) {
            row.hasPhones = true;
            row.phones += phoneBd[bucket]?.[tag] || 0;
          }
          row.pages.push({ pageId: pg.page_id, leads: count });
        }
      }
    }

    const q = tagSearch.trim().toLowerCase();
    const list = Array.from(map.values()).filter((row) => {
      if (tagGroupFilter !== 'all' && row.bucket !== tagGroupFilter) return false;
      if (q) {
        const matchTag = row.tag.toLowerCase().includes(q) || row.bucket.toLowerCase().includes(q);
        const matchPage = row.pages.some((p) => p.pageId.toLowerCase().includes(q));
        if (!matchTag && !matchPage) return false;
      }
      return true;
    });

    list.forEach((row) => row.pages.sort((a, b) => b.leads - a.leads));

    list.sort((a, b) => {
      if (tagSort === 'phones') return b.phones - a.phones || b.totalLeads - a.totalLeads;
      if (tagSort === 'rate') {
        const ra = a.totalLeads > 0 ? a.phones / a.totalLeads : 0;
        const rb = b.totalLeads > 0 ? b.phones / b.totalLeads : 0;
        return rb - ra || b.phones - a.phones;
      }
      return b.totalLeads - a.totalLeads || b.phones - a.phones;
    });

    return list;
  }, [safePages, sanitizeBreakdown, tagSearch, tagGroupFilter, tagSort]);

  // Tab 3 (Grouped by Page): Each Page with its filtered/sorted Tags
  const tagRowsByPage = useMemo(() => {
    const cleanMap = (raw?: Record<string, Record<string, number>>) =>
      sanitizeBreakdown ? sanitizeBreakdown(raw) : raw;
    const q = tagSearch.trim().toLowerCase();

    const groups = safePages
      .map((pg) => {
        const totalBd = cleanMap(pg.tag_breakdown) || {};
        const newBd = cleanMap(pg.new_tag_breakdown) || {};
        const reBd = cleanMap(pg.recontact_tag_breakdown) || {};
        const phoneBd = cleanMap(pg.phone_tag_breakdown) || {};
        const pgHasSplit = Boolean(pg.new_tag_breakdown || pg.recontact_tag_breakdown);
        const pgHasPhones = Boolean(pg.phone_tag_breakdown);
        const pageNameMatches = q ? pg.page_id.toLowerCase().includes(q) : true;

        const tags: Array<{
          key: string;
          bucket: TagBucket;
          tag: string;
          totalLeads: number;
          newLeads: number;
          recontactLeads: number;
          phones: number;
          hasSplit: boolean;
          hasPhones: boolean;
        }> = [];

        for (const bucket of TAG_BUCKETS) {
          if (tagGroupFilter !== 'all' && bucket !== tagGroupFilter) continue;
          const entries = totalBd[bucket] || {};
          for (const [tag, count] of Object.entries(entries)) {
            if (count <= 0) continue;
            if (q && !pageNameMatches) {
              const matchTag = tag.toLowerCase().includes(q) || bucket.toLowerCase().includes(q);
              if (!matchTag) continue;
            }
            tags.push({
              key: `${pg.page_id}::${bucket}::${tag}`,
              bucket,
              tag,
              totalLeads: count,
              newLeads: pgHasSplit ? newBd[bucket]?.[tag] || 0 : 0,
              recontactLeads: pgHasSplit ? reBd[bucket]?.[tag] || 0 : 0,
              phones: pgHasPhones ? phoneBd[bucket]?.[tag] || 0 : 0,
              hasSplit: pgHasSplit,
              hasPhones: pgHasPhones,
            });
          }
        }

        tags.sort((a, b) => {
          if (tagSort === 'phones') return b.phones - a.phones || b.totalLeads - a.totalLeads;
          if (tagSort === 'rate') {
            const ra = a.totalLeads > 0 ? a.phones / a.totalLeads : 0;
            const rb = b.totalLeads > 0 ? b.phones / b.totalLeads : 0;
            return rb - ra || b.phones - a.phones;
          }
          return b.totalLeads - a.totalLeads || b.phones - a.phones;
        });

        const totalLeads = tags.reduce((s, t) => s + t.totalLeads, 0);
        const newLeads = tags.reduce((s, t) => s + t.newLeads, 0);
        const recontactLeads = tags.reduce((s, t) => s + t.recontactLeads, 0);
        const phones = tags.reduce((s, t) => s + t.phones, 0);

        return {
          pageId: pg.page_id,
          tags,
          totalLeads,
          newLeads,
          recontactLeads,
          phones,
          hasSplit: pgHasSplit,
          hasPhones: pgHasPhones,
        };
      })
      .filter((g) => g.tags.length > 0);

    groups.sort((a, b) => {
      if (tagSort === 'phones') return b.phones - a.phones || b.totalLeads - a.totalLeads;
      if (tagSort === 'rate') {
        const ra = a.totalLeads > 0 ? a.phones / a.totalLeads : 0;
        const rb = b.totalLeads > 0 ? b.phones / b.totalLeads : 0;
        return rb - ra || b.phones - a.phones;
      }
      return b.totalLeads - a.totalLeads || b.phones - a.phones;
    });

    return groups;
  }, [safePages, sanitizeBreakdown, tagSearch, tagGroupFilter, tagSort]);

  const handleTabKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    const idx = TAB_ITEMS.findIndex((t) => t.id === activeTab);
    const nextIdx =
      e.key === 'ArrowRight'
        ? (idx + 1) % TAB_ITEMS.length
        : (idx - 1 + TAB_ITEMS.length) % TAB_ITEMS.length;
    const nextTab = TAB_ITEMS[nextIdx].id;
    setActiveTab(nextTab);
    tabRefs.current[nextTab]?.focus();
  };

  const phoneSegmentTotal =
    phoneSegment === 'new'
      ? bucketTotals.totalNewPhonesAll
      : phoneSegment === 'recontact'
      ? bucketTotals.totalRecontactPhonesAll
      : bucketTotals.totalPhonesAll;

  return (
    <section
      aria-label="Hiệu suất và phân loại Tag theo từng Page"
      className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4"
    >
      {/* Header Row: Title + 3-Tab Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-100">
        <div className="flex flex-wrap items-center gap-2.5 min-w-0">
          <h3 className="text-[15px] font-semibold tracking-[-0.01em] text-navy">
            Hiệu suất &amp; Phân loại Tag theo từng Page
          </h3>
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

        <div
          role="tablist"
          aria-label="Chế độ xem hiệu suất Page và Tag"
          onKeyDown={handleTabKeyDown}
          className="inline-flex items-center bg-slate-100 border border-slate-200/80 rounded-lg p-0.5 overflow-x-auto whitespace-nowrap"
        >
          {TAB_ITEMS.map(({ id, label, icon: Icon }) => {
            const isSelected = activeTab === id;
            return (
              <button
                key={id}
                ref={(el) => {
                  tabRefs.current[id] = el;
                }}
                id={`${baseId}-tab-${id}`}
                type="button"
                role="tab"
                aria-selected={isSelected}
                aria-controls={`${baseId}-panel-${id}`}
                tabIndex={isSelected ? 0 : -1}
                onClick={() => {
                  setActiveTab(id);
                  hideTooltip();
                }}
                className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-xs font-semibold transition-all duration-150 cursor-pointer shrink-0 ${
                  isSelected
                    ? 'bg-white text-navy shadow-sm'
                    : 'text-slate-500 hover:text-navy'
                }`}
              >
                <Icon className="w-3.5 h-3.5" aria-hidden="true" />
                <span>{label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {safePages.length === 0 ? (
        <div className="flex items-center justify-center py-12 text-slate-400 text-xs">
          Chưa có dữ liệu theo từng page trong kỳ này
        </div>
      ) : (
        <>
          {/* TAB 1: LEAD */}
          {activeTab === 'leads' && (
            <div
              id={`${baseId}-panel-leads`}
              role="tabpanel"
              aria-labelledby={`${baseId}-tab-leads`}
              className="grid grid-cols-1 lg:grid-cols-12 gap-5"
            >
              {/* Left: Lead by Page */}
              <div className="lg:col-span-7 min-w-0 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-navy">Theo Page</span>
                  <div className="flex flex-wrap items-center gap-2">
                    <div
                      role="group"
                      aria-label="Kiểu hiển thị thanh Lead theo Page"
                      className="inline-flex items-center bg-slate-100 border border-slate-200/80 rounded-lg p-0.5 text-[11px]"
                    >
                      <button
                        type="button"
                        aria-pressed={leadBarMode === 'type'}
                        onClick={() => setLeadBarMode('type')}
                        className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                          leadBarMode === 'type' ? 'bg-white text-navy font-semibold shadow-sm' : 'text-slate-500 hover:text-navy'
                        }`}
                      >
                        Lead Mới / Lead Contact Lại
                      </button>
                      <button
                        type="button"
                        aria-pressed={leadBarMode === 'tag'}
                        onClick={() => setLeadBarMode('tag')}
                        className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                          leadBarMode === 'tag' ? 'bg-white text-navy font-semibold shadow-sm' : 'text-slate-500 hover:text-navy'
                        }`}
                      >
                        Theo Tag
                      </button>
                    </div>
                    <select
                      aria-label="Sắp xếp Lead theo Page"
                      value={leadSort}
                      onChange={(e) => {
                        const val = e.target.value as LeadSortKey;
                        setLeadSort(val);
                        if (leadBarMode === 'type') {
                          setLeadTypeFilter(val === 'total' ? 'all' : val);
                        }
                      }}
                      className="px-2 py-1 text-[11px] font-medium bg-white text-navy border border-slate-200/90 rounded-lg hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech cursor-pointer"
                    >
                      <option value="total">Tổng Lead</option>
                      <option value="new">Lead Mới</option>
                      <option value="recontact">Lead Contact Lại</option>
                    </select>
                  </div>
                </div>

                {/* Clickable Legend Filters */}
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  {leadBarMode === 'type' ? (
                    <>
                      <button
                        type="button"
                        aria-pressed={leadTypeFilter === 'new'}
                        onClick={() => {
                          const next = leadTypeFilter === 'new' ? 'all' : 'new';
                          setLeadTypeFilter(next);
                          setLeadSort(next === 'all' ? 'total' : next);
                        }}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border font-medium transition-colors cursor-pointer ${
                          leadTypeFilter === 'new'
                            ? 'bg-eztech-light border-eztech-border text-eztech font-semibold'
                            : leadTypeFilter === 'recontact'
                            ? 'bg-transparent border-slate-200/70 text-slate-400 hover:text-navy opacity-60 hover:opacity-100'
                            : 'bg-slate-50 border-slate-200/80 text-slate-600 hover:text-navy hover:border-slate-300'
                        }`}
                      >
                        <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: NEW_LEAD_COLOR }} aria-hidden="true" />
                        Lead mới
                      </button>
                      <button
                        type="button"
                        aria-pressed={leadTypeFilter === 'recontact'}
                        onClick={() => {
                          const next = leadTypeFilter === 'recontact' ? 'all' : 'recontact';
                          setLeadTypeFilter(next);
                          setLeadSort(next === 'all' ? 'total' : next);
                        }}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border font-medium transition-colors cursor-pointer ${
                          leadTypeFilter === 'recontact'
                            ? 'bg-eztech-light border-eztech-border text-eztech font-semibold'
                            : leadTypeFilter === 'new'
                            ? 'bg-transparent border-slate-200/70 text-slate-400 hover:text-navy opacity-60 hover:opacity-100'
                            : 'bg-slate-50 border-slate-200/80 text-slate-600 hover:text-navy hover:border-slate-300'
                        }`}
                      >
                        <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: RECONTACT_COLOR }} aria-hidden="true" />
                        Contact lại
                      </button>
                      {leadTypeFilter !== 'all' && (
                        <button
                          type="button"
                          onClick={() => {
                            setLeadTypeFilter('all');
                            setLeadSort('total');
                          }}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-full text-slate-400 hover:text-navy transition-colors cursor-pointer"
                        >
                          <X className="w-3 h-3" aria-hidden="true" />
                          Hiện cả 2
                        </button>
                      )}
                    </>
                  ) : (
                    <>
                      {TAG_BUCKETS.map((b) => {
                        const isTagActive = leadTagFilter === b;
                        const isDimmed = leadTagFilter !== null && !isTagActive;
                        return (
                          <button
                            key={b}
                            type="button"
                            aria-pressed={isTagActive}
                            onClick={() => setLeadTagFilter(isTagActive ? null : b)}
                            className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border font-medium transition-colors cursor-pointer ${
                              isTagActive
                                ? 'bg-eztech-light border-eztech-border text-eztech font-semibold'
                                : isDimmed
                                ? 'bg-transparent border-slate-200/70 text-slate-400 hover:text-navy opacity-60 hover:opacity-100'
                                : 'bg-slate-50 border-slate-200/80 text-slate-600 hover:text-navy hover:border-slate-300'
                            }`}
                          >
                            <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: getTagColor(b) }} aria-hidden="true" />
                            {b}
                          </button>
                        );
                      })}
                      {leadTagFilter !== null && (
                        <button
                          type="button"
                          onClick={() => setLeadTagFilter(null)}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-full text-slate-400 hover:text-navy transition-colors cursor-pointer"
                        >
                          <X className="w-3 h-3" aria-hidden="true" />
                          Tất cả
                        </button>
                      )}
                    </>
                  )}
                </div>

                {/* Horizontal Stacked Bars */}
                <div className="space-y-1.5">
                  {visibleLeadPages.map((pg) => {
                    const isSelected = selectedPageSet.has(pg.page_id);
                    const topBucket = TAG_BUCKETS.reduce(
                      (best, b) =>
                        (pg.tag_stats?.[b] || 0) > (pg.tag_stats?.[best] || 0) ? b : best,
                      TAG_BUCKETS[0]
                    );
                    const topBucketCount = pg.tag_stats?.[topBucket] || 0;

                    return (
                      <button
                        key={pg.page_id}
                        type="button"
                        aria-pressed={isSelected}
                        onClick={() => onSelectPage(pg.page_id)}
                        onMouseEnter={(e) =>
                          showTooltip(e, {
                            title: pg.page_id,
                            subtitle: `Tổng Lead: ${pg.total_leads.toLocaleString()}`,
                            rows: [
                              {
                                label: 'Lead mới',
                                value: `${pg.new_leads.toLocaleString()} (${fmtPct(pg.new_leads, pg.total_leads)}%)`,
                                color: NEW_LEAD_COLOR,
                              },
                              {
                                label: 'Contact lại',
                                value: `${pg.recontact_leads.toLocaleString()} (${fmtPct(pg.recontact_leads, pg.total_leads)}%)`,
                                color: RECONTACT_COLOR,
                              },
                              ...TAG_BUCKETS.map((b) => ({
                                label: b,
                                value: `${(pg.tag_stats?.[b] || 0).toLocaleString()} (${fmtPct(pg.tag_stats?.[b] || 0, pg.total_leads)}%)`,
                                color: getTagColor(b),
                              })),
                            ],
                            footer: isSelected ? 'Nhấn lại để bỏ lọc page' : 'Nhấn để lọc theo page này',
                          })
                        }
                        onMouseMove={moveTooltip}
                        onMouseLeave={hideTooltip}
                        className={`w-full text-left px-2.5 py-2 rounded-lg border transition-colors cursor-pointer ${
                          isSelected
                            ? 'bg-eztech-light border-eztech-border'
                            : 'bg-white border-transparent hover:bg-slate-50 hover:border-slate-200/80'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-3 text-xs mb-1.5">
                          <span className="font-medium text-navy truncate min-w-0" title={pg.page_id}>
                            {pg.page_id}
                          </span>
                          <div className="flex items-center gap-2 shrink-0 tabular-nums">
                            <span className="font-semibold text-navy">
                              {getLeadPageMetric(pg).toLocaleString()}
                            </span>
                            <span className="text-[11px] text-slate-400">
                              {leadBarMode === 'type'
                                ? leadTypeFilter === 'new'
                                  ? `${fmtPct(pg.new_leads, pg.total_leads)}% tổng`
                                  : leadTypeFilter === 'recontact'
                                  ? `${fmtPct(pg.recontact_leads, pg.total_leads)}% tổng`
                                  : `Mới ${pg.new_leads.toLocaleString()} • Lại ${pg.recontact_leads.toLocaleString()}`
                                : leadTagFilter
                                ? `${fmtPct(pg.tag_stats?.[leadTagFilter] || 0, pg.total_leads)}% tổng`
                                : topBucketCount > 0
                                ? `${topBucket} ${topBucketCount.toLocaleString()}`
                                : '—'}
                            </span>
                          </div>
                        </div>

                        <div className="w-full h-2 rounded-full bg-slate-100 overflow-hidden flex gap-px">
                          {leadBarMode === 'type' ? (
                            <>
                              {leadTypeFilter !== 'recontact' && pg.new_leads > 0 && (
                                <span
                                  className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                  style={{
                                    width: `${(pg.new_leads / maxLeadPageTotal) * 100}%`,
                                    backgroundColor: NEW_LEAD_COLOR,
                                  }}
                                />
                              )}
                              {leadTypeFilter !== 'new' && pg.recontact_leads > 0 && (
                                <span
                                  className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                  style={{
                                    width: `${(pg.recontact_leads / maxLeadPageTotal) * 100}%`,
                                    backgroundColor: RECONTACT_COLOR,
                                  }}
                                />
                              )}
                            </>
                          ) : (
                            TAG_BUCKETS.map((b) => {
                              if (leadTagFilter && leadTagFilter !== b) return null;
                              const val = pg.tag_stats?.[b] || 0;
                              if (val <= 0) return null;
                              return (
                                <span
                                  key={b}
                                  className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                  style={{
                                    width: `${(val / maxLeadPageTotal) * 100}%`,
                                    backgroundColor: getTagColor(b),
                                  }}
                                />
                              );
                            })
                          )}
                        </div>
                      </button>
                    );
                  })}
                </div>

                {sortedLeadPages.length > 8 && (
                  <div className="pt-1">
                    <button
                      type="button"
                      onClick={() => setShowAllLeadPages((prev) => !prev)}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold text-eztech hover:bg-eztech-light transition-colors cursor-pointer"
                    >
                      {showAllLeadPages ? 'Thu gọn' : `Xem tất cả (${sortedLeadPages.length})`}
                      <ChevronDown
                        className={`w-3.5 h-3.5 transition-transform duration-200 motion-reduce:transition-none ${
                          showAllLeadPages ? 'rotate-180' : ''
                        }`}
                        aria-hidden="true"
                      />
                    </button>
                  </div>
                )}
              </div>

              {/* Right: Lead by Tag Group */}
              <div className="lg:col-span-5 min-w-0 lg:border-l lg:border-slate-100 lg:pl-5 space-y-3">
                {(() => {
                  const scopedRightTotal =
                    bucketTotals.hasLeadSplit && leadTypeFilter === 'new'
                      ? TAG_BUCKETS.reduce((s, b) => s + bucketTotals.byBucket[b].newLeads, 0)
                      : bucketTotals.hasLeadSplit && leadTypeFilter === 'recontact'
                      ? TAG_BUCKETS.reduce((s, b) => s + bucketTotals.byBucket[b].recontactLeads, 0)
                      : bucketTotals.totalLeadsAll;
                  const barBase = Math.max(1, scopedRightTotal);

                  return (
                    <>
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-navy">
                          {bucketTotals.hasLeadSplit && leadTypeFilter === 'new'
                            ? 'Theo nhóm Tag (Lead mới)'
                            : bucketTotals.hasLeadSplit && leadTypeFilter === 'recontact'
                            ? 'Theo nhóm Tag (Contact lại)'
                            : 'Theo nhóm Tag'}
                        </span>
                        <span className="text-[11px] text-slate-400 tabular-nums">
                          {scopedRightTotal.toLocaleString()} lead
                        </span>
                      </div>

                      <div className="space-y-2.5">
                        {TAG_BUCKETS.map((bucket) => {
                          const stats = bucketTotals.byBucket[bucket];
                          const isSelected = selectedTagCategory === bucket;
                          const color = getTagColor(bucket);
                          const shownCount =
                            bucketTotals.hasLeadSplit && leadTypeFilter === 'new'
                              ? stats.newLeads
                              : bucketTotals.hasLeadSplit && leadTypeFilter === 'recontact'
                              ? stats.recontactLeads
                              : stats.totalLeads;
                          const totalShare = fmtPct(shownCount, scopedRightTotal);

                          return (
                            <button
                              key={bucket}
                              type="button"
                              disabled={!onSelectTagCategory}
                              aria-pressed={onSelectTagCategory ? isSelected : undefined}
                              onClick={() => {
                                if (!onSelectTagCategory) return;
                                onSelectTagCategory(isSelected ? null : bucket);
                              }}
                              className={`w-full text-left p-3 rounded-xl border transition-colors ${
                                onSelectTagCategory ? 'cursor-pointer' : 'cursor-default'
                              } ${
                                isSelected
                                  ? 'bg-eztech-light border-eztech-border'
                                  : 'bg-slate-50 border-slate-200/70 hover:border-slate-300'
                              }`}
                            >
                              <div className="flex items-center justify-between gap-2 text-xs mb-1.5">
                                <span className="inline-flex items-center gap-2 font-medium text-navy">
                                  <span
                                    className="w-2.5 h-2.5 rounded-full shrink-0"
                                    style={{ backgroundColor: color }}
                                    aria-hidden="true"
                                  />
                                  {bucket}
                                </span>
                                <span className="tabular-nums font-semibold text-navy">
                                  {shownCount.toLocaleString()}{' '}
                                  <span className="font-normal text-slate-400">({totalShare}%)</span>
                                </span>
                              </div>

                              <div className="w-full h-1.5 rounded-full bg-slate-200 overflow-hidden flex">
                                {bucketTotals.hasLeadSplit && leadTypeFilter === 'all' ? (
                                  <>
                                    {stats.newLeads > 0 && (
                                      <span
                                        className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                        style={{
                                          width: `${(stats.newLeads / barBase) * 100}%`,
                                          backgroundColor: color,
                                        }}
                                      />
                                    )}
                                    {stats.recontactLeads > 0 && (
                                      <span
                                        className="h-full opacity-40 transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                        style={{
                                          width: `${(stats.recontactLeads / barBase) * 100}%`,
                                          backgroundColor: color,
                                        }}
                                      />
                                    )}
                                  </>
                                ) : (
                                  shownCount > 0 && (
                                    <span
                                      className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                      style={{
                                        width: `${(shownCount / barBase) * 100}%`,
                                        backgroundColor: color,
                                      }}
                                    />
                                  )
                                )}
                              </div>

                              {bucketTotals.hasLeadSplit && (
                                <div className="mt-1.5 text-[11px] text-slate-500 tabular-nums">
                                  Mới <strong className="text-navy font-semibold">{stats.newLeads.toLocaleString()}</strong>
                                  {' • '}
                                  Contact lại <strong className="text-navy font-semibold">{stats.recontactLeads.toLocaleString()}</strong>
                                </div>
                              )}
                            </button>
                          );
                        })}
                      </div>
                    </>
                  );
                })()}
              </div>
            </div>
          )}

          {/* TAB 2: SĐT */}
          {activeTab === 'phones' && (
            <div
              id={`${baseId}-panel-phones`}
              role="tabpanel"
              aria-labelledby={`${baseId}-tab-phones`}
              className="space-y-4"
            >
              {/* Sub-filter toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[11px] font-medium text-slate-500">Phân loại:</span>
                  <div
                    role="group"
                    aria-label="Phân loại SĐT theo loại Lead"
                    className="inline-flex items-center bg-slate-100 border border-slate-200/80 rounded-lg p-0.5 text-[11px]"
                  >
                    {(
                      [
                        { id: 'all', label: 'Tất cả' },
                        { id: 'new', label: 'Tạo mới' },
                        { id: 'recontact', label: 'Contact lại' },
                      ] as const
                    ).map((seg) => (
                      <button
                        key={seg.id}
                        type="button"
                        aria-pressed={phoneSegment === seg.id}
                        onClick={() => setPhoneSegment(seg.id)}
                        className={`px-2.5 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                          phoneSegment === seg.id
                            ? 'bg-white text-navy font-semibold shadow-sm'
                            : 'text-slate-500 hover:text-navy'
                        }`}
                      >
                        {seg.label}
                      </button>
                    ))}
                  </div>
                </div>

                <select
                  aria-label="Sắp xếp SĐT theo Page"
                  value={phoneSort}
                  onChange={(e) => setPhoneSort(e.target.value as PhoneSortKey)}
                  className="px-2 py-1 text-[11px] font-medium bg-white text-navy border border-slate-200/90 rounded-lg hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech cursor-pointer"
                >
                  <option value="phones">Số SĐT</option>
                  <option value="rate">Tỉ lệ SĐT %</option>
                </select>
              </div>

              <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
                {/* Left: Phone by Page */}
                <div className="lg:col-span-7 min-w-0 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-navy">SĐT theo Page</span>
                    {phoneSegment === 'all' && (
                      <div className="flex items-center gap-3 text-[11px] text-slate-500">
                        <span className="inline-flex items-center gap-1.5">
                          <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: NEW_PHONE_COLOR }} aria-hidden="true" />
                          SĐT mới
                        </span>
                        <span className="inline-flex items-center gap-1.5">
                          <span className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: RECONTACT_COLOR }} aria-hidden="true" />
                          SĐT contact lại
                        </span>
                      </div>
                    )}
                  </div>

                  <div className="space-y-1.5">
                    {visiblePhoneRows.map(({ pg, phones, rate }) => {
                      const isSelected = selectedPageSet.has(pg.page_id);
                      return (
                        <button
                          key={pg.page_id}
                          type="button"
                          aria-pressed={isSelected}
                          onClick={() => onSelectPage(pg.page_id)}
                          onMouseEnter={(e) =>
                            showTooltip(e, {
                              title: pg.page_id,
                              subtitle: `SĐT thu được: ${phones.toLocaleString()} (${rate.toFixed(1)}%)`,
                              rows: [
                                {
                                  label: 'SĐT mới',
                                  value: `${pg.new_phone_leads.toLocaleString()} (${fmtPct(pg.new_phone_leads, pg.new_leads)}%)`,
                                  color: NEW_PHONE_COLOR,
                                },
                                {
                                  label: 'SĐT contact lại',
                                  value: `${pg.recontact_phone_leads.toLocaleString()} (${fmtPct(pg.recontact_phone_leads, pg.recontact_leads)}%)`,
                                  color: RECONTACT_COLOR,
                                },
                                ...TAG_BUCKETS.map((b) => {
                                  const bPhones =
                                    phoneSegment === 'new'
                                      ? pg.new_phone_tag_stats?.[b] || 0
                                      : phoneSegment === 'recontact'
                                      ? pg.recontact_phone_tag_stats?.[b] || 0
                                      : pg.phone_tag_stats?.[b] || 0;
                                  return {
                                    label: b,
                                    value: `${bPhones.toLocaleString()} SĐT`,
                                    color: getTagColor(b),
                                  };
                                }),
                              ],
                              footer: isSelected ? 'Nhấn lại để bỏ lọc page' : 'Nhấn để lọc theo page này',
                            })
                          }
                          onMouseMove={moveTooltip}
                          onMouseLeave={hideTooltip}
                          className={`w-full text-left px-2.5 py-2 rounded-lg border transition-colors cursor-pointer ${
                            isSelected
                              ? 'bg-eztech-light border-eztech-border'
                              : 'bg-white border-transparent hover:bg-slate-50 hover:border-slate-200/80'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-3 text-xs mb-1.5">
                            <span className="font-medium text-navy truncate min-w-0" title={pg.page_id}>
                              {pg.page_id}
                            </span>
                            <div className="flex items-center gap-2 shrink-0 tabular-nums">
                              <span className="font-semibold text-navy">
                                {phones.toLocaleString()} SĐT
                              </span>
                              <span
                                className={`px-1.5 py-0.5 rounded-md border text-[11px] font-semibold ${getRateBadgeClass(rate)}`}
                              >
                                {rate.toFixed(1)}%
                              </span>
                            </div>
                          </div>

                          <div className="w-full h-2 rounded-full bg-slate-100 overflow-hidden flex gap-px">
                            {phoneSegment === 'all' ? (
                              <>
                                {pg.new_phone_leads > 0 && (
                                  <span
                                    className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                    style={{
                                      width: `${(pg.new_phone_leads / maxPhoneVal) * 100}%`,
                                      backgroundColor: NEW_PHONE_COLOR,
                                    }}
                                  />
                                )}
                                {pg.recontact_phone_leads > 0 && (
                                  <span
                                    className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                    style={{
                                      width: `${(pg.recontact_phone_leads / maxPhoneVal) * 100}%`,
                                      backgroundColor: RECONTACT_COLOR,
                                    }}
                                  />
                                )}
                              </>
                            ) : (
                              phones > 0 && (
                                <span
                                  className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                  style={{
                                    width: `${(phones / maxPhoneVal) * 100}%`,
                                    backgroundColor: phoneSegment === 'new' ? NEW_PHONE_COLOR : RECONTACT_COLOR,
                                  }}
                                />
                              )
                            )}
                          </div>
                        </button>
                      );
                    })}
                  </div>

                  {phoneRows.length > 8 && (
                    <div className="pt-1">
                      <button
                        type="button"
                        onClick={() => setShowAllPhonePages((prev) => !prev)}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold text-eztech hover:bg-eztech-light transition-colors cursor-pointer"
                      >
                        {showAllPhonePages ? 'Thu gọn' : `Xem tất cả (${phoneRows.length})`}
                        <ChevronDown
                          className={`w-3.5 h-3.5 transition-transform duration-200 motion-reduce:transition-none ${
                            showAllPhonePages ? 'rotate-180' : ''
                          }`}
                          aria-hidden="true"
                        />
                      </button>
                    </div>
                  )}
                </div>

                {/* Right: Phone by Tag Group */}
                <div className="lg:col-span-5 min-w-0 lg:border-l lg:border-slate-100 lg:pl-5 space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-navy">SĐT theo nhóm Tag</span>
                    <span className="text-[11px] text-slate-400 tabular-nums">
                      {bucketTotals.hasPhoneBucketStats ? `${phoneSegmentTotal.toLocaleString()} SĐT` : '—'}
                    </span>
                  </div>

                  {!bucketTotals.hasPhoneBucketStats ? (
                    <div className="p-4 rounded-xl bg-slate-50 border border-slate-200/70 text-xs text-slate-500">
                      Chưa có dữ liệu SĐT theo từng nhóm Tag từ máy chủ.
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {TAG_BUCKETS.map((bucket) => {
                        const stats = bucketTotals.byBucket[bucket];
                        const isSelected = selectedTagCategory === bucket;
                        const color = getTagColor(bucket);

                        const shownPhones =
                          phoneSegment === 'new'
                            ? stats.newPhones
                            : phoneSegment === 'recontact'
                            ? stats.recontactPhones
                            : stats.phones;
                        const shownLeads =
                          phoneSegment === 'new'
                            ? stats.newLeads
                            : phoneSegment === 'recontact'
                            ? stats.recontactLeads
                            : stats.totalLeads;
                        const rateNum = shownLeads > 0 ? (shownPhones / shownLeads) * 100 : 0;
                        const barPct = phoneSegmentTotal > 0 ? (shownPhones / phoneSegmentTotal) * 100 : 0;

                        return (
                          <button
                            key={bucket}
                            type="button"
                            disabled={!onSelectTagCategory}
                            aria-pressed={onSelectTagCategory ? isSelected : undefined}
                            onClick={() => {
                              if (!onSelectTagCategory) return;
                              onSelectTagCategory(isSelected ? null : bucket);
                            }}
                            className={`w-full text-left p-3 rounded-xl border transition-colors ${
                              onSelectTagCategory ? 'cursor-pointer' : 'cursor-default'
                            } ${
                              isSelected
                                ? 'bg-eztech-light border-eztech-border'
                                : 'bg-slate-50 border-slate-200/70 hover:border-slate-300'
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2 text-xs mb-1.5">
                              <span className="inline-flex items-center gap-2 font-medium text-navy">
                                <span
                                  className="w-2.5 h-2.5 rounded-full shrink-0"
                                  style={{ backgroundColor: color }}
                                  aria-hidden="true"
                                />
                                {bucket}
                              </span>
                              <div className="flex items-center gap-1.5 tabular-nums">
                                <span className="font-semibold text-navy">
                                  {shownPhones.toLocaleString()} SĐT
                                </span>
                                <span
                                  className={`px-1.5 py-0.5 rounded-md border text-[11px] font-semibold ${getRateBadgeClass(rateNum)}`}
                                >
                                  {rateNum.toFixed(1)}%
                                </span>
                              </div>
                            </div>

                            <div className="w-full h-1.5 rounded-full bg-slate-200 overflow-hidden">
                              <div
                                className="h-full transition-[width] duration-300 ease-out motion-reduce:transition-none"
                                style={{
                                  width: `${barPct}%`,
                                  backgroundColor: color,
                                }}
                              />
                            </div>

                            <div className="mt-1.5 text-[11px] text-slate-500 tabular-nums">
                              Mới <strong className="text-navy font-semibold">{stats.newPhones.toLocaleString()}</strong>
                              {bucketTotals.hasLeadSplit ? ` (${fmtPct(stats.newPhones, stats.newLeads)}%)` : ''}
                              {' • '}
                              Lại <strong className="text-navy font-semibold">{stats.recontactPhones.toLocaleString()}</strong>
                              {bucketTotals.hasLeadSplit ? ` (${fmtPct(stats.recontactPhones, stats.recontactLeads)}%)` : ''}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}

          {/* TAB 3: BẢNG LOẠI TAG */}
          {activeTab === 'tags' && (
            <div
              id={`${baseId}-panel-tags`}
              role="tabpanel"
              aria-labelledby={`${baseId}-tab-tags`}
              className="space-y-3"
            >
              {/* Compact 1-row Toolbar */}
              <div className="flex flex-wrap items-center justify-between gap-2.5">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <div className="relative">
                    <Search
                      className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                      aria-hidden="true"
                    />
                    <input
                      type="text"
                      aria-label="Tìm tên tag hoặc page"
                      value={tagSearch}
                      onChange={(e) => setTagSearch(e.target.value)}
                      placeholder="Tìm tên tag hoặc page..."
                      className="pl-8 pr-7 py-1.5 text-xs bg-white text-navy border border-slate-200/90 rounded-lg placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech w-52 sm:w-60"
                    />
                    {tagSearch && (
                      <button
                        type="button"
                        aria-label="Xóa từ khóa tìm kiếm"
                        onClick={() => setTagSearch('')}
                        className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-navy cursor-pointer"
                      >
                        <X className="w-3.5 h-3.5" aria-hidden="true" />
                      </button>
                    )}
                  </div>

                  <div
                    role="group"
                    aria-label="Lọc theo nhóm Tag"
                    className="flex flex-wrap items-center gap-1"
                  >
                    {(['all', ...TAG_BUCKETS] as const).map((g) => {
                      const isPressed = tagGroupFilter === g;
                      return (
                        <button
                          key={g}
                          type="button"
                          aria-pressed={isPressed}
                          onClick={() => setTagGroupFilter(g)}
                          className={`px-2.5 py-1 rounded-lg border text-[11px] font-medium transition-colors cursor-pointer ${
                            isPressed
                              ? 'bg-navy text-white border-navy font-semibold'
                              : 'bg-slate-50 text-slate-600 border-slate-200/80 hover:border-slate-300'
                          }`}
                        >
                          {g === 'all' ? 'Tất cả' : g}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <div
                    role="group"
                    aria-label="Chế độ gộp bảng loại Tag"
                    className="inline-flex items-center bg-slate-100 border border-slate-200/80 rounded-lg p-0.5 text-[11px]"
                  >
                    <button
                      type="button"
                      aria-pressed={tagViewMode === 'by_page'}
                      onClick={() => setTagViewMode('by_page')}
                      className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                        tagViewMode === 'by_page' ? 'bg-white text-navy font-semibold shadow-sm' : 'text-slate-500 hover:text-navy'
                      }`}
                    >
                      Theo Page
                    </button>
                    <button
                      type="button"
                      aria-pressed={tagViewMode === 'by_tag'}
                      onClick={() => setTagViewMode('by_tag')}
                      className={`px-2 py-0.5 rounded-md font-medium transition-colors cursor-pointer ${
                        tagViewMode === 'by_tag' ? 'bg-white text-navy font-semibold shadow-sm' : 'text-slate-500 hover:text-navy'
                      }`}
                    >
                      Theo Tag
                    </button>
                  </div>

                  <select
                    aria-label="Sắp xếp bảng loại Tag"
                    value={tagSort}
                    onChange={(e) => setTagSort(e.target.value as TagSortKey)}
                    className="px-2.5 py-1.5 text-[11px] font-medium bg-white text-navy border border-slate-200/90 rounded-lg hover:border-slate-300 focus:outline-none focus:ring-2 focus:ring-eztech/15 focus:border-eztech cursor-pointer"
                  >
                    <option value="leads">Tổng Lead</option>
                    <option value="phones">SĐT thu được</option>
                    <option value="rate">Tỉ lệ SĐT %</option>
                  </select>
                </div>
              </div>

              {/* Minimalist Scrollable Table */}
              <div className="max-h-[420px] overflow-auto custom-scrollbar rounded-xl border border-slate-200/80">
                <table className="w-full text-xs text-left border-collapse">
                  <thead className="sticky top-0 z-10 bg-slate-50 border-b border-slate-200/80">
                    <tr className="text-[11px] font-semibold text-slate-500 uppercase tracking-[0.04em]">
                      <th scope="col" className="px-3.5 py-2.5 whitespace-nowrap">Nhóm</th>
                      <th scope="col" className="px-3.5 py-2.5 whitespace-nowrap">Tag (Pancake)</th>
                      <th scope="col" className="px-3.5 py-2.5 text-right whitespace-nowrap">Tổng Lead</th>
                      <th scope="col" className="px-3.5 py-2.5 text-right whitespace-nowrap">Mới / Lại</th>
                      <th scope="col" className="px-3.5 py-2.5 text-right whitespace-nowrap">SĐT (%)</th>
                      {tagViewMode === 'by_tag' && (
                        <th scope="col" className="px-3.5 py-2.5 whitespace-nowrap">Page phát sinh</th>
                      )}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {tagViewMode === 'by_page' ? (
                      tagRowsByPage.length === 0 ? (
                        <tr>
                          <td colSpan={5} className="py-10 text-center text-slate-400 text-xs">
                            Không tìm thấy tag phù hợp với bộ lọc hiện tại.
                          </td>
                        </tr>
                      ) : (
                        tagRowsByPage.map((group) => {
                          const isCollapsed = collapsedTagPages.has(group.pageId);
                          const isSelectedPage = selectedPageSet.has(group.pageId);
                          const groupPhoneRate = group.totalLeads > 0 ? (group.phones / group.totalLeads) * 100 : 0;

                          return (
                            <React.Fragment key={group.pageId}>
                              <tr className="bg-slate-50/80 border-t border-slate-200/70">
                                <td colSpan={2} className="px-3.5 py-2">
                                  <div className="flex items-center gap-2 min-w-0">
                                    <button
                                      type="button"
                                      aria-expanded={!isCollapsed}
                                      onClick={() => toggleTagPageCollapse(group.pageId)}
                                      className="inline-flex items-center gap-1.5 font-semibold text-navy hover:text-eztech transition-colors cursor-pointer min-w-0"
                                    >
                                      <ChevronDown
                                        className={`w-3.5 h-3.5 shrink-0 transition-transform duration-150 ${
                                          isCollapsed ? '-rotate-90' : ''
                                        }`}
                                        aria-hidden="true"
                                      />
                                      <span className="truncate" title={group.pageId}>
                                        {group.pageId}
                                      </span>
                                    </button>
                                    <span className="text-[11px] font-medium text-slate-400 shrink-0 tabular-nums">
                                      ({group.tags.length} tag)
                                    </span>
                                    <button
                                      type="button"
                                      onClick={() => onSelectPage(group.pageId)}
                                      className={`ml-auto sm:ml-1 px-1.5 py-0.5 rounded-md border text-[10px] font-semibold transition-colors cursor-pointer shrink-0 ${
                                        isSelectedPage
                                          ? 'bg-eztech-light border-eztech-border text-eztech'
                                          : 'bg-white border-slate-200/80 text-slate-500 hover:text-eztech hover:border-eztech-border'
                                      }`}
                                    >
                                      {isSelectedPage ? 'Đang lọc' : 'Lọc page'}
                                    </button>
                                  </div>
                                </td>
                                <td className="px-3.5 py-2 text-right font-bold text-navy tabular-nums whitespace-nowrap">
                                  {group.totalLeads.toLocaleString()}
                                </td>
                                <td className="px-3.5 py-2 text-right text-slate-500 tabular-nums whitespace-nowrap">
                                  {group.hasSplit ? (
                                    <>
                                      <span className="text-navy font-semibold">{group.newLeads.toLocaleString()}</span>
                                      {' / '}
                                      <span>{group.recontactLeads.toLocaleString()}</span>
                                    </>
                                  ) : (
                                    '—'
                                  )}
                                </td>
                                <td className="px-3.5 py-2 text-right tabular-nums whitespace-nowrap">
                                  {group.hasPhones ? (
                                    <span className="inline-flex items-center gap-1">
                                      <span className="font-bold text-navy">{group.phones.toLocaleString()}</span>
                                      <span className="text-slate-400">({groupPhoneRate.toFixed(1)}%)</span>
                                    </span>
                                  ) : (
                                    '—'
                                  )}
                                </td>
                              </tr>
                              {!isCollapsed &&
                                group.tags.map((row) => {
                                  const phoneRate = row.totalLeads > 0 ? (row.phones / row.totalLeads) * 100 : 0;
                                  return (
                                    <tr
                                      key={row.key}
                                      onMouseEnter={(e) =>
                                        showTooltip(e, {
                                          title: row.tag,
                                          subtitle: `${group.pageId} • Nhóm: ${row.bucket}`,
                                          rows: [
                                            {
                                              label: 'Tổng Lead',
                                              value: `${row.totalLeads.toLocaleString()} (${fmtPct(row.totalLeads, group.totalLeads)}% page)`,
                                              color: getTagColor(row.bucket),
                                            },
                                            ...(row.hasSplit
                                              ? [
                                                  { label: 'Tạo mới', value: `${row.newLeads.toLocaleString()} (${fmtPct(row.newLeads, row.totalLeads)}%)` },
                                                  { label: 'Contact lại', value: `${row.recontactLeads.toLocaleString()} (${fmtPct(row.recontactLeads, row.totalLeads)}%)` },
                                                ]
                                              : []),
                                            ...(row.hasPhones
                                              ? [
                                                  { label: 'SĐT thu được', value: `${row.phones.toLocaleString()} (${phoneRate.toFixed(1)}%)`, color: NEW_PHONE_COLOR },
                                                ]
                                              : []),
                                          ],
                                        })
                                      }
                                      onMouseMove={moveTooltip}
                                      onMouseLeave={hideTooltip}
                                      className="hover:bg-slate-50 transition-colors"
                                    >
                                      <td className="pl-7 pr-3.5 py-2 whitespace-nowrap">
                                        <span className="inline-flex items-center gap-1.5 text-slate-600 font-medium">
                                          <span
                                            className="w-2 h-2 rounded-full shrink-0"
                                            style={{ backgroundColor: getTagColor(row.bucket) }}
                                            aria-hidden="true"
                                          />
                                          {row.bucket}
                                        </span>
                                      </td>
                                      <td className="px-3.5 py-2 font-medium text-navy whitespace-nowrap">
                                        {row.tag}
                                      </td>
                                      <td className="px-3.5 py-2 text-right font-semibold text-navy tabular-nums whitespace-nowrap">
                                        {row.totalLeads.toLocaleString()}
                                      </td>
                                      <td className="px-3.5 py-2 text-right text-slate-500 tabular-nums whitespace-nowrap">
                                        {row.hasSplit ? (
                                          <>
                                            <span className="text-navy font-medium">{row.newLeads.toLocaleString()}</span>
                                            {' / '}
                                            <span>{row.recontactLeads.toLocaleString()}</span>
                                          </>
                                        ) : (
                                          '—'
                                        )}
                                      </td>
                                      <td className="px-3.5 py-2 text-right tabular-nums whitespace-nowrap">
                                        {row.hasPhones ? (
                                          <span className="inline-flex items-center gap-1">
                                            <span className="font-semibold text-navy">{row.phones.toLocaleString()}</span>
                                            <span className="text-slate-400">({phoneRate.toFixed(1)}%)</span>
                                          </span>
                                        ) : (
                                          '—'
                                        )}
                                      </td>
                                    </tr>
                                  );
                                })}
                            </React.Fragment>
                          );
                        })
                      )
                    ) : tagDictionaryRows.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="py-10 text-center text-slate-400 text-xs">
                          Không tìm thấy tag phù hợp với bộ lọc hiện tại.
                        </td>
                      </tr>
                    ) : (
                      tagDictionaryRows.map((row) => {
                        const topPages = row.pages.slice(0, 2);
                        const extraCount = Math.max(0, row.pages.length - 2);
                        const phoneRate = row.totalLeads > 0 ? (row.phones / row.totalLeads) * 100 : 0;

                        return (
                          <tr
                            key={row.key}
                            onMouseEnter={(e) =>
                              showTooltip(e, {
                                title: row.tag,
                                subtitle: `Nhóm: ${row.bucket}`,
                                rows: [
                                  {
                                    label: 'Tổng Lead',
                                    value: row.totalLeads.toLocaleString(),
                                    color: getTagColor(row.bucket),
                                  },
                                  ...(row.hasSplit
                                    ? [
                                        { label: 'Tạo mới', value: `${row.newLeads.toLocaleString()} (${fmtPct(row.newLeads, row.totalLeads)}%)` },
                                        { label: 'Contact lại', value: `${row.recontactLeads.toLocaleString()} (${fmtPct(row.recontactLeads, row.totalLeads)}%)` },
                                      ]
                                    : []),
                                  ...(row.hasPhones
                                    ? [
                                        { label: 'SĐT thu được', value: `${row.phones.toLocaleString()} (${phoneRate.toFixed(1)}%)`, color: NEW_PHONE_COLOR },
                                      ]
                                    : []),
                                  ...row.pages.slice(0, 5).map((p) => ({
                                    label: p.pageId,
                                    value: `${p.leads.toLocaleString()} lead`,
                                  })),
                                  ...(row.pages.length > 5
                                    ? [{ label: 'Khác', value: `+${row.pages.length - 5} page` }]
                                    : []),
                                ],
                              })
                            }
                            onMouseMove={moveTooltip}
                            onMouseLeave={hideTooltip}
                            className="hover:bg-slate-50 transition-colors"
                          >
                            <td className="px-3.5 py-2.5 whitespace-nowrap">
                              <span className="inline-flex items-center gap-1.5 text-slate-600 font-medium">
                                <span
                                  className="w-2 h-2 rounded-full shrink-0"
                                  style={{ backgroundColor: getTagColor(row.bucket) }}
                                  aria-hidden="true"
                                />
                                {row.bucket}
                              </span>
                            </td>
                            <td className="px-3.5 py-2.5 font-medium text-navy whitespace-nowrap">
                              {row.tag}
                            </td>
                            <td className="px-3.5 py-2.5 text-right font-semibold text-navy tabular-nums whitespace-nowrap">
                              {row.totalLeads.toLocaleString()}
                            </td>
                            <td className="px-3.5 py-2.5 text-right text-slate-500 tabular-nums whitespace-nowrap">
                              {row.hasSplit ? (
                                <>
                                  <span className="text-navy font-medium">{row.newLeads.toLocaleString()}</span>
                                  {' / '}
                                  <span>{row.recontactLeads.toLocaleString()}</span>
                                </>
                              ) : (
                                '—'
                              )}
                            </td>
                            <td className="px-3.5 py-2.5 text-right tabular-nums whitespace-nowrap">
                              {row.hasPhones ? (
                                <span className="inline-flex items-center gap-1">
                                  <span className="font-semibold text-navy">{row.phones.toLocaleString()}</span>
                                  <span className="text-slate-400">({phoneRate.toFixed(1)}%)</span>
                                </span>
                              ) : (
                                '—'
                              )}
                            </td>
                            <td className="px-3.5 py-2.5">
                              <div className="flex flex-wrap items-center gap-1">
                                {topPages.map((pg) => (
                                  <button
                                    key={pg.pageId}
                                    type="button"
                                    onClick={() => onSelectPage(pg.pageId)}
                                    title={`${pg.pageId} (${pg.leads.toLocaleString()} lead) — nhấn để lọc`}
                                    className="px-2 py-0.5 rounded-md bg-slate-100 hover:bg-eztech-light text-slate-600 hover:text-eztech border border-slate-200/80 hover:border-eztech-border text-[11px] font-medium max-w-[160px] truncate transition-colors cursor-pointer"
                                  >
                                    {pg.pageId}
                                  </button>
                                ))}
                                {extraCount > 0 && (
                                  <span
                                    title={row.pages
                                      .slice(2)
                                      .map((p) => `${p.pageId} (${p.leads})`)
                                      .join(', ')}
                                    className="px-1.5 py-0.5 rounded-md bg-slate-50 border border-slate-200/80 text-[11px] text-slate-500 tabular-nums"
                                  >
                                    +{extraCount}
                                  </span>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}

      {tooltip && (
        <div
          role="tooltip"
          className="pointer-events-none fixed z-50 backdrop-blur-md border rounded-xl shadow-card-hover px-3 py-2.5 text-xs min-w-[210px] max-w-[300px]"
          style={{
            left: Math.min(tooltip.x + 14, (typeof window !== 'undefined' ? window.innerWidth : 1200) - 316),
            top: Math.min(tooltip.y + 14, (typeof window !== 'undefined' ? window.innerHeight : 800) - 240),
            backgroundColor: 'var(--ez-tooltip-bg)',
            borderColor: 'var(--ez-tooltip-border)',
            color: 'var(--ez-text)',
          }}
        >
          <div className="font-semibold text-navy truncate">{tooltip.title}</div>
          {tooltip.subtitle && (
            <div className="text-[11px] text-slate-400 mt-0.5 pb-1.5 border-b border-slate-200/70">
              {tooltip.subtitle}
            </div>
          )}
          <div className="mt-1.5 space-y-1">
            {tooltip.rows.map((r, i) => (
              <div key={`${r.label}-${i}`} className="flex items-center justify-between gap-3 text-[11px]">
                <span className="flex items-center gap-1.5 text-slate-500 min-w-0">
                  {r.color && (
                    <span
                      className="w-2 h-2 rounded-full shrink-0"
                      style={{ backgroundColor: r.color }}
                      aria-hidden="true"
                    />
                  )}
                  <span className="truncate">{r.label}</span>
                </span>
                <span className="font-semibold text-navy tabular-nums shrink-0">{r.value}</span>
              </div>
            ))}
          </div>
          {tooltip.footer && (
            <div className="mt-1.5 pt-1.5 border-t border-slate-100/70 text-[10px] text-slate-400">
              {tooltip.footer}
            </div>
          )}
        </div>
      )}
    </section>
  );
});
