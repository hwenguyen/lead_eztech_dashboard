import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  AlertTriangle,
  XCircle,
  Upload,
  FolderOpen,
  FileSpreadsheet,
  Sparkles,
  Copy,
  Check,
  Code2,
  Edit3,
  Trash2,
  Plus,
  Search,
  Database,
  X,
  Loader2,
  KeyRound,
  Layers,
  List,
} from 'lucide-react';
import { showAppToast } from '../utils/toast';
import { getStoredAuth } from '../services/api';

interface DataCheckResult {
  is_exact_match: boolean;
  match_ratio: number;
  student_rows: number;
  answer_rows: number;
  student_cols: number;
  answer_cols: number;
  matched_rows: number;
  missing_cols: string[];
  extra_cols: string[];
  diff_columns: string[];
  issues: string[];
  summary: string;
}

interface SchemaCheckResult {
  is_match: boolean;
  missing_cols?: string[];
  extra_cols?: string[];
  dtype_mismatches?: string[];
  calc_col_diffs?: string[];
  missing_measures?: string[];
  diff_measures?: { name: string; student_dax: string; answer_dax: string }[];
  issues: string[];
  summary: string;
}

interface GradeRecord {
  id: string;
  student_file: string;
  table_name: string;
  status: string;
  feedback: string;
  student_code: string;
  expected_code: string;
  creator: string;
  file_type: string;
  data_check?: DataCheckResult | null;
  schema_check?: SchemaCheckResult | null;
}

interface GroupedStudentResult {
  student_file: string;
  creator: string;
  file_type: string;
  finalStatus: string;
  finalFeedback: string;
  tables: GradeRecord[];
}

interface AnswerFileItem {
  id: number;
  course: string;
  session_number: number;
  file_path: string;
  file_name: string;
  table_count?: number;
  excel_table_count?: number;
  schema_table_count?: number;
  relationship_count?: number;
  exists: boolean;
}

interface SelectedEntry {
  file: File;
  relPath: string;
}

const MAX_GROUPS_PER_BATCH = 5;
const MAX_BYTES_PER_BATCH = 20 * 1024 * 1024; // 20MB/lô tránh vượt giới hạn proxy/timeout

const RAW_API_URL = ((import.meta as any).env?.VITE_API_URL || 'http://localhost:8000/api').replace(/\/$/, '');
const API_BASE = RAW_API_URL.endsWith('/api') ? RAW_API_URL : `${RAW_API_URL}/api`;

function isValidBtvnPath(relPath: string): boolean {
  const norm = relPath.replace(/\\/g, '/');
  const parts = norm.split('/').filter(Boolean);
  if (parts.length === 0) return false;
  if (parts.some((p) => p.toLowerCase() === '__macosx' || p === '.git')) return false;
  const base = parts[parts.length - 1];
  if (base.startsWith('~$') || base.startsWith('.')) return false;
  const low = base.toLowerCase();
  return (
    low.endsWith('.pbix') ||
    low.endsWith('.pbit') ||
    low.endsWith('.xlsx') ||
    low.endsWith('.tmdl') ||
    low.endsWith('.bim') ||
    low.endsWith('.zip') ||
    low === 'creator.txt'
  );
}

function getSubmissionGroupKey(relPath: string): string {
  const norm = relPath.replace(/\\/g, '/').replace(/^\/+/, '');
  const parts = norm.split('/').filter(Boolean);
  const pbipIdx = parts.findIndex((p) => {
    const low = p.toLowerCase();
    return low.endsWith('.dataset') || low.endsWith('.semanticmodel');
  });
  if (pbipIdx >= 0) {
    return `pbip:${parts.slice(0, pbipIdx + 1).join('/')}`;
  }
  const base = (parts[parts.length - 1] || '').toLowerCase();
  if (base.endsWith('.tmdl') || base.endsWith('.bim') || base === 'creator.txt') {
    let dirParts = parts.slice(0, -1);
    if (
      dirParts.length >= 2 &&
      dirParts[dirParts.length - 1].toLowerCase() === 'tables' &&
      dirParts[dirParts.length - 2].toLowerCase() === 'definition'
    ) {
      dirParts = dirParts.slice(0, -2);
    } else if (dirParts.length >= 1 && dirParts[dirParts.length - 1].toLowerCase() === 'definition') {
      dirParts = dirParts.slice(0, -1);
    }
    return `pbip:${dirParts.join('/') || 'root'}`;
  }
  return `file:${norm}`;
}

function groupEntriesIntoSubmissions(entries: SelectedEntry[]): SelectedEntry[][] {
  const map = new Map<string, SelectedEntry[]>();
  for (const entry of entries) {
    const key = getSubmissionGroupKey(entry.relPath);
    const list = map.get(key);
    if (list) list.push(entry);
    else map.set(key, [entry]);
  }
  return Array.from(map.values());
}

function chunkSubmissions(groups: SelectedEntry[][]): { files: SelectedEntry[]; groupCount: number }[] {
  const batches: { files: SelectedEntry[]; groupCount: number }[] = [];
  let curFiles: SelectedEntry[] = [];
  let curBytes = 0;
  let curGroups = 0;

  for (const group of groups) {
    const groupBytes = group.reduce((sum, e) => sum + e.file.size, 0);
    if (curGroups > 0 && (curGroups >= MAX_GROUPS_PER_BATCH || curBytes + groupBytes > MAX_BYTES_PER_BATCH)) {
      batches.push({ files: curFiles, groupCount: curGroups });
      curFiles = [];
      curBytes = 0;
      curGroups = 0;
    }
    curFiles.push(...group);
    curBytes += groupBytes;
    curGroups += 1;
  }
  if (curFiles.length > 0) {
    batches.push({ files: curFiles, groupCount: curGroups });
  }
  return batches;
}

