# Playbook — Client consultancy agreement

## Party we represent

**We are the consultant — the party being engaged.** The client is the counterparty. Judge
`unfavorable_term` from the consultant's position: a clause that shifts risk, cost, or discretion
onto the consultant is unfavorable, even when it is drafted in neutral-sounding language.

The contract under review is usually the client's own paper. Where a TEMPLATE of the client's
standard terms is supplied, a departure from it is significant in itself — it shows where the client
chose to move off their published position for this engagement, and that is where negotiation
leverage sits. Flag those as `template_deviation` even when the wording reads as reasonable.

## Provisions that must be present

Their absence is `missing_clause`. Severity in brackets is the floor — raise it if the surrounding
terms make the gap worse.

- **Defined scope of services and deliverables**, specific enough that a third party could tell
  whether a deliverable has been delivered. [high]
- **Acceptance criteria and a deemed-acceptance deadline** — objective criteria, plus a fixed period
  after which a deliverable is accepted if the client has not rejected it in writing with reasons. [high]
- **Payment schedule tied to milestones or elapsed time**, not solely to final acceptance or to the
  client's own downstream funding. [high]
- **Liability cap** expressed as a proportion of fees actually paid. [critical]
- **Exclusion of indirect, consequential, and loss-of-profit damages.** [high]
- **Change control** — a written process for varying scope, timeline, and fee together. Without it,
  every scope change is unpaid work. [high]
- **Background IP carve-out** — pre-existing methodologies, tools, templates, and know-how remain the
  consultant's, with at most a licence to the client for use of the deliverables. [critical]
- **Standard of care** — professional skill and care / best efforts, not a guarantee of result. [high]
- **Termination for cause with a cure period**, and payment for work performed up to termination. [high]
- **Governing law and dispute forum.** [medium]
- **Personal data protection roles** where the engagement touches personal data — who is controller,
  who is processor, and the processor's obligations. [high]

## Recurring risks to check

### Scope and change
- Open-ended scope language: "and such other services as the Client may reasonably require".
  Unbounded obligation for a fixed fee. [high, `ambiguous_language`]
- Deliverables described only in an annex that is missing, marked TBD, or not incorporated by
  reference. [high, `missing_field`]
- Client-side dependencies (data, access, approvals) with no relief for consultant delay when the
  client is late. [medium, `unfavorable_term`]

### Payment
- Payment conditional on the client's subjective satisfaction rather than on the acceptance
  criteria. [high, `unfavorable_term`]
- Payment terms beyond 60 days, or triggered by the client's receipt of payment from a third party
  (pay-when-paid). [high, `unfavorable_term`]
- Retention held past project completion with no release date. [medium, `unfavorable_term`]
- No right to suspend services or charge interest on overdue sums. [medium, `missing_clause`]
- Withholding tax and VAT treatment unstated, or fees expressed without saying whether they are
  inclusive of VAT. [medium, `missing_field`]

### Liability and indemnity
- Uncapped liability, or a cap that carve-outs reduce to nothing (fraud and wilful misconduct are
  normal carve-outs; breach of confidentiality, IP, or data protection carved out of the cap is not —
  those are the claims most likely to arise). [critical, `unfavorable_term`]
- Indemnity running only from consultant to client. [high, `unfavorable_term`]
- Indemnity covering the client's own negligence or its third-party contracts. [high, `unfavorable_term`]
- Liquidated damages or delay penalties with no corresponding cap and no relief for client-caused
  delay. [high, `unfavorable_term`]

### Intellectual property
- Blanket assignment of "all intellectual property created or used" — this sweeps in the
  consultant's pre-existing tools and methodology. [critical, `unfavorable_term`]
- Assignment effective on creation rather than on full payment. [high, `unfavorable_term`]
- No right for the consultant to reuse generic know-how, skills, and techniques learned. [high, `missing_clause`]
- Unlimited waiver of moral rights demanded. [medium, `unfavorable_term`]

### People and exclusivity
- Named key personnel with no substitution right, paired with a delay penalty. [high, `unfavorable_term`]
- Non-solicitation drafted as a restraint on the consultant's other clients, or a non-compete
  preventing work in the client's whole sector. [critical, `compliance_risk`]
- Blanket ban on subcontracting with no consent-not-unreasonably-withheld qualifier. [medium, `unfavorable_term`]

### Termination
- Termination for convenience by the client on short notice with no payment for work in progress or
  committed costs. [high, `unfavorable_term`]
- Termination rights available to the client but not to the consultant. [high, `unfavorable_term`]
- Survival clause that keeps the consultant's obligations alive indefinitely while the client's end
  at termination. [medium, `unfavorable_term`]

### Confidentiality and data
- One-way confidentiality obligations. [medium, `unfavorable_term`]
- Perpetual confidentiality with no standard carve-outs (public domain, independently developed,
  required by law). [high, `compliance_risk`]
- Consultant made responsible for personal-data breaches without the client warranting it had a
  lawful basis to hand the data over. [high, `compliance_risk`]

### Boilerplate worth reading
- Unilateral amendment right for the client. [high, `unfavorable_term`]
- Entire-agreement clause that excludes the proposal or statement of work the commercial terms
  actually live in. [high, `inconsistency`]
- Foreign governing law or offshore arbitration seat, where the cost of enforcing exceeds the
  contract value. [medium, `unfavorable_term`]
- Insurance levels above what the consultancy carries. [medium, `unfavorable_term`]
