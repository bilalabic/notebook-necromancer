# Telegram message templates (send_message session="telegram", format="markdown")

send_message has no HTML parse mode; format="markdown" renders **bold**, _italic_ and `code`.

## Language rules (user, steer-725eb5c0)

- Natural, clear Turkish with correct letters. Technical terms stay as they are (PR, branch,
  merge, CI, worktree, step, review, builder), but no sentence is half English.
- The first time a plan appears in a message, add what it does in parentheses:
  resolver (kaynak bulucu), link-pulse (link kontrolü), code-pulse (notebook çalıştırma),
  repair-loop (onarım döngüsü), verifier (doğrulayıcı), reports (raporlar),
  scheduler-events (zamanlayıcı ve bildirimler), necromancer-mcp (MCP sunucusu),
  web-panel (panel). worker-foundation (worker altyapısı).
- Summarise per plan as "x/y adım". No slot numbers, no step-by-step lists.
- Short lines, an empty line between sections, at most about 15 lines.
- Progress bar: 10 cells, round(done/total*10) cells ▓, the rest ░; percentage rounded.
- Count plan steps only (249 in total); ad-hoc review-fix steps are not counted.

## 15-minute status

🧟 **Necromancer · Durum raporu**  _HH:MM_

📊 **Genel ilerleme**
▓▓▓░░░░░░░ %27 · 68/249 adım (+3, son 15 dk)

✅ **Tamamlananlar**
• <plans on main> main'de
• <plan>: x/y adım   (plans that moved since the last status)

⚙️ **Şu an çalışanlar** (N builder)
• <plan (açıklama)>: what is being done, in one short clause
• <plan>: x/y · <plan>: x/y

🔀 **PR'lar**
• #n <plan>: state in a few words   (or "Yeni PR yok")

⚠️ **Dikkat**
• Short description + what I am doing. If nothing: "Sorun yok".

🙋 **Senden beklenenler**
• What the user must do, in one line each (details were sent as their own message). If nothing: "Yok".

🎯 **Tahmini bitiş**: <day> ~HH:MM (gerçek hıza göre)

## Something only the user can do (steer-cae4d150)

Send it at once as its own message, never wait silently. Do it yourself whenever you can.

🙋 **Senden bekleniyor:** <what, in one line>
<where to click or the exact command, in a code block>
Neden: <why it matters, one line>

## Instant alerts (one line)

✅ **Main'e girdi:** <plan (açıklama)> · PR #n
🔀 **PR açıldı:** #n <plan (açıklama)>   /   🔀 **PR birleşti:** #n <plan>
🏁 **Plan bitti:** <plan (açıklama)> · review'a gidiyor
🚧 **Plan bloklandı:** <plan (açıklama)> · <reason>, <what I do>
⛔ **Review BLOCK:** <plan (açıklama)> · N kritik hata, düzeltiliyor
