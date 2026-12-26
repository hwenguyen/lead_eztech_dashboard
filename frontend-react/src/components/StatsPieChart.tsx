import React, { useMemo, useRef, useState } from 'react';
import { PieChart, Pie, Cell, Sector, Tooltip, ResponsiveContainer } from 'recharts';

interface StatsPieChartProps {
  title: string;
  subtitle?: string;
  stats: Record<string, number> | undefined;
  colorMap?: Record<string, string>;
  unit?: string;
  headerAction?: React.ReactNode;
  selectedKey?: string | null;
  onSelectKey?: (key: string | null) => void;
  breakdownMap?: Record<string, Record<string, number> | undefined>;
}

const COLORS = ['#1E5BD6', 'var(--ez-chart-navy)', '#F5B400', '#3B82F6', '#64748B', '#10B981', '#94A3B8', '#CBD5E1'];
// Light-luminance slices need dark ink to satisfy WCAG AA contrast
const LIGHT_SLICE_COLORS = new Set(['#F5B400', '#FFC107', '#CBD5E1', '#94A3B8']);

const renderActiveDonutShape = (props: any) => {
  const { cx, cy, innerRadius, outerRadius, startAngle, endAngle, fill } = props;
  return (
    <g>
      <Sector
        cx={cx}
        cy={cy}
        innerRadius={innerRadius}
        outerRadius={outerRadius + 5}
        startAngle={startAngle}
        endAngle={endAngle}
        fill={fill}
      />
      <Sector
        cx={cx}
        cy={cy}
        innerRadius={outerRadius + 8}
        outerRadius={outerRadius + 10}
        startAngle={startAngle}
        endAngle={endAngle}
        fill={fill}
        fillOpacity={0.22}
      />
    </g>
  );
};

const CustomLabel = ({
  cx,
  cy,
  midAngle,
  innerRadius,
  outerRadius,
  percent,
  fill,
}: {
  cx?: number;
  cy?: number;
  midAngle?: number;
  innerRadius?: number;
  outerRadius?: number;
  percent?: number;
  fill?: string;
}) => {
  if (!percent || percent < 0.06 || cx === undefined || cy === undefined || midAngle === undefined || innerRadius === undefined || outerRadius === undefined) return null;
  const RADIAN = Math.PI / 180;
  const radius = innerRadius + (outerRadius - innerRadius) * 0.5;
  const x = cx + radius * Math.cos(-midAngle * RADIAN);
  const y = cy + radius * Math.sin(-midAngle * RADIAN);
  const textFill = fill && LIGHT_SLICE_COLORS.has(fill.toUpperCase()) ? '#0A1F44' : '#FFFFFF';
  return (
    <text x={x} y={y} fill={textFill} textAnchor="middle" dominantBaseline="central" fontSize={11} fontWeight={700}>
      {`${(percent * 100).toFixed(0)}%`}
    </text>
  );
};

const BreakdownList = ({ breakdown, unit }: { breakdown: Record<string, number>; unit: string }) => {
  const entries = Object.entries(breakdown)
    .filter(([, v]) => v > 0)
    .sort((a, b) => b[1] - a[1]);
  if (entries.length === 0) return null;

  return (
    <div className="mt-2 pt-2 border-t border-slate-200/70 space-y-1">
      <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
        Chi tiết từng Tag trong nhóm ({entries.length})
      </div>
      <div className="space-y-0.5 max-h-[200px] overflow-y-auto pr-1 custom-scrollbar">
        {entries.map(([tagName, cnt]) => (
          <div key={tagName} className="flex items-center justify-between gap-3 text-[11px]">
            <span className="text-slate-600 truncate">{tagName}</span>
            <span className="font-mono font-semibold text-navy shrink-0 tabular-nums">
              {cnt.toLocaleString()}
              <span className="text-[10px] font-normal text-slate-400 ml-0.5">{unit}</span>
            </span>
          </div>
        ))}
      </div>
    </div>
  );
};

const StatsPieTooltip = ({ active, payload, unit, total, selectedKey, clickable, breakdownMap }: any) => {
  if (!active || !payload || !payload.length) return null;
  const item = payload[0]?.payload;
  const name = String(item?.name ?? payload[0]?.name ?? '');
  const val = Number(payload[0]?.value || 0);
  const share = total > 0 ? ((val / total) * 100).toFixed(1) : '0.0';
  const swatch = item?.color || payload[0]?.color || '#1E5BD6';
  const isSelected = Boolean(selectedKey && selectedKey === name);
  const subBreakdown = breakdownMap?.[name];

  return (
    <div
      className="backdrop-blur-md border rounded-xl shadow-card-hover px-3 py-2.5 text-xs min-w-[185px] max-w-[270px]"
      style={{
        backgroundColor: 'var(--ez-tooltip-bg)',
        borderColor: 'var(--ez-tooltip-border)',
        color: 'var(--ez-text)',
      }}
    >
      <div className="flex items-center justify-between gap-2 mb-1">
        <span className="flex items-center gap-1.5 font-semibold text-navy truncate">
          <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: swatch }} />
          <span className="truncate">{name}</span>
        </span>
        {isSelected && (
          <span className="px-1.5 py-0.5 rounded text-[10px] font-semibold bg-eztech-light text-eztech shrink-0">
            Đang lọc
          </span>
        )}
      </div>
      <div className="font-mono font-bold text-navy tabular-nums">
        {val.toLocaleString()} {unit} <span className="text-slate-400 font-normal">({share}%)</span>
      </div>
      {subBreakdown && <BreakdownList breakdown={subBreakdown} unit={unit} />}
      {clickable && (
        <div className="mt-1.5 pt-1 border-t border-slate-100/70 text-[10px] text-slate-400">
          {isSelected ? 'Nhấn lại để bỏ lọc' : 'Nhấn để lọc theo mục này'}
        </div>
      )}
    </div>
  );
};

