"""
Bot Telegram báo Lịch học / Lịch thi / Học phí từ cổng sinh viên Thủy Lợi (sinhvien1.tlu.edu.vn).

Gọi thẳng API của web trường (đúng các request mà trang web tự gọi), không cần trình duyệt:
mỗi lần chạy chỉ vài giây.

Chạy bởi GitHub Actions mỗi ngày (xem .github/workflows/run_bot.yml):
    python bot_telegram.py         Tự chọn: thứ Hai gửi thêm tổng quan cả tuần.
    python bot_telegram.py tuan    Ép gửi bản thứ Hai (tổng quan tuần + nhắc học phí).
    python bot_telegram.py ngay    Ép gửi bản ngày thường.
    python bot_telegram.py lenh    Nghe lệnh Telegram và trả lời (/tracuudiem: điểm + GPA,
                                   /lichthi: lịch thi sắp tới, /hocphi: học phí còn phải đóng).
    python bot_telegram.py lenh 60 Trả lời các lệnh đang chờ, nghe thêm 60 giây rồi thoát.
    python bot_telegram.py chay tracuudiem
                                   Trả lời ngay 1 lệnh (Cloudflare Worker nhận lệnh qua webhook rồi
                                   gọi workflow tra_cuu_diem.yml chạy cách này, xem worker/).
Tham số thứ hai (tùy chọn) chọn NGÀY ĐƯỢC BÁO:
    auto (mặc định)   chạy từ 12h trưa trở đi -> báo lịch NGÀY MAI; chạy buổi sáng -> báo lịch HÔM NAY.
    homnay / ngaymai  ép báo hôm nay / ngày mai.
Nhờ vậy muốn đổi giờ gửi chỉ cần sửa dòng cron, bot tự báo đúng ngày.
(Web trường đóng lúc rạng sáng nên nên chạy buổi tối hôm trước.)

Mỗi lần chạy bot gửi (với "ngày được báo" là hôm nay hoặc ngày mai như trên):
    - 🖼️ Ảnh thời khóa biểu cả tuần dạng bảng (cột Thứ Hai..Chủ Nhật, hàng Tiết 1..15),
      cột hôm nay được tô nổi.
    - Lịch học hôm nay (hoặc báo nghỉ), kèm môn thi hôm nay nếu có.
    - 🚨 Lịch thi MỚI / THAY ĐỔI ngay khi trường đăng.
    - ⏰ Nhắc trước 1 ngày khi ngày mai có thi.
    - 💰 Học phí: báo khi số tiền còn phải đóng thay đổi; thứ Hai nhắc lại nếu còn nợ.
    - Thứ Hai: thêm danh sách các môn thi sắp tới (và lịch tuần dạng chữ nếu không vẽ được ảnh).

Biến môi trường cần có:
    TELE_BOT_TOKEN, TELE_CHAT_ID, MSV, PASS_TRUONG
Tùy chọn:
    BOT_STATE_DIR   thư mục lưu trạng thái giữa các lần chạy (mặc định .bot_state)
    TLU_BASE_URL    đổi địa chỉ web (dùng khi test)
    TLU_LOGIN_URL   đổi địa chỉ đăng nhập (mặc định = TLU_BASE_URL)
"""

import io
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests


# =========================================================
# CẤU HÌNH
# =========================================================

BASE_URL = os.environ.get("TLU_BASE_URL", "https://sinhvien1.tlu.edu.vn").rstrip("/")
API = f"{BASE_URL}/education"
# Địa chỉ đăng nhập tách riêng (vd: TLU_LOGIN_URL=https://sv.tlu.edu.vn). Lưu ý: sv.tlu.edu.vn
# đăng nhập bằng form + mã captcha, KHÔNG có API /education/oauth/token (trả 404).
LOGIN_URL = os.environ.get("TLU_LOGIN_URL", BASE_URL).rstrip("/")

# Lấy từ tab Network (F12) của trang web trường.
API_DANG_NHAP = f"{LOGIN_URL}/education/oauth/token"
API_HOC_KY = f"{API}/api/semester/semester_info"
API_LICH_HOC = f"{API}/api/StudentCourseSubject/studentLoginUser/{{hk}}"
API_DS_HOC_KY = f"{API}/api/semester/1/100"
API_DOT = f"{API}/api/registerperiod/find/{{hk}}"
API_LICH_THI = f"{API}/api/semestersubjectexamroom/getListRoomByStudentByLoginUser/{{hk}}/{{dot}}/{{lan}}"
API_HOC_PHI = f"{API}/api/student/viewstudentpayablebyLoginUser"
API_DIEM = f"{API}/api/studentsubjectmark/getListStudentMarkBySemesterByLoginUser/0"   # 0 = mọi học kỳ
API_TONG_KET = f"{API}/api/studentsummarymark/getbystudent"                           # GPA web trường tính

# client_id / client_secret là mã CHUNG của web trường (ai đăng nhập cũng gửi y hệt),
# không phải thông tin bí mật của bạn.
OAUTH_CLIENT = {"client_id": "education_client", "client_secret": "password"}

try:
    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except ZoneInfoNotFoundError:
    VN_TZ = timezone(timedelta(hours=7))
TIMEOUT_API = 30            # giây
MAX_RETRY_API = 5           # web trường hay lỗi 502/timeout vài chục giây -> thử lại lâu hơn
MAX_RETRY_TELEGRAM = 3
LAN_THI = (1, 2, 3)         # lần 1 (thi chính), lần 2-3 (thi lại)
# Học kỳ còn liên quan tới lịch thi: đã bắt đầu (hoặc bắt đầu trong 30 ngày tới)
# và kết thúc chưa quá 60 ngày (trường hay xếp thi sau khi học kỳ kết thúc).
THI_TRUOC_HK_NGAY = 30
THI_SAU_HK_NGAY = 60
SO_LUONG_SONG_SONG = 6

STATE_DIR = Path(os.environ.get("BOT_STATE_DIR", ".bot_state"))
STATE_FILE = STATE_DIR / "state.json"

GIO_BAO_NGAY_MAI = 12       # chạy từ giờ này (giờ VN) trở đi thì báo lịch của ngày mai
TEN_THU = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")

# Giờ các tiết học của trường (hàng của bảng thời khóa biểu).
GIO_TIET = (
    ("07:00", "07:50"), ("07:55", "08:45"), ("08:50", "09:40"), ("09:45", "10:35"), ("10:40", "11:30"),
    ("11:35", "12:25"), ("12:55", "13:45"), ("13:50", "14:40"), ("14:45", "15:35"), ("15:40", "16:30"),
    ("16:35", "17:25"), ("17:30", "18:20"), ("18:50", "19:40"), ("19:45", "20:35"), ("20:40", "21:30"),
)
# Font có dấu tiếng Việt: ưu tiên font kèm trong repo (thư mục fonts/), sau đó font của máy.
THU_MUC_FONT = (Path(__file__).resolve().parent / "fonts", Path("/usr/share/fonts/truetype/dejavu"))


class LoiDangNhap(Exception):
    """Sai tài khoản/mật khẩu: không thử lại để tránh bị khóa tài khoản."""


# =========================================================
# TIỆN ÍCH
# =========================================================

def log(msg=""):
    print(msg, flush=True)


def hom_nay():
    return datetime.now(VN_TZ).date()


def ngan_gon(loi):
    dong = str(loi).strip().splitlines()
    return dong[0] if dong else type(loi).__name__


def ms_sang_ngay(ms):
    return datetime.fromtimestamp(ms / 1000, VN_TZ).date()


def tien(so):
    """9180000.0 -> '9.180.000'"""
    return f"{int(round(so or 0)):,}".replace(",", ".")


def link_lan_chay():
    """Link tới lần chạy GitHub Actions hiện tại (nếu có)."""
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return ""


# =========================================================
# SSL: BỔ SUNG CHỨNG CHỈ TRUNG GIAN MÀ MÁY CHỦ TRƯỜNG GỬI THIẾU
# =========================================================
#
# Máy chủ web trường không gửi kèm chứng chỉ trung gian (intermediate certificate).
# Trình duyệt tự tải mắt xích còn thiếu nên vẫn vào được web, còn Python thì báo
# CERTIFICATE_VERIFY_FAILED. Thay vì TẮT kiểm tra SSL (nguy hiểm: mật khẩu đi qua kết nối
# không xác minh), bot làm giống trình duyệt:
#   1. Đọc chứng chỉ công khai của máy chủ (không gửi dữ liệu gì qua kết nối này).
#   2. Lấy địa chỉ tải chứng chỉ trung gian ghi sẵn trong đó (mục "CA Issuers"), tải về.
#   3. Ghép với bộ chứng chỉ gốc tin cậy (certifi) rồi XÁC MINH ĐẦY ĐỦ như bình thường.
# Chứng chỉ tải về không thể giả mạo được: nó vẫn phải được chứng chỉ gốc tin cậy ký.

CA_BUNDLE = STATE_DIR / "ca_bundle.pem"


def _doc_chung_chi(data):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import pkcs7
    for nap in (x509.load_der_x509_certificate, x509.load_pem_x509_certificate):
        try:
            return [nap(data)]
        except ValueError:
            pass
    for nap in (pkcs7.load_der_pkcs7_certificates, pkcs7.load_pem_pkcs7_certificates):
        try:
            return list(nap(data))
        except ValueError:
            pass
    raise ValueError("Không đọc được chứng chỉ tải về")


