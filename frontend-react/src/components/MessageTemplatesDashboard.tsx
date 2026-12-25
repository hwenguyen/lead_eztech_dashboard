import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  FileText,
  Copy,
  Check,
  Send,
  Plus,
  Pencil,
  Trash2,
  Search,
  Sparkles,
  RotateCcw,
  X,
  Image as ImageIcon,
  Loader2,
  Award,
  Layers,
} from 'lucide-react';
import {
  fetchMessageTemplates,
  saveMessageTemplate,
  deleteMessageTemplate,
  resetDefaultMessageTemplates,
  uploadTemplateImage,
  getTemplateImageUrl,
  type MessageTemplateItem,
  type TemplateImageMeta,
  type AuthUser,
} from '../services/api';
import { AccessibleModal } from './AccessibleModal';
import { AiInsightsPanels } from './AiInsightsPanels';
import { RoadmapPanel } from './RoadmapPanel';
import { showAppToast } from '../utils/toast';

export const DRAFT_BROADCAST_TEMPLATE_KEY = 'eztech_draft_broadcast_template';
export const DRAFT_BROADCAST_IMAGES_KEY = 'eztech_draft_broadcast_images';
const MAX_TEMPLATE_IMAGES = 5;
const MAX_TEMPLATE_IMAGE_BYTES = 5 * 1024 * 1024;
const ALLOWED_TEMPLATE_IMAGE_MIMES = ['image/jpeg', 'image/png', 'image/gif', 'image/webp'];

interface MessageTemplatesDashboardProps {
  currentUser: AuthUser;
  isAdmin: boolean;
  canUseBroadcast: boolean;
  onUseInBroadcast: (content: string) => void;
}

const QUICK_VARS = [
  { label: 'Anh/Chị', tag: '{gender_title}' },
  { label: 'anh/chị', tag: '{gender_title_lower}' },
  { label: 'Tên khách', tag: '{name}' },
  { label: 'Spintax Chào', tag: '{Dạ chào|Em chào|Chào}' },
];

export type CustomerPronoun = 'Anh' | 'Chị' | 'Em' | 'Anh/Chị';
export const PRONOUN_OPTIONS: CustomerPronoun[] = ['Anh', 'Chị', 'Em', 'Anh/Chị'];

