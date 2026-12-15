"""
Nhận diện CAPTCHA của sv.tlu.edu.vn bằng CRNN (CNN + BiGRU) + CTC.

- Ảnh màu (RGB): chữ xanh nhạt, nhiễu xanh đậm -> giữ màu giúp tách chữ khỏi nhiễu.
- CTC: đọc được chuỗi độ dài thay đổi (3-8 ký tự), không cố định số ký tự.

Cách dùng:
    # Train trên captcha tổng hợp (cần captcha_synth.py + font), tuỳ chọn thêm ảnh thật đã gán nhãn
    python captcha_model.py train --steps 30000 [--real thu_muc_anh_that]

    # Dự đoán
    python captcha_model.py predict --image a.jpg b.jpg

Ảnh thật để train/kiểm tra: tên file = nhãn, có thể thêm hậu tố "_n" (vd: O8B4.jpg, O8B4_2.jpg).
"""
import argparse
import io
import os
import random

import numpy as np
from PIL import Image
import torch
import torch.nn as nn
from torch.utils.data import DataLoader, Dataset, IterableDataset, get_worker_info

CHAR_MAP = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
CHAR_TO_IDX = {c: i + 1 for i, c in enumerate(CHAR_MAP)}   # 0 = blank của CTC
NUM_CLASSES = len(CHAR_MAP) + 1
MAX_LENGTH = 8
IMG_SIZE = (112, 36)            # (width, height)
IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")


# ----------------------------- ẢNH -----------------------------
def _prepare_image(img):
    """PIL -> float32 (3, H, W) trong [0, 1]."""
    rgb = img.convert("RGB").resize(IMG_SIZE, Image.Resampling.BILINEAR)
    return np.asarray(rgb, dtype=np.float32).transpose(2, 0, 1) / 255.0