def tao_ca_bundle(host, port=443):
    import socket
    import ssl
    import certifi
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE        # CHỈ để đọc chứng chỉ công khai, không gửi gì
    with socket.create_connection((host, port), timeout=TIMEOUT_API) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            la = cert = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))

    them = []
    for _ in range(4):                     # đi ngược chuỗi chứng chỉ tới gốc
        try:
            aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
        except x509.ExtensionNotFound:
            break
        urls = [d.access_location.value for d in aia
                if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
        if not urls:
            break
        cha = _doc_chung_chi(requests.get(urls[0], timeout=TIMEOUT_API).content)[0]
        them.append(cha)
        if cha.issuer == cha.subject:      # đã tới chứng chỉ gốc
            break
        cert = cha
    if not them:
        raise RuntimeError("Chứng chỉ web trường không ghi nơi tải chứng chỉ trung gian.")

    # XÁC MINH trước khi tin: chuỗi lá -> trung gian phải được một chứng chỉ GỐC TIN CẬY ký
    # và đúng tên miền. Bắt buộc, vì Python 3.13 coi mọi chứng chỉ trong bộ tin cậy là "gốc"
    # (partial chain): nếu thêm bừa chứng chỉ tải về, kẻ giả mạo có thể tự làm trung gian.
    goc = Path(certifi.where()).read_bytes()
    chuoi = _xac_minh_chuoi(host, la, them, goc)
    trung_gian = chuoi[1:-1]               # bỏ chứng chỉ lá và chứng chỉ gốc (đã có sẵn)

    # Mỗi máy chủ (sinhvien1, sv...) lưu chứng chỉ trung gian riêng, rồi ghép tất cả vào 1 bộ.
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"ca_them_{host}.pem").write_bytes(b"".join(c.public_bytes(Encoding.PEM) for c in trung_gian))
    CA_BUNDLE.write_bytes(goc + b"\n" + b"".join(p.read_bytes() for p in sorted(STATE_DIR.glob("ca_them_*.pem"))))
    log(f"🔐 Đã xác minh và bổ sung {len(trung_gian)} chứng chỉ trung gian cho {host}")
    return str(CA_BUNDLE)


def _xac_minh_chuoi(host, la, trung_gian, goc_pem):
    """Xác minh đầy đủ (chữ ký, hạn dùng, tên miền) bằng bộ gốc tin cậy. Sai -> raise."""
    import ipaddress
    from cryptography import x509
    from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

    try:
        ten = x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        ten = x509.DNSName(host)
    kho = Store(x509.load_pem_x509_certificates(goc_pem))
    try:
        return PolicyBuilder().store(kho).build_server_verifier(ten).verify(la, trung_gian)
    except VerificationError as e:
        raise RuntimeError(f"Chứng chỉ tải về KHÔNG hợp lệ, từ chối kết nối: {e}")


# =========================================================
# API WEB TRƯỜNG
# =========================================================

class TluApi:
    def __init__(self, msv, password):
        self.msv = msv
        self.password = password
        self.s = requests.Session()
        self.s.headers["Accept"] = "application/json"
        self._da_sua_ssl = set()           # các máy chủ đã bổ sung chứng chỉ trong lần chạy này
        if CA_BUNDLE.exists():             # bộ chứng chỉ đã bổ sung từ lần chạy trước
            self.s.verify = str(CA_BUNDLE)

    def _sua_ssl(self, url):
        """Gặp lỗi chứng chỉ: bổ sung chứng chỉ trung gian (mỗi máy chủ 1 lần mỗi lần chạy)."""
        u = urlparse(url)
        if u.hostname in self._da_sua_ssl:
            return False
        self._da_sua_ssl.add(u.hostname)
        try:
            self.s.verify = tao_ca_bundle(u.hostname, u.port or 443)
            self.s.close()                 # bỏ kết nối cũ để chắc chắn dùng bộ chứng chỉ mới
            return True
        except Exception as e:
            log(f"⚠️ Không bổ sung được chứng chỉ: {ngan_gon(e)}")
            return False

    def _goi(self, method, url, **kw):
        """Gọi API, tự thử lại khi lỗi mạng hoặc máy chủ trường lỗi (5xx)."""
        loi = None
        i = 0
        while i < MAX_RETRY_API:
            i += 1
            try:
                # Truyền verify trực tiếp: requests có lỗi đã biết là biến môi trường
                # REQUESTS_CA_BUNDLE ghi đè session.verify.
                r = self.s.request(method, url, timeout=TIMEOUT_API, verify=self.s.verify, **kw)
                if r.status_code < 500:
                    return r
                loi = f"HTTP {r.status_code}"
                # Ghi thêm máy chủ nào trả lỗi + vài chữ đầu trang lỗi để dễ biết web trường sập hay chặn.
                than = " ".join(r.text.split())[:150]
                log(f"   ↳ {r.request.method} {url} | server={r.headers.get('Server', '?')} | {than}")
            except requests.exceptions.SSLError as e:
                loi = e
                if self._sua_ssl(url):
                    i -= 1                 # thử lại ngay, không tính là 1 lần lỗi
                    continue
            except requests.RequestException as e:
                loi = e
            log(f"⚠️ API lỗi ({i}/{MAX_RETRY_API}): {ngan_gon(loi)}")
            if i < MAX_RETRY_API:
                time.sleep(5 * i)      # 5, 10, 15, 20 giây
        raise RuntimeError(f"Không gọi được API web trường: {ngan_gon(loi)}")

    def dang_nhap(self):
        r = self._goi("POST", API_DANG_NHAP, data={
            **OAUTH_CLIENT,
            "grant_type": "password",
            "username": self.msv,
            "password": self.password,
        })
        if r.status_code in (400, 401):     # OAuth trả invalid_grant khi sai mật khẩu
            raise LoiDangNhap("Sai MSV hoặc mật khẩu.")
        r.raise_for_status()
        token = r.json().get("access_token")
        if not token:
            raise RuntimeError("API đăng nhập không trả về token.")
        self.s.headers["Authorization"] = f"Bearer {token}"

    def get(self, url):
        r = self._goi("GET", url)
        r.raise_for_status()
        return r.json()


# =========================================================
# LỊCH HỌC
# =========================================================

def nhom_thuc_hanh(ten_lop):
    """'Lập trình mạng-5-26 (66ANM2 (THM 1))' -> 'THM 1'."""
    m = re.search(r"\b(TH[A-ZĐ]*\s*\d+)\b", ten_lop or "")
    return m.group(1) if m else ""


def tach_buoi_hoc(cac_mon):
    """
    JSON môn học -> danh sách khung giờ học, mỗi phần tử:
        thu (0 = thứ Hai .. 6 = Chủ nhật), tu/den (ngày ISO), bat_dau/ket_thuc ("12:55"),
        tiet ("7-9"), mon, phong, gv, nhom ("THM 1" nếu là buổi thực hành)
    weekIndex của trường: 2 = Thứ Hai ... 7 = Thứ Bảy, 8 = Chủ nhật.
    """
    buoi = []
    for mon in cac_mon or []:
        lop = mon.get("courseSubject") or {}
        ten = mon.get("subjectName") or "?"
        gv_lop = (lop.get("teacher") or {}).get("displayName")
        nhom = nhom_thuc_hanh(lop.get("displayName") or mon.get("subjectCode"))
        for tkb in lop.get("timetables") or []:
            try:
                thu = int(tkb["weekIndex"]) - 2
                tu, den = ms_sang_ngay(tkb["startDate"]), ms_sang_ngay(tkb["endDate"])
            except (KeyError, TypeError, ValueError):
                continue
            if not 0 <= thu <= 6:
                continue
            dau = tkb.get("startHour") or {}
            cuoi = tkb.get("endHour") or {}
            phong = (tkb.get("roomName") or (tkb.get("room") or {}).get("name") or "").strip(" `'")
            gv = (tkb.get("teacher") or {}).get("displayName") or tkb.get("teacherName") or gv_lop
            tiet = "-".join(str(x) for x in (dau.get("indexNumber"), cuoi.get("indexNumber")) if x)
            buoi.append({
                "thu": thu, "tu": tu.isoformat(), "den": den.isoformat(),
                "bat_dau": dau.get("startString") or "", "ket_thuc": cuoi.get("endString") or "",
                "tiet": tiet, "mon": ten, "phong": phong, "gv": gv or "", "nhom": nhom,
            })
    return buoi


def buoi_trong_ngay(buoi, ngay):
    iso = ngay.isoformat()
    ket_qua, da_co = [], set()
    for b in sorted(buoi, key=lambda b: (b["bat_dau"], b["mon"])):
        if b["thu"] == ngay.weekday() and b["tu"] <= iso <= b["den"]:
            khoa = (b["bat_dau"], b["mon"], b["phong"])
            if khoa not in da_co:
                da_co.add(khoa)
                ket_qua.append(b)
    return ket_qua


def _ten_mon(b):
    return f"{b['mon']} (thực hành {b['nhom']})" if b.get("nhom") else b["mon"]


# =========================================================
# LỊCH THI
# =========================================================

def _ngay_thi(phong_thi):
    """Ưu tiên chuỗi ngày mà web hiển thị (dd/mm/yyyy); không có thì dùng timestamp."""
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", phong_thi.get("examDateString") or "")
    if m:
        d, thang, nam = map(int, m.groups())
        try:
            return datetime(nam, thang, d).date()
        except ValueError:
            pass
    try:
        return ms_sang_ngay(phong_thi["examDate"]) if phong_thi.get("examDate") else None
    except (TypeError, ValueError, OSError):
        return None


def tach_lich_thi(ds, nguon):
    """
    JSON lịch thi -> danh sách môn thi gọn.
    KHÔNG bỏ môn nào: không đọc được ngày thì để ngay = "" và vẫn báo ("chưa rõ ngày").
    `nguon` = "hk|đợt|lần" để nhận ra cùng một môn khi phòng/giờ thay đổi.
    """
    ket_qua = []
    for e in ds or []:
        p = e.get("examRoom") or {}
        ngay = _ngay_thi(p)
        gio = p.get("examHour") or {}
        mon_hoc = (p.get("semesterSubjectExam") or {}).get("subject") or {}
        mon = mon_hoc.get("subjectName") or e.get("subjectName") or "Môn thi (chưa rõ tên)"
        ket_qua.append({
            "id": f"{nguon}|{mon_hoc.get('subjectCode') or mon}",
            "nguon": nguon,
            "lan": int(nguon.rsplit("|", 1)[-1]),
            "ngay": ngay.isoformat() if ngay else "",
            "ngay_web": (p.get("examDateString") or "").strip(),
            "bat_dau": gio.get("startString") or "",
            "ket_thuc": gio.get("endString") or "",
            "ca": gio.get("name") or "",
            "mon": mon,
            "sbd": str(e.get("examCode") or ""),
            "phong": ((p.get("room") or {}).get("name") or "").strip(),
            "dot": e.get("examPeriodCode") or "",
        })
    return ket_qua


def _d(t):
    return datetime.fromisoformat(t["ngay"]).date() if t["ngay"] else None


def con_lien_quan(t, ngay):
    """Môn chưa thi (hoặc chưa rõ ngày thì vẫn giữ để không bỏ sót)."""
    return not t["ngay"] or t["ngay"] >= ngay.isoformat()


def _gio(t):
    return f"{t['bat_dau']}–{t['ket_thuc']}" if t["bat_dau"] else (t["ca"] or "chưa rõ giờ")


