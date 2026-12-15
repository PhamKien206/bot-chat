"""
Nhận diện CAPTCHA bằng CNN nhiều head (mỗi vị trí ký tự có 1 head riêng).

Cách dùng:
    # Train: thư mục chứa ảnh, tên file = nhãn (vd: ab3x9z.png)
    python captcha_model.py train --data duong_dan/thu_muc_anh --epochs 30

    # Dự đoán 1 hoặc nhiều ảnh
    python captcha_model.py predict --image a.png b.png
"""
import argparse
import io
import os
import random

import numpy as np
from PIL import Image
import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader

CHAR_MAP = "0123456789abcdefghijklmnopqrstuvwxyz"
CHAR_TO_IDX = {c: i for i, c in enumerate(CHAR_MAP)}
NUM_CHARS = len(CHAR_MAP)
PAD_IDX = NUM_CHARS            # lớp "trống" cho vị trí thừa khi nhãn < MAX_LENGTH
NUM_CLASSES = NUM_CHARS + 1    # 36 ký tự + 1 lớp trống => model học được cả "trống"
MAX_LENGTH = 6
IMG_SIZE = (100, 40)           # (width, height)
IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")


# ----------------------------- TIỆN ÍCH ẢNH -----------------------------
def _prepare_image(img):
    """Chuyển ảnh PIL sang grayscale, resize về IMG_SIZE và chuẩn hoá [0, 1]."""
    gray = img.convert("L").resize(IMG_SIZE, Image.Resampling.BILINEAR)
    return np.asarray(gray, dtype=np.float32) / 255.0


