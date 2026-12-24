import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Check, ChevronDown, Search, X } from 'lucide-react';

export interface MultiPagePreset {
  label: string;
  value: string[];
  active?: boolean;
}

interface MultiPageSelectProps {
  id?: string;
  pagesList: string[];
  zaloPages?: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  defaultLabel?: string;
  placeholder?: string;
  presets?: MultiPagePreset[];
  className?: string;
}

export const MultiPageSelect: React.FC<MultiPageSelectProps> = ({
  id,
  pagesList,
  zaloPages = [],
  selected,
  onChange,
  defaultLabel = 'Tất cả page',
  placeholder,
  presets = [],
  className = '',
}) => {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const rootRef = useRef<HTMLDivElement | null>(null);
  const searchRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onOutside = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onOutside);
    document.addEventListener('keydown', onKey);
    window.requestAnimationFrame(() => searchRef.current?.focus());
    return () => {
      document.removeEventListener('mousedown', onOutside);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const zaloSet = useMemo(() => new Set(zaloPages), [zaloPages]);

  const { sourceFiltered, zaloFiltered } = useMemo(() => {
    const kw = query.trim().toLowerCase();
    const dedup = Array.from(new Set([...pagesList, ...zaloPages])).filter(Boolean);
    const matches = (p: string) => !kw || p.toLowerCase().includes(kw);
    if (zaloPages.length === 0) {
      return { sourceFiltered: dedup.filter(matches), zaloFiltered: [] as string[] };
    }
    return {
      sourceFiltered: dedup.filter((p) => !zaloSet.has(p) && matches(p)),
      zaloFiltered: zaloPages.filter((p) => matches(p)),
    };
  }, [pagesList, zaloPages, zaloSet, query]);

  const activePreset = useMemo(
    () => presets.find((p) => p.active),
    [presets]
  );

  // Detect pure sentinel selection so chips stay clean
  const realSelected = useMemo(
    () => selected.filter((v) => !v.startsWith('__') && v !== 'zalo_all' && v !== 'source_only' && v !== 'all_channels'),
    [selected]
  );

  const togglePage = (pg: string) => {
    const base = realSelected;
    if (base.includes(pg)) {
      onChange(base.filter((x) => x !== pg));
    } else {
      onChange([...base, pg]);
    }
  };

  const displayLabel = useMemo(() => {
    if (activePreset) return activePreset.label;
    if (realSelected.length === 0) return placeholder || defaultLabel;
    return realSelected[0];
  }, [activePreset, realSelected, placeholder, defaultLabel]);

  const extraCount = !activePreset && realSelected.length > 1 ? realSelected.length - 1 : 0;
  const hasClearable = !activePreset && realSelected.length > 0;

  return (
    <div ref={rootRef} className={`relative min-w-0 ${className}`}>
      <button
        id={id}
        type="button"
        aria-expanded={open}
        aria-haspopup="listbox"
        onClick={() => setOpen((v) => !v)}
        className={`w-full min-w-0 px-2.5 py-1.5 rounded-lg border text-xs font-medium bg-white flex items-center justify-between gap-2 transition-colors cursor-pointer focus:outline-none focus:ring-2 focus:ring-eztech/15 ${
          open ? 'border-eztech ring-2 ring-eztech/15' : 'border-slate-200/90 hover:border-slate-300'
        }`}
      >
        <div className="flex items-center gap-1.5 min-w-0 flex-1">
          <span className="truncate whitespace-nowrap text-navy">{displayLabel}</span>
          {extraCount > 0 && (
            <span className="shrink-0 inline-flex items-center px-1.5 py-0.5 rounded bg-eztech-light text-eztech text-[10.5px] font-bold tabular-nums">
              +{extraCount}
            </span>
          )}
        </div>
        <div className="flex items-center gap-1 shrink-0">
          {hasClearable && (
            <span
              role="button"
              tabIndex={0}
              aria-label="Xóa các page đã chọn"
              onClick={(e) => {
                e.stopPropagation();
                onChange([]);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.stopPropagation();
                  onChange([]);
                }
              }}
              className="p-0.5 text-slate-400 hover:text-rose-600 rounded transition-colors"
            >
              <X className="w-3.5 h-3.5" />
            </span>
          )}
          <ChevronDown
            className={`w-3.5 h-3.5 text-slate-400 transition-transform duration-150 ${open ? 'rotate-180' : ''}`}
          />
        </div>
      </button>

      {open && (
        <div
          role="listbox"
          aria-multiselectable="true"
          className="absolute left-0 mt-1.5 min-w-full w-72 sm:w-auto sm:min-w-[280px] sm:max-w-[420px] max-w-[90vw] z-40 bg-white border border-slate-200 rounded-xl shadow-xl overflow-hidden"
        >
          <div className="p-2 border-b border-slate-100 flex items-center gap-2">
            <Search className="w-3.5 h-3.5 text-slate-400 shrink-0" />
            <input
              ref={searchRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Tìm tên page / kênh..."
              className="w-full text-xs text-navy placeholder-slate-400 focus:outline-none bg-transparent"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery('')}
                className="text-slate-400 hover:text-navy shrink-0 cursor-pointer"
                aria-label="Xóa tìm kiếm"
              >
                <X className="w-3 h-3" />
              </button>
            )}
          </div>

          {presets.length > 0 && (
            <div className="px-2 py-2 border-b border-slate-100 bg-slate-50/70 flex flex-wrap gap-1.5">
              {presets.map((preset) => (
                <button
                  key={preset.label}
                  type="button"
                  onClick={() => {
                    onChange(preset.value);
                    setOpen(false);
                  }}
                  className={`px-2 py-1 rounded-md text-[11px] font-semibold border transition-colors cursor-pointer whitespace-nowrap ${
                    preset.active
                      ? 'bg-navy text-white border-navy'
                      : 'bg-white text-slate-600 border-slate-200 hover:border-eztech hover:text-eztech'
                  }`}
                >
                  {preset.label}
                </button>
              ))}
            </div>
          )}

          <div className="max-h-64 overflow-y-auto p-1.5 space-y-1">
            {zaloFiltered.length > 0 && (
              <div>
                <div className="px-2 py-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                  Zalo chăm sóc ({zaloFiltered.length})
                </div>
                {zaloFiltered.map((pg) => {
                  const checked = realSelected.includes(pg);
                  return (
                    <button
                      key={`z-${pg}`}
                      type="button"
                      role="option"
                      aria-selected={checked}
                      onClick={() => togglePage(pg)}
                      className={`w-full px-2 py-1.5 rounded-lg text-xs flex items-center gap-2 text-left transition-colors cursor-pointer ${
                        checked ? 'bg-eztech-light text-eztech font-semibold' : 'text-slate-700 hover:bg-slate-50'
                      }`}
                    >
                      <span
                        className={`w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0 transition-colors ${
                          checked ? 'bg-eztech border-eztech text-white' : 'border-slate-300 bg-white'
                        }`}
                      >
                        {checked && <Check className="w-2.5 h-2.5 stroke-[3]" />}
                      </span>
                      <span className="truncate">{pg}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {sourceFiltered.length > 0 && (
              <div>
                {zaloFiltered.length > 0 && (
                  <div className="px-2 pt-2 pb-1 text-[10px] font-bold uppercase tracking-wider text-slate-400">
                    Nguồn lead ({sourceFiltered.length})
                  </div>
                )}
                {sourceFiltered.map((pg) => {
                  const checked = realSelected.includes(pg);
                  return (
                    <button
                      key={`s-${pg}`}
                      type="button"
                      role="option"
                      aria-selected={checked}
                      onClick={() => togglePage(pg)}
                      className={`w-full px-2 py-1.5 rounded-lg text-xs flex items-center gap-2 text-left transition-colors cursor-pointer ${
                        checked ? 'bg-eztech-light text-eztech font-semibold' : 'text-slate-700 hover:bg-slate-50'
                      }`}
                    >
                      <span
                        className={`w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0 transition-colors ${
                          checked ? 'bg-eztech border-eztech text-white' : 'border-slate-300 bg-white'
                        }`}
                      >
                        {checked && <Check className="w-2.5 h-2.5 stroke-[3]" />}
                      </span>
                      <span className="truncate">{pg}</span>
                    </button>
                  );
                })}
              </div>
            )}

            {sourceFiltered.length === 0 && zaloFiltered.length === 0 && (
              <p className="text-[11px] text-slate-400 text-center py-4">Không tìm thấy page phù hợp</p>
            )}
          </div>

          <div className="px-2.5 py-2 border-t border-slate-100 bg-slate-50/80 flex items-center justify-between gap-2 text-[11px]">
            <span className="text-slate-500 tabular-nums">
              {realSelected.length > 0
                ? `Đang chọn ${realSelected.length} page`
                : activePreset
                ? activePreset.label
                : defaultLabel}
            </span>
            <div className="flex items-center gap-2.5">
              {realSelected.length > 0 && (
                <button
                  type="button"
                  onClick={() => onChange([])}
                  className="font-semibold text-rose-600 hover:underline cursor-pointer"
                >
                  Xóa chọn
                </button>
              )}
              <button
                type="button"
                onClick={() => setOpen(false)}
                className="font-semibold text-navy hover:text-eztech cursor-pointer"
              >
                Xong
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
