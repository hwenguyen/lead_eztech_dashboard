import React, { useCallback, useEffect, useId, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Award,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Code2,
  Copy,
  Database,
  Edit3,
  FileSpreadsheet,
  FolderOpen,
  HelpCircle,
  Layers,
  List,
  Loader2,
  Search,
  Sparkles,
  Table2,
  Trash2,
  Upload,
  X,
  XCircle,
} from 'lucide-react';
import { AccessibleModal } from './AccessibleModal';
import { getStoredAuth } from '../services/api';
import { showAppToast } from '../utils/toast';
import {
  BTVN_API_BASE,
  SelectedEntry,
  chunkSubmissions,
  extractEntriesFromDataTransfer,
  groupEntriesIntoSubmissions,
  isValidBtvnPath,
  stripCommonTopFolder,
} from '../utils/btvnFiles';

export type BtckCourse = 'Power Query' | 'Power BI';

interface BtckAnswerSummary {
  id: number;
  course: BtckCourse;
  assignment_key: string;
  assignment_name: string;
  file_type: string;
  table_count: number;
  structure_table_count: number;
  relationship_count: number;
  table_names: string[];
  updated_at?: string | null;
}

interface BtckStructureCheck {
  is_exact_match: boolean;
  similarity_pct: number;
  columns_student: string[];
  columns_answer: string[];
  matched_cols: string[];
  missing_cols: string[];
  extra_cols: string[];
  dtype_mismatches: string[];
  student_rows?: number | null;
  answer_rows?: number | null;
  student_source?: string;
  answer_source?: string;
  schema_check?: {
    is_match: boolean;
    issues: string[];
    summary: string;
    diff_measures?: { name: string; student_dax: string; answer_dax: string }[];
  } | null;
  issues: string[];
  summary: string;
}

interface BtckMCodeCheck {
  is_identical: boolean;
  similarity_pct: number;
  student_step_count: number;
  answer_step_count: number;
  missing_steps: string[];
  extra_steps: string[];
  matched_functions: string[];
  missing_functions: string[];
  extra_functions: string[];
  summary: string;
}

interface BtckTableResult {
  id: string;
  student_file: string;
  creator: string;
  file_type: string;
  matched_answer_name: string;
  table_name: string;
  answer_table_name: string;
  status: string;
  structure_similarity_pct: number;
  mcode_similarity_pct: number;
  overall_similarity_pct: number;
  structure_check: BtckStructureCheck;
  mcode_check: BtckMCodeCheck;
  structure_comment: string;
  mcode_comment: string;
  feedback: string;
  student_code: string;
  expected_code: string;
}

interface BtckTopCandidate {
  id: number;
  assignment_name: string;
  score_pct: number;
}

interface BtckRelationshipCheck {
  is_match: boolean;
  student_count: number;
  answer_count: number;
  missing: string[];
  extra: string[];
  prop_diffs: string[];
  issues: string[];
  summary: string;
}

interface BtckSubmissionResult {
  id: string;
  student_file: string;
  creator: string;
  file_type: string;
  course: BtckCourse;
  matched_answer_id: number | null;
  matched_answer_name: string | null;
  matched_assignment_key: string | null;
  match_confidence_pct: number;
  match_method: string;
  match_reason: string;
  top_candidates: BtckTopCandidate[];
  overall_status: string;
  overall_feedback: string;
  overall_similarity_pct: number;
  avg_structure_similarity_pct: number;
  avg_mcode_similarity_pct: number;
  matched_table_count: number;
  answer_table_count: number;
  missing_tables: string[];
  extra_tables: string[];
  relationship_check?: BtckRelationshipCheck | null;
  tables: BtckTableResult[];
}

interface BtckGraderSectionProps {
  onGeminiKeyStatus?: (hasKey: boolean) => void;
}

function getSimilarityTone(pct: number): string {
  if (pct >= 90) return 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800';
  if (pct >= 70) return 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800';
  return 'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800';
}

function formatStructureSource(src?: string): string {
  if (src === 'excel_sheet') return 'Sheet Excel';
  if (src === 'model_schema') return 'Power BI Model';
  if (src === 'mcode_inferred') return 'Suy luận từ M Code';
  return 'Tự động';
}

