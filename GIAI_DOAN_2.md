# Giai đoạn 2: chuyển bot sang cổng mới sv.tlu.edu.vn

> Ghi chú cho lần cập nhật sau. Khi chủ repo nhắn **"cập nhật"** (lúc sang học kỳ 2 năm 2026-2027),
> làm theo mục **Việc cần làm** bên dưới.
> File này nằm trong repo công khai: **không ghi dữ liệu cá nhân** (tên, lớp, môn, điểm, mã SV...).

## Bối cảnh

- Phòng Đào tạo thông báo (11/12/2026): **từ học kỳ 2 năm 2026-2027** trường chuyển sang phần mềm mới
  `https://sv.tlu.edu.vn`. Tên đăng nhập = mã SV, mật khẩu = số CCCD (hoặc ddmmyyyy / mã SV).
  Secret `PASS_TRUONG` hiện tại **đăng nhập được** cổng mới.
- Ngày 15–16/12/2026, cổng mới **chưa có lịch học/lịch thi** (lịch tiến độ học kỳ 15, 16 và lịch theo tuần
  đều trống). Điểm và học phí thì đã có.
- Vì vậy hiện tại: lịch chạy hằng ngày vẫn dùng đăng nhập **cũ** (`TLU_LOGIN_MODE=cu`, API
  `sinhvien1.tlu.edu.vn/education/...`). Phần đăng nhập mới đã xong, để sẵn ở nhánh `captcha-model`.
- Web cũ (sinhvien1) **hay đóng ban đêm, sáng mở lại**: lịch cron chạy buổi sáng (07:47, 09:17, 11:17 VN)
  nên vẫn lấy được dữ liệu. Nếu lỡ gặp lúc web đóng, bot tự dùng **bản lưu** (`.bot_state/state.json`
  trong cache Actions) và ghi "⚠️ Web trường đang lỗi, lịch lấy từ bản lưu…". Đừng xoá cache `bot-state-*`.

## Đã làm xong (nhánh `captcha-model`)

### Đăng nhập mới (`TluApi._dang_nhap_moi` trong `bot_telegram.py`)
1. Mỗi lần thử dùng phiên mới (xoá cookie), `GET /sinh-vien-dang-nhap.html` lấy `__RequestVerificationToken`.
2. `GET /Common/GetPrivateKey?salt=<MSV>` lấy key server (chuỗi).
3. Mã hoá mật khẩu đúng như hàm `PMTEncryptData` của trang (CryptoJS 3.1.2):
   `key = PBKDF2-SHA1(key_server, salt="CryptographyPMT-EMS", 1000 vòng, 16 byte)`,
   `Password = Base64(AES-128-CBC(mật khẩu, key, IV=e84ad660c4721ae0e84ad660c4721ae0, PKCS7))`.
4. `GET /WebCommon/GetCaptcha` → model `captcha_model.pt` đọc; chỉ gửi khi đọc ra đúng 4 ký tự.
5. `POST /sinh-vien-dang-nhap.html` giống trình duyệt: User-Agent trình duyệt, `Accept: */*`,
   header + trường form `X-Requested-With: XMLHttpRequest`; form: `UserName, Password, Captcha,
   __RequestVerificationToken, UID=108, SSOData=""`.
6. Thành công **chỉ khi có cookie `ASC.AUTH`** (trang chuyển tới `/dashboard.html`).
   - Cookie `Flash.Warning` = "Mã bảo vệ không hợp lệ" → sai captcha, thử lại (tối đa 8 lần).
   - Trả lại trang đăng nhập không cảnh báo → coi như sai captcha, thử lại.
   - "Đăng nhập không thành công" → thử lại đúng 1 lần, lần 2 mới coi là sai mật khẩu.
   - Tài khoản đang mở nơi khác → server trả `PendingKey`; bot gọi
     `POST /SinhVien/ConfirmPortalSession {__RequestVerificationToken, pendingKey}`.