async function readAllDirectoryEntries(reader: any): Promise<any[]> {
  const all: any[] = [];
  while (true) {
    const chunk: any[] = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
    if (!chunk || chunk.length === 0) break;
    all.push(...chunk);
  }
  return all;
}

async function traverseFileSystemEntry(entry: any, prefix = ''): Promise<SelectedEntry[]> {
  if (!entry) return [];
  if (entry.isFile) {
    const file: File = await new Promise((resolve, reject) => entry.file(resolve, reject));
    const relPath = prefix ? `${prefix}/${file.name}` : file.name;
    return isValidBtvnPath(relPath) ? [{ file, relPath }] : [];
  }
  if (entry.isDirectory) {
    const dirName = entry.name || '';
    if (dirName.toLowerCase() === '__macosx' || dirName.startsWith('.')) return [];
    const nextPrefix = prefix ? `${prefix}/${dirName}` : dirName;
    const reader = entry.createReader();
    const children = await readAllDirectoryEntries(reader);
    const out: SelectedEntry[] = [];
    for (const child of children) {
      const sub = await traverseFileSystemEntry(child, nextPrefix);
      out.push(...sub);
    }
    return out;
  }
  return [];
}

async function extractEntriesFromDataTransfer(dt: DataTransfer): Promise<SelectedEntry[]> {
  const items = Array.from(dt.items || []);
  const entries = items
    .map((item) => (item as any).webkitGetAsEntry?.())
    .filter(Boolean);

  if (entries.length > 0) {
    const out: SelectedEntry[] = [];
    for (const entry of entries) {
      const sub = await traverseFileSystemEntry(entry);
      out.push(...sub);
    }
    return out;
  }

  return Array.from(dt.files || [])
    .map((file) => ({ file, relPath: (file as any).webkitRelativePath || file.name }))
    .filter((e) => isValidBtvnPath(e.relPath));
}

function cleanCoreFeedback(text: string): string {
  if (!text) return '';
  return text
    .split('\n')
    .filter((l) => {
      const lower = l.toLowerCase();
      if (lower.includes('chào') && lower.includes('trợ giảng')) return false;
      if (lower.includes('chúc') && (lower.includes('học tốt') || lower.includes('thành công'))) return false;
      return true;
    })
    .join('\n')
    .trim();
}

function buildAggregatedFeedback(tables: GradeRecord[]): { finalStatus: string; finalFeedback: string } {
  const allCorrect = tables.every((t) => t.status.includes('Đúng hoàn toàn'));
  if (allCorrect) {
    const rawFeedbacks = tables
      .map((t) => cleanCoreFeedback(t.feedback))
      .filter(Boolean)
      .join('\n');
    const uniqueLines = Array.from(
      new Set(
        rawFeedbacks
          .split('\n')
          .map((l) => l.trim())
          .filter(Boolean)
      )
    ).join('\n');
    const body = uniqueLines || '- Mình đã thực hành các thao tác rất đúng và chính xác rồi ạ';
    return {
      finalStatus: 'Đúng hoàn toàn',
      finalFeedback: `Em chào chị, các bạn trợ giảng đã xem BTVN của mình, em gửi lại mình feedback nhé ạ:\n\n${body}\n\nChị cố gắng tiếp tục duy trì làm BTVN để mình có thể hiểu bài hơn nhé ạ.`,
    };
  }

  const issues: string[] = [];
  tables.forEach((t) => {
    if (!t.status.includes('Đúng hoàn toàn')) {
      const core = cleanCoreFeedback(t.feedback) || '- Có lỗi sai trong quá trình thực hiện.';
      issues.push(`[ Bảng '${t.table_name}' ]:\n${core}`);
    }
  });
  return {
    finalStatus: 'Có lỗi sai',
    finalFeedback: `Em chào chị, các bạn trợ giảng đã xem BTVN của mình, em gửi lại mình feedback nhé ạ:\n\n${issues.join(
      '\n\n'
    )}\n\nChị xem lại bài làm và có vướng mắc thì nhắn lên nhóm support 1-1 nhé ạ.\nChị cố gắng tiếp tục duy trì làm BTVN để mình có thể hiểu bài hơn nhé ạ.`,
  };
}