def _ngay_hien_thi(t):
    if t["ngay"]:
        return f"{TEN_THU[_d(t).weekday()]} {_d(t):%d/%m/%Y}"
    return f"chưa rõ ngày ({t['ngay_web']}) - xem trên web" if t["ngay_web"] else "chưa rõ ngày - xem trên web"


def _ten_thi(t):
    return f"{t['mon']} (thi lại lần {t['lan']})" if t.get("lan", 1) > 1 else t["mon"]


def dong_thi(t, kem_ngay=True, thay_doi=()):
    phan = [f"📝 {_ten_thi(t)}"]
    phan += [f"⚠️ {x}" for x in thay_doi]          # vd "⚠️ Phòng: 301-A2 → 205-A2"
    phan.append((f"🗓️ {_ngay_hien_thi(t)} · " if kem_ngay else "🕐 ") + _gio(t))
    chi_tiet = " · ".join(x for x in (f"📍 {t['phong']}" if t["phong"] else "",
                                     f"SBD {t['sbd']}" if t["sbd"] else "") if x)
    if chi_tiet:
        phan.append(chi_tiet)
    return "\n".join(phan)


_TRUONG_SO_SANH = (("ngay", "Ngày", _ngay_hien_thi), ("bat_dau", "Giờ", _gio),
                   ("phong", "Phòng", lambda t: t["phong"] or "?"), ("sbd", "SBD", lambda t: t["sbd"] or "?"))


def so_sanh_thi(cu, moi):
    """Các dòng mô tả thay đổi, vd 'Phòng: 301-A2 → 205-A2'."""
    return [f"{ten}: {hien(cu)} → {hien(moi)}" for k, ten, hien in _TRUONG_SO_SANH if cu.get(k) != moi.get(k)]


# =========================================================
# HỌC PHÍ
# =========================================================

def tach_hoc_phi(js):
    con_no = js.get("differenceAmount")
    if con_no is None:
        con_no = js.get("totalReceiveAbleNotComplete") or 0
    return {
        "phai_dong": js.get("totalReceiveAble") or 0,
        "da_dong": js.get("totalReceived") or 0,
        "con_no": con_no,
        "chi_tiet": [
            (x.get("note") or "Khoản chưa đóng", x.get("amountAfterBalance") or x.get("amount") or 0)
            for x in js.get("receiveAbleNotCompleteDtos") or []
        ],
    }


def tin_hoc_phi(hp, tieu_de):
    dong = [tieu_de,
            f"Phải đóng: {tien(hp['phai_dong'])}đ · Đã đóng: {tien(hp['da_dong'])}đ",
            f"👉 Còn phải đóng: {tien(hp['con_no'])}đ"]
    dong += [f"  • {ten}: {tien(so)}đ" for ten, so in hp["chi_tiet"]]
    return "\n".join(dong)


# =========================================================
# ĐIỂM (lệnh /tracuudiem)
# =========================================================

DIEM_CHU_HE_4 = {"A": 4.0, "B+": 3.5, "B": 3.0, "C+": 2.5, "C": 2.0, "D+": 1.5, "D": 1.0, "F": 0.0}
GIOI_HAN_TIN = 4000         # Telegram cho tối đa 4096 ký tự / tin


def _so(x):
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def _d10(x):
    """7.5 -> '7.5', 8.0 -> '8', None -> '–'"""
    return "–" if x is None else f"{x:.2f}".rstrip("0").rstrip(".")


def tach_diem(ds):
    """
    JSON điểm từng môn -> danh sách gọn, mỗi phần tử:
        ma, mon, tc (tín chỉ), tinh_gpa, qt (điểm quá trình), thi (điểm thi), tk (tổng kết hệ 10),
        chu (điểm chữ), he4, lan_hoc, lan_thi, hk (tên học kỳ), hk_thu_tu (để sắp xếp)
    """
    ket_qua = []
    for x in ds or []:
        if not isinstance(x, dict):
            continue
        mon = x.get("subject") or {}
        hk = x.get("semester") or {}
        chu = (x.get("charMark") or "").strip().upper()
        he4 = _so(x.get("mark4"))
        if he4 is None and chu in DIEM_CHU_HE_4:
            he4 = DIEM_CHU_HE_4[chu]
        ket_qua.append({
            "ma": mon.get("subjectCode") or x.get("subjectCode") or "",
            "mon": mon.get("subjectName") or x.get("subjectName") or "?",
            "tc": int(_so(mon.get("numberOfCredit")) or 0),
            # GDTC, GDQP... có isCalculateMark = false: không tính vào GPA
            "tinh_gpa": mon.get("isCalculateMark") is not False,
            "qt": _so(x.get("markQT")),
            "thi": _so(x.get("markTHI")),
            "tk": _so(x.get("mark")),
            "chu": chu,
            "he4": he4 if chu else None,          # chưa có điểm chữ = chưa có điểm chính thức
            "lan_hoc": x.get("studyTime"),
            "lan_thi": x.get("examRound"),
            "hk": hk.get("semesterName") or hk.get("semesterCode") or "Chưa rõ học kỳ",
            "hk_thu_tu": (hk.get("startDate") or 0, hk.get("id") or 0, hk.get("semesterCode") or ""),
        })
    return ket_qua


def gpa(cac_mon):
    """(GPA hệ 4, số tín chỉ) của các môn có điểm và được tính GPA. Không có môn nào -> (None, 0)."""
    tinh = [m for m in cac_mon if m["he4"] is not None and m["tinh_gpa"] and m["tc"] > 0]
    tc = sum(m["tc"] for m in tinh)
    return (sum(m["he4"] * m["tc"] for m in tinh) / tc, tc) if tc else (None, 0)


def gpa_tich_luy(diem):
    """Mỗi môn lấy lần điểm cao nhất (học lại/thi lại), bỏ môn F (chưa tích lũy)."""
    tot_nhat = {}
    for m in diem:
        if m["he4"] is None:
            continue
        khoa = m["ma"] or m["mon"]
        if khoa not in tot_nhat or m["he4"] > tot_nhat[khoa]["he4"]:
            tot_nhat[khoa] = m
    return gpa([m for m in tot_nhat.values() if m["chu"] != "F"])


def _dong_mon(m):
    ten = m["mon"]
    if m["lan_hoc"] and int(m["lan_hoc"]) > 1:
        ten += f" (học lại lần {m['lan_hoc']})"
    elif m["lan_thi"] and int(m["lan_thi"]) > 1:
        ten += f" (thi lại lần {m['lan_thi']})"
    dau = f"• {ten} · {m['tc']}TC" + ("" if m["tinh_gpa"] else " · không tính GPA")
    if m["chu"]:
        ket = f"→ {_d10(m['tk'])} · {m['chu']}" + (f" ({_d10(m['he4'])})" if m["he4"] is not None else "")
    else:
        ket = "→ chưa có điểm tổng kết"
    return f"{dau}\n   QT {_d10(m['qt'])} · Thi {_d10(m['thi'])} {ket}"


def chia_tin(cac_khoi, gioi_han=GIOI_HAN_TIN):
    """Ghép các khối chữ thành ít tin nhất có thể, mỗi tin không quá `gioi_han` ký tự."""
    tin, hien = [], ""
    for khoi in cac_khoi:
        while len(khoi) > gioi_han:                 # khối quá dài (hiếm): cắt cứng
            if hien:
                tin.append(hien)
                hien = ""
            tin.append(khoi[:gioi_han])
            khoi = khoi[gioi_han:]
        if hien and len(hien) + 2 + len(khoi) > gioi_han:
            tin.append(hien)
            hien = khoi
        else:
            hien = f"{hien}\n\n{khoi}" if hien else khoi
    if hien:
        tin.append(hien)
    return tin


def tin_diem(diem, tong_ket=None):
    """Danh sách tin nhắn: tổng quan GPA + điểm từng học kỳ (kỳ mới nhất trước)."""
    tong_ket = tong_ket or {}
    gpa_tl, tc_tl = gpa_tich_luy(diem)
    gpa_web = _so(tong_ket.get("mark4"))
    gpa_web10 = _so(tong_ket.get("mark"))

    dau = ["📊 KẾT QUẢ HỌC TẬP"]
    if gpa_web is not None:
        dau.append(f"🎓 GPA tích lũy: {gpa_web:.2f}/4" + (f" · hệ 10: {gpa_web10:.2f}" if gpa_web10 is not None else ""))
    elif gpa_tl is not None:
        dau.append(f"🎓 GPA tích lũy: {gpa_tl:.2f}/4 (bot tự tính)")
    if tc_tl:
        dau.append(f"📚 Tín chỉ tích lũy: {tc_tl}")
    no = sorted({m["mon"] for m in diem if m["chu"] == "F"}
                - {m["mon"] for m in diem if m["chu"] and m["chu"] != "F"})
    if no:
        dau.append(f"⚠️ Còn nợ {len(no)} môn: " + ", ".join(no))
    if not diem:
        dau.append("Chưa có điểm môn nào trên web trường.")

    theo_hk = {}
    for m in diem:
        theo_hk.setdefault((m["hk_thu_tu"], m["hk"]), []).append(m)
    khoi = ["\n".join(dau)]
    for (_, ten_hk), cac_mon in sorted(theo_hk.items(), key=lambda kv: kv[0][0], reverse=True):
        g, tc = gpa(cac_mon)
        tieu_de = f"📘 {ten_hk}" + (f" — GPA kỳ: {g:.2f} ({tc} TC)" if g is not None else "")
        khoi.append("\n".join([tieu_de] + [_dong_mon(m) for m in sorted(cac_mon, key=lambda m: m["mon"])]))
    return chia_tin(khoi)


# =========================================================
# TIN NHẮN LỊCH
# =========================================================