7. Xong việc gọi `GET /SinhVien/Logout` (`TluApi.dang_xuat`).

### Model captcha (`captcha_model.py`, `captcha_synth.py`)
- CRNN + CTC, ảnh màu 112x36, ký tự `0-9A-Z`. Captcha trường luôn 4 ký tự.
- Đạt **96,3%** (183/190) trên bộ test captcha thật (đã bỏ các ảnh quá khó khi gán nhãn).
- Train: captcha tổng hợp (`captcha_synth.py`, cần font Windows `/mnt/c/Windows/Fonts`)
  + 552 captcha thật gán tay + 1036 captcha tự gán nhãn (model cũ đọc với độ tin ≥0,99). Lệnh:
  `python captcha_model.py train --resume --steps 10000 --lr 5e-4 --real-every 2 --real <train_all> --test <test_all>`
- Dữ liệu captcha đã gán nhãn + bản model 92,9% lưu **ngoài repo** trên máy:
  `/mnt/d/GenAi/shedule/captcha_data/` (tên file = `NHÃN_xxx.jpg`): `train_all/` (1588), `test_all/` (190),
  `raw/` (2000 ảnh chưa nhãn), bản model `captcha_model_96.3.pt`.

### Workflow `run_bot.yml`
- Input `dang_nhap` (`cu`/`moi`, mặc định `cu`): `moi` thì cài `requirements-captcha.txt` (torch CPU)
  và đặt `TLU_LOGIN_MODE=moi`. Lịch tự động (cron) vẫn chạy `cu`.
- Input `chan_doan`: `0` bình thường; `1` in script trang đăng nhập rồi dừng (không gửi form);
  `2` đăng nhập rồi tải các trang dữ liệu, **mã hoá** (RSA-OAEP + AES-GCM, khoá công khai
  `diag_pubkey.pem`) thành artifact `chan-doan` (giữ 1 ngày). Log Actions công khai, nên tuyệt đối
  không in dữ liệu cá nhân ra log.
- Khoá giải mã + script: `/mnt/d/GenAi/shedule/.diag_key/`
  (`python decrypt.py trang.bin diag_priv.pem <thư_mục_ra>`). Mất khoá thì tạo cặp khoá mới và
  thay `diag_pubkey.pem`.

## Bản đồ dữ liệu trên cổng mới (sau khi đăng nhập)

Mọi API trả **HTML** (không phải JSON). Mã học kỳ (`pIdDot`): 11=1_2024_2025, 12=2_2024_2025,
13=1_2025_2026, 14=2_2025_2026, **15=Học kỳ 1 2026-2027, 16=Học kỳ 2 2026-2027**
(lấy từ `<select id="IDDot">` trên trang, nên đọc động thay vì ghi cứng).

| Dữ liệu | Gọi | Ghi chú |
|---|---|---|
| Lịch cả học kỳ | `POST /SinhVien/GetDanhSachLichTheoTienDo` `pIdDot=<id>&pLoaiLich=<0 tất cả / 1 học / 2 thi>` | Bảng cột: STT, Mã học phần, Tên môn, Số TC, **Thứ, Tiết (2 cột từ–đến), Loại lịch, Phòng, Nhóm, Giờ, Hình thức thi, Số báo danh**, Bắt đầu, Kết thúc, Giảng viên. Trống → "Không có dữ liệu hiển thị". |
| Lịch theo tuần | `POST /SinhVien/GetDanhSachLichTheoTuan` `pNgayHienTai=<ms epoch hoặc dd/MM/yyyy>&pLoaiLich=<0/1/2>` | Bảng 7 cột Thứ 2..CN (có ngày) × 3 hàng Sáng/Chiều/Tối; hidden `firstDateOffWeek`. Lịch thi có class `color-lichthi-chinhthuc`. |
| Cấm thi | `POST /SinhVien/GetDsCamThi` (cùng tham số lịch tuần) | Hiện trả rỗng. |
| Học phí / công nợ | `POST /SinhVien/GetDanhSachCongNoSinhVien` `pIdDot=<id hoặc rỗng>&pLoaiCongNo=NaN&k=` | Nhiều bảng; bảng tổng cuối: Mã, Nội dung thu, Số TC, Trạng thái ĐK, Số tiền, Đã nộp, Khấu trừ, **Công nợ**, Trạng thái ("Đã nộp"/"Nộp đủ"); dòng "Tổng :". |
| Điểm | `GET /ket-qua-hoc-tap.html` | Bảng: STT, Mã lớp học phần, Tên môn, Số TC, TB thường kỳ, Điểm thi, Điểm tổng kết, Thang điểm 4, Điểm chữ, Đạt. Thêm: `/SinhVienDiem/ChiTietKetQuaHocTapMon`, `/SinhVien/ThongKeKetQuaHocTapTheoDot?pIDDot=`. |
| Khác | `/lich-theo-tien-do.html`, `/lich-theo-tuan.html`, `/cong-no-sinh-vien.html`, `/phieu-thu-tong-hop.html`, `/thong-tin-diem-danh.html` | Trang khung; dữ liệu nạp qua AJAX ở trên. |