export const BtvnGraderDashboard: React.FC = () => {
  const [hasGeminiKey, setHasGeminiKey] = useState<boolean>(true);
  const [maskedKey, setMaskedKey] = useState<string>('');

  // Answer selection
  const [answerFilesList, setAnswerFilesList] = useState<AnswerFileItem[]>([]);
  const [answerMode, setAnswerMode] = useState<'saved' | 'upload'>('saved');
  const [selectedAnswerId, setSelectedAnswerId] = useState<string>('');
  const [uploadedAnswerFiles, setUploadedAnswerFiles] = useState<SelectedEntry[]>([]);

  // Student files (hỗ trợ cộng dồn nhiều folder / kéo-thả nhiều folder cùng lúc)
  const [studentEntries, setStudentEntries] = useState<SelectedEntry[]>([]);
  const [isDraggingStudent, setIsDraggingStudent] = useState(false);

  // Grading state & results
  const [isGrading, setIsGrading] = useState(false);
  const [gradingProgress, setGradingProgress] = useState<{
    doneSubmissions: number;
    totalSubmissions: number;
    doneBatches: number;
    totalBatches: number;
  } | null>(null);
  const [gradeError, setGradeError] = useState<string | null>(null);
  const [records, setRecords] = useState<GradeRecord[]>([]);
  const [customFeedbacks, setCustomFeedbacks] = useState<Record<string, string>>({});
  const [viewMode, setViewMode] = useState<'grouped' | 'tables'>('grouped');
  const [statusFilter, setStatusFilter] = useState<string>('ALL');
  const [searchTerm, setSearchTerm] = useState<string>('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  // Modals
  const [diffTables, setDiffTables] = useState<{ fileName: string; tables: GradeRecord[] } | null>(null);
  const [editTarget, setEditTarget] = useState<{ key: string; text: string; isGrouped: boolean } | null>(null);

  // Manage Answer Modal
  const [showManageModal, setShowManageModal] = useState(false);
  const [newCourse, setNewCourse] = useState<'Power Query' | 'Power BI'>('Power Query');
  const [newSession, setNewSession] = useState<number>(1);
  const [newAnswerFiles, setNewAnswerFiles] = useState<File[]>([]);
  const [isUploadingAnswer, setIsUploadingAnswer] = useState(false);

  const authHeaders = (): Record<string, string> => {
    const { token } = getStoredAuth();
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  const fetchSettings = async () => {
    try {
      const res = await fetch(`${API_BASE}/btvn/settings`, { headers: authHeaders() });
      if (res.ok) {
        const data = await res.json();
        setHasGeminiKey(Boolean(data.has_gemini_key));
        setMaskedKey(data.masked_key || '');
      }
    } catch {
      // ignore
    }
  };

  const fetchAnswerFiles = async () => {
    try {
      const res = await fetch(`${API_BASE}/btvn/answer_files`, { headers: authHeaders() });
      if (res.ok) {
        const data: AnswerFileItem[] = await res.json();
        setAnswerFilesList(data);
        if (data.length > 0 && !selectedAnswerId) {
          setSelectedAnswerId(String(data[0].id));
        }
      }
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    fetchSettings();
    fetchAnswerFiles();
  }, []);

  const appendStudentEntries = (incoming: SelectedEntry[]) => {
    if (incoming.length === 0) {
      showAppToast('Không tìm thấy file hợp lệ (.pbix, .xlsx, .tmdl, .bim, .zip)', 'error');
      return;
    }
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

  const handleDropStudent = async (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDraggingStudent(false);
    try {
      const dropped = await extractEntriesFromDataTransfer(e.dataTransfer);
      appendStudentEntries(dropped);
    } catch {
      showAppToast('Không thể đọc thư mục kéo thả', 'error');
    }
  };

  const submissionGroups = useMemo(() => groupEntriesIntoSubmissions(studentEntries), [studentEntries]);

  const handleStartGrade = async () => {
    if (studentEntries.length === 0) {
      setGradeError('Vui lòng chọn hoặc kéo thả ít nhất 1 file/thư mục bài làm của học viên.');
      return;
    }
    setGradeError(null);
    setIsGrading(true);
    setRecords([]);
    setCustomFeedbacks({});

    const batches = chunkSubmissions(submissionGroups);
    const totalSubmissions = submissionGroups.length;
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
        batch.files.forEach((entry) => {
          formData.append('student_files', entry.file, entry.relPath);
        });

        if (answerMode === 'saved' && selectedAnswerId) {
          formData.append('answer_file_id', selectedAnswerId);
        } else if (answerMode === 'upload' && uploadedAnswerFiles.length > 0) {
          uploadedAnswerFiles.forEach((entry) => {
            formData.append('answer_files', entry.file, entry.relPath);
          });
        }

        const res = await fetch(`${API_BASE}/btvn/upload_grade`, {
          method: 'POST',
          headers: authHeaders(),
          body: formData,
        });

        if (!res.ok) {
          const err = await res.json().catch(() => ({ detail: `Lỗi ở lô ${bIdx + 1}` }));
          errors.push(`Lô ${bIdx + 1}/${batches.length}: ${err.detail || 'Lỗi chấm bài'}`);
        } else {
          const data = await res.json();
          const batchRecords: GradeRecord[] = data.records || [];
          setRecords((prev) => [...prev, ...batchRecords]);
          if (typeof data.has_gemini_key === 'boolean') {
            setHasGeminiKey(data.has_gemini_key);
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
      setGradeError(err.message || 'Đã xảy ra lỗi khi chấm bài.');
    } finally {
      setIsGrading(false);
      setGradingProgress(null);
    }
  };

  const handleUploadAnswer = async (e: React.FormEvent) => {
    e.preventDefault();
    if (newAnswerFiles.length === 0) return;
    setIsUploadingAnswer(true);
    try {
      const formData = new FormData();
      formData.append('course', newCourse);
      formData.append('session_number', String(newSession));
      newAnswerFiles.forEach((f) => {
        formData.append('files', f);
        formData.append('paths', (f as any).webkitRelativePath || f.name);
      });

      const res = await fetch(`${API_BASE}/btvn/answer_files`, {
        method: 'POST',
        headers: authHeaders(),
        body: formData,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: 'Upload thất bại' }));
        throw new Error(err.detail || 'Upload thất bại');
      }
      setNewAnswerFiles([]);
      await fetchAnswerFiles();
    } catch (err: any) {
      showAppToast(err.message || 'Lỗi upload đáp án', 'error');
    } finally {
      setIsUploadingAnswer(false);
    }
  };

  const handleDeleteAnswer = async (id: number) => {
    if (!confirm('Xóa file đáp án này?')) return;
    const res = await fetch(`${API_BASE}/btvn/answer_files/${id}`, {
      method: 'DELETE',
      headers: authHeaders(),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: 'Xóa đáp án thất bại' }));
      showAppToast(err.detail || 'Xóa đáp án thất bại', 'error');
      return;
    }
    await fetchAnswerFiles();
  };

  const handleCopyFeedback = (key: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1500);
  };

  const groupedResults: GroupedStudentResult[] = useMemo(() => {
    const map: Record<string, GradeRecord[]> = {};
    records.forEach((r) => {
      const fname = r.student_file || 'Unknown';
      if (!map[fname]) map[fname] = [];
      map[fname].push(r);
    });
    return Object.entries(map).map(([student_file, tables]) => {
      const { finalStatus, finalFeedback } = buildAggregatedFeedback(tables);
      return {
        student_file,
        creator: tables[0]?.creator || 'Unknown',
        file_type: tables[0]?.file_type || '',
        finalStatus,
        finalFeedback: customFeedbacks[student_file] ?? finalFeedback,
        tables,
      };
    });
  }, [records, customFeedbacks]);

  const stats = useMemo(() => {
    const totalFiles = groupedResults.length;
    const totalTables = records.length;
    const exactFiles = groupedResults.filter((g) => g.finalStatus === 'Đúng hoàn toàn').length;
    const wrongFiles = totalFiles - exactFiles;
    return { totalFiles, totalTables, exactFiles, wrongFiles };
  }, [groupedResults, records]);

  const filteredGrouped = useMemo(() => {
    return groupedResults.filter((g) => {
      const matchStatus =
        statusFilter === 'ALL' ||
        (statusFilter === 'EXACT' && g.finalStatus === 'Đúng hoàn toàn') ||
        (statusFilter === 'WRONG' && g.finalStatus !== 'Đúng hoàn toàn');
      const q = searchTerm.trim().toLowerCase();
      const matchSearch =
        !q ||
        g.student_file.toLowerCase().includes(q) ||
        (g.creator || '').toLowerCase().includes(q) ||
        g.tables.some((t) => t.table_name.toLowerCase().includes(q));
      return matchStatus && matchSearch;
    });
  }, [groupedResults, statusFilter, searchTerm]);

  const filteredRecords = useMemo(() => {
    return records.filter((r) => {
      const matchStatus =
        statusFilter === 'ALL' ||
        (statusFilter === 'EXACT' && r.status.includes('Đúng hoàn toàn')) ||
        (statusFilter === 'WRONG' && !r.status.includes('Đúng hoàn toàn'));
      const q = searchTerm.trim().toLowerCase();
      const matchSearch =
        !q ||
        r.student_file.toLowerCase().includes(q) ||
        r.table_name.toLowerCase().includes(q) ||
        (r.creator || '').toLowerCase().includes(q);
      return matchStatus && matchSearch;
    });
  }, [records, statusFilter, searchTerm]);

  const renderStatusBadge = (status: string) => {
    if (status === 'Đúng hoàn toàn') {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300">
          <CheckCircle2 className="w-3.5 h-3.5" /> {status}
        </span>
      );
    }
    if (status.includes('Lệch cực nhỏ')) {
      return (
        <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
          <AlertTriangle className="w-3.5 h-3.5" /> {status}
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-medium bg-rose-100 text-rose-800 dark:bg-rose-900/40 dark:text-rose-300">
        <XCircle className="w-3.5 h-3.5" /> {status}
      </span>
    );
  };

  return (
    <div className="space-y-6">
      {/* Header Banner */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 bg-white dark:bg-slate-900 p-5 rounded-2xl border border-slate-200 dark:border-slate-800 shadow-sm">
        <h2 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-2">
          <Sparkles className="w-5 h-5 text-indigo-500" />
          Chấm Bài Tập Về Nhà Power BI / Power Query (Gemini AI)
        </h2>
        <div className="flex items-center gap-3">
          <div
            className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-xl text-xs font-medium border ${
              hasGeminiKey
                ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800'
                : 'bg-rose-50 text-rose-700 border-rose-200 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800'
            }`}
          >
            <KeyRound className="w-3.5 h-3.5" />
            {hasGeminiKey ? `Gemini API: Đã kết nối (${maskedKey || 'OK'})` : 'Chưa cấu hình GEMINI_API_KEY'}
          </div>
          <button
            onClick={() => setShowManageModal(true)}
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl text-sm font-medium bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 transition"
          >
            <Database className="w-4 h-4" /> Quản lý Đáp án
          </button>
        </div>
      </div>

      {/* Upload & Config Grid */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 1. Chọn Đáp án */}
        <div className="bg-white dark:bg-slate-900 p-5 rounded-2xl border border-slate-200 dark:border-slate-800 shadow-sm space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="font-semibold text-slate-900 dark:text-white">1. Chọn Đáp Án Chuẩn</h3>
            <div className="flex bg-slate-100 dark:bg-slate-800 p-1 rounded-lg text-xs">
              <button
                onClick={() => setAnswerMode('saved')}
                className={`px-3 py-1 rounded-md font-medium transition ${
                  answerMode === 'saved'
                    ? 'bg-white dark:bg-slate-700 text-indigo-600 dark:text-indigo-400 shadow-sm'
                    : 'text-slate-600 dark:text-slate-400'
                }`}
              >
                Đáp án đã lưu
              </button>
              <button
                onClick={() => setAnswerMode('upload')}
                className={`px-3 py-1 rounded-md font-medium transition ${
                  answerMode === 'upload'
                    ? 'bg-white dark:bg-slate-700 text-indigo-600 dark:text-indigo-400 shadow-sm'
                    : 'text-slate-600 dark:text-slate-400'
                }`}
              >
                Tải file mới
              </button>
            </div>
          </div>

          {answerMode === 'saved' ? (
            <div>
              <select
                value={selectedAnswerId}
                onChange={(e) => setSelectedAnswerId(e.target.value)}
                className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-900 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none"
              >
                <option value="">-- Không dùng đáp án (AI tự đánh giá logic) --</option>
                {answerFilesList.map((a) => (
                  <option key={a.id} value={a.id}>
                    [{a.course}] Buổi {a.session_number} — {a.file_name}{' '}
                    {a.table_count ? `(${a.table_count} bảng)` : ''} {!a.exists ? '(Thiếu dữ liệu)' : ''}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <div className="border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl p-4 text-center space-y-2">
              <FileSpreadsheet className="w-8 h-8 text-indigo-500 mx-auto" />
              <p className="text-sm text-slate-600 dark:text-slate-300">
                Chọn file đáp án (.pbix, .pbit, .xlsx, .zip) hoặc thư mục .Dataset / .SemanticModel
              </p>
              <div className="flex flex-wrap items-center justify-center gap-2">
                <label className="cursor-pointer py-1.5 px-3 rounded-lg text-xs font-medium bg-indigo-50 text-indigo-700 hover:bg-indigo-100 dark:bg-indigo-950 dark:text-indigo-300">
                  Chọn File đáp án
                  <input
                    type="file"
                    multiple
                    accept=".pbix,.pbit,.xlsx,.tmdl,.bim,.zip"
                    className="hidden"
                    onChange={(e) => {
                      const valid = Array.from(e.target.files || [])
                        .map((file) => ({ file, relPath: (file as any).webkitRelativePath || file.name }))
                        .filter((item) => isValidBtvnPath(item.relPath));
                      setUploadedAnswerFiles(valid);
                      e.target.value = '';
                    }}
                  />
                </label>
                <label className="cursor-pointer py-1.5 px-3 rounded-lg text-xs font-medium bg-amber-50 text-amber-700 hover:bg-amber-100 dark:bg-amber-950 dark:text-amber-300">
                  Chọn Thư mục đáp án
                  <input
                    type="file"
                    multiple
                    {...({ webkitdirectory: '', directory: '' } as any)}
                    className="hidden"
                    onChange={(e) => {
                      const valid = Array.from(e.target.files || [])
                        .map((file) => ({ file, relPath: (file as any).webkitRelativePath || file.name }))
                        .filter((item) => isValidBtvnPath(item.relPath));
                      setUploadedAnswerFiles(valid);
                      e.target.value = '';
                    }}
                  />
                </label>
              </div>
              {uploadedAnswerFiles.length > 0 && (
                <p className="text-xs text-emerald-600 dark:text-emerald-400 font-medium">
                  Đã chọn {uploadedAnswerFiles.length} file đáp án
                </p>
              )}
            </div>
          )}
        </div>

        {/* 2. Tải bài làm học viên */}
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setIsDraggingStudent(true);
          }}
          onDragLeave={() => setIsDraggingStudent(false)}
          onDrop={handleDropStudent}
          className={`bg-white dark:bg-slate-900 p-5 rounded-2xl border shadow-sm space-y-4 transition ${
            isDraggingStudent
              ? 'border-indigo-500 ring-2 ring-indigo-500/30 bg-indigo-50/40 dark:bg-indigo-950/20'
              : 'border-slate-200 dark:border-slate-800'
          }`}
        >
          <div className="flex items-center justify-between">
            <h3 className="font-semibold text-slate-900 dark:text-white">2. Tải Bài Làm Học Viên</h3>
            <span className="text-[11px] text-slate-400">Hỗ trợ kéo thả 1 loạt folder / .zip</span>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="flex flex-col items-center justify-center p-4 border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl cursor-pointer hover:border-indigo-400 transition text-center">
              <Upload className="w-6 h-6 text-indigo-500 mb-1.5" />
              <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                Thêm File (.pbix, .pbit, .xlsx, .zip)
              </span>
              <input
                type="file"
                multiple
                accept=".pbix,.pbit,.xlsx,.zip"
                className="hidden"
                onChange={(e) => {
                  handleStudentInputFiles(e.target.files);
                  e.target.value = '';
                }}
              />
            </label>

            <label className="flex flex-col items-center justify-center p-4 border-2 border-dashed border-slate-200 dark:border-slate-700 rounded-xl cursor-pointer hover:border-indigo-400 transition text-center">
              <FolderOpen className="w-6 h-6 text-amber-500 mb-1.5" />
              <span className="text-xs font-medium text-slate-700 dark:text-slate-200">
                Thêm Thư mục (cộng dồn nhiều lần)
              </span>
              <input
                type="file"
                multiple
                {...({ webkitdirectory: '', directory: '' } as any)}
                className="hidden"
                onChange={(e) => {
                  handleStudentInputFiles(e.target.files);
                  e.target.value = '';
                }}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex items-center gap-2">
              <span className="text-xs text-slate-500 dark:text-slate-400">
                {studentEntries.length > 0
                  ? `Đã chọn ${submissionGroups.length} bài (${studentEntries.length} file hợp lệ)`
                  : 'Kéo thả nhiều folder vào đây hoặc chọn từ máy'}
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
              onClick={handleStartGrade}
              disabled={isGrading || studentEntries.length === 0}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-sm font-semibold bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white shadow-sm transition"
            >
              {isGrading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />}
              {isGrading && gradingProgress
                ? `Đang chấm lô ${Math.min(gradingProgress.doneBatches + 1, gradingProgress.totalBatches)}/${gradingProgress.totalBatches} (${gradingProgress.doneSubmissions}/${gradingProgress.totalSubmissions} bài)...`
                : 'Bắt đầu chấm bài'}
            </button>
          </div>

          {gradingProgress && gradingProgress.totalBatches > 1 && (
            <div className="space-y-1">
              <div className="h-2 w-full rounded-full bg-slate-100 dark:bg-slate-800 overflow-hidden">
                <div
                  className="h-full bg-indigo-600 transition-all duration-300"
                  style={{
                    width: `${Math.round(
                      (gradingProgress.doneSubmissions / Math.max(1, gradingProgress.totalSubmissions)) * 100
                    )}%`,
                  }}
                />
              </div>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">
                Đã hoàn tất {gradingProgress.doneSubmissions}/{gradingProgress.totalSubmissions} bài — kết quả hiển thị ngay bên dưới theo từng lô.
              </p>
            </div>
          )}

          {gradeError && (
            <div className="p-3 rounded-xl bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800 text-xs text-rose-700 dark:text-rose-300">
              {gradeError}
            </div>
          )}
        </div>
      </div>

      {/* Results Section */}
      {records.length > 0 && (
        <div className="space-y-4">
          {/* Stats */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800">
              <div className="text-xs text-slate-500 dark:text-slate-400">Tổng số bài nộp</div>
              <div className="text-2xl font-bold text-slate-900 dark:text-white mt-1">{stats.totalFiles}</div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800">
              <div className="text-xs text-slate-500 dark:text-slate-400">Tổng số bảng (Queries)</div>
              <div className="text-2xl font-bold text-indigo-600 dark:text-indigo-400 mt-1">{stats.totalTables}</div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-emerald-200 dark:border-emerald-900/50">
              <div className="text-xs text-emerald-600 dark:text-emerald-400">Bài Đúng hoàn toàn</div>
              <div className="text-2xl font-bold text-emerald-600 dark:text-emerald-400 mt-1">{stats.exactFiles}</div>
            </div>
            <div className="bg-white dark:bg-slate-900 p-4 rounded-2xl border border-rose-200 dark:border-rose-900/50">
              <div className="text-xs text-rose-600 dark:text-rose-400">Bài Có lỗi sai</div>
              <div className="text-2xl font-bold text-rose-600 dark:text-rose-400 mt-1">{stats.wrongFiles}</div>
            </div>
          </div>

          {/* Filter & View Mode Bar */}
          <div className="flex flex-col sm:flex-row gap-3 items-center justify-between bg-white dark:bg-slate-900 p-4 rounded-2xl border border-slate-200 dark:border-slate-800">
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex bg-slate-100 dark:bg-slate-800 p-1 rounded-lg text-xs mr-2">
                <button
                  onClick={() => setViewMode('grouped')}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md font-medium transition ${
                    viewMode === 'grouped'
                      ? 'bg-white dark:bg-slate-700 text-indigo-600 dark:text-indigo-400 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  <Layers className="w-3.5 h-3.5" /> Gộp theo Bài nộp
                </button>
                <button
                  onClick={() => setViewMode('tables')}
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md font-medium transition ${
                    viewMode === 'tables'
                      ? 'bg-white dark:bg-slate-700 text-indigo-600 dark:text-indigo-400 shadow-sm'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  <List className="w-3.5 h-3.5" /> Chi tiết từng Bảng
                </button>
              </div>

              {[
                { id: 'ALL', label: 'Tất cả' },
                { id: 'EXACT', label: 'Đúng hoàn toàn' },
                { id: 'WRONG', label: 'Có lỗi sai' },
              ].map((tab) => (
                <button
                  key={tab.id}
                  onClick={() => setStatusFilter(tab.id)}
                  className={`px-3 py-1.5 rounded-lg text-xs font-medium transition ${
                    statusFilter === tab.id
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 dark:bg-slate-800 text-slate-600 dark:text-slate-300 hover:bg-slate-200 dark:hover:bg-slate-700'
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>
            <div className="relative w-full sm:w-64">
              <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="text"
                placeholder="Tìm file, bảng, tác giả..."
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                className="w-full pl-9 pr-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-xs text-slate-900 dark:text-white outline-none"
              />
            </div>
          </div>

          {/* Results Table */}
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 overflow-hidden shadow-sm">
            <div className="overflow-x-auto">
              {viewMode === 'grouped' ? (
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800/50 text-xs font-semibold text-slate-600 dark:text-slate-300">
                      <th className="p-3.5">File Bài nộp</th>
                      <th className="p-3.5">Tác giả</th>
                      <th className="p-3.5">Số bảng</th>
                      <th className="p-3.5">Trạng thái</th>
                      <th className="p-3.5">Nhận xét tổng hợp (Gửi học viên)</th>
                      <th className="p-3.5 text-right">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-sm">
                    {filteredGrouped.map((g) => (
                      <tr key={g.student_file} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                        <td className="p-3.5 align-top">
                          <div className="font-medium text-slate-900 dark:text-white break-all">{g.student_file}</div>
                          <div className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">{g.file_type}</div>
                        </td>
                        <td className="p-3.5 align-top text-xs text-slate-700 dark:text-slate-300">{g.creator}</td>
                        <td className="p-3.5 align-top text-xs font-mono text-indigo-600 dark:text-indigo-400">
                          {g.tables.length} bảng
                        </td>
                        <td className="p-3.5 align-top whitespace-nowrap">{renderStatusBadge(g.finalStatus)}</td>
                        <td className="p-3.5 align-top text-xs text-slate-700 dark:text-slate-300 whitespace-pre-line max-w-xl">
                          {g.finalFeedback}
                        </td>
                        <td className="p-3.5 align-top text-right whitespace-nowrap">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              onClick={() => handleCopyFeedback(g.student_file, g.finalFeedback)}
                              title="Copy nhận xét"
                              className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                            >
                              {copiedKey === g.student_file ? (
                                <Check className="w-4 h-4 text-emerald-500" />
                              ) : (
                                <Copy className="w-4 h-4" />
                              )}
                            </button>
                            <button
                              onClick={() =>
                                setEditTarget({ key: g.student_file, text: g.finalFeedback, isGrouped: true })
                              }
                              title="Sửa nhận xét"
                              className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                            >
                              <Edit3 className="w-4 h-4" />
                            </button>
                            <button
                              onClick={() => setDiffTables({ fileName: g.student_file, tables: g.tables })}
                              title="Xem Code tất cả bảng"
                              className="p-1.5 rounded-lg bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-600 dark:text-indigo-400"
                            >
                              <Code2 className="w-4 h-4" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <table className="w-full text-left border-collapse">
                  <thead>
                    <tr className="border-b border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800/50 text-xs font-semibold text-slate-600 dark:text-slate-300">
                      <th className="p-3.5">File / Học viên</th>
                      <th className="p-3.5">Bảng (Query)</th>
                      <th className="p-3.5">Trạng thái</th>
                      <th className="p-3.5">Nhận xét (Feedback)</th>
                      <th className="p-3.5 text-right">Thao tác</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 dark:divide-slate-800 text-sm">
                    {filteredRecords.map((r, idx) => (
                      <tr key={`${r.student_file}-${r.table_name}-${idx}`} className="hover:bg-slate-50 dark:hover:bg-slate-800/40">
                        <td className="p-3.5 align-top">
                          <div className="font-medium text-slate-900 dark:text-white break-all">{r.student_file}</div>
                          <div className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                            {r.file_type} • Tác giả: {r.creator || 'Unknown'}
                          </div>
                        </td>
                        <td className="p-3.5 align-top font-mono text-xs text-indigo-600 dark:text-indigo-400 space-y-1">
                          <div>{r.table_name}</div>
                          {r.data_check && (
                            <div
                              className={`inline-block font-sans text-[11px] px-2 py-0.5 rounded-md ${
                                r.data_check.is_exact_match
                                  ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/50 dark:text-emerald-300'
                                  : 'bg-rose-50 text-rose-700 dark:bg-rose-950/50 dark:text-rose-300'
                              }`}
                            >
                              Dữ liệu: {r.data_check.is_exact_match ? `Khớp 100% (${r.data_check.answer_rows}×${r.data_check.answer_cols})` : `${Math.round((r.data_check.match_ratio || 0) * 100)}%`}
                            </div>
                          )}
                          {r.schema_check && (
                            <div
                              className={`inline-block font-sans text-[11px] px-2 py-0.5 rounded-md ${
                                r.schema_check.is_match
                                  ? 'bg-sky-50 text-sky-700 dark:bg-sky-950/50 dark:text-sky-300'
                                  : 'bg-amber-50 text-amber-700 dark:bg-amber-950/50 dark:text-amber-300'
                              }`}
                            >
                              Schema/DAX: {r.schema_check.is_match ? 'Khớp' : `${r.schema_check.issues.length} lỗi`}
                            </div>
                          )}
                        </td>
                        <td className="p-3.5 align-top whitespace-nowrap">{renderStatusBadge(r.status)}</td>
                        <td className="p-3.5 align-top text-xs text-slate-700 dark:text-slate-300 whitespace-pre-line max-w-md">
                          {r.feedback}
                        </td>
                        <td className="p-3.5 align-top text-right whitespace-nowrap">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              onClick={() => handleCopyFeedback(r.id || String(idx), r.feedback)}
                              title="Copy nhận xét"
                              className="p-1.5 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300"
                            >
                              {copiedKey === (r.id || String(idx)) ? (
                                <Check className="w-4 h-4 text-emerald-500" />
                              ) : (
                                <Copy className="w-4 h-4" />
                              )}
                            </button>
                            <button
                              onClick={() => setDiffTables({ fileName: r.student_file, tables: [r] })}
                              title="Xem Code Diff"
                              className="p-1.5 rounded-lg bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-950/50 dark:hover:bg-indigo-900/50 text-indigo-600 dark:text-indigo-400"
                            >
                              <Code2 className="w-4 h-4" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Code Diff Modal */}
      {diffTables && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 w-full max-w-5xl max-h-[85vh] flex flex-col overflow-hidden">
            <div className="flex items-center justify-between p-4 border-b border-slate-200 dark:border-slate-800">
              <h3 className="font-semibold text-slate-900 dark:text-white">
                Đối chiếu M Code — {diffTables.fileName}
              </h3>
              <button onClick={() => setDiffTables(null)} className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800">
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="p-4 overflow-y-auto space-y-6">
              {diffTables.tables.map((t, i) => (
                <div key={i} className="space-y-2 border-b border-slate-200 dark:border-slate-800 pb-5 last:border-b-0">
                  <div className="flex items-center justify-between">
                    <span className="font-mono text-sm font-bold text-indigo-600 dark:text-indigo-400">
                      Bảng: {t.table_name}
                    </span>
                    {renderStatusBadge(t.status)}
                  </div>
                  {t.data_check && (
                    <div
                      className={`p-3 rounded-xl text-xs border ${
                        t.data_check.is_exact_match
                          ? 'bg-emerald-50/70 border-emerald-200 text-emerald-800 dark:bg-emerald-950/30 dark:border-emerald-900 dark:text-emerald-300'
                          : 'bg-rose-50/70 border-rose-200 text-rose-800 dark:bg-rose-950/30 dark:border-rose-900 dark:text-rose-300'
                      }`}
                    >
                      <div className="font-semibold">Đối chiếu dữ liệu bảng Excel: {t.data_check.summary}</div>
                      {!t.data_check.is_exact_match && (
                        <div className="mt-1 space-y-0.5 opacity-90">
                          <div>
                            Bài làm: {t.data_check.student_rows} dòng × {t.data_check.student_cols} cột | Đáp án:{' '}
                            {t.data_check.answer_rows} dòng × {t.data_check.answer_cols} cột (Khớp {t.data_check.matched_rows} dòng)
                          </div>
                          {t.data_check.diff_columns?.length > 0 && (
                            <div>Cột có giá trị lệch: {t.data_check.diff_columns.join(', ')}</div>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                  {t.schema_check && (
                    <div
                      className={`p-3 rounded-xl text-xs border ${
                        t.schema_check.is_match
                          ? 'bg-sky-50/70 border-sky-200 text-sky-800 dark:bg-sky-950/30 dark:border-sky-900 dark:text-sky-300'
                          : 'bg-amber-50/70 border-amber-200 text-amber-800 dark:bg-amber-950/30 dark:border-amber-900 dark:text-amber-300'
                      }`}
                    >
                      <div className="font-semibold">Đối chiếu Schema / DAX / Relationship: {t.schema_check.summary}</div>
                      {t.schema_check.diff_measures && t.schema_check.diff_measures.length > 0 && (
                        <div className="mt-2 space-y-2">
                          {t.schema_check.diff_measures.map((dm, j) => (
                            <div key={j} className="grid grid-cols-1 md:grid-cols-2 gap-2">
                              <pre className="p-2 rounded-lg bg-slate-950 text-slate-100 text-[11px] overflow-x-auto whitespace-pre-wrap">
                                {`[HV] ${dm.name} =\n${dm.student_dax}`}
                              </pre>
                              <pre className="p-2 rounded-lg bg-slate-950 text-emerald-300 text-[11px] overflow-x-auto whitespace-pre-wrap">
                                {`[Đáp án] ${dm.name} =\n${dm.answer_dax}`}
                              </pre>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                  {(t.student_code || t.expected_code) && (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                      <div>
                        <div className="text-xs font-semibold text-slate-500 mb-1.5">CODE HỌC VIÊN</div>
                        <pre className="p-3 rounded-xl bg-slate-950 text-slate-100 text-xs overflow-x-auto whitespace-pre-wrap">
                          {t.student_code || '(Trống)'}
                        </pre>
                      </div>
                      <div>
                        <div className="text-xs font-semibold text-emerald-600 mb-1.5">CODE ĐÁP ÁN CHUẨN</div>
                        <pre className="p-3 rounded-xl bg-slate-950 text-emerald-300 text-xs overflow-x-auto whitespace-pre-wrap">
                          {t.expected_code || '(Không có đáp án đối chiếu)'}
                        </pre>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Edit Feedback Modal */}
      {editTarget !== null && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 w-full max-w-lg p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h3 className="font-semibold text-slate-900 dark:text-white">Chỉnh sửa nhận xét</h3>
              <button onClick={() => setEditTarget(null)} className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800">
                <X className="w-5 h-5" />
              </button>
            </div>
            <textarea
              rows={7}
              value={editTarget.text}
              onChange={(e) => setEditTarget({ ...editTarget, text: e.target.value })}
              className="w-full p-3 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-900 dark:text-white outline-none"
            />
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setEditTarget(null)}
                className="px-4 py-2 rounded-xl text-sm bg-slate-100 dark:bg-slate-800 text-slate-700 dark:text-slate-300"
              >
                Hủy
              </button>
              <button
                onClick={() => {
                  setCustomFeedbacks((prev) => ({ ...prev, [editTarget.key]: editTarget.text }));
                  setEditTarget(null);
                }}
                className="px-4 py-2 rounded-xl text-sm font-medium bg-indigo-600 text-white"
              >
                Lưu thay đổi
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Manage Answers Modal */}
      {showManageModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
          <div className="bg-white dark:bg-slate-900 rounded-2xl border border-slate-200 dark:border-slate-800 w-full max-w-2xl max-h-[85vh] flex flex-col overflow-hidden">
            <div className="flex items-center justify-between p-4 border-b border-slate-200 dark:border-slate-800">
              <h3 className="font-semibold text-slate-900 dark:text-white">Quản lý File Đáp Án (Lưu M Code vào DB)</h3>
              <button onClick={() => setShowManageModal(false)} className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-slate-800">
                <X className="w-5 h-5" />
              </button>
            </div>
            <div className="p-4 overflow-y-auto space-y-5">
              <form
                onSubmit={handleUploadAnswer}
                className="grid grid-cols-1 sm:grid-cols-4 gap-3 bg-slate-50 dark:bg-slate-800/50 p-3.5 rounded-xl border border-slate-200 dark:border-slate-700"
              >
                <select
                  value={newCourse}
                  onChange={(e) => setNewCourse(e.target.value as any)}
                  className="px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs"
                >
                  <option value="Power Query">Power Query</option>
                  <option value="Power BI">Power BI</option>
                </select>
                <input
                  type="number"
                  min={1}
                  value={newSession}
                  onChange={(e) => setNewSession(Number(e.target.value))}
                  placeholder="Buổi"
                  className="px-3 py-2 rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-slate-900 text-xs"
                />
                <input
                  type="file"
                  multiple
                  accept=".pbix,.pbit,.xlsx,.tmdl,.bim,.zip"
                  onChange={(e) => setNewAnswerFiles(Array.from(e.target.files || []))}
                  className="text-xs self-center"
                />
                <button
                  type="submit"
                  disabled={newAnswerFiles.length === 0 || isUploadingAnswer}
                  className="inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-indigo-600 text-white text-xs font-medium disabled:opacity-50"
                >
                  <Plus className="w-3.5 h-3.5" /> {isUploadingAnswer ? 'Đang tải...' : 'Lưu Đáp Án'}
                </button>
              </form>

              <div className="divide-y divide-slate-100 dark:divide-slate-800">
                {answerFilesList.length === 0 ? (
                  <p className="text-xs text-slate-500 text-center py-6">Chưa có đáp án nào được lưu.</p>
                ) : (
                  answerFilesList.map((a) => (
                    <div key={a.id} className="flex items-center justify-between py-2.5 text-sm">
                      <div>
                        <span className="font-medium text-slate-900 dark:text-white">
                          [{a.course}] Buổi {a.session_number}
                        </span>
                        <span className="text-xs text-slate-500 ml-2">
                          {a.file_name}
                          {a.table_count ? ` • ${a.table_count} M Code` : ''}
                          {a.excel_table_count ? ` • ${a.excel_table_count} bảng dữ liệu Excel` : ''}
                          {a.schema_table_count ? ` • ${a.schema_table_count} bảng Schema/DAX` : ''}
                          {a.relationship_count ? ` • ${a.relationship_count} Rel` : ''}
                        </span>
                      </div>
                      <button
                        onClick={() => handleDeleteAnswer(a.id)}
                        className="p-1.5 rounded-lg text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  ))
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
