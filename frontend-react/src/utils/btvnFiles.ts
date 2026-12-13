export interface SelectedEntry {
  file: File;
  relPath: string;
}

export const MAX_GROUPS_PER_BATCH = 5;
export const MAX_BYTES_PER_BATCH = 20 * 1024 * 1024; // 20MB/lô tránh vượt giới hạn proxy/timeout

const RAW_API_URL = ((import.meta as any).env?.VITE_API_URL || 'http://localhost:8000/api').replace(/\/$/, '');
export const BTVN_API_BASE = RAW_API_URL.endsWith('/api') ? RAW_API_URL : `${RAW_API_URL}/api`;

export function isValidBtvnPath(relPath: string): boolean {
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

export function getSubmissionGroupKey(relPath: string): string {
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

export function groupEntriesIntoSubmissions(entries: SelectedEntry[]): SelectedEntry[][] {
  const map = new Map<string, SelectedEntry[]>();
  for (const entry of entries) {
    const key = getSubmissionGroupKey(entry.relPath);
    const list = map.get(key);
    if (list) list.push(entry);
    else map.set(key, [entry]);
  }
  return Array.from(map.values());
}

export function chunkSubmissions(
  groups: SelectedEntry[][],
  maxGroups = MAX_GROUPS_PER_BATCH,
  maxBytes = MAX_BYTES_PER_BATCH
): { files: SelectedEntry[]; groupCount: number }[] {
  const batches: { files: SelectedEntry[]; groupCount: number }[] = [];
  let curFiles: SelectedEntry[] = [];
  let curBytes = 0;
  let curGroups = 0;

  for (const group of groups) {
    const groupBytes = group.reduce((sum, e) => sum + e.file.size, 0);
    if (curGroups > 0 && (curGroups >= maxGroups || curBytes + groupBytes > maxBytes)) {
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

/**
 * Loại bỏ 1 lớp thư mục gốc chung khi user chọn nguyên folder đáp án BTCK
 * (không cắt nếu thư mục gốc chính là .Dataset / .SemanticModel).
 */
export function stripCommonTopFolder(entries: SelectedEntry[]): SelectedEntry[] {
  if (entries.length === 0) return entries;
  const split = entries.map((e) => e.relPath.replace(/\\/g, '/').replace(/^\/+/, '').split('/').filter(Boolean));
  if (split.every((parts) => parts.length >= 2)) {
    const firstRoot = split[0][0];
    const rootLow = firstRoot.toLowerCase();
    const isPbipRoot = rootLow.endsWith('.dataset') || rootLow.endsWith('.semanticmodel');
    if (!isPbipRoot && split.every((parts) => parts[0] === firstRoot)) {
      return entries.map((e, idx) => ({
        file: e.file,
        relPath: split[idx].slice(1).join('/'),
      }));
    }
  }
  return entries.map((e, idx) => ({
    file: e.file,
    relPath: split[idx].join('/'),
  }));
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

export async function extractEntriesFromDataTransfer(dt: DataTransfer): Promise<SelectedEntry[]> {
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