## Việc cần làm khi nhắn "cập nhật" (giai đoạn 2)

1. **Kiểm tra cổng mới đã có lịch chưa**: chạy workflow `run_bot.yml` với `dang_nhap=moi`, `chan_doan=2`
   (sửa danh sách trang trong `_chan_doan_sau_dang_nhap` nếu cần), tải artifact, giải mã trên máy,
   xem `GetDanhSachLichTheoTienDo` của học kỳ 16 có dòng dữ liệu chưa. Chưa có thì báo lại, chưa chuyển.
2. **Viết lớp đọc dữ liệu mới** (vd `SvTluMoi`), trả về đúng cấu trúc các hàm cũ đang dùng
   (`lay_lich_hoc`, `lay_lich_thi`, `lay_hoc_phi`, `lay_diem`, `tach_buoi_hoc`, `tach_lich_thi`,
   `tach_hoc_phi`, `tach_diem`) để phần soạn tin / vẽ ảnh giữ nguyên. Parse theo **tên cột** trong
   `<th>`, không theo vị trí. Tiết → giờ dùng `GIO_TIET`. Viết test parse bằng HTML mẫu đã giải mã
   (giữ mẫu ngoài repo).
3. `main()` và các lệnh Telegram (`/tracuudiem`, `/lichthi`, `/hocphi`, `/lichhoc`): khi
   `LOGIN_MODE == "moi"` dùng lớp mới; bỏ `_kiem_tra_phien` gọi API cũ.
4. Đổi mặc định sang mới: `run_bot.yml` và `tra_cuu_diem.yml` đặt `TLU_LOGIN_MODE=moi` + cài
   `requirements-captcha.txt` cho cả lịch cron.
   **Giữ nguyên chế độ cũ** (`cu`, sinhvien1, `TLU_BASE_URL`...) trong code và workflow để quay lại khi
   cần; chỉ xoá web cũ khi chủ repo yêu cầu rõ (vd trường đóng sinhvien1 vĩnh viễn).
5. Dọn: gỡ chế độ chẩn đoán (`TLU_CHAN_DOAN`, `_chan_doan_sau_dang_nhap`, `diag_pubkey.pem`, bước
   upload artifact) khi không cần nữa; cập nhật README.
6. Nếu tỉ lệ captcha tụt (log `⚠️ [login mới] ... sai`), train thêm: ảnh bot đã đăng nhập được được
   lưu (đúng nhãn) ở `.bot_state/captcha_dung/` trong cache Actions; dữ liệu cũ ở
   `/mnt/d/GenAi/shedule/captcha_data/`.
7. Chạy thử `che_do=ngay`, đối chiếu tin Telegram với web, rồi merge `captcha-model` → `main`
   (hỏi chủ repo trước khi merge).
