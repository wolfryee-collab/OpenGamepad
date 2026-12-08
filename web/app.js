const XUSB_BITS = {
  UP: 0x0001, DOWN: 0x0002, LEFT: 0x0004, RIGHT: 0x0008,
  START: 0x0010, BACK: 0x0020, LS: 0x0040, RS: 0x0080,
  LB: 0x0100, RB: 0x0200, GUIDE: 0x0400,
  A: 0x1000, B: 0x2000, X: 0x4000, Y: 0x8000,
};
const ALL_BUTTONS = Object.keys(XUSB_BITS);

let ws = null;
let profile = null;
let activeStick = "left_stick";
let lastTelemetry = null;
let curveDragIdx = -1;
let curveHoverIdx = -1;

// Circularity tracking
const circData = {
  left: { points: [], maxErrs: [] },
  right: { points: [], maxErrs: [] },
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.add("hidden"), 2600);
}

// --- Tabs ---
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "sticks") drawCurveEditor();
  });
});

// --- API Helpers ---
async function apiGet(url) {
  const r = await fetch(url);
  return r.json();
}
async function apiPost(url, body) {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.json();
}

function pushProfileLive(save = false) {
  if (!profile) return;
  if (ws && ws.readyState === WebSocket.OPEN && !save) {
    ws.send(JSON.stringify({ type: "apply_profile", profile, save: false }));
  } else {
    apiPost("/api/profile/save", { ...profile, _save: save }).catch(() => {});
  }
}

// --- Load Profiles & Devices ---
async function refreshProfiles() {
  const data = await apiGet("/api/profiles");
  profile = data.current_config;
  const sel = $("profile-select");
  sel.innerHTML = "";
  const list = $("profiles-list");
  list.innerHTML = "";

  data.profiles.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.name;
    opt.textContent = p.name;
    if (p.name === data.active) opt.selected = true;
    sel.appendChild(opt);

    const row = document.createElement("div");
    row.className = "profile-item" + (p.name === data.active ? " active" : "");
    row.innerHTML = `<div><strong>${escapeHtml(p.name)}</strong><div class="hint">${escapeHtml(p.description || "")}</div></div><span>${p.name === data.active ? t("prof_active") : t("prof_select")}</span>`;
    row.onclick = () => selectProfile(p.name);
    list.appendChild(row);
  });

  syncUIFromProfile();
}

async function selectProfile(name) {
  const res = await apiPost("/api/profile/select", { name });
  profile = res.config;
  await refreshProfiles();
  showToast(`${t("toast_activated")} ${name}`);
}

$("profile-select").addEventListener("change", (e) => selectProfile(e.target.value));
$("btn-save-profile").addEventListener("click", async () => {
  await apiPost("/api/profile/save", { ...profile, _save: true });
  await refreshProfiles();
  showToast(`${t("toast_saved")} ${profile.name}`);
});

$("new-profile-name").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    $("btn-create-profile").click();
  }
});

$("btn-create-profile").addEventListener("click", async () => {
  const name = $("new-profile-name").value.trim();
  if (!name) return showToast(t("toast_enter_name"));
  profile.name = name;
  profile.description = currentLang === "ru" ? "Пользовательский профиль" : "Custom profile";
  await apiPost("/api/profile/save", { ...profile, _save: true });
  $("new-profile-name").value = "";
  await refreshProfiles();
  showToast(`${t("toast_created")} ${name}`);
});

$("btn-delete-profile").addEventListener("click", async () => {
  if (!profile || profile.name === "Default") return showToast(t("toast_no_del_def"));
  await fetch(`/api/profile/${encodeURIComponent(profile.name)}`, { method: "DELETE" });
  await refreshProfiles();
  showToast(t("toast_deleted"));
});

$("btn-export-profile").addEventListener("click", () => {
  const blob = new Blob([JSON.stringify(profile, null, 2)], { type: "application/json" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${profile.name}.json`;
  a.click();
});

$("import-profile-file").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  try {
    const parsed = JSON.parse(await file.text());
    const res = await apiPost("/api/profile/save", { ...parsed, _save: true });
    profile = res.config;
    await refreshProfiles();
    showToast(`${t("toast_imported")} ${profile.name}`);
  } catch {
    showToast(t("toast_json_err"));
  } finally {
    e.target.value = "";
  }
});

// --- Virtual Driver Toggle ---
let virtualEnabled = false;
$("btn-virtual-toggle").addEventListener("click", async () => {
  const res = await apiPost("/api/virtual", { enabled: !virtualEnabled });
  updateVirtualBtn(res.enabled, res.virtual_slot, res.error);
});

function updateVirtualBtn(enabled, vslot, err) {
  virtualEnabled = enabled;
  const btn = $("btn-virtual-toggle");
  const lbl = $("virtual-label");
  if (enabled) {
    btn.classList.add("active-virtual");
    lbl.textContent = `${t("driver_on")} (Slot ${vslot ?? "?"})`;
  } else {
    btn.classList.remove("active-virtual");
    lbl.textContent = t("driver_off");
  }
  if (err) showToast(`${t("toast_vigem_err")} ${err}`);
}

// --- Devices & Rumble ---
async function refreshDevices() {
  const d = await apiGet("/api/devices");
  if (d.source_mode && $("cfg-source")) {
    const sel = $("cfg-source");
    if (![...sel.options].some((o) => o.value === d.source_mode)) {
      const opt = document.createElement("option");
      opt.value = d.source_mode;
      opt.textContent = d.source_mode;
      sel.appendChild(opt);
    }
    sel.value = d.source_mode;
  }
  const box = $("device-info-box");
  const lines = [];
  if (d.xinput.length) {
    d.xinput.forEach((x) => {
      const cap = x.capabilities || {};
      const bat = x.battery || {};
      lines.push(`<b>XInput Slot ${escapeHtml(x.slot)}</b> · ${escapeHtml(cap.subtype || "Gamepad")} (${cap.wireless ? t("wireless") : t("wired")}) · ${t("battery_lbl")}: ${escapeHtml(bat.type)}${bat.percent != null ? ` (${escapeHtml(bat.percent)}%)` : ""}`);
    });
  }
  if (d.hid.length) {
    d.hid.forEach((h) => {
      const b = h.battery ? ` · ${t("battery_lbl")}: ${escapeHtml(h.battery.percent)}% (${escapeHtml(h.battery.type)})` : "";
      lines.push(`<b>HID:</b> ${escapeHtml(h.name)} [${escapeHtml(h.vid)}:${escapeHtml(h.pid)}]${b}`);
    });
  }
  if (d.dinput && d.dinput.length) {
    d.dinput.filter((di) => !di.is_xinput_like && !di.is_virtual_vigem).forEach((di) => {
      lines.push(`<b>DirectInput #${escapeHtml(di.index)}:</b> ${escapeHtml(di.name)} (${escapeHtml(di.buttons)} btns, ${escapeHtml(di.axes)} axes)`);
    });
  }
  box.innerHTML = lines.length ? lines.join("<br/>") : t("no_dev");
}
$("btn-scan-devices").addEventListener("click", refreshDevices);

