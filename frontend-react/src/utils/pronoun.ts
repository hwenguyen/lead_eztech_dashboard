import type { CustomerPronoun } from '../components/MessageTemplatesDashboard';
import type { RecentConversationMessage } from '../services/api';

const FEMALE_MIDDLE = new Set([
  'thị', 'thi', 'ngọc', 'ngoc', 'bích', 'bich', 'diệu', 'dieu', 'thúy', 'thuy',
  'mỹ', 'my', 'kiều', 'kieu', 'hồng', 'hong', 'thu', 'phương', 'phuong',
]);

const MALE_MIDDLE = new Set([
  'văn', 'van', 'đức', 'duc', 'hữu', 'huu', 'đình', 'dinh', 'mạnh', 'manh',
  'quang', 'tuấn', 'tuan', 'tiến', 'tien', 'trọng', 'trong', 'bá', 'ba',
  'công', 'cong', 'đăng', 'dang', 'viết', 'viet', 'xuân', 'xuan', 'quốc', 'quoc',
]);

const FEMALE_GIVEN = new Set([
  'hương', 'huong', 'mai', 'ngọc', 'ngoc', 'lan', 'hằng', 'hang', 'hà', 'ha',
  'trang', 'thảo', 'thao', 'quỳnh', 'quynh', 'nhi', 'phương', 'phuong', 'linh',
  'nhung', 'yến', 'yen', 'dung', 'hạnh', 'hanh', 'loan', 'trâm', 'tram', 'hiền',
  'hien', 'nga', 'tuyết', 'tuyet', 'hoa', 'liên', 'lien', 'diệu', 'dieu', 'huyền',
  'huyen', 'châu', 'chau', 'vi', 'thủy', 'thuy', 'nhài', 'nhai', 'bích', 'bich',
  'thoa', 'thu', 'vân', 'van', 'uyên', 'uyen', 'oanh', 'mơ', 'mo', 'ly', 'vy',
  'lý', 'thắm', 'tham', 'mỹ', 'my', 'ngân', 'ngan', 'thúy', 'tâm', 'tam', 'nhàn',
  'nhan', 'diễm', 'diem', 'kiều', 'kieu', 'phượng', 'phuong', 'thư', 'thu', 'ánh',
  'anh', 'quyên', 'quyen', 'trinh', 'chi', 'diếp', 'diệp', 'tiên', 'tien', 'na', 'my',
]);

const MALE_GIVEN = new Set([
  'hùng', 'hung', 'dũng', 'dung', 'tuấn', 'tuan', 'hoàng', 'hoang', 'trọng', 'trong',
  'hải', 'hai', 'long', 'quân', 'quan', 'bảo', 'bao', 'thành', 'thanh', 'cường', 'cuong',
  'nam', 'thắng', 'thang', 'sơn', 'son', 'tùng', 'tung', 'phúc', 'phuc', 'tiến', 'tien',
  'trung', 'kiên', 'kien', 'việt', 'viet', 'quang', 'khoa', 'trường', 'truong', 'đăng',
  'dang', 'huy', 'đạt', 'dat', 'khôi', 'khoi', 'bách', 'bach', 'bình', 'binh', 'bắc',
  'bac', 'chí', 'chi', 'hiếu', 'hieu', 'trí', 'tri', 'lâm', 'lam', 'thịnh', 'thinh',
  'khải', 'khai', 'phong', 'phát', 'phat', 'vũ', 'vu', 'hào', 'hao', 'toàn', 'toan',
  'lộc', 'loc', 'tài', 'tai', 'nghĩa', 'nghia', 'hưng', 'hung', 'khang', 'vinh', 'đức', 'duc',
  'thái', 'thai', 'nhật', 'nhat', 'tuệ', 'tue', 'duy', 'kỳ', 'ky', 'quốc', 'quoc',
]);

export interface PronounDetectionResult {
  pronoun: CustomerPronoun;
  reason: string;
}

/**
 * Tự đoán ngôi xưng chuẩn (Anh / Chị / Em / Anh/Chị) dựa trên:
 * 1. Lịch sử tin nhắn khách tự xưng (độ tin cậy cao nhất)
 * 2. Năm sinh (nếu có)
 * 3. Tên đệm & tên gọi tiếng Việt
 */
