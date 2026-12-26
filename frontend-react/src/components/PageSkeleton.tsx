import React from 'react';

interface PageSkeletonProps {
  /** 'overview' shows full Overview dashboard skeleton; 'page' shows generic page skeleton */
  variant?: 'overview' | 'page';
}

export const PageSkeleton: React.FC<PageSkeletonProps> = ({ variant = 'page' }) => {
  return (
    <div
      role="status"
      aria-busy="true"
      aria-label="Đang tải dữ liệu"
      className="space-y-4 animate-pulse motion-reduce:animate-none"
    >
      {/* Filter / Action Toolbar Skeleton */}
      {variant === 'page' && (
        <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="h-4 w-24 rounded-md bg-slate-200/80" />
            <div className="h-8 w-52 rounded-lg bg-slate-100" />
          </div>
          <div className="flex items-center gap-2.5">
            <div className="h-8 w-44 rounded-lg bg-slate-100" />
            <div className="h-8 w-36 rounded-lg bg-slate-100" />
          </div>
        </div>
      )}

      {/* KPI Cards Skeleton */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3.5">
        {Array.from({ length: 6 }).map((_, idx) => (
          <div
            key={idx}
            className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 space-y-3"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="h-3 w-20 rounded bg-slate-200/80" />
              <div className="w-7 h-7 rounded-lg bg-slate-100" />
            </div>
            <div className="h-7 w-24 rounded-md bg-slate-200/80" />
            <div className="h-3 w-28 rounded bg-slate-100" />
          </div>
        ))}
      </div>

      {/* Main Charts Row Skeleton */}
      <div className="grid grid-cols-1 lg:grid-cols-4 gap-4">
        <div className="lg:col-span-3 grid grid-cols-1 lg:grid-cols-3 gap-4">
          <div className="lg:col-span-2 bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4">
            <div className="flex items-center justify-between">
              <div className="h-4 w-44 rounded bg-slate-200/80" />
              <div className="flex items-center gap-2">
                <div className="h-3 w-14 rounded bg-slate-100" />
                <div className="h-3 w-14 rounded bg-slate-100" />
                <div className="h-3 w-14 rounded bg-slate-100" />
              </div>
            </div>
            <div className="h-[245px] w-full rounded-xl bg-slate-100/80" />
          </div>
          <div className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4">
            <div className="flex items-center justify-between">
              <div className="h-4 w-28 rounded bg-slate-200/80" />
              <div className="h-6 w-24 rounded-lg bg-slate-100" />
            </div>
            <div className="h-[245px] w-full rounded-xl bg-slate-100/80" />
          </div>
        </div>
        <div className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-4">
          <div className="h-4 w-32 rounded bg-slate-200/80" />
          <div className="flex items-center justify-center py-4">
            <div className="w-28 h-28 rounded-full border-[12px] border-slate-200/80" />
          </div>
          <div className="space-y-2 pt-2 border-t border-slate-100">
            <div className="h-3.5 w-full rounded bg-slate-100" />
            <div className="h-3.5 w-full rounded bg-slate-100" />
            <div className="h-3.5 w-3/4 rounded bg-slate-100" />
          </div>
        </div>
      </div>

      {/* Table / List Skeleton */}
      <div className="bg-white rounded-xl border border-slate-200/80 p-5 shadow-card space-y-3">
        <div className="flex items-center justify-between">
          <div className="h-4 w-48 rounded bg-slate-200/80" />
          <div className="h-7 w-32 rounded-lg bg-slate-100" />
        </div>
        <div className="space-y-2 pt-1">
          {Array.from({ length: 5 }).map((_, idx) => (
            <div key={idx} className="h-10 w-full rounded-lg bg-slate-100/80" />
          ))}
        </div>
      </div>
    </div>
  );
};
