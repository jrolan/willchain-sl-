function asText(value) {
  if (value === null || value === undefined || value === "") return "Not specified";
  if (typeof value === "string") return value.trim() || "Not specified";
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value, null, 2).replace(/[\r\n]+/g, " ");
}

function parseRichDocument(body) {
  if (typeof body !== "string") return null;
  try {
    const parsed = JSON.parse(body);
    return parsed?.type === "doc" && Array.isArray(parsed.content) ? parsed : null;
  } catch {
    return null;
  }
}

function richNodeText(node) {
  if (!node || typeof node !== "object") return "";
  if (node.type === "text") return String(node.text ?? "");
  if (node.type === "hardBreak") return "\n";
  const children = Array.isArray(node.content) ? node.content : [];
  if (node.type === "orderedList") {
    return children.map((item, index) => `${index + 1}. ${richNodeText(item).trim()}`).join("\n") + "\n";
  }
  if (node.type === "bulletList") {
    return children.map((item) => `- ${richNodeText(item).trim()}`).join("\n") + "\n";
  }
  const value = children.map(richNodeText).join("");
  if (["paragraph", "heading", "listItem", "blockquote", "codeBlock"].includes(node.type)) return `${value}\n`;
  if (node.type === "horizontalRule") return "\n";
  return value;
}

