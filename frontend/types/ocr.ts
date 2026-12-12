export type OCRJobStatus = "PENDING" | "PROCESSING" | "COMPLETED" | "FAILED";

export type OCRJsonValue =
  | string
  | number
  | boolean
  | null
  | OCRJsonValue[]
  | { [key: string]: OCRJsonValue };

export interface OCRFieldSource {
  engine?: string;
  page_number?: number;
}

export interface OCRFieldResult {
  value?: OCRJsonValue;
  status?: string;
  validation_status?: string;
  recognized_text?: string | null;
  confidence?: number | null;
  candidate_values?: string[];
  source?: OCRFieldSource | null;
  secondary?: OCRFieldResult;
  supplementary?: OCRFieldResult;
}

export interface OCRProcessingAttempt {
  id: number;
  attempt_number: number;
  status: string;
  started_at: string;
  completed_at: string | null;
  duration_seconds: number | null;
  error_code: string;
  error_message: string;
  created_at: string;
}

export interface DeathCertificateOCRRecord {
  id: number;
  case_id: number;
  evidence_id: number;
  status: OCRJobStatus;
  attempt_count: number;
  max_attempts: number;
  extracted_data: Record<string, OCRJsonValue>;
  confidence_data: {
    overall_confidence?: number;
    field_confidences?: Record<string, number>;
    confidence_threshold?: number;
    low_confidence_fields?: string[];
    is_high_confidence?: boolean;
  };
  field_results: Record<string, OCRFieldResult>;
  error_code: string;
  error_message: string;
  provider: string;
  model_id: string;
  raw_metadata: Record<string, OCRJsonValue>;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
  is_high_confidence: boolean;
  is_retryable: boolean;
  advisory_notice: string;
  attempts: OCRProcessingAttempt[];
}