def load_image(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Không tìm thấy ảnh: {path}")
    with Image.open(path) as img:
        return _prepare_image(img)


def load_image_bytes(raw_bytes):
    if not raw_bytes:
        raise ValueError("Dữ liệu ảnh trống.")
    with Image.open(io.BytesIO(raw_bytes)) as img:
        return _prepare_image(img)


def label_from_path(path):
    return os.path.splitext(os.path.basename(path))[0].split("_")[0].upper()


def is_valid_label(label):
    return 1 <= len(label) <= MAX_LENGTH and all(c in CHAR_TO_IDX for c in label)


def collect_image_paths(folder):
    return [os.path.join(folder, n) for n in sorted(os.listdir(folder))
            if n.lower().endswith(IMG_EXTS) and is_valid_label(label_from_path(n))]


# ----------------------------- MODEL -----------------------------
def _khoi(cin, cout):
    return nn.Sequential(nn.Conv2d(cin, cout, 3, padding=1), nn.BatchNorm2d(cout), nn.ReLU(inplace=True))


class CaptchaModel(nn.Module):
    """CRNN: (B, 3, 36, 112) -> (T=28, B, NUM_CLASSES) log-prob cho CTC."""

    def __init__(self, num_classes=NUM_CLASSES, hidden=128):
        super().__init__()
        self.conv = nn.Sequential(
            _khoi(3, 32), nn.MaxPool2d(2),                  # 18 x 56
            _khoi(32, 64), nn.MaxPool2d(2),                 # 9 x 28
            _khoi(64, 128), _khoi(128, 128), nn.MaxPool2d((3, 1)),   # 3 x 28
            _khoi(128, 192),
        )
        self.rnn = nn.GRU(192 * 3, hidden, num_layers=2, bidirectional=True,
                          batch_first=False, dropout=0.2)
        self.fc = nn.Linear(hidden * 2, num_classes)

    def forward(self, x):
        f = self.conv(x)                                # (B, C, h, T)
        b, c, h, t = f.shape
        f = f.permute(3, 0, 1, 2).reshape(t, b, c * h)  # (T, B, C*h)
        f, _ = self.rnn(f)
        return self.fc(f).log_softmax(2)                # (T, B, K)


def ctc_decode(log_probs):
    """Giải mã tham lam. log_probs: (T, B, K) -> list[(text, conf)]."""
    probs = log_probs.exp()
    conf_t, ids = probs.max(2)                          # (T, B)
    out = []
    for bi in range(ids.shape[1]):
        seq, confs, prev = [], [], 0
        for ti, k in enumerate(ids[:, bi].tolist()):
            if k != 0 and k != prev:
                seq.append(CHAR_MAP[k - 1])
                confs.append(conf_t[ti, bi].item())
            prev = k
        out.append(("".join(seq), min(confs) if confs else 0.0))
    return out


# ----------------------------- LƯU / NẠP -----------------------------
def save_weights(model, path):
    torch.save(model.state_dict(), path)


def load_weights(model, path, device="cpu"):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Không thấy file weights '{path}'. Hãy train trước.")
    state_dict = torch.load(path, map_location=device, weights_only=True)
    try:
        model.load_state_dict(state_dict)
    except RuntimeError as e:
        raise RuntimeError(f"File '{path}' không khớp kiến trúc model hiện tại. Hãy train lại.") from e
    model.to(device).eval()
    return model


# ----------------------------- DỰ ĐOÁN -----------------------------
def _predict_array(arr, model, device="cpu"):
    model.eval()
    x = torch.from_numpy(arr).unsqueeze(0).to(device)
    with torch.no_grad():
        return ctc_decode(model(x))[0]


def predict_captcha(image_path, model, device="cpu"):
    """Trả về (chuỗi dự đoán, độ tin cậy thấp nhất trong các ký tự)."""
    return _predict_array(load_image(image_path), model, device=device)


def predict_captcha_bytes(raw_bytes, model, device="cpu"):
    return _predict_array(load_image_bytes(raw_bytes), model, device=device)


# ----------------------------- DỮ LIỆU -----------------------------
class SynthDataset(IterableDataset):
    def __init__(self, seed=0):
        self.seed = seed

    def __iter__(self):
        import captcha_synth
        wi = get_worker_info()
        rng = random.Random(self.seed * 1000 + (wi.id if wi else 0))
        while True:
            img, text = captcha_synth.make(rng=rng)
            yield torch.from_numpy(_prepare_image(img)), text


class RealDataset(Dataset):
    def __init__(self, paths, augment=False):
        self.paths = list(paths)
        self.augment = augment

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        path = self.paths[i]
        if not self.augment:
            return torch.from_numpy(load_image(path)), label_from_path(path)
        # Tăng cường nhẹ cho ảnh thật (ít ảnh -> dễ học thuộc): dịch, co giãn, đổi sáng.
        with Image.open(path) as img:
            img = img.convert("RGB")
            w, h = img.size
            dx, dy = random.randint(-4, 4), random.randint(-2, 2)
            sx, sy = random.uniform(0.92, 1.08), random.uniform(0.92, 1.08)
            img = img.transform((w, h), Image.Transform.AFFINE, (1 / sx, 0, -dx, 0, 1 / sy, -dy),
                                resample=Image.Resampling.BILINEAR, fillcolor=(245, 245, 245))
            arr = _prepare_image(img)
        arr = np.clip(arr * random.uniform(0.85, 1.15) + random.uniform(-0.06, 0.06), 0, 1).astype(np.float32)
        return torch.from_numpy(arr), label_from_path(path)


def collate(batch):
    xs = torch.stack([b[0] for b in batch])
    texts = [b[1] for b in batch]
    targets = torch.tensor([CHAR_TO_IDX[c] for t in texts for c in t], dtype=torch.long)
    lengths = torch.tensor([len(t) for t in texts], dtype=torch.long)
    return xs, targets, lengths, texts


def _vong_lap(loader):
    while True:
        yield from loader


def evaluate(model, xs, texts, device):
    model.eval()
    with torch.no_grad():
        preds = ctc_decode(model(xs.to(device)))
    return sum(p == t for (p, _), t in zip(preds, texts)) / max(1, len(texts)), preds


# ----------------------------- TRAIN -----------------------------
def train(args, device):
    torch.manual_seed(args.seed)
    model = CaptchaModel().to(device)
    if args.resume and os.path.isfile(args.weights):
        load_weights(model, args.weights, device)
        print("Tiếp tục từ", args.weights)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=args.lr, total_steps=args.steps, pct_start=0.1)
    ctc = nn.CTCLoss(blank=0, zero_infinity=True)

    synth = DataLoader(SynthDataset(args.seed), batch_size=args.batch_size, num_workers=args.workers,
                       collate_fn=collate, persistent_workers=args.workers > 0)
    synth_it = iter(synth)
    real_paths = collect_image_paths(args.real) if args.real else []
    real_it = (_vong_lap(DataLoader(RealDataset(real_paths, augment=True), batch_size=min(32, len(real_paths)),
                                    shuffle=True, collate_fn=collate)) if real_paths else None)
    print(f"Ảnh thật dùng để train: {len(real_paths)}")

    ds_val = iter(SynthDataset(args.seed + 999))
    val = collate([next(ds_val) for _ in range(1000)])
    test_paths = collect_image_paths(args.test) if args.test else []
    test = collate([RealDataset(test_paths)[i] for i in range(len(test_paths))]) if test_paths else None

    best = -1.0
    for step in range(1, args.steps + 1):
        model.train()
        if real_it is not None and step % args.real_every == 0:
            xs, tg, ln, _ = next(real_it)
        else:
            xs, tg, ln, _ = next(synth_it)
        lp = model(xs.to(device))
        loss = ctc(lp, tg, torch.full((xs.size(0),), lp.size(0), dtype=torch.long), ln)
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
        opt.step()
        sched.step()

        if step % args.eval_every == 0 or step == args.steps:
            acc, _ = evaluate(model, val[0], val[3], device)
            msg = f"step {step}/{args.steps} | loss {loss.item():.4f} | synth_acc {acc:.2%}"
            diem = acc
            if test is not None:
                tacc, preds = evaluate(model, test[0], test[3], device)
                msg += f" | real_acc {tacc:.2%} ({sum(p == t for (p, _), t in zip(preds, test[3]))}/{len(test[3])})"
                diem = tacc + acc * 1e-3
            if diem >= best:
                best = diem
                save_weights(model, args.weights)
                msg += "  *saved*"
            print(msg, flush=True)
    load_weights(model, args.weights, device)
    return model