$("rumble-l").addEventListener("input", (e) => ($("rumble-l-val").textContent = e.target.value + "%"));
$("rumble-r").addEventListener("input", (e) => ($("rumble-r-val").textContent = e.target.value + "%"));
$("btn-test-rumble").addEventListener("click", () => {
  apiPost("/api/rumble", {
    left: $("rumble-l").value / 100,
    right: $("rumble-r").value / 100,
    duration_ms: 500,
  });
});
$("btn-stop-rumble").addEventListener("click", () => apiPost("/api/rumble", { left: 0, right: 0, duration_ms: 0 }));

// --- Stick Settings ---
document.querySelectorAll(".seg").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".seg").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    activeStick = btn.dataset.stick;
    syncStickUI();
    drawCurveEditor();
  });
});

function syncStickUI() {
  if (!profile) return;
  const s = profile[activeStick];
  $("st-dz-in").value = Math.round(s.deadzone_inner * 100);
  $("val-dz-in").textContent = Math.round(s.deadzone_inner * 100) + "%";
  $("st-dz-out").value = Math.round(s.deadzone_outer * 100);
  $("val-dz-out").textContent = Math.round(s.deadzone_outer * 100) + "%";
  $("st-anti-dz").value = Math.round(s.anti_deadzone * 100);
  $("val-anti-dz").textContent = Math.round(s.anti_deadzone * 100) + "%";
  $("st-dz-shape").value = s.deadzone_shape;
  $("st-curve-type").value = s.curve_type;
  $("st-exp").value = Math.round(s.curve_exponent * 100);
  $("val-exp").textContent = s.curve_exponent.toFixed(2);
  $("st-sens-x").value = Math.round(s.sensitivity_x * 100);
  $("val-sens-x").textContent = s.sensitivity_x.toFixed(2) + "x";
  $("st-sens-y").value = Math.round(s.sensitivity_y * 100);
  $("val-sens-y").textContent = s.sensitivity_y.toFixed(2) + "x";
  $("st-smooth").value = Math.round(s.smoothing * 100);
  $("val-smooth").textContent = Math.round(s.smoothing * 100) + "%";
  $("st-inv-x").checked = !!s.invert_x;
  $("st-inv-y").checked = !!s.invert_y;
  $("chk-swap-sticks").checked = !!profile.swap_sticks;

  $("custom-points-editor").classList.toggle("hidden", s.curve_type !== "custom");
  if ($("cp-count")) $("cp-count").textContent = (s.custom_points || []).length;
  document.querySelectorAll(".cp-slider").forEach((sl) => {
    const idx = Number(sl.dataset.idx);
    sl.value = Math.round((s.custom_points?.[idx]?.[1] ?? idx * 0.25) * 100);
  });
}

function syncSlidersFromCustomPoints(s) {
  const pts = (s.custom_points || []).slice().sort((a, b) => a[0] - b[0]);
  s.custom_points = pts;
  if ($("cp-count")) $("cp-count").textContent = pts.length;

  // Estimate best-fit exponent gamma in log-space for interior points
  let num = 0, den = 0;
  pts.forEach(([x, y]) => {
    if (x > 0.03 && x < 0.97 && y > 0.02 && y < 0.99) {
      const lx = Math.log(x);
      const ly = Math.log(y);
      num += lx * ly;
      den += lx * lx;
    }
  });
  if (den > 1e-6) {
    const gamma = Math.max(0.25, Math.min(3.5, num / den));
    s.curve_exponent = Number(gamma.toFixed(2));
    $("st-exp").value = Math.round(s.curve_exponent * 100);
    $("val-exp").textContent = s.curve_exponent.toFixed(2);
  }

  document.querySelectorAll(".cp-slider").forEach((sl) => {
    const idx = Number(sl.dataset.idx);
    if (pts[idx]) sl.value = Math.round(pts[idx][1] * 100);
  });
}

function sampleCurveToCustomPoints(s) {
  const xs = [0, 0.25, 0.5, 0.75, 1];
  s.custom_points = xs.map((x) => [x, Number(evalCurveJS(x, s).toFixed(3))]);
}

