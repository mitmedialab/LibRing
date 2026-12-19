// Ring Modular Synth: a modular synth played by the ring, with Modular Synth JS
// (lib/modular-synth.js). Presets: Blade Runner (default), Terminator, and the RingCV
// example patch for VCV Rack (LibRingVCV.git/examples/RingCV-simple-test.vcv) as dubstep:
//   VCV:  Ring X -> VCF cutoff, Ring Y -> VCF resonance, Ring touch -> ADSR gate,
//         VCO (saw) -> VCF -> VCA (ADSR) -> audio, Scope shows X and Y.
//   Here: Modular Synth JS has no external CV
//   inputs, so the ring's "cables" drive module parameters (any numeric one, chosen in the
//   page) and the touch sends note events (its envelopes are triggered by notes).
import * as ring from '../shared/ring-ble.js';
import { drawSeries, prepareCanvas } from '../shared/plot.js';

const ModularSynth = globalThis.ModularSynth;
const defs = ModularSynth.definitions;
const STORE = 'libring-modular-synth-v2'; // v2: Blade Runner default (v1: the VCV patch)
const FILE_FORMAT = 'libring-modular-synth';
const RING_TAU = 0.04; // s: glide between ring samples (~11/s; VCV module: 30 ms smoothing)
const TILT_SPAN = 110; // tilt scope: ~10 s at the ring's rate
const AXES = ['x', 'y', 'z'];

