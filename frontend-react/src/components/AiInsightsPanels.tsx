import React, { useState } from 'react';
import {
  Award,
  Sparkles,
  Loader2,
  Copy,
  Check,
  BookmarkPlus,
  Flame,
  Film,
  Facebook,
  RefreshCw,
} from 'lucide-react';
import {
  fetchAiWinningPatterns,
  fetchAiContentIdeas,
  saveMessageTemplate,
  type WinningPatternsResponse,
  type ContentIdeasResponse,
  type SuggestedTemplateItem,
} from '../services/api';
import { copyToClipboard } from '../utils/format';
import { showAppToast } from '../utils/toast';

interface AiInsightsPanelsProps {
  mode: 'winning' | 'content';
  defaultChannel?: 'all' | 'tiktok' | 'facebook';
  compactEmpty?: boolean;
  onTemplateSaved?: () => void;
}

export const AiInsightsPanels: React.FC<AiInsightsPanelsProps> = ({
  mode,
  defaultChannel = 'all',
  compactEmpty = false,
  onTemplateSaved,
}) => {
  // Winning Patterns state
  const [winDays, setWinDays] = useState<number>(30);
  const [winLoading, setWinLoading] = useState(false);
  const [winData, setWinData] = useState<WinningPatternsResponse | null>(null);
  const [savingTplIdx, setSavingTplIdx] = useState<number | null>(null);
  const [savedTplIdx, setSavedTplIdx] = useState<Record<number, boolean>>({});

  // Content Idea Miner state
  const [contentDays, setContentDays] = useState<number>(7);
  const [contentChannel, setContentChannel] = useState<'all' | 'tiktok' | 'facebook'>(defaultChannel);
  const [contentLoading, setContentLoading] = useState(false);
  const [contentData, setContentData] = useState<ContentIdeasResponse | null>(null);

  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const handleCopy = async (key: string, text: string) => {
    const ok = await copyToClipboard(text);
    if (ok) {
      setCopiedKey(key);
      showAppToast('Đã sao chép nội dung!', 'success');
      window.setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1600);
    }
  };

  const runWinningAnalysis = async (force = false) => {
    setWinLoading(true);
    try {
      const res = await fetchAiWinningPatterns({ days: winDays, limit_deals: 12, force });
      setWinData(res);
      setSavedTplIdx({});
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể phân tích mẫu câu chốt lúc này.', 'error');
    } finally {
      setWinLoading(false);
    }
  };

  const handleSaveTemplateToRepo = async (tpl: SuggestedTemplateItem, idx: number) => {
    if (savingTplIdx !== null) return;
    setSavingTplIdx(idx);
    try {
      await saveMessageTemplate({
        title: tpl.title,
        category: tpl.category || 'Tư vấn / Khai thác',
        content: tpl.content,
      });
      setSavedTplIdx((prev) => ({ ...prev, [idx]: true }));
      showAppToast(`Đã lưu "${tpl.title}" vào Kho tin nhắn mẫu!`, 'success');
      onTemplateSaved?.();
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể lưu vào Kho tin nhắn mẫu.', 'error');
    } finally {
      setSavingTplIdx(null);
    }
  };

  const runContentMining = async (force = false) => {
    setContentLoading(true);
    try {
      const res = await fetchAiContentIdeas({ days: contentDays, channel: contentChannel, force });
      setContentData(res);
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể đào ý tưởng Content lúc này.', 'error');
    } finally {
      setContentLoading(false);
    }
  };

  if (mode === 'winning') {
    return (
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card p-5 space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3 pb-3 border-b border-slate-100">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-slate-50 border border-slate-200 text-navy flex items-center justify-center shrink-0">
              <Award className="w-4 h-4 text-slate-700" strokeWidth={1.75} />
            </div>
            <div>
              <h3 className="text-sm font-bold text-navy">Phân Tích Mẫu Câu Chốt Top Sale (Winning Patterns)</h3>
              <p className="text-xs text-slate-500">
                AI đọc trực tiếp lịch sử chat của các ca Deal Win thành công để rút kỹ thuật chốt và tạo mẫu lưu ngay vào Kho tin nhắn mẫu.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Khoảng ngày phân tích Deal Win"
              value={winDays}
              onChange={(e) => setWinDays(Number(e.target.value))}
              className="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-50 border border-slate-200 text-navy"
            >
              <option value={14}>14 ngày gần nhất</option>
              <option value={30}>30 ngày gần nhất</option>
              <option value={60}>60 ngày gần nhất</option>
              <option value={90}>90 ngày gần nhất</option>
            </select>
            <button
              type="button"
              disabled={winLoading}
              onClick={() => runWinningAnalysis(Boolean(winData))}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-sm hover:opacity-95 disabled:opacity-50 cursor-pointer"
            >
              {winLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5 text-gold-400" />}
              <span>{winLoading ? 'AI đang đọc hội thoại Deal Win...' : winData ? 'Phân tích lại' : 'Phân tích Top Sale'}</span>
            </button>
          </div>
        </div>

        {!winData && !winLoading && (
          <div className="py-12 text-center space-y-2 rounded-2xl border border-dashed border-slate-200 bg-slate-50/60">
            <Award className="w-8 h-8 text-gold-500 mx-auto" />
            <p className="text-xs font-semibold text-navy">Sẵn sàng trích xuất bí quyết chốt Deal từ hội thoại thực tế</p>
            <p className="text-xs text-slate-500 max-w-md mx-auto">
              Bấm <b>Phân tích Top Sale</b> để AI tổng hợp điểm chung trong cách mở lời, xử lý từ chối và đề xuất mẫu tin chuẩn lưu thẳng vào Kho mẫu.
            </p>
          </div>
        )}

        {winLoading && (
          <div className="py-14 flex flex-col items-center justify-center gap-3 text-xs text-slate-500">
            <Loader2 className="w-6 h-6 animate-spin text-eztech" />
            <span>Đang đối chiếu Deal Win và phân tích kịch bản chat của Top Sale...</span>
          </div>
        )}

        {winData && !winLoading && (
          <div className="space-y-5">
            <div className="p-4 rounded-xl bg-eztech-light/50 border border-eztech-border/80 space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-bold text-eztech">
                  Tổng kết từ {winData.analyzed_deals} hội thoại Deal Win ({winData.days} ngày)
                </span>
                {winData.top_sales.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {winData.top_sales.map((s) => (
                      <span
                        key={s.name}
                        className="px-2 py-0.5 rounded-md bg-white border border-eztech-border text-[11px] font-semibold text-navy"
                      >
                        {s.name}: {s.count} deal
                      </span>
                    ))}
                  </div>
                )}
              </div>
              <p className="text-xs text-navy leading-relaxed">{winData.summary}</p>
            </div>

            {winData.patterns.length > 0 && (
              <div className="space-y-2.5">
                <h4 className="text-xs font-bold text-navy uppercase tracking-wider">
                  Điểm thắng chính của Top Sale
                </h4>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {winData.patterns.map((p, idx) => (
                    <div key={idx} className="p-3.5 rounded-xl bg-slate-50 border border-slate-200/80 space-y-1.5">
                      <div className="text-xs font-bold text-eztech">{p.stage}</div>
                      <p className="text-xs text-navy leading-relaxed">{p.why_it_works}</p>
                      {p.example_quote && (
                        <blockquote className="text-[11.5px] italic text-slate-600 pl-2.5 border-l-2 border-gold-500 bg-white/80 py-1 pr-2 rounded-r-md">
                          “{p.example_quote}”
                        </blockquote>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {winData.suggested_templates.length > 0 && (
              <div className="space-y-2.5">
                <h4 className="text-xs font-bold text-navy uppercase tracking-wider">
                  Mẫu tin nhắn đề xuất đưa vào Kho mẫu ({winData.suggested_templates.length})
                </h4>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                  {winData.suggested_templates.map((tpl, idx) => {
                    const isSaved = Boolean(savedTplIdx[idx]);
                    return (
                      <div
                        key={idx}
                        className="p-4 rounded-xl bg-white border border-slate-200 shadow-xs flex flex-col justify-between gap-3"
                      >
                        <div className="space-y-2">
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <span className="inline-block px-2 py-0.5 rounded bg-eztech-light text-eztech text-[10.5px] font-semibold mb-1">
                                {tpl.category}
                              </span>
                              <div className="text-xs font-bold text-navy">{tpl.title}</div>
                            </div>
                          </div>
                          <div className="p-2.5 rounded-lg bg-slate-50 border border-slate-200/70 text-xs text-slate-700 whitespace-pre-wrap leading-relaxed max-h-44 overflow-y-auto custom-scrollbar">
                            {tpl.content}
                          </div>
                        </div>
                        <div className="flex items-center gap-2 pt-1 border-t border-slate-100">
                          <button
                            type="button"
                            onClick={() => handleCopy(`win_tpl_${idx}`, tpl.content)}
                            className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 text-navy hover:bg-slate-50 cursor-pointer"
                          >
                            {copiedKey === `win_tpl_${idx}` ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                            <span>{copiedKey === `win_tpl_${idx}` ? 'Đã copy' : 'Sao chép'}</span>
                          </button>
                          <button
                            type="button"
                            disabled={isSaved || savingTplIdx === idx}
                            onClick={() => handleSaveTemplateToRepo(tpl, idx)}
                            className={`flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold cursor-pointer transition-colors ${
                              isSaved
                                ? 'bg-emerald-50 text-emerald-700 border border-emerald-200'
                                : 'gradient-brand text-white hover:opacity-95 disabled:opacity-50'
                            }`}
                          >
                            {savingTplIdx === idx ? (
                              <Loader2 className="w-3.5 h-3.5 animate-spin" />
                            ) : isSaved ? (
                              <Check className="w-3.5 h-3.5" />
                            ) : (
                              <BookmarkPlus className="w-3.5 h-3.5" />
                            )}
                            <span>{isSaved ? 'Đã lưu Kho mẫu' : 'Lưu vào Kho mẫu'}</span>
                          </button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  // Content Idea Miner mode
  return (
    <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card p-4 sm:p-5 space-y-4">
      <div className={`flex flex-wrap items-center justify-between gap-3 ${contentData || contentLoading || !compactEmpty ? 'pb-3 border-b border-slate-100' : ''}`}>
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-xl bg-slate-50 border border-slate-200 text-navy flex items-center justify-center shrink-0">
            <Film className="w-4 h-4 text-slate-700" strokeWidth={1.75} />
          </div>
          <div>
            <h3 className="text-sm font-bold text-navy">Đào Ý Tưởng Video TikTok &amp; Bài Facebook (Content Idea Miner)</h3>
            <p className="text-xs text-slate-500">
              AI quét bình luận &amp; tin nhắn thật của khách để gom Top 5 nỗi đau kế toán và viết sẵn Hook TikTok + dàn ý bài Facebook.
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Kênh quét"
            value={contentChannel}
            onChange={(e) => setContentChannel(e.target.value as 'all' | 'tiktok' | 'facebook')}
            className="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-50 border border-slate-200 text-navy"
          >
            <option value="all">Tất cả kênh</option>
            <option value="tiktok">Ưu tiên TikTok</option>
            <option value="facebook">Ưu tiên Facebook</option>
          </select>
          <select
            aria-label="Số ngày quét"
            value={contentDays}
            onChange={(e) => setContentDays(Number(e.target.value))}
            className="px-3 py-2 rounded-xl text-xs font-semibold bg-slate-50 border border-slate-200 text-navy"
          >
            <option value={7}>7 ngày qua</option>
            <option value={14}>14 ngày qua</option>
            <option value={30}>30 ngày qua</option>
          </select>
          <button
            type="button"
            disabled={contentLoading}
            onClick={() => runContentMining(Boolean(contentData))}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-sm hover:opacity-95 disabled:opacity-50 cursor-pointer"
          >
            {contentLoading ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : contentData ? <RefreshCw className="w-3.5 h-3.5" /> : <Flame className="w-3.5 h-3.5 text-gold-400" />}
            <span>{contentLoading ? 'AI đang quét comment & inbox...' : contentData ? 'Quét lại' : 'Đào ý tưởng ngay'}</span>
          </button>
        </div>
      </div>

      {!contentData && !contentLoading && !compactEmpty && (
        <div className="py-12 text-center space-y-2 rounded-2xl border border-dashed border-slate-200 bg-slate-50/60">
          <Film className="w-8 h-8 text-eztech mx-auto" />
          <p className="text-xs font-semibold text-navy">Biến câu hỏi thật của khách thành kịch bản Video &amp; Bài viết viral</p>
          <p className="text-xs text-slate-500 max-w-md mx-auto">
            Bấm <b>Đào ý tưởng ngay</b> để AI đọc bình luận &amp; tin nhắn tuần qua, tổng hợp Top 5 nỗi đau và viết sẵn 5 Hook TikTok + 5 dàn ý Facebook.
          </p>
        </div>
      )}

      {contentLoading && (
        <div className="py-14 flex flex-col items-center justify-center gap-3 text-xs text-slate-500">
          <Loader2 className="w-6 h-6 animate-spin text-eztech" />
          <span>Đang quét câu hỏi từ bình luận và tin nhắn khách hàng...</span>
        </div>
      )}

      {contentData && !contentLoading && (
        <div className="space-y-5">
          <div className="p-4 rounded-xl bg-amber-50/60 border border-amber-200/80 space-y-1">
            <div className="text-xs font-bold text-amber-800">
              Xu hướng khách quan tâm ({contentData.days} ngày • {contentData.sample_comments_count} bình luận + inbox mẫu)
            </div>
            <p className="text-xs text-navy leading-relaxed">{contentData.summary}</p>
          </div>

          {contentData.pain_points.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-xs font-bold text-navy uppercase tracking-wider">
                Top {contentData.pain_points.length} nỗi đau / câu hỏi xuất hiện nhiều nhất
              </h4>
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                {contentData.pain_points.map((pp, idx) => (
                  <div key={idx} className="p-3.5 rounded-xl bg-slate-50 border border-slate-200/80 space-y-1.5">
                    <div className="flex items-start gap-2">
                      <span className="w-5 h-5 rounded-md gradient-brand text-white text-[11px] font-bold flex items-center justify-center shrink-0">
                        {idx + 1}
                      </span>
                      <div className="min-w-0">
                        <div className="text-xs font-bold text-navy">{pp.topic}</div>
                        {pp.frequency_note && (
                          <div className="text-[11px] text-eztech font-medium">{pp.frequency_note}</div>
                        )}
                      </div>
                    </div>
                    {pp.sample_questions.length > 0 && (
                      <ul className="space-y-1 text-[11.5px] text-slate-600 pl-1">
                        {pp.sample_questions.map((q, qIdx) => (
                          <li key={qIdx} className="italic">• “{q}”</li>
                        ))}
                      </ul>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* TikTok Ideas */}
            <div className="space-y-2.5">
              <h4 className="text-xs font-bold text-navy flex items-center gap-1.5 uppercase tracking-wider">
                <Film className="w-3.5 h-3.5 text-rose-500" />
                5 Ý Tưởng Video TikTok (30–60s)
              </h4>
              <div className="space-y-2.5">
                {contentData.tiktok_ideas.map((item, idx) => {
                  const fullText = `Hook 3s: ${item.hook}\nGóc quay: ${item.angle}\nDàn ý:\n${item.outline.map((o) => `- ${o}`).join('\n')}\nCTA: ${item.cta}`;
                  return (
                    <div key={idx} className="p-3.5 rounded-xl bg-white border border-slate-200 shadow-xs space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div className="text-xs font-bold text-navy leading-snug">
                          #{idx + 1} Hook: “{item.hook}”
                        </div>
                        <button
                          type="button"
                          onClick={() => handleCopy(`tt_${idx}`, fullText)}
                          className="shrink-0 p-1.5 rounded-lg border border-slate-200 text-slate-500 hover:text-eztech hover:bg-eztech-light cursor-pointer"
                          title="Copy kịch bản TikTok"
                        >
                          {copiedKey === `tt_${idx}` ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                        </button>
                      </div>
                      {item.angle && <p className="text-[11.5px] text-slate-600"><b>Góc quay:</b> {item.angle}</p>}
                      {item.outline.length > 0 && (
                        <ul className="space-y-0.5 text-[11.5px] text-slate-700">
                          {item.outline.map((o, oIdx) => (
                            <li key={oIdx}>• {o}</li>
                          ))}
                        </ul>
                      )}
                      {item.cta && (
                        <div className="text-[11px] font-semibold text-eztech bg-eztech-light/60 px-2.5 py-1 rounded-lg">
                          CTA: {item.cta}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Facebook Ideas */}
            <div className="space-y-2.5">
              <h4 className="text-xs font-bold text-navy flex items-center gap-1.5 uppercase tracking-wider">
                <Facebook className="w-3.5 h-3.5 text-blue-600" />
                5 Ý Tưởng Bài Viết Facebook
              </h4>
              <div className="space-y-2.5">
                {contentData.facebook_ideas.map((item, idx) => {
                  const fullText = `[${item.format}] ${item.headline}\nDàn ý:\n${item.outline.map((o) => `- ${o}`).join('\n')}\nCTA: ${item.cta}`;
                  return (
                    <div key={idx} className="p-3.5 rounded-xl bg-white border border-slate-200 shadow-xs space-y-2">
                      <div className="flex items-start justify-between gap-2">
                        <div className="space-y-0.5">
                          <span className="inline-block px-1.5 py-0.5 rounded bg-blue-50 text-blue-700 border border-blue-200 text-[10px] font-semibold">
                            {item.format}
                          </span>
                          <div className="text-xs font-bold text-navy leading-snug">{item.headline}</div>
                        </div>
                        <button
                          type="button"
                          onClick={() => handleCopy(`fb_${idx}`, fullText)}
                          className="shrink-0 p-1.5 rounded-lg border border-slate-200 text-slate-500 hover:text-eztech hover:bg-eztech-light cursor-pointer"
                          title="Copy dàn ý bài Facebook"
                        >
                          {copiedKey === `fb_${idx}` ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                        </button>
                      </div>
                      {item.outline.length > 0 && (
                        <ul className="space-y-0.5 text-[11.5px] text-slate-700">
                          {item.outline.map((o, oIdx) => (
                            <li key={oIdx}>• {o}</li>
                          ))}
                        </ul>
                      )}
                      {item.cta && (
                        <div className="text-[11px] font-semibold text-blue-700 bg-blue-50/70 px-2.5 py-1 rounded-lg">
                          CTA: {item.cta}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
