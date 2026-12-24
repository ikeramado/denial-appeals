// The pile of paper behind the page. Everything moves with the scroll; `t` is how many screens were scrolled.
import * as T from "./three.js";

// 626 decided cases of 2023: [won, lost] for each tenth of the chance the formula gave.
const BINS = [[1, 6], [1, 5], [8, 13], [18, 18], [21, 25], [26, 29], [41, 15], [47, 20], [77, 16], [229, 10]];
const W = 1, H = 1.414, TAU = Math.PI * 2;
const clamp = (v) => Math.min(1, Math.max(0, v));
export const part = (v, a, b) => clamp((v - a) / (b - a));
const ease = (k) => (k < 0.5 ? 4 * k ** 3 : 1 - (2 - 2 * k) ** 3 / 2);
let seed = 7;
const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
const bell = () => (rnd() + rnd() + rnd() - 1.5) / 1.5;

// ---- What is printed on the paper. A sheet is 1000 wide and 1414 tall. ----
const SANS = "Archivo, sans-serif", TYPED = '"Courier Prime", monospace', RED = "#c3200f", BLUE = "#1b3fc4";
const type = (g, px, words, x, y, face = TYPED, weight = 400) => { g.font = `${weight} ${px}px ${face}`; g.fillText(words, x, y); };
const lines = (g, px, gap, x, y, rows) => rows.forEach((r, i) => type(g, px, r, x, y + i * gap));
const foot = (g) => type(g, 19, "Invented example", 90, 1350, SANS);
const SAID = ["The request was not approved at this time.", "Records received do not support the", "service as billed. See reason code 197.", "Please submit additional documentation",
  "within the time allowed by your plan.", "Payment for this line has been reduced.", "This decision was made by a reviewer", "who did not take part in the first one.", "The member may be responsible for the",
  "amount shown as not covered below.", "Prior authorization was not obtained.", "A preferred product must be tried first.", "Keep this notice for your records.", "This is not a bill.", "We were unable to verify the history", "stated in the request dated above."];
