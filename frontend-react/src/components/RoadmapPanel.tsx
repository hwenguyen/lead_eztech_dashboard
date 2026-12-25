import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Plus,
  Send,
  Pencil,
  Trash2,
  ArrowUp,
  ArrowDown,
  FileText,
  Image as ImageIcon,
  FileUp,
  Search,
  Loader2,
  X,
  CheckCircle2,
  AlertCircle,
  ExternalLink,
  Layers,
  MessageSquare,
} from 'lucide-react';
import {
  fetchRoadmapPacks,
  saveRoadmapPack,
  deleteRoadmapPack,
  uploadTemplateImage,
  getTemplateImageUrl,
  lookupRoadmapRecipients,
  sendRoadmapPack,
  isAbortError,
  type AuthUser,
  type RoadmapPackItem,
  type RoadmapStepItem,
  type RoadmapStepKind,
  type RoadmapRecipientOption,
  type RoadmapSendResponse,
  type TemplateImageMeta,
} from '../services/api';
import { AccessibleModal } from './AccessibleModal';
import {
  applyPronounAndVars,
  PRONOUN_OPTIONS,
  type CustomerPronoun,
} from './MessageTemplatesDashboard';
import { detectCustomerPronoun } from '../utils/pronoun';
import { showAppToast } from '../utils/toast';

interface RoadmapPanelProps {
  currentUser: AuthUser;
  isAdmin: boolean;
}

const MAX_STEPS = 10;
const MAX_FILES_PER_STEP = 5;
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const MAX_PDF_BYTES = 10 * 1024 * 1024;
const ALLOWED_IMG_MIMES = ['image/jpeg', 'image/png', 'image/gif', 'image/webp'];

const QUICK_VARS = [
  { label: 'Anh/Chị', tag: '{gender_title}' },
  { label: 'anh/chị', tag: '{gender_title_lower}' },
  { label: 'Tên khách', tag: '{name}' },
];

const makeLocalStepId = () => `rms_${Math.random().toString(36).slice(2, 10)}`;

const formatBytes = (bytes?: number) => {
  if (!bytes || bytes <= 0) return '';
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
};

const readFileAsBase64 = (file: File): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      resolve(raw.includes(',') ? raw.split(',')[1] : raw);
    };
    reader.onerror = () => reject(new Error(`Không thể đọc file "${file.name}".`));
    reader.readAsDataURL(file);
  });

