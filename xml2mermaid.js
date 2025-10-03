// convertXmlToMermaid.js — Draw.io plugin-side converter
// Usage inside an action:
//   const xml = c.getFileData(true);
//   const mermaid = convertXmlToMermaid(xml, "LR");
// Save (optionally base64-encode first if your saveData path expects it)
//   c.saveData("diagram.mmd", "mmd", mermaid, "text/plain", false);

function convertXmlToMermaid(xmlString, direction) {
    direction = direction || "LR"; // LR/TB/RL/BT
    try {
        const doc = mxUtils.parseXml(xmlString);
        const root = doc.documentElement;

        // -----------------------------
        // Helpers: text cleaning / escaping
        // -----------------------------
        function escapeMermaidLabel(s) {
            if (s == null) return "";
            let out = String(s);
            out = out.replace(/&/g, "&amp;"); // must be first
            out = out.replace(/\"/g, "&quot;");
            out = out.replace(/\"/g, "&quot;");
            out = out.replace(/\|/g, "&#124;");
            out = out.replace(/\n/g, "<br/>");
            return out;
        }

        function stripHtml(s) {
            if (!s) return "";
            // Decode HTML entities (handles double-encoded like &amp;lt;)
            function decodeOnce(str) {
                const ta = document.createElement("textarea");
                ta.innerHTML = str;
                return ta.value;
            }
            let txt = String(s);
            for (let i = 0; i < 2; i++) {
                const dec = decodeOnce(txt);
                if (dec === txt) break;
                txt = dec;
            }
            // Tag processing (no (?i) in JS; use /i instead)
            txt = txt
                .replace(/<br\s*\/?>/gi, "\n")
                .replace(/<hr[^>]*>/gi, "\n")
                .replace(/<\/\s*(p|div|li|h[1-6]|table|tr|td|th)\s*>/gi, "\n")
                .replace(/<\s*(p|div|li|h[1-6]|table|tr|td|th)[^>]*>/gi, "")
                .replace(/<\/?\s*(span|b|u|i|strong|em|small|sup|sub|font)[^>]*>/gi, "")
                .replace(/<[^>]+>/g, "")
                .replace(/\u00a0|&nbsp;/gi, " ")
                .replace(/\r\n|\r/g, "\n")
                .replace(/\n{2,}/g, "\n")
                .trim();
            return txt;
        }

        function splitTitleBody(value) {
            const txt = stripHtml(value);
            if (!txt) return { title: "", body: [] };
            const lines = txt.split(/\n/).map((ln) => ln.trim()).filter(Boolean);
            if (!lines.length) return { title: "", body: [] };
            return { title: lines[0], body: lines.slice(1) };
        }

        function sanitizeId(raw) {
            let sid = String(raw || "").replace(/[^a-zA-Z0-9_]/g, "_");
            if (!/^[A-Za-z_]/.test(sid)) sid = "N_" + sid;
            return sid;
        }

        // -----------------------------
        // Parse draw.io DOM to structures
        // -----------------------------
        function parseGraph(rootEl) {
            const objectsById = {};
            const cellsById = {};
            const childrenByParent = {};

            function push(map, key, val) {
                (map[key] || (map[key] = [])).push(val);
            }

            // <object>
            const objList = rootEl.getElementsByTagName("object");
            for (let i = 0; i < objList.length; i++) {
                const obj = objList[i];
                const at = {};
                for (let j = 0; j < obj.attributes.length; j++) {
                    const a = obj.attributes[j];
                    at[a.name] = a.value;
                }
                if (at.id) objectsById[at.id] = at;
            }

            // <mxCell>
            const cellList = rootEl.getElementsByTagName("mxCell");
            for (let i = 0; i < cellList.length; i++) {
                const cell = cellList[i];
                const at = {};
                for (let j = 0; j < cell.attributes.length; j++) {
                    const a = cell.attributes[j];
                    at[a.name] = a.value;
                }
                const id = at.id;
                if (id) {
                    cellsById[id] = at;
                    const par = at.parent;
                    if (par) push(childrenByParent, par, at);
                }
            }

            // collect edges with edgeLabel text (child vertex=1)
            const edges = [];
            Object.keys(cellsById).forEach((cid) => {
                const c = cellsById[cid];
                if (c.edge === "1") {
                    let lbl = null;
                    const kids = childrenByParent[cid] || [];
                    for (let k = 0; k < kids.length; k++) {
                        const ch = kids[k];
                        if (ch.vertex === "1") {
                            const v = stripHtml(ch.value);
                            if (v) { lbl = v; break; }
                        }
                    }
                    edges.push({ id: cid, source: c.source, target: c.target, label: lbl });
                }
            });

            function getNodeAttr(nodeId) { return objectsById[nodeId] || cellsById[nodeId] || {}; }
            function getType(nodeId) { return (getNodeAttr(nodeId).type || "").trim(); }
            function getLabel(nodeId) {
                const obj = objectsById[nodeId];
                if (obj) return stripHtml(obj.label || "");
                const cell = cellsById[nodeId];
                if (cell) return stripHtml(cell.value || "");
                return nodeId;
            }

            function isAnchorCell(cellAttr) {
                return (cellAttr && (cellAttr.style || "").indexOf("shape=mxgraph.er.anchor") >= 0);
            }

            function isEdgeLabelVertex(cellId) {
                const c = cellsById[cellId] || {};
                const style = c.style || "";
                const parent = c.parent;
                if (style.indexOf("edgeLabel") >= 0) return true;
                if (parent && (cellsById[parent] || {}).edge === "1") return true;
                return false;
            }

            // A nicer label: prefer anchor text under object; else pick short child value; else fallback to object/cell value
            function getPrettyLabel(nodeId) {
                const kids = childrenByParent[nodeId] || [];
                for (let i = 0; i < kids.length; i++) {
                    const ch = kids[i];
                    if (isAnchorCell(ch)) {
                        const t = stripHtml(ch.value);
                        if (t) return t;
                    }
                }
                for (let i = 0; i < kids.length; i++) {
                    const ch = kids[i];
                    const val = stripHtml(ch.value);
                    if (!val) continue;
                    const low = val.toLowerCase();
                    if (low.startsWith("controller") || low.startsWith("connection") || low.startsWith("compactor") || low.startsWith("shiftpoweroptions") || low.startsWith("edt_channels_in") || low.startsWith("edt_channels_out") || low.startsWith("chaingroup")) {
                        continue;
                    }
                    if (val.length < 200) return val;
                }
                const v = getLabel(nodeId);
                return v || nodeId;
            }

            return { objectsById, cellsById, childrenByParent, edges, getNodeAttr, getType, getLabel, getPrettyLabel, isAnchorCell, isEdgeLabelVertex };
        }

        // -----------------------------
        // Build Mermaid
        // -----------------------------
        function buildMermaid(docRoot, direction) {
            const { objectsById, cellsById, childrenByParent, edges, getType, getLabel, getPrettyLabel, isAnchorCell, isEdgeLabelVertex } = parseGraph(docRoot);

            const nodeLabel = {};      // id -> HTML label (escaped as needed)
            const nodeParent = {};     // vertex id -> object id (for subgraph membership)
            const usedIds = new Set();

            // a) object own label
            Object.keys(objectsById).forEach((oid) => {
                const at = objectsById[oid];
                const lbl = stripHtml(at.label || "");
                if (lbl) { nodeLabel[oid] = lbl; usedIds.add(oid); }
            });

            // b) vertex cells (panels / shapes)
            Object.keys(cellsById).forEach((cid) => {
                const c = cellsById[cid];
                if (c.vertex !== "1") return;
                if (isEdgeLabelVertex(cid)) return;           // skip edge labels
                if (isAnchorCell(c)) return;                  // skip anchors
                const { title, body } = splitTitleBody(c.value);
                if (!title && (!body || !body.length)) return;
                const label = body && body.length
                    ? escapeMermaidLabel(title) + "<br/>" + body.map((b) => escapeMermaidLabel(b)).join("<br/>")
                    : escapeMermaidLabel(title);
                nodeLabel[cid] = label; usedIds.add(cid);
                const par = c.parent; if (par && (par in objectsById)) nodeParent[cid] = par;
            });

            // Subgraphs: any object with anchor forms a group, members are its direct vertex children (excluding anchors/edge labels)
            const subgraphs = []; // [ [oid, title, [memberIds]] ]
            const insideSubgraph = new Set();
            Object.keys(objectsById).forEach((oid) => {
                const at = objectsById[oid];
                let title = null;
                (childrenByParent[oid] || []).some((ch) => {
                    if (ch.vertex === "1" && isAnchorCell(ch)) { title = stripHtml(ch.value); return true; }
                    return false;
                });
                if (!title) title = stripHtml(at.label || at.type || oid);
                const members = [];
                (childrenByParent[oid] || []).forEach((ch) => {
                    const cid = ch.id; if (!cid) return;
                    if (isAnchorCell(ch)) return;
                    if (ch.vertex === "1" && !isEdgeLabelVertex(cid)) {
                        if (cid in nodeLabel) members.push(cid);
                    }
                });
                if (members.length) {
                    subgraphs.push([oid, title, members]);
                    members.forEach((m) => insideSubgraph.add(m));
                }
            });

            const out = [];
            out.push(`flowchart ${direction}`);

            // 3a) subgraphs
            subgraphs.forEach(([oid, title, members]) => {
                const sgId = sanitizeId(oid);
                out.push(`  subgraph ${sgId}["${escapeMermaidLabel(title)}"]`);
                members.forEach((mid) => {
                    const nid = sanitizeId(mid);
                    out.push(`    ${nid}["${nodeLabel[mid]}"]`);
                });
                out.push("  end\n");
            });

            // 3b) nodes not in subgraphs (exclude objects that became subgraphs)
            Object.keys(nodeLabel).forEach((nid) => {
                if (insideSubgraph.has(nid)) return;
                if ((nid in objectsById) && subgraphs.some(([sgOid]) => sgOid === nid)) return; // don't render object box again
                out.push(`  ${sanitizeId(nid)}["${nodeLabel[nid]}"]`);
            });

            // 3c) edges
            edges.forEach((e) => {
                const s = e.source, t = e.target;
                if (!s || !t) return;
                if (!((s in nodeLabel) || (s in objectsById))) return;
                if (!((t in nodeLabel) || (t in objectsById))) return;
                const sid = sanitizeId(s), tid = sanitizeId(t);
                const lbl = e.label;
                if (lbl) out.push(`  ${sid} -->|${escapeMermaidLabel(lbl)}| ${tid}`);
                else out.push(`  ${sid} --> ${tid}`);
            });

            return out.join("\n") + "\n";
        }

        return buildMermaid(root, direction);
    } catch (e) {
        console.error("convertXmlToMermaid error:", e);
        return "";
    }
}