function bindStickInputs() {
  const bindRange = (id, key, scale, lblId, fmt) => {
    $(id).addEventListener("input", (e) => {
      const val = Number(e.target.value) / scale;
      profile[activeStick][key] = val;
      $(lblId).textContent = fmt(val);
      drawCurveEditor();
      pushProfileLive(false);
    });
  };
  bindRange("st-dz-in", "deadzone_inner", 100, "val-dz-in", (v) => Math.round(v * 100) + "%");
  bindRange("st-dz-out", "deadzone_outer", 100, "val-dz-out", (v) => Math.round(v * 100) + "%");
  bindRange("st-anti-dz", "anti_deadzone", 100, "val-anti-dz", (v) => Math.round(v * 100) + "%");
  $("st-exp").addEventListener("input", (e) => {
    const val = Number(e.target.value) / 100;
    const s = profile[activeStick];
    s.curve_exponent = val;
    $("val-exp").textContent = val.toFixed(2);
    if (s.curve_type === "custom") {
      s.custom_points = (s.custom_points || [[0,0],[0.25,0.25],[0.5,0.5],[0.75,0.75],[1,1]]).map(
        ([x], i, arr) => i === 0 ? [0, 0] : (i === arr.length - 1 ? [1, 1] : [x, Number(Math.pow(x, val).toFixed(3))])
      );
      syncStickUI();
    } else if (s.curve_type !== "s_curve" && s.curve_type !== "power") {
      s.curve_type = "power";
      $("st-curve-type").value = "power";
    }
    drawCurveEditor();
    pushProfileLive(false);
  });
  bindRange("st-sens-x", "sensitivity_x", 100, "val-sens-x", (v) => v.toFixed(2) + "x");
  bindRange("st-sens-y", "sensitivity_y", 100, "val-sens-y", (v) => v.toFixed(2) + "x");
  bindRange("st-smooth", "smoothing", 100, "val-smooth", (v) => Math.round(v * 100) + "%");

  $("st-dz-shape").addEventListener("change", (e) => { profile[activeStick].deadzone_shape = e.target.value; pushProfileLive(false); });
  $("st-curve-type").addEventListener("change", (e) => {
    const ctype = e.target.value;
    const s = profile[activeStick];
    if (ctype === "custom" && s.curve_type !== "custom") {
      sampleCurveToCustomPoints(s);
    }
    s.curve_type = ctype;
    if (ctype === "linear") s.curve_exponent = 1.0;
    else if (ctype === "instant") s.curve_exponent = 0.55;
    else if (ctype === "precision") s.curve_exponent = 1.85;
    syncStickUI();
    drawCurveEditor();
    pushProfileLive(false);
  });
  $("st-inv-x").addEventListener("change", (e) => { profile[activeStick].invert_x = e.target.checked; pushProfileLive(false); });
  $("st-inv-y").addEventListener("change", (e) => { profile[activeStick].invert_y = e.target.checked; pushProfileLive(false); });
  $("chk-swap-sticks").addEventListener("change", (e) => { profile.swap_sticks = e.target.checked; pushProfileLive(false); });

  document.querySelectorAll(".cp-slider").forEach((sl) => {
    sl.addEventListener("input", (e) => {
      const idx = Number(e.target.dataset.idx);
      const s = profile[activeStick];
      if (s.custom_points[idx]) {
        s.custom_points[idx][1] = Number(e.target.value) / 100;
        syncSlidersFromCustomPoints(s);
        drawCurveEditor();
        pushProfileLive(false);
      }
    });
  });

  if ($("btn-reset-points")) {
    $("btn-reset-points").addEventListener("click", () => {
      const s = profile[activeStick];
      s.custom_points = [[0,0],[0.25,0.25],[0.5,0.5],[0.75,0.75],[1,1]];
      syncSlidersFromCustomPoints(s);
      syncStickUI();
      drawCurveEditor();
      pushProfileLive(false);
    });
  }

  $("btn-reset-stick").addEventListener("click", () => {
    profile[activeStick] = {
      deadzone_inner: 0.08, deadzone_outer: 1.0, anti_deadzone: 0.0,
      deadzone_shape: "radial", curve_type: "linear", curve_exponent: 1.0,
      custom_points: [[0,0],[0.25,0.25],[0.5,0.5],[0.75,0.75],[1,1]],
      sensitivity_x: 1.0, sensitivity_y: 1.0, smoothing: 0.0, invert_x: false, invert_y: false,
    };
    syncStickUI();
    drawCurveEditor();
    pushProfileLive(false);
  });
}

function evalCurveJS(t, cfg) {
  t = Math.max(0, Math.min(1, t));
  const c = cfg.curve_type;
  if (c === "linear") return t;
  if (c === "power") return Math.pow(t, cfg.curve_exponent);
  if (c === "instant") return Math.pow(t, 0.55);
  if (c === "precision") return Math.pow(t, 1.85);
  if (c === "s_curve") {
    const s = t * t * (3 - 2 * t);
    return Math.pow(s, cfg.curve_exponent);
  }
  if (c === "custom") {
    const pts = cfg.custom_points || [[0,0],[1,1]];
    for (let i = 0; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i], [x1, y1] = pts[i + 1];
      if (t <= x1) return y0 + ((t - x0) / Math.max(1e-6, x1 - x0)) * (y1 - y0);
    }
    return pts[pts.length - 1][1];
  }
  return t;
}

function drawCurveEditor() {
  const cv = $("curve-canvas");
  if (!cv || !profile) return;
  const ctx = cv.getContext("2d");
  const w = cv.width, h = cv.height, pad = 28;
  const gw = w - pad * 2, gh = h - pad * 2;
  const cfg = profile[activeStick];

  ctx.clearRect(0, 0, w, h);

  // Grid
  ctx.strokeStyle = "#1e2638";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const x = pad + (gw * i) / 4;
    const y = pad + (gh * i) / 4;
    ctx.beginPath(); ctx.moveTo(x, pad); ctx.lineTo(x, pad + gh); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(pad, y); ctx.lineTo(pad + gw, y); ctx.stroke();
  }

  // Deadzone shaded boxes (inner & outer)
  ctx.fillStyle = "rgba(239, 68, 68, 0.12)";
  ctx.fillRect(pad, pad, gw * cfg.deadzone_inner, gh);
  if (cfg.deadzone_outer < 0.999) {
    ctx.fillStyle = "rgba(124, 77, 255, 0.09)";
    ctx.fillRect(pad + gw * cfg.deadzone_outer, pad, gw * (1 - cfg.deadzone_outer), gh);
  }

  // Anti-deadzone reference line
  if (cfg.anti_deadzone > 0.005) {
    const adzY = pad + gh - cfg.anti_deadzone * gh;
    ctx.strokeStyle = "rgba(245, 158, 11, 0.45)";
    ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(pad, adzY); ctx.lineTo(pad + gw, adzY); ctx.stroke();
    ctx.setLineDash([]);
  }

  // Diagonal reference
  ctx.strokeStyle = "#334155";
  ctx.setLineDash([4, 4]);
  ctx.beginPath(); ctx.moveTo(pad, pad + gh); ctx.lineTo(pad + gw, pad); ctx.stroke();
  ctx.setLineDash([]);

  // Response curve with subtle area fill
  const curveCoords = [];
  for (let px = 0; px <= 100; px++) {
    const xNorm = px / 100;
    let yNorm = 0;
    if (xNorm > cfg.deadzone_inner) {
      const norm = Math.min(1, (xNorm - cfg.deadzone_inner) / Math.max(1e-6, cfg.deadzone_outer - cfg.deadzone_inner));
      const curved = evalCurveJS(norm, cfg);
      yNorm = cfg.anti_deadzone + curved * (1 - cfg.anti_deadzone);
    }
    curveCoords.push([pad + xNorm * gw, pad + gh - Math.min(1, yNorm) * gh]);
  }

  const areaGrad = ctx.createLinearGradient(0, pad, 0, pad + gh);
  areaGrad.addColorStop(0, "rgba(0, 229, 255, 0.16)");
  areaGrad.addColorStop(1, "rgba(0, 229, 255, 0.0)");
  ctx.fillStyle = areaGrad;
  ctx.beginPath();
  ctx.moveTo(pad, pad + gh);
  curveCoords.forEach(([cx, cy]) => ctx.lineTo(cx, cy));
  ctx.lineTo(pad + gw, pad + gh);
  ctx.closePath();
  ctx.fill();

  ctx.strokeStyle = "#00e5ff";
  ctx.lineWidth = 2.8;
  ctx.beginPath();
  curveCoords.forEach(([cx, cy], idx) => {
    if (idx === 0) ctx.moveTo(cx, cy); else ctx.lineTo(cx, cy);
  });
  ctx.stroke();

  // Axis labels
  ctx.fillStyle = "#64748b";
  ctx.font = "11px Segoe UI, sans-serif";
  ctx.fillText("0%", pad, pad + gh + 16);
  ctx.fillText("50%", pad + gw * 0.5 - 10, pad + gh + 16);
  ctx.fillText("100%", pad + gw - 26, pad + gh + 16);
  ctx.fillText("100%", 2, pad + 10);

  // Interactive fixation points (mapped into deadzone..outer & anti_dz..1)
  const pts = cfg.curve_type === "custom" ? (cfg.custom_points || []) : [];
  pts.forEach(([px, py], idx) => {
    const xPos = cfg.deadzone_inner + px * Math.max(1e-6, cfg.deadzone_outer - cfg.deadzone_inner);
    const yPos = cfg.anti_deadzone + py * (1 - cfg.anti_deadzone);
    const sx = pad + xPos * gw;
    const sy = pad + gh - Math.min(1, yPos) * gh;
    const isActive = idx === curveDragIdx || idx === curveHoverIdx;

    ctx.beginPath();
    ctx.arc(sx, sy, isActive ? 7.5 : 5.5, 0, Math.PI * 2);
    ctx.fillStyle = isActive ? "#ffffff" : "#0b0d13";
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = isActive ? "#00e5ff" : "#38bdf8";
    ctx.stroke();

    if (isActive && idx > 0 && idx < pts.length - 1) {
      const lbl = `${Math.round(px * 100)}%, ${Math.round(py * 100)}%`;
      ctx.fillStyle = "#e2e8f0";
      ctx.font = "11px Consolas, monospace";
      ctx.fillText(lbl, Math.min(w - 72, sx + 10), Math.max(pad + 12, sy - 10));
    }
  });

  // Live dot from telemetry
  if (lastTelemetry && lastTelemetry.connected) {
    const r = lastTelemetry.raw;
    const o = lastTelemetry.out;
    const magIn = activeStick === "left_stick" ? Math.min(1, Math.hypot(r.lx, r.ly)) : Math.min(1, Math.hypot(r.rx, r.ry));
    const magOut = activeStick === "left_stick" ? Math.min(1, Math.hypot(o.lx, o.ly)) : Math.min(1, Math.hypot(o.rx, o.ry));
    ctx.fillStyle = "#7c4dff";
    ctx.beginPath();
    ctx.arc(pad + magIn * gw, pad + gh - magOut * gh, 6, 0, Math.PI * 2);
    ctx.fill();
  }
}