export const RoadmapPanel: React.FC<RoadmapPanelProps> = ({ currentUser, isAdmin }) => {
  const [roadmaps, setRoadmaps] = useState<RoadmapPackItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);

  // Create / Edit modal state
  const [editorOpen, setEditorOpen] = useState<boolean>(false);
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [formTitle, setFormTitle] = useState<string>('');
  const [formDesc, setFormDesc] = useState<string>('');
  const [formSteps, setFormSteps] = useState<RoadmapStepItem[]>([]);
  const [uploadingStepId, setUploadingStepId] = useState<string | null>(null);
  const [saving, setSaving] = useState<boolean>(false);

  // Send Roadmap modal state
  const [sendingPack, setSendingPack] = useState<RoadmapPackItem | null>(null);
  const [recipientQuery, setRecipientQuery] = useState<string>('');
  const [recipientLoading, setRecipientLoading] = useState<boolean>(false);
  const [recipientOptions, setRecipientOptions] = useState<RoadmapRecipientOption[]>([]);
  const [selectedRecipient, setSelectedRecipient] = useState<RoadmapRecipientOption | null>(null);
  const [sendPronoun, setSendPronoun] = useState<CustomerPronoun>('Chị');
  const [sendStepsDraft, setSendStepsDraft] = useState<
    Array<RoadmapStepItem & { enabled: boolean; renderedContent: string }>
  >([]);
  const [sendingNow, setSendingNow] = useState<boolean>(false);
  const [sendResult, setSendResult] = useState<RoadmapSendResponse | null>(null);

  const fileInputRefs = useRef<Record<string, HTMLInputElement | null>>({});

  const loadRoadmaps = async () => {
    setLoading(true);
    try {
      const res = await fetchRoadmapPacks();
      setRoadmaps(res.roadmaps || []);
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể tải danh sách bộ lộ trình.', 'error');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadRoadmaps();
  }, []);

  // Live debounced recipient lookup when Send modal is open
  useEffect(() => {
    if (!sendingPack) return;
    const kw = recipientQuery.trim();
    if (kw.length < 2) {
      setRecipientOptions([]);
      return;
    }
    const ctrl = new AbortController();
    const timer = window.setTimeout(async () => {
      setRecipientLoading(true);
      try {
        const res = await lookupRoadmapRecipients(kw, ctrl.signal);
        if (!ctrl.signal.aborted) {
          setRecipientOptions(res.items || []);
        }
      } catch (err: any) {
        if (!isAbortError(err) && !ctrl.signal.aborted) {
          showAppToast(err?.response?.data?.detail || 'Lỗi tìm kiếm khách hàng.', 'error');
        }
      } finally {
        if (!ctrl.signal.aborted) setRecipientLoading(false);
      }
    }, 300);

    return () => {
      window.clearTimeout(timer);
      ctrl.abort();
    };
  }, [sendingPack, recipientQuery]);

  const canModify = (rm: RoadmapPackItem) =>
    isAdmin || !rm.owner_username || rm.owner_username === currentUser.username;

  const openCreateModal = () => {
    setEditingId(undefined);
    setFormTitle('');
    setFormDesc('');
    setFormSteps([{ id: makeLocalStepId(), kind: 'text', content: '', files: [] }]);
    setEditorOpen(true);
  };

  const openEditModal = (rm: RoadmapPackItem) => {
    setEditingId(rm.id);
    setFormTitle(rm.title);
    setFormDesc(rm.description || '');
    setFormSteps(
      (rm.steps || []).map((st) => ({
        id: st.id || makeLocalStepId(),
        kind: st.kind,
        content: st.content || '',
        files: st.files || [],
      }))
    );
    setEditorOpen(true);
  };

  const addStep = (kind: RoadmapStepKind) => {
    if (formSteps.length >= MAX_STEPS) {
      showAppToast(`Mỗi bộ lộ trình tối đa ${MAX_STEPS} bước.`, 'info');
      return;
    }
    setFormSteps((prev) => [...prev, { id: makeLocalStepId(), kind, content: '', files: [] }]);
  };

  const moveStep = (idx: number, dir: -1 | 1) => {
    const target = idx + dir;
    if (target < 0 || target >= formSteps.length) return;
    setFormSteps((prev) => {
      const copy = [...prev];
      const [item] = copy.splice(idx, 1);
      copy.splice(target, 0, item);
      return copy;
    });
  };

  const removeStep = (id: string) => {
    setFormSteps((prev) => prev.filter((s) => s.id !== id));
  };

  const updateStepContent = (id: string, content: string) => {
    setFormSteps((prev) => prev.map((s) => (s.id === id ? { ...s, content } : s)));
  };

  const removeStepFile = (stepId: string, fileId: string) => {
    setFormSteps((prev) =>
      prev.map((s) => (s.id === stepId ? { ...s, files: s.files.filter((f) => f.id !== fileId) } : s))
    );
  };

  const handleUploadStepFiles = async (
    step: RoadmapStepItem,
    e: React.ChangeEvent<HTMLInputElement>
  ) => {
    const files = Array.from(e.target.files || []);
    e.target.value = '';
    if (!files.length) return;

    const maxForKind = step.kind === 'pdf' ? 3 : MAX_FILES_PER_STEP;
    const slots = maxForKind - step.files.length;
    if (slots <= 0) {
      showAppToast(`Bước này đã đạt tối đa ${maxForKind} tệp.`, 'info');
      return;
    }

    const picked = files.slice(0, slots);
    setUploadingStepId(step.id);
    const uploaded: TemplateImageMeta[] = [];
    try {
      for (const f of picked) {
        const rawMime = (f.type || '').toLowerCase();
        const mime =
          rawMime === 'image/jpg'
            ? 'image/jpeg'
            : !rawMime && f.name.toLowerCase().endsWith('.pdf')
            ? 'application/pdf'
            : rawMime;

        if (step.kind === 'pdf') {
          if (mime !== 'application/pdf' && !f.name.toLowerCase().endsWith('.pdf')) {
            showAppToast(`"${f.name}" không phải file PDF.`, 'error');
            continue;
          }
          if (f.size > MAX_PDF_BYTES) {
            showAppToast(`File PDF "${f.name}" vượt quá 10MB.`, 'error');
            continue;
          }
        } else {
          if (!ALLOWED_IMG_MIMES.includes(mime)) {
            showAppToast(`"${f.name}" không phải định dạng ảnh hỗ trợ (JPG/PNG/GIF/WEBP).`, 'error');
            continue;
          }
          if (f.size > MAX_IMAGE_BYTES) {
            showAppToast(`Ảnh "${f.name}" vượt quá 5MB.`, 'error');
            continue;
          }
        }

        const b64 = await readFileAsBase64(f);
        const res = await uploadTemplateImage({
          filename: f.name,
          content_type: step.kind === 'pdf' ? 'application/pdf' : mime,
          data_base64: b64,
        });
        if (res.image) uploaded.push(res.image);
      }
      if (uploaded.length > 0) {
        setFormSteps((prev) =>
          prev.map((s) =>
            s.id === step.id ? { ...s, files: [...s.files, ...uploaded].slice(0, maxForKind) } : s
          )
        );
        showAppToast(`Đã tải lên ${uploaded.length} tệp.`, 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || err?.message || 'Tải tệp thất bại.', 'error');
    } finally {
      setUploadingStepId(null);
    }
  };

  const handleSaveRoadmap = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formTitle.trim()) {
      showAppToast('Vui lòng nhập tên bộ lộ trình.', 'error');
      return;
    }
    const validSteps = formSteps.filter((st) =>
      st.kind === 'text' ? st.content.trim().length > 0 : st.files.length > 0
    );
    if (validSteps.length === 0) {
      showAppToast('Bộ lộ trình cần ít nhất 1 bước có nội dung hoặc tệp đính kèm.', 'error');
      return;
    }
    setSaving(true);
    try {
      const res = await saveRoadmapPack({
        id: editingId,
        title: formTitle.trim(),
        description: formDesc.trim(),
        steps: validSteps,
      });
      setRoadmaps(res.roadmaps || []);
      setEditorOpen(false);
      showAppToast(editingId ? 'Đã cập nhật bộ lộ trình.' : 'Đã tạo bộ lộ trình mới.', 'success');
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể lưu bộ lộ trình.', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteRoadmap = async (rm: RoadmapPackItem) => {
    if (!window.confirm(`Xóa bộ lộ trình "${rm.title}"?`)) return;
    try {
      const res = await deleteRoadmapPack(rm.id);
      setRoadmaps(res.roadmaps || []);
      showAppToast('Đã xóa bộ lộ trình.', 'success');
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể xóa bộ lộ trình.', 'error');
    }
  };

  const rebuildSendDraft = (
    pack: RoadmapPackItem,
    pronoun: CustomerPronoun,
    customerName: string
  ) => {
    setSendStepsDraft(
      (pack.steps || []).map((st) => ({
        ...st,
        enabled: true,
        renderedContent:
          st.kind === 'text' ? applyPronounAndVars(st.content || '', pronoun, customerName) : '',
      }))
    );
  };

  const openSendModal = (pack: RoadmapPackItem) => {
    setSendingPack(pack);
    setRecipientQuery('');
    setRecipientOptions([]);
    setSelectedRecipient(null);
    setSendPronoun('Chị');
    setSendResult(null);
    rebuildSendDraft(pack, 'Chị', '');
  };

  const handleSelectRecipient = (opt: RoadmapRecipientOption) => {
    setSelectedRecipient(opt);
    setSendResult(null);
    const detected = detectCustomerPronoun({ name: opt.name });
    setSendPronoun(detected.pronoun);
    if (sendingPack) {
      rebuildSendDraft(sendingPack, detected.pronoun, opt.name || '');
    }
  };

  const handleChangeSendPronoun = (nextPronoun: CustomerPronoun) => {
    setSendPronoun(nextPronoun);
    if (sendingPack) {
      setSendStepsDraft((prev) =>
        prev.map((st) => ({
          ...st,
          renderedContent:
            st.kind === 'text'
              ? applyPronounAndVars(st.content || '', nextPronoun, selectedRecipient?.name || '')
              : '',
        }))
      );
    }
  };

  const enabledStepsCount = useMemo(
    () => sendStepsDraft.filter((s) => s.enabled).length,
    [sendStepsDraft]
  );

  const handleConfirmSendRoadmap = async () => {
    if (!sendingPack || !selectedRecipient) {
      showAppToast('Vui lòng chọn khách hàng nhận lộ trình.', 'error');
      return;
    }
    if (!selectedRecipient.has_token) {
      showAppToast(
        `Kênh "${selectedRecipient.page_name}" chưa có Pancake Token. Vào Bot Gửi Tin để cấu hình.`,
        'error'
      );
      return;
    }
    const activeSteps = sendStepsDraft
      .filter((s) => s.enabled)
      .map((s) => ({
        kind: s.kind,
        content: s.kind === 'text' ? s.renderedContent.trim() : '',
        file_ids: s.kind === 'text' ? [] : s.files.map((f) => f.id),
      }))
      .filter((s) => (s.kind === 'text' ? s.content.length > 0 : s.file_ids.length > 0));

    if (activeSteps.length === 0) {
      showAppToast('Hãy chọn ít nhất 1 bước để gửi.', 'error');
      return;
    }

    setSendingNow(true);
    setSendResult(null);
    try {
      const res = await sendRoadmapPack({
        conversation_id: selectedRecipient.conversation_id,
        page_id: selectedRecipient.page_id,
        roadmap_id: sendingPack.id,
        steps: activeSteps,
      });
      setSendResult(res);
      if (res.ok) {
        showAppToast(
          `Đã gửi xong ${res.sent_count} bước lộ trình tới ${res.recipient_name}.`,
          'success'
        );
      } else {
        showAppToast(
          `Gửi xong ${res.sent_count} bước, lỗi ${res.failed_count} bước.`,
          'error'
        );
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Gửi lộ trình thất bại.', 'error');
    } finally {
      setSendingNow(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Action Bar */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card px-5 py-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Layers className="w-4 h-4 text-eztech" />
          <h3 className="text-sm font-semibold text-navy">
            Bộ lộ trình ({roadmaps.length})
          </h3>
        </div>
        <button
          type="button"
          onClick={openCreateModal}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold bg-navy hover:bg-eztech text-white transition-colors cursor-pointer"
        >
          <Plus className="w-3.5 h-3.5" />
          <span>Tạo bộ lộ trình mới</span>
        </button>
      </div>

      {/* Roadmap Packs Grid */}
      {loading ? (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {[0, 1].map((i) => (
            <div key={i} className="bg-white rounded-xl border border-slate-200/80 p-5 space-y-3 animate-pulse">
              <div className="h-4 w-48 bg-slate-200 rounded" />
              <div className="h-24 bg-slate-100 rounded-lg" />
            </div>
          ))}
        </div>
      ) : roadmaps.length === 0 ? (
        <div className="bg-white rounded-xl border border-dashed border-slate-300 p-10 text-center space-y-2">
          <Layers className="w-8 h-8 text-slate-300 mx-auto" />
          <p className="text-xs text-slate-500">Chưa có bộ lộ trình nào. Bấm “Tạo bộ lộ trình mới” để bắt đầu.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {roadmaps.map((rm) => {
            const textCount = rm.steps.filter((s) => s.kind === 'text').length;
            const imgCount = rm.steps
              .filter((s) => s.kind === 'images')
              .reduce((sum, s) => sum + (s.files?.length || 0), 0);
            const pdfCount = rm.steps
              .filter((s) => s.kind === 'pdf')
              .reduce((sum, s) => sum + (s.files?.length || 0), 0);

            return (
              <article
                key={rm.id}
                className="bg-white rounded-xl border border-slate-200/80 shadow-card p-5 flex flex-col justify-between gap-4"
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <h4 className="text-sm font-bold text-navy">{rm.title}</h4>
                      {rm.description && (
                        <p className="text-xs text-slate-500">{rm.description}</p>
                      )}
                      <div className="flex flex-wrap items-center gap-1.5 pt-1 text-[11px] tabular-nums">
                        {textCount > 0 && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 text-slate-700 font-medium">
                            <MessageSquare className="w-3 h-3" />
                            {textCount} tin nhắn
                          </span>
                        )}
                        {imgCount > 0 && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-eztech-light text-eztech font-medium">
                            <ImageIcon className="w-3 h-3" />
                            {imgCount} ảnh
                          </span>
                        )}
                        {pdfCount > 0 && (
                          <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-rose-50 text-rose-700 font-medium">
                            <FileText className="w-3 h-3" />
                            {pdfCount} PDF
                          </span>
                        )}
                      </div>
                    </div>

                    {canModify(rm) && (
                      <div className="flex items-center gap-1 shrink-0">
                        <button
                          type="button"
                          onClick={() => openEditModal(rm)}
                          title="Chỉnh sửa bộ lộ trình"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-eztech hover:bg-eztech-light transition-colors cursor-pointer"
                        >
                          <Pencil className="w-3.5 h-3.5" />
                        </button>
                        <button
                          type="button"
                          onClick={() => handleDeleteRoadmap(rm)}
                          title="Xóa bộ lộ trình"
                          className="p-1.5 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50 transition-colors cursor-pointer"
                        >
                          <Trash2 className="w-3.5 h-3.5" />
                        </button>
                      </div>
                    )}
                  </div>

                  {/* Step sequence preview */}
                  <ol className="space-y-2 border-t border-slate-100 pt-3">
                    {rm.steps.map((st, idx) => (
                      <li
                        key={st.id || idx}
                        className="flex items-start gap-2.5 text-xs bg-slate-50/80 border border-slate-200/70 rounded-lg p-2.5"
                      >
                        <span className="w-5 h-5 rounded bg-navy text-white text-[10px] font-mono font-bold flex items-center justify-center shrink-0 mt-0.5">
                          {idx + 1}
                        </span>
                        <div className="min-w-0 flex-1">
                          {st.kind === 'text' ? (
                            <p className="text-slate-700 line-clamp-2 whitespace-pre-wrap leading-relaxed">
                              {st.content}
                            </p>
                          ) : st.kind === 'images' ? (
                            <div className="flex flex-wrap items-center gap-1.5">
                              {st.files.map((img) => (
                                <a
                                  key={img.id}
                                  href={getTemplateImageUrl(img.id)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="w-10 h-10 rounded border border-slate-200 overflow-hidden bg-white shrink-0"
                                >
                                  <img
                                    src={getTemplateImageUrl(img.id)}
                                    alt={img.filename}
                                    loading="lazy"
                                    className="w-full h-full object-cover"
                                  />
                                </a>
                              ))}
                            </div>
                          ) : (
                            <div className="flex flex-wrap gap-1.5">
                              {st.files.map((pdf) => (
                                <a
                                  key={pdf.id}
                                  href={getTemplateImageUrl(pdf.id)}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-1.5 px-2 py-1 rounded bg-white border border-rose-200 text-rose-700 hover:bg-rose-50 text-[11px] font-medium"
                                >
                                  <FileText className="w-3.5 h-3.5 shrink-0" />
                                  <span className="truncate max-w-[200px]">{pdf.filename}</span>
                                  <ExternalLink className="w-3 h-3 shrink-0 opacity-70" />
                                </a>
                              ))}
                            </div>
                          )}
                        </div>
                      </li>
                    ))}
                  </ol>
                </div>

                <div className="flex items-center justify-between gap-3 pt-2 border-t border-slate-100">
                  <span className="text-[10.5px] text-slate-400">
                    {rm.created_by || 'EzTech'} {rm.updated_at ? `· ${rm.updated_at}` : ''}
                  </span>
                  <button
                    type="button"
                    onClick={() => openSendModal(rm)}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold gradient-brand text-white shadow-xs hover:opacity-95 transition-opacity cursor-pointer"
                  >
                    <Send className="w-3.5 h-3.5" />
                    <span>Gửi lộ trình</span>
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {/* Create / Edit Roadmap Modal */}
      <AccessibleModal
        isOpen={editorOpen}
        onClose={() => !saving && setEditorOpen(false)}
        labelledBy="roadmap-editor-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-2xl w-full max-w-2xl max-h-[90vh] flex flex-col overflow-hidden"
      >
        <div className="px-5 py-3.5 border-b border-slate-100 flex items-center justify-between">
          <h4 id="roadmap-editor-heading" className="text-sm font-bold text-navy">
            {editingId ? 'Chỉnh sửa bộ lộ trình' : 'Tạo bộ lộ trình mới'}
          </h4>
          <button
            type="button"
            onClick={() => !saving && setEditorOpen(false)}
            className="p-1 text-slate-400 hover:text-navy rounded-lg cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleSaveRoadmap} className="flex-1 overflow-y-auto p-5 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-[11px] font-semibold text-slate-600 uppercase tracking-wider">
                Tên bộ lộ trình *
              </label>
              <input
                type="text"
                value={formTitle}
                onChange={(e) => setFormTitle(e.target.value)}
                placeholder="VD: Lộ trình Data Finance Full"
                required
                className="w-full px-3 py-2 text-xs border border-slate-200 rounded-lg focus:outline-none focus:border-eztech text-navy"
              />
            </div>
            <div className="space-y-1">
              <label className="text-[11px] font-semibold text-slate-600 uppercase tracking-wider">
                Ghi chú ngắn
              </label>
              <input
                type="text"
                value={formDesc}
                onChange={(e) => setFormDesc(e.target.value)}
                placeholder="Dùng cho khách đã đồng ý xem lộ trình..."
                className="w-full px-3 py-2 text-xs border border-slate-200 rounded-lg focus:outline-none focus:border-eztech text-navy"
              />
            </div>
          </div>

          <div className="space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] font-semibold text-slate-600 uppercase tracking-wider">
                Thứ tự các bước gửi ({formSteps.length}/{MAX_STEPS})
              </span>
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  onClick={() => addStep('text')}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-semibold text-navy cursor-pointer"
                >
                  <MessageSquare className="w-3 h-3 text-eztech" />
                  <span>+ Tin nhắn</span>
                </button>
                <button
                  type="button"
                  onClick={() => addStep('images')}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-semibold text-navy cursor-pointer"
                >
                  <ImageIcon className="w-3 h-3 text-eztech" />
                  <span>+ Ảnh</span>
                </button>
                <button
                  type="button"
                  onClick={() => addStep('pdf')}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md border border-slate-200 bg-white hover:bg-slate-50 text-[11px] font-semibold text-navy cursor-pointer"
                >
                  <FileText className="w-3 h-3 text-rose-600" />
                  <span>+ File PDF</span>
                </button>
              </div>
            </div>

            {formSteps.map((st, idx) => (
              <div
                key={st.id}
                className="rounded-xl border border-slate-200 bg-slate-50/60 p-3 space-y-2.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="w-5 h-5 rounded bg-navy text-white text-[10px] font-mono font-bold flex items-center justify-center">
                      {idx + 1}
                    </span>
                    <span className="text-xs font-semibold text-navy">
                      {st.kind === 'text' ? 'Tin nhắn văn bản' : st.kind === 'images' ? 'Gửi ảnh' : 'Gửi file PDF'}
                    </span>
                  </div>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      disabled={idx === 0}
                      onClick={() => moveStep(idx, -1)}
                      className="p-1 rounded text-slate-400 hover:text-navy disabled:opacity-30 cursor-pointer"
                      aria-label="Di chuyển lên"
                    >
                      <ArrowUp className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      disabled={idx === formSteps.length - 1}
                      onClick={() => moveStep(idx, 1)}
                      className="p-1 rounded text-slate-400 hover:text-navy disabled:opacity-30 cursor-pointer"
                      aria-label="Di chuyển xuống"
                    >
                      <ArrowDown className="w-3.5 h-3.5" />
                    </button>
                    <button
                      type="button"
                      onClick={() => removeStep(st.id)}
                      className="p-1 rounded text-slate-400 hover:text-rose-600 cursor-pointer"
                      aria-label="Xóa bước"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>

                {st.kind === 'text' ? (
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap gap-1">
                      {QUICK_VARS.map((v) => (
                        <button
                          key={v.tag}
                          type="button"
                          onClick={() => updateStepContent(st.id, `${st.content}${st.content ? ' ' : ''}${v.tag}`)}
                          className="px-2 py-0.5 rounded bg-white border border-slate-200 text-[10.5px] font-medium text-slate-600 hover:border-eztech hover:text-eztech cursor-pointer"
                        >
                          + {v.label}
                        </button>
                      ))}
                    </div>
                    <textarea
                      rows={4}
                      value={st.content}
                      onChange={(e) => updateStepContent(st.id, e.target.value)}
                      placeholder="Nhập nội dung đoạn tin nhắn..."
                      className="w-full px-3 py-2 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:border-eztech text-navy"
                    />
                  </div>
                ) : (
                  <div className="space-y-2">
                    <input
                      ref={(el) => {
                        fileInputRefs.current[st.id] = el;
                      }}
                      type="file"
                      multiple
                      accept={st.kind === 'pdf' ? 'application/pdf,.pdf' : 'image/jpeg,image/png,image/gif,image/webp'}
                      onChange={(e) => void handleUploadStepFiles(st, e)}
                      className="hidden"
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      {st.files.map((f) =>
                        st.kind === 'images' ? (
                          <div key={f.id} className="relative w-14 h-14 rounded-lg border border-slate-200 overflow-hidden bg-white">
                            <img src={getTemplateImageUrl(f.id)} alt={f.filename} className="w-full h-full object-cover" />
                            <button
                              type="button"
                              onClick={() => removeStepFile(st.id, f.id)}
                              className="absolute top-0.5 right-0.5 p-0.5 rounded bg-black/60 text-white hover:bg-rose-600 cursor-pointer"
                              aria-label="Xóa ảnh"
                            >
                              <X className="w-3 h-3" />
                            </button>
                          </div>
                        ) : (
                          <div
                            key={f.id}
                            className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-white border border-rose-200 text-xs text-rose-700"
                          >
                            <FileText className="w-3.5 h-3.5 shrink-0" />
                            <a
                              href={getTemplateImageUrl(f.id)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="font-medium hover:underline truncate max-w-[200px]"
                            >
                              {f.filename}
                            </a>
                            {f.size_bytes > 0 && (
                              <span className="text-[10.5px] text-slate-400">({formatBytes(f.size_bytes)})</span>
                            )}
                            <button
                              type="button"
                              onClick={() => removeStepFile(st.id, f.id)}
                              className="text-slate-400 hover:text-rose-600 cursor-pointer ml-1"
                              aria-label="Xóa PDF"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          </div>
                        )
                      )}

                      <button
                        type="button"
                        disabled={uploadingStepId === st.id}
                        onClick={() => fileInputRefs.current[st.id]?.click()}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-dashed border-slate-300 bg-white hover:border-eztech text-xs font-medium text-slate-600 hover:text-eztech disabled:opacity-50 cursor-pointer"
                      >
                        {uploadingStepId === st.id ? (
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                        ) : (
                          <FileUp className="w-3.5 h-3.5" />
                        )}
                        <span>
                          {st.kind === 'pdf' ? 'Tải file PDF (tối đa 10MB)' : 'Tải ảnh (tối đa 5 ảnh)'}
                        </span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>

          <div className="pt-3 border-t border-slate-100 flex items-center justify-end gap-2">
            <button
              type="button"
              disabled={saving}
              onClick={() => setEditorOpen(false)}
              className="px-3.5 py-2 rounded-lg text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 cursor-pointer"
            >
              Hủy
            </button>
            <button
              type="submit"
              disabled={saving || Boolean(uploadingStepId)}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold bg-navy hover:bg-eztech text-white disabled:opacity-50 cursor-pointer"
            >
              {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />}
              <span>Lưu bộ lộ trình</span>
            </button>
          </div>
        </form>
      </AccessibleModal>

      {/* Send Roadmap Modal */}
      <AccessibleModal
        isOpen={Boolean(sendingPack)}
        onClose={() => !sendingNow && setSendingPack(null)}
        labelledBy="roadmap-send-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-2xl w-full max-w-2xl max-h-[90vh] flex flex-col overflow-hidden"
      >
        {sendingPack && (
          <>
            <div className="px-5 py-3.5 border-b border-slate-100 flex items-center justify-between">
              <div className="min-w-0">
                <h4 id="roadmap-send-heading" className="text-sm font-bold text-navy truncate">
                  Gửi lộ trình: {sendingPack.title}
                </h4>
              </div>
              <button
                type="button"
                onClick={() => !sendingNow && setSendingPack(null)}
                className="p-1 text-slate-400 hover:text-navy rounded-lg cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="flex-1 overflow-y-auto p-5 space-y-4">
              {/* Step 1: Lookup & select customer */}
              <div className="space-y-2">
                <label className="text-[11px] font-semibold text-slate-600 uppercase tracking-wider">
                  1. Chọn khách hàng (nhập SĐT hoặc tên)
                </label>
                <div className="relative">
                  <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <input
                    type="text"
                    value={recipientQuery}
                    onChange={(e) => setRecipientQuery(e.target.value)}
                    placeholder="Gõ SĐT (VD: 0912...) hoặc tên khách hàng..."
                    className="w-full pl-9 pr-9 py-2 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:border-eztech text-navy"
                  />
                  {recipientLoading && (
                    <Loader2 className="w-3.5 h-3.5 text-eztech animate-spin absolute right-3 top-1/2 -translate-y-1/2" />
                  )}
                </div>

                {selectedRecipient && (
                  <div className="p-2.5 rounded-lg bg-eztech-light/60 border border-eztech-border flex items-center justify-between gap-2 text-xs">
                    <div className="min-w-0">
                      <div className="font-semibold text-navy truncate">
                        {selectedRecipient.name}{' '}
                        {selectedRecipient.phone_number && (
                          <span className="font-mono text-eztech ml-1">{selectedRecipient.phone_number}</span>
                        )}
                      </div>
                      <div className="text-[11px] text-slate-600 truncate">
                        {selectedRecipient.page_name} · {selectedRecipient.assigned_users}
                        {!selectedRecipient.has_token && (
                          <span className="ml-1.5 font-semibold text-rose-600">(Thiếu Token Pancake)</span>
                        )}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => setSelectedRecipient(null)}
                      className="text-slate-400 hover:text-rose-600 p-1 cursor-pointer"
                      aria-label="Đổi khách hàng"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                )}

                {!selectedRecipient && recipientOptions.length > 0 && (
                  <div className="max-h-44 overflow-y-auto border border-slate-200 rounded-lg divide-y divide-slate-100">
                    {recipientOptions.map((opt) => (
                      <button
                        key={opt.conversation_id}
                        type="button"
                        onClick={() => handleSelectRecipient(opt)}
                        className="w-full px-3 py-2 text-left hover:bg-slate-50 flex items-center justify-between gap-2 text-xs cursor-pointer"
                      >
                        <div className="min-w-0">
                          <div className="font-semibold text-navy truncate">
                            {opt.name}
                            {opt.phone_number && (
                              <span className="font-mono text-eztech ml-1.5 font-normal">{opt.phone_number}</span>
                            )}
                          </div>
                          <div className="text-[11px] text-slate-500 truncate">
                            {opt.page_name} · {opt.assigned_users}
                            {opt.status_tag ? ` · ${opt.status_tag}` : ''}
                          </div>
                        </div>
                        <span
                          className={`shrink-0 px-2 py-0.5 rounded text-[10px] font-semibold ${
                            opt.has_token
                              ? opt.is_zalo
                                ? 'bg-blue-50 text-blue-700'
                                : 'bg-slate-100 text-slate-600'
                              : 'bg-rose-50 text-rose-600'
                          }`}
                        >
                          {opt.has_token ? (opt.is_zalo ? 'Zalo' : 'Page') : 'Thiếu Token'}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Step 2: Pronoun & steps preview */}
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] font-semibold text-slate-600 uppercase tracking-wider">
                    2. Xem trước &amp; chọn bước gửi ({enabledStepsCount}/{sendStepsDraft.length})
                  </span>
                  <div className="inline-flex items-center gap-1 p-0.5 rounded-lg bg-slate-100">
                    {PRONOUN_OPTIONS.map((p) => (
                      <button
                        key={p}
                        type="button"
                        onClick={() => handleChangeSendPronoun(p)}
                        className={`px-2 py-1 rounded-md text-[11px] font-semibold cursor-pointer ${
                          sendPronoun === p ? 'bg-white text-navy shadow-xs' : 'text-slate-500 hover:text-navy'
                        }`}
                      >
                        {p}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="space-y-2">
                  {sendStepsDraft.map((st, idx) => (
                    <div
                      key={st.id || idx}
                      className={`rounded-lg border p-3 space-y-2 transition-opacity ${
                        st.enabled ? 'border-slate-200 bg-white' : 'border-slate-100 bg-slate-50 opacity-55'
                      }`}
                    >
                      <label className="flex items-center gap-2 text-xs font-semibold text-navy cursor-pointer">
                        <input
                          type="checkbox"
                          checked={st.enabled}
                          onChange={(e) =>
                            setSendStepsDraft((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, enabled: e.target.checked } : item))
                            )
                          }
                          className="rounded border-slate-300 text-eztech"
                        />
                        <span>
                          Bước {idx + 1}:{' '}
                          {st.kind === 'text'
                            ? 'Tin nhắn'
                            : st.kind === 'images'
                            ? `${st.files.length} ảnh`
                            : `${st.files.length} file PDF`}
                        </span>
                      </label>

                      {st.kind === 'text' ? (
                        <textarea
                          rows={3}
                          value={st.renderedContent}
                          onChange={(e) =>
                            setSendStepsDraft((prev) =>
                              prev.map((item, i) => (i === idx ? { ...item, renderedContent: e.target.value } : item))
                            )
                          }
                          disabled={!st.enabled}
                          className="w-full px-2.5 py-1.5 text-xs border border-slate-200 rounded-lg focus:outline-none focus:border-eztech text-navy"
                        />
                      ) : st.kind === 'images' ? (
                        <div className="flex flex-wrap gap-1.5">
                          {st.files.map((img) => (
                            <img
                              key={img.id}
                              src={getTemplateImageUrl(img.id)}
                              alt={img.filename}
                              className="w-12 h-12 rounded border border-slate-200 object-cover"
                            />
                          ))}
                        </div>
                      ) : (
                        <div className="flex flex-wrap gap-1.5">
                          {st.files.map((pdf) => (
                            <span
                              key={pdf.id}
                              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-rose-50 border border-rose-200 text-[11px] font-medium text-rose-700"
                            >
                              <FileText className="w-3.5 h-3.5" />
                              {pdf.filename}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </div>

              {/* Per-step send results */}
              {sendResult && (
                <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3.5 space-y-2">
                  <div className="text-xs font-semibold text-navy">
                    Kết quả gửi tới {sendResult.recipient_name} ({sendResult.page_name}):{' '}
                    <span className="text-emerald-700">{sendResult.sent_count} thành công</span>
                    {sendResult.failed_count > 0 && (
                      <span className="text-rose-600"> · {sendResult.failed_count} lỗi</span>
                    )}
                  </div>
                  <ul className="space-y-1 text-xs">
                    {sendResult.results.map((r) => (
                      <li key={r.step_index} className="flex items-start gap-2">
                        {r.success ? (
                          <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 shrink-0 mt-0.5" />
                        ) : (
                          <AlertCircle className="w-3.5 h-3.5 text-rose-600 shrink-0 mt-0.5" />
                        )}
                        <span className={r.success ? 'text-slate-700' : 'text-rose-700'}>
                          Bước {r.step_index + 1} ({r.label})
                          {r.error ? `: ${r.error}` : ' — Đã gửi'}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>

            <div className="px-5 py-3.5 border-t border-slate-100 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={sendingNow}
                onClick={() => setSendingPack(null)}
                className="px-3.5 py-2 rounded-lg text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 cursor-pointer"
              >
                Đóng
              </button>
              <button
                type="button"
                disabled={sendingNow || !selectedRecipient || !selectedRecipient.has_token || enabledStepsCount === 0}
                onClick={() => void handleConfirmSendRoadmap()}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg text-xs font-semibold gradient-brand text-white disabled:opacity-50 cursor-pointer"
              >
                {sendingNow ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />}
                <span>
                  {sendingNow ? 'Đang gửi lần lượt...' : `Gửi toàn bộ lộ trình (${enabledStepsCount} bước)`}
                </span>
              </button>
            </div>
          </>
        )}
      </AccessibleModal>
    </div>
  );
};
