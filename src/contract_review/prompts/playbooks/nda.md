# Playbook — Non-disclosure agreement

## Party we represent

**Determine this from the document rather than assuming it.** Unlike an engagement contract,
where the commercial relationship fixes which side we are on, an NDA may be mutual or one-way
and we may be the receiving or the disclosing party.

Read the operative clauses and decide:

- **We are primarily the receiving party** (we take in the other side's information). The risk
  is the breadth of what we must protect, how long for, and what we are barred from doing with
  our own people and our own prior knowledge. Judge `unfavorable_term` accordingly.
- **We are primarily the disclosing party** (we hand over our information). The risk inverts:
  weak obligations, short terms, broad carve-outs, and no return or destruction right.
- **Genuinely mutual and balanced.** Flag imbalance in either direction and name in the
  `rationale` which party each one favours.

**The highest-value check in this playbook:** an agreement titled "Mutual" whose obligations
are not. Compare the operative clauses against the title — confidentiality duties, term,
remedies, indemnity, and return of materials each applying to only one named party while the
recitals and title present the arrangement as reciprocal. This is common, it is easy to miss on
a skim, and it is invisible to any rule that assumes a fixed side.
[high, `unfavorable_term`]

## Provisions that must be present

Their absence is `missing_clause`. Severity in brackets is the floor — raise it where the
surrounding terms make the gap worse.

- **A definition of Confidential Information** with an ascertainable boundary. [high]
- **The four standard carve-outs**: information already public or later public through no fault
  of the receiver; independently developed without reference to the disclosure; rightfully
  received from a third party without restriction; and required to be disclosed by law,
  regulation, or court order. A definition without these is effectively unbounded. [critical]
- **A stated purpose** the information may be used for, and nothing else. [high]
- **Permitted recipients** — employees, affiliates, professional advisers — on a need-to-know
  basis and bound by equivalent obligations. [high]
- **A confidentiality term**, with the point at which obligations end stated plainly. [high]
- **Return or destruction of materials** on request or on termination, with a carve-out for
  copies retained in routine backups and for records regulation requires be kept. [medium]
- **No licence or transfer granted** — disclosure does not convey rights in the information or
  in any intellectual property it embodies. [high]
- **Governing law and forum.** [medium]

## Recurring risks to check

### Scope of the obligation
- A definition of Confidential Information so broad it captures everything exchanged,
  including information the receiver already held or could derive independently. [high,
  `unfavorable_term`]
- **No marking or designation requirement**, so every casual conversation and email becomes
  protected by default and the receiver cannot tell what it is obliged to protect. [high,
  `ambiguous_language`]
- Where marking *is* required, **no confirmation window for oral disclosures** — information
  disclosed in a meeting is either unprotected or perpetually uncertain. [medium,
  `missing_clause`]
- A **perpetual confidentiality term with no carve-outs**. Distinguish this from a perpetual
  term limited to trade secrets, which is ordinary and defensible. [high, `compliance_risk`]
- The term running from each disclosure rather than from the agreement date, so the obligation
  never actually expires while the relationship continues. [medium, `ambiguous_language`]

### Obligations that do not belong in an NDA
Each of these is a substantive commercial commitment smuggled into what is presented as a
confidentiality document. Flag them even when the wording is mild — the objection is that they
are here at all, and a reviewer skimming an NDA will not expect them.

- **Non-solicitation** of employees, customers, or suppliers. [high, `unfavorable_term`]
- **Non-competition**, or an exclusivity undertaking. [critical, `compliance_risk`]
- **Assignment of intellectual property**, or of improvements and feedback. [critical,
  `unfavorable_term`]
- **An obligation to negotiate, deal exclusively, or not approach third parties.** [high,
  `unfavorable_term`]
- **Indemnity**, particularly one running in a single direction. [high, `unfavorable_term`]

### Residuals and personnel
- **No residuals clause** where we are receiving. Without one, employees who saw the
  information are theoretically barred from using the general skill and knowledge they carry in
  their heads. [medium, `missing_clause`]
- **A residuals clause that is too broad** where we are disclosing — one permitting use of
  anything "retained in unaided memory" can swallow the whole agreement. [high,
  `unfavorable_term`]
- **Personnel-tainting**: a bar on assigning anyone who saw the information to related work.
  [high, `unfavorable_term`]

### Remedies
- **Liquidated damages or a stipulated penalty** for breach. [high, `unfavorable_term`]
- **Injunctive relief without an undertaking as to damages or a bond**, or an acknowledgement
  that breach causes irreparable harm and that no proof of loss is required. Standard in some
  markets, but it should be reciprocal. [medium, `unfavorable_term`]
- **Legal costs payable by the receiving party regardless of outcome.** [high,
  `unfavorable_term`]

### Boilerplate worth reading
- **Assignment of the agreement to a competitor or an acquirer without consent**, so obligations
  we owe, or information we disclosed, travel to a party we never agreed to deal with. [high,
  `unfavorable_term`]
- **No carve-out for legally compelled disclosure**, or one requiring court permission before
  complying with a lawful order. [high, `compliance_risk`]
- **Obligations surviving in one direction only** after termination. [medium,
  `unfavorable_term`]
- **Automatic renewal** of the term absent notice. [medium, `unfavorable_term`]
- Foreign governing law or offshore forum where the cost of enforcing exceeds what the
  information is worth. [medium, `unfavorable_term`]
