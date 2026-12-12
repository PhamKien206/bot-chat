/**
 * Cloudflare Worker: nhận lệnh Telegram qua webhook và gọi GitHub Actions chạy NGAY.
 *
 *   Telegram ──webhook──▶ Worker ──workflow_dispatch──▶ tra_cuu_diem.yml / run_bot.yml ──▶ bot trả lời (≈30–60 giây)
 *
 * Biến của Worker (Settings → Variables and Secrets):
 *   TELE_BOT_TOKEN  (Secret)  token bot từ BotFather
 *   GH_TOKEN        (Secret)  fine-grained token GitHub, repo bot-chat, quyền Actions: Read and write
 *   TELE_CHAT_ID    (Text)    chat ID của bạn (chỉ chat này được dùng lệnh)
 *   GH_REPO         (Text, không bắt buộc) mặc định PhamKien206/bot-chat
 *
 * Cài đặt: deploy xong, mở https://<tên-worker>.<tài-khoản>.workers.dev/setup một lần
 * để Telegram bắt đầu gửi tin tới Worker.
 */

const REPO_MAC_DINH = "PhamKien206/bot-chat";
const WORKFLOW = "tra_cuu_diem.yml";
const LENH = {
  lichhoc: "Gửi lại lịch học hôm nay (/lichhoc mai: ngày mai)",
  tracuudiem: "Xem điểm các môn và GPA",
  lichthi: "Xem lịch thi sắp tới",
  hocphi: "Xem học phí còn phải đóng",
  help: "Các lệnh của bot",
};
// Lệnh cần đăng nhập web trường -> chạy trên GitHub Actions (workflow, inputs, tin báo đang làm).
const CHAY_GITHUB = {
  // Chạy lại đúng tin buổi sáng (run_bot.yml lưu trạng thái nên không báo trùng lịch thi/học phí).
  // "/lichhoc" = hôm nay, "/lichhoc mai" = ngày mai.
  lichhoc: ["run_bot.yml", { che_do: "auto", tu_dong: "false", ngay_bao: "homnay" }, "⏳ Đang lấy lịch học, khoảng 1 phút nữa có kết quả…"],
  tracuudiem: [WORKFLOW, { lenh: "tracuudiem" }, "⏳ Đang tra cứu điểm, khoảng 1 phút nữa có kết quả…"],
  lichthi: [WORKFLOW, { lenh: "lichthi" }, "⏳ Đang tra cứu lịch thi, khoảng 1 phút nữa có kết quả…"],
  hocphi: [WORKFLOW, { lenh: "hocphi" }, "⏳ Đang tra cứu học phí, khoảng 1 phút nữa có kết quả…"],
};

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (!env.TELE_BOT_TOKEN) return text("Thiếu secret TELE_BOT_TOKEN", 500);
    const bi_mat = await maBiMat(env.TELE_BOT_TOKEN);

    // Đặt webhook: Telegram gửi mọi tin nhắn tới /telegram kèm mã bí mật.
    if (url.pathname === "/setup") {
      const kq = await telegram(env, "setWebhook", {
        url: `${url.origin}/telegram`,
        secret_token: bi_mat,
        allowed_updates: ["message"],
      });
      await telegram(env, "setMyCommands", {
        commands: Object.entries(LENH).map(([command, description]) => ({ command, description })),
      });
      const thieu = ["GH_TOKEN", "TELE_CHAT_ID"].filter((k) => !env[k]);
      return text(
        (kq.ok ? "✅ Đã đặt webhook. Gõ /tracuudiem trong Telegram để thử." : `❌ Lỗi: ${JSON.stringify(kq)}`) +
          (thieu.length ? `\n⚠️ Còn thiếu biến: ${thieu.join(", ")}` : ""),
        kq.ok ? 200 : 500,
      );
    }

    if (url.pathname === "/telegram" && req.method === "POST") {
      // Chỉ nhận request thật từ Telegram (có đúng mã bí mật).
      if (req.headers.get("X-Telegram-Bot-Api-Secret-Token") !== bi_mat) return text("forbidden", 403);
      let update;
      try {
        update = await req.json();
      } catch {
        return text("ok");
      }
      const msg = update.message || {};
      // Chỉ trả lời đúng chat của bạn: người lạ tìm thấy bot cũng không xem được điểm.
      if (String(msg.chat?.id) !== String(env.TELE_CHAT_ID)) return text("ok");
      const chu = (msg.text || "").trim();
      if (!chu.startsWith("/")) return text("ok");
      const [dau, them = ""] = chu.split(/\s+/);
      const lenh = dau.slice(1).split("@")[0].toLowerCase();
      ctx.waitUntil(xuLy(env, lenh, them.toLowerCase()));
      return text("ok"); // trả lời Telegram ngay, phần còn lại chạy nền
    }

    return text("Bot lịch học: Worker nhận lệnh Telegram đang chạy.");
  },
};

async function xuLy(env, lenh, them) {
  if (!CHAY_GITHUB[lenh]) {
    await telegram(env, "sendMessage", {
      chat_id: env.TELE_CHAT_ID,
      text: "🤖 Các lệnh:\n" + Object.entries(LENH).map(([k, v]) => `/${k} - ${v}`).join("\n"),
    });
    return;
  }
  const [workflow, inputs_goc, dang_lam] = CHAY_GITHUB[lenh];
  const inputs = { ...inputs_goc };
  if (lenh === "lichhoc" && ["mai", "ngaymai"].includes(them)) inputs.ngay_bao = "ngaymai";
  const r = await fetch(
    `https://api.github.com/repos/${env.GH_REPO || REPO_MAC_DINH}/actions/workflows/${workflow}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GH_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "bot-lich-hoc-worker",
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ ref: "main", inputs }),
    },
  );
  const tin = r.status === 204
    ? dang_lam
    : `❌ Không gọi được GitHub (HTTP ${r.status}). Kiểm tra secret GH_TOKEN của Worker.\n${(await r.text()).slice(0, 200)}`;
  await telegram(env, "sendMessage", { chat_id: env.TELE_CHAT_ID, text: tin });
}

async function telegram(env, method, data) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELE_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
  try {
    return await r.json();
  } catch {
    return { ok: false, status: r.status };
  }
}

// Mã bí mật webhook suy ra từ token bot (SHA-256), nên không cần thêm biến nào.
async function maBiMat(token) {
  const bam = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("webhook:" + token));
  return [...new Uint8Array(bam)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 48);
}

function text(noi_dung, status = 200) {
  return new Response(noi_dung, { status, headers: { "Content-Type": "text/plain; charset=utf-8" } });
}