const filler = (n) => (g) => {
  type(g, 38, ["Notice of decision", "Statement of account", "Review determination", "Remittance advice"][n], 90, 130, SANS, 700); g.fillRect(90, 160, 820, 3);
  g.globalAlpha = 0.85;
  for (let y = 235, i = n * 5; y < 1270; y += 41, i++) if (i % 6 !== 4) type(g, 30, SAID[(i * 7 + n) % SAID.length], 90, y);
};
const store = (g) => {
  g.fillRect(0, 0, 1000, 18); type(g, 44, "Invented Bank", 90, 130, SANS, 700); type(g, 24, "Merchant disputes", 90, 168, SANS);
  type(g, 54, "We have returned a payment", 90, 330, SANS, 600); type(g, 54, "to your customer.", 90, 392, SANS, 600);
  lines(g, 30, 52, 90, 520, ["Order          #10482", "Reason         Not received", "Taken from", "your account   -$240.00"]);
  g.fillRect(90, 720, 820, 2);
  lines(g, 28, 44, 90, 800, ["If you do not agree, send us proof of", "delivery within 20 days. After that the", "decision is final."]); foot(g);
};
const supplier = (g) => {
  type(g, 32, "INVENTED STORES INC.", 90, 120, SANS, 700); type(g, 32, "REMITTANCE", 700, 120, SANS, 700); g.fillRect(90, 150, 820, 3);
  lines(g, 24, 36, 90, 200, ["Vendor 004417     Check 88120     Page 1"]);
  g.fillStyle = "#dcd8cc"; for (let i = 0; i < 9; i++) if (i % 2) g.fillRect(90, 262 + i * 58, 820, 58); g.fillStyle = "#1c1b19";
  const rows = [["Invoice", "Description", "Amount"], ["55-0917", "480 units, item 2210", "7,200.00"], ["55-0917", "260 units, item 2214", "5,200.00"], ["", "Invoice total", "12,400.00"], ["CODE 22", "Shortage", "-2,550.00"], ["", "Paid", "9,850.00"]];
  rows.forEach((r, i) => { type(g, 27, r[0], 105, 300 + i * 58); type(g, 27, r[1], 275, 300 + i * 58); g.textAlign = "right"; type(g, 27, r[2], 895, 300 + i * 58); g.textAlign = "left"; });
  lines(g, 25, 40, 90, 900, ["Deductions may be disputed online with a", "signed proof of delivery."]); foot(g);
};
const freight = (g) => {
  type(g, 34, "INVENTED FREIGHT LINES", 90, 130, SANS, 700); type(g, 24, "Cargo Claims Dept.", 90, 168, SANS);
  lines(g, 25, 36, 640, 130, ["Claim  FC-20418", "Pro    771-3302", "Page   1 of 1"]); g.fillRect(90, 235, 820, 3);
  lines(g, 28, 44, 90, 300, ["RE: Loss and damage claim", "    1 crate, pump assembly", "    Amount claimed   $6,300.00"]);
  lines(g, 28, 44, 90, 480, ["We have finished our review of the above", "claim. Our records show the shipment was", "delivered and signed for. No exception was", "noted by our driver at the time.", "",
    "Without proof that the damage took place", "in transit, we are unable to make payment."]);
  lines(g, 28, 44, 90, 1010, ["Claims Examiner 14", "cc: file"]); foot(g);
};
const roof = (g) => {
  type(g, 40, "Invented Home Insurance", 90, 130, SANS, 700); type(g, 24, "Estimate of repairs, hail, one dwelling", 90, 170, SANS); g.fillRect(90, 200, 820, 3);
  const rows = [["Remove roof, front slope", "2,100.00"], ["Shingles, front slope", "8,900.00"], ["Felt and flashing", "2,400.00"], ["Haul and dump", "1,200.00"], ["Rear slope", "not included"]];
  rows.forEach((r, i) => { type(g, 29, r[0], 90, 290 + i * 62); g.textAlign = "right"; type(g, 29, r[1], 905, 290 + i * 62); g.textAlign = "left"; g.fillRect(90, 308 + i * 62, 820, 1); });
  type(g, 32, "Contractor's price", 90, 700); type(g, 32, "Approved", 90, 760); g.textAlign = "right"; type(g, 32, "21,000.00", 905, 700); type(g, 32, "14,600.00", 905, 760); g.textAlign = "left";
  lines(g, 27, 42, 90, 900, ["Our adjuster did not see hail damage on", "the rear slope."]); foot(g);
};
const clinic = (g) => {
  type(g, 46, "Invented Health Plan", 90, 135, SANS, 700); type(g, 23, "Utilization Management", 90, 172, SANS);
  lines(g, 25, 36, 640, 135, ["Member   DANA I.", "Ref      DEMO-2001"]); type(g, 34, "NOTICE OF ADVERSE DETERMINATION", 90, 300); g.fillRect(90, 325, 820, 2);
  lines(g, 28, 44, 90, 400, ["Service requested:  DRUG IOTA", "Billed amount:      $18,500.00", "Decision:           not approved"]);
  lines(g, 28, 44, 90, 580, ["The request does not meet our criteria.", "The member must first try and fail two", "preferred drugs. We did not receive records", "showing that this took place."]);
  lines(g, 28, 44, 90, 1100, ["You may appeal. We must receive your", "appeal within 30 days of this notice."]); foot(g);
};
const NOTE = [[430, "has rheumatoid arthritis.", 280], [640, "Drug Alpha was tried for 16 weeks", 90], [686, "without relief.", 90], [840, "Drug Beta was tried for 12 weeks and", 90], [886, "caused liver warnings.", 90]];
const note = (g) => {
  type(g, 40, "Clinic note", 90, 130, SANS, 700); lines(g, 27, 40, 90, 185, ["Patient: Dana Invented"]); g.fillRect(90, 215, 820, 2);
  lines(g, 31, 46, 90, 292, ["Seen today for joint pain and stiffness", "in the morning. Follow up visit."]); type(g, 31, "The patient", 90, 430);
  for (const [y, words, x] of NOTE) type(g, 31, words, x + (x > 90 ? 28 : 0), y);
  lines(g, 31, 46, 90, 520, ["Labs reviewed with the patient."]); lines(g, 31, 46, 90, 1000, ["Plan: ask the insurer for Drug Iota.", "Return in 6 weeks."]); foot(g);
};
const appeal = (g) => {
  type(g, 40, "Appeal of the denial of Drug Iota", 90, 140, SANS, 700); type(g, 26, "To: Invented Health Plan      Ref: DEMO-2001", 90, 190, SANS); g.fillRect(90, 220, 820, 2);
  type(g, 30, "The plan asks for two preferred drugs to be tried first.", 90, 300, SANS); type(g, 30, "Dana has tried both.", 90, 342, SANS);
  type(g, 32, "Drug Alpha was tried for 16 weeks without relief.", 90, 450, SANS, 600); type(g, 32, "Drug Beta was tried for 12 weeks and caused", 90, 640, SANS, 600); type(g, 32, "liver warnings.", 90, 682, SANS, 600);
  g.fillStyle = BLUE; g.fillRect(90, 480, 5, 74); g.fillRect(90, 712, 5, 114);
  lines(g, 25, 38, 118, 508, ["Clinic note: \"Drug Alpha was tried for", "16 weeks without relief.\""]); lines(g, 25, 38, 118, 742, ["Clinic note: \"Drug Beta was tried for", "12 weeks and caused liver warnings.\""]);
  g.fillStyle = "#1c1b19"; type(g, 30, "We ask the plan to approve Drug Iota.", 90, 930, SANS); g.fillRect(90, 1180, 520, 2); type(g, 24, "Read and approved by", 90, 1215, SANS); foot(g);
};