export function applyPronounAndVars(
  content: string,
  pronoun: CustomerPronoun,
  customerName = ''
): string {
  const upper = pronoun;
  const lower = pronoun === 'Anh/Chị' ? 'anh/chị' : pronoun.toLowerCase();
  const cleanName = customerName.trim();

  let out = content.replace(/\{([^{}|]+\|[^{}]+)\}/g, (_, opts: string) => opts.split('|')[0] || '');

  // Khi khách là "Em" -> đổi vai người nhắn từ "em/Dạ chào" sang "anh/Anh chào" trước khi điền biến khách
  if (pronoun === 'Em') {
    out = out
      .replace(/(^|[\s\n])Dạ\s+chào(?=\s|\{|$)/g, '$1Anh chào')
      .replace(/(^|[\s\n])Dạ(?=\s+\{gender_title)/g, '$1Chào')
      .replace(/(^|[\s,.!?:;\n])Em(?=[\s,.!?:;\n]|$)/g, '$1Anh')
      .replace(/(^|[\s,.!?:;\n])em(?=[\s,.!?:;\n]|$)/g, '$1anh');
  }

  return out
    .replace(/\{gender_title\}/g, upper)
    .replace(/\{gender_title_lower\}/g, lower)
    .replace(/[ \t]*\{name\}/g, cleanName ? ` ${cleanName}` : '')
    .replace(/\{phone\}/g, '0912345678')
    .replace(/\{staff\}/g, 'Hiền Minh')
    .replace(/[ \t]+([,.!?:;])/g, '$1')
    .replace(/[ \t]{2,}/g, ' ')
    .trim();
}

function renderSampleText(content: string): string {
  return applyPronounAndVars(content, 'Chị', 'Minh');
}

export const MessageTemplatesDashboard: React.FC<MessageTemplatesDashboardProps> = ({
  currentUser,
  isAdmin,
  canUseBroadcast,
  onUseInBroadcast,
}) => {
  const [templates, setTemplates] = useState<MessageTemplateItem[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedCategory, setSelectedCategory] = useState<string>('all');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [previewSample, setPreviewSample] = useState<boolean>(false);
  const [showWinningAi, setShowWinningAi] = useState<boolean>(false);
  const [activeSection, setActiveSection] = useState<'templates' | 'roadmaps'>('templates');
  const [copiedId, setCopiedId] = useState<string | null>(null);

  // Modal thêm/sửa mẫu
  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [formTitle, setFormTitle] = useState('');
  const [formCategory, setFormCategory] = useState('Tư vấn / Khai thác');
  const [formContent, setFormContent] = useState('');
  const [formImages, setFormImages] = useState<TemplateImageMeta[]>([]);
  const [uploadingImages, setUploadingImages] = useState(false);
  const [saving, setSaving] = useState(false);
  const contentRef = useRef<HTMLTextAreaElement | null>(null);
  const imageInputRef = useRef<HTMLInputElement | null>(null);

  // Modal chỉnh sửa nhanh & chọn ngôi xưng khi bấm Sao chép
  const [copyTpl, setCopyTpl] = useState<MessageTemplateItem | null>(null);
  const [copyPronoun, setCopyPronoun] = useState<CustomerPronoun>('Chị');
  const [copyCustomerName, setCopyCustomerName] = useState<string>('');
  const [copyDraftText, setCopyDraftText] = useState<string>('');

  const loadTemplates = async () => {
    setLoading(true);
    try {
      const res = await fetchMessageTemplates();
      setTemplates(res.templates || []);
      setCategories(res.categories || []);
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể tải Kho tin nhắn mẫu.', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadTemplates();
  }, []);

  const filteredTemplates = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return templates.filter((tpl) => {
      if (selectedCategory !== 'all' && tpl.category !== selectedCategory) return false;
      if (!q) return true;
      return (
        tpl.title.toLowerCase().includes(q) ||
        tpl.content.toLowerCase().includes(q) ||
        tpl.category.toLowerCase().includes(q)
      );
    });
  }, [templates, selectedCategory, searchQuery]);

  const handleOpenCopyEditor = (tpl: MessageTemplateItem) => {
    const initialPronoun: CustomerPronoun = 'Chị';
    setCopyTpl(tpl);
    setCopyPronoun(initialPronoun);
    setCopyCustomerName('');
    setCopyDraftText(applyPronounAndVars(tpl.content, initialPronoun, ''));
  };

  const handleChangeCopyPronoun = (nextPronoun: CustomerPronoun) => {
    setCopyPronoun(nextPronoun);
    if (copyTpl) {
      setCopyDraftText(applyPronounAndVars(copyTpl.content, nextPronoun, copyCustomerName));
    }
  };

  const handleChangeCopyName = (nextName: string) => {
    setCopyCustomerName(nextName);
    if (copyTpl) {
      setCopyDraftText(applyPronounAndVars(copyTpl.content, copyPronoun, nextName));
    }
  };

  const handleConfirmCopy = async () => {
    if (!copyTpl || !copyDraftText.trim()) return;
    try {
      await navigator.clipboard.writeText(copyDraftText);
      setCopiedId(copyTpl.id);
      showAppToast(`Đã sao chép "${copyTpl.title}" (${copyPronoun})`, 'success');
      setCopyTpl(null);
      window.setTimeout(() => setCopiedId((prev) => (prev === copyTpl.id ? null : prev)), 1800);
    } catch {
      showAppToast('Trình duyệt không hỗ trợ sao chép tự động.', 'error');
    }
  };

  const handleSendBulk = (tpl: MessageTemplateItem) => {
    try {
      localStorage.setItem(DRAFT_BROADCAST_TEMPLATE_KEY, tpl.content);
      if (tpl.images && tpl.images.length > 0) {
        localStorage.setItem(DRAFT_BROADCAST_IMAGES_KEY, JSON.stringify(tpl.images));
      } else {
        localStorage.removeItem(DRAFT_BROADCAST_IMAGES_KEY);
      }
    } catch {
      // ignore storage errors
    }
    onUseInBroadcast(tpl.content);
  };

  const handleSendSingleViaCopilot = (tpl: MessageTemplateItem) => {
    window.dispatchEvent(
      new CustomEvent('eztech-copilot-prefill', {
        detail: {
          mode: 'send',
          templateId: tpl.id,
          rawContent: tpl.content,
          templateImages: tpl.images || [],
          message: applyPronounAndVars(tpl.content, 'Chị', ''),
        },
      })
    );
  };

  const openCreateModal = () => {
    setEditingId(undefined);
    setFormTitle('');
    setFormCategory(categories[0] || 'Tư vấn / Khai thác');
    setFormContent('');
    setFormImages([]);
    setModalOpen(true);
  };

  const openEditModal = (tpl: MessageTemplateItem) => {
    setEditingId(tpl.id);
    setFormTitle(tpl.title);
    setFormCategory(tpl.category);
    setFormContent(tpl.content);
    setFormImages(tpl.images || []);
    setModalOpen(true);
  };

  const handleTemplateImageSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    if (!files.length) return;

    const remainingSlots = MAX_TEMPLATE_IMAGES - formImages.length;
    if (remainingSlots <= 0) {
      showAppToast(`Mỗi mẫu chỉ lưu tối đa ${MAX_TEMPLATE_IMAGES} ảnh.`, 'error');
      return;
    }

    const picked = files.slice(0, remainingSlots);
    if (files.length > remainingSlots) {
      showAppToast(`Chỉ nhận thêm tối đa ${remainingSlots} ảnh (tổng ${MAX_TEMPLATE_IMAGES} ảnh/mẫu).`, 'info');
    }

    setUploadingImages(true);
    const uploadedList: TemplateImageMeta[] = [];
    try {
      for (const file of picked) {
        const mime = (file.type || '').toLowerCase() === 'image/jpg' ? 'image/jpeg' : (file.type || '').toLowerCase();
        if (!ALLOWED_TEMPLATE_IMAGE_MIMES.includes(mime)) {
          showAppToast(`Ảnh "${file.name}" không đúng định dạng JPG/PNG/GIF/WEBP.`, 'error');
          continue;
        }
        if (file.size > MAX_TEMPLATE_IMAGE_BYTES) {
          showAppToast(`Ảnh "${file.name}" vượt quá 5MB.`, 'error');
          continue;
        }
        const dataUrl = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ''));
          reader.onerror = () => reject(new Error(`Không thể đọc "${file.name}".`));
          reader.readAsDataURL(file);
        });
        const base64Part = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl;
        const res = await uploadTemplateImage({
          filename: file.name,
          content_type: mime,
          data_base64: base64Part,
        });
        if (res.image) {
          uploadedList.push(res.image);
        }
      }
      if (uploadedList.length > 0) {
        setFormImages((prev) => [...prev, ...uploadedList].slice(0, MAX_TEMPLATE_IMAGES));
        showAppToast(`Đã tải lên ${uploadedList.length} ảnh cho mẫu.`, 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || err?.message || 'Lỗi tải ảnh mẫu.', 'error');
    } finally {
      setUploadingImages(false);
    }
  };

  const insertVar = (tag: string) => {
    const el = contentRef.current;
    if (!el) {
      setFormContent((prev) => prev + tag);
      return;
    }
    const start = el.selectionStart || 0;
    const end = el.selectionEnd || 0;
    const next = formContent.slice(0, start) + tag + formContent.slice(end);
    setFormContent(next);
    window.requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(start + tag.length, start + tag.length);
    });
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formTitle.trim() || !formContent.trim() || saving) return;
    setSaving(true);
    try {
      const res = await saveMessageTemplate({
        id: editingId,
        title: formTitle.trim(),
        category: formCategory,
        content: formContent.trim(),
        images: formImages,
      });
      setTemplates(res.templates);
      setModalOpen(false);
      showAppToast(editingId ? 'Đã cập nhật mẫu tin nhắn.' : 'Đã thêm mẫu tin nhắn mới.', 'success');
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể lưu mẫu tin nhắn.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (tpl: MessageTemplateItem) => {
    if (!window.confirm(`Xóa mẫu "${tpl.title}" khỏi kho?`)) return;
    try {
      const res = await deleteMessageTemplate(tpl.id);
      setTemplates(res.templates);
      showAppToast('Đã xóa mẫu tin nhắn.', 'success');
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể xóa mẫu tin nhắn.', 'error');
    }
  };

  const handleResetDefaults = async () => {
    try {
      const res = await resetDefaultMessageTemplates();
      setTemplates(res.templates);
      showAppToast(
        res.added > 0 ? `Đã khôi phục ${res.added} mẫu mặc định.` : 'Các mẫu mặc định đều đã có sẵn.',
        'success'
      );
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể khôi phục mẫu mặc định.', 'error');
    }
  };

  const canModify = (tpl: MessageTemplateItem) =>
    isAdmin || (tpl.owner_username && tpl.owner_username === currentUser.username);

  return (
    <div className="space-y-4">
      {/* 2-tab switcher: Tin nhắn mẫu | Gửi lộ trình */}
      <div className="inline-flex p-1 rounded-xl bg-white border border-slate-200/80 shadow-card gap-1">
        <button
          type="button"
          onClick={() => setActiveSection('templates')}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
            activeSection === 'templates'
              ? 'bg-navy text-white shadow-xs'
              : 'text-slate-600 hover:text-navy hover:bg-slate-50'
          }`}
        >
          <FileText className="w-3.5 h-3.5" />
          <span>Tin nhắn mẫu</span>
        </button>
        <button
          type="button"
          onClick={() => setActiveSection('roadmaps')}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
            activeSection === 'roadmaps'
              ? 'bg-navy text-white shadow-xs'
              : 'text-slate-600 hover:text-navy hover:bg-slate-50'
          }`}
        >
          <Layers className="w-3.5 h-3.5" />
          <span>Gửi lộ trình</span>
        </button>
      </div>

      {activeSection === 'roadmaps' ? (
        <RoadmapPanel currentUser={currentUser} isAdmin={isAdmin} />
      ) : (
        <>
      {/* Thanh công cụ & tìm kiếm */}
      <div className="bg-white rounded-2xl border border-slate-200/80 shadow-card p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-xl gradient-brand text-white flex items-center justify-center shadow-xs">
              <FileText className="w-4 h-4 text-gold-400" />
            </div>
            <div>
              <h3 className="text-sm font-bold text-navy">Kho Tin Nhắn Mẫu ({filteredTemplates.length})</h3>
              <p className="text-xs text-slate-500">
                Sao chép 1 chạm hoặc đẩy thẳng sang Bot Gửi Tin Hàng Loạt / Trợ lý AI.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => setShowWinningAi((v) => !v)}
              className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold border transition-colors cursor-pointer ${
                showWinningAi
                  ? 'gradient-brand text-white border-transparent shadow-xs'
                  : 'bg-white border-slate-200 text-navy hover:bg-slate-50'
              }`}
            >
              <Award className={`w-3.5 h-3.5 ${showWinningAi ? 'text-gold-400' : 'text-slate-500'}`} strokeWidth={1.75} />
              <span>{showWinningAi ? 'Ẩn phân tích Top Sale' : 'Mẫu chốt Top Sale (AI)'}</span>
            </button>

            <button
              type="button"
              onClick={() => setPreviewSample((v) => !v)}
              className={`px-3 py-2 rounded-xl text-xs font-semibold border transition-colors cursor-pointer ${
                previewSample
                  ? 'bg-eztech-light border-eztech-border text-eztech'
                  : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
              }`}
            >
              {previewSample ? 'Đang xem thử (Chị Minh)' : 'Xem thử tên mẫu'}
            </button>

            {isAdmin && (
              <button
                type="button"
                onClick={handleResetDefaults}
                className="px-3 py-2 rounded-xl text-xs font-semibold border border-slate-200 bg-white hover:bg-slate-50 text-slate-600 flex items-center gap-1.5 cursor-pointer"
                title="Khôi phục các mẫu mặc định bị thiếu"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span className="hidden sm:inline">Mẫu mặc định</span>
              </button>
            )}

            <button
              type="button"
              onClick={openCreateModal}
              className="px-3.5 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-sm hover:opacity-95 flex items-center gap-1.5 cursor-pointer"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Thêm mẫu mới</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 pt-1">
          <div className="relative flex-1 min-w-[220px]">
            <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Tìm theo tiêu đề hoặc nội dung tin nhắn..."
              className="w-full pl-9 pr-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
            />
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() => setSelectedCategory('all')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
                selectedCategory === 'all'
                  ? 'gradient-brand text-white'
                  : 'bg-slate-100 text-slate-600 hover:text-navy'
              }`}
            >
              Tất cả
            </button>
            {categories.map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setSelectedCategory(cat)}
                className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors cursor-pointer ${
                  selectedCategory === cat
                    ? 'gradient-brand text-white'
                    : 'bg-slate-100 text-slate-600 hover:text-navy'
                }`}
              >
                {cat}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Khối AI phân tích Mẫu chốt Top Sale (lưu trực tiếp vào Kho mẫu) */}
      {showWinningAi && (
        <AiInsightsPanels mode="winning" onTemplateSaved={loadTemplates} />
      )}

      {/* Danh sách thẻ mẫu tin nhắn */}
      {loading ? (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {[0, 1, 2].map((i) => (
            <div key={i} className="bg-white rounded-2xl border border-slate-200/80 p-5 space-y-3 animate-pulse">
              <div className="h-4 w-32 bg-slate-200 rounded" />
              <div className="h-20 bg-slate-100 rounded-xl" />
              <div className="h-8 bg-slate-100 rounded-lg" />
            </div>
          ))}
        </div>
      ) : filteredTemplates.length === 0 ? (
        <div className="bg-white rounded-2xl border border-dashed border-slate-300 p-10 text-center space-y-2">
          <FileText className="w-8 h-8 text-slate-300 mx-auto" />
          <p className="text-xs font-medium text-slate-500">
            Không tìm thấy mẫu tin nhắn phù hợp. Bạn có thể bấm &ldquo;Thêm mẫu mới&rdquo; ở góc trên.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filteredTemplates.map((tpl) => {
            const displayedText = previewSample ? renderSampleText(tpl.content) : tpl.content;
            const isCopied = copiedId === tpl.id;
            return (
              <article
                key={tpl.id}
                className="bg-white rounded-2xl border border-slate-200/80 shadow-card hover:shadow-card-hover transition-all p-4 flex flex-col justify-between gap-3"
              >
                <div className="space-y-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="space-y-1 min-w-0">
                      <span className="inline-block px-2 py-0.5 rounded-md bg-eztech-light text-eztech text-[10.5px] font-semibold">
                        {tpl.category}
                      </span>
                      <h4 className="text-[13px] font-bold text-navy leading-snug">{tpl.title}</h4>
                    </div>
                    {canModify(tpl) && (
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          onClick={() => openEditModal(tpl)}
                          title="Sửa mẫu"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-eztech hover:bg-eztech-light transition-colors cursor-pointer"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDelete(tpl)}
                          title="Xóa mẫu"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    )}
                  </div>

                  <div className="p-3 rounded-xl bg-slate-50 border border-slate-200/70 text-xs text-slate-700 whitespace-pre-wrap leading-relaxed max-h-[160px] overflow-y-auto custom-scrollbar">
                    {displayedText}
                  </div>

                  {tpl.images && tpl.images.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                      {tpl.images.map((img) => (
                        <a
                          key={img.id}
                          href={getTemplateImageUrl(img.id)}
                          target="_blank"
                          rel="noopener noreferrer"
                          title={img.filename}
                          className="w-11 h-11 rounded-lg border border-slate-200 overflow-hidden bg-slate-100 hover:border-eztech transition-colors shrink-0"
                        >
                          <img
                            src={getTemplateImageUrl(img.id)}
                            alt={img.filename}
                            loading="lazy"
                            className="w-full h-full object-cover"
                          />
                        </a>
                      ))}
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-50 border border-amber-200 text-amber-800 text-[10.5px] font-semibold">
                        <ImageIcon className="w-3 h-3" />
                        {tpl.images.length} ảnh
                      </span>
                    </div>
                  )}
                </div>

                <div className="space-y-2 pt-1 border-t border-slate-100">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleOpenCopyEditor(tpl)}
                      className={`flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold border transition-all cursor-pointer ${
                        isCopied
                          ? 'bg-emerald-50 border-emerald-200 text-emerald-700'
                          : 'bg-white border-slate-200 text-navy hover:bg-slate-50'
                      }`}
                    >
                      {isCopied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                      <span>{isCopied ? 'Đã copy' : 'Sao chép'}</span>
                    </button>

                    {canUseBroadcast ? (
                      <button
                        type="button"
                        onClick={() => handleSendBulk(tpl)}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-xs hover:opacity-95 transition-all cursor-pointer"
                      >
                        <Send className="w-3.5 h-3.5" />
                        <span>Gửi hàng loạt</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={() => handleSendSingleViaCopilot(tpl)}
                        className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-xs hover:opacity-95 transition-all cursor-pointer"
                      >
                        <Sparkles className="w-3.5 h-3.5 text-gold-400" />
                        <span>Gửi nhanh (AI)</span>
                      </button>
                    )}
                  </div>
                  {canUseBroadcast && (
                    <button
                      type="button"
                      onClick={() => handleSendSingleViaCopilot(tpl)}
                      className="w-full inline-flex items-center justify-center gap-1.5 px-3 py-1.5 rounded-lg text-[11px] font-medium text-slate-500 hover:text-eztech hover:bg-eztech-light transition-colors cursor-pointer"
                    >
                      <Sparkles className="w-3 h-3" />
                      <span>Gửi cho 1 SĐT qua Trợ lý AI góc màn hình</span>
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* Modal thêm / sửa mẫu tin nhắn */}
      <AccessibleModal
        isOpen={modalOpen}
        onClose={() => setModalOpen(false)}
        labelledBy="template-modal-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-card-hover w-full max-w-lg p-5 space-y-4"
      >
        <div className="flex items-center justify-between">
          <h4 id="template-modal-heading" className="text-sm font-bold text-navy">
            {editingId ? 'Chỉnh sửa mẫu tin nhắn' : 'Thêm mẫu tin nhắn mới'}
          </h4>
          <button
            type="button"
            onClick={() => setModalOpen(false)}
            className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 cursor-pointer"
            aria-label="Đóng"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSave} className="space-y-3">
          <div>
            <label htmlFor="tpl-title-input" className="block text-xs font-semibold text-navy mb-1">
              Tiêu đề mẫu *
            </label>
            <input
              id="tpl-title-input"
              type="text"
              required
              value={formTitle}
              onChange={(e) => setFormTitle(e.target.value)}
              placeholder="VD: Remind — Mời tham gia học thử cuối tuần"
              className="w-full px-3 py-2 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
            />
          </div>

          <div>
            <label htmlFor="tpl-cat-select" className="block text-xs font-semibold text-navy mb-1">
              Danh mục
            </label>
            <select
              id="tpl-cat-select"
              value={formCategory}
              onChange={(e) => setFormCategory(e.target.value)}
              className="w-full px-3 py-2 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
            >
              {categories.map((cat) => (
                <option key={cat} value={cat}>
                  {cat}
                </option>
              ))}
            </select>
          </div>

          <div>
            <div className="flex flex-wrap items-center justify-between gap-1.5 mb-1.5">
              <label htmlFor="tpl-content-input" className="text-xs font-semibold text-navy">
                Nội dung tin nhắn *
              </label>
              <div className="flex flex-wrap items-center gap-1">
                {QUICK_VARS.map((v) => (
                  <button
                    key={v.tag}
                    type="button"
                    onClick={() => insertVar(v.tag)}
                    className="px-2 py-0.5 rounded bg-slate-100 hover:bg-eztech-light hover:text-eztech text-[10.5px] font-mono border border-slate-200 cursor-pointer"
                  >
                    +{v.label}
                  </button>
                ))}
              </div>
            </div>
            <textarea
              ref={contentRef}
              id="tpl-content-input"
              required
              rows={6}
              value={formContent}
              onChange={(e) => setFormContent(e.target.value)}
              onKeyDown={(e) => {
                if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                  e.preventDefault();
                  e.currentTarget.form?.requestSubmit();
                }
              }}
              placeholder="Nhập nội dung tin nhắn (hỗ trợ {gender_title}, {name} và Spintax {Dạ chào|Em chào} — Ctrl+Enter để lưu)..."
              className="w-full px-3 py-2 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed"
            />
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <label className="text-xs font-semibold text-navy flex items-center gap-1.5">
                <ImageIcon className="w-3.5 h-3.5 text-eztech" />
                <span>Ảnh đính kèm mẫu ({formImages.length}/{MAX_TEMPLATE_IMAGES})</span>
              </label>
              <input
                ref={imageInputRef}
                type="file"
                accept="image/jpeg,image/png,image/gif,image/webp"
                multiple
                className="hidden"
                onChange={handleTemplateImageSelect}
              />
              <button
                type="button"
                disabled={uploadingImages || formImages.length >= MAX_TEMPLATE_IMAGES}
                onClick={() => imageInputRef.current?.click()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold bg-eztech-light text-eztech hover:bg-eztech-border/50 disabled:opacity-45 cursor-pointer"
              >
                {uploadingImages ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                <span>{uploadingImages ? 'Đang tải ảnh...' : 'Thêm ảnh'}</span>
              </button>
            </div>
            {formImages.length > 0 && (
              <div className="flex flex-wrap gap-2 p-2.5 rounded-xl bg-slate-50 border border-slate-200/80">
                {formImages.map((img) => (
                  <div
                    key={img.id}
                    className="relative group w-16 h-16 rounded-xl border border-slate-200 overflow-hidden bg-white"
                    title={img.filename}
                  >
                    <img
                      src={getTemplateImageUrl(img.id)}
                      alt={img.filename}
                      className="w-full h-full object-cover"
                    />
                    <button
                      type="button"
                      onClick={() => setFormImages((prev) => prev.filter((x) => x.id !== img.id))}
                      title="Gỡ ảnh này"
                      className="absolute top-1 right-1 w-5 h-5 rounded-full bg-slate-900/75 text-white flex items-center justify-center opacity-90 hover:bg-rose-600 cursor-pointer"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="flex items-center justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setModalOpen(false)}
              className="px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 cursor-pointer"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={saving || uploadingImages}
              className="px-4 py-2 rounded-xl text-xs font-semibold gradient-brand text-white hover:opacity-95 disabled:opacity-50 cursor-pointer"
            >
              {saving ? 'Đang lưu...' : editingId ? 'Lưu thay đổi' : 'Lưu mẫu mới'}
            </button>
          </div>
        </form>
      </AccessibleModal>

      {/* Modal chỉnh sửa nhanh, chọn ngôi xưng & sao chép */}
      <AccessibleModal
        isOpen={Boolean(copyTpl)}
        onClose={() => setCopyTpl(null)}
        labelledBy="copy-editor-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-card-hover w-full max-w-2xl p-5 space-y-4"
      >
        <div className="flex items-start justify-between gap-3">
          <div>
            <span className="inline-block px-2 py-0.5 rounded-md bg-eztech-light text-eztech text-[10.5px] font-semibold mb-1">
              {copyTpl?.category}
            </span>
            <h4 id="copy-editor-heading" className="text-sm font-bold text-navy">
              Chỉnh sửa &amp; Sao chép: {copyTpl?.title}
            </h4>
          </div>
          <button
            type="button"
            onClick={() => setCopyTpl(null)}
            className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 cursor-pointer"
            aria-label="Đóng"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-3 p-3 rounded-xl bg-slate-50 border border-slate-200/80">
          <div className="space-y-1">
            <span className="block text-[11px] font-semibold text-slate-600">Chọn ngôi xưng khách:</span>
            <div className="inline-flex items-center gap-1 p-1 rounded-lg bg-white border border-slate-200">
              {PRONOUN_OPTIONS.map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => handleChangeCopyPronoun(p)}
                  className={`px-3 py-1 rounded-md text-xs font-semibold transition-all cursor-pointer ${
                    copyPronoun === p
                      ? 'gradient-brand text-white shadow-xs'
                      : 'text-slate-600 hover:text-navy hover:bg-slate-100'
                  }`}
                >
                  {p}
                </button>
              ))}
            </div>
          </div>

          <div className="flex-1 min-w-[180px] space-y-1">
            <label htmlFor="copy-customer-name" className="block text-[11px] font-semibold text-slate-600">
              Tên khách hàng (tuỳ chọn):
            </label>
            <input
              id="copy-customer-name"
              type="text"
              value={copyCustomerName}
              onChange={(e) => handleChangeCopyName(e.target.value)}
              placeholder="VD: Minh, Lan... (để trống nếu không cần tên)"
              className="w-full px-3 py-1.5 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech text-navy"
            />
          </div>
        </div>

        <div>
          <div className="flex items-center justify-between mb-1.5">
            <label htmlFor="copy-editor-textarea" className="text-xs font-semibold text-navy">
              Nội dung tin nhắn (có thể sửa trực tiếp trước khi copy)
            </label>
            <span className="text-[11px] text-slate-400 font-mono">{copyDraftText.length} ký tự</span>
          </div>
          <textarea
            id="copy-editor-textarea"
            rows={9}
            value={copyDraftText}
            onChange={(e) => setCopyDraftText(e.target.value)}
            onKeyDown={(e) => {
              if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
                e.preventDefault();
                void handleConfirmCopy();
              }
            }}
            className="w-full px-3.5 py-2.5 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed custom-scrollbar"
          />
        </div>

        {copyTpl?.images && copyTpl.images.length > 0 && (
          <div className="space-y-1.5 p-2.5 rounded-xl bg-slate-50 border border-slate-200/80">
            <span className="block text-[11px] font-semibold text-navy">
              Ảnh lưu sẵn của mẫu ({copyTpl.images.length} ảnh — bấm để mở/tải):
            </span>
            <div className="flex flex-wrap gap-2">
              {copyTpl.images.map((img) => (
                <a
                  key={img.id}
                  href={getTemplateImageUrl(img.id)}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={img.filename}
                  className="w-14 h-14 rounded-lg border border-slate-200 overflow-hidden bg-white hover:border-eztech"
                >
                  <img
                    src={getTemplateImageUrl(img.id)}
                    alt={img.filename}
                    className="w-full h-full object-cover"
                  />
                </a>
              ))}
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
          <button
            type="button"
            onClick={() => copyTpl && setCopyDraftText(applyPronounAndVars(copyTpl.content, copyPronoun, copyCustomerName))}
            className="px-3 py-2 rounded-xl text-xs font-medium text-slate-500 hover:text-navy hover:bg-slate-100 flex items-center gap-1.5 cursor-pointer"
          >
            <RotateCcw className="w-3.5 h-3.5" />
            <span>Đặt lại theo mẫu</span>
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setCopyTpl(null)}
              className="px-3.5 py-2 rounded-xl text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 cursor-pointer"
            >
              Đóng
            </button>
            <button
              type="button"
              onClick={handleConfirmCopy}
              className="px-4 py-2 rounded-xl text-xs font-semibold gradient-brand text-white shadow-sm hover:opacity-95 flex items-center gap-1.5 cursor-pointer"
            >
              <Copy className="w-3.5 h-3.5" />
              <span>Sao chép tin nhắn</span>
            </button>
          </div>
        </div>
      </AccessibleModal>
        </>
      )}
    </div>
  );
};