// --- Triggers ---
function syncTriggerUI() {
  if (!profile) return;
  [["lt", "left_trigger"], ["rt", "right_trigger"]].forEach(([p, key]) => {
    const t = profile[key];
    $(`${p}-dz-in`).value = Math.round(t.deadzone_inner * 100);
    $(`${p}-dz-in-val`).textContent = Math.round(t.deadzone_inner * 100) + "%";
    $(`${p}-dz-out`).value = Math.round(t.deadzone_outer * 100);
    $(`${p}-dz-out-val`).textContent = Math.round(t.deadzone_outer * 100) + "%";
    $(`${p}-exp`).value = Math.round(t.curve_exponent * 100);
    $(`${p}-exp-val`).textContent = t.curve_exponent.toFixed(2);
    $(`${p}-digital`).checked = !!t.digital_mode;
  });
  $("chk-swap-triggers").checked = !!profile.swap_triggers;
  $("chk-swap-bumpers").checked = !!profile.swap_bumpers;
}

function bindTriggerInputs() {
  [["lt", "left_trigger"], ["rt", "right_trigger"]].forEach(([p, key]) => {
    $(`${p}-dz-in`).addEventListener("input", (e) => {
      const v = Number(e.target.value) / 100;
      profile[key].deadzone_inner = v;
      $(`${p}-dz-in-val`).textContent = Math.round(v * 100) + "%";
      if (profile[key].deadzone_outer < v + 0.05) {
        const clampedOut = Math.min(1.0, Number((v + 0.05).toFixed(2)));
        profile[key].deadzone_outer = clampedOut;
        $(`${p}-dz-out`).value = Math.round(clampedOut * 100);
        $(`${p}-dz-out-val`).textContent = Math.round(clampedOut * 100) + "%";
      }
      pushProfileLive(false);
    });
    $(`${p}-dz-out`).addEventListener("input", (e) => {
      const v = Number(e.target.value) / 100;
      profile[key].deadzone_outer = v;
      $(`${p}-dz-out-val`).textContent = Math.round(v * 100) + "%";
      if (profile[key].deadzone_inner > v - 0.05) {
        const clampedIn = Math.max(0.0, Number((v - 0.05).toFixed(2)));
        profile[key].deadzone_inner = clampedIn;
        $(`${p}-dz-in`).value = Math.round(clampedIn * 100);
        $(`${p}-dz-in-val`).textContent = Math.round(clampedIn * 100) + "%";
      }
      pushProfileLive(false);
    });
    $(`${p}-exp`).addEventListener("input", (e) => {
      const v = Number(e.target.value) / 100;
      profile[key].curve_exponent = v;
      $(`${p}-exp-val`).textContent = v.toFixed(2);
      pushProfileLive(false);
    });
    $(`${p}-digital`).addEventListener("change", (e) => {
      profile[key].digital_mode = e.target.checked;
      pushProfileLive(false);
    });
  });
  $("chk-swap-triggers").addEventListener("change", (e) => { profile.swap_triggers = e.target.checked; pushProfileLive(false); });
  $("chk-swap-bumpers").addEventListener("change", (e) => { profile.swap_bumpers = e.target.checked; pushProfileLive(false); });
}

// --- Button Matrix & Press-to-Bind ---
const MATRIX_TARGETS = [...ALL_BUTTONS, "LT", "RT"];
let listeningTargetBtn = null;
let listeningWaitRelease = false;

window.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && listeningTargetBtn) {
    listeningTargetBtn = null;
    buildButtonMatrix();
  }
});

function getBindingsForVirtual(vbtn) {
  const diMap = profile.dinput_remap || {};
  const diKeys = Object.entries(diMap).filter(([, v]) => v === vbtn).map(([k]) => k);
  const xKeys = Object.entries(profile.button_remap || {}).filter(([, v]) => v === vbtn).map(([k]) => k);
  return { xKeys, diKeys };
}

