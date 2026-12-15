"""
Tính năng thử nghiệm nhận diện ký tự trong ảnh (lệnh /captcha) của bot Telegram.

Tách riêng khỏi bot_telegram.py để bot chính KHÔNG cần torch/numpy:
chỉ khi dùng tới tính năng này mới import model (captcha_model.py).

Cài thêm thư viện:
    pip install -r requirements-captcha.txt

Chạy thử với 1 ảnh trên máy:
    python captcha_bot.py <duong_dan_anh> [duong_dan_weights]
    (hoặc: python bot_telegram.py captcha <duong_dan_anh> [duong_dan_weights])

Tùy chọn:
    CAPTCHA_WEIGHTS   đường dẫn file trọng số (mặc định captcha_model.pt cạnh file này)
"""

import os
import sys
from pathlib import Path

CAPTCHA_WEIGHTS = os.environ.get(
    "CAPTCHA_WEIGHTS", str(Path(__file__).resolve().parent / "captcha_model.pt")
)
_CAPTCHA_CACHE = {}


def _ngan_gon(loi, toi_da=300):
    s = " ".join(str(loi).split())
    return s if len(s) <= toi_da else s[:toi_da] + "…"


def _tai_model_captcha(weights_path=None):
    """Nạp (và cache) model từ captcha_model.py. Thiếu torch/numpy -> RuntimeError dễ hiểu."""
    try:
        import torch
        import captcha_model
    except ImportError as e:
        raise RuntimeError(
            f"Thiếu thư viện cho tính năng /captcha: {e}. Cài: pip install -r requirements-captcha.txt"
        ) from e

    duong_dan = str(weights_path or CAPTCHA_WEIGHTS)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    key = (duong_dan, device)
    if key not in _CAPTCHA_CACHE:
        model = captcha_model.load_weights(captcha_model.CaptchaModel(), duong_dan, device=device)
        _CAPTCHA_CACHE[key] = (captcha_model, model, device)
    return _CAPTCHA_CACHE[key]


def nhan_dien_anh_captcha(raw_bytes=None, image_path=None, weights_path=None):
    """Nhận diện ký tự từ bytes ảnh hoặc đường dẫn file. Trả (chuỗi, độ tin cậy thấp nhất)."""
    mod, model, device = _tai_model_captcha(weights_path)
    if raw_bytes is not None:
        return mod.predict_captcha_bytes(raw_bytes, model, device=device)
    if image_path is not None:
        return mod.predict_captcha(image_path, model, device=device)
    raise ValueError("Cần truyền raw_bytes hoặc image_path.")


def xu_ly_anh_captcha(tg, file_id):
    """Tải ảnh người dùng gửi qua Telegram, nhận diện và trả lời kết quả."""
    try:
        raw = tg.tai_anh(file_id)
        text, conf = nhan_dien_anh_captcha(raw_bytes=raw)
        tg.tin(f"🔍 Kết quả dự đoán: {text or '(trống)'}\n📊 Độ tin cậy thấp nhất: {conf:.1%}")
    except Exception as e:
        tg.tin(f"❌ Không nhận diện được ảnh: {tg._an_token(e)}")   # lỗi tải ảnh có URL chứa token


def chay_thu_captcha(argv):
    """python captcha_bot.py <duong_dan_anh> [duong_dan_weights]"""
    if not argv:
        print("❌ Cách dùng: python captcha_bot.py <duong_dan_anh> [duong_dan_weights]", flush=True)
        return 1
    image_path = argv[0]
    weights_path = argv[1] if len(argv) > 1 else None
    try:
        text, conf = nhan_dien_anh_captcha(image_path=image_path, weights_path=weights_path)
    except Exception as e:
        print(f"❌ Lỗi nhận diện ảnh: {_ngan_gon(e)}", flush=True)
        return 1
    print(f"🔍 Kết quả: {text or '(trống)'} (độ tin cậy thấp nhất: {conf:.1%})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(chay_thu_captcha(sys.argv[1:]))
