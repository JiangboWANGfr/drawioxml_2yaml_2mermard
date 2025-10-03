// parser_v3.js
// Node.js version of the provided Python script.

// --------------------------------------------------------------------------------------
// Imports
// --------------------------------------------------------------------------------------
const fs = require('fs');

let DOMParser;
try {
    // Prefer modern package name
    ({ DOMParser } = require('@xmldom/xmldom'));
} catch (e) {
    try {
        ({ DOMParser } = require('xmldom'));
    } catch (e2) {
        console.error('Please install @xmldom/xmldom: npm i @xmldom/xmldom');
        process.exit(1);
    }
}

// --------------------------------------------------------------------------------------
/* Utils */
// --------------------------------------------------------------------------------------
function decodeHtmlEntities(s) {
    if (!s) return '';
    // Numeric decimal entities
    s = s.replace(/&#(\d+);/g, (_, d) => String.fromCharCode(parseInt(d, 10)));
    // Numeric hex entities
    s = s.replace(/&#x([0-9A-Fa-f]+);/g, (_, h) => String.fromCharCode(parseInt(h, 16)));
    // Basic named entities
    const map = {
        '&amp;': '&',
        '&lt;': '<',
        '&gt;': '>',
        '&quot;': '"',
        '&apos;': "'",
        '&nbsp;': ' ',
    };
    return s.replace(/&(amp|lt|gt|quot|apos|nbsp);/g, m => map[m] || m);
}

function strip_html(s) {
    if (!s) return '';
    let txt = decodeHtmlEntities(s);

    // 1) block-like to newline
    txt = txt.replace(/<br\s*\/?>/gi, '\n');
    txt = txt.replace(/<hr[^>]*>/gi, '\n');
    txt = txt.replace(/<\/\s*(p|div|li|h[1-6]|table|tr|td|th)\s*>/gi, '\n');
    txt = txt.replace(/<\s*(p|div|li|h[1-6]|table|tr|td|th)[^>]*>/gi, '');

    // 2) inline tags drop
    txt = txt.replace(/<\/?\s*(span|b|u|i|strong|em|small|sup|sub|font)[^>]*>/gi, '');

    // 3) drop remaining tags
    txt = txt.replace(/<[^>]+>/g, '');

    // 4) whitespace normalize
    txt = txt.replace(/\u00A0/g, ' ').replace(/&nbsp;/g, ' ');
    txt = txt.replace(/\r\n|\r/g, '\n');
    txt = txt.replace(/\n{2,}/g, '\n');
    return txt.trim();
}

function to_int_if_possible(v) {
    const vv = String(v).trim();

    // width like "msb:lsb"
    let m = vv.match(/^(\d+)\s*:\s*(\d+)$/);
    if (m) {
        const msb = parseInt(m[1], 10);
        const lsb = parseInt(m[2], 10);
        return Math.abs(msb - lsb) + 1;
    }
    // plain int
    if (/^[+-]?\d+$/.test(vv)) {
        try {
            return parseInt(vv, 10);
        } catch (_) { }
    }
    return vv;
}

function _trim_unmatched_quotes(v) {
    v = String(v).trim();
    const first = v[0], last = v[v.length - 1];

    const countChar = (str, ch) => (str.match(new RegExp(`\\${ch}`, 'g')) || []).length;

    if (v.length >= 1 && (first === '"' || first === "'")) {
        const cnt = countChar(v, first);
        if (v.length === 1 || (cnt % 2 === 1)) v = v.slice(1);
    }
    if (v.length >= 1 && (last === '"' || last === "'")) {
        const cnt = countChar(v, last);
        if (v.length === 1 || (cnt % 2 === 1)) v = v.slice(0, -1);
    }
    return v.trim();
}

function _sanitize_value_quotes(v) {
    // 去外层成对引号，再清开/闭的孤儿引号；兼容弯引号。
    v = String(v).trim()
        .replace(/“/g, '"').replace(/”/g, '"')
        .replace(/‘/g, "'").replace(/’/g, "'");

    if (v.length >= 2 && (v[0] === '"' || v[0] === "'") && v[v.length - 1] === v[0]) {
        v = v.slice(1, -1).trim();
    }

    if ((v.startsWith('"') || v.startsWith("'"))) {
        const q = v[0];
        const cnt = (v.match(new RegExp(`\\${q}`, 'g')) || []).length;
        if (cnt % 2 === 1) v = v.slice(1).trim();
    }
    if ((v.endsWith('"') || v.endsWith("'"))) {
        const q = v[v.length - 1];
        const cnt = (v.match(new RegExp(`\\${q}`, 'g')) || []).length;
        if (cnt % 2 === 1) v = v.slice(0, -1).trim();
    }

    if (v === '"' || v === "'") v = '';
    return v;
}

function parse_kv_lines(lines) {
    const out = {};
    for (const raw of lines) {
        const line = String(raw || '').trim();
        if (!line) continue;
        const m = line.match(/^([A-Za-z0-9_]+)\s*(?:=|:)\s*(.*?)\s*$/);
        if (!m) continue;
        const k = m[1];
        let v = m[2];
        v = v.replace(/;\s*$/, '');      // 去尾分号
        v = _sanitize_value_quotes(v);   // 修复引号/HTML 残留造成的空值
        out[k] = to_int_if_possible(v);
    }
    return out;
}

function split_panel(text) {
    // Return (title, kv_lines). Title is the first non-empty line after stripping HTML.
    const t = strip_html(text || '');
    let parts = t.split('\n').map(ln => ln.trim()).filter(Boolean);
    if (!parts.length) return ['', []];
    return [parts[0], parts.slice(1)];
}

// --------------------------------------------------------------------------------------
// XML helpers
// --------------------------------------------------------------------------------------
function attrsToObj(node) {
    const o = {};
    if (!node || !node.attributes) return o;
    for (let i = 0; i < node.attributes.length; i++) {
        const a = node.attributes.item(i);
        o[a.nodeName] = a.nodeValue;
    }
    return o;
}

// --------------------------------------------------------------------------------------
// Graph build
// --------------------------------------------------------------------------------------
function parse_graph(xml_path) {
    const xml = fs.readFileSync(xml_path, 'utf8');
    const doc = new DOMParser().parseFromString(xml, 'text/xml');

    const objects_by_id = {};
    const cells_by_id = {};
    const children_by_parent = {}; // parentId -> [mxCell attribs]

    // collect <object>
    const objNodes = doc.getElementsByTagName('object');
    for (let i = 0; i < objNodes.length; i++) {
        const obj = objNodes.item(i);
        const at = attrsToObj(obj);
        if (at.id) objects_by_id[at.id] = at;
    }

    // collect <mxCell> & parent map
    const cellNodes = doc.getElementsByTagName('mxCell');
    for (let i = 0; i < cellNodes.length; i++) {
        const cell = cellNodes.item(i);
        const at = attrsToObj(cell);
        if (at.id) cells_by_id[at.id] = at;
        const par = at.parent;
        if (par) {
            if (!children_by_parent[par]) children_by_parent[par] = [];
            children_by_parent[par].push(at);
        }
    }

    // collect edges with edgeLabel text (child vertex=1)
    const edges = [];
    for (const cid of Object.keys(cells_by_id)) {
        const c = cells_by_id[cid];
        if (c.edge === '1') {
            let lbl = null;
            const childs = children_by_parent[cid] || [];
            for (const ch of childs) {
                if (ch.vertex === '1') {
                    const v = strip_html(ch.value);
                    if (v) {
                        lbl = v;
                        break;
                    }
                }
            }
            edges.push({
                id: cid,
                source: c.source || null,
                target: c.target || null,
                label: lbl,
            });
        }
    }

    function get_node_attr(node_id) {
        return objects_by_id[node_id] || cells_by_id[node_id] || {};
    }
    function get_type(node_id) {
        return (get_node_attr(node_id).type || '').trim();
    }
    function get_label(node_id) {
        const obj = objects_by_id[node_id];
        if (obj) return strip_html(obj.label);
        const cell = cells_by_id[node_id];
        if (cell) return strip_html(cell.value);
        return node_id;
    }
    function get_pretty_label(node_id) {
        // anchor under object
        const childs = children_by_parent[node_id] || [];
        for (const ch of childs) {
            const st = ch.style || '';
            if (st.includes('shape=mxgraph.er.anchor')) {
                const val = ch.value;
                if (val) {
                    const t = strip_html(val);
                    if (t) return t;
                }
            }
        }
        // any child short value not parameter panel
        for (const ch of childs) {
            const val = strip_html(ch.value);
            if (!val) continue;
            const lower = val.toLowerCase();
            if (['controller', 'connection', 'compactor', 'shiftpoweroptions', 'edt_channels_in', 'edt_channels_out', 'chaingroup']
                .some(prefix => lower.startsWith(prefix))) {
                continue;
            }
            if (val.length < 200) return val;
        }
        // fallback
        const v = get_label(node_id);
        return v || node_id;
    }

    // adjacency (undirected)
    const neigh = {};
    for (const e of edges) {
        const s = e.source, t = e.target;
        if (!s || !t) continue;
        if (!neigh[s]) neigh[s] = [];
        if (!neigh[t]) neigh[t] = [];
        neigh[s].push(t);
        neigh[t].push(s);
    }

    return {
        objects_by_id,
        cells_by_id,
        children_by_parent,
        edges,
        neigh,
        get_type,
        get_label,
        get_pretty_label,
        get_node_attr,
    };
}

// --------------------------------------------------------------------------------------
// TAP (kept from earlier version)
// --------------------------------------------------------------------------------------
const SIGS_PRIMARY = ['TDI', 'TMS', 'TCK', 'TRST', 'TDO'];
const SIGS_WITH_EN = [...SIGS_PRIMARY, 'TDO_EN'];

function parse_taps(ctx) {
    const { objects_by_id, cells_by_id, children_by_parent, edges, get_pretty_label } = ctx;

    function is_triangle(node_id) {
        const c = cells_by_id[node_id];
        if (c && (c.style || '').includes('triangle')) return true;
        const childs = children_by_parent[node_id] || [];
        for (const ch of childs) {
            if ((ch.style || '').includes('triangle')) return true;
        }
        return false;
    }

    function neighbor_edges(node_id) {
        return edges.filter(e => e.source === node_id || e.target === node_id);
    }

    // find TAP objects
    const taps = [];
    for (const [oid, at] of Object.entries(objects_by_id)) {
        if ((at.type || '').toUpperCase() === 'TAP') {
            taps.push({ id: oid, name: at.label || 'TAP1', polarity: at.tdo_en_polarity || 'active_high' });
        }
    }
    if (!taps.length) {
        for (const [oid, at] of Object.entries(objects_by_id)) {
            const lbl = (at.label || '').trim();
            if (lbl.toUpperCase().startsWith('TAP')) {
                taps.push({ id: oid, name: lbl, polarity: at.tdo_en_polarity || 'active_high' });
            }
        }
    }

    // pre-index signal source nodes by attribute value == SIG
    const signal_sources = {};
    for (const s of SIGS_PRIMARY) signal_sources[s] = [];
    for (const [oid, at] of Object.entries(objects_by_id)) {
        if (!at.label) continue;
        for (const [k, v] of Object.entries(at)) {
            if (SIGS_PRIMARY.includes(v)) {
                signal_sources[v].push(oid);
                break;
            }
        }
    }

    const out_per_tap = {};

    for (const tap of taps) {
        const tap_id = tap.id;
        const tap_name = tap.name || 'TAP';
        const polarity = tap.polarity || 'active_high';

        const iface_ids = {};
        const iface_names = {};
        for (const s of SIGS_WITH_EN) iface_ids[s] = null;

        // match by edge labels first
        for (const e of neighbor_edges(tap_id)) {
            const lbl = (e.label || '').trim();
            if (!lbl) continue;
            const key = lbl.toUpperCase();
            if (SIGS_WITH_EN.map(s => s.toUpperCase()).includes(key)) {
                const other = e.source === tap_id ? e.target : e.source;
                if (other) {
                    iface_ids[key] = other;
                    iface_names[key] = get_pretty_label(other);
                }
            }
        }

        // heuristic fill
        for (const sig of ['TCK', 'TMS', 'TDI', 'TRST', 'TDO', 'TDO_EN']) {
            if (!iface_ids[sig]) {
                for (const e of neighbor_edges(tap_id)) {
                    const other = e.source === tap_id ? e.target : e.source;
                    if (other && is_triangle(other)) {
                        const name = (get_pretty_label(other) || '').toLowerCase();
                        if ((sig === 'TDO_EN' && name.includes('tdo_en')) || (sig !== 'TDO_EN' && name.includes(sig.toLowerCase()))) {
                            iface_ids[sig] = other;
                            iface_names[sig] = get_pretty_label(other);
                            break;
                        }
                    }
                }
            }
        }

        // resolve TAP_PORTS
        const ports_names = {};
        for (const s of SIGS_PRIMARY) ports_names[s] = '';

        for (const sig of SIGS_PRIMARY) {
            const tri = iface_ids[sig];
            let chosen = null;
            if (tri) {
                for (const e of neighbor_edges(tri)) {
                    const other = e.source === tri ? e.target : e.source;
                    if (!other) continue;
                    const at = objects_by_id[other];
                    if (at) {
                        for (const [k, v] of Object.entries(at)) {
                            if (v === sig) {
                                chosen = other;
                                break;
                            }
                        }
                    }
                    if (chosen) break;
                }
            }
            if (!chosen && (signal_sources[sig] && signal_sources[sig].length)) {
                chosen = signal_sources[sig][0];
            }
            if (chosen) ports_names[sig] = get_pretty_label(chosen);
        }

        out_per_tap[tap_name] = {
            'TAP_PORTS_ATTRIBUTE': {
                'MBIST_CHIP_IJTAG_TDI': ports_names['TDI'],
                'MBIST_CHIP_IJTAG_TMS': ports_names['TMS'],
                'MBIST_CHIP_IJTAG_TCK': ports_names['TCK'],
                'MBIST_CHIP_IJTAG_TRST': ports_names['TRST'],
                'MBIST_CHIP_IJTAG_TDO': ports_names['TDO'],
            },
            'TAP_PORTS': {
                'MBIST_CHIP_IJTAG_TDI': ports_names['TDI'],
                'MBIST_CHIP_IJTAG_TMS': ports_names['TMS'],
                'MBIST_CHIP_IJTAG_TCK': ports_names['TCK'],
                'MBIST_CHIP_IJTAG_TRST': ports_names['TRST'],
                'MBIST_CHIP_IJTAG_TDO': ports_names['TDO'],
            },
            'TAP_INTERFACE': {
                'MBIST_CHIP_IJTAG_TCK': iface_names['TCK'] || '',
                'MBIST_CHIP_IJTAG_TMS': iface_names['TMS'] || '',
                'MBIST_CHIP_IJTAG_TDI': iface_names['TDI'] || '',
                'MBIST_CHIP_IJTAG_TRST': iface_names['TRST'] || '',
                'MBIST_CHIP_IJTAG_TDO': iface_names['TDO'] || '',
                'MBIST_CHIP_IJTAG_TDO_EN': iface_names['TDO_EN'] || '',
                'MBIST_CHIP_IJTAG_TDO_EN_POLARITY': polarity,
            }
        };
    }
    return out_per_tap;
}

// --------------------------------------------------------------------------------------
// EDT / ScanHost (INSTRUMENTS) — helpers for dynamic panels
// --------------------------------------------------------------------------------------
function _panel_title(cell_value) {
    const [title] = split_panel(cell_value || '');
    return title.trim();
}
function _panel_kv(cell_value) {
    const [, kv_lines] = split_panel(cell_value || '');
    return parse_kv_lines(kv_lines);
}

// 公共：收集一个父对象下的“面板”
function _collect_panels(children_by_parent, oid) {
    const panels = {};
    const id2title = {};
    const childs = children_by_parent[oid] || [];
    for (const ch of childs) {
        if (ch.vertex === '1' && 'value' in ch) {
            let [title, kv_lines] = split_panel(ch.value);
            title = (title || '').trim();
            if (!title) continue;
            const payload = parse_kv_lines(kv_lines);
            if (Object.keys(payload).length === 0) continue; // 当作锚点不纳入层级
            const pid = ch.id;
            if (pid) id2title[pid] = title;
            if (!panels[title]) panels[title] = {};
            for (const [k, v] of Object.entries(payload)) {
                if (!(k in panels[title])) panels[title][k] = v;
            }
        }
    }
    return [panels, id2title];
}

function _build_hierarchy_by_edges(panels, id2title, edges) {
    // 把同一对象内的面板按箭头做多级嵌套
    const title2payload = {};
    for (const t of Object.keys(panels)) title2payload[t] = { ...panels[t] };
    const local_ids = new Set(Object.keys(id2title));

    const parent2children_ids = {};
    const child_title_has_parent = {};

    for (const e of edges) {
        const s = e.source, t = e.target;
        if (!s || !t) continue;
        if (!local_ids.has(s) || !local_ids.has(t)) continue;
        const p_title = id2title[s];
        const c_title = id2title[t];
        if (child_title_has_parent[c_title]) continue;
        if (!parent2children_ids[p_title]) parent2children_ids[p_title] = [];
        parent2children_ids[p_title].push(c_title);
        child_title_has_parent[c_title] = p_title;
    }

    function build_node(title, seen) {
        if (seen.has(title)) return { ...(title2payload[title] || {}) };
        seen.add(title);
        const node = { ...(title2payload[title] || {}) };
        const kids = parent2children_ids[title] || [];
        for (const child_title of kids) {
            node[child_title] = build_node(child_title, seen);
        }
        return node;
    }

    const roots = Object.keys(title2payload).filter(t => !(t in child_title_has_parent));
    const nested = {};
    for (const r of roots) nested[r] = build_node(r, new Set());
    return nested;
}

// --------------------------------------------------------------------------------------
// BISR helpers
// --------------------------------------------------------------------------------------
function _norm_list_from_value(v) {
    const s = _sanitize_value_quotes(String(v));
    const parts = s.split(/[, \t\r\n]+/).map(p => p.trim()).filter(Boolean);
    return parts;
}

// --------------------------------------------------------------------------------------
// BISR main
// --------------------------------------------------------------------------------------
function parse_all_bisr(ctx) {
    const { objects_by_id, children_by_parent, edges, get_pretty_label } = ctx;

    function _find_signal(obj_id, token) {
        const tok = String(token || '').toLowerCase();
        for (const e of edges) {
            if (e.source === obj_id || e.target === obj_id) {
                const lbl = (e.label || '').trim();
                if (lbl && lbl.toLowerCase() === tok) {
                    const other = e.source === obj_id ? e.target : e.source;
                    if (other) return get_pretty_label(other);
                }
            }
        }
        return null;
    }

    const out = {};

    for (const [oid, at] of Object.entries(objects_by_id)) {
        if ((at.type || '').toUpperCase() !== 'BISR_CONTROLLER') continue;

        const name = get_pretty_label(oid) || (at.label || 'BISR_CONTROLLER').trim();

        // 1) 面板层级
        const [panels, id2title] = _collect_panels(children_by_parent, oid);
        const nested = _build_hierarchy_by_edges(panels, id2title, edges);

        // 2) 四个修复相关信号
        const bisr = {};
        const clk = _find_signal(oid, 'repair_clock');
        const trig = _find_signal(oid, 'repair_trigger');
        const done = _find_signal(oid, 'bisr_done');
        const go = _find_signal(oid, 'bisr_go');
        if (clk) bisr['MBIST_REPAIR_CLK'] = clk;
        if (trig) bisr['MBIST_REPAIR_TRIGER_SOURCE'] = trig;
        if (done) bisr['MBIST_REPAIR_BISR_DONE'] = done;
        if (go) bisr['MBIST_REPAIR_BISR_PASS'] = go;

        // 3) 并入层级面板
        for (const [k, v] of Object.entries(nested)) {
            bisr[k] = v;
        }

        // 4) 电源域选项
        let pdo_key = null;
        for (const t of Object.keys(bisr)) {
            if (t.trim().toUpperCase() === 'BISR_CONTROLLER_POWER_DOMAIN_OPTIONS') {
                pdo_key = t;
                break;
            }
        }
        if (pdo_key) {
            const pdo = bisr[pdo_key] || (bisr[pdo_key] = {});
            // a) priority order 规范化
            const raw = pdo['POWER_DOMAIN_PRIORITY_ORDER'];
            if (raw !== undefined) {
                let names = _norm_list_from_value(String(raw));
                names = names.map(n => (n.endsWith('_pdg_en') ? n : `${n}_pdg_en`));
                pdo['POWER_DOMAIN_PRIORITY_ORDER'] = names.join(', ');
            }

            // b) POWER_DOMAIN_LIST
            const pd_list = {};
            for (const e of edges) {
                if (e.target === oid || e.source === oid) {
                    const lbl = (e.label || '').trim();
                    if (!lbl) continue;
                    if (/_pdg_en$/i.test(lbl)) {
                        const other = e.source === oid ? e.target : e.source;
                        if (!other) continue;
                        const en_src = get_pretty_label(other);
                        const domain = lbl.endsWith('_pdg_en') ? lbl : `${lbl}_pdg_en`;
                        if (!pd_list[domain]) pd_list[domain] = {};
                        pd_list[domain]['enable_from_pmu_connection'] = en_src;
                    }
                }
            }
            if (Object.keys(pd_list).length) {
                pdo['POWER_DOMAIN_LIST'] = pd_list;
            }
        }

        out[name] = bisr;
    }

    return out;
}

function _postprocess_titles_chain_groups(node) {
    if (node === null || typeof node !== 'object' || Array.isArray(node)) return node;
    const out = {};
    for (const [k, vRaw] of Object.entries(node)) {
        const v = _postprocess_titles_chain_groups(vRaw); // 先递归
        const m = k.match(/^\s*chaingroup\s*\(([^)]*)\)\s*$/i);
        if (!m) {
            out[k] = v;
            continue;
        }
        // 解析组名
        const groups = m[1].split(',').map(x => x.trim()).filter(Boolean);
        if (v === null || typeof v !== 'object' || Array.isArray(v)) {
            out[`chain_groups(${groups.join(',')})`] = v;
            continue;
        }
        // 收集 instanceN
        const idx2inst = {};
        for (const [kk, vv] of Object.entries(v)) {
            const m2 = kk.match(/^instance(\d+)$/i);
            if (m2) idx2inst[parseInt(m2[1], 10)] = String(vv);
        }
        groups.forEach((g, idx0) => {
            const idx = idx0 + 1;
            const sub = {};
            for (const [kk, vv] of Object.entries(v)) {
                if (kk.toLowerCase() === 'instance') {
                    if (Object.keys(idx2inst).length) continue;
                    sub['instance'] = vv;
                } else if (/^instance\d+$/i.test(kk)) {
                    // skip
                } else {
                    sub[kk] = vv;
                }
            }
            if (idx in idx2inst) sub['instance'] = idx2inst[idx];
            out[`chain_groups(${g})`] = sub;
        });
    }
    return out;
}

function nest_panels_by_arrows(parent_oid, entry, panel_id2title, edges, only_when_src_title_starts = null) {
    const local_ids = new Set(Object.keys(panel_id2title));
    const nested_targets = new Set();

    for (const e of edges) {
        const s = e.source, t = e.target;
        if (!s || !t) continue;
        if (!local_ids.has(s) || !local_ids.has(t)) continue;
        const src_title = panel_id2title[s];
        const tgt_title = panel_id2title[t];
        if (only_when_src_title_starts && !src_title.toLowerCase().startsWith(only_when_src_title_starts)) continue;
        if (!(src_title in entry) || !(tgt_title in entry)) continue;
        const src_dict = (entry[src_title] = entry[src_title] || {});
        const tgt_payload = entry[tgt_title];
        const box = (src_dict[tgt_title] = src_dict[tgt_title] || {});
        if (typeof box === 'object' && typeof tgt_payload === 'object' && !Array.isArray(box) && !Array.isArray(tgt_payload)) {
            for (const [k, v] of Object.entries(tgt_payload)) {
                if (!(k in box)) box[k] = v;
            }
        }
        nested_targets.add(tgt_title);
    }

    for (const ttitle of nested_targets) {
        delete entry[ttitle];
    }
    return entry;
}

// --------------------------------------------------------------------------------------
// parse instruments
// --------------------------------------------------------------------------------------
function parse_instruments(ctx) {
    const { objects_by_id, children_by_parent, edges, get_pretty_label } = ctx;
    const buckets = {};

    function type_bucket_name(raw_type) {
        const t = (raw_type || '').toLowerCase();
        if (t === 'edt') return 'EDT';
        if (t === 'sh' || t === 'scanhost') return 'SCAN_HOST';
        return (raw_type || 'MISC').toUpperCase();
    }

    for (const [oid, at] of Object.entries(objects_by_id)) {
        const t = at.type || '';
        const name = get_pretty_label(oid) || at.label || oid;

        const [panels, id2title] = _collect_panels(children_by_parent, oid);
        if (!Object.keys(panels).length) continue;

        let nested = _build_hierarchy_by_edges(panels, id2title, edges);
        nested = _postprocess_titles_chain_groups(nested);
        const bucket = type_bucket_name(t);
        if (!buckets[bucket]) buckets[bucket] = {};
        buckets[bucket][name] = nested;
    }

    return buckets;
}

// --------------------------------------------------------------------------------------
// SSN stream datapath — variant 1 (kept for parity)
// --------------------------------------------------------------------------------------
function parse_datapath1(ctx, { cfg = {} } = {}) {
    // Port of Python version; console.error for debug prints.
    const DEBUG = !!(cfg.debug ?? true);
    const MAX_BACK = parseInt(cfg.loop_max_back_hops ?? 32, 10);

    const LOOP_TYPES = new Set(cfg.loop_types ?? ['core', 'sub_core', 'pp', 'ext_core']);
    const LOOP_STOPS = new Set(cfg.loop_stop_types ?? ['smux', 'rppl', 'ssn_bus_data_in', 'op', 'sh', 'scanhost', 'ssn_bus_data_out']);
    const STOP_NEST_TYPES = new Set(cfg.stop_nest_types ?? ['sh', 'scanhost', 'op', 'ssn_bus_data_out']);
    const SIBLING_SMUX = !!(cfg.sibling_smux_when_cascaded ?? false);

    const { objects_by_id, edges, get_type, get_label, get_pretty_label, get_node_attr } = ctx;

    // adjacency
    const out_next = {};
    const in_prev = {}; // target -> [ [source, edge_label] ]

    for (const e of edges) {
        const s = e.source, t = e.target;
        if (s && t) {
            if (!out_next[s]) out_next[s] = [];
            out_next[s].push(t);
            if (!in_prev[t]) in_prev[t] = [];
            in_prev[t].push([s, (e.label || '').trim()]);
        }
    }

    const ntype = nid => (get_type(nid) || '').toLowerCase() || 'node';
    const nname = nid => get_pretty_label(nid) || get_label(nid) || nid;
    const dprint = (...args) => { if (DEBUG) console.error('[DP]', ...args); };

    const ordered_successors = nid => [...(out_next[nid] || [])];

    function smux_inputs(smux_id) {
        const secondary = [], master = [], others = [];
        if (DEBUG) {
            dprint(`  smux_inputs(${smux_id} [${nname(smux_id)}]) in_prev edges:`);
            for (const [s, lbl] of (in_prev[smux_id] || [])) {
                dprint(`    ${s} [${ntype(s)} ${nname(s)}] --${lbl}--> ${smux_id}`);
            }
        }
        for (const [s, lbl] of (in_prev[smux_id] || [])) {
            const ll = (lbl || '').toLowerCase();
            if (ll.includes('secondary_bus_data_in')) secondary.push(s);
            else if (ll.includes('master_bus_data_in')) master.push(s);
            else others.push(s);
        }
        const starts = [];
        if (secondary.length) starts.push(secondary[0]);
        else if (others.length) starts.push(others[0]);
        if (master.length) starts.push(master[0]);
        else if (others.length > (secondary.length ? 1 : 0)) {
            const idx = secondary.length ? 1 : 0;
            starts.push(others[idx]);
        }
        const uniq = [];
        const seen = new Set();
        for (const x of starts) {
            if (x && !seen.has(x)) { uniq.push(x); seen.add(x); }
        }
        if (DEBUG) dprint(`    -> chosen starts (max 2): ${uniq.slice(0, 2).map(nname)}`);
        return uniq.slice(0, 2);
    }

    function follow_upstream_line(start_id, barrier) {
        const out = [];
        let cur = start_id, steps = 0;
        const seen_local = new Set();
        while (cur && !barrier.has(cur) && steps < MAX_BACK) {
            const t = ntype(cur);
            if (LOOP_STOPS.has(t)) {
                dprint(`    stop follow at ${cur} [${t} ${nname(cur)}] (LOOP_STOP)`);
                break;
            }
            if (seen_local.has(cur)) {
                dprint(`    stop follow at ${cur} (local cycle)`);
                break;
            }
            out.push(cur);
            seen_local.add(cur);
            steps++;
            const preds = (in_prev[cur] || []).map(([p]) => p).filter(p => !barrier.has(p));
            if (!preds.length) break;
            if (preds.length > 1) {
                dprint(`    multiple predecessors for ${cur} -> ${preds.map(nname)}, stop here`);
                break;
            }
            cur = preds[0];
        }
        return out; // near -> far
    }

    function interleave_in_pairs(sec_seq, mst_seq) {
        const out = []; let i = 0, j = 0;
        while (i < sec_seq.length || j < mst_seq.length) {
            if (i < sec_seq.length) out.push(sec_seq[i++]);
            if (i < sec_seq.length) out.push(sec_seq[i++]);
            if (j < mst_seq.length) out.push(mst_seq[j++]);
            if (j < mst_seq.length) out.push(mst_seq[j++]);
        }
        return out;
    }

    const is_smux = nid => ntype(nid) === 'smux';

    function find_nearest_upstream_smux(start_ids, barrier, avoid_smux, max_back = 16) {
        const dq = [];
        const seen = new Set([...barrier]);
        for (const s of start_ids) {
            if (!seen.has(s)) { dq.push([s, 0]); seen.add(s); }
        }
        while (dq.length) {
            const [nid, d] = dq.shift();
            if (d > max_back) continue;
            if (is_smux(nid)) {
                if (avoid_smux.has(nid)) continue;
                return nid;
            }
            const t = ntype(nid);
            if (LOOP_TYPES.has(t)) {
                for (const [p] of (in_prev[nid] || [])) {
                    if (!seen.has(p)) { seen.add(p); dq.push([p, d + 1]); }
                }
            }
        }
        return null;
    }

    function build_single_smux_block(smux_id, barrier) {
        const blk = { name: nname(smux_id) };
        const starts = smux_inputs(smux_id);
        const sec_seq = (starts[0]) ? follow_upstream_line(starts[0], new Set([...barrier, smux_id])) : [];
        const mst_seq = (starts[1]) ? follow_upstream_line(starts[1], new Set([...barrier, smux_id])) : [];
        dprint(`    seq.secondary (near->far): ${sec_seq.map(nname)}`);
        dprint(`    seq.master    (near->far): ${mst_seq.map(nname)}`);
        const merged = interleave_in_pairs(sec_seq, mst_seq);
        dprint(`    merged pairwise: ${merged.map(nname)}`);
        let inner_lvl = 1;
        for (const uid of merged) {
            blk[`${ntype(uid)}_lvl${inner_lvl}`] = nname(uid);
            inner_lvl += 1;
        }
        return blk;
    }

    function next_smux_index(path, start_idx) {
        let j = start_idx + 1;
        dprint(`  scan next sMux from path[${start_idx + 1}..${path.length - 2}] (stop on ${[...STOP_NEST_TYPES]})`);
        while (j < path.length - 1) {
            const tj = ntype(path[j]);
            if (STOP_NEST_TYPES.has(tj)) {
                dprint(`    stop_nest at path[${j}] = ${path[j]} [${tj} ${nname(path[j])}]`);
                return null;
            }
            if (tj === 'smux') {
                dprint(`    found next sMux at path[${j}] = ${path[j]} [${nname(path[j])}]`);
                return j;
            }
            j++;
        }
        dprint('    no further sMux found before tail');
        return null;
    }

    function parent_smux_chain(smux_id, barrier) {
        const chain = [];
        const seen = new Set([smux_id]);
        let cur = smux_id;
        while (true) {
            const starts = smux_inputs(cur);
            const parent = find_nearest_upstream_smux(starts, new Set([...barrier, ...seen]), seen);
            if (parent && !seen.has(parent)) {
                chain.push(parent);
                seen.add(parent);
                cur = parent;
            } else break;
        }
        const res = chain.filter(p => p !== smux_id).reverse();
        if (res.length) dprint(`  parents for smux ${smux_id} [${nname(smux_id)}]: ${res.map(nname)}`);
        return res;
    }

    function build_smux_chain(path, i, barrier) {
        const cur_smux = path[i];
        dprint(`build_smux_chain: i=${i}, smux=${cur_smux} [${nname(cur_smux)}], barrier size=${barrier.size}`);
        let cur_block = build_single_smux_block(cur_smux, barrier);

        let j = next_smux_index(path, i);
        if (j !== null && !SIBLING_SMUX) {
            const between = new Set(path.slice(i + 1, j + 1));
            const [child_block, j2] = build_smux_chain(path, j, new Set([...barrier, ...between]));
            cur_block['smux_lvl2'] = child_block;
            j = j2;
        } else {
            j = i;
        }

        const parents = parent_smux_chain(cur_smux, barrier);
        let wrapped = cur_block;
        for (let pIndex = parents.length - 1; pIndex >= 0; pIndex--) {
            const p = parents[pIndex];
            if (nname(p) === wrapped.name) continue;
            const p_block = build_single_smux_block(p, new Set([...barrier, cur_smux]));
            p_block['smux_lvl2'] = wrapped;
            wrapped = p_block;
        }

        return [wrapped, j];
    }

    // entries: ssn_bus_data_in
    const entries = Object.keys(objects_by_id).filter(oid => ntype(oid) === 'ssn_bus_data_in');
    dprint(`FOUND ${entries.length} ssn_bus_data_in entries: ${entries.map(nname)}`);
    const datapaths = {};
    let dp_idx = 0;

    for (let ei = 0; ei < entries.length; ei++) {
        const bus_in_id = entries[ei];
        dprint('======================================================================');
        dprint(`[ENTRY ${ei}] start from ${bus_in_id} [${nname(bus_in_id)}]`);

        const seen = new Set([bus_in_id]);
        const prev = {};
        const q = [bus_in_id];
        let out_id = null;
        while (q.length) {
            const u = q.shift();
            if (ntype(u) === 'ssn_bus_data_out') {
                out_id = u;
                dprint(`  reached OUT at ${u} [${nname(u)}]`);
                break;
            }
            for (const v of ordered_successors(u)) {
                if (!seen.has(v)) {
                    seen.add(v);
                    prev[v] = u;
                    q.push(v);
                    dprint(`    enqueue ${v} [${ntype(v)} ${nname(v)}], prev[${v}]=${u}`);
                }
            }
        }
        if (!out_id) {
            dprint('  !!! no ssn_bus_data_out reachable, skip this entry');
            continue;
        }

        const path = [];
        let cur = out_id;
        while (true) {
            path.push(cur);
            if (cur === bus_in_id) break;
            cur = prev[cur];
        }
        path.reverse();
        dprint('MAIN PATH:', path.map(n => `[${ntype(n)} ${nname(n)}]`).join(' -> '));

        const bin_lbl = nname(bus_in_id);
        const bout_lbl = nname(out_id);
        const m = (bin_lbl || '').match(/\[(\d+)\s*:\s*(\d+)\]/);
        const width = m ? (Math.abs(parseInt(m[1], 10) - parseInt(m[2], 10)) + 1) : 0;
        const clk = ctx.get_node_attr(out_id).clock || '';

        const order = {};
        let lvl = 0;
        const barrier_seen = new Set([bus_in_id]);
        let i = 1;
        while (i < path.length - 1) {
            const nid = path[i];
            const t = ntype(nid);
            dprint(`ORDER STEP: path[${i}] = ${nid} [${t} ${nname(nid)}], lvl=${lvl}`);
            if (t === 'smux') {
                const [block, j] = build_smux_chain(path, i, new Set(barrier_seen));
                order[`sMux_lvl${lvl}`] = block;
                dprint(`  write order key sMux_lvl${lvl}, jump i ${i} -> ${j + 1}`);
                lvl += 1;
                i = j + 1;
                for (const n of path.slice(1, i)) barrier_seen.add(n);
                continue;
            }
            order[`${t}_lvl${lvl}`] = nname(nid);
            dprint(`  write order key ${t}_lvl${lvl} = ${nname(nid)}`);
            lvl += 1;
            barrier_seen.add(nid);
            i += 1;
        }

        datapaths[`DATAPATH_${dp_idx}`] = {
            output_bus_width: width,
            connections: {
                bus_clock_in: clk,
                bus_data_in: bin_lbl,
                bus_data_out: bout_lbl,
            },
            order,
        };
        dprint(`[ENTRY ${ei}] DONE -> DATAPATH_${dp_idx}`);
        dp_idx += 1;
    }

    return datapaths;
}

// --------------------------------------------------------------------------------------
// SSN stream datapath — main variant (OUT -> IN, with nested sMux rules)
// --------------------------------------------------------------------------------------
function parse_datapath(ctx, { cfg = {} } = {}) {
    const DEBUG = !!(cfg.debug ?? true);
    const MAX_BACK = parseInt(cfg.loop_max_back_hops ?? 64, 10);

    const BRANCH_TYPES = new Set(cfg.branch_types ?? ['pp', 'core', 'sub_core', 'ext_core', 'fifo', 'bfd', 'bfm']);
    const BRANCH_STOPS = new Set(cfg.branch_stop_types ?? ['op', 'sh', 'scanhost', 'rppl', 'ssn_bus_data_in', 'ssn_bus_data_out']);
    const STOP_NEST_TYPES = new Set(cfg.stop_nest_types ?? ['op', 'sh', 'scanhost', 'ssn_bus_data_out']);

    const { objects_by_id, edges, get_type, get_label, get_pretty_label, get_node_attr } = ctx;

    const dprint = (...a) => { if (DEBUG) console.error('[DP]', ...a); };
    const ntype = nid => (get_type(nid) || '').toLowerCase() || 'node';
    const nname = nid => get_pretty_label(nid) || get_label(nid) || nid;

    const pref = t => {
        t = (t || '').toLowerCase();
        return ({
            scanhost: 'sh', sh: 'sh',
            op: 'op',
            rppl: 'rppl',
            smux: 'sMux',
            pp: 'pp',
            core: 'core',
            sub_core: 'sub_core',
            ext_core: 'ext_core',
            fifo: 'fifo',
            bfd: 'bfd',
            bfm: 'bfm',
        })[t] || (t || 'node');
    };

    function width_from(lbl) {
        const m = (lbl || '').match(/\[(\d+)\s*:\s*(\d+)\]/);
        if (!m) return null;
        const msb = parseInt(m[1], 10), lsb = parseInt(m[2], 10);
        return Math.abs(msb - lsb) + 1;
    }
    const is_smux = nid => ntype(nid) === 'smux';

    // adjacency
    const out_next = {};
    const in_prev = {};

    for (const e of edges) {
        const s = e.source, t = e.target;
        if (s && t) {
            if (!out_next[s]) out_next[s] = [];
            out_next[s].push(t);
            if (!in_prev[t]) in_prev[t] = [];
            in_prev[t].push([s, (e.label || '').trim()]);
        }
    }

    const ordered_predecessors = nid => (in_prev[nid] || []).map(([s]) => s);

    function smux_inputs_master_first(smux_id) {
        const master = [], secondary = [], others = [];
        dprint(`  smux_inputs(${smux_id} [${nname(smux_id)}]) in_prev edges:`);
        for (const [s, lbl] of (in_prev[smux_id] || [])) {
            dprint(`    ${s} [${ntype(s)} ${nname(s)}]  --${lbl}--> ${smux_id}`);
            const ll = (lbl || '').toLowerCase();
            if (ll.includes('master_bus_data_in')) master.push(s);
            else if (ll.includes('secondary_bus_data_in')) secondary.push(s);
            else others.push(s);
        }
        const starts = [];
        starts.push(master[0] || others[0] || null);
        if (secondary.length) starts.push(secondary[0]);
        else if (others.length > 1) starts.push(others[1]);

        const uniq = [];
        const seen = new Set();
        for (const x of starts) {
            if (x && !seen.has(x)) { uniq.push(x); seen.add(x); }
        }
        dprint(`    -> chosen starts (max 2): ${uniq.slice(0, 2).map(nname)}`);
        return uniq.slice(0, 2);
    }

    function choose_pred(preds) {
        if (!preds || !preds.length) return null;
        if (preds.length === 1) return preds[0];
        const prio = { smux: 0, pp: 1, ext_core: 2, core: 3, sub_core: 4 };
        const sorted = [...preds].sort((a, b) => (prio[ntype(a)] ?? 9) - (prio[ntype(b)] ?? 9));
        dprint(`    multiple predecessors -> choose ${nname(sorted[0])}`);
        return sorted[0];
    }

    function collect_up_line_nodes(start_id, barrier) {
        const seq = [];
        let cur = start_id, steps = 0;
        const seen_local = new Set();
        while (cur && !barrier.has(cur) && steps < MAX_BACK) {
            if (BRANCH_STOPS.has(ntype(cur)) || seen_local.has(cur)) break;
            seq.push(cur);
            seen_local.add(cur);
            steps++;
            const preds = (in_prev[cur] || []).map(([p]) => p).filter(p => !barrier.has(p));
            if (!preds.length) break;
            const nxt = choose_pred(preds);
            if (!nxt) break;
            cur = nxt;
        }
        return seq; // near -> far
    }

    function walk_branch_with_nested_smux(start_id, barrier, extra_stop) {
        const res = [];
        let cur = start_id, steps = 0;
        const local_seen = new Set();

        while (cur && !barrier.has(cur) && steps < MAX_BACK) {
            if (extra_stop.has(cur)) {
                dprint(`    stop branch at ${nname(cur)} (hit LCA/trunk)`);
                break;
            }
            const t = ntype(cur);
            if (BRANCH_STOPS.has(t)) {
                dprint(`    stop branch at ${cur} [${t} ${nname(cur)}] (BRANCH_STOP)`);
                break;
            }
            if (local_seen.has(cur)) {
                dprint(`    stop branch at ${cur} (local cycle)`);
                break;
            }
            if (is_smux(cur)) {
                dprint(`    hit nested sMux at ${cur} [${nname(cur)}], recurse`);
                const nested = build_smux_block_recursive(cur, new Set([...barrier, ...local_seen, cur]));
                res.push(['smux', nested]);
                break;
            } else {
                res.push(['node', cur]);
            }
            local_seen.add(cur);
            steps++;

            const preds = (in_prev[cur] || []).map(([p]) => p).filter(p => !barrier.has(p));
            if (!preds.length) break;
            const nxt = choose_pred(preds);
            if (!nxt) break;
            cur = nxt;
        }

        return res; // entries of ['node', id] or ['smux', block]
    }

    function build_smux_block_recursive(smux_id, barrier) {
        const blk = { name: nname(smux_id) };
        const starts = smux_inputs_master_first(smux_id);

        // LCA detection
        let lca = null;
        if (starts.length === 2 && starts[0] && starts[1]) {
            const master_chain = collect_up_line_nodes(starts[0], new Set([...barrier, smux_id]));
            const master_set = new Set(master_chain);
            let sec_cur = starts[1], steps = 0;
            while (sec_cur && !barrier.has(sec_cur) && steps < MAX_BACK) {
                if (master_set.has(sec_cur)) { lca = sec_cur; break; }
                if (BRANCH_STOPS.has(ntype(sec_cur))) break;
                const preds = (in_prev[sec_cur] || []).map(([p]) => p).filter(p => !barrier.has(p));
                if (!preds.length) break;
                sec_cur = choose_pred(preds);
                steps++;
            }
        }
        if (lca) dprint(`    LCA(trunk) detected for ${nname(smux_id)}: ${nname(lca)}`);

        // master branch (stop at LCA, exclude LCA)
        let inner_lvl = 1;
        if (starts[0]) {
            const stop_set = lca ? new Set([lca]) : new Set();
            const seq = walk_branch_with_nested_smux(starts[0], new Set([...barrier, smux_id]), stop_set);
            dprint(`    master branch entries: ${seq.map(([k, v]) => (k === 'smux' ? 'smux' : nname(v)))}`);
            for (const [kind, payload] of seq) {
                if (kind === 'node') {
                    const uid = payload;
                    blk[`${pref(ntype(uid))}_lvl${inner_lvl}`] = nname(uid);
                    inner_lvl++;
                } else {
                    blk[`smux_lvl${inner_lvl}`] = payload;
                    inner_lvl++;
                }
            }
        }

        // secondary branch
        if (starts[1]) {
            const stop_set = lca ? new Set([lca]) : new Set();
            const seq = walk_branch_with_nested_smux(starts[1], new Set([...barrier, smux_id]), stop_set);
            dprint(`    secondary branch entries: ${seq.map(([k, v]) => (k === 'smux' ? 'smux' : nname(v)))}`);
            for (const [kind, payload] of seq) {
                if (kind === 'node') {
                    const uid = payload;
                    blk[`${pref(ntype(uid))}_lvl${inner_lvl}`] = nname(uid);
                    inner_lvl++;
                } else {
                    blk[`smux_lvl${inner_lvl}`] = payload;
                    inner_lvl++;
                }
            }
        }

        return blk;
    }

    function next_adjacent_smux_index(path, i) {
        const j = i + 1;
        if (j < path.length - 1 && ntype(path[j]) === 'smux') {
            dprint(`    found adjacent sMux at path[${j}] = ${path[j]} [${nname(path[j])}]`);
            return j;
        }
        return null;
    }

    function build_smux_chain_on_main(path, i, barrier) {
        const cur_smux = path[i];
        dprint(`build_smux_chain: i=${i}, smux=${cur_smux} [${nname(cur_smux)}], barrier size=${barrier.size}`);
        let cur_block = build_smux_block_recursive(cur_smux, barrier);
        let j = next_adjacent_smux_index(path, i);
        if (j !== null) {
            const between = new Set(path.slice(i + 1, j + 1));
            const [child_block, j2] = build_smux_chain_on_main(path, j, new Set([...barrier, ...between]));
            cur_block['smux_lvl2'] = child_block;
            j = j2;
        } else {
            j = i;
        }
        return [cur_block, j];
    }

    // entries: ssn_bus_data_out
    const entries = Object.keys(objects_by_id).filter(oid => ntype(oid) === 'ssn_bus_data_out');
    dprint(`FOUND ${entries.length} ssn_bus_data_out entries: ${entries.map(nname)}`);
    const datapaths = {};
    let dp_idx = 0;

    for (let ei = 0; ei < entries.length; ei++) {
        const bus_out_id = entries[ei];
        dprint('======================================================================');
        dprint(`[ENTRY ${ei}] start from OUT ${bus_out_id} [${nname(bus_out_id)}]`);

        const seen = new Set([bus_out_id]);
        const prev = {};
        const q = [bus_out_id];
        let in_id = null;

        while (q.length) {
            const u = q.shift();
            if (ntype(u) === 'ssn_bus_data_in') {
                in_id = u;
                dprint(`  reached IN at ${u} [${nname(u)}]`);
                break;
            }
            for (const p of ordered_predecessors(u)) {
                if (!seen.has(p)) {
                    seen.add(p);
                    prev[p] = u;
                    q.push(p);
                    dprint(`    enqueue ${p} [${ntype(p)} ${nname(p)}], prev[${p}]=${u}`);
                }
            }
        }
        if (!in_id) {
            dprint('  !!! no ssn_bus_data_in reachable, skip this OUT');
            continue;
        }

        // path in->out then reverse to OUT->IN
        const path_in_to_out = [];
        let cur = in_id;
        while (true) {
            path_in_to_out.push(cur);
            if (cur === bus_out_id) break;
            cur = prev[cur];
        }
        const path = [...path_in_to_out].reverse();
        dprint('MAIN PATH (OUT->IN):', path.map(n => `[${ntype(n)} ${nname(n)}]`).join(' -> '));

        const bin_lbl = nname(in_id);
        const bout_lbl = nname(bus_out_id);
        const width = width_from(bin_lbl) || 0;
        const clk = get_node_attr(bus_out_id).clock || '';

        const order = {};
        let lvl = 0;
        const barrier_seen = new Set([bus_out_id]);
        let i = 1;
        while (i < path.length - 1) {
            const nid = path[i];
            const t = ntype(nid);
            dprint(`ORDER STEP: path[${i}] = ${nid} [${t} ${nname(nid)}], lvl=${lvl}`);

            if (t === 'smux') {
                const [block, j] = build_smux_chain_on_main(path, i, new Set(barrier_seen));
                order[`sMux_lvl${lvl}`] = block;
                dprint(`  write order key sMux_lvl${lvl}, jump i ${i} -> ${j + 1}`);
                lvl += 1;
                i = j + 1;
                for (const n of path.slice(0, i)) barrier_seen.add(n);
                continue;
            }

            const key = `${pref(t)}_lvl${lvl}`;
            order[key] = nname(nid);
            dprint(`  write order key ${key} = ${nname(nid)}`);
            lvl += 1;
            barrier_seen.add(nid);
            i += 1;
        }

        datapaths[`DATAPATH_${dp_idx}`] = {
            output_bus_width: width,
            connections: {
                bus_clock_in: clk,
                bus_data_in: bin_lbl,
                bus_data_out: bout_lbl,
            },
            order,
        };
        dprint(`[ENTRY ${ei}] DONE -> DATAPATH_${dp_idx}`);
        dp_idx += 1;
    }

    return datapaths;
}

// --------------------------------------------------------------------------------------
// YAML printer
// --------------------------------------------------------------------------------------
function to_yaml(data) {
    function emit(obj, indent = 0) {
        const sp = ' '.repeat(indent);
        const lines = [];
        if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
            for (const [k, v] of Object.entries(obj)) {
                if (v && typeof v === 'object' && !Array.isArray(v)) {
                    lines.push(`${sp}${k}:`);
                    lines.push(...emit(v, indent + 2));
                } else {
                    if (typeof v === 'string') {
                        lines.push(`${sp}${k}:  ${v}`);
                    } else {
                        lines.push(`${sp}${k}:  ${v}`);
                    }
                }
            }
        } else if (Array.isArray(obj)) {
            for (const it of obj) {
                if (it && typeof it === 'object') {
                    lines.push(`${sp}-`);
                    lines.push(...emit(it, indent + 2));
                } else {
                    lines.push(`${sp}- ${it}`);
                }
            }
        } else {
            lines.push(`${sp}${obj}`);
        }
        return lines;
    }
    return emit(data).join('\n') + '\n';
}

