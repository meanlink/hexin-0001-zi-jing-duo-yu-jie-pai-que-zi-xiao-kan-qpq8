import { can, esc } from "../ui.js";
import { downloadManifest, glyphApi } from "./api.js";
import { currentProof, selectProof } from "./state.js";
import { results } from "./labels.js";
import { doAction, empty, feedback, fields, pilot, proofMark } from "./layout.js";

function receiptForm(manifest, faces) {
  const glyphs = [...new Set(manifest.files.flatMap(file => [...file.glyphs]))];
  return `<form data-receipt><h2>登记切割回单</h2>
    <p class="press-foot">回单的字和字体与已签发切割单对得上才计票；同一字按回单版本取最新，合格加一、返工扣一、撤回清零。</p>
    <label>回单编号<input name="receipt_no" pattern="[A-Z0-9][A-Z0-9\\-]+" placeholder="RC-1042" maxlength="24" required></label>
    <label>回单版本<input name="receipt_version" type="number" min="1" step="1" placeholder="1" required></label>
    <label>字符<select name="glyph">${glyphs.map(glyph => `<option value="${esc(glyph)}">${esc(glyph)}</option>`).join("")}</select></label>
    <label>回单字库<select name="face_code">${faces.map(face =>
      `<option value="${esc(face.code)}">${esc(face.family)} · ${esc(face.code)}</option>`).join("")}</select></label>
    <label>上机结果<select name="result">${Object.entries(results).map(([id, title]) =>
      `<option value="${id}">${title}</option>`).join("")}</select></label>
    <button type="submit">收妥回单</button>
  </form>`;
}

function receiptRows(receipts) {
  if (!receipts.length) return "<p>暂无回单。车间回单收妥后在此登记计票。</p>";
  return `<ul class="glyph-ledger">${receipts.map(item => `<li>
    <span><strong>${esc(item.receipt_no)} · ${esc(item.glyph)} · ${results[item.result] ?? esc(item.result)}</strong>
    <small>${esc(item.face_code)} · 回单 V${item.receipt_version} · ${item.effective ? "计票生效" : "已被更新回单取代"} · ${esc(item.received_by)}</small></span>
  </li>`).join("")}</ul>`;
}

export async function delivery(root) {
  const proofs = (await glyphApi.proofs()).filter(proof => proof.state === "locked");
  const chosen = currentProof(proofs);
  root.classList.add("glyph-work");
  const heading = pilot("审校签收与切割交付", "交付清单", "导出已锁稿的字体文件与字符对应表，供招牌绘制和下料。");
  if (!chosen) {
    root.innerHTML = heading + empty("当前没有已锁稿的铭牌。", "/#review", "前往审校");
    return;
  }
  const manifest = await glyphApi.manifest(chosen.code);
  const receipts = await glyphApi.receipts(chosen.code);
  const editable = can("operator", "admin");
  const faces = editable ? await glyphApi.faces() : [];
  const signedAt = new Date(manifest.locked_at).toLocaleString("zh-CN", {timeZone: "Asia/Shanghai"});
  root.innerHTML = heading + `<div class="press-grid"><section>
      <h2>字体文件与刻字批次</h2><ol class="glyph-manifest">
      ${manifest.files.map(file => `<li><span><strong>${esc(file.family)}</strong>
        <code>${esc(file.font_file)} · ${esc(file.face_code)}</code></span><span class="manifest-word">${esc(file.glyphs)}</span>
      </li>`).join("")}</ol>
      <button id="export" type="button">下载交付 CSV</button>
      <p data-feedback class="glyph-feedback" role="status" hidden></p>
      <h2>切割回单</h2>${receiptRows(receipts)}
      ${editable ? receiptForm(manifest, faces) : ""}
    </section><aside class="press-side">
      <label>锁稿归档<select data-proof-switch>${proofs.map(proof => `<option value="${esc(proof.code)}"
        ${proof.code === chosen.code ? "selected" : ""}>${esc(proof.code)} ｜ ${esc(proof.location)}</option>`).join("")}</select></label>
      ${proofMark(chosen)}
      <p class="press-foot">审校签字　${esc(manifest.locked_by)}<br>签发时间　${esc(signedAt)}</p>
    </aside></div>`;
  root.querySelector("[data-proof-switch]").onchange = async event => {
    selectProof(event.target.value);
    try {
      await delivery(root);
    } catch (error) {
      feedback(root)(error.message);
    }
  };
  const button = root.querySelector("#export");
  button.onclick = doAction(button, () => downloadManifest(manifest.code, manifest.revision), feedback(root));
  const form = root.querySelector("[data-receipt]");
  if (form) form.onsubmit = doAction(form.querySelector("button"), async () => {
    const body = {...fields(form), revision: manifest.revision};
    body.receipt_version = Number(body.receipt_version);
    const result = await glyphApi.receive(manifest.code, body);
    await delivery(root);
    const text = result.duplicated ? "同一回单已收妥，未重复计票。"
      : result.effective ? `回单已计票，该字该字库当前净票 ${result.net_votes}。`
      : "已有更新的回单版本，此单留档不计票。";
    feedback(root)(text);
  }, feedback(root));
}