// Presets: a patch, the ring's cables and the touch settings
const PRESETS = {
    // Vangelis, Blade Runner Main Titles style (Yamaha CS-80 brass): two detuned saws an
    // octave apart (+ a triangle an octave down for the bass), a slow brass swell (amp + filter envelopes), gentle vibrato, and long
    // echoes for the big Lexicon reverb (no reverb module here: two delays in series).
    // The ring plays the CS-80's performance controls: X tilt = brightness (aftertouch),
    // Y tilt = vibrato depth (ribbon / aftertouch), Z = how much "space".
    bladerunner: {
        label: 'Blade Runner (Vangelis)',
        patch: {
            version: '1.0.0',
            modules: [
                { id: 'vco1', type: 'oscillator', params: { wave: 'sawtooth', frequency: 73.42, detune: -1207, level: 0.5 } },
                { id: 'vco2', type: 'oscillator', params: { wave: 'sawtooth', frequency: 146.83, detune: 6, level: 0.4 } },
                { id: 'sub', type: 'oscillator', params: { wave: 'triangle', frequency: 73.42, detune: -1200, level: 0.5 } },
                { id: 'vib', type: 'lfo', params: { wave: 'sine', rate: 5.5, depth: 8 } },
                { id: 'mix', type: 'mixer', params: { a: 0.7, b: 0.45, c: 0.6 } },
                { id: 'hpf', type: 'filter', params: { type: 'highpass', cutoff: 35, resonance: 0.7 } },
                { id: 'vcf', type: 'filter', params: { type: 'lowpass', cutoff: 850, resonance: 1.5 } },
                { id: 'sweep', type: 'envelope', params: { attack: 0.65, decay: 4, sustain: 0.25, release: 3, amount: 1000 } },
                { id: 'adsr', type: 'envelope', params: { attack: 0.25, decay: 1.9, sustain: 0.6, release: 1.8, amount: 1 } },
                { id: 'vca', type: 'vca', params: { gain: 0 } },
                { id: 'echo', type: 'delay', params: { time: 0.29, feedback: 0.4, mix: 0.3 } },
                { id: 'space', type: 'delay', params: { time: 0.47, feedback: 0.55, mix: 0.35 } },
                { id: 'out', type: 'output', params: { volume: 0.45 } },
            ],
            connections: [
                { from: 'vco1', output: 'out', to: 'mix', input: 'a', amount: 1 },
                { from: 'vco2', output: 'out', to: 'mix', input: 'b', amount: 1 },
                { from: 'sub', output: 'out', to: 'mix', input: 'c', amount: 1 },
                { from: 'vib', output: 'out', to: 'vco1', input: 'pitch', amount: 1 },
                { from: 'vib', output: 'out', to: 'vco2', input: 'pitch', amount: 1 },
                { from: 'mix', output: 'out', to: 'hpf', input: 'in', amount: 1 },
                { from: 'hpf', output: 'out', to: 'vcf', input: 'in', amount: 1 },
                { from: 'sweep', output: 'out', to: 'vcf', input: 'cutoff', amount: 1 },
                { from: 'vcf', output: 'out', to: 'vca', input: 'in', amount: 1 },
                { from: 'adsr', output: 'out', to: 'vca', input: 'gain', amount: 1 },
                { from: 'vca', output: 'out', to: 'echo', input: 'in', amount: 1 },
                { from: 'echo', output: 'out', to: 'space', input: 'in', amount: 1 },
                { from: 'space', output: 'out', to: 'out', input: 'in', amount: 1 },
            ],
        },
        cables: {
            x: { target: 'vcf.cutoff', min: 200, max: 3500 },
            y: { target: 'vib.depth', min: 0, max: 25 },
            z: { target: 'space.mix', min: 0.1, max: 0.6 },
        },
        touch: { mode: 'step', note: 50, steps: 'D3 F3 A3 C4 A3 F3', toggle: false },
    },
    // Terminator style (Brad Fiedel, 1984), played like the Blade Runner preset: a dark lead
    // (detuned saw + square, a CS-50-like voice) doubled two octaves down by a saw bass, with
    // echoes. Each touch plays the next note of the melody while touched. Ring: X = brightness, Y = vibrato depth, Z = space (as Blade Runner).
    terminator: {
        label: 'Terminator (Brad Fiedel)',
        patch: {
            version: '1.0.0',
            modules: [
                { id: 'lead1', type: 'oscillator', params: { wave: 'sawtooth', frequency: 293.66, detune: -5, level: 0.45 } },
                { id: 'lead2', type: 'oscillator', params: { wave: 'square', frequency: 293.66, detune: 7, level: 0.3 } },
                { id: 'bass', type: 'oscillator', params: { wave: 'sawtooth', frequency: 73.42, detune: -2400, level: 0.35 } },
                { id: 'vib', type: 'lfo', params: { wave: 'sine', rate: 5, depth: 6 } },
                { id: 'mix', type: 'mixer', params: { a: 0.6, b: 0.45, c: 0.55 } },
                { id: 'hpf', type: 'filter', params: { type: 'highpass', cutoff: 35, resonance: 0.7 } },
                { id: 'vcf', type: 'filter', params: { type: 'lowpass', cutoff: 1100, resonance: 3 } },
                { id: 'sweep', type: 'envelope', params: { attack: 0.3, decay: 1.5, sustain: 0.3, release: 1.5, amount: 900 } },
                { id: 'adsr', type: 'envelope', params: { attack: 0.06, decay: 0.8, sustain: 0.75, release: 1.4, amount: 1 } },
                { id: 'vca', type: 'vca', params: { gain: 0 } },
                { id: 'echo', type: 'delay', params: { time: 0.33, feedback: 0.35, mix: 0.25 } },
                { id: 'space', type: 'delay', params: { time: 0.5, feedback: 0.5, mix: 0.35 } },
                { id: 'out', type: 'output', params: { volume: 0.5 } },
            ],
            connections: [
                { from: 'lead1', output: 'out', to: 'mix', input: 'a', amount: 1 },
                { from: 'lead2', output: 'out', to: 'mix', input: 'b', amount: 1 },
                { from: 'bass', output: 'out', to: 'mix', input: 'c', amount: 1 },
                { from: 'vib', output: 'out', to: 'lead1', input: 'pitch', amount: 1 },
                { from: 'vib', output: 'out', to: 'lead2', input: 'pitch', amount: 1 },
                { from: 'mix', output: 'out', to: 'hpf', input: 'in', amount: 1 },
                { from: 'hpf', output: 'out', to: 'vcf', input: 'in', amount: 1 },
                { from: 'sweep', output: 'out', to: 'vcf', input: 'cutoff', amount: 1 },
                { from: 'vcf', output: 'out', to: 'vca', input: 'in', amount: 1 },
                { from: 'adsr', output: 'out', to: 'vca', input: 'gain', amount: 1 },
                { from: 'vca', output: 'out', to: 'echo', input: 'in', amount: 1 },
                { from: 'echo', output: 'out', to: 'space', input: 'in', amount: 1 },
                { from: 'space', output: 'out', to: 'out', input: 'in', amount: 1 },
            ],
        },
        cables: {
            x: { target: 'vcf.cutoff', min: 200, max: 3500 },
            y: { target: 'vib.depth', min: 0, max: 25 },
            z: { target: 'space.mix', min: 0.1, max: 0.6 },
        },
        touch: {
            mode: 'step', note: 50, bpm: 120, toggle: false,
            steps: 'D4 E4 F4 E4 C4 F3, D4 E4 F4 E4 C4 A4 G4',
        },
    },
    // The RingCV example patch for VCV Rack (ring -> VCO / VCF / ADSR / VCA), as a dubstep
    // wobble bass: saw + square through a resonant lowpass swept by an LFO (the "wub"), a
    // clean sine sub an octave down, short echo. Touch toggles the note (press = on, press
    // again = off). Ring: X tilt = wobble speed, Y tilt = resonance (as in the VCV patch),
    // Z = filter brightness. No clicks: the cutoff (Z) minus the wobble depth stays above
    // 0 Hz (550 - 500 = 50 Hz); below 0 the filter clamps and clicks at every wobble. The
    // 20 ms attack and 250 ms release don't click either.
    ringcv: {
        label: 'RingCV example (dubstep)',
        patch: {
            version: '1.0.0',
            modules: [
                { id: 'vco', type: 'oscillator', params: { wave: 'sawtooth', frequency: 82.41, detune: 0, level: 0.5 } },
                { id: 'vco2', type: 'oscillator', params: { wave: 'square', frequency: 82.41, detune: 7, level: 0.35 } },
                { id: 'sub', type: 'oscillator', params: { wave: 'sine', frequency: 41.2, detune: -1200, level: 0.55 } },
                { id: 'mix', type: 'mixer', params: { a: 0.7, b: 0.6, c: 0 } },
                { id: 'vcf', type: 'filter', params: { type: 'lowpass', cutoff: 780, resonance: 11 } },
                { id: 'wob', type: 'lfo', params: { wave: 'sine', rate: 4.67, depth: 500 } },
                { id: 'bus', type: 'mixer', params: { a: 0.9, b: 0.8, c: 0 } },
                { id: 'adsr', type: 'envelope', params: { attack: 0.02, decay: 0.3, sustain: 0.9, release: 0.25, amount: 1 } },
                { id: 'vca', type: 'vca', params: { gain: 0 } },
                { id: 'echo', type: 'delay', params: { time: 0.21, feedback: 0.3, mix: 0.12 } },
                { id: 'out', type: 'output', params: { volume: 0.3 } },
            ],
            connections: [
                { from: 'vco', output: 'out', to: 'mix', input: 'a', amount: 1 },
                { from: 'vco2', output: 'out', to: 'mix', input: 'b', amount: 1 },
                { from: 'mix', output: 'out', to: 'vcf', input: 'in', amount: 1 },
                { from: 'wob', output: 'out', to: 'vcf', input: 'cutoff', amount: 1 },
                { from: 'vcf', output: 'out', to: 'bus', input: 'a', amount: 1 },
                { from: 'sub', output: 'out', to: 'bus', input: 'b', amount: 1 },
                { from: 'bus', output: 'out', to: 'vca', input: 'in', amount: 1 },
                { from: 'adsr', output: 'out', to: 'vca', input: 'gain', amount: 1 },
                { from: 'vca', output: 'out', to: 'echo', input: 'in', amount: 1 },
                { from: 'echo', output: 'out', to: 'out', input: 'in', amount: 1 },
            ],
        },
        cables: {
            x: { target: 'wob.rate', min: 3, max: 9 },
            y: { target: 'vcf.resonance', min: 2, max: 20 },
            z: { target: 'vcf.cutoff', min: 550, max: 1100 },
        },
        touch: { mode: 'note', note: 40, steps: 'E2 E2 G2 A2', toggle: true },
    },
};
const DEFAULT = PRESETS.bladerunner;