function getBoundLabelForVirtual(vbtn) {
  const { xKeys, diKeys } = getBindingsForVirtual(vbtn);
  const all = [...xKeys, ...diKeys.map((k) => `DI #${k}`)];
  if (all.length) return { label: all.join(", "), muted: false };
  if (vbtn === "LT" || vbtn === "RT") return { label: t("btn_analog_axis"), muted: false };
  return { label: t("btn_disabled"), muted: true };
}

function assignPhysicalToVirtual(vbtn, physSource) {
  profile.button_remap = profile.button_remap || {};
  profile.dinput_remap = profile.dinput_remap || {};

  // Clear previous bindings that targeted vbtn
  Object.keys(profile.button_remap).forEach((k) => {
    if (profile.button_remap[k] === vbtn) {
      profile.button_remap[k] = "NONE";
    }
  });
  Object.keys(profile.dinput_remap).forEach((k) => {
    if (profile.dinput_remap[k] === vbtn) {
      delete profile.dinput_remap[k];
    }
  });

  if (!physSource || physSource === "NONE" || physSource === "ANALOG") {
    return;
  }
  if (physSource.startsWith("DI:")) {
    const idxStr = physSource.slice(3);
    profile.dinput_remap[idxStr] = vbtn;
  } else {
    profile.button_remap[physSource] = vbtn;
  }
}

function buildButtonMatrix() {
  if (!profile) return;
  const wrap = $("button-matrix");
  wrap.innerHTML = "";
  MATRIX_TARGETS.forEach((btn) => {
    const isTriggerTarget = btn === "LT" || btn === "RT";
    const card = document.createElement("div");
    const isListening = listeningTargetBtn === btn;
    card.className = "btn-card" + (isListening ? " listening" : "");
    card.id = `bcard-${btn}`;

    const { xKeys, diKeys } = getBindingsForVirtual(btn);
    const turboHz = profile.turbo_buttons?.[btn] || 0;
    const isToggle = (profile.toggle_buttons || []).includes(btn);
    const { label: boundLbl, muted: isMuted } = getBoundLabelForVirtual(btn);

    let selectedVal = isTriggerTarget ? "ANALOG" : "NONE";
    if (diKeys.length > 0) selectedVal = `DI:${diKeys[0]}`;
    else if (xKeys.length > 0) selectedVal = xKeys[0];

    const selectItems = [];
    if (isTriggerTarget) {
      selectItems.push({ val: "ANALOG", text: t("btn_analog_axis") });
    } else {
      selectItems.push({ val: "NONE", text: t("btn_disabled") });
    }
    diKeys.forEach((dk) => {
      selectItems.push({ val: `DI:${dk}`, text: `${t("btn_input_prefix")} DI #${dk}` });
    });
    ALL_BUTTONS.forEach((xb) => {
      selectItems.push({ val: xb, text: `${t("btn_input_prefix")} ${xb}` });
    });

    const opts = selectItems
      .map((it) => `<option value="${it.val}" ${it.val === selectedVal ? "selected" : ""}>${escapeHtml(it.text)}</option>`)
      .join("");

    const titlePrefix = isTriggerTarget ? t("tr_card_lbl") : t("btn_lbl");
    const optsRowHtml = isTriggerTarget
      ? ""
      : `
      <div class="btn-card-opts">
        <label><input type="checkbox" class="tgl-chk" data-btn="${btn}" ${isToggle ? "checked" : ""}/> ${t("btn_toggle")}</label>
        <label><input type="checkbox" class="trb-chk" data-btn="${btn}" ${turboHz > 0 ? "checked" : ""}/> ${t("btn_turbo")}</label>
      </div>
      ${
        turboHz > 0
          ? `<div class="turbo-speed-row">
               <span>Hz</span>
               <input type="range" class="trb-hz" data-btn="${btn}" min="5" max="35" value="${turboHz}" />
               <strong id="trb-val-${btn}">${turboHz} Hz</strong>
             </div>`
          : ""
      }`;

    card.innerHTML = `
      <div class="btn-card-top">
        <span>${titlePrefix} ${btn}</span>
        <span class="bind-pill ${isMuted ? "muted-pill" : ""}" title="${escapeHtml(boundLbl)}">${escapeHtml(boundLbl)}</span>
      </div>
      <div class="btn-bind-row">
        <button class="btn btn-sm ${isListening ? "btn-primary" : "btn-secondary"} btn-bind" data-btn="${btn}">
          ${isListening ? t("btn_listening") : t("btn_press_bind")}
        </button>
        <select class="select-input remap-sel" data-btn="${btn}">${opts}</select>
      </div>
      ${optsRowHtml}
    `;
    wrap.appendChild(card);
  });

  wrap.querySelectorAll(".btn-bind").forEach((el) => {
    el.addEventListener("click", (e) => {
      const b = e.currentTarget.dataset.btn;
      listeningTargetBtn = listeningTargetBtn === b ? null : b;
      listeningWaitRelease = true;
      buildButtonMatrix();
    });
  });

  wrap.querySelectorAll(".remap-sel").forEach((el) => {
    el.addEventListener("change", (e) => {
      assignPhysicalToVirtual(e.target.dataset.btn, e.target.value);
      buildButtonMatrix();
      pushProfileLive(false);
    });
  });

  wrap.querySelectorAll(".tgl-chk").forEach((el) => {
    el.addEventListener("change", (e) => {
      const b = e.target.dataset.btn;
      const s = new Set(profile.toggle_buttons || []);
      if (e.target.checked) s.add(b); else s.delete(b);
      profile.toggle_buttons = [...s];
      pushProfileLive(false);
    });
  });

  wrap.querySelectorAll(".trb-chk").forEach((el) => {
    el.addEventListener("change", (e) => {
      const b = e.target.dataset.btn;
      profile.turbo_buttons = profile.turbo_buttons || {};
      if (e.target.checked) profile.turbo_buttons[b] = 15;
      else delete profile.turbo_buttons[b];
      buildButtonMatrix();
      pushProfileLive(false);
    });
  });

  wrap.querySelectorAll(".trb-hz").forEach((el) => {
    el.addEventListener("input", (e) => {
      const b = e.target.dataset.btn;
      const hz = Number(e.target.value);
      profile.turbo_buttons = profile.turbo_buttons || {};
      profile.turbo_buttons[b] = hz;
      const lbl = $(`trb-val-${b}`);
      if (lbl) lbl.textContent = `${hz} Hz`;
      pushProfileLive(false);
    });
  });
}