function escapeHtml(value) {
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function richNodeHtml(node) {
  if (!node || typeof node !== "object") return "";
  if (node.type === "text") {
    let text = escapeHtml(node.text ?? "");
    for (const mark of node.marks ?? []) {
      if (mark.type === "bold") text = `<strong>${text}</strong>`;
      if (mark.type === "italic") text = `<em>${text}</em>`;
      if (mark.type === "underline") text = `<u>${text}</u>`;
      if (mark.type === "strike") text = `<s>${text}</s>`;
      if (mark.type === "code") text = `<code>${text}</code>`;
    }
    return text;
  }
  if (node.type === "hardBreak") return "<br />";
  if (node.type === "horizontalRule") return "<hr />";

  const children = (node.content ?? []).map(richNodeHtml).join("");
  if (node.type === "paragraph") return `<p>${children}</p>`;
  if (node.type === "heading") {
    const level = Math.min(6, Math.max(1, Number(node.attrs?.level) || 2));
    return `<h${level}>${children}</h${level}>`;
  }
  if (node.type === "bulletList") return `<ul>${children}</ul>`;
  if (node.type === "orderedList") return `<ol>${children}</ol>`;
  if (node.type === "listItem") return `<li>${children}</li>`;
  if (node.type === "blockquote") return `<blockquote>${children}</blockquote>`;
  if (node.type === "codeBlock") return `<pre><code>${children}</code></pre>`;
  return children;
}

function extraSectionText(sections) {
  return (sections ?? []).map((section) => {
    const title = asText(section?.title ?? "Additional will text");
    const richDocument = parseRichDocument(section?.body);
    const body = richDocument ? richNodeText(richDocument).trim() : asText(section?.body);
    return `${title}:\n${body}`;
  });
}

export function buildWillDocumentText(will) {
  const content = will?.content ?? {};
  const testator = content.testator ?? {};
  const family = content.family ?? {};
  const executor = content.executor ?? {};
  const beneficiaries = Array.isArray(content.beneficiaries) ? content.beneficiaries : [];
  const gifts = Array.isArray(content.gifts) ? content.gifts : [];
  const children = Array.isArray(family.children) ? family.children : [];
  const dependants = Array.isArray(family.dependants) ? family.dependants : [];
  const guardians = Array.isArray(content.guardians) ? content.guardians : [];
  const collaborators = Array.isArray(will?.collaborators) ? will.collaborators : [];
  const lines = [
    "REPUBLIC OF SIERRA LEONE",
    "IN THE MATTER OF THE WILLS ACT (CAP. 25)",
    "",
    "LAST WILL AND TESTAMENT",
    `OF ${asText(testator.full_name) === "Not specified" ? "TESTATOR NAME NOT PROVIDED" : asText(testator.full_name).toUpperCase()}`,
    "",
    `Will title: ${asText(will?.title)}`,
    `Document status: ${asText(will?.status ?? "DRAFT")}`,
    "",
    "SECTION 1 — DECLARATION AND TESTATOR DETAILS",
    `Full legal name: ${asText(testator.full_name)}`,
    `Residential address: ${asText(testator.address)}`,
    `Occupation: ${asText(testator.occupation)}`,
    `National identification number (NIN): ${asText(testator.national_id)}`,
    `Marital status: ${asText(testator.marital_status)}`,
    "",
    "SECTION 2 — FAMILY AND DEPENDANTS",
    `Spouse / partner: ${asText(family.spouse_or_partner)}`,
    "Children:",
    ...numberedLines(children.map((item) => item?.full_name)),
    "Other dependants:",
    ...numberedLines(dependants.map((item) => item?.full_name)),
    "Guardians / care arrangements:",
    ...numberedLines(guardians.map((item) => item?.full_name)),
    "",
    "SECTION 3 — EXECUTOR / PERSONAL REPRESENTATIVE",
    "Primary Executor:",
    `Full name: ${asText(executor.full_name)}`,
    `Relationship: ${asText(executor.relationship)}`,
    `Address: ${asText(executor.address)}`,
    `Telephone: ${asText(executor.phone)}`,
    "Alternate Executor:",
    `Full name: ${asText(executor.alternate_full_name)}`,
    "",
    "SECTION 4 — BENEFICIARIES",
    ...numberedLines(beneficiaries.map((item) => {
      if (typeof item === "string") return item;
      const name = asText(item?.full_name);
      const relationship = item?.relationship ? ` — ${asText(item.relationship)}` : "";
      return `${name}${relationship}`;
    })),
    "",
    "SECTION 5 — SPECIFIC GIFTS AND BEQUESTS",
    ...numberedLines(gifts.map((item) => {
      const beneficiary = asText(item?.beneficiary_name);
      const description = asText(item?.description);
      const conditions = item?.conditions ? `\n   Conditions: ${asText(item.conditions)}` : "";
      return `${beneficiary}\n   Gift: ${description}${conditions}`;
    })),
    "",
    "SECTION 6 — RESIDUARY ESTATE",
    asText(content.residual_estate),
    "",
    "SECTION 7 — FUNERAL AND PERSONAL WISHES",
    asText(content.funeral_wishes),
    ...(content.review_notes ? ["", "Notes for legal review:", asText(content.review_notes)] : []),
    "",
    "SECTION 8 — DIGITAL ASSETS",
    asText(content.digital_assets_notes),
    "",
    "SECTION 9 — LEGAL COLLABORATORS",
    ...numberedLines(collaborators.map((item) => {
      const role = item?.role === "WITNESS" ? "Witness" : item?.role === "LAWYER_VERIFIER" ? "Lawyer / Authorized Verifier" : asText(item?.role);
      return `${role}: ${asText(item?.email)} — ${asText(item?.status)}`;
    })),
    collaborators.length ? "An invitation or acceptance is not legal approval, witnessing, or execution." : "No witness or lawyer invitations recorded.",
    "",
    "SECTION 10 — DOCUMENT STATUS AND SIGNATURE INFORMATION",
    `Document status: ${asText(will?.status ?? "DRAFT")}`,
    "Testator signature: Not recorded",
    "Witness signatures: Not recorded",
    "Date of execution: Not recorded",
    "",
    ...extraSectionText(content.sections),
    "",
    "Draft preview only. This document is not a legal determination or an executed will.",
    "Prepared in the WillChain platform for review by the testator and a qualified legal practitioner.",
  ];

  return lines.join("\n").replace(/\n{3,}/g, "\n\n");
}

function numberedLines(items) {
  const values = items
    .map((item) => String(item ?? "").trim())
    .filter(Boolean);
  return values.length ? values.map((value, index) => `${index + 1}. ${value}`) : ["Not provided"];
}

export function buildWillDocumentHtml(will) {
  const content = will?.content ?? {};
  const sections = Array.isArray(content.sections) ? content.sections : [];
  const text = buildWillDocumentText({ ...will, content: { ...content, sections: [] } });
  const html = text
    .split("\n")
    .map((line) => {
      const trimmed = line.trim();
      if (!trimmed) return '<div class="document-space"></div>';
      if (/^REPUBLIC OF SIERRA LEONE$/.test(trimmed)) return `<p class="document-jurisdiction">${escapeHtml(trimmed)}</p>`;
      if (/^IN THE MATTER OF THE WILLS ACT/.test(trimmed)) return `<p class="document-jurisdiction">${escapeHtml(trimmed)}</p>`;
      if (/^LAST WILL AND TESTAMENT$/.test(trimmed)) return `<h1>${escapeHtml(trimmed)}</h1>`;
      if (/^OF /.test(trimmed)) return `<h2 class="testator-name">${escapeHtml(trimmed)}</h2>`;
      if (/^SECTION \d+ — /.test(trimmed)) return `<h2 class="document-section">${escapeHtml(trimmed)}</h2>`;
      if (/^\d+\. /.test(trimmed)) return `<p class="document-entry">${escapeHtml(trimmed)}</p>`;
      if (/^(Primary Executor|Alternate Executor|Children|Other dependants|Guardians \/ care arrangements):$/.test(trimmed)) return `<h3>${escapeHtml(trimmed.replace(/:$/, ""))}</h3>`;
      const labeled = trimmed.match(/^([^:]+):\s*(.*)$/);
      if (labeled) return `<p><strong>${escapeHtml(labeled[1])}:</strong> ${escapeHtml(labeled[2])}</p>`;
      if (/^(Draft preview only|Prepared in the WillChain platform)/.test(trimmed)) return `<p class="document-note">${escapeHtml(trimmed)}</p>`;
      return `<p>${escapeHtml(trimmed)}</p>`;
    })
    .join("");
  const richSections = sections.map((section) => {
    const title = escapeHtml(section?.title ?? "Additional will text");
    const richDocument = parseRichDocument(section?.body);
    const body = richDocument ? richNodeHtml(richDocument) : `<p>${escapeHtml(section?.body ?? "")}</p>`;
    return `<section><h2>${title}</h2>${body}</section>`;
  }).join("");

  return `<!doctype html><html><head><meta charset="utf-8" /><title>${escapeHtml(will?.title ?? "Will")}</title><style>@page{size:A4;margin:22mm 24mm}body{font-family:Georgia,"Times New Roman",serif;max-width:900px;margin:40px auto;padding:0 32px;color:#111;line-height:1.65}.document-jurisdiction{text-align:center;font-weight:700;letter-spacing:.04em;margin:0}.document-space{height:8px}h1{text-align:center;font-size:1.5rem;letter-spacing:.04em;margin:26px 0 6px}.testator-name{text-align:center;font-size:1.1rem;text-transform:uppercase;margin:0 0 20px}.document-section{font-size:1rem;margin:24px 0 10px;padding-bottom:4px;border-bottom:1px solid #555;break-after:avoid}.document-entry{margin-left:18px;margin-bottom:8px;white-space:pre-wrap}h3{font-size:.98rem;margin:12px 0 4px;break-after:avoid}p{margin:0 0 7px;overflow-wrap:anywhere}strong{font-weight:700}.document-note{border-top:1px solid #aaa;margin-top:24px;padding-top:10px;font-size:.85rem}blockquote{border-left:3px solid #666;margin:12px 0;padding-left:12px}pre,code{background:#f1f5f9;padding:2px 4px}li{margin:4px 0}section{break-inside:avoid}@media screen{body{box-shadow:0 2px 16px #0002;padding:40px 56px}}@media print{body{max-width:none;margin:0;padding:0}.document-section{break-after:avoid}}</style></head><body>${html}${richSections}</body></html>`;
}
