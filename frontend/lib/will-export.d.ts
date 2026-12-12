declare module "@/lib/will-export.mjs" {
  export function buildWillDocumentText(will: {
    title?: string;
    status?: string;
    content?: Record<string, unknown>;
    collaborators?: Array<{ role: string; email: string; status: string }>;
  }): string;

  export function buildWillDocumentHtml(will: {
    title?: string;
    status?: string;
    content?: Record<string, unknown>;
    collaborators?: Array<{ role: string; email: string; status: string }>;
  }): string;
}