// Default cable range per parameter (else the parameter's full range)
const RANGES = {
    frequency: [65, 1047], detune: [-1200, 1200], cutoff: [150, 6000], resonance: [0.5, 18],
    rate: [0.1, 12], depth: [0, 500], time: [0.05, 1], feedback: [0, 0.85], mix: [0, 0.8],
    attack: [0.001, 1], decay: [0.05, 2], release: [0.05, 3], amount: [0, 2],
};
// Sliders and cables with a logarithmic scale (as in the Modular Synth JS demo)
const LOG = new Set(['frequency', 'cutoff', 'attack', 'decay', 'release', 'rate', 'amount', 'depth']);

const $ = (id) => document.getElementById(id);
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const clone = (o) => JSON.parse(JSON.stringify(o));
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// ─── Notes ───────────────────────────────────────────────────────────────────

const NAMES = ['C', 'C#', 'D', 'Eb', 'E', 'F', 'F#', 'G', 'Ab', 'A', 'Bb', 'B'];
const noteName = (n) => NAMES[n % 12] + (Math.floor(n / 12) - 1);
function parseNote(text) {
    const m = /^([A-Ga-g])([#b]?)(-?\d)$/.exec(text.trim());
    if (!m) return null;
    const base = { c: 0, d: 2, e: 4, f: 5, g: 7, a: 9, b: 11 }[m[1].toLowerCase()];
    const n = (Number(m[3]) + 1) * 12 + base + (m[2] === '#' ? 1 : m[2] === 'b' ? -1 : 0);
    return n >= 0 && n <= 127 ? n : null;
}
const parseSteps = (text) => text.split(/[\s,]+/).filter(Boolean).map(parseNote).filter((n) => n !== null);
// Loop: notes and rests ("-"); null if a word is neither
function parseLoop(text) {
    const words = text.split(/[\s,]+/).filter(Boolean);
    const steps = words.map((w) => (/^[-.]$/.test(w) ? null : parseNote(w)));
    return words.length && words.length <= 64 && steps.every((n, i) => n !== null || /^[-.]$/.test(words[i])) && steps.some((n) => n !== null) ? steps : null;
}

// ─── Synth and saved state ───────────────────────────────────────────────────

const synth = new ModularSynth();
let state = { preset: 'bladerunner', cables: clone(DEFAULT.cables), touch: clone(DEFAULT.touch) };

// A patch + its settings (a preset, the saved state or an imported file): throws if invalid,
// leaving the current one
function applySettings(s) {
    if (!s || typeof s !== 'object') throw new Error('Not a patch file');
    const cables = {}, touch = { ...clone(DEFAULT.touch), ...(s.touch || {}) };
    for (const axis of AXES) {
        const c = { ...DEFAULT.cables[axis], ...((s.cables || {})[axis] || {}) };
        if (typeof c.target !== 'string' || !Number.isFinite(c.min) || !Number.isFinite(c.max)) throw new Error(`Invalid ${axis} cable`);
        cables[axis] = { target: c.target, min: c.min, max: c.max };
    }
    if (!Number.isFinite(touch.bpm)) touch.bpm = 120;
    touch.bpm = clamp(touch.bpm, 30, 300);
    if (!['note', 'step', 'loop', 'none'].includes(touch.mode) || !Number.isInteger(touch.note) || typeof touch.steps !== 'string') throw new Error('Invalid touch settings');
    touch.toggle = !!touch.toggle;
    synth.loadPatch(s.patch); // validates the patch, keeps the current one if invalid
    state = { preset: presetOf(s), cables, touch };
}

// The preset a state comes from ('' if none): its name, else (saved before presets were
// named) the preset with the same modules
function presetOf(s) {
    if (typeof s.preset === 'string' && Object.hasOwn(PRESETS, s.preset)) return s.preset;
    const ids = (p) => p.modules.map((m) => m.id).join();
    return Object.keys(PRESETS).find((k) => ids(PRESETS[k].patch) === ids(s.patch)) || '';
}

function loadSaved() {
    try {
        const saved = JSON.parse(localStorage.getItem(STORE));
        if (!saved) return false;
        applySettings(saved);
        return true;
    } catch (e) {
        console.warn('Saved patch not loaded:', e);
        return false;
    }
}
if (!loadSaved()) applySettings({ ...DEFAULT, preset: 'bladerunner' });

let saveTimer = null;
function save() { // at most once per second (the ring moves parameters ~11 times/s)
    if (saveTimer) return;
    saveTimer = setTimeout(() => {
        saveTimer = null;
        try { localStorage.setItem(STORE, JSON.stringify({ patch: synth.toJSON(), ...state })); } catch (e) { /* private mode */ }
    }, 1000);
}

function message(text, error = false) {
    $('message').textContent = text;
    $('message').classList.toggle('error', error);
}

// ─── Parameters ──────────────────────────────────────────────────────────────

const paramDef = (id, key) => defs[synth.get(id).type].params[key];
const decimals = (d) => (String(d.step).split('.')[1] || '').length;
function formatValue(v, d) {
    if (d.unit === 'Hz' && v >= 1000) return (v / 1000).toFixed(2) + ' kHz';
    return v.toFixed(decimals(d)) + (d.unit ? ' ' + d.unit : '');
}
const toSlider = (v, d, log) => (!log ? v : 1000 * (d.min > 0 ? Math.log(v / d.min) / Math.log(d.max / d.min) : Math.log1p(v) / Math.log1p(d.max)));
function fromSlider(s, d, log) {
    if (!log) return Number(s);
    const raw = d.min > 0 ? d.min * Math.pow(d.max / d.min, s / 1000) : Math.expm1((s / 1000) * Math.log1p(d.max));
    return clamp(Number(raw.toFixed(decimals(d))), d.min, d.max);
}

// Set a parameter; ring values glide (RING_TAU) instead of the engine's 10 ms
function setParam(id, key, value, glide = 0) {
    const d = paramDef(id, key);
    value = clamp(value, d.min, d.max);
    synth.set(id, key, value);
    const param = synth.get(id).controls[key];
    if (glide && param instanceof AudioParam) {
        const t = synth.context.currentTime;
        param.cancelScheduledValues(t);
        param.setTargetAtTime(value, t, glide);
    }
    showParam(id, key, value);
    save();
}

// ─── Rack ────────────────────────────────────────────────────────────────────

const paramUI = new Map(); // 'id.key' -> {row, input, output, log}

function showParam(id, key, value) {
    const ui = paramUI.get(`${id}.${key}`);
    if (!ui) return;
    const d = paramDef(id, key);
    if (document.activeElement !== ui.input) ui.input.value = toSlider(value, d, ui.log);
    ui.output.textContent = formatValue(value, d);
}

function renderRack() {
    paramUI.clear();
    const host = $('modules'), outHost = $('out-slot'); // the output module: bottom row
    host.replaceChildren();
    outHost.replaceChildren();
    for (const m of synth.modules.values()) {
        const def = defs[m.type];
        const card = document.createElement('article');
        card.className = 'module';
        card.innerHTML = `<h3>${m.id.toUpperCase()}</h3><div class="desc">${def.label} · ${def.description}</div>`;
        for (const [key, d] of Object.entries(def.params)) {
            const row = document.createElement('div');
            row.className = 'control';
            const top = document.createElement('div');
            top.className = 'control-top';
            const label = document.createElement('label');
            label.textContent = key;
            const output = document.createElement('output');
            top.append(label, output);
            row.append(top);
            if (d.values) { // waveform, filter type
                const sel = document.createElement('select');
                sel.setAttribute('aria-label', `${m.id} ${key}`);
                for (const v of d.values) sel.add(new Option(v, v, false, v === m.params[key]));
                sel.onchange = () => { synth.set(m.id, key, sel.value); save(); };
                row.append(sel);
            } else {
                const log = LOG.has(key);
                const input = document.createElement('input');
                input.type = 'range';
                input.setAttribute('aria-label', `${m.id} ${key}`);
                Object.assign(input, log ? { min: 0, max: 1000, step: 1 } : { min: d.min, max: d.max, step: d.step });
                input.oninput = () => setParam(m.id, key, fromSlider(input.value, d, log));
                row.append(input);
                paramUI.set(`${m.id}.${key}`, { row, input, output, log, label });
                showParam(m.id, key, m.params[key]);
            }
            card.append(row);
        }
        const links = synth.connections.filter((c) => c.to === m.id).map((c) => `${c.input} ← ${c.from.toUpperCase()}`);
        if (links.length) {
            const el = document.createElement('div');
            el.className = 'links';
            el.textContent = links.join(' · ');
            card.append(el);
        }
        (m.type === 'output' ? outHost : host).append(card);
    }
    $('flow').textContent = flowText();
    markCables();
}

// "VCO → VCF → VCA → ECHO → OUT · ADSR → VCA gain"
function flowText() {
    const parts = [], seen = new Set();
    for (const m of synth.modules.values()) {
        if (m.type !== 'oscillator' && m.type !== 'noise') continue;
        const chain = [m.id]; // stops where it joins a chain already written ("VCO2 → MIX")
        for (let c; !seen.has(chain.at(-1)) && (c = synth.connections.find((x) => x.from === chain.at(-1) && defs[synth.get(x.to).type].inputs[x.input] === 'audio')) && chain.length < 16;) {
            if (chain.length > 1) seen.add(chain.at(-1));
            chain.push(c.to);
        }
        chain.slice(1).forEach((id) => seen.add(id));
        parts.push(chain.map((s) => s.toUpperCase()).join(' → '));
    }
    for (const c of synth.connections) if (defs[synth.get(c.to).type].inputs[c.input] === 'cv') parts.push(`${c.from.toUpperCase()} → ${c.to.toUpperCase()} ${c.input}`);
    return parts.join(' · ');
}

// Highlight the parameters driven by the ring
function markCables() {
    for (const ui of paramUI.values()) {
        ui.row.classList.remove('mapped', 'by-x', 'by-y', 'by-z');
        ui.label.querySelector('.badge')?.remove();
    }
    for (const axis of AXES) {
        const ui = paramUI.get(state.cables[axis].target);
        if (!ui) continue;
        ui.row.classList.add('mapped', `by-${axis}`);
        const badge = document.createElement('span');
        badge.className = `badge ${axis}`;
        badge.textContent = axis.toUpperCase();
        ui.label.append(badge);
    }
}

// ─── Cables from the ring ────────────────────────────────────────────────────

function targets() {
    const list = [['', '— nothing —']];
    for (const m of synth.modules.values())
        for (const [key, d] of Object.entries(defs[m.type].params))
            if (!d.values) list.push([`${m.id}.${key}`, `${m.id.toUpperCase()} · ${key}${d.unit ? ' (' + d.unit + ')' : ''}`]);
    return list;
}

function renderCables() {
    const body = $('cable-rows');
    body.replaceChildren();
    for (const axis of AXES) {
        const c = state.cables[axis];
        const tr = document.createElement('tr');
        tr.innerHTML = `<td><b class="${axis}">${axis.toUpperCase()}</b></td><td></td><td></td><td></td>`;
        const sel = document.createElement('select');
        sel.setAttribute('aria-label', `${axis} goes to`);
        for (const [v, text] of targets()) sel.add(new Option(text, v, false, v === c.target));
        if (sel.value !== c.target) c.target = ''; // module gone
        const lo = document.createElement('input'), hi = document.createElement('input');
        for (const [el, k] of [[lo, 'min'], [hi, 'max']]) {
            Object.assign(el, { type: 'number', step: 'any', value: c[k] });
            el.setAttribute('aria-label', `${axis} ${k === 'min' ? 'at -1 g' : 'at +1 g'}`);
            el.onchange = () => {
                const v = parseFloat(el.value);
                if (Number.isFinite(v)) c[k] = v; else el.value = c[k];
                save();
            };
        }
        sel.onchange = () => {
            c.target = sel.value;
            if (c.target) {
                const [id, key] = c.target.split('.');
                const d = paramDef(id, key);
                [c.min, c.max] = RANGES[key] ? RANGES[key].map((v) => clamp(v, d.min, d.max)) : [d.min, d.max];
                lo.value = c.min;
                hi.value = c.max;
            }
            markCables();
            save();
        };
        tr.children[1].append(sel);
        tr.children[2].append(lo);
        tr.children[3].append(hi);
        body.append(tr);
    }
}

// Ring axis (g) -> its target parameter: -1 g -> min, +1 g -> max
function driveCable(axis, g) {
    const c = state.cables[axis];
    if (!c.target) return;
    const [id, key] = c.target.split('.');
    if (!synth.modules.has(id)) return;
    const t = clamp((g + 1) / 2, 0, 1);
    const v = LOG.has(key) && c.min > 0 && c.max > 0 ? c.min * Math.pow(c.max / c.min, t) : c.min + (c.max - c.min) * t;
    setParam(id, key, v, RING_TAU);
}

// ─── Touch: note events ──────────────────────────────────────────────────────

let touchNote = null; // the note playing (null: none)
let looping = false; // the loop (sequencer) running
let stepIndex = 0;

function audioHint() {
    if (synth.context.state === 'running') return;
    message('Audio is still off: click anywhere in the page once (browsers need a click or a key before playing sound).', true);
}

function touchOn() {
    if (touchNote !== null || looping || state.touch.mode === 'none') return;
    if (state.touch.mode === 'loop') {
        const steps = parseLoop(state.touch.steps);
        if (!steps) return message('Invalid loop: notes and "-" for rests (example: C3 - - C3 - - C3 - C3 -).', true);
        synth.startSequencer({ steps, bpm: state.touch.bpm, gate: 0.5 });
        looping = true;
        audioHint();
        return;
    }
    let note = state.touch.note;
    if (state.touch.mode === 'step') {
        const steps = parseSteps(state.touch.steps);
        if (!steps.length) return message('No valid note in the sequence (example: C3 Eb3 G3 Bb3).', true);
        note = steps[stepIndex++ % steps.length];
    }
    touchNote = note;
    synth.noteOn(note);
    audioHint();
}

// Ring touch / pad / space bar pressed and released. Toggle: a press starts the note,
// the next press stops it (releases do nothing: a note can last longer than the 16 s the
// SR08's touch chip allows)
function press() {
    if (state.touch.toggle && state.touch.mode === 'step') stepPress();
    else if (state.touch.toggle && (touchNote !== null || looping)) touchOff();
    else touchOn();
}

// Toggle + sequence: each press plays the next note (the previous one stops), and the press
// after the last note stops; the next press starts the melody again
function stepPress() {
    const steps = parseSteps(state.touch.steps);
    if (!steps.length) return message('No valid note in the sequence (example: C3 Eb3 G3 Bb3).', true);
    if (touchNote !== null && stepIndex >= steps.length) {
        touchOff();
        stepIndex = 0;
        return;
    }
    const previous = touchNote;
    touchNote = steps[stepIndex++ % steps.length];
    synth.noteOn(touchNote);
    if (previous !== null && previous !== touchNote) synth.noteOff(previous);
    audioHint();
}
function release() {
    if (!state.touch.toggle) touchOff();
}

function touchOff() {
    if (looping) {
        synth.stopSequencer(); // also releases the envelopes
        looping = false;
    }
    if (touchNote === null) return;
    synth.noteOff(touchNote);
    touchNote = null;
}

function showTouch(pressed) {
    $('touch-led').classList.toggle('on', pressed);
    const count = state.touch.mode === 'step' ? parseSteps(state.touch.steps).length : 0;
    const position = count && touchNote !== null ? ` (${((stepIndex - 1) % count) + 1}/${count})` : '';
    $('val-touch').textContent = looping ? 'loop' : touchNote !== null ? noteName(touchNote) + position : pressed && state.touch.mode === 'none' ? 'touched' : 'off';
    $('pad').classList.toggle('playing', touchNote !== null || looping);
}

function renderTouch() {
    const mode = $('touch-mode'), note = $('touch-note'), steps = $('touch-steps'), bpm = $('touch-bpm');
    bpm.value = state.touch.bpm;
    mode.value = state.touch.mode;
    note.replaceChildren();
    for (let n = 36; n <= 84; n++) note.add(new Option(noteName(n), n, false, n === state.touch.note));
    steps.value = state.touch.steps;
    const toggle = $('touch-toggle');
    toggle.checked = state.touch.toggle;
    toggle.onchange = () => { state.touch.toggle = toggle.checked; touchOff(); showTouch(false); padLabel(); save(); };
    padLabel();
    const sync = () => {
        note.hidden = $('touch-note-label').hidden = mode.value !== 'note';
        steps.hidden = mode.value !== 'step' && mode.value !== 'loop';
        steps.title = mode.value === 'loop' ? 'Loop: notes and - for rests, one per 1/16 step' : 'Notes, e.g. C3 Eb3 G3 Bb3';
        bpm.hidden = $('touch-bpm-label').hidden = mode.value !== 'loop';
    };
    mode.onchange = () => { state.touch.mode = mode.value; touchOff(); stepIndex = 0; sync(); save(); };
    note.onchange = () => { state.touch.note = Number(note.value); save(); };
    steps.onchange = () => { state.touch.steps = steps.value; stepIndex = 0; save(); };
    bpm.onchange = () => {
        const v = parseFloat(bpm.value);
        if (Number.isFinite(v)) state.touch.bpm = clamp(v, 30, 300);
        bpm.value = state.touch.bpm;
        save();
    };
    sync();
}

// ─── Ring ────────────────────────────────────────────────────────────────────

const pad = $('pad');
const tilt = { x: [], y: [], z: [] };
let lastData = 0;
let connected = false;

function showAxis(axis, g) {
    const p = (clamp(g, -1.5, 1.5) / 1.5) * 50; // % of the meter, from its center
    const bar = $(`bar-${axis}`);
    bar.style.left = (p < 0 ? 50 + p : 50) + '%';
    bar.style.width = Math.abs(p) + '%';
    $(`val-${axis}`).textContent = (g >= 0 ? '+' : '') + g.toFixed(2) + ' g';
}

function drawTilt() {
    const canvas = $('tilt-scope');
    const opts = { span: TILT_SPAN, min: -1.5, max: 1.5, width: 2 };
    drawSeries(canvas, tilt.x, cssVar('--x'), opts);
    drawSeries(canvas, tilt.y, cssVar('--y'), { ...opts, overlay: true });
    drawSeries(canvas, tilt.z, cssVar('--z'), { ...opts, overlay: true });
    if (!tilt.x.length) return;
    const { ctx, w, h } = prepareCanvas(canvas); // 0 g line
    ctx.strokeStyle = cssVar('--grid');
    ctx.beginPath();
    ctx.moveTo(0, h / 2);
    ctx.lineTo(w, h / 2);
    ctx.stroke();
}

function onAccel({ x, y, z }) {
    lastData = Date.now();
    const g = { x, y, z };
    for (const axis of AXES) {
        showAxis(axis, g[axis]);
        driveCable(axis, g[axis]);
    }
    for (const axis of AXES) {
        tilt[axis].push(g[axis]);
        if (tilt[axis].length > TILT_SPAN) tilt[axis].shift();
    }
    drawTilt();
}

function onButton(pressed) {
    if (pressed) press(); else release();
    showTouch(!!pressed);
}

function setRingStatus(text, cls) {
    const el = $('ring-status');
    el.textContent = `Ring: ${text}`;
    el.className = `pill ${cls || ''}`;
}

function showDisconnected(text, cls) {
    connected = false;
    touchOff();
    showTouch(false);
    ring.setNtfHandler(() => {});
    ring.setBtnHandler(() => {});
    setRingStatus(text, cls);
    ringName = '';
    $('connect').textContent = 'Connect Ring';
    $('connect').className = 'primary';
}

ring.setDisconnectHandler(() => {
    showDisconnected('connection lost', 'off');
    message('The ring disconnected (out of range or battery?): click Connect Ring to reconnect.', true);
});

$('connect').addEventListener('click', async () => {
    synth.resume().catch(() => {}); // a click: audio can start too
    const btn = $('connect');
    if (connected) {
        await ring.disconnectFromBLE();
        showDisconnected('not connected');
        return;
    }
    btn.disabled = true;
    message('');
    try {
        const device = await ring.connectToBLE((status) => {
            btn.textContent = status;
            setRingStatus(status.toLowerCase(), 'busy');
        });
        connected = true;
        setRingStatus('connected', 'on');
        ringName = device.name || '';
        btn.textContent = 'Disconnect';
        btn.className = 'danger';
        ring.setNtfHandler(onAccel);
        ring.setBtnHandler(onButton);
        message('Touch the ring to play a note; tilt your hand to change the sound.');
    } catch (err) {
        const cancelled = err instanceof DOMException && err.name === 'NotFoundError'; // chooser closed
        showDisconnected(cancelled ? 'not connected' : 'failed', cancelled ? '' : 'off');
        if (!cancelled) message(err.message || String(err), true);
    } finally {
        btn.disabled = false;
    }
});
ring.autoConnect($('connect')); // the last ring, if the browser still allows it

let ringName = '';
setInterval(() => {
    $('led').classList.toggle('on', Date.now() - lastData < 600);
    // Polling (Chrome on Linux after a reconnection): the touch is read only every ~0.4 s
    const slow = connected && ring.isPolling();
    $('ring-name').textContent = ringName + (slow ? ' · slow mode: reload the page' : '');
    $('ring-name').title = slow ? 'No notifications after a reconnection (Chrome on Linux): the page reads the ring instead, and the touch lags. Reloading the page fixes it.' : '';
}, 200);

// ─── Audio, panic, pad ───────────────────────────────────────────────────────

function showAudio() {
    const running = synth.context.state === 'running';
    $('audio-status').textContent = running ? 'Audio: on' : 'Audio: click anywhere to start';
    $('audio-status').className = `pill ${running ? 'on' : 'busy'}`;
    $('audio').hidden = running;
    if (running && $('message').classList.contains('error') && /Audio is off/.test($('message').textContent)) message('');
}
synth.context.addEventListener('statechange', showAudio);
$('audio').addEventListener('click', () => synth.resume().catch((e) => message(e.message, true)));
// Any click or key starts the audio (browsers need a user gesture)
// Audio on by default: started at load when the browser allows it (Chrome: a site you often
// play sound on, or started with --autoplay-policy=no-user-gesture-required), else by the
// first click or key anywhere (the Connect button included). A ring touch can't start it.
for (const type of ['pointerdown', 'keydown']) document.addEventListener(type, () => synth.resume().catch(() => {}), { capture: true });
synth.resume().catch(() => {});

$('panic').addEventListener('click', () => {
    touchNote = null;
    looping = false;
    synth.panic();
    showTouch(false);
    message('Panic: stopped and muted until the next note.');
});

// Presets, export, import
$('preset').add(new Option('Imported patch', ''));
$('preset').options[0].disabled = true;
for (const [key, p] of Object.entries(PRESETS)) $('preset').add(new Option(p.label, key));
function loadSettings(s, done) {
    touchOff();
    try {
        applySettings(s);
    } catch (e) {
        message(`Not loaded: ${e.message}`, true);
        return;
    }
    stepIndex = 0;
    renderAll();
    showTouch(false);
    save();
    message(done);
}
// Choosing a preset loads it; Reset loads it again (undoes the changes)
function loadPreset() {
    const key = $('preset').value;
    if (!Object.hasOwn(PRESETS, key)) return message('Choose a preset to reset to.', true);
    loadSettings({ ...PRESETS[key], preset: key }, `${PRESETS[key].label} loaded.`);
}
$('preset').addEventListener('change', loadPreset);
$('load').addEventListener('click', loadPreset);
$('export').addEventListener('click', () => {
    const data = { format: FILE_FORMAT, version: 1, patch: synth.toJSON(), ...clone(state) };
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
    a.download = 'ring-synth-patch.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    message('Patch and ring cables exported (ring-synth-patch.json).');
});
$('import').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', async () => {
    const file = $('file').files[0];
    $('file').value = '';
    if (!file) return;
    if (file.size > 1e6) return message('Not loaded: file larger than 1 MB.', true);
    let data;
    try { data = JSON.parse(await file.text()); } catch (e) { return message('Not loaded: not a JSON file.', true); }
    // A bare Modular Synth JS patch (its demo's export) also works: default cables
    if (data && data.version === '1.0.0' && Array.isArray(data.modules)) data = { patch: data, cables: { x: { target: '' }, y: { target: '' }, z: { target: '' } } };
    loadSettings(data, `${file.name} loaded.`);
});