$("btn-reset-remap").addEventListener("click", () => {
  listeningTargetBtn = null;
  ALL_BUTTONS.forEach((b) => (profile.button_remap[b] = b));
  profile.dinput_remap = {};
  profile.turbo_buttons = {};
  profile.toggle_buttons = [];
  buildButtonMatrix();
  pushProfileLive(false);
});

// --- Driver / Bridge Config ---
function syncDriverUI() {
  if (!profile) return;
  $("cfg-polling").value = String(profile.polling_rate_hz || 250);
  $("val-polling").textContent = (profile.polling_rate_hz || 250) + " Hz";
  $("cfg-rumble-pass").checked = profile.rumble_passthrough !== false;
  const g = Math.round((profile.rumble_gain ?? 1.0) * 100);
  $("cfg-rumble-gain").value = g;
  $("val-rumble-gain").textContent = g + "%";
}

$("cfg-polling").addEventListener("change", (e) => {
  profile.polling_rate_hz = Number(e.target.value);
  $("val-polling").textContent = e.target.value + " Hz";
  pushProfileLive(false);
});
$("cfg-source").addEventListener("change", (e) => apiPost("/api/source", { source: e.target.value }));
$("cfg-rumble-pass").addEventListener("change", (e) => { profile.rumble_passthrough = e.target.checked; pushProfileLive(false); });
$("cfg-rumble-gain").addEventListener("input", (e) => {
  profile.rumble_gain = Number(e.target.value) / 100;
  $("val-rumble-gain").textContent = e.target.value + "%";
  pushProfileLive(false);
});

function syncUIFromProfile() {
  syncStickUI();
  syncTriggerUI();
  buildButtonMatrix();
  syncDriverUI();
  drawCurveEditor();
}

// --- Circularity Canvas ---
function drawCircularity(canvasId, errId, x, y, bucket) {
  const cv = $(canvasId);
  if (!cv) return;
  const ctx = cv.getContext("2d");
  const cx = cv.width / 2, cy = cv.height / 2, rad = cx - 16;

  const mag = Math.hypot(x, y);
  if (mag > 0.72) {
    bucket.points.push([x, y]);
    if (bucket.points.length > 500) bucket.points.shift();
    const err = Math.abs(mag - 1.0) * 100;
    bucket.maxErrs.push(err);
    if (bucket.maxErrs.length > 300) bucket.maxErrs.shift();
    const avg = bucket.maxErrs.reduce((a, b) => a + b, 0) / bucket.maxErrs.length;
    $(errId).textContent = avg.toFixed(1) + "%";
  }

  ctx.clearRect(0, 0, cv.width, cv.height);
  ctx.strokeStyle = "#252e42";
  ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.arc(cx, cy, rad, 0, Math.PI * 2); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(cx, 8); ctx.lineTo(cx, cv.height - 8); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(8, cy); ctx.lineTo(cv.width - 8, cy); ctx.stroke();

  if (bucket.points.length > 1) {
    ctx.strokeStyle = "#00e5ff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    bucket.points.forEach(([px, py], i) => {
      const sx = cx + px * rad;
      const sy = cy - py * rad;
      if (i === 0) ctx.moveTo(sx, sy); else ctx.lineTo(sx, sy);
    });
    ctx.stroke();
  }

  ctx.fillStyle = "#7c4dff";
  ctx.beginPath();
  ctx.arc(cx + x * rad, cy - y * rad, 5, 0, Math.PI * 2);
  ctx.fill();
}

$("btn-reset-circ").addEventListener("click", () => {
  circData.left = { points: [], maxErrs: [] };
  circData.right = { points: [], maxErrs: [] };
  $("circ-err-l").textContent = "0.0%";
  $("circ-err-r").textContent = "0.0%";
});

// --- Telemetry Update ---
function renderTelemetry(tel) {
  lastTelemetry = tel;
  if (document.hidden) return;

  const connPill = $("conn-pill");
  if (tel.connected) {
    connPill.classList.remove("offline");
    connPill.classList.add("online");
    $("conn-text").textContent = `${t("gp_slot")} ${tel.slot}`;
  } else {
    connPill.classList.remove("online");
    connPill.classList.add("offline");
    $("conn-text").textContent = t("waiting_gp");
  }

  const bat = tel.battery || {};
  $("battery-text").textContent = bat.percent != null ? `${bat.percent}% (${bat.type})` : (bat.type || "—");
  $("hz-text").textContent = `${Math.round(tel.polling_hz || 0)} Hz · ${(tel.jitter_ms || 0).toFixed(2)} ms`;
  updateVirtualBtn(tel.virtual_enabled, tel.virtual_slot, null);

  const r = tel.raw, o = tel.out;

  // Press-to-Bind capture
  if (listeningTargetBtn && tel.connected) {
    const diBtns = r.dinput_buttons || [];
    const anyPressed = r.buttons !== 0 || diBtns.length > 0;
    if (listeningWaitRelease) {
      if (!anyPressed) listeningWaitRelease = false;
    } else if (anyPressed) {
      const targetV = listeningTargetBtn;
      if (tel.input_type === "dinput" && diBtns.length > 0) {
        assignPhysicalToVirtual(targetV, `DI:${diBtns[0]}`);
        showToast(`${t("btn_bound_toast")}: DI #${diBtns[0]} → ${targetV}`);
      } else {
        const phys = ALL_BUTTONS.find((b) => (r.buttons & XUSB_BITS[b]) !== 0);
        if (phys) {
          assignPhysicalToVirtual(targetV, phys);
          showToast(`${t("btn_bound_toast")}: ${phys} → ${targetV}`);
        }
      }
      listeningTargetBtn = null;
      buildButtonMatrix();
      pushProfileLive(false);
    }
  }
  // SVG Sticks (Y is inverted in SVG coordinates)
  $("svg-ls-raw").setAttribute("cx", 180 + r.lx * 38);
  $("svg-ls-raw").setAttribute("cy", 175 - r.ly * 38);
  $("svg-ls-out").setAttribute("cx", 180 + o.lx * 38);
  $("svg-ls-out").setAttribute("cy", 175 - o.ly * 38);

  $("svg-rs-raw").setAttribute("cx", 400 + r.rx * 38);
  $("svg-rs-raw").setAttribute("cy", 230 - r.ry * 38);
  $("svg-rs-out").setAttribute("cx", 400 + o.rx * 38);
  $("svg-rs-out").setAttribute("cy", 230 - o.ry * 38);

  $("svg-lt-fill").setAttribute("width", Math.round(o.lt * 76));
  $("svg-rt-fill").setAttribute("width", Math.round(o.rt * 76));

  ALL_BUTTONS.forEach((b) => {
    const pressed = (o.buttons & XUSB_BITS[b]) !== 0;
    const svgEl = $(`btn-${b}`);
    if (svgEl) svgEl.classList.toggle("pressed", pressed);
    const cardEl = $(`bcard-${b}`);
    if (cardEl) cardEl.classList.toggle("active-press", pressed);
  });
  const ltCard = $("bcard-LT");
  if (ltCard) ltCard.classList.toggle("active-press", o.lt > 0.25);
  const rtCard = $("bcard-RT");
  if (rtCard) rtCard.classList.toggle("active-press", o.rt > 0.25);

  $("tel-ls").textContent = `${o.lx.toFixed(2)}, ${o.ly.toFixed(2)}`;
  $("tel-rs").textContent = `${o.rx.toFixed(2)}, ${o.ry.toFixed(2)}`;
  $("tel-tr").textContent = `${Math.round(o.lt * 100)}% / ${Math.round(o.rt * 100)}%`;

  // Trigger bars
  $("lt-bar-raw").style.width = `${Math.round(r.lt * 100)}%`;
  $("lt-bar-out").style.width = `${Math.round(o.lt * 100)}%`;
  $("lt-live-pct").textContent = `${Math.round(r.lt * 100)}% → ${Math.round(o.lt * 100)}%`;

  $("rt-bar-raw").style.width = `${Math.round(r.rt * 100)}%`;
  $("rt-bar-out").style.width = `${Math.round(o.rt * 100)}%`;
  $("rt-live-pct").textContent = `${Math.round(r.rt * 100)}% → ${Math.round(o.rt * 100)}%`;

  drawCircularity("circ-left", "circ-err-l", o.lx, o.ly, circData.left);
  drawCircularity("circ-right", "circ-err-r", o.rx, o.ry, circData.right);

  if ($("tab-sticks").classList.contains("active")) {
    drawCurveEditor();
  }
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onmessage = (ev) => {
    try {
      renderTelemetry(JSON.parse(ev.data));
    } catch {}
  };
  ws.onclose = () => setTimeout(connectWS, 1000);
}

