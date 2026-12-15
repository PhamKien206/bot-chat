# Ghi chú học tập & hướng dẫn tự train mô hình nhận diện ảnh

## 1. Mục đích dự án
- Đây là bài tập/thử nghiệm cá nhân nhằm tìm hiểu cách xây dựng và huấn luyện mạng CNN nhiều head bằng **PyTorch** ([captcha_model.py](captcha_model.py)), sau đó tích hợp thử nghiệm vào bot Telegram cá nhân ([bot_telegram.py](bot_telegram.py)).
- Mọi quá trình huấn luyện và kiểm thử đều thực hiện **cục bộ trên máy cá nhân** với **dữ liệu ảnh tự tạo (synthetic) hoặc bộ ảnh học tập do chính người dùng chuẩn bị** (tên file là nhãn).
- Dự án **không** sử dụng để xâm nhập trái phép, tấn công, hay vượt qua cơ chế bảo vệ/xác thực của bất kỳ website bên thứ ba nào.

## 2. Cấu trúc dữ liệu huấn luyện
- Thư mục chứa ảnh (`.png`, `.jpg`, `.jpeg`, `.bmp`, `.webp`).
- Tên file chính là nhãn của ảnh (1–6 ký tự gồm `0-9`, `a-z`), ví dụ: `ab3x9z.png`, `02hm.png`.

## 3. Các lệnh train và kiểm thử cục bộ

### Bước 1: Cài đặt thư viện (khi chạy ở máy cá nhân)
Cần có Python cùng các gói `torch`, `numpy`, `pillow`, `requests`:
```powershell
pip install torch numpy pillow requests
```

### Bước 2: Train mô hình từ thư mục ảnh của bạn
```powershell
python captcha_model.py train --data <duong_dan_thu_muc_anh> --epochs 30 --weights captcha_model.pt
```
Nếu có thư mục ảnh validation riêng:
```powershell
python captcha_model.py train --data <thu_muc_train> --val-data <thu_muc_val> --epochs 30 --weights captcha_model.pt
```

### Bước 3: Kiểm thử dự đoán trên 1 ảnh
```powershell
python bot_telegram.py captcha <duong_dan_anh>
```
Hoặc gọi trực tiếp từ `captcha_model.py`:
```powershell
python captcha_model.py predict --image <duong_dan_anh> --weights captcha_model.pt
```

### Bước 4: Thử nghiệm qua bot Telegram cá nhân
Đặt các biến môi trường `TELE_BOT_TOKEN`, `TELE_CHAT_ID`, `MSV`, `PASS_TRUONG`, sau đó chạy:
```powershell
python bot_telegram.py lenh
```
Gửi lệnh `/captcha` kèm ảnh trên Telegram (chỉ chat khớp `TELE_CHAT_ID` mới được bot phản hồi).
