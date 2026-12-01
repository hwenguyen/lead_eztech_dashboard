import { Users, UserPlus, UserCheck, PhoneCall, PhoneForwarded, Percent } from 'lucide-react';
import { KpiCard } from './KpiCard';
import type { PreviousSummaryData } from '../services/api';

interface LeadKpiGridProps {
  totalLeads: number;
  newLeads: number;
  recontactLeads: number;
  newPhones: number;
  recontactPhones: number;
  previousPeriod?: PreviousSummaryData | null;
  loading?: boolean;
}

const fmtShortDateVi = (iso: string) =>
  iso.length >= 10 && iso[4] === '-' && iso[7] === '-'
    ? `${iso.slice(8, 10)}/${iso.slice(5, 7)}`
    : iso;

export function LeadKpiGrid({
  totalLeads,
  newLeads,
  recontactLeads,
  newPhones,
  recontactPhones,
  previousPeriod,
  loading = false,
}: LeadKpiGridProps) {
  const prevRangeLabel = previousPeriod
    ? previousPeriod.start_date === previousPeriod.end_date
      ? fmtShortDateVi(previousPeriod.start_date)
      : `${fmtShortDateVi(previousPeriod.start_date)}–${fmtShortDateVi(previousPeriod.end_date)}`
    : '';

  const buildPeriodComparison = (current: number, previous?: number) => {
    if (previous === undefined) {
      return {
        trend: undefined as number | undefined,
        subtitle: 'So với kỳ trước: —',
        subtitleTone: 'neutral' as const,
        detail: '',
      };
    }
    const delta = current - previous;
    const trend = previous > 0 ? ((current - previous) / previous) * 100 : current === 0 ? 0 : undefined;
    const signedDelta = delta > 0 ? `+${delta.toLocaleString()}` : delta < 0 ? delta.toLocaleString() : '0';
    const subtitleTone: 'neutral' | 'positive' | 'negative' =
      delta > 0 ? 'positive' : delta < 0 ? 'negative' : 'neutral';
    const pctText = trend !== undefined ? `, ${trend > 0 ? '+' : ''}${trend.toFixed(1)}%` : '';
    const detail = `Kỳ trước${prevRangeLabel ? ` (${prevRangeLabel})` : ''}: ${previous.toLocaleString()} → ${current.toLocaleString()} (${signedDelta}${pctText})`;
    return { trend, subtitle: `${signedDelta} so với kỳ trước`, subtitleTone, detail };
  };

  const totalLeadsCmp = buildPeriodComparison(totalLeads, previousPeriod?.total_leads);
  const newLeadsCmp = buildPeriodComparison(newLeads, previousPeriod?.new_leads);
  const recontactLeadsCmp = buildPeriodComparison(recontactLeads, previousPeriod?.recontact_leads);
  const newPhoneCmp = buildPeriodComparison(newPhones, previousPeriod?.new_phone_leads);
  const recontactPhoneCmp = buildPeriodComparison(recontactPhones, previousPeriod?.recontact_phone_leads);

  const currPhoneRate = newLeads > 0 ? (newPhones / newLeads) * 100 : 0;
  const prevPhoneRate = previousPeriod
    ? previousPeriod.new_leads > 0
      ? (previousPeriod.new_phone_leads / previousPeriod.new_leads) * 100
      : 0
    : undefined;

  const phoneRateCmp = (() => {
    if (prevPhoneRate === undefined || !previousPeriod) {
      return {
        trend: undefined as number | undefined,
        subtitle: 'So với kỳ trước: —',
        subtitleTone: 'neutral' as const,
        detail: '',
      };
    }
    const delta = currPhoneRate - prevPhoneRate;
    const trend = prevPhoneRate > 0 ? ((currPhoneRate - prevPhoneRate) / prevPhoneRate) * 100 : currPhoneRate === 0 ? 0 : undefined;
    const signedDelta = delta > 0 ? `+${delta.toFixed(1)}%` : delta < 0 ? `${delta.toFixed(1)}%` : '0.0%';
    const subtitleTone: 'neutral' | 'positive' | 'negative' =
      delta > 0.05 ? 'positive' : delta < -0.05 ? 'negative' : 'neutral';
    return {
      trend,
      subtitle: `${signedDelta} so với kỳ trước`,
      subtitleTone,
      detail: `Kỳ trước${prevRangeLabel ? ` (${prevRangeLabel})` : ''}: ${prevPhoneRate.toFixed(1)}% (${previousPeriod.new_phone_leads.toLocaleString()}/${previousPeriod.new_leads.toLocaleString()}) → ${currPhoneRate.toFixed(1)}% (${newPhones.toLocaleString()}/${newLeads.toLocaleString()})`,
    };
  })();

  return (
    <div className="ez-kpi-grid grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 gap-3.5">
      <KpiCard
        title="Tổng Lead"
        value={loading ? '...' : totalLeads.toLocaleString()}
        subtitle={totalLeadsCmp.subtitle}
        subtitleTone={totalLeadsCmp.subtitleTone}
        trend={totalLeadsCmp.trend}
        icon={<Users className="w-4 h-4" />}
        color="navy"
        tooltip={totalLeadsCmp.detail || undefined}
      />
      <KpiCard
        title="Lead Mới"
        value={loading ? '...' : newLeads.toLocaleString()}
        subtitle={newLeadsCmp.subtitle}
        subtitleTone={newLeadsCmp.subtitleTone}
        trend={newLeadsCmp.trend}
        icon={<UserPlus className="w-4 h-4" />}
        color="blue"
        tooltip={newLeadsCmp.detail || undefined}
      />
      <KpiCard
        title="Lead Contact Lại"
        value={loading ? '...' : recontactLeads.toLocaleString()}
        subtitle={recontactLeadsCmp.subtitle}
        subtitleTone={recontactLeadsCmp.subtitleTone}
        trend={recontactLeadsCmp.trend}
        icon={<UserCheck className="w-4 h-4" />}
        color="blue"
        tooltip={recontactLeadsCmp.detail || undefined}
      />
      <KpiCard
        title="SĐT Mới"
        value={loading ? '...' : newPhones.toLocaleString()}
        subtitle={newPhoneCmp.subtitle}
        subtitleTone={newPhoneCmp.subtitleTone}
        trend={newPhoneCmp.trend}
        icon={<PhoneCall className="w-4 h-4" />}
        color="gold"
        tooltip={newPhoneCmp.detail || undefined}
      />
      <KpiCard
        title="SĐT Contact Lại"
        value={loading ? '...' : recontactPhones.toLocaleString()}
        subtitle={recontactPhoneCmp.subtitle}
        subtitleTone={recontactPhoneCmp.subtitleTone}
        trend={recontactPhoneCmp.trend}
        icon={<PhoneForwarded className="w-4 h-4" />}
        color="gold"
        tooltip={recontactPhoneCmp.detail || undefined}
      />
      <KpiCard
        title="SĐT / Tạo mới"
        value={loading ? '...' : `${currPhoneRate.toFixed(1)}%`}
        subtitle={phoneRateCmp.subtitle}
        subtitleTone={phoneRateCmp.subtitleTone}
        trend={phoneRateCmp.trend}
        icon={<Percent className="w-4 h-4" />}
        color="gold"
        highlight={true}
        tooltip={
          phoneRateCmp.detail
            ? `${phoneRateCmp.detail} • Tỉ lệ chuyển đổi SĐT trên tổng Lead Mới`
            : 'Tỉ lệ chuyển đổi SĐT trên tổng Lead Mới trong phạm vi đang lọc'
        }
      />
    </div>
  );
}