export const BtckGraderSection: React.FC<BtckGraderSectionProps> = ({ onGeminiKeyStatus }) => {
  const uid = useId();
  const [course, setCourse] = useState<BtckCourse>('Power Query');

  // Kho đáp án BTCK đã lưu theo lớp
  const [savedAnswers, setSavedAnswers] = useState<BtckAnswerSummary[]>([]);
  const [isLoadingAnswers, setIsLoadingAnswers] = useState(false);
  const [showSavedList, setShowSavedList] = useState(true);

  // Folder đáp án BTCK chờ nạp
  const [pendingAnswerEntries, setPendingAnswerEntries] = useState<SelectedEntry[]>([]);
  const [replaceExisting, setReplaceExisting] = useState(true);
  const [isDraggingAnswer, setIsDraggingAnswer] = useState(false);
  const [isUploadingAnswers, setIsUploadingAnswers] = useState(false);
  const [answerUploadProgress, setAnswerUploadProgress] = useState<{ done: number; total: number } | null>(null);
  const [answerUploadNotice, setAnswerUploadNotice] = useState<string | null>(null);
  const [answerError, setAnswerError] = useState<string | null>(null);

  // Bài làm học viên (up lên như bình thường)
  const [studentEntries, setStudentEntries] = useState<SelectedEntry[]>([]);
  const [isDraggingStudent, setIsDraggingStudent] = useState(false);

  // Chấm bài & kết quả
  const [isGrading, setIsGrading] = useState(false);
  const [gradingProgress, setGradingProgress] = useState<{
    doneSubmissions: number;
    totalSubmissions: number;
    doneBatches: number;
    totalBatches: number;
  } | null>(null);
  const [gradeError, setGradeError] = useState<string | null>(null);
  const [submissions, setSubmissions] = useState<BtckSubmissionResult[]>([]);
  const [customFeedbacks, setCustomFeedbacks] = useState<Record<string, string>>({});

  // Bộ lọc & chế độ xem
  const [viewMode, setViewMode] = useState<'grouped' | 'tables'>('grouped');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [assignmentFilter, setAssignmentFilter] = useState<string>('ALL');
  const [searchTerm, setSearchTerm] = useState<string>('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Modals
  const [detailSubmission, setDetailSubmission] = useState<BtckSubmissionResult | null>(null);
  const [detailFocusTable, setDetailFocusTable] = useState<string | null>(null);
  const [editTarget, setEditTarget] = useState<{ key: string; text: string } | null>(null);

  const authHeaders = (): Record<string, string> => {
    const { token } = getStoredAuth();
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  const fetchBtckAnswers = useCallback(async (targetCourse: BtckCourse) => {
    setIsLoadingAnswers(true);
    try {
      const res = await fetch(
        `${BTVN_API_BASE}/btvn/btck/answers?course=${encodeURIComponent(targetCourse)}`,
        { headers: authHeaders() }
      );
      if (res.ok) {
        const data: BtckAnswerSummary[] = await res.json();
        setSavedAnswers(data);
      }
    } catch {
      // ignore network flicker
    } finally {
      setIsLoadingAnswers(false);
    }
  }, []);

  useEffect(() => {
    fetchBtckAnswers(course);
    setAnswerUploadNotice(null);
    setAnswerError(null);
  }, [course, fetchBtckAnswers]);

  const answerGroups = useMemo(() => groupEntriesIntoSubmissions(pendingAnswerEntries), [pendingAnswerEntries]);
  const studentGroups = useMemo(() => groupEntriesIntoSubmissions(studentEntries), [studentEntries]);

  const appendAnswerEntries = (incoming: SelectedEntry[]) => {
    if (incoming.length === 0) {
      showAppToast('Không tìm thấy file hợp lệ (.pbix, .pbit, .xlsx, .tmdl, .bim, .zip)', 'error');
      return;
    }
    setAnswerError(null);
    setPendingAnswerEntries((prev) => {
      const merged = new Map<string, SelectedEntry>();
      prev.forEach((e) => merged.set(e.relPath, e));
      incoming.forEach((e) => merged.set(e.relPath, e));
      return Array.from(merged.values());
    });
  };

  const handleAnswerInputFiles = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const valid = Array.from(fileList)
      .map((file) => ({ file, relPath: (file as any).webkitRelativePath || file.name }))
      .filter((e) => isValidBtvnPath(e.relPath));
    appendAnswerEntries(valid);
  };

  const handleDropAnswers = async (e: React.DragEvent<HTMLElement>) => {
    e.preventDefault();
    setIsDraggingAnswer(false);
    try {
      const dropped = await extractEntriesFromDataTransfer(e.dataTransfer);
      appendAnswerEntries(dropped);
    } catch {
      showAppToast('Không thể đọc thư mục đáp án kéo thả', 'error');
    }
  };

  const handleUploadAnswerBank = async (e: React.FormEvent) => {
    e.preventDefault();
    if (pendingAnswerEntries.length === 0) {
      setAnswerError('Vui lòng chọn hoặc kéo thả thư mục chứa các file đáp án BTCK trước khi nạp.');
      return;
    }
    setAnswerError(null);
    setAnswerUploadNotice(null);
    setIsUploadingAnswers(true);

    // Chuẩn hóa bỏ 1 lớp thư mục gốc chung trước khi chia lô upload
    const normalizedEntries = stripCommonTopFolder(pendingAnswerEntries);
    const groups = groupEntriesIntoSubmissions(normalizedEntries);
    const batches = chunkSubmissions(groups, 6, 20 * 1024 * 1024);

    setAnswerUploadProgress({ done: 0, total: batches.length });

    let totalImported = 0;
    let totalSkipped = 0;
    const errors: string[] = [];

    try {
      for (let i = 0; i < batches.length; i++) {
        const batch = batches[i];
        const formData = new FormData();
        formData.append('course', course);
        formData.append('replace_existing', i === 0 && replaceExisting ? 'true' : 'false');
        batch.files.forEach((entry) => {
          formData.append('files', entry.file, entry.relPath);
        });

        const res = await fetch(`${BTVN_API_BASE}/btvn/btck/answers/upload`, {
          method: 'POST',
          headers: authHeaders(),
          body: formData,
        });

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Lỗi nạp lô ${i + 1}` }));
          errors.push(`Lô ${i + 1}/${batches.length}: ${err.detail || 'Upload thất bại'}`);
        } else {
          const data = await res.json();
          totalImported += Number(data.imported_count || 0);
          totalSkipped += Number(data.skipped_count || 0);
        }

        setAnswerUploadProgress({ done: i + 1, total: batches.length });
      }

      await fetchBtckAnswers(course);
      if (errors.length > 0) {
        setAnswerError(errors.join(' | '));
      } else {
        setPendingAnswerEntries([]);
        const skipNote = totalSkipped > 0 ? ` (bỏ qua ${totalSkipped} file không có M Code / dữ liệu thô)` : '';
        const msg = `Đã nạp thành công ${totalImported} bộ đáp án BTCK cho lớp ${course}${skipNote}.`;
        setAnswerUploadNotice(msg);
        showAppToast(msg, 'success');
        setShowSavedList(true);
      }
    } catch (err: any) {
      setAnswerError(err.message || 'Đã xảy ra lỗi khi nạp folder đáp án BTCK.');
    } finally {
      setIsUploadingAnswers(false);
      setAnswerUploadProgress(null);
    }
  };

  const handleDeleteSingleAnswer = async (id: number) => {
    const res = await fetch(`${BTVN_API_BASE}/btvn/btck/answers/${id}`, {
      method: 'DELETE',
      headers: authHeaders(),
    });
    if (!res.ok) {
      showAppToast('Không thể xóa đáp án BTCK này', 'error');
      return;
    }
    await fetchBtckAnswers(course);
  };

  const handleClearCourseAnswers = async () => {
    if (!confirm(`Xóa toàn bộ ${savedAnswers.length} bộ đáp án BTCK đã lưu của lớp ${course}?`)) return;
    const res = await fetch(
      `${BTVN_API_BASE}/btvn/btck/answers?course=${encodeURIComponent(course)}`,
      { method: 'DELETE', headers: authHeaders() }
    );
    if (!res.ok) {
      showAppToast('Không thể xóa kho đáp án BTCK', 'error');
      return;
    }
    setAnswerUploadNotice(null);
    await fetchBtckAnswers(course);
  };

  const appendStudentEntries = (incoming: SelectedEntry[]) => {
    if (incoming.length === 0) {
      showAppToast('Không tìm thấy file bài làm hợp lệ (.pbix, .pbit, .xlsx, .tmdl, .bim, .zip)', 'error');
      return;
    }
    setGradeError(null);
    setStudentEntries((prev) => {
      const merged = new Map<string, SelectedEntry>();
      prev.forEach((e) => merged.set(e.relPath, e));
      incoming.forEach((e) => merged.set(e.relPath, e));
      return Array.from(merged.values());
    });
  };

  const handleStudentInputFiles = (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const valid = Array.from(fileList)
      .map((file) => ({ file, relPath: (file as any).webkitRelativePath || file.name }))
      .filter((e) => isValidBtvnPath(e.relPath));
    appendStudentEntries(valid);
  };

  const handleDropStudent = async (e: React.DragEvent<HTMLElement>) => {
    e.preventDefault();
    setIsDraggingStudent(false);
    try {
      const dropped = await extractEntriesFromDataTransfer(e.dataTransfer);
      appendStudentEntries(dropped);
    } catch {
      showAppToast('Không thể đọc thư mục bài làm kéo thả', 'error');
    }
  };

  const handleStartGradeBtck = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savedAnswers.length === 0) {
      setGradeError(`Chưa có đáp án BTCK nào cho lớp ${course}. Vui lòng nạp folder đáp án BTCK ở khung bên trái trước.`);
      return;
    }
    if (studentEntries.length === 0) {
      setGradeError('Vui lòng chọn hoặc kéo thả ít nhất 1 file/thư mục bài làm BTCK của học viên.');
      return;
    }

    setGradeError(null);
    setIsGrading(true);
    setSubmissions([]);
    setCustomFeedbacks({});
    setAssignmentFilter('ALL');

    const batches = chunkSubmissions(studentGroups);
    const totalSubmissions = studentGroups.length;
    setGradingProgress({
      doneSubmissions: 0,
      totalSubmissions,
      doneBatches: 0,
      totalBatches: batches.length,
    });

    const errors: string[] = [];
    let completedSubmissions = 0;

    try {
      for (let bIdx = 0; bIdx < batches.length; bIdx++) {
        const batch = batches[bIdx];
        const formData = new FormData();
        formData.append('course', course);
        batch.files.forEach((entry) => {
          formData.append('student_files', entry.file, entry.relPath);
        });

        const res = await fetch(`${BTVN_API_BASE}/btvn/btck/grade`, {
          method: 'POST',
          headers: authHeaders(),
          body: formData,
        });

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Lỗi ở lô ${bIdx + 1}` }));
          errors.push(`Lô ${bIdx + 1}/${batches.length}: ${err.detail || 'Lỗi chấm BTCK'}`);
        } else {
          const data = await res.json();
          const batchSubs: BtckSubmissionResult[] = data.submissions || [];
          setSubmissions((prev) => [...prev, ...batchSubs]);
          if (typeof data.has_gemini_key === 'boolean' && onGeminiKeyStatus) {
            onGeminiKeyStatus(data.has_gemini_key);
          }
        }

        completedSubmissions += batch.groupCount;
        setGradingProgress({
          doneSubmissions: completedSubmissions,
          totalSubmissions,
          doneBatches: bIdx + 1,
          totalBatches: batches.length,
        });
      }

      if (errors.length > 0) {
        setGradeError(errors.join(' | '));
      }
    } catch (err: any) {
      setGradeError(err.message || 'Đã xảy ra lỗi khi chấm bài tập cuối khóa.');
    } finally {
      setIsGrading(false);
      setGradingProgress(null);
    }
  };

  const handleCopyFeedback = (key: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1500);
  };

  const allTableRecords = useMemo(() => {
    return submissions.flatMap((sub) => sub.tables || []);
  }, [submissions]);

  const matchedAssignmentOptions = useMemo(() => {
    const names = new Set<string>();
    submissions.forEach((s) => {
      if (s.matched_answer_name) names.add(s.matched_answer_name);
    });
    return Array.from(names).sort();
  }, [submissions]);

  const stats = useMemo(() => {
    const total = submissions.length;
    const matched = submissions.filter((s) => Boolean(s.matched_answer_name)).length;
    const matchedList = submissions.filter((s) => Boolean(s.matched_answer_name));
    const avgStruct =
      matchedList.length > 0
        ? Math.round(matchedList.reduce((acc, s) => acc + s.avg_structure_similarity_pct, 0) / matchedList.length)
        : 0;
    const avgMcode =
      matchedList.length > 0
        ? Math.round(matchedList.reduce((acc, s) => acc + s.avg_mcode_similarity_pct, 0) / matchedList.length)
        : 0;
    const passed = submissions.filter(
      (s) => s.overall_status === 'Đúng hoàn toàn' || s.overall_status.includes('Lệch nhẹ')
    ).length;
    const needFix = total - passed;
    return { total, matched, avgStruct, avgMcode, passed, needFix };
  }, [submissions]);

  const filteredSubmissions = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return submissions.filter((s) => {
      const matchStatus =
        statusFilter === 'ALL' ||
        (statusFilter === 'EXACT' && s.overall_status === 'Đúng hoàn toàn') ||
        (statusFilter === 'MINOR' && s.overall_status.includes('Lệch nhẹ')) ||
        (statusFilter === 'WRONG' &&
          s.overall_status !== 'Đúng hoàn toàn' &&
          !s.overall_status.includes('Lệch nhẹ') &&
          s.overall_status !== 'Không khớp đề BTCK') ||
        (statusFilter === 'UNMATCHED' && s.overall_status === 'Không khớp đề BTCK');

      const matchAssign =
        assignmentFilter === 'ALL' || (s.matched_answer_name || '__UNMATCHED__') === assignmentFilter;

      const matchSearch =
        !q ||
        s.student_file.toLowerCase().includes(q) ||
        (s.creator || '').toLowerCase().includes(q) ||
        (s.matched_answer_name || '').toLowerCase().includes(q) ||
        s.tables.some(
          (t) =>
            t.table_name.toLowerCase().includes(q) ||
            t.answer_table_name.toLowerCase().includes(q)
        );
      return matchStatus && matchAssign && matchSearch;
    });
  }, [submissions, statusFilter, assignmentFilter, searchTerm]);

  const filteredTables = useMemo(() => {
    const q = searchTerm.trim().toLowerCase();
    return allTableRecords.filter((t) => {
      const matchStatus =
        statusFilter === 'ALL' ||
        (statusFilter === 'EXACT' && t.status === 'Đúng hoàn toàn') ||
        (statusFilter === 'MINOR' && t.status.includes('Lệch')) ||
        (statusFilter === 'WRONG' && !t.status.includes('Đúng hoàn toàn'));
      const matchAssign = assignmentFilter === 'ALL' || t.matched_answer_name === assignmentFilter;
      const matchSearch =
        !q ||
        t.student_file.toLowerCase().includes(q) ||
        t.table_name.toLowerCase().includes(q) ||
        t.answer_table_name.toLowerCase().includes(q) ||
        t.matched_answer_name.toLowerCase().includes(q) ||
        (t.creator || '').toLowerCase().includes(q);
      return matchStatus && matchAssign && matchSearch;
    });
  }, [allTableRecords, statusFilter, assignmentFilter, searchTerm]);

  const renderStatusBadge = (status: string) => {
    if (status === 'Đúng hoàn toàn') {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300">
          <CheckCircle2 className="w-3.5 h-3.5" /> {status}
        </span>
      );
    }
    if (status.includes('Lệch')) {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
          <AlertTriangle className="w-3.5 h-3.5" /> {status}
        </span>
      );
    }
    if (status.includes('Không khớp')) {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300">
          <HelpCircle className="w-3.5 h-3.5" /> {status}
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-rose-100 text-rose-800 dark:bg-rose-900/40 dark:text-rose-300">
        <XCircle className="w-3.5 h-3.5" /> {status}
      </span>
    );
  };

  const openDetailModal = (sub: BtckSubmissionResult, focusTableName: string | null = null) => {
    setDetailSubmission(sub);
    setDetailFocusTable(focusTableName);
  };

  return (
    <section
      aria-labelledby={`${uid}-btck-title`}
      className="space-y-6 pt-6 border-t-2 border-dashed border-slate-200 dark:border-slate-800"
    >
      {/* BTCK Section Header Banner */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 bg-white dark:bg-slate-900 p-5 rounded-2xl border border-purple-200/80 dark:border-purple-900/50 shadow-sm">
        <div className="space-y-1">
          <h2
            id={`${uid}-btck-title`}
            className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2"
          >
            <Award className="w-5 h-5 text-purple-600 dark:text-purple-400" />
            Chấm Bài Tập Cuối Khóa — BTCK (Tự động lọc đề &amp; Đối chiếu AI)
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Tải thư mục chứa tất cả đáp án BTCK theo lớp. Hệ thống tự động nhận diện học viên đang làm đề nào, sau đó đối chiếu cấu trúc bảng &amp; Power Query M Code và viết nhận xét.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium border ${
              savedAnswers.length > 0
                ? 'bg-purple-50 text-purple-700 border-purple-200 dark:bg-purple-950/40 dark:text-purple-300 dark:border-purple-800'
                : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800'
            }`}
          >
            <Database className="w-3.5 h-3.5" />
            {isLoadingAnswers
              ? `Đang tải kho ${course}...`
              : `Kho ${course}: ${savedAnswers.length} đề BTCK`}
          </div>
          {savedAnswers.length > 0 && (
            <button
              type="button"
              onClick={() => setShowSavedList((v) => !v)}
              aria-expanded={showSavedList}
              aria-controls={`${uid}-saved-answers-list`}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition"
            >
              {showSavedList ? <ChevronUp className="w-3.5 h-3.5" /> : <ChevronDown className="w-3.5 h-3.5" />}
              {showSavedList ? 'Thu gọn danh sách đề' : 'Xem danh sách đề'}
            </button>
          )}
        </div>
      </div>

      {/* 2-Column Config & Upload Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 1. Phần Đáp Án BTCK */}
        <form
          onSubmit={handleUploadAnswerBank}
          aria-labelledby={`${uid}-btck-answer-heading`}
          onDragOver={(e) => {
            e.preventDefault();
            setIsDraggingAnswer(true);
          }}
          onDragLeave={() => setIsDraggingAnswer(false)}
          onDrop={handleDropAnswers}
          className={`bg-white dark:bg-slate-900 p-5 rounded-2xl border shadow-sm space-y-4 transition ${
            isDraggingAnswer
              ? 'border-purple-500 ring-2 ring-purple-500/30 bg-purple-50/40 dark:bg-purple-950/20'
              : 'border-slate-200 dark:border-slate-800'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <h3 id={`${uid}-btck-answer-heading`} className="font-semibold text-slate-900 dark:text-white">
              1. Đáp Án BTCK (Folder chứa tất cả đáp án)
            </h3>
            <span className="text-[11px] text-slate-400">Lưu bền vững theo từng lớp</span>
          </div>

          {/* Chọn lớp Power Query hoặc Power BI (visible radio group) */}
          <fieldset className="space-y-1.5">
            <legend className="text-xs font-medium text-slate-600 dark:text-slate-300">
              Chọn lớp học áp dụng
            </legend>
            <div className="grid grid-cols-2 gap-2.5">
              {(['Power Query', 'Power BI'] as BtckCourse[]).map((opt) => {
                const inputId = `${uid}-course-${opt.replace(/\s+/g, '-').toLowerCase()}`;
                const checked = course === opt;
                return (
                  <label
                    key={opt}
                    htmlFor={inputId}
                    className={`relative flex items-center gap-2.5 p-3 rounded-xl border cursor-pointer transition ${
                      checked
                        ? 'border-purple-500 bg-purple-50/70 dark:bg-purple-950/40 dark:border-purple-500 shadow-sm'
                        : 'border-slate-200 dark:border-slate-700 hover:border-purple-300 dark:hover:border-purple-700'
                    }`}
                  >
                    <input
                      id={inputId}
                      type="radio"
                      name={`${uid}-btck-course`}
                      value={opt}
                      checked={checked}
                      onChange={() => setCourse(opt)}
                      className="h-4 w-4 accent-purple-600"
                    />
                    <div className="min-w-0">
                      <div className="text-sm font-semibold text-slate-900 dark:text-white leading-tight">{opt}</div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                        {opt === 'Power Query' ? 'Excel .xlsx + M Code' : '.pbix, .pbit, .pbip + Model'}
                      </div>
                    </div>
                  </label>
                );
              })}
            </div>
          </fieldset>

          {/* Upload Folder chứa tất cả đáp án BTCK */}
          <div className="border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl p-4 space-y-3">
            <div className="flex flex-col sm:flex-row items-center justify-center gap-2.5">
              <label className="relative inline-flex items-center gap-2 cursor-pointer py-2 px-3.5 rounded-xl text-xs font-semibold bg-purple-50 text-purple-700 hover:bg-purple-100 dark:bg-purple-950/60 dark:text-purple-300 dark:hover:bg-purple-900/60 transition focus-within:outline focus-within:outline-2 focus-within:outline-purple-500">
                <FolderOpen className="w-4 h-4" />
                <span>Chọn Thư mục chứa tất cả đáp án BTCK</span>
                <input
                  type="file"
                  multiple
                  {...({ webkitdirectory: '', directory: '' } as any)}
                  className="sr-only"
                  onChange={(e) => {
                    handleAnswerInputFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>

              <label className="relative inline-flex items-center gap-2 cursor-pointer py-2 px-3.5 rounded-xl text-xs font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700 transition focus-within:outline focus-within:outline-2 focus-within:outline-purple-500">
                <FileSpreadsheet className="w-4 h-4" />
                <span>Thêm File / .zip</span>
                <input
                  type="file"
                  multiple
                  accept=".pbix,.pbit,.xlsx,.tmdl,.bim,.zip"
                  className="sr-only"
                  onChange={(e) => {
                    handleAnswerInputFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
            </div>

            <p className="text-[11px] text-center text-slate-500 dark:text-slate-400">
              Kéo thả trực tiếp folder chứa nhiều đề BTCK vào đây — hệ thống tự bỏ qua các file dữ liệu thô không có M Code.
            </p>

            {pendingAnswerEntries.length > 0 && (
              <div className="pt-2 border-t border-slate-100 dark:border-slate-800 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-medium text-purple-700 dark:text-purple-300">
                    Đang chọn {answerGroups.length} file/thư mục ({pendingAnswerEntries.length} tệp) chờ nạp vào lớp {course}
                  </span>
                  {!isUploadingAnswers && (
                    <button
                      type="button"
                      onClick={() => setPendingAnswerEntries([])}
                      className="text-rose-500 hover:underline font-medium"
                    >
                      Bỏ chọn
                    </button>
                  )}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-3">
                  <label className="inline-flex items-center gap-2 text-xs text-slate-600 dark:text-slate-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={replaceExisting}
                      onChange={(e) => setReplaceExisting(e.target.checked)}
                      className="h-4 w-4 rounded accent-purple-600"
                    />
                    <span>Thay thế bộ đáp án cũ của lớp {course}</span>
                  </label>

                  <button
                    type="submit"
                    disabled={isUploadingAnswers}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-purple-600 hover:bg-purple-700 disabled:opacity-50 text-white shadow-sm transition"
                  >
                    {isUploadingAnswers ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Upload className="w-3.5 h-3.5" />}
                    {isUploadingAnswers && answerUploadProgress
                      ? `Đang nạp lô ${answerUploadProgress.done}/${answerUploadProgress.total}...`
                      : `Nạp vào kho ${course}`}
                  </button>
                </div>

                {answerUploadProgress && (
                  <progress
                    className="ez-progress w-full h-2"
                    style={{ ['--ez-progress-fill' as any]: '#9333ea' }}
                    value={answerUploadProgress.done}
                    max={Math.max(1, answerUploadProgress.total)}
                    aria-label="Tiến độ nạp thư mục đáp án BTCK"
                  />
                )}
              </div>
            )}
          </div>

          {answerUploadNotice && (
            <div
              role="status"
              aria-live="polite"
              className="p-3 rounded-xl bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800 text-xs text-emerald-700 dark:text-emerald-300"
            >
              {answerUploadNotice}
            </div>
          )}

          {answerError && (
            <div
              role="alert"
              className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300"
            >
              {answerError}
            </div>
          )}

          {/* Danh sách các đề BTCK đã nạp trong lớp đang chọn */}
          {showSavedList && savedAnswers.length > 0 && (
            <div
              id={`${uid}-saved-answers-list`}
              className="rounded-xl border border-slate-200 dark:border-slate-800 bg-slate-50/70 dark:bg-slate-800/40 overflow-hidden"
            >
              <div className="flex items-center justify-between px-3 py-2 border-b border-slate-200 dark:border-slate-800 text-xs">
                <span className="font-semibold text-slate-700 dark:text-slate-200">
                  Danh sách đề đáp án BTCK — lớp {course} ({savedAnswers.length})
                </span>
                <button
                  type="button"
                  onClick={handleClearCourseAnswers}
                  className="text-rose-600 dark:text-rose-400 hover:underline font-medium"
                >
                  Xóa tất cả
                </button>
              </div>
              <ul className="max-h-44 overflow-y-auto divide-y divide-slate-100 dark:divide-slate-800 custom-scrollbar">
                {savedAnswers.map((a) => (
                  <li key={a.id} className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
                    <div className="min-w-0">
                      <div className="font-medium text-slate-800 dark:text-slate-100 truncate" title={a.assignment_name}>
                        {a.assignment_name}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-slate-400 truncate">
                        {a.file_type.toUpperCase()} • {a.table_count} M Code • {a.structure_table_count} bảng cấu trúc
                        {a.relationship_count > 0 ? ` • ${a.relationship_count} Rel` : ''}
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleDeleteSingleAnswer(a.id)}
                      aria-label={`Xóa đáp án ${a.assignment_name}`}
                      title="Xóa đề đáp án này"
                      className="p-1 rounded-lg text-slate-400 hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40 shrink-0"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </form>

        {/* 2. Tải Bài Làm Học Viên BTCK (như bình thường) */}
        <form
          onSubmit={handleStartGradeBtck}
          aria-labelledby={`${uid}-btck-student-heading`}
          onDragOver={(e) => {
            e.preventDefault();
            setIsDraggingStudent(true);
          }}
          onDragLeave={() => setIsDraggingStudent(false)}
          onDrop={handleDropStudent}
          className={`bg-white dark:bg-slate-900 p-5 rounded-2xl border shadow-sm space-y-4 transition flex flex-col justify-between ${
            isDraggingStudent
              ? 'border-purple-500 ring-2 ring-purple-500/30 bg-purple-50/40 dark:bg-purple-950/20'
              : 'border-slate-200 dark:border-slate-800'
          }`}
        >
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h3 id={`${uid}-btck-student-heading`} className="font-semibold text-slate-900 dark:text-white">
                2. Tải Bài Làm BTCK Học Viên
              </h3>
              <span className="text-[11px] text-slate-400">Hỗ trợ kéo thả 1 loạt folder / .zip</span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label className="relative flex flex-col items-center justify-center p-4 border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl cursor-pointer hover:border-purple-400 transition text-center focus-within:outline focus-within:outline-2 focus-within:outline-purple-500">
                <Upload className="w-6 h-6 text-purple-500 mb-1.5" />
                <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                  Thêm File (.pbix, .pbit, .xlsx, .zip)
                </span>
                <input
                  type="file"
                  multiple
                  accept=".pbix,.pbit,.xlsx,.zip"
                  className="sr-only"
                  onChange={(e) => {
                    handleStudentInputFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>

              <label className="relative flex flex-col items-center justify-center p-4 border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl cursor-pointer hover:border-purple-400 transition text-center focus-within:outline focus-within:outline-2 focus-within:outline-purple-500">
                <FolderOpen className="w-6 h-6 text-amber-500 mb-1.5" />
                <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                  Thêm Thư mục (cộng dồn nhiều lần)
                </span>
                <input
                  type="file"
                  multiple
                  {...({ webkitdirectory: '', directory: '' } as any)}
                  className="sr-only"
                  onChange={(e) => {
                    handleStudentInputFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
              </label>
            </div>

            <div className="rounded-xl bg-slate-50 dark:bg-slate-800/50 border border-slate-100 dark:border-slate-800 p-3 text-xs text-slate-600 dark:text-slate-300 space-y-1">
              <div className="font-medium text-slate-800 dark:text-slate-100">Quy trình tự động khi chấm BTCK:</div>
              <ol className="list-decimal list-inside space-y-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                <li>Tự động lọc xem mỗi bài học viên thuộc đề nào trong {savedAnswers.length} đáp án lớp {course}.</li>
                <li>Đối chiếu độ giống nhau về <strong>cấu trúc bảng</strong> (cột, kiểu dữ liệu, số dòng/Model) &amp; <strong>Power Query M Code</strong>.</li>
                <li>Tổng hợp nhận xét chi tiết từng bảng và tin nhắn phản hồi gửi học viên.</li>
              </ol>
            </div>
          </div>

          <div className="space-y-3 pt-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="text-xs text-slate-500 dark:text-slate-400">
                  {studentEntries.length > 0
                    ? `Đã chọn ${studentGroups.length} bài BTCK (${studentEntries.length} file hợp lệ)`
                    : 'Kéo thả nhiều bài/folder học viên vào đây hoặc chọn từ máy'}
                </span>
                {studentEntries.length > 0 && !isGrading && (
                  <button
                    type="button"
                    onClick={() => setStudentEntries([])}
                    className="text-xs text-rose-500 hover:underline font-medium"
                  >
                    Xóa hết
                  </button>
                )}
              </div>

              <button
                type="submit"
                disabled={isGrading}
                className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-sm font-semibold bg-purple-600 hover:bg-purple-700 disabled:opacity-50 text-white shadow-sm transition"
              >
                {isGrading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />}
                {isGrading && gradingProgress
                  ? `Đang chấm lô ${Math.min(gradingProgress.doneBatches + 1, gradingProgress.totalBatches)}/${gradingProgress.totalBatches} (${gradingProgress.doneSubmissions}/${gradingProgress.totalSubmissions} bài)...`
                  : `Chấm BTCK (${course})`}
              </button>
            </div>

            {gradingProgress && (
              <div className="space-y-1">
                <progress
                  className="ez-progress w-full h-2"
                  style={{ ['--ez-progress-fill' as any]: '#9333ea' }}
                  value={gradingProgress.doneSubmissions}
                  max={Math.max(1, gradingProgress.totalSubmissions)}
                  aria-label="Tiến độ chấm bài tập cuối khóa"
                />
                <p role="status" aria-live="polite" className="text-[11px] text-slate-500 dark:text-slate-400">
                  Đã xử lý {gradingProgress.doneSubmissions}/{gradingProgress.totalSubmissions} bài BTCK — kết quả hiển thị ngay bên dưới.
                </p>
              </div>
            )}

            {gradeError && (
              <div
                role="alert"
                className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300"
              >
                {gradeError}
              </div>
            )}
          </div>
        </form>
      </div>

      {/* BTCK Results Section */}
      {submissions.length > 0 && (
        <div className="space-y-4">
          <h3 id={`${uid}-btck-results-heading`} className="sr-only">
            Kết quả chấm bài tập cuối khóa lớp {course}
          </h3>

          {/* KPI Summary Cards */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 ez-kpi-grid">
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800">
              <div className="text-xs text-slate-500 dark:text-slate-400">Tổng bài BTCK</div>
              <div className="text-2xl font-bold text-slate-900 dark:text-white mt-1">{stats.total}</div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-purple-200 dark:border-purple-900/50">
              <div className="text-xs text-purple-600 dark:text-purple-400">Tự động nhận diện đề</div>
              <div className="text-2xl font-bold text-purple-600 dark:text-purple-400 mt-1">
                {stats.matched}/{stats.total}
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-sky-200 dark:border-sky-900/50">
              <div className="text-xs text-sky-600 dark:text-sky-400">Giống TB: Cấu trúc / M Code</div>
              <div className="text-2xl font-bold text-sky-700 dark:text-sky-300 mt-1">
                {stats.avgStruct}% <span className="text-sm font-normal text-slate-400">/</span> {stats.avgMcode}%
              </div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-emerald-200 dark:border-emerald-900/50">
              <div className="text-xs text-emerald-600 dark:text-emerald-400">Đạt / Cần sửa</div>
              <div className="text-2xl font-bold mt-1">
                <span className="text-emerald-600 dark:text-emerald-400">{stats.passed}</span>
                <span className="text-sm font-normal text-slate-400 mx-1">/</span>
                <span className="text-rose-600 dark:text-rose-400">{stats.needFix}</span>
              </div>
            </div>
          </div>

          {/* Filter & Search Bar */}
          <search className="flex flex-col lg:flex-row gap-3 items-stretch lg:items-center justify-between bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800">
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex bg-slate-100 dark:bg-slate-800 p-1 rounded-lg text-xs">
                <button
                  type="button"
                  onClick={() => setViewMode('grouped')}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md font-medium transition ${
                    viewMode === 'grouped'
                      ? 'bg-white dark:bg-slate-700 text-purple-600 dark:text-purple-300 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  <Layers className="w-3.5 h-3.5" /> Gộp theo Bài nộp
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode('tables')}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md font-medium transition ${
                    viewMode === 'tables'
                      ? 'bg-white dark:bg-slate-700 text-purple-600 dark:text-purple-300 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  <List className="w-3.5 h-3.5" /> Chi tiết từng Bảng
                </button>
              </div>

              {[
                { id: 'ALL', label: 'Tất cả' },
                { id: 'EXACT', label: 'Đúng hoàn toàn' },
                { id: 'MINOR', label: 'Lệch nhẹ' },
                { id: 'WRONG', label: 'Có lỗi sai' },
                { id: 'UNMATCHED', label: 'Không khớp đề' },
              ].map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setStatusFilter(tab.id)}
                  className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                    statusFilter === tab.id
                      ? 'bg-purple-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2">
              {matchedAssignmentOptions.length > 1 && (
                <select
                  aria-label="Lọc theo đề BTCK đã khớp"
                  value={assignmentFilter}
                  onChange={(e) => setAssignmentFilter(e.target.value)}
                  className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-xs text-slate-900 dark:text-white outline-none max-w-xs"
                >
                  <option value="ALL">Tất cả đề BTCK ({matchedAssignmentOptions.length})</option>
                  {matchedAssignmentOptions.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              )}

              <div className="relative w-full sm:w-60">
                <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="search"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  placeholder="Tìm học viên, đề BTCK, bảng..."
                  value={searchTerm}
                  onChange={(e) => setSearchTerm(e.target.value)}
                  className="w-full pl-9 pr-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-xs text-slate-900 dark:text-white outline-none"
                />
              </div>
            </div>
          </search>

          {/* Results Table */}
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 overflow-hidden shadow-sm">
            <div
              tabIndex={0}
              role="region"
              aria-labelledby={`${uid}-btck-results-heading`}
              className="overflow-auto max-h-[680px] custom-scrollbar"
            >
              {viewMode === 'grouped' ? (
                <table className="w-full text-left border-collapse">
                  <caption className="sr-only">Bảng tổng hợp kết quả chấm BTCK theo từng bài nộp</caption>
                  <thead className="sticky top-0 z-10">
                    <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800 text-xs font-semibold text-slate-600 dark:text-slate-300">
                      <th scope="col" className="p-3.5">File Bài nộp &amp; Tác giả</th>
                      <th scope="col" className="p-3.5">Đề BTCK khớp (Tự động lọc)</th>
                      <th scope="col" className="p-3.5">Độ giống nhau</th>
                      <th scope="col" className="p-3.5">Trạng thái</th>
                      <th scope="col" className="p-3.5">Nhận xét tổng hợp (Gửi học viên)</th>
                      <th scope="col" className="p-3.5 text-right">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-sm">
                    {filteredSubmissions.map((sub) => {
                      const feedbackText = customFeedbacks[sub.student_file] ?? sub.overall_feedback;
                      return (
                        <tr key={sub.id} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                          <th scope="row" className="p-3.5 align-top font-normal">
                            <div className="font-medium text-slate-900 dark:text-white break-all">{sub.student_file}</div>
                            <div className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                              {sub.file_type} • Tác giả: {sub.creator}
                            </div>
                          </th>

                          <td className="p-3.5 align-top space-y-1.5 max-w-xs">
                            {sub.matched_answer_name ? (
                              <>
                                <div className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-purple-50 dark:bg-purple-950/50 border border-purple-200 dark:border-purple-800 text-xs font-semibold text-purple-700 dark:text-purple-300 break-all">
                                  <FileSpreadsheet className="w-3.5 h-3.5 shrink-0" />
                                  <span>{sub.matched_answer_name}</span>
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500 dark:text-slate-400">
                                  <span className="font-medium text-slate-700 dark:text-slate-300">
                                    {sub.match_method === 'ai_verified' ? 'AI xác nhận' : 'Tự động'}: {sub.match_confidence_pct}%
                                  </span>
                                  <span>•</span>
                                  <span>
                                    Khớp {sub.matched_table_count}/{sub.answer_table_count} bảng
                                  </span>
                                </div>
                                {sub.missing_tables.length > 0 && (
                                  <div className="text-[11px] text-rose-600 dark:text-rose-400">
                                    Thiếu bảng: {sub.missing_tables.slice(0, 3).join(', ')}
                                    {sub.missing_tables.length > 3 ? ` (+${sub.missing_tables.length - 3})` : ''}
                                  </div>
                                )}
                              </>
                            ) : (
                              <div className="text-xs text-slate-500 dark:text-slate-400 space-y-1">
                                <div className="font-medium text-rose-600 dark:text-rose-400">Chưa khớp đề nào</div>
                                {sub.top_candidates.length > 0 && (
                                  <div className="text-[11px]">
                                    Gần nhất: {sub.top_candidates[0].assignment_name} ({sub.top_candidates[0].score_pct}%)
                                  </div>
                                )}
                              </div>
                            )}
                          </td>

                          <td className="p-3.5 align-top whitespace-nowrap">
                            {sub.matched_answer_name ? (
                              <div className="space-y-1.5">
                                <div
                                  className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                                    sub.avg_structure_similarity_pct
                                  )}`}
                                >
                                  <Table2 className="w-3 h-3" />
                                  Cấu trúc: {sub.avg_structure_similarity_pct}%
                                </div>
                                <br />
                                <div
                                  className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                                    sub.avg_mcode_similarity_pct
                                  )}`}
                                >
                                  <Code2 className="w-3 h-3" />
                                  M Code: {sub.avg_mcode_similarity_pct}%
                                </div>
                              </div>
                            ) : (
                              <span className="text-xs text-slate-400">—</span>
                            )}
                          </td>

                          <td className="p-3.5 align-top whitespace-nowrap">{renderStatusBadge(sub.overall_status)}</td>

                          <td className="p-3.5 align-top text-xs text-slate-700 dark:text-slate-300 whitespace-pre-line max-w-xl">
                            {feedbackText}
                          </td>

                          <td className="p-3.5 align-top text-right whitespace-nowrap">
                            <div className="inline-flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() => handleCopyFeedback(sub.id, feedbackText)}
                                title="Copy nhận xét"
                                aria-label="Copy nhận xét"
                                className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                              >
                                {copiedKey === sub.id ? (
                                  <Check className="w-4 h-4 text-emerald-500" />
                                ) : (
                                  <Copy className="w-4 h-4" />
                                )}
                              </button>
                              <button
                                type="button"
                                onClick={() => setEditTarget({ key: sub.student_file, text: feedbackText })}
                                title="Sửa nhận xét"
                                aria-label="Sửa nhận xét"
                                className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                              >
                                <Edit3 className="w-4 h-4" />
                              </button>
                              <button
                                type="button"
                                onClick={() => openDetailModal(sub, null)}
                                title="Xem đối chiếu Cấu trúc bảng & M Code"
                                aria-label="Xem đối chiếu Cấu trúc bảng và M Code"
                                className="p-1.5 rounded-lg bg-purple-50 hover:bg-purple-100 dark:bg-purple-950/50 dark:hover:bg-purple-900/50 text-purple-600 dark:text-purple-300"
                              >
                                <Code2 className="w-4 h-4" />
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              ) : (
                <table className="w-full text-left border-collapse">
                  <caption className="sr-only">Bảng chi tiết đối chiếu từng bảng của bài tập cuối khóa</caption>
                  <thead className="sticky top-0 z-10">
                    <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800 text-xs font-semibold text-slate-600 dark:text-slate-300">
                      <th scope="col" className="p-3.5">Bài nộp &amp; Đề BTCK khớp</th>
                      <th scope="col" className="p-3.5">Bảng HV ↔ Đáp án</th>
                      <th scope="col" className="p-3.5">Cấu trúc bảng</th>
                      <th scope="col" className="p-3.5">Power Query M Code</th>
                      <th scope="col" className="p-3.5">Trạng thái</th>
                      <th scope="col" className="p-3.5 text-right">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-sm">
                    {filteredTables.map((t, idx) => {
                      const parentSub = submissions.find((s) => s.student_file === t.student_file) || null;
                      return (
                        <tr key={`${t.id}-${idx}`} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                          <th scope="row" className="p-3.5 align-top font-normal">
                            <div className="font-medium text-slate-900 dark:text-white break-all">{t.student_file}</div>
                            <div className="text-[11px] text-purple-600 dark:text-purple-400 font-medium mt-0.5">
                              Đề: {t.matched_answer_name}
                            </div>
                          </th>
                          <td className="p-3.5 align-top font-mono text-xs">
                            <div className="text-indigo-600 dark:text-indigo-400 font-semibold">{t.table_name}</div>
                            {t.table_name.toLowerCase() !== t.answer_table_name.toLowerCase() && (
                              <div className="text-[11px] text-slate-500 mt-0.5">↔ {t.answer_table_name}</div>
                            )}
                          </td>
                          <td className="p-3.5 align-top max-w-xs space-y-1">
                            <span
                              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                                t.structure_similarity_pct
                              )}`}
                            >
                              {t.structure_similarity_pct}%
                            </span>
                            <div className="text-xs text-slate-600 dark:text-slate-300">{t.structure_comment}</div>
                          </td>
                          <td className="p-3.5 align-top max-w-xs space-y-1">
                            <span
                              className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                                t.mcode_similarity_pct
                              )}`}
                            >
                              {t.mcode_similarity_pct}%
                            </span>
                            <div className="text-xs text-slate-600 dark:text-slate-300">{t.mcode_comment}</div>
                          </td>
                          <td className="p-3.5 align-top whitespace-nowrap">{renderStatusBadge(t.status)}</td>
                          <td className="p-3.5 align-top text-right whitespace-nowrap">
                            <div className="inline-flex items-center gap-1.5">
                              <button
                                type="button"
                                onClick={() =>
                                  handleCopyFeedback(
                                    `${t.id}-${idx}`,
                                    t.feedback || `${t.structure_comment}\n${t.mcode_comment}`
                                  )
                                }
                                title="Copy nhận xét bảng"
                                aria-label="Copy nhận xét bảng"
                                className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                              >
                                {copiedKey === `${t.id}-${idx}` ? (
                                  <Check className="w-4 h-4 text-emerald-500" />
                                ) : (
                                  <Copy className="w-4 h-4" />
                                )}
                              </button>
                              {parentSub && (
                                <button
                                  type="button"
                                  onClick={() => openDetailModal(parentSub, t.table_name)}
                                  title="Xem đối chiếu chi tiết bảng này"
                                  aria-label="Xem đối chiếu chi tiết bảng này"
                                  className="p-1.5 rounded-lg bg-purple-50 hover:bg-purple-100 dark:bg-purple-950/50 dark:hover:bg-purple-900/50 text-purple-600 dark:text-purple-300"
                                >
                                  <Code2 className="w-4 h-4" />
                                </button>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Modal Đối Chiếu Chi Tiết Cấu Trúc Bảng & Power Query M Code */}
      <AccessibleModal
        isOpen={detailSubmission !== null}
        onClose={() => {
          setDetailSubmission(null);
          setDetailFocusTable(null);
        }}
        labelledBy={`${uid}-detail-modal-title`}
        contentClassName="w-full max-w-5xl"
      >
        {detailSubmission && (
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 w-full max-h-[88vh] flex flex-col overflow-hidden shadow-xl">
            <div className="flex items-start justify-between gap-4 p-4 border-b border-slate-200 dark:border-slate-800">
              <div className="space-y-1 min-w-0">
                <h3 id={`${uid}-detail-modal-title`} className="font-semibold text-slate-900 dark:text-white break-all">
                  Đối chiếu BTCK — {detailSubmission.student_file}
                </h3>
                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                  <span>Lớp: {detailSubmission.course}</span>
                  <span>•</span>
                  <span>
                    Đề khớp:{' '}
                    <strong className="text-purple-700 dark:text-purple-300">
                      {detailSubmission.matched_answer_name || 'Chưa khớp đề'}
                    </strong>
                    {detailSubmission.matched_answer_name && ` (${detailSubmission.match_confidence_pct}%)`}
                  </span>
                </div>
                {detailSubmission.match_reason && (
                  <p className="text-[11px] text-slate-500 dark:text-slate-400">{detailSubmission.match_reason}</p>
                )}
              </div>
              <button
                type="button"
                onClick={() => {
                  setDetailSubmission(null);
                  setDetailFocusTable(null);
                }}
                aria-label="Đóng cửa sổ đối chiếu"
                className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-500"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            <div className="p-4 overflow-y-auto space-y-5 custom-scrollbar">
              {/* Tổng quan bảng thiếu/dư & Relationship */}
              {(detailSubmission.missing_tables.length > 0 ||
                detailSubmission.extra_tables.length > 0 ||
                detailSubmission.relationship_check) && (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                  {detailSubmission.missing_tables.length > 0 && (
                    <div className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/30 border border-rose-200 dark:border-rose-900 text-rose-800 dark:text-rose-300">
                      <div className="font-semibold">Thiếu bảng so với đề chuẩn ({detailSubmission.missing_tables.length}):</div>
                      <div className="mt-1">{detailSubmission.missing_tables.join(', ')}</div>
                    </div>
                  )}
                  {detailSubmission.extra_tables.length > 0 && (
                    <div className="p-3 rounded-xl bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-900 text-amber-800 dark:text-amber-300">
                      <div className="font-semibold">Bảng dư / chưa ghép được ({detailSubmission.extra_tables.length}):</div>
                      <div className="mt-1">{detailSubmission.extra_tables.join(', ')}</div>
                    </div>
                  )}
                  {detailSubmission.relationship_check && (
                    <div
                      className={`p-3 rounded-xl border md:col-span-2 ${
                        detailSubmission.relationship_check.is_match
                          ? 'bg-emerald-50 dark:bg-emerald-950/30 border-emerald-200 dark:border-emerald-900 text-emerald-800 dark:text-emerald-300'
                          : 'bg-amber-50 dark:bg-amber-950/30 border-amber-200 dark:border-amber-900 text-amber-800 dark:text-amber-300'
                      }`}
                    >
                      <div className="font-semibold">
                        Đối chiếu Relationship Power BI: {detailSubmission.relationship_check.summary}
                      </div>
                    </div>
                  )}
                </div>
              )}

              {detailSubmission.tables.length === 0 ? (
                <div className="p-4 rounded-xl bg-slate-50 dark:bg-slate-800/60 text-xs text-slate-600 dark:text-slate-300 space-y-2">
                  <div className="font-semibold">Chưa có cặp bảng nào được đối chiếu.</div>
                  <div className="whitespace-pre-line">{detailSubmission.overall_feedback}</div>
                  {detailSubmission.top_candidates.length > 0 && (
                    <div>
                      <span className="font-medium">Top đề gần nhất: </span>
                      {detailSubmission.top_candidates
                        .map((c) => `${c.assignment_name} (${c.score_pct}%)`)
                        .join(' • ')}
                    </div>
                  )}
                </div>
              ) : (
                detailSubmission.tables
                  .filter((t) => !detailFocusTable || t.table_name === detailFocusTable)
                  .map((t, i) => (
                    <div
                      key={`${t.id}-${i}`}
                      className="space-y-3 border border-slate-200 dark:border-slate-800 rounded-2xl p-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-sm font-bold text-indigo-600 dark:text-indigo-400">
                            Bảng HV: {t.table_name}
                          </span>
                          {t.table_name.toLowerCase() !== t.answer_table_name.toLowerCase() && (
                            <span className="font-mono text-xs text-slate-500">
                              (↔ Bảng chuẩn: {t.answer_table_name})
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-2">
                          <span
                            className={`px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                              t.structure_similarity_pct
                            )}`}
                          >
                            Cấu trúc: {t.structure_similarity_pct}%
                          </span>
                          <span
                            className={`px-2 py-0.5 rounded-md border text-[11px] font-semibold ${getSimilarityTone(
                              t.mcode_similarity_pct
                            )}`}
                          >
                            M Code: {t.mcode_similarity_pct}%
                          </span>
                          {renderStatusBadge(t.status)}
                        </div>
                      </div>

                      {/* 1. Đối chiếu Cấu trúc bảng */}
                      <div className="p-3.5 rounded-xl bg-slate-50 dark:bg-slate-800/50 border border-slate-200/80 dark:border-slate-700/80 space-y-2 text-xs">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="font-semibold text-slate-900 dark:text-white flex items-center gap-1.5">
                            <Table2 className="w-4 h-4 text-sky-600 dark:text-sky-400" />
                            Đối chiếu Cấu trúc bảng ({t.structure_check.summary})
                          </div>
                          <span className="text-[11px] text-slate-500">
                            Nguồn: {formatStructureSource(t.structure_check.student_source)} /{' '}
                            {formatStructureSource(t.structure_check.answer_source)}
                          </span>
                        </div>

                        {t.structure_check.student_rows != null && t.structure_check.answer_rows != null && (
                          <div className="text-[11px] text-slate-600 dark:text-slate-300">
                            Số dòng: <strong>HV {t.structure_check.student_rows.toLocaleString()}</strong> |{' '}
                            <strong>Chuẩn {t.structure_check.answer_rows.toLocaleString()}</strong>
                          </div>
                        )}

                        <div className="flex flex-wrap gap-1.5 pt-0.5">
                          {t.structure_check.matched_cols.map((col) => (
                            <span
                              key={`m-${col}`}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-emerald-100/80 text-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300"
                            >
                              ✓ {col}
                            </span>
                          ))}
                          {t.structure_check.missing_cols.map((col) => (
                            <span
                              key={`miss-${col}`}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-rose-100 text-rose-800 dark:bg-rose-950/60 dark:text-rose-300 font-medium"
                            >
                              − Thiếu: {col}
                            </span>
                          ))}
                          {t.structure_check.extra_cols.map((col) => (
                            <span
                              key={`ext-${col}`}
                              className="px-2 py-0.5 rounded-md text-[11px] bg-amber-100 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                            >
                              + Dư: {col}
                            </span>
                          ))}
                        </div>

                        {t.structure_check.dtype_mismatches.length > 0 && (
                          <div className="text-[11px] text-amber-700 dark:text-amber-300">
                            <strong>Lệch kiểu dữ liệu:</strong> {t.structure_check.dtype_mismatches.join(' • ')}
                          </div>
                        )}

                        {t.structure_check.schema_check && !t.structure_check.schema_check.is_match && (
                          <div className="text-[11px] text-amber-700 dark:text-amber-300">
                            <strong>DAX / Schema Power BI:</strong> {t.structure_check.schema_check.summary}
                          </div>
                        )}

                        {t.structure_comment && (
                          <div className="text-slate-700 dark:text-slate-200 pt-1 border-t border-slate-200/70 dark:border-slate-700/70">
                            <strong>Nhận xét cấu trúc:</strong> {t.structure_comment}
                          </div>
                        )}
                      </div>

                      {/* 2. Đối chiếu Power Query M Code */}
                      <div className="space-y-2 text-xs">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-slate-700 dark:text-slate-200">
                          <span className="font-semibold flex items-center gap-1.5">
                            <Code2 className="w-4 h-4 text-purple-600 dark:text-purple-400" />
                            Đối chiếu Power Query M Code ({t.mcode_check.summary})
                          </span>
                          <span className="text-[11px] text-slate-500">
                            Số bước: HV {t.mcode_check.student_step_count} / Chuẩn {t.mcode_check.answer_step_count}
                          </span>
                        </div>

                        {(t.mcode_check.missing_functions.length > 0 || t.mcode_check.extra_functions.length > 0) && (
                          <div className="flex flex-wrap gap-1.5">
                            {t.mcode_check.missing_functions.map((fn) => (
                              <span
                                key={`mf-${fn}`}
                                className="px-2 py-0.5 rounded-md font-mono text-[11px] bg-rose-50 text-rose-700 border border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-900"
                              >
                                Thiếu hàm: {fn}
                              </span>
                            ))}
                            {t.mcode_check.extra_functions.map((fn) => (
                              <span
                                key={`ef-${fn}`}
                                className="px-2 py-0.5 rounded-md font-mono text-[11px] bg-sky-50 text-sky-700 border border-sky-200 dark:bg-sky-950/40 dark:text-sky-300 dark:border-sky-900"
                              >
                                Dùng thêm: {fn}
                              </span>
                            ))}
                          </div>
                        )}

                        {t.mcode_comment && (
                          <div className="p-2.5 rounded-lg bg-purple-50/50 dark:bg-purple-950/20 border border-purple-100 dark:border-purple-900/50 text-slate-700 dark:text-slate-200">
                            <strong>Nhận xét Power Query:</strong> {t.mcode_comment}
                          </div>
                        )}

                        {(t.student_code || t.expected_code) && (
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                            <div>
                              <div className="text-[11px] font-semibold text-slate-500 mb-1">M CODE HỌC VIÊN</div>
                              <pre className="p-3 rounded-xl bg-slate-950 text-slate-100 text-xs overflow-x-auto whitespace-pre-wrap max-h-72 custom-scrollbar">
                                {t.student_code || '(Trống)'}
                              </pre>
                            </div>
                            <div>
                              <div className="text-[11px] font-semibold text-emerald-600 mb-1">M CODE ĐÁP ÁN CHUẨN</div>
                              <pre className="p-3 rounded-xl bg-slate-950 text-emerald-300 text-xs overflow-x-auto whitespace-pre-wrap max-h-72 custom-scrollbar">
                                {t.expected_code || '(Trống)'}
                              </pre>
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  ))
              )}

              {detailFocusTable && detailSubmission.tables.length > 1 && (
                <div className="text-center">
                  <button
                    type="button"
                    onClick={() => setDetailFocusTable(null)}
                    className="text-xs font-medium text-purple-600 dark:text-purple-400 hover:underline"
                  >
                    Xem tất cả {detailSubmission.tables.length} bảng trong bài nộp này
                  </button>
                </div>
              )}
            </div>
          </div>
        )}
      </AccessibleModal>

      {/* Modal Chỉnh sửa nhận xét BTCK */}
      <AccessibleModal
        isOpen={editTarget !== null}
        onClose={() => setEditTarget(null)}
        labelledBy={`${uid}-edit-modal-title`}
        contentClassName="w-full max-w-lg"
      >
        {editTarget !== null && (
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 w-full p-5 space-y-4 shadow-xl">
            <div className="flex items-center justify-between">
              <h3 id={`${uid}-edit-modal-title`} className="font-semibold text-slate-900 dark:text-white">
                Chỉnh sửa nhận xét BTCK
              </h3>
              <button
                type="button"
                onClick={() => setEditTarget(null)}
                aria-label="Đóng"
                className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800"
              >
                <X className="w-5 h-5" />
              </button>
            </div>
            <label htmlFor={`${uid}-edit-textarea`} className="sr-only">
              Nội dung nhận xét gửi học viên
            </label>
            <textarea
              id={`${uid}-edit-textarea`}
              rows={8}
              value={editTarget.text}
              onChange={(e) => setEditTarget({ ...editTarget, text: e.target.value })}
              className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-900 dark:text-white outline-none"
            />
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setEditTarget(null)}
                className="px-4 py-2 rounded-xl text-sm bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
              >
                Hủy
              </button>
              <button
                type="button"
                onClick={() => {
                  setCustomFeedbacks((prev) => ({ ...prev, [editTarget.key]: editTarget.text }));
                  setEditTarget(null);
                }}
                className="px-4 py-2 rounded-xl text-sm font-medium bg-purple-600 hover:bg-purple-700 text-white"
              >
                Lưu thay đổi
              </button>
            </div>
          </div>
        )}
      </AccessibleModal>
    </section>
  );
};