def tin_hom_nay(buoi, thi, ngay, nhan="hôm nay"):
    """Lịch của `ngay`; `nhan` = "hôm nay" hoặc "ngày mai" (cách gọi ngày đó trong tin)."""
    Nhan = nhan.capitalize()
    tieu_de = f"{TEN_THU[ngay.weekday()]} {ngay:%d/%m/%Y}"
    hoc = buoi_trong_ngay(buoi, ngay)
    thi_nay = sorted((t for t in thi if t["ngay"] == ngay.isoformat()), key=lambda t: t["bat_dau"])
    phan = []

    if thi_nay:
        phan.append(f"🚨 {nhan.upper()} THI {len(thi_nay)} MÔN:")
        phan += [dong_thi(t, kem_ngay=False) for t in thi_nay]

    if hoc:
        phan.append(f"{'☀️' if nhan == 'hôm nay' else '🌙'} {tieu_de} - {nhan} có {len(hoc)} buổi học:")
        for b in hoc:
            dong = [f"🕐 {b['bat_dau']}–{b['ket_thuc']}" + (f" (tiết {b['tiet']})" if b["tiet"] else ""),
                    f"📘 {_ten_mon(b)}"]
            chi_tiet = " · ".join(x for x in (f"📍 {b['phong']}" if b["phong"] else "",
                                             f"👤 {b['gv']}" if b["gv"] else "") if x)
            if chi_tiet:
                dong.append(chi_tiet)
            phan.append("\n".join(dong))
    elif thi_nay:
        phan.append(f"📚 {tieu_de}: không có lịch học.")
    else:
        phan.append(f"😴 {tieu_de}\n{Nhan} không có lịch học. Nghỉ!")
    return "\n\n".join(phan)


def tin_tuan(buoi, ngay):
    """Lịch cả tuần dạng chữ (chỉ dùng khi không vẽ/gửi được ảnh bảng)."""
    dau = ngay - timedelta(days=ngay.weekday())
    khoang = f"({dau:%d/%m} - {dau + timedelta(days=6):%d/%m})"
    dong, tong = [f"📅 Lịch học tuần này {khoang}"], 0
    for k in range(7):
        trong_ngay = buoi_trong_ngay(buoi, dau + timedelta(days=k))
        tong += len(trong_ngay)
        if not trong_ngay:
            dong.append(f"\n{TEN_THU[k]}: nghỉ")
            continue
        dong.append(f"\n{TEN_THU[k]}:")
        for b in trong_ngay:
            phong = f" · {b['phong']}" if b["phong"] else ""
            dong.append(f"  • {b['bat_dau']} {_ten_mon(b)}{phong}")
    if tong == 0:
        dong = [f"🎉 Tuần này {khoang} không có lịch học nào. Nghỉ!"]
    return "\n".join(dong)


def tin_thi_sap_toi(thi, ngay):
    """Danh sách môn thi sắp tới (gửi sáng thứ Hai). Không có môn nào -> ""."""
    sap_toi = [t for t in thi if con_lien_quan(t, ngay)]
    if not sap_toi:
        return ""
    dong = [f"📝 Lịch thi sắp tới ({len(sap_toi)} môn):"]
    for t in sap_toi:
        ngay_t = f"{_d(t):%d/%m}" if t["ngay"] else "chưa rõ ngày"
        gio = f" {t['bat_dau']}" if t["bat_dau"] else ""
        dong.append(f"  • {ngay_t}{gio} {_ten_thi(t)}" + (f" · {t['phong']}" if t["phong"] else ""))
    return "\n".join(dong)


# =========================================================
# ẢNH THỜI KHÓA BIỂU DẠNG BẢNG (giống trang web trường)
# =========================================================

def _khoang_tiet(b):
    """Buổi học -> (tiết đầu, tiết cuối), đánh số từ 1. Không xác định được -> None."""
    so = [int(x) for x in re.findall(r"\d+", b.get("tiet") or "")]
    if so:
        dau, cuoi = so[0], so[-1]
    else:                                   # không có số tiết: suy ra từ giờ học
        dau = next((i + 1 for i, g in enumerate(GIO_TIET) if g[0] <= b["bat_dau"] <= g[1]), None)
        cuoi = next((i + 1 for i, g in enumerate(GIO_TIET) if g[0] <= b["ket_thuc"] <= g[1]), dau)
        if dau is None:
            return None
    dau, cuoi = max(1, dau), min(len(GIO_TIET), cuoi)
    return (dau, cuoi) if dau <= cuoi else None


def _font(dam, co):
    from PIL import ImageFont
    ten = "DejaVuSans-Bold.ttf" if dam else "DejaVuSans.ttf"
    for thu_muc in THU_MUC_FONT:
        if (thu_muc / ten).exists():
            return ImageFont.truetype(str(thu_muc / ten), co)
    raise RuntimeError(f"Không tìm thấy font {ten}")


def _xuong_dong(ve, text, font, rong, toi_da):
    """Ngắt `text` thành tối đa `toi_da` dòng vừa bề rộng `rong` (dòng cuối quá dài thì thêm …)."""
    dong, hien = [], ""
    for tu in text.split():
        thu = f"{hien} {tu}".strip()
        if not hien or ve.textlength(thu, font=font) <= rong:
            hien = thu
        else:
            dong.append(hien)
            hien = tu
    dong.append(hien)
    if len(dong) > toi_da:
        dong = dong[:toi_da - 1] + [" ".join(dong[toi_da - 1:])]
    cuoi = dong[-1]
    if ve.textlength(cuoi, font=font) > rong:
        while cuoi and ve.textlength(cuoi + "…", font=font) > rong:
            cuoi = cuoi[:-1]
        dong[-1] = cuoi.rstrip() + "…"
    return dong


def ve_lich_tuan(buoi, ngay, nhan="hôm nay"):
    """
    Vẽ thời khóa biểu của tuần chứa `ngay` thành ảnh PNG (bytes):
    cột = Thứ Hai..Chủ Nhật, hàng = Tiết 1..15, mỗi ô ghi tên môn (xanh) + phòng (đỏ).
    Cột của `ngay` được tô nổi.
    """
    from PIL import Image, ImageDraw

    dau_tuan = ngay - timedelta(days=ngay.weekday())
    so_tiet = len(GIO_TIET)
    # o[(tiết, thứ)] = [(tên môn, phòng), ...]
    o = {}
    for k in range(7):
        for b in buoi_trong_ngay(buoi, dau_tuan + timedelta(days=k)):
            kt = _khoang_tiet(b)
            if not kt:
                continue
            phong = " · ".join(x for x in (b["phong"], b.get("nhom")) if x)
            for tiet in range(kt[0], kt[1] + 1):
                o.setdefault((tiet, k), []).append((b["mon"], phong))

    LE, R_TIET, R_COT = 24, 170, 206                 # lề, rộng cột "Tiết", rộng cột ngày
    C_TIEU_DE, C_DAU, C_HANG = 70, 74, 92            # cao: tiêu đề, hàng tên thứ, mỗi hàng tiết
    rong = LE * 2 + R_TIET + R_COT * 7
    cao = LE + C_TIEU_DE + C_DAU + C_HANG * so_tiet + LE
    x0, y0 = LE, LE + C_TIEU_DE                      # góc trên-trái của bảng

    NEN, NEN_LE, KE = "#ffffff", "#f7f9fc", "#e3e8ef"
    NEN_NAY, NEN_NAY_LE, DAU_NAY = "#fff8e1", "#fff3cd", "#ffe08a"
    CHU, CHU_MO, XANH, DO = "#1f2933", "#6b7280", "#1a8fd1", "#e03131"

    f_tieu_de, f_dau, f_ngay = _font(True, 28), _font(True, 20), _font(False, 17)
    f_tiet, f_gio = _font(True, 18), _font(False, 15)
    f_mon, f_phong = _font(True, 17), _font(True, 16)

    anh = Image.new("RGB", (rong, cao), NEN)
    ve = ImageDraw.Draw(anh)

    ve.text((x0, LE + 8), f"Lịch học tuần {dau_tuan:%d/%m} – {dau_tuan + timedelta(days=6):%d/%m/%Y}",
            font=f_tieu_de, fill=CHU)

    def x_cot(k):
        return x0 + R_TIET + R_COT * k

    # nền các hàng (xen kẽ) + cột hôm nay
    hom_nay_k = ngay.weekday()
    for i in range(so_tiet):
        y = y0 + C_DAU + C_HANG * i
        if i % 2 == 0:
            ve.rectangle((x0, y, rong - LE, y + C_HANG), fill=NEN_LE)
        ve.rectangle((x_cot(hom_nay_k), y, x_cot(hom_nay_k + 1), y + C_HANG),
                     fill=NEN_NAY_LE if i % 2 == 0 else NEN_NAY)
    ve.rectangle((x_cot(hom_nay_k), y0, x_cot(hom_nay_k + 1), y0 + C_DAU), fill=DAU_NAY)

    # hàng tiêu đề: tên thứ + ngày
    for k in range(7):
        d = dau_tuan + timedelta(days=k)
        ve.text((x_cot(k) + 10, y0 + 12), TEN_THU[k], font=f_dau, fill=CHU)
        ve.text((x_cot(k) + 10, y0 + 42), f"{d:%d/%m}" + (f"  ({nhan})" if k == hom_nay_k else ""),
                font=f_ngay, fill=CHU if k == hom_nay_k else CHU_MO)

    # cột tiết + các ô
    for i, (bd, kt) in enumerate(GIO_TIET):
        y = y0 + C_DAU + C_HANG * i
        ve.text((x0 + 10, y + 20), f"Tiết {i + 1}", font=f_tiet, fill=CHU)
        ve.text((x0 + 10, y + 48), f"({bd} → {kt})", font=f_gio, fill=CHU_MO)
        for k in range(7):
            ds = o.get((i + 1, k))
            if not ds:
                continue
            mon = " / ".join(dict.fromkeys(m for m, _ in ds))
            phong = " / ".join(dict.fromkeys(p for _, p in ds if p))
            dong = _xuong_dong(ve, mon, f_mon, R_COT - 18, 2)
            yy = y + (10 if len(dong) > 1 else 20)
            for d in dong:
                ve.text((x_cot(k) + 9, yy), d, font=f_mon, fill=XANH)
                yy += 22
            if phong:
                ve.text((x_cot(k) + 9, yy + 2), _xuong_dong(ve, phong, f_phong, R_COT - 18, 1)[0],
                        font=f_phong, fill=DO)

    # đường kẻ
    y_cuoi = y0 + C_DAU + C_HANG * so_tiet
    for i in range(so_tiet + 1):
        y = y0 + C_DAU + C_HANG * i
        ve.line((x0, y, rong - LE, y), fill=KE, width=1)
    for x in [x0] + [x_cot(k) for k in range(8)]:
        ve.line((x, y0, x, y_cuoi), fill=KE, width=1)
    ve.line((x0, y0, rong - LE, y0), fill=CHU, width=3)

    buf = io.BytesIO()
    anh.save(buf, "PNG", optimize=True)
    return buf.getvalue()