def main():
    p = argparse.ArgumentParser(description="Train / dự đoán CAPTCHA")
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--steps", type=int, default=30000)
    t.add_argument("--batch-size", type=int, default=64)
    t.add_argument("--lr", type=float, default=2e-3)
    t.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    t.add_argument("--real", help="Thư mục ảnh thật đã gán nhãn để train cùng")
    t.add_argument("--test", help="Thư mục ảnh thật đã gán nhãn để chấm điểm")
    t.add_argument("--real-every", type=int, default=3, help="Cứ N bước thì 1 bước dùng ảnh thật")
    t.add_argument("--eval-every", type=int, default=1000)
    t.add_argument("--weights", default="captcha_model.pt")
    t.add_argument("--resume", action="store_true")
    t.add_argument("--seed", type=int, default=42)
    pr = sub.add_parser("predict")
    pr.add_argument("--image", nargs="+", required=True)
    pr.add_argument("--weights", default="captcha_model.pt")
    args = p.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print("Device:", device)
    if args.cmd == "train":
        train(args, device)
        print("Đã lưu weights tốt nhất vào", args.weights)
    else:
        model = load_weights(CaptchaModel(), args.weights, device=device)
        for path in args.image:
            text, conf = predict_captcha(path, model, device=device)
            print(f"{path}: {text}  (độ tin cậy thấp nhất: {conf:.1%})")


if __name__ == "__main__":
    main()
