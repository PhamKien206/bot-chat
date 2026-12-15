"""
Bot Telegram báo Lịch học / Lịch thi / Học phí từ cổng sinh viên Thủy Lợi (sinhvien1.tlu.edu.vn).

Hỗ trợ 2 cơ chế đăng nhập (chọn qua TLU_LOGIN_MODE):
    - "cu"  (mặc định): OAuth tại /education/oauth/token
    - "moi": form AJAX tại sv.tlu.edu.vn/sinh-vien-dang-nhap.html
             (User, Password mã hóa PBKDF2+AES-CBC+Base64, Captcha, __RequestVerificationToken)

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

Biến môi trường cần có:
    TELE_BOT_TOKEN, TELE_CHAT_ID, MSV, PASS_TRUONG
Tùy chọn:
    BOT_STATE_DIR       thư mục lưu trạng thái giữa các lần chạy (mặc định .bot_state)
    TLU_BASE_URL        đổi địa chỉ web API (dùng khi test)
    TLU_LOGIN_URL       đổi địa chỉ đăng nhập (mặc định = TLU_BASE_URL)
    TLU_LOGIN_MODE      "cu" (mặc định) hoặc "moi" để dùng đăng nhập mới
    TLU_LOGIN_NEW_URL   địa chỉ trang đăng nhập mới (mặc định https://sv.tlu.edu.vn)
    TLU_UID             giá trị UID gửi trong form mới (mặc định 108)
    TLU_RETURN_URL      giá trị ReturnUrl gửi trong form mới (mặc định /)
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

# ─── ĐĂNG NHẬP MỚI (sv.tlu.edu.vn) ───────────────────────────
LOGIN_MODE = os.environ.get("TLU_LOGIN_MODE", "cu").strip().lower()
LOGIN_NEW_URL = os.environ.get("TLU_LOGIN_NEW_URL", "https://sv.tlu.edu.vn").rstrip("/")
API_DANG_NHAP_MOI = f"{LOGIN_NEW_URL}/sinh-vien-dang-nhap.html"
API_GET_PRIVATE_KEY = f"{LOGIN_NEW_URL}/Common/GetPrivateKey"
API_GET_CAPTCHA = f"{LOGIN_NEW_URL}/WebCommon/GetCaptcha"
UID_MAC_DINH = os.environ.get("TLU_UID", "108")
RETURN_URL_MAC_DINH = os.environ.get("TLU_RETURN_URL", "/")
UA_TRINH_DUYET = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SO_LAN_THU_CAPTCHA = int(os.environ.get("TLU_SO_LAN_THU_CAPTCHA", "8"))
DO_DAI_CAPTCHA = 4

try:
    import base64 as _b64
    import hashlib as _hashlib
    import secrets as _secrets
    from cryptography.hazmat.backends import default_backend as _backend
    from cryptography.hazmat.primitives import padding as _pad
    from cryptography.hazmat.primitives.ciphers import (
        Cipher as _Cipher,
        algorithms as _alg,
        modes as _modes,
    )
    CO_CRYPTO = True
except ImportError:
    CO_CRYPTO = False

try:
    VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
except ZoneInfoNotFoundError:
    VN_TZ = timezone(timedelta(hours=7))
TIMEOUT_API = 30
MAX_RETRY_API = 5
MAX_RETRY_TELEGRAM = 3
LAN_THI = (1, 2, 3)
THI_TRUOC_HK_NGAY = 30
THI_SAU_HK_NGAY = 60
SO_LUONG_SONG_SONG = 6

STATE_DIR = Path(os.environ.get("BOT_STATE_DIR", ".bot_state"))
STATE_FILE = STATE_DIR / "state.json"

GIO_BAO_NGAY_MAI = 12
TEN_THU = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")

GIO_TIET = (
    ("07:00", "07:50"), ("07:55", "08:45"), ("08:50", "09:40"), ("09:45", "10:35"), ("10:40", "11:30"),
    ("11:35", "12:25"), ("12:55", "13:45"), ("13:50", "14:40"), ("14:45", "15:35"), ("15:40", "16:30"),
    ("16:35", "17:25"), ("17:30", "18:20"), ("18:50", "19:40"), ("19:45", "20:35"), ("20:40", "21:30"),
)
THU_MUC_FONT = (Path(__file__).resolve().parent / "fonts", Path("/usr/share/fonts/truetype/dejavu"))


class LoiDangNhap(Exception):
    """Sai tài khoản/mật khẩu: không thử lại để tránh bị khóa tài khoản."""


# =========================================================
# MÃ HÓA MẬT KHẨU CHO ĐĂNG NHẬP MỚI
# =========================================================

# Theo script đăng nhập của sv.tlu.edu.vn (hàm PMTEncryptData, dùng CryptoJS 3.1.2):
#   key = PBKDF2(chuỗi key server, salt="CryptographyPMT-EMS", 1000 vòng, SHA1 mặc định, 16 byte)
#   Password = Base64(AES-128-CBC(mật khẩu, key, IV cố định, PKCS7))  (chỉ ciphertext)
MUOI_PBKDF2 = b"CryptographyPMT-EMS"
IV_CO_DINH = bytes.fromhex("e84ad660c4721ae0e84ad660c4721ae0")


def ma_hoa_mat_khau(password, key_server_text):
    if not CO_CRYPTO:
        raise RuntimeError("Thiếu thư viện cryptography. Cài: pip install cryptography")
    key_aes = _hashlib.pbkdf2_hmac("sha1", (key_server_text or "").encode("utf-8"),
                                   MUOI_PBKDF2, 1000, dklen=16)
    padder = _pad.PKCS7(_alg.AES.block_size).padder()
    padded = padder.update(password.encode("utf-8")) + padder.finalize()
    enc = _Cipher(_alg.AES(key_aes), _modes.CBC(IV_CO_DINH), backend=_backend()).encryptor()
    return _b64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")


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
    server = os.environ.get("GITHUB_SERVER_URL")
    repo = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repo and run_id:
        return f"{server}/{repo}/actions/runs/{run_id}"
    return ""


# =========================================================
# SSL: BỔ SUNG CHỨNG CHỈ TRUNG GIAN MÀ MÁY CHỦ TRƯỜNG GỬI THIẾU
# =========================================================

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
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=TIMEOUT_API) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            la = cert = x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))

    them = []
    for _ in range(4):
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
        if cha.issuer == cha.subject:
            break
        cert = cha
    if not them:
        raise RuntimeError("Chứng chỉ web trường không ghi nơi tải chứng chỉ trung gian.")

    goc = Path(certifi.where()).read_bytes()
    chuoi = _xac_minh_chuoi(host, la, them, goc)
    trung_gian = chuoi[1:-1]

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"ca_them_{host}.pem").write_bytes(b"".join(c.public_bytes(Encoding.PEM) for c in trung_gian))
    CA_BUNDLE.write_bytes(goc + b"\n" + b"".join(p.read_bytes() for p in sorted(STATE_DIR.glob("ca_them_*.pem"))))
    log(f"🔐 Đã xác minh và bổ sung {len(trung_gian)} chứng chỉ trung gian cho {host}")
    return str(CA_BUNDLE)


def _xac_minh_chuoi(host, la, trung_gian, goc_pem):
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
        self._da_sua_ssl = set()
        if CA_BUNDLE.exists():
            self.s.verify = str(CA_BUNDLE)

    def _sua_ssl(self, url):
        u = urlparse(url)
        if u.hostname in self._da_sua_ssl:
            return False
        self._da_sua_ssl.add(u.hostname)
        try:
            self.s.verify = tao_ca_bundle(u.hostname, u.port or 443)
            self.s.close()
            return True
        except Exception as e:
            log(f"⚠️ Không bổ sung được chứng chỉ: {ngan_gon(e)}")
            return False

    def _goi(self, method, url, **kw):
        loi = None
        i = 0
        while i < MAX_RETRY_API:
            i += 1
            try:
                r = self.s.request(method, url, timeout=TIMEOUT_API, verify=self.s.verify, **kw)
                if r.status_code < 500:
                    return r
                loi = f"HTTP {r.status_code}"
                than = " ".join(r.text.split())[:150]
                log(f"   ↳ {r.request.method} {url} | server={r.headers.get('Server', '?')} | {than}")
            except requests.exceptions.SSLError as e:
                loi = e
                if self._sua_ssl(url):
                    i -= 1
                    continue
            except requests.RequestException as e:
                loi = e
            log(f"⚠️ API lỗi ({i}/{MAX_RETRY_API}): {ngan_gon(loi)}")
            if i < MAX_RETRY_API:
                time.sleep(5 * i)
        raise RuntimeError(f"Không gọi được API web trường: {ngan_gon(loi)}")

    def dang_nhap(self):
        if LOGIN_MODE == "moi":
            return self._dang_nhap_moi()
        # ── Nhánh OAuth cũ ──
        r = self._goi("POST", API_DANG_NHAP, data={
            **OAUTH_CLIENT,
            "grant_type": "password",
            "username": self.msv,
            "password": self.password,
        })
        if r.status_code in (400, 401):
            raise LoiDangNhap("Sai MSV hoặc mật khẩu.")
        r.raise_for_status()
        token = r.json().get("access_token")
        if not token:
            raise RuntimeError("API đăng nhập không trả về token.")
        self.s.headers["Authorization"] = f"Bearer {token}"

    # ─── ĐĂNG NHẬP MỚI (sv.tlu.edu.vn) ────────────────────────
    def _lay_request_verification_token(self):
        r = self._goi("GET", API_DANG_NHAP_MOI)
        r.raise_for_status()
        self._html_trang_dang_nhap = r.text
        m = re.search(r'name=["\']__RequestVerificationToken["\'][^>]*value=["\']([^"\']+)["\']', r.text)
        if os.environ.get("TLU_CHAN_DOAN") == "1":
            # Chẩn đoán: in script đăng nhập (base64, chia dòng) rồi dừng, KHÔNG gửi form.
            for sc in re.findall(r"<script(?![^>]*src)[^>]*>(.*?)</script>", r.text, re.I | re.S):
                if "GetPrivateKey" in sc:
                    ma = _b64.b64encode(sc.encode()).decode()
                    for i in range(0, len(ma), 4000):
                        log(f"JSDUMP {ma[i:i + 4000]}")
            for duong in ("/Content/login/js/aes.js", "/Content/login/js/pbkdf2.js"):
                rr = self._goi("GET", LOGIN_NEW_URL + duong)
                log(f"JSFILE {duong} {len(rr.content)} byte | {' '.join(rr.text.split())[:300]}")
            raise RuntimeError("Chế độ chẩn đoán: dừng trước khi gửi form đăng nhập.")
        token = m.group(1) if m else ""
        if not token:
            token = self.s.cookies.get("__RequestVerificationToken") or ""
        if not token:
            raise RuntimeError("Không tìm thấy __RequestVerificationToken trên trang đăng nhập.")
        return token

    def _lay_key_server(self):
        # Trang web gửi kèm salt = mã sinh viên (GetPrivateKey(..., 'UserName')).
        r = self._goi("GET", API_GET_PRIVATE_KEY, params={"salt": self.msv})
        r.raise_for_status()
        try:
            js = r.json()
            if isinstance(js, str):
                return js
            if isinstance(js, dict):
                for k in ("value", "Value", "key", "Key", "data", "Data"):
                    if js.get(k):
                        return str(js[k])
                return str(js)
        except ValueError:
            pass
        return r.text.strip()

    def _lay_captcha(self):
        r = self._goi("GET", API_GET_CAPTCHA)
        r.raise_for_status()
        if not r.content:
            raise RuntimeError("Captcha rỗng.")
        return r.content

    def _giai_captcha(self, captcha_bytes):
        try:
            from captcha_bot import nhan_dien_anh_captcha
            text, _conf = nhan_dien_anh_captcha(raw_bytes=captcha_bytes)
            text = (text or "").strip()
            if text:
                return text
            raise RuntimeError("Model captcha trả về rỗng.")
        except Exception as e:
            raise RuntimeError(
                f"Không giải được captcha tự động ({ngan_gon(e)}). "
                "Cần có captcha_model.pt huấn luyện cho loại captcha mới."
            )

    def _canh_bao_flash(self):
        """Đọc rồi xoá cookie Flash.Warning (server ghi lý do từ chối đăng nhập vào đây)."""
        from urllib.parse import unquote_plus
        gia_tri = None
        for c in list(self.s.cookies):
            if c.name == "Flash.Warning":
                gia_tri = unquote_plus(c.value or "")
                self.s.cookies.clear(c.domain, c.path, c.name)
        return gia_tri

    @staticmethod
    def _luu_captcha(captcha_bytes, nhan):
        """Lưu captcha đã được server xác nhận đúng (tên file = nhãn) để train thêm sau này."""
        try:
            thu_muc = STATE_DIR / "captcha_dung"
            thu_muc.mkdir(parents=True, exist_ok=True)
            if len(list(thu_muc.iterdir())) < 1000:
                (thu_muc / f"{nhan}_{int(time.time())}.jpg").write_bytes(captcha_bytes)
        except Exception:
            pass

    def _xac_nhan_phien(self, r):
        """Tài khoản đang đăng nhập nơi khác -> server trả PendingKey; xác nhận "Đồng ý" như trên web."""
        pending = None
        try:
            js = r.json()
            if isinstance(js, dict) and js.get("RequirePortalSessionConfirmation"):
                pending = js.get("PendingKey")
        except ValueError:
            m = re.search(r'initialPendingKey\s*=\s*["\']([^"\']+)["\']', r.text)
            pending = m.group(1) if m else None
        if not pending:
            return None
        m = re.search(r'name=["\']__RequestVerificationToken["\'][^>]*value=["\']([^"\']+)["\']', r.text)
        token = m.group(1) if m else self.s.cookies.get("__RequestVerificationToken", "")
        rr = self._goi("POST", f"{LOGIN_NEW_URL}/SinhVien/ConfirmPortalSession",
                       data={"__RequestVerificationToken": token, "pendingKey": pending},
                       headers={"Accept": "application/json, */*", "X-Requested-With": "XMLHttpRequest",
                                "Referer": API_DANG_NHAP_MOI, "Origin": LOGIN_NEW_URL})
        rr.raise_for_status()
        try:
            kq = rr.json()
        except ValueError:
            raise RuntimeError(f"Xác nhận phiên đăng nhập trả về không phải JSON (HTTP {rr.status_code}).")
        if not (isinstance(kq, dict) and kq.get("Success")):
            raise RuntimeError(f"Xác nhận phiên đăng nhập thất bại: {kq.get('Message') if isinstance(kq, dict) else kq}")
        log("✅ [login mới] Đã xác nhận đăng nhập (tài khoản đang mở ở nơi khác).")
        url = kq.get("RedirectUrl") or "/"
        return self._goi("GET", url if url.startswith("http") else LOGIN_NEW_URL + url)

    def _dang_nhap_moi(self):
        if not CO_CRYPTO:
            raise RuntimeError("Thiếu thư viện cryptography. Cài: pip install cryptography")

        # Giả lập trình duyệt như khi bấm nút Đăng nhập (jQuery AJAX).
        self.s.headers["User-Agent"] = UA_TRINH_DUYET
        headers = {
            "Accept": "*/*",
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": API_DANG_NHAP_MOI,
            "Origin": LOGIN_NEW_URL,
        }
        host = urlparse(API_DANG_NHAP_MOI).hostname or "sv.tlu.edu.vn"

        # Captcha đoán sai thì server chỉ báo "Mã bảo vệ không hợp lệ" (chưa kiểm tra mật khẩu),
        # nên thử lại với captcha mới. Sai mật khẩu thì dừng ngay để tránh bị khoá tài khoản.
        so_lan_tu_choi = 0
        for lan in range(1, SO_LAN_THU_CAPTCHA + 1):
            # Mỗi lần thử dùng phiên mới: sau 1 lần sai captcha, phiên cũ không đăng nhập được nữa.
            self.s.cookies.clear()
            token_csrf = self._lay_request_verification_token()
            key_server = self._lay_key_server()
            # Captcha của trường luôn 4 ký tự: model đọc ra độ dài khác thì xin ảnh mới, không gửi bừa
            # (mỗi lần gửi sai đều tính là 1 lần đăng nhập thất bại).
            for _ in range(6):
                captcha_bytes = self._lay_captcha()
                captcha_text = self._giai_captcha(captcha_bytes)
                if len(captcha_text) == DO_DAI_CAPTCHA:
                    break
            password_enc = ma_hoa_mat_khau(self.password, key_server)

            form_data = {
                "UserName": self.msv,
                "Password": password_enc,
                "Captcha": captcha_text,
                "__RequestVerificationToken": token_csrf,
                "UID": UID_MAC_DINH,
                "SSOData": "",
                # jquery.unobtrusive-ajax gửi thêm trường này; ReturnUrl không có name nên trình duyệt không gửi.
                "X-Requested-With": "XMLHttpRequest",
            }
            if not self.s.cookies.get("__RequestVerificationToken"):
                try:
                    self.s.cookies.set("__RequestVerificationToken", token_csrf, domain=host)
                except Exception:
                    pass

            self._canh_bao_flash()
            r = self._goi("POST", API_DANG_NHAP_MOI, data=form_data, headers=headers)
            if r.status_code in (400, 401, 403):
                than = " ".join(r.text.split())[:200]
                raise LoiDangNhap(f"Sai MSV/mật khẩu/captcha hoặc bị từ chối ({r.status_code}): {than}")
            r.raise_for_status()

            canh_bao = self._canh_bao_flash()
            if canh_bao and re.search(r"mã bảo vệ|captcha", canh_bao, re.I):
                log(f"⚠️ [login mới] Lần {lan}/{SO_LAN_THU_CAPTCHA}: captcha {captcha_text!r} sai, thử lại.")
                continue
            if canh_bao and re.search(r"không thành công", canh_bao, re.I) and so_lan_tu_choi < 1:
                # Server đôi khi báo vậy dù mật khẩu đúng (đã gặp khi chạy thử): cho thử lại đúng 1 lần.
                so_lan_tu_choi += 1
                log(f"⚠️ [login mới] Lần {lan}/{SO_LAN_THU_CAPTCHA}: server báo '{canh_bao}', thử lại 1 lần.")
                continue
            if canh_bao:
                raise LoiDangNhap(f"Server báo lỗi: {canh_bao}")
            r = self._xac_nhan_phien(r) or r
            if not self.s.cookies.get("ASC.AUTH"):
                # Không có cookie đăng nhập: server trả lại trang đăng nhập (thường là captcha sai
                # nhưng không kèm cảnh báo). Thử lại với captcha mới.
                try:
                    kieu = f"JSON {sorted(r.json())}" if isinstance(r.json(), dict) else "JSON"
                except ValueError:
                    kieu = f"HTML {len(r.text)} byte, pending={'initialPendingKey = \'\'' not in r.text}"
                log(f"⚠️ [login mới] Lần {lan}/{SO_LAN_THU_CAPTCHA}: chưa vào được (captcha {captcha_text!r}; {kieu}), thử lại.")
                continue
            log(f"✅ [login mới] Đăng nhập được với captcha {captcha_text!r} (lần {lan}).")
            self._luu_captcha(captcha_bytes, captcha_text)
            break
        else:
            raise RuntimeError(f"Không đăng nhập được sau {SO_LAN_THU_CAPTCHA} lần liên tiếp.")

        try:
            js = r.json()
        except ValueError:
            js = {}
        if isinstance(js, dict):
            ok = js.get("success", js.get("Success", js.get("isSuccess")))
            if ok is False or js.get("error") or js.get("Error"):
                msg = js.get("message") or js.get("Message") or js.get("error") or "đăng nhập thất bại"
                raise LoiDangNhap(f"Server báo lỗi: {msg}")
            token = (js.get("access_token") or js.get("token")
                     or js.get("AccessToken") or js.get("Token"))
            if token:
                self.s.headers["Authorization"] = f"Bearer {token}"
        else:
            log(f"   ↳ [login mới] Phản hồi: HTTP {r.status_code} | url cuối={r.url}")

        if os.environ.get("TLU_CHAN_DOAN") == "2":
            self._chan_doan_sau_dang_nhap(r)
        # Cookie phiên của sv.tlu.edu.vn chưa chắc dùng được cho API dữ liệu ở BASE_URL.
        # Chỉ coi là đăng nhập được khi gọi thử một API cần đăng nhập thành công.
        self._kiem_tra_phien()
        cach = "token Bearer" if "Authorization" in self.s.headers else "cookie phiên"
        log(f"✅ [login mới] Đăng nhập OK ({cach}).")

    def _chan_doan_sau_dang_nhap(self, r):
        """Tải các trang cần thiết, MÃ HOÁ (RSA-OAEP + AES-GCM, khoá công khai diag_pubkey.pem) rồi ghi
        ra .diag/trang.bin để workflow tải lên artifact. Log Actions công khai không chứa dữ liệu nào."""
        import zipfile
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding as apad
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        ngay_ms = str(int(time.time() * 1000))
        tuan_truoc = str(int((time.time() - 21 * 86400) * 1000))
        trang = {}
        for ten, method, duong, data in (
            ("tiendo_15_0.html", "POST", "/SinhVien/GetDanhSachLichTheoTienDo", {"pIdDot": "15", "pLoaiLich": "0"}),
            ("tiendo_16_0.html", "POST", "/SinhVien/GetDanhSachLichTheoTienDo", {"pIdDot": "16", "pLoaiLich": "0"}),
            ("tiendo_15_2.html", "POST", "/SinhVien/GetDanhSachLichTheoTienDo", {"pIdDot": "15", "pLoaiLich": "2"}),
            ("congno_all.html", "POST", "/SinhVien/GetDanhSachCongNoSinhVien", {"pIdDot": "", "pLoaiCongNo": "NaN", "k": ""}),
            ("congno_15.html", "POST", "/SinhVien/GetDanhSachCongNoSinhVien", {"pIdDot": "15", "pLoaiCongNo": "NaN", "k": ""}),
            ("tuan_nay_0.html", "POST", "/SinhVien/GetDanhSachLichTheoTuan", {"pNgayHienTai": ngay_ms, "pLoaiLich": "0"}),
            ("tuan_3truoc_0.html", "POST", "/SinhVien/GetDanhSachLichTheoTuan", {"pNgayHienTai": tuan_truoc, "pLoaiLich": "0"}),
            ("camthi_0.html", "POST", "/SinhVien/GetDsCamThi", {"pNgayHienTai": ngay_ms, "pLoaiLich": "0"}),
        ):
            try:
                rr = self._goi(method, LOGIN_NEW_URL + duong, data=data,
                               headers={"X-Requested-With": "XMLHttpRequest", "Accept": "*/*"} if data else None)
                trang[ten] = f"<!-- {rr.status_code} {rr.url} -->\n" + rr.text
            except Exception as e:
                trang[ten] = f"LỖI {e}"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for ten, noi_dung in trang.items():
                z.writestr(ten, noi_dung)
        khoa_pub = serialization.load_pem_public_key(
            (Path(__file__).resolve().parent / "diag_pubkey.pem").read_bytes())
        k = AESGCM.generate_key(bit_length=256)
        nonce = _secrets.token_bytes(12)
        ek = khoa_pub.encrypt(k, apad.OAEP(mgf=apad.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        out = Path(".diag"); out.mkdir(exist_ok=True)
        (out / "trang.bin").write_bytes(len(ek).to_bytes(2, "big") + ek + nonce
                                        + AESGCM(k).encrypt(nonce, buf.getvalue(), None))
        log(f"DIAG đã mã hoá {len(trang)} trang vào .diag/trang.bin")
        self.dang_xuat()
        raise RuntimeError("Chế độ chẩn đoán sau đăng nhập: dừng.")

    def dang_xuat(self):
        """Đăng xuất sv.tlu.edu.vn để không để phiên treo (lần sau khỏi phải xác nhận thiết bị khác)."""
        if LOGIN_MODE == "moi" and self.s.cookies.get("ASC.AUTH"):
            try:
                self._goi("GET", f"{LOGIN_NEW_URL}/SinhVien/Logout")
                log("👋 [login mới] Đã đăng xuất.")
            except Exception as e:
                log(f"⚠️ Không đăng xuất được: {ngan_gon(e)}")

    def _kiem_tra_phien(self):
        r = self._goi("GET", API_HOC_KY)
        if r.status_code in (401, 403):
            raise RuntimeError(
                f"Đăng nhập mới không có hiệu lực với API {BASE_URL} (HTTP {r.status_code}): "
                "có thể captcha sai, hoặc phiên của sv.tlu.edu.vn không dùng được cho API này."
            )
        r.raise_for_status()
        try:
            r.json()
        except ValueError:
            raise RuntimeError(
                f"Sau khi đăng nhập mới, API {BASE_URL} trả về trang không phải JSON "
                "(thường là trang đăng nhập): phiên chưa được chấp nhận."
            )

    def get(self, url):
        r = self._goi("GET", url)
        r.raise_for_status()
        return r.json()


# =========================================================
# LỊCH HỌC
# =========================================================

def nhom_thuc_hanh(ten_lop):
    m = re.search(r"\b(TH[A-ZĐ]*\s*\d+)\b", ten_lop or "")
    return m.group(1) if m else ""


def tach_buoi_hoc(cac_mon):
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
    phan += [f"⚠️ {x}" for x in thay_doi]
    phan.append((f"🗓️ {_ngay_hien_thi(t)} · " if kem_ngay else "🕐 ") + _gio(t))
    chi_tiet = " · ".join(x for x in (f"📍 {t['phong']}" if t["phong"] else "",
                                     f"SBD {t['sbd']}" if t["sbd"] else "") if x)
    if chi_tiet:
        phan.append(chi_tiet)
    return "\n".join(phan)


_TRUONG_SO_SANH = (("ngay", "Ngày", _ngay_hien_thi), ("bat_dau", "Giờ", _gio),
                   ("phong", "Phòng", lambda t: t["phong"] or "?"), ("sbd", "SBD", lambda t: t["sbd"] or "?"))


def so_sanh_thi(cu, moi):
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
GIOI_HAN_TIN = 4000


def _so(x):
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def _d10(x):
    return "–" if x is None else f"{x:.2f}".rstrip("0").rstrip(".")


def tach_diem(ds):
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
            "tinh_gpa": mon.get("isCalculateMark") is not False,
            "qt": _so(x.get("markQT")),
            "thi": _so(x.get("markTHI")),
            "tk": _so(x.get("mark")),
            "chu": chu,
            "he4": he4 if chu else None,
            "lan_hoc": x.get("studyTime"),
            "lan_thi": x.get("examRound"),
            "hk": hk.get("semesterName") or hk.get("semesterCode") or "Chưa rõ học kỳ",
            "hk_thu_tu": (hk.get("startDate") or 0, hk.get("id") or 0, hk.get("semesterCode") or ""),
        })
    return ket_qua


def gpa(cac_mon):
    tinh = [m for m in cac_mon if m["he4"] is not None and m["tinh_gpa"] and m["tc"] > 0]
    tc = sum(m["tc"] for m in tinh)
    return (sum(m["he4"] * m["tc"] for m in tinh) / tc, tc) if tc else (None, 0)


def gpa_tich_luy(diem):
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
    tin, hien = [], ""
    for khoi in cac_khoi:
        while len(khoi) > gioi_han:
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
# ẢNH THỜI KHÓA BIỂU DẠNG BẢNG
# =========================================================

def _khoang_tiet(b):
    so = [int(x) for x in re.findall(r"\d+", b.get("tiet") or "")]
    if so:
        dau, cuoi = so[0], so[-1]
    else:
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
    from PIL import Image, ImageDraw

    dau_tuan = ngay - timedelta(days=ngay.weekday())
    so_tiet = len(GIO_TIET)
    o = {}
    for k in range(7):
        for b in buoi_trong_ngay(buoi, dau_tuan + timedelta(days=k)):
            kt = _khoang_tiet(b)
            if not kt:
                continue
            phong = " · ".join(x for x in (b["phong"], b.get("nhom")) if x)
            for tiet in range(kt[0], kt[1] + 1):
                o.setdefault((tiet, k), []).append((b["mon"], phong))

    LE, R_TIET, R_COT = 24, 170, 206
    C_TIEU_DE, C_DAU, C_HANG = 70, 74, 92
    rong = LE * 2 + R_TIET + R_COT * 7
    cao = LE + C_TIEU_DE + C_DAU + C_HANG * so_tiet + LE
    x0, y0 = LE, LE + C_TIEU_DE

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

    hom_nay_k = ngay.weekday()
    for i in range(so_tiet):
        y = y0 + C_DAU + C_HANG * i
        if i % 2 == 0:
            ve.rectangle((x0, y, rong - LE, y + C_HANG), fill=NEN_LE)
        ve.rectangle((x_cot(hom_nay_k), y, x_cot(hom_nay_k + 1), y + C_HANG),
                     fill=NEN_NAY_LE if i % 2 == 0 else NEN_NAY)
    ve.rectangle((x_cot(hom_nay_k), y0, x_cot(hom_nay_k + 1), y0 + C_DAU), fill=DAU_NAY)

    for k in range(7):
        d = dau_tuan + timedelta(days=k)
        ve.text((x_cot(k) + 10, y0 + 12), TEN_THU[k], font=f_dau, fill=CHU)
        ve.text((x_cot(k) + 10, y0 + 42), f"{d:%d/%m}" + (f"  ({nhan})" if k == hom_nay_k else ""),
                font=f_ngay, fill=CHU if k == hom_nay_k else CHU_MO)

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
# ẢNH BẢNG ĐIỂM
# =========================================================

MAU_DIEM_CHU = {"A": "#2b8a3e", "B": "#1971c2", "C": "#e67700", "D": "#d9480f", "F": "#e03131"}
CAO_TOI_DA_TRANG = 3200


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
    from PIL import Image, ImageDraw

    if not diem:
        return []
    tong_ket = tong_ket or {}
    gpa_tl, tc_tl = gpa_tich_luy(diem)
    gpa_web, gpa_web10 = _so(tong_ket.get("mark4")), _so(tong_ket.get("mark"))
    no = sorted({m["mon"] for m in diem if m["chu"] == "F"}
                - {m["mon"] for m in diem if m["chu"] and m["chu"] != "F"})

    LE = 24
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

    dong_dau = []
    if gpa_web is not None:
        dong_dau.append(f"GPA tích lũy: {gpa_web:.2f}/4" + (f"  ·  hệ 10: {gpa_web10:.2f}" if gpa_web10 is not None else ""))
    elif gpa_tl is not None:
        dong_dau.append(f"GPA tích lũy: {gpa_tl:.2f}/4 (bot tự tính)")
    if tc_tl:
        dong_dau.append(f"Tín chỉ tích lũy: {tc_tl}")
    dong_no = _xuong_dong(nhap, f"Còn nợ {len(no)} môn: " + ", ".join(no), f_tom_tat, rong_bang, 3) if no else []
    cao_dau = LE + 44 + 30 * len(dong_dau) + 28 * len(dong_no) + 12

    theo_hk = {}
    for m in diem:
        theo_hk.setdefault((m["hk_thu_tu"], m["hk"]), []).append(m)
    khoi = []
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
            ve.rectangle((LE, y, LE + rong_bang, y + C_DAU_HK - 8), fill=NEN_HK)
            ve.text((LE + 12, y + 12), tieu_de, font=f_hk, fill=CHU)
            y += C_DAU_HK - 8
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
                    thi += cache[khoa]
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
    log("✅ Học phí: " + ("còn nợ" if hp["con_no"] > 0 else "đã đóng đủ"))
    return hp


def lay_diem(api):
    diem = tach_diem(api.get(API_DIEM))
    tong_ket = {}
    try:
        tong_ket = api.get(API_TONG_KET)
        if isinstance(tong_ket, list):
            tong_ket = tong_ket[0] if tong_ket else {}
    except Exception as e:
        log(f"⚠️ Không lấy được GPA tổng kết của web trường, bot tự tính: {ngan_gon(e)}")
    log(f"✅ Điểm: {len(diem)} môn")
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
        return ngan_gon(loi).replace(self.base.rsplit("/bot", 1)[-1], "***")

    def cap_nhat(self, offset, cho):
        data = {"timeout": cho, "allowed_updates": '["message"]'}
        if offset is not None:
            data["offset"] = offset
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
        try:
            self.session.post(f"{self.base}/setMyCommands", timeout=30, data={
                "commands": json.dumps([{"command": k, "description": v} for k, v in lenh.items()],
                                       ensure_ascii=False)})
        except requests.RequestException as e:
            log(f"⚠️ Không đặt được menu lệnh: {self._an_token(e)}")

    def tai_anh(self, file_id):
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
# NGHE LỆNH TỪ TELEGRAM
# =========================================================

MENU_LENH = {
    "lichhoc": "Gửi lại lịch học hôm nay (/lichhoc mai: ngày mai)",
    "tracuudiem": "Xem điểm các môn và GPA",
    "lichthi": "Xem lịch thi sắp tới",
    "hocphi": "Xem học phí còn phải đóng",
    "captcha": "Nhận diện ký tự trong ảnh (gửi ảnh kèm /captcha)",
    "help": "Các lệnh của bot",
}
CHO_TOI_DA = 50
def _lay_file_id_anh(msg):
    photos = msg.get("photo") or []
    if photos:
        return photos[-1].get("file_id")
    doc = msg.get("document") or {}
    if (doc.get("mime_type") or "").startswith("image/"):
        return doc.get("file_id")
    return None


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
    except Exception as e:
        log(f"⚠️ Không vẽ được bảng điểm, gửi dạng chữ: {ngan_gon(e)}")
        anh = []
    if not anh:
        for tin in tin_diem(diem, tong_ket):
            tg.tin(tin)
        return
    tom_tat = tin_diem(diem, tong_ket)[0].split("\n\n")[0]
    for i, png in enumerate(anh):
        chu_thich = tom_tat if i == 0 else f"Bảng điểm (tiếp {i + 1}/{len(anh)})"
        if not tg.anh(png, chu_thich, ten_file="bang_diem.png"):
            for tin in tin_diem(diem, tong_ket):
                tg.tin(tin)
            return


def _dang_nhap_lenh(tg, msv, password, viec):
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
        main(["auto", "homnay"])
    elif lenh == "captcha":
        tg.tin("📷 Hãy gửi ảnh (hoặc ảnh kèm chú thích /captcha) để tôi nhận diện thử.")
    else:
        tg.tin("🤖 Các lệnh:\n" + "\n".join(f"/{k} - {v}" for k, v in MENU_LENH.items()))


def nghe_lenh(tg, msv, password, so_giay=None):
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
                from captcha_bot import xu_ly_anh_captcha
                xu_ly_anh_captcha(tg, file_id)
                continue
            if chu.startswith("/"):
                ten = chu.split()[0][1:].split("@")[0].lower()
                cho_anh_captcha = (ten == "captcha")
                lenh.append(ten)
        for ten in dict.fromkeys(lenh):
            xu_ly_lenh(tg, ten, msv, password)
        if het_gio is not None and time.monotonic() >= het_gio:
            break
    if offset is not None:
        tg.cap_nhat(offset, 0)
    log("🏁 Xong!")
    return 0


# =========================================================
# MAIN
# =========================================================

def chay_nghe_lenh(argv):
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
    """python bot_telegram.py captcha <duong_dan_anh> [duong_dan_weights] (xem captcha_bot.py)"""
    from captcha_bot import chay_thu_captcha as _chay
    return _chay(argv)


def main(argv):
    if argv and argv[0] == "lenh":
        return chay_nghe_lenh(argv[1:])
    if argv and argv[0] == "chay":
        return chay_lenh_ngay(argv[1:])
    if argv and argv[0] == "captcha":
        return chay_thu_captcha(argv[1:])
    yeu_cau = argv[0] if argv else "auto"
    ngay_bao = argv[1] if len(argv) > 1 else "auto"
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
    loi = []

    da_bao_ngay = state.get("da_bao_ngay") if isinstance(state.get("da_bao_ngay"), list) else []
    tu_dong = os.environ.get("GITHUB_EVENT_NAME") == "schedule" or os.environ.get("BOT_TU_DONG") == "1"
    if tu_dong and ngay.isoformat() in da_bao_ngay:
        log(f"⏭️ Đã báo lịch {ngay:%d/%m} ở lần chạy trước, bỏ qua.")
        return 0

    api = hk = None
    try:
        api = TluApi(msv, password)
        api.dang_nhap()
        hk = api.get(API_HOC_KY)
        log(f"✅ Đăng nhập OK, học kỳ {hk.get('semesterName')}")
    except LoiDangNhap as e:
        log(f"❌ Đăng nhập bị từ chối: {ngan_gon(e)}")
        tg.tin(f"❌ Bot lịch học: {e} Hãy cập nhật secret PASS_TRUONG.")
        return 1
    except Exception as e:
        log(f"❌ Đăng nhập lỗi: {ngan_gon(e)}")
        loi.append(("Đăng nhập", e))
        api = None

    def lay(muc, ham, khoa_luu):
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

    buoi, buoi_moi = lay("Lịch học", lambda: lay_lich_hoc(api, hk), "lich_hoc")
    thi, thi_ok, thi_moi = None, set(), False
    if api is not None:
        try:
            thi, thi_ok, so_loi = lay_lich_thi(api, hk, ngay, state)
            state["lich_thi"] = {"luc": datetime.now(VN_TZ).isoformat(timespec="minutes"), "du_lieu": thi}
            thi_moi = True
            if so_loi and thu_hai:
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

    if buoi is not None:
        if tg.tin(tin_hom_nay(buoi, thi or [], ngay, nhan) + ghi_chu) and buoi_moi:
            state["da_bao_ngay"] = (da_bao_ngay + [ngay.isoformat()])[-7:]

    if thi_moi:
        da_bao = state.get("thi_da_bao")
        da_bao = da_bao if isinstance(da_bao, dict) else {}
        hien_tai = {t["id"]: t for t in thi if con_lien_quan(t, ngay)}
        moi = [t for i, t in hien_tai.items() if i not in da_bao]
        doi = [(da_bao[i], t) for i, t in hien_tai.items() if i in da_bao and so_sanh_thi(da_bao[i], t)]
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
            giu = {i: c for i, c in da_bao.items()
                   if i not in hien_tai and c.get("nguon") not in thi_ok and con_lien_quan(c, ngay)}
            state["thi_da_bao"] = {**giu, **hien_tai}

    mai = (ngay + timedelta(days=1)).isoformat()
    thi_mai = [t for t in (thi or []) if t["ngay"] == mai]
    if thi_mai:
        tg.tin(f"⏰ {'NGÀY KIA' if bao_mai else 'NGÀY MAI'} THI {len(thi_mai)} MÔN:\n\n"
               + "\n\n".join(dong_thi(t) for t in thi_mai))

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

    if loi:
        if buoi is None:
            tg.tin("❌ Bot không lấy được lịch học và chưa có dữ liệu lưu.")
        tg.tin("⚠️ Một số mục bị lỗi:\n" + "\n".join(f"• {m}: {ngan_gon(e)}" for m, e in loi) + duoi)
        return 1

    log("🏁 Xong!")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