function padLabel() {
    pad.firstChild.textContent = state.touch.toggle ? 'Press to play / stop' : 'Hold to play';
}
const padDown = (e) => { e.preventDefault(); if (pad.classList.contains('down')) return; pad.classList.add('down'); press(); showTouch(true); };
const padUp = () => { if (!pad.classList.contains('down')) return; pad.classList.remove('down'); release(); showTouch(false); };
pad.addEventListener('pointerdown', (e) => { pad.setPointerCapture(e.pointerId); padDown(e); });
pad.addEventListener('pointerup', padUp);
pad.addEventListener('pointercancel', padUp);
const typing = () => ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName);
document.addEventListener('keydown', (e) => { if (e.code === 'Space' && !typing()) { e.preventDefault(); if (!e.repeat) padDown(e); } });
document.addEventListener('keyup', (e) => { if (e.code === 'Space' && !typing()) padUp(); });
window.addEventListener('blur', padUp);

// ─── Output scope ────────────────────────────────────────────────────────────

const wave = new Float32Array(synth.analyser.fftSize);
function drawOutput() {
    requestAnimationFrame(drawOutput);
    const canvas = $('out-scope');
    const { ctx, w, h } = prepareCanvas(canvas);
    synth.analyser.getFloatTimeDomainData(wave);
    let peak = 0;
    for (const v of wave) peak = Math.max(peak, Math.abs(v));
    let start = 0; // rising zero crossing: a steady trace
    for (let i = 1; i < wave.length / 2; i++) if (wave[i - 1] < 0 && wave[i] >= 0) { start = i; break; }
    const n = 1024;
    ctx.clearRect(0, 0, w, h);
    ctx.strokeStyle = cssVar('--grid');
    ctx.beginPath();
    ctx.moveTo(0, h / 2);
    ctx.lineTo(w, h / 2);
    ctx.stroke();
    ctx.strokeStyle = cssVar('--accent');
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    for (let i = 0; i < n; i++) {
        const x = (i / (n - 1)) * w, y = h / 2 - wave[start + i] * (h / 2) * 0.95;
        if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
    }
    ctx.stroke();
    const ac = synth.context, latency = (ac.baseLatency || 0) + (ac.outputLatency || 0);
    $('latency').textContent = ac.state === 'running' && latency ? `audio latency ${Math.round(latency * 1000)} ms · ` : '';
    $('peak').textContent = peak < 1e-4 ? 'silent' : peak > 0.97 ? 'high level' : `${(20 * Math.log10(peak)).toFixed(1)} dBFS`;
}

// ─── Start ───────────────────────────────────────────────────────────────────

function renderAll() {
    $('preset').value = state.preset;
    renderRack();
    renderCables();
    renderTouch();
    markCables();
}
renderAll();
showAudio();
drawTilt();
drawOutput();
if (!navigator.bluetooth) message('No Web Bluetooth here: you can still play with the pad or the space bar.');