// --- Auto-Updater ---
async function checkForUpdates(manual = false) {
  const lbl = $("update-check-lbl");
  if (manual && lbl) lbl.textContent = t("upd_checking");
  try {
    const res = await apiGet("/api/update/check");
    if (res.current_version && $("brand-ver")) {
      $("brand-ver").textContent = `Hardware Panel · v${res.current_version}`;
    }
    if (res.update_available) {
      $("update-title").textContent = currentLang === "ru"
        ? `Доступно обновление v${res.latest_version}!`
        : `Update v${res.latest_version} available!`;
      $("update-sub").textContent = currentLang === "ru"
        ? `Текущая версия: v${res.current_version}. Нажмите «Обновить сейчас» для автоматической установки и перезапуска.`
        : `Current version: v${res.current_version}. Click "Update now" to install and restart automatically.`;
      $("update-banner").classList.remove("hidden");
      if (lbl) lbl.textContent = `${t("upd_found")}${res.latest_version}`;
    } else if (manual && lbl) {
      lbl.textContent = res.error ? `Error: ${res.error}` : `${t("upd_latest")}${res.current_version})`;
    }
  } catch {
    if (manual && lbl) lbl.textContent = t("upd_err_check");
  }
}

$("btn-update-later").addEventListener("click", () => {
  $("update-banner").classList.add("hidden");
});

$("btn-check-updates").addEventListener("click", () => checkForUpdates(true));

$("btn-update-now").addEventListener("click", async () => {
  const btn = $("btn-update-now");
  btn.disabled = true;
  btn.textContent = t("upd_downloading");
  $("update-progress-wrap").classList.remove("hidden");

  const res = await apiPost("/api/update/apply", {});
  if (!res.ok) {
    showToast(res.error || "Update error");
    btn.disabled = false;
    btn.textContent = t("upd_now");
    return;
  }

  const pollTimer = setInterval(async () => {
    try {
      const st = await apiGet("/api/update/status");
      $("update-progress-bar").style.width = `${st.progress || 0}%`;
      $("update-sub").textContent = st.message || "...";
      if (st.state === "restarting") {
        btn.textContent = t("upd_restarting");
        clearInterval(pollTimer);
      } else if (st.state === "error") {
        clearInterval(pollTimer);
        showToast("Update error: " + st.message);
        btn.disabled = false;
        btn.textContent = t("upd_now");
      }
    } catch {
      clearInterval(pollTimer);
    }
  }, 350);
});