export const StatsPieChart = React.memo(function StatsPieChart({
  title,
  subtitle,
  stats,
  colorMap,
  unit = 'Lead',
  headerAction,
  selectedKey,
  onSelectKey,
  breakdownMap,
}: StatsPieChartProps) {
  const [hoveredIndex, setHoveredIndex] = useState<number | null>(null);
  const [hoveredLegend, setHoveredLegend] = useState<{
    name: string;
    value: number;
    color: string;
    top: number;
    left: number;
  } | null>(null);
  const closeTimerRef = useRef<number | null>(null);

  const cancelClosePopup = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  const scheduleClosePopup = () => {
    cancelClosePopup();
    closeTimerRef.current = window.setTimeout(() => {
      setHoveredLegend(null);
      closeTimerRef.current = null;
    }, 180);
  };
  const { data, total } = useMemo(() => {
    if (!stats) return { data: [], total: 0 };
    const entries = Object.entries(stats)
      .filter(([, value]) => value > 0)
      .map(([name, value]) => ({ name, value }))
      .sort((a, b) => b.value - a.value)
      .map((item, index) => ({
        ...item,
        color: colorMap && colorMap[item.name] ? colorMap[item.name] : COLORS[index % COLORS.length],
      }));
    const sum = entries.reduce((acc, curr) => acc + curr.value, 0);
    return { data: entries, total: sum };
  }, [stats, colorMap]);

  const selectedIndex = useMemo(() => {
    if (!selectedKey) return -1;
    return data.findIndex((d) => d.name === selectedKey);
  }, [data, selectedKey]);

  const activePieIndex = hoveredIndex !== null ? hoveredIndex : selectedIndex >= 0 ? selectedIndex : undefined;
  const focusedItem = activePieIndex !== undefined ? data[activePieIndex] : undefined;

  const handleToggle = (name: string) => {
    if (!onSelectKey) return;
    onSelectKey(selectedKey === name ? null : name);
  };

  return (
    <div className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card flex flex-col justify-between">
      <div className="flex items-start justify-between gap-2 mb-3">
        <div>
          <h3 className="text-[15px] font-semibold tracking-[-0.01em] text-navy">{title}</h3>
          {subtitle && <p className="text-xs text-slate-500 mt-0.5">{subtitle}</p>}
        </div>
        {headerAction && (
          <div className="shrink-0">
            {headerAction}
          </div>
        )}
      </div>

      {data.length > 0 ? (
        <>
          <div className="relative h-[180px] w-full">
            <ResponsiveContainer width="100%" height={180}>
              <PieChart>
                <Pie
                  data={data}
                  cx="50%"
                  cy="50%"
                  innerRadius={46}
                  outerRadius={76}
                  paddingAngle={2}
                  dataKey="value"
                  labelLine={false}
                  label={(props) => (
                    <CustomLabel {...props} fill={data[props.index]?.color} />
                  )}
                  activeIndex={activePieIndex}
                  activeShape={renderActiveDonutShape}
                  animationDuration={450}
                  animationEasing="ease-out"
                  onMouseEnter={(_, index) => setHoveredIndex(index)}
                  onMouseLeave={() => setHoveredIndex(null)}
                  onClick={(_, index) => {
                    const item = data[index];
                    if (item) handleToggle(item.name);
                  }}
                >
                  {data.map((item, idx) => {
                    const isActive =
                      activePieIndex !== undefined
                        ? activePieIndex === idx
                        : !selectedKey || selectedKey === item.name;
                    return (
                      <Cell
                        key={item.name}
                        fill={item.color}
                        fillOpacity={isActive ? 1 : 0.28}
                        stroke={selectedKey === item.name ? 'var(--ez-card)' : 'none'}
                        strokeWidth={selectedKey === item.name ? 2 : 0}
                        style={{
                          cursor: onSelectKey ? 'pointer' : 'default',
                          transition: 'fill-opacity 180ms ease',
                        }}
                      />
                    );
                  })}
                </Pie>
                <Tooltip
                  content={
                    <StatsPieTooltip
                      unit={unit}
                      total={total}
                      selectedKey={selectedKey}
                      clickable={!!onSelectKey}
                      breakdownMap={breakdownMap}
                    />
                  }
                />
              </PieChart>
            </ResponsiveContainer>
            <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center px-10">
              {focusedItem ? (
                <>
                  <span className="text-[13px] font-bold font-mono text-navy leading-tight tabular-nums">
                    {total > 0 ? `${((focusedItem.value / total) * 100).toFixed(0)}%` : '0%'}
                  </span>
                  <span className="text-[10px] font-mono text-slate-500 leading-tight tabular-nums">
                    {focusedItem.value.toLocaleString()}
                  </span>
                  <span className="text-[9px] text-slate-400 truncate max-w-[78px] leading-tight mt-0.5">
                    {focusedItem.name}
                  </span>
                </>
              ) : (
                <>
                  <span className="text-[15px] font-bold font-mono text-navy leading-tight tabular-nums">
                    {total.toLocaleString()}
                  </span>
                  <span className="text-[10px] text-slate-400 uppercase tracking-wider leading-tight mt-0.5">
                    {unit}
                  </span>
                </>
              )}
            </div>
          </div>

          <div
            className="mt-3 pt-3 border-t border-slate-100 max-h-[116px] overflow-y-auto space-y-1 pr-1 custom-scrollbar"
            onScroll={() => setHoveredLegend(null)}
          >
            {data.map((item, idx) => {
              const isSelected = selectedKey === item.name;
              const isDimmed = Boolean(
                (hoveredIndex !== null && hoveredIndex !== idx) ||
                (hoveredIndex === null && selectedKey && !isSelected)
              );
              const subBreakdown = breakdownMap?.[item.name];
              const hasBreakdown = Boolean(subBreakdown && Object.keys(subBreakdown).length > 0);
              return (
                <button
                  key={item.name}
                  type="button"
                  onClick={() => handleToggle(item.name)}
                  onMouseEnter={(e) => {
                    setHoveredIndex(idx);
                    if (!hasBreakdown) return;
                    cancelClosePopup();
                    const rect = e.currentTarget.getBoundingClientRect();
                    const left = Math.min(Math.max(12, rect.left), window.innerWidth - 280);
                    setHoveredLegend({
                      name: item.name,
                      value: item.value,
                      color: item.color,
                      top: rect.top,
                      left,
                    });
                  }}
                  onMouseLeave={() => {
                    setHoveredIndex(null);
                    if (hasBreakdown) scheduleClosePopup();
                  }}
                  disabled={!onSelectKey}
                  aria-pressed={onSelectKey ? isSelected : undefined}
                  className={`w-full flex items-center justify-between text-xs py-1 px-1.5 -mx-1.5 rounded-md transition-all text-left ${
                    onSelectKey ? 'cursor-pointer hover:bg-slate-50' : ''
                  } ${isSelected ? 'bg-eztech-light font-semibold text-eztech' : ''} ${
                    isDimmed ? 'opacity-45' : ''
                  }`}
                >
                  <span title={item.name} className="flex items-center gap-2 text-slate-600 truncate mr-2">
                    <span
                      className="w-2 h-2 rounded-full inline-block shrink-0"
                      style={{ backgroundColor: item.color }}
                    />
                    <span className={`truncate ${isSelected ? 'text-navy font-semibold' : ''}`}>{item.name}</span>
                  </span>
                  <span className="font-mono font-semibold text-navy shrink-0 tabular-nums">
                    {item.value.toLocaleString()}
                    <span className="text-slate-400 font-normal ml-1">
                      ({total > 0 ? ((item.value / total) * 100).toFixed(1) : '0.0'}%)
                    </span>
                  </span>
                </button>
              );
            })}
          </div>

          {hoveredLegend && breakdownMap?.[hoveredLegend.name] && (
            <div
              onMouseEnter={cancelClosePopup}
              onMouseLeave={scheduleClosePopup}
              className="fixed z-50 pb-2"
              style={{
                top: hoveredLegend.top,
                left: hoveredLegend.left,
                transform: 'translateY(-100%)',
              }}
            >
              <div
                className="backdrop-blur-md border rounded-xl shadow-card-hover px-3 py-2.5 text-xs min-w-[220px] max-w-[280px]"
                style={{
                  backgroundColor: 'var(--ez-tooltip-bg)',
                  borderColor: 'var(--ez-tooltip-border)',
                  color: 'var(--ez-text)',
                }}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <span className="flex items-center gap-1.5 font-semibold text-navy truncate">
                    <span className="w-2.5 h-2.5 rounded-full shrink-0" style={{ backgroundColor: hoveredLegend.color }} />
                    <span className="truncate">{hoveredLegend.name}</span>
                  </span>
                  <span className="font-mono font-bold text-navy shrink-0 tabular-nums">
                    {hoveredLegend.value.toLocaleString()} {unit}
                  </span>
                </div>
                <BreakdownList breakdown={breakdownMap[hoveredLegend.name]!} unit={unit} />
              </div>
            </div>
          )}
        </>
      ) : (
        <div className="flex items-center justify-center h-[200px] text-slate-400 text-xs">
          Không có dữ liệu
        </div>
      )}
    </div>
  );
});
