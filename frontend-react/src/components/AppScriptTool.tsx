import { useState, useEffect, useMemo, useRef } from 'react';
import { format, subDays, startOfMonth } from 'date-fns';
import {
  Plus,
  Search,
  RefreshCw,
  CheckCircle2,
  X,
  Save,
  ChevronLeft,
  ChevronRight,
  FileSpreadsheet,
  ExternalLink,
  Copy,
  Trash2,
  Calendar,
  Receipt,
  Check,
  Loader2,
  MessageSquare,
} from 'lucide-react';
import {
  fetchDealEntryInit,
  lookupDealPhone,
  fetchDealInvoiceInfo,
  saveSalesDeal,
  deleteSalesDeal,
  batchDeleteSalesDeals,
  fetchLoginEmployees,
  saveDealEntryLists,
  fetchDealEntryLogs,
  fetchDealSheetConfig,
  saveDealSheetConfig,
  pushAllDealsToGoogleSheet,
  clearClientApiCache,
  isAbortError,
  getStoredAuth,
  type SalesDealRecord,
  type DebtSummaryData,
  type DealEntryLists,
  type PhoneLookupResponse,
  type DealInvoiceInfoResponse,
  type DealAuditLogItem,
  type DealSheetSyncConfig,
} from '../services/api';
import { getTabDataScope, INVOICE_SCRIPT_URL } from '../config/permissions';
import { toSafeHttpUrl, copyToClipboard } from '../utils/format';
import { showAppToast } from '../utils/toast';
import { AccessibleModal } from './AccessibleModal';
import { ErrorBanner } from './ErrorBanner';

const fmtMoney = (n: number | undefined | null) => {
  const val = Number(n || 0);
  return val.toLocaleString('vi-VN');
};

const fmtDateVi = (iso: string | undefined | null) => {
  if (!iso) return '—';
  if (iso.length >= 10 && iso[4] === '-' && iso[7] === '-') {
    return `${iso.slice(8, 10)}/${iso.slice(5, 7)}/${iso.slice(0, 4)}`;
  }
  return iso;
};

const parseMoneyInput = (raw: string): number => {
  const digits = raw.replace(/\D/g, '');
  return digits ? parseInt(digits, 10) : 0;
};

const isUrl = (s: string | undefined | null) => {
  if (!s) return false;
  const trimmed = s.trim().toLowerCase();
  return trimmed.startsWith('http://') || trimmed.startsWith('https://') || trimmed.startsWith('zalo.me/');
};

const toSafeHref = (s: string | undefined | null): string | null => {
  if (!isUrl(s)) return null;
  const trimmed = s!.trim();
  const normalized = trimmed.toLowerCase().startsWith('zalo.me/') ? `https://${trimmed}` : trimmed;
  return toSafeHttpUrl(normalized);
};

const escapeCsvCell = (raw: unknown): string => {
  let str = String(raw ?? '');
  // Chống CSV Formula Injection khi mở bằng Excel / Google Sheets
  if (/^[=+\-@\t\r]/.test(str)) {
    str = `'${str}`;
  }
  return `"${str.replace(/"/g, '""')}"`;
};

const parseSources = (val: string | string[] | undefined | null): string[] => {
  if (!val) return [];
  if (Array.isArray(val)) return val.map((s) => String(s).trim()).filter(Boolean);
  return String(val)
    .split(/[,;|]/)
    .map((s) => s.trim())
    .filter(Boolean);
};

const resolveMatchingZaloCS = (raw: string | string[] | undefined | null, available: string[]): string => {
  if (!raw) return '';
  const text = Array.isArray(raw) ? raw.join(' ') : String(raw);
  const clean = text.trim().toLowerCase();
  if (!clean) return '';
  for (const z of available) {
    const zl = z.toLowerCase();
    if (clean === zl || clean.includes(zl) || zl.includes(clean)) {
      return z;
    }
  }
  if (clean.includes('hiền minh') || clean.includes('hien minh')) {
    return available.find((z) => z.toLowerCase().includes('hiền minh') || z.toLowerCase().includes('hien minh')) || 'Hiền Minh EzTech';
  }
  if (clean.includes('tuấn anh') || clean.includes('tuan anh')) {
    return available.find((z) => z.toLowerCase().includes('tuấn anh') || z.toLowerCase().includes('tuan anh')) || 'Tuấn Anh data';
  }
  if (clean.includes('consultant')) {
    return available.find((z) => z.toLowerCase().includes('consultant')) || 'EzTech Consultant';
  }
  if (clean.includes('phân tích') || clean.includes('phan tich')) {
    return available.find((z) => z.toLowerCase().includes('phân tích') || z.toLowerCase().includes('phan tich')) || 'EzTech Phân tích';
  }
  return '';
};

