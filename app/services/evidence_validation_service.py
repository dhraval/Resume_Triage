from dataclasses import dataclass


@dataclass(frozen=True)
class VerifiedEvidence:
    text: str
    start: int | None
    end: int | None
    page_number: int | None
    section: str | None
    status: str


def validate_evidence(text: str, claim: str, *, pages: list[dict], sections: list[dict]) -> VerifiedEvidence:
    if not isinstance(claim, str) or not claim.strip() or not isinstance(text, str):
        return VerifiedEvidence(str(claim or "")[:2000], None, None, None, None, "rejected")
    # Exact evidence is preferred. Whitespace normalization is accepted only when we can map its source span.
    start = text.find(claim)
    if start < 0:
        return VerifiedEvidence(claim[:2000], None, None, None, None, "rejected")
    end = start + len(claim)
    page = next((p for p in pages if int(p.get("char_start", -1)) <= start and end <= int(p.get("char_end", -1))), None)
    section = next((s for s in sections if int(s.get("char_start", -1)) <= start and end <= int(s.get("char_end", -1))), None)
    return VerifiedEvidence(claim, start, end, int(page["page_number"]) if page and page.get("page_number") is not None else None,
                            "document section" if section else None, "verified" if page or section else "unverified")
