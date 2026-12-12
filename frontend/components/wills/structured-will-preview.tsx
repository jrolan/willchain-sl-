import type { ReactNode } from "react";

import type { LawyerWillContent } from "@/types/wills";

const sectionTitles: Record<string, string> = {
  testator: "Declaration and testator details",
  family: "Family and dependants",
  executor: "Executor / personal representative",
  guardians: "Guardians and care arrangements",
  beneficiaries: "Beneficiaries",
  gifts: "Specific gifts and bequests",
  residual_estate: "Residuary estate",
  funeral_wishes: "Funeral and personal wishes",
  review_notes: "Notes for legal review",
  digital_assets_notes: "Digital assets",
  sections: "Additional will clauses",
};

const fieldTitles: Record<string, string> = {
  full_name: "Full legal name",
  national_id: "National identification number (NIN)",
  address: "Address",
  occupation: "Occupation",
  marital_status: "Marital status",
  spouse_or_partner: "Spouse / partner",
  children: "Children",
  dependants: "Other dependants",
  relationship: "Relationship",
  date_of_birth: "Date of birth",
  notes: "Notes",
  for_minor: "For a minor",
  contact: "Contact details",
  beneficiary_name: "Beneficiary",
  description: "Gift or share",
  conditions: "Conditions",
  phone: "Telephone",
  alternate_full_name: "Alternate executor",
  title: "Clause title",
  body: "Clause text",
};

const sectionOrder = Object.keys(sectionTitles);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatLabel(value: string) {
  return fieldTitles[value] ?? value.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function richTextFromNode(node: unknown): string {
  if (!isRecord(node)) return "";
  if (node.type === "text") return typeof node.text === "string" ? node.text : "";
  if (node.type === "hardBreak") return "\n";

  const children = Array.isArray(node.content) ? node.content : [];
  const childText = children.map(richTextFromNode).join("");
  if (node.type === "orderedList") {
    return children.map((item, index) => `${index + 1}. ${richTextFromNode(item).trim()}`).join("\n") + "\n";
  }
  if (node.type === "bulletList") {
    return children.map((item) => `- ${richTextFromNode(item).trim()}`).join("\n") + "\n";
  }
  return ["paragraph", "heading", "listItem", "blockquote", "codeBlock"].includes(String(node.type))
    ? `${childText}\n`
    : childText;
}

function parseRichText(value: string): string | null {
  try {
    const parsed: unknown = JSON.parse(value);
    if (!isRecord(parsed) || parsed.type !== "doc" || !Array.isArray(parsed.content)) return null;
    return richTextFromNode(parsed).trim();
  } catch {
    return null;
  }
}

function parseStructuredJson(value: string): unknown | null {
  try {
    const parsed: unknown = JSON.parse(value);
    return Array.isArray(parsed) || isRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

function StructuredValue({ value }: { value: unknown }): ReactNode {
  if (value === null || value === undefined) {
    return <span className="assigned-will-empty-value">Not provided</span>;
  }

  if (typeof value === "string") {
    const text = value.trim();
    if (!text) return <span className="assigned-will-empty-value">Not provided</span>;

    const richText = parseRichText(text);
    if (richText !== null) return <p className="assigned-will-value-text">{richText}</p>;

    const parsedValue = parseStructuredJson(text);
    if (parsedValue !== null) return <StructuredValue value={parsedValue} />;

    return <p className="assigned-will-value-text">{text}</p>;
  }

  if (typeof value === "number") return <span>{value}</span>;
  if (typeof value === "boolean") return <span>{value ? "Yes" : "No"}</span>;

  if (Array.isArray(value)) {
    if (value.length === 0) return <span className="assigned-will-empty-value">None provided</span>;
    return (
      <div className="assigned-will-value-list">
        {value.map((item, index) => (
          <div className="assigned-will-value-card" key={index}>
            <StructuredValue value={item} />
          </div>
        ))}
      </div>
    );
  }

  if (isRecord(value)) {
    const entries = Object.entries(value);
    if (entries.length === 0) return <span className="assigned-will-empty-value">None provided</span>;
    return (
      <dl className="assigned-will-field-list">
        {entries.map(([key, child]) => (
          <div className="assigned-will-field" key={key}>
            <dt>{formatLabel(key)}</dt>
            <dd><StructuredValue value={child} /></dd>
          </div>
        ))}
      </dl>
    );
  }

  return <span className="assigned-will-empty-value">Not provided</span>;
}

export function StructuredWillPreview({ will }: { will: LawyerWillContent }) {
  const content = will.content ?? {};
  const entries = Object.entries(content);
  const orderedEntries = [
    ...sectionOrder.filter((key) => Object.prototype.hasOwnProperty.call(content, key)).map((key) => [key, content[key]] as const),
    ...entries.filter(([key]) => !Object.prototype.hasOwnProperty.call(sectionTitles, key)),
  ];

  return (
    <article className="assigned-will-document">
      <header className="assigned-will-document-heading">
        <p>Republic of Sierra Leone</p>
        <p>In the matter of the Wills Act (Cap. 25)</p>
        <h3>Last Will and Testament</h3>
        <h4>Of {String(content.testator && isRecord(content.testator) ? content.testator.full_name || "Testator name not provided" : "Testator name not provided")}</h4>
        <p className="assigned-will-document-meta">
          <strong>Will title:</strong> {will.title || "Not provided"}<br />
          <strong>Status:</strong> {will.status} · v{will.version}<br />
          <strong>Will owner:</strong> {will.owner_display_name}
        </p>
      </header>

      <div className="assigned-will-document-rule" />
      {orderedEntries.length === 0 ? (
        <p className="assigned-will-empty-value">No structured will content is recorded.</p>
      ) : orderedEntries.map(([key, value], index) => (
        <section className="assigned-will-content-section" key={key}>
          <h5>Section {index + 1} — {sectionTitles[key] ?? formatLabel(key)}</h5>
          <StructuredValue value={value} />
        </section>
      ))}
      <p className="assigned-will-readonly-note">
        Read-only copy for legal review. This display does not amend the source will or determine its legal validity.
      </p>
    </article>
  );
}
