// 登入主題的互動行為。全部以事件委派掛在 document 上：頁面有哪些表單、欄位，不必逐頁接線，
// 新增的頁面自動受惠。沒有 JS 時每一頁仍可用（表單正常送出、密碼欄維持遮蔽）。
(() => {
  'use strict';

  const live = document.getElementById('chepb-live');
  const announce = (text) => { if (live) live.textContent = text; };

  // ── 送出：同一張表單只送一次，並讓使用者看見「送出中」 ──────────────────────────────
  // 不 disable 按鈕：停用的控制項不會被送出，按鈕自己的 name／value（取消 cancel-aia、確認登出
  // confirmLogout）會跟著消失，Keycloak 就不知道使用者按的是哪一顆。改成第二次 submit 事件直接擋掉，
  // 外觀由 [aria-busy="true"] 負責。雙擊登入若送出兩次，第二次會帶著已被消耗的 session_code，
  // 變成「頁面已逾時」。
  const busyOff = () => {
    document.querySelectorAll('form[aria-busy]').forEach((f) => f.removeAttribute('aria-busy'));
    document.querySelectorAll('[type=submit][aria-busy]').forEach((b) => b.removeAttribute('aria-busy'));
    announce('');
  };
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
    if (form.getAttribute('aria-busy') === 'true') { event.preventDefault(); return; }
    form.setAttribute('aria-busy', 'true');
    (event.submitter ?? form.querySelector('[type=submit]'))?.setAttribute('aria-busy', 'true');
    announce(live?.dataset.busy ?? '');
  });
  // 從 bfcache 返回時頁面不會重新載入，busy 狀態要自己還原，否則按鈕永遠卡住。
  addEventListener('pageshow', (event) => { if (event.persisted) busyOff(); });

  // ── 顯示／隱藏密碼 ─────────────────────────────────────────────────────────────
  document.addEventListener('click', (event) => {
    const toggle = event.target.closest?.('.chepb-eye-toggle');
    if (!toggle) return;
    const input = document.getElementById(toggle.getAttribute('aria-controls'));
    if (!input) return;
    const reveal = input.type === 'password';
    input.type = reveal ? 'text' : 'password';
    toggle.setAttribute('aria-pressed', String(reveal));
  });

  // ── 一次性驗證碼欄位 ───────────────────────────────────────────────────────────
  // 中日文輸入法的全形模式下數字鍵送出 U+FF10–FF19；貼上常帶空白（「123 456」）。兩者都在 input 事件
  // 正規化成半形數字——不用 maxlength，否則貼上的空白也算長度，「123 456」會被截成「123 45」。
  // data-digits 是 realm 的 OTP 位數（設定頁才有；登入頁不知道就不截）。
  const normalizeOtp = (input) => {
    const digits = Number(input.dataset.digits) || Infinity;
    const clean = input.value
      .replace(/[０-９]/g, (c) => String.fromCharCode(c.charCodeAt(0) - 0xfee0))
      .replace(/\D/g, '')
      .slice(0, digits);
    if (clean !== input.value) input.value = clean;
  };
  document.addEventListener('input', (event) => {
    const input = event.target;
    if (input.matches?.('[data-otp]') && !event.isComposing) normalizeOtp(input);
  });
  document.addEventListener('compositionend', (event) => {
    if (event.target.matches?.('[data-otp]')) normalizeOtp(event.target);
  });

  // 主流 OTP 樣式：N 個分格只是「顯示」，真正的輸入仍是同一個 <input>（透明、疊在格子上）。貼上、輸入法、
  // 簡訊／密碼管理員自動填入、螢幕閱讀器都照原本單一欄位運作，格子只鏡射它的值與游標位置。
  // 沒有 JS 時退回原本的單一欄位，不依賴格子。
  const DEFAULT_OTP_DIGITS = 6;
  document.querySelectorAll('input[data-otp]').forEach((input) => {
    const count = Number(input.dataset.digits) || DEFAULT_OTP_DIGITS;
    const wrap = document.createElement('div');
    wrap.className = 'chepb-otp';
    const cells = document.createElement('div');
    cells.className = 'chepb-otp-cells';
    cells.style.gridTemplateColumns = `repeat(${count}, minmax(0, 1fr))`;
    cells.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < count; i += 1) cells.append(Object.assign(document.createElement('span'), { className: 'chepb-otp-cell' }));
    input.before(wrap);
    wrap.append(cells, input);
    const render = () => {
      normalizeOtp(input);
      const value = input.value;
      const focused = document.activeElement === input;
      const active = Math.min(value.length, count - 1);
      [...cells.children].forEach((cell, i) => {
        cell.textContent = value[i] ?? '';
        cell.classList.toggle('is-active', focused && i === active);
      });
    };
    ['input', 'focus', 'blur', 'compositionend'].forEach((type) => input.addEventListener(type, render));
    render();
  });

  // ── 行內驗證：確認欄位要與另一欄相同 ───────────────────────────────────────────
  // 離開欄位時才檢查（打到一半就罵人是干擾），標示過之後改成即時更新。伺服器端仍會驗證，這裡只是少一趟往返。
  const checkMatch = (input) => {
    const other = document.getElementById(input.dataset.match);
    const slot = document.getElementById(`${input.id}-error`);
    if (!other || !slot) return true;
    const bad = input.value !== '' && other.value !== '' && input.value !== other.value;
    if (bad) {
      input.setAttribute('aria-invalid', 'true');
      input.setAttribute('aria-describedby', slot.id);
      slot.textContent = input.dataset.mismatch;
    } else if (slot.dataset.client === 'true' || !slot.textContent) {
      input.removeAttribute('aria-invalid');
      slot.textContent = '';
    }
    slot.dataset.client = String(bad);
    return !bad;
  };
  document.addEventListener('focusout', (event) => {
    if (event.target.matches?.('[data-match]')) checkMatch(event.target);
  });
  document.addEventListener('input', (event) => {
    const input = event.target;
    if (input.matches?.('[data-match]') && input.getAttribute('aria-invalid') === 'true') checkMatch(input);
    // 改了來源欄位，確認欄位若已被標示，連動重算
    document.querySelectorAll(`[data-match="${input.id}"][aria-invalid="true"]`).forEach(checkMatch);
  });
  document.addEventListener('submit', (event) => {
    const bad = [...event.target.querySelectorAll?.('[data-match]') ?? []].filter((i) => !checkMatch(i));
    if (bad.length) { event.preventDefault(); bad[0].focus(); }
  }, true); // capture：先於上面的送出鎖，驗證沒過就不該進入 busy

  // ── 複製金鑰 ───────────────────────────────────────────────────────────────────
  const copyStatus = document.getElementById('totpCopyStatus');
  let copyTimer;
  document.addEventListener('click', async (event) => {
    const button = event.target.closest?.('[data-copy-target]');
    if (!button || !copyStatus) return;
    clearTimeout(copyTimer);
    try {
      await navigator.clipboard.writeText(document.getElementById(button.dataset.copyTarget).textContent.trim());
      copyStatus.textContent = copyStatus.dataset.ok;
    } catch {
      copyStatus.textContent = copyStatus.dataset.fail;
    }
    copyTimer = setTimeout(() => { copyStatus.textContent = ''; }, 2500);
  });

  // ── 觸控裝置：金鑰預設展開 ─────────────────────────────────────────────────────
  // 手機上沒辦法「用自己掃自己的畫面」，手動輸入金鑰才是主要路徑，不該藏在折疊裡。
  if (matchMedia('(pointer: coarse)').matches) {
    document.querySelectorAll('details[data-open-on-touch]').forEach((d) => { d.open = true; });
  }
})();