# =========================================================
# ẢNH BẢNG ĐIỂM (lệnh /tracuudiem)
# =========================================================

MAU_DIEM_CHU = {"A": "#2b8a3e", "B": "#1971c2", "C": "#e67700", "D": "#d9480f", "F": "#e03131"}
CAO_TOI_DA_TRANG = 3200     # px; dài hơn thì chia nhiều ảnh (Telegram giới hạn tỉ lệ ảnh 1:20)


def _ten_mon_bang(m):
    ten = m["mon"]
    if m["lan_hoc"] and str(m["lan_hoc"]).isdigit() and int(m["lan_hoc"]) > 1:
        ten += f" (học lại {m['lan_hoc']})"
    elif m["lan_thi"] and str(m["lan_thi"]).isdigit() and int(m["lan_thi"]) > 1:
        ten += f" (thi lại {m['lan_thi']})"
    if not m["tinh_gpa"]:
        ten += " *"
    return ten


def ve_bang_diem(diem, tong_ket=None):
    """
    Bảng điểm thành 1 hoặc vài ảnh PNG (list bytes). Đầu ảnh: GPA tích lũy, tín chỉ, môn nợ.
    Mỗi học kỳ (mới nhất trước) là một bảng: STT, Môn, TC, QT, Thi, TK (hệ 10), Chữ, Hệ 4 + GPA kỳ.
    Không có điểm nào -> [].
    """
    from PIL import Image, ImageDraw

    if not diem:
        return []
    tong_ket = tong_ket or {}
    gpa_tl, tc_tl = gpa_tich_luy(diem)
    gpa_web, gpa_web10 = _so(tong_ket.get("mark4")), _so(tong_ket.get("mark"))
    no = sorted({m["mon"] for m in diem if m["chu"] == "F"}
                - {m["mon"] for m in diem if m["chu"] and m["chu"] != "F"})

    LE = 24
    # (tiêu đề, rộng, căn giữa?)
    COT = [("STT", 56, True), ("Môn học", 430, False), ("TC", 56, True), ("QT", 76, True),
           ("Thi", 76, True), ("TK", 76, True), ("Chữ", 70, True), ("Hệ 4", 76, True)]
    rong_bang = sum(c[1] for c in COT)
    rong = LE * 2 + rong_bang
    C_DAU_HK, C_DAU_COT, C_DONG, C_DONG_MOT = 52, 40, 22, 40

    NEN, NEN_LE, KE = "#ffffff", "#f7f9fc", "#e3e8ef"
    CHU, CHU_MO, XANH, NEN_HK, NEN_COT = "#1f2933", "#6b7280", "#1a8fd1", "#e7f1fb", "#f1f3f5"
    f_tieu_de, f_tom_tat, f_hk = _font(True, 28), _font(False, 19), _font(True, 19)
    f_cot, f_mon, f_so = _font(True, 16), _font(False, 16), _font(False, 16)
    f_chu = _font(True, 16)

    nhap = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    # --- phần đầu (chỉ ở ảnh đầu tiên)
    dong_dau = []
    if gpa_web is not None:
        dong_dau.append(f"GPA tích lũy: {gpa_web:.2f}/4" + (f"  ·  hệ 10: {gpa_web10:.2f}" if gpa_web10 is not None else ""))
    elif gpa_tl is not None:
        dong_dau.append(f"GPA tích lũy: {gpa_tl:.2f}/4 (bot tự tính)")
    if tc_tl:
        dong_dau.append(f"Tín chỉ tích lũy: {tc_tl}")
    dong_no = _xuong_dong(nhap, f"Còn nợ {len(no)} môn: " + ", ".join(no), f_tom_tat, rong_bang, 3) if no else []
    cao_dau = LE + 44 + 30 * len(dong_dau) + 28 * len(dong_no) + 12

    # --- các học kỳ: tính trước chiều cao để chia trang
    theo_hk = {}
    for m in diem:
        theo_hk.setdefault((m["hk_thu_tu"], m["hk"]), []).append(m)
    khoi = []           # (tiêu đề học kỳ, [(môn, [dòng tên])], chiều cao)
    for (_, ten_hk), cac_mon in sorted(theo_hk.items(), key=lambda kv: kv[0][0], reverse=True):
        g, tc = gpa(cac_mon)
        tieu_de = ten_hk + (f"   —   GPA kỳ: {g:.2f}  ({tc} TC)" if g is not None else "   —   chưa có điểm tổng kết")
        hang = [(m, _xuong_dong(nhap, _ten_mon_bang(m), f_mon, COT[1][1] - 16, 2))
                for m in sorted(cac_mon, key=lambda m: m["mon"])]
        cao = C_DAU_HK + C_DAU_COT + sum(max(C_DONG_MOT, 14 + C_DONG * len(d)) for _, d in hang) + 18
        khoi.append((tieu_de, hang, cao))
    co_sao = any(not m["tinh_gpa"] for m in diem)
    cao_chu_thich = 34

    trang, hien, cao_hien = [], [], cao_dau
    for k in khoi:
        if hien and cao_hien + k[2] + cao_chu_thich + LE > CAO_TOI_DA_TRANG:
            trang.append(hien)
            hien, cao_hien = [], LE
        hien.append(k)
        cao_hien += k[2]
    trang.append(hien)

    ket_qua = []
    for so_trang, cac_khoi in enumerate(trang):
        dau = so_trang == 0
        cao = (cao_dau if dau else LE) + sum(k[2] for k in cac_khoi) + cao_chu_thich + LE
        anh = Image.new("RGB", (rong, cao), NEN)
        ve = ImageDraw.Draw(anh)
        y = LE
        if dau:
            ve.text((LE, y), "Bảng điểm" + (f"  (trang 1/{len(trang)})" if len(trang) > 1 else ""),
                    font=f_tieu_de, fill=CHU)
            y += 44
            for d in dong_dau:
                ve.text((LE, y), d, font=_font(True, 19) if d.startswith("GPA") else f_tom_tat,
                        fill=XANH if d.startswith("GPA") else CHU)
                y += 30
            for d in dong_no:
                ve.text((LE, y), d, font=f_tom_tat, fill=MAU_DIEM_CHU["F"])
                y += 28
            y += 12
        else:
            ve.text((LE, y - 6), f"Bảng điểm (trang {so_trang + 1}/{len(trang)})", font=f_cot, fill=CHU_MO)
            y += 14

        for tieu_de, hang, _ in cac_khoi:
            # dải tên học kỳ + GPA kỳ
            ve.rectangle((LE, y, LE + rong_bang, y + C_DAU_HK - 8), fill=NEN_HK)
            ve.text((LE + 12, y + 12), tieu_de, font=f_hk, fill=CHU)
            y += C_DAU_HK - 8
            # hàng tiêu đề cột
            ve.rectangle((LE, y, LE + rong_bang, y + C_DAU_COT), fill=NEN_COT)
            x = LE
            for ten, w, giua in COT:
                tx = x + (w - ve.textlength(ten, font=f_cot)) / 2 if giua else x + 10
                ve.text((tx, y + 11), ten, font=f_cot, fill=CHU)
                x += w
            y += C_DAU_COT
            for i, (m, dong_ten) in enumerate(hang):
                c = max(C_DONG_MOT, 14 + C_DONG * len(dong_ten))
                if i % 2:
                    ve.rectangle((LE, y, LE + rong_bang, y + c), fill=NEN_LE)
                mo = not m["tinh_gpa"]
                gia_tri = [str(i + 1), None, str(m["tc"]), _d10(m["qt"]), _d10(m["thi"]),
                           _d10(m["tk"]) if m["chu"] else "–", m["chu"] or "–",
                           f"{m['he4']:.1f}" if m["he4"] is not None else "–"]
                x = LE
                for j, ((_, w, giua), gt) in enumerate(zip(COT, gia_tri)):
                    if j == 1:
                        yy = y + (c - C_DONG * len(dong_ten)) / 2
                        for d in dong_ten:
                            ve.text((x + 10, yy), d, font=f_mon, fill=CHU_MO if mo else CHU)
                            yy += C_DONG
                    else:
                        font = f_chu if j in (5, 6) else f_so
                        mau = CHU_MO if mo else CHU
                        if j == 6 and m["chu"]:
                            mau = MAU_DIEM_CHU.get(m["chu"][0], CHU)
                        tx = x + (w - ve.textlength(gt, font=font)) / 2 if giua else x + 10
                        ve.text((tx, y + (c - 18) / 2), gt, font=font, fill=mau)
                    x += w
                y += c
                ve.line((LE, y, LE + rong_bang, y), fill=KE, width=1)
            ve.rectangle((LE, y - sum(max(C_DONG_MOT, 14 + C_DONG * len(d)) for _, d in hang) - C_DAU_COT,
                          LE + rong_bang, y), outline=KE, width=1)
            y += 18

        ve.text((LE, y + 4), ("* Không tính vào GPA (GDTC, GDQP…).  " if co_sao else "")
                + "QT: điểm quá trình · TK: tổng kết hệ 10", font=f_cot, fill=CHU_MO)

        buf = io.BytesIO()
        anh.save(buf, "PNG")
        ket_qua.append(buf.getvalue())
    return ket_qua


# =========================================================
# LẤY DỮ LIỆU
# =========================================================

def lay_lich_hoc(api, hk):
    cac_mon = api.get(API_LICH_HOC.format(hk=hk["id"]))
    buoi = tach_buoi_hoc(cac_mon)
    if cac_mon and not buoi:
        raise RuntimeError("API trả dữ liệu lịch học nhưng không đọc được buổi nào.")
    log(f"✅ Lịch học: {len(cac_mon)} lớp, {len(buoi)} khung giờ")
    return buoi


def hoc_ky_can_xem_thi(api, hk_hien_tai, ngay):
    """Học kỳ hiện tại + học kỳ vừa kết thúc / sắp bắt đầu (lúc giao học kỳ vẫn không sót)."""
    ket_qua = {hk_hien_tai["id"]: hk_hien_tai.get("semesterName") or hk_hien_tai["id"]}
    try:
        for h in (api.get(API_DS_HOC_KY) or {}).get("content") or []:
            try:
                bat_dau, ket_thuc = ms_sang_ngay(h["startDate"]), ms_sang_ngay(h["endDate"])
            except (KeyError, TypeError, ValueError):
                continue
            if bat_dau - timedelta(days=THI_TRUOC_HK_NGAY) <= ngay <= ket_thuc + timedelta(days=THI_SAU_HK_NGAY):
                ket_qua[h["id"]] = h.get("semesterName") or h["id"]
    except Exception as e:
        log(f"⚠️ Không lấy được danh sách học kỳ, chỉ xem học kỳ hiện tại: {ngan_gon(e)}")
    return ket_qua