// --------------------------------------------------------------------------------------
// Main entry
// --------------------------------------------------------------------------------------
function parse_drawio(xml_path) {
    const ctx = parse_graph(xml_path);

    const out = {};
    out['#yaml'] = 'DFT_SPEC';

    const taps = parse_taps(ctx);
    if (taps && Object.keys(taps).length) {
        out['MGC_IJTAG_INS_SPEC'] = taps;
    }

    const bisr = parse_all_bisr(ctx);
    if (bisr && Object.keys(bisr).length) {
        out['MGC_REPAIR_INS_SPEC'] = bisr;
    }

    const ssn_stream = {};

    const dp = parse_datapath(ctx, { cfg: { debug: true, sibling_smux_when_cascaded: true } });
    if (dp && Object.keys(dp).length) {
        ssn_stream['DATAPATH'] = dp;
    }

    const instruments = parse_instruments(ctx);
    if (instruments && Object.keys(instruments).length) {
        ssn_stream['INSTRUMENTS'] = instruments;
    }

    if (Object.keys(ssn_stream).length) {
        out['ssn_stream'] = ssn_stream;
    }

    return out;
}

// CLI
if (require.main === module) {
    if (process.argv.length < 3) {
        console.log('Usage: node parser_v3.js <drawio.xml> [--json]');
        process.exit(1);
    }
    const res = parse_drawio(process.argv[2]);
    if (process.argv[3] === '--json') {
        console.log(JSON.stringify(res, null, 2));
    } else {
        process.stdout.write(to_yaml(res));
    }
}

module.exports = {
    parse_drawio,
    parse_graph,
    parse_taps,
    parse_all_bisr,
    parse_instruments,
    parse_datapath,
    parse_datapath1,
    to_yaml,
};