def load_image(path):
    """Đọc ảnh từ file, trả về mảng float32 (H, W)."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Không tìm thấy ảnh: {path}")
    with Image.open(path) as img:
        return _prepare_image(img)


def load_image_bytes(raw_bytes):
    """Đọc ảnh từ bytes (vd: tải về từ Telegram), trả về mảng float32 (H, W)."""
    if not raw_bytes:
        raise ValueError("Dữ liệu ảnh trống.")
    with Image.open(io.BytesIO(raw_bytes)) as img:
        return _prepare_image(img)


def label_from_path(path):
    return os.path.splitext(os.path.basename(path))[0].lower()


def is_valid_label(label):
    return 1 <= len(label) <= MAX_LENGTH and all(c in CHAR_TO_IDX for c in label)


def encode_label(label):
    ids = [CHAR_TO_IDX[c] for c in label]
    return ids + [PAD_IDX] * (MAX_LENGTH - len(ids))


def collect_image_paths(folder):
    """Lấy các ảnh có tên file hợp lệ làm nhãn, báo các file bị bỏ qua."""
    paths, skipped = [], []
    for name in sorted(os.listdir(folder)):
        if not name.lower().endswith(IMG_EXTS):
            continue
        if is_valid_label(label_from_path(name)):
            paths.append(os.path.join(folder, name))
        else:
            skipped.append(name)
    if skipped:
        print(f"Bỏ qua {len(skipped)} file có tên không hợp lệ "
              f"(cần 1-{MAX_LENGTH} ký tự trong a-z, 0-9), vd: {skipped[:5]}")
    return paths


# ----------------------------- MODEL -----------------------------
class CaptchaModel(nn.Module):
    """CNN nhẹ cho CAPTCHA tối đa 6 ký tự, ảnh 40x100 grayscale."""

    def __init__(self, num_classes=NUM_CLASSES, max_length=MAX_LENGTH,
                 feat_width=12, dropout=0.3):
        super().__init__()
        self.max_length = max_length
        self.num_classes = num_classes

        # Input: (B, 1, 40, 100)
        self.conv = nn.Sequential(
            nn.Conv2d(1, 32, 3, padding=1), nn.BatchNorm2d(32), nn.ReLU(),
            nn.MaxPool2d(2),                                  # 20 x 50
            nn.Conv2d(32, 64, 3, padding=1), nn.BatchNorm2d(64), nn.ReLU(),
            nn.MaxPool2d(2),                                  # 10 x 25
            nn.Conv2d(64, 128, 3, padding=1), nn.BatchNorm2d(128), nn.ReLU(),
            nn.MaxPool2d(2),                                  # 5 x 12
        )

        # Giữ chiều ngang (12 cột) để phân biệt vị trí ký tự.
        self.pool = nn.AdaptiveAvgPool2d((1, feat_width))     # (B, 128, 1, 12)
        self.dropout = nn.Dropout(dropout)
        feat_dim = 128 * feat_width
        self.heads = nn.ModuleList([
            nn.Linear(feat_dim, num_classes) for _ in range(max_length)
        ])

    def forward(self, x):
        x = self.conv(x)
        x = self.dropout(self.pool(x).flatten(1))  # (B, 1536)
        logits = torch.stack(
            [head(x) for head in self.heads], dim=1
        )                                           # (B, max_length, num_classes)
        return logits


# ----------------------------- DATASET -----------------------------
class CaptchaDataset(Dataset):
    """Tên file = nhãn, ví dụ: ab3x9z.png"""

    def __init__(self, image_paths):
        self.image_paths = list(image_paths)
        bad = [p for p in self.image_paths if not is_valid_label(label_from_path(p))]
        if bad:
            raise ValueError(f"{len(bad)} file có nhãn không hợp lệ, vd: {bad[:3]}. "
                             f"Dùng collect_image_paths() để lọc trước.")

    def __len__(self):
        return len(self.image_paths)

    def __getitem__(self, idx):
        path = self.image_paths[idx]
        x = torch.from_numpy(load_image(path)).unsqueeze(0)   # (1, H, W)
        y = torch.tensor(encode_label(label_from_path(path)), dtype=torch.long)
        return x, y


# ----------------------------- LOSS -----------------------------
def multi_slot_loss(logits, targets, criterion):
    """CrossEntropy trên mọi vị trí (bao gồm lớp trống PAD_IDX)."""
    B, L, C = logits.shape
    return criterion(logits.reshape(B * L, C), targets.reshape(B * L))


# ----------------------------- TRAIN -----------------------------
def save_weights(model, path):
    torch.save(model.state_dict(), path)


def load_weights(model, path, device="cpu"):
    if not os.path.isfile(path):
        raise FileNotFoundError(
            f"Không thấy file weights '{path}'. Hãy train trước: "
            f"python captcha_model.py train --data <thu_muc_anh>")
    state_dict = torch.load(path, map_location=device, weights_only=True)
    try:
        model.load_state_dict(state_dict)
    except RuntimeError as e:
        raise RuntimeError(
            f"File '{path}' không khớp kiến trúc model hiện tại "
            f"(có thể được train bằng phiên bản code cũ). Hãy train lại.") from e
    model.to(device).eval()
    return model


def evaluate(model, loader, criterion, device):
    model.eval()
    total_loss, exact, char_ok, char_total = 0.0, 0, 0, 0
    with torch.no_grad():
        for x, y in loader:
            x, y = x.to(device), y.to(device)
            logits = model(x)
            total_loss += multi_slot_loss(logits, y, criterion).item() * x.size(0)
            preds = logits.argmax(dim=2)
            exact += (preds == y).all(dim=1).sum().item()
            char_ok += (preds == y).sum().item()
            char_total += y.numel()
    n = len(loader.dataset)
    return total_loss / n, exact / n, char_ok / char_total


def train_model(model, train_loader, val_loader=None,
                epochs=20, lr=1e-3, device="cpu",
                save_path="captcha_model.pt", patience=5):
    model.to(device)
    criterion = nn.CrossEntropyLoss()
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="min", factor=0.5, patience=2
    )
    non_blocking = str(device).startswith("cuda")

    best_val = float("inf")
    bad_epochs = 0

    for epoch in range(1, epochs + 1):
        # ---- Train ----
        model.train()
        train_loss = 0.0
        for x, y in train_loader:
            x = x.to(device, non_blocking=non_blocking)
            y = y.to(device, non_blocking=non_blocking)
            optimizer.zero_grad()
            loss = multi_slot_loss(model(x), y, criterion)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 5.0)
            optimizer.step()
            train_loss += loss.item() * x.size(0)
        train_loss /= len(train_loader.dataset)
        log = f"Epoch {epoch:02d}/{epochs:02d} | train: {train_loss:.4f}"

        # ---- Eval ----
        if val_loader is not None:
            val_loss, acc, char_acc = evaluate(model, val_loader, criterion, device)
            log += (f" | val: {val_loss:.4f} | exact_acc: {acc:.2%}"
                    f" | char_acc: {char_acc:.2%}")

            scheduler.step(val_loss)
            if val_loss < best_val:
                best_val = val_loss
                bad_epochs = 0
                save_weights(model, save_path)
                log += "  *saved*"
            else:
                bad_epochs += 1
        else:
            save_weights(model, save_path)

        print(log, flush=True)
        if val_loader is not None and bad_epochs >= patience:
            print(f"Early stopping tại epoch {epoch}")
            break

    load_weights(model, save_path, device=device)
    return model


# ----------------------------- PREDICT -----------------------------
def _predict_array(arr, model, char_map=CHAR_MAP, device="cpu"):
    """Dự đoán từ mảng float32 (H, W) đã chuẩn hoá."""
    model.eval()
    x = torch.from_numpy(arr).unsqueeze(0).unsqueeze(0).to(device)  # (1, 1, H, W)
    with torch.no_grad():
        probs = model(x).softmax(dim=2)[0]                          # (L, C)
        conf, ids = probs.max(dim=1)
    text = "".join(char_map[i] for i in ids.tolist() if i < len(char_map))
    return text, conf.min().item()


def predict_captcha(image_path, model, char_map=CHAR_MAP, device="cpu"):
    """Trả về (chuỗi dự đoán, độ tin cậy thấp nhất trong các ký tự)."""
    return _predict_array(load_image(image_path), model, char_map=char_map, device=device)


def predict_captcha_bytes(raw_bytes, model, char_map=CHAR_MAP, device="cpu"):
    """Dự đoán trực tiếp từ bytes ảnh (tiện cho Telegram bot)."""
    return _predict_array(load_image_bytes(raw_bytes), model, char_map=char_map, device=device)


# ----------------------------- MAIN -----------------------------
def make_loader(paths, batch_size, shuffle, workers, device):
    return DataLoader(CaptchaDataset(paths), batch_size=batch_size, shuffle=shuffle,
                      num_workers=workers, pin_memory=(device == "cuda"))


def main():
    parser = argparse.ArgumentParser(description="Train / dự đoán CAPTCHA")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_train = sub.add_parser("train", help="Train model")
    p_train.add_argument("--data", required=True, help="Thư mục ảnh (tên file = nhãn)")
    p_train.add_argument("--val-data", help="Thư mục ảnh validation riêng (tuỳ chọn)")
    p_train.add_argument("--val-split", type=float, default=0.1,
                         help="Tỉ lệ tách validation nếu không có --val-data")
    p_train.add_argument("--epochs", type=int, default=30)
    p_train.add_argument("--batch-size", type=int, default=64)
    p_train.add_argument("--lr", type=float, default=1e-3)
    p_train.add_argument("--patience", type=int, default=5)
    p_train.add_argument("--workers", type=int, default=0 if os.name == "nt" else 2)
    p_train.add_argument("--weights", default="captcha_model.pt")
    p_train.add_argument("--seed", type=int, default=42)

    p_pred = sub.add_parser("predict", help="Dự đoán ảnh")
    p_pred.add_argument("--image", nargs="+", required=True)
    p_pred.add_argument("--weights", default="captcha_model.pt")

    args = parser.parse_args()
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print("Device:", device)

    if args.cmd == "train":
        random.seed(args.seed)
        torch.manual_seed(args.seed)

        paths = collect_image_paths(args.data)
        if args.val_data:
            train_paths, val_paths = paths, collect_image_paths(args.val_data)
        else:
            random.shuffle(paths)
            n_val = int(len(paths) * args.val_split)
            val_paths, train_paths = paths[:n_val], paths[n_val:]
        if not train_paths:
            raise SystemExit("Không có ảnh hợp lệ để train.")
        print(f"Train: {len(train_paths)} ảnh | Val: {len(val_paths)} ảnh")

        train_loader = make_loader(train_paths, args.batch_size, True, args.workers, device)
        val_loader = (make_loader(val_paths, args.batch_size, False, args.workers, device)
                      if val_paths else None)

        model = CaptchaModel()
        train_model(model, train_loader, val_loader, epochs=args.epochs, lr=args.lr,
                    device=device, save_path=args.weights, patience=args.patience)
        print(f"Đã lưu weights tốt nhất vào {args.weights}")

    else:  # predict
        model = load_weights(CaptchaModel(), args.weights, device=device)
        for path in args.image:
            text, conf = predict_captcha(path, model, device=device)
            print(f"{path}: {text}  (độ tin cậy thấp nhất: {conf:.1%})")


if __name__ == "__main__":
    main()