def lay_lich_thi(api, hk, ngay, state):
    """
    Hỏi mọi (học kỳ liên quan × đợt × lần thi), song song cho nhanh.
    Nguồn nào lỗi thì dùng lại kết quả lần trước của chính nguồn đó (state["thi_nguon"]),
    để một request lỗi không làm "biến mất" môn thi.
    Trả về (danh sách môn thi, tập nguồn tải thành công lần này).
    """
    cache = state.setdefault("thi_nguon", {})
    nguon = []
    for hk_id, ten_hk in hoc_ky_can_xem_thi(api, hk, ngay).items():
        try:
            cac_dot = [d["id"] for d in api.get(API_DOT.format(hk=hk_id)) or []]
            state.setdefault("thi_dot", {})[str(hk_id)] = cac_dot
        except Exception as e:
            cac_dot = state.get("thi_dot", {}).get(str(hk_id), [])
            log(f"⚠️ Không lấy được đợt thi {ten_hk}, dùng danh sách đã lưu: {ngan_gon(e)}")
        nguon += [(hk_id, dot, lan) for dot in cac_dot for lan in LAN_THI]

    def tai(n):
        hk_id, dot, lan = n
        return tach_lich_thi(api.get(API_LICH_THI.format(hk=hk_id, dot=dot, lan=lan)), f"{hk_id}|{dot}|{lan}")

    thi, ok, loi_khong_cache = [], set(), []
    with ThreadPoolExecutor(SO_LUONG_SONG_SONG) as pool:
        for n, kq in zip(nguon, pool.map(lambda n: _an_toan(tai, n), nguon)):
            khoa = "|".join(map(str, n))
            if isinstance(kq, Exception):
                if khoa in cache:
                    thi += cache[khoa]                       # dùng kết quả lần trước
                else:
                    loi_khong_cache.append(kq)
                continue
            ok.add(khoa)
            if kq:
                cache[khoa] = kq
                thi += kq
            else:
                cache.pop(khoa, None)

    if nguon and not ok:
        raise RuntimeError(f"Không tải được lịch thi: {ngan_gon(loi_khong_cache[0]) if loi_khong_cache else 'lỗi'}")
    if loi_khong_cache:
        log(f"⚠️ {len(loi_khong_cache)} nguồn lịch thi lỗi và chưa có bản lưu (sẽ thử lại lần sau)")

    # bỏ trùng theo id, sắp theo ngày (môn chưa rõ ngày xếp đầu cho dễ thấy)
    gop = {t["id"]: t for t in thi}
    ket_qua = sorted(gop.values(), key=lambda t: (t["ngay"], t["bat_dau"], t["mon"]))
    log(f"✅ Lịch thi: {len(ket_qua)} môn, {len(ok)}/{len(nguon)} nguồn tải được")
    return ket_qua, ok, len(loi_khong_cache)


def _an_toan(ham, *args):
    try:
        return ham(*args)
    except Exception as e:
        log(f"⚠️ Lịch thi {args[0]}: {ngan_gon(e)}")
        return e


def lay_hoc_phi(api):
    hp = tach_hoc_phi(api.get(API_HOC_PHI))
    log("✅ Học phí: " + ("còn nợ" if hp["con_no"] > 0 else "đã đóng đủ"))   # không in số tiền ra log public
    return hp


def lay_diem(api):
    """(điểm từng môn, bản tổng kết GPA của web trường). Bản tổng kết lỗi thì bot tự tính GPA."""
    diem = tach_diem(api.get(API_DIEM))
    tong_ket = {}
    try:
        tong_ket = api.get(API_TONG_KET)
        if isinstance(tong_ket, list):
            tong_ket = tong_ket[0] if tong_ket else {}
    except Exception as e:
        log(f"⚠️ Không lấy được GPA tổng kết của web trường, bot tự tính: {ngan_gon(e)}")
    log(f"✅ Điểm: {len(diem)} môn")                 # không in điểm ra log public
    return diem, tong_ket if isinstance(tong_ket, dict) else {}


# =========================================================
# TRẠNG THÁI GIỮA CÁC LẦN CHẠY
# =========================================================