export function detectCustomerPronoun(opts: {
  name?: string | null;
  birthYear?: string | number | null;
  messages?: RecentConversationMessage[];
}): PronounDetectionResult {
  const { name, birthYear, messages } = opts;
  const parsedYear = birthYear ? parseInt(String(birthYear).replace(/\D/g, ''), 10) : NaN;
  const isVeryYoung = !Number.isNaN(parsedYear) && parsedYear >= 2001 && parsedYear <= 2015;

  // 1. Phân tích tin nhắn của chính khách hàng
  if (messages && messages.length > 0) {
    const custTexts = messages
      .filter((m) => m.is_customer && m.message)
      .map((m) => m.message.toLowerCase())
      .join(' \n ');

    if (custTexts.trim()) {
      const selfChi = /\b(chị|chi)\s+(muốn|hỏi|xem|đăng|đóng|chuyển|đang|làm|cần|gửi|nhờ|học|có|bị|chưa|đã)\b/i.test(custTexts);
      const selfAnh = /\b(anh)\s+(muốn|hỏi|xem|đăng|đóng|chuyển|đang|làm|cần|gửi|nhờ|học|có|bị|chưa|đã)\b/i.test(custTexts);
      const selfEmWithOlderSale =
        /\b(em\s+chào\s+(anh|chị)|chào\s+(anh|chị)|anh\s+ơi|chị\s+ơi)\b/i.test(custTexts) &&
        /\b(cho\s+em|em\s+muốn|em\s+hỏi|em\s+đang|em\s+cần|giúp\s+em)\b/i.test(custTexts);

      if (selfChi && !selfAnh) {
        return { pronoun: 'Chị', reason: 'Khách tự xưng "Chị" trong chat' };
      }
      if (selfAnh && !selfChi) {
        return { pronoun: 'Anh', reason: 'Khách tự xưng "Anh" trong chat' };
      }
      if (selfEmWithOlderSale && isVeryYoung) {
        return { pronoun: 'Em', reason: `Khách tự xưng "Em" & SN ${parsedYear}` };
      }
      if (selfEmWithOlderSale) {
        return { pronoun: 'Em', reason: 'Khách tự xưng "Em" trong chat' };
      }
    }
  }

  // 2. Nếu rất trẻ theo năm sinh (>= 2002) -> ưu tiên "Em"
  if (isVeryYoung && parsedYear >= 2002) {
    return { pronoun: 'Em', reason: `Năm sinh ${parsedYear}` };
  }

  // 3. Phân tích họ tên tiếng Việt
  const cleanName = (name || '').trim();
  if (cleanName && cleanName !== 'Khách hàng chưa đặt tên' && cleanName !== '(Khách hàng)') {
    const words = cleanName
      .toLowerCase()
      .split(/[\s_\-.,()]+/)
      .map((w) => w.trim())
      .filter(Boolean);

    if (words.length >= 2) {
      const middle = words[words.length - 2];
      if (FEMALE_MIDDLE.has(middle)) {
        return { pronoun: 'Chị', reason: `Theo tên đệm "${middle}"` };
      }
      if (MALE_MIDDLE.has(middle)) {
        return { pronoun: 'Anh', reason: `Theo tên đệm "${middle}"` };
      }
    }

    if (words.length >= 1) {
      const given = words[words.length - 1];
      // Bỏ qua các tên trung tính dễ nhầm (vd "anh" khi không có tên đệm)
      if (given !== 'anh' && given !== 'minh' && given !== 'khánh' && given !== 'khanh' && given !== 'dung') {
        if (FEMALE_GIVEN.has(given) && !MALE_GIVEN.has(given)) {
          return { pronoun: 'Chị', reason: `Theo tên "${given}"` };
        }
        if (MALE_GIVEN.has(given) && !FEMALE_GIVEN.has(given)) {
          return { pronoun: 'Anh', reason: `Theo tên "${given}"` };
        }
      }
      if (given === 'dung' && words.length >= 2) {
        const prev = words[words.length - 2];
        if (['thùy', 'thuy', 'kim', 'ngọc', 'ngoc', 'mỹ', 'my', 'phương', 'phuong', 'thị', 'thi'].includes(prev)) {
          return { pronoun: 'Chị', reason: `Theo tên "${prev} ${given}"` };
        }
      }
    }
  }

  return { pronoun: 'Anh/Chị', reason: 'Mặc định trung tính' };
}
