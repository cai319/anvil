/** #501 Evidence Coverage Matrix shared by draft approval and plan review. */
export interface EvidenceCandidateSource {
  source?: string | null;
  allowed_kinds?: string[];
  preferred_kind?: string | null;
  required?: boolean | null;
}

export interface EvidenceCoverageRow {
  acceptance: string;
  acceptance_ref?: string;
  producer_slice: string;
  producer_logical_step?: string;
  producer_title?: string;
  requirement_id: string;
  requirement_kind?: string;
  requirement_kinds?: string[];
  requirement_description?: string | null;
  deliverables: string[];
  candidate_source?: EvidenceCandidateSource | null;
  verify_slices: string[];
  verification_methods: string[];
  verifier_roles?: string[];
  covered_by_verify?: boolean;
}

export interface EvidenceUncoveredAcceptance {
  verify_slice: string;
  acceptance: string;
  requirement_ids: string[];
}

export interface EvidenceVerificationInfo {
  verify_slice: string;
  verifier_role?: string | null;
  method?: string | null;
  acceptance_refs?: string[];
  producer_slices?: string[];
}

export interface EvidenceCoverageMatrix {
  ok: boolean;
  rows: EvidenceCoverageRow[];
  verifications?: EvidenceVerificationInfo[];
  uncovered_acceptance?: EvidenceUncoveredAcceptance[];
  blocking: string[];
}