def doc_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ghi_state(state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# =========================================================
# TELEGRAM
# =========================================================

class Telegram:
    def __init__(self, token, chat_id):
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self.session = requests.Session()

    def _goi(self, method, data, files=None):
        data = {"chat_id": self.chat_id, **data}
        for i in range(1, MAX_RETRY_TELEGRAM + 1):
            cho = 3 * i
            try:
                r = self.session.post(f"{self.base}/{method}", data=data, files=files, timeout=30)
                if r.ok:
                    return True
                if r.status_code == 429:
                    try:
                        cho = int(r.json()["parameters"]["retry_after"]) + 1
                    except Exception:
                        pass
                elif r.status_code < 500:
                    # Lỗi do request (chat_id sai...): thử lại cũng vô ích.
                    log(f"❌ Telegram {method} lỗi {r.status_code}: {r.text}")
                    return False
                log(f"⚠️ Telegram {r.status_code}, thử lại sau {cho}s")
            except requests.RequestException as e:
                log(f"⚠️ Lỗi mạng Telegram ({i}/{MAX_RETRY_TELEGRAM}): {e}")
            if i < MAX_RETRY_TELEGRAM:
                time.sleep(cho)
        log(f"❌ Gửi Telegram {method} thất bại")
        return False

    def tin(self, text):
        return self._goi("sendMessage", {"text": text[:4096]})

    def anh(self, png, chu_thich="", ten_file="lich_tuan.png"):
        return self._goi("sendPhoto", {"caption": chu_thich[:1024]},
                         files={"photo": (ten_file, png, "image/png")})

    def _an_token(self, loi):
        """Thông báo lỗi của requests có cả URL (chứa token bot): che đi trước khi in log."""
        return ngan_gon(loi).replace(self.base.rsplit("/bot", 1)[-1], "***")

    def cap_nhat(self, offset, cho):
        """Tin nhắn mới gửi tới bot (long polling `cho` giây). Lỗi -> None."""
        data = {"timeout": cho, "allowed_updates": '["message"]'}
        if offset is not None:
            data["offset"] = offset          # xác nhận đã xử lý mọi update có id < offset
        try:
            r = self.session.post(f"{self.base}/getUpdates", data=data, timeout=cho + 15)
            if r.ok:
                return r.json().get("result") or []
            if r.status_code == 409:
                log("⚠️ Telegram 409: đang có một bản bot khác cũng nghe lệnh (chỉ nên chạy 1 bản).")
            else:
                log(f"⚠️ Telegram getUpdates lỗi {r.status_code}: {r.text[:200]}")
        except requests.RequestException as e:
            log(f"⚠️ Lỗi mạng Telegram: {self._an_token(e)}")
        return None

    def dat_menu_lenh(self, lenh):
        """Hiện các lệnh trong menu "/" của Telegram."""
        try:
            self.session.post(f"{self.base}/setMyCommands", timeout=30, data={
                "commands": json.dumps([{"command": k, "description": v} for k, v in lenh.items()],
                                       ensure_ascii=False)})
        except requests.RequestException as e:
            log(f"⚠️ Không đặt được menu lệnh: {self._an_token(e)}")

    def tai_anh(self, file_id):
        """Tải bytes ảnh từ Telegram theo file_id."""
        r = self.session.get(f"{self.base}/getFile", params={"file_id": file_id}, timeout=30)
        r.raise_for_status()
        file_path = (r.json().get("result") or {}).get("file_path")
        if not file_path:
            raise RuntimeError("Telegram không trả về đường dẫn file.")
        base_root, bot_seg = self.base.rsplit("/bot", 1)
        rf = self.session.get(f"{base_root}/file/bot{bot_seg}/{file_path}", timeout=30)
        rf.raise_for_status()
        return rf.content


# =========================================================
# NGHE LỆNH TỪ TELEGRAM (/tracuudiem ...)
# =========================================================

MENU_LENH = {
    "lichhoc": "Gửi lại lịch học hôm nay (/lichhoc mai: ngày mai)",
    "tracuudiem": "Xem điểm các môn và GPA",
    "lichthi": "Xem lịch thi sắp tới",
    "hocphi": "Xem học phí còn phải đóng",
    "captcha": "Nhận diện ký tự trong ảnh (gửi ảnh kèm /captcha)",
    "help": "Các lệnh của bot",
}
CHO_TOI_DA = 50             # giây cho mỗi lần long polling
CAPTCHA_WEIGHTS = os.environ.get(
    "CAPTCHA_WEIGHTS", str(Path(__file__).resolve().parent / "captcha_model.pt")
)
_CAPTCHA_CACHE = {}


def _tai_model_captcha(weights_path=None):
    """Nạp (và cache) model nhận diện ảnh từ captcha_model.py."""
    try:
        import torch
        import captcha_model
    except ImportError as e:
        raise RuntimeError(f"Thiếu thư viện cho tính năng /captcha: {e}") from e

    duong_dan = str(weights_path or CAPTCHA_WEIGHTS)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    key = (duong_dan, device)
    if key not in _CAPTCHA_CACHE:
        model = captcha_model.load_weights(captcha_model.CaptchaModel(), duong_dan, device=device)
        _CAPTCHA_CACHE[key] = (captcha_model, model, device)
    return _CAPTCHA_CACHE[key]


def nhan_dien_anh_captcha(raw_bytes=None, image_path=None, weights_path=None):
    """Nhận diện ký tự từ bytes ảnh hoặc đường dẫn file."""
    mod, model, device = _tai_model_captcha(weights_path)
    if raw_bytes is not None:
        return mod.predict_captcha_bytes(raw_bytes, model, device=device)
    if image_path is not None:
        return mod.predict_captcha(image_path, model, device=device)
    raise ValueError("Cần truyền raw_bytes hoặc image_path.")


def _lay_file_id_anh(msg):
    """Lấy file_id ảnh từ photo hoặc document ảnh trong tin nhắn Telegram."""
    photos = msg.get("photo") or []
    if photos:
        return photos[-1].get("file_id")
    doc = msg.get("document") or {}
    if (doc.get("mime_type") or "").startswith("image/"):
        return doc.get("file_id")
    return None


def _xu_ly_anh_captcha(tg, file_id):
    try:
        raw = tg.tai_anh(file_id)
        text, conf = nhan_dien_anh_captcha(raw_bytes=raw)
        tg.tin(f"🔍 Kết quả dự đoán: {text or '(trống)'}\n📊 Độ tin cậy thấp nhất: {conf:.1%}")
    except Exception as e:
        tg.tin(f"❌ Không nhận diện được ảnh: {tg._an_token(e)}")   # lỗi tải ảnh có URL chứa token


def tra_cuu_diem(tg, msv, password):
    try:
        api = TluApi(msv, password)
        api.dang_nhap()
        diem, tong_ket = lay_diem(api)
    except LoiDangNhap as e:
        tg.tin(f"❌ {e} Hãy cập nhật secret PASS_TRUONG.")
        return
    except Exception as e:
        tg.tin(f"❌ Không tra cứu được điểm (web trường đang lỗi?): {ngan_gon(e)}")
        return
    try:
        anh = ve_bang_diem(diem, tong_ket)
    except Exception as e:                      # vẽ lỗi thì vẫn gửi bản chữ như cũ
        log(f"⚠️ Không vẽ được bảng điểm, gửi dạng chữ: {ngan_gon(e)}")
        anh = []
    if not anh:
        for tin in tin_diem(diem, tong_ket):
            tg.tin(tin)
        return
    tom_tat = tin_diem(diem, tong_ket)[0].split("\n\n")[0]    # phần tổng quan GPA
    for i, png in enumerate(anh):
        chu_thich = tom_tat if i == 0 else f"Bảng điểm (tiếp {i + 1}/{len(anh)})"
        if not tg.anh(png, chu_thich, ten_file="bang_diem.png"):
            for tin in tin_diem(diem, tong_ket):           # gửi ảnh lỗi -> gửi chữ
                tg.tin(tin)
            return


def _dang_nhap_lenh(tg, msv, password, viec):
    """Đăng nhập cho một lệnh. Lỗi thì nhắn lý do và trả None."""
    try:
        api = TluApi(msv, password)
        api.dang_nhap()
        return api
    except LoiDangNhap as e:
        tg.tin(f"❌ {e} Hãy cập nhật secret PASS_TRUONG.")
    except Exception as e:
        tg.tin(f"❌ Không {viec} được (web trường đang lỗi?): {ngan_gon(e)}")
    return None


def tin_lich_thi_lenh(thi, ngay):
    """Trả lời /lichthi: mọi môn chưa thi (kể cả môn chưa rõ ngày), sớm nhất trước."""
    sap_toi = [t for t in thi if con_lien_quan(t, ngay)]
    if not sap_toi:
        return "📝 Chưa có lịch thi nào sắp tới trên web trường."
    return f"📝 LỊCH THI SẮP TỚI ({len(sap_toi)} môn)\n\n" + "\n\n".join(dong_thi(t) for t in sap_toi)


def tra_cuu_lich_thi(tg, msv, password):
    api = _dang_nhap_lenh(tg, msv, password, "tra cứu lịch thi")
    if api is None:
        return
    try:
        hk = api.get(API_HOC_KY)
        # state chỉ để dùng lại kết quả đã lưu khi 1 đợt thi lỗi; lệnh không ghi state.
        thi, _, so_loi = lay_lich_thi(api, hk, hom_nay(), doc_state())
    except Exception as e:
        tg.tin(f"❌ Không tra cứu được lịch thi (web trường đang lỗi?): {ngan_gon(e)}")
        return
    ghi_chu = f"\n\n⚠️ {so_loi} đợt thi không tải được, có thể còn thiếu môn." if so_loi else ""
    for tin in chia_tin([tin_lich_thi_lenh(thi, hom_nay()) + ghi_chu]):
        tg.tin(tin)


def tra_cuu_hoc_phi(tg, msv, password):
    api = _dang_nhap_lenh(tg, msv, password, "tra cứu học phí")
    if api is None:
        return
    try:
        hp = lay_hoc_phi(api)
    except Exception as e:
        tg.tin(f"❌ Không tra cứu được học phí (web trường đang lỗi?): {ngan_gon(e)}")
        return
    if hp["con_no"] > 0:
        tg.tin(tin_hoc_phi(hp, "💰 HỌC PHÍ"))
    else:
        tg.tin(f"💰 HỌC PHÍ\n✅ Đã đóng đủ. Phải đóng: {tien(hp['phai_dong'])}đ · Đã đóng: {tien(hp['da_dong'])}đ")


def xu_ly_lenh(tg, lenh, msv, password):
    log(f"📩 Lệnh /{lenh}")
    if lenh == "tracuudiem":
        tra_cuu_diem(tg, msv, password)
    elif lenh == "lichthi":
        tra_cuu_lich_thi(tg, msv, password)
    elif lenh == "hocphi":
        tra_cuu_hoc_phi(tg, msv, password)
    elif lenh == "lichhoc":
        # Chạy đúng như tin buổi sáng (gửi cả khi hôm nay đã báo). Worker thì gọi thẳng run_bot.yml
        # để trạng thái (lịch thi đã báo, ngày đã báo...) được lưu lại.
        main(["auto", "homnay"])
    elif lenh == "captcha":
        tg.tin("📷 Hãy gửi ảnh (hoặc ảnh kèm chú thích /captcha) để tôi nhận diện thử.")
    else:   # /start, /help và lệnh lạ
        tg.tin("🤖 Các lệnh:\n" + "\n".join(f"/{k} - {v}" for k, v in MENU_LENH.items()))


def nghe_lenh(tg, msv, password, so_giay=None):
    """
    Nhận và trả lời lệnh gửi tới bot.
    so_giay = None: chạy mãi (máy tính/VPS). so_giay = N: xử lý lệnh đang chờ, nghe thêm N giây rồi
    thoát (dùng cho GitHub Actions; Telegram giữ tin chưa xử lý 24 giờ nên lần chạy sau vẫn trả lời).
    CHỈ trả lời đúng chat TELE_CHAT_ID: người lạ tìm thấy bot cũng không xem được điểm của bạn.
    """
    tg.dat_menu_lenh(MENU_LENH)
    het_gio = None if so_giay is None else time.monotonic() + so_giay
    offset = None
    cho_anh_captcha = False
    log("👂 Đang nghe lệnh" + (f" trong {so_giay}s" if so_giay is not None else " (Ctrl+C để dừng)"))
    while True:
        con_lai = CHO_TOI_DA if het_gio is None else int(het_gio - time.monotonic())
        cap_nhat = tg.cap_nhat(offset, max(0, min(CHO_TOI_DA, con_lai)))
        if cap_nhat is None:
            time.sleep(5)
            cap_nhat = []
        lenh = []
        for u in cap_nhat:
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            if str((msg.get("chat") or {}).get("id")) != str(tg.chat_id):
                log("🚫 Bỏ qua tin nhắn từ chat lạ")
                continue
            chu = (msg.get("text") or msg.get("caption") or "").strip()
            file_id = _lay_file_id_anh(msg)
            if file_id and (cho_anh_captcha or chu.lower().startswith("/captcha")):
                cho_anh_captcha = False
                _xu_ly_anh_captcha(tg, file_id)
                continue
            if chu.startswith("/"):
                ten = chu.split()[0][1:].split("@")[0].lower()   # "/tracuudiem@TenBot" -> "tracuudiem"
                cho_anh_captcha = (ten == "captcha")
                lenh.append(ten)
        for ten in dict.fromkeys(lenh):      # bấm 1 lệnh nhiều lần lúc bot tắt -> chỉ trả lời 1 lần
            xu_ly_lenh(tg, ten, msv, password)
        if het_gio is not None and time.monotonic() >= het_gio:
            break
    if offset is not None:
        tg.cap_nhat(offset, 0)               # xác nhận đã xử lý, lần chạy sau không trả lời lại
    log("🏁 Xong!")
    return 0


# =========================================================
# MAIN
# =========================================================

def chay_nghe_lenh(argv):
    """python bot_telegram.py lenh [số giây]"""
    token, chat_id = os.environ.get("TELE_BOT_TOKEN"), os.environ.get("TELE_CHAT_ID")
    msv, password = os.environ.get("MSV"), os.environ.get("PASS_TRUONG")
    if not all((token, chat_id, msv, password)):
        log("❌ Thiếu TELE_BOT_TOKEN, TELE_CHAT_ID, MSV hoặc PASS_TRUONG")
        return 1
    so_giay = int(argv[0]) if argv else None
    try:
        return nghe_lenh(Telegram(token, chat_id), msv, password, so_giay)
    except KeyboardInterrupt:
        return 0


def chay_lenh_ngay(argv):
    """
    python bot_telegram.py chay tracuudiem
    Trả lời NGAY một lệnh, không cần nghe getUpdates. Dùng khi Telegram gửi lệnh qua webhook
    (Cloudflare Worker trong thư mục worker/) và Worker gọi workflow tra_cuu_diem.yml.
    """
    token, chat_id = os.environ.get("TELE_BOT_TOKEN"), os.environ.get("TELE_CHAT_ID")
    msv, password = os.environ.get("MSV"), os.environ.get("PASS_TRUONG")
    if not all((token, chat_id, msv, password)):
        log("❌ Thiếu TELE_BOT_TOKEN, TELE_CHAT_ID, MSV hoặc PASS_TRUONG")
        return 1
    lenh = (argv[0] if argv else "").strip().lstrip("/").split("@")[0].lower()
    xu_ly_lenh(Telegram(token, chat_id), lenh if lenh in MENU_LENH else "help", msv, password)
    log("🏁 Xong!")
    return 0


def chay_thu_captcha(argv):
    """python bot_telegram.py captcha <duong_dan_anh> [duong_dan_weights]"""
    if not argv:
        log("❌ Cách dùng: python bot_telegram.py captcha <duong_dan_anh> [duong_dan_weights]")
        return 1
    image_path = argv[0]
    weights_path = argv[1] if len(argv) > 1 else None
    try:
        text, conf = nhan_dien_anh_captcha(image_path=image_path, weights_path=weights_path)
    except Exception as e:
        log(f"❌ Lỗi nhận diện ảnh: {ngan_gon(e)}")
        return 1
    log(f"🔍 Kết quả: {text or '(trống)'} (độ tin cậy thấp nhất: {conf:.1%})")
    return 0


def main(argv):
    if argv and argv[0] == "lenh":
        return chay_nghe_lenh(argv[1:])
    if argv and argv[0] == "chay":
        return chay_lenh_ngay(argv[1:])
    if argv and argv[0] == "captcha":
        return chay_thu_captcha(argv[1:])
    yeu_cau = argv[0] if argv else "auto"
    ngay_bao = argv[1] if len(argv) > 1 else "auto"
    # "ngay" = NGÀY ĐƯỢC BÁO: chạy buổi tối thì báo trước lịch ngày mai, chạy buổi sáng thì báo hôm nay.
    bao_mai = ngay_bao == "ngaymai" or (ngay_bao != "homnay" and datetime.now(VN_TZ).hour >= GIO_BAO_NGAY_MAI)
    ngay = hom_nay() + timedelta(days=1 if bao_mai else 0)
    nhan = "ngày mai" if bao_mai else "hôm nay"
    thu_hai = yeu_cau == "tuan" or (yeu_cau != "ngay" and ngay.weekday() == 0)
    log(f"🗓️ Báo lịch {nhan}: {TEN_THU[ngay.weekday()]} {ngay:%d/%m/%Y}" + (" (bản thứ Hai)" if thu_hai else ""))

    token = os.environ.get("TELE_BOT_TOKEN")
    chat_id = os.environ.get("TELE_CHAT_ID")
    if not token or not chat_id:
        log("❌ Thiếu TELE_BOT_TOKEN hoặc TELE_CHAT_ID")
        return 1
    tg = Telegram(token, chat_id)
    link = link_lan_chay()
    duoi = f"\nXem log: {link}" if link else ""

    msv = os.environ.get("MSV")
    password = os.environ.get("PASS_TRUONG")
    if not msv or not password:
        tg.tin("❌ Bot lịch học: thiếu secret MSV hoặc PASS_TRUONG." + duoi)
        return 1

    state = doc_state()
    loi = []          # (mục, lỗi) để báo ở cuối

    # Workflow có nhiều mốc cron (dự phòng khi GitHub chạy trễ / web trường lỗi).
    # Lần chạy theo lịch nào đã báo xong ngày này bằng dữ liệu mới thì các lần sau bỏ qua.
    da_bao_ngay = state.get("da_bao_ngay") if isinstance(state.get("da_bao_ngay"), list) else []
    # Lần chạy tự động = cron của GitHub, hoặc dịch vụ hẹn giờ ngoài gọi kèm tu_dong=true.
    tu_dong = os.environ.get("GITHUB_EVENT_NAME") == "schedule" or os.environ.get("BOT_TU_DONG") == "1"
    if tu_dong and ngay.isoformat() in da_bao_ngay:
        log(f"⏭️ Đã báo lịch {ngay:%d/%m} ở lần chạy trước, bỏ qua.")
        return 0

    # ---- Đăng nhập + học kỳ hiện tại
    api = hk = None
    try:
        api = TluApi(msv, password)
        api.dang_nhap()
        hk = api.get(API_HOC_KY)
        log(f"✅ Đăng nhập OK, học kỳ {hk.get('semesterName')}")
    except LoiDangNhap as e:
        tg.tin(f"❌ Bot lịch học: {e} Hãy cập nhật secret PASS_TRUONG.")
        return 1          # dừng hẳn, không thử lại để tránh khóa tài khoản
    except Exception as e:
        loi.append(("Đăng nhập", e))
        api = None

    def lay(muc, ham, khoa_luu):
        """Lấy 1 mục qua API, lỗi thì dùng bản đã lưu. Trả (dữ liệu hoặc None, là_dữ_liệu_mới)."""
        if api is not None:
            try:
                du_lieu = ham()
                state[khoa_luu] = {"luc": datetime.now(VN_TZ).isoformat(timespec="minutes"),
                                   "du_lieu": du_lieu}
                return du_lieu, True
            except Exception as e:
                loi.append((muc, e))
        da_luu = state.get(khoa_luu)
        return (da_luu["du_lieu"] if da_luu else None), False

    # Mỗi mục độc lập: mục này lỗi không ảnh hưởng mục khác.
    buoi, buoi_moi = lay("Lịch học", lambda: lay_lich_hoc(api, hk), "lich_hoc")
    thi, thi_ok, thi_moi = None, set(), False
    if api is not None:
        try:
            thi, thi_ok, so_loi = lay_lich_thi(api, hk, ngay, state)
            state["lich_thi"] = {"luc": datetime.now(VN_TZ).isoformat(timespec="minutes"), "du_lieu": thi}
            thi_moi = True
            if so_loi and thu_hai:   # lỗi lẻ tẻ: chỉ báo vào thứ Hai cho đỡ phiền, ngày khác chỉ ghi log
                loi.append(("Lịch thi", RuntimeError(f"{so_loi} đợt thi không tải được (bot vẫn thử lại hằng ngày)")))
        except Exception as e:
            loi.append(("Lịch thi", e))
    if not thi_moi and state.get("lich_thi"):
        thi = state["lich_thi"]["du_lieu"]
    hp, hp_moi = lay("Học phí", lambda: lay_hoc_phi(api), "hoc_phi")

    ghi_chu = ""
    if buoi is not None and not buoi_moi:
        luc = datetime.fromisoformat(state["lich_hoc"]["luc"])
        ghi_chu = f"\n\n⚠️ Web trường đang lỗi, lịch lấy từ bản lưu lúc {luc:%H:%M %d/%m}."

    # ---- 1. Ảnh thời khóa biểu cả tuần (mỗi ngày, cột của ngày được báo tô nổi).
    #         Không vẽ/gửi được ảnh thì thứ Hai gửi bản chữ như cũ.
    if buoi is not None:
        da_gui_anh = False
        try:
            dau_tuan = ngay - timedelta(days=ngay.weekday())
            da_gui_anh = tg.anh(ve_lich_tuan(buoi, ngay, nhan),
                                f"📅 Lịch học tuần {dau_tuan:%d/%m} – {dau_tuan + timedelta(days=6):%d/%m}")
        except Exception as e:
            log(f"⚠️ Không vẽ được ảnh lịch tuần: {ngan_gon(e)}")
        if thu_hai:
            if not da_gui_anh:
                tg.tin(tin_tuan(buoi, ngay) + ghi_chu)
            thi_sap_toi = tin_thi_sap_toi(thi or [], ngay)
            if thi_sap_toi:
                tg.tin(thi_sap_toi)

    # ---- 2. Lịch của ngày được báo (kèm môn thi ngày đó)
    if buoi is not None:
        if tg.tin(tin_hom_nay(buoi, thi or [], ngay, nhan) + ghi_chu) and buoi_moi:
            # Chỉ đánh dấu khi có dữ liệu MỚI; dùng bản lưu thì lần chạy dự phòng sau vẫn thử lại.
            state["da_bao_ngay"] = (da_bao_ngay + [ngay.isoformat()])[-7:]

    # ---- 3. Lịch thi mới / thay đổi / bị gỡ (so với lần đã báo trước)
    if thi_moi:
        da_bao = state.get("thi_da_bao")
        da_bao = da_bao if isinstance(da_bao, dict) else {}      # bỏ định dạng cũ
        hien_tai = {t["id"]: t for t in thi if con_lien_quan(t, ngay)}
        moi = [t for i, t in hien_tai.items() if i not in da_bao]
        doi = [(da_bao[i], t) for i, t in hien_tai.items() if i in da_bao and so_sanh_thi(da_bao[i], t)]
        # Chỉ coi là "bị gỡ" khi nguồn của môn đó tải THÀNH CÔNG lần này (tránh báo nhầm lúc web lỗi).
        go = [c for i, c in da_bao.items()
              if i not in hien_tai and c.get("nguon") in thi_ok and con_lien_quan(c, ngay)]

        phan = []
        if moi:
            phan.append(f"🚨 CÓ LỊCH THI MỚI ({len(moi)} môn):\n\n" + "\n\n".join(dong_thi(t) for t in moi))
        if doi:
            phan.append("🔄 LỊCH THI THAY ĐỔI:\n\n" + "\n\n".join(dong_thi(t, thay_doi=so_sanh_thi(c, t)) for c, t in doi))
        if go:
            phan.append("🗑️ LỊCH THI BỊ GỠ KHỎI WEB (kiểm tra lại với trường):\n\n"
                        + "\n\n".join(dong_thi(c) for c in go))

        if not phan or tg.tin("\n\n━━━━━━━━━━\n\n".join(phan)):
            # Nhớ trạng thái mới; giữ lại môn có nguồn lỗi lần này để không báo "gỡ" nhầm.
            giu = {i: c for i, c in da_bao.items()
                   if i not in hien_tai and c.get("nguon") not in thi_ok and con_lien_quan(c, ngay)}
            state["thi_da_bao"] = {**giu, **hien_tai}

    # ---- 4. Nhắc trước thi của ngày kế sau ngày được báo
    mai = (ngay + timedelta(days=1)).isoformat()
    thi_mai = [t for t in (thi or []) if t["ngay"] == mai]
    if thi_mai:
        tg.tin(f"⏰ {'NGÀY KIA' if bao_mai else 'NGÀY MAI'} THI {len(thi_mai)} MÔN:\n\n"
               + "\n\n".join(dong_thi(t) for t in thi_mai))

    # ---- 5. Học phí: báo khi số còn phải đóng thay đổi; thứ Hai nhắc lại nếu còn nợ
    if hp_moi:
        truoc = state.get("hoc_phi_con_no")
        if truoc is None or round(truoc) != round(hp["con_no"]):
            if hp["con_no"] > 0:
                tg.tin(tin_hoc_phi(hp, "💰 HỌC PHÍ THAY ĐỔI" if truoc is not None else "💰 HỌC PHÍ"))
            elif truoc:
                tg.tin(f"✅ Học phí đã đóng đủ! (đã đóng {tien(hp['da_dong'])}đ)")
            state["hoc_phi_con_no"] = hp["con_no"]
        elif thu_hai and hp["con_no"] > 0:
            tg.tin(tin_hoc_phi(hp, "💰 NHẮC HỌC PHÍ"))

    ghi_state(state)

    # ---- 6. Báo lỗi (nếu có)
    if loi:
        if buoi is None:
            tg.tin("❌ Bot không lấy được lịch học và chưa có dữ liệu lưu.")
        tg.tin("⚠️ Một số mục bị lỗi:\n" + "\n".join(f"• {m}: {ngan_gon(e)}" for m, e in loi) + duoi)
        return 1

    log("🏁 Xong!")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