// ---- What a hand adds to it: n goes from 0 up as the reader scrolls ----
const pen = (g, colour, width) => { g.strokeStyle = colour; g.lineWidth = width; g.lineCap = g.lineJoin = "round"; g.setLineDash([]); g.globalCompositeOperation = "multiply"; };
const ring = (x, y, a, b) => (g, n) => {
  pen(g, RED, 7); g.beginPath();
  for (let i = 0; i <= 60 * n; i++) { const s = i / 60, w = -2.4 + s * (TAU + 0.5), r = 1 + s * 0.09; g.lineTo(x + Math.cos(w) * a * r, y + Math.sin(w) * b * r + s * 5); }
  g.stroke();
};
const under = (g, x, y, words, k) => {
  g.font = `400 31px ${TYPED}`; const w = g.measureText(words).width * k; pen(g, BLUE, 6); g.beginPath(); g.moveTo(x, y + 12); g.quadraticCurveTo(x + w / 2, y + 7, x + w, y + 13); g.stroke();
};
const found = (g, n) => {
  if (n > 0) under(g, 308, 430, NOTE[0][1], clamp(n));
  if (n > 1) { under(g, 90, 640, NOTE[1][1], clamp((n - 1) * 1.5)); if (n > 1.66) under(g, 90, 686, NOTE[2][1], clamp((n - 1.66) * 3)); }
  if (n > 2) { under(g, 90, 840, NOTE[3][1], clamp((n - 2) * 1.5)); if (n > 2.66) under(g, 90, 886, NOTE[4][1], clamp((n - 2.66) * 3)); }
};
const NAME = "M250 636c14-34 28-46 32-36 5 13-26 48-14 46 14-3 24-34 34-34 8 0-6 26 4 26 11 0 16-24 26-24 8 0-4 22 6 22 12 0 20-40 34-52 8-6 8 6 0 18-10 16-18 34-6 34 16 0 34-26 58-24 20 2 6 18 40 6";
const signed = (g, n) => {
  if (n > 0 && n <= 1) { g.save(); g.translate(-430, -550); g.scale(2.15, 2.65); pen(g, BLUE, 3.2); g.setLineDash([n * 640, 900]); g.stroke(new Path2D(NAME)); g.restore(); }
  if (n > 1) { g.font = `600 32px ${SANS}`; const x = 90 + g.measureText("Drug Alpha was tried for ").width, w = g.measureText("16 weeks").width; pen(g, RED, 6); g.beginPath(); g.moveTo(x - 4, 442); g.lineTo(x + w + 4, 437); g.stroke(); g.fillStyle = RED; g.fillText("20 weeks", x, 402); type(g, 26, "Not approved: the words changed", 90, 1160, SANS, 600); }
};
// Ink from a rubber stamp: worn, uneven, and it lets the print show through.
const stamp = (word, x, y, size, turn) => {
  let ink = null;
  return (g, n, c) => {
    if (n < 1) return;
    if (!ink) {
      ink = document.createElement("canvas"); ink.width = c.width; ink.height = c.height;
      const i = ink.getContext("2d"), s = c.width / 1000;
      i.scale(s, s); i.translate(x, y); i.rotate(turn); i.fillStyle = i.strokeStyle = RED; i.font = `800 ${size}px ${SANS}`; i.textAlign = "center"; i.textBaseline = "middle";
      const w = i.measureText(word).width + size * 0.6;
      i.lineWidth = size * 0.09; i.strokeRect(-w / 2, -size * 0.72, w, size * 1.4); i.fillText(word, 0, size * 0.03); i.globalCompositeOperation = "destination-out";
      for (let j = 0; j < 9000; j++) { i.globalAlpha = 0.15 + rnd() * 0.45; i.fillRect((rnd() - 0.5) * w * 1.1, (rnd() - 0.5) * size * 1.7, 0.8 + rnd() * 2.4, 0.8 + rnd() * 1.6); }
      for (let j = 0; j < 7; j++) {
        const x0 = (rnd() - 0.5) * w, y0 = (rnd() - 0.5) * size, r = size * (0.2 + rnd() * 0.35), dry = i.createRadialGradient(x0, y0, 0, x0, y0, r);
        dry.addColorStop(0, "rgba(0,0,0,.45)"); dry.addColorStop(1, "rgba(0,0,0,0)"); i.globalAlpha = 1; i.fillStyle = dry; i.fillRect(x0 - r, y0 - r, r * 2, r * 2);
      }
    }
    g.globalCompositeOperation = "multiply"; g.globalAlpha = 0.93; g.drawImage(ink, 0, 0, 1000, c.height / c.width * 1000);
  };
};
function sheet(w, draw) {
  const c = document.createElement("canvas"); c.width = w; c.height = Math.round(w * H);
  const g = c.getContext("2d"); g.fillStyle = "#f6f4ee"; g.fillRect(0, 0, c.width, c.height); g.scale(w / 1000, w / 1000); g.fillStyle = "#1c1b19"; draw(g);
  return c;
}

