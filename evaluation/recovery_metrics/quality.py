"""Final-answer checks against gold facts, independent of the live paraphrase guard."""
import re
import unicodedata

_NEGATIVE = re.compile(r"(?:不是|并非|未采用|未选择|没有|否决|取消|拒绝|排除|未获批|尚未|待定)[^。!?;,]{0,12}$")
_UNCERTAIN = re.compile(r"^(?:尚未|未获|被否决|未通过|待定|不成立|不正确)")


def mentions(answer, fact):
    """Require an affirmative literal gold fact, not just a substring of a number."""
    answer = unicodedata.normalize("NFKC", answer)
    fact = unicodedata.normalize("NFKC", fact)
    if not fact:
        return False
    pattern = (r"(?<!\d)" if fact[0].isdigit() else "") + re.escape(fact)
    if fact[-1].isdigit():
        pattern += r"(?!\d)"
    for match in re.finditer(pattern, answer):
        prefix = answer[:match.start()].rsplit("而是", 1)[-1]
        if not _NEGATIVE.search(prefix) and not _UNCERTAIN.search(answer[match.end():].lstrip()):
            return True
    return False


def answer_checks(row, facts, matrix):
    answer = (row.get("answer") or "").strip() if row["actions"][-1] == "ANSWER" else ""
    paragraphs = answer.split("\n\n") if answer else []
    refs = row["refs"]
    linked = row.get("reason") == "grounded_answer" or any(
        ref.get("claim_index") is not None for ref in refs
    )
    # Pre-Phase 7 and explicit quotations carry no statement numbers.
    if linked:
        valid = all(type(r.get("claim_index")) is int and 0 <= r["claim_index"] < len(paragraphs)
                    for r in refs)
        groups = [[i for i, ref in enumerate(refs) if ref["claim_index"] == j]
                  for j in range(len(paragraphs))] if valid else []
    else:
        groups = [list(range(len(refs)))] if answer else []
        paragraphs = [answer] if answer else []
    covered = sum(mentions(answer, f) for f in facts)
    matched = set()
    bound = 0
    for text, indexes in zip(paragraphs, groups):
        found = {k for k, f in enumerate(facts) if mentions(text, f)}
        supported = {k for i in indexes for k, yes in enumerate(matrix[i]) if yes}
        matched.update(found & supported)
        bound += bool(found and found <= supported and all(any(matrix[i][k] for k in found) for i in indexes))
    return dict(
        answer_correct=bool(facts and covered == len(facts)),
        facts=len(facts), covered=covered, statements=len(paragraphs), bound=bound,
        linked_correct=bool(facts and len(matched) == len(facts) and bound == len(paragraphs)),
        paraphrased=bool(linked and answer and row.get("reason") == "grounded_answer"),
        fallback=row.get("reason") == "quote_fallback",
    )