export function AppScriptTool() {
  const currentUser = getStoredAuth().user;
  const isPersonalScope = getTabDataScope(currentUser, 'gas_tool') === 'personal';
  const actorName = (currentUser?.full_name || currentUser?.username || 'admin').trim();

  const [subTab, setSubTab] = useState<'deals' | 'debts' | 'lists' | 'logs'>('deals');
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [logsError, setLogsError] = useState<string | null>(null);

  const [deals, setDeals] = useState<SalesDealRecord[]>([]);
  const [debts, setDebts] = useState<DebtSummaryData>({
    items: [],
    totalPhaiThu: 0,
    totalDaThuNo: 0,
    totalConNo: 0,
    count: 0,
  });
  const [lists, setLists] = useState<DealEntryLists>({
    zaloCS: [],
    nguon: [],
    chuongTrinh: [],
    lop: [],
  });
  const [statuses, setStatuses] = useState<string[]>([
    'Chờ bổ sung',
    'Hoàn thành',
    'Còn nợ',
    'Thu nợ',
    'Đã thu hết nợ',
    'Đặt cọc',
    'Bảo lưu',
    'Hoàn học phí',
  ]);
  const [logs, setLogs] = useState<DealAuditLogItem[]>([]);
  const [staffOptions, setStaffOptions] = useState<string[]>([]);

  useEffect(() => {
    fetchLoginEmployees()
      .then((emps) => {
        const names = Array.from(
          new Set(
            emps
              .filter((e) => e.department !== 'Admin')
              .map((e) => (e.full_name || '').trim())
              .filter(Boolean)
          )
        ).sort((a, b) => a.localeCompare(b, 'vi'));
        setStaffOptions(names);
      })
      .catch(() => {
        // fallback: danh sách rỗng vẫn cho phép giữ/chọn tên hiện tại
      });
  }, []);

  // Bộ lọc bảng Deals: Trạng thái, NV CS, Lớp học, Ngày & Tìm kiếm
  const [completionFilter, setCompletionFilter] = useState<'all' | 'incomplete' | 'completed'>('all');
  const [onlyStudentFilter, setOnlyStudentFilter] = useState<boolean>(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [filterSale, setFilterSale] = useState('');
  const [filterClass, setFilterClass] = useState('');
  const [filterDateField, setFilterDateField] = useState<'ngayThu' | 'ngayContact' | 'ngayThuAR'>('ngayThu');
  const [filterStartDate, setFilterStartDate] = useState('');
  const [filterEndDate, setFilterEndDate] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const pageSize = 25;
  const [copiedRowId, setCopiedRowId] = useState<string | null>(null);
  const [copiedCheckLenh, setCopiedCheckLenh] = useState(false);
  const [selectedRowIds, setSelectedRowIds] = useState<Set<string>>(new Set());
  const copyRowTimerRef = useRef<number | null>(null);
  const copyCheckTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyRowTimerRef.current) window.clearTimeout(copyRowTimerRef.current);
      if (copyCheckTimerRef.current) window.clearTimeout(copyCheckTimerRef.current);
    };
  }, []);

  // Modal Nhập / Sửa Deal
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isCollectDebtMode, setIsCollectDebtMode] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editingDealWinId, setEditingDealWinId] = useState<number | null | undefined>(null);
  const [formNgThu, setFormNgThu] = useState(() => format(new Date(), 'yyyy-MM-dd'));
  const [formNgContact, setFormNgContact] = useState('');
  const [formSdt, setFormSdt] = useState('');
  const [formHoTen, setFormHoTen] = useState('');
  const [formEmail, setFormEmail] = useState('');
  const [formNamSinh, setFormNamSinh] = useState('');
  const [formDiaChi, setFormDiaChi] = useState('');
  const [formLinhVuc, setFormLinhVuc] = useState('');
  const [formKyVong, setFormKyVong] = useState('');
  const [formZalo, setFormZalo] = useState('');
  const [formNhomCS, setFormNhomCS] = useState('');
  const [formChuongTrinh, setFormChuongTrinh] = useState('');
  const [formLop, setFormLop] = useState<string[]>([]);
  const [newClassInput, setNewClassInput] = useState('');
  const [formChucVu, setFormChucVu] = useState('');
  const [formNvCS, setFormNvCS] = useState('');
  const [formZaloCS, setFormZaloCS] = useState('');
  const [formNguon, setFormNguon] = useState<string[]>([]);
  const [newNguonInput, setNewNguonInput] = useState('');
  const [isNguonDropdownOpen, setIsNguonDropdownOpen] = useState(false);
  const nguonRef = useRef<HTMLDivElement>(null);
  const [formDaThu, setFormDaThu] = useState<number>(0);
  const [formPhaiThu, setFormPhaiThu] = useState<number>(0);
  const [formTongTien, setFormTongTien] = useState<number>(0);
  const [formNgThuAR, setFormNgThuAR] = useState('');
  const [formTrangThai, setFormTrangThai] = useState('Hoàn thành');
  const [formNote, setFormNote] = useState('');

  // Kết quả tra cứu SĐT thông minh
  const [phoneLookup, setPhoneLookup] = useState<PhoneLookupResponse | null>(null);
  const [lookingUpPhone, setLookingUpPhone] = useState(false);

  // Quản lý danh mục
  const [draftLists, setDraftLists] = useState<DealEntryLists>({
    zaloCS: [],
    nguon: [],
    chuongTrinh: [],
    lop: [],
  });
  const [newItemText, setNewItemText] = useState<Record<string, string>>({});

  // Đồng bộ Google Sheet Live (Apps Script Webhook)
  const [showSheetModal, setShowSheetModal] = useState(false);
  const [sheetCfg, setSheetCfg] = useState<DealSheetSyncConfig>({
    webhook_url: '',
    sheet_url: '',
    only_students: true,
    auto_sync: true,
    configured: false,
  });
  const [savingSheetCfg, setSavingSheetCfg] = useState(false);
  const [pushingSheet, setPushingSheet] = useState(false);
  const [sheetFeedback, setSheetFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  // Modal Xuất Hoá Đơn (Copy từng ô theo form GAS + lấy TT xuất HĐ từ Deal Win & Tin nhắn)
  const [invoiceDeal, setInvoiceDeal] = useState<SalesDealRecord | null>(null);
  const [invoiceInfo, setInvoiceInfo] = useState<DealInvoiceInfoResponse | null>(null);
  const [invoiceLoading, setInvoiceLoading] = useState(false);
  const [invoiceError, setInvoiceError] = useState<string | null>(null);
  const [invoiceNoteDraft, setInvoiceNoteDraft] = useState('');
  const [copiedInvKey, setCopiedInvKey] = useState<string | null>(null);
  const invoiceCopyTimerRef = useRef<number | null>(null);

  const handleSaveSheetCfg = async () => {
    setSavingSheetCfg(true);
    setSheetFeedback(null);
    try {
      const res = await saveDealSheetConfig({
        webhook_url: sheetCfg.webhook_url.trim(),
        sheet_url: sheetCfg.sheet_url.trim(),
        only_students: sheetCfg.only_students,
        auto_sync: sheetCfg.auto_sync,
      });
      setSheetCfg((prev) => ({ ...prev, ...res }));
      setSheetFeedback({ ok: true, text: 'Đã lưu cấu hình Google Sheet Live.' });
    } catch (err: any) {
      setSheetFeedback({ ok: false, text: err?.response?.data?.detail || 'Không lưu được cấu hình.' });
    } finally {
      setSavingSheetCfg(false);
    }
  };

  const handlePushAllToSheet = async () => {
    setPushingSheet(true);
    setSheetFeedback(null);
    try {
      await saveDealSheetConfig({
        webhook_url: sheetCfg.webhook_url.trim(),
        sheet_url: sheetCfg.sheet_url.trim(),
        only_students: sheetCfg.only_students,
        auto_sync: sheetCfg.auto_sync,
      });
      const res = await pushAllDealsToGoogleSheet();
      setSheetFeedback({ ok: true, text: res.message || `Đã đồng bộ ${res.synced_count} dòng.` });
      showAppToast(`Đã đẩy ${res.synced_count} dòng lên Google Sheet`, 'success');
    } catch (err: any) {
      setSheetFeedback({ ok: false, text: err?.response?.data?.detail || 'Đồng bộ thất bại.' });
    } finally {
      setPushingSheet(false);
    }
  };

  const loadAll = async (force: boolean = false) => {
    setLoading(true);
    setLoadError(null);
    try {
      if (force) {
        clearClientApiCache('/deal-entry/init');
      }
      const res = await fetchDealEntryInit(force, { skipCache: force });
      if (res.ok) {
        setDeals(res.deals || []);
        setDebts(res.debts || { items: [], totalPhaiThu: 0, totalDaThuNo: 0, totalConNo: 0, count: 0 });
        setLists(res.lists);
        setDraftLists(res.lists);
        if (res.statuses?.length) setStatuses(res.statuses);
      }
    } catch (err) {
      console.error('Lỗi tải dữ liệu Deal Entry:', err);
      setLoadError('Không thể tải dữ liệu Deal & Công nợ. Vui lòng thử lại.');
    } finally {
      setLoading(false);
    }
  };

  const loadLogs = async (force: boolean = false) => {
    setLogsError(null);
    try {
      if (force) {
        clearClientApiCache('/deal-entry/logs');
      }
      const res = await fetchDealEntryLogs(50, { skipCache: force });
      if (res.ok) setLogs(res.logs || []);
    } catch (err) {
      console.error('Lỗi tải nhật ký:', err);
      setLogsError('Không thể tải nhật ký thao tác hệ thống.');
    }
  };

  useEffect(() => {
    loadAll(false);
    if (!isPersonalScope) {
      fetchDealSheetConfig()
        .then((cfg) => {
          if (cfg) setSheetCfg((prev) => ({ ...prev, ...cfg }));
        })
        .catch(() => {});
    }
  }, [isPersonalScope]);

  useEffect(() => {
    if (subTab === 'logs') {
      loadLogs(false);
    }
  }, [subTab]);

  // Reset về trang 1 khi thay đổi bộ lọc
  useEffect(() => {
    setCurrentPage(1);
  }, [completionFilter, onlyStudentFilter, searchQuery, filterSale, filterClass, filterDateField, filterStartDate, filterEndDate]);

  // Đóng dropdown chọn nguồn khi click ra ngoài
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (nguonRef.current && !nguonRef.current.contains(e.target as Node)) {
        setIsNguonDropdownOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Tự động tra cứu SĐT khi người dùng nhập đủ 10 chữ số ở chế độ tạo mới (không chạy khi mở từ nút Thu nợ)
  useEffect(() => {
    if (!isModalOpen || editingId || isCollectDebtMode) return;
    const clean = formSdt.replace(/\D/g, '');
    if (clean.length < 10) {
      setPhoneLookup(null);
      return;
    }

    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLookingUpPhone(true);
      try {
        const res = await lookupDealPhone(clean, undefined, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setPhoneLookup(res);
        if (res.found) {
          if (res.hoTen) setFormHoTen((prev) => prev || res.hoTen!);
          if (res.ngayContact) setFormNgContact((prev) => prev || res.ngayContact!);
          if (res.zalo) setFormZalo((prev) => prev || res.zalo!);
          if (res.nhomCS) setFormNhomCS((prev) => prev || res.nhomCS!);
          if (res.chucVu) setFormChucVu((prev) => prev || res.chucVu!);
          if (res.nvCS) setFormNvCS((prev) => prev || res.nvCS!);
          if (res.zaloCS) {
            setFormZaloCS((prev) => prev || res.zaloCS!);
          } else if (res.nguon) {
            const matched = resolveMatchingZaloCS(res.nguon, lists.zaloCS);
            if (matched) setFormZaloCS((prev) => prev || matched);
          }
          if (res.nguon) {
            const parsedSrc = parseSources(res.nguon);
            if (parsedSrc.length > 0) {
              setFormNguon((prev) => (prev.length === 0 ? parsedSrc : prev));
            }
          }
          if (res.lop && res.lop.length > 0) {
            setFormLop((prev) => (prev.length === 0 ? res.lop! : prev));
          }
        }
      } catch (e) {
        if (isAbortError(e) || controller.signal.aborted) return;
        console.error('Lookup phone error:', e);
      } finally {
        if (!controller.signal.aborted) {
          setLookingUpPhone(false);
        }
      }
    }, 350);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [formSdt, isModalOpen, editingId, isCollectDebtMode, lists.zaloCS]);

  const openCreateModal = () => {
    setIsCollectDebtMode(false);
    setEditingId(null);
    setEditingDealWinId(null);
    setFormNgThu(format(new Date(), 'yyyy-MM-dd'));
    setFormNgContact('');
    setFormSdt('');
    setFormHoTen('');
    setFormEmail('');
    setFormNamSinh('');
    setFormDiaChi('');
    setFormLinhVuc('');
    setFormKyVong('');
    setFormZalo('');
    setFormNhomCS('');
    setFormChuongTrinh(lists.chuongTrinh[0] || '');
    setFormLop([]);
    setNewClassInput('');
    setFormChucVu('');
    setFormNvCS(actorName);
    setFormZaloCS('');
    setFormNguon([]);
    setNewNguonInput('');
    setIsNguonDropdownOpen(false);
    setFormDaThu(0);
    setFormPhaiThu(0);
    setFormTongTien(0);
    setFormNgThuAR('');
    setFormTrangThai('Hoàn thành');
    setFormNote('');
    setPhoneLookup(null);
    setIsModalOpen(true);
  };

  const openEditModal = (d: SalesDealRecord) => {
    setIsCollectDebtMode(false);
    setEditingId(d.id);
    setEditingDealWinId(d.dealWinId);
    setFormNgThu(d.ngayThu || format(new Date(), 'yyyy-MM-dd'));
    setFormNgContact(d.ngayContact || '');
    setFormSdt(d.sdt || '');
    setFormHoTen(d.hoTen || '');
    setFormEmail(d.email || '');
    setFormNamSinh(d.namSinh || '');
    setFormDiaChi(d.diaChi || '');
    setFormLinhVuc(d.linhVuc || '');
    setFormKyVong(d.kyVong || '');
    setFormZalo(d.zalo || '');
    setFormNhomCS(d.nhomCS || '');
    setFormChuongTrinh(d.chuongTrinh || lists.chuongTrinh[0] || '');
    setFormLop(d.lop || []);
    setNewClassInput('');
    setFormChucVu(d.chucVu || '');
    setFormNvCS(d.nvCS || '');
    setFormZaloCS(d.zaloCS || resolveMatchingZaloCS(d.nguon, lists.zaloCS) || '');
    setFormNguon(parseSources(d.nguon));
    setNewNguonInput('');
    setIsNguonDropdownOpen(false);
    setFormDaThu(d.daThu || 0);
    setFormPhaiThu(d.phaiThu || 0);
    setFormTongTien(d.tongTien || 0);
    setFormNgThuAR(d.ngayThuAR || '');
    setFormTrangThai(d.trangThai || 'Chờ bổ sung');
    setFormNote(d.note || '');
    setPhoneLookup(null);
    setIsModalOpen(true);
  };

  const openCollectDebtModal = (item: {
    sdt: string;
    hoTen: string;
    conNo: number;
    ngayThuGoc: string;
    chuongTrinh?: string;
    lop?: string[];
    nvCS?: string;
  }) => {
    const existingDeal = deals.find((d) => d.sdt === item.sdt);
    setIsCollectDebtMode(true);
    setEditingId(null);
    setEditingDealWinId(null);
    setFormNgThu(format(new Date(), 'yyyy-MM-dd'));
    setFormNgContact(existingDeal?.ngayContact || '');
    setFormSdt(item.sdt);
    setFormHoTen(item.hoTen);
    setFormEmail(existingDeal?.email || '');
    setFormNamSinh(existingDeal?.namSinh || '');
    setFormDiaChi(existingDeal?.diaChi || '');
    setFormLinhVuc(existingDeal?.linhVuc || '');
    setFormKyVong(existingDeal?.kyVong || '');
    setFormZalo(existingDeal?.zalo || '');
    setFormNhomCS(existingDeal?.nhomCS || '');
    setFormChuongTrinh(item.chuongTrinh || '');
    setFormLop(item.lop || []);
    setNewClassInput('');
    setFormChucVu(existingDeal?.chucVu || '');
    setFormNvCS(item.nvCS || actorName);
    setFormZaloCS(existingDeal?.zaloCS || resolveMatchingZaloCS(existingDeal?.nguon, lists.zaloCS) || '');
    setFormNguon(parseSources(existingDeal?.nguon));
    setNewNguonInput('');
    setIsNguonDropdownOpen(false);
    setFormDaThu(item.conNo);
    setFormPhaiThu(0);
    setFormTongTien(0);
    setFormNgThuAR(format(new Date(), 'yyyy-MM-dd'));
    setFormTrangThai('Thu nợ');
    setFormNote(`Thu nợ deal ngày ${fmtDateVi(item.ngayThuGoc)}`);
    setPhoneLookup(null);
    setIsModalOpen(true);
  };

  const handleDaThuChange = (val: number) => {
    setFormDaThu(val);
    if (formTrangThai !== 'Thu nợ') {
      setFormTongTien(val + formPhaiThu);
      if (val > 0 && formPhaiThu === 0 && formTrangThai === 'Chờ bổ sung') {
        setFormTrangThai('Hoàn thành');
      }
    }
  };

  const handlePhaiThuChange = (val: number) => {
    setFormPhaiThu(val);
    if (formTrangThai === 'Thu nợ') return;
    setFormTongTien(formDaThu + val);
    if (val > 0 && (formTrangThai === 'Hoàn thành' || formTrangThai === 'Chờ bổ sung')) {
      setFormTrangThai('Còn nợ');
    } else if (val === 0 && formTrangThai === 'Còn nợ') {
      setFormTrangThai('Hoàn thành');
    }
  };

  const handleTrangThaiChange = (nextStatus: string) => {
    setFormTrangThai(nextStatus);
    if (nextStatus === 'Thu nợ') {
      setFormPhaiThu(0);
      setFormTongTien(0);
      setFormNgThuAR((prev) => prev || format(new Date(), 'yyyy-MM-dd'));
    } else if (formTrangThai === 'Thu nợ') {
      setFormTongTien(formDaThu + formPhaiThu);
    }
  };

  const toggleClassInForm = (cls: string) => {
    setFormLop((prev) =>
      prev.includes(cls) ? prev.filter((x) => x !== cls) : [...prev, cls]
    );
  };

  const addCustomClassToForm = () => {
    const c = newClassInput.trim();
    if (!c) return;
    if (!formLop.includes(c)) {
      setFormLop((prev) => [...prev, c]);
    }
    setNewClassInput('');
  };

  const toggleNguonInForm = (source: string) => {
    const s = source.trim();
    if (!s) return;
    const next = formNguon.includes(s) ? formNguon.filter((x) => x !== s) : [...formNguon, s];
    setFormNguon(next);
    if (!formZaloCS && next.length > 0) {
      const matched = resolveMatchingZaloCS(next, lists.zaloCS);
      if (matched) setFormZaloCS(matched);
    }
  };

  const addCustomNguonToForm = () => {
    const s = newNguonInput.trim();
    if (!s) return;
    if (!formNguon.includes(s)) {
      const next = [...formNguon, s];
      setFormNguon(next);
      if (!formZaloCS) {
        const matched = resolveMatchingZaloCS(next, lists.zaloCS);
        if (matched) setFormZaloCS(matched);
      }
    }
    if (!lists.nguon.includes(s)) {
      const updated = [...lists.nguon, s];
      setLists((prev) => ({ ...prev, nguon: updated }));
      setDraftLists((prev) => ({ ...prev, nguon: updated }));
    }
    setNewNguonInput('');
  };

  const applyDealMutationResponse = (res: any) => {
    if (res?.incremental) {
      const affectedPhoneSet = new Set<string>(res.updatedPhones || []);
      const deletedIdSet = new Set<string>(res.deletedIds || []);
      if (res.dealId && (!res.updatedDeals || !res.updatedDeals.some((u: SalesDealRecord) => u.id === res.dealId))) {
        deletedIdSet.add(res.dealId);
      }
      setDeals((prev) => {
        const kept = prev.filter(
          (item) => !deletedIdSet.has(item.id) && !(item.sdt && affectedPhoneSet.has(item.sdt))
        );
        const merged = [...(res.updatedDeals || []), ...kept];
        merged.sort((a, b) => (b.ngayThu || '').localeCompare(a.ngayThu || ''));
        return merged;
      });
    } else if (Array.isArray(res?.deals)) {
      setDeals(res.deals);
    }
    if (res?.debts) {
      setDebts(res.debts);
    }
    if (res?.lists) {
      setLists(res.lists);
      setDraftLists(res.lists);
    }
  };

  const handleSubmitDeal = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!formSdt.trim() || !formHoTen.trim()) {
      showAppToast('Vui lòng nhập đầy đủ Số điện thoại và Họ tên học viên!', 'warning');
      return;
    }
    setSaving(true);
    try {
      const res = await saveSalesDeal({
        id: editingId || undefined,
        ngayThu: formNgThu,
        ngayContact: formNgContact,
        sdt: formSdt,
        hoTen: formHoTen,
        email: formEmail,
        namSinh: formNamSinh,
        diaChi: formDiaChi,
        linhVuc: formLinhVuc,
        kyVong: formKyVong,
        zalo: formZalo,
        nhomCS: formNhomCS,
        chuongTrinh: formChuongTrinh,
        lop: formLop,
        chucVu: formChucVu,
        nvCS: formNvCS,
        zaloCS: formZaloCS,
        nguon: formNguon.join(', '),
        daThu: formDaThu,
        phaiThu: formPhaiThu,
        tongTien: formTongTien,
        ngayThuAR: formNgThuAR,
        trangThai: formTrangThai,
        note: formNote,
        actor: actorName,
      });
      if (res.ok) {
        applyDealMutationResponse(res);
        setIsModalOpen(false);
        showAppToast('Đã lưu học phí và thông tin học viên lên Database thành công!', 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Có lỗi xảy ra khi lưu deal', 'error');
    } finally {
      setSaving(false);
    }
  };

  const handleOpenPancake = async (d: SalesDealRecord) => {
    // 1. Nếu deal đã có link Zalo/Pancake hợp lệ
    const directHref = toSafeHref(d.zalo);
    if (directHref) {
      window.open(directHref, '_blank', 'noopener,noreferrer');
      return;
    }

    // 2. Thử tra cứu nhanh link Pancake từ SĐT
    const cleanPhone = (d.sdt || '').replace(/\D/g, '');
    if (cleanPhone && cleanPhone.length >= 9) {
      try {
        const lookup = await lookupDealPhone(cleanPhone);
        const lookupHref = toSafeHref(lookup?.zalo);
        if (lookupHref) {
          window.open(lookupHref, '_blank', 'noopener,noreferrer');
          setDeals((prev) =>
            prev.map((item) => (item.id === d.id ? { ...item, zalo: lookup.zalo! } : item))
          );
          return;
        }
      } catch (err) {
        console.warn('Lỗi tra cứu Pancake link:', err);
      }
    }

    // 3. Fallback: sao chép SĐT vào clipboard và mở trang chủ Pancake
    if (d.sdt) {
      const copied = await copyToClipboard(d.sdt);
      if (copied) {
        showAppToast(`Đã copy SĐT ${d.sdt} để tìm trên Pancake.`, 'info');
      }
    }
    window.open('https://pancake.vn', '_blank', 'noopener,noreferrer');
  };

  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [batchDeleting, setBatchDeleting] = useState(false);

  const handleDeleteDeal = async (deal: SalesDealRecord) => {
    const confirmed = window.confirm(
      `Xoá học viên "${deal.hoTen}" (SĐT: ${deal.sdt || '—'}) khỏi bảng Nhập Deal & DB?\n\nDòng đã xoá sẽ KHÔNG bị tự động đồng bộ lại từ Deal Win.`
    );
    if (!confirmed) return;
    setDeletingId(deal.id);
    try {
      const res = await deleteSalesDeal(deal.id, actorName);
      if (res.ok) {
        applyDealMutationResponse(res);
        setSelectedRowIds((prev) => {
          const next = new Set(prev);
          next.delete(deal.id);
          return next;
        });
        if (editingId === deal.id) {
          setIsModalOpen(false);
        }
        showAppToast(`Đã xoá "${deal.hoTen}" và cập nhật DB.`, 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể xoá học viên này.', 'error');
    } finally {
      setDeletingId(null);
    }
  };

  const handleBatchDeleteSelected = async () => {
    const ids = Array.from(selectedRowIds);
    if (ids.length === 0 || batchDeleting) return;
    const confirmed = window.confirm(
      `Xoá ${ids.length} dòng học viên đã chọn khỏi bảng Nhập Deal & DB?\n\nCác dòng đã xoá sẽ KHÔNG bị tự động đồng bộ lại từ Deal Win.`
    );
    if (!confirmed) return;
    setBatchDeleting(true);
    try {
      const res = await batchDeleteSalesDeals(ids, actorName);
      if (res.ok) {
        applyDealMutationResponse(res);
        setSelectedRowIds(new Set());
        showAppToast(`Đã xoá ${res.deleted_count || ids.length} dòng và cập nhật DB.`, 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể xoá các dòng đã chọn.', 'error');
    } finally {
      setBatchDeleting(false);
    }
  };

  const handleSaveLists = async () => {
    setSaving(true);
    try {
      const res = await saveDealEntryLists(draftLists, actorName);
      if (res.ok) {
        setLists(res.lists);
        setDraftLists(res.lists);
        showAppToast('Đã lưu Danh mục thành công!', 'success');
      }
    } catch (err: any) {
      showAppToast(err?.response?.data?.detail || 'Không thể lưu danh mục', 'error');
    } finally {
      setSaving(false);
    }
  };

  // Chuẩn hóa ngày về YYYY-MM-DD để lọc theo khoảng ngày
  const toIsoDateKey = (raw?: string | null): string => {
    if (!raw) return '';
    const s = String(raw).trim();
    if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, 10);
    const m = s.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})/);
    if (m) return `${m[3]}-${m[2].padStart(2, '0')}-${m[1].padStart(2, '0')}`;
    return '';
  };

  // Cơ sở lọc chung (trước khi lọc completionFilter) để đếm chính xác trạng thái điền thông tin
  const baseFilteredForCompletion = useMemo(() => {
    return deals.filter((d) => {
      if (onlyStudentFilter && d.isStudent === false) return false;
      if (filterStartDate || filterEndDate) {
        const rawDate =
          filterDateField === 'ngayContact'
            ? d.ngayContact
            : filterDateField === 'ngayThuAR'
            ? d.ngayThuAR
            : d.ngayThu;
        const iso = toIsoDateKey(rawDate);
        if (!iso) return false;
        if (filterStartDate && iso < filterStartDate) return false;
        if (filterEndDate && iso > filterEndDate) return false;
      }
      if (filterSale) {
        if (filterSale === 'Chưa phân công') {
          const raw = (d.nvCS || '').trim().toLowerCase();
          if (raw && raw !== 'chưa phân công') return false;
        } else {
          const raw = (d.nvCS || '').toLowerCase();
          const target = filterSale.toLowerCase();
          const parts = raw.split(/[,;/]/).map((p) => p.trim()).filter(Boolean);
          if (!parts.includes(target)) return false;
        }
      }
      if (filterClass) {
        const dLop = d.lop || [];
        if (filterClass === '__NONE__') {
          if (dLop.length > 0) return false;
        } else if (!dLop.includes(filterClass)) {
          return false;
        }
      }
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase().trim();
        const matchName = (d.hoTen || '').toLowerCase().includes(q);
        const matchPhone = (d.sdt || '').toLowerCase().includes(q);
        const matchEmail = (d.email || '').toLowerCase().includes(q);
        const matchNote = (d.note || '').toLowerCase().includes(q);
        const matchJob = (d.chucVu || '').toLowerCase().includes(q);
        const matchClass = (d.lop || []).some((c) => c.toLowerCase().includes(q));
        const matchProgram = (d.chuongTrinh || '').toLowerCase().includes(q);
        if (!matchName && !matchPhone && !matchEmail && !matchNote && !matchJob && !matchClass && !matchProgram) return false;
      }
      return true;
    });
  }, [deals, onlyStudentFilter, filterSale, filterClass, searchQuery, filterDateField, filterStartDate, filterEndDate]);

  // Đếm số lượng chờ bổ sung thông tin đồng bộ với toàn bộ bộ lọc đang áp dụng
  const countsByCompletion = useMemo(() => {
    let incomplete = 0;
    let completed = 0;
    for (const d of baseFilteredForCompletion) {
      const missingInfo = (d.daThu === 0 && d.phaiThu === 0) || (d.lop || []).length === 0 || !(d.nhomCS || '').trim();
      if (missingInfo) incomplete++;
      else completed++;
    }
    return { total: baseFilteredForCompletion.length, incomplete, completed };
  }, [baseFilteredForCompletion]);

  // Lọc danh sách Deals
  const filteredDeals = useMemo(() => {
    if (completionFilter === 'all') return baseFilteredForCompletion;
    return baseFilteredForCompletion.filter((d) => {
      const missingInfo = (d.daThu === 0 && d.phaiThu === 0) || (d.lop || []).length === 0 || !(d.nhomCS || '').trim();
      return completionFilter === 'incomplete' ? missingInfo : !missingInfo;
    });
  }, [baseFilteredForCompletion, completionFilter]);

  // Đồng bộ selectedRowIds theo danh sách đang lọc để không copy nhầm dòng bị ẩn
  useEffect(() => {
    setSelectedRowIds((prev) => {
      if (prev.size === 0) return prev;
      const visibleIds = new Set(filteredDeals.map((d) => d.id));
      const next = new Set<string>();
      prev.forEach((id) => {
        if (visibleIds.has(id)) next.add(id);
      });
      return next.size === prev.size ? prev : next;
    });
  }, [filteredDeals]);

  const totalPages = Math.max(1, Math.ceil(filteredDeals.length / pageSize));
  const pagedDeals = useMemo(() => {
    const start = (currentPage - 1) * pageSize;
    return filteredDeals.slice(start, start + pageSize);
  }, [filteredDeals, currentPage, pageSize]);

  // Tính toán chỉ số KPI theo bộ lọc hiện tại
  const kpiStats = useMemo(() => {
    let totalDaThu = 0;
    let totalThuNo = 0;
    let totalConNo = 0;
    let debtDealCount = 0;
    let totalDoanhThu = 0;
    const uniquePhones = new Set<string>();

    for (const d of filteredDeals) {
      totalDaThu += d.daThu || 0;
      totalThuNo += d.thuNo || 0;
      totalConNo += d.conNo || 0;
      if ((d.conNo || 0) > 0) debtDealCount += 1;
      if (d.trangThai !== 'Thu nợ') {
        totalDoanhThu += (d.daThu - (d.thuNo || 0)) + (d.phaiThu || 0);
      }
      if (d.sdt) uniquePhones.add(d.sdt);
    }

    return {
      totalDoanhThu,
      totalDaThu,
      totalThuNo,
      totalConNo,
      debtDealCount,
      dealCount: filteredDeals.length,
      studentCount: uniquePhones.size,
    };
  }, [filteredDeals]);

  // Tách riêng từng Nhân viên chăm sóc (không để chuỗi ghép "Anh Trinh, Hồng Minh")
  const distinctSales = useMemo(() => {
    const s = new Set<string>();
    let hasUnassigned = false;
    deals.forEach((d) => {
      const raw = (d.nvCS || '').trim();
      if (!raw || raw.toLowerCase() === 'chưa phân công') {
        hasUnassigned = true;
        return;
      }
      // Tách chuỗi theo dấu phẩy, chấm phẩy hoặc gạch chéo
      const parts = raw.split(/[,;/]/);
      parts.forEach((p) => {
        const clean = p.trim();
        if (clean && clean.toLowerCase() !== 'chưa phân công') {
          s.add(clean);
        } else if (clean.toLowerCase() === 'chưa phân công') {
          hasUnassigned = true;
        }
      });
    });
    const sorted = Array.from(s).sort((a, b) => a.localeCompare(b, 'vi'));
    if (hasUnassigned) {
      sorted.push('Chưa phân công');
    }
    return sorted;
  }, [deals]);

  // Danh sách các Lớp học duy nhất tổng hợp từ danh mục và dữ liệu deals
  const distinctClasses = useMemo(() => {
    const s = new Set<string>();
    (lists.lop || []).forEach((c) => {
      const clean = c.trim();
      if (clean) s.add(clean);
    });
    deals.forEach((d) => {
      (d.lop || []).forEach((c) => {
        const clean = c.trim();
        if (clean) s.add(clean);
      });
    });
    return Array.from(s).sort((a, b) => a.localeCompare(b, 'vi'));
  }, [lists.lop, deals]);

  // Số lượng học viên chưa xếp lớp
  const dealsWithoutClassCount = useMemo(() => {
    const base = onlyStudentFilter ? deals.filter((d) => d.isStudent !== false) : deals;
    return base.filter((d) => (d.lop || []).length === 0).length;
  }, [deals, onlyStudentFilter]);

  // Lọc danh sách Công nợ theo Lớp
  const filteredDebts = useMemo(() => {
    let items = debts.items || [];
    if (filterClass) {
      if (filterClass === '__NONE__') {
        items = items.filter((d) => (d.lop || []).length === 0);
      } else {
        items = items.filter((d) => (d.lop || []).includes(filterClass));
      }
    }
    const totalPhaiThu = items.reduce((sum, d) => sum + (d.phaiThuBanDau || 0), 0);
    const totalDaThuNo = items.reduce((sum, d) => sum + (d.daThuNo || 0), 0);
    const totalConNo = items.reduce((sum, d) => sum + (d.conNo || 0), 0);
    return {
      items,
      count: items.length,
      totalPhaiThu,
      totalDaThuNo,
      totalConNo,
    };
  }, [debts, filterClass]);

  // Định dạng 1 dòng chuẩn Tab-Separated Values (TSV) để dán (Ctrl+V) thẳng vào Google Sheet
  const sanitizeSheetCell = (val: unknown): string =>
    String(val ?? '')
      .replace(/[\t\r\n]+/g, ' ')
      .trim();

  const formatDealRowForSheet = (d: SalesDealRecord): string => {
    const ngThu = d.ngayThu ? fmtDateVi(d.ngayThu) : '';
    const ngContact = d.ngayContact ? fmtDateVi(d.ngayContact) : '';
    const ngThuAR = d.ngayThuAR ? fmtDateVi(d.ngayThuAR) : '';
    const nganhNghe = [d.chucVu, d.linhVuc].filter(Boolean).join(' - ');
    const ghiChu = [d.note, d.kyVong ? `Kỳ vọng: ${d.kyVong}` : ''].filter(Boolean).join(' | ');
    const tongTien = d.tongTien || (d.daThu || 0) + (d.phaiThu || 0);
    const cols = [
      ngThu === '—' ? '' : ngThu,
      ngContact === '—' ? '' : ngContact,
      d.sdt || '',
      d.hoTen || '',
      d.zalo || '',
      d.nhomCS || '',
      d.chuongTrinh || '',
      (d.lop || []).join(', '),
      nganhNghe,
      d.nvCS || '',
      d.zaloCS || '',
      d.nguon || '',
      d.daThu || 0,
      d.phaiThu || 0,
      tongTien,
      ngThuAR === '—' ? '' : ngThuAR,
      d.trangThai || 'Chờ bổ sung',
      ghiChu,
    ];
    return cols.map(sanitizeSheetCell).join('\t');
  };

  const handleCopySingleRow = async (d: SalesDealRecord) => {
    const tsv = formatDealRowForSheet(d);
    const ok = await copyToClipboard(tsv);
    if (ok) {
      setCopiedRowId(d.id);
      showAppToast(`Đã copy dòng "${d.hoTen}" (${d.sdt}) — Bấm Ctrl+V vào Google Sheet!`, 'success');
      if (copyRowTimerRef.current) window.clearTimeout(copyRowTimerRef.current);
      copyRowTimerRef.current = window.setTimeout(() => {
        setCopiedRowId((prev) => (prev === d.id ? null : prev));
      }, 2200);
    } else {
      showAppToast('Không thể truy cập bộ nhớ tạm (Clipboard).', 'error');
    }
  };

  const handleOpenInvoiceWithCopy = async (d: SalesDealRecord) => {
    setInvoiceDeal(d);
    setInvoiceInfo(null);
    setInvoiceError(null);
    setCopiedInvKey(null);
    const baseNoteParts = [
      d.lop?.length ? d.lop.join(', ') : '',
      d.email ? `Email: ${d.email}` : '',
      d.note || '',
    ].filter(Boolean);
    setInvoiceNoteDraft(baseNoteParts.join(' | '));
    setInvoiceLoading(true);
    try {
      const info = await fetchDealInvoiceInfo(d.id);
      setInvoiceInfo(info);
      if (info.suggested_note) {
        setInvoiceNoteDraft(info.suggested_note);
      }
    } catch (err: any) {
      setInvoiceError(err?.response?.data?.detail || 'Không thể tải thêm thông tin từ Deal Win / tin nhắn.');
    } finally {
      setInvoiceLoading(false);
    }
  };

  const handleCopyInvoiceField = async (fieldKey: string, val: string, label: string) => {
    const cleanVal = (val || '').trim();
    if (!cleanVal) {
      showAppToast(`Ô "${label}" hiện đang trống.`, 'info');
      return;
    }
    const ok = await copyToClipboard(cleanVal);
    if (ok) {
      setCopiedInvKey(fieldKey);
      if (invoiceCopyTimerRef.current) window.clearTimeout(invoiceCopyTimerRef.current);
      invoiceCopyTimerRef.current = window.setTimeout(() => {
        setCopiedInvKey((prev) => (prev === fieldKey ? null : prev));
      }, 1500);
    } else {
      showAppToast('Không thể sao chép vào Clipboard.', 'error');
    }
  };

  const handleCopyMultipleRows = async (rowsToCopy: SalesDealRecord[], includeHeader: boolean = false) => {
    if (rowsToCopy.length === 0) return;
    const headerCols = [
      'Ngày/ tháng (ngày thu tiền)',
      'Ngày contact đầu tiên',
      'SĐT',
      'Họ tên',
      'Tên Zalo (Link pancake hội thoại)',
      'Nhóm CS 1-1',
      'Chương trình học (DB/DF/DA)',
      'Lớp học (Học lớp bn)',
      'Chức vụ',
      'NV chăm sóc',
      'Zalo chăm sóc',
      'Nguồn',
      'Số tiền thu được',
      'Phải thu khách hàng',
      'Tổng tiền',
      'Ngày thu AR',
      'Trạng thái',
      'Note',
    ];
    const lines = rowsToCopy.map(formatDealRowForSheet);
    if (includeHeader) {
      lines.unshift(headerCols.join('\t'));
    }
    const ok = await copyToClipboard(lines.join('\n'));
    if (ok) {
      showAppToast(`Đã copy ${rowsToCopy.length} dòng — Bấm Ctrl+V vào Google Sheet!`, 'success');
    } else {
      showAppToast('Không thể truy cập bộ nhớ tạm (Clipboard).', 'error');
    }
  };

  const handleCopyCheckLenh = async () => {
    const student = [formSdt.trim(), formHoTen.trim()].filter(Boolean).join(' ');
    const course = [formChuongTrinh.trim(), formLop.map((s) => s.trim()).filter(Boolean).join(', ')]
      .filter(Boolean)
      .join(' ');
    const nguon = formNguon.map((s) => s.trim()).filter(Boolean).join(', ');
    const text = [
      `@Ann Chị ơi, chị ${student}${course ? ` đăng ký ${course}` : ''}. Chị check và lập account cho chị ấy giúp em với ạ`,
      `Nguồn: ${nguon}`,
    ].join('\n');

    const ok = await copyToClipboard(text);
    if (ok) {
      setCopiedCheckLenh(true);
      if (copyCheckTimerRef.current) window.clearTimeout(copyCheckTimerRef.current);
      copyCheckTimerRef.current = window.setTimeout(() => setCopiedCheckLenh(false), 2000);
      showAppToast('Đã copy mẫu Check lệnh!', 'success');
    } else {
      showAppToast('Không thể truy cập bộ nhớ tạm (Clipboard).', 'error');
    }
  };

  const toggleSelectRow = (id: string) => {
    setSelectedRowIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectCurrentPage = () => {
    const pageIds = pagedDeals.map((d) => d.id);
    const allSelected = pageIds.length > 0 && pageIds.every((id) => selectedRowIds.has(id));
    setSelectedRowIds((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        pageIds.forEach((id) => next.delete(id));
      } else {
        pageIds.forEach((id) => next.add(id));
      }
      return next;
    });
  };

  // Xuất CSV (chống CSV formula injection & giải phóng ObjectURL)
  const exportDealsCsv = () => {
    const headers = [
      'ID', 'Ngày thu tiền', 'Ngày contact đầu tiên', 'Số điện thoại', 'Họ tên', 'Email',
      'Năm sinh', 'Địa chỉ', 'Lĩnh vực', 'Chức vụ', 'Kỳ vọng',
      'Zalo (link Pancake)', 'Nhóm CS 1-1', 'Chương trình học', 'Lớp học',
      'NV chăm sóc', 'Zalo chăm sóc', 'Nguồn', 'Số tiền thu được', 'Phải thu khách hàng',
      'Tổng tiền', 'Ngày thu AR', 'Trạng thái', 'Note', 'Người nhập', 'Tạo lúc',
      'Trong đó thu nợ cũ', 'Đã thu nợ', 'Còn nợ'
    ];
    const rows = filteredDeals.map((d) => [
      d.id, fmtDateVi(d.ngayThu), fmtDateVi(d.ngayContact), d.sdt ? `\t${d.sdt}` : '', d.hoTen, d.email || '',
      d.namSinh || '', d.diaChi || '', d.linhVuc || '', d.chucVu || '', d.kyVong || '',
      d.zalo, d.nhomCS, d.chuongTrinh, (d.lop || []).join(', '),
      d.nvCS, d.zaloCS, d.nguon, d.daThu, d.phaiThu,
      d.tongTien, fmtDateVi(d.ngayThuAR), d.trangThai, d.note, d.nguoiNhap, d.taoLuc,
      d.thuNo, d.daThuNo, d.conNo
    ]);
    const csvContent =
      '\uFEFF' +
      [headers, ...rows]
        .map((r) => r.map((cell) => escapeCsvCell(cell)).join(','))
        .join('\n');
    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `EzTech_Deals_${format(new Date(), 'yyyyMMdd_HHmm')}.csv`;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  const getStatusBadgeStyle = (st: string) => {
    const lower = (st || '').toLowerCase();
    if (lower.includes('chờ bổ sung')) {
      return 'bg-orange-50 text-orange-700 border-orange-200';
    }
    if (lower.includes('còn nợ')) {
      return 'bg-amber-50 text-amber-700 border-amber-200';
    }
    if (lower.includes('thu nợ')) {
      return 'bg-blue-50 text-eztech border-eztech-border';
    }
    if (lower.includes('hoàn học phí') || lower.includes('bảo lưu')) {
      return 'bg-rose-50 text-rose-700 border-rose-200';
    }
    return 'bg-emerald-50 text-emerald-700 border-emerald-200';
  };

  const safeSheetUrl = toSafeHref(sheetCfg.sheet_url);

  return (
    <div className="space-y-4">
      {loadError && <ErrorBanner message={loadError} onRetry={() => loadAll(true)} />}
      {/* 1. Header & Sub-navigation */}
      <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-bold text-navy">Quản Lý Deal Win, Bổ Sung Học Phí & Công Nợ</h2>

        <div className="flex flex-wrap items-center gap-2">
          {/* Sub-tabs */}
          <div className="flex flex-wrap items-center gap-1 bg-slate-100 p-1 rounded-xl border border-slate-200/70">
            <button
              type="button"
              aria-pressed={subTab === 'deals'}
              onClick={() => setSubTab('deals')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                subTab === 'deals'
                  ? 'bg-white text-navy shadow-sm'
                  : 'text-slate-600 hover:text-navy'
              }`}
            >
              Danh sách Deal ({countsByCompletion.total})
            </button>

            <button
              type="button"
              aria-pressed={subTab === 'debts'}
              onClick={() => setSubTab('debts')}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                subTab === 'debts'
                  ? 'bg-white text-navy shadow-sm'
                  : 'text-slate-600 hover:text-navy'
              }`}
            >
              <span>Sổ Công Nợ</span>
              {filteredDebts.count > 0 && (
                <span className="px-1.5 py-0.5 bg-slate-200 text-slate-700 rounded-full text-[10px] font-mono font-bold">
                  {filteredDebts.count}
                </span>
              )}
            </button>

            {/* Filter Lớp cạnh Sổ Công Nợ */}
            <div className="flex items-center gap-1 pl-1 border-l border-slate-200/80">
              <select
                aria-label="Lọc học viên và công nợ theo lớp"
                value={filterClass}
                onChange={(e) => setFilterClass(e.target.value)}
                className={`px-2.5 py-1 text-xs font-medium rounded-lg border transition-all cursor-pointer ${
                  filterClass
                    ? 'bg-eztech text-white border-eztech shadow-sm font-semibold'
                    : 'bg-white text-slate-700 border-slate-200 hover:border-slate-300'
                } focus:outline-none focus:ring-1 focus:ring-eztech`}
                title="Lọc học viên & công nợ theo lớp"
              >
                <option value="" className="bg-white text-navy font-normal">
                  Tất cả Lớp ({distinctClasses.length})
                </option>
                <option value="__NONE__" className="bg-white text-navy font-normal">
                  Chưa xếp lớp ({dealsWithoutClassCount})
                </option>
                {distinctClasses.map((cls) => (
                  <option key={cls} value={cls} className="bg-white text-navy font-normal">
                    Lớp {cls}
                  </option>
                ))}
              </select>
              {filterClass && (
                <button
                  type="button"
                  onClick={() => setFilterClass('')}
                  aria-label="Bỏ lọc lớp"
                  className="p-1 text-slate-400 hover:text-slate-600 rounded cursor-pointer"
                  title="Bỏ lọc lớp"
                >
                  <X className="w-3.5 h-3.5" />
                </button>
              )}
            </div>

            {!isPersonalScope && (
              <button
                type="button"
                aria-pressed={subTab === 'lists'}
                onClick={() => setSubTab('lists')}
                className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                  subTab === 'lists'
                    ? 'bg-white text-navy shadow-sm'
                    : 'text-slate-600 hover:text-navy'
                }`}
              >
                Danh mục
              </button>
            )}

            <button
              type="button"
              aria-pressed={subTab === 'logs'}
              onClick={() => setSubTab('logs')}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                subTab === 'logs'
                  ? 'bg-white text-navy shadow-sm'
                  : 'text-slate-600 hover:text-navy'
              }`}
            >
              Nhật ký
            </button>
          </div>

          <button
            type="button"
            onClick={openCreateModal}
            className="flex items-center gap-1.5 px-3.5 py-2 bg-eztech hover:bg-eztech-hover text-white text-xs font-semibold rounded-xl shadow-sm transition-all cursor-pointer"
          >
            <Plus className="w-4 h-4" />
            <span>Nhập Deal / Thu Nợ</span>
          </button>
        </div>
      </div>

      {/* 2. KPI Summary Cards */}
      <div className="ez-kpi-grid grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3.5">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Tổng Doanh Thu</p>
          <p className="text-lg font-bold font-mono text-navy mt-1 tabular-nums">
            {fmtMoney(kpiStats.totalDoanhThu)} <span className="text-xs font-normal text-slate-400">đ</span>
          </p>
          <p className="text-[11px] text-slate-400 mt-0.5">Thực thu + Phải thu</p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3.5">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Số Tiền Thực Thu</p>
          <p className="text-lg font-bold font-mono text-emerald-600 mt-1 tabular-nums">
            {fmtMoney(kpiStats.totalDaThu)} <span className="text-xs font-normal text-slate-400">đ</span>
          </p>
          <p className="text-[11px] text-slate-400 mt-0.5">Đã vào tài khoản</p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3.5">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Trong Đó Thu Nợ Cũ</p>
          <p className="text-lg font-bold font-mono text-slate-700 mt-1 tabular-nums">
            {fmtMoney(kpiStats.totalThuNo)} <span className="text-xs font-normal text-slate-400">đ</span>
          </p>
          <p className="text-[11px] text-slate-400 mt-0.5">Cấn trừ tự động FIFO</p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3.5">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Tổng Còn Nợ (AR)</p>
          <p className="text-lg font-bold font-mono text-amber-600 mt-1 tabular-nums">
            {fmtMoney(subTab === 'debts' ? filteredDebts.totalConNo : kpiStats.totalConNo)}{' '}
            <span className="text-xs font-normal text-slate-400">đ</span>
          </p>
          <p className="text-[11px] text-slate-400 mt-0.5">
            {subTab === 'debts'
              ? `${filteredDebts.count} khoản chưa tất toán`
              : `${kpiStats.debtDealCount} deal còn nợ theo bộ lọc`}
          </p>
        </div>

        <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3.5 sm:col-span-2 lg:col-span-1">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Chờ Điền Thông Tin</p>
          <p className="text-lg font-bold font-mono text-slate-700 mt-1 tabular-nums">
            {countsByCompletion.incomplete} <span className="text-xs font-normal text-slate-400">/ {countsByCompletion.total}</span>
          </p>
          <p className="text-[11px] text-slate-400 mt-0.5">Thiếu tiền / Lớp / Nhóm 1-1</p>
        </div>
      </div>

      {/* 3. Nội dung từng Sub-tab */}
      {subTab === 'deals' && (
        <div className="ez-tab-panel space-y-3">
          {/* Thanh lọc nhanh trạng thái điền thông tin */}
          <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-3 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 pb-2.5 border-b border-slate-100">
              <div className="flex flex-wrap items-center gap-1.5">
                <button
                  type="button"
                  aria-pressed={completionFilter === 'all'}
                  onClick={() => setCompletionFilter('all')}
                  className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    completionFilter === 'all'
                      ? 'bg-navy text-white shadow-sm'
                      : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                  }`}
                >
                  Tất cả ({countsByCompletion.total})
                </button>

                <button
                  type="button"
                  aria-pressed={completionFilter === 'incomplete'}
                  onClick={() => setCompletionFilter('incomplete')}
                  className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    completionFilter === 'incomplete'
                      ? 'bg-slate-800 text-white shadow-sm'
                      : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                  }`}
                >
                  Cần điền ({countsByCompletion.incomplete})
                </button>

                <button
                  type="button"
                  aria-pressed={completionFilter === 'completed'}
                  onClick={() => setCompletionFilter('completed')}
                  className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    completionFilter === 'completed'
                      ? 'bg-slate-800 text-white shadow-sm'
                      : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                  }`}
                >
                  Đã điền đủ ({countsByCompletion.completed})
                </button>

                <label
                  title='Chỉ hiển thị tag "Đã là học viên"'
                  className="inline-flex items-center gap-1.5 text-xs font-medium text-navy cursor-pointer select-none bg-slate-50 px-2.5 py-1 rounded-lg border border-slate-200 ml-1"
                >
                  <input
                    type="checkbox"
                    checked={onlyStudentFilter}
                    onChange={(e) => setOnlyStudentFilter(e.target.checked)}
                    className="rounded border-slate-300 text-eztech focus:ring-eztech"
                  />
                  <span>Đã là học viên</span>
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                {selectedRowIds.size > 0 && (
                  <>
                    <button
                      type="button"
                      onClick={() => {
                        const selectedDeals = filteredDeals.filter((d) => selectedRowIds.has(d.id));
                        handleCopyMultipleRows(selectedDeals, false);
                      }}
                      className="px-2.5 py-1 text-xs font-semibold text-white bg-emerald-600 hover:bg-emerald-700 rounded-lg transition-colors cursor-pointer"
                      title="Copy các dòng đã tích chọn để dán (Ctrl+V) vào Google Sheet"
                    >
                      Copy ({selectedRowIds.size})
                    </button>
                    <button
                      type="button"
                      disabled={batchDeleting}
                      onClick={handleBatchDeleteSelected}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-semibold text-white bg-rose-600 hover:bg-rose-700 disabled:opacity-50 rounded-lg shadow-sm transition-colors cursor-pointer"
                      title="Xoá vĩnh viễn các dòng trùng lặp đã chọn trên DB (không đồng bộ lại từ Deal Win)"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                      <span>{batchDeleting ? 'Đang xoá...' : `Xoá (${selectedRowIds.size})`}</span>
                    </button>
                    <button
                      type="button"
                      onClick={() => setSelectedRowIds(new Set())}
                      className="px-2 py-1 text-xs text-slate-500 hover:text-slate-700 bg-slate-100 rounded-lg cursor-pointer"
                    >
                      Bỏ chọn
                    </button>
                  </>
                )}

                <button
                  type="button"
                  onClick={() => handleCopyMultipleRows(pagedDeals, false)}
                  className="px-2.5 py-1 text-xs font-medium text-slate-700 hover:text-navy bg-slate-50 hover:bg-slate-100 border border-slate-200 rounded-lg transition-colors cursor-pointer"
                  title="Copy toàn bộ các dòng trên trang hiện tại để dán vào Google Sheet"
                >
                  Copy trang ({pagedDeals.length})
                </button>

                <button
                  type="button"
                  onClick={exportDealsCsv}
                  className="px-2.5 py-1 text-xs font-medium text-slate-700 hover:text-navy bg-slate-50 hover:bg-slate-100 border border-slate-200 rounded-lg transition-colors cursor-pointer"
                  title="Xuất file Excel / CSV"
                >
                  Xuất CSV
                </button>

                {!isPersonalScope && (
                  <button
                    type="button"
                    onClick={() => {
                      setSheetFeedback(null);
                      setShowSheetModal(true);
                    }}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium rounded-lg border transition-colors cursor-pointer ${
                      sheetCfg.configured && sheetCfg.auto_sync
                        ? 'text-emerald-700 bg-emerald-50 hover:bg-emerald-100 border-emerald-200'
                        : 'text-slate-700 bg-slate-50 hover:bg-slate-100 border-slate-200'
                    }`}
                    title="Cấu hình & Đồng bộ live lên Google Sheet qua Apps Script"
                  >
                    <FileSpreadsheet className="w-3.5 h-3.5" />
                    <span>Sheet Live</span>
                    {sheetCfg.configured && sheetCfg.auto_sync && (
                      <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
                    )}
                  </button>
                )}

                {!isPersonalScope && safeSheetUrl && (
                  <a
                    href={safeSheetUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 px-2.5 py-1 text-xs font-medium text-eztech hover:bg-eztech-light border border-slate-200 rounded-lg transition-colors"
                    title="Mở Google Sheet"
                  >
                    <span>Mở Sheet</span>
                    <ExternalLink className="w-3 h-3" />
                  </a>
                )}

                <button
                  type="button"
                  disabled={loading}
                  onClick={() => loadAll(true)}
                  aria-label="Đồng bộ từ Deal Win và làm mới dữ liệu"
                  className="p-1.5 text-slate-500 hover:text-eztech bg-slate-50 hover:bg-eztech-light border border-slate-200 rounded-lg transition-colors cursor-pointer disabled:opacity-50"
                  title="Đồng bộ từ Deal Win & Làm mới dữ liệu"
                >
                  <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
                </button>
              </div>
            </div>

            {/* Hàng 2: Tìm kiếm + NV CS + Lọc ngày gọn trên 1 hàng */}
            <div className="flex flex-wrap items-center gap-2">
              <div className="relative flex-1 min-w-[200px]">
                <Search className="w-3.5 h-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                <input
                  type="text"
                  aria-label="Tìm kiếm học viên, SĐT, lớp học"
                  placeholder="Tìm SĐT, tên, lớp, ghi chú..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-full pl-8 pr-3 py-1.5 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:ring-2 focus:ring-eztech/20 focus:border-eztech"
                />
              </div>

              <div className="flex items-center gap-1 shrink-0">
                {isPersonalScope ? (
                  <div
                    className="px-2.5 py-1.5 text-xs font-semibold border border-slate-200 rounded-lg bg-slate-50 text-navy"
                    title="Tài khoản chỉ xem và thao tác trên dữ liệu cá nhân"
                  >
                    NV: {actorName}
                  </div>
                ) : (
                  <>
                    <select
                      aria-label="Lọc theo nhân viên chăm sóc"
                      value={filterSale}
                      onChange={(e) => setFilterSale(e.target.value)}
                      className="px-2.5 py-1.5 text-xs font-medium border border-slate-200 rounded-lg bg-white text-navy focus:outline-none focus:ring-2 focus:ring-eztech/20 focus:border-eztech cursor-pointer max-w-[180px]"
                    >
                      <option value="">Tất cả NV CS ({distinctSales.length})</option>
                      {distinctSales.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </select>
                    {filterSale && (
                      <button
                        type="button"
                        onClick={() => setFilterSale('')}
                        aria-label="Bỏ chọn lọc nhân viên chăm sóc"
                        className="p-1 text-slate-400 hover:text-slate-600 rounded cursor-pointer"
                        title="Bỏ chọn lọc NV CS"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    )}
                  </>
                )}
              </div>

              {/* Bộ lọc theo khoảng ngày gọn */}
              <div className="flex flex-wrap items-center gap-1 bg-slate-50 border border-slate-200 rounded-lg px-2 py-1 shrink-0">
                <Calendar className="w-3.5 h-3.5 text-slate-400 shrink-0" aria-hidden="true" />
                <select
                  aria-label="Chọn trường ngày lọc"
                  value={filterDateField}
                  onChange={(e) => setFilterDateField(e.target.value as 'ngayThu' | 'ngayContact' | 'ngayThuAR')}
                  className="text-xs font-medium bg-transparent text-navy focus:outline-none cursor-pointer pr-0.5"
                >
                  <option value="ngayThu">Ngày thu</option>
                  <option value="ngayContact">Contact</option>
                  <option value="ngayThuAR">Thu AR</option>
                </select>
                <input
                  type="date"
                  aria-label="Từ ngày"
                  value={filterStartDate}
                  onChange={(e) => setFilterStartDate(e.target.value)}
                  className="w-[114px] px-1.5 py-0.5 text-xs bg-white text-navy border border-slate-200 rounded focus:outline-none focus:ring-1 focus:ring-eztech/30 focus:border-eztech"
                />
                <span className="text-[11px] text-slate-400">–</span>
                <input
                  type="date"
                  aria-label="Đến ngày"
                  value={filterEndDate}
                  onChange={(e) => setFilterEndDate(e.target.value)}
                  className="w-[114px] px-1.5 py-0.5 text-xs bg-white text-navy border border-slate-200 rounded focus:outline-none focus:ring-1 focus:ring-eztech/30 focus:border-eztech"
                />
                <div className="hidden md:flex items-center gap-0.5 pl-1 border-l border-slate-200">
                  <button
                    type="button"
                    onClick={() => {
                      const today = new Date();
                      setFilterStartDate(format(subDays(today, 7), 'yyyy-MM-dd'));
                      setFilterEndDate(format(today, 'yyyy-MM-dd'));
                    }}
                    className="px-1.5 py-0.5 text-[11px] font-medium text-slate-600 hover:text-navy hover:bg-white rounded transition-colors cursor-pointer"
                    title="7 ngày qua"
                  >
                    7N
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const today = new Date();
                      setFilterStartDate(format(subDays(today, 30), 'yyyy-MM-dd'));
                      setFilterEndDate(format(today, 'yyyy-MM-dd'));
                    }}
                    className="px-1.5 py-0.5 text-[11px] font-medium text-slate-600 hover:text-navy hover:bg-white rounded transition-colors cursor-pointer"
                    title="30 ngày qua"
                  >
                    30N
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      const today = new Date();
                      setFilterStartDate(format(startOfMonth(today), 'yyyy-MM-dd'));
                      setFilterEndDate(format(today, 'yyyy-MM-dd'));
                    }}
                    className="px-1.5 py-0.5 text-[11px] font-medium text-slate-600 hover:text-navy hover:bg-white rounded transition-colors cursor-pointer"
                    title="Tháng này"
                  >
                    Tháng
                  </button>
                </div>
                {(filterStartDate || filterEndDate) && (
                  <button
                    type="button"
                    onClick={() => {
                      setFilterStartDate('');
                      setFilterEndDate('');
                    }}
                    aria-label="Xóa lọc ngày"
                    title="Xóa lọc ngày"
                    className="p-0.5 text-slate-400 hover:text-rose-600 rounded cursor-pointer"
                  >
                    <X className="w-3.5 h-3.5" aria-hidden="true" />
                  </button>
                )}
              </div>
            </div>
          </div>

          {/* Bảng danh sách Deals — Thiết kế dạng Spreadsheet phẳng, có kẻ ô rõ ràng & nút Copy từng dòng sang Google Sheet */}
          <div className="bg-white rounded-xl border border-slate-200 shadow-card overflow-hidden">
            <div className="overflow-auto max-h-[70vh]">
              <table className="w-full text-left border-collapse text-xs">
                <thead className="sticky top-0 z-10">
                  <tr className="bg-slate-100 border-b border-slate-200 text-[11px] font-bold uppercase tracking-wider text-slate-600 select-none">
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 text-center w-9">
                      <input
                        type="checkbox"
                        aria-label="Chọn tất cả dòng trên trang này"
                        checked={pagedDeals.length > 0 && pagedDeals.every((d) => selectedRowIds.has(d.id))}
                        onChange={toggleSelectCurrentPage}
                        className="rounded border-slate-300 text-eztech focus:ring-eztech cursor-pointer"
                        title="Chọn tất cả dòng trên trang này để Copy sang Google Sheet"
                      />
                    </th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap text-center">Copy</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Ngày/ tháng (ngày thu tiền)</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Ngày contact đầu tiên</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">SĐT</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Họ tên</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Tên Zalo (Link pancake hội thoại)</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Nhóm CS 1-1</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Chương trình học (DB/DF/DA)</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Lớp học (Học lớp bn)</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Chức vụ</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">NV chăm sóc</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Zalo chăm sóc</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Nguồn</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap text-right">Số tiền thu được</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap text-right">Phải thu khách hàng</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap text-right">Tổng tiền</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Ngày thu AR</th>
                    <th className="py-2.5 px-2.5 border-r border-slate-200/80 whitespace-nowrap">Trạng thái</th>
                    <th className="py-2.5 px-2.5 whitespace-nowrap">Note</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200/70">
                  {loading ? (
                    <tr>
                      <td colSpan={20} className="py-12 text-center text-slate-400">
                        Đang đồng bộ và tải danh sách học viên từ bảng Deal Win...
                      </td>
                    </tr>
                  ) : pagedDeals.length === 0 ? (
                    <tr>
                      <td colSpan={20} className="py-12 text-center text-slate-400">
                        Không có học viên / deal nào khớp bộ lọc hiện tại.
                      </td>
                    </tr>
                  ) : (
                    pagedDeals.map((d) => {
                      const missingMoney = d.daThu === 0 && d.phaiThu === 0;
                      const isCopied = copiedRowId === d.id;
                      const isSelected = selectedRowIds.has(d.id);
                      const nganhNghe = [d.chucVu, d.linhVuc].filter(Boolean).join(' - ');
                      const ghiChuText = [d.note, d.kyVong ? `Kỳ vọng: ${d.kyVong}` : ''].filter(Boolean).join(' • ');
                      const tongTienVal = d.tongTien || (d.daThu || 0) + (d.phaiThu || 0);

                      return (
                        <tr
                          key={d.id}
                          className={`transition-colors ${
                            isCopied
                              ? 'bg-emerald-50/90'
                              : isSelected
                              ? 'bg-blue-50/60'
                              : 'even:bg-slate-50/40 hover:bg-blue-50/40'
                          }`}
                        >
                          {/* Cột tích chọn dòng */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 text-center align-middle select-none">
                            <input
                              type="checkbox"
                              aria-label={`Chọn dòng ${d.hoTen}`}
                              checked={isSelected}
                              onChange={() => toggleSelectRow(d.id)}
                              className="rounded border-slate-300 text-eztech focus:ring-eztech cursor-pointer"
                            />
                          </td>

                          {/* Cột nút Copy 1 dòng sang Google Sheet */}
                          <td className="py-2 px-2 border-r border-slate-200/70 whitespace-nowrap text-center align-middle select-none">
                            <button
                              type="button"
                              onClick={() => handleCopySingleRow(d)}
                              className={`px-2 py-1 text-[11px] font-semibold rounded border transition-colors cursor-pointer ${
                                isCopied
                                  ? 'bg-emerald-600 text-white border-emerald-600'
                                  : 'bg-white hover:bg-slate-100 text-slate-700 border-slate-300'
                              }`}
                              title="Copy dòng này (định dạng Tab chuẩn Google Sheet) để bấm Ctrl+V dán thẳng vào Sheet"
                            >
                              {isCopied ? 'Đã copy ✓' : 'Copy dòng'}
                            </button>
                          </td>

                          {/* Ngày ĐK / Thu */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-mono font-medium text-navy">
                            {fmtDateVi(d.ngayThu)}
                          </td>

                          {/* Ngày Contact */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-mono text-slate-600">
                            {fmtDateVi(d.ngayContact)}
                          </td>

                          {/* Số điện thoại */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-mono font-semibold text-eztech">
                            {d.sdt}
                          </td>

                          {/* Họ và tên + Nút Điền tiền & Lớp dưới tên */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle min-w-[170px]">
                            <div className="font-semibold text-navy">{d.hoTen}</div>
                            <div className="mt-1 flex items-center gap-1.5 select-none">
                              <button
                                type="button"
                                onClick={() => openEditModal(d)}
                                className="px-2 py-0.5 text-[11px] font-semibold bg-eztech hover:bg-eztech-hover text-white rounded transition-colors cursor-pointer"
                                title="Điền số tiền thu được, lớp học, link nhóm 1-1 và Lưu lên DB"
                              >
                                {missingMoney ? 'Điền tiền & Lớp' : 'Sửa deal'}
                              </button>
                              <button
                                type="button"
                                disabled={deletingId === d.id}
                                onClick={() => handleDeleteDeal(d)}
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[11px] font-semibold text-rose-600 bg-rose-50 hover:bg-rose-100 border border-rose-200 rounded transition-colors cursor-pointer disabled:opacity-50"
                                title="Xoá dòng học viên trùng lặp này trên DB (sẽ không lấy lại từ Deal Win)"
                              >
                                <Trash2 className="w-3 h-3" />
                                <span>{deletingId === d.id ? '...' : 'Xoá'}</span>
                              </button>
                              {d.conNo > 0 && (
                                <button
                                  type="button"
                                  onClick={() =>
                                    openCollectDebtModal({
                                      sdt: d.sdt,
                                      hoTen: d.hoTen,
                                      conNo: d.conNo,
                                      ngayThuGoc: d.ngayThu,
                                      chuongTrinh: d.chuongTrinh,
                                      lop: d.lop,
                                      nvCS: d.nvCS,
                                    })
                                  }
                                  className="px-2 py-0.5 text-[10px] font-semibold bg-amber-500 hover:bg-amber-600 text-white rounded cursor-pointer"
                                  title="Nhập thu nợ"
                                >
                                  Thu nợ
                                </button>
                              )}
                              <button
                                type="button"
                                onClick={() => handleOpenInvoiceWithCopy(d)}
                                className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 bg-amber-50 hover:bg-amber-100 border border-amber-200 rounded transition-colors cursor-pointer"
                                title="Copy sẵn thông tin học viên & số tiền rồi mở trang Xuất hoá đơn"
                              >
                                <Receipt className="w-3 h-3" />
                                <span>Xuất HĐ</span>
                              </button>
                            </div>
                          </td>

                          {/* Link Pancake */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle max-w-[190px]">
                            {(() => {
                              const safeZaloHref = toSafeHref(d.zalo);
                              if (safeZaloHref) {
                                return (
                                  <div className="flex items-center gap-1.5">
                                    <a
                                      href={safeZaloHref}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="px-2 py-0.5 text-[11px] font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 border border-slate-300 rounded transition-colors select-none shrink-0"
                                      title={`Mở trực tiếp hội thoại Pancake: ${d.zalo}`}
                                    >
                                      Mở Pancake ↗
                                    </a>
                                    <a
                                      href={safeZaloHref}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="text-[11px] font-mono text-slate-500 hover:text-eztech hover:underline truncate max-w-[110px]"
                                      title={d.zalo}
                                    >
                                      {d.zalo}
                                    </a>
                                  </div>
                                );
                              }
                              return (
                                <div className="flex items-center gap-1.5">
                                  <button
                                    type="button"
                                    onClick={() => handleOpenPancake(d)}
                                    className="px-2 py-0.5 text-[11px] font-medium text-slate-700 bg-slate-100 hover:bg-slate-200 border border-slate-300 rounded transition-colors cursor-pointer select-none shrink-0"
                                    title={`Tra cứu hội thoại Pancake theo SĐT (${d.sdt})`}
                                  >
                                    Mở Pancake ↗
                                  </button>
                                  {d.zalo && (
                                    <span className="text-[11px] text-slate-600 truncate max-w-[110px]" title={d.zalo}>
                                      {d.zalo}
                                    </span>
                                  )}
                                </div>
                              );
                            })()}
                          </td>

                          {/* Nhóm 1-1 */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle max-w-[190px]">
                            {(() => {
                              if (!d.nhomCS) return <span className="text-slate-300">—</span>;
                              const safeNhomHref = toSafeHref(d.nhomCS);
                              if (safeNhomHref) {
                                const isPancakeGroup = safeNhomHref.includes('pancake.vn/');
                                return (
                                  <div className="flex items-center gap-1.5">
                                    <a
                                      href={safeNhomHref}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="px-2 py-0.5 text-[11px] font-medium text-eztech bg-eztech-light hover:bg-blue-100 border border-blue-200 rounded transition-colors select-none shrink-0"
                                      title={`Mở nhóm CS 1-1: ${d.nhomCS}`}
                                    >
                                      {isPancakeGroup ? 'Mở Nhóm 1-1 ↗' : 'Mở link ↗'}
                                    </a>
                                    <a
                                      href={safeNhomHref}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                      className="text-[11px] font-mono text-slate-500 hover:text-eztech hover:underline truncate max-w-[95px]"
                                      title={d.nhomCS}
                                    >
                                      {d.nhomCS}
                                    </a>
                                  </div>
                                );
                              }
                              return (
                                <span className="text-navy font-medium block truncate max-w-[170px]" title={d.nhomCS}>
                                  {d.nhomCS}
                                </span>
                              );
                            })()}
                          </td>

                          {/* Chương trình */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-medium text-navy">
                            {d.chuongTrinh || <span className="text-slate-300 font-normal">—</span>}
                          </td>

                          {/* Lớp học */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-mono font-semibold text-slate-700">
                            {(d.lop || []).length > 0 ? (
                              (d.lop || []).join(', ')
                            ) : (
                              <span className="text-slate-300 font-sans font-normal">—</span>
                            )}
                          </td>

                          {/* Chức vụ / Ngành nghề */}
                          <td
                            className="py-2 px-2.5 border-r border-slate-200/70 align-middle max-w-[200px] truncate text-slate-700"
                            title={nganhNghe}
                          >
                            {nganhNghe || <span className="text-slate-300">—</span>}
                          </td>

                          {/* NV chăm sóc */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-semibold text-navy">
                            {d.nvCS || '—'}
                          </td>

                          {/* Zalo chăm sóc */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle text-slate-700">
                            {d.zaloCS || <span className="text-slate-300">—</span>}
                          </td>

                          {/* Nguồn */}
                          <td
                            className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle max-w-[150px] truncate text-slate-500"
                            title={d.nguon}
                          >
                            {d.nguon || '—'}
                          </td>

                          {/* Số tiền thu được */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap text-right align-middle font-mono">
                            {d.daThu > 0 ? (
                              <span className="font-bold text-emerald-600">{fmtMoney(d.daThu)}</span>
                            ) : (
                              <span className="text-slate-300">0</span>
                            )}
                          </td>

                          {/* Phải thu khách hàng */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap text-right align-middle font-mono">
                            <span className={d.conNo > 0 ? 'font-bold text-amber-600' : d.phaiThu > 0 ? 'font-semibold text-slate-700' : 'text-slate-300'}>
                              {fmtMoney(d.phaiThu)}
                            </span>
                          </td>

                          {/* Tổng tiền */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap text-right align-middle font-mono">
                            {tongTienVal > 0 ? (
                              <span className="font-bold text-navy">{fmtMoney(tongTienVal)}</span>
                            ) : (
                              <span className="text-slate-300">0</span>
                            )}
                          </td>

                          {/* Ngày thu AR */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle font-mono text-slate-600">
                            {fmtDateVi(d.ngayThuAR)}
                          </td>

                          {/* Trạng thái */}
                          <td className="py-2 px-2.5 border-r border-slate-200/70 whitespace-nowrap align-middle">
                            <span
                              className={`inline-block px-2 py-0.5 text-[11px] font-semibold rounded border ${getStatusBadgeStyle(
                                d.trangThai
                              )}`}
                            >
                              {d.trangThai || 'Chờ bổ sung'}
                            </span>
                          </td>

                          {/* Note */}
                          <td
                            className="py-2 px-2.5 align-middle max-w-[240px] truncate text-slate-600"
                            title={ghiChuText}
                          >
                            {ghiChuText || <span className="text-slate-300">—</span>}
                          </td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>

            {/* Phân trang */}
            {totalPages > 1 && (
              <div className="px-4 py-3 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500">
                <div>
                  Hiển thị <strong>{(currentPage - 1) * pageSize + 1}</strong> –{' '}
                  <strong>{Math.min(currentPage * pageSize, filteredDeals.length)}</strong> trên tổng số{' '}
                  <strong>{filteredDeals.length}</strong> bản ghi
                </div>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    aria-label="Trang trước"
                    disabled={currentPage <= 1}
                    onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                    className="p-1.5 rounded-lg border border-slate-200 disabled:opacity-40 hover:bg-slate-50"
                  >
                    <ChevronLeft className="w-4 h-4" />
                  </button>
                  <span className="px-2 font-mono font-semibold text-navy">
                    Trang {currentPage} / {totalPages}
                  </span>
                  <button
                    type="button"
                    aria-label="Trang sau"
                    disabled={currentPage >= totalPages}
                    onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                    className="p-1.5 rounded-lg border border-slate-200 disabled:opacity-40 hover:bg-slate-50"
                  >
                    <ChevronRight className="w-4 h-4" />
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* TAB 2: SỔ CÔNG NỢ (CongNo) */}
      {subTab === 'debts' && (
        <div className="ez-tab-panel bg-white rounded-xl border border-slate-200/80 shadow-card overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between">
            <div>
              <h3 className="text-xs font-bold text-navy uppercase tracking-wider">
                Danh Sách Công Nợ Chưa Tất Toán ({filteredDebts.count} khoản{filterClass ? ` — ${filterClass === '__NONE__' ? 'Chưa xếp lớp' : `Lớp ${filterClass}`}` : ''})
              </h3>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Khi nhập một deal mới có trạng thái <strong>"Thu nợ"</strong> cùng SĐT, hệ thống sẽ tự động trừ lùi công nợ từ khoản nợ cũ nhất (FIFO).
              </p>
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-amber-50/60 border-b border-amber-200/70 text-[11px] font-bold uppercase tracking-wider text-amber-900">
                  <th className="py-3 px-3">Số điện thoại</th>
                  <th className="py-3 px-3">Họ tên</th>
                  <th className="py-3 px-3">Ngày thu deal gốc</th>
                  <th className="py-3 px-3">Tháng PS</th>
                  <th className="py-3 px-3 text-right">Phải thu ban đầu</th>
                  <th className="py-3 px-3 text-right">Đã thu nợ</th>
                  <th className="py-3 px-3 text-right">Còn nợ</th>
                  <th className="py-3 px-3">Lần thu gần nhất</th>
                  <th className="py-3 px-3">NV chăm sóc</th>
                  <th className="py-3 px-3">Lớp học</th>
                  <th className="py-3 px-3 text-right">Hành động</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-xs">
                {filteredDebts.items.length === 0 ? (
                  <tr>
                    <td colSpan={11} className="py-12 text-center text-emerald-600 font-medium">
                      <CheckCircle2 className="w-6 h-6 mx-auto mb-1.5 text-emerald-500" />
                      {debts.items.length === 0
                        ? 'Tuyệt vời! Hiện tại không có khoản công nợ nào tồn đọng.'
                        : 'Không có khoản công nợ nào thuộc lớp đang chọn.'}
                    </td>
                  </tr>
                ) : (
                  <>
                    {filteredDebts.items.map((item) => (
                      <tr key={item.id} className="hover:bg-amber-50/30 transition-colors">
                        <td className="py-2.5 px-3 font-mono font-semibold text-navy">{item.sdt}</td>
                        <td className="py-2.5 px-3 font-semibold text-navy">{item.hoTen}</td>
                        <td className="py-2.5 px-3 font-mono">{fmtDateVi(item.ngayThuGoc)}</td>
                        <td className="py-2.5 px-3 font-mono text-slate-500">{item.thangPhatSinh}</td>
                        <td className="py-2.5 px-3 font-mono text-right">{fmtMoney(item.phaiThuBanDau)}</td>
                        <td className="py-2.5 px-3 font-mono text-right text-emerald-600">
                          {fmtMoney(item.daThuNo)}
                        </td>
                        <td className="py-2.5 px-3 font-mono text-right font-bold text-amber-600">
                          {fmtMoney(item.conNo)}
                        </td>
                        <td className="py-2.5 px-3 font-mono text-slate-500">
                          {fmtDateVi(item.lanThuGanNhat)}
                        </td>
                        <td className="py-2.5 px-3">{item.nvCS || '—'}</td>
                        <td className="py-2.5 px-3">{(item.lop || []).join(', ') || '—'}</td>
                        <td className="py-2.5 px-3 text-right">
                          <button
                            type="button"
                            onClick={() => openCollectDebtModal(item)}
                            className="px-2.5 py-1 bg-amber-500 hover:bg-amber-600 text-white font-semibold text-[11px] rounded-lg shadow-sm transition-colors"
                          >
                            + Thu nợ ngay
                          </button>
                        </td>
                      </tr>
                    ))}
                    <tr className="bg-slate-100/90 font-bold text-navy border-t-2 border-slate-300">
                      <td colSpan={4} className="py-3 px-3 uppercase text-xs">
                        TỔNG CỘNG CÔNG NỢ
                      </td>
                      <td className="py-3 px-3 text-right font-mono">{fmtMoney(filteredDebts.totalPhaiThu)}</td>
                      <td className="py-3 px-3 text-right font-mono text-emerald-700">
                        {fmtMoney(filteredDebts.totalDaThuNo)}
                      </td>
                      <td className="py-3 px-3 text-right font-mono text-amber-700 text-sm">
                        {fmtMoney(filteredDebts.totalConNo)} đ
                      </td>
                      <td colSpan={4} />
                    </tr>
                  </>
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* TAB 3: QUẢN LÝ DANH MỤC (DanhMuc) */}
      {subTab === 'lists' && (
        <div className="ez-tab-panel space-y-4">
          <div className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 flex items-center justify-between">
            <div>
              <h3 className="text-xs font-bold text-navy uppercase tracking-wider">
                Cấu Hình Danh Mục Hệ Thống (Sheet DanhMuc)
              </h3>
              <p className="text-[11px] text-slate-400 mt-0.5">
                Thêm hoặc xoá các lựa chọn trong dropdown khi nhập Deal (Chương trình học, Lớp học, Zalo chăm sóc, Nguồn).
              </p>
            </div>
            <button
              type="button"
              onClick={handleSaveLists}
              disabled={saving}
              className="flex items-center gap-1.5 px-4 py-2 bg-eztech hover:bg-eztech-hover text-white text-xs font-semibold rounded-xl shadow-sm transition-colors cursor-pointer disabled:opacity-50"
            >
              <Save className="w-4 h-4" />
              <span>{saving ? 'Đang lưu...' : 'Lưu Toàn Bộ Danh Mục'}</span>
            </button>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
            {(
              [
                { key: 'chuongTrinh', title: 'Chương trình học' },
                { key: 'lop', title: 'Lớp học' },
                { key: 'zaloCS', title: 'Zalo chăm sóc' },
                { key: 'nguon', title: 'Nguồn kênh' },
              ] as const
            ).map(({ key, title }) => (
              <div
                key={key}
                className="bg-white rounded-xl border border-slate-200/80 shadow-card p-4 flex flex-col"
              >
                <h4 className="text-xs font-bold text-navy mb-2 flex items-center justify-between">
                  <span>{title}</span>
                  <span className="px-1.5 py-0.5 text-[10px] bg-slate-100 text-slate-600 rounded font-mono">
                    {draftLists[key]?.length || 0}
                  </span>
                </h4>

                <div className="flex items-center gap-1.5 mb-3">
                  <input
                    type="text"
                    aria-label={`Thêm ${title.toLowerCase()}`}
                    placeholder={`Thêm ${title.toLowerCase()}...`}
                    value={newItemText[key] || ''}
                    onChange={(e) => setNewItemText((prev) => ({ ...prev, [key]: e.target.value }))}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        const val = (newItemText[key] || '').trim();
                        if (val && !draftLists[key].includes(val)) {
                          setDraftLists((prev) => ({ ...prev, [key]: [...prev[key], val] }));
                          setNewItemText((prev) => ({ ...prev, [key]: '' }));
                        }
                      }
                    }}
                    className="flex-1 px-2.5 py-1.5 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech"
                  />
                  <button
                    type="button"
                    aria-label={`Thêm vào ${title}`}
                    onClick={() => {
                      const val = (newItemText[key] || '').trim();
                      if (val && !draftLists[key].includes(val)) {
                        setDraftLists((prev) => ({ ...prev, [key]: [...prev[key], val] }));
                        setNewItemText((prev) => ({ ...prev, [key]: '' }));
                      }
                    }}
                    className="px-2.5 py-1.5 bg-slate-100 hover:bg-eztech hover:text-white text-navy text-xs font-semibold rounded-lg transition-colors"
                  >
                    +
                  </button>
                </div>

                <div className="flex-1 max-h-[340px] overflow-y-auto space-y-1 pr-1">
                  {(draftLists[key] || []).map((item, idx) => (
                    <div
                      key={`${item}-${idx}`}
                      className="flex items-center justify-between px-2.5 py-1.5 bg-slate-50 hover:bg-slate-100 rounded-lg text-xs text-navy group"
                    >
                      <span className="truncate">{item}</span>
                      <button
                        type="button"
                        aria-label={`Xóa ${item}`}
                        onClick={() =>
                          setDraftLists((prev) => ({
                            ...prev,
                            [key]: prev[key].filter((x) => x !== item),
                          }))
                        }
                        className="text-slate-400 hover:text-rose-600 opacity-60 group-hover:opacity-100"
                      >
                        <X className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* TAB 4: NHẬT KÝ HỆ THỐNG (Log) */}
      {subTab === 'logs' && (
        <div className="ez-tab-panel bg-white rounded-xl border border-slate-200/80 shadow-card overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-100 flex items-center justify-between">
            <h3 className="text-xs font-bold text-navy uppercase tracking-wider">
              Nhật Ký Thao Tác Hệ Thống (50 hoạt động gần nhất)
            </h3>
            <button
              type="button"
              onClick={() => loadLogs(true)}
              className="px-2.5 py-1 text-xs font-medium bg-slate-50 hover:bg-slate-100 border border-slate-200 rounded-lg flex items-center gap-1"
            >
              <RefreshCw className="w-3 h-3" />
              <span>Tải lại</span>
            </button>
          </div>
          {logsError && (
            <div className="p-3">
              <ErrorBanner message={logsError} onRetry={() => loadLogs(true)} />
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="bg-slate-50 border-b border-slate-200 text-[11px] font-bold uppercase text-slate-500">
                  <th className="py-2.5 px-3">Thời gian</th>
                  <th className="py-2.5 px-3">Người thực hiện</th>
                  <th className="py-2.5 px-3">Hành động</th>
                  <th className="py-2.5 px-3">Mã Deal</th>
                  <th className="py-2.5 px-3">Chi tiết thay đổi</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-xs">
                {logs.map((lg) => (
                  <tr key={lg.id} className="hover:bg-slate-50">
                    <td className="py-2 px-3 font-mono whitespace-nowrap text-slate-500">
                      {lg.createdAt}
                    </td>
                    <td className="py-2 px-3 font-semibold text-navy whitespace-nowrap">
                      {lg.userEmail}
                    </td>
                    <td className="py-2 px-3 whitespace-nowrap">
                      <span className="px-2 py-0.5 bg-eztech-light text-eztech font-semibold rounded text-[11px]">
                        {lg.action}
                      </span>
                    </td>
                    <td className="py-2 px-3 font-mono text-[11px] text-slate-400 whitespace-nowrap">
                      {lg.dealId ? lg.dealId.slice(0, 8) : '—'}
                    </td>
                    <td className="py-2 px-3 font-mono text-[11px] text-slate-600 max-w-[520px] truncate" title={lg.detail}>
                      {lg.detail}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* MODAL ĐIỀN THÔNG TIN / NHẬP & SỬA DEAL */}
      <AccessibleModal
        isOpen={isModalOpen}
        onClose={() => setIsModalOpen(false)}
        labelledBy="deal-entry-modal-title"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-3xl w-full max-h-[92vh] flex flex-col overflow-hidden my-auto"
      >
        <div className="shrink-0 px-5 py-3.5 bg-navy text-white flex items-center justify-between">
          <h3 id="deal-entry-modal-title" className="text-sm font-bold">
            {editingId
              ? `Điền Bổ Sung / Cập Nhật Học Viên ${editingDealWinId ? `(Deal Win #${editingDealWinId})` : ''}`
              : isCollectDebtMode
              ? 'Nhập Thu Nợ Học Viên'
              : 'Nhập Deal Mới / Thu Nợ Học Viên'}
          </h3>
          <button
            type="button"
            aria-label="Đóng hộp thoại nhập deal"
            onClick={() => setIsModalOpen(false)}
            className="p-1 text-slate-300 hover:text-white rounded-lg"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form
          onSubmit={handleSubmitDeal}
          onKeyDown={(e) => {
            if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
              e.preventDefault();
              e.currentTarget.requestSubmit();
            }
          }}
          className="p-5 space-y-4 flex-1 min-h-0 overflow-y-auto custom-scrollbar"
        >
          {/* Cảnh báo công nợ hoặc Gợi ý tự động từ Pancake khi nhập SĐT */}
          {phoneLookup?.found && !editingId && !isCollectDebtMode && (
            <div className="space-y-2">
              {phoneLookup.conNo && phoneLookup.conNo > 0 ? (
                <div className="p-3 bg-amber-50 border border-amber-300 rounded-xl flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs text-amber-900">
                    <span>
                      Học viên <strong>{phoneLookup.hoTen}</strong> đang còn nợ{' '}
                      <strong className="font-mono text-amber-700">{fmtMoney(phoneLookup.conNo)} đ</strong>
                      {phoneLookup.noTuNgay ? ` (từ ngày ${fmtDateVi(phoneLookup.noTuNgay)})` : ''}.
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setFormTrangThai('Thu nợ');
                      setFormDaThu(phoneLookup.conNo || 0);
                      setFormPhaiThu(0);
                      setFormTongTien(0);
                      setFormNgThuAR(format(new Date(), 'yyyy-MM-dd'));
                      setFormNote(`Thu nợ cũ phát sinh ngày ${fmtDateVi(phoneLookup.noTuNgay)}`);
                    }}
                    className="px-2.5 py-1 bg-amber-600 hover:bg-amber-700 text-white text-[11px] font-semibold rounded-lg shadow-sm transition-colors"
                  >
                    ⚡ Điền nhanh Thu nợ ({fmtMoney(phoneLookup.conNo)} đ)
                  </button>
                </div>
              ) : null}

              {phoneLookup.pancake?.foundInPancake && (
                <div className="px-3 py-2 bg-eztech-light/70 border border-eztech-border rounded-xl flex items-center justify-between text-[11px] text-eztech">
                  <span>
                    ✨ Đã tự động đồng bộ thông tin khách từ <strong>Pancake CRM</strong> (
                    {[
                      phoneLookup.pancake.hoTen,
                      phoneLookup.pancake.nguon,
                      phoneLookup.pancake.ngayContact ? `Contact: ${fmtDateVi(phoneLookup.pancake.ngayContact)}` : '',
                    ]
                      .filter(Boolean)
                      .join(' • ')}
                    )
                  </span>
                </div>
              )}
            </div>
          )}

          {/* PHẦN QUAN TRỌNG NHẤT: ĐIỀN SỐ TIỀN THU ĐƯỢC, LỚP HỌC, LINK NHÓM 1-1 */}
          <div className="p-4 bg-eztech-light/40 rounded-xl border border-eztech-border space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold text-eztech uppercase tracking-wider">
                1. Điền Học Phí, Chương Trình, Lớp Học & Nhóm CS 1-1
              </span>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-4 gap-3">
              <div>
                <label htmlFor="deal-dathu" className="block text-[11px] font-semibold text-emerald-700 mb-1">
                  Số tiền thu được (VNĐ) <span className="text-rose-500">*</span>
                </label>
                <input
                  id="deal-dathu"
                  type="text"
                  autoFocus
                  value={formDaThu ? fmtMoney(formDaThu) : ''}
                  placeholder="VD: 3,500,000"
                  onChange={(e) => handleDaThuChange(parseMoneyInput(e.target.value))}
                  className="w-full px-3 py-2 text-xs font-mono font-bold text-emerald-700 bg-white border border-emerald-400 rounded-lg focus:outline-none focus:ring-2 focus:ring-emerald-500/20"
                />
              </div>

              <div>
                <label htmlFor="deal-phaithu" className="block text-[11px] font-semibold text-amber-700 mb-1">
                  Phải thu KH (Còn nợ)
                </label>
                <input
                  id="deal-phaithu"
                  type="text"
                  disabled={formTrangThai === 'Thu nợ'}
                  value={formPhaiThu ? fmtMoney(formPhaiThu) : ''}
                  placeholder="0"
                  onChange={(e) => handlePhaiThuChange(parseMoneyInput(e.target.value))}
                  className="w-full px-3 py-2 text-xs font-mono font-bold text-amber-700 bg-white border border-amber-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-amber-500/20 disabled:opacity-50"
                />
              </div>

              <div>
                <label htmlFor="deal-tongtien" className="block text-[11px] font-semibold text-navy mb-1">
                  Tổng tiền khoá học
                </label>
                <input
                  id="deal-tongtien"
                  type="text"
                  disabled={formTrangThai === 'Thu nợ'}
                  value={formTongTien ? fmtMoney(formTongTien) : ''}
                  placeholder="0"
                  onChange={(e) => setFormTongTien(parseMoneyInput(e.target.value))}
                  className="w-full px-3 py-2 text-xs font-mono font-bold text-navy bg-white border border-slate-200 rounded-lg focus:outline-none focus:border-eztech disabled:opacity-50"
                />
              </div>

              <div>
                <label htmlFor="deal-trangthai" className="block text-[11px] font-semibold text-navy mb-1">
                  Trạng thái deal
                </label>
                <select
                  id="deal-trangthai"
                  value={formTrangThai}
                  onChange={(e) => handleTrangThaiChange(e.target.value)}
                  className="w-full px-2.5 py-2 text-xs font-semibold bg-white border border-slate-200 rounded-lg text-navy focus:outline-none focus:border-eztech"
                >
                  {statuses.map((st) => (
                    <option key={st} value={st}>{st}</option>
                  ))}
                </select>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label htmlFor="deal-chuongtrinh" className="block text-[11px] font-semibold text-navy mb-1">
                  Chương trình học
                </label>
                <select
                  id="deal-chuongtrinh"
                  value={formChuongTrinh}
                  onChange={(e) => setFormChuongTrinh(e.target.value)}
                  className="w-full px-2.5 py-2 text-xs border border-slate-200 rounded-lg bg-white text-navy font-medium"
                >
                  <option value="">-- Chọn chương trình --</option>
                  {lists.chuongTrinh.map((c) => (
                    <option key={c} value={c}>{c}</option>
                  ))}
                </select>
              </div>

              <div className="sm:col-span-2">
                <label htmlFor="deal-nhomcs" className="block text-[11px] font-semibold text-navy mb-1">
                  Link Nhóm CS 1-1 (Zalo Group / Tên nhóm)
                </label>
                <input
                  id="deal-nhomcs"
                  type="text"
                  value={formNhomCS}
                  onChange={(e) => setFormNhomCS(e.target.value)}
                  placeholder="Dán link nhóm Zalo 1-1 (https://zalo.me/g/...) hoặc tên nhóm..."
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech"
                />
              </div>
            </div>

            {/* Chọn Lớp học (hiển thị cả các mã lớp custom đã thêm) */}
            <div>
              <span className="block text-[11px] font-semibold text-navy mb-1">
                Lớp học (Tự động đồng bộ cho mọi deal cùng SĐT)
              </span>
              <div className="flex flex-wrap items-center gap-1.5 p-2.5 bg-white border border-slate-200 rounded-xl">
                {Array.from(new Set([...lists.lop, ...formLop])).map((cls) => {
                  const active = formLop.includes(cls);
                  return (
                    <button
                      type="button"
                      key={cls}
                      aria-pressed={active}
                      onClick={() => toggleClassInForm(cls)}
                      className={`px-2.5 py-1 rounded-lg text-xs font-mono font-semibold transition-all cursor-pointer ${
                        active
                          ? 'bg-eztech text-white shadow-sm'
                          : 'bg-slate-50 text-slate-600 border border-slate-200 hover:border-eztech'
                      }`}
                    >
                      {cls}
                    </button>
                  );
                })}
                <div className="flex items-center gap-1 ml-auto">
                  <input
                    type="text"
                    aria-label="Thêm mã lớp mới"
                    placeholder="Thêm mã lớp mới..."
                    value={newClassInput}
                    onChange={(e) => setNewClassInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        addCustomClassToForm();
                      }
                    }}
                    className="px-2 py-1 text-xs border border-slate-200 rounded-lg bg-slate-50 text-navy w-36"
                  />
                  <button
                    type="button"
                    onClick={addCustomClassToForm}
                    className="px-2 py-1 text-xs font-semibold bg-navy text-white rounded-lg"
                  >
                    + Thêm
                  </button>
                </div>
              </div>
            </div>
          </div>

          {/* PHẦN 2: THÔNG TIN HỌC VIÊN TỪ BẢNG DEAL WIN & PANCAKE */}
          <div className="space-y-3 pt-1">
            <span className="block text-xs font-bold text-navy uppercase tracking-wider">
              2. Hồ Sơ Học Viên (Từ Bảng Deal Win & Pancake)
            </span>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <label htmlFor="deal-sdt" className="block text-[11px] font-semibold text-navy mb-1">
                  Số điện thoại <span className="text-rose-500">*</span>
                  {lookingUpPhone && <span className="ml-1 text-[10px] text-eztech">(Đang tra cứu...)</span>}
                </label>
                <input
                  id="deal-sdt"
                  type="text"
                  required
                  placeholder="VD: 0987654321"
                  value={formSdt}
                  onChange={(e) => setFormSdt(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-mono font-semibold bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-hoten" className="block text-[11px] font-semibold text-navy mb-1">
                  Họ và tên học viên <span className="text-rose-500">*</span>
                </label>
                <input
                  id="deal-hoten"
                  type="text"
                  required
                  value={formHoTen}
                  onChange={(e) => setFormHoTen(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-semibold bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-email" className="block text-[11px] font-semibold text-navy mb-1">
                  Email học viên
                </label>
                <input
                  id="deal-email"
                  type="text"
                  value={formEmail}
                  onChange={(e) => setFormEmail(e.target.value)}
                  placeholder="email@example.com"
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-ngthu" className="block text-[11px] font-semibold text-navy mb-1">
                  Ngày thu tiền / Đăng ký <span className="text-rose-500">*</span>
                </label>
                <input
                  id="deal-ngthu"
                  type="date"
                  required
                  value={formNgThu}
                  onChange={(e) => setFormNgThu(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-mono bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-ngcontact" className="block text-[11px] font-semibold text-navy mb-1">
                  Ngày contact đầu tiên
                </label>
                <input
                  id="deal-ngcontact"
                  type="date"
                  value={formNgContact}
                  onChange={(e) => setFormNgContact(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-mono bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-ngthuar" className="block text-[11px] font-semibold text-navy mb-1">
                  Ngày thu AR (Công nợ)
                </label>
                <input
                  id="deal-ngthuar"
                  type="date"
                  value={formNgThuAR}
                  onChange={(e) => setFormNgThuAR(e.target.value)}
                  className="w-full px-3 py-2 text-xs font-mono bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-namsinh" className="block text-[11px] font-semibold text-navy mb-1">
                  Năm sinh & Địa chỉ
                </label>
                <div className="flex gap-1.5">
                  <input
                    id="deal-namsinh"
                    type="text"
                    placeholder="Năm sinh"
                    value={formNamSinh}
                    onChange={(e) => setFormNamSinh(e.target.value)}
                    className="w-24 px-2.5 py-2 text-xs font-mono bg-white text-navy border border-slate-200 rounded-lg"
                  />
                  <input
                    type="text"
                    aria-label="Địa chỉ tỉnh thành phố"
                    placeholder="Tỉnh / Thành phố"
                    value={formDiaChi}
                    onChange={(e) => setFormDiaChi(e.target.value)}
                    className="flex-1 px-2.5 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg"
                  />
                </div>
              </div>

              <div>
                <label htmlFor="deal-chucvu" className="block text-[11px] font-semibold text-navy mb-1">
                  Chức vụ / Vị trí công việc
                </label>
                <input
                  id="deal-chucvu"
                  type="text"
                  value={formChucVu}
                  onChange={(e) => setFormChucVu(e.target.value)}
                  placeholder="VD: Kế toán trưởng..."
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-linhvuc" className="block text-[11px] font-semibold text-navy mb-1">
                  Lĩnh vực hoạt động
                </label>
                <input
                  id="deal-linhvuc"
                  type="text"
                  value={formLinhVuc}
                  onChange={(e) => setFormLinhVuc(e.target.value)}
                  placeholder="VD: Thương mại, Sản xuất..."
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>

              <div>
                <label htmlFor="deal-nvcs" className="block text-[11px] font-semibold text-navy mb-1">
                  NV chăm sóc (Sale)
                </label>
                <select
                  id="deal-nvcs"
                  value={formNvCS}
                  onChange={(e) => setFormNvCS(e.target.value)}
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech cursor-pointer"
                >
                  <option value="">-- Chọn nhân viên chăm sóc --</option>
                  {formNvCS && !staffOptions.includes(formNvCS) && (
                    <option value={formNvCS}>{formNvCS}</option>
                  )}
                  {staffOptions.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
                {isPersonalScope && formNvCS && formNvCS.trim().toLowerCase() !== actorName.toLowerCase() && (
                  <p className="mt-1 text-[11px] text-amber-600 font-medium">
                    Sau khi lưu, học viên này sẽ tự động chuyển sang danh sách của <strong>{formNvCS}</strong>.
                  </p>
                )}
              </div>

              <div className="relative" ref={nguonRef}>
                <div className="flex items-center justify-between mb-1">
                  <span className="block text-[11px] font-semibold text-navy">
                    Nguồn khách hàng
                    {formNguon.length > 0 && (
                      <span className="ml-1 text-[10px] font-bold text-eztech">({formNguon.length})</span>
                    )}
                  </span>
                  {formNguon.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setFormNguon([])}
                      className="text-[10px] text-slate-400 hover:text-rose-500 cursor-pointer"
                    >
                      Xoá chọn
                    </button>
                  )}
                </div>

                <div
                  role="button"
                  tabIndex={0}
                  aria-expanded={isNguonDropdownOpen}
                  aria-label="Chọn nguồn khách hàng"
                  onClick={() => setIsNguonDropdownOpen((prev) => !prev)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      setIsNguonDropdownOpen((prev) => !prev);
                    }
                  }}
                  className="w-full min-h-[38px] px-2.5 py-1.5 text-xs border border-slate-200 rounded-lg bg-white text-navy cursor-pointer flex flex-wrap items-center gap-1 hover:border-slate-300 focus:outline-none focus:border-eztech transition-all"
                >
                  {formNguon.length === 0 ? (
                    <span className="text-slate-400 text-xs py-0.5 select-none">
                      -- Chọn nguồn khách hàng --
                    </span>
                  ) : (
                    formNguon.map((s) => (
                      <span
                        key={s}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md text-[11px] font-medium bg-blue-50 text-blue-700 border border-blue-200"
                      >
                        <span className="max-w-[130px] truncate" title={s}>{s}</span>
                        <span
                          role="button"
                          tabIndex={0}
                          aria-label={`Bỏ chọn nguồn ${s}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleNguonInForm(s);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              e.stopPropagation();
                              toggleNguonInForm(s);
                            }
                          }}
                          className="hover:text-rose-600 text-slate-400 font-bold ml-0.5"
                        >
                          ×
                        </span>
                      </span>
                    ))
                  )}
                  <span className="ml-auto text-slate-400 text-[10px] pl-1 select-none">▼</span>
                </div>

                {isNguonDropdownOpen && (
                  <div className="absolute left-0 right-0 top-full mt-1 z-50 bg-white border border-slate-200 rounded-xl shadow-xl p-2 max-h-60 overflow-y-auto">
                    <div className="flex items-center gap-1 mb-2">
                      <input
                        type="text"
                        aria-label="Thêm nguồn khách hàng mới"
                        placeholder="Thêm nguồn mới..."
                        value={newNguonInput}
                        onChange={(e) => setNewNguonInput(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault();
                            addCustomNguonToForm();
                          }
                        }}
                        className="flex-1 px-2 py-1 text-xs border border-slate-200 rounded-lg bg-slate-50 text-navy focus:bg-white focus:outline-none focus:border-eztech"
                      />
                      <button
                        type="button"
                        onClick={addCustomNguonToForm}
                        className="px-2 py-1 text-xs font-semibold bg-navy text-white rounded-lg hover:bg-slate-800 transition-colors"
                      >
                        + Thêm
                      </button>
                    </div>

                    <div className="space-y-0.5">
                      {lists.nguon.length === 0 ? (
                        <div className="text-center py-2 text-xs text-slate-400">Chưa có nguồn trong Danh mục</div>
                      ) : (
                        lists.nguon.map((item) => {
                          const selected = formNguon.includes(item);
                          return (
                            <label
                              key={item}
                              className={`flex items-center gap-2 px-2.5 py-1.5 rounded-lg text-xs cursor-pointer select-none transition-colors ${
                                selected
                                  ? 'bg-blue-50 text-blue-800 font-medium'
                                  : 'hover:bg-slate-50 text-slate-700'
                              }`}
                            >
                              <input
                                type="checkbox"
                                checked={selected}
                                onChange={() => toggleNguonInForm(item)}
                                className="w-3.5 h-3.5 rounded border-slate-300 text-eztech focus:ring-eztech cursor-pointer"
                              />
                              <span className="truncate flex-1">{item}</span>
                            </label>
                          );
                        })
                      )}
                    </div>
                  </div>
                )}
              </div>

              <div>
                <label htmlFor="deal-zalocs" className="block text-[11px] font-semibold text-navy mb-1">
                  Zalo chăm sóc
                </label>
                <select
                  id="deal-zalocs"
                  value={formZaloCS}
                  onChange={(e) => setFormZaloCS(e.target.value)}
                  className="w-full px-2.5 py-2 text-xs border border-slate-200 rounded-lg bg-white text-navy"
                >
                  <option value="">-- Chọn Zalo CS --</option>
                  {lists.zaloCS.map((z) => (
                    <option key={z} value={z}>{z}</option>
                  ))}
                  {formZaloCS && !lists.zaloCS.includes(formZaloCS) && (
                    <option value={formZaloCS}>{formZaloCS}</option>
                  )}
                </select>
              </div>

              <div>
                <div className="flex items-center justify-between mb-1">
                  <label htmlFor="deal-zalo" className="block text-[11px] font-semibold text-navy">
                    Zalo (Link hội thoại Pancake)
                  </label>
                  {toSafeHref(formZalo) && (
                    <a
                      href={toSafeHref(formZalo)!}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-[11px] font-semibold text-eztech hover:underline"
                    >
                      Mở Pancake ↗
                    </a>
                  )}
                </div>
                <input
                  id="deal-zalo"
                  type="text"
                  value={formZalo}
                  onChange={(e) => setFormZalo(e.target.value)}
                  placeholder="https://pancake.vn/..."
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label htmlFor="deal-kyvong" className="block text-[11px] font-semibold text-navy mb-1">
                  Mục đích / Kỳ vọng tham gia khoá học (Từ Form)
                </label>
                <textarea
                  id="deal-kyvong"
                  rows={2}
                  value={formKyVong}
                  onChange={(e) => setFormKyVong(e.target.value)}
                  className="w-full px-3 py-2 text-xs text-navy border border-slate-200 rounded-lg bg-slate-50"
                />
              </div>

              <div>
                <label htmlFor="deal-note" className="block text-[11px] font-semibold text-navy mb-1">
                  Ghi chú nội bộ (Note học phí / Lịch hẹn đóng nợ)
                </label>
                <textarea
                  id="deal-note"
                  rows={2}
                  value={formNote}
                  onChange={(e) => setFormNote(e.target.value)}
                  placeholder="Ghi chú thêm về lịch đóng tiền, ưu đãi học phí..."
                  className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech"
                />
              </div>
            </div>
          </div>

          <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-2">
            <div>
              {editingId && (() => {
                const editingDeal = deals.find((item) => item.id === editingId);
                if (!editingDeal) return null;
                return (
                  <button
                    type="button"
                    disabled={deletingId === editingDeal.id}
                    onClick={() => handleDeleteDeal(editingDeal)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-semibold text-rose-600 bg-rose-50 hover:bg-rose-100 border border-rose-200 rounded-xl transition-colors cursor-pointer disabled:opacity-50"
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                    <span>{deletingId === editingDeal.id ? 'Đang xoá...' : 'Xoá học viên này'}</span>
                  </button>
                );
              })()}
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => setIsModalOpen(false)}
                className="px-4 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-100 rounded-xl"
              >
                Huỷ
              </button>
              <button
                type="button"
                onClick={handleCopyCheckLenh}
                className={`inline-flex items-center gap-1.5 px-4 py-2 text-xs font-semibold rounded-xl border transition-colors cursor-pointer ${
                  copiedCheckLenh
                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                    : 'bg-slate-50 hover:bg-slate-100 text-navy border-slate-200'
                }`}
              >
                <Copy className="w-3.5 h-3.5" />
                <span>{copiedCheckLenh ? 'Đã copy Check lệnh' : 'Copy Check lệnh'}</span>
              </button>
              <button
                type="submit"
                disabled={saving}
                className="px-5 py-2 bg-eztech hover:bg-eztech-hover text-white text-xs font-semibold rounded-xl shadow-sm transition-colors cursor-pointer disabled:opacity-50"
              >
                {saving ? 'Đang lưu lên DB...' : 'Lưu Thông Tin Lên DB'}
              </button>
            </div>
          </div>
        </form>
      </AccessibleModal>

      {/* Modal Cấu Hình Google Sheet Live */}
      <AccessibleModal
        isOpen={showSheetModal}
        onClose={() => setShowSheetModal(false)}
        labelledBy="sheet-live-modal-title"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-xl max-w-lg w-full p-5 space-y-4"
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="w-5 h-5 text-emerald-600" />
            <div>
              <h3 id="sheet-live-modal-title" className="text-sm font-bold text-navy">Google Sheet Live (Apps Script)</h3>
              <p className="text-xs text-slate-500">
                Tự động đồng bộ từng giao dịch khi lưu/sửa/xóa (~1-2s, không tốn egress DB).
              </p>
            </div>
          </div>
          <button
            type="button"
            aria-label="Đóng hộp thoại cấu hình Google Sheet"
            onClick={() => setShowSheetModal(false)}
            className="p-1 text-slate-400 hover:text-slate-600 cursor-pointer"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="bg-slate-50 border border-slate-200 rounded-xl p-3 text-xs text-slate-600 space-y-1">
          <div className="font-semibold text-navy">Cách thiết lập nhanh (1 lần):</div>
          <div>1. Mở Google Sheet muốn đồng bộ → <b>Tiện ích mở rộng → Apps Script</b>.</div>
          <div>
            2. Dán nội dung file <code className="px-1 py-0.5 bg-white border border-slate-200 rounded">scripts/deal_entry_google_sheet.gs</code> vào trình soạn thảo rồi lưu.
          </div>
          <div>
            3. Chọn <b>Triển khai → Tùy chọn triển khai mới → Ứng dụng web</b> (Quyền truy cập: <b>Bất kỳ ai</b>) → Copy URL <code className="px-1 py-0.5 bg-white border border-slate-200 rounded">/exec</code>.
          </div>
        </div>

        <div className="space-y-3">
          <div>
            <label htmlFor="sheet-webhook-url" className="block text-xs font-semibold text-slate-700 mb-1">
              Apps Script Web App URL (<code className="font-normal">.../exec</code>)
            </label>
            <input
              id="sheet-webhook-url"
              type="url"
              placeholder="https://script.google.com/macros/s/.../exec"
              value={sheetCfg.webhook_url}
              onChange={(e) => setSheetCfg((p) => ({ ...p, webhook_url: e.target.value }))}
              className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech"
            />
          </div>

          <div>
            <label htmlFor="sheet-doc-url" className="block text-xs font-semibold text-slate-700 mb-1">
              Link Google Sheet (tùy chọn, để hiện nút Mở Sheet)
            </label>
            <input
              id="sheet-doc-url"
              type="url"
              placeholder="https://docs.google.com/spreadsheets/d/..."
              value={sheetCfg.sheet_url}
              onChange={(e) => setSheetCfg((p) => ({ ...p, sheet_url: e.target.value }))}
              className="w-full px-3 py-2 text-xs bg-white text-navy border border-slate-200 rounded-lg focus:outline-none focus:border-eztech"
            />
          </div>

          <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={sheetCfg.only_students}
              onChange={(e) => setSheetCfg((p) => ({ ...p, only_students: e.target.checked }))}
              className="rounded border-slate-300 text-eztech focus:ring-eztech"
            />
            <span>Chỉ đồng bộ dòng có tag &quot;Đã là học viên&quot;</span>
          </label>

          <label className="flex items-center gap-2 text-xs text-slate-700 cursor-pointer">
            <input
              type="checkbox"
              checked={sheetCfg.auto_sync}
              onChange={(e) => setSheetCfg((p) => ({ ...p, auto_sync: e.target.checked }))}
              className="rounded border-slate-300 text-eztech focus:ring-eztech"
            />
            <span>Tự động đẩy lên Google Sheet ngay khi Lưu / Sửa lớp / Xóa giao dịch</span>
          </label>
        </div>

        {sheetFeedback && (
          <div
            role={sheetFeedback.ok ? 'status' : 'alert'}
            className={`px-3 py-2 rounded-lg text-xs border ${
              sheetFeedback.ok
                ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                : 'bg-rose-50 text-rose-700 border-rose-200'
            }`}
          >
            {sheetFeedback.text}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">
          <button
            type="button"
            onClick={handlePushAllToSheet}
            disabled={pushingSheet || !sheetCfg.webhook_url.trim()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white text-xs font-semibold rounded-lg cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${pushingSheet ? 'animate-spin' : ''}`} />
            <span>{pushingSheet ? 'Đang đẩy...' : 'Đồng bộ toàn bộ lên Sheet'}</span>
          </button>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setShowSheetModal(false)}
              className="px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-100 rounded-lg cursor-pointer"
            >
              Đóng
            </button>
            <button
              type="button"
              onClick={handleSaveSheetCfg}
              disabled={savingSheetCfg}
              className="inline-flex items-center gap-1.5 px-4 py-1.5 bg-eztech hover:bg-eztech-hover disabled:opacity-50 text-white text-xs font-semibold rounded-lg cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{savingSheetCfg ? 'Đang lưu...' : 'Lưu cấu hình'}</span>
            </button>
          </div>
        </div>
      </AccessibleModal>

      {/* Modal Xuất Hoá Đơn (Copy từng ô theo đúng form Thêm deal mới của GAS) */}
      <AccessibleModal
        isOpen={Boolean(invoiceDeal)}
        onClose={() => setInvoiceDeal(null)}
        labelledBy="invoice-prefill-modal-heading"
        contentClassName="bg-white rounded-2xl border border-slate-200 shadow-card-hover w-full max-w-2xl p-5 space-y-4 max-h-[92vh] overflow-y-auto custom-scrollbar"
      >
        {invoiceDeal && (() => {
          const amountNeed = String(invoiceDeal.daThu || invoiceDeal.tongTien || 0);
          const amountPaid = String(invoiceDeal.daThu || 0);
          const dateStr = fmtDateVi(invoiceDeal.ngayThu);
          const gasFields: {
            key: string;
            label: string;
            value: string;
            display?: string;
            hint?: string;
          }[] = [
            { key: 'ngayCK', label: 'Ngày chuyển tiền', value: dateStr === '—' ? '' : dateStr },
            {
              key: 'hinhThuc',
              label: 'Hình thức thu tiền (gợi ý)',
              value: invoiceInfo?.inferred_payment_method || 'TK công ty',
            },
            { key: 'hoTen', label: 'Họ và tên khách', value: invoiceDeal.hoTen || '' },
            { key: 'sdt', label: 'Số điện thoại', value: invoiceDeal.sdt || '' },
            { key: 'nvCS', label: 'Nhân viên chăm sóc', value: invoiceDeal.nvCS || '' },
            {
              key: 'loaiHD',
              label: 'Loại hóa đơn (gợi ý)',
              value: invoiceInfo?.inferred_invoice_type || 'Xuất HĐ cho cá nhân',
            },
            {
              key: 'soTienCanXuat',
              label: 'Số tiền cần xuất (VND)',
              value: amountNeed,
              display: `${fmtMoney(Number(amountNeed))} đ (copy: ${amountNeed})`,
            },
            {
              key: 'soTienDaChuyen',
              label: 'Số tiền đã chuyển (VND)',
              value: amountPaid,
              display: `${fmtMoney(Number(amountPaid))} đ (copy: ${amountPaid})`,
            },
          ];

          return (
            <>
              <div className="flex items-start justify-between gap-3">
                <div className="space-y-0.5 min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-50 border border-amber-200 text-amber-800 text-[10.5px] font-semibold">
                      <Receipt className="w-3 h-3" />
                      Xuất Hoá Đơn (Form GAS)
                    </span>
                    {invoiceDeal.lop?.length > 0 && (
                      <span className="px-2 py-0.5 rounded-md bg-eztech-light text-eztech text-[10.5px] font-semibold">
                        {invoiceDeal.lop.join(', ')}
                      </span>
                    )}
                  </div>
                  <h4 id="invoice-prefill-modal-heading" className="text-sm font-bold text-navy truncate">
                    {invoiceDeal.hoTen} • {invoiceDeal.sdt}
                  </h4>
                  <p className="text-[11px] text-slate-500">
                    Bấm <b>Copy</b> ở từng ô để dán nhanh vào form <b>+ Thêm deal</b> trên trang GAS.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setInvoiceDeal(null)}
                  className="p-1.5 rounded-lg text-slate-400 hover:text-navy hover:bg-slate-100 cursor-pointer shrink-0"
                  aria-label="Đóng"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              {/* Nguồn thông tin xuất hóa đơn tự bóc từ Deal Win & Tin nhắn khách */}
              <div className="rounded-xl border border-amber-200/80 bg-amber-50/45 p-3 space-y-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold text-navy flex items-center gap-1.5">
                    <FileSpreadsheet className="w-3.5 h-3.5 text-amber-600" />
                    Thông tin xuất HĐ từ Form Deal Win &amp; Tin nhắn
                  </span>
                  {invoiceLoading && (
                    <span className="inline-flex items-center gap-1 text-[11px] text-eztech font-medium">
                      <Loader2 className="w-3 h-3 animate-spin" />
                      Đang quét dữ liệu...
                    </span>
                  )}
                </div>

                {invoiceError && (
                  <p className="text-[11px] text-rose-600">{invoiceError}</p>
                )}

                {!invoiceLoading && invoiceInfo && (
                  <div className="space-y-2">
                    {/* Cột Form Deal Win */}
                    {invoiceInfo.deal_win_invoice_fields.length > 0 ? (
                      <div className="bg-white rounded-lg border border-amber-200/70 p-2.5 space-y-1.5">
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11px] font-semibold text-amber-800">
                            Từ Form Deal Win:
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              handleCopyInvoiceField(
                                'dw_raw',
                                invoiceInfo.deal_win_invoice_raw,
                                'Thông tin xuất HĐ (Deal Win)'
                              )
                            }
                            className={`inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10.5px] font-semibold border cursor-pointer ${
                              copiedInvKey === 'dw_raw'
                                ? 'bg-emerald-600 text-white border-emerald-600'
                                : 'bg-amber-50 text-amber-800 border-amber-200 hover:bg-amber-100'
                            }`}
                          >
                            {copiedInvKey === 'dw_raw' ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                            <span>{copiedInvKey === 'dw_raw' ? 'Đã copy' : 'Copy'}</span>
                          </button>
                        </div>
                        <div className="space-y-1 text-xs text-navy">
                          {invoiceInfo.deal_win_invoice_fields.map((f, idx) => (
                            <div key={idx} className="whitespace-pre-wrap break-words">
                              <span className="text-slate-500">{f.label}: </span>
                              <span className="font-medium">{f.value}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div className="text-[11px] text-slate-500 bg-white/70 rounded-lg px-2.5 py-1.5 border border-slate-200/70">
                        Form Deal Win chưa có cột thông tin xuất hóa đơn.
                        {invoiceInfo.email ? ` (Email: ${invoiceInfo.email})` : ''}
                      </div>
                    )}

                    {/* Tin nhắn khách có nhắc MST / Hóa đơn / Gmail */}
                    {invoiceInfo.chat_invoice_snippets.length > 0 ? (
                      <div className="bg-white rounded-lg border border-slate-200 p-2.5 space-y-1.5">
                        <span className="text-[11px] font-semibold text-eztech flex items-center gap-1">
                          <MessageSquare className="w-3 h-3" />
                          Tin nhắn khách nhắc MST / Hóa đơn / Email / CK ({invoiceInfo.chat_invoice_snippets.length}):
                        </span>
                        <div className="max-h-32 overflow-y-auto space-y-1.5 pr-1 custom-scrollbar">
                          {invoiceInfo.chat_invoice_snippets.map((sn, idx) => (
                            <div
                              key={idx}
                              className="flex items-start justify-between gap-2 text-[11px] bg-slate-50 rounded-md px-2 py-1.5 border border-slate-200/70"
                            >
                              <div className="min-w-0">
                                <span className="font-semibold text-slate-500 mr-1.5">[{sn.page_name}]</span>
                                <span className="text-navy break-words">{sn.line}</span>
                              </div>
                              <button
                                type="button"
                                onClick={() => handleCopyInvoiceField(`chat_${idx}`, sn.line, 'Tin nhắn')}
                                className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] font-semibold border cursor-pointer ${
                                  copiedInvKey === `chat_${idx}`
                                    ? 'bg-emerald-600 text-white border-emerald-600'
                                    : 'bg-white text-slate-600 border-slate-200 hover:bg-slate-100'
                                }`}
                              >
                                {copiedInvKey === `chat_${idx}` ? '✓' : 'Copy'}
                              </button>
                            </div>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div className="text-[11px] text-slate-500 bg-white/70 rounded-lg px-2.5 py-1.5 border border-slate-200/70">
                        Chưa thấy tin nhắn nào nhắc MST / hóa đơn / chuyển khoản cho SĐT này.
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Danh sách từng ô chuẩn theo form GAS */}
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                {gasFields.map((field) => {
                  const isDone = copiedInvKey === field.key;
                  return (
                    <div
                      key={field.key}
                      className="flex items-center justify-between gap-2 px-3 py-2 rounded-xl bg-slate-50 border border-slate-200/80"
                    >
                      <div className="min-w-0">
                        <div className="text-[10.5px] font-semibold text-slate-500">{field.label}</div>
                        <div className="text-xs font-semibold text-navy truncate" title={field.value}>
                          {field.display || field.value || '—'}
                        </div>
                      </div>
                      <button
                        type="button"
                        disabled={!field.value}
                        onClick={() => handleCopyInvoiceField(field.key, field.value, field.label)}
                        className={`shrink-0 inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition-colors cursor-pointer disabled:opacity-40 ${
                          isDone
                            ? 'bg-emerald-600 text-white border-emerald-600'
                            : 'bg-white text-navy border-slate-300 hover:bg-eztech-light hover:text-eztech hover:border-eztech'
                        }`}
                      >
                        {isDone ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                        <span>{isDone ? 'Đã copy' : 'Copy'}</span>
                      </button>
                    </div>
                  );
                })}
              </div>

              {/* Note sao kê chuyển khoản / lưu ý đặc biệt */}
              <div className="space-y-1.5">
                <div className="flex items-center justify-between gap-2">
                  <label htmlFor="invoice-note-draft" className="text-xs font-semibold text-navy">
                    Note sao kê chuyển khoản / lưu ý đặc biệt
                  </label>
                  <button
                    type="button"
                    onClick={() => handleCopyInvoiceField('note', invoiceNoteDraft, 'Note sao kê')}
                    className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-semibold border cursor-pointer ${
                      copiedInvKey === 'note'
                        ? 'bg-emerald-600 text-white border-emerald-600'
                        : 'bg-white text-navy border-slate-300 hover:bg-eztech-light hover:text-eztech'
                    }`}
                  >
                    {copiedInvKey === 'note' ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
                    <span>{copiedInvKey === 'note' ? 'Đã copy Note' : 'Copy Note'}</span>
                  </button>
                </div>
                <textarea
                  id="invoice-note-draft"
                  rows={3}
                  value={invoiceNoteDraft}
                  onChange={(e) => setInvoiceNoteDraft(e.target.value)}
                  className="w-full px-3 py-2 text-xs bg-white border border-slate-300 rounded-xl focus:outline-none focus:ring-2 focus:ring-eztech text-navy leading-relaxed custom-scrollbar"
                />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setInvoiceDeal(null)}
                  className="px-3.5 py-2 text-xs font-semibold border border-slate-200 text-slate-600 hover:bg-slate-50 rounded-xl cursor-pointer"
                >
                  Đóng
                </button>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      const summaryText = [
                        `Ngày chuyển tiền: ${dateStr}`,
                        `Hình thức thu tiền: ${invoiceInfo?.inferred_payment_method || 'TK công ty'}`,
                        `Họ và tên khách: ${invoiceDeal.hoTen}`,
                        `Số điện thoại: ${invoiceDeal.sdt}`,
                        `Nhân viên chăm sóc: ${invoiceDeal.nvCS}`,
                        `Loại hóa đơn: ${invoiceInfo?.inferred_invoice_type || 'Xuất HĐ cho cá nhân'}`,
                        `Số tiền cần xuất: ${amountNeed}`,
                        `Số tiền đã chuyển: ${amountPaid}`,
                        `Note: ${invoiceNoteDraft}`,
                      ].join('\n');
                      void handleCopyInvoiceField('all', summaryText, 'Toàn bộ thông tin');
                    }}
                    className={`inline-flex items-center gap-1.5 px-3 py-2 rounded-xl text-xs font-semibold border cursor-pointer ${
                      copiedInvKey === 'all'
                        ? 'bg-emerald-600 text-white border-emerald-600'
                        : 'bg-white text-navy border-slate-200 hover:bg-slate-50'
                    }`}
                  >
                    {copiedInvKey === 'all' ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                    <span>{copiedInvKey === 'all' ? 'Đã copy tất cả' : 'Copy toàn bộ'}</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => window.open(INVOICE_SCRIPT_URL, '_blank', 'noopener,noreferrer')}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold bg-gradient-to-r from-amber-600 to-amber-700 hover:from-amber-700 hover:to-amber-800 text-white shadow-sm cursor-pointer"
                  >
                    <Receipt className="w-3.5 h-3.5" />
                    <span>Mở trang Xuất Hoá Đơn (GAS)</span>
                    <ExternalLink className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            </>
          );
        })()}
      </AccessibleModal>
    </div>
  );
}
