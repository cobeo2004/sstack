"""Offline lexical ranker for skill descriptions: a regression proxy, not a model of any harness."""
import hashlib, json, re
from pathlib import Path

STOP = set("a an and are as at be before by do does for from get goes has i if in into is it its me my not of on or "
           "one only our so that the their them then this to up us use uses using was we what when where which while "
           "with you your yourself x y".split())
QUOTED = re.compile(r'"([^"]+)"')
OWNED = re.compile(r"`([a-z][a-z-]*)`")


def tokens(text):
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP:
            continue
        for suf in ("ing", "es", "ed", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[:-len(suf)]
                break
        out.append(w)
    return out


def own_text(desc):
    """The description without the clauses that hand a request to another skill: those words belong to it."""
    return re.sub(r"[^.;]*\b(?:is|to)\s+`[a-z-]+`[^.;]*[.;]?", " ", desc)


def rank(query, skills):
    """[(score, name)] best first: name token 3, description token 1, quoted trigger phrase 4; ties by name."""
    q, out = set(tokens(query)), []
    low = " ".join(re.findall(r"[a-z0-9/-]+", query.lower()))
    for name, desc in skills.items():
        own = own_text(desc)
        score = 3 * len(q & set(tokens(name))) + len(q & set(tokens(own)))
        for ph in QUOTED.findall(own):
            core = " ".join(w for w in re.findall(r"[a-z0-9/-]+", ph.lower()) if w not in ("x", "y"))
            if core and re.search(rf"(?<![\w-]){re.escape(core)}(?![\w-])", low):
                score += 4
        out.append((score, name))
    return sorted(out, key=lambda r: (-r[0], r[1]))


def case_id(skill, kind, query):
    return f"{skill}:{kind}:{hashlib.sha256(query.encode()).hexdigest()[:10]}"


def misses(corpus, skills):
    """({case id: why} a ratchet may list, [undisambiguated pairs])."""
    bad, pairs = {}, set()
    for row in corpus:
        s = row["skill"]
        for q in row["should_trigger"]:
            r = rank(q, skills)
            if s not in [n for sc, n in r[:3] if sc > 0]:
                bad[case_id(s, "pos", q)] = f"{q!r}: not in top 3 {r[:3]}"
        for neg in row["should_not_trigger"]:
            r = rank(neg["query"], skills)
            if r[0][1] == s and r[0][0] > 0:
                bad[case_id(s, "neg", neg["query"])] = f"{neg['query']!r}: ranks #1, owner {neg['owner']}, {r[:3]}"
            o = neg["owner"]
            if o not in OWNED.findall(skills[s]) and s not in OWNED.findall(skills[o]):
                pairs.add(tuple(sorted((s, o))))
    return bad, sorted(pairs)