export function start(renderer, phone) {
  const scene = new T.Scene(), camera = new T.PerspectiveCamera(35, 1, 0.1, 60);
  const DESK = new T.Color("#2f4a40"), NIGHT = new T.Color("#0b0f0d"), LOST = new T.Color("#d23a26"), WHITE = new T.Color("#ffffff");
  scene.background = DESK.clone(); renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.PCFShadowMap;
  const sun = new T.DirectionalLight("#fff3e0", 1.75), map = phone ? 2048 : 3072;
  sun.position.set(-5, 9, 6); sun.castShadow = true; sun.shadow.mapSize.set(map, map); sun.shadow.radius = 5; sun.shadow.bias = -0.0006; sun.shadow.normalBias = 0.035;
  Object.assign(sun.shadow.camera, { left: -9, right: 9, top: 9, bottom: -6, near: 1, far: 26 });
  scene.add(new T.HemisphereLight("#ffffff", "#c9c2b4", 1.75), sun);
  const desk = new T.Mesh(new T.PlaneGeometry(80, 80), new T.ShadowMaterial({ opacity: 0.42 }));
  desk.rotation.x = -Math.PI / 2; desk.receiveShadow = true; scene.add(desk);
  const sharp = renderer.capabilities.getMaxAnisotropy(), e = new T.Euler();
  const texture = (c) => { const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; t.anisotropy = sharp; return t; };

  // ---- The 626 sheets: four prints, each with its own curl ----
  const all = [];
  BINS.forEach(([won, lost], bin) => { for (let i = 0; i < won + lost; i++) all.push({ bin, level: i, lost: i >= won }); });
  const mix = all.map((_, i) => i); for (let i = mix.length - 1; i > 0; i--) { const j = Math.floor(rnd() * (i + 1)); [mix[i], mix[j]] = [mix[j], mix[i]]; }
  mix.forEach((who, rank) => {
    const a = all[who], x = bell() * 1.75, z = bell() * 1.5, r = Math.hypot(x, z * 1.3);
    a.from = new T.Vector3(x, 0.012 + rank * 0.0034 * Math.exp(-((r / 1.35) ** 2)) + rank * 0.00006, z);
    a.fromTurn = new T.Quaternion().setFromEuler(e.set(-Math.PI / 2 + bell() * 0.16, bell() * 0.16, rnd() * TAU));
    a.to = new T.Vector3((a.bin - 4.5) * 1.24 + bell() * 0.02, 0.012 + a.level * 0.0135, bell() * 0.02);
    a.toTurn = new T.Quaternion().setFromEuler(e.set(-Math.PI / 2, 0, bell() * 0.05));
    a.wait = 0.02 * a.bin + 0.42 * (a.level / 250) + rnd() * 0.08; a.kind = who % 4; a.falls = (rank / all.length) * 0.62;
  });
  const packs = [0, 1, 2, 3].map((n) => {
    const geo = new T.PlaneGeometry(W, H, 6, 8), p = geo.attributes.position;
    for (let i = 0; i < p.count; i++) p.setZ(i, 0.08 * (p.getX(i) ** 2 * [1, 0.2, 0.7, 0.1][n] + p.getY(i) ** 2 * [0.1, 0.5, 0.3, 0.8][n]));
    geo.computeVertexNormals();
    const own = all.filter((a) => a.kind === n), mesh = new T.InstancedMesh(geo, new T.MeshStandardMaterial({ map: texture(sheet(phone ? 640 : 900, filler(n))), roughness: 0.94, side: T.DoubleSide }), own.length);
    mesh.castShadow = mesh.receiveShadow = true; mesh.frustumCulled = false; scene.add(mesh);
    return { mesh, own };
  });
  const m = new T.Matrix4(), v = new T.Vector3(), q = new T.Quaternion(), spin = new T.Quaternion(), one = new T.Vector3(1, 1, 1), axis = new T.Vector3(1, 0, 0), tint = new T.Color();
  let was = -1;
  function pile(k, fallen) {
    if (k + fallen * 10 === was) return; was = k + fallen * 10;
    for (const { mesh, own } of packs) {
      own.forEach((a, i) => {
        const t = ease(part(k, a.wait, a.wait + 0.42)), air = Math.sin(t * Math.PI), high = (1 - part(fallen, a.falls, a.falls + 0.38)) ** 2;
        v.lerpVectors(a.from, a.to, t); v.y += air * (1.1 + (a.level % 7) * 0.12) + high * 6; v.x += high * Math.sin(a.falls * 90) * 0.8;
        q.slerpQuaternions(a.fromTurn, a.toTurn, t).multiply(spin.setFromAxisAngle(axis, air * 0.7 + high * 2.4));
        mesh.setMatrixAt(i, m.compose(v, q, one)); mesh.setColorAt(i, tint.copy(WHITE).lerp(LOST, a.lost ? part(t, 0.3, 0.9) : 0));
      });
      mesh.instanceMatrix.needsUpdate = true; mesh.instanceColor.needsUpdate = true;
    }
  }

  // ---- The sheets that are read ----
  function page(print, hand, times, o) {
    const w = phone ? 1000 : 1500, clean = sheet(w, print), c = sheet(w, print), g = c.getContext("2d"), tex = texture(c);
    const geo = new T.PlaneGeometry(W, H, 24, 48), flat = geo.attributes.position.array.slice();
    const mesh = new T.Mesh(geo, new T.MeshStandardMaterial({ map: tex, roughness: 0.92, side: T.DoubleSide })); mesh.castShadow = mesh.receiveShadow = true; mesh.visible = false; scene.add(mesh);
    let shown = 0;
    const L = { mesh, times, hit: 0, near: 2.75, fold: 2.75, turn: 0.2, spin: 0, side: 1, home: new T.Vector3((rnd() - 0.5) * 0.7, 2, 0.35), ...o };
    L.mark = (n, now) => { // redrawn only when the hand has moved
      n = Math.round(n * 24) / 24; if (n === shown) return;
      if (n >= 1 && shown < 1 && L.heavy) L.hit = now;
      shown = n; g.setTransform(1, 0, 0, 1, 0, 0); g.globalAlpha = 1; g.globalCompositeOperation = "source-over"; g.drawImage(clean, 0, 0);
      g.scale(w / 1000, w / 1000); hand(g, n, c); tex.needsUpdate = true;
    };
    L.bend = (fold, curl, dent) => {
      const p = geo.attributes.position, crease = H / 6, cos = Math.cos(fold), sin = Math.sin(fold);
      for (let i = 0; i < p.count; i++) {
        const x = flat[i * 3], s = flat[i * 3 + 1], far = s > crease ? s - crease : s < -crease ? s + crease : 0, d = Math.hypot(x, s + 0.17);
        p.setXYZ(i, x, far ? s - far + far * cos : s, far * sin + curl * (x * x + 0.35 * x * s) - dent * Math.exp(-d * d * 9) * Math.cos(d * 9));
      }
      p.needsUpdate = true; geo.computeVertexNormals();
    };
    return L;
  }
  const slam = (t) => (t >= 8.3 ? 1 : 0);
  const pages = [
    page(store, ring(432, 666, 108, 38), [0.9, 1.5, 2.2, 2.6], { fold: 0, spin: 2.9, turn: -0.2, n: (t) => part(t, 1.6, 1.85) }),
    page(supplier, ring(812, 524, 118, 36), [2.3, 2.9, 3.6, 4], { fold: 0.9, turn: 0.22, side: -1, n: (t) => part(t, 3, 3.25) }),
    page(freight, ring(518, 379, 112, 36), [3.7, 4.3, 5, 5.4], { turn: -0.22, n: (t) => part(t, 4.4, 4.65) }),
    page(roof, ring(815, 750, 125, 40), [5.1, 5.7, 6.4, 6.8], { fold: 0, spin: -2.9, turn: 0.2, side: -1, n: (t) => part(t, 5.8, 6.05) }),
    page(clinic, stamp("DENIED", 500, 890, 168, -0.16), [6.9, 7.7, 10.1, 10.6], { near: 2.45, turn: 0.16, heavy: true, n: slam }),
    page(note, found, [10.3, 11, 14.4, 14.9], { turn: -0.16, side: -1, n: (t) => part(t, 11.4, 11.7) + part(t, 12.3, 12.7) + part(t, 13.2, 13.6) }),
    page(appeal, signed, [14.6, 15.3, 19.1, 19.6], { turn: 0.14, n: (t) => (t >= 18.1 ? 1.5 : part(t, 16.6, 17.4)) }),
  ];
  const lie = new T.Quaternion().setFromEuler(new T.Euler(-Math.PI / 2, 0, 0.4)), fwd = new T.Vector3(), side = new T.Vector3(), top = new T.Vector3(), spot = new T.Vector3(), tilt = new T.Quaternion();
  function hold(L, t, now) {
    const [rise, still, leave, gone] = L.times; L.mesh.visible = t > rise && t < gone; if (!L.mesh.visible) return 0;
    L.mark(L.n(t), now);
    const k = ease(part(t, rise, still)), out = ease(part(t, leave, gone)), jolt = L.hit && L.n(t) >= 1 ? Math.exp(-(now - L.hit) / 140) : 0;
    const away = Math.max(L.near, 1.1 / (0.6306 * camera.aspect));
    camera.getWorldDirection(fwd); side.setFromMatrixColumn(camera.matrixWorld, 0); top.setFromMatrixColumn(camera.matrixWorld, 1);
    spot.copy(camera.position).addScaledVector(fwd, away + jolt * 0.16);
    L.mesh.position.lerpVectors(L.home, spot, k).addScaledVector(side, out * 2.8 * L.side * (camera.aspect < 1 ? 0.6 : 1)).addScaledVector(top, out * 1.1 + Math.sin(k * Math.PI) * 0.25);
    tilt.setFromEuler(e.set(-0.05 + jolt * 0.12, L.turn * (1 - part(t, still, leave) * 1.6) - out * 1.1 * L.side + (1 - k) * L.spin, 0.025 - out * 0.4 * L.side));
    L.mesh.quaternion.slerpQuaternions(lie, q.copy(camera.quaternion).multiply(tilt), k);
    L.bend(L.fold * (1 - ease(part(t, rise + (still - rise) * 0.25, still))) + (L.fold > 2 ? 0.13 : 0.02), 0.09 + out * 0.5 + (1 - k) * 0.35, jolt * 0.11);
    return jolt;
  }

  // The numbers under the stacks lie on the desk
  const strip = document.createElement("canvas"); strip.width = 2480; strip.height = 200;
  const s = strip.getContext("2d"); s.fillStyle = "#ffffff"; s.textAlign = "center"; s.font = `700 84px ${SANS}`;
  BINS.forEach((_, i) => s.fillText(i === 9 ? "90%+" : `${i * 10}%`, 124 + i * 248, 120));
  const marks = new T.Mesh(new T.PlaneGeometry(12.4, 1), new T.MeshBasicMaterial({ map: texture(strip), transparent: true, opacity: 0 }));
  marks.rotation.x = -Math.PI / 2; marks.position.set(0, 0.012, 1.35); scene.add(marks);

  // ---- One camera move from start to end: [t, where it is, what it looks at] ----
  const KEYS = [[0, 0.5, 1.9, 5.6, 0, 0.95, 0], [1.4, 0, 2.9, 5.6, 0, 1.1, 0], [6.8, -0.7, 3.2, 5.8, 0, 1.2, 0], [10.4, 0, 3.1, 5.6, 0, 1.3, 0], [19.2, 0.6, 3.1, 5.6, 0, 1.3, 0], [21.6, 3.2, 4.75, 13.5, 0.5, 1.75, 0], [23.6, -1.4, 4.5, 14, 0, 2, 0]];
  const TALL = { 5: [21.6, -17, 8, 4, -1, 1, 0], 6: [23.6, -16, 6, 3, -1, 1, 0] };
  const eye = new T.Vector3(), aim = new T.Vector3(); let wide = 1, high = 1, bump = 0;
  function look(t) {
    const tall = camera.aspect < 1, key = (i) => (tall && TALL[i]) || KEYS[i];
    let i = 0; while (i < KEYS.length - 2 && t > KEYS[i + 1][0]) i++;
    const A = key(i), B = key(i + 1), k = ease(part(t, A[0], B[0])), at = (n) => A[n] + (B[n] - A[n]) * k;
    eye.set(at(1), at(2), at(3)); aim.set(at(4), at(5), at(6));
    const end = ease(part(t, 19.4, 21)), alone = ease(part(t, 6.8, 7.6)) * (1 - ease(part(t, 8.75, 9.1))), beside = (1 - alone) * (1 - end), hook = 1 - ease(part(t, 0.3, 1.2));
    if (tall) { eye.sub(aim).multiplyScalar(1 + 0.4 * (1 - end)).add(aim); camera.setViewOffset(wide, high, 0, high * (0.15 * beside * (1 - hook) - 0.2 * hook - 0.1 * end), wide, high); }
    else camera.setViewOffset(wide, high, -wide * (0.2 * beside + 0.15 * hook), 0, wide, high);
    eye.x += Math.sin(bump * 40) * bump * 0.05; eye.y += Math.cos(bump * 33) * bump * 0.06;
    camera.position.copy(eye); camera.lookAt(aim); camera.updateMatrixWorld();
  }
  /** Draws the moment `t`. Says whether something is still moving by itself. */
  function frame(t, now, fallen = 1) {
    look(t); bump = 0; for (const L of pages) bump = Math.max(bump, hold(L, t, now));
    const dark = ease(part(t, 6.7, 7.5)) * (1 - ease(part(t, 10.1, 10.9)));
    scene.background.copy(DESK).lerp(NIGHT, dark); for (const { mesh } of packs) mesh.material.color.setScalar(1 - dark * 0.95);
    pile(part(t, 19.4, 22), fallen); marks.material.opacity = part(t, 21.4, 22); marks.visible = t > 21.4;
    renderer.render(scene, camera);
    return bump > 0.004;
  }
  const size = (w, h) => { wide = w; high = h; renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); };
  return { frame, size, camera, pages, all };
}