// --- Interactive Curve Canvas ---
function initCurveCanvasInteraction() {
  const cv = $("curve-canvas");
  if (!cv) return;
  const pad = 28;

  function toCanvasCoords(ev) {
    const rect = cv.getBoundingClientRect();
    const scaleX = cv.width / rect.width;
    const scaleY = cv.height / rect.height;
    return {
      cx: (ev.clientX - rect.left) * scaleX,
      cy: (ev.clientY - rect.top) * scaleY,
    };
  }

  function toCurveNorm(cx, cy, cfg) {
    const gw = cv.width - pad * 2;
    const gh = cv.height - pad * 2;
    const xRaw = Math.max(0, Math.min(1, (cx - pad) / gw));
    const yRaw = Math.max(0, Math.min(1, (pad + gh - cy) / gh));
    const spanX = Math.max(1e-6, cfg.deadzone_outer - cfg.deadzone_inner);
    const spanY = Math.max(1e-6, 1 - cfg.anti_deadzone);
    return {
      px: Math.max(0, Math.min(1, (xRaw - cfg.deadzone_inner) / spanX)),
      py: Math.max(0, Math.min(1, (yRaw - cfg.anti_deadzone) / spanY)),
    };
  }

  function findPointIndex(cx, cy, cfg) {
    const pts = cfg.curve_type === "custom" ? (cfg.custom_points || []) : [];
    const gw = cv.width - pad * 2;
    const gh = cv.height - pad * 2;
    let bestIdx = -1, bestDist = 14;
    pts.forEach(([px, py], i) => {
      const xPos = cfg.deadzone_inner + px * Math.max(1e-6, cfg.deadzone_outer - cfg.deadzone_inner);
      const yPos = cfg.anti_deadzone + py * (1 - cfg.anti_deadzone);
      const sx = pad + xPos * gw;
      const sy = pad + gh - Math.min(1, yPos) * gh;
      const d = Math.hypot(cx - sx, cy - sy);
      if (d < bestDist) {
        bestDist = d;
        bestIdx = i;
      }
    });
    return bestIdx;
  }

  cv.addEventListener("mousedown", (ev) => {
    if (!profile || ev.button !== 0) return;
    const s = profile[activeStick];
    if (s.curve_type !== "custom") {
      sampleCurveToCustomPoints(s);
      s.curve_type = "custom";
      $("st-curve-type").value = "custom";
      $("custom-points-editor").classList.remove("hidden");
    }
    const { cx, cy } = toCanvasCoords(ev);
    let idx = findPointIndex(cx, cy, s);
    if (idx === -1) {
      const { px, py } = toCurveNorm(cx, cy, s);
      if (px > 0.03 && px < 0.97) {
        s.custom_points.push([Number(px.toFixed(3)), Number(py.toFixed(3))]);
        s.custom_points.sort((a, b) => a[0] - b[0]);
        idx = s.custom_points.findIndex((p) => Math.abs(p[0] - Number(px.toFixed(3))) < 1e-4);
        syncSlidersFromCustomPoints(s);
        drawCurveEditor();
        pushProfileLive(false);
      }
    }
    curveDragIdx = idx;
    cv.style.cursor = curveDragIdx !== -1 ? "grabbing" : "crosshair";
  });

  window.addEventListener("mousemove", (ev) => {
    if (!profile || !$("tab-sticks").classList.contains("active")) return;
    const s = profile[activeStick];
    const { cx, cy } = toCanvasCoords(ev);

    if (curveDragIdx !== -1) {
      const pts = s.custom_points;
      const { px, py } = toCurveNorm(cx, cy, s);
      if (curveDragIdx === 0) {
        pts[0][1] = Number(py.toFixed(3));
      } else if (curveDragIdx === pts.length - 1) {
        pts[curveDragIdx][1] = Number(py.toFixed(3));
      } else {
        const minX = pts[curveDragIdx - 1][0] + 0.03;
        const maxX = pts[curveDragIdx + 1][0] - 0.03;
        pts[curveDragIdx][0] = Number(Math.max(minX, Math.min(maxX, px)).toFixed(3));
        pts[curveDragIdx][1] = Number(py.toFixed(3));
      }
      syncSlidersFromCustomPoints(s);
      drawCurveEditor();
      pushProfileLive(false);
      return;
    }

    const hover = findPointIndex(cx, cy, s);
    if (hover !== curveHoverIdx) {
      curveHoverIdx = hover;
      cv.style.cursor = hover !== -1 ? "grab" : "crosshair";
      drawCurveEditor();
    }
  });

  window.addEventListener("mouseup", () => {
    if (curveDragIdx !== -1) {
      curveDragIdx = -1;
      cv.style.cursor = curveHoverIdx !== -1 ? "grab" : "crosshair";
      drawCurveEditor();
    }
  });

  cv.addEventListener("contextmenu", (ev) => {
    ev.preventDefault();
    if (!profile) return;
    const s = profile[activeStick];
    if (s.curve_type !== "custom") return;
    const { cx, cy } = toCanvasCoords(ev);
    const idx = findPointIndex(cx, cy, s);
    if (idx > 0 && idx < s.custom_points.length - 1 && s.custom_points.length > 3) {
      s.custom_points.splice(idx, 1);
      curveHoverIdx = -1;
      syncSlidersFromCustomPoints(s);
      drawCurveEditor();
      pushProfileLive(false);
    }
  });
}

// --- HidHide Anti-Double Input ---
async function refreshHidHide() {
  try {
    const st = await apiGet("/api/hidhide/status");
    const txt = $("hh-status-text");
    const bInst = $("btn-hh-install");
    const bEn = $("btn-hh-enable");
    const bDis = $("btn-hh-disable");
    if (!st.installed) {
      txt.textContent = t("hh_not_installed");
      bInst.classList.remove("hidden");
      bEn.classList.add("hidden");
      bDis.classList.add("hidden");
    } else if (st.cloaking) {
      txt.textContent = t("hh_installed_on");
      bInst.classList.add("hidden");
      bEn.classList.add("hidden");
      bDis.classList.remove("hidden");
    } else {
      txt.textContent = t("hh_installed_off");
      bInst.classList.add("hidden");
      bEn.classList.remove("hidden");
      bDis.classList.add("hidden");
    }
  } catch {}
}

$("btn-hh-install").addEventListener("click", async () => {
  const btn = $("btn-hh-install");
  btn.disabled = true;
  $("hh-status-text").textContent = t("hh_installing");
  const res = await apiPost("/api/hidhide/install", {});
  btn.disabled = false;
  if (res.ok) showToast(t("hh_installed_toast"));
  else showToast(res.error || "HidHide install error");
  refreshHidHide();
});

$("btn-hh-enable").addEventListener("click", async () => {
  const btn = $("btn-hh-enable");
  btn.disabled = true;
  $("hh-status-text").textContent = t("hh_working");
  try {
    const res = await apiPost("/api/hidhide/enable", {});
    if (!res.ok) showToast(res.error || "HidHide error");
  } finally {
    btn.disabled = false;
    await refreshHidHide();
  }
});

$("btn-hh-disable").addEventListener("click", async () => {
  const btn = $("btn-hh-disable");
  btn.disabled = true;
  $("hh-status-text").textContent = t("hh_working");
  try {
    const res = await apiPost("/api/hidhide/disable", {});
    if (!res.ok) showToast(res.error || "HidHide error");
  } finally {
    btn.disabled = false;
    await refreshHidHide();
  }
});

// --- Language Switcher ---
$("cfg-language").addEventListener("change", async (e) => {
  const lang = e.target.value;
  applyLanguage(lang);
  await apiPost("/api/settings", { language: lang });
  await refreshProfiles();
  await refreshDevices();
  await refreshHidHide();
  updateVirtualBtn(virtualEnabled, lastTelemetry?.virtual_slot, null);
});

// Init
bindStickInputs();
bindTriggerInputs();
initCurveCanvasInteraction();
apiGet("/api/settings").then((s) => {
  const lang = s?.language || "en";
  $("cfg-language").value = lang;
  applyLanguage(lang);
}).catch(() => applyLanguage("en")).finally(() => {
  refreshProfiles().then(() => {
    refreshDevices();
    refreshHidHide();
    connectWS();
    setTimeout(() => checkForUpdates(false), 1800);
  });
});